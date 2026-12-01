"""One-time pairing and revocable browser access for the family HTTPS entry."""

import hashlib
import re
import secrets
import time


DEVICE_COOKIE = "__Host-family-device"
# __Host- cookies require Secure; LAN HTTP needs its own host-only cookie name.
LAN_DEVICE_COOKIE = "family-lan-device"
INVITE_TTL = 30 * 60
DEVICE_TTL = 180 * 24 * 60 * 60
SCHEMA = """
CREATE TABLE IF NOT EXISTS remote_devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    invite_hash TEXT UNIQUE,
    device_hash TEXT UNIQUE,
    expires_at INTEGER NOT NULL
);
"""


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new_invite(db, label):
    if not 1 <= len(label.strip()) <= 40:
        raise ValueError("设备名称应为 1–40 字。")
    code = secrets.token_hex(8).upper()
    with db:
        db.execute("DELETE FROM remote_devices WHERE expires_at <= ?", (int(time.time()),))
        db.execute("INSERT INTO remote_devices (label, invite_hash, expires_at) VALUES (?, ?, ?)",
                   (label.strip(), digest(code), int(time.time()) + INVITE_TTL))
    return "-".join(code[index:index + 4] for index in range(0, len(code), 4))


def pair_device(db, code):
    code = code.strip().replace("-", "").upper()
    if not re.fullmatch(r"[A-F0-9]{16}", code):
        return None
    token = secrets.token_urlsafe(32)
    stamp = int(time.time())
    with db:
        result = db.execute("""
            UPDATE remote_devices SET invite_hash = NULL, device_hash = ?, expires_at = ?
            WHERE invite_hash = ? AND expires_at > ?
        """, (digest(token), stamp + DEVICE_TTL, digest(code), stamp))
    return token if result.rowcount == 1 else None


def paired(db, token):
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{43}", token) and db.execute("""
        SELECT 1 FROM remote_devices WHERE device_hash = ? AND expires_at > ?
    """, (digest(token), int(time.time()))).fetchone())


def renew_device(db, token):
    """Renew an active device only after its account session was authenticated."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return False
    stamp = int(time.time())
    current = db.execute("SELECT expires_at FROM remote_devices WHERE device_hash=?",
                         (digest(token),)).fetchone()
    if not current or not stamp < current["expires_at"] < stamp + DEVICE_TTL // 2:
        return False
    with db:
        renewed = db.execute("""UPDATE remote_devices SET expires_at=?
                                WHERE device_hash=? AND expires_at>? AND expires_at<?""",
                             (stamp + DEVICE_TTL, digest(token), stamp, stamp + DEVICE_TTL // 2))
    return renewed.rowcount == 1


def manage_devices(db, action, label=None, device_id=None):
    if action == "invite":
        print(f"设备配对码（30 分钟内一次有效）  {new_invite(db, label)}")
    elif action == "revoke":
        with db:
            result = db.execute("DELETE FROM remote_devices WHERE id = ?", (device_id,))
        print("设备授权已撤销。" if result.rowcount else "未找到此设备。")
    else:
        for row in db.execute("""
            SELECT id, label, expires_at, device_hash IS NOT NULL AS paired FROM remote_devices
            WHERE expires_at > ? ORDER BY id
        """, (int(time.time()),)):
            status = "已配对" if row["paired"] else "待配对"
            expires = time.strftime("%Y-%m-%d", time.localtime(row["expires_at"]))
            print(f"{row['id']:>4}  {row['label']}  {status}  有效至 {expires}")
