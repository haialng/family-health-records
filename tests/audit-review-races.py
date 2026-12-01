"""Regressions independently reproduced during the final queue review."""
from pathlib import Path
import hashlib
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import background_jobs as jobs
from werkzeug.security import generate_password_hash


class DurableUploadReview(unittest.TestCase):
    def test_existing_photo_deleted_during_mixed_upload_is_restored_from_retained_input(self):
        with tempfile.TemporaryDirectory() as folder:
            application = app.create_app(folder, run_background=False)
            path = application.config['DB_PATH']
            stamp = app.now().isoformat()
            original_a, original_b = b'existing-photo-original', b'new-photo-original'
            with app.open_db(path) as db:
                db.execute("INSERT INTO members(id,name) VALUES(1,'示例家人')")
                db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES(1,1,'example',?,1)",
                           (generate_password_hash('test-only-passphrase'),))
                db.execute("INSERT INTO documents(id,member_id,uploader,created_at,updated_at,kind) VALUES(1,1,1,?,?,'record')",
                           (stamp, stamp))
                db.execute("INSERT INTO photos(document_id,filename,ext,sha,original,preview) VALUES(1,'prior.jpg','jpg',?,?,?)",
                           (hashlib.sha256(original_a).hexdigest(), original_a, b'preview'))
                job_id, _ = jobs.enqueue(db, 'upload', 'upload:review-mixed',
                                         {'member_id': 1, 'uploader': 1, 'use_ai': False})
                for position, original in enumerate([original_a, original_b]):
                    db.execute("INSERT INTO upload_items(job_id,position,filename,original) VALUES(?,?,?,?)",
                               (job_id, position, str(position) + '.jpg', original))
                db.execute("UPDATE background_jobs SET state='running',owner='review-owner',lease_until=9999999999 WHERE id=?",
                           (job_id,))
                job = dict(db.execute('SELECT * FROM background_jobs WHERE id=?', (job_id,)).fetchone())

            def process(original, filename, corners=None):
                if original == original_b:
                    with app.open_db(path) as db:
                        db.execute('DELETE FROM documents WHERE id=1')
                return {
                    'original': original, 'filename': filename, 'ext': 'jpg',
                    'sha': hashlib.sha256(original).hexdigest(), 'preview': b'preview',
                    'text': '示例医院\n门诊病历\n主诉：复查',
                }

            with patch('app.process_photo', side_effect=process):
                app.process_upload_job(path, job)
            with app.open_db(path) as db:
                self.assertEqual({row['original'] for row in db.execute('SELECT original FROM photos')},
                                 {original_a, original_b})
                self.assertEqual(db.execute('SELECT COUNT(*) FROM upload_items').fetchone()[0], 0)
                task = db.execute('SELECT state,result FROM background_jobs WHERE id=?', (job_id,)).fetchone()
                self.assertEqual(task['state'], 'done')
                self.assertEqual(json.loads(task['result'])['skipped'], 0)

    def test_failed_upload_is_not_expired_with_its_only_photo_on_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            application = app.create_app(folder, run_background=False)
            path = application.config['DB_PATH']
            with app.open_db(path) as db:
                job_id, _ = jobs.enqueue(db, 'upload', 'upload:review-old',
                                         {'member_id': 1, 'uploader': 1, 'use_ai': False})
                db.execute("INSERT INTO upload_items(job_id,position,filename,original) VALUES(?,0,'original.jpg',?)",
                           (job_id, b'only-copy-of-upload'))
                db.execute("UPDATE background_jobs SET state='failed',created_at='2026-01-01T00:00:00+00:00' WHERE id=?",
                           (job_id,))
            app.create_app(folder, run_background=False)
            with app.open_db(path) as db:
                task = db.execute('SELECT state FROM background_jobs WHERE id=?', (job_id,)).fetchone()
                self.assertIsNotNone(task)
                self.assertEqual(task['state'], 'failed')
                self.assertEqual(db.execute('SELECT original FROM upload_items WHERE job_id=?', (job_id,)).fetchone()[0],
                                 b'only-copy-of-upload')


if __name__ == '__main__':
    unittest.main()
