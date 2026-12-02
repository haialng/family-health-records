"""Public synthetic fixtures only; no network, Codex runner or real health data."""
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import batch_grouping as bg
import codex_ai


def photo(position, body, **kwargs):
    return {"position": position, "text": body, "sha": str(position), **kwargs}


# Generated fake identifiers exist only inside temporary test fixtures.
FICTIONAL_PHONE = '138' + '0000' + '0000'
FICTIONAL_ID = '110101' + '19900101' + '0011'


def clinical(day="2026-11-01", patient="虚构甲", hospital="示例医院", department="内科", title="门诊病历", extra=""):
    return f"{hospital}\n{title}\n姓名：{patient}\n科室：{department}\n就诊日期：{day}\n诊断：待查？\n{extra}"


class Grouping(unittest.TestCase):
    def test_encounter_and_originals_are_different_groups(self):
        photos = [photo(0, clinical()), photo(1, clinical(title="检验报告")), photo(2, clinical(title="处方笺"))]
        groups = bg.organize(photos, use_ai=False)
        self.assertEqual([g["kind"] for g in groups], ["record", "checkup", "prescription"])
        self.assertEqual([g["visit"] for g in groups], [1, 1, 1])
        self.assertTrue(all(not g["review"] for g in groups))
        self.assertIs(groups[0]["photos"][0], photos[0])

    def test_visit_requires_all_anchors(self):
        source = clinical().replace("科室：内科\n", "")
        groups = bg.organize([photo(0, source), photo(1, clinical())], use_ai=False)
        self.assertIsNone(groups[0]["visit"])
        self.assertTrue(groups[0]["review"])
        self.assertEqual(groups[1]["visit"], 1)

    def test_patient_hospital_department_and_id_conflicts(self):
        for changed in [clinical(patient="虚构乙"), clinical(hospital="另一医院"), clinical(department="外科"),
                        clinical(extra="就诊号：V002")]:
            first = clinical(extra="就诊号：V001")
            groups = bg.organize([photo(0, first), photo(1, changed)], use_ai=False)
            self.assertNotEqual(groups[0]["visit"], groups[1]["visit"])

    def test_adjacent_dates_max_total_span_one_day(self):
        groups = bg.organize([photo(i, clinical(day=f"2026-11-0{i + 1}")) for i in range(3)], use_ai=False)
        self.assertEqual([g["visit"] for g in groups], [1, 1, 2])

    def test_clinical_continuations_and_page_order(self):
        photos = [photo(0, clinical(extra="报告编号：R001\n第2页 共2页")),
                  photo(1, clinical(extra="报告编号：R001\n第1页 共2页"))]
        groups = bg.organize(photos, use_ai=False)
        self.assertEqual(len(groups), 1)
        self.assertEqual([p["position"] for p in groups[0]["photos"]], [1, 0])
        # Two first pages bearing the same ID can be different report versions.
        photos[0]["text"] = clinical(extra="报告编号：R001\n第1页 共2页")
        self.assertEqual(len(bg.organize(photos, use_ai=False)), 2)

    def test_numbered_uploads_across_receipt(self):
        photos = [photo(0, clinical(extra="资料页码：0")),
                  photo(1, "医疗收费票据\n票据号码：A123\n费用合计：10.00"),
                  photo(2, clinical(extra="资料页码：1"))]
        groups = bg.organize(photos, use_ai=False)
        self.assertEqual([[p["position"] for p in g["photos"]] for g in groups], [[0, 2], [1]])

    def test_receipts_only_exact_number_compatible_day(self):
        def receipt(no, day):
            return f"医疗收费票据\n票据号码：{no}\n结算日期：{day}\n费用合计：20.00"
        texts = [receipt("A123", "2026-11-01"), receipt("A123", "2026-11-01"),
                 receipt("B123", "2026-11-01"), receipt("A123", "2026-11-02")]
        groups = bg.organize([photo(i, text) for i, text in enumerate(texts)], use_ai=False)
        self.assertEqual([len(g["photos"]) for g in groups], [2, 1, 1])

    def test_policy_numbers_titles_and_medical_separation(self):
        texts = ["保险合同\n保单号：P001\n第1页 共2页", "保险合同\n保单号：P001\n第2页 共2页",
                 "保险合同\n保单号：P002\n第1页 共2页", "保险合同\n第2页 共2页", clinical()]
        groups = bg.organize([photo(i, text) for i, text in enumerate(texts)], use_ai=False)
        self.assertEqual([len(g["photos"]) for g in groups], [2, 1, 1, 1])
        self.assertTrue(all(g["visit"] is None for g in groups[:3]))
        self.assertTrue(groups[2]["review"])

    def test_pdf_continuation_without_repeated_header(self):
        photos = [photo(0, clinical(), pdf_sha="PDF", pdf_page=1),
                  photo(1, "处理意见：按医嘱复查，诊断待查？", pdf_sha="PDF", pdf_page=2),
                  photo(2, clinical(title="检验报告"), pdf_sha="PDF", pdf_page=3)]
        groups = bg.organize(photos, use_ai=False)
        self.assertEqual([len(g["photos"]) for g in groups], [2, 1])
        self.assertEqual([g["visit"] for g in groups], [1, 1])

    def test_same_pdf_distinct_dated_visits_with_continuations(self):
        photos = [
            photo(0, clinical(extra="报告编号：R001\n第1页"), pdf_sha="PDF", pdf_page=1),
            photo(1, "报告编号：R001\n第2页\n报告日期：2026-11-03", pdf_sha="PDF", pdf_page=2),
            photo(2, clinical(day="2026-11-02", extra="报告编号：R001\n第1页"), pdf_sha="PDF", pdf_page=3),
        ]
        groups = bg.organize(photos, use_ai=False)
        self.assertEqual([group["date"] for group in groups], ["2026-11-01", "2026-11-02"])
        self.assertEqual([[item["pdf_page"] for item in group["photos"]] for group in groups], [[1, 2], [3]])
        self.assertEqual([group["visit"] for group in groups], [1, 2])

    def test_same_page_split_requires_independent_clinical_sections(self):
        first = clinical(day="2026-11-01")
        second = clinical(day="2026-11-10")
        split = bg.split_pdf_page_text(first + second)
        self.assertEqual(split, [("2026-11-01", first), ("2026-11-10", second)])
        unresolved = first + "检验报告\n检查日期：2026-11-10"
        self.assertEqual(bg.split_pdf_page_text(unresolved), [])
        groups = bg.organize([photo(0, unresolved, pdf_sha="PDF", pdf_page=1)], use_ai=False)
        self.assertEqual(groups[0]["review"], bg.REVIEW_DATES)
        self.assertEqual(groups[0]["date"], "")

    def test_pdf_date_uses_repeated_header_pagination_and_survives_ai_split(self):
        dated = clinical(extra="第1页 共2页")
        undated = clinical(day="", extra="第2页 共2页").replace("就诊日期：\n", "")
        photos = [photo(0, dated, pdf_sha="PDF", pdf_page=1),
                  photo(1, undated, pdf_sha="PDF", pdf_page=2)]
        proposal = {"groups": [{"pages": [0], "kind": "record", "visit": 1, "review": False},
                               {"pages": [1], "kind": "record", "visit": None, "review": False}]}
        with patch.object(codex_ai, "structured", return_value=proposal) as structured:
            groups = bg.organize(photos, use_ai=True)
        self.assertEqual([(g["photos"], g["date"]) for g in groups], [(photos, "2026-11-01")])
        metadata = structured.call_args.args[0]["pages"][1]["metadata"]
        self.assertEqual(metadata["pdf_context"], "consecutive_printed_pages")
        self.assertEqual(metadata["pdf_date"], "2026-11-01")
        self.assertNotIn("date", metadata)

    def test_pdf_first_page_can_use_a_later_unambiguous_date(self):
        undated = clinical(day="", extra="报告编号：R739").replace("就诊日期：\n", "")
        dated = clinical(day="2026-11-09", extra="报告编号：R739")
        photos = [photo(0, undated, pdf_sha="PDF", pdf_page=1), photo(1, dated, pdf_sha="PDF", pdf_page=2)]
        groups = bg.organize(photos, use_ai=False)
        self.assertEqual([(g["photos"], g["date"]) for g in groups], [(photos, "2026-11-09")])

    def test_pdf_does_not_assign_an_undated_page_with_conflicting_or_weak_context(self):
        dated = clinical(extra="报告编号：R045\n第1页")
        later = clinical(day="2026-11-02", extra="报告编号：R045\n第3页")
        ambiguous = "报告编号：R045\n第2页\n处理意见：复查"
        for undated in (ambiguous, "无明确内容", "报告编号：R099\n第2页\n处理意见：复查",
                        clinical(day="", extra="第1页").replace("就诊日期：\n", "")):
            with self.subTest(undated=undated):
                photos = [photo(i, text, pdf_sha="PDF", pdf_page=i + 1)
                          for i, text in enumerate((dated, undated, later))]
                groups = bg.organize(photos, use_ai=False)
                self.assertEqual([(g["photos"], g["date"]) for g in groups],
                                 [([photos[0]], "2026-11-01"), ([photos[1]], ""), ([photos[2]], "2026-11-02")])
        other_patient = clinical(patient="虚构乙", extra="报告编号：R045\n第3页")
        photos = [photo(i, text, pdf_sha="PDF", pdf_page=i + 1)
                  for i, text in enumerate((dated, ambiguous, other_patient))]
        groups = bg.organize(photos, use_ai=False)
        self.assertEqual([g["date"] for g in groups], ["2026-11-01", "", "2026-11-01"])
        self.assertEqual(groups[1]["photos"], [photos[1]])
        other_pdf = [photo(0, dated, pdf_sha="PDF1", pdf_page=1),
                     photo(1, "处理意见：复查", pdf_sha="PDF2", pdf_page=2)]
        self.assertEqual([g["date"] for g in bg.organize(other_pdf, use_ai=False)], ["2026-11-01", ""])

    def test_pdf_same_page_retains_clear_undated_section_on_its_dated_original(self):
        first = clinical(day="2026-11-01", extra="报告编号：R045\n第1页 共2页\n")
        continuation = clinical(day="", extra="报告编号：R045\n第2页 共2页\n").replace("就诊日期：\n", "")
        later = clinical(day="2026-11-12", extra="报告编号：R067\n第1页")
        self.assertEqual(bg.split_pdf_page_text(first + continuation + later),
                         [("2026-11-01", first + continuation), ("2026-11-12", later)])
        repeated_date = continuation.replace("诊断：", "就诊日期：2026-11-01\n诊断：")
        self.assertEqual(bg.split_pdf_page_text(first + repeated_date + later),
                         [("2026-11-01", first + repeated_date), ("2026-11-12", later)])
        self.assertEqual(bg.split_pdf_page_text(first + continuation.replace("R045", "R046") + later), [])

    def test_policy_pdf_unlabelled_continuation_and_new_opener(self):
        photos = [photo(0, "保险合同\n保单号：P001", pdf_sha="PDF", pdf_page=1),
                  photo(1, "保险责任的约定内容", pdf_sha="PDF", pdf_page=2),
                  photo(2, "保险合同\n保单号：P002", pdf_sha="PDF", pdf_page=3)]
        groups = bg.organize(photos, use_ai=False, policy_hint=True)
        self.assertEqual([len(g["photos"]) for g in groups], [2, 1])
        self.assertTrue(all(g["visit"] is None for g in groups))

    def test_ai_partition_ids_hospital_dates_and_untrusted_issue(self):
        photos = [photo(0, clinical()), photo(1, clinical(hospital="另一医院"))]
        bad = [
            {"groups": [{"pages": [0, 0], "kind": "record", "visit": 1, "review": False}]},
            {"groups": [{"pages": [0, 1], "kind": "record", "visit": 1, "review": False}]},
            {"groups": [{"pages": [0], "kind": "record", "visit": 1, "review": False},
                        {"pages": [1], "kind": "record", "visit": 1, "review": False}]},
        ]
        for proposal in bad:
            with patch.object(codex_ai, "structured", return_value=proposal):
                groups = bg.organize(photos, use_ai=True)
            self.assertEqual(len(groups), 2)
            self.assertNotEqual(groups[0]["visit"], groups[1]["visit"])
            self.assertTrue(all(g["review"] for g in groups))

    def test_ai_valid_splits_source_preserved_and_privacy(self):
        source = clinical(extra=f"就诊号：V001\n联系电话：{FICTIONAL_PHONE}\n身份证：{FICTIONAL_ID}")
        photos = [photo(0, source), photo(1, clinical(extra="就诊号：V001"))]
        proposal = {"groups": [{"pages": [0], "kind": "record", "visit": 9, "review": True},
                               {"pages": [1], "kind": "record", "visit": 9, "review": False}]}
        with patch.object(codex_ai, "structured", return_value=proposal) as mock:
            groups = bg.organize(photos, use_ai=True)
        payload = str(mock.call_args.args[0])
        for secret in ("虚构甲", "V001", FICTIONAL_PHONE, FICTIONAL_ID):
            self.assertNotIn(secret, payload)
        self.assertEqual([g["visit"] for g in groups], [1, 1])
        self.assertEqual(groups[0]["review"], bg.REVIEW_AI)
        self.assertEqual(photos[0]["text"], source)

    def test_large_batch_is_bounded_and_unavailable_has_review(self):
        photos = [photo(i, clinical()) for i in range(121)]
        with patch.object(codex_ai, "structured") as mock:
            groups = bg.organize(photos, use_ai=True)
        mock.assert_not_called()
        self.assertIsNotNone(bg._ai_data(photos[:120], [bg._metadata(p) for p in photos[:120]]))
        self.assertEqual(sum(len(g["photos"]) for g in groups), 121)
        self.assertTrue(all(g["review"] for g in groups))
        with patch.object(codex_ai, "structured", return_value={}):
            self.assertTrue(bg.organize(photos[:1], use_ai=True)[0]["review"])

    def test_forced_policy_does_not_swallow_clinical(self):
        groups = bg.organize([photo(0, clinical()), photo(1, "无法识别的续页")], use_ai=False, policy_hint=True)
        self.assertEqual([g["kind"] for g in groups], ["record", "policy"])

    def test_clinical_reference_to_insurance_is_not_a_policy(self):
        groups = bg.organize([photo(0, clinical(extra="费用咨询：保单号：P001"))], use_ai=False)
        self.assertEqual(groups[0]["kind"], "record")

    def test_ambiguous_patient_names_are_redacted_and_require_review(self):
        source = clinical() + "\n姓名：虚构乙\n复核虚构甲、虚构乙资料"
        photos = [photo(0, source)]
        metadata = [bg._metadata(photos[0])]
        payload = str(bg._ai_data(photos, metadata))
        self.assertNotIn("虚构甲", payload)
        self.assertNotIn("虚构乙", payload)
        result = bg.organize(photos, use_ai=False)
        self.assertIsNone(result[0]["visit"])
        self.assertTrue(result[0]["review"])

    def test_doctor_name_does_not_change_patient_identity(self):
        source = clinical() + "\n医师姓名：虚构乙"
        groups = bg.organize([photo(0, source), photo(1, clinical(title="检验报告"))], use_ai=False)
        self.assertEqual([g["visit"] for g in groups], [1, 1])

    def test_ai_cannot_cross_policy_receipt_or_visit_anchors(self):
        cases = [
            ["保险合同\n保单号：P001\n第1页 共2页", "保险合同\n保单号：P002\n第2页 共2页"],
            ["医疗收费票据\n票据号码：A123\n费用合计：1", "医疗收费票据\n票据号码：B123\n费用合计：1"],
            [clinical(), clinical(department="外科")],
            [clinical(), clinical(day="2026-11-03")],
            [clinical(extra="就诊号：V001"), clinical(extra="就诊号：V002")],
        ]
        for texts in cases:
            metadata = [bg._metadata(photo(i, t)) for i, t in enumerate(texts)]
            kind = metadata[0]["kind"]
            merged = {"groups": [{"pages": [0, 1], "kind": kind, "visit": None, "review": False}]}
            self.assertIsNone(bg._validate(merged, metadata))


if __name__ == "__main__":
    unittest.main(verbosity=2)
