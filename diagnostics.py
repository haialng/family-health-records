"""Offline diagnostics. Only bounded, allowlisted metadata may leave this module.

Never log exception messages, source lines, requests, AI/OCR content or credentials.
Legacy/free-form lines are reduced to structural metadata, never copied verbatim.
"""
from __future__ import annotations
import atexit
import fcntl
import sqlite3
from collections import deque
from datetime import datetime, timedelta, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import re
import secrets
import stat
import sys
import threading
import traceback
import zipfile

MAX_LOG = 1024 * 1024
MAX_FILES = 5
TAIL_BYTES = 256 * 1024
MAX_CONFIG = 128 * 1024
ISSUES_URL = 'https://github.com/haialng/family-health-records/issues/new'
EVENTS = set('startup shutdown migration upgrade service_start service_stop service_error ai_detect ai_call ai_test ocr backup job uncaught_exception flask_exception diagnostics_export login startup_setting power'.split())
EVENTS.update('unhandled_exception application ai_detection background_service background_job cloud_sync cloud_backup inbox_scan care_pdf power_assertion remote_autostart remote_service tunnel maintenance remote_watchdog upgrade_prepare upgrade_rollback upgrade_migrate upgrade_commit'.split())
EVENTS.add('archive_review')
STATUSES = set('success error started stopped enabled disabled ready available installed not_installed not_logged_in auth_required timeout quota format_error blocked unknown pending unavailable skipped invalid failed cancelled running configured off cli_error unsafe_profile isolation_unavailable detected needs_test authenticated permission_denied missing'.split())
STATUSES.update('starting stopping'.split())
STATUSES.update('archive_applied archive_unreadable archive_source_changed archive_lease_lost archive_incomplete archive_retry archive_unassigned archive_disabled archive_no_work archive_review_failed'.split())
SERVICES = set('local remote tunnel startup backup sync power ai ocr app jobs desktop cloudflare tailscale codex claude antigravity codebuddy deepseek kimi custom ollama lmstudio off'.split())
SERVICES.update('database http maintenance upgrade'.split())
CONFIG_KEYS = {'ai_config', 'backup_config', 'cloud_config', 'outside_config', 'remote_config', 'lan_enabled', 'desktop_login_enabled', 'power_prevent_sleep', 'tutorial_offline_only', 'setup_step'}
CONFIG_FILES = ('desktop-login.json', 'desktop-version.json', 'remote-access/config.json', 'outside-access.json', 'power-state.json', 'sync-state.json', 'ai-prompt-settings.json')
PROVIDERS = SERVICES & set('off codex claude antigravity codebuddy deepseek kimi custom ollama lmstudio'.split())
_SECRET = re.compile(r'key|token|secret|password|cookie|credential|authorization|account', re.I)
_PRIVATE = re.compile(r'name|note|supplement|prompt|text|content|address|phone|patient|ocr|input|output|path|root|url|directory|profile|label|model|username', re.I)
_loggers = {}
_lock = threading.RLock()
_active = None
_hooks = False
_MODULES = {p.name for folder in (Path(__file__).parent, Path(__file__).parent / 'ai_providers') for p in folder.glob('*.py')}
_ERROR_TYPES = {'ValueError','TypeError','OSError','RuntimeError','TimeoutError','KeyError','AttributeError','IntegrityError','OperationalError','FileNotFoundError','PermissionError','JSONDecodeError','CalledProcessError','TimeoutExpired','ConnectionError','AssertionError','Exception','SystemExit','KeyboardInterrupt'}


class _PrivateHandler(RotatingFileHandler):
    def _open(self):
        directory = Path(self.baseFilename).parent
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(Path(self.baseFilename).name, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                         0o600, dir_fd=directory_fd)
        finally:
            os.close(directory_fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise ValueError('日志文件必须是普通文件。')
        os.fchmod(fd, 0o600)
        return os.fdopen(fd, self.mode, encoding=self.encoding, errors=self.errors)


def _members(directory):
    path = Path(directory) / 'family.sqlite3'
    if not path.is_file() or path.is_symlink():
        return ()
    try:
        with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=.2) as db:
            return tuple(row[0] for row in db.execute('SELECT name FROM members') if isinstance(row[0], str))
    except sqlite3.Error:
        return ()


def redact(value, members=()):
    """Defense in depth after schema projection; not a free-text privacy classifier."""
    value = str(value).replace(str(Path.home()), '~')
    value = re.sub(r'/(?:Users|home)/[^/\s"\']+', '~', value)
    for number, name in enumerate(sorted(set(members), key=len, reverse=True), 1):
        if name:
            value = value.replace(name, f'成员{number}')
    value = re.sub(r'(?i)(?:bearer\s+|sk-|ghp_|github_pat_)[A-Za-z0-9_.-]+', '[已打码]', value)
    value = re.sub(r'(?i)\b(?:token|api[_-]?key|password|cookie)\s*[:=]\s*[^\s,;]+', '[已打码]', value)
    value = re.sub(r'(?<!\d)\d{7,}[\dXx]*(?!\d)', '[长数字已打码]', value)
    value = re.sub(r'\b[A-Za-z0-9_+/=-]{32,}\b', '[疑似密钥已打码]', value)
    return value


def _safe_stack(exc):
    # No message, locals or source code, even for chained exceptions.
    return [{'file': Path(frame.filename).name if Path(frame.filename).name in _MODULES else '[程序]',
             'line': frame.lineno, 'function': '[函数]'}
            for frame in traceback.extract_tb(exc.__traceback__)[-24:]]


def _project(record):
    event_name = record.get('event')
    if not isinstance(event_name, str) or event_name not in EVENTS:
        return None
    result = {'event': event_name}
    stamp = record.get('time', '')
    try:
        result['time'] = datetime.fromisoformat(stamp).isoformat(timespec='seconds')
    except (ValueError, TypeError):
        result['time'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    for key in ('status', 'category'):
        if isinstance(record.get(key), str) and record[key] in STATUSES:
            result[key] = record[key]
    if isinstance(record.get('service'), str) and record['service'] in SERVICES:
        result['service'] = record['service']
    for key in ('duration_ms', 'port'):
        value = record.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= (65535 if key == 'port' else 86400000):
            result[key] = round(value, 2)
    for key in ('version', 'build'):
        if re.fullmatch(r'\d{1,3}(?:\.\d{1,3}){0,3}', str(record.get(key, ''))):
            result[key] = str(record[key])
    if record.get('mode') in ('app', 'source'):
        result['mode'] = record['mode']
    # Never trust a caller-provided traceback. exception() constructs these frames.
    return result


def configure(data_dir):
    global _active, _hooks
    if data_dir is None:
        return None
    if Path(data_dir).is_symlink():
        raise ValueError('日志目录不能是符号链接。')
    directory = Path(data_dir).resolve()
    with _lock:
        _active = directory
        existing = _loggers.get(str(directory))
        logs = directory / 'logs'
        if any(p.is_symlink() for p in (logs, directory)):
            raise ValueError('日志目录不能是符号链接。')
        logs.mkdir(parents=True, exist_ok=True, mode=0o700)
        logs.chmod(0o700)
        target = logs / 'app.log'
        candidates = [target, logs / '.write.lock'] + list(logs.glob('app.log.*'))
        if any(p.is_symlink() or (p.exists() and not stat.S_ISREG(p.stat().st_mode)) for p in candidates):
            raise ValueError('日志文件不能是符号链接。')
        if existing:
            return existing
        logger = logging.Logger('family-diagnostics', level=logging.INFO)
        handler = _PrivateHandler(target, maxBytes=MAX_LOG, backupCount=MAX_FILES - 1, encoding='utf-8', delay=True)
        handler.setFormatter(logging.Formatter('%(message)s'))
        logger.addHandler(handler)
        _loggers[str(directory)] = logger
        if not _hooks:
            sys.excepthook = _uncaught
            threading.excepthook = lambda args: _uncaught(args.exc_type, args.exc_value, args.exc_traceback)
            atexit.register(_exit)
            _hooks = True
        return logger


def _write(directory, record):
    if directory is None:
        return False
    try:
        logger = configure(directory)
        logs = Path(directory).resolve() / 'logs'
        directory_fd = os.open(logs, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open('.write.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory_fd)
        finally:
            os.close(directory_fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return False
        with _lock, os.fdopen(fd, 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if any((logs / name).is_symlink() for name in ['app.log'] + [f'app.log.{i}' for i in range(1, MAX_FILES)]):
                return False
            # Another process may have rotated since our previous event.
            for handler in logger.handlers:
                if handler.stream:
                    handler.stream.close()
                    handler.stream = None
            logger.info(redact(json.dumps(record, ensure_ascii=False, separators=(',', ':')), _members(logs.parent)))
        return True
    except (OSError, ValueError):
        # Diagnostic failures must not prevent saving an original or finishing a backup.
        return False


def event(data_dir, event_name, **fields):
    record = _project(dict(fields, event=event_name))
    if record:
        return _write(data_dir, record)


def exception(data_dir, event_name, exc, **fields):
    record = _project(dict(fields, event=event_name, status=fields.get('status', 'error')))
    if record:
        # Type is from Python's class, not the exception's user-controlled message.
        name = type(exc).__name__
        record['error_type'] = name if name in _ERROR_TYPES else 'Exception'
        record['stack'] = _safe_stack(exc)
        return _write(data_dir, record)


def _uncaught(kind, value, tb):
    if _active and _active.exists():
        exception(_active, 'uncaught_exception', value, service='app')
    # Do not forward to default hook: it prints exception messages/source to service.log.


def _exit():
    if _active and _active.exists():
        event(_active, 'shutdown', service='app', status='stopped')
    for logger in _loggers.values():
        for handler in logger.handlers:
            handler.close()


def _read(path, limit):
    """Bounded regular-file reads, refuse symlinks and special files."""
    path = Path(path)
    try:
        if any(p.is_symlink() for p in (path, *path.parents)):
            return b''
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(fd, 'rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return b''
            stream.seek(max(0, size - limit))
            content = stream.read(limit)
            if size > limit:
                content = content.partition(b'\n')[2]
            return content
    except OSError:
        return b''


def _safe_log(path, *, cutoff=None, limit=MAX_LOG):
    rows, omitted = [], 0
    for line in _read(path, limit).decode('utf-8', errors='replace').splitlines():
        try:
            item = json.loads(line)
            safe = _project(item) if isinstance(item, dict) else None
            if not safe or 'time' not in item:
                raise ValueError()
            stamp = datetime.fromisoformat(item['time'])
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if cutoff and stamp < cutoff:
                continue
            # Rebuild stack only from our constrained structural schema, never free text.
            if isinstance(item.get('stack'), list):
                safe['stack'] = [{'file': f['file'] if f['file'] in _MODULES else '[程序]', 'line': f['line'], 'function': '[函数]'} for f in item['stack'][-24:]
                                 if isinstance(f, dict) and re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]*\.py|\[程序\]', str(f.get('file', '')))
                                 and isinstance(f.get('line'), int) and 0 < f['line'] < 100000
                                 and re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]*|\[函数\]', str(f.get('function', '')))]
            if isinstance(item.get('error_type'), str) and item['error_type'] in _ERROR_TYPES:
                safe['error_type'] = item['error_type']
            rows.append(json.dumps(safe, ensure_ascii=False))
        except (ValueError, TypeError, KeyError, RecursionError):
            omitted += 1
    if omitted:
        rows.append(f'[已省略 {omitted} 行非结构化内容，仅保留安全状态记录]')
    return '\n'.join(rows) + '\n'


def config_copy(item):
    """Unknown/free-text fields keep presence only. Secret fields are removed entirely."""
    if not isinstance(item, dict):
        return {'已设置': bool(item)}
    result = {}
    # Keys themselves could contain private text; do not preserve unknown key names.
    known = {'provider','consent','enabled','sync_pdf','codebuddy_site','port','local_port','public_port','verified','status','state','prevent_sleep','enabled_on_ac','supplement','note','api_key','token','password','keychain_account','session_secret','base_url','model','root','profile','codebuddy_profile','public_url','local_url','tunnel_token','secret','cookie','username','name','ocr_text','medical_text','notes'}
    secret_flags, private_flags = [], []
    for key, value in item.items():
        if _SECRET.search(str(key)):
            secret_flags.append(bool(value))
            continue
        if key not in known or _PRIVATE.search(str(key)):
            private_flags.append(bool(value))
            continue
        if isinstance(value, bool):
            result[key] = value
        elif key == 'provider' and isinstance(value, str) and value in PROVIDERS | {'icloud', 'onedrive', 'cloudflare', 'tailscale'}:
            result[key] = value
        elif key == 'codebuddy_site' and isinstance(value, str) and value in {'cn', 'global'}:
            result[key] = value
        elif key in ('port', 'local_port', 'public_port') and isinstance(value, int) and 1 <= value <= 65535:
            result[key] = value
        elif key in ('status', 'state') and isinstance(value, str) and value in STATUSES:
            result[key] = value
        else:
            private_flags.append(bool(value))
    if secret_flags:
        result['凭据已设置'] = any(secret_flags)
    if private_flags:
        result['其他设置已填写'] = any(private_flags)
    return result


def snapshot(directory, db, app=None):
    """No probes, network, keychain or runtime configuration loading."""
    directory = Path(directory).resolve()
    from desktop_runtime import brand
    brand_info = brand()
    settings = {}
    for key, value in db.execute('SELECT key,value FROM settings'):
        if key not in CONFIG_KEYS:
            continue
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            parsed = None
        settings[key] = config_copy(parsed)
    configs = {'settings': settings}
    for name in CONFIG_FILES:
        raw = _read(directory / name, MAX_CONFIG)
        if not raw:
            continue
        try:
            configs[name] = config_copy(json.loads(raw))
        except (ValueError, RecursionError):
            configs[name] = {'status': 'format_error'}
    rows = []
    cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    logs_dir = directory / 'logs'
    if not logs_dir.is_symlink():
        for name in ['app.log'] + [f'app.log.{n}' for n in range(1, MAX_FILES)]:
            target = logs_dir / name
            data = _safe_log(target, cutoff=cutoff)
            if data.strip():
                rows.append(('logs/' + name, data))
    recent = []
    last_ai = '尚未检测'
    for _, content in reversed(rows):
        for line in content.splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item.get('event') in ('ai_detect', 'ai_detection', 'ai_call', 'ai_test'):
                last_ai = item.get('category', item.get('status', 'unknown'))
            if item.get('status') in ('error','timeout','quota','format_error','auth_required','blocked','failed'):
                recent.append(f"{item['time']} {item['event']} {item.get('service','app')} {item.get('status')} {item.get('category', '')}")
    locations = str(directory.resolve()).lower()
    location = 'iCloud' if 'mobile documents' in locations or 'icloud' in locations else 'OneDrive' if 'onedrive' in locations else '未发现 iCloud/OneDrive 路径标记'
    latest = {}
    port = '尚未记录'
    for _, content in reversed(rows):
        for line in content.splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            service = item.get('service')
            if service:
                latest[service] = item
            if service == 'local' and 'port' in item:
                port = str(item['port'])
    def service_status(service, configured=None):
        entry = latest.get(service)
        choice = ('已保存开启' if configured else '未保存开启') if configured is not None else '当前运行状态未知'
        if entry:
            return f"{choice}；最近记录 {entry.get('category', entry.get('status', 'unknown'))}（{entry['time']}）"
        return choice + '；没有运行记录'
    marker = configs.get('desktop-login.json', {})
    startup_enabled = marker.get('enabled', settings.get('desktop_login_enabled', {}).get('已设置', False))
    outside_enabled = settings.get('outside_config', {}).get('enabled', False)
    summary = '\n'.join([
        '家庭健康档案 · 诊断摘要',
        '应用版本：' + brand_info['version'], '构建号：' + brand_info['version'],
        'macOS：' + (platform.mac_ver()[0] or '非 macOS'),
        '芯片：' + platform.machine(),
        '运行方式：' + ('.app' if '.app/Contents/' in str(Path(__file__)) else '源码'),
        '数据目录云盘检查：' + location,
        '本机服务：' + ('本进程已创建应用' if app else '状态未知') + '；端口：' + port,
        '远程服务：' + service_status('remote', outside_enabled),
        '隧道：' + service_status('tunnel'),
        '自启：' + service_status('startup', startup_enabled),
        '备份：' + service_status('backup', settings.get('backup_config', {}).get('enabled', False)),
        'AI 当前选择：' + settings.get('ai_config', {}).get('provider', 'off'),
        'AI 最近检测或调用状态：' + last_ai,
        '服务状态说明：以上是本机保存的开关和最近事件，不代表当前连通或长期正常。',
        'WorkBuddy：作者未完成实测；优先使用 Codex',
        '最近错误摘要（最多 10 条）：', *(recent[-10:] or ['无安全错误记录']),
        '日志只保留最近 7 天，单文件最多约 1MB；service.log 只检查末尾 256KB。',
        '非结构化旧日志正文会省略。配置仅保留安全字段及是否已设置。',
        '不含数据库、照片、PDF、备份、病历正文、OCR/AI 内容、补充说明或钥匙串。',
        '生成过程不联网、不上传。',
    ]) + '\n'
    members = _members(directory)
    return {'summary': redact(summary, members), 'configs': configs,
            'logs': [(name, redact(content, members)) for name, content in rows],
            'service': redact(_safe_log(directory / 'remote-access/service.log', limit=TAIL_BYTES, cutoff=cutoff), members)}


def export_zip(directory, db, *, app=None, destination=None):
    data = snapshot(directory, db, app)
    downloads = Path(destination) if destination else Path.home() / 'Downloads'
    if downloads.is_symlink():
        raise ValueError('下载目录不能是符号链接。')
    downloads = downloads.resolve()
    downloads.mkdir(parents=True, exist_ok=True)
    filename = '家庭健康档案-诊断-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + secrets.token_hex(3) + '.zip'
    target = downloads / filename
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream, zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('summary.txt', data['summary'])
            archive.writestr('config-redacted.json', redact(json.dumps(data['configs'], ensure_ascii=False, indent=2)))
            for name, content in data['logs']:
                archive.writestr(name, redact(content))
            archive.writestr('service-tail.log', redact(data['service']))
        event(directory, 'diagnostics_export', status='success', service='app')
        return target
    except BaseException:
        target.unlink(missing_ok=True)
        raise
