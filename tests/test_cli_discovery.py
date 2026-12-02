"""CLI detection uses no real accounts or model requests."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai_providers import cli_discovery as cli
import ai_providers as ai


def test_bundle_id_discovers_renamed_desktop_native(tmp_path):
    app = tmp_path/'Renamed.app'
    executable = app/'Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
    executable.parent.mkdir(parents=True); executable.write_bytes(b'\xcf\xfa\xed\xfe'); executable.chmod(0o700)
    cli.desktop_candidates.cache_clear()
    try:
        with patch.object(cli.sys, 'platform', 'darwin'), patch.object(cli.subprocess, 'run', return_value=subprocess.CompletedProcess([],0,str(app)+'\n','')) as run, patch.object(cli.shutil,'which',return_value=None), patch.object(cli,'folders',return_value=()):
            assert cli.candidates('codex') == [str(executable)]
            assert "com.openai.codex" in run.call_args_list[0].args[0][1]
    finally: cli.desktop_candidates.cache_clear()


def test_native_preferred_and_broken_candidate_falls_back(tmp_path):
    script=tmp_path/'codex-script'; script.write_text('#!/usr/bin/env node\n');script.chmod(0o700)
    binary=tmp_path/'codex-native';binary.write_bytes(b'\xcf\xfa\xed\xfe');binary.chmod(0o700)
    with patch.object(cli.shutil,'which',return_value=str(script)),patch.object(cli,'desktop_candidates',return_value=(str(binary),)),patch.object(cli,'folders',return_value=()):
        assert cli.candidates('codex') == [str(binary),str(script)]
        with patch.object(cli,'safe_capabilities',return_value=True),patch.object(cli,'login_state',return_value=(None,'')),patch.object(cli,'probe',side_effect=[(1,''),(0,'codex-cli 1.2.3')]): assert cli.find('codex')==str(script)


def test_minimum_gui_path_node_shebang_executes_without_shell_change(tmp_path):
    # A real node interpreter outside the incoming PATH executes the npm-style shim.
    node = cli.node_path()
    assert node
    script=tmp_path/'codex'; script.write_text('#!/usr/bin/env node\nconsole.log("codex-cli 1.2.3")\n');script.chmod(0o700)
    with patch.dict(os.environ,{'PATH':'/usr/bin:/bin'},clear=False),patch.object(cli,'node_path',return_value=node):
        code,text=cli.probe([str(script),'--version'])
        assert code==0 and '1.2.3' in text
        assert os.environ['PATH']=='/usr/bin:/bin'


def test_unknown_auth_command_is_never_sent_to_legacy_client():
    with patch.object(cli,'probe',return_value=(0,'Commands:\n  doctor   Check version\n')) as probe:
        logged,reason=cli.login_state('claude','/fictional/claude')
        assert not logged and '未提供' in reason
        assert probe.call_count==1 and probe.call_args.args[0][1:]==['--help']


def test_codex_and_new_claude_auth_status_positive_and_negative():
    with patch.object(cli,'probe',return_value=(0,'Logged in using ChatGPT')): assert cli.login_state('codex','/fictional')[0]
    with patch.object(cli,'probe',return_value=(1,'Not logged in')): assert not cli.login_state('codex','/fictional')[0]
    for logged in (True,False):
        with patch.object(cli,'probe',side_effect=[(0,'  auth  authentication'),(0,'  status  Show status'),(0,json.dumps({'loggedIn':logged}))]):
            assert cli.login_state('claude','/fictional')[0] is logged


def test_four_states_have_actions_and_no_raw_client_output():
    def found(provider):return None if provider=='codebuddy' else '/fictional/'+provider
    with patch.object(ai,'_find_cli',side_effect=found),patch.object(cli,'candidates',return_value=[]),patch.object(ai,'_agy_customizations_present',return_value=True),patch.object(cli,'login_state',side_effect=lambda provider,path:(provider=='codex','尚未登录')):
        rows={r['id']:r for r in ai.detect()}
        assert [rows[k]['state'] for k in ('codex','claude','antigravity','codebuddy')]==['ready','not_logged_in','disabled','not_installed']
        assert all(rows[k]['next_step'] for k in ('codex','claude','antigravity','codebuddy'))


def test_legacy_handshake_sends_no_user_message(tmp_path):
    script=tmp_path/'claude'
    captured=tmp_path/'request'
    script.write_text('#!'+str(Path(sys.executable).resolve())+'\nimport json,sys,pathlib\nx=json.loads(sys.stdin.read());pathlib.Path('+repr(str(captured))+').write_text(json.dumps(x))\nprint(json.dumps({"type":"control_response","response":{"request_id":x["request_id"],"subtype":"success","response":{"account":{"tokenSource":"none"}}}}))\n')
    script.chmod(0o700)
    result=cli._legacy_claude_probe(str(script),{},tmp_path)
    assert result['known'] and not result['logged_in']
    assert json.loads(captured.read_text())['request']=={'subtype':'initialize'}
    assert 'email' not in result


def test_discovery_time_is_within_structured_deadline(tmp_path):
    import time
    script=tmp_path/'codex'
    script.write_text('#!/bin/sh\nsleep 2\necho codex-cli 1.2.3\n');script.chmod(0o700)
    with patch.object(cli,'candidates',return_value=[str(script)]),ai.using({'provider':'codex','consent':True}):
        started=time.monotonic()
        assert ai.structured({}, {'type':'object'}, 'fictional', timeout=.15)=={}
        assert time.monotonic()-started < .8
        assert '超时' in ai._STATUS.get()


def test_logged_in_script_wins_over_logged_out_native():
    with patch.object(cli,'candidates',return_value=['/native','/npm']),patch.object(cli,'probe',return_value=(0,'1.2.3')),patch.object(cli,'safe_capabilities',return_value=True),patch.object(cli,'login_state',side_effect=[(False,''),(True,'')]):
        assert cli.find('codex')=='/npm'


def test_connection_generic_failure_is_not_authentication_failure():
    with patch.object(ai,'structured',return_value={}):
        ai._STATUS.set('客户端执行失败；请检查版本、登录和网络。')
        assert ai.test_connection({'provider':'codex','consent':True})['state']=='failed'
