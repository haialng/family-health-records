"""Exercise the public archive and assessment UI with fictional local records."""

from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
import sys
import unittest

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app


class ArchivePresentationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="family-presentation-test-")
        self.addCleanup(folder.cleanup)
        web = app.create_app(Path(folder.name), run_background=False)
        web.config["TESTING"] = True
        self.db_path = web.config["DB_PATH"]
        with closing(app.open_db(self.db_path)) as db, db:
            db.executemany("INSERT INTO members(id,name) VALUES(?,?)", [(1, "虚构家人甲"), (2, "虚构家人乙")])
            db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES(1,1,'fixture','unused',1)")
            db.execute("INSERT OR REPLACE INTO settings VALUES('setup_step','done')")
        self.client = web.test_client()
        with self.client.session_transaction() as session:
            session.update(uid=1, version=0, csrf="fixture")

    def insert_report(self, doc_id, day, source="", followup=""):
        with closing(app.open_db(self.db_path)) as db, db:
            db.execute('''INSERT INTO documents(id,member_id,uploader,created_at,updated_at,confirmed_at,kind,
                          doc_date,title,ocr_text)
                          VALUES(?,1,1,?,?,?,'checkup',?,'体检报告',?)''',
                       (doc_id, day, day, day, day, source))
            db.execute('''INSERT INTO clinical_details(document_id, measurements, followup_date)
                          VALUES(?,?,?)''',
                       (doc_id, f"空腹血糖 | {doc_id}.1 | mmol/L", followup))

    def test_member_selector_preserves_the_public_section(self):
        cases = [
            ("/member/1/assessment", "assessment", "/member/2/assessment", {}),
            ("/member/1/care-summary", "summary", "/member/2/care-summary", {}),
            ("/expenses?member=1", "cost", "/expenses", {"member": ["2"]}),
            ("/insurance?member=1", "insurance", "/insurance", {"member": ["2"]}),
            ("/archive?member=1", "album", "/archive", {"member": ["2"]}),
            ("/upload?member=1&type=policy", "upload", "/upload", {"member": ["2"], "type": ["policy"]}),
        ]
        for source, section, destination, query in cases:
            with self.subTest(section=section):
                markup = self.client.get(source).get_data(as_text=True)
                self.assertIn('action="/family/switch"', markup)
                self.assertIn(f'name="section" value="{section}"', markup)
                response = self.client.get("/family/switch", query_string={"section": section, "member": 2,
                                                                              "type": "policy"})
                target = urlsplit(response.location)
                self.assertEqual(response.status_code, 303)
                self.assertEqual((target.path, parse_qs(target.query)), (destination, query))
                self.assertEqual(self.client.get(response.location).status_code, 200)
                with self.client.session_transaction() as session:
                    self.assertEqual(session["view_member"], 2)

    def test_assessment_shows_six_recent_checks_and_two_upcoming_reminders(self):
        for i in range(1, 9):
            self.insert_report(i, f"2026-11-{i:02}", followup=f"2099-01-{i:02}" if i <= 3 else "")
        html = self.client.get("/member/1/assessment").get_data(as_text=True)
        recent, history = html.split("<summary>查看更早的 2 个检查日</summary>", 1)
        for i in range(3, 9):
            self.assertIn(f'<time datetime="2026-11-{i:02}">', recent)
        self.assertNotIn('<time datetime="2026-11-01">', recent)
        self.assertIn('<time datetime="2026-11-01">', history)
        self.assertIn("/document/8#original-report", recent)
        recent_reminders, others = html.split("<summary>查看其余 1 条跟进</summary>", 1)
        self.assertIn("<h3>2099-01-01</h3>", recent_reminders)
        self.assertIn("<h3>2099-01-02</h3>", recent_reminders)
        self.assertNotIn("<h3>2099-01-03</h3>", recent_reminders)
        self.assertIn("<h3>2099-01-03</h3>", others)

    def test_screening_institution_matches_filtered_summary_and_workbook(self):
        self.insert_report(1, "2026-11-01", "虚构健康体检 体检报告书\n体检日期：2026-11-01")
        url = "/member/1/care-summary"
        self.assertIn("虚构健康体检", self.client.get(url, query_string={"hospital": "虚构健康体检"}).get_data(as_text=True))
        workbook_response = self.client.get(url, query_string={"hospital": "虚构健康体检", "export": "excel"})
        workbook = load_workbook(BytesIO(workbook_response.data))
        self.assertEqual(workbook.active["B1"].value, "机构／科室")
        self.assertEqual(workbook.active["B2"].value, "虚构健康体检")

    def test_unreadable_split_record_links_to_its_original_pdf_page(self):
        self.insert_report(1, "2026-11-01")
        with closing(app.open_db(self.db_path)) as db, db:
            db.execute("INSERT INTO pdf_sources(digest,filename,original) VALUES(?,?,?)",
                       ("a" * 64, "虚构体检合集.pdf", b"fictional original"))
            db.execute("""INSERT INTO photos(document_id, filename, ext, sha, original, preview, pdf_sha, pdf_page)
                          VALUES(1,'sample.png','png','fixture',?,?,?,8)""",
                       (b"fictional page", b"fictional preview", "a" * 64))
            db.execute("""INSERT INTO archive_ai_checks(run_id,document_id,source_version,was_archived,
                                                       reviewed_at,result_json)
                          VALUES('fixture',1,'2026-11-01',1,'2026-11-02',?)""",
                       (json.dumps({"unreadable": True, "unreadable_pages": [1],
                                    "unresolved_excerpts": ["虚构未识别行 2.1？"]}),))
        markup = self.client.get("/document/1").get_data(as_text=True)
        self.assertIn('href="#original-page-1">原 PDF 第 8 页</a>', markup)
        self.assertIn('id="original-page-1"', markup)
        self.assertIn("虚构未识别行 2.1？", markup)
        original = self.client.get("/document/1/source-pdf/" + "a" * 64)
        self.assertEqual(original.data, b"fictional original")


if __name__ == "__main__":
    unittest.main()
