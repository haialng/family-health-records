"""Source-linked policy records kept separate from clinical and expense records."""

from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
import unicodedata

from flask import Response, abort, flash, g, redirect, render_template, request, url_for

import codex_ai
from ai_providers.privacy import normalize_source


FIELD_LABELS = {
    "insurer": "保险公司", "product": "保险产品", "policy_number": "保单号",
    "policyholder": "投保人", "insured": "被保险人", "coverage_start": "保障开始日期",
    "coverage_end": "保障结束日期", "basic_amount": "基本保额", "coverage_scope": "保障范围",
    "premium_amount": "每期保费", "billing_cycle": "缴费周期", "payment_term": "缴费期限",
    "next_due": "下次缴费日期",
}
FIELDS = tuple(FIELD_LABELS)
DATE_FIELDS = {"coverage_start", "coverage_end", "next_due"}
PRIVATE_FIELDS = {"policy_number", "policyholder", "insured"}
AI_FIELDS = tuple(field for field in FIELDS if field not in PRIVATE_FIELDS)
LABELS = {
    "insurer": ("保险公司", "承保公司", "保险人"),
    "product": ("保险产品名称", "保险产品", "险种名称", "产品名称", "保险名称"),
    "policy_number": ("保险合同号", "保险单号码", "保险单号", "保单号码", "保单编号", "保单号", "合同号码"),
    "policyholder": ("投保人姓名", "投保人"),
    "insured": ("被保险人姓名", "被保险人"),
    "coverage_start": ("保险期间起期", "保障开始日期", "保险生效日期", "生效日期", "保险起期"),
    "coverage_end": ("保险期间止期", "保障结束日期", "保险终止日期", "终止日期", "保险止期"),
    "basic_amount": ("基本保险金额", "基本保额", "保险金额"),
    "coverage_scope": ("保险责任", "保障范围", "保障责任"),
    "premium_amount": ("每期保险费", "每期保费", "期交保险费", "期交保费", "保险费", "保费"),
    "billing_cycle": ("保险费交付方式", "保险费支付方式", "交费方式", "缴费方式", "缴费周期", "交费周期"),
    "payment_term": ("保险费交付期间", "交费期间", "缴费期间", "缴费期限", "交费期限"),
    "next_due": ("下次缴费日期", "下期缴费日期", "下期交费日期", "下一期缴费日", "下次应缴日期", "应缴日期"),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS insurance_policies (
    document_id INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    fields_json TEXT NOT NULL DEFAULT '{}',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    next_due_confirmed INTEGER NOT NULL DEFAULT 0,
    calendar_confirmed_at TEXT,
    calendar_confirmed_by INTEGER REFERENCES accounts(id)
);
"""
_ALL_LABELS = sorted({label for labels in LABELS.values() for label in labels}, key=len, reverse=True)
_NEXT_LABEL = re.compile(r"(?:" + "|".join(map(re.escape, _ALL_LABELS)) + r")\s*[:：]")
FIRST_PAYMENT_LABELS = ("首期缴费日期", "首次缴费日期", "首期交费日期", "缴费起始日期")
CYCLE_MONTHS = {"月缴": 1, "月交": 1, "按月缴费": 1, "每月": 1, "季缴": 3, "季交": 3,
                "按季缴费": 3, "半年缴": 6, "半年交": 6, "年缴": 12, "年交": 12, "按年缴费": 12, "每年": 12}
_IDENTIFIERS = re.compile(
    r"投保人|被保险人|受益人|保单\s*(?:号|编)|保险单\s*(?:号|编)|保险合同号|合同\s*(?:号|编)|"
    r"姓\s*名|签名|证件|身份证|身分证|出生|生日|手机|电话|联系|住址|地址|账户|账号|卡号|银行卡|银行账户|"
    r"开户|扣款|电子邮箱|邮编|邮政编码|流水|订单|条码|二维码|客户号|客户编号|客户代码|\b(?:name|address|email|phone|account|policy\s*number)\b",
    re.I,
)


def _date_value(value):
    match = re.fullmatch(r"\s*((?:19|20)\d{2})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})日?\s*", value)
    if not match:
        return value.strip()
    try:
        return date(*(int(part) for part in match.groups())).isoformat()
    except ValueError:
        return value.strip()


def _read_label(line, label):
    if line.strip() == label:
        return ""
    match = re.match(r"\s*" + re.escape(label) + r"(?:\s*[:：]\s*|[ \t]{2,})(.*)$", line)
    if not match:
        return None
    value = match[1].strip()
    following = _NEXT_LABEL.search(value)
    if following:
        value = value[:following.start()].strip()
    return value


def draft_from_pages(pages, as_of=None):
    """Extract explicitly labelled values while retaining exact source-page spans."""
    candidates = {field: {} for field in FIELDS}
    starts = {}
    for page in pages:
        page_id = page.get("id")
        text = page.get("ocr_text") or ""
        lines = text.splitlines()
        for index, line in enumerate(lines):
            for label in FIRST_PAYMENT_LABELS:
                value = _read_label(line, label)
                if value and (day := _iso_date(_date_value(value))):
                    starts.setdefault(day, []).append({"page_id": page_id, "quote": line})
                    break
            for field, labels in LABELS.items():
                for label in labels:
                    value = _read_label(line, label)
                    if value is None:
                        continue
                    quote = line
                    if not value and index + 1 < len(lines) and not any(
                        _read_label(lines[index + 1], known) is not None for known in _ALL_LABELS
                    ):
                        value = lines[index + 1].strip()
                        quote = line + "\n" + lines[index + 1]
                    if value and len(value) <= 1500:
                        if field in DATE_FIELDS:
                            value = _date_value(value)
                        candidates[field].setdefault(value, []).append({"page_id": page_id, "quote": quote})
                    break
    fields, evidence = {}, {}
    for field, values in candidates.items():
        if len(values) == 1:
            fields[field], evidence[field] = next(iter(values.items()))
    if fields.get("next_due"):
        fields["next_due_basis"] = "explicit"
    elif as_of and len(starts) == 1 and fields.get("billing_cycle") in CYCLE_MONTHS:
        first, first_source = next(iter(starts.items()))
        cycle = CYCLE_MONTHS[fields["billing_cycle"]]
        term = re.fullmatch(r"([1-9]\d?)\s*年", fields.get("payment_term", ""))
        if term:
            for months in range(cycle, int(term[1]) * 12, cycle):
                offset = first.month - 1 + months
                year, month = first.year + offset // 12, offset % 12 + 1
                if year > 9998:
                    break
                due = date(year, month, min(first.day, monthrange(year, month)[1]))
                if due >= as_of:
                    last = _iso_date(fields.get("coverage_end"))
                    if not last or due <= last:
                        fields.update(next_due=due.isoformat(), next_due_basis="inferred")
                        evidence["next_due"] = first_source + evidence["billing_cycle"] + evidence["payment_term"]
                    break
    return {"policy": fields, "evidence": evidence}


def filtered_policy_pages(pages):
    local = draft_from_pages(pages)["policy"]
    private_values = [normalize_source(local[field]) for field in PRIVATE_FIELDS if local.get(field)]
    filtered = []
    per_page = min(7000, 24000 // max(1, len(pages)))
    for page in pages:
        lines, skip_next = [], False
        for raw in (page.get("ocr_text") or "").splitlines():
            line = normalize_source(raw).strip()
            if skip_next:
                skip_next = False
                if not _NEXT_LABEL.search(line):
                    continue
            if _IDENTIFIERS.search(line):
                skip_next = bool(re.search(r"[:：]\s*$", line))
                continue
            for value in private_values:
                line = line.replace(value, "")
            line = codex_ai.IDENTIFIER_NUMBER.sub("", line)
            line = re.sub(r"(?<!\d)\d{13,19}(?!\d)|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "", line)
            if line.strip():
                lines.append(line)
        text = "\n".join(lines)[:per_page]
        if text:
            filtered.append({"page_id": page.get("id"), "text": text})
    return filtered


def ai_policy_draft(pages):
    """Accept AI values only when copied from a span on the cited filtered page."""
    source = filtered_policy_pages(pages)
    if not source:
        return {"policy": {}, "evidence": {}}
    structured = getattr(codex_ai, "structured", None)
    if structured is None:
        return None
    schema = {
        "type": "object", "additionalProperties": False, "required": ["fields"],
        "properties": {"fields": {"type": "array", "maxItems": 45, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["field", "value", "page_id", "quote"],
            "properties": {"field": {"type": "string", "enum": list(AI_FIELDS)},
                           "value": {"type": "string"}, "page_id": {"type": "integer"},
                           "quote": {"type": "string"}},
        }}},
    }
    from ai_providers.prompts import get_prompt
    instructions = get_prompt("insurance")
    try:
        result = structured({"pages": source}, schema, instructions)
    except (OSError, ValueError, TypeError):
        return None
    if result is None:
        return None
    if not isinstance(result, dict) or not isinstance(result.get("fields"), list):
        return None
    sources = {page["page_id"]: page["text"] for page in source}
    candidates = {}
    for item in result["fields"]:
        if not isinstance(item, dict):
            continue
        field, value, quote, page_id = (item.get(key) for key in ("field", "value", "quote", "page_id"))
        if field not in AI_FIELDS or not isinstance(value, str) or not isinstance(quote, str):
            continue
        if not value.strip() or len(value) > 1500 or not quote or len(quote) > 2500:
            continue
        if type(page_id) is not int or page_id not in sources or quote not in sources[page_id] or value not in quote:
            continue
        if not any(label in quote for label in LABELS[field]):
            continue
        candidates.setdefault(field, {}).setdefault(value, []).append({"page_id": page_id, "quote": quote})
    fields, evidence = {}, {}
    for field, values in candidates.items():
        if len(values) == 1:
            value, evidence[field] = next(iter(values.items()))
            fields[field] = _date_value(value) if field in DATE_FIELDS else value
    if fields.get("next_due"):
        fields["next_due_basis"] = "explicit"
    return {"policy": fields, "evidence": evidence}


def _loaded(value):
    try:
        result = json.loads(value or "{}")
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError):
        return {}


def _iso_date(value):
    try:
        parsed = date.fromisoformat(value)
        return parsed if parsed.isoformat() == value and 1900 <= parsed.year <= 9998 else None
    except (ValueError, TypeError):
        return None


def _ics_text(value):
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def policy_calendar(doc_id, fields, today):
    due = _iso_date(fields.get("next_due", ""))
    if due is None:
        raise ValueError("请先核实并填写下次缴费日期，格式为 YYYY-MM-DD。")
    stamp = today.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    uid = hashlib.sha256(f"family-policy:{doc_id}:{due}".encode()).hexdigest() + "@family-health"
    title = (fields.get("product") or "保险") + "缴费日期核对"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Family Health//Policy Reminder//ZH", "CALSCALE:GREGORIAN",
             "BEGIN:VEVENT", "UID:" + uid, "DTSTAMP:" + stamp,
             "DTSTART;VALUE=DATE:" + due.strftime("%Y%m%d"),
             "DTEND;VALUE=DATE:" + (due + timedelta(days=1)).strftime("%Y%m%d"),
             "SUMMARY:" + _ics_text(title), "DESCRIPTION:" + _ics_text("根据家人确认的保单缴费日期提醒，请按原保单核对缴费安排。"),
             "BEGIN:VALARM", "TRIGGER:-P1D", "ACTION:DISPLAY", "DESCRIPTION:核对保单缴费日期", "END:VALARM",
             "END:VEVENT", "END:VCALENDAR", ""]
    folded = []
    for line in lines:
        chunk = ""
        for character in line:
            if len((chunk + character).encode()) > 73:
                folded.append(chunk)
                chunk = " "
            chunk += character
        folded.append(chunk)
    return "\r\n".join(folded)


def register(app, *, account_required, database, parse_member, document_photos, now, confirmed_review_context, archive_check):
    """Register the independent family policy views using the app's existing gate."""
    def policy_document(doc_id):
        row = database().execute("""SELECT d.*, m.name AS member, a.name AS confirmer_name
            FROM documents d JOIN members m ON m.id=d.member_id
            LEFT JOIN accounts ca ON ca.id=d.confirmed_by LEFT JOIN members a ON a.id=ca.member_id
            WHERE d.id=? AND d.kind='policy'""", (doc_id,)).fetchone()
        if row is None:
            abort(404)
        return row

    def detail_context(doc_id):
        db = database()
        doc = policy_document(doc_id)
        photos = document_photos(doc_id)
        pages = [dict(row) for row in db.execute("SELECT id,ocr_text FROM photos WHERE document_id=? ORDER BY id", (doc_id,))]
        local = draft_from_pages(pages, as_of=now().date())
        stored = db.execute("SELECT * FROM insurance_policies WHERE document_id=?", (doc_id,)).fetchone()
        ai_status = ""
        draft = _loaded(doc["ai_draft"])
        if not doc["confirmed_at"] and draft.get("pending"):
            task = db.execute("SELECT state FROM background_jobs WHERE work_key=? ORDER BY created_at DESC LIMIT 1",
                              (f"ai:{doc_id}:{doc['updated_at']}",)).fetchone()
            ai_status = "retry" if task and task["state"] == "failed" else "pending"
        fields = dict.fromkeys(FIELDS, "")
        fields["next_due_basis"] = "explicit"
        evidence = local["evidence"]
        if stored:
            fields.update({key: value for key, value in _loaded(stored["fields_json"]).items() if key in (*FIELDS, "next_due_basis")})
            evidence = _loaded(stored["evidence_json"])
        elif not doc["confirmed_at"]:
            fields.update(local["policy"])
            ai = draft
            if isinstance(ai.get("policy"), dict):
                for key, value in ai["policy"].items():
                    if key in FIELDS and (not fields[key] or (key == "next_due" and fields["next_due_basis"] == "inferred")) and isinstance(value, str):
                        fields[key] = value
                        if key == "next_due" and ai["policy"].get("next_due_basis") == "explicit":
                            fields["next_due_basis"] = "explicit"
                        ai_evidence = ai.get("evidence")
                        if isinstance(ai_evidence, dict) and isinstance(ai_evidence.get(key), list):
                            evidence[key] = ai_evidence[key]
        page_sources = {page["id"]: page["ocr_text"] or "" for page in pages}
        evidence = {field: [item for item in spans if isinstance(item, dict)
                           and isinstance(item.get("quote"), str)
                           and item.get("page_id") in page_sources
                           and (item["quote"] in page_sources[item["page_id"]]
                                or item["quote"] in unicodedata.normalize("NFKC", page_sources[item["page_id"]])
                                or item["quote"] in normalize_source(page_sources[item["page_id"]]))]
                    for field, spans in evidence.items() if field in FIELDS and isinstance(spans, list)}
        related = []
        if fields["policy_number"]:
            for candidate in db.execute("""SELECT d.id,d.title,d.confirmed_at,p.fields_json FROM insurance_policies p
                JOIN documents d ON d.id=p.document_id
                WHERE d.member_id=? AND d.kind='policy' AND d.confirmed_at IS NOT NULL AND d.id<>? ORDER BY d.id DESC""",
                                        (doc["member_id"], doc_id)):
                if re.sub(r"\s", "", _loaded(candidate["fields_json"]).get("policy_number", "")) == re.sub(r"\s", "", fields["policy_number"]):
                    related.append(dict(candidate))
        check = archive_check(db, doc_id)
        return {"doc": doc, "photos": photos, "fields": fields, "evidence": evidence, "related": related, "ai_status": ai_status,
                "labels": FIELD_LABELS, "stored": stored, "can_calendar": bool(doc["confirmed_at"] and stored and
                    stored["next_due_confirmed"] and _iso_date(fields["next_due"])),
                "editing": request.args.get("edit") == "1" or (not doc["confirmed_at"] and not (check and check["automatic"])), "error": "",
                "confirmed_review": confirmed_review_context(db, doc, fields), "archive_check": check}

    @app.get("/insurance", endpoint="insurance_home")
    @account_required
    def home():
        db = database()
        person = parse_member(request.args.get("member"))
        params = (person["id"],) if person else ()
        clause = " AND d.member_id=?" if person else ""
        rows = db.execute("""SELECT d.*,m.name AS member,p.fields_json,p.next_due_confirmed
            FROM documents d JOIN members m ON m.id=d.member_id
            LEFT JOIN insurance_policies p ON p.document_id=d.id
            WHERE d.kind='policy'""" + clause + " ORDER BY d.confirmed_at IS NOT NULL, d.updated_at DESC,d.id DESC", params).fetchall()
        records = [dict(row, policy=_loaded(row["fields_json"])) for row in rows]
        return render_template("insurance.html", nav="insurance", person=person, policies=records,
                               people=db.execute("SELECT id,name FROM members ORDER BY id").fetchall())

    @app.route("/insurance/<int:doc_id>", methods=["GET", "POST"], endpoint="insurance_detail")
    @account_required
    def detail(doc_id):
        context = detail_context(doc_id)
        db = database()
        doc = policy_document(doc_id)
        context['assignment_pending'] = bool(doc['assignment_pending'])
        context['people'] = db.execute('SELECT id,name FROM members ORDER BY id').fetchall()
        if request.method == "POST":
            original_fields = context["fields"]
            fields = {field: request.form.get(field, "").strip() for field in FIELDS}
            fields["next_due_basis"] = request.form.get("next_due_basis", "explicit")
            context.update(fields=fields, editing=True)
            try:
                person = parse_member(request.form.get('member')) if doc['assignment_pending'] else None
                if doc['assignment_pending'] and not person:
                    raise ValueError('待分配：请明确选择这份保单所属的家人。')
                if any(len(value) > 1500 for value in fields.values()):
                    raise ValueError("每项最多填写 1500 字。")
                if fields["next_due_basis"] not in {"explicit", "inferred", "manual"}:
                    raise ValueError("请选择缴费日期的依据。")
                confirmed_due = bool(fields["next_due"] and request.form.get("next_due_confirmed") == "1")
                if confirmed_due and _iso_date(fields["next_due"]) is None:
                    raise ValueError("确认缴费提醒前，请将下次缴费日期填为 YYYY-MM-DD。")
                evidence = {key: value for key, value in context["evidence"].items()
                            if key in FIELDS and fields[key] == original_fields.get(key)}
                timestamp = now().isoformat()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    current = policy_document(doc_id)
                    if current["updated_at"] != request.form.get("version"):
                        raise ValueError("另一位家人刚更新了这份保单。请刷新核对后再保存。")
                    if current['assignment_pending']:
                        if not person:
                            raise ValueError('请选择保单所属家人。')
                        db.execute('UPDATE documents SET member_id=?,assignment_pending=0 WHERE id=?', (person['id'],doc_id))
                    old = db.execute("SELECT fields_json FROM insurance_policies WHERE document_id=?", (doc_id,)).fetchone()
                    date_changed = not old or _loaded(old["fields_json"]).get("next_due") != fields["next_due"]
                    db.execute("""INSERT INTO insurance_policies(document_id,fields_json,evidence_json,next_due_confirmed)
                        VALUES (?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET fields_json=excluded.fields_json,
                        evidence_json=excluded.evidence_json,next_due_confirmed=excluded.next_due_confirmed,
                        calendar_confirmed_at=CASE WHEN ? THEN NULL ELSE calendar_confirmed_at END,
                        calendar_confirmed_by=CASE WHEN ? THEN NULL ELSE calendar_confirmed_by END""",
                               (doc_id, json.dumps(fields, ensure_ascii=False), json.dumps(evidence, ensure_ascii=False), int(confirmed_due),
                                date_changed or not confirmed_due, date_changed or not confirmed_due))
                    db.execute("""UPDATE documents SET included=0,gross=NULL,insurance=NULL,personal=NULL,
                        updated_at=?,confirmed_at=COALESCE(confirmed_at,?),confirmed_by=COALESCE(confirmed_by,?) WHERE id=?""",
                               (timestamp, timestamp, g.user["id"], doc_id))
                flash("保单已确认归档。", "success")
                return redirect(url_for("insurance_detail", doc_id=doc_id), code=303)
            except ValueError as exc:
                context["error"] = str(exc)
                return render_template("insurance_detail.html", nav="insurance", **context), 400
        return render_template("insurance_detail.html", nav="insurance", **context)

    @app.post("/insurance/<int:doc_id>/calendar", endpoint="insurance_calendar")
    @account_required
    def calendar(doc_id):
        context = detail_context(doc_id)
        if not context["can_calendar"] or request.form.get("confirm_calendar") != "1":
            abort(400, "请先确认保单缴费日期，并勾选下载提醒。")
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            current = policy_document(doc_id)
            if current["updated_at"] != request.form.get("version"):
                abort(400, "缴费日期已有更新，请刷新核对后再下载。")
            db.execute("UPDATE insurance_policies SET calendar_confirmed_at=?,calendar_confirmed_by=? WHERE document_id=?",
                       (now().isoformat(), g.user["id"], doc_id))
        data = policy_calendar(doc_id, context["fields"], now())
        return Response(data, mimetype="text/calendar", headers={
            "Content-Disposition": f'attachment; filename="policy-reminder-{doc_id}.ics"', "Cache-Control": "no-store"})
