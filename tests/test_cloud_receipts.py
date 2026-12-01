"""Regression checks for durable originals behind cloud import receipts.

Only OCR is replaced: the real upload queue, transactions, document/photo storage,
scanner journal and encrypted backup/copy logic run against temporary directories.
"""
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health
import backup
import background_jobs as jobs
import cloud_sync
import sync_runtime


class CloudReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='cloud-receipt-regression-')
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.data = self.base / 'local'
        self.path = health.initialize(self.data)
        self.root = self.base / 'fictional-cloud'
        self.directories = cloud_sync.prepare_sync_root(self.root, self.data)
        self.raw = b'fictional-inbox-photo-for-durable-receipt-tests'
        with closing(health.open_db(self.path)) as db, db:
            db.executemany('INSERT INTO members(id,name) VALUES (?,?)', [(1, '虚构管理员'), (2, '妈妈'), (3, '爸爸')])
            db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES (1,1,'fictional-admin','unused-test-hash',1)")
            db.execute("INSERT OR REPLACE INTO settings VALUES ('ai_config',?)", (json.dumps({'provider':'off'}),))

    def db_rows(self, sql, args=()):
        with closing(health.open_db(self.path)) as db:
            return db.execute(sql, args).fetchall()

    def execute(self, sql, args=()):
        with closing(health.open_db(self.path)) as db, db:
            db.execute(sql, args)

    def drop(self, owner):
        directory = self.directories['inbox'] / owner if owner else self.directories['inbox']
        directory.mkdir(exist_ok=True)
        source = directory / 'fictional.png'
        source.write_bytes(self.raw)
        return source

    def scan(self):
        return cloud_sync.scan_inbox(self.data, self.root, ['虚构管理员','妈妈','爸爸'],
            lambda source, owner: sync_runtime.queue_inbox(self.path, source, owner),
            receipt_status=lambda receipt: sync_runtime.receipt_status(self.path, receipt))

    def process(self):
        def fictional_ocr(raw, filename, corners=None):
            return {'original':raw, 'filename':filename, 'ext':'png', 'sha':hashlib.sha256(raw).hexdigest(),
                    'preview':b'fictional-preview', 'thumbnail':None, 'text':'虚构医院\n检查报告\n2026-11-01'}
        with patch.object(health, 'process_photo', side_effect=fictional_ocr):
            self.assertTrue(jobs.run_once(self.path, lambda job:health.process_upload_job(self.path, job)))
        self.assertFalse(self.db_rows("SELECT id FROM background_jobs WHERE kind='upload' AND state='failed'"))

    def latest_job(self):
        return self.db_rows("SELECT * FROM background_jobs WHERE kind='upload' ORDER BY created_at DESC,id DESC LIMIT 1")[0]

    def initial_import(self, owner):
        source = self.drop(owner)
        self.scan(); self.scan()
        identifier = self.latest_job()['id']
        self.process()
        doc_id = json.loads(self.db_rows('SELECT result FROM background_jobs WHERE id=?',(identifier,))[0][0])['doc_id']
        return source, identifier, doc_id

    def assert_original_present(self, expected_documents):
        self.assertEqual(self.db_rows('SELECT COUNT(*) FROM documents')[0][0], expected_documents)
        originals = self.db_rows('SELECT original FROM photos')
        self.assertTrue(originals)
        self.assertTrue(all(row[0] == self.raw for row in originals))

    def test_deleted_archive_can_be_reimported_without_losing_source(self):
        source, old_job, document = self.initial_import('妈妈')
        self.scan()
        self.assertFalse(source.exists())
        self.execute('DELETE FROM documents WHERE id=?', (document,))
        source = self.drop('妈妈')
        self.scan(); self.scan()
        self.assertTrue(source.exists(), 'A stale done job must not delete the only original.')
        self.assertNotEqual(self.latest_job()['id'], old_job)
        self.assertEqual(self.latest_job()['state'], 'queued')
        self.process(); self.scan()
        self.assertFalse(source.exists())
        self.assert_original_present(1)

    def test_changed_archive_owner_does_not_reuse_old_done_job_on_redrop(self):
        source, old_job, document = self.initial_import('妈妈')
        self.scan()
        self.execute('UPDATE documents SET member_id=3 WHERE id=?', (document,))
        source = self.drop('妈妈')
        self.scan(); self.scan()
        self.assertTrue(source.exists())
        self.assertNotEqual(self.latest_job()['id'], old_job)
        self.process(); self.scan()
        self.assertEqual(sorted(row[0] for row in self.db_rows('SELECT member_id FROM documents')), [2,3])
        self.assert_original_present(2)

    def test_root_redrop_after_assignment_creates_a_new_pending_document(self):
        source, old_job, document = self.initial_import(None)
        self.scan()
        self.execute('UPDATE documents SET member_id=2,assignment_pending=0 WHERE id=?',(document,))
        source = self.drop(None)
        self.scan(); self.scan()
        self.assertTrue(source.exists())
        self.assertNotEqual(self.latest_job()['id'], old_job)
        self.process(); self.scan()
        self.assertEqual(self.db_rows('SELECT COUNT(*) FROM documents WHERE assignment_pending=1')[0][0], 1)
        self.assert_original_present(2)

    def test_still_existing_same_owner_original_reuses_done_receipt(self):
        source, old_job, document = self.initial_import('妈妈')
        self.scan()
        source = self.drop('妈妈')
        self.scan(); self.scan()
        self.assertFalse(source.exists())
        self.assertEqual(self.latest_job()['id'], old_job)
        self.assertEqual(self.db_rows("SELECT COUNT(*) FROM background_jobs WHERE kind='upload'")[0][0],1)
        self.assert_original_present(1)

    def test_document_deleted_after_receipt_before_cleanup_resets_and_requeues(self):
        source, old_job, document = self.initial_import('妈妈')
        self.assertTrue(source.exists())
        self.execute('DELETE FROM documents WHERE id=?', (document,))
        self.assertEqual(sync_runtime.receipt_status(self.path, old_job), 'missing')
        result = self.scan()
        self.assertTrue(source.exists())
        self.assertTrue(result['pending'])
        for _ in range(3):
            self.scan()
            if self.latest_job()['id'] != old_job:
                break
        self.assertNotEqual(self.latest_job()['id'], old_job)
        self.assertTrue(source.exists())
        self.process(); self.scan()
        self.assertFalse(source.exists())
        self.assert_original_present(1)

    def test_assignment_before_cleanup_does_not_reimport_the_same_source(self):
        source, old_job, document = self.initial_import(None)
        self.execute('UPDATE documents SET member_id=2,assignment_pending=0 WHERE id=?',(document,))
        self.assertEqual(sync_runtime.receipt_status(self.path, old_job), 'done')
        result = self.scan()
        self.assertTrue(result['imported'])
        self.assertFalse(source.exists())
        self.assertEqual(self.db_rows("SELECT COUNT(*) FROM background_jobs WHERE kind='upload'")[0][0], 1)
        self.assert_original_present(1)

    def test_corrupt_existing_cloud_backup_is_recopied_and_checked(self):
        local = backup.backup_database(self.data, password=b'fictional-recovery-test-key')
        source = self.data / 'backups' / local['file']
        target = self.directories['backup'] / local['file']
        target.write_bytes(b'fictional truncated cloud file')
        self.execute("INSERT OR REPLACE INTO settings VALUES ('backup_config',?)", (json.dumps({'enabled':True}),))
        self.execute("INSERT OR REPLACE INTO settings VALUES ('cloud_config',?)", (json.dumps({'provider':'custom','root':str(self.root),'sync_pdf':False}),))
        backup.write_json(self.data / 'sync-state.json', {'backup':local,
            'backup_day':datetime.now().astimezone().date().isoformat()})
        # Today's already verified local backup is reused; no Keychain access.
        result = sync_runtime.tick(self.data)
        self.assertEqual(result['errors'], [])
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertTrue(backup.verify_backup(target, b'fictional-recovery-test-key', self.data)['verified'])
        self.assertEqual([p.name for p in target.parent.iterdir()], [target.name])


if __name__ == '__main__':
    unittest.main()
