"""登录恢复策略：永久配置错误成功退出，临时进程故障失败退出。"""
from contextlib import closing
import json
import plistlib
from unittest.mock import Mock, patch

import pytest
import app as health
import remote_runtime as runtime
from test_remote_lifecycle import worker_fixture


@pytest.mark.parametrize('config,token,code', [
    ({'enabled': True, 'method': 'manual', 'public_url': 'https://health.example.com', 'port': 29876}, '', 'missing_token'),
    ({'enabled': True, 'method': 'manual', 'public_url': 'http://invalid', 'port': 29876}, 'fictional', 'invalid_config'),
    ({'enabled': True, 'method': 'manual', 'public_url': 'https://health.example.com', 'port': 2}, 'fictional', 'invalid_config'),
    ({'enabled': True, 'method': 'unknown'}, 'fictional', 'invalid_config'),
])
def test_permanent_failure_returns_success_without_child(tmp_path, config, token, code):
    health.initialize(tmp_path)
    with closing(health.open_db(tmp_path / 'family.sqlite3')) as db:
        runtime.save_config(db, config)
    with patch.object(runtime, 'binary_path', return_value=tmp_path / 'fake'), \
         patch.object(runtime.ai_providers, 'load_key', return_value=token), \
         patch.object(runtime.subprocess, 'Popen') as popen:
        assert runtime.worker(tmp_path) is None
        popen.assert_not_called()
    assert json.loads((tmp_path / 'remote-access/error.json').read_text()) == {'code': code}
    assert runtime.status_message(tmp_path) == runtime.STATUS_MESSAGES[code]


def test_corrupt_configuration_returns_success_and_fixed_message(tmp_path):
    health.initialize(tmp_path)
    with closing(health.open_db(tmp_path / 'family.sqlite3')) as db, db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('outside_config','[1]')")
    assert runtime.worker(tmp_path) is None
    assert runtime.status_message(tmp_path) == runtime.STATUS_MESSAGES['invalid_config']


def test_cloudflared_unexpected_exit_is_failure_even_if_child_exits_zero(tmp_path):
    handlers = {}
    class InlineThread:
        def __init__(self, target, **kwargs): self.target = target
        def start(self): self.target()
    def signal_handler(signum, callback): handlers[signum] = callback
    def own_signal(pid, signum):
        assert pid == runtime.os.getpid()
        handlers[signum](signum, None)
    with worker_fixture(tmp_path), patch('power_runtime.Manager'), \
         patch('threading.Thread', InlineThread), \
         patch.object(runtime.signal, 'signal', side_effect=signal_handler), \
         patch.object(runtime.os, 'kill', side_effect=own_signal):
        with pytest.raises(SystemExit) as exited:
            runtime.worker(tmp_path)
        assert exited.value.code == 1


def test_network_start_failure_propagates_for_launchd_retry(tmp_path):
    with worker_fixture(tmp_path, start_error=OSError('fictional temporary network failure')), patch('power_runtime.Manager'):
        with pytest.raises(OSError): runtime.worker(tmp_path)
    assert runtime.status_message(tmp_path) == ''


def test_waitress_swallowing_signal_still_results_in_failed_exit(tmp_path):
    import threading
    ready = threading.Event()
    handlers = {}
    class DelayedThread:
        def __init__(self, target, **kwargs): self.target = target
        def start(self): targets.append(self.target)
    targets = []
    def signal_handler(signum, callback): handlers[signum] = callback
    def own_signal(pid, signum): handlers[signum](signum, None)
    with worker_fixture(tmp_path) as (server, _, _), patch('power_runtime.Manager'), \
         patch('threading.Thread', DelayedThread), \
         patch.object(runtime.signal, 'signal', side_effect=signal_handler), \
         patch.object(runtime.os, 'kill', side_effect=own_signal):
        def swallow():
            try: targets[0]()
            except SystemExit: pass  # 与真实Waitress.run相同。
        server.run.side_effect = swallow
        with pytest.raises(SystemExit) as exited: runtime.worker(tmp_path)
        assert exited.value.code == 1


def test_launchd_only_retries_failure_and_throttles(tmp_path):
    path = tmp_path / 'own.plist'
    with patch.object(runtime, 'agent_file', return_value=path), \
         patch.object(runtime, 'binary_path'), \
         patch.object(runtime.subprocess, 'run', return_value=Mock(returncode=0)):
        runtime.set_agent(tmp_path / 'data', True)
    item = plistlib.loads(path.read_bytes())
    assert item['KeepAlive'] == {'SuccessfulExit': False}
    assert item['RunAtLoad'] is True and item['ThrottleInterval'] >= 30


def test_user_reenable_kickstarts_successfully_exited_owned_job(tmp_path):
    path = tmp_path / 'own.plist'
    with patch.object(runtime, 'agent_file', return_value=path), \
         patch.object(runtime, 'binary_path'), \
         patch.object(runtime.subprocess, 'run', return_value=Mock(returncode=0)) as run:
        runtime.set_agent(tmp_path / 'data', True)
        runtime.set_agent(tmp_path / 'data', True)
    assert any(call.args[0][1] == 'kickstart' for call in run.call_args_list)


def test_main_login_remains_single_run_and_does_not_wait_for_internet(tmp_path):
    import desktop_runtime
    path = tmp_path / 'desktop.plist'
    bundle = tmp_path / 'fixture.app'
    executable = bundle / 'Contents/MacOS/FamilyHealthLauncher'
    executable.parent.mkdir(parents=True); executable.touch()
    with patch.object(desktop_runtime, 'login_file', return_value=path), \
         patch.object(desktop_runtime.subprocess, 'run', return_value=Mock(returncode=0)):
        desktop_runtime.set_login(True, tmp_path / 'data', bundle)
    item = plistlib.loads(path.read_bytes())
    assert item['KeepAlive'] is False and item['RunAtLoad'] is True
    assert 'NetworkState' not in item
