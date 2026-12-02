"""Conservative original-document and encounter suggestions for mixed uploads.

OCR and model output are untrusted. Identity/date constraints are enforced locally;
all returned photos are the original caller objects, never reconstructed by AI.
"""
from datetime import date
import re
import unicodedata

import codex_ai
from ai_providers.prompts import get_prompt
from recognition import DATE_PATTERN, TYPES, extract_dates, suggest, suggest_clinical_details

KINDS = set(TYPES) | {"policy"}
REVIEW_MISSING = "可识别的就诊信息不足，暂未关联到具体就诊。"
REVIEW_DOCUMENT = "原件分页关系不明确，已保留可辨认的资料。"
REVIEW_AI = "AI 未能确认全部分组，已按可识别的原件信息整理。"
REVIEW_DATES = "同一页出现多个不同的就诊或检查日期，原页保留，暂未按页内日期拆分。"
REVIEW_UNDATED = "这部分原件没有明确的就诊或检查日期，暂未填写日期。"
REVIEW_KEEP_DATE_UNKNOWN = {REVIEW_DATES, REVIEW_UNDATED}
POLICY_NUMBER = re.compile(r"(?:保险合同号(?:码)?|保险单号(?:码)?|保单号(?:码)?|保单编号)\s*[:：]?\s*([A-Za-z0-9-]{4,70})")
ENCOUNTER_NUMBER = re.compile(r"(?:就诊流水号|就诊编号|就诊号|门诊号|住院号)\s*[:：]?\s*([A-Za-z0-9-]{3,60})")
DOCUMENT_NUMBER = re.compile(r"(?:报告编号|报告单号|检验号|检查号|申请单号|处方编号|处方号)\s*[:：]?\s*([A-Za-z0-9-]{3,60})")
# Never infer an identifier from an arbitrary numeric row in a clinical report.
PRIVATE_LABEL = re.compile(r"(?:被保险人|投保人|受益人|患者姓名|病人姓名|姓名|身份证(?:号(?:码)?)?|证件号(?:码)?|联系电话|电话|手机|地址|住址|保险合同号(?:码)?|保单号(?:码)?|保单编号|就诊流水号|就诊编号|就诊号|门诊号|住院号|报告编号|报告单号|检验号|检查号|申请单号|处方编号|处方号|电子票据号码|票据号码|发票号码|发票号|收费单号|缴费单号|单据号|交易单号|商户单号|订单号)\s*[:：]?\s*([^\s，,；;]{1,100})")
PATIENT = re.compile(r"(?:患者姓名|病人姓名|就诊人姓名|受检人姓名|(?<![\u3400-\u9fff])姓名|(?:患者|病人|就诊人|受检人)\s*[:：])\s*[:：]?\s*([\u3400-\u9fff·]{2,12}|[A-Za-z][A-Za-z .'-]{1,40})(?=\s|$|[,，;；])")
PAGE = re.compile(r"第\s*(\d{1,3})\s*页\s*(?:[/,，、]\s*)?(?:共\s*(\d{1,3})\s*页)?")
PAGE_SLASH = re.compile(r"(?:资料页|页码|页数|Page)\s*[:：]?\s*(\d{1,3})\s*/\s*(\d{1,3})", re.I)
UPLOAD_PAGE = re.compile(r"资料页码\s*[:：]\s*(\d{1,3})")
VISIT_DATES = "患者就诊|就诊|门诊|急诊|诊疗"
EXAM_DATES = "健康体检|体检|检查|影像检查"
LAB_DATES = "检验|化验|采样|采集|标本采集"
PRESCRIPTION_DATES = "开方|处方"
RECEIPT_DATES = "医疗费用结算|费用结算|结算|支付|缴费|收费|交易"
DATE_LABELS = re.compile(
    rf"(?<![\u3400-\u9fff])(?:(?P<current>本次|此次|当前)[ \t]*)?(?P<label>{VISIT_DATES}|{EXAM_DATES}|{LAB_DATES}|"
    rf"{PRESCRIPTION_DATES}|{RECEIPT_DATES}|开票|入院|出院)[ \t]*(?:日期|时间)[ \t]*[:：]?[ \t]*"
    rf"(?P<day>{DATE_PATTERN.pattern})"
)
DOCUMENT_OPENER = re.compile(
    r"^(?:[\u3400-\u9fff·()（）]{2,50}医院[ \t]*)?"
    r"(?:(?:门诊|急诊|住院)病历(?:记录)?|(?:门诊|急诊|入院|出院|就诊)记录|"
    r"(?:体检|健康体检|健康检查|检查|检验|化验|临床检验|影像|影像检查|超声|超声检查|病理|心电图)报告(?:书|单)?|"
    r"(?:门诊|急诊)?处方[笺单])[ \t]*$"
)
ISSUER_LINE = re.compile(r"^[\u3400-\u9fff·()（）]{2,56}(?:医院|卫生院|门诊部|体检中心|健康体检)$")
DOCUMENT_TITLE = re.compile(r"(?:病历|记录|报告(?:书|单)?|处方[笺单]?|保险合同|保险单|保单)\s*$")
HISTORICAL_HEADING = re.compile(
    r"^(?:既往|历史|上次|以往|历次|计划|预约|拟行|建议)(?:就诊|门诊|体检|检查|检验|复查|复诊|随访|对照)"
    r"(?:结果|记录|日期|时间|安排)?[ \t]*[:：]?[ \t]*$"
)
NONCURRENT = re.compile(r"^(?:既往|历史|上次|以往|历次|计划|预约|拟行|建议|复查|随访)")
BODY_EVIDENCE = re.compile(
    r"(?:临床诊断|门诊诊断|初步诊断|诊断|主诉|检查结果|检验结果|检查所见|影像所见|"
    r"检查项目|检验项目|处理方案|处理意见|治疗方案|医嘱|药品名称|用法用量)[ \t]*[:：][ \t]*\S"
    r"|结果[ \t]+(?:参考(?:范围|值)?|单位)"
)
CONTINUATION_BODY = re.compile(
    r"(?:续页|承接上页|接上页|保险责任|复查建议|用药建议)"
    r"|(?:^|\n)[ \t]*[\u3400-\u9fffA-Za-z][^\n:：]{1,36}[ \t]+[<>≤≥+-]?\d+(?:\.\d+)?[ \t]+"
    r"(?:[^\n]{0,42}(?:mmol/L|mg/dL|mg/L|g/L|mol/L|U/L|mmHg)|[↑↓])",
    re.I,
)
DOCUMENT_KEYS = ("patient", "hospital", "department", "encounter", "document", "policy", "receipt")


def _main_date(text, kind):
    buckets = {}
    historical = False
    for raw in text.splitlines():
        line = raw.strip()
        if HISTORICAL_HEADING.fullmatch(line):
            historical = True
        elif not line or DOCUMENT_OPENER.fullmatch(line) or re.match(r"^(?:本次|此次|当前)", line):
            historical = False
        for match in DATE_LABELS.finditer(line):
            clause = re.split(r"[。；;，,]", line[:match.start()])[-1].strip()
            non_current = historical or NONCURRENT.match(clause)
            if not non_current or match["current"]:
                buckets.setdefault(match["label"], set()).update(extract_dates(match["day"]))
    exam = (EXAM_DATES, LAB_DATES, VISIT_DATES)
    visit = (VISIT_DATES, "入院", "出院")
    priorities = {
        "checkup": exam, "record": visit + exam[:2], "prescription": (PRESCRIPTION_DATES,) + visit,
        "receipt": (RECEIPT_DATES, "开票"), "policy": (),
    }.get(kind, visit + exam[:2] + (PRESCRIPTION_DATES,))
    for priority in priorities:
        days = set().union(*(buckets.get(label, ()) for label in priority.split("|")))
        if days:
            return (next(iter(days)), False) if len(days) == 1 else ("", True)
    return "", False


def _page_sections(text):
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines)
              if DOCUMENT_OPENER.fullmatch(unicodedata.normalize("NFKC", line).strip())]
    if len(starts) < 2:
        return []
    for i in range(1, len(starts)):
        previous = unicodedata.normalize("NFKC", lines[starts[i] - 1]).strip()
        if ISSUER_LINE.fullmatch(previous):
            starts[i] -= 1
    starts[0] = 0
    return ["".join(lines[start:end]) for start, end in zip(starts, [*starts[1:], len(lines)])]


def split_pdf_page_text(text):
    """Split a single PDF page only when each dated block is a full clinical original."""
    chunks = []
    previous = None
    for raw in _page_sections(text):
        meta = _metadata({"text": raw})
        day = meta["date"]
        if meta["ambiguous"]:
            return []
        if previous and (not day or day == chunks[-1][0]) and _continuation_cue(previous, meta, same_page=True):
            chunks[-1][1].append(raw)
        elif day and meta["kind"] in ("record", "checkup", "prescription") and meta["clinical_body"]:
            chunks.append((day, [raw]))
        else:
            return []
        previous = meta
    days = {day for day, _ in chunks}
    if len(days) < 2 or len(days) != len(chunks):
        return []
    return [(day, "".join(parts)) for day, parts in chunks]


def compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value or ""))


def is_policy_page(text):
    text = unicodedata.normalize("NFKC", text or "")
    heading = "\n".join(text.splitlines()[:12])
    policy_title = re.search(r"^(?:\S{0,30})?(?:保险合同|保险单|电子保单|保单详情)\s*$", heading, re.M)
    if not policy_title and suggest(text)["kind"] in {"record", "checkup", "prescription", "receipt"}:
        return False
    return bool(policy_title or POLICY_NUMBER.search(text) or re.search(r"保险责任|投保人.*被保险人", heading))


def _one(pattern, text):
    values = {compact(match[1]) for match in pattern.finditer(text)}
    return next(iter(values)) if len(values) == 1 else ""


def _metadata(photo, policy_hint=False):
    text = unicodedata.normalize("NFKC", photo.get("text", "") or "")
    fields = suggest(text)
    policy = is_policy_page(text)
    kind = "policy" if policy else fields["kind"]
    # Forced policy upload is a hint for otherwise unclassified continuation pages,
    # not permission to reinterpret recognizably clinical originals as policies.
    if policy_hint and kind == "other":
        kind = "policy"
    clinical = suggest_clinical_details(text, fields["kind"])
    day, ambiguous_date = _main_date(text, kind)
    if photo.get("visit_date") and photo["visit_date"] != day:
        day, ambiguous_date = "", True
    if photo.get("pdf_sha") and not photo.get("visit_date") and not ambiguous_date:
        section_days = {day for section in _page_sections(text)
                        if (day := _main_date(section, suggest(section)["kind"])[0])}
        if len(section_days) > 1:
            day, ambiguous_date = "", True
    page_match = PAGE_SLASH.search(text) or PAGE.search(text)
    page = int(page_match[1]) if page_match else None
    total = int(page_match[2]) if page_match and page_match[2] else None
    if upload_page := UPLOAD_PAGE.search(text):
        page = int(upload_page[1]) + 1
    valid_page = page is not None and page > 0 and (total is None or page <= total)
    patient = _one(PATIENT, text)
    # Missing or competing identities are deliberately not filled from another page.
    return {"kind": kind, "patient": patient, "hospital": compact(fields["hospital"]),
            "department": compact(clinical.get("department", "")), "date": day,
            "encounter": _one(ENCOUNTER_NUMBER, text), "document": _one(DOCUMENT_NUMBER, text),
            "receipt": fields["receipt_no"], "policy": _one(POLICY_NUMBER, text),
            "page": page if valid_page else None, "total": total if valid_page else None,
            "pdf": photo.get("pdf_sha", ""), "pdf_page": photo.get("pdf_page"), "pdf_date": day,
            "upload_page": bool(upload_page),
            "clinical_body": bool(BODY_EVIDENCE.search(text)),
            "continuation_body": bool(CONTINUATION_BODY.search(text)),
            "ambiguous_date": ambiguous_date,
            "ambiguous": ambiguous_date or any(len({compact(m[1]) for m in pattern.finditer(text)}) > 1
                             for pattern in (PATIENT, ENCOUNTER_NUMBER, DOCUMENT_NUMBER, POLICY_NUMBER)),
            "title": next((compact(line) for line in text.splitlines()[:6]
                           if DOCUMENT_TITLE.search(line) and not re.match(r"^.{1,18}[:：]", line.strip())
                           and not PRIVATE_LABEL.search(line)), "")}


def _compatible(items, keys):
    return all(len({m[key] for m in items if m[key]}) <= 1 for key in keys)


def _continuation_cue(previous, following, *, same_page=False):
    pages = previous["page"], following["page"]
    totals = previous["total"], following["total"]
    kinds = {previous["kind"], following["kind"]} - {"other"}
    if (previous["ambiguous"] or following["ambiguous"] or len(kinds) > 1
            or not _compatible((previous, following), (*DOCUMENT_KEYS, "date", "total"))
            or pages[1] == 1 or (pages[0] and totals[0] and pages[0] == totals[0])
            or (all(pages) and pages[1] != pages[0] + 1)):
        return ""
    repeated_or_missing_title = not following["title"] or following["title"] == previous["title"]
    if not repeated_or_missing_title and previous["title"]:
        return ""
    for key in ("document", "policy", "receipt"):
        if previous[key] and previous[key] == following[key]:
            return "shared_document_id"
    if all(pages):
        return "consecutive_printed_pages"
    if previous["encounter"] and previous["encounter"] == following["encounter"] and repeated_or_missing_title:
        return "shared_encounter_id"
    if same_page or following["title"] or any(following[k] for k in ("patient", "hospital", "department")):
        return ""
    if pages[0] and totals[0] and pages[0] < totals[0]:
        return "open_pagination"
    if following["continuation_body"] or following["clinical_body"]:
        return "adjacent_continuation_text"
    return ""


def _adjacent_pdf(previous, following):
    return (previous["pdf"] and previous["pdf"] == following["pdf"]
            and type(previous["pdf_page"]) is int and following["pdf_page"] == previous["pdf_page"] + 1)


def _document_ok(items):
    if any(m["ambiguous"] for m in items):
        return len(items) == 1
    kinds = {m["kind"] for m in items} - {"other"}
    if len(kinds) > 1 or not _compatible(items, DOCUMENT_KEYS):
        return False
    if len(items) == 1:
        return True
    kind = next(iter(kinds), "other")
    if kind == "receipt":
        return all(m["receipt"] for m in items) and _compatible(items, ("date",))
    if kind != "policy" and not _compatible(items, ("date",)):
        return False
    pages = [m["page"] for m in items]
    explicit_pages = all(pages) and len(set(pages)) == len(pages)
    same_document = all(m["document"] for m in items) and _compatible(items, ("document",))
    pdf_pages = [m["pdf_page"] for m in items]
    physical = (all(m["pdf"] for m in items) and _compatible(items, ("pdf",))
                and all(type(p) is int and p > 0 for p in pdf_pages))
    if physical:
        ordered = sorted(items, key=lambda m: m["pdf_page"])
        return (_compatible(items, ("pdf_date",))
                and all(_adjacent_pdf(left, right)
                        and (right.get("pdf_context") if "pdf_context" in right else _continuation_cue(left, right))
                        for left, right in zip(ordered, ordered[1:])))
    if same_document and explicit_pages:
        return True  # repeated first pages remain distinct revised/reprinted originals
    # Page numbers alone do not join two different patients or separate documents.
    anchored = (all(m["policy"] for m in items) if kind == "policy" else
                all(m["hospital"] for m in items))
    titles = {m["title"] for m in items if m["title"]}
    totals = {m["total"] for m in items if m["total"]}
    numbered_upload = all(m["upload_page"] for m in items)
    return bool(explicit_pages and anchored and len(titles) == 1 and
                ((len(totals) == 1 and all(m["total"] for m in items)) or numbered_upload))


def _visit_ok(items):
    if any(m["kind"] == "policy" or m["ambiguous"] for m in items):
        return False
    if not all(all(m[k] for k in ("patient", "hospital", "department", "date")) for m in items):
        return False
    if not _compatible(items, ("patient", "hospital", "department", "encounter")):
        return False
    pdf_dates = {}
    for item in items:
        if item["pdf"]:
            pdf_dates.setdefault(item["pdf"], set()).add(item["date"])
    if any(len(days) > 1 for days in pdf_dates.values()):
        return False
    try:
        days = [date.fromisoformat(m["date"]) for m in items]
    except ValueError:
        return False
    return (max(days) - min(days)).days <= 1


def _document_visit(items):
    """A proven continuation can carry its original's missing header anchors."""
    if not _document_ok(items) or any(m["ambiguous"] for m in items):
        return None
    if not _compatible(items, ("patient", "hospital", "department", "encounter", "date")):
        return None
    result = dict(items[0])
    for key in ("patient", "hospital", "department", "encounter", "date"):
        result[key] = next((m[key] for m in items if m[key]), "")
    return result if _visit_ok([result]) else None


def _local_documents(metadata):
    groups = []
    for index, meta in enumerate(metadata):
        match = next((indices for indices in groups if _document_ok([metadata[i] for i in indices] + [meta])), None)
        if match is None:
            groups.append([index])
        else:
            match.append(index)
    return groups


def _mark_pdf_continuations(metadata):
    def apply_context(start, end):
        for key in ("date", "kind", "total", *DOCUMENT_KEYS):
            anchors = [i for i in range(start, end) if metadata[i][key] and metadata[i][key] != "other"]
            for left, right in zip(anchors, anchors[1:]):
                if metadata[left][key] != metadata[right][key]:
                    # Both sides could claim the intermediate pages; keep them independent.
                    metadata[left + 1]["pdf_context"] = ""
                    metadata[right]["pdf_context"] = ""
        date_in_piece = ""
        for i in range(start, end):
            current = metadata[i]
            if not current["pdf_context"]:
                date_in_piece = ""
            date_in_piece = current["date"] or date_in_piece
            current["pdf_date"] = date_in_piece
        date_in_piece = ""
        for i in reversed(range(start, end)):
            current = metadata[i]
            current["pdf_date"] = current["pdf_date"] or date_in_piece
            date_in_piece = current["pdf_date"] if current["pdf_context"] else ""

    start = 0
    previous = None
    for i, current in enumerate(metadata):
        current["pdf_context"] = (_continuation_cue(previous, current)
                                  if previous and _adjacent_pdf(previous, current) else "")
        if not current["pdf_context"]:
            apply_context(start, i)
            start = i
        previous = current
    apply_context(start, len(metadata))


def _local_visits(documents, metadata):
    visits, assignment = [], []
    for indices in documents:
        summary = _document_visit([metadata[i] for i in indices])
        if summary is None:
            assignment.append(None)
            continue
        match = next((v for v, summaries in enumerate(visits) if _visit_ok(summaries + [summary])), None)
        if match is None:
            match = len(visits)
            visits.append([])
        visits[match].append(summary)
        assignment.append(match + 1)
    return assignment


SCHEMA = {"type": "object", "properties": {"groups": {"type": "array", "items": {
    "type": "object", "properties": {"pages": {"type": "array", "items": {"type": "integer"}},
        "kind": {"type": "string", "enum": sorted(KINDS)}, "visit": {"type": ["integer", "null"]},
        "review": {"type": "boolean"}}, "required": ["pages", "kind", "visit", "review"],
    "additionalProperties": False}}}, "required": ["groups"], "additionalProperties": False}
INSTRUCTIONS = get_prompt("grouping")


def _ai_data(photos, metadata):
    # Hard caps keep both prompt size and one serialized runner's latency bounded.
    if len(photos) > 120:
        return None
    aliases = {}
    def alias(category, value):
        if not value:
            return ""
        key = (category, value)
        if key not in aliases:
            aliases[key] = f"{category}{len(aliases) + 1}"
        return aliases[key]
    private_values = {m[key] for m in metadata for key in ("patient", "encounter", "document", "receipt", "policy") if m[key]}
    for photo in photos:
        original = unicodedata.normalize("NFKC", photo.get("text", "") or "")
        private_values.update(match[1] for match in PRIVATE_LABEL.finditer(original))
        private_values.update(match[1] for match in PATIENT.finditer(original))
    result = []
    limit = min(1100, 18000 // max(1, len(photos)))
    for index, (photo, meta) in enumerate(zip(photos, metadata)):
        safe = dict(meta)
        for key in ("patient", "encounter", "document", "receipt", "policy"):
            safe[key] = alias("P" if key == "patient" else "ID", meta[key])
        # Metadata title may share a line with an unlabelled name or ID. The model
        # needs the clinical body, not arbitrary header text or policy prose.
        safe.pop("title", None)
        safe.pop("clinical_body", None)
        safe.pop("continuation_body", None)
        safe["pdf"] = alias("PDF", meta["pdf"])
        safe = {key: value for key, value in safe.items() if value is not None and value != "" and value is not False}
        text = PRIVATE_LABEL.sub("[已隐去]", unicodedata.normalize("NFKC", photo.get("text", "") or ""))
        for value in sorted(private_values, key=len, reverse=True):
            text = text.replace(value, "[已隐去]")
        text = codex_ai.filtered_source(text, "")
        body = "" if meta["kind"] == "policy" else text[:limit]
        result.append({"page_index": index, "metadata": safe, "source": body})
    return {"pages": result}


def _validate(proposal, metadata):
    groups = proposal.get("groups") if isinstance(proposal, dict) else None
    if not isinstance(groups, list) or not groups:
        return None
    seen, documents, visits, reviews = [], [], [], []
    for group in groups:
        if not isinstance(group, dict):
            return None
        pages, kind, visit = group.get("pages"), group.get("kind"), group.get("visit")
        if not isinstance(pages, list) or not pages or any(type(i) is not int or i < 0 or i >= len(metadata) for i in pages):
            return None
        if kind not in KINDS or type(group.get("review")) is not bool or (visit is not None and (type(visit) is not int or visit < 1)):
            return None
        items = [metadata[i] for i in pages]
        observed = {m["kind"] for m in items} - {"other"}
        if not _document_ok(items) or (observed and observed != {kind}) or (not observed and kind != "other"):
            return None
        if visit is not None and _document_visit(items) is None:
            return None
        seen.extend(pages)
        documents.append(pages)
        visits.append(visit)
        reviews.append(group["review"])
    if sorted(seen) != list(range(len(metadata))):
        return None
    placement = {i: group for group, indices in enumerate(documents) for i in indices}
    for i, meta in enumerate(metadata):
        if meta.get("pdf_context") and meta["pdf_date"] and placement[i - 1] != placement[i]:
            return None
    for visit in {v for v in visits if v is not None}:
        summaries = [_document_visit([metadata[i] for i in pages]) for pages, v in zip(documents, visits) if v == visit]
        if not _visit_ok(summaries):
            return None
    return documents, visits, reviews


def organize(photos, *, use_ai, policy_hint=False):
    """Return ordered original-document suggestions, with batch-local visit IDs.

    `review` is a deterministic user-facing reason, never model-authored prose.
    Missing anchors prevent automatic visit grouping but do not discard any page.
    """
    photos = sorted(photos, key=lambda photo: photo["position"])
    if not photos:
        return []
    metadata = [_metadata(photo, policy_hint) for photo in photos]
    _mark_pdf_continuations(metadata)
    documents = _local_documents(metadata)
    visits = _local_visits(documents, metadata)
    reviews, failed = [False] * len(documents), False
    if use_ai:
        data = _ai_data(photos, metadata)
        checked = _validate(codex_ai.structured(data, SCHEMA, INSTRUCTIONS), metadata) if data else None
        if checked:
            documents, visits, reviews = checked
        else:
            failed = True
    output = []
    visit_ids = {}
    for indices, visit, review in sorted(zip(documents, visits, reviews), key=lambda item: min(item[0])):
        items = [metadata[i] for i in indices]
        kind = next((m["kind"] for m in items if m["kind"] != "other"), "other")
        dates = {m["date"] for m in items if m["date"]}
        day = next(iter(dates)) if len(dates) == 1 and not any(m["ambiguous_date"] for m in items) else ""
        reason = ""
        if kind == "policy":
            visit = None
            if not any(m["policy"] for m in items) or any(m["ambiguous"] for m in items):
                reason = "保单编号或原件分页关系不明确，请核对。"
        elif visit is None:
            reason = REVIEW_MISSING
        if any(m["ambiguous_date"] for m in items):
            reason = REVIEW_DATES
        elif not day and kind not in {"policy", "receipt"} and any(m["pdf"] for m in items):
            reason = REVIEW_UNDATED
        if review or failed:
            reason = reason or REVIEW_AI
        if kind == "other":
            reason = reason or REVIEW_DOCUMENT
        if visit is not None:
            visit_ids.setdefault(visit, len(visit_ids) + 1)
            visit = visit_ids[visit]
        ordered = (sorted(indices) if all(m["pdf"] for m in items) and _compatible(items, ("pdf",))
                   else sorted(indices, key=lambda i: (metadata[i]["page"] or 1, photos[i]["position"])))
        output.append({"photos": [photos[i] for i in ordered], "kind": kind, "visit": visit, "review": reason, "date": day})
    return output
