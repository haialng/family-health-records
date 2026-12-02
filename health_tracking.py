"""Extract reviewable values and follow-up dates from labeled report text."""
import calendar
import re
import unicodedata
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256

from recognition import DATE_PATTERN


NUMBER = r"[+-]?(?:\d{1,10}(?:\.\d{1,8})?|\.\d{1,8})"
UNIT = r"[a-zA-Zμ×°%‰/·^*0-9-]{1,24}"
LAB_UNITS = {
    "%", "‰", "mmol/L", "μmol/L", "umol/L", "mol/L", "nmol/L", "pmol/L",
    "mg/dL", "mg/L", "g/L", "ng/L", "ng/mL", "pg/mL", "IU/L", "mIU/L", "U/L",
    "μIU/mL", "uIU/mL", "mL/min", "fL", "pg", "s", "mmHg",
}
MEASUREMENT_NAME = r"[^|\r\n]{1,40}"
COUNT_UNIT = r"(?:[xX×*]\s*)?10(?:\^|\*\*)?(?:9|12)/[lL]"
UNIT_SPELLINGS = LAB_UNITS | {unit[:-1] + "l" for unit in LAB_UNITS if unit.endswith("L")}
KNOWN_UNIT = "|".join(re.escape(unit) for unit in sorted(UNIT_SPELLINGS, key=len, reverse=True))
REFERENCE = rf"(?:[<≤>≥]=?\s*)?{NUMBER}(?:\s*[-–—~～至]\s*{NUMBER})?"
LAB_ROW = re.compile(
    rf"^(?:\d{{1,3}}[.、]?\s+)?(?P<name>[\u3400-\u9fffA-Za-z][^:：]{{0,37}}?)"
    rf"(?:\s*[:：=]\s*|\s+)(?P<value>{NUMBER})\s*[↑↓*]?\s*"
    rf"(?:{REFERENCE}\s+)?(?P<unit>{COUNT_UNIT}|{KNOWN_UNIT})(?![A-Za-zμ%/])"
)
FOLLOWUP = r"复查|复诊|复检|随访|复測|复测"
ACTION = rf"(?:{FOLLOWUP})"
FOLLOWUP_LABEL = rf"(?:{FOLLOWUP})(?:时间|日期|安排|建议|计划)"
UNSURE = re.compile(r"视情况|酌情|择期|必要时|不适时|如有|若有|如果|或|无需|不用|不再|暂不|已完成|上次|既往|待定|待排|术后|出院后|服药|停药|疗程")
INTERVAL = r"(?P<count>[0-9]{1,3}|[一二两三四五六七八九十]{1,3})\s*(?P<unit>个?月|周|星期|天|日|年)(?:\s*以?后)?"
TIME_PATTERN = re.compile(r"(?<!\d)([01]?\d|2[0-3])\s*(?:[:：]\s*([0-5]\d)(?!\d)|[时点](?:\s*([0-5]?\d)分)?)")
LAB_CODES = r"GLU|FPG|FBG|HBA1C|TG|TC|CHOL|LDL-C|HDL-C|ALT|AST|CREA|CRE|UA|WBC|RBC|HGB|PLT|EGFR"
ABNORMAL_RESULT = (
    rf"(?:(?P<value>{NUMBER})\s+)?(?P<ref>{REFERENCE})\s*(?P<unit>{COUNT_UNIT}|{KNOWN_UNIT})"
    rf"\s*(?P<flag>[↑↓])"
)
ABNORMAL_FRAGMENT = re.compile(ABNORMAL_RESULT)
REPORT_TEST_NAME = r"[\u3400-\u9fffA-Za-z\u0370-\u03ff][\u3400-\u9fffA-Za-z0-9\u0370-\u03ff() /+\-]{0,39}?"
ABNORMAL_TABLE_ROW = re.compile(rf"(?P<name>{REPORT_TEST_NAME})\s+{ABNORMAL_RESULT}")
ABNORMAL_SUMMARY = re.compile(
    rf"^\s*(?:\d{{1,3}}[.、]\s*)?(?P<name>{REPORT_TEST_NAME})(?:结果|值)?\s*"
    rf"(?P<flag>偏高|升高|增高|偏低|降低)\s*\(\s*(?P<value>{NUMBER})\s*"
    rf"(?P<unit>{COUNT_UNIT}|{KNOWN_UNIT})\s*\)\s*\(\s*参考(?:范围|值)\s*[:：]?\s*"
    rf"(?P<ref>{REFERENCE})\s*(?:(?P<ref_unit>{COUNT_UNIT}|{KNOWN_UNIT})\s*)?\)"
)


def display_measurements(text):
    return [tuple(part.strip() for part in line.split("|")) for line in text.splitlines() if line.strip()]


def normalize_unit(unit):
    """Normalize equivalent symbols without converting values or scale prefixes."""
    unit = unicodedata.normalize("NFKC", unit).strip()
    concentration = re.fullmatch(r"(?:[xX×*]\s*)?10(?:\^|\*\*)?(9|12)/[lL]", unit)
    if concentration:
        return f"×10^{concentration[1]}/L"
    if unit.endswith("l") and unit[:-1] + "L" in LAB_UNITS:
        unit = unit[:-1] + "L"
    aliases = {"umol/L": "μmol/L", "uIU/mL": "μIU/mL"}
    unit = aliases.get(unit, unit)
    return unit


def clean_measurements(text):
    lines = display_measurements(unicodedata.normalize("NFKC", text))
    if len(lines) > 30:
        raise ValueError("一份报告最多填写 30 项指标。")
    entries = []
    for row in lines:
        if len(row) != 3 or not re.fullmatch(MEASUREMENT_NAME, row[0]) or not re.fullmatch(NUMBER, row[1]) or not row[2] or len(row[2]) > 24:
            raise ValueError("指标每行填写「项目 | 数值 | 单位」，例如「空腹血糖 | 5.6 | mmol/L」。")
        row = (row[0], row[1], normalize_unit(row[2]))
        if row not in entries:
            entries.append(row)
    return "\n".join(" | ".join(row) for row in entries)


def extract_measurements(text):
    entries = []
    for line in unicodedata.normalize("NFKC", text).splitlines():
        match = LAB_ROW.match(line.strip())
        if not match:
            continue
        name, value, unit = (match[key].strip() for key in ("name", "value", "unit"))
        unit = normalize_unit(unit)
        if unit not in LAB_UNITS and not re.fullmatch(r"×10\^(?:9|12)/L", unit):
            continue
        if re.search(r"参考|范围|质控|上次|既往|\s[+-]?\d+(?:\.\d+)?(?=\s|$|[-–~])", name):
            continue
        entry = f"{measurement_name(name)} | {value} | {unit}"
        if entry not in entries:
            entries.append(entry)
    return "\n".join(entries[:30])


def measurement_name(name):
    """Keep the test name; ignore a known code printed as an extra table column."""
    return re.sub(rf"(?<=[\u3400-\u9fff])\s+(?:{LAB_CODES})$", "", name, flags=re.I)


def describe_abnormal_findings(text, findings, *, flag_unmatched=False):
    """Restore a test name only when the same report identifies its flagged result."""
    if not findings:
        return ""
    source = unicodedata.normalize("NFKC", text).splitlines()
    source_lines = Counter(line.strip() for line in source)
    candidates = set()
    for line in source:
        row = ABNORMAL_TABLE_ROW.fullmatch(line.strip())
        if row and row["value"]:
            candidates.add((measurement_name(row["name"].strip()), row["value"], row["ref"], row["unit"], row["flag"]))
        for clause in re.split(r"[。；;:]", line):
            note = ABNORMAL_SUMMARY.match(clause)
            if note and (not note["ref_unit"] or normalize_unit(note["unit"]) == normalize_unit(note["ref_unit"])):
                flag = "↓" if note["flag"] in ("偏低", "降低") else "↑"
                candidates.add((note["name"].strip(), note["value"], note["ref"], note["unit"], flag))

    def reference_key(value):
        return re.sub(r"\s+", "", value).replace("<=", "≤").replace(">=", "≥")

    output = []
    for line in findings.splitlines():
        normalized = unicodedata.normalize("NFKC", line).strip()
        fragment = ABNORMAL_FRAGMENT.fullmatch(normalized)
        if fragment:
            reference_only = not fragment["value"] and not re.fullmatch(NUMBER, fragment["ref"])
            proven = bool(fragment["value"]) or reference_only and source_lines[normalized] == 1
            matches = {(name, value, ref, unit, flag) for name, value, ref, unit, flag in candidates
                       if proven and flag == fragment["flag"] and normalize_unit(unit) == normalize_unit(fragment["unit"])
                       and reference_key(ref) == reference_key(fragment["ref"])
                       and (fragment["value"] is None or value == fragment["value"])}
            if len(matches) == 1:
                name, value, ref, unit, flag = matches.pop()
                line = f"{name} {value} {unit} {flag}（参考值 {ref} {unit}）"
            elif flag_unmatched:
                label = "项目和实测值待核对" if reference_only else "项目待核对"
                line = f"{label}（原文：{line}）"
        elif flag_unmatched and re.match(r"^\s*[<≤>≥+-]?\d", line) and re.search(r"[↑↓]", line):
            line = f"项目待核对（原文：{line}）"
        output.append(line)
    return "\n".join(dict.fromkeys(output))


def count_interval(value):
    if value.isdigit():
        return int(value)
    digits = "零一二三四五六七八九"
    value = value.replace("两", "二")
    if value in digits:
        return digits.index(value)
    first, middle, last = value.partition("十")
    if middle and len(first) <= 1 and len(last) <= 1:
        return (digits.index(first) if first else 1) * 10 + (digits.index(last) if last else 0)
    return 0


def shift_date(day, interval):
    count = count_interval(interval["count"])
    if not 1 <= count <= 365:
        return None
    unit = interval["unit"]
    if unit in {"天", "日", "周", "星期"}:
        return day + timedelta(days=count * (7 if unit in {"周", "星期"} else 1))
    months = day.year * 12 + day.month - 1 + count * (12 if unit == "年" else 1)
    year, zero_month = divmod(months, 12)
    month = zero_month + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def followup_suggestion(text, base_date="", *, known_followup=False):
    """Suggest only explicit dates or a single clear interval tied to a document date."""
    options = {}
    for clause in re.split(r"[。；;！!？?\n]+", unicodedata.normalize("NFKC", text)):
        clause = clause.strip()
        if len(clause) > 180 or UNSURE.search(clause):
            continue
        label = re.match(rf"^(?:{FOLLOWUP_LABEL}|{ACTION})\s*:\s*", clause)
        if not label and not known_followup and not re.search(ACTION, clause):
            continue
        content = clause[label.end():] if label else clause
        absolute = list(DATE_PATTERN.finditer(content))
        interval = [match for match in re.finditer(INTERVAL, content)
                    if not any(match.start() < stamp.end() and match.end() > stamp.start() for stamp in absolute)]
        selected = None
        relative = False
        try:
            if len(absolute) == 1 and not interval:
                match = absolute[0]
                before, after = content[:match.start()], content[match.end():]
                if label or known_followup or re.search(rf"{ACTION}(?:时间|日期)?\s*[:在于]?\s*$", before) or re.match(
                    rf"^\s*(?:上午|下午|晚上)?\s*(?:{TIME_PATTERN.pattern})?\s*(?:左右)?\s*(?:来|到院|回院)?\s*{ACTION}", after
                ):
                    selected = date(*(int(part) for part in match.groups()))
                clock_text = after
            elif len(interval) == 1 and not absolute and base_date:
                match = interval[0]
                before, after = content[:match.start()], content[match.end():]
                if re.search(r"(?:[-–~～至到]|每|约)\s*$", before) or re.search(r"(?:以内|之内|内|至少|最多|左右)", content):
                    continue
                if label or known_followup or re.search(rf"^\s*(?:到院|回院|门诊|来院)?\s*{ACTION}", after) or re.search(rf"{ACTION}\s*[:在于]?\s*$", before):
                    selected = shift_date(date.fromisoformat(base_date), match)
                    relative = True
                clock_text = after
        except (ValueError, OverflowError):
            continue
        if selected:
            clocks = list(TIME_PATTERN.finditer(clock_text))
            if len(clocks) > 1:
                return None
            clock = ""
            if clocks:
                match = clocks[0]
                hour = int(match[1])
                daypart = clock_text[:match.start()]
                if re.search(r"下午|晚上", daypart) and hour < 12:
                    hour += 12
                elif "凌晨" in daypart and hour == 12:
                    hour = 0
                clock = f"{hour:02d}:{int(match[2] or match[3] or 0):02d}"
            options.setdefault(selected.isoformat(), []).append((clock, clause, relative))
    if len(options) != 1:
        return None
    day, entries = next(iter(options.items()))
    times = {entry[0] for entry in entries if entry[0]}
    if len(times) > 1:
        return None
    return {"date": day, "time": next(iter(times), ""), "quote": entries[0][1], "relative": entries[0][2]}


def followup_excerpt(text):
    lines = []
    for clause in re.split(r"[。；;！!？?\n]+", unicodedata.normalize("NFKC", text)):
        clause = clause.strip()
        if not 0 < len(clause) <= 160 or re.search(r"无需|不用|不再|暂不|已完成|上次|既往", clause):
            continue
        if re.match(rf"^{FOLLOWUP_LABEL}\s*:", clause) or (
            re.search(ACTION, clause) and (DATE_PATTERN.search(clause) or re.search(INTERVAL, clause))
        ):
            lines.append(clause)
    return "\n".join(dict.fromkeys(lines[:3]))


def reminder_calendar(doc, timestamp, timezone_local):
    doc = dict(doc)
    local = datetime.combine(date.fromisoformat(doc["reminder_at"][:10]),
                             time.fromisoformat(doc["reminder_at"][11:]), timezone_local)
    stamp = lambda value: value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    uid = sha256(f"{doc['id']}:{doc['created_at']}".encode()).hexdigest()[:32]
    person = doc.get("member_name") or doc.get("member") or ""
    hospital = doc.get("hospital") or ""
    subject = " · ".join(value for value in (person, hospital, "复查提醒") if value)
    description = "\n".join(value for value in (
        "复查日期 " + doc["followup_date"] if doc.get("followup_date") else "",
        doc.get("department") or "", doc.get("followup") or "",
    ) if value)

    def calendar_text(value):
        return str(value).replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")

    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Family Health Archive//Follow-up//ZH",
        "BEGIN:VEVENT", f"UID:{uid}@family-health", f"DTSTAMP:{stamp(timestamp)}",
        f"DTSTART:{stamp(local)}", f"SUMMARY:{calendar_text(subject)}", "CLASS:PRIVATE",
        f"DESCRIPTION:{calendar_text(description or subject)}",
        "BEGIN:VALARM", "TRIGGER:PT0M", "ACTION:DISPLAY", f"DESCRIPTION:{calendar_text(subject)}",
        "END:VALARM", "END:VEVENT", "END:VCALENDAR",
    ]
    folded = []
    for line in lines:
        segment = ""
        size = 0
        for char in line:
            width = len(char.encode("utf-8"))
            if size + width > 75:
                folded.append(segment)
                segment, size = " ", 1
            segment += char
            size += width
        folded.append(segment)
    return "\r\n".join([*folded, ""])
