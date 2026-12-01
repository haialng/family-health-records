"""Cloud folders carry ciphertext backups, inbox media and opt-in cleartext PDFs.

The live SQLite database must NEVER live in a cloud-synchronised folder. All
scanner bookkeeping is local; a queued file stays in the inbox until its durable
upload job has completed. The callback must be idempotent (use the content hash).
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import struct
import subprocess

FOLDER_NAME = "家庭健康档案"
SUBDIRECTORIES = {"backup": "备份", "inbox": "收件箱", "summaries": "复诊汇总"}
MEDIA_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".pdf"}
MAX_INBOX_BYTES = 512 * 1024 * 1024
DATALESS_FLAG = getattr(stat, "UF_DATALESS", 0x40000000)
BACKUP_HEADER = struct.Struct(">8sI16s16sQ")


def _inside(path, parent):
    return path == parent or parent in path.parents


def detect_locations(home=None):
    """Discover roots only; this does not create folders or hydrate user files."""
    home = Path.home() if home is None else Path(home)
    icloud = home / "Library/Mobile Documents/com~apple~CloudDocs"
    storage = home / "Library/CloudStorage"
    roots = sorted(str(path.resolve()) for path in storage.glob("OneDrive-*") if path.is_dir())
    return {
        "icloud": {"available": icloud.is_dir(), "root": str(icloud.resolve()),
                   "reason": "" if icloud.is_dir() else "未检测到 iCloud 云盘，请先在系统设置中登录并开启云盘。",
                   "tutorial": "/cloud-sync-help#icloud"},
        "onedrive": {"available": bool(roots), "roots": roots,
                     "reason": "" if roots else "未检测到 OneDrive 同步文件夹，请先安装、登录并完成客户端设置。",
                     "tutorial": "/cloud-sync-help#onedrive"},
    }


def assert_local_data_dir(data_dir, *, home=None):
    """Refuse known cloud roots even when the selected destination is elsewhere."""
    data = Path(data_dir).expanduser().resolve()
    home = (Path.home() if home is None else Path(home)).resolve()
    known = [(home / 'Library/Mobile Documents/com~apple~CloudDocs').resolve(),
             (home / 'Library/CloudStorage').resolve()]
    if any(_inside(data, root) for root in known):
        raise ValueError("数据库必须保存在本机非云盘目录，请先移动本机数据目录。")
    return data


def _safe_root(root, data_dir, *, home=None):
    raw = Path(root).expanduser()
    if not raw.is_absolute():
        raise ValueError("请选择绝对路径的同步文件夹。")
    if raw.is_symlink():
        raise ValueError("同步位置不能是符号链接。")
    resolved = raw.resolve()
    data = assert_local_data_dir(data_dir, home=home)
    if _inside(data, resolved) or _inside(resolved, data):
        raise ValueError("云同步文件夹与本机数据库目录不能互相包含。")
    if resolved.exists() and not resolved.is_dir():
        raise ValueError("同步位置不是文件夹。")
    return resolved


def resolve_sync_root(provider, data_dir, *, home=None, onedrive_root=None,
                      custom_path=None, folder_name=FOLDER_NAME):
    if provider in {"off", "none"}:
        return None
    if not isinstance(folder_name, str) or folder_name in ("", ".", "..") or any(c in folder_name for c in ("/", "\\", "\0")):
        raise ValueError("云盘子文件夹名称无效。")
    locations = detect_locations(home)
    if provider == "icloud":
        if not locations[provider]["available"]:
            raise ValueError(locations[provider]["reason"])
        root = Path(locations[provider]["root"]) / folder_name
    elif provider == "onedrive":
        choices = locations[provider]["roots"]
        if not choices:
            raise ValueError(locations[provider]["reason"])
        selected = str(Path(onedrive_root).expanduser().resolve()) if onedrive_root else ""
        if not selected and len(choices) == 1:
            selected = choices[0]
        if selected not in choices:
            raise ValueError("请选择一个已检测到的 OneDrive 账号文件夹。")
        root = Path(selected) / folder_name
    elif provider == "custom":
        if not custom_path:
            raise ValueError("请选择自定义同步文件夹。")
        root = Path(custom_path).expanduser()
    else:
        raise ValueError("未知的云同步方式。")
    return _safe_root(root, data_dir, home=home)


def prepare_sync_root(root, data_dir, *, home=None):
    root = _safe_root(root, data_dir, home=home)
    root.mkdir(parents=True, exist_ok=True)
    result = {}
    for name, folder in SUBDIRECTORIES.items():
        path = root / folder
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError("云盘子目录无效，请移除同名文件或符号链接。")
        path.mkdir(exist_ok=True)
        if path.resolve().parent != root:
            raise ValueError("云盘子目录超出同步位置。")
        result[name] = path
    return result


def _encrypted_header(path):
    with path.open("rb") as source:
        header = source.read(BACKUP_HEADER.size)
        size = os.fstat(source.fileno()).st_size
    if len(header) != BACKUP_HEADER.size:
        raise ValueError("仅能同步已校验的加密备份文件。")
    magic, rounds, _salt, _iv, length = BACKUP_HEADER.unpack(header)
    if (magic != b"FHBAK1\r\n" or not 100_000 <= rounds <= 2_000_000 or length < 16
            or length % 16 or size != BACKUP_HEADER.size + length + 32):
        raise ValueError("仅能同步已校验的加密备份文件。")


def copy_encrypted_backup(source, root, data_dir, keep=7):
    """Only already encrypted .fhb bytes ever enter the cloud directory.

    The short-lived staging file is also ciphertext; it is removed on any error.
    No database, key, local journal or plaintext temporary file is copied.
    """
    source = Path(source)
    if source.is_symlink() or source.suffix.lower() != ".fhb" or not source.is_file():
        raise ValueError("仅能同步加密 .fhb 备份。")
    _encrypted_header(source)
    directory = prepare_sync_root(root, data_dir)["backup"]
    target = directory / source.name
    if target.is_symlink():
        raise ValueError("云盘备份目标不能是符号链接。")
    temporary = directory / ("." + source.name + "." + secrets.token_hex(8) + ".fhb")
    try:
        with source.open("rb") as input_file, temporary.open("xb") as output:
            os.chmod(temporary, 0o600)
            shutil.copyfileobj(input_file, output, 1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
        _encrypted_header(temporary)
        if _digest(source) != _digest(temporary):
            raise ValueError("云盘备份复制校验失败。")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    # Do not remove unrelated files or follow symlinks in a user-owned folder.
    snapshots = sorted((p for p in directory.glob("family-v1-*.fhb") if p.is_file() and not p.is_symlink()),
                       key=lambda p: (p == target, p.stat().st_mtime_ns, p.name), reverse=True)
    for old in snapshots[max(1, int(keep)):]:
        if old != target:
            old.unlink()
    return target


def _digest(path):
    digest = hashlib.sha256()
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def is_placeholder(path, info=None):
    info = path.stat(follow_symlinks=False) if info is None else info
    return path.name.lower().endswith(".icloud") or bool(getattr(info, "st_flags", 0) & DATALESS_FLAG)


def request_download(path):
    """Ask the system provider to hydrate without exposing contents or blocking forever."""
    try:
        if path.name.lower().endswith(".icloud"):
            subprocess.run(["/usr/bin/brctl", "download", str(path)], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        else:
            # FileProvider-backed iCloud / OneDrive files hydrate on a bounded read.
            subprocess.run(["/usr/bin/head", "-c", "1", str(path)], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _fingerprint(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


@contextmanager
def _journal(data_dir):
    directory = Path(data_dir) / "cloud-sync"
    if directory.is_symlink():
        raise ValueError("本机同步记录目录不能是符号链接。")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path, state_path = directory / "inbox.lock", directory / "inbox.json"
    if lock_path.is_symlink() or state_path.is_symlink():
        raise ValueError("本机同步记录不能是符号链接。")
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if state_path.exists():
            try:
                state = json.loads(state_path.read_text())
                if not isinstance(state, dict) or not isinstance(state.get("files"), dict):
                    raise ValueError()
            except (OSError, ValueError):
                # Do not silently forget receipts and enqueue the same files again.
                raise ValueError("本机收件箱同步记录无法读取，原文件均已保留。") from None
        else:
            state = {"files": {}}
        def save():
            temporary = directory / (".inbox-" + secrets.token_hex(8))
            try:
                with temporary.open("x", encoding="utf-8") as output:
                    os.chmod(temporary, 0o600)
                    json.dump(state, output, ensure_ascii=False)
                    output.flush()
                    os.fsync(output.fileno())
                temporary.replace(state_path)
            finally:
                temporary.unlink(missing_ok=True)
        yield state, save
        save()


def _files(inbox):
    for directory, dirs, names in os.walk(inbox, followlinks=False):
        current = Path(directory)
        dirs[:] = sorted(name for name in dirs if name != "已导入" and not name.startswith(".")
                         and not (current / name).is_symlink())
        for name in sorted(names):
            path = current / name
            if path.is_symlink() or (name.startswith(".") and not name.lower().endswith(".icloud")):
                continue
            hydrated_name = name[:-7] if name.lower().endswith(".icloud") else name
            if Path(hydrated_name).suffix.lower() in MEDIA_EXTENSIONS:
                yield path


def _dispose(path, inbox, delete_original):
    if delete_original:
        path.unlink()
        return
    relative = path.relative_to(inbox)
    directory = inbox / "已导入"
    if directory.is_symlink():
        raise ValueError("已导入目录不能是符号链接。")
    directory.mkdir(exist_ok=True)
    # Keep family subfolders, checking each component instead of following links.
    for part in relative.parts[:-1]:
        directory = directory / part
        if directory.is_symlink():
            raise ValueError("已导入子目录不能是符号链接。")
        directory.mkdir(exist_ok=True)
    target = directory / relative.name
    if target.exists() or target.is_symlink():
        target = directory / (path.stem + "-" + secrets.token_hex(8) + path.suffix)
    path.rename(target)


def scan_inbox(data_dir, root, member_names, enqueue, *, delete_original=True, receipt_status=None):
    """Run one scan. Two unchanged observations are required before enqueueing.

    enqueue(path, member_name_or_None) must durably save the original and return
    an idempotent receipt/job id. receipt_status(id) returns done, failed or
    pending; failed jobs retain the source and may be retried in the upload UI.
    Error strings are deliberately generic and never contain exception details.
    """
    inbox = prepare_sync_root(root, data_dir)["inbox"]
    result = {"imported": [], "pending": [], "errors": []}
    known_members = set(member_names)
    with _journal(data_dir) as (state, save):
        files = state["files"]
        prefix = str(inbox.resolve()) + "\0"
        seen = set()
        for path in _files(inbox):
            relative = path.relative_to(inbox)
            label = str(relative)
            key = prefix + label
            seen.add(key)
            try:
                # Recheck ancestry because a sync client may replace directories
                # between os.walk and this observation. Never traverse a link.
                ancestor = path.parent
                while ancestor != inbox:
                    if ancestor.is_symlink():
                        raise ValueError("收件箱目录已变为符号链接。")
                    ancestor = ancestor.parent
                if not _inside(path.resolve(), inbox.resolve()):
                    raise ValueError("收件箱文件超出同步位置。")
                info = path.stat(follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    continue
                if is_placeholder(path, info):
                    request_download(path)
                    files.pop(key, None)
                    result["pending"].append(label + "：正在等待云盘下载。")
                    continue
                if not 0 < info.st_size <= MAX_INBOX_BYTES:
                    result["errors"].append(label + "：文件为空或超过收件箱大小限制，原文件已保留。")
                    continue
                fingerprint = _fingerprint(info)
                previous = files.get(key, {})
                if previous.get("fingerprint") != fingerprint:
                    files[key] = {"fingerprint": fingerprint}
                    result["pending"].append(label + "：等待文件大小稳定。")
                    continue
                receipt = previous.get("receipt")
                if not receipt:
                    digest = _digest(path)
                    if _fingerprint(path.stat(follow_symlinks=False)) != fingerprint:
                        files.pop(key, None)
                        result["pending"].append(label + "：文件仍在同步。")
                        continue
                    owner = relative.parts[0] if len(relative.parts) > 1 and relative.parts[0] in known_members else None
                    receipt = enqueue(path, owner)
                    if not receipt:
                        raise ValueError("未收到持久化回执。")
                    previous = {"fingerprint": fingerprint, "sha256": digest, "receipt": str(receipt)}
                    files[key] = previous
                    # Persist before any destructive source operation. A process
                    # crash before this checkpoint is handled by callback dedup.
                    save()
                status = receipt_status(receipt) if receipt_status else "done"
                if status == "missing":
                    files[key] = {"fingerprint": fingerprint}
                    save()
                    result["pending"].append(label + "：原导入记录已移除或归属改变，等待重新导入。")
                    continue
                if status == "failed":
                    result["errors"].append(label + "：导入处理失败，原文件已保留，请在上传任务中重试。")
                    continue
                if status != "done":
                    result["pending"].append(label + "：已进入上传队列，等待识别完成。")
                    continue
                if (path.is_symlink() or _fingerprint(path.stat(follow_symlinks=False)) != fingerprint
                        or _digest(path) != previous["sha256"]):
                    files.pop(key, None)
                    result["pending"].append(label + "：文件已更新，等待下次扫描。")
                    continue
                _dispose(path, inbox, delete_original)
                files.pop(key, None)
                save()
                result["imported"].append(label)
            except Exception:
                result["errors"].append(label + "：导入或整理文件失败，原文件已保留，请重试。")
        # Remove stale observations only for this root; receipts for extant files
        # survive service restarts and cleanup failures.
        for key in list(files):
            if key.startswith(prefix) and key not in seen:
                files.pop(key, None)
    return result
