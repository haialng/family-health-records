"""Synthetic source-file import regression tests; no personal data or services."""

import hashlib
from io import BytesIO
from pathlib import Path
import sqlite3
import tempfile
import unittest
from zipfile import ZipFile

import app as records
import maintenance


def office_fixture(name, text):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        archive.writestr(name, text)
    return output.getvalue()


class SourceAttachmentsTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="family-attachment-test-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.app = records.create_app(self.directory, run_background=False)
        self.app.config["TESTING"] = True
        self.db = records.open_db(self.app.config["DB_PATH"])
        self.addCleanup(self.db.close)
        self.originals = [office_fixture("word/document.xml", "<document>合成病历</document>"),
                          office_fixture("xl/workbook.xml", "<workbook>合成检验</workbook>")]
        with self.db:
            self.db.execute("INSERT INTO members(id,name) VALUES(1,'测试家人')")
            self.db.execute("""INSERT INTO accounts(id,member_id,username,password_hash,admin)
                               VALUES(1,1,'fixture','unused',1)""")
            for identity in (1, 2):
                self.db.execute("""INSERT INTO documents(id,member_id,uploader,created_at,updated_at,
                    confirmed_at,kind,title,ocr_text) VALUES(?,1,1,'fixture-v1','fixture-v1','fixture-v1',
                    'checkup','合成资料','仅测试：原始文件内容摘录')""", (identity,))
            for identity, (suffix, original) in enumerate(zip(("docx", "xlsx"), self.originals), 1):
                self.db.execute("""INSERT INTO document_attachments(id,document_id,filename,sha,original)
                    VALUES(?,1,?,?,?)""", (identity, f"合成资料.{suffix}", hashlib.sha256(original).hexdigest(), original))
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session.update(uid=1, version=0, csrf="fixture-csrf")

    def test_download_original_bytes_headers_and_association(self):
        for identity, original in enumerate(self.originals, 1):
            response = self.client.get(f"/document/1/attachment/{identity}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, original)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertIn("attachment;", response.headers["Content-Disposition"])
            self.assertIn("filename*=UTF-8''", response.headers["Content-Disposition"])
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertNotIn("ETag", response.headers)
        self.assertEqual(self.client.get("/document/2/attachment/1").status_code, 404)
        self.assertEqual(self.client.get("/document/1/attachment/999").status_code, 404)
        self.assertEqual(self.client.get("/document/999/attachment/1").status_code, 404)

    def test_authentication_and_remote_device_gate(self):
        response = self.app.test_client().get("/document/1/attachment/1")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/login"))
        remote = records.create_app(self.directory, secure=True, family_remote=True, run_background=False)
        response = remote.test_client().get("/document/1/attachment/1", base_url="https://localhost")
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.location.endswith("/remote-access"))

    def test_download_filename_and_template_escape(self):
        with self.db:
            self.db.execute("UPDATE document_attachments SET filename=? WHERE id=1",
                            ('C:\\untrusted\\<script>合成</script>\r\n.xlsx',))
        response = self.client.get("/document/1/attachment/1")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("\r", response.headers["Content-Disposition"])
        self.assertNotIn("\n", response.headers["Content-Disposition"])
        self.assertNotIn("untrusted", response.headers["Content-Disposition"])
        page = self.client.get("/document/1").get_data(as_text=True)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>合成", page)

    def test_no_photo_detail_and_edit_preserve_sources(self):
        for query in ("", "?edit=1"):
            response = self.client.get("/document/1" + query)
            self.assertEqual(response.status_code, 200)
            page = response.get_data(as_text=True)
            self.assertIn("下载原始文件", page)
            self.assertIn("合成资料.docx", page)
            self.assertIn("合成资料.xlsx", page)
            self.assertIn("仅测试：原始文件内容摘录", page)
            self.assertIn('<details class="original-ocr" open>', page)
            self.assertNotIn('id="photo-dialog"', page)
        response = self.client.post("/document/1", data={
            "csrf": "fixture-csrf", "version": "fixture-v1", "member": "1", "kind": "checkup",
            "doc_date": "2020-01-01", "title": "修改后的合成资料", "hospital": "合成医院",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.db.execute("SELECT title FROM documents WHERE id=1").fetchone()[0], "修改后的合成资料")
        self.assertEqual(self.db.execute("SELECT original FROM document_attachments ORDER BY id").fetchall()[0][0], self.originals[0])

    def test_schema_integrity_uniqueness_and_cascade(self):
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("INSERT INTO document_attachments(document_id,filename,sha,original) VALUES(999,'x','x',X'01')")
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("""INSERT INTO document_attachments(document_id,filename,sha,original)
                SELECT document_id,filename,sha,original FROM document_attachments WHERE id=1""")
        with self.db:
            self.db.execute("""INSERT INTO document_attachments(document_id,filename,sha,original)
                SELECT 2,filename,sha,original FROM document_attachments WHERE id=1""")
        records.initialize(self.directory)
        with self.db:
            self.db.execute("DELETE FROM documents WHERE id=1")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM document_attachments").fetchone()[0], 1)
        self.assertIsNone(self.db.execute("PRAGMA foreign_key_check").fetchone())

    def test_encrypted_backup_contains_attachment_bytes(self):
        result = maintenance.backup_database(self.directory, password=b"synthetic-fixture-only")
        counts = result["counts"]
        self.assertEqual(counts["document_attachments"], 2)
        self.assertEqual(counts["attachment_original_bytes"], sum(map(len, self.originals)))
        restored = maintenance.verify_backup(self.directory / "backups" / result["file"],
                                             password=b"synthetic-fixture-only", data_dir=self.directory)
        self.assertEqual(restored["counts"], counts)
        self.assertFalse(list((self.directory / "remote-maintenance").glob(maintenance.WORKSPACE_PREFIX + "*")))


if __name__ == "__main__":
    unittest.main()
