"""独立复核：登录网络重试与户主关闭操作串行，错误状态不保存异常内容。"""
from contextlib import closing
import json
import threading
from unittest.mock import Mock, patch

import app as health
import lan_access
import remote_runtime as runtime


def test_tailscale_retry_cannot_reopen_listener_after_concurrent_disable(tmp_path):
    health.initialize(tmp_path)
    application = Mock(config={'DB_PATH': tmp_path / 'family.sqlite3'}, extensions={})
    local = Mock()
    lan = Mock()
    outside = Mock(listeners=[])
    entering = threading.Event()
    release = threading.Event()
    configured = threading.Event()
    disabled = threading.Event()
    errors = []

    def save(allow):
        with closing(health.open_db(tmp_path / 'family.sqlite3')) as db:
            runtime.save_config(db, {'enabled': allow, 'method': 'tailscale'})

    def configure(allow):
        if allow:
            entering.set()
            assert release.wait(3)
            outside.listeners = ['fictional-listener']
            configured.set()
        else:
            outside.listeners = []
    outside.configure.side_effect = configure

    def disable():
        try:
            # 与真实设置页相同：同一个数据目录操作锁覆盖监听关闭和配置保存。
            with runtime.operation(tmp_path):
                outside.configure(False)
                save(False)
        except BaseException as error:
            errors.append(error)
        finally:
            disabled.set()

    def run():
        assert entering.wait(7), '登录网络重试没有运行'
        worker = threading.Thread(target=disable)
        worker.start()
        try:
            # 若缺少操作锁，关闭会在这里完成，随后重试错误地重新打开监听。
            disabled.wait(.1)
            release.set()
            assert configured.wait(3)
            assert disabled.wait(3)
            assert not errors
            assert outside.listeners == []
            with closing(health.open_db(tmp_path / 'family.sqlite3')) as db:
                assert runtime.load_config(db)['enabled'] is False
        finally:
            release.set()
            worker.join(timeout=3)
    local.run.side_effect = run

    with patch.object(lan_access, 'create_server', return_value=local), \
         patch.object(lan_access, 'ListenerManager', return_value=lan), \
         patch('tailscale_access.ListenerManager', return_value=outside), \
         patch('power_runtime.Manager'), \
         patch.object(lan_access.wasyncore, 'close_all'):
        # 初始没有网络设置；登录就绪回调之后开启，再由重试线程处理。
        lan_access.run_app(application, 29878, ready_callback=lambda: save(True))


def test_keychain_exception_exits_success_and_only_fixed_code_is_persisted(tmp_path):
    health.initialize(tmp_path)
    with closing(health.open_db(tmp_path / 'family.sqlite3')) as db:
        runtime.save_config(db, {'enabled': True, 'method': 'manual',
                                'public_url': 'https://health.example.com', 'port': 29877})
    secret = 'fictional-private-keychain-error-never-persist'
    with patch.object(runtime, 'binary_path', return_value=tmp_path / 'fake-cloudflared'), \
         patch.object(runtime.ai_providers, 'load_key', side_effect=RuntimeError(secret)), \
         patch.object(runtime.subprocess, 'Popen') as popen:
        assert runtime.worker(tmp_path) is None
        popen.assert_not_called()
    value = (tmp_path / 'remote-access/error.json').read_text()
    assert json.loads(value) == {'code': 'keychain_unavailable'}
    assert secret not in value
    assert runtime.status_message(tmp_path) == runtime.STATUS_MESSAGES['keychain_unavailable']


def test_status_does_not_render_unrecognized_or_arbitrary_error_text(tmp_path):
    base = runtime.remote_directory(tmp_path)
    (base / 'error.json').write_text(json.dumps({'code': '<script>fictional</script>',
                                              'message': 'fictional-sensitive-error'}))
    assert runtime.status_message(tmp_path) == ''
