"""Fictional privacy, authorization and bounded offline diagnostic exports."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import zipfile
from unittest.mock import patch

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health
import diagnostics as diag

PRIVATE = ['虚构患者青岚', 'FictionalAlice', '13912345678', '110101199001011234',
           'sk-fictionalSecret1234567890longKey', 'shortSecret', 'fictional-cookie-private',
           '病历正文：右肺结节待复查', 'OCR文字虚构专用', 'AI输入虚构专用', 'AI输出虚构专用',
           'fictional@example.invalid', '虚构路99号', '补充说明虚构专用']


def instance(tmp_path):
    app = health.create_app(tmp_path / 'data', run_background=False)
    app.config.update(TESTING=True, DIAGNOSTICS_DOWNLOADS=tmp_path / 'Downloads')
    with closing(health.open_db(app.config['DB_PATH'])) as db, db:
        db.execute("INSERT INTO members VALUES (1,?)", (PRIVATE[0],))
        db.execute("INSERT INTO members VALUES (2,?)", (PRIVATE[1],))
        db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES (1,1,'fake-admin','not-a-real-hash',1)")
        db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES (2,2,'fake-member','not-a-real-hash',0)")
        db.execute("INSERT OR REPLACE INTO settings VALUES ('setup_step','done')")
    return app


def log_record(**fields):
    return dict(time=datetime.now(timezone.utc).isoformat(timespec='seconds'), event='ai_call', service='codex', status='error', category='timeout', **fields)


def archive_data(path):
    with zipfile.ZipFile(path) as archive:
        return archive.namelist(), '\n'.join(archive.read(n).decode() for n in archive.namelist())


def test_fictional_sensitive_log_config_zip_zero_hits_and_no_records(tmp_path):
    app = instance(tmp_path)
    directory = Path(app.config['DB_PATH']).parent
    poison = ' '.join(PRIVATE)
    # Structured and historical text, arbitrary dictionary keys, nested credentials.
    (directory / 'logs/app.log').write_text(json.dumps(log_record(content=poison, name=PRIVATE[0], api_key=PRIVATE[4],
        stack=[{'file':PRIVATE[1]+'.py','line':3,'function':PRIVATE[1]},
               {'file':'app.py','line':30,'function':'shortSecret'}]), ensure_ascii=False) + '\n' + poison + '\n')
    (directory / 'remote-access').mkdir()
    (directory / 'remote-access/service.log').write_text(poison + '\n' + json.dumps(log_record()) + '\n')
    raw = dict(provider='codex', consent=True, model=poison, supplement=poison, api_key=PRIVATE[4], token=PRIVATE[5],
               password=PRIVATE[5], Cookie=PRIVATE[6], nested={'value':poison}, **{poison:poison})
    (directory / 'ai-prompt-settings.json').write_text(json.dumps(raw,ensure_ascii=False))
    for folder in ('uploads','backups'):
        (directory / folder).mkdir()
        (directory / folder / 'private.pdf').write_text(poison)
    with closing(health.open_db(app.config['DB_PATH'])) as db, db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('ai_config',?)", (json.dumps(raw),))
        package = diag.export_zip(directory, db, app=app, destination=app.config['DIAGNOSTICS_DOWNLOADS'])
    names, contents = archive_data(package)
    assert all(value not in contents for value in PRIVATE)
    assert set(names) == {'summary.txt','config-redacted.json','logs/app.log','service-tail.log'}
    assert not any(n.endswith(('.sqlite3','.db','.pdf','.png','.jpg','.fhb')) for n in names)
    assert package.stat().st_mode & 0o777 == 0o600
    with zipfile.ZipFile(package) as archive:
        config = json.loads(archive.read('config-redacted.json'))
        assert config['settings']['ai_config']['凭据已设置'] is True
        for key in ('api_key','token','password','Cookie','model','supplement'):
            assert key not in config['settings']['ai_config']


def test_redaction_home_member_numbers_and_keys():
    value = str(Path.home()) + '/file ' + ' '.join(PRIVATE[:6])
    result = diag.redact(value, PRIVATE[:2])
    assert str(Path.home()) not in result
    assert '成员1' in result and '成员2' in result
    assert all(x not in result for x in PRIVATE[:5])


def test_whitelist_writer_omits_arbitrary_messages_and_exception_source(tmp_path):
    poison = ' '.join(PRIVATE)
    diag.event(tmp_path, 'ai_call', service='codex', status='success', message=poison, text=poison, api_key=poison)
    try:
        raise RuntimeError(poison)
    except RuntimeError as exc:
        diag.exception(tmp_path, 'uncaught_exception', exc, service='app')
    raw = (tmp_path / 'logs/app.log').read_text()
    assert all(x not in raw for x in PRIVATE)
    item = json.loads(raw.splitlines()[-1])
    assert item['error_type'] == 'RuntimeError' and item['stack']
    assert 'message' not in item
    assert all(f['function'] == '[函数]' for f in item['stack'])


def test_seven_day_and_large_tail_bounds(tmp_path):
    app = instance(tmp_path)
    directory = Path(app.config['DB_PATH']).parent
    old = log_record()
    old['time'] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    (directory / 'logs/app.log').write_text(json.dumps(old) + '\n' + json.dumps(log_record()) + '\n')
    remote = directory / 'remote-access'
    remote.mkdir()
    (remote / 'service.log').write_text('SENSITIVE_PREFIX_' + 'x' * (diag.TAIL_BYTES * 3) + '\n' + json.dumps(log_record()) + '\n')
    with closing(health.open_db(app.config['DB_PATH'])) as db:
        package = diag.export_zip(directory, db, destination=app.config['DIAGNOSTICS_DOWNLOADS'])
    with zipfile.ZipFile(package) as archive:
        logs = archive.read('logs/app.log').decode()
        service = archive.read('service-tail.log').decode()
        assert old['time'] not in logs
        assert 'SENSITIVE_PREFIX_' not in service
        assert 'ai_call' in service
        assert len(service.encode()) <= diag.TAIL_BYTES
        assert archive.getinfo('logs/app.log').file_size <= diag.MAX_LOG


def test_rotation_five_files_and_multi_process(tmp_path):
    # Independent interpreters reproduce desktop and remote writers sharing a directory.
    code = """import sys,diagnostics
from pathlib import Path
diagnostics.MAX_LOG=1600
for i in range(150): diagnostics.event(Path(sys.argv[1]),'ai_call',service='codex',status='success',duration_ms=i)
"""
    children = [subprocess.Popen([sys.executable, '-c', code, str(tmp_path)], cwd=Path(diag.__file__).parent,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(3)]
    for child in children:
        out, err = child.communicate(timeout=30)
        assert child.returncode == 0, err.decode()
        assert not err
    files = list((tmp_path / 'logs').glob('app.log*'))
    assert len(files) == 5
    for path in files:
        assert path.stat().st_size <= 1600
        for line in path.read_text().splitlines():
            assert json.loads(line)['event'] in {'ai_call','shutdown'}


def test_symlink_after_configure_cannot_write_or_export(tmp_path):
    outside = tmp_path / 'outside.txt'
    outside.write_text('private sentinel')
    data = tmp_path / 'data'
    diag.configure(data)
    target = data / 'logs/app.log'
    target.symlink_to(outside)
    assert diag.event(data, 'ai_call', service='codex', status='success') is False
    assert outside.read_text() == 'private sentinel'
    assert diag._safe_log(target) == '\n'
    target.unlink()
    (data / 'logs/app.log.1').symlink_to(outside)
    assert diag.event(data, 'ai_call', service='codex', status='success') is False
    assert outside.read_text() == 'private sentinel'


def test_fifo_and_symlink_config_are_skipped(tmp_path):
    app = instance(tmp_path)
    data = Path(app.config['DB_PATH']).parent
    os.mkfifo(data / 'ai-prompt-settings.json')
    outside = tmp_path / 'secret.json'
    outside.write_text(json.dumps({'api_key':PRIVATE[4]}))
    (data / 'desktop-login.json').symlink_to(outside)
    with closing(health.open_db(app.config['DB_PATH'])) as db:
        result = diag.snapshot(data, db, app)
    assert 'ai-prompt-settings.json' not in result['configs']
    assert 'desktop-login.json' not in result['configs']


def login(client, uid):
    with client.session_transaction() as state:
        state.update(uid=uid, version=0, csrf='fictional-csrf')


def test_admin_preview_csrf_confirm_and_single_use(tmp_path):
    app = instance(tmp_path)
    client = app.test_client()
    login(client, 1)
    with patch('diagnostics.export_zip') as export:
        assert client.get('/diagnostics').status_code == 200
        export.assert_not_called()
    with client.session_transaction() as state:
        token = state['diagnostics_preview']
    assert not app.config['DIAGNOSTICS_DOWNLOADS'].exists()
    assert client.post('/diagnostics/export', data={'csrf':'fictional-csrf'}).status_code == 400
    assert client.post('/diagnostics/export', data={'confirm':'1','preview_token':token}).status_code == 400
    data = {'csrf':'fictional-csrf','confirm':'1','preview_token':token}
    with patch('diagnostics_routes.subprocess.run') as reveal:
        reveal.return_value.returncode = 0
        response = client.post('/diagnostics/export', data=data)
        assert response.status_code == 200
        assert '诊断包已保存' in response.get_data(as_text=True)
        assert 'https://github.com/haialng/family-health-records/issues/new' in response.get_data(as_text=True)
        if sys.platform == 'darwin':
            assert reveal.call_args[0][0][:2] == ['/usr/bin/open','-R']
    assert len(list(app.config['DIAGNOSTICS_DOWNLOADS'].glob('*.zip'))) == 1
    assert client.post('/diagnostics/export', data=data).status_code == 400


def test_ordinary_member_anonymous_remote_and_cross_origin_denied(tmp_path):
    app = instance(tmp_path)
    client = app.test_client()
    login(client, 2)
    assert client.get('/diagnostics').status_code == 403
    assert client.post('/diagnostics/export', data={'csrf':'fictional-csrf'}).status_code == 403
    client = app.test_client()
    assert client.get('/diagnostics').status_code == 302
    login(client, 1)
    assert client.get('/diagnostics', headers={'Origin':'https://example.invalid'}).status_code == 403
    assert client.get('/diagnostics', base_url='http://other-host.invalid').status_code in (302,403)
    assert not app.config['DIAGNOSTICS_DOWNLOADS'].exists()


def test_summary_truthful_marker_category_and_no_probe(tmp_path):
    app = instance(tmp_path)
    data = Path(app.config['DB_PATH']).parent
    (data / 'desktop-login.json').write_text('{"enabled":true}')
    diag.event(data, 'ai_test', service='ai', status='error', category='timeout')
    with closing(health.open_db(app.config['DB_PATH'])) as db, patch('subprocess.run', side_effect=AssertionError('no probe')), patch('urllib.request.urlopen', side_effect=AssertionError('no network')):
        result = diag.snapshot(data, db, app)
    assert '自启：已保存开启' in result['summary']
    assert 'AI 最近检测或调用状态：timeout' in result['summary']
    assert 'error timeout' in result['summary']


def test_untrusted_malformed_logs_and_config_fail_closed(tmp_path):
    app = instance(tmp_path)
    data = Path(app.config['DB_PATH']).parent
    (data / 'logs/app.log').write_text('\n'.join(json.dumps(x) for x in [log_record(event2='x'), {'event':[]}, {'event':'ai_call','status':{}}, PRIVATE]))
    (data / 'ai-prompt-settings.json').write_text(json.dumps({'provider':{},'status':[],'token':PRIVATE[5]}))
    with closing(health.open_db(app.config['DB_PATH'])) as db:
        result = diag.snapshot(data, db, app)
    assert PRIVATE[5] not in json.dumps(result)


@pytest.mark.parametrize('name',['app.log','.write.lock','app.log.1'])
def test_fifo_log_and_lock_fail_without_blocking(tmp_path,name):
    code = """from pathlib import Path
import diagnostics,os,sys
p=Path(sys.argv[1]);(p/'logs').mkdir()
os.mkfifo(p/'logs'/sys.argv[2])
assert diagnostics.event(p,'ai_call',service='codex',status='success') is False
"""
    result=subprocess.run([sys.executable,'-c',code,str(tmp_path),name],cwd=Path(diag.__file__).parent,timeout=3,capture_output=True)
    assert result.returncode == 0, result.stderr.decode()


def test_ai_test_keeps_fixed_failure_category_in_app_log(tmp_path):
    app=instance(tmp_path);client=app.test_client();login(client,1)
    with patch('ai_providers.test_connection',return_value={'ok':False,'provider':'off','state':'failed','category':'format_error','message':'未取得有效结构化结果。'}), patch('ai_providers.detect',return_value=[]):
        response=client.post('/settings',data={'csrf':'fictional-csrf','action':'test','provider':'off'})
    assert response.status_code == 200
    records=[json.loads(row) for row in (Path(app.config['DB_PATH']).parent/'logs/app.log').read_text().splitlines()]
    assert any(x['event']=='ai_test' and x.get('category')=='format_error' for x in records)
