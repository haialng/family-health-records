"""Independent regressions for CLI review findings; no accounts or AI requests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_providers as ai
from ai_providers import cli_discovery as cli


class ProcessOutput:
    returncode = 0
    pid = 987654321

    def __init__(self, stdout='', stderr=''):
        self.stdout = stdout
        self.stderr = stderr

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def communicate(self, *args, **kwargs):
        return self.stdout, self.stderr


@pytest.mark.parametrize('source', [
    None, [], 'unknown',
    {'type': 'control_response', 'response': None},
    {'type': 'control_response', 'response': []},
    {'type': 'control_response', 'response': 'unknown'},
    {'type': 'control_response', 'response': {
        'request_id': 'family-health-local-auth-status', 'subtype': 'success',
        'response': {'account': {'tokenSource': []}}}},
    {'type': 'control_response', 'response': {
        'request_id': 'family-health-local-auth-status', 'subtype': 'success',
        'response': {'account': {'apiKeySource': {}}}}},
])
def test_legacy_unexpected_json_is_unknown_without_exception(source, tmp_path):
    with patch.object(cli.subprocess, 'Popen', return_value=ProcessOutput(json.dumps(source)+'\n')):
        result = cli._legacy_claude_probe('/fictional/claude', {}, tmp_path)
    assert result['known'] is False
    assert result['logged_in'] is False


def test_auth_json_is_parsed_separately_from_stderr():
    responses = iter([
        ProcessOutput('  auth  authentication\n'),
        ProcessOutput('  status  authentication status\n'),
        ProcessOutput('{"loggedIn":true}\n', 'Warning: harmless startup diagnostic\n'),
    ])
    with patch.object(cli, 'environment', return_value={}), patch.object(cli.subprocess, 'Popen', side_effect=lambda *a, **kw: next(responses)):
        logged, reason = cli.login_state('claude', '/fictional/claude')
    assert logged is True
    assert reason == ''


@pytest.mark.parametrize('status, recently, expected', [
    (None, False, 'disabled'), (None, True, 'ready'),
    (False, True, 'not_logged_in'), (False, False, 'not_logged_in'),
])
def test_unknown_and_negative_auth_stay_distinct_with_connection_receipt(status, recently, expected):
    with patch.object(ai, '_find_cli', return_value='/fictional/cli'), patch.object(ai, '_agy_customizations_present', return_value=False), patch.object(cli, 'login_state', return_value=(status, 'fictional status')), patch.object(cli, 'recently_connected', return_value=recently):
        rows = {item['id']: item for item in ai.detect()}
    assert rows['claude']['state'] == expected
    if status is None:
        assert rows['claude']['status'] == ('已安装且可用' if recently else '待测试连接')
    elif status is False:
        assert rows['claude']['status'] == '还没登录'


def test_recent_connection_cannot_override_antigravity_isolation():
    with patch.object(ai, '_find_cli', return_value='/fictional/agy'), patch.object(ai, '_agy_customizations_present', return_value=True), patch.object(ai, '_agy_customization_details', return_value=['Hook：~/fictional/hooks.json']), patch.object(cli, 'login_state', return_value=(None, 'unknown')), patch.object(cli, 'recently_connected', return_value=True):
        row = next(item for item in ai.detect() if item['id'] == 'antigravity')
    assert row['state'] == 'disabled'
    assert 'Hook' in row['reason']


@pytest.mark.parametrize('message, expected', [
    ('客户端执行失败；请检查版本、登录和网络。', 'failed'),
    ('客户端尚未登录或登录失效。', 'not_logged_in'),
    ('API 认证失败。', 'not_logged_in'),
    ('客户端额度或服务容量不足。', 'quota_exceeded'),
    ('整理超时；原件仍可继续归档。', 'timeout'),
])
def test_connection_error_classes_are_distinct(message, expected):
    with patch.object(ai, 'structured', return_value={}), patch.object(cli, 'remember_connection'):
        ai._STATUS.set(message)
        result = ai.test_connection({'provider': 'codex', 'consent': True})
    assert result['state'] == expected


def test_spotlight_timeout_does_not_poison_future_discovery():
    cli.desktop_candidates.cache_clear()
    try:
        with patch.object(cli.sys, 'platform', 'darwin'), patch.object(cli.subprocess, 'run', side_effect=subprocess.TimeoutExpired(['mdfind'], .01)):
            with cli.bounded(.01):
                assert cli.desktop_candidates('codex') == ()
        with patch.object(cli.sys, 'platform', 'darwin'), patch.object(cli.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '/fictional/Available.app\n', '')) as run:
            assert cli.desktop_candidates('codex')
            assert run.call_count > 0
    finally:
        cli.desktop_candidates.cache_clear()


def test_spotlight_complete_cache_expires():
    clock = [10.0]
    cli.desktop_candidates.cache_clear()
    try:
        with patch.object(cli, 'monotonic', side_effect=lambda: clock[0]), patch.object(cli.sys, 'platform', 'darwin'), patch.object(cli.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '/fictional/Available.app\n', '')) as run:
            first = cli.desktop_candidates('codex')
            count = run.call_count
            assert cli.desktop_candidates('codex') == first
            assert run.call_count == count
            clock[0] += 31
            assert cli.desktop_candidates('codex') == first
            assert run.call_count > count
    finally:
        cli.desktop_candidates.cache_clear()


def test_logged_in_script_wins_after_unsafe_or_logged_out_native():
    with patch.object(cli, 'candidates', return_value=['/unsafe-native', '/logged-out-native', '/ready-script']), patch.object(cli, 'probe', return_value=(0, '1.2.3')), patch.object(cli, 'safe_capabilities', side_effect=[False, True, True]), patch.object(cli, 'login_state', side_effect=[(False, ''), (True, '')]):
        assert cli.find('codex') == '/ready-script'


def test_broken_native_node_falls_back_to_working_candidate(tmp_path):
    bad = tmp_path/'bad'/'node'
    good = tmp_path/'good'/'node'
    bad.parent.mkdir(); good.parent.mkdir()
    bad.write_bytes(b'\xcf\xfa\xed\xfe')
    good.write_bytes(b'\xcf\xfa\xed\xfe')
    bad.chmod(0o700); good.chmod(0o700)
    with patch.object(cli.shutil, 'which', return_value=str(bad)), patch.object(cli, 'folders', return_value=(good.parent,)), patch.object(Path, 'glob', return_value=[]), patch.object(cli, 'probe', side_effect=[(17, ''), (0, 'v22.1.0\n')]) as probe:
        assert cli.node_path() == str(good.resolve())
        assert probe.call_count == 2


def test_probe_does_not_start_client_after_environment_exhausts_deadline():
    clock = [10.0]
    def slow_environment(*args):
        clock[0] += .2
        return {}
    with patch.object(cli, 'monotonic', side_effect=lambda: clock[0]), patch.object(cli, 'environment', side_effect=slow_environment), patch.object(cli.subprocess, 'Popen', return_value=ProcessOutput('1.2.3')) as popen:
        with cli.bounded(.1):
            code, output = cli.probe(['/fictional/cli', '--version'])
    assert code is None
    assert output == ''
    popen.assert_not_called()


def test_runtime_node_discovery_obeys_remaining_structured_deadline():
    class SlowNode(ProcessOutput):
        def communicate(self, *args, timeout=None, **kwargs):
            if timeout is not None:
                time.sleep(timeout)
                raise subprocess.TimeoutExpired(['/fictional/node', '--version'], timeout)
            return '', ''
    def node_path():
        cli.probe(['/fictional/node', '--version'], timeout=.3, env={}, stdout_only=True)
        return None
    with patch.object(ai, '_find_cli', return_value='/fictional/codex'), patch.object(cli, 'node_path', side_effect=node_path), patch.object(cli.subprocess, 'Popen', return_value=SlowNode()), patch.object(cli.os, 'killpg'):
        started = time.monotonic()
        assert ai._run_cli('codex', {}, {'type': 'object'}, 'fictional', .05, {}) == {}
        elapsed = time.monotonic() - started
    assert elapsed < .18
    assert '超时' in ai._STATUS.get()


def test_local_connection_receipt_expires_and_failure_clears_it(tmp_path):
    clock = [10.0]
    with patch.dict(cli._VERIFIED, {}, clear=True), patch.object(cli, 'monotonic', side_effect=lambda: clock[0]), patch.object(Path, 'home', return_value=tmp_path):
        cli.remember_connection('claude', '/fictional/claude', True)
        assert cli.recently_connected('claude', '/fictional/claude')
        assert not cli.recently_connected('codex', '/fictional/claude')
        clock[0] += 301
        assert not cli.recently_connected('claude', '/fictional/claude')
        cli.remember_connection('claude', '/fictional/claude', True)
        assert cli.recently_connected('claude', '/fictional/claude')
        cli.remember_connection('claude', '/fictional/claude', False)
        assert not cli.recently_connected('claude', '/fictional/claude')


@pytest.mark.parametrize('field', ['loggedIn', 'logged_in'])
@pytest.mark.parametrize('exitcode, logged, expected', [(0, True, True), (0, False, False), (1, True, None), (1, False, False)])
def test_auth_positive_json_also_requires_successful_exit(field, exitcode, logged, expected):
    responses = [(0, '  auth  authentication'), (0, '  status  Show status'),
                 (exitcode, json.dumps({field: logged}))]
    with patch.object(cli, 'probe', side_effect=responses):
        state, reason = cli.login_state('claude', '/fictional/claude')
    assert state is expected
    if expected is None:
        assert reason


def test_antigravity_privacy_status_names_actual_category_and_directory(tmp_path):
    hook = tmp_path/'.gemini/config/hooks.json'
    hook.parent.mkdir(parents=True)
    hook.write_text('fictional content must not be opened')
    with patch.object(Path, 'home', return_value=tmp_path), patch.object(ai, '_find_cli', return_value='/fictional/agy'):
        row = next(item for item in ai.detect() if item['id'] == 'antigravity')
    assert row['status'] == '为保护隐私已停用'
    assert 'Hook' in row['reason'] and '~/.gemini/config/hooks.json' in row['reason']


def test_found_but_unstartable_client_requires_install_check():
    with patch.object(ai, '_find_cli', return_value=None), patch.object(cli, 'candidates', return_value=['/fictional/cli']):
        rows = {item['id']: item for item in ai.detect()}
    assert rows['codex']['status'] == '需要检查安装'
