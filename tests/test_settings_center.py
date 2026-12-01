"""使用虚构临时档案检查设置状态、可跳过向导和权限。"""
import json
import re
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import urlsplit
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health
import settings_center


class SettingsCenterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='fictional-settings-center-')
        self.cloud_temp = tempfile.TemporaryDirectory(prefix='fictional-center-cloud-')
        self.directory = Path(self.temp.name)
        self.app = health.create_app(self.directory, run_background=False)
        self.app.config['TESTING'] = True
        self.client = self.app.test_client()
        self.client.get('/setup')
        self.post('/setup', name='虚构管理员', username='fictional-center', password='fictional-password-long')

    def tearDown(self):
        self.temp.cleanup()
        self.cloud_temp.cleanup()

    def post(self, route, **data):
        with self.client.session_transaction() as state:
            csrf = state.get('csrf', '')
        return self.client.post(route, data=dict(csrf=csrf, **data))

    def skip_all(self):
        for step in ('family', 'ai', 'storage'):
            response = self.post('/setup/' + step, action='skip', name='不能保存的家人', provider='deepseek', api_key='fictional-not-saved', power_enabled='1')
            self.assertEqual(response.status_code, 303)
        self.assertTrue(response.location.endswith('/setup/complete'))

    def cards(self):
        with self.app.test_request_context('/settings-center'):
            with health.open_db(self.app.config['DB_PATH']) as db:
                return {item['key']: item for item in settings_center.settings_cards(db, self.directory, {'update_url': ''})}

    def put(self, key, value):
        with health.open_db(self.app.config['DB_PATH']) as db:
            db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (key, json.dumps(value) if isinstance(value, dict) else value))

    def test_all_optional_steps_skip_without_saving_submitted_fields(self):
        with patch('ai_providers.save_key') as key:
            self.skip_all()
            key.assert_not_called()
        with health.open_db(self.app.config['DB_PATH']) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM members').fetchone()[0], 1)
            self.assertEqual(json.loads(db.execute("SELECT value FROM settings WHERE key='setup_skipped'").fetchone()[0]), ['family', 'ai', 'storage'])
            for name in ('ai_config', 'cloud_config', 'backup_config', 'power_prevent_sleep', 'outside_config'):
                self.assertIsNone(db.execute('SELECT value FROM settings WHERE key=?', (name,)).fetchone())
        cards = self.cards()
        for key in ('family','accounts','ai','backup'):
            self.assertEqual(cards[key]['status'], '未设置', key)
        for key in ('cloud','inbox','pdf','lan','outside','power','startup','maintenance'):
            self.assertEqual(cards[key]['status'], '未开启', key)
            self.assertFalse(cards[key]['missing'], key)
        self.assertEqual(sum(card['missing'] for card in cards.values()), 4)
        done = self.client.get('/setup/complete').get_data(as_text=True)
        for text in ('本次跳过的项目', '云盘收件箱', '复诊汇总 PDF', '去设置', '查看教程', '进入家庭档案'):
            self.assertIn(text, done)

    def test_every_step_has_explicit_skip_and_admin_creation_cannot_skip(self):
        self.assertEqual(self.client.get('/setup/family').status_code, 200)
        for step in ('family', 'ai', 'storage'):
            page = self.client.get('/setup/' + step).get_data(as_text=True)
            self.assertIn('name="action" value="skip"', page)
            self.assertIn('跳过，稍后在设置中心设置', page)
            self.post('/setup/' + step, action='skip')
        blank = health.create_app(self.directory / 'fresh', run_background=False).test_client()
        blank.get('/setup')
        with blank.session_transaction() as state:
            csrf = state['csrf']
        page = blank.post('/setup', data={'csrf':csrf, 'action':'skip'})
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('/setup/family', page.headers.get('Location',''))

    def test_cards_cover_all_settings_and_statuses_without_probing(self):
        self.skip_all()
        with patch('ai_providers.detect', side_effect=AssertionError('不应检测客户端')), patch('ai_providers.has_key', side_effect=AssertionError('不应访问钥匙串')), patch('subprocess.run', side_effect=AssertionError('不应执行系统探测')):
            page = self.client.get('/settings-center')
            self.assertEqual(page.status_code, 200)
            self.assertIn('设置中心', page.get_data(as_text=True))
        self.assertEqual(len(self.cards()), 16)
        for key in ('ai_config','backup_config','cloud_config','outside_config','remote_config'):
            self.put(key, {'provider':'off','enabled':False})
        self.put('lan_enabled','0'); self.put('power_prevent_sleep','0'); self.put('desktop_login_enabled','0')
        cards = self.cards()
        self.assertEqual(cards['ai']['status'], '已设置')
        self.assertIn('关闭', cards['ai']['reason'])
        self.assertEqual(cards['backup']['status'], '未设置')
        for key in ('cloud','inbox','pdf','outside','maintenance','lan','power','startup'):
            self.assertEqual(cards[key]['status'], '未开启', key)
            self.assertFalse(cards[key]['missing'], key)
        self.assertEqual(cards['tutorials']['status'], '已设置')
        for key in ('restore','update','uninstall'):
            self.assertEqual(cards[key]['status'], '')
            self.assertFalse(cards[key]['missing'])

    def test_settings_update_status_from_existing_shared_routes(self):
        self.skip_all()
        self.post('/family', action='member', name='虚构家人乙')
        self.assertEqual(self.cards()['family']['status'], '已设置')
        self.post('/settings', action='save', provider='off')
        self.assertEqual(self.cards()['ai']['status'], '已设置')
        self.post('/settings/cloud', sync_provider='custom', custom_path=self.cloud_temp.name, delete_original='1')
        cards = self.cards()
        self.assertEqual(cards['cloud']['status'], '已设置')
        self.assertEqual(cards['inbox']['status'], '已设置')
        self.assertEqual(cards['pdf']['status'], '未开启')

    def test_bad_config_and_saved_errors_are_visible(self):
        self.skip_all()
        self.put('ai_config', 'broken-json')
        self.assertEqual(self.cards()['ai']['status'], '有问题')
        self.put('backup_config', {'enabled':True})
        self.put('cloud_config', {'provider':'custom','root':'/fictional/path'})
        (self.directory / 'sync-state.json').write_text(json.dumps({'errors':['本机加密备份失败，请检查钥匙串授权和磁盘空间。','云盘备份复制失败，本机备份仍保留，下一次扫描会重试。'],'inbox':{'errors':['虚构收件箱失败']}}))
        cards = self.cards()
        for key in ('backup','cloud','inbox'):
            self.assertEqual(cards[key]['status'], '有问题')
        self.put('outside_config', {'enabled':True,'method':'manual','public_url':'https://fictional.example'})
        (self.directory/'remote-access').mkdir()
        (self.directory/'remote-access/error.json').write_text('{"code":"missing_token"}')
        self.assertIn('隧道令牌', self.cards()['outside']['reason'])
        self.put('outside_config', {'enabled':False,'method':'manual'})
        self.assertEqual(self.cards()['outside']['status'], '未开启')
        (self.directory/'sync-state.json').write_text('{"inbox": "invalid"}')
        self.assertEqual(self.client.get('/settings-center').status_code, 200)
        (self.directory/'sync-state.json').write_text('{"errors":1, "inbox":{"errors":false}}')
        self.assertEqual(self.client.get('/settings-center').status_code, 200)

    def test_optional_pdf_error_does_not_reopen_completed_basic_tasks(self):
        self.skip_all()
        self.post('/family', action='member', name='虚构家人乙')
        with health.open_db(self.app.config['DB_PATH']) as db:
            member = db.execute("SELECT id FROM members WHERE name='虚构家人乙'").fetchone()[0]
        self.assertEqual(self.post('/family/admin', action='account', member=str(member), username='fictional-family', password='fictional-family-password').status_code, 303)
        self.post('/settings', action='save', provider='off')
        self.put('backup_config', {'enabled':True})
        self.put('cloud_config', {'provider':'custom','root':self.cloud_temp.name,'sync_pdf':True})
        (self.directory/'sync-state.json').write_text(json.dumps({'backup':{'verified':True},'errors':['复诊汇总 PDF 导出失败，下一次扫描会重试。']}))
        cards = self.cards()
        self.assertEqual(cards['backup']['status'], '已设置')
        self.assertEqual(cards['cloud']['status'], '有问题')
        self.assertFalse(cards['cloud']['missing'])
        self.assertEqual(sum(card['missing'] for card in cards.values()), 0)
        self.assertNotIn('id="settings-reminder"', self.client.get('/archive').get_data(as_text=True))
        self.put('cloud_config', {'provider':'off','sync_pdf':True})
        self.assertEqual(self.cards()['pdf']['status'], '未开启')
        self.assertEqual(sum(card['missing'] for card in self.cards().values()), 0)

    def test_startup_uses_app_owned_marker(self):
        self.skip_all()
        self.put('desktop_login_enabled','0')
        (self.directory/'desktop-login.json').write_text('{"enabled":true}')
        self.assertEqual(self.cards()['startup']['status'], '已设置')
        (self.directory/'desktop-login.json').write_text('{"enabled":false}')
        self.assertEqual(self.cards()['startup']['status'], '未开启')

    def test_home_reminder_can_be_dismissed_but_center_count_stays(self):
        self.skip_all()
        initial = self.client.get('/archive').get_data(as_text=True)
        self.assertIn('id="settings-reminder"', initial)
        count = sum(item['missing'] for item in self.cards().values())
        self.assertEqual(count, 4)
        self.assertIn(str(count), initial)
        self.assertIn('基础设置', initial)
        self.assertEqual(self.post('/settings-center/hide-reminder').status_code, 303)
        self.assertNotIn('id="settings-reminder"', self.client.get('/archive').get_data(as_text=True))
        self.assertRegex(self.client.get('/settings-center').get_data(as_text=True), r'id="basic-settings-count" data-missing-count="' + str(count) + r'">' + str(count) + r'</strong>')

    def test_every_settings_card_has_working_destination_and_anchor(self):
        self.skip_all()
        for key, card in self.cards().items():
            target = urlsplit(card['href'])
            result = self.client.get(target.path)
            self.assertEqual(result.status_code, 200, (key, card['href']))
            if target.fragment:
                self.assertIn('id="' + target.fragment + '"', result.get_data(as_text=True), key)

    def test_groups_and_basic_todo_count_ignore_optional_features(self):
        self.skip_all()
        cards = self.cards()
        self.assertEqual({key for key, card in cards.items() if card['group'] == 'basic'}, {'family','accounts','ai','backup'})
        self.assertEqual({key for key, card in cards.items() if card['group'] == 'tools'}, {'restore','update','uninstall'})
        self.assertEqual(sum(card['missing'] for card in cards.values()), 4)
        self.post('/family', action='member', name='虚构家人乙')
        self.assertEqual(sum(card['missing'] for card in self.cards().values()), 3)
        self.post('/settings/cloud', sync_provider='custom', custom_path=self.cloud_temp.name, delete_original='1')
        self.assertEqual(sum(card['missing'] for card in self.cards().values()), 3)
        self.post('/settings', action='save', provider='off')
        self.assertEqual(sum(card['missing'] for card in self.cards().values()), 2)
        for route in ('/archive', '/setup/complete', '/settings-center'):
            page = self.client.get(route).get_data(as_text=True)
            self.assertIn('基础设置', page, route)
            self.assertIn('data-missing-count="2"', page, route)

    def test_basic_errors_still_count_but_optional_errors_do_not(self):
        self.skip_all()
        self.put('ai_config', 'invalid-json')
        self.put('cloud_config', 'invalid-json')
        cards = self.cards()
        self.assertEqual(cards['ai']['status'], '有问题')
        self.assertTrue(cards['ai']['missing'])
        self.assertEqual(cards['cloud']['status'], '有问题')
        self.assertFalse(cards['cloud']['missing'])
        self.assertEqual(sum(card['missing'] for card in cards.values()), 4)

    def test_preferences_appear_once_and_tools_have_no_status_badge(self):
        self.skip_all()
        page = self.client.get('/settings-center').get_data(as_text=True)
        self.assertEqual(len(re.findall(r'<h[23]>教程偏好</h[23]>', page)), 1)
        self.assertEqual(page.count('name="offline_only"'), 1)
        self.assertIn('id="setting-tutorials"', page)
        for key in ('restore','update','uninstall'):
            card = re.search(r'<(?:section|article)\b[^>]*data-setting-key="' + key + r'"[^>]*>(.*?)</(?:section|article)>', page, re.S)
            self.assertIsNotNone(card, key)
            self.assertNotIn('setting-status', card.group(1), key)
        for key in ('family','accounts','ai','backup'):
            self.assertTrue(self.cards()[key]['status_class'], key)
        self.assertNotEqual(self.cards()['family']['status_class'], self.cards()['cloud']['status_class'])

    def test_center_preferences_require_admin_local_and_csrf(self):
        self.skip_all()
        self.assertEqual(self.client.post('/settings-center', data={'action':'tutorials'}).status_code, 400)
        self.assertEqual(self.post('/settings-center', action='tutorials', offline_only='1').status_code, 303)
        with health.open_db(self.app.config['DB_PATH']) as db:
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='tutorial_offline_only'").fetchone()[0], '1')
        with self.client.session_transaction() as state:
            csrf = state['csrf']
        self.assertEqual(self.client.post('/settings-center', data={'csrf':csrf,'action':'tutorials'}, environ_overrides={'REMOTE_ADDR':'192.0.2.2'}).status_code, 403)
        with health.open_db(self.app.config['DB_PATH']) as db:
            db.execute('UPDATE accounts SET admin=0')
        self.assertEqual(self.client.get('/settings-center').status_code, 403)


if __name__ == '__main__':
    unittest.main()
