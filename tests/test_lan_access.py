"""Opt-in LAN listeners, device pairing, local controls and insecure-camera fallback."""
from contextlib import closing
from pathlib import Path
import re
import socket
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health_app
import lan_access
import remote_access as remote


class LanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='family-lan-fictional-')
        self.app = health_app.create_app(Path(self.tmp.name), run_background=False)
        self.app.config.update(TESTING=True, LAN_PORT=8787, LAN_TEST_ADDRESSES=['192.168.44.2'])
        self.local = self.app.test_client()
        self.phone = self.app.test_client()
        self.local.get('/setup')
        self.post('/setup', name='虚构管理员', username='sample-admin', password='fictional-long-password')
        self.post('/setup/family', action='next')
        self.post('/setup/ai', action='save', provider='off')
        self.post('/setup/storage')

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, url, **data):
        with self.local.session_transaction() as state:
            token = state.get('csrf', '')
        return self.local.post(url, data={'csrf': token, **data})

    def phone_get(self, url, client=None, **kwargs):
        return (client or self.phone).get(url, base_url='http://192.168.44.2:8787',
                       environ_overrides={'REMOTE_ADDR': '192.168.44.88'}, **kwargs)

    def phone_post(self, url, data, client=None, **kwargs):
        return (client or self.phone).post(url, base_url='http://192.168.44.2:8787',
                       environ_overrides={'REMOTE_ADDR': '192.168.44.88'}, data=data, **kwargs)

    def allow(self):
        with closing(health_app.open_db(self.app.config['DB_PATH'])) as db, db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('lan_enabled','1')")

    def token(self, response):
        return re.search(r'name="csrf" value="([^"]+)"', response.get_data(as_text=True)).group(1)

    def invite(self):
        with closing(health_app.open_db(self.app.config['DB_PATH'])) as db, db:
            return remote.new_invite(db, '虚构手机甲')

    def pair(self):
        self.allow()
        csrf = self.token(self.phone_get('/remote-access'))
        return self.phone_post('/remote-access', {'csrf': csrf, 'code': self.invite()})

    def test_defaults_closed_and_turning_on_changes_listener_before_save(self):
        self.assertEqual(self.phone_get('/login').status_code, 403)
        manager = Mock(bound_addresses=['192.168.44.2'])
        self.app.extensions['lan_manager'] = manager
        result = self.post('/settings/lan', action='toggle', lan_enabled='1')
        self.assertEqual(result.status_code, 303)
        manager.configure.assert_called_once_with(True)
        with closing(health_app.open_db(self.app.config['DB_PATH'])) as db, db:
            self.assertTrue(lan_access.enabled(db))
        self.assertEqual(self.phone_get('/').status_code, 303)
        self.post('/settings/lan', action='toggle')
        manager.configure.assert_called_with(False)
        self.assertEqual(self.phone_get('/login').status_code, 403)

    def test_failed_listener_does_not_claim_enabled(self):
        self.app.extensions['lan_manager'] = Mock(bound_addresses=[], configure=Mock(side_effect=ValueError('没有找到家庭局域网地址')))
        self.post('/settings/lan', action='toggle', lan_enabled='1')
        with closing(health_app.open_db(self.app.config['DB_PATH'])) as db, db:
            self.assertFalse(lan_access.enabled(db))
        self.assertIn('没有找到家庭局域网地址', self.local.get('/settings').get_data(as_text=True))

    def test_unpaired_device_redirected_pair_once_then_login_and_revoke(self):
        self.allow()
        denied = self.phone_get('/upload')
        self.assertEqual(denied.status_code, 303)
        self.assertTrue(denied.location.endswith('/remote-access'))
        first = self.phone_get('/remote-access')
        code = self.invite()
        response = self.phone_post('/remote-access', {'csrf': self.token(first), 'code': code})
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.location.endswith('/login'))
        cookie = response.headers.getlist('Set-Cookie')[0]
        self.assertIn(remote.LAN_DEVICE_COOKIE, cookie)
        self.assertNotIn('Secure', cookie)
        self.assertIn('HttpOnly', cookie)
        login = self.phone_get('/login')
        logged = self.phone_post('/login', {'csrf': self.token(login), 'username': 'sample-admin',
                                          'password': 'fictional-long-password'})
        self.assertEqual(logged.status_code, 302)
        self.assertEqual(self.phone_get('/upload').status_code, 200)
        other = self.app.test_client()
        denied = self.phone_post('/remote-access', {'csrf': self.token(self.phone_get('/remote-access', client=other)), 'code': code}, client=other)
        self.assertEqual(denied.status_code, 403)
        with closing(health_app.open_db(self.app.config['DB_PATH'])) as db, db:
            device = db.execute('SELECT id FROM remote_devices WHERE device_hash IS NOT NULL').fetchone()[0]
        self.post('/settings/lan', action='revoke', device_id=str(device))
        self.assertTrue(self.phone_get('/upload').location.endswith('/remote-access'))

    def test_paired_family_account_can_upload_but_cannot_manage_settings(self):
        self.post('/family', action='member', name='虚构家人乙')
        with closing(health_app.open_db(self.app.config['DB_PATH'])) as db, db:
            member_id = db.execute("SELECT id FROM members WHERE name='虚构家人乙'").fetchone()[0]
        created = self.post('/family/admin', action='account', member=str(member_id),
                            username='sample-family', password='fictional-family-password')
        self.assertEqual(created.status_code, 303)
        self.pair()
        login = self.phone_get('/login')
        accepted = self.phone_post('/login', {'csrf': self.token(login), 'username': 'sample-family',
                                            'password': 'fictional-family-password'})
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(self.phone_get('/upload').status_code, 200)
        self.assertEqual(self.phone_get('/settings').status_code, 403)

    def test_lan_controls_require_local_admin_and_csrf(self):
        self.pair()
        login = self.phone_get('/login')
        self.phone_post('/login', {'csrf': self.token(login), 'username': 'sample-admin', 'password': 'fictional-long-password'})
        page = self.phone_get('/settings')
        denied = self.phone_post('/settings/lan', {'csrf': self.token(page), 'action': 'invite', 'label': '手机'})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(self.local.post('/settings/lan', data={'action': 'toggle', 'lan_enabled': '1'}).status_code, 400)
        with closing(health_app.open_db(self.app.config['DB_PATH'])) as db, db:
            db.execute('UPDATE accounts SET admin=0')
        self.assertEqual(self.post('/settings/lan', action='toggle').status_code, 403)

    def test_invalid_origin_host_source_and_setup_rejected(self):
        self.allow()
        self.assertEqual(self.phone_get('/setup').status_code, 403)
        first = self.phone_get('/remote-access')
        fields = {'csrf': self.token(first), 'code': self.invite()}
        self.assertEqual(self.phone_post('/remote-access', fields, headers={'Origin': 'https://hostile.example'}).status_code, 403)
        self.assertEqual(self.phone_get('/remote-access', headers={'Host': 'hostile.example'}).status_code, 403)
        denied = self.phone.get('/remote-access', base_url='http://192.168.44.2:8787', environ_overrides={'REMOTE_ADDR': '203.0.113.4'})
        self.assertEqual(denied.status_code, 403)
        wrong_port = self.phone.get('/remote-access', base_url='http://192.168.44.2:9999', environ_overrides={'REMOTE_ADDR': '192.168.44.88'})
        self.assertEqual(wrong_port.status_code, 403)

    def test_phone_upload_explains_http_file_camera_and_qr_is_offline_svg(self):
        self.pair()
        page = self.phone_get('/login')
        self.phone_post('/login', {'csrf': self.token(page), 'username': 'sample-admin', 'password': 'fictional-long-password'})
        page = self.phone_get('/upload').get_data(as_text=True)
        self.assertIn('拍照或从相册选择', page)
        self.assertIn('浏览器不允许网页直接取景', page)
        self.assertIn('capture="environment"', page)
        self.app.extensions['lan_manager'] = Mock(bound_addresses=['192.168.44.2'])
        svg = self.local.get('/settings/lan-qr/0')
        self.assertEqual(svg.status_code, 200)
        self.assertEqual(svg.mimetype, 'image/svg+xml')
        self.assertIn(b'<svg', svg.data)
        self.assertEqual(self.phone_get('/settings/lan-qr/0').status_code, 403)
        self.assertEqual(self.local.get('/settings/lan-qr/5').status_code, 404)

    def test_listener_is_created_reused_then_really_closed(self):
        with closing(socket.socket()) as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        manager = lan_access.ListenerManager(self.app, port)
        # Loopback test address only: bind/open/close real sockets without exposing a test server.
        with patch.object(lan_access, 'addresses', return_value=['127.0.0.1']):
            try:
                manager.configure(True)
                first = manager.listeners[0][1]
                with socket.create_connection(('127.0.0.1', port), timeout=2):
                    pass
                manager.configure(True)
                self.assertIs(manager.listeners[0][1], first)
                manager.configure(False)
                self.assertEqual(manager.bound_addresses, [])
                with self.assertRaises(OSError):
                    socket.create_connection(('127.0.0.1', port), timeout=.2)
            finally:
                manager.configure(False)

    def test_transport_probe_failure_closes_sockets_and_does_not_claim_enabled(self):
        with closing(socket.socket()) as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        manager = lan_access.ListenerManager(self.app, port)
        with patch.object(lan_access, 'addresses', return_value=['127.0.0.1']), \
             patch.object(manager, '_probe', return_value=False):
            with self.assertRaisesRegex(ValueError, '手机访问尚未开启'):
                manager.configure(True)
        self.assertEqual(manager.bound_addresses, [])
        with self.assertRaises(OSError):
            socket.create_connection(('127.0.0.1', port), timeout=.2)

    def test_probe_never_enters_business_app_and_shutdown_joins_threads(self):
        with closing(socket.socket()) as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        business = Mock(side_effect=AssertionError('健康检查不能进入业务或读取档案'))
        manager = lan_access.ListenerManager(business, port)
        with patch.object(lan_access, 'addresses', return_value=['127.0.0.1']), \
             patch.object(lan_access.threading, 'excepthook') as thread_error:
            for _ in range(4):
                manager.configure(True)
                thread = manager.listeners[0][3]
                self.assertTrue(manager._probe('127.0.0.1'))
                manager.configure(False)
                self.assertFalse(thread.is_alive())
            thread_error.assert_not_called()
        business.assert_not_called()

    def test_discovery_accepts_only_rfc1918_and_does_not_contact_network(self):
        output = ' inet 127.0.0.1 netmask x\n inet 192.168.2.4 netmask x\n inet 169.254.3.4 netmask x\n inet 100.64.1.3 netmask x\n inet 10.2.3.4 netmask x\n'
        with patch.object(lan_access.subprocess, 'run', return_value=Mock(stdout=output)) as command:
            self.assertEqual(lan_access.addresses(), ['10.2.3.4', '192.168.2.4'])
            self.assertEqual(command.call_args.args[0], ['/sbin/ifconfig'])
        self.assertFalse(lan_access.private_address('172.32.0.1'))
        self.assertTrue(lan_access.private_address('172.16.0.1'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
