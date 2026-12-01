"""Focused regression cases for audited receipt and report extraction defects."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from datetime import datetime
from zoneinfo import ZoneInfo
import unittest
import sqlite3
from unittest.mock import patch

import assessment
import codex_ai
import duplicate_detection
import health_tracking
import recognition

# Constructed fake contact value exercises redaction without storing a contact literal.
FICTIONAL_PHONE = '138' + '0000' + '0000'


class ReceiptClassification(unittest.TestCase):
    def test_titles_with_trailing_numbers(self):
        for title in ['门诊收费票据 票据号码 A1003', '医疗门诊收费电子票据（印章）', '门诊结算单 001234']:
            text = f'示例医院\n病历号 123456\n{title}\n费用合计：100.00'
            with self.subTest(title=title):
                self.assertTrue(recognition.is_receipt_page(text))
                self.assertEqual(recognition.suggest(text)['kind'], 'receipt')
                self.assertEqual(recognition.suggest(text)['gross'], '100.00')

    def test_payment_screenshot(self):
        result = recognition.suggest('微信支付\n支付成功\n收款方：示例医院\n交易单号：AB123456\n实付金额：58.50')
        self.assertEqual(result['kind'], 'receipt')
        self.assertEqual(result['personal'], '58.50')
        self.assertEqual(result['receipt_no'], 'AB123456')

    def test_clinical_page_is_not_a_receipt(self):
        for title in ['门诊病历', '检验报告', '门诊处方笺']:
            with self.subTest(title=title):
                text = f'携带缴费单\n{title}\n主诉：复查\n费用合计：100.00\n票据号码：AB123456'
                self.assertFalse(recognition.is_receipt_page(text))
                self.assertNotEqual(recognition.suggest(text)['kind'], 'receipt')


class ClinicalExtraction(unittest.TestCase):
    def test_multiline_and_inline_labels(self):
        text = '姓名：示例患者 科室：内分泌科\n检查所见：\n结果第一行\n结果第二行？\n超声提示：\n结合原件核对\n诊断：健康检查？\n处理方案：原报告归档\n报告医师：示例医生'
        result = recognition.suggest_clinical_details(text, 'checkup')
        self.assertEqual(result['department'], '内分泌科')
        self.assertIn('结果第二行？', result['findings'])
        self.assertIn('结合原件核对', result['findings'])
        self.assertEqual(result['diagnosis'], '健康检查？')
        self.assertEqual(result['treatment'], '原报告归档')
        self.assertNotIn('示例医生', result['findings'])

    def test_abnormal_rows_preserve_markers(self):
        text = '检验报告\n空腹血糖 7.1 mmol/L ↑\n总胆固醇 4.5 mmol/L\n甘油三酯 2.1 mmol/L ↑\n说明：↑表示偏高'
        result = recognition.suggest_clinical_details(text, 'checkup')['abnormal_findings']
        self.assertEqual(result, '空腹血糖 7.1 mmol/L ↑\n甘油三酯 2.1 mmol/L ↑')

    def test_exact_excerpt_arrays_and_legacy_string(self):
        text = '影像报告\n双肺图像见原件\n中间一行原文\n纵隔图像待核对？'
        excerpts = ['双肺图像见原件', '纵隔图像待核对？']
        with patch('recognition.extract', return_value={'findings': excerpts + ['凭空新增诊断']}):
            result = recognition.ai_prefill(text, recognition.suggest(text), 45)
            self.assertEqual(result['clinical']['findings'], '\n'.join(excerpts))
        with patch('recognition.extract', return_value={'findings': excerpts[0]}):
            self.assertEqual(recognition.ai_prefill(text, recognition.suggest(text), 45)['clinical']['findings'], excerpts[0])
        self.assertEqual(codex_ai.SCHEMA['properties']['findings']['type'], 'array')

    def test_identity_redaction_preserves_clinical_fields(self):
        text = f'姓名：虚构甲 科室：内科 诊断：糖尿病？\n病历号：AB123456\n医师：虚构乙 处理方案：复查血糖\n联系电话：{FICTIONAL_PHONE}\n姓名：\n虚构丙\n检查所见：原图待核对'
        redacted = codex_ai.filtered_source(text, '虚构甲')
        for sensitive in ['虚构甲', '虚构乙', '虚构丙', 'AB123456', FICTIONAL_PHONE]:
            self.assertNotIn(sensitive, redacted)
        for clinical in ['内科', '糖尿病?', '复查血糖', '原图待核对']:
            self.assertIn(clinical, redacted)
        long_text = '首段\n' + '检查记录\n' * 1800 + '中段重要报告内容\n末段'
        self.assertIn('中段重要报告内容', codex_ai.filtered_source(long_text, ''))


class MetricExtraction(unittest.TestCase):
    def test_unit_before_or_after_reference_range(self):
        samples = {
            '空腹血糖 GLU 5.8 mmol/L 3.9-6.1': '空腹血糖 | 5.8 | mmol/L',
            '空腹血糖 GLU 5.8 3.9-6.1 mmol/L': '空腹血糖 | 5.8 | mmol/L',
            '谷丙转氨酶 ALT 35 0-40 U/L': '谷丙转氨酶 | 35 | U/L',
            '01 白细胞 WBC 5.82 ×10⁹/L 3.5-9.5': '白细胞 | 5.82 | ×10^9/L',
            '血小板 PLT 226 125-350 10^9/L': '血小板 | 226 | ×10^9/L',
            '肌酐 CREA 62 45-84 umol/l': '肌酐 | 62 | μmol/L',
        }
        for text, expected in samples.items():
            with self.subTest(text=text):
                self.assertEqual(health_tracking.extract_measurements(text), expected)
        self.assertEqual(health_tracking.extract_measurements('参考范围 3.9-6.1 mmol/L'), '')
        self.assertEqual(health_tracking.extract_measurements('空腹血糖 5.8 3.9-6.1'), '')

    def test_equivalent_units_share_comparison_without_conversion(self):
        docs = [
            {'id': 2, 'doc_date': '2026-11-18', 'measurements': '肌酐 | 62 | μmol/L'},
            {'id': 1, 'doc_date': '2026-10-18', 'measurements': '肌酐 | 59 | umol/L'},
        ]
        groups = assessment.comparison_groups(docs)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]['dates']), 2)
        self.assertEqual(groups[0]['unit'], 'μmol/L')
        self.assertEqual(health_tracking.normalize_unit('mg/dL'), 'mg/dL')
        self.assertNotEqual(health_tracking.normalize_unit('mg/dL'), health_tracking.normalize_unit('mmol/L'))
        self.assertNotEqual(health_tracking.normalize_unit('mIU/L'), health_tracking.normalize_unit('MIU/L'))


class CalendarAndDuplicates(unittest.TestCase):
    def test_calendar_context_escaping_and_reminder_day(self):
        result = health_tracking.reminder_calendar({
            'id': 1, 'created_at': '2026-11-18', 'member_name': '示例家人',
            'hospital': '示例医院', 'department': '内科', 'followup': '复查资料,请携带原件;\n原文核对',
            'followup_date': '2026-12-20', 'reminder_at': '2026-12-19T20:00',
        }, datetime(2026, 11, 18, tzinfo=ZoneInfo('Asia/Shanghai')), ZoneInfo('Asia/Shanghai'))
        self.assertIn('SUMMARY:示例家人 · 示例医院 · 复查提醒', result)
        self.assertIn('DTSTART:20261219T120000Z', result)
        self.assertIn('2026-12-20', result)
        self.assertTrue(all(len(line.encode()) <= 75 for line in result.split('\r\n')))
        self.assertIn('\\,', result)
        self.assertIn('\\;', result.replace('\r\n ', ''))

    def test_calendar_accepts_sqlite_row(self):
        with sqlite3.connect(":memory:") as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT 1 AS id, '2026-11-18' AS created_at, '2026-12-19T20:00' AS reminder_at, '示例家人' AS member_name").fetchone()
            result = health_tracking.reminder_calendar(row, datetime(2026, 11, 18, tzinfo=ZoneInfo('Asia/Shanghai')), ZoneInfo('Asia/Shanghai'))
        self.assertIn('SUMMARY:示例家人 · 复查提醒', result)
        self.assertIn('DTSTART:20261219T120000Z', result)

    def test_numeric_ocr_difference_only_flags_with_same_document_id(self):
        text = '示例医院检验报告\n报告编号：AB123456789\n' + '这是同一份报告的中文原文核对说明与项目描述。' * 20 + '\n检查时间：2026-11-18 14:05\n空腹血糖 5.80 mmol/L\n总胆固醇 4.50 mmol/L'
        original = duplicate_detection.page_text(text)
        changed = duplicate_detection.page_text(text.replace('14:05', '14:06'))
        score = duplicate_detection.similarity(original, changed)
        self.assertGreater(score, 0)
        self.assertLess(score, 1)
        different_id = duplicate_detection.page_text(text.replace('AB123456789', 'AB123456780'))
        self.assertEqual(duplicate_detection.similarity(original, different_id), 0)
        no_id = duplicate_detection.page_text(text.replace('报告编号：AB123456789\n', ''))
        new_values = duplicate_detection.page_text(text.replace('报告编号：AB123456789\n', '').replace('5.80', '8.90'))
        self.assertEqual(duplicate_detection.similarity(no_id, new_values), 0)


if __name__ == '__main__':
    unittest.main()
