"""本应用接电时的临时防休眠断言；不修改任何系统电源配置。"""
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
import weakref

import diagnostics

CAFFEINATE = '/usr/bin/caffeinate'
_managers = weakref.WeakSet()
_registry_lock = threading.Lock()


def load_enabled(db):
    row = db.execute("SELECT value FROM settings WHERE key='power_prevent_sleep'").fetchone()
    return bool(row and row[0] == '1')


def save_enabled(db, enabled):
    with db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('power_prevent_sleep',?)", ('1' if enabled else '0',))
    for _, name, path in db.execute('PRAGMA database_list'):
        if name == 'main' and path:
            notify(Path(path).parent)


def notify(directory):
    """唤醒本进程的监测器；另一进程至多等一个轮询周期。"""
    directory = Path(directory).resolve()
    with _registry_lock:
        for manager in tuple(_managers):
            if manager.directory == directory:
                manager._wake.set()


def power_source():
    """只读查询；未知电源时宁可不创建断言。"""
    try:
        result = subprocess.run(['/usr/bin/pmset', '-g', 'batt'], capture_output=True, text=True, timeout=2)
        if result.returncode == 0:
            if "'AC Power'" in result.stdout:
                return 'ac'
            if "'Battery Power'" in result.stdout:
                return 'battery'
    except (OSError, subprocess.SubprocessError):
        pass
    return 'unknown'


def _configuration(directory):
    path = Path(directory) / 'family.sqlite3'
    # 不存在时不创建数据库，状态查询也不触发初始化。
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
        enabled = load_enabled(db)
        row = db.execute("SELECT value FROM settings WHERE key='outside_config'").fetchone()
        try:
            config = json.loads(row[0]) if row else {}
        except (ValueError, TypeError):
            config = {}
        if not isinstance(config, dict):
            config = {}
        role = 'remote' if config.get('enabled') and config.get('method') in {'cloudflare', 'manual'} else 'desktop'
        return enabled, role


def _assertion_active(pid, owner_pid):
    """只认本应用状态记录、父子关系和对应 PID 的系统断言。"""
    process = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'ppid=', '-o', 'comm='], capture_output=True, text=True, timeout=2)
    fields = process.stdout.strip().split(None, 1)
    if process.returncode or len(fields) != 2 or fields != [str(owner_pid), CAFFEINATE]:
        return False
    assertions = subprocess.run(['/usr/bin/pmset', '-g', 'assertions'], capture_output=True, text=True, timeout=2)
    return assertions.returncode == 0 and any(
        re.search(r'\bpid\s+' + str(pid) + r'\(caffeinate\)', line)
        and 'PreventSystemSleep' in line for line in assertions.stdout.splitlines())


def status(directory):
    directory = Path(directory).resolve()
    result = {'enabled': False, 'active': False, 'message': '未生效：开关已关闭。'}
    try:
        enabled, expected_role = _configuration(directory)
        result['enabled'] = enabled
        if not enabled:
            return result
        source = power_source()
        if source != 'ac':
            result['message'] = '未生效：正在用电池，接通电源后自动生效。' if source == 'battery' else '未生效：无法确认电源状态。'
            return result
        result['message'] = '未生效：等待外网后台服务运行。' if expected_role == 'remote' else '未生效：等待主程序运行。'
        base = directory / 'power-runtime'
        with (base / 'owner.lock').open('r') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return result
            except BlockingIOError:
                pass
            item = json.loads((base / 'state.json').read_text())
            if item['role'] == expected_role and _assertion_active(int(item['pid']), int(item['owner_pid'])):
                result.update(active=True, message='生效中：接电源时防止系统休眠，显示器仍可关闭。')
    except (OSError, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError):
        if result['enabled']:
            result['message'] = '未生效：服务尚未就绪或无法确认系统断言。'
    return result


class Manager:
    """每个服务持有自己的 Popen；跨进程锁负责交接，不按磁盘 PID 杀进程。"""
    def __init__(self, directory, role='desktop'):
        if role not in {'desktop', 'remote'}:
            raise ValueError('防休眠服务角色无效。')
        self.directory = Path(directory).resolve()
        self.role = role
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._child = None
        self._lock = None
        self._base = self.directory / 'power-runtime'

    def start(self):
        if self._thread is not None:
            return self
        with _registry_lock:
            _managers.add(self)
        self._thread = threading.Thread(target=self._run, name='family-health-power', daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            # 读查询有超时；回收只在工作线程内执行，避免并发创建与停止。
            self._thread.join()
        with _registry_lock:
            _managers.discard(self)

    def _release(self):
        child, self._child = self._child, None
        if child is not None:
            diagnostics.event(self.directory, 'power_assertion', status='stopped', service='power')
        try:
            if child is not None:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                else:
                    child.wait()
        finally:
            if self._lock is not None:
                try:
                    (self._base / 'state.json').unlink(missing_ok=True)
                finally:
                    self._lock.close()
                    self._lock = None

    def _tick(self):
        enabled, role = _configuration(self.directory)
        wanted = enabled and role == self.role and power_source() == 'ac'
        if self._child is not None and self._child.poll() is not None:
            self._release()
        if not wanted or self._stop.is_set():
            self._release()
            return
        if self._child is not None:
            return
        self._base.mkdir(mode=0o700, exist_ok=True)
        if self._base.is_symlink():
            raise ValueError('防休眠运行目录不能是符号链接。')
        fd = os.open(self._base / 'owner.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        lock = os.fdopen(fd, 'a+')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return
        self._lock = lock
        try:
            # -s 只在接电时有效；-w 在宿主异常退出后也自动释放断言。
            # 继承锁 FD：宿主意外退出、caffeinate 尚未退出的交接窗口也不会重复创建。
            self._child = subprocess.Popen([CAFFEINATE, '-s', '-w', str(os.getpid())],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True, pass_fds=(lock.fileno(),))
            temporary = self._base / 'state.tmp'
            temporary.write_text(json.dumps({'pid': self._child.pid, 'owner_pid': os.getpid(), 'role': self.role}))
            temporary.chmod(0o600)
            temporary.replace(self._base / 'state.json')
            diagnostics.event(self.directory, 'power_assertion', status='started', service='power')
        except BaseException:
            self._release()
            raise

    def _run(self):
        diagnostics.event(self.directory, 'background_service', status='started', service='power')
        try:
            while not self._stop.is_set():
                self._wake.clear()
                try:
                    self._tick()
                except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
                    diagnostics.exception(self.directory, 'power_assertion', error, status='error', service='power')
                    self._release()
                self._wake.wait(.5)
        finally:
            self._release()
            diagnostics.event(self.directory, 'background_service', status='stopped', service='power')

    def __enter__(self):
        return self.start()

    def __exit__(self, *_args):
        self.stop()
