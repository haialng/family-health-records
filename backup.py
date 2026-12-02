"""Authenticated local SQLite snapshots; independent of remote access or tunnels.

The live database and plaintext scratch files must remain local. Cloud drives
receive only a completed, authenticated .fhb file copied by cloud_sync.
"""

from contextlib import closing, contextmanager
import ctypes
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import struct
import subprocess
import tempfile
from urllib.parse import quote
from zoneinfo import ZoneInfo
from datetime import datetime

from cloud_sync import assert_local_data_dir
import diagnostics
import time

DATA = Path.home() / "Library/Application Support/FamilyHealthRecords"
KEYCHAIN_SERVICE = "FamilyHealthRecords.encrypted-backup"
MAGIC = b"FHBAK1\r\n"
HEADER = struct.Struct(">8sI16s16sQ")
KDF_ROUNDS = 200_000
KEEP_DAYS = 7  # Compatibility alias; retention now means copies, not days.
STREAM_CHUNK = 1024 * 1024
WORKSPACE_PREFIX = ".family-snapshot-"
WORKSPACE_KIND = "family-health-snapshot-v1"
SHANGHAI = ZoneInfo("Asia/Shanghai")


def read_state(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + ".new-" + secrets.token_hex(4))
    try:
        with temporary.open("x", encoding="utf-8") as output:
            os.chmod(temporary, 0o600)
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def keychain_account(data_dir):
    return hashlib.sha256(os.fsencode(str(Path(data_dir).resolve()))).hexdigest()


def generate_recovery_key():
    """256-bit key displayed by the UI before the user confirms safekeeping."""
    return secrets.token_urlsafe(32)


def _key_bytes(key):
    if isinstance(key, str):
        key = key.strip().encode("utf-8")
    if not isinstance(key, bytes) or not 16 <= len(key) <= 256:
        raise ValueError("恢复密钥格式无效。")
    return key


def load_recovery_key(data_dir=DATA):
    """Read only; never silently create or replace a key the user has not saved."""
    result = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE,
         "-a", keychain_account(data_dir), "-w"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
    )
    if result.returncode == 44:
        raise ValueError("尚未启用备份，请先生成并保存恢复密钥。")
    if result.returncode:
        raise RuntimeError("无法读取登录钥匙串中的备份密钥，请在本机解锁钥匙串。")
    return _key_bytes(result.stdout.rstrip(b"\r\n"))


def save_recovery_key(data_dir, key):
    """Save a first key without ever replacing another page's confirmed key.

    A per-data-directory lock serializes concurrent confirmation requests. Keys
    go through security's stdin command mode, never through process argv.
    """
    key = _key_bytes(key)
    if not re.fullmatch(rb"[A-Za-z0-9_-]{16,256}", key):
        raise ValueError("恢复密钥格式无效。")
    data_dir = assert_local_data_dir(data_dir)
    directory = data_dir / "backup-runtime"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(directory / "keychain.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            existing = load_recovery_key(data_dir)
        except ValueError:
            existing = None
        if existing is not None:
            if not hmac.compare_digest(existing, key):
                raise ValueError("本机已有另一份恢复密钥，请重新打开密钥页面并保存已有密钥。")
            return
        account = keychain_account(data_dir)
        # Deliberately omit -U: even an external Keychain change between the
        # lookup and add must fail rather than silently replacing a saved key.
        command = (f"add-generic-password -a {account} -s {KEYCHAIN_SERVICE} -w ".encode()
                   + key + b"\n")
        result = subprocess.run(["/usr/bin/security", "-i"], input=command,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        if result.returncode:
            raise RuntimeError("无法在登录钥匙串保存备份密钥。")
        if not hmac.compare_digest(load_recovery_key(data_dir), key):
            raise RuntimeError("钥匙串密钥回读校验失败，尚未启用备份。")


def keychain_password(data_dir=DATA):
    """Historical name; key generation requires explicit UI acknowledgment now."""
    return load_recovery_key(data_dir)


@contextmanager
def data_access(data_dir, exclusive=False):
    """Cooperative cross-process gate for app requests, workers and restoration.

    Normal database users take a shared lock for their complete operation.
    The restore route must NOT already hold a shared lock when calling restore.
    """
    data_dir = assert_local_data_dir(data_dir)
    directory = data_dir / "backup-runtime"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(directory / "data.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield


def aes_cbc(data, key, iv, decrypt=False, offset=0, length=None):
    """Use macOS AES-256-CBC with PKCS#7 padding; authentication is separate."""
    library = ctypes.CDLL("/usr/lib/system/libcommonCrypto.dylib")
    crypt = library.CCCrypt
    crypt.argtypes = [
        ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    crypt.restype = ctypes.c_int32
    key_buffer = ctypes.create_string_buffer(key)
    iv_buffer = ctypes.create_string_buffer(iv)
    length = len(data) - offset if length is None else length
    if offset < 0 or length < 0 or offset + length > len(data):
        raise ValueError("备份数据范围无效。")
    source = ctypes.c_char_p(data)
    address = ctypes.cast(source, ctypes.c_void_p).value + offset
    output = ctypes.create_string_buffer(length + 16)
    written = ctypes.c_size_t()
    status = crypt(int(decrypt), 0, 1, key_buffer, len(key), iv_buffer,
                   address, length, output, len(output), ctypes.byref(written))
    if status:
        raise RuntimeError("备份加密或解密失败。")
    return ctypes.string_at(output, written.value)


def encrypt_snapshot(payload, password):
    salt, iv = secrets.token_bytes(16), secrets.token_bytes(16)
    keys = hashlib.pbkdf2_hmac("sha256", password, salt, KDF_ROUNDS, dklen=64)
    ciphertext = aes_cbc(payload, keys[:32], iv)
    header = HEADER.pack(MAGIC, KDF_ROUNDS, salt, iv, len(ciphertext))
    authentication = hmac.new(keys[32:], digestmod="sha256")
    authentication.update(header)
    authentication.update(ciphertext)
    return b"".join((header, ciphertext, authentication.digest()))


def decrypt_snapshot(blob, password):
    if len(blob) < HEADER.size + 48:
        raise ValueError("备份文件不完整。")
    magic, rounds, salt, iv, length = HEADER.unpack(blob[:HEADER.size])
    if magic != MAGIC or not 100_000 <= rounds <= 2_000_000:
        raise ValueError("备份格式无法识别。")
    if length % 16 or HEADER.size + length + 32 != len(blob):
        raise ValueError("备份文件长度校验失败。")
    keys = hashlib.pbkdf2_hmac("sha256", password, salt, rounds, dklen=64)
    tag = hmac.digest(keys[32:], memoryview(blob)[:-32], "sha256")
    if not hmac.compare_digest(tag, blob[-32:]):
        raise ValueError("备份认证失败，密钥不符或文件已损坏。")
    return aes_cbc(blob, keys[:32], iv, decrypt=True, offset=HEADER.size, length=length)


def crypt_chunks(source, key, iv, length, decrypt=False, on_input=None):
    """Transform a bounded file stream with a single CommonCrypto CBC context."""
    library = ctypes.CDLL("/usr/lib/system/libcommonCrypto.dylib")
    create = library.CCCryptorCreate
    create.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                       ctypes.c_size_t, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    create.restype = ctypes.c_int32
    update = library.CCCryptorUpdate
    update.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                       ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    update.restype = ctypes.c_int32
    final = library.CCCryptorFinal
    final.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                     ctypes.POINTER(ctypes.c_size_t)]
    final.restype = ctypes.c_int32
    release = library.CCCryptorRelease
    release.argtypes = [ctypes.c_void_p]
    release.restype = ctypes.c_int32
    context = ctypes.c_void_p()
    key_buffer = ctypes.create_string_buffer(key)
    iv_buffer = ctypes.create_string_buffer(iv)
    if create(int(decrypt), 0, 1, key_buffer, len(key), iv_buffer, ctypes.byref(context)):
        raise RuntimeError("无法启动备份加密或解密。")
    output = ctypes.create_string_buffer(STREAM_CHUNK + 32)
    try:
        remaining = length
        while remaining:
            block = source.read(min(STREAM_CHUNK, remaining))
            if not block:
                raise ValueError("备份文件在处理期间被截断。")
            remaining -= len(block)
            if on_input is not None:
                on_input(block)
            written = ctypes.c_size_t()
            if update(context, ctypes.c_char_p(block), len(block), output, len(output), ctypes.byref(written)):
                raise RuntimeError("备份加密或解密失败。")
            if written.value:
                yield ctypes.string_at(output, written.value)
        written = ctypes.c_size_t()
        if final(context, output, len(output), ctypes.byref(written)):
            raise ValueError("备份解密校验失败。")
        if written.value:
            yield ctypes.string_at(output, written.value)
    finally:
        release(context)


def encrypt_file(source_path, target_path, password):
    salt, iv = secrets.token_bytes(16), secrets.token_bytes(16)
    keys = hashlib.pbkdf2_hmac("sha256", password, salt, KDF_ROUNDS, dklen=64)
    plain_bytes = source_path.stat().st_size
    cipher_bytes = (plain_bytes // 16 + 1) * 16
    header = HEADER.pack(MAGIC, KDF_ROUNDS, salt, iv, cipher_bytes)
    authentication = hmac.new(keys[32:], header, "sha256")
    with source_path.open("rb") as source, target_path.open("xb") as output:
        os.chmod(target_path, 0o600)
        output.write(header)
        written = 0
        with closing(crypt_chunks(source, keys[:32], iv, plain_bytes)) as chunks:
            for block in chunks:
                output.write(block)
                authentication.update(block)
                written += len(block)
        if written != cipher_bytes:
            raise ValueError("备份加密长度校验失败。")
        output.write(authentication.digest())
        output.flush()
        os.fsync(output.fileno())


def authenticate_file(source, password):
    """Read and authenticate the entire encrypted file before any decryption."""
    source.seek(0)
    header = source.read(HEADER.size)
    size = os.fstat(source.fileno()).st_size
    if len(header) != HEADER.size or size < HEADER.size + 48:
        raise ValueError("备份文件不完整。")
    magic, rounds, salt, iv, length = HEADER.unpack(header)
    if magic != MAGIC or not 100_000 <= rounds <= 2_000_000:
        raise ValueError("备份格式无法识别。")
    if length % 16 or HEADER.size + length + 32 != size:
        raise ValueError("备份文件长度校验失败。")
    keys = hashlib.pbkdf2_hmac("sha256", password, salt, rounds, dklen=64)
    authentication = hmac.new(keys[32:], header, "sha256")
    digest = hashlib.sha256(header)
    remaining = length
    while remaining:
        block = source.read(min(STREAM_CHUNK, remaining))
        if not block:
            raise ValueError("备份文件在认证期间被截断。")
        remaining -= len(block)
        authentication.update(block)
        digest.update(block)
    tag = source.read(32)
    if len(tag) != 32 or not hmac.compare_digest(authentication.digest(), tag):
        raise ValueError("备份认证失败，密钥不符或文件已损坏。")
    digest.update(tag)
    return keys, iv, length, header, tag, {"encrypted_bytes": size, "sha256": digest.hexdigest()}


def decrypt_file(source, target_path, password):
    keys, iv, length, header, tag, metadata = authenticate_file(source, password)
    source.seek(HEADER.size)
    second_authentication = hmac.new(keys[32:], header, "sha256")
    with target_path.open("xb") as output:
        os.chmod(target_path, 0o600)
        with closing(crypt_chunks(source, keys[:32], iv, length, decrypt=True,
                                  on_input=second_authentication.update)) as chunks:
            for block in chunks:
                output.write(block)
        if not hmac.compare_digest(second_authentication.digest(), tag):
            raise ValueError("备份文件在还原期间发生变化。")
        output.flush()
    return metadata


def process_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def cleanup_workspaces(data_dir):
    """Remove only marked, unlocked workspaces belonging to a terminated process."""
    data_dir = assert_local_data_dir(data_dir)
    directory = data_dir / "backup-runtime"
    if not directory.is_dir():
        return
    for path in directory.glob(WORKSPACE_PREFIX + "*"):
        if path.is_symlink() or not path.is_dir():
            continue
        owner_path, lock_path = path / "owner.json", path / "active.lock"
        if owner_path.is_symlink() or lock_path.is_symlink():
            continue
        owner = read_state(owner_path)
        pid = owner.get("pid")
        if owner.get("kind") != WORKSPACE_KIND or type(pid) is not int or not 1 < pid <= 2_147_483_647 or process_alive(pid):
            continue
        try:
            descriptor = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "r+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(path)
        except (FileNotFoundError, BlockingIOError):
            continue


@contextmanager
def private_workspace(data_dir):
    data_dir = assert_local_data_dir(data_dir)
    directory = data_dir / "backup-runtime"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    cleanup_workspaces(data_dir)
    with tempfile.TemporaryDirectory(prefix=WORKSPACE_PREFIX, dir=directory) as name:
        path = Path(name)
        with (path / "active.lock").open("x+") as lock:
            os.chmod(path / "active.lock", 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            write_json(path / "owner.json", {"kind": WORKSPACE_KIND, "pid": os.getpid()})
            yield path



def database_counts(connection):
    counts = {}
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ("documents", "photos", "members", "accounts", "background_jobs", "upload_items",
                  "insurance_policies", "pdf_sources", "document_attachments", "confirmed_ai_reviews"):
        if table in tables:
            counts[table] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    if "photos" in tables:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(photos)")}
        for column in ("original", "preview", "thumbnail", "thumb"):
            if column in columns:
                counts["photo_" + column + "_bytes"] = connection.execute(
                    f"SELECT COALESCE(SUM(length({column})), 0) FROM photos").fetchone()[0]
    if "upload_items" in tables:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(upload_items)")}
        if "original" in columns:
            counts["upload_original_bytes"] = connection.execute(
                "SELECT COALESCE(SUM(length(original)), 0) FROM upload_items").fetchone()[0]
    if "pdf_sources" in tables:
        counts["pdf_original_bytes"] = connection.execute(
            "SELECT COALESCE(SUM(length(original)), 0) FROM pdf_sources").fetchone()[0]
    if "document_attachments" in tables:
        counts["attachment_original_bytes"] = connection.execute(
            "SELECT COALESCE(SUM(length(original)), 0) FROM document_attachments").fetchone()[0]
    return counts


def check_database(connection):
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("备份数据库完整性校验失败。")
    if connection.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("备份数据库关联校验失败。")
    return database_counts(connection)


def snapshot_file(db_path, target_path):
    address = "file:" + quote(str(db_path.resolve()), safe="/") + "?mode=ro"
    with target_path.open("xb"):
        os.chmod(target_path, 0o600)
    with closing(sqlite3.connect(address, uri=True, timeout=30)) as source:
        with closing(sqlite3.connect(target_path)) as snapshot:
            source.backup(snapshot, pages=512, sleep=0.05)
            snapshot.execute("PRAGMA journal_mode=DELETE")
            return check_database(snapshot)


def verify_backup(path, password=None, data_dir=None, *, validate_schema=False):
    path = Path(path)
    if data_dir is None:
        data_dir = path.parent.parent if path.parent.name == "backups" else DATA
    data_dir = assert_local_data_dir(data_dir)
    password = keychain_password(data_dir) if password is None else _key_bytes(password)
    with private_workspace(data_dir) as directory:
        restored_path = directory / "restore.sqlite3"
        with path.open("rb") as encrypted:
            metadata = decrypt_file(encrypted, restored_path, password)
        address = "file:" + quote(str(restored_path), safe="/") + "?mode=ro"
        with closing(sqlite3.connect(address, uri=True)) as restored:
            counts = check_database(restored)
            if validate_schema:
                validate_restore_schema(restored)
    return {"verified": True, "counts": counts, **metadata}


def _create_backup(data_dir, password, keep):
    """Publish only an authenticated, restore-verified encrypted snapshot."""
    db_path = data_dir / "family.sqlite3"
    if not db_path.is_file():
        raise FileNotFoundError("尚未建立档案数据库。")
    backup_dir = data_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    password = keychain_password(data_dir) if password is None else _key_bytes(password)
    stamp = datetime.now(SHANGHAI).strftime("%Y%m%d-%H%M%S")
    filename = "family-v1-" + stamp + "-" + secrets.token_hex(3) + ".fhb"
    target = backup_dir / filename
    temporary = backup_dir / ("." + filename + ".tmp")
    try:
        with private_workspace(data_dir) as directory:
            if shutil.disk_usage(directory).free < db_path.stat().st_size * 3 + 64 * 1024 * 1024:
                raise RuntimeError("可用磁盘空间不足，暂未创建新的备份。")
            snapshot = directory / "snapshot.sqlite3"
            expected = snapshot_file(db_path, snapshot)
            encrypt_file(snapshot, temporary, password)
            verified = verify_backup(temporary, password, data_dir)
            if verified["counts"] != expected:
                raise ValueError("备份还原后的记录或照片字节数不一致。")
            temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    snapshots = sorted((file for file in backup_dir.glob("family-v1-*.fhb")
                        if file.is_file() and not file.is_symlink()),
                       key=lambda file: (file.stat().st_mtime_ns, file.name), reverse=True)
    for old in snapshots[max(1, int(keep)):]:
        old.unlink()
    return {**verified, "file": target.name, "day": datetime.now(SHANGHAI).date().isoformat(),
            "created_at": datetime.now(SHANGHAI).isoformat()}


def backup_database(data_dir=DATA, password=None, keep=KEEP_DAYS):
    """Serialize automatic and manual backups, including retention changes."""
    data_dir = assert_local_data_dir(data_dir)
    started = time.monotonic()
    diagnostics.event(data_dir, 'backup', status='started', service='backup')
    try:
        directory = data_dir / "backups"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (directory / ".backup.lock").open("a+") as lock:
            os.chmod(directory / ".backup.lock", 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = _create_backup(data_dir, password, keep)
    except Exception as error:
        diagnostics.exception(data_dir, 'backup', error, status='error', service='backup',
                              duration_ms=int((time.monotonic() - started) * 1000))
        raise
    diagnostics.event(data_dir, 'backup', status='success', service='backup',
                      duration_ms=int((time.monotonic() - started) * 1000))
    return result




def validate_restore_schema(db):
    """Reject non-archive databases and executable schema objects before restore."""
    required = {
        "settings": {"key", "value"},
        "members": {"id", "name"},
        "accounts": {"id", "member_id", "username", "password_hash", "admin", "auth_version"},
        "documents": {"id", "member_id", "uploader", "confirmed_at", "kind", "doc_date", "title"},
        "photos": {"id", "document_id", "original", "preview", "sha", "filename", "ext"},
    }
    for table, columns in required.items():
        row = db.execute("SELECT type FROM sqlite_master WHERE name=?", (table,)).fetchone()
        if row is None or row[0] != "table":
            raise ValueError("备份不是受支持的家庭健康档案数据库。")
        actual = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if not columns <= actual:
            raise ValueError("备份数据库字段不完整或版本不兼容。")
    # Views and triggers can execute SQL later during normal application writes.
    # Only the app's own fixed cleanup trigger is permitted in an imported file.
    expected_trigger = """CREATE TRIGGER remove_unused_pdf AFTER DELETE ON photos
                      WHEN OLD.pdf_sha IS NOT NULL
                      BEGIN DELETE FROM pdf_sources WHERE digest=OLD.pdf_sha
                            AND NOT EXISTS (SELECT 1 FROM photos WHERE pdf_sha=OLD.pdf_sha); END"""
    normalize = lambda sql: " ".join((sql or "").lower().split()).replace("if not exists ", "")
    for kind, name, sql in db.execute("SELECT type,name,sql FROM sqlite_master WHERE type IN ('trigger','view')"):
        if kind != "trigger" or name != "remove_unused_pdf" or normalize(sql) != normalize(expected_trigger):
            raise ValueError("备份含不受支持的视图或触发器，拒绝恢复。")
    if not db.execute("SELECT 1 FROM accounts WHERE admin=1 LIMIT 1").fetchone():
        raise ValueError("备份中没有可登录的管理员账号。")


def _prepare_restored_settings(db, minimum_auth_version=0):
    """Keep archive contents; require fresh consent for this Mac's integrations."""
    from archive_review import SCHEMA as archive_review_schema

    # Restore stages a validated copy while the app is running. The existing
    # process cannot rely on startup initialization for a pre-review backup.
    db.executescript(archive_review_schema)
    disabled = {
        "ai_config": {"provider": "off", "consent": False},
        "cloud_config": {"provider": "off", "root": "", "delete_original": True, "sync_pdf": False},
        "remote_config": {"enabled": False},
        "outside_config": {"enabled": False, "method": "off"},
        "backup_config": {"enabled": False},
    }
    with db:
        # Phase-one archives predate inbox assignment. Migrate the decrypted
        # staging database before publishing it to the already-running app.
        columns = {row[1] for row in db.execute("PRAGMA table_info(documents)")}
        if "assignment_pending" not in columns:
            db.execute("ALTER TABLE documents ADD COLUMN assignment_pending INTEGER NOT NULL DEFAULT 0")
        for key, value in disabled.items():
            db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                       (key, json.dumps(value)))
        db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('session_secret',?)",
                   (secrets.token_hex(32),))
        db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('setup_step','done')")
        db.execute("DELETE FROM settings WHERE key IN ('setup_code','backup_pending_key')")
        db.execute("INSERT OR REPLACE INTO settings VALUES ('lan_enabled','0')")
        source_version = db.execute("SELECT COALESCE(MAX(auth_version),0) FROM accounts").fetchone()[0]
        version = max(minimum_auth_version, source_version) + 1
        if not 0 < version < 2 ** 63:
            raise ValueError("备份账号版本不受支持，无法安全撤销旧会话。")
        db.execute("UPDATE accounts SET auth_version=?", (version,))
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "remote_devices" in tables:
            db.execute("DELETE FROM remote_devices")
        if "login_attempts" in tables:
            db.execute("DELETE FROM login_attempts")
        if "background_jobs" in tables:
            # Never replay a saved cloud/AI operation on another Mac. Originals
            # remain in upload_items, and users can review/retry explicitly.
            db.execute("""UPDATE background_jobs SET state='failed',owner='',lease_until=0,
                          error='从备份恢复后请核对并手动重试。' WHERE state IN ('queued','running')""")


def restore_backup(path, password, data_dir=DATA, *, current_password=None):
    """Authenticate, validate, snapshot current contents, then atomically restore.

    The caller closes all of its SQLite connections before invoking this method.
    Every other database user must hold data_access's shared gate. The exclusive
    gate below drains readers/workers and prevents writes across the safety backup
    and the SQLite online-backup transaction; the live DB file is never replaced.
    Machine-specific integrations remain disabled until configured again.
    """
    path, data_dir = Path(path), assert_local_data_dir(data_dir)
    password = _key_bytes(password)
    with data_access(data_dir, exclusive=True), private_workspace(data_dir) as directory:
        restored_path = directory / "restore.sqlite3"
        with path.open("rb") as encrypted:
            metadata = decrypt_file(encrypted, restored_path, password)
        with closing(sqlite3.connect(restored_path, timeout=30)) as source:
            source.execute("PRAGMA trusted_schema=OFF")
            counts = check_database(source)
            validate_restore_schema(source)
            destination = data_dir / "family.sqlite3"
            current_version = 0
            if destination.is_file():
                with closing(sqlite3.connect(destination, timeout=30)) as current:
                    current_version = current.execute("SELECT COALESCE(MAX(auth_version),0) FROM accounts").fetchone()[0]
            _prepare_restored_settings(source, current_version)
            check_database(source)
            previous = None
            rollback_key_source = "provided"
            if destination.is_file():
                if current_password is None:
                    try:
                        current_password = load_recovery_key(data_dir)
                        rollback_key_source = "keychain"
                    except ValueError:
                        # On a fresh installation, the user already supplied and
                        # possesses this recovery key. No invisible key is made.
                        current_password = password
                        rollback_key_source = "recovery_key"
                previous = backup_database(data_dir, password=current_password)
            # These local receipts describe the previous database generation.
            # Reset before publishing the restored DB so a reset failure cannot
            # leave a successful restore using stale cloud/job associations.
            journal_dir = data_dir / "cloud-sync"
            if journal_dir.is_symlink():
                raise ValueError("本机同步记录目录不能是符号链接。")
            if journal_dir.exists():
                write_json(journal_dir / "inbox.json", {"files": {}})
            write_json(data_dir / "sync-state.json", {})
            with closing(sqlite3.connect(destination, timeout=30)) as target:
                source.backup(target, pages=512, sleep=0.05)
                check_database(target)
        return {"verified": True, "restored": True, "counts": counts,
                "pre_restore_backup": previous["file"] if previous else None,
                "pre_restore_key_source": rollback_key_source if previous else None,
                "sha256": metadata["sha256"], "integrations_disabled": True}
