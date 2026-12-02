"""Offline exports use fictional records in isolated temporary databases."""
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health_app
import assessment
import care_pdf


def text_of(path):
    return "\n".join(page.extract_text() for page in PdfReader(path).pages)


class CarePdfTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="family-care-pdf-test-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def database(self):
        path = self.root / "fictional.sqlite3"
        with sqlite3.connect(path) as db:
            db.executescript(health_app.SCHEMA + assessment.SCHEMA)
            db.execute("INSERT INTO members(id,name) VALUES(1,'虚构妈妈'),(2,'虚构爸爸'),(3,'a/b'),(4,'a\\b')")
            db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES(1,1,'fictional-admin','fictional-hash',1)")
            for identity, date, confirmed, kind in ((1,'2026-11-25','2026-11-26','record'),(2,'2025-01-02','2025-01-03','record'),(3,'2025-01-01',None,'record'),(4,'2025-02-01','2025-02-02','receipt')):
                db.execute("""INSERT INTO documents(id,member_id,uploader,created_at,updated_at,confirmed_at,kind,doc_date,hospital)
                              VALUES(?,1,1,'2026-11-29','2026-11-29',?,?,?,'虚构医院')""", (identity,confirmed,kind,date))
                db.execute("INSERT INTO clinical_details(document_id,department,diagnosis,abnormal_findings,treatment) VALUES(?,'虚构内科',?,'虚构异常指标','虚构处理方案')", (identity,f'虚构诊断{identity}'))
        return path

    def test_every_family_chinese_reviewed_only_and_chronological(self):
        result = care_pdf.export_care_summaries(self.database(), self.root / "cloud" / "复诊汇总")
        self.assertEqual(len(result), 4)
        files = [item["file"] for item in result]
        self.assertEqual(len(set(files)), 4)
        self.assertEqual(files[0], "虚构妈妈-复诊汇总.pdf")
        text = text_of(self.root / "cloud" / "复诊汇总" / files[0])
        for expected in ("虚构妈妈", "机构／科室", "异常检查结果", "处理方案", "虚构诊断1", "虚构诊断2"):
            self.assertIn(expected, text)
        self.assertLess(text.index("2025-01-02"), text.index("2026-11-25"))
        self.assertNotIn("虚构诊断3", text)
        self.assertNotIn("虚构诊断4", text)
        self.assertIn("暂无已核对归档", text_of(self.root / "cloud" / "复诊汇总" / files[1]))
        self.assertEqual(result[0]["records"], 2)
        self.assertTrue(all(path.suffix == ".pdf" for path in (self.root / "cloud" / "复诊汇总").iterdir()))
        font = PdfReader(self.root / "cloud" / "复诊汇总" / files[0]).pages[0]["/Resources"]["/Font"]
        descriptors = [value.get_object().get("/FontDescriptor") for value in font.values()]
        self.assertTrue(any(d and d.get_object().get("/FontFile2") for d in descriptors), "Chinese TrueType font must be embedded")

    def test_screening_issuer_does_not_add_missing_department(self):
        database = self.database()
        with sqlite3.connect(database) as db:
            db.execute("""INSERT INTO documents(id,member_id,uploader,created_at,updated_at,confirmed_at,kind,doc_date,title,ocr_text)
                VALUES(5,1,1,'2026-11-22','2026-11-22','2026-11-22','checkup','2026-11-22','体检报告','虚构健康体检 体检报告书')""")
        output = self.root / "screening"
        exported = care_pdf.export_care_summaries(database, output)
        contents = text_of(output / exported[0]["file"])
        self.assertIn("虚构健康体检", contents)
        self.assertNotIn("科室待补充", contents)

    def test_maximum_fields_chinese_and_continuous_ascii_paginate_without_loss(self):
        target = self.root / "long.pdf"
        diagnosis = "虚构诊断有待复查。" * 166 + "诊断末尾"
        findings = "虚构异常结果需核对。" * 149 + "结果末尾"
        treatment = "ABCDEFGHIJKLMNOPQRSTUVWXYZ" * 57 + "TREATMENTEND"
        care_pdf.generate_pdf("虚构家人", [{"id": 7,"doc_date":"2026-01-01","hospital":"虚构医院","department":"虚构科室","diagnosis":diagnosis,"abnormal_findings":findings,"treatment":treatment}], target)
        reader = PdfReader(target)
        self.assertGreater(len(reader.pages), 1)
        columns = [[], [], []]
        for page in reader.pages:
            def collect(text, _cm, tm, _font, size):
                if abs(size - 9.5) < 0.01:
                    for index, x in enumerate((263, 410, 614)):
                        if abs(tm[4] - x) < 0.1:
                            columns[index].append(text)
            page.extract_text(visitor_text=collect)
        for value, extracted in zip((diagnosis, findings, treatment), columns):
            self.assertEqual(value, "".join("".join(extracted).split()))
        for page in reader.pages:
            self.assertIn("日期", page.extract_text())
            self.assertIn("处理方案", page.extract_text())
        self.assertTrue(target.read_bytes().startswith(b"%PDF-"))

    def test_export_never_starts_network_or_external_process(self):
        with patch.object(socket,"create_connection",side_effect=AssertionError("network forbidden")), patch("subprocess.run",side_effect=AssertionError("external processes forbidden")):
            result = care_pdf.export_care_summaries(self.database(), self.root / "offline")
        self.assertEqual(len(result), 4)

    def test_failed_atomic_publish_preserves_previous_pdf_and_cleans_temporary(self):
        target = care_pdf.generate_pdf("虚构家人", [], self.root / "summary.pdf")
        previous = target.read_bytes()
        with patch.object(care_pdf.os,"replace",side_effect=OSError("fictional disk failure")):
            with self.assertRaises(OSError):
                care_pdf.generate_pdf("虚构新姓名", [], target)
        self.assertEqual(target.read_bytes(), previous)
        self.assertEqual(list(self.root.glob(".family-care-*")), [])

    def test_symlink_and_non_pdf_refused_filename_stays_local(self):
        target = self.root / "link.pdf"
        target.symlink_to(self.root / "outside.pdf")
        with self.assertRaises(ValueError): care_pdf.generate_pdf("虚构家人", [], target)
        with self.assertRaises(ValueError): care_pdf.generate_pdf("虚构家人", [], self.root / "db.sqlite3")
        for name in ("../..", "a/b", "\\report", "..", "a\x00b"):
            filename = care_pdf.summary_filename(name)
            self.assertEqual(Path(filename).name, filename)
            self.assertTrue(filename.endswith("-复诊汇总.pdf"))


if __name__ == "__main__":
    unittest.main()
