"""Real encryption and SQLite restore tests, exclusively using fictitious data."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import app
import backup


KEY = b"fictional-recovery-key-12345678901234567890"


def seed(directory, name="虚构家人甲", photo=b"fictional-original-photo"):
    path = app.initialize(directory)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO members(id,name) VALUES(1,?)", (name,))
        db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES(1,1,'fictional','fixture-hash',1)")
        db.execute("""INSERT INTO documents(id,member_id,uploader,created_at,updated_at,kind,title,confirmed_at)
                      VALUES(1,1,1,'2026-11-29','2026-11-29','report','虚构报告','2026-11-29')""")
        db.execute("""INSERT INTO photos(document_id,filename,ext,sha,original,preview)
                      VALUES(1,'fictional.png','png','fictional-sha',?,?)""", (photo, photo))
    return path


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="family-backup-test-")
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        seed(self.source)

    def tearDown(self):
        self.temporary.cleanup()

    def create(self):
        result = backup.backup_database(self.source, password=KEY)
        return self.source / "backups" / result["file"], result

    def test_real_encrypt_verify_and_plaintext_cleanup(self):
        path, result = self.create()
        data = path.read_bytes()
        self.assertTrue(data.startswith(backup.MAGIC))
        self.assertNotIn(b"SQLite format 3", data)
        self.assertNotIn(b"fictional-original-photo", data)
        verified = backup.verify_backup(path, KEY, self.source)
        self.assertEqual(result["counts"], verified["counts"])
        self.assertEqual(verified["counts"]["photo_original_bytes"], 24)
        self.assertFalse(list((self.source / "backup-runtime").glob(backup.WORKSPACE_PREFIX + "*")))
        self.assertFalse(list((self.source / "backups").glob("*.tmp")))

    def test_wrong_key_rejected_without_touching_current_database(self):
        path, _ = self.create()
        target = self.root / "target"
        seed(target, "虚构家人乙")
        before = (target / "family.sqlite3").read_bytes()
        with self.assertRaisesRegex(ValueError, "认证失败"):
            backup.restore_backup(path, b"wrong-fictional-key-123456", target, current_password=KEY)
        self.assertEqual(before, (target / "family.sqlite3").read_bytes())
        self.assertFalse(list((target / "backups").glob("*.fhb")))

    def test_tampered_ciphertext_is_rejected(self):
        path, _ = self.create()
        data = bytearray(path.read_bytes())
        data[backup.HEADER.size + 10] ^= 1
        path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "认证失败"):
            backup.verify_backup(path, KEY, self.source)

    def test_restore_keeps_live_file_and_creates_verified_safety_backup(self):
        path, _ = self.create()
        target = self.root / "target"
        current = seed(target, "虚构家人乙", b"previous-original")
        inode = current.stat().st_ino
        result = backup.restore_backup(path, KEY, target, current_password=KEY)
        self.assertEqual(inode, current.stat().st_ino)
        self.assertTrue(result["pre_restore_backup"])
        safety = target / "backups" / result["pre_restore_backup"]
        self.assertTrue(backup.verify_backup(safety, KEY, target)["verified"])
        with closing(sqlite3.connect(current)) as db:
            self.assertEqual(db.execute("SELECT name FROM members").fetchone()[0], "虚构家人甲")
            self.assertEqual(db.execute("SELECT original FROM photos").fetchone()[0], b"fictional-original-photo")
        # Restore the safety backup elsewhere, proving it contains the previous originals.
        other = self.root / "old-contents"
        backup.restore_backup(safety, KEY, other)
        with closing(sqlite3.connect(other / "family.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT original FROM photos").fetchone()[0], b"previous-original")

    def test_restore_disables_integrations_and_revokes_old_sessions(self):
        with closing(sqlite3.connect(self.source / "family.sqlite3")) as db, db:
            for key in ("ai_config", "remote_config", "cloud_config", "backup_config"):
                db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, '{"enabled":true,"provider":"codex"}'))
            db.execute("INSERT INTO remote_devices(label,device_hash,expires_at) VALUES('虚构设备','fixture',9999999999)")
            old_secret = db.execute("SELECT value FROM settings WHERE key='session_secret'").fetchone()[0]
        path, _ = self.create()
        target = self.root / "target"
        backup.restore_backup(path, KEY, target)
        with closing(sqlite3.connect(target / "family.sqlite3")) as db:
            settings = dict(db.execute("SELECT key,value FROM settings"))
            self.assertEqual(json.loads(settings["ai_config"])["provider"], "off")
            self.assertEqual(json.loads(settings["cloud_config"])["provider"], "off")
            self.assertFalse(json.loads(settings["remote_config"])["enabled"])
            self.assertFalse(json.loads(settings["backup_config"])["enabled"])
            self.assertNotEqual(old_secret, settings["session_secret"])
            self.assertEqual(settings["setup_step"], "done")
            self.assertEqual(db.execute("SELECT auth_version FROM accounts").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM remote_devices").fetchone()[0], 0)

    def test_unexpected_schema_trigger_is_rejected_before_safety_backup(self):
        with closing(sqlite3.connect(self.source / "family.sqlite3")) as db, db:
            db.execute("CREATE TRIGGER malicious AFTER INSERT ON members BEGIN DELETE FROM photos; END")
        path, _ = self.create()
        target = self.root / "target"
        seed(target, "虚构家人乙")
        with self.assertRaisesRegex(ValueError, "触发器"):
            backup.restore_backup(path, KEY, target, current_password=KEY)
        self.assertFalse(list((target / "backups").glob("*.fhb")))

    def test_retention_keeps_seven_copies_even_on_same_day(self):
        files = []
        for _ in range(9):
            path, _ = self.create()
            files.append(path)
        kept = list((self.source / "backups").glob("*.fhb"))
        self.assertEqual(len(kept), 7)
        self.assertFalse(files[0].exists())
        self.assertTrue(files[-1].exists())

    def test_restore_drains_cooperating_workers(self):
        path, _ = self.create()
        target = self.root / "target"
        seed(target, "虚构家人乙")
        entered = threading.Event()
        finished = threading.Event()
        failures = []
        def restore():
            entered.set()
            try:
                backup.restore_backup(path, KEY, target, current_password=KEY)
            except Exception as error:
                failures.append(error)
            finally:
                finished.set()
        with backup.data_access(target):
            worker = threading.Thread(target=restore)
            worker.start()
            self.assertTrue(entered.wait(2))
            self.assertFalse(finished.wait(.15))
        self.assertTrue(finished.wait(10))
        worker.join()
        self.assertEqual(failures, [])

    def test_safety_backup_failure_aborts_restore_without_overwriting(self):
        path, _ = self.create()
        target = self.root / "target"
        current = seed(target, "虚构家人乙", b"previous-original")
        before = current.read_bytes()
        with patch("backup.backup_database", side_effect=RuntimeError("虚构磁盘写入失败")):
            with self.assertRaisesRegex(RuntimeError, "写入失败"):
                backup.restore_backup(path, KEY, target, current_password=KEY)
        self.assertEqual(before, current.read_bytes())
        self.assertFalse(list((target / "backup-runtime").glob(backup.WORKSPACE_PREFIX + "*")))

    def test_restore_does_not_replay_saved_jobs_and_preserves_queued_originals(self):
        import background_jobs as jobs
        with closing(app.open_db(self.source / "family.sqlite3")) as db, db:
            identifier, _ = jobs.enqueue(db, "upload", "fictional-job", {"member_id": 1, "uploader": 1})
            db.execute("INSERT INTO upload_items(job_id,position,filename,original) VALUES(?,0,'fictional.png',?)",
                       (identifier, b"queued-fictional-original"))
        path, _ = self.create()
        target = self.root / "target"
        backup.restore_backup(path, KEY, target)
        with closing(sqlite3.connect(target / "family.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT state FROM background_jobs WHERE id=?", (identifier,)).fetchone()[0], "failed")
            self.assertEqual(db.execute("SELECT original FROM upload_items WHERE job_id=?", (identifier,)).fetchone()[0],
                             b"queued-fictional-original")

    def test_keychain_scoped_accounts_and_secret_never_in_argv(self):
        self.assertNotEqual(backup.keychain_account(self.source), backup.keychain_account(self.root / "other"))
        calls = []
        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if len(calls) == 1:
                return subprocess.CompletedProcess(argv, 44, stdout=b"")
            return subprocess.CompletedProcess(argv, 0, stdout=KEY + b"\n")
        with patch("backup.subprocess.run", side_effect=run):
            backup.save_recovery_key(self.source, KEY)
        self.assertEqual(calls[1][0], ["/usr/bin/security", "-i"])
        self.assertIn(KEY, calls[1][1]["input"])
        self.assertNotIn(b" -U ", calls[1][1]["input"])
        self.assertNotIn(KEY.decode(), " ".join(str(call[0]) for call in calls))
        self.assertIn(backup.keychain_account(self.source), calls[0][0])

    def test_keychain_refuses_to_overwrite_a_different_existing_key(self):
        with patch("backup.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=KEY + b"\n")) as run:
            with self.assertRaisesRegex(ValueError, "已有另一份"):
                backup.save_recovery_key(self.source, "different-fictional-recovery-key-123456789")
            self.assertEqual(run.call_count, 1)
        with patch("backup.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=KEY + b"\n")) as run:
            backup.save_recovery_key(self.source, KEY)
            self.assertEqual(run.call_count, 1)

    def test_phase_one_restore_migrates_inbox_assignment_column(self):
        # SQLite DROP COLUMN faithfully recreates an actual phase-one archive.
        with closing(sqlite3.connect(self.source / "family.sqlite3")) as db, db:
            db.execute("ALTER TABLE documents DROP COLUMN assignment_pending")
        path, _ = self.create()
        target = self.root / "phase-one-restored"
        backup.restore_backup(path, KEY, target)
        with closing(sqlite3.connect(target / "family.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT assignment_pending FROM documents").fetchone()[0], 0)

    def test_restore_older_archive_initializes_review_schema_for_running_app(self):
        with closing(sqlite3.connect(self.source / "family.sqlite3")) as db, db:
            db.execute("DROP TABLE archive_ai_checks")
        path, _ = self.create()
        self.assertTrue(backup.verify_backup(path, KEY, self.source, validate_schema=True)["verified"])
        target = self.root / "older-restored"
        web = app.create_app(target, run_background=False)
        backup.restore_backup(path, KEY, target, current_password=KEY)
        with closing(app.open_db(web.config["DB_PATH"])) as db:
            version = db.execute("SELECT auth_version FROM accounts WHERE id=1").fetchone()[0]
            self.assertEqual(db.execute("SELECT COUNT(*) FROM archive_ai_checks").fetchone()[0], 0)
        client = web.test_client()
        with client.session_transaction() as session:
            session.update(uid=1, version=version, csrf="fixture")
        self.assertEqual(client.get("/archive").status_code, 200)

    def test_restore_resets_previous_database_sync_state(self):
        path, _ = self.create()
        target = self.root / "target"
        seed(target, "虚构家人乙")
        backup.write_json(target / "sync-state.json", {"backup_day": "2026-11-29", "pdf_fingerprint": "old"})
        backup.write_json(target / "cloud-sync" / "inbox.json", {"files": {"old": {"receipt": "unrelated-job"}}})
        backup.restore_backup(path, KEY, target, current_password=KEY)
        self.assertEqual(backup.read_state(target / "sync-state.json"), {})
        self.assertEqual(backup.read_state(target / "cloud-sync" / "inbox.json"), {"files": {}})

    def test_strict_verification_rejects_non_app_schema(self):
        with closing(sqlite3.connect(self.source / "family.sqlite3")) as db, db:
            db.execute("CREATE VIEW unsupported AS SELECT name FROM members")
        path, _ = self.create()
        self.assertTrue(backup.verify_backup(path, KEY, self.source)["verified"])
        with self.assertRaisesRegex(ValueError, "视图"):
            backup.verify_backup(path, KEY, self.source, validate_schema=True)

    def test_restore_auth_versions_exceed_both_database_generations(self):
        path, _ = self.create()
        target = self.root / "target"
        seed(target, "虚构家人乙")
        with closing(sqlite3.connect(target / "family.sqlite3")) as db, db:
            db.execute("UPDATE accounts SET auth_version=7")
        backup.restore_backup(path, KEY, target, current_password=KEY)
        with closing(sqlite3.connect(target / "family.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT auth_version FROM accounts").fetchone()[0], 8)

    def test_standalone_backup_entry_points_reject_known_cloud_data_paths(self):
        # A fictitious home makes this a pure path test; no real cloud locations
        # are read, written or downloaded. FileProvider names are arbitrary.
        home = self.root / "fictional-home"
        forbidden = [home / "Library/Mobile Documents/com~apple~CloudDocs/archive",
                     home / "Library/CloudStorage/OneDrive-Fictional/archive",
                     home / "Library/CloudStorage/OtherProvider-Fictional/archive"]
        with patch("pathlib.Path.home", return_value=home), patch("backup.subprocess.run") as keychain:
            for data_dir in forbidden:
                with self.subTest(data_dir=str(data_dir)):
                    with self.assertRaisesRegex(ValueError, "非云盘目录"):
                        backup.backup_database(data_dir, password=KEY)
                    with self.assertRaisesRegex(ValueError, "非云盘目录"):
                        backup.restore_backup(self.root / "unused.fhb", KEY, data_dir)
                    with self.assertRaisesRegex(ValueError, "非云盘目录"):
                        backup.verify_backup(self.root / "unused.fhb", data_dir=data_dir)
                    with self.assertRaisesRegex(ValueError, "非云盘目录"):
                        with backup.private_workspace(data_dir):
                            self.fail("cloud plaintext workspace must never open")
                    with self.assertRaisesRegex(ValueError, "非云盘目录"):
                        with backup.data_access(data_dir):
                            self.fail("cloud runtime directory must never open")
                    self.assertFalse(data_dir.exists())
            keychain.assert_not_called()
        self.assertFalse(home.exists())

    def test_keychain_missing_does_not_silently_generate_a_key(self):
        with patch("backup.subprocess.run", return_value=subprocess.CompletedProcess([], 44, stdout=b"")) as run:
            with self.assertRaisesRegex(ValueError, "尚未启用"):
                backup.load_recovery_key(self.source)
            self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
