"""使用临时数据库与虚构账号验证防休眠界面、保存边界和首次向导。"""
from contextlib import closing
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health
import power_runtime
import remote_runtime


class PowerUITests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='fictional-power-ui-')
        self.directory = Path(self.temporary.name)
        self.app = health.create_app(self.directory, run_background=False)
        self.app.config['TESTING'] = True
        self.client = self.app.test_client()
        self.client.get('/setup')
        self.post('/setup', name='虚构户主', username='fictional-power-admin',
                  password='fictional-password-2026')
        self.post('/setup/family', action='next')
        self.post('/setup/ai', action='save', provider='off')

    def tearDown(self):
        self.temporary.cleanup()

    def post(self, route, **fields):
        with self.client.session_transaction() as session:
            csrf = session.get('csrf', '')
        return self.client.post(route, data={'csrf': csrf, **fields})

    def enabled(self):
        with closing(health.open_db(self.app.config['DB_PATH'])) as db:
            return power_runtime.load_enabled(db)

    def test_first_wizard_and_settings_default_off_and_show_guidance(self):
        self.assertFalse(self.enabled())
        wizard = self.client.get('/setup/storage').get_data(as_text=True)
        self.assertIn('接电源时防止休眠', wizard)
        checkbox = re.search(r'<input type="checkbox" name="power_enabled"[^>]*>', wizard).group(0)
        self.assertNotIn('checked', checkbox)
        self.assertIn('建议同时打开', wizard)
        self.assertIn('正在用电池时不阻止休眠', wizard)
        self.assertIn('显示器仍可关闭', wizard)
        self.assertRegex(wizard, r'formaction="/settings/power" formnovalidate')
        self.post('/setup/storage')
        self.assertIn('接电源时防止休眠', self.client.get('/settings').get_data(as_text=True))

    def test_wizard_can_save_power_separately_and_remains_on_same_step(self):
        response = self.post('/settings/power', power_enabled='1')
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.location.endswith('/setup/storage'))
        self.assertTrue(self.enabled())
        with closing(health.open_db(self.app.config['DB_PATH'])) as db:
            self.assertFalse(remote_runtime.load_config(db)['enabled'])
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='setup_step'").fetchone()[0], 'storage')
        page = self.client.get(response.location).get_data(as_text=True)
        self.assertRegex(page, r'name="power_enabled" value="1" checked')

    def test_external_setup_failure_keeps_power_choice_in_its_own_transaction(self):
        with patch.object(remote_runtime, 'set_agent'), patch.object(remote_runtime, 'binary_path'):
            response = self.post('/settings/outside', action='enable', method='manual',
                                 public_url='invalid', power_present='1', power_enabled='1')
        self.assertEqual(response.status_code, 303)
        self.assertTrue(self.enabled())
        page = self.client.get(response.location).get_data(as_text=True)
        self.assertIn('请输入完整的 HTTPS 网址', page)
        self.assertRegex(page, r'name="power_enabled" value="1" checked')

    def test_unchecked_save_turns_power_off_without_changing_external_configuration(self):
        self.post('/settings/power', power_enabled='1')
        self.post('/settings/power', method='cloudflare', public_url='https://fictional.example')
        self.assertFalse(self.enabled())
        with closing(health.open_db(self.app.config['DB_PATH'])) as db:
            self.assertFalse(remote_runtime.load_config(db)['enabled'])

    def test_external_posts_without_power_fields_preserve_previous_choice(self):
        self.post('/settings/power', power_enabled='1')
        with patch.object(remote_runtime, 'set_agent'):
            self.post('/settings/outside', action='enable', method='off')
        self.assertTrue(self.enabled())

    def test_state_page_shows_battery_reason_and_fixed_remote_service_message(self):
        self.post('/setup/storage')
        message = '未生效：正在用电池；接电源后恢复。'
        with patch.object(power_runtime, 'status', return_value={'enabled': True, 'active': False, 'message': message}), \
             patch.object(remote_runtime, 'status_message', return_value='钥匙串没有可用的隧道令牌，请在本机设置页重新保存。'):
            page = self.client.get('/settings').get_data(as_text=True)
        self.assertIn(message, page)
        self.assertIn('钥匙串没有可用的隧道令牌', page)

    def test_power_control_requires_local_admin_and_csrf(self):
        self.assertEqual(self.client.post('/settings/power', data={'power_enabled': '1'}).status_code, 400)
        with self.client.session_transaction() as session:
            csrf = session['csrf']
        response = self.client.post('/settings/power', data={'csrf': csrf, 'power_enabled': '1'},
                                    environ_overrides={'REMOTE_ADDR': '192.0.2.15'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.enabled())
        with closing(health.open_db(self.app.config['DB_PATH'])) as db:
            with db:
                db.execute('UPDATE accounts SET admin=0')
        self.assertEqual(self.post('/settings/power', power_enabled='1').status_code, 403)
        self.assertFalse(self.enabled())


if __name__ == '__main__':
    unittest.main(verbosity=2)
