"""Apply a source-checked AI review to the requested snapshot of the family archive."""

from contextlib import closing
from datetime import date
import json
from pathlib import Path
import re
from time import monotonic
import unicodedata

import ai_providers
import assessment as health
import background_jobs as jobs
from batch_grouping import REVIEW_KEEP_DATE_UNKNOWN
import codex_ai
import diagnostics
from health_tracking import ABNORMAL_FRAGMENT, describe_abnormal_findings, extract_measurements, followup_suggestion
import insurance
from recognition import checkup_site, money_to_fen, suggest


SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_ai_checks (
    run_id TEXT NOT NULL,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    source_version TEXT NOT NULL,
    was_archived INTEGER NOT NULL,
    job_id TEXT REFERENCES background_jobs(id),
    applied_version TEXT,
    reviewed_at TEXT,
    result_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (run_id, document_id)
);
CREATE INDEX IF NOT EXISTS archive_ai_checks_document ON archive_ai_checks(document_id,run_id DESC);
"""
JOB_KIND = "archive_review"
UPLOAD_RUN_PREFIX = "upload:"
BATCH_CHARACTERS = 9000
BATCH_DOCUMENTS = 4
CLINICAL_EXTRACTS = ("department", "exams", "findings", "diagnosis", "treatment", "followup")
AMOUNTS = ("gross", "insurance", "personal")


def enqueue_batches(db, run_id, doc_ids=None):
    """Snapshot every current document once. Caller owns the write transaction."""
    existing = db.execute("SELECT COUNT(*) FROM archive_ai_checks WHERE run_id=?", (run_id,)).fetchone()[0]
    if existing:
        return existing
    if doc_ids is not None and not doc_ids:
        return 0
    query = """SELECT id,kind,updated_at,confirmed_at,length(ocr_text) AS text_length FROM documents"""
    if doc_ids is not None:
        query += f" WHERE id IN ({','.join('?' for _ in doc_ids)})"
    rows = db.execute(query + " ORDER BY id", tuple(doc_ids or ())).fetchall()
    batch, size = [], 0
    for row in rows:
        if batch and (size + row["text_length"] > BATCH_CHARACTERS or len(batch) == BATCH_DOCUMENTS
                      or row["kind"] == "policy"):
            enqueue_group(db, run_id, batch)
            batch, size = [], 0
        batch.append(row)
        size += row["text_length"]
        if row["kind"] == "policy":
            enqueue_group(db, run_id, batch)
            batch, size = [], 0
    if batch:
        enqueue_group(db, run_id, batch)
    return len(rows)


def enqueue_group(db, run_id, rows):
    identifiers = [row["id"] for row in rows]
    key = f"{JOB_KIND}:{run_id}:{identifiers[0]}:{rows[0]['updated_at']}"
    job_id, _ = jobs.enqueue(db, JOB_KIND, key, {"run_id": run_id})
    db.executemany("""INSERT INTO archive_ai_checks(run_id,document_id,source_version,was_archived,job_id)
                      VALUES(?,?,?,?,?)""",
                   [(run_id, row["id"], row["updated_at"], int(bool(row["confirmed_at"])), job_id) for row in rows])


def _working_rows(db, job_id):
    return db.execute("""SELECT d.*, a.run_id, a.source_version FROM archive_ai_checks a
                         JOIN documents d ON d.id=a.document_id
                         WHERE a.job_id=? AND a.reviewed_at IS NULL ORDER BY d.id""", (job_id,)).fetchall()


def _reschedule_changed(db, row):
    key = f"{JOB_KIND}:{row['run_id']}:{row['id']}:{row['updated_at']}"
    job_id, _ = jobs.enqueue(db, JOB_KIND, key, {"run_id": row["run_id"]})
    db.execute("""UPDATE archive_ai_checks SET source_version=?,job_id=?
                  WHERE run_id=? AND document_id=? AND reviewed_at IS NULL""",
               (row["updated_at"], job_id, row["run_id"], row["id"]))


def _policy_result(db, row):
    pages = [dict(page) for page in db.execute("""SELECT id,ocr_text FROM photos WHERE document_id=?
                                    ORDER BY COALESCE(batch_position,id),id""", (row["id"],))]
    if not insurance.filtered_policy_pages(pages):
        return {"reviewed": False, "unreadable": True} if row["run_id"].startswith(UPLOAD_RUN_PREFIX) else None
    result = insurance.ai_policy_draft(pages)
    if result is None:
        return None
    local = insurance.draft_from_pages(pages)
    return {"reviewed": True, "policy": {**local["policy"], **result.get("policy", {})},
            "evidence": {**local["evidence"], **result.get("evidence", {})}, "abnormal_status": "not_applicable"}


def unreadable_pages(db, doc_id):
    pages = db.execute("""SELECT ocr_text FROM photos WHERE document_id=?
                         ORDER BY COALESCE(batch_position,id),id""", (doc_id,))
    return [index for index, page in enumerate(pages, 1) if not (page["ocr_text"] or "").strip()]


def review_long_upload(db, row, review_documents, focused):
    pages = db.execute("""SELECT ocr_text FROM photos WHERE document_id=?
                         ORDER BY COALESCE(batch_position,id),id""", (row["id"],))
    source = "\n\n".join(p["ocr_text"] for p in pages if p["ocr_text"]) or row["ocr_text"]
    chunks, start = [], 0
    while start < len(source):
        end = min(start + BATCH_CHARACTERS, len(source))
        if end < len(source):
            split = source.rfind("\n", start + BATCH_CHARACTERS // 2, end)
            if split >= 0:
                end = split + 1
        chunks.append(source[start:end])
        start = end
    results = []
    for chunk in chunks:
        if not codex_ai.filtered_source(chunk, row["patient_hint"]):
            continue
        review = review_documents([{"id": row["id"], "kind": row["kind"], "text": chunk,
                                   "patient_hint": row["patient_hint"]}], focused=focused).get(row["id"])
        if not review:
            return None
        results.append(review)
    if not results:
        return None
    merged = {"reviewed": True, "full_page_text": True, "proof": {}}
    for field in ("hospital", "doc_date", *CLINICAL_EXTRACTS, *AMOUNTS):
        values = list(dict.fromkeys(r[field] for r in results if r.get(field)))
        if len(values) == 1:
            merged[field] = values[0]
            merged["proof"][field] = list(dict.fromkeys(
                quote for r in results for quote in r.get("proof", {}).get(field, ())))
    for field in ("abnormal_items", "unresolved_excerpts"):
        by_value = {json.dumps(item, ensure_ascii=False, sort_keys=True): item
                    for r in results for item in r.get(field, ())}
        merged[field] = list(by_value.values())
    merged["abnormal_findings"] = "\n".join(dict.fromkeys(
        line for r in results for line in r.get("abnormal_findings", "").splitlines()))
    merged["abnormal_status"] = (
        "uncertain" if any(r["abnormal_status"] == "uncertain" for r in results)
        else "found" if merged["abnormal_items"] else "none_visible")
    return merged


def process_batch(db_path, job, now, *, config):
    """Record only a terminal category and elapsed time, never archive contents."""
    started = monotonic()
    state = {"status": "success", "category": "archive_review_failed"}
    try:
        _process_batch(db_path, job, now, config=config, log_state=state)
    except Exception as error:
        diagnostics.exception(Path(db_path).parent, 'archive_review', error, service='ai',
                              status='error', category=state['category'],
                              duration_ms=int((monotonic() - started) * 1000))
        raise
    else:
        diagnostics.event(Path(db_path).parent, 'archive_review', service='ai',
                          **state, duration_ms=int((monotonic() - started) * 1000))


def _process_batch(db_path, job, now, *, config, log_state):
    from archive_review_ai import review_documents

    provider = config["provider"]
    if provider == "off" or (provider not in ai_providers.LOCAL and not config.get("consent")):
        log_state['category'] = 'archive_disabled'
        raise ValueError("AI 整理已关闭，原件已保存。")
    model = config.get("model") or {"codex": ai_providers.MODEL, "claude": "sonnet"}.get(provider, "")
    provenance = {"provider": provider}
    if model:
        provenance["model"] = model
    if provider == "codex":
        provenance["reasoning_effort"] = "high"

    with ai_providers.using(config), closing(jobs.connect(db_path)) as db:
        snapshot = _working_rows(db, job["id"])
        ready = [row for row in snapshot if row["source_version"] == row["updated_at"] and not row["assignment_pending"]]
        results = {
            row["id"]: _policy_result(db, row) for row in ready if row["kind"] == "policy"
        }
        ordinary = []
        for row in ready:
            text = row["ocr_text"]
            hint = row["patient_hint"] or suggest(text)["patient_hint"]
            if row["run_id"].startswith(UPLOAD_RUN_PREFIX) and not codex_ai.filtered_source(text, hint):
                results[row["id"]] = {"reviewed": False, "unreadable": True}
            elif row["kind"] != "policy" and len(text) > BATCH_CHARACTERS:
                results[row["id"]] = review_long_upload(db, row, review_documents, job["attempts"] > 1)
            elif row["kind"] != "policy":
                ordinary.append({"id": row["id"], "kind": row["kind"], "text": text, "patient_hint": hint})
        if ordinary:
            results.update(review_documents(ordinary, focused=job["attempts"] > 1))
        missing = []
        applied = unreadable = False
        deferred = None
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not jobs.owns(db, job):
                log_state.update(status='cancelled', category='archive_lease_lost')
                return
            for row in _working_rows(db, job["id"]):
                if row["assignment_pending"]:
                    log_state['category'] = 'archive_unassigned'
                    raise ValueError("原件尚未分配家人。")
                if row["source_version"] != row["updated_at"]:
                    _reschedule_changed(db, row)
                    deferred = 'archive_source_changed'
                    continue
                result = results.get(row["id"])
                if not result or not (result.get("reviewed") is True or result.get("unreadable")):
                    missing.append(row)
                    continue
                if result.get("reviewed"):
                    result = {**result, **provenance}
                _apply_result(db, row, result, now())
                applied = applied or bool(result.get('reviewed'))
                unreadable = unreadable or bool(result.get('unreadable'))
            if len(missing) > 1 and job["attempts"] >= 2:
                for row in missing:
                    retry_key = f"{JOB_KIND}:retry:{row['run_id']}:{row['id']}:{job['id']}"
                    retry, _ = jobs.enqueue(db, JOB_KIND, retry_key, {"run_id": row["run_id"]})
                    db.execute("UPDATE archive_ai_checks SET job_id=? WHERE run_id=? AND document_id=?",
                               (retry, row["run_id"], row["id"]))
                missing = []
                deferred = 'archive_retry'
            if not missing:
                jobs.complete(db, job)
        if missing:
            log_state['category'] = 'archive_incomplete'
            raise RuntimeError("AI 审查结果缺项，等待重试。")
        if deferred:
            log_state.update(status='pending', category=deferred)
        elif applied:
            log_state['category'] = 'archive_applied'
        elif unreadable:
            log_state['category'] = 'archive_unreadable'
        else:
            log_state.update(status='skipped', category='archive_no_work')


def _key(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).casefold()


def _clinical_fields(db, row, result, day):
    stored = db.execute("SELECT * FROM clinical_details WHERE document_id=?", (row["id"],)).fetchone()
    values = {field: (stored[field] or "") if stored else "" for field in health.CLINICAL_FIELDS}
    for field in CLINICAL_EXTRACTS:
        if field == "followup" and stored and (stored["reminder_at"] or stored["followup_done"]):
            continue
        if not values[field]:
            limit = health.DEPARTMENT_LIMIT if field == "department" else health.CLINICAL_TEXT_LIMIT
            proposed = result.get(field, "")
            if len(proposed) <= limit:
                values[field] = proposed
    original = describe_abnormal_findings(row["ocr_text"], values["abnormal_findings"])
    lines = {_key(line): line for line in original.splitlines() if line.strip()}
    for line in result.get("abnormal_findings", "").splitlines():
        lines.setdefault(_key(line), line)
    if row["kind"] == "checkup":
        fragments = [line.strip() for line in row["ocr_text"].splitlines()
                     if ABNORMAL_FRAGMENT.fullmatch(unicodedata.normalize("NFKC", line).strip())]
        fragments = list(dict.fromkeys(fragments))
        restored = describe_abnormal_findings(row["ocr_text"], "\n".join(fragments), flag_unmatched=True).splitlines()
        for line in restored:
            if not line.startswith("项目") or "待核对（原文：" not in line:
                lines.setdefault(_key(line), line)
    combined = "\n".join(lines.values())
    if len(combined) <= health.ABNORMAL_FINDINGS_LIMIT:
        values["abnormal_findings"] = combined
    else:
        result["notes"].append("异常摘录较长，完整结果见 AI 核对记录。")
    if not values["measurements"]:
        values["measurements"] = extract_measurements(row["ocr_text"]) or (stored["measurements"] if stored else "")
    if not values["followup_date"] and values["followup"] and not (stored and (stored["reminder_at"] or stored["followup_done"])):
        timing = followup_suggestion(values["followup"], day, known_followup=True)
        if timing:
            values["followup_date"] = timing["date"]
    if stored or any(values.values()):
        health.save_clinical_details(db, row["id"], values, changed_member=False)


def _receipt_amounts(db, row, result, day):
    amounts = {field: row[field] for field in AMOUNTS}
    verified = {field: money_to_fen(result[field]) for field in AMOUNTS if result.get(field)}
    if row["confirmed_at"]:
        return amounts, row["included"]
    amounts.update(verified)
    if not day or result.get("doc_date") != day or not verified:
        result["notes"].append("单据日期或原件金额缺少可核实依据，已归档为费用凭据。")
        return amounts, 0
    duplicate = db.execute("""SELECT 1 FROM documents
        WHERE id<>? AND member_id=? AND included=1 AND
        ((receipt_no<>'' AND receipt_no=?) OR (doc_date=? AND
          (gross=? OR (personal=? AND (gross IS NULL OR ? IS NULL)))))""",
        (row["id"], row["member_id"], row["receipt_no"], day, amounts["gross"],
         amounts["personal"], amounts["gross"])).fetchone()
    duplicate_photo = db.execute("""SELECT 1 FROM photos p JOIN photos same
        ON same.sha=p.sha OR same.id=p.duplicate_photo_id OR same.duplicate_photo_id=p.id
        JOIN documents d ON d.id=same.document_id
        WHERE p.document_id=? AND d.id<>? AND d.member_id=? AND d.included=1 LIMIT 1""",
        (row["id"], row["id"], row["member_id"])).fetchone()
    if duplicate or duplicate_photo:
        result["notes"].append("发现同人同单号、同日同额或相同原件，费用暂未重复计入。")
    doubtful = any(value is not None and field not in verified for field, value in amounts.items())
    if doubtful:
        result["notes"].append("原件金额仅部分可核实，已保留为费用凭据。")
    return amounts, int(not duplicate and not duplicate_photo and not doubtful)


def _apply_policy(db, row, result):
    if not row["confirmed_at"] or not db.execute("SELECT 1 FROM insurance_policies WHERE document_id=?",
                                                (row["id"],)).fetchone():
        db.execute("""INSERT OR IGNORE INTO insurance_policies(document_id,fields_json,evidence_json)
                      VALUES(?,?,?)""",
                   (row["id"], json.dumps(result.get("policy", {}), ensure_ascii=False),
                    json.dumps(result.get("evidence", {}), ensure_ascii=False)))


def _apply_result(db, row, result, timestamp):
    stamp = timestamp.isoformat()
    result = {**result, "notes": [], "auto_archived": not bool(row["confirmed_at"])}
    pages = unreadable_pages(db, row["id"]) if row["ocr_partial"] or result.get("unreadable") else []
    if result.get("unreadable"):
        result["notes"].append("原件已归档，未读到可供 AI 核对的文字。")
    if pages:
        result["unreadable_pages"] = pages
        result["notes"].append("以下原件页未读到文字。")
    elif row["ocr_partial"]:
        result["notes"].append("原件部分文字未能读取，已核对可读内容。")
    if len(row["ocr_text"]) >= 50000 and not result.get("full_page_text"):
        result["notes"].append("原件文字较长，AI 核对了前 50000 字。")
    if row["kind"] == "receipt" and not result.get("abnormal_items"):
        result["abnormal_status"] = "not_applicable"
    if result.get("abnormal_status") == "uncertain":
        result["notes"].append("有异常线索的项目或实测值未能从原件明确对应。")
    if row["group_review"] in REVIEW_KEEP_DATE_UNKNOWN:
        result["notes"].append(row["group_review"])
        day = row["doc_date"]
    else:
        day = row["doc_date"] or result.get("doc_date", "")
    if day:
        try:
            day = date.fromisoformat(day).isoformat()
        except ValueError:
            day = row["doc_date"]
    institution = row["hospital"] or result.get("hospital", "")
    if row["kind"] == "checkup" and not institution:
        institution = checkup_site(row["ocr_text"])
    if len(institution) > 100:
        institution = row["hospital"]

    amounts, included = {field: row[field] for field in AMOUNTS}, row["included"]
    if row["kind"] == "receipt":
        amounts, included = _receipt_amounts(db, row, result, day)
    elif row["kind"] == "policy" and not result.get("unreadable"):
        _apply_policy(db, row, result)
    elif not result.get("unreadable"):
        _clinical_fields(db, row, result, day)
    db.execute("""UPDATE documents SET doc_date=?,hospital=?,gross=?,insurance=?,personal=?,included=?,
                  updated_at=?,confirmed_at=COALESCE(confirmed_at,?),ai_draft=CASE WHEN confirmed_at IS NULL THEN '' ELSE ai_draft END
                  WHERE id=?""",
               (day, institution, *(amounts[field] for field in AMOUNTS), included, stamp, stamp, row["id"]))
    db.execute("""UPDATE archive_ai_checks SET applied_version=?,reviewed_at=?,result_json=?
                  WHERE run_id=? AND document_id=?""",
               (stamp, stamp, json.dumps(result, ensure_ascii=False), row["run_id"], row["id"]))


def progress(db, member_id=None, run_id=None):
    latest = run_id or db.execute("SELECT MAX(run_id) FROM archive_ai_checks WHERE run_id NOT LIKE 'upload:%'").fetchone()[0]
    if not latest:
        return None
    counts = db.execute("""SELECT COUNT(*) AS total,
         COUNT(a.reviewed_at) AS reviewed,
         COUNT(CASE WHEN json_extract(a.result_json,'$.auto_archived')=1 THEN 1 END) AS newly_archived,
         COUNT(CASE WHEN a.reviewed_at IS NULL AND j.state='failed' THEN 1 END) AS failed,
         COUNT(CASE WHEN a.reviewed_at IS NULL AND j.state='running' THEN 1 END) AS running,
         COUNT(CASE WHEN json_array_length(a.result_json,'$.abnormal_items')>0 THEN 1 END) AS abnormalities,
         COUNT(CASE WHEN json_array_length(json_extract(a.result_json,'$.notes'))>0 THEN 1 END) AS with_notes
         FROM archive_ai_checks a JOIN documents d ON d.id=a.document_id
         LEFT JOIN background_jobs j ON j.id=a.job_id
         WHERE a.run_id=? AND (? IS NULL OR d.member_id=?)""", (latest, member_id, member_id)).fetchone()
    return dict(counts) if counts["total"] else None


def retry_upload(db, run_id):
    db.execute("""UPDATE background_jobs SET state='queued',attempts=0,available_at=0,error='',updated_at=?
                  WHERE state='failed' AND id IN (
                      SELECT job_id FROM archive_ai_checks WHERE run_id=? AND reviewed_at IS NULL)""",
               (jobs.timestamp(), run_id))


def document_review(db, doc_id):
    row = db.execute("""SELECT a.run_id,a.reviewed_at,a.result_json,j.state
                         FROM archive_ai_checks a LEFT JOIN background_jobs j ON j.id=a.job_id
                         WHERE a.document_id=? ORDER BY a.rowid DESC LIMIT 1""", (doc_id,)).fetchone()
    if not row:
        return None
    return dict(row, result=json.loads(row["result_json"]), automatic=row["run_id"].startswith(UPLOAD_RUN_PREFIX))
