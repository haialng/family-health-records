"""应用自己的远程服务。仅控制带数据目录归属标记的独立登录项。"""
import argparse
from contextlib import contextmanager, closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlsplit

import ai_providers
import diagnostics

ROOT = Path(__file__).resolve().parent
OWNER = 'family-health-remote-v1'


def owner_id(directory):
    return hashlib.sha256(str(Path(directory).resolve()).encode()).hexdigest()[:24]


def key_account(directory, kind):
    if kind not in {'api', 'tunnel'}:
        raise ValueError('令牌类型无效。')
    return 'family-remote-' + owner_id(directory) + '-' + kind


def load_config(db):
    row = db.execute("SELECT value FROM settings WHERE key='outside_config'").fetchone()
    try:
        value = json.loads(row[0]) if row else {'enabled': False, 'method': 'off'}
        return value if isinstance(value, dict) else {'enabled': False, 'method': 'off'}
    except (ValueError, TypeError):
        return {'enabled': False, 'method': 'off'}


def save_config(db, config):
    # 明确白名单：任何令牌或请求正文都不允许进入数据库。
    allowed = {'enabled', 'method', 'public_url', 'port', 'metadata', 'last_check', 'check_at'}
    safe = {k: v for k, v in config.items() if k in allowed}
    if 'metadata' in safe:
        fields = {'hostname', 'public_url', 'origin', 'account_id', 'zone_id', 'tunnel_id', 'tunnel_name', 'dns_id', 'owner_id'}
        safe['metadata'] = {k: v for k, v in (safe['metadata'] or {}).items() if k in fields and isinstance(v, str)}
    with db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('outside_config',?)", (json.dumps(safe),))


def public_url(value):
    parsed = urlsplit(value.strip())
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.port not in {None, 443} or parsed.path not in {'', '/'}:
        raise ValueError('请输入完整的 HTTPS 网址，不带路径、账号或参数。')
    host = parsed.hostname.encode('idna').decode('ascii')
    if '.' not in host or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789.-' for c in host):
        raise ValueError('请输入有效的公网域名。')
    return 'https://' + host


def binary_path():
    path = ROOT.parent / 'bin/cloudflared'
    if ROOT.parent.name != 'Resources' or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError('此功能需要已打包应用内的 cloudflared，请从客户端打开。')
    return path


def remote_directory(directory):
    base = Path(directory).resolve() / 'remote-access'
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    if base.is_symlink():
        raise ValueError('远程配置目录不能是符号链接。')
    return base


@contextmanager
def operation(directory):
    with (remote_directory(directory) / 'operation.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def label(directory):
    return 'org.familyhealth.records.remote.' + owner_id(directory)[:16]


def agent_file(directory):
    return Path.home() / 'Library/LaunchAgents' / (label(directory) + '.plist')


def _owned(item, directory):
    return item.get('FamilyHealthRemoteOwner') == OWNER and item.get('FamilyHealthDataDir') == str(Path(directory).resolve()) and item.get('Label') == label(directory)


def set_agent(directory, enable):
    diagnostics.event(directory, 'remote_autostart', status='starting' if enable else 'stopping', service='remote')
    try:
        result = _set_agent(directory, enable)
    except Exception as error:
        diagnostics.exception(directory, 'remote_autostart', error, status='error', service='remote')
        raise
    diagnostics.event(directory, 'remote_autostart', status='enabled' if enable else 'disabled', service='remote')
    return result


def _set_agent(directory, enable):
    directory = Path(directory).resolve()
    path = agent_file(directory)
    if path.is_symlink():
        raise ValueError('远程登录项是符号链接，已拒绝修改。')
    if path.exists():
        try:
            owned = _owned(plistlib.loads(path.read_bytes()), directory)
        except (OSError, ValueError):
            owned = False
        if not owned:
            raise ValueError('同名远程服务不属于本应用，已拒绝修改。')
    domain = 'gui/' + str(os.getuid())
    if not enable:
        if path.exists():
            stopped = subprocess.run(['/bin/launchctl', 'bootout', domain + '/' + label(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            probe = subprocess.run(['/bin/launchctl', 'print', domain + '/' + label(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if probe.returncode == 0:
                raise ValueError('远程服务尚未停止，请稍后重试。')
            path.unlink()
        return
    binary_path()  # 只接受包内文件；不查 PATH 或系统安装。
    if path.exists():
        previous = plistlib.loads(path.read_bytes())
        if previous.get('KeepAlive') != {'SuccessfulExit': False}:
            # 用户重新开启时迁移本应用自己的旧策略，禁止接管其他登录项。
            set_agent(directory, False)
    if path.exists():
        check = subprocess.run(['/bin/launchctl', 'print', domain + '/' + label(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if check.returncode == 0:
            retry = subprocess.run(['/bin/launchctl', 'kickstart', domain + '/' + label(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if retry.returncode:
                raise ValueError('无法重新启动本应用的远程服务，请检查当前登录会话。')
            return
    base = remote_directory(directory)
    item = {'Label': label(directory), 'ProgramArguments': [sys.executable, str(ROOT / 'remote_runtime.py'), '--data-dir', str(directory), 'worker'],
            'WorkingDirectory': str(ROOT), 'RunAtLoad': True, 'KeepAlive': {'SuccessfulExit': False},
            'ThrottleInterval': 30, 'FamilyHealthRemoteOwner': OWNER, 'FamilyHealthDataDir': str(directory),
            'EnvironmentVariables': {'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONNOUSERSITE': '1'},
            'StandardOutPath': str(base / 'service.log'), 'StandardErrorPath': str(base / 'service.log')}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    with temporary.open('xb') as stream:
        stream.write(plistlib.dumps(item))
    temporary.chmod(0o600)
    temporary.replace(path)
    result = subprocess.run(['/bin/launchctl', 'bootstrap', domain, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        path.unlink(missing_ok=True)
        raise ValueError('无法注册本应用的远程服务，请检查当前 macOS 登录会话。')


def running(directory):
    try:
        state = json.loads((Path(directory) / 'remote-access/state.json').read_text())
        pid = int(state['cloudflared_pid'])
        if pid <= 1:
            return False
        # 仅读取comm；不读取其他进程的令牌或参数。
        result = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'comm='], capture_output=True, text=True, timeout=2)
        return result.returncode == 0 and result.stdout.strip() == str(binary_path())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return False


STATUS_MESSAGES = {
    'missing_token': '钥匙串没有可用的隧道令牌，请在本机重新保存令牌并开启外网。',
    'invalid_config': '外网配置无效，请在本机检查网址、端口及客户端安装后重新开启。',
    'keychain_unavailable': '无法读取登录钥匙串，请登录并解锁钥匙串后在本机重新开启外网。',
}


def status_message(directory):
    try:
        item = json.loads((Path(directory) / 'remote-access/error.json').read_text())
        return STATUS_MESSAGES.get(item.get('code'), '')
    except (OSError, ValueError, TypeError, AttributeError):
        return ''


def permanent_error(directory, code):
    # 只保存固定错误码，不保存第三方异常、秘密或输入值。
    (remote_directory(directory) / 'error.json').write_text(json.dumps({'code': code}))
    diagnostics.event(directory, 'remote_service', status='error', service='remote', category=code if code in STATUS_MESSAGES else 'unavailable')


def wait_started(directory, port, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if running(directory):
            with socket.socket() as sock:
                sock.settimeout(.3)
                if sock.connect_ex(('127.0.0.1', int(port))) == 0:
                    return True
        time.sleep(.1)
    return False


def available_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def isolated_command(binary, directory, token):
    """命名隧道和quick tunnel都必须显式配置路径及隔离HOME。"""
    base = remote_directory(directory)
    config = base / 'cloudflared.yml'
    config.write_text('no-autoupdate: true\n')
    config.chmod(0o600)
    environment = {k: v for k, v in os.environ.items() if not k.startswith('TUNNEL_') and k not in {'HOME', 'XDG_CONFIG_HOME'}}
    environment.update(HOME=str(base), XDG_CONFIG_HOME=str(base), TUNNEL_ORIGIN_CERT=str(base / 'unused-cert.pem'), TUNNEL_TOKEN=token)
    return [str(binary), 'tunnel', '--config', str(config), '--no-autoupdate', '--metrics', '127.0.0.1:0', 'run'], environment


def check_connectivity(config):
    # 只在开启或点击时调用。不跟随跳转、不发送病历/登录信息。
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    address = public_url(config.get('public_url', '')) + '/remote-access'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(address, timeout=10) as response:
            good = response.status == 200 and b'name="code"' in response.read(65536)
        return '公网配对页可达' if good else '公网配对页尚未就绪，请稍后手动检查'
    except Exception:
        return '公网连接尚未就绪，请检查域名、令牌及网络后手动检查'


def disable(directory):
    from app import open_db
    with operation(directory):
        set_agent(directory, False)
        database_path = Path(directory) / 'family.sqlite3'
        if not database_path.is_file():
            return
        with closing(open_db(database_path)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'").fetchone():
                return
            config = load_config(db)
            config['enabled'] = False
            save_config(db, config)


def worker(directory):
    diagnostics.configure(directory)
    diagnostics.event(directory, 'background_service', status='starting', service='remote')
    try:
        return _worker(directory)
    except Exception as error:
        diagnostics.exception(directory, 'background_service', error, status='error', service='remote')
        raise
    finally:
        diagnostics.event(directory, 'background_service', status='stopped', service='remote')


def _worker(directory):
    from app import create_app, open_db
    from waitress.server import create_server
    directory = Path(directory).resolve()
    os.umask(0o077)
    base = remote_directory(directory)
    with (base / 'worker.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with closing(open_db(directory / 'family.sqlite3')) as db:
            row = db.execute("SELECT value FROM settings WHERE key='outside_config'").fetchone()
            try:
                if row and not isinstance(json.loads(row[0]), dict):
                    raise ValueError('配置无效')
            except (ValueError, TypeError):
                permanent_error(directory, 'invalid_config')
                return
            config = load_config(db)
        (base / 'error.json').unlink(missing_ok=True)
        if not config.get('enabled'):
            return
        try:
            if config.get('method') not in {'cloudflare', 'manual'}:
                if config.get('method') == 'tailscale':
                    return
                raise ValueError('配置无效')
            host = urlsplit(public_url(config['public_url'])).hostname
            port = int(config['port'])
            if not 1024 <= port <= 65535:
                raise ValueError('端口无效')
            binary = binary_path()
        except (ValueError, KeyError, TypeError):
            permanent_error(directory, 'invalid_config')
            return
        try:
            token = ai_providers.load_key(key_account(directory, 'tunnel'))
        except Exception:
            permanent_error(directory, 'keychain_unavailable')
            return
        if not token:
            permanent_error(directory, 'missing_token')
            return
        diagnostics.event(directory, 'background_service', status='started', service='remote', port=port)
        application = create_app(directory, secure=True, family_remote=True)
        application.config['REMOTE_PUBLIC_HOST'] = host
        def proxy(environ, start_response):
            with closing(open_db(directory / 'family.sqlite3')) as db:
                current = load_config(db)
            if not current.get('enabled') or current.get('method') not in {'cloudflare', 'manual'} or current.get('public_url') != config['public_url']:
                start_response('503 Service Unavailable', [('Content-Type', 'text/plain'), ('Cache-Control', 'no-store')])
                return [b'Remote access disabled']
            # 不信外部转发头，只信本实例专用listener配置。
            environ['wsgi.url_scheme'] = 'https'
            return application(environ, start_response)
        server = create_server(proxy, host='127.0.0.1', port=port, threads=8,
                               clear_untrusted_proxy_headers=True, max_request_body_size=2 * 1024**3)
        import threading
        stopping = threading.Event()
        unexpected_exit = threading.Event()
        state = base / 'state.json'
        child = None
        import power_runtime
        power = power_runtime.Manager(directory, role='remote')
        def stop(_signum, _frame):
            if not stopping.is_set():
                raise SystemExit(1 if unexpected_exit.is_set() else 0)
        try:
            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)
            power.start()
            command, environment = isolated_command(binary, directory, token)
            child = subprocess.Popen(command, env=environment, cwd=base, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            diagnostics.event(directory, 'tunnel', status='started', service='tunnel', port=port)
            # 不保存cloudflared原始输出。状态日志只含固定消息和PID。
            state.write_text(json.dumps({'pid': os.getpid(), 'cloudflared_pid': child.pid, 'started_at': int(time.time())}))
            def watch():
                child.wait()
                if not stopping.is_set():
                    diagnostics.event(directory, 'tunnel', status='error', service='tunnel', category='unexpected_exit')
                    unexpected_exit.set()
                    os.kill(os.getpid(), signal.SIGTERM)
            threading.Thread(target=watch, daemon=True).start()
            server.run()
            # Waitress 会吞掉用于关闭循环的 SystemExit；在循环外恢复失败退出码。
            if unexpected_exit.is_set():
                raise SystemExit(1)
        finally:
            stopping.set()
            power.stop()
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill(); child.wait()
            diagnostics.event(directory, 'tunnel', status='stopped', service='tunnel')
            try:
                state.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                server.close()
            finally:
                server.task_dispatcher.shutdown(timeout=2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', required=True, type=Path)
    parser.add_argument('command', choices=['worker', 'disable'])
    args = parser.parse_args()
    if args.command == 'disable':
        disable(args.data_dir)
    else:
        worker(args.data_dir)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('远程服务启动或关闭失败，请在本机设置页检查配置。', file=sys.stderr)
        sys.exit(1)
