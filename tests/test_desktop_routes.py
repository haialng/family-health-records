"""Desktop settings stay local; branding follows a single config."""
from contextlib import closing
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from werkzeug.security import generate_password_hash
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health

class DesktopRoutes(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='family-desktop-routes-')
        self.addCleanup(self.temp.cleanup)
        self.app = health.create_app(Path(self.temp.name), run_background=False)
        self.app.config['TESTING'] = True
        with closing(health.open_db(self.app.config['DB_PATH'])) as db, db:
            db.execute("INSERT INTO members(id,name) VALUES(1,'虚构管理员')")
            db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES(1,1,'sample',?,1)", (generate_password_hash('fictional-password-long'),))
            db.execute("INSERT OR REPLACE INTO settings VALUES('setup_step','done')")
        self.client = self.app.test_client()
        with self.client.session_transaction() as state:
            state.update(uid=1, version=0, csrf='fictional-csrf')

    def test_settings_render_and_empty_update_makes_no_network(self):
        import desktop_runtime
        config = {**desktop_runtime.brand(), 'update_url': ''}
        with patch('desktop_runtime.brand', return_value=config), patch('urllib.request.build_opener') as network:
            self.assertIn('尚未配置', self.client.get('/settings').get_data(as_text=True))
            result = self.client.post('/settings/check-update', data={'csrf':'fictional-csrf'}, follow_redirects=True)
            self.assertIn('尚未配置发布地址', result.get_data(as_text=True))
            network.assert_not_called()

    def test_configured_settings_get_does_not_check_updates(self):
        with patch('urllib.request.build_opener') as network:
            self.assertEqual(self.client.get('/settings').status_code, 200)
            network.assert_not_called()

    def test_login_controls_csrf_and_local_peer(self):
        with patch('desktop_runtime.set_login') as login:
            self.assertEqual(self.client.post('/settings/desktop-login', data={'enabled':'1'}).status_code,400)
            self.assertEqual(self.client.post('/settings/desktop-login', data={'csrf':'fictional-csrf','enabled':'1'}).status_code,303)
            login.assert_called_once_with(True, data_dir=Path(self.temp.name))
            self.assertEqual(self.client.post('/settings/desktop-login', data={'csrf':'fictional-csrf'}, environ_overrides={'REMOTE_ADDR':'192.168.1.20'}).status_code,403)

    def test_manifest_and_page_follow_brand_change(self):
        with patch('desktop_runtime.brand', return_value={'app_name':'虚构更名','version':'0.3.0','update_url':'','bundle_id':'io.example.sample'}):
            self.assertEqual(self.client.get('/app.webmanifest').json['name'],'虚构更名')
            self.assertIn('虚构更名',self.client.get('/settings').get_data(as_text=True))
