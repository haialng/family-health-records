"""Encrypted preflight and exact rollback after a partially committed migration."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health
import backup
import app_upgrade as upgrade
from desktop_routes import check_update

KEY = b'fictional-upgrade-recovery-key-32'


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='family-upgrade-')
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name) / 'data'
        self.path = health.initialize(self.data)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO members(name) VALUES('虚构家人')")
        self.key = patch.object(backup, 'load_recovery_key', return_value=KEY)
        self.key.start()
        self.addCleanup(self.key.stop)

    def names(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [row[0] for row in db.execute('SELECT name FROM members')]

    def test_prepare_creates_authenticated_pinned_backup_and_migrate_commits(self):
        result = upgrade.prepare(self.data)
        target = self.data / result['backup']
        self.assertTrue(target.read_bytes().startswith(backup.MAGIC))
        self.assertNotIn(b'SQLite format 3', target.read_bytes())
        backup.verify_backup(target, password=KEY, data_dir=self.data)
        self.assertEqual(upgrade.migrate(self.data)['status'], 'migrated')
        self.assertEqual(upgrade.commit(self.data)['status'], 'committed')
        self.assertEqual(upgrade.migrate(self.data)['status'], 'committed')
        self.assertEqual(self.names(), ['虚构家人'])

    def test_partial_committed_migration_failure_restores_exact_old_schema_and_data(self):
        upgrade.prepare(self.data)
        def broken(data_dir):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('CREATE TABLE failed_migration(value TEXT)')
                db.execute("UPDATE members SET name='迁移损坏内容'")
            raise RuntimeError('fictional migration failure')
        with self.assertRaisesRegex(RuntimeError, '已恢复升级前数据'):
            upgrade.migrate(self.data, initializer=broken)
        self.assertEqual(self.names(), ['虚构家人'])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='failed_migration'").fetchone())
        self.assertEqual(upgrade.migrate(self.data)['status'], 'rolled_back')

    def test_missing_key_aborts_before_state_or_database_change(self):
        with patch.object(backup, 'load_recovery_key', side_effect=ValueError('尚未启用备份')):
            with self.assertRaises(ValueError):
                upgrade.prepare(self.data)
        self.assertFalse((self.data / upgrade.STATE).exists())
        self.assertEqual(self.names(), ['虚构家人'])

    def test_tampered_backup_rejected_without_changing_current_data(self):
        result = upgrade.prepare(self.data)
        (self.data / result['backup']).write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, '校验失败'):
            upgrade.rollback(self.data)
        self.assertEqual(self.names(), ['虚构家人'])

    def test_startup_failure_after_migration_can_rollback(self):
        upgrade.prepare(self.data)
        upgrade.migrate(self.data)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE members SET name='升级后'")
        self.assertEqual(upgrade.rollback(self.data)['status'], 'rolled_back')
        self.assertEqual(self.names(), ['虚构家人'])

    def test_pending_upgrade_cannot_overwrite_recovery_snapshot(self):
        upgrade.prepare(self.data)
        with self.assertRaisesRegex(ValueError, '上次升级'):
            upgrade.prepare(self.data)

    def test_failed_rollback_blocks_start_and_cannot_overwrite_recovery(self):
        upgrade.prepare(self.data)
        state = backup.read_state(self.data / upgrade.STATE)
        state['status'] = 'rollback_failed'
        backup.write_json(self.data / upgrade.STATE, state)
        with self.assertRaisesRegex(RuntimeError, '上次迁移恢复失败'):
            upgrade.migrate(self.data)
        with self.assertRaisesRegex(ValueError, '上次升级'):
            upgrade.prepare(self.data)
        self.assertEqual(upgrade._state(self.data)['sha256'], state['sha256'])

    def test_fresh_install_needs_no_key(self):
        fresh = self.data.parent / 'fresh'
        self.assertEqual(upgrade.prepare(fresh)['status'], 'fresh')
        self.assertEqual(upgrade.migrate(fresh)['status'], 'none')


class UpdateTests(unittest.TestCase):
    def test_unconfigured_does_not_connect(self):
        with patch('urllib.request.build_opener') as network:
            self.assertIn('尚未配置', check_update({})['message'])
            network.assert_not_called()

    def test_explicit_query_reads_only_version(self):
        requests = []
        def opened(request, timeout):
            requests.append((request, timeout))
            return BytesIO(b'{"version":"0.4.0"}')
        self.assertTrue(check_update({'version':'0.3.0','update_url':'https://updates.example/latest.json'}, opened)['available'])
        self.assertEqual(requests[0][0].data, None)
        self.assertEqual(requests[0][1], 10)

    def test_github_release_tag_matches_current_version(self):
        config = {'version':'0.4.0','update_url':'https://api.github.com/repos/sample/records/releases/latest'}
        result = check_update(config, lambda *a, **k: BytesIO(b'{"tag_name":"v0.4.0"}'))
        self.assertEqual(result['version'], '0.4.0')
        self.assertFalse(result['available'])
        self.assertIn('当前已是最新', result['message'])

    def test_invalid_and_oversized_response_rejected(self):
        for raw in (b'{"version":"bad"}', b'x'*65537):
            with self.assertRaises(ValueError):
                check_update({'update_url':'https://updates.example/latest.json'}, lambda *a, **k: BytesIO(raw))
        with self.assertRaises(ValueError):
            check_update({'update_url':'http://updates.example/latest.json'})
