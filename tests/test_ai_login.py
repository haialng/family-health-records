"""Login is a local, explicit user action; these tests never open Terminal."""
from pathlib import Path
import json
import shlex
import subprocess
from unittest.mock import patch

import ai_login
import ai_providers
import app as health


def test_login_launcher_quotes_paths_and_excludes_secret_environment(tmp_path):
    profile = tmp_path / "a 'quoted' $HOME `id`"; profile.mkdir()
    prepared = {'argv': ['/tmp/fake cli'], 'cwd': str(profile),
                'env': {'HOME': str(profile), 'CODEBUDDY_CONFIG_DIR': str(profile), 'PATH': '/usr/bin:/bin', 'CODEBUDDY_DISABLE_PLUGIN_INSTALLS': '1',
                        'CODEBUDDY_SKIP_BUILTIN_MARKETPLACE': '1'}}
    with patch.object(ai_login.subprocess, 'run', return_value=subprocess.CompletedProcess([],0)) as opened:
        filename = ai_login.open_terminal(prepared, tmp_path / 'launchers')
    script = Path(filename).read_text()
    assert shlex.join(['/usr/bin/env','-i', *[f'{k}={v}' for k,v in sorted(prepared['env'].items())],'/tmp/fake cli']) in script
    assert oct(Path(filename).stat().st_mode & 0o777) == '0o700'
    assert opened.call_args.args[0] == ['/usr/bin/open','-a','Terminal',filename]
    assert 'CODEBUDDY_API_KEY=' not in script
    assert 'CODEBUDDY_DISABLE_PLUGIN_INSTALLS=1' in script
    assert 'CODEBUDDY_SKIP_BUILTIN_MARKETPLACE=1' in script
    assert '终端里看到登录成功才算完成' in script
    with patch.object(ai_login.subprocess, 'run') as opened:
        try:
            ai_login.open_terminal({**prepared,'env':{**prepared['env'],'CODEBUDDY_API_KEY':'fictional-not-a-key'}},tmp_path/'launchers')
        except ValueError: pass
        else: raise AssertionError('secret env accepted')
        opened.assert_not_called()


def admin_client(tmp_path):
    application=health.create_app(tmp_path,run_background=False);application.config['TESTING']=True
    client=application.test_client();client.get('/setup')
    def post(url,data,**kwargs):
        with client.session_transaction() as session: csrf=session.get('csrf','')
        return client.post(url,data={'csrf':csrf,**data},**kwargs)
    post('/setup',{'name':'虚构管理员','username':'fictional-admin','password':'fictional-long-password'})
    post('/setup/family',{'action':'skip'})
    return application,client,post


def test_login_button_requires_local_admin_csrf_and_does_not_invoke_automatically(tmp_path):
    from ai_providers import codebuddy
    application,client,post=admin_client(tmp_path)
    prepared={'argv':['/tmp/fake-cli'],'env':{},'cwd':str(tmp_path)}
    with patch.object(codebuddy,'prepare_login',return_value=prepared) as prepare, patch.object(ai_login,'open_terminal') as terminal:
        assert '登录 WorkBuddy 账号' in client.get('/setup/ai').get_data(as_text=True)
        terminal.assert_not_called()
        assert client.post('/setup/ai',data={'action':'codebuddy_login'}).status_code == 400
        assert post('/setup/ai',{'action':'codebuddy_login'},environ_overrides={'REMOTE_ADDR':'192.0.2.5'}).status_code == 403
        terminal.assert_not_called()
        assert post('/setup/ai',{'action':'codebuddy_login','codebuddy_site':'global'}).status_code == 303
        assert prepare.call_args.args[0] == {'codebuddy_profile':str(tmp_path/'ai/codebuddy-profile'),'codebuddy_site':'global'}
        terminal.assert_called_once()
    post('/setup/ai',{'provider':'off','action':'save'});post('/setup/storage',{'action':'skip'})
    with patch.object(codebuddy,'prepare_login',return_value=prepared),patch.object(ai_login,'open_terminal') as terminal:
        assert post('/settings',{'action':'codebuddy_login'}).status_code == 200
        terminal.assert_called_once()


def test_profile_is_derived_from_database_not_persisted_user_path(tmp_path):
    application,_,_=admin_client(tmp_path)
    with health.open_db(application.config['DB_PATH']) as db,db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('ai_config',?)",(json.dumps({'provider':'off','codebuddy_profile':'/tmp/should-never-be-used'}),))
        config=health.load_ai_config(db)
    assert config['codebuddy_profile'] == str(tmp_path/'ai/codebuddy-profile')
