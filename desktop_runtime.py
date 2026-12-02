"""Native app service lifecycle and user-owned login item; no system-wide services."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import time

import diagnostics

ROOT = Path(__file__).resolve().parent

def brand():
    return json.loads((ROOT/'packaging/brand.json').read_text())

def data_path(data_dir=None):
    return Path(data_dir or os.environ.get('FAMILY_HEALTH_DATA_DIR') or Path.home()/'Library/Application Support'/brand()['data_directory']).expanduser().resolve()

def app_path():
    value=os.environ.get('FAMILY_HEALTH_APP_PATH')
    if value: return Path(value).resolve()
    if ROOT.parent.name=='Resources' and ROOT.parent.parent.name=='Contents': return ROOT.parent.parent.parent
    raise ValueError('开机自动启动仅可在安装后的应用中设置。')

def launch_label():
    label=os.environ.get('FAMILY_HEALTH_LAUNCH_LABEL') or brand()['bundle_id']+'.login'
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{3,180}',label): raise ValueError('登录项标签不合法。')
    return label

def login_file():
    return Path.home()/'Library/LaunchAgents'/(launch_label()+'.plist')

def login_enabled(data_dir=None):
    path=login_file()
    if not path.exists(): return False
    try:
        item=plistlib.loads(path.read_bytes())
        return item.get('FamilyHealthRecordsOwned')==brand()['bundle_id'] and item.get('EnvironmentVariables',{}).get('FAMILY_HEALTH_DATA_DIR')==str(data_path(data_dir))
    except (ValueError,OSError): return False

def _save_login_choice(data_dir, enabled):
    """记录本应用成功保存的选择，供设置中心离线展示；不表示已实测自启。"""
    directory = data_path(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / 'desktop-login.json.tmp'
    temporary.write_text(json.dumps({'enabled': bool(enabled)}))
    temporary.chmod(0o600)
    temporary.replace(directory / 'desktop-login.json')


def set_login(enabled, data_dir=None, app_path=None):
    directory = data_path(data_dir)
    diagnostics.event(directory, 'startup', status='starting' if enabled else 'stopping', service='startup')
    try:
        result = _set_login(enabled, data_dir, app_path)
    except Exception as error:
        diagnostics.exception(directory, 'startup', error, status='error', service='startup')
        raise
    diagnostics.event(directory, 'startup', status='enabled' if enabled else 'disabled', service='startup')
    return result


def _set_login(enabled, data_dir=None, app_path=None):
    path=login_file()
    if path.is_symlink(): raise ValueError('登录项位置是符号链接，已拒绝修改。')
    if path.exists():
        try: owned=plistlib.loads(path.read_bytes()).get('FamilyHealthRecordsOwned')==brand()['bundle_id']
        except (ValueError,OSError): owned=False
        if not owned: raise ValueError('同名登录项不属于本应用，已拒绝修改。')
    domain=f'gui/{os.getuid()}'
    if not enabled:
        if path.exists():
            # Only this application-owned label; never touch other agents.
            subprocess.run(['/bin/launchctl','bootout',domain+'/'+launch_label()],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            path.unlink()
        _save_login_choice(data_dir, False)
        return False
    bundle=Path(app_path) if app_path else globals()['app_path']()
    executable=bundle/'Contents/MacOS/FamilyHealthLauncher'
    if not executable.is_file(): raise ValueError('找不到已安装的应用，请重新安装。')
    environment={'FAMILY_HEALTH_DATA_DIR':str(data_path(data_dir)), 'FAMILY_HEALTH_LAUNCH_LABEL':launch_label(),
                 'FAMILY_HEALTH_PORT':os.environ.get('FAMILY_HEALTH_PORT','8787')}
    item={'Label':launch_label(),'ProgramArguments':[str(executable),'--background'],
          'RunAtLoad':True,'KeepAlive':False,'EnvironmentVariables':environment,
          'FamilyHealthRecordsOwned':brand()['bundle_id']}
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.plist.tmp')
    temporary.write_bytes(plistlib.dumps(item)); temporary.chmod(0o600); temporary.replace(path)
    result=subprocess.run(['/bin/launchctl','bootstrap',domain,str(path)],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    if result.returncode:
        # bootstrap returns 5 for an already-loaded label; enable next-login config stays valid.
        probe=subprocess.run(['/bin/launchctl','print',domain+'/'+launch_label()],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if probe.returncode:
            path.unlink(missing_ok=True)
            raise ValueError('无法注册登录项，请检查当前 macOS 登录会话。')
    _save_login_choice(data_dir, True)
    return True

def stop(data_dir=None):
    directory=data_path(data_dir)
    state=directory/'desktop-runtime.json'
    if not state.exists(): return
    # PID reuse protection: only signal while this data directory's lock is held.
    lock=(directory/'desktop-runtime.lock').open('a+')
    try:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB); return
        except BlockingIOError: pass
        item=json.loads(state.read_text())
        pid=int(item['pid'])
        if pid<=1 or pid==os.getpid(): raise ValueError('应用进程记录不合法。')
        command=subprocess.run(['/bin/ps','-p',str(pid),'-o','command='],capture_output=True,text=True,check=True).stdout
        raw_directory=command.rpartition(' --data-dir ')[2].rstrip()
        if raw_directory.endswith(' serve'): raw_directory=raw_directory[:-6]
        else: raw_directory=''
        if str(ROOT/'desktop_runtime.py') not in command or not raw_directory or Path(raw_directory).resolve()!=directory:
            raise ValueError('进程记录不属于本次安装，已拒绝停止。')
        os.kill(pid,signal.SIGTERM)
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                launcher=int(item.get('launcher_pid',0))
                if launcher>1:
                    command=subprocess.run(['/bin/ps','-p',str(launcher),'-o','command='],capture_output=True,text=True).stdout
                    expected=str(Path(item['app_path'])/'Contents/MacOS/FamilyHealthLauncher')
                    if command.strip().startswith(expected):
                        try: os.kill(launcher,signal.SIGTERM)
                        except ProcessLookupError: pass
                return
            except BlockingIOError: time.sleep(.1)
        raise ValueError('应用仍在退出，请稍后重试。')
    finally: lock.close()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--app-path')
    parser.add_argument('--data-dir')
    parser.add_argument('command',choices=['serve','stop','login-on','login-off','login-status'],nargs='?',default='serve')
    args=parser.parse_args()
    if args.app_path: os.environ['FAMILY_HEALTH_APP_PATH']=args.app_path
    directory=data_path(args.data_dir)
    if args.command=='stop': stop(directory); return
    if args.command.startswith('login-'):
        print(json.dumps({'enabled': login_enabled(directory) if args.command=='login-status' else set_login(args.command=='login-on',directory)},ensure_ascii=False)); return
    os.umask(0o077)
    diagnostics.configure(directory)
    directory.mkdir(parents=True,exist_ok=True)
    lock=(directory/'desktop-runtime.lock').open('a+')
    try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError: return
    state=directory/'desktop-runtime.json'
    state.unlink(missing_ok=True)
    def exit_signal(signum,frame):
        state.unlink(missing_ok=True)
        raise SystemExit(0)
    signal.signal(signal.SIGTERM,exit_signal)
    signal.signal(signal.SIGINT,exit_signal)
    try:
        try:
            import app_upgrade
            current_version=brand()['version']
            version_file=directory/'desktop-version.json'
            try: previous_version=json.loads(version_file.read_text()).get('version')
            except (OSError, ValueError): previous_version=None
            if (directory/'family.sqlite3').exists() and previous_version!=current_version and app_upgrade._state(directory).get('status') not in {'pending','migrated'}:
                app_upgrade.prepare(directory)
            app_upgrade.migrate(directory)
        except ImportError:
            if (directory/'.upgrade-state.json').exists(): raise
        import lan_access
        port=int(os.environ.get('FAMILY_HEALTH_PORT','8787'))
        diagnostics.event(directory, 'application', status='starting', service='local', port=port,
                          version=current_version, build=brand().get('build', current_version), mode='app')
        def ready():
            try:
                if os.environ.get('FAMILY_HEALTH_INSTALLING')!='1':
                    app_upgrade.commit(directory)
                version_file.write_text(json.dumps({'version':current_version}))
            except (NameError, ImportError):
                pass
            item={'pid':os.getpid(),'url':f'http://127.0.0.1:{port}', 'app_path':str(app_path()), 'launcher_pid':int(os.environ.get('FAMILY_HEALTH_LAUNCHER_PID','0'))}
            diagnostics.event(directory, 'application', status='started', service='local', port=port)
            temporary=state.with_suffix('.json.tmp'); temporary.write_text(json.dumps(item)); temporary.replace(state)
        lan_access.serve_desktop(directory,port,ready_callback=ready)
    except Exception as error:
        diagnostics.exception(directory, 'application', error, status='error', service='local')
        try:
            if app_upgrade._state(directory).get('status') in {'pending','migrated'}:
                app_upgrade.rollback(directory)
        except Exception:
            pass
        raise
    finally:
        diagnostics.event(directory, 'application', status='stopped', service='local')
        state.unlink(missing_ok=True)
        lock.close()

if __name__=='__main__':
    try: main()
    except Exception:
        print('应用启动或设置失败，请检查可用端口、档案目录和安装完整性。',file=sys.stderr)
        sys.exit(1)
