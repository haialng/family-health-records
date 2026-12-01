"""Cloud sync uses only temporary roots and fictional media."""
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cloud_sync as cloud


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir()
        self.data = self.base / 'local'
        self.data.mkdir()
        self.root = self.base / 'cloud'
        self.paths = cloud.prepare_sync_root(self.root, self.data, home=self.home)
        self.calls = []

    def enqueue(self, path, owner):
        self.calls.append((path.name, owner, path.read_bytes()))
        return 'durable-job'

    def scan(self, **kwargs):
        return cloud.scan_inbox(self.data, self.root, ['妈妈', '爸爸'], self.enqueue, **kwargs)

    def media(self, name='fictional.png', content=b'fictional photo'):
        path = self.paths['inbox'] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_detection_missing_and_multiple_accounts(self):
        detected = cloud.detect_locations(self.home)
        self.assertFalse(detected['icloud']['available'])
        self.assertIn('开启', detected['icloud']['reason'])
        self.assertFalse(detected['onedrive']['available'])
        icloud = self.home / 'Library/Mobile Documents/com~apple~CloudDocs'
        icloud.mkdir(parents=True)
        for account in ('OneDrive-Fictional-A', 'OneDrive-Fictional-B'):
            (self.home / 'Library/CloudStorage' / account).mkdir(parents=True)
        detected = cloud.detect_locations(self.home)
        self.assertTrue(detected['icloud']['available'])
        self.assertEqual(len(detected['onedrive']['roots']), 2)
        with self.assertRaises(ValueError):
            cloud.resolve_sync_root('onedrive', self.data, home=self.home)
        selected = detected['onedrive']['roots'][1]
        actual = cloud.resolve_sync_root('onedrive', self.data, home=self.home, onedrive_root=selected)
        self.assertEqual(actual, Path(selected) / '家庭健康档案')
        self.assertEqual(cloud.resolve_sync_root('icloud', self.data, home=self.home), icloud / '家庭健康档案')

    def test_single_onedrive_auto_select_and_invalid_provider_selection(self):
        account = self.home / 'Library/CloudStorage/OneDrive-Fictional'
        account.mkdir(parents=True)
        self.assertEqual(cloud.resolve_sync_root('onedrive', self.data, home=self.home), account / '家庭健康档案')
        with self.assertRaises(ValueError):
            cloud.resolve_sync_root('onedrive', self.data, home=self.home, onedrive_root=str(self.root))
        self.assertIsNone(cloud.resolve_sync_root('none', self.data))

    def test_custom_and_subfolder_creation(self):
        selected = cloud.resolve_sync_root('custom', self.data, custom_path=str(self.root), home=self.home)
        self.assertEqual(set(p.name for p in cloud.prepare_sync_root(selected, self.data).values()),
                         {'备份', '收件箱', '复诊汇总'})
        for folder in ('../escape', '.', ''):
            with self.assertRaises(ValueError):
                cloud.resolve_sync_root('custom', self.data, custom_path=str(self.root), folder_name=folder)
        with self.assertRaises(ValueError):
            cloud.resolve_sync_root('custom', self.data, custom_path='relative/path')

    def test_refuse_overlapping_data_and_sync_and_known_cloud_data(self):
        for root, data in ((self.root, self.root / 'db'), (self.data / 'cloud', self.data), (self.data, self.data)):
            with self.assertRaises(ValueError):
                cloud.prepare_sync_root(root, data, home=self.home)
        icloud = self.home / 'Library/Mobile Documents/com~apple~CloudDocs'
        icloud.mkdir(parents=True)
        alias = self.base / 'alias'
        alias.symlink_to(icloud, target_is_directory=True)
        for data in (icloud / 'mydb', alias / 'mydb'):
            with self.assertRaises(ValueError):
                cloud.prepare_sync_root(self.root, data, home=self.home)

    def test_refuse_symlink_root_and_subfolders(self):
        alias = self.base / 'alias'
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            cloud.prepare_sync_root(alias, self.data)
        self.paths['summaries'].rmdir()
        self.paths['summaries'].symlink_to(self.base, target_is_directory=True)
        with self.assertRaises(ValueError):
            cloud.prepare_sync_root(self.root, self.data)

    def test_two_scans_then_enqueue_and_delete(self):
        path = self.media()
        first = self.scan()
        self.assertEqual(len(first['pending']), 1)
        self.assertTrue(path.exists())
        self.assertEqual(self.calls, [])
        second = self.scan()
        self.assertEqual(second['imported'], [path.name])
        self.assertEqual(self.calls, [(path.name, None, b'fictional photo')])
        self.assertFalse(path.exists())

    def test_file_size_or_mtime_changes_restart_stability(self):
        path = self.media()
        self.scan()
        path.write_bytes(b'another fictional photo')
        self.scan()
        self.assertEqual(self.calls, [])
        self.scan()
        self.assertEqual(len(self.calls), 1)

    def test_member_assignment_root_unknown_and_nested(self):
        for name in ('妈妈/report.PDF', '爸爸/sub/report.heif', '未知/report.jpg', 'report.webp'):
            self.media(name)
        self.scan()
        self.scan()
        owners = {(name, owner) for name, owner, _ in self.calls}
        self.assertEqual(owners, {('report.PDF', '妈妈'), ('report.heif', '爸爸'),
                                  ('report.jpg', None), ('report.webp', None)})

    def test_ignore_imported_unknown_symlinks_and_hidden_files(self):
        self.media('已导入/done.png')
        self.media('妈妈/已导入/done.png')
        self.media('text.txt')
        self.media('.unrelated.zip.icloud')
        self.media('.hidden.png')
        outside = self.base / 'outside.png'
        outside.write_bytes(b'outside fiction')
        (self.paths['inbox'] / 'link.png').symlink_to(outside)
        (self.paths['inbox'] / 'linked').symlink_to(self.base, target_is_directory=True)
        self.scan()
        self.scan()
        self.assertEqual(self.calls, [])
        self.assertEqual(outside.read_bytes(), b'outside fiction')

    def test_placeholder_requests_download_without_import(self):
        placeholder = self.media('.report.png.icloud', b'')
        with patch.object(cloud, 'request_download') as download:
            self.scan()
            self.scan()
        self.assertEqual(download.call_count, 2)
        self.assertTrue(placeholder.exists())
        self.assertEqual(self.calls, [])
        placeholder.unlink()
        final = self.media('report.png')
        self.scan()
        self.assertEqual(self.calls, [])
        self.scan()
        self.assertFalse(final.exists())

    def test_onedrive_dataless_hydration_requires_two_later_scans(self):
        path = self.media('report.heic')
        real = cloud.is_placeholder
        with patch.object(cloud, 'is_placeholder', return_value=True), patch.object(cloud, 'request_download') as download:
            self.scan()
            download.assert_called_once_with(path)
        self.assertEqual(self.calls, [])
        self.scan()
        self.assertEqual(self.calls, [])
        self.scan()
        self.assertEqual(len(self.calls), 1)
        class Info:
            st_flags = cloud.DATALESS_FLAG
        self.assertTrue(real(path, Info()))

    def test_download_uses_bounded_non_shell_commands(self):
        with patch.object(cloud.subprocess, 'run') as run:
            cloud.request_download(Path('/fictional/.report.png.icloud'))
            self.assertEqual(run.call_args.args[0][:2], ['/usr/bin/brctl', 'download'])
            self.assertEqual(run.call_args.kwargs['timeout'], 10)
            cloud.request_download(Path('/fictional/report.png'))
            self.assertEqual(run.call_args.args[0][:3], ['/usr/bin/head', '-c', '1'])

    def test_enqueue_failure_keeps_source_and_retries(self):
        path = self.media()
        self.scan()
        with patch.object(self, 'enqueue', side_effect=RuntimeError('private exception content')):
            result = self.scan()
        self.assertTrue(path.exists())
        self.assertTrue(result['errors'])
        self.assertNotIn('private', str(result))
        self.scan()
        self.assertFalse(path.exists())

    def test_queue_pending_and_failed_source_retained_until_success(self):
        path = self.media()
        self.scan()
        self.scan(receipt_status=lambda receipt: 'pending')
        self.assertTrue(path.exists())
        self.assertEqual(len(self.calls), 1)
        failed = self.scan(receipt_status=lambda receipt: 'failed')
        self.assertTrue(failed['errors'])
        self.assertTrue(path.exists())
        self.assertEqual(len(self.calls), 1)
        self.scan(receipt_status=lambda receipt: 'pending')
        self.scan(receipt_status=lambda receipt: 'done')
        self.assertFalse(path.exists())
        self.assertEqual(len(self.calls), 1)

    def test_disposal_failure_survives_restart_without_enqueue_again(self):
        path = self.media()
        self.scan()
        with patch.object(cloud, '_dispose', side_effect=OSError('fictional disk failure')):
            result = self.scan()
        self.assertTrue(path.exists())
        self.assertTrue(result['errors'])
        # Each scan reloads the on-disk journal: no process-global memory needed.
        self.scan()
        self.assertFalse(path.exists())
        self.assertEqual(len(self.calls), 1)

    def test_move_instead_of_delete_and_no_overwrite(self):
        path = self.media('妈妈/report.png')
        archived = self.media('已导入/妈妈/report.png', b'older fictional report')
        self.scan(delete_original=False)
        self.scan(delete_original=False)
        self.assertFalse(path.exists())
        self.assertEqual(archived.read_bytes(), b'older fictional report')
        files = list(archived.parent.glob('*.png'))
        self.assertEqual(len(files), 2)
        self.assertIn(b'fictional photo', [p.read_bytes() for p in files])

    def test_changed_during_enqueue_never_deleted(self):
        path = self.media()
        self.scan()
        def enqueue(source, member):
            source.write_bytes(b'updated fictional content')
            return 'saved-old-job'
        result = cloud.scan_inbox(self.data, self.root, [], enqueue)
        self.assertTrue(path.exists())
        self.assertTrue(result['pending'])
        self.assertEqual(path.read_bytes(), b'updated fictional content')

    def test_corrupt_or_symlink_journal_fails_closed(self):
        path = self.media()
        self.scan()
        journal = self.data / 'cloud-sync/inbox.json'
        journal.write_text('not json')
        with self.assertRaises(ValueError):
            self.scan()
        self.assertTrue(path.exists())
        journal.unlink()
        journal.symlink_to(self.base / 'outside')
        with self.assertRaises(ValueError):
            self.scan()

    def test_encrypted_copy_rejects_plaintext_and_cloud_only_has_fhb(self):
        from backup import encrypt_file
        original = self.data / 'fictional.sqlite3'
        original.write_bytes(b'SQLite format 3\x00fictional secret')
        encrypted = self.data / 'family-v1-20261129-120000-fiction.fhb'
        encrypt_file(original, encrypted, b'fictional-recovery-key')
        target = cloud.copy_encrypted_backup(encrypted, self.root, self.data)
        self.assertEqual(target.read_bytes(), encrypted.read_bytes())
        self.assertNotIn(b'SQLite format 3', target.read_bytes())
        self.assertNotIn(b'fictional secret', target.read_bytes())
        self.assertEqual([p.name for p in self.paths['backup'].iterdir()], [encrypted.name])
        plaintext = self.data / 'plaintext.fhb'
        plaintext.write_bytes(original.read_bytes())
        with self.assertRaises(ValueError):
            cloud.copy_encrypted_backup(plaintext, self.root, self.data)

    def test_copy_failure_cleans_staging_and_retention_keeps_seven(self):
        from backup import encrypt_file
        original = self.data / 'fictional.sqlite3'
        original.write_bytes(b'fictional')
        for index in range(9):
            source = self.data / f'family-v1-20261129-12000{index}-fiction.fhb'
            encrypt_file(original, source, b'fictional-key')
            cloud.copy_encrypted_backup(source, self.root, self.data)
        self.assertEqual(len(list(self.paths['backup'].glob('*.fhb'))), 7)
        with patch.object(cloud.shutil, 'copyfileobj', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                cloud.copy_encrypted_backup(source, self.root, self.data)
        self.assertEqual(len(list(self.paths['backup'].iterdir())), 7)


if __name__ == '__main__':
    unittest.main()
