"""Clinical details checked by a family member against the original document."""

from collections import defaultdict
from decimal import Decimal

from health_tracking import describe_abnormal_findings, display_measurements, extract_measurements, followup_excerpt, followup_suggestion, measurement_name, normalize_unit
from recognition import checkup_site, is_checkup_report


CLINICAL_LABELS = {
    "department": "科室",
    "exams": "检查项目",
    "findings": "报告结果或变化",
    "abnormal_findings": "异常检查结果",
    "diagnosis": "诊断",
    "treatment": "处理方案或用药",
    "followup": "复查或随访医嘱",
    "followup_date": "复查或随访日期",
    "measurements": "可对比的检查指标",
}
CLINICAL_FIELDS = tuple(CLINICAL_LABELS)
REVIEWABLE_ADDITIONS = ("department", "abnormal_findings", "measurements")
CARE_CHANGE_FIELDS = ("exams", "findings", "abnormal_findings", "diagnosis", "treatment")
CARE_CONTENT_FIELDS = (*CARE_CHANGE_FIELDS, "followup", "followup_date", "measurements")
DEPARTMENT_LIMIT = 100
CLINICAL_TEXT_LIMIT = 1500
ABNORMAL_FINDINGS_LIMIT = 12000
QUESTION_LIMIT = 300

SCHEMA = """
CREATE TABLE IF NOT EXISTS clinical_details (
    document_id INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    exams TEXT NOT NULL DEFAULT '', findings TEXT NOT NULL DEFAULT '',
    diagnosis TEXT NOT NULL DEFAULT '', treatment TEXT NOT NULL DEFAULT '',
    followup TEXT NOT NULL DEFAULT '', followup_date TEXT NOT NULL DEFAULT '',
    followup_done INTEGER NOT NULL DEFAULT 0 CHECK (followup_done IN (0, 1)),
    department TEXT, abnormal_findings TEXT, measurements TEXT,
    reminder_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS assessment_questions (
    id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(id),
    body TEXT NOT NULL,
    source_document_id INTEGER REFERENCES documents(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS questions_member ON assessment_questions(member_id, id);
"""

_DETAIL_COLUMNS = ", ".join(f"COALESCE(c.{field}, '') AS {field}" for field in CLINICAL_FIELDS)
_HAS_DETAILS = " OR ".join(f"c.{field} <> ''" for field in CARE_CONTENT_FIELDS)


def migrate_clinical_details(db):
    columns = {row["name"] for row in db.execute("PRAGMA table_info(clinical_details)")}
    for field in REVIEWABLE_ADDITIONS:
        if field not in columns:
            db.execute(f"ALTER TABLE clinical_details ADD COLUMN {field} TEXT")
    if "reminder_at" not in columns:
        db.execute("ALTER TABLE clinical_details ADD COLUMN reminder_at TEXT NOT NULL DEFAULT ''")


def care_documents(db, member_id, *, include_report_text=False):
    return db.execute(f"""
        SELECT d.id, d.title, d.kind, d.hospital, d.doc_date, d.updated_at,
            {"d.ocr_text," if include_report_text else ""}
            {_DETAIL_COLUMNS}, COALESCE(c.followup_done, 0) AS followup_done,
            COALESCE(c.reminder_at, '') AS reminder_at, c.measurements IS NULL AS measurements_unreviewed
        FROM documents d
        LEFT JOIN clinical_details c ON c.document_id = d.id
        WHERE d.member_id = ? AND d.confirmed_at IS NOT NULL
            AND (d.kind IN ('record', 'prescription', 'checkup') OR (d.kind = 'other' AND ({_HAS_DETAILS})))
        ORDER BY d.doc_date = '', d.doc_date, d.id
    """, (member_id,)).fetchall()


def summary_document(row):
    doc = dict(row)
    text = doc.pop("ocr_text")
    screening = doc["kind"] == "checkup" and is_checkup_report(doc["title"], text)
    report_site = checkup_site(text) if screening else ""
    institution = doc["hospital"].strip() or report_site
    if screening:
        origin = (institution or "体检机构待补充",)
    else:
        origin = (institution or "医院待补充", doc["department"] or "科室待补充")
    doc.update(institution=institution, institution_filter=report_site or institution, origin=origin,
               origin_complete=bool(institution and (screening or doc["department"])),
               abnormal_findings=describe_abnormal_findings(text, doc["abnormal_findings"], flag_unmatched=True))
    return doc


def assessment_context(db, member_id, today, *, filters=None):
    summary = filters is not None
    timeline = care_documents(db, member_id, include_report_text=summary)
    if summary:
        timeline = [summary_document(row) for row in timeline]
    institutions = sorted({row["institution_filter"] for row in timeline if row["institution_filter"]}) if summary else []
    pending = 0
    if filters and any(filters.values()):
        start, end = filters["start"], filters["end"]
        hospital, diagnosis = filters["hospital"], filters["diagnosis"].casefold()
        timeline = [
            row for row in timeline
            if (not start or row["doc_date"] >= start)
            and (not end or (row["doc_date"] and row["doc_date"] <= end))
            and (not hospital or hospital in (row["institution"], row["institution_filter"]))
            and (not diagnosis or diagnosis in row["diagnosis"].casefold())
        ]
    else:
        pending = db.execute("""
            SELECT COUNT(*) FROM documents WHERE member_id = ? AND confirmed_at IS NULL AND kind NOT IN ('receipt','policy')
        """, (member_id,)).fetchone()[0]
    needs_details = sum(not any(row[field] for field in CARE_CONTENT_FIELDS) for row in timeline)
    dated = [row for row in timeline if row["doc_date"]]
    return {
        "timeline": timeline,
        "institutions": institutions,
        "pending": pending,
        "needs_details": needs_details,
        "today": today,
        "start_date": dated[0]["doc_date"] if dated else "",
        "end_date": dated[-1]["doc_date"] if dated else "",
        "latest_diagnosis": next((row for row in reversed(dated) if row["diagnosis"]), None),
        "latest_treatment": next((row for row in reversed(dated) if row["treatment"]), None),
    }


def comparison_groups(source_docs):
    groups = defaultdict(lambda: defaultdict(dict))
    for doc in source_docs:
        if not doc["doc_date"]:
            continue
        for name, value, unit in display_measurements(doc["measurements"]):
            key = (measurement_name(name), normalize_unit(unit))
            groups[key][doc["doc_date"]].setdefault(Decimal(value), {"value": value, "doc_id": doc["id"]})
    comparisons = []
    for (name, unit), days in sorted(groups.items(), key=lambda group: (len(group[1]) < 2, group[0])):
        dates = [(day, list(readings.values())) for day, readings in sorted(days.items(), reverse=True)]
        comparisons.append({"name": name, "unit": unit, "dates": dates[:6], "older_dates": dates[6:]})
    return comparisons


def assessment_overview(db, member_id, context, *, current_time=None):
    timeline = context["timeline"]
    today = context["today"]
    current_minute = current_time.strftime("%Y-%m-%dT%H:%M") if current_time else ""
    source_docs = sorted(timeline, key=lambda row: (row["doc_date"], row["id"]), reverse=True)
    changes = [row for row in source_docs if any(row[field] for field in CARE_CHANGE_FIELDS)]
    ocr_by_doc = dict(db.execute("""SELECT id, ocr_text FROM documents
                                   WHERE member_id=? AND confirmed_at IS NOT NULL AND kind NOT IN ('receipt','policy')""", (member_id,)))
    followups, measurement_candidates = [], []
    for row in source_docs:
        text = ocr_by_doc.get(row["id"], "")
        if row["measurements_unreviewed"] and extract_measurements(text):
            measurement_candidates.append(row)
        suggestion = followup_suggestion(row["followup"], row["doc_date"], known_followup=True)
        if not suggestion:
            suggestion = followup_suggestion(text, row["doc_date"])
        excerpt = "" if row["followup"] or suggestion else followup_excerpt(text)
        if not (row["followup"] or row["followup_date"] or suggestion or excerpt):
            continue
        due_date = row["followup_date"] or (suggestion["date"] if suggestion else "")
        suggested_time = (suggestion["time"] if suggestion and suggestion["date"] == due_date else "") or "09:00"
        reminder_at = row["reminder_at"]
        reminder_day = reminder_at[:10] or due_date
        past_reminder = reminder_at and current_minute and reminder_at <= current_minute
        overdue = bool(not row["followup_done"] and reminder_day and (reminder_day < today or past_reminder))
        followups.append(dict(row, suggestion=suggestion, excerpt=excerpt, due_date=due_date,
                              reminder_time=suggested_time, reminder_day=reminder_day, overdue=overdue))
    followups.sort(key=lambda row: (row["followup_done"], not row["reminder_day"], row["reminder_day"],
                                   row["reminder_at"][11:] or row["reminder_time"]))
    upcoming = [row for row in followups if row["reminder_day"] and not (row["followup_done"] or row["overdue"])][:2]
    upcoming_ids = {row["id"] for row in upcoming}
    other_followups = [row for row in followups if row["id"] not in upcoming_ids]
    questions = db.execute("""
        SELECT id, body, source_document_id AS source_id FROM assessment_questions
        WHERE member_id = ? ORDER BY id DESC
    """, (member_id,)).fetchall()
    saved = {(row["body"], row["source_id"]) for row in questions}
    suggested_questions = []
    for row in source_docs:
        if (row["findings"] or row["abnormal_findings"]) and not row["followup"] and not row["followup_date"]:
            question = "这份报告里的结果需要复查吗？什么时候复查？"
        elif row["followup"] and not row["followup_date"] and not row["followup_done"]:
            question = "这项随访或复查适合安排在什么时间？需要带哪些资料？"
        else:
            continue
        if (question, row["id"]) not in saved:
            suggested_questions.append({"text": question, "doc_id": row["id"]})
        if len(suggested_questions) == 3:
            break

    missing = []
    if not timeline:
        missing.append("已归档的病历、处方或体检与检查报告")
    else:
        for keys, label in (
            (("exams",), "检查项目"),
            (("findings", "abnormal_findings"), "具体检查结果或报告标注"),
            (("diagnosis",), "病历原文中的诊断"),
            (("treatment",), "已记录的处理或用药"),
        ):
            if not any(row[key] for row in timeline for key in keys):
                missing.append(label)
        if any(not row["doc_date"] for row in timeline):
            missing.append("部分资料的就诊或报告日期")
    return {
        "changes": changes[:5], "followups": upcoming, "other_followups": other_followups, "questions": questions,
        "suggested_questions": suggested_questions, "source_docs": source_docs,
        "missing": missing, "clinical_count": len(timeline),
        "comparisons": comparison_groups(source_docs), "measurement_candidates": measurement_candidates,
    }


def save_clinical_details(db, doc_id, values, changed_member):
    db.execute("""
        INSERT INTO clinical_details (
            document_id, department, exams, findings, abnormal_findings, diagnosis, treatment, followup, followup_date, measurements
        )
        VALUES (
            :document_id, :department, :exams, :findings, :abnormal_findings, :diagnosis, :treatment, :followup, :followup_date, :measurements
        )
        ON CONFLICT(document_id) DO UPDATE SET
            department = excluded.department,
            exams = excluded.exams,
            findings = excluded.findings,
            abnormal_findings = excluded.abnormal_findings,
            diagnosis = excluded.diagnosis,
            treatment = excluded.treatment,
            followup_done = CASE WHEN :changed_member OR excluded.followup <> clinical_details.followup
                OR excluded.followup_date <> clinical_details.followup_date
                THEN 0 ELSE clinical_details.followup_done END,
            reminder_at = CASE WHEN :changed_member OR excluded.followup <> clinical_details.followup
                OR excluded.followup_date <> clinical_details.followup_date
                THEN '' ELSE clinical_details.reminder_at END,
            followup = excluded.followup,
            followup_date = excluded.followup_date,
            measurements = excluded.measurements
    """, {**values, "document_id": doc_id, "changed_member": changed_member})
