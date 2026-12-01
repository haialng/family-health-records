"""离线教程沿用真实应用的设备配对、账号和撤销规则；均为虚构临时资料。"""
from contextlib import closing
from pathlib import Path
import re

import pytest
import app as health
import remote_access


@pytest.mark.parametrize('transport', ['lan', 'outside'])
def test_tutorials_preserve_pairing_login_and_revocation(tmp_path, transport):
    local = health.create_app(tmp_path, run_background=False)
    client = local.test_client()
    def post(path, **fields):
        with client.session_transaction() as state:
            csrf = state.get('csrf', '')
        return client.post(path, data={'csrf': csrf, **fields})
    client.get('/setup')
    post('/setup', name='虚构户主', username='fictional-admin', password='fictional-password-2026')
    for step in ('family', 'ai', 'storage'):
        post('/setup/' + step, action='skip')
    with closing(health.open_db(local.config['DB_PATH'])) as db, db:
        db.execute("INSERT OR REPLACE INTO settings VALUES('lan_enabled','1')")
        code = remote_access.new_invite(db, '虚构教程手机')
    if transport == 'outside':
        application = health.create_app(tmp_path, secure=True, family_remote=True, run_background=False)
        application.config['REMOTE_PUBLIC_HOST'] = 'health.example'
        base = 'https://health.example'
        environ = {}
    else:
        application = local
        application.config.update(LAN_PORT=8787, LAN_TEST_ADDRESSES=['192.168.44.2'])
        base = 'http://192.168.44.2:8787'
        environ = {'REMOTE_ADDR': '192.168.44.88'}
    phone = application.test_client()
    def get(path):
        return phone.get(path, base_url=base, environ_overrides=environ)
    def submit(path, **fields):
        return phone.post(path, base_url=base, environ_overrides=environ, data=fields)
    def token(response):
        return re.search(r'name="csrf" value="([^"]+)"', response.get_data(as_text=True)).group(1)
    routes = ('/tutorials', '/tutorials/05-ai', '/tutorials/images/ai-settings.png')
    for route in routes:
        assert get(route).location.endswith('/remote-access')
    pair = get('/remote-access')
    submit('/remote-access', csrf=token(pair), code=code)
    for route in routes:
        assert get(route).location.endswith('/login')
    login = get('/login')
    submit('/login', csrf=token(login), username='fictional-admin', password='fictional-password-2026')
    for route in routes:
        assert get(route).status_code == 200
    with closing(health.open_db(local.config['DB_PATH'])) as db, db:
        db.execute('DELETE FROM remote_devices')
    for route in routes:
        assert get(route).location.endswith('/remote-access')
