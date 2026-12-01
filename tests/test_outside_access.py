"""虚构资料验证外网隔离、钥匙串边界和本应用登录项。"""
from contextlib import closing
from pathlib import Path
import json
import os
import plistlib
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health
import remote_access
import remote_runtime as runtime
import tailscale_access as ts


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='fictional-outside-')
        self.root = Path(self.temp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.data = self.root / 'data'
        self.data.mkdir()
        self.home_patch = patch.object(Path, 'home', return_value=self.home)
        self.home_patch.start()

    def tearDown(self):
        self.home_patch.stop()
        self.temp.cleanup()

    def test_launchagent_install_has_no_secret_and_disable_removes_only_owned(self):
        responses = [Mock(returncode=0), Mock(returncode=0), Mock(returncode=1)]
        with patch.object(runtime, 'binary_path', return_value=self.root / 'cloudflared'), patch.object(runtime.subprocess, 'run', side_effect=responses) as calls:
            runtime.set_agent(self.data, True)
            path = runtime.agent_file(self.data)
            content = plistlib.loads(path.read_bytes())
            self.assertTrue(runtime._owned(content, self.data))
            self.assertEqual(content['ProgramArguments'][-1], 'worker')
            self.assertNotIn('TUNNEL_TOKEN', str(content))
            self.assertNotIn('cloudflared', str(content['ProgramArguments']))
            runtime.set_agent(self.data, False)
            self.assertFalse(path.exists())
            self.assertEqual(calls.call_count, 3)

    def test_reject_unowned_agent(self):
        path = runtime.agent_file(self.data)
        path.parent.mkdir(parents=True)
        path.write_bytes(plistlib.dumps({'Label': runtime.label(self.data)}))
        before = path.read_bytes()
        with patch.object(runtime.subprocess, 'run') as run:
            for allow in (True, False):
                with self.assertRaises(ValueError):
                    runtime.set_agent(self.data, allow)
            run.assert_not_called()
        self.assertEqual(path.read_bytes(), before)

    def test_failed_bootout_keeps_owned_plist(self):
        with patch.object(runtime, 'binary_path'), patch.object(runtime.subprocess, 'run', return_value=Mock(returncode=0)):
            runtime.set_agent(self.data, True)
            with self.assertRaises(ValueError):
                runtime.set_agent(self.data, False)
        self.assertTrue(runtime.agent_file(self.data).exists())

    def test_disable_never_started_app_does_not_create_database(self):
        runtime.disable(self.data)
        self.assertFalse((self.data / 'family.sqlite3').exists())

    def test_token_only_environment_and_isolated_paths(self):
        secret = 'fictional-runtime-token-keep-private'
        with patch.dict(os.environ, {'TUNNEL_CONFIG': '/forbidden/config', 'TUNNEL_TOKEN_FILE': '/forbidden/token'}):
            args, env = runtime.isolated_command(self.root / 'cloudflared', self.data, secret)
        self.assertNotIn(secret, ' '.join(args))
        self.assertEqual(env['TUNNEL_TOKEN'], secret)
        self.assertEqual(env['HOME'], str(self.data.resolve() / 'remote-access'))
        self.assertNotIn('TUNNEL_TOKEN_FILE', env)
        self.assertNotIn('TUNNEL_CONFIG', env)
        for p in (self.data / 'remote-access').iterdir():
            self.assertNotIn(secret.encode(), p.read_bytes())
        self.assertFalse((self.home / '.cloudflared').exists())

    def test_runtime_never_falls_back_to_system_cloudflared(self):
        with self.assertRaises(ValueError):
            runtime.binary_path()

    def test_public_url_rejects_credentials_paths_and_invalid_ports(self):
        self.assertEqual(runtime.public_url('https://health.example/'), 'https://health.example')
        for bad in ('http://health.example', 'https://user:secret@127.0.0.1', 'https://health.example/a', 'https://health.example:444', 'https://localhost', 'https://health.example?q=x'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runtime.public_url(bad)

    def test_status_only_reads_process_comm(self):
        base = runtime.remote_directory(self.data)
        (base / 'state.json').write_text(json.dumps({'cloudflared_pid': 1234567}))
        with patch.object(runtime.subprocess, 'run', return_value=Mock(returncode=0, stdout='/bundle/bin/cloudflared\n')) as run, patch.object(runtime, 'binary_path', return_value=Path('/bundle/bin/cloudflared')):
            self.assertTrue(runtime.running(self.data))
            self.assertEqual(run.call_args.args[0][-1], 'comm=')


class OutsideTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fictional-remote-web-')
        self.data = Path(self.tmp.name)
        self.local_app = health.create_app(self.data, run_background=False)
        self.local_app.config['TESTING'] = True
        self.local = self.local_app.test_client()
        self.local.get('/setup')
        self.post('/setup', name='虚构户主', username='fictional-admin', password='fictional-password-2026')
        self.post('/setup/family', action='next')
        self.post('/setup/ai', action='save', provider='off')
        self.post('/setup/storage')
        self.app = health.create_app(self.data, secure=True, family_remote=True, run_background=False)
        self.app.config.update(TESTING=True, REMOTE_PUBLIC_HOST='health.example')
        self.phone = self.app.test_client()
        self.base = 'https://health.example'

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, path, **data):
        with self.local.session_transaction() as session:
            token = session.get('csrf', '')
        return self.local.post(path, data={'csrf': token, **data})

    def token(self, response):
        return re.search(r'name="csrf" value="([^"]+)"', response.get_data(as_text=True)).group(1)

    def pair(self):
        with closing(health.open_db(self.app.config['DB_PATH'])) as db:
            invite = remote_access.new_invite(db, '虚构公网手机')
        page = self.phone.get('/remote-access', base_url=self.base)
        return self.phone.post('/remote-access', base_url=self.base, data={'csrf': self.token(page), 'code': invite})

    def test_unpaired_forbidden_from_content_and_pair_secure_cookie_requires_login(self):
        self.assertEqual(self.phone.get('/upload', base_url=self.base).status_code, 303)
        response = self.pair()
        cookies = response.headers.getlist('Set-Cookie')
        self.assertTrue(any('__Host-family-device=' in s and 'Secure;' in s and 'HttpOnly' in s for s in cookies))
        self.assertTrue(self.phone.get('/', base_url=self.base).location.endswith('/login'))
        login = self.phone.get('/login', base_url=self.base)
        self.phone.post('/login', base_url=self.base, data={'csrf': self.token(login), 'username': 'fictional-admin', 'password': 'fictional-password-2026'})
        self.assertEqual(self.phone.get('/', base_url=self.base, follow_redirects=True).status_code, 200)
        for endpoint in ('/setup', '/setup/storage', '/restore'):
            self.assertEqual(self.phone.get(endpoint, base_url=self.base).status_code, 403)

    def test_public_host_and_origin_rejected(self):
        self.assertEqual(self.phone.get('/remote-access', base_url='https://hostile.example').status_code, 403)
        self.assertEqual(self.phone.get('/remote-access', base_url=self.base, headers={'Origin': 'https://hostile.example'}).status_code, 403)

    def test_login_failures_limited_and_device_revoke(self):
        self.pair()
        login = self.phone.get('/login', base_url=self.base)
        fields = {'csrf': self.token(login), 'username': 'fictional-admin', 'password': 'incorrect'}
        for _ in range(12):
            response = self.phone.post('/login', base_url=self.base, data=fields)
            self.assertIn('登录名或密码不正确', response.get_data(as_text=True))
        fields['password'] = 'fictional-password-2026'
        response = self.phone.post('/login', base_url=self.base, data=fields)
        self.assertIn('尝试次数过多', response.get_data(as_text=True))
        with closing(health.open_db(self.app.config['DB_PATH'])) as db, db:
            db.execute('DELETE FROM remote_devices')
        self.assertTrue(self.phone.get('/login', base_url=self.base).location.endswith('/remote-access'))

    def test_local_page_no_internet_probe_default_closed(self):
        with patch.object(runtime, 'check_connectivity') as check, patch.object(ts, 'detect', return_value={'message': '未实测', 'addresses': [], 'installed': False, 'logged_in': False}):
            page = self.local.get('/settings')
            self.assertIn('手机在外面访问', page.get_data(as_text=True))
            check.assert_not_called()
        with closing(health.open_db(self.app.config['DB_PATH'])) as db:
            self.assertFalse(runtime.load_config(db)['enabled'])

    def test_automatic_route_stores_tokens_only_keychain(self):
        saved = {}
        result = Mock(metadata={'owner_id': runtime.owner_id(self.data), 'hostname': 'health.example'}, tunnel_token='fictional-tunnel-sensitive')
        with patch.object(runtime, 'binary_path'), patch.object(runtime, 'set_agent') as agent, patch.object(runtime, 'wait_started', return_value=True), patch.object(runtime, 'check_connectivity', return_value='公网配对页可达'), patch('cloudflare_tunnel.CloudflareClient') as client, patch.object(health.ai_providers, 'save_key', side_effect=lambda k, v: saved.setdefault(k, v) == v):
            client.return_value.provision.return_value = result
            response = self.post('/settings/outside', method='cloudflare', public_url=self.base, api_token='fictional-api-sensitive')
            self.assertEqual(response.status_code, 303)
            agent.assert_any_call(self.data, True)
        self.assertEqual(len(saved), 2)
        with closing(health.open_db(self.app.config['DB_PATH'])) as db:
            self.assertTrue(runtime.load_config(db)['enabled'])
            text = json.dumps([tuple(row) for row in db.execute('SELECT * FROM settings')])
            self.assertNotIn('fictional-api-sensitive', text)
            self.assertNotIn('fictional-tunnel-sensitive', text)
        page = self.local.get('/settings').get_data(as_text=True)
        self.assertNotIn('fictional-api-sensitive', page)
        self.assertNotIn('fictional-tunnel-sensitive', page)

    def test_worker_start_failure_removes_agent_and_marks_disabled(self):
        with patch.object(runtime, 'binary_path'), patch.object(runtime, 'set_agent') as agent, patch.object(runtime, 'wait_started', return_value=False), patch.object(health.ai_providers, 'save_key', return_value=True):
            self.post('/settings/outside', method='manual', public_url=self.base, tunnel_token='fictional-token-value')
        self.assertEqual([c.args[1] for c in agent.call_args_list], [False, True, False])
        with closing(health.open_db(self.app.config['DB_PATH'])) as db:
            self.assertFalse(runtime.load_config(db)['enabled'])

    def test_outside_control_requires_local_admin_and_csrf(self):
        self.assertEqual(self.local.post('/settings/outside', data={'action': 'enable'}).status_code, 400)
        self.pair()
        login = self.phone.get('/login', base_url=self.base)
        self.phone.post('/login', base_url=self.base, data={'csrf': self.token(login), 'username': 'fictional-admin', 'password': 'fictional-password-2026'})
        page = self.phone.get('/settings', base_url=self.base)
        result = self.phone.post('/settings/outside', base_url=self.base, data={'csrf': self.token(page), 'action': 'disable'})
        self.assertEqual(result.status_code, 403)

    def test_tailscale_select_uses_own_listener(self):
        manager = Mock(bound_addresses=['100.100.20.3'])
        self.local_app.extensions['tailscale_manager'] = manager
        with patch.object(ts, 'detect', return_value={'logged_in': True}), patch.object(runtime, 'set_agent'):
            self.post('/settings/outside', method='tailscale')
        manager.configure.assert_any_call(True)
        with closing(health.open_db(self.app.config['DB_PATH'])) as db:
            self.assertTrue(ts.enabled(db))
        self.assertIn('http://100.100.20.3:8787', self.local.get('/settings').get_data(as_text=True))
        phone = self.local_app.test_client()
        def get():
            return phone.get('/remote-access', base_url='http://100.100.20.3:8787', environ_overrides={'REMOTE_ADDR':'100.100.20.4', 'family.tailscale_listener':True})
        self.assertEqual(get().status_code, 200)
        with patch.object(runtime, 'set_agent'):
            self.post('/settings/outside', action='disable')
        self.assertEqual(get().status_code, 403)


class TailscaleTests(unittest.TestCase):
    def test_address_ranges_and_ipv6_urls(self):
        for addr in ('100.64.0.1', '100.127.255.254', 'fd7a:115c:a1e0::1234'):
            self.assertTrue(ts.valid_address(addr))
        for addr in ('100.128.0.1', '100.63.255.255', '192.168.1.1', '::1', 'bad'):
            self.assertFalse(ts.valid_address(addr))
        self.assertEqual(ts.url('fd7a:115c:a1e0::1', 8787), 'http://[fd7a:115c:a1e0::1]:8787/remote-access')

    def test_detection_only_status_filters_peers_and_public_addresses(self):
        result = {'BackendState':'Running', 'Self':{'TailscaleIPs':['100.75.1.2', 'fd7a:115c:a1e0::1','203.0.113.1']}, 'Peer':{'x':{'TailscaleIPs':['100.75.1.8']}}}
        with patch.object(ts.shutil, 'which', return_value='/usr/local/bin/tailscale'), patch.object(ts.subprocess, 'run', return_value=Mock(stdout=json.dumps(result))) as run:
            detected = ts.detect()
        self.assertEqual(detected['addresses'], ['100.75.1.2','fd7a:115c:a1e0::1'])
        self.assertEqual(run.call_args.args[0], ['/usr/local/bin/tailscale', 'status', '--json'])

    def test_logged_out_does_not_expose_addresses(self):
        with patch.object(ts.shutil, 'which', return_value='/bin/tailscale'), patch.object(ts.subprocess, 'run', return_value=Mock(stdout=json.dumps({'BackendState':'NeedsLogin','Self':{'TailscaleIPs':['100.75.1.2']}}))):
            self.assertEqual(ts.detect()['addresses'], [])

    def test_real_listener_lifecycle_using_only_loopback_fixture(self):
        def app(environ, start_response):
            start_response('200 OK', [('Content-Type','text/plain')])
            return [str(environ.get('family.tailscale_listener')).encode()]
        port = runtime.available_port()
        manager = ts.ListenerManager(app, port)
        with patch.object(manager, 'candidates', return_value=['127.0.0.1']):
            manager.configure(True)
            import urllib.request
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:' + str(port), timeout=3) as response:
                    self.assertEqual(response.read(), b'True')
            finally:
                manager.configure(False)
        self.assertEqual(manager.bound_addresses, [])
        with socket.socket() as sock:
            self.assertNotEqual(sock.connect_ex(('127.0.0.1', port)), 0)
