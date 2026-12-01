import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
from unittest import mock

import pytest
import desktop_runtime
import hashlib

ROOT=Path(__file__).resolve().parent.parent


def invoke(script, env, *args, input=None):
    return subprocess.run(['bash',str(ROOT/script),*args],env={**os.environ,**env},text=True,input=input,capture_output=True)


@pytest.fixture
def installed(tmp_path):
    # Real bundled signed artifact, local source; tests do not open GUI or register login items.
    zip_path=ROOT/'dist'/(desktop_runtime.brand()['app_name']+'.zip')
    if not zip_path.exists(): pytest.skip('先运行 packaging/build_app.sh 以验证真实包')
    env={'INSTALL_SOURCE':str(zip_path),'INSTALL_ROOT':str(tmp_path/'Applications'),
         'INSTALL_APP_NAME':'家庭档案打包测试','INSTALL_NO_OPEN':'1',
         'FAMILY_HEALTH_DATA_DIR':str(tmp_path/'fictional-data'),
         'FAMILY_HEALTH_LAUNCH_LABEL':'io.github.haialng.familyhealthrecords.test-packaging'}
    return env,tmp_path


def test_local_install_and_default_uninstall_preserves_data(installed):
    env,tmp=installed
    result=invoke('install.sh',env)
    assert result.returncode==0,result.stdout+result.stderr
    app=Path(env['INSTALL_ROOT'])/(env['INSTALL_APP_NAME']+'.app')
    assert (app/'Contents/MacOS/FamilyHealthLauncher').exists()
    data=Path(env['FAMILY_HEALTH_DATA_DIR']); data.mkdir(); (data/'keep.txt').write_text('虚构资料')
    result=invoke('uninstall.sh',env)
    assert result.returncode==0,result.stdout+result.stderr
    assert not app.exists()
    assert (data/'keep.txt').read_text()=='虚构资料'
    assert invoke('uninstall.sh',env).returncode==0


def test_checksum_failure_leaves_install_untouched(installed):
    env,tmp=installed
    env['INSTALL_SHA256']='0'*64
    result=invoke('install.sh',env)
    assert result.returncode!=0
    assert '校验失败' in result.stderr
    assert not list(Path(env['INSTALL_ROOT']).glob('*.app'))


def test_repeated_headless_upgrade_refuses_and_preserves_old(installed):
    env,tmp=installed
    assert invoke('install.sh',env).returncode==0
    result=invoke('install.sh',env)
    assert result.returncode!=0 and '不能跳过启动验证' in result.stderr
    assert invoke('uninstall.sh',env).returncode==0


def test_delete_requires_explicit_confirmation(installed):
    env,tmp=installed
    data=Path(env['FAMILY_HEALTH_DATA_DIR']); data.mkdir(parents=True); (data/'keep.txt').write_text('虚构')
    result=invoke('uninstall.sh',env,'--delete-data',input='不删除\n')
    assert result.returncode!=0 and data.exists()
    result=invoke('uninstall.sh',env,'--delete-data',input='删除全部档案\n')
    assert result.returncode==0 and not data.exists()


def test_login_agent_refuses_unowned_existing_file(tmp_path,monkeypatch):
    monkeypatch.setattr(desktop_runtime,'login_file',lambda:tmp_path/'test.plist')
    (tmp_path/'test.plist').write_bytes(plistlib.dumps({'Label':'unrelated'}))
    with pytest.raises(ValueError,match='不属于'): desktop_runtime.set_login(False,tmp_path/'data')
    assert plistlib.loads((tmp_path/'test.plist').read_bytes())=={'Label':'unrelated'}


def test_owned_login_config_and_removal_only_own_label(tmp_path,monkeypatch):
    file=tmp_path/'login.plist'
    monkeypatch.setattr(desktop_runtime,'login_file',lambda:file)
    bundle=tmp_path/'test.app'; exe=bundle/'Contents/MacOS/FamilyHealthLauncher'; exe.parent.mkdir(parents=True); exe.touch()
    with mock.patch.object(desktop_runtime.subprocess,'run',return_value=subprocess.CompletedProcess([],0)) as run:
        assert desktop_runtime.set_login(True,tmp_path/'data',bundle)
        assert json.loads((tmp_path/'data/desktop-login.json').read_text()) == {'enabled': True}
        assert desktop_runtime.login_enabled(tmp_path/'data')
        item=plistlib.loads(file.read_bytes())
        assert item['ProgramArguments']==[str(exe),'--background']
        assert item['RunAtLoad'] is True and item['KeepAlive'] is False
        assert desktop_runtime.set_login(False,tmp_path/'data') is False
        assert json.loads((tmp_path/'data/desktop-login.json').read_text()) == {'enabled': False}
        assert not file.exists()
        assert run.call_args.args[0][1]=='bootout'


def test_invalid_label_rejected(monkeypatch):
    monkeypatch.setenv('FAMILY_HEALTH_LAUNCH_LABEL','../../existing')
    with pytest.raises(ValueError): desktop_runtime.launch_label()


def test_stop_normalizes_alias_data_path_and_only_signals_owned_runtime(tmp_path,monkeypatch):
    data=tmp_path/'data'; data.mkdir()
    alias=tmp_path/'alias'; alias.symlink_to(data,target_is_directory=True)
    (data/'desktop-runtime.json').write_text(json.dumps({'pid':12345,'launcher_pid':0,'app_path':str(tmp_path/'test.app')}))
    command=f'python -B {desktop_runtime.ROOT}/desktop_runtime.py --app-path {tmp_path}/test.app --data-dir {alias} serve\n'
    with mock.patch.object(desktop_runtime.fcntl,'flock',side_effect=[BlockingIOError(),None]), \
         mock.patch.object(desktop_runtime.subprocess,'run',return_value=subprocess.CompletedProcess([],0,command,'')), \
         mock.patch.object(desktop_runtime.os,'kill') as kill:
        desktop_runtime.stop(data)
        kill.assert_called_once_with(12345,desktop_runtime.signal.SIGTERM)


def test_stop_refuses_reused_pid_for_unrelated_process(tmp_path):
    (tmp_path/'desktop-runtime.json').write_text(json.dumps({'pid':12345,'launcher_pid':0,'app_path':str(tmp_path/'test.app')}))
    with mock.patch.object(desktop_runtime.fcntl,'flock',side_effect=BlockingIOError()), \
         mock.patch.object(desktop_runtime.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'unrelated process','')), \
         mock.patch.object(desktop_runtime.os,'kill') as kill:
        with pytest.raises(ValueError,match='不属于'): desktop_runtime.stop(tmp_path)
        kill.assert_not_called()


def test_missing_app_uninstall_removes_only_owned_remote_agent(tmp_path):
    home = tmp_path/'home'; agents = home/'Library/LaunchAgents'; agents.mkdir(parents=True)
    data = tmp_path/'fictional-data'; data.mkdir()
    label = 'org.familyhealth.records.remote.' + hashlib.sha256(str(data.resolve()).encode()).hexdigest()[:16]
    agent = agents/(label+'.plist')
    agent.write_bytes(plistlib.dumps({'Label':label,'FamilyHealthRemoteOwner':'family-health-remote-v1',
                                    'FamilyHealthDataDir':str(data.resolve())}))
    unrelated = agents/'unrelated.plist'; unrelated.write_bytes(b'keep unchanged')
    env = {'HOME':str(home),'INSTALL_ROOT':str(tmp_path/'Applications'),
           'FAMILY_HEALTH_DATA_DIR':str(data)}
    result = invoke('uninstall.sh', env)
    assert result.returncode == 0, result.stdout+result.stderr
    assert not agent.exists()
    assert unrelated.read_bytes() == b'keep unchanged'
    assert data.exists()


def test_missing_app_uninstall_refuses_unowned_remote_agent(tmp_path):
    home = tmp_path/'home'; agents = home/'Library/LaunchAgents'; agents.mkdir(parents=True)
    data = tmp_path/'fictional-data'; data.mkdir()
    label = 'org.familyhealth.records.remote.' + hashlib.sha256(str(data.resolve()).encode()).hexdigest()[:16]
    agent = agents/(label+'.plist')
    original = plistlib.dumps({'Label':label,'FamilyHealthRemoteOwner':'unrelated-service',
                              'FamilyHealthDataDir':str(data.resolve())})
    agent.write_bytes(original)
    result = invoke('uninstall.sh', {'HOME':str(home),'INSTALL_ROOT':str(tmp_path/'Applications'),
                                     'FAMILY_HEALTH_DATA_DIR':str(data)})
    assert result.returncode != 0 and '归属不明' in result.stderr
    assert agent.read_bytes() == original


def test_stdin_install_is_independent_of_working_directory(installed):
    env, tmp = installed
    # 模拟 curl | bash：只有脚本正文、单独工作目录和已校验的本地分发包。
    result = subprocess.run(['bash'], input=(ROOT/'install.sh').read_text(),
                            cwd=tmp, env={**os.environ, **env}, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    app = Path(env['INSTALL_ROOT'])/(env['INSTALL_APP_NAME']+'.app')
    assert (app/'Contents/MacOS/FamilyHealthLauncher').is_file()
    assert invoke('uninstall.sh', env).returncode == 0
