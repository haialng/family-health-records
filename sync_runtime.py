"""App-owned daily backups and minute inbox scans; no system service installation.

The live SQLite database ALWAYS stays local. A cloud folder receives only encrypted
.fhb backups, incoming originals and explicitly enabled plaintext care-summary PDFs.
"""
from contextlib import closing
from datetime import datetime
import fcntl
import hashlib
import json
from pathlib import Path
from threading import Event, Lock, Thread

import background_jobs as jobs
import backup
import cloud_sync
import diagnostics

_registry = {}
_registry_lock = Lock()


def config(db, key, default=None):
    row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    try:
        value = json.loads(row[0]) if row else None
        return value if isinstance(value, dict) else (default or {})
    except (ValueError, TypeError):
        return default or {}


def status(data_dir):
    return backup.read_state(Path(data_dir) / 'sync-state.json')



def _durable_original(db, job, *, match_assignment=True):
    """A done job is a receipt only while its original still exists in that archive."""
    payload = json.loads(job['payload'])
    digest = payload.get('source_sha256') or job['work_key'].rsplit(':', 1)[-1]
    return db.execute("""SELECT 1 FROM photos p JOIN documents d ON d.id=p.document_id
                         WHERE (?=0 OR (d.member_id=? AND d.assignment_pending=?))
                         AND ((p.sha=? AND length(p.original)>0) OR
                              (p.pdf_sha=? AND EXISTS (SELECT 1 FROM pdf_sources s WHERE s.digest=p.pdf_sha AND length(s.original)>0)))
                         LIMIT 1""", (int(match_assignment), payload['member_id'], int(bool(payload.get('assignment_pending'))), digest, digest)).fetchone() is not None

def queue_inbox(db_path, source, member_name):
    """Commit original bytes before giving the scanner a durable receipt."""
    source = Path(source)
    before = source.stat()
    if before.st_size > 32 * 1024 * 1024:
        raise ValueError('收件箱文件超过 32 MB，请在上传页分批处理。')
    raw = source.read_bytes()
    after = source.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
        raise ValueError('文件仍在同步，稍后重试。')
    digest = hashlib.sha256(raw).hexdigest()
    with closing(jobs.connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        admin = db.execute('SELECT id,member_id FROM accounts WHERE admin=1 ORDER BY id LIMIT 1').fetchone()
        if not admin:
            raise ValueError('请先建立家庭管理员，再导入收件箱。')
        person = db.execute('SELECT id FROM members WHERE name=?', (member_name,)).fetchone() if member_name else None
        member_id = person['id'] if person else admin['member_id']
        pending = person is None
        key = 'cloud-upload:' + str(member_id) + ':' + str(int(pending)) + ':' + digest
        previous = db.execute('SELECT * FROM background_jobs WHERE work_key=? ORDER BY created_at DESC LIMIT 1', (key,)).fetchone()
        if previous and (previous['state'] != 'done' or _durable_original(db, previous)):
            return previous['id']
        payload = {'member_id': member_id, 'uploader': admin['id'], 'use_ai': config(db, 'ai_config').get('provider', 'off') != 'off',
                   'policy_hint': False, 'assignment_pending': pending, 'cloud_source': True, 'source_sha256': digest}
        identifier, created = jobs.enqueue(db, 'upload', key, payload)
        if created:
            db.execute('INSERT INTO upload_items(job_id,position,filename,original,sha) VALUES (?,0,?,?,?)',
                       (identifier, source.name, raw, digest))
        return identifier


def receipt_status(db_path, identifier):
    with closing(jobs.connect(db_path)) as db:
        row = db.execute('SELECT * FROM background_jobs WHERE id=?', (identifier,)).fetchone()
        if not row or (row['state'] == 'done' and not _durable_original(db, row, match_assignment=False)):
            return 'missing'
        return row['state']


def tick(data_dir, wake_jobs=lambda: None, *, force_backup=False):
    """One real scheduler iteration. Failures persist for the settings page."""
    data_dir = Path(data_dir)
    with (data_dir / '.sync.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if force_backup:
                raise ValueError('备份或同步正在处理中，请稍后重试立即备份。')
            return status(data_dir)
        with backup.data_access(data_dir):
            return _tick(data_dir, wake_jobs, force_backup=force_backup)


def _tick(data_dir, wake_jobs, *, force_backup=False):
    db_path = data_dir / 'family.sqlite3'
    with closing(jobs.connect(db_path)) as db:
        cloud = config(db, 'cloud_config', {'provider': 'off'})
        enabled = config(db, 'backup_config').get('enabled', False)
        names = [row[0] for row in db.execute('SELECT name FROM members')]
        fingerprint = hashlib.sha256(repr(([tuple(r) for r in db.execute('SELECT id,name FROM members ORDER BY id')],
                                          [tuple(r) for r in db.execute('SELECT id,member_id,updated_at FROM documents WHERE confirmed_at IS NOT NULL ORDER BY id')])).encode()).hexdigest()
    current = status(data_dir)
    current['checked_at'] = datetime.now().astimezone().isoformat()
    errors = []
    root = None
    if cloud.get('provider', 'off') not in {'off', 'none'}:
        try:
            if not cloud.get('root') or not Path(cloud['root']).is_absolute():
                raise ValueError('同步位置未设置。')
            root = Path(cloud['root'])
            cloud_sync.prepare_sync_root(root, data_dir)
        except Exception as error:
            diagnostics.exception(data_dir, 'cloud_sync', error, status='error', service='sync')
            errors.append('云同步位置不可用，请检查云盘客户端和文件夹权限。')
            root = None
    today = datetime.now().astimezone().date().isoformat()
    if force_backup and not enabled:
        raise ValueError('请先生成并保存恢复密钥，开启备份。')
    if enabled and (force_backup or current.get('backup_day') != today or
                    not (data_dir / 'backups' / current.get('backup', {}).get('file', 'missing')).is_file()):
        try:
            result = backup.backup_database(data_dir)
            current.update(backup=result, backup_day=today, backup_time=datetime.now().astimezone().isoformat())
        except Exception as error:
            diagnostics.exception(data_dir, 'backup', error, status='error', service='backup')
            errors.append('本机加密备份失败，请检查钥匙串授权和磁盘空间。')
    if root and enabled and current.get('backup', {}).get('file'):
        try:
            source = data_dir / 'backups' / current['backup']['file']
            # Copy only verified encrypted bytes; never place SQLite or plaintext workspaces in cloud storage.
            target = root / '备份' / source.name
            if target.is_symlink() or not target.is_file() or cloud_sync._digest(target) != current['backup']['sha256']:
                cloud_sync.copy_encrypted_backup(source, root, data_dir)
            current['cloud_backup'] = source.name
        except Exception as error:
            diagnostics.exception(data_dir, 'cloud_backup', error, status='error', service='sync')
            errors.append('云盘备份复制失败，本机备份仍保留，下一次扫描会重试。')
    if root:
        try:
            result = cloud_sync.scan_inbox(data_dir, root, names,
                lambda source, member: queue_inbox(db_path, source, member),
                delete_original=cloud.get('delete_original', True),
                receipt_status=lambda identifier: receipt_status(db_path, identifier))
            current['inbox'] = result
            wake_jobs()
        except Exception as error:
            diagnostics.exception(data_dir, 'inbox_scan', error, status='error', service='sync')
            errors.append('收件箱扫描未完成，原文件仍保留，请稍后重试。')
        if cloud.get('sync_pdf') and current.get('pdf_fingerprint') != fingerprint + str(root):
            try:
                from care_pdf import export_care_summaries
                current['pdf'] = export_care_summaries(db_path, root / '复诊汇总')
                current['pdf_fingerprint'] = fingerprint + str(root)
            except Exception as error:
                diagnostics.exception(data_dir, 'care_pdf', error, status='error', service='sync')
                errors.append('复诊汇总 PDF 导出失败，下一次扫描会重试。')
    current['errors'] = errors
    backup.write_json(data_dir / 'sync-state.json', current)
    return current


def start(data_dir, wake_jobs=lambda: None):
    """Run only while this app is open; recheck due backups on next launch."""
    directory = Path(data_dir).resolve()
    with _registry_lock:
        old = _registry.get(str(directory))
        if old and old[1].is_alive():
            old[0].set()
            return
        wake = Event()
        def serve():
            diagnostics.event(directory, 'background_service', status='started', service='sync')
            try:
                while (directory / 'family.sqlite3').is_file():
                    try:
                        tick(directory, wake_jobs)
                    except Exception as error:
                        diagnostics.exception(directory, 'background_service', error, status='error', service='sync')
                        # Per-operation errors are persisted; next minute retries startup races.
                    wake.wait(60)
                    wake.clear()
            finally:
                diagnostics.event(directory, 'background_service', status='stopped', service='sync')
                with _registry_lock:
                    _registry.pop(str(directory), None)
        thread = Thread(target=serve, daemon=True, name='family-cloud-sync')
        _registry[str(directory)] = (wake, thread)
        thread.start()


def wake(data_dir):
    with _registry_lock:
        entry = _registry.get(str(Path(data_dir).resolve()))
        if entry:
            entry[0].set()
