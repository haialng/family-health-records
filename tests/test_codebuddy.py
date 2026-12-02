"""Independent CodeBuddy integration; every request and executable is fictional."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic, sleep
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_providers as ai
from ai_providers import codebuddy as cb
from ai_providers import cli_discovery as cli
from ai_providers.privacy import SCHEMA


@pytest.fixture
def setup(tmp_path):
    config = {'provider': 'codebuddy', 'consent': True,
              'codebuddy_profile': str(tmp_path/'data'/'ai'/'codebuddy-profile'), 'codebuddy_site': 'cn'}
    result = {key: [] if spec['type'] == 'array' else '' for key, spec in SCHEMA['properties'].items()}
    result.update(hospital='虚构青叶医院', diagnosis=['胃炎？待排'], treatment=['适量休息。'])
    return tmp_path, config, result


def fake(root, result, mode='success', capabilities=True, canary=None):
    capture = root/'capture.json'
    script = root/'codebuddy'
    body = '''import json,os,sys,time,subprocess
from pathlib import Path
args=sys.argv[1:]
if '--version' in args:
    print('CodeBuddy CLI 2.176.0');raise SystemExit(0)
if '--help' in args:
    print(HELP);raise SystemExit(0)
source=sys.stdin.read()
assert '--json-schema' not in args
assert args[args.index('--tools')+1] == ''
assert args[args.index('--setting-sources')+1] == 'none'
assert json.loads(args[args.index('--settings')+1]) == {'hooks':{},'enabledPlugins':{}}
assert json.loads(args[args.index('--mcp-config')+1]) == {'mcpServers':{}}
assert args[args.index('--max-turns')+1] == '1'
assert '--no-session-persistence' in args
assert os.environ['HOME'] == os.environ['CODEBUDDY_CONFIG_DIR']
assert os.environ['CODEBUDDY_DISABLE_PARENT_MEMORY'] == '1'
assert os.environ['CODEBUDDY_API_KEY_HELPER_DISABLED'] == '1'
assert os.environ['CODEBUDDY_DISABLE_CUSTOM_MODELS_FILE'] == '1'
canary_denied = None
if CANARY:
    try:Path(CANARY).read_text();canary_denied=False
    except PermissionError:canary_denied=True
capture={'args':args,'stdin':source,'cwd':os.getcwd(),'files':os.listdir('.'),
         'home':os.environ['HOME'],'env_names':sorted(os.environ),
         'api_key_present':bool(os.environ.get('CODEBUDDY_API_KEY')),'canary_denied':canary_denied}
Path(CAPTURE).write_text(json.dumps(capture))
if MODE=='auth':
    print('Authentication required. Please use /login command to sign in to your account',file=sys.stderr);raise SystemExit(0)
if MODE=='quota':
    print('quota exceeded',file=sys.stderr);raise SystemExit(0)
if MODE=='invalid':print('not JSON');raise SystemExit(0)
if MODE=='timeout':
    time.sleep(10)
if MODE=='oversized':print('x'*3000000);raise SystemExit(0)
if MODE=='auth_success_payload':
    print('Authentication required',file=sys.stderr)
if MODE=='permission':print('HTTP 403 Forbidden',file=sys.stderr);raise SystemExit(3)
if MODE=='network':print('DNS network failure',file=sys.stderr);raise SystemExit(3)
print(json.dumps({'result':json.dumps(RESULT,ensure_ascii=False),'is_error':False},ensure_ascii=False))
'''
    script.write_text('#!'+str(Path(sys.executable).resolve())+'\nHELP='+repr(' '.join(cb.FLAGS) if capabilities else '--output-format')+
        '\nRESULT='+repr(result)+'\nMODE='+repr(mode)+'\nCAPTURE='+repr(str(capture))+'\nCANARY='+repr(str(canary) if canary else None)+
        '\nPID='+repr(str(root/'child.pid'))+'\n'+body)
    script.chmod(0o700)
    return str(script), capture


def call(setup, mode='success', result=None, timeout=5, test=True, canary=None):
    root, config, expected = setup
    path, capture = fake(root, expected if result is None else result, mode=mode, canary=canary)
    with patch.object(ai, '_find_cli', return_value=path):
        if test:
            response=ai.test_connection(config, timeout)
        else:
            with ai.using(config):
                response=ai.extract(cb.SAMPLE_SOURCE, 'medical', timeout)
    return response, capture, path


def test_fictional_full_schema_sample_makes_ready_and_preserves_uncertainty(setup):
    response, capture, path=call(setup)
    assert response['ok'], response
    root, config, result=setup
    row=cb.status(config,path)
    assert row['state']=='ready' and row['sample_validation']
    assert row['auth']=='confirmed_by_fictional_sample'
    assert row['verification']['json_envelope_verified'] is True
    assert row['verification']['schema_verified'] is True
    assert row['verification']['sample_uncertainty_preserved'] is True
    if sys.platform=='darwin':
        assert row['verification']['workspace_access_denied_verified']=='os_policy_applied'
    captured=json.loads(capture.read_text())
    assert captured['files']==[]
    assert '胃炎？待排' in captured['stdin']
    assert '胃炎' not in ' '.join(captured['args'])
    assert not Path(captured['cwd']).exists()
    result,_,_=call(setup,test=False)
    assert result['diagnosis']==['胃炎？待排']


@pytest.mark.parametrize('mode,state', [('auth','not_logged_in'),('auth_success_payload','not_logged_in'),
    ('quota','quota_exceeded'),('invalid','failed'),('permission','failed'),('network','failed'),('oversized','failed')])
def test_zero_exit_stderr_auth_and_other_failures_do_not_make_ready(setup,mode,state):
    response, capture, path=call(setup,mode)
    assert not response['ok'] and response['state']==state, response
    row=cb.status(setup[1],path)
    assert not row['available'] and row['state']!='ready'
    if mode.startswith('auth'):
        assert row['state']=='not_logged_in' and row['auth']=='required'


@pytest.mark.parametrize('change', ['uncertainty','schema','hospital'])
def test_bad_sample_rejects_ready(setup,change):
    result=dict(setup[2])
    if change=='uncertainty':result['diagnosis']=['胃炎待排']
    if change=='schema':result['extra']='unexpected'
    if change=='hospital':result['hospital']='another hospital'
    response,_,path=call(setup,result=result)
    assert not response['ok']
    assert not cb.status(setup[1],path)['available']


def test_timeout_kills_descendant_and_releases_extraction_lock(setup):
    started=monotonic()
    response,_,_=call(setup,'timeout',timeout=1)
    assert response['state']=='timeout',response
    assert monotonic()-started<2
    assert ai.EXTRACTION_LOCK.acquire(timeout=.05)
    ai.EXTRACTION_LOCK.release()
    assert call(setup)[0]['ok']


@pytest.mark.parametrize('name', ['hooks.json','plugins','mcp_config.json','rules','AGENTS.md','.mcp.json'])
def test_custom_profile_files_are_rejected_before_request(setup,name):
    root,config,result=setup
    profile=cb.profile_path(config,True)
    (profile/name).write_text('fictional configuration')
    response,capture,_=call(setup)
    assert not response['ok']
    assert not capture.exists()


@pytest.mark.parametrize('value', [{'hooks':{}},{'enabledPlugins':{}},{'mcpServers':{}},{'rules':[]},{'apiKeyHelper':'fictional'}])
def test_custom_profile_settings_are_rejected(setup,value):
    profile=cb.profile_path(setup[1],True)
    (profile/'settings.json').write_text(json.dumps(value))
    response,capture,_=call(setup)
    assert not response['ok'] and not capture.exists()


def test_credentials_are_never_read_by_profile_inspection(setup):
    profile=cb.profile_path(setup[1],True)
    auth=profile/'auth.json';auth.write_text('fictional secret: must not read')
    original=Path.read_text
    def read(self,*args,**kwargs):
        assert self != auth
        return original(self,*args,**kwargs)
    with patch.object(Path,'read_text',read):
        assert cb.inspect_profile(setup[1])==profile


def test_secret_host_environment_not_inherited_and_api_key_only_in_env(setup):
    config=setup[1];config['keychain_account']='fictional-buddy-key'
    with patch.dict(os.environ,{'CODEBUDDY_AUTH_TOKEN':'host-secret','CODEBUDDY_API_KEY':'host-secret',
                               'NODE_OPTIONS':'--require=/fictional/untrusted','UNRELATED_SECRET':'host-secret'}),patch.object(ai,'load_key',return_value='fictional-key'):
        response,capture,_=call(setup)
    assert response['ok'],response
    value=json.loads(capture.read_text())
    assert value['api_key_present']
    for name in ('CODEBUDDY_AUTH_TOKEN','NODE_OPTIONS','UNRELATED_SECRET'):
        assert name not in value['env_names']
    assert 'fictional-key' not in capture.read_text()


def test_unsupported_cli_never_receives_source(setup):
    path,capture=fake(setup[0],setup[2],capabilities=False)
    with patch.object(ai,'_find_cli',return_value=path):response=ai.test_connection(setup[1],5)
    assert not response['ok']
    assert not capture.exists()


def test_only_desktop_install_is_not_independent_cli(setup):
    with patch.object(cb,'find',return_value=None),patch.object(cb,'desktop_installed',return_value=True):
        row=cb.status(setup[1])
    assert row['state']=='not_installed' and row['desktop_installed']
    assert '登录不能直接' in row['reason']
    assert not cb._independent('/Applications/WorkBuddy.app/Contents/Resources/cli/bin/codebuddy')


def test_ready_receipt_scope_expiry_and_failure(setup):
    config=setup[1];path='/fictional/codebuddy'
    with patch.object(cb,'monotonic',return_value=1):cb.remember(config,path,'ready',{'auth':'confirmed'})
    with patch.object(cb,'monotonic',return_value=2):
        assert cb.receipt(config,path)
        assert not cb.receipt(dict(config,codebuddy_site='global'),path)
    with patch.object(cb,'monotonic',return_value=302):assert not cb.receipt(config,path)
    with patch.object(cb,'monotonic',return_value=1):
        cb.remember(config,path,'auth_required')
        assert cb.receipt(config,path)[1]=='auth_required'


def test_prepare_login_no_proxy_key_or_host_environment_written(setup):
    path,_=fake(setup[0],setup[2])
    with patch.object(cb,'find',return_value=path),patch.dict(os.environ,{'HTTPS_PROXY':'https://fictional:secret@invalid','CODEBUDDY_API_KEY':'host-secret'}):
        command=cb.prepare_login(setup[1])
    assert command['argv']==[path]
    assert not set(command['env'])-{'HOME','CODEBUDDY_CONFIG_DIR','PATH','LANG','LC_ALL','TMPDIR','CODEBUDDY_INTERNET_ENVIRONMENT','CODEBUDDY_DISABLE_PARENT_MEMORY','CODEBUDDY_API_KEY_HELPER_DISABLED','CODEBUDDY_DISABLE_CUSTOM_MODELS_FILE','CODEBUDDY_DISABLE_PLUGIN_INSTALLS','CODEBUDDY_SKIP_BUILTIN_MARKETPLACE'}
    assert command['env']['CODEBUDDY_DISABLE_PLUGIN_INSTALLS'] == '1'
    assert command['env']['CODEBUDDY_SKIP_BUILTIN_MARKETPLACE'] == '1'
    assert 'secret' not in json.dumps(command)
    (Path(command['cwd'])/'not-empty').write_text('fictional')
    with patch.object(cb,'find',return_value=path),pytest.raises(ValueError):cb.prepare_login(setup[1])


@pytest.mark.skipif(sys.platform!='darwin',reason='macOS sandbox access policy')
def test_os_sandbox_denies_fictional_workspace_file(setup):
    repository=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='.fictional-workbuddy-canary-',dir=repository) as directory:
        canary=Path(directory)/'sample.txt';canary.write_text('fictional private workspace canary')
        response,capture,_=call(setup,canary=canary)
        assert response['ok'],response
        assert json.loads(capture.read_text())['canary_denied'] is True


def test_non_json_result_envelope_reports_output_error_not_profile(setup):
    path,capture=fake(setup[0],setup[2])
    with patch.object(cb,'bounded_process',side_effect=[(0,'CodeBuddy 2.176.0','',''),
          (0,' '.join(cb.FLAGS),'',''),(0,'{"result":"not JSON"}','','')]):
        value,state,evidence=cb.run(path,{'source':'虚构文字'},SCHEMA,'测试',5,setup[1])
    assert value=={} and state=='invalid_output'


def test_invalidate_profile_and_cli_version_changes_require_new_sample(setup):
    response,_,path=call(setup)
    assert response['ok']
    assert cb.status(setup[1],path)['available']
    cb.invalidate(setup[1])
    assert not cb.status(setup[1],path)['available']
    response,_,path=call(setup)
    assert response['ok']
    original=cb.capabilities
    def changed(*args,**kwargs):
        value=original(*args,**kwargs);value['version']='2.177.0';return value
    with patch.object(cb,'capabilities',changed):
        assert not cb.status(setup[1],path)['available']


@pytest.mark.skipif(sys.platform!='darwin',reason='macOS sandbox access policy')
def test_os_sandbox_denies_external_application_data_directory(setup):
    root,config,result=setup
    private_data=root/'data'/'records';private_data.mkdir(parents=True)
    canary=private_data/'sample.txt';canary.write_text('fictional external data canary')
    response,capture,_=call(setup,canary=canary)
    assert response['ok'],response
    assert json.loads(capture.read_text())['canary_denied'] is True


def test_informational_login_hint_does_not_override_success_json():
    assert cb.classify(0,'{"result":"{}","is_error":false}','Use /login to switch account','')==''
    assert cb.classify(0,'{"is_error":true,"result":"/login"}','','')=='auth_required'


def test_only_known_run_logs_removed_and_auth_files_not_read(setup):
    profile=cb.profile_path(setup[1],True)
    logs=profile/'logs';logs.mkdir();(logs/'fictional.log').write_text('fictional request')
    auth=profile/'Library/Application Support/CodeBuddyExtension/Data/Public/auth'
    auth.mkdir(parents=True);(auth/'fictional.info').write_text('do not read or remove')
    cb.cleanup_run_logs(profile)
    assert not logs.exists()
    assert (auth/'fictional.info').exists()


@pytest.mark.parametrize('error', [{'subtype':'error_during_execution'}, {'error':'failure'}, {'errors':['failure']},
                                 {'terminal_reason':'cancelled'}, {'is_error':'true'}])
def test_error_markers_cannot_hide_valid_business_result(error):
    envelope={'result':'{"hospital":"虚构青叶医院"}'}
    envelope.update(error)
    assert cb.classify(0,json.dumps(envelope),'','')=='runtime_error'


def test_log_cleanup_does_not_follow_parent_symlink(setup):
    profile=cb.profile_path(setup[1],True)
    external=setup[0]/'fictional-external';logs=external/'Application Support/CodeBuddyExtension/Logs'
    logs.mkdir(parents=True);canary=logs/'keep.txt';canary.write_text('fictional external log')
    (profile/'Library').symlink_to(external,target_is_directory=True)
    with pytest.raises(cb.UnsafeProfile):cb.cleanup_run_logs(profile)
    assert canary.read_text()=='fictional external log'


def test_timeout_kills_detached_descendant_with_pid_identity_check(tmp_path):
    script=tmp_path/'detached.py';marker=tmp_path/'child.pid'
    script.write_text('import subprocess,sys,time\nfrom pathlib import Path\n'
        'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(10)"],start_new_session=True)\n'
        'Path('+repr(str(marker))+').write_text(str(p.pid))\ntime.sleep(10)\n')
    pid=None
    try:
        result=cb.bounded_process([str(Path(sys.executable).resolve()),str(script)],'',{},str(tmp_path),.5)
        assert result[3]=='timeout'
        pid=int(marker.read_text())
        state=subprocess.run(['ps','-o','stat=','-p',str(pid)],capture_output=True,text=True,timeout=1).stdout.strip()
        assert not state or state.startswith('Z')
    finally:
        if pid is None and marker.exists():pid=int(marker.read_text())
        if pid:
            try:os.kill(pid,9)
            except ProcessLookupError:pass


def test_recycled_pid_identity_never_signalled():
    tracker=cb.OwnedProcesses(100)
    tracker.owned={100:'original start',200:'original child start'}
    with patch.object(tracker,'snapshot',return_value={100:(1,'new start'),200:(1,'new child start')}),patch.object(cb.os,'kill') as kill:
        tracker.terminate()
    kill.assert_not_called()


def test_authentication_error_inside_result_string_is_not_invalid_profile(setup):
    path,capture=fake(setup[0],setup[2])
    with patch.object(cb,'capabilities',return_value={'supported':True}),patch.object(cb,'bounded_process',return_value=(0,'{"result":"Authentication required. Please use /login command"}','','')):
        value,state,evidence=cb.run(path,{'source':'虚构文字'},SCHEMA,'测试',5,setup[1])
    assert value=={} and state=='auth_required' and evidence['auth']=='required'


@pytest.mark.skipif(sys.platform!='darwin',reason='macOS sandbox subprocess policy')
def test_model_sandbox_prevents_detached_posix_spawn(tmp_path):
    config={'codebuddy_profile':str(tmp_path/'data'/'ai'/'codebuddy-profile')}
    profile=cb.profile_path(config,True)
    script=tmp_path/'fake_cli.py'
    script.write_text('#!'+str(Path(sys.executable).resolve())+'\nimport subprocess,sys,json\n'
        'try:\n p=subprocess.Popen([sys.executable,"-c","print(1)"],start_new_session=True)\n'
        'except PermissionError:\n print(json.dumps({"detached_spawn_denied":True}))\n'
        'else:\n p.wait();print(json.dumps({"detached_spawn_denied":False}))\n')
    script.chmod(0o700)
    env=cb.child_environment(str(script),config,tmp_path)
    command,_=cb.sandbox_command([str(script)],str(script),env,str(tmp_path),profile,no_fork=True)
    code,stdout,stderr,failure=cb.bounded_process(command,'',env,str(tmp_path),3)
    assert code==0 and not failure,(code,stderr,failure)
    assert json.loads(stdout)['detached_spawn_denied'] is True


@pytest.mark.skipif(sys.platform!='darwin',reason='macOS sandbox npm entrypoint')
def test_npm_node_symlink_runs_without_granting_bin_or_workspace_access(tmp_path):
    node=cli.node_path()
    if not node:
        pytest.skip('Node.js unavailable')
    repository=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='.fictional-npm-cli-',dir=repository) as directory:
        root=Path(directory)
        package=root/'lib/node_modules/@fictional/cli';(package/'bin').mkdir(parents=True)
        (package/'package.json').write_text('{}')
        program=package/'bin/codebuddy'
        canary=root/'private.txt';canary.write_text('fictional private canary')
        auth=root/'.codebuddy/auth.info';auth.parent.mkdir();auth.write_text('fictional auth canary')
        program.write_text('#!/usr/bin/env node\nconst fs=require("fs");\n'
            'function denied(action){try{action();return false;}catch(e){return e.code==="EPERM"||e.code==="EACCES";}}\n'
            'console.log(JSON.stringify({denied:denied(()=>fs.readFileSync('+json.dumps(str(canary))+')),'
            'authDenied:denied(()=>fs.readFileSync('+json.dumps(str(auth))+')),'
            'listingDenied:denied(()=>fs.readdirSync('+json.dumps(str(root))+')),argument:process.argv[2]}));\n')
        program.chmod(0o700)
        link=root/'bin/codebuddy';link.parent.mkdir();link.symlink_to(program)
        config={'codebuddy_profile':str(tmp_path/'data/ai/codebuddy-profile')}
        profile=cb.profile_path(config,True)
        env=cb.child_environment(str(link),config,tmp_path)
        for no_fork in (False,True):
            command,_=cb.sandbox_command([str(link),'--version'],str(link),env,str(tmp_path),profile,no_fork=no_fork)
            code,stdout,stderr,failure=cb.bounded_process(command,'',env,str(tmp_path),5)
            assert code==0 and not failure,(code,stderr,failure)
            assert json.loads(stdout)=={'denied':True,'authDenied':True,'listingDenied':True,'argument':'--version'}
        for command in ([],['/usr/bin/true']):
            with pytest.raises(cb.UnsafeProfile):
                cb.sandbox_command(command,str(link),env,str(tmp_path),profile)


def test_only_empty_official_plugin_scaffold_is_accepted(setup):
    config=setup[1]
    profile=cb.profile_path(config,True)
    marketplaces=profile/'plugins/marketplaces';marketplaces.mkdir(parents=True)
    assert cb.inspect_profile(config)==profile
    for name in ('custom.json','extra-plugin'):
        path=marketplaces/name
        path.write_text('fictional plugin setting')
        with pytest.raises(cb.UnsafeProfile):cb.inspect_profile(config)
        path.unlink()
    extra=profile/'plugins/custom';extra.mkdir()
    with pytest.raises(cb.UnsafeProfile):cb.inspect_profile(config)
    extra.rmdir()
    marketplaces.rmdir();marketplaces.symlink_to(setup[0],target_is_directory=True)
    with pytest.raises(cb.UnsafeProfile):cb.inspect_profile(config)


def test_status_separates_login_test_install_and_privacy(setup):
    root, config, _ = setup
    path = '/fictional/codebuddy'
    caps = {'supported': True, 'version': '2.188', 'help_sha256': 'fictional'}
    with patch.object(cb, 'capabilities', return_value=caps):
        row = cb.status({}, path)
        assert row['status'] == '还没登录'
        profile = Path(config['codebuddy_profile'])
        row = cb.status(config, path)
        assert row['status'] == '还没登录'
        profile.mkdir(parents=True)
        cb.invalidate(config)
        row = cb.status(config, path)
        assert row['status'] == '待测试连接'
        cb.remember(config, path, 'auth_required', {'capabilities': caps})
        assert cb.status(config, path)['status'] == '还没登录'
        cb.invalidate(config)
        hooks = profile/'hooks.json'
        hooks.write_text('{}')
        row = cb.status(config, path)
        assert row['status'] == '为保护隐私已停用'
        assert 'Hook' in row['reason'] and str(hooks) in row['reason']
        assert '干净' in row['next_step']
        hooks.unlink()
        settings = profile/'settings.json'
        settings.write_text('{bad-json')
        assert cb.status(config, path)['status'] == '需要检查安装'
        settings.write_text('{"mcpServers":{}}')
        row = cb.status(config, path)
        assert row['status'] == '为保护隐私已停用'
        assert 'MCP' in row['reason'] and str(settings) in row['reason']
        settings.unlink()
    with patch.object(cb, 'capabilities', return_value={'supported': False}):
        assert cb.status(config, path)['status'] == '需要检查安装'
