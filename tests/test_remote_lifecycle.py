"""远程worker故障清理；只用临时数据库和假子进程，不碰系统服务。"""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import sys
import threading
from unittest.mock import Mock, patch

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health
import remote_runtime as runtime


@contextmanager
def worker_fixture(tmp_path, child=None, start_error=None):
    health.initialize(tmp_path)
    with closing(health.open_db(tmp_path / 'family.sqlite3')) as db:
        runtime.save_config(db, {'enabled': True, 'method': 'manual',
            'public_url': 'https://health.example.com', 'port': 29876})
    application = Mock(config={})
    server = Mock()
    child = child or Mock(pid=1234567)
    child.poll.return_value = None
    with patch.object(health, 'create_app', return_value=application), \
         patch('waitress.server.create_server', return_value=server), \
         patch.object(runtime.ai_providers, 'load_key', return_value='fictional-lifecycle-secret'), \
         patch.object(runtime, 'binary_path', return_value=tmp_path / 'fictional-cloudflared'), \
         patch.object(runtime.subprocess, 'Popen', return_value=child, side_effect=start_error) as popen, \
         patch.object(runtime.signal, 'signal'), patch.object(runtime.os, 'umask'):
        yield server, child, popen


def test_state_write_failure_terminates_and_reaps_own_child(tmp_path):
    original_write = Path.write_text
    def write(path, *args, **kwargs):
        if path.name == 'state.json':
            raise OSError('fictional disk unavailable')
        return original_write(path, *args, **kwargs)
    with worker_fixture(tmp_path) as (server, child, popen), patch.object(Path, 'write_text', write):
        with pytest.raises(OSError, match='disk unavailable'):
            runtime.worker(tmp_path)
    popen.assert_called_once()
    child.terminate.assert_called_once_with()
    child.wait.assert_called_once_with(timeout=10)
    child.kill.assert_not_called()
    server.close.assert_called_once_with()
    server.task_dispatcher.shutdown.assert_called_once_with(timeout=2)
    assert not (tmp_path / 'remote-access/state.json').exists()


def test_child_creation_failure_closes_listener_without_pid_actions(tmp_path):
    with worker_fixture(tmp_path, start_error=OSError('fictional executable unavailable')) as (server, child, popen):
        with pytest.raises(OSError, match='executable unavailable'):
            runtime.worker(tmp_path)
    popen.assert_called_once()
    child.terminate.assert_not_called()
    child.kill.assert_not_called()
    server.close.assert_called_once_with()
    server.task_dispatcher.shutdown.assert_called_once_with(timeout=2)
    assert not (tmp_path / 'remote-access/state.json').exists()


def test_normal_shutdown_watcher_does_not_signal_worker_again(tmp_path):
    exited = threading.Event()
    waiter_done = threading.Event()
    child = Mock(pid=1234567)
    def wait(timeout=None):
        assert exited.wait(timeout=2)
        if timeout is None:
            waiter_done.set()
        return 0
    child.wait.side_effect = wait
    child.terminate.side_effect = exited.set
    threads = []
    real_thread = threading.Thread
    def make_thread(*args, **kwargs):
        thread = real_thread(*args, **kwargs)
        threads.append(thread)
        return thread
    with worker_fixture(tmp_path, child=child) as (server, _, _), patch.object(runtime.os, 'kill') as kill, patch.object(threading, 'Thread', side_effect=make_thread):
        runtime.worker(tmp_path)
        assert waiter_done.wait(timeout=2)
        # watcher在child.wait返回之后检查stopping；等该线程完成再查没有误发信号。
        for thread in threads:
            thread.join(timeout=2)
            assert not thread.is_alive()
        kill.assert_not_called()
    child.terminate.assert_called_once()
    server.close.assert_called_once()
    assert not (tmp_path / 'remote-access/state.json').exists()


def test_nested_metadata_tokens_never_enter_database(tmp_path):
    database = sqlite3.connect(tmp_path / 'fixture.sqlite3')
    database.execute('CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)')
    secret = 'fictional-nested-secret-never-persist'
    runtime.save_config(database, {'enabled': False, 'method': 'cloudflare',
        'api_token': secret, 'tunnel_token': secret,
        'metadata': {'hostname': 'health.example.com', 'owner_id': 'fictional-owner',
                     'api_token': secret, 'nested': {'tunnel_token': secret},
                     'account_id': {'token': secret}}})
    text = database.execute("SELECT value FROM settings WHERE key='outside_config'").fetchone()[0]
    assert secret not in text
    assert json.loads(text)['metadata'] == {'hostname': 'health.example.com', 'owner_id': 'fictional-owner'}
    database.close()
    assert secret.encode() not in (tmp_path / 'fixture.sqlite3').read_bytes()


def test_command_configuration_failure_also_closes_created_listener(tmp_path):
    with worker_fixture(tmp_path) as (server, child, popen), patch.object(runtime, 'isolated_command', side_effect=OSError('fictional config write unavailable')):
        with pytest.raises(OSError, match='config write unavailable'):
            runtime.worker(tmp_path)
    popen.assert_not_called()
    child.terminate.assert_not_called()
    server.close.assert_called_once_with()
    server.task_dispatcher.shutdown.assert_called_once_with(timeout=2)


def test_child_ignoring_terminate_is_killed_and_reaped(tmp_path):
    original_write = Path.write_text
    def write(path, *args, **kwargs):
        if path.name == 'state.json':
            raise OSError('fictional state unavailable')
        return original_write(path, *args, **kwargs)
    with worker_fixture(tmp_path) as (server, child, _), patch.object(Path, 'write_text', write):
        child.wait.side_effect = [runtime.subprocess.TimeoutExpired('fictional-cloudflared', 10), 0]
        with pytest.raises(OSError, match='state unavailable'):
            runtime.worker(tmp_path)
    child.terminate.assert_called_once_with()
    child.kill.assert_called_once_with()
    assert child.wait.call_count == 2
    server.close.assert_called_once_with()
    server.task_dispatcher.shutdown.assert_called_once_with(timeout=2)


def test_state_unlink_failure_does_not_skip_server_cleanup(tmp_path):
    original_unlink = Path.unlink
    def unlink(path, *args, **kwargs):
        if path.name == 'state.json':
            raise OSError('fictional unlink unavailable')
        return original_unlink(path, *args, **kwargs)
    with worker_fixture(tmp_path, start_error=OSError('fictional startup unavailable')) as (server, _, _), patch.object(Path, 'unlink', unlink):
        with pytest.raises(OSError, match='startup unavailable'):
            runtime.worker(tmp_path)
    server.close.assert_called_once_with()
    server.task_dispatcher.shutdown.assert_called_once_with(timeout=2)
