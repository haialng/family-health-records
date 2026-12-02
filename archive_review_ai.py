"""Review documents with Codex and validate proposed fields against each source."""

import re
import unicodedata
from collections import Counter
from copy import deepcopy
from decimal import Decimal

import codex_ai
from ai_providers.privacy import normalize_source
from ai_providers.prompts import get_prompt
from health_tracking import ABNORMAL_SUMMARY, NUMBER, normalize_unit
from recognition import AI_AMOUNT_LABELS, RECEIPT_LABEL_CHARS, checkup_site, extract_dates, money_label, money_to_fen


FIELDS = (
    "hospital", "doc_date", "department", "exams", "findings", "diagnosis",
    "treatment", "followup", "gross", "insurance", "personal",
)
ABNORMAL_FIELDS = ("name", "value", "unit", "reference", "flag", "evidence")
STATUSES = ("found", "none_visible", "uncertain")
DATE_LABEL = re.compile(r"(?:就诊|体检|检查|检验|化验|采样|标本采集|报告|出具|入院|出院|开方|处方|"
                        r"结算|支付|缴费|收费|开票|交易|打印)(?:日期|时间)")
DEPARTMENT_LABEL = re.compile(r"(?:就诊科室|门诊科室|送检科室|科室|科别)\s*:")
INSTITUTION_LABEL = re.compile(r"(?:体检机构(?:名称)?|体检单位|医院(?:名称)?|医疗机构(?:名称)?|"
                               r"开票单位|收费单位)\s*:")
INSTITUTION_END = re.compile(r"(?:医院|卫生院|卫生服务中心|门诊部|保健院|诊所|分院|"
                             r"体检中心|健康体检|健康管理中心|体检部)$")
COMPARISON = r"[<>]=?|[≤≥]"
RESULT_NUMBER = rf"(?:{COMPARISON}\s*)?{NUMBER}"
THRESHOLD = re.compile(rf"(?P<op>{COMPARISON})\s*(?P<limit>{NUMBER})")
INTERVAL = re.compile(rf"(?P<lo>{NUMBER})\s*(?:--|[–—~至-])\s*(?P<hi>{NUMBER})")
RESULT_LABEL = re.compile(r"^(?:实测(?:值|结果)?|测定值|检测结果|结果|数值)\s*[:=]?\s*")
REFERENCE_LABEL = r"参考(?:范围|区间|值|上限|下限)"
SPACE_SEPARATOR = re.compile(r"^[\s:|,;/()\[\]]+")
FLAG = re.compile(r"[↑↓]|(?:偏高|升高|增高|偏低|降低)|(?<![A-Za-z])(?:H|L)(?![A-Za-z])")
QUALITATIVE_FINDING = re.compile(
    r"异常|阳性|结节|囊肿|息肉|积液|钙化|增生|占位|狭窄|扩张|斑块|低回声|高回声|"
    r"增厚|病变|脂肪肝|脂肪浸润|结石|缺损|反流|不整齐|不规则|肥厚|肿大|增大|骨质疏松|不全|异常波"
)
QUALITATIVE_UNCERTAIN = re.compile(r"未见|未提示|阴性|无明显|未发现|无异常|未检出|未提示|"
                                  r"排除|不能排除|待排|疑似|可能|考虑|建议|必要时|家族史|既往|[?？]")
NONCURRENT_CONTEXT = re.compile(r"既往|上次|家族史|历史结果|对照病例|示例|如果|假如")
EXTRA_AMOUNT_LABELS = {
    "gross": ("交易金额", "缴费金额", "合计金额", "金额合计"),
    "insurance": ("医保支付金额", "医保统筹支付金额", "医保统筹支付", "医保报销"),
    "personal": ("实付金额", "付款金额", "支付金额"),
}


def object_schema(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


STRING = {"type": "string"}
RESULT_SCHEMA = object_schema({
    "documents": {
        "type": "array",
        "items": object_schema({
            "id": {"type": "integer"},
            "fields": object_schema({key: {"type": "array", "items": STRING, "maxItems": 5} for key in FIELDS}),
            "abnormal_status": {"type": "string", "enum": list(STATUSES)},
            "abnormal_items": {"type": "array", "items": object_schema(dict.fromkeys(ABNORMAL_FIELDS, STRING))},
            "unresolved_excerpts": {"type": "array", "items": STRING, "maxItems": 10},
        }),
    },
})




def compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def source_quote(value, source, limit, *, current_result=False):
    if not isinstance(value, str) or len(value) > limit or not value.strip():
        return ""
    value = normalize_source(value.strip())
    # Locate the actual filtered text and keep its punctuation and spacing.
    terms = value.split()
    if not terms:
        return ""
    pattern = r"\s*".join(re.sub(r"\\\?|？", "[?？]", re.escape(term)) for term in terms)
    for found in re.finditer(pattern, source):
        if current_result:
            previous = re.split(r"[\n。;]", source[max(0, found.start() - 80):found.start()])[-1]
            if NONCURRENT_CONTEXT.search(previous) or (previous and re.match(r"\w", previous[-1])):
                continue
        suffix = re.match(r"[ \t]*[?？]", source[found.end():])
        return found[0] + (suffix[0] if suffix else "")
    return ""


def labeled_value(quote, pattern):
    match = pattern.search(quote)
    if not match:
        return ""
    return re.split(r"[\n|;]|\s+(?=[\u3400-\u9fff]{2,12}\s*:)", quote[match.end():].strip(), maxsplit=1)[0].strip()


def labeled_amounts(text, labels):
    amounts = {}
    for line in text.translate(RECEIPT_LABEL_CHARS).splitlines():
        for label in labels:
            for match in re.finditer(rf"(?<!\w){re.escape(label)}", line):
                amount = money_label([line[match.start():]], (label,))
                if amount:
                    amounts.setdefault(money_to_fen(amount), amount)
    return amounts


def field_value(field, quotes, source, kind):
    if field in AI_AMOUNT_LABELS:
        if kind != "receipt":
            return ""
        labels = (*AI_AMOUNT_LABELS[field], *EXTRA_AMOUNT_LABELS[field])
        quoted = labeled_amounts("\n".join(quotes), labels)
        source_amounts = labeled_amounts(source, labels)
        return next(iter(quoted.values())) if len(quoted) == 1 and quoted.keys() == source_amounts.keys() else ""
    if field == "doc_date":
        dates = {day for quote in quotes if (label := DATE_LABEL.search(quote))
                 for day in extract_dates(quote[label.end():])}
        return next(iter(dates)) if len(dates) == 1 else ""
    if field in {"hospital", "department"}:
        entries = set()
        for quote in quotes:
            if field == "department":
                value = labeled_value(quote, DEPARTMENT_LABEL)
            else:
                value = labeled_value(quote, INSTITUTION_LABEL)
                if not value:
                    site = checkup_site(source) if kind == "checkup" else ""
                    if (site and compact(site) == compact(quote)) or INSTITUTION_END.search(quote):
                        value = quote
            if 2 <= len(value) <= 100 and "\n" not in value:
                entries.add(value)
        return next(iter(entries)) if len(entries) == 1 else ""
    combined = []
    for quote in quotes:
        if len("\n".join([*combined, quote])) > 1500:
            continue
        combined.append(quote)
    return "\n".join(combined)


def range_flag(value, reference):
    if not re.fullmatch(NUMBER, value):
        return ""
    actual = Decimal(value)
    if threshold := THRESHOLD.fullmatch(reference):
        limit = Decimal(threshold["limit"])
        op = threshold["op"]
        if (op == "<" and actual >= limit) or (op in {"<=", "≤"} and actual > limit):
            return "↑"
        if (op == ">" and actual <= limit) or (op in {">=", "≥"} and actual < limit):
            return "↓"
    if interval := INTERVAL.fullmatch(reference):
        low, high = Decimal(interval["lo"]), Decimal(interval["hi"])
        if low <= high:
            if actual < low:
                return "↓"
            if actual > high:
                return "↑"
    return ""


def marker_direction(marker):
    return "↓" if marker in {"↓", "L", "偏低", "降低"} else "↑"


def result_tail(evidence, name):
    row = re.sub(r"^(?:检查|检验)?项目\s*:\s*", "", evidence.strip())
    name_pattern = r"\s*".join(map(re.escape, name.split()))
    match = re.match(rf"(?:\d{{1,3}}[.、]\s*|\d{{1,3}}\s+)?{name_pattern}(?=[\s:|,(]|$)", row)
    if not match:
        return ""
    return SPACE_SEPARATOR.sub("", row[match.end():]).strip()


def validate_summary(item):
    for clause in re.split(r"[。;:]", item["evidence"]):
        note = ABNORMAL_SUMMARY.match(clause)
        if not note:
            continue
        if all(compact(item[key]) == compact(note[part]) for key, part in
               (("name", "name"), ("value", "value"), ("unit", "unit"), ("reference", "ref"))):
            if note["ref_unit"] and normalize_unit(note["ref_unit"]) != normalize_unit(note["unit"]):
                return ""
            return marker_direction(note["flag"])
    return ""


def remove_token(text, token, *, numeric=False):
    if not token:
        return text
    pattern = r"\s*".join(map(re.escape, token.split()))
    if numeric:
        pattern = rf"(?<![\d.]){pattern}(?![\d.])"
    return re.subn(pattern, "", text, count=1)[0] if re.search(pattern, text) else None


def validate_numeric(item):
    if direction := validate_summary(item):
        return direction
    tail = result_tail(item["evidence"], item["name"])
    result_label = RESULT_LABEL.match(tail)
    if result_label:
        tail = tail[result_label.end():]
    leading_marker = FLAG.match(tail)
    if leading_marker:
        tail = tail[leading_marker.end():].lstrip()
    actual = re.match(rf"(?P<value>{RESULT_NUMBER})(?![\d.])", tail)
    if not actual or compact(actual["value"]) != compact(item["value"]):
        return ""
    if not result_label and not re.fullmatch(NUMBER, actual["value"]):
        return ""
    rest = tail[actual.end():]
    reference = item["reference"]
    if reference and not (THRESHOLD.fullmatch(reference) or INTERVAL.fullmatch(reference)):
        if not re.fullmatch(NUMBER, reference):
            return ""
        labeled = re.search(rf"{REFERENCE_LABEL}\s*[:=]?\s*{re.escape(reference)}(?![\d.])", rest)
        if not labeled:
            return ""
        rest = rest[:labeled.start()] + rest[labeled.end():]
    else:
        rest = remove_token(rest, reference, numeric=True)
    if rest is None:
        return ""
    rest = remove_token(rest, item["unit"])
    if rest is None:
        return ""
    # Some reports print the identical unit after both the value and its range.
    if item["unit"]:
        without_unit = remove_token(rest, item["unit"])
        if without_unit is not None:
            rest = without_unit
    markers = {marker_direction(match[0]) for match in FLAG.finditer(rest)}
    if leading_marker:
        markers.add(marker_direction(leading_marker[0]))
    leftover = FLAG.sub("", rest)
    leftover = re.sub(rf"{REFERENCE_LABEL}|单位|异常标志|标志", "", leftover)
    if re.sub(r"[\s:|,;/()\[\]]", "", leftover) or len(markers) > 1:
        return ""
    return next(iter(markers)) if markers else range_flag(item["value"], item["reference"])


def validate_abnormal(item, source):
    if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ABNORMAL_FIELDS):
        return None
    item = {key: unicodedata.normalize("NFKC", item[key].strip()) for key in ABNORMAL_FIELDS}
    item["evidence"] = source_quote(item["evidence"], source, 420, current_result=True)
    if not item["evidence"] or item["evidence"].count("\n") > 1:
        return None
    name, value, unit, reference, flag = (item[key] for key in ABNORMAL_FIELDS[:-1])
    if not re.fullmatch(r"[\w][\w ()/·+?γ-]{0,59}", name) or not re.search(r"[^\W\d_]", name) or not value:
        return None
    if name in {"结果", "检查", "项目", "检查项目", "检查结果", "检验结果", "异常结果", "异常检查结果"}:
        return None
    if flag in {"↑", "↓"} and re.fullmatch(RESULT_NUMBER, value):
        if len(unit) <= 24 and len(reference) <= 50 and validate_numeric(item) == flag:
            return item
        return None
    if flag in {"阳性", "异常"} and not unit and not reference and len(value) <= 240:
        tail = RESULT_LABEL.sub("", result_tail(item["evidence"], name))
        if (compact(tail).startswith(compact(value)) and not QUALITATIVE_UNCERTAIN.search(tail)
                and ((flag == "阳性" and "阳性" in value) or
                     (flag == "异常" and QUALITATIVE_FINDING.search(value)))):
            return item
    return None


def format_abnormal(item):
    measured = " ".join(filter(None, [item["name"], item["value"], item["unit"]]))
    if item["flag"] in {"↑", "↓"}:
        measured += " " + item["flag"]
    if item["reference"]:
        reference = " ".join(filter(None, [item["reference"], item["unit"]]))
        measured += f"（参考值 {reference}）"
    return measured


def validate_document(answer, source, kind):
    if not isinstance(answer.get("fields"), dict) or not isinstance(answer.get("abnormal_items"), list):
        return None
    status = answer.get("abnormal_status")
    if status not in STATUSES:
        return None
    reviewed = {"reviewed": True, "proof": {}}
    proposed_any = bool(answer["abnormal_items"])
    for field in FIELDS:
        proposed = answer["fields"].get(field)
        if not isinstance(proposed, list):
            return None
        proposed_any = proposed_any or bool(proposed)
        quotes = list(dict.fromkeys(quote for value in proposed[:5] if
                                    (quote := source_quote(value, source, 1000))))
        if value := field_value(field, quotes, source, kind):
            reviewed[field] = value
            reviewed["proof"][field] = quotes
    proposed = answer["abnormal_items"]
    items = {}
    for proposal in proposed:
        if verified := validate_abnormal(proposal, source):
            items.setdefault(format_abnormal(verified), verified)
        else:
            status = "uncertain"
    if proposed_any and not reviewed["proof"] and not items:
        return None
    if status == "found" and not items:
        status = "uncertain"
    unresolved = answer.get("unresolved_excerpts", [])
    if isinstance(unresolved, list):
        excerpts = list(dict.fromkeys(quote for value in unresolved[:10]
                                     if (quote := source_quote(value, source, 180))))
        if excerpts:
            reviewed["unresolved_excerpts"] = excerpts
            status = "uncertain"
    if status == "none_visible" and not items and re.search(r"\d[^\n]{0,30}[↑↓]", source):
        status = "uncertain"
    if items and status == "none_visible":
        status = "found"
    reviewed.update(abnormal_items=list(items.values()), abnormal_findings="\n".join(items),
                    abnormal_status=status)
    return reviewed


def review_documents(documents, *, timeout=220, focused=False):
    """Return source-validated reviews, indexed by the input document ID."""
    inputs = {}
    for document in documents:
        source = codex_ai.filtered_source(document["text"], document.get("patient_hint", ""))
        if source:
            inputs[document["id"]] = {"id": document["id"], "kind": document["kind"], "source": source}
    if not inputs:
        return {}
    schema = RESULT_SCHEMA
    instructions = get_prompt("archive_review_focused" if focused else "archive_review")
    if focused:
        schema = deepcopy(RESULT_SCHEMA)
        item = schema["properties"]["documents"]["items"]
        item["properties"]["reading_evidence"] = STRING
        item["required"].append("reading_evidence")
    response = codex_ai.structured({"documents": list(inputs.values())}, schema, instructions, timeout)
    answers = response.get("documents") if isinstance(response, dict) else None
    if not isinstance(answers, list):
        return {}
    identifiers = Counter(item["id"] for item in answers
                          if isinstance(item, dict) and type(item.get("id")) is int)
    verified = {}
    for answer in answers:
        if not isinstance(answer, dict):
            continue
        identifier = answer.get("id")
        if type(identifier) is not int or identifier not in inputs or identifiers[identifier] != 1:
            continue
        original = inputs[identifier]
        review = validate_document(answer, original["source"], original["kind"])
        if focused:
            witness = source_quote(answer.get("reading_evidence"), original["source"], 180)
            if witness and review is None and answer.get("abnormal_status") in STATUSES:
                fallback = {"fields": {field: [] for field in FIELDS},
                            "abnormal_items": [], "abnormal_status": "uncertain"}
                review = validate_document(fallback, original["source"], original["kind"])
            if witness and review:
                review["proof"]["review_reading"] = [witness]
        if review:
            verified[identifier] = review
    return verified
