"""Independent UI review: disposable data, no Terminal, keys, or model network."""
import json
from pathlib import Path
import shlex
import subprocess
from unittest.mock import patch

import pytest
import ai_login
import ai_providers
from ai_providers import codebuddy
import app as health


def _providers(config=None):
    site=(config or {}).get('codebuddy_site','cn')
    return [{'id':'off','label':'关闭','available':True,'path':'','state':'ready','status':'可用','reason':'','next_step':''},
            {'id':'codebuddy','label':'WorkBuddy','available':False,'path':'/fictional/codebuddy',
             'state':'disabled','status':'待测试连接','reason':'review-site-'+site,
             'next_step':'test','config_save_allowed':True}]


@pytest.fixture
def ui(tmp_path):
    keys={}; tests=[]
    with patch.object(ai_providers,'detect',side_effect=_providers), \
         patch.object(ai_providers,'has_key',side_effect=lambda a:a in keys), \
         patch.object(ai_providers,'save_key',side_effect=lambda a,k:keys.setdefault(a,k) is not None), \
         patch.object(ai_providers,'test_connection',side_effect=lambda c:tests.append(dict(c)) or {'ok':False,'provider':'codebuddy','message':'虚构测试未通过'}):
        application=health.create_app(tmp_path,run_background=False);application.config['TESTING']=True
        client=application.test_client();client.get('/setup')
        def post(route,data,**kwargs):
            with client.session_transaction() as session:csrf=session.get('csrf','')
            return client.post(route,data={'csrf':csrf,**data},**kwargs)
        post('/setup',{'name':'虚构管理员','username':'fictional-review-admin','password':'fictional-long-password'})
        post('/setup/family',{'action':'skip'})
        yield application,client,post,keys,tests,tmp_path


def _complete(post):
    post('/setup/ai',{'provider':'off','action':'save'});post('/setup/storage',{'action':'skip'})


def test_first_save_then_test_and_site_key_status_are_consistent(ui):
    application,client,post,keys,tests,root=ui;_complete(post)
    with patch.object(codebuddy,'prepare_login') as login,patch.object(ai_login,'open_terminal') as terminal:
        saved=post('/settings',{'action':'save','provider':'codebuddy','consent':'1','codebuddy_site':'cn',
                               'api_key':'fictional-review-not-a-secret','codebuddy_profile':'/tmp/untrusted-profile'})
        assert saved.status_code==200 and 'AI 设置已保存' in saved.get_data(as_text=True)
        login.assert_not_called();terminal.assert_not_called()
    with health.open_db(application.config['DB_PATH']) as db:
        config=health.load_ai_config(db);raw=json.dumps([tuple(x) for x in db.execute('SELECT * FROM settings')])
    assert config['codebuddy_profile']==str(root/'ai/codebuddy-profile')
    assert config['provider']=='codebuddy' and config['codebuddy_site']=='cn'
    assert 'fictional-review-not-a-secret' not in raw+saved.get_data(as_text=True)
    cn_account=config['keychain_account'];assert keys[cn_account]=='fictional-review-not-a-secret'
    checked=post('/settings',{'action':'test','provider':'codebuddy','consent':'1','codebuddy_site':'global'})
    text=checked.get_data(as_text=True)
    assert tests[-1]['codebuddy_site']=='global' and tests[-1]['keychain_account']!=cn_account
    assert 'value="global" selected' in text and 'review-site-global' in text and 'review-site-cn' not in text
    assert '已有保存的密钥' not in text
    assert '待测试连接' in text and '被隔离策略禁用' not in text
    assert '作者未完成实测' in text and '建议优先用 Codex' in text
    assert '先退出 WorkBuddy 桌面版' in text and '选第 1 项' in text
    assert '终端里看到登录成功才算完成' in text
    assert '导出诊断日志' in text
    # Running a test does not silently change the saved provider/site.
    with health.open_db(application.config['DB_PATH']) as db:assert health.load_ai_config(db)['codebuddy_site']=='cn'


def test_wizard_test_context_tracks_submitted_site(ui):
    _,_,post,_,tests,_=ui
    result=post('/setup/ai',{'action':'test','provider':'codebuddy','consent':'1','codebuddy_site':'global'})
    text=result.get_data(as_text=True)
    assert tests[-1]['codebuddy_site']=='global'
    assert '作者未完成实测' in text and '导出诊断日志' in text
    assert 'value="global" selected' in text and 'review-site-global' in text and 'review-site-cn' not in text


def test_login_only_accepts_valid_site_and_local_admin_csrf(ui):
    application,client,post,_,_,root=ui;_complete(post)
    with patch.object(codebuddy,'prepare_login',return_value={'argv':['/fictional/cli'],'env':{},'cwd':str(root)}) as prepare,patch.object(ai_login,'open_terminal') as terminal:
        result=post('/settings',{'action':'codebuddy_login','codebuddy_site':'unexpected-region'})
        assert result.status_code==200 and '站点' in result.get_data(as_text=True)
        prepare.assert_not_called();terminal.assert_not_called()
        assert client.post('/settings',data={'action':'codebuddy_login'}).status_code==400
        for kwargs in ({'environ_overrides':{'REMOTE_ADDR':'192.0.2.1'}}, {'headers':{'Origin':'https://hostile.example'}}, {'headers':{'Host':'hostile.example'}}):
            result=post('/settings',{'action':'codebuddy_login'},**kwargs)
            assert result.status_code in {302,303,403}
            terminal.assert_not_called()
        result=post('/settings',{'action':'codebuddy_login','codebuddy_site':'global'})
        assert result.status_code==200
        assert prepare.call_args.args[0]=={'codebuddy_profile':str(root/'ai/codebuddy-profile'),'codebuddy_site':'global'}
        terminal.assert_called_once();terminal.reset_mock()
        with health.open_db(application.config['DB_PATH']) as db,db:db.execute('UPDATE accounts SET admin=0')
        assert post('/settings',{'action':'codebuddy_login'}).status_code==403
        terminal.assert_not_called()


def test_login_script_quotes_paths_when_executed_and_contains_no_login_submission(tmp_path):
    trick=tmp_path/"quoted ' $HOME `touch injected-marker`";trick.mkdir()
    output=tmp_path/'observed';executable=trick/'fake cli'
    executable.write_text('#!/bin/sh\nprintf "%s\\n" "$HOME" "$CODEBUDDY_CONFIG_DIR" > '+shlex.quote(str(output))+'\n')
    executable.chmod(0o700)
    prepared={'argv':[str(executable)],'cwd':str(trick),'env':{'HOME':str(trick),'CODEBUDDY_CONFIG_DIR':str(trick),'PATH':'/usr/bin:/bin'}}
    with patch.object(ai_login.subprocess,'run',return_value=subprocess.CompletedProcess([],0)) as opened:
        filename=ai_login.open_terminal(prepared,tmp_path/'launchers')
    opened.assert_called_once()
    script=Path(filename).read_text()
    assert 'CODEBUDDY_API_KEY=' not in script and '--login' not in script
    run=subprocess.run(['/bin/sh',filename],cwd=tmp_path,capture_output=True,text=True,timeout=5)
    assert run.returncode==0 and output.read_text().splitlines()==[str(trick)]*2
    assert not (tmp_path/'injected-marker').exists() and not (trick/'injected-marker').exists()
