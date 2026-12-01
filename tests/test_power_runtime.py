"""临时虚构数据库与假可执行文件验证防休眠生命周期。"""
from contextlib import closing
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import power_runtime as power


def wait_for(check, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.025)
    assert check()


@pytest.fixture
def sample(tmp_path, monkeypatch):
    data = tmp_path / 'fictional-data'
    data.mkdir()
    with closing(sqlite3.connect(data / 'family.sqlite3')) as db:
        db.execute('CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)')
        db.commit()
    fake = tmp_path / 'fake-caffeinate'
    fake.write_text('#!/usr/bin/python3\n'
        'import json, os, pathlib, sys, time\n'
        'if sys.argv[1:]:\n'
        ' target=pathlib.Path(__file__).with_name("fake-args.json")\n'
        ' temp=target.with_suffix("."+str(os.getpid()))\n'
        ' temp.write_text(json.dumps({"args":sys.argv[1:],"pid":os.getpid()}))\n'
        ' temp.replace(target)\n'
        'while True: time.sleep(.1)\n')
    fake.chmod(0o700)
    monkeypatch.setattr(power, 'CAFFEINATE', str(fake))
    monkeypatch.setattr(power, 'power_source', lambda: 'ac')
    return data, fake


def enabled(data, value=True, method=None):
    with closing(sqlite3.connect(data / 'family.sqlite3')) as db:
        if method is not None:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('outside_config',?)", (json.dumps({'enabled': method != 'off', 'method': method}),))
        power.save_enabled(db, value)


def child(manager):
    return manager._child is not None and manager._child.poll() is None


def test_default_off_creates_no_process_or_runtime_directory(sample):
    data, _ = sample
    with power.Manager(data) as manager:
        time.sleep(.1)
        assert not child(manager)
        assert not (data / 'power-runtime').exists()
        assert power.status(data) == {'enabled': False, 'active': False, 'message': '未生效：开关已关闭。'}


def test_fake_executable_arguments_toggle_and_unrelated_process_untouched(sample):
    data, fake = sample
    stranger = subprocess.Popen([str(fake)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    own = None
    try:
        enabled(data)
        with power.Manager(data) as manager:
            wait_for(lambda: child(manager))
            own = manager._child
            args_path = fake.with_name('fake-args.json')
            wait_for(lambda: args_path.exists() and json.loads(args_path.read_text())['pid'] == own.pid)
            assert json.loads(args_path.read_text())['args'] == ['-s', '-w', str(os.getpid())]
            enabled(data, False)
            wait_for(lambda: own.poll() is not None)
            assert stranger.poll() is None
        assert not (data / 'power-runtime/state.json').exists()
        assert stranger.poll() is None
    finally:
        stranger.terminate()
        stranger.wait(timeout=3)


def test_battery_never_starts_then_ac_starts_and_battery_reaps(sample, monkeypatch):
    data, _ = sample
    source = ['battery']
    monkeypatch.setattr(power, 'power_source', lambda: source[0])
    enabled(data)
    with power.Manager(data) as manager:
        time.sleep(.1)
        assert not child(manager)
        assert '正在用电池' in power.status(data)['message']
        source[0] = 'ac'
        power.notify(data)
        wait_for(lambda: child(manager))
        own = manager._child
        source[0] = 'battery'
        power.notify(data)
        wait_for(lambda: own.poll() is not None)


def test_unknown_power_never_starts(sample, monkeypatch):
    data, _ = sample
    enabled(data)
    monkeypatch.setattr(power, 'power_source', lambda: 'unknown')
    with power.Manager(data) as manager:
        time.sleep(.1)
        assert not child(manager)
        assert '无法确认电源状态' in power.status(data)['message']


def test_same_directory_managers_are_single_instance(sample):
    data, _ = sample
    enabled(data)
    with power.Manager(data) as first, power.Manager(data) as second:
        wait_for(lambda: child(first) or child(second))
        time.sleep(.6)
        assert sum(bool(child(m)) for m in (first, second)) == 1
        holder, waiter = (first, second) if child(first) else (second, first)
        previous = holder._child
        holder.stop()
        wait_for(lambda: child(waiter))
        assert previous.poll() is not None


def test_cloudflare_worker_owns_and_exit_reaps_then_off_hands_to_desktop(sample):
    data, _ = sample
    enabled(data, method='manual')
    with power.Manager(data) as desktop, power.Manager(data, 'remote') as remote:
        wait_for(lambda: child(remote))
        assert not child(desktop)
        own = remote._child
        enabled(data, method='off')
        wait_for(lambda: child(desktop))
        assert own.poll() is not None
        assert not child(remote)
        desktop_child = desktop._child
    assert desktop_child.poll() is not None
    assert not (data / 'power-runtime/state.json').exists()


def test_tailscale_uses_its_main_program_listener_owner(sample):
    data, _ = sample
    enabled(data, method='tailscale')
    with power.Manager(data) as desktop, power.Manager(data, 'remote') as remote:
        wait_for(lambda: child(desktop))
        assert not child(remote)


def test_worker_exit_and_uninstall_service_stop_reaps(sample):
    data, _ = sample
    enabled(data, method='cloudflare')
    manager = power.Manager(data, 'remote').start()
    wait_for(lambda: child(manager))
    own = manager._child
    manager.stop()
    manager.stop()  # 卸载/重复退出均不能影响其他进程。
    assert own.poll() is not None
    assert not (data / 'power-runtime/state.json').exists()


def test_cross_process_lock_prevents_duplicate(sample):
    data, fake = sample
    enabled(data)
    code = '''import signal,sys,time
import power_runtime as p
p.CAFFEINATE=sys.argv[2]
p.power_source=lambda:'ac'
def stop(*args): raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
with p.Manager(sys.argv[1]):
 print('ready', flush=True)
 while True: time.sleep(.1)
'''
    worker = subprocess.Popen([sys.executable, '-c', code, str(data), str(fake)], cwd=Path(power.__file__).parent,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert worker.stdout.readline().strip() == 'ready'
        state = data / 'power-runtime/state.json'
        wait_for(state.exists)
        pid = json.loads(state.read_text())['pid']
        with power.Manager(data) as competitor:
            time.sleep(.7)
            assert not child(competitor)
            assert json.loads(state.read_text())['pid'] == pid
            worker.terminate()
            worker.wait(timeout=5)
            wait_for(lambda: child(competitor))
            assert competitor._child.pid != pid
    finally:
        if worker.poll() is None:
            worker.terminate()
            worker.wait(timeout=5)
        worker.stdout.close()
        worker.stderr.close()


def test_status_requires_held_lock_correct_process_and_real_assertion(sample):
    data, _ = sample
    enabled(data)
    with power.Manager(data) as manager:
        wait_for(lambda: child(manager))
        with patch.object(power, '_assertion_active', return_value=True) as assertion:
            result = power.status(data)
            assert result['active'] and '生效中' in result['message']
            assertion.assert_called_once_with(manager._child.pid, os.getpid())
        with patch.object(power, '_assertion_active', return_value=False):
            assert not power.status(data)['active']
    with patch.object(power, '_assertion_active', return_value=True):
        assert not power.status(data)['active']


def test_assertion_parser_checks_parent_binary_and_exact_pid():
    with patch.object(power.subprocess, 'run', side_effect=[
        Mock(returncode=0, stdout=' 123 /usr/bin/caffeinate\n'),
        Mock(returncode=0, stdout='pid 456(caffeinate): [0x000] 00:00:01 PreventSystemSleep named: "caffeinate command-line tool"\n')]):
        assert power._assertion_active(456, 123)
    with patch.object(power.subprocess, 'run', side_effect=[
        Mock(returncode=0, stdout=' 124 /usr/bin/caffeinate\n')]) as run:
        assert not power._assertion_active(456, 123)
        assert run.call_count == 1
    with patch.object(power.subprocess, 'run', side_effect=[
        Mock(returncode=0, stdout=' 123 /usr/bin/caffeinate\n'),
        Mock(returncode=0, stdout='pid 4567(caffeinate): [0x000] 00:00:01 PreventSystemSleep\n')]):
        assert not power._assertion_active(456, 123)


@pytest.mark.parametrize('text,expected', [("Now drawing from 'AC Power'", 'ac'), ("Now drawing from 'Battery Power'", 'battery'), ('unrecognized', 'unknown')])
def test_power_query_is_read_only(text, expected):
    with patch.object(power.subprocess, 'run', return_value=Mock(returncode=0, stdout=text)) as run:
        assert power.power_source() == expected
        assert run.call_args.args[0] == ['/usr/bin/pmset', '-g', 'batt']


def test_state_write_failure_reaps_and_unlocks(sample):
    data, _ = sample
    enabled(data)
    manager = power.Manager(data)
    original = Path.write_text
    def fail(path, *args, **kwargs):
        if path.name == 'state.tmp':
            raise OSError('fictional full disk')
        return original(path, *args, **kwargs)
    with patch.object(Path, 'write_text', fail), patch.object(power.subprocess, 'Popen', wraps=subprocess.Popen) as popen:
        with pytest.raises(OSError, match='full disk'):
            manager._tick()
        assert popen.call_count == 1
        assert manager._child is None and manager._lock is None
    with power.Manager(data) as replacement:
        wait_for(lambda: child(replacement))
