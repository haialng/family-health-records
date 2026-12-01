"""Convert labels read from photos into editable suggestions."""
import re
import unicodedata
from datetime import date
from decimal import Decimal

from codex_ai import extract
from ai_providers.privacy import normalize_source


TYPES = {"record": "病历", "prescription": "处方", "checkup": "体检或检查报告", "receipt": "缴费单", "other": "其他"}
CHECKUP_TITLE = re.compile(r"体\s*检\s*(?:报告(?:书)?|结果)|健康检查报告")
CHECKUP_SITE_LABEL = r"(?:体检机构(?:名称)?|体检单位|体检中心名称)"
CHECKUP_SITE_NAME = r"[\u3400-\u9fffA-Za-z0-9·（）()\- ]{2,70}"
CHECKUP_SITE_END = r"(?:健康体检|健康管理中心|体检中心|体检部|健康|医院|保健院|卫生院|门诊部|诊所|分院|医学检验所)"
DATE_PATTERN = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})(?:日)?(?!\d)")
MONEY_PATTERN = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+|\d{1,10})(?:\.\d{1,2})?(?![\d.,])")
RECEIPT_TITLE = re.compile(r"收费票据|医疗.{0,25}票据|缴费单|缴费凭证|收费单|结算单|医药费.{0,15}发票")
CLINICAL_PAGE_TITLE = re.compile(
    r"^(?:[\u3400-\u9fff（）()·]{2,45}医院)?(?:"
    r"(?:门诊|住院)?病历(?!号)|(?:门诊)?处方[笺单]|出院记录|"
    r"(?:临床检验|超声检查|病理检查|生化检验|检查|检验|影像|超声|病理|血常规|血细胞分析|生化|心电图)报告)"
)
RECEIPT_LABEL_CHARS = str.maketrans("費結單統籌療總額個險間繳憑據門時醫現戶賬", "费结单统筹疗总额个险间缴凭据门时医现户账")
PERSONAL_LABELS = ("个人支付合计", "个人支付总额", "个人负担金额", "个人负担总额",
                   "个人自付合计", "个人实付", "个人支付金额", "个人支付", "个人负担")
AI_AMOUNT_LABELS = {
    "gross": ("医疗费用总额", "医疗费总额", "费用总金额", "医疗总费用", "费用总额", "总费用",
              "费用合计", "本次费用", "应缴金额", "应收金额"),
    "insurance": ("医保基金支付", "统筹基金支付", "医保支付", "统筹支付", "医保基金承担"),
    "personal": PERSONAL_LABELS + ("个人自付", "患者实付"),
}


def money_to_fen(value):
    value = unicodedata.normalize("NFKC", value).strip().replace("¥", "").replace("元", "").strip()
    if not value:
        return None
    if not MONEY_PATTERN.fullmatch(value):
        raise ValueError("金额填数字，最多保留两位小数。")
    return int(Decimal(value.replace(",", "")) * 100)


def money_label(lines, labels):
    for label in labels:
        found = set()
        for line in lines:
            if label == "合计" and not re.match(r"^(?:人民币\s*)?合计", line):
                continue
            match = re.search(re.escape(label) + r"\s*(?:\(元\))?\s*[:：]?\s*[¥￥]?\s*(" + MONEY_PATTERN.pattern + ")", line)
            if match:
                found.add(match[1])
        if found:
            return found.pop() if len(found) == 1 else ""
    return ""


def extract_dates(line):
    for match in DATE_PATTERN.finditer(line):
        try:
            yield date(*(int(part) for part in match.groups())).isoformat()
        except ValueError:
            continue


def is_receipt_page(text):
    lines = [line.strip() for line in unicodedata.normalize("NFKC", text).translate(RECEIPT_LABEL_CHARS).splitlines()
             if line.strip()]
    heading = [re.sub(r"\s+", "", line) for line in lines[:12]]
    if any(CLINICAL_PAGE_TITLE.match(line) for line in heading):
        return False
    for compact in heading:
        if len(compact) <= 120 and RECEIPT_TITLE.search(compact):
            return True
    # Payment screenshots may have no printed receipt heading. Require both a
    # payment status and a labelled amount, rather than fee references alone.
    payment_status = any(re.search(r"支付成功|缴费成功|交易成功|付款成功|账单详情|交易详情", line) for line in lines[:12])
    labelled_amount = money_label(lines, ("实付金额", "支付金额", "付款金额", "缴费金额", "交易金额", "费用合计", "费用总额", "金额"))
    receipt_identity = any(re.search(r"电子票据号码|票据号码|发票号码|发票号|收费单号|缴费单号", line) for line in lines)
    return bool(labelled_amount and (payment_status or receipt_identity))


def receipt_personal(lines, gross, insurance):
    if total := money_label(lines, AI_AMOUNT_LABELS["personal"]):
        return total
    cash = money_to_fen(money_label(lines, ("现金支付金额", "现金支付", "现金实付")))
    account = money_to_fen(money_label(lines, ("个人账户支付金额", "个人账户支付", "个人账户支出")))
    if cash is None:
        return ""
    if gross and insurance:
        difference = money_to_fen(gross) - money_to_fen(insurance)
        if difference == cash + (account or 0):
            return f"{Decimal(difference) / 100:.2f}"
    return f"{Decimal(cash) / 100:.2f}" if account == 0 else ""


def outpatient_prefill(text):
    """Prefer fields written on the primary outpatient page over its attachments."""
    page = text.split("\n\n", 1)[0]
    if not re.search(r"门\s*诊\s*病\s*历", "\n".join(page.splitlines()[:8])):
        return {}
    fields = {}
    department = re.search(r"(?:科\s*别|科\s*室)\s*[:：]\s*([^\n]+?)(?=\s+[^\s:：]{1,12}\s*[:：]|$)", page, re.M)
    if department:
        fields["department"] = department[1].strip()[:100]
    for key, labels in (
        ("diagnosis", "初步诊断|门诊诊断|临床诊断"),
        ("treatment", "健康指导及处理意见|诊疗意见|处理意见"),
    ):
        header = re.search(rf"^[ \t]*(?:{labels})\s*[:：][ \t]*([^\n]*)", page, re.M)
        if not header:
            continue
        lines = [header[1].strip()]
        for line in page[header.end():].lstrip("\n").splitlines():
            line = line.strip()
            if not line or re.match(r"[^:：]{1,20}[:：]|就诊医嘱明细|第\s*\d+\s*页", line):
                break
            lines.append(line)
        value = re.sub(r"(?<=[\u3400-\u9fff])\n(?=[\u3400-\u9fff])", "", "\n".join(lines)).strip()
        if value:
            fields[key] = value[:1500]
    return fields


def suggest_clinical_details(text, kind):
    """Copy explicitly labeled phrases for review, preserving report wording."""
    labels = {
        "department": r"就诊科\s*室|门诊科\s*室|送检科\s*室|科\s*室",
        "exams": r"检查项目(?:名称)?|检查名称|检验项目|体检项目",
        "findings": r"检查结果|检查所见|检查描述|检验结果|影像所见|体检结论|超声提示|检查提示|影像提示|病理提示|病理所见|印象",
        "abnormal_findings": r"异常检查结果|异常结果|异常项目|异常提示|异常发现|阳性发现",
        "diagnosis": r"临床诊断|门诊诊断|出院诊断|初步诊断|影像诊断|病理诊断|诊断",
        "treatment": r"治疗方案|处理方案|处置方案|处理意见|处理|处置|治疗经过|治疗|用药建议|处方用药|药品名称|药品|用法用量|用法",
        "followup": r"复查建议|复诊建议|随访建议|复查安排|随访安排|随访计划|复查日期|复诊日期|随访日期|复检日期|复查|复诊|随访",
    }
    if kind == "receipt":
        return {}
    all_labels = "|".join(labels.values())
    boundaries = rf"(?:{all_labels}|姓名|患者姓名|性别|年龄|医师|医生|审核医师|报告医师|报告日期|检查日期|就诊日期|打印时间|备注|建议|主诉|现病史|既往史|查体)"
    header = re.compile(rf"(?P<label>{boundaries})[ \t]*[：:][ \t]*")
    sections = {key: [] for key in labels}
    current = None
    for line in text.splitlines():
        matches = list(header.finditer(line))
        if matches:
            for index, match in enumerate(matches):
                label = match["label"]
                current = next((key for key, pattern in labels.items() if re.fullmatch(pattern, label)), None)
                end = matches[index + 1].start() if index + 1 < len(matches) else len(line)
                value = line[match.end():end].strip()
                if current and value:
                    if label in {"药品名称", "药品", "用法用量", "用法"}:
                        value = f"{label} {value}"
                    sections[current].append(value)
                    if current == "department":
                        current = None
            continue
        value = line.strip()
        if current and value and not re.match(r"第\s*\d+\s*页|[^:：]{1,20}[：:]", value):
            sections[current].append(value)
            if current == "department":
                current = None
        elif value:
            current = None
        elif current and sections[current]:
            current = None
    fields = {}
    for key, pattern in labels.items():
        phrases = sections[key]
        if key == "department":
            values = {re.split(r"\s+(?=[\u3400-\u9fff]{1,12}\s*[：:])", phrase, maxsplit=1)[0] for phrase in phrases}
            fields[key] = next(iter(values))[:100] if len(values) == 1 else ""
        else:
            fields[key] = "\n".join(dict.fromkeys(phrases))[:1500]
    if kind == "checkup":
        abnormal = [line.strip() for line in text.splitlines()
                    if re.search(r"[↑↓]", line) and re.search(r"\d", line)
                    and not re.search(r"参考|范围|说明|表示|代表", line)]
        fields["abnormal_findings"] = "\n".join(dict.fromkeys(
            [*sections["abnormal_findings"], *abnormal]))[:1500]
    if kind == "record":
        fields.update(outpatient_prefill(text))
    followup_dates = set(extract_dates(fields["followup"]))
    if len(followup_dates) == 1:
        fields["followup_date"] = followup_dates.pop()
    return fields


def checkup_site(text):
    """Read a labeled institution or the issuer printed next to the report title."""
    lines = [line.strip() for line in normalize_source(text).splitlines() if line.strip()]
    labeled = {match[1].strip() for line in lines
               if (match := re.fullmatch(rf"{CHECKUP_SITE_LABEL}\s*:\s*({CHECKUP_SITE_NAME})", line))}
    if labeled:
        return next(iter(labeled)) if len(labeled) == 1 else ""
    for index, line in enumerate(lines[:12]):
        title = CHECKUP_TITLE.search(line)
        if title:
            issuer = line[:title.start()].strip() or (lines[index - 1] if index else "")
            if re.fullmatch(rf"{CHECKUP_SITE_NAME}{CHECKUP_SITE_END}", issuer):
                return issuer
    return ""


def is_checkup_report(title, text):
    heading = "\n".join(text.splitlines()[:12])
    return bool(CHECKUP_TITLE.search(title) or CHECKUP_TITLE.search(heading)
                or re.search(rf"(?m)^\s*{CHECKUP_SITE_LABEL}\s*[:：]", heading))


def suggest(text):
    text = normalize_source(text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    heading = " ".join(lines[:8])
    if is_receipt_page(text):
        category = "receipt"
    elif any(re.search(r"处\s*方\s*(?:笺|单|编号|$|[:(])|^R[pPxX]\b|^开方日期", line) for line in lines[:8]):
        category = "prescription"
    elif CHECKUP_TITLE.search(heading) or re.search(r"检查报告|检验报告|化验报告|超声报告|影像报告|心电图报告|(?:血常规|血细胞分析|生化|病理)报告", heading):
        category = "checkup"
    elif re.search(r"病\s*历|门诊记录|出院记录|入院记录|诊断证明|主\s*诉", heading):
        category = "record"
    else:
        category = "other"

    day = ""
    priorities = {
        "receipt": ("结算时间", "结算日期", "支付日期", "缴费日期", "收费日期", "开票日期", "开票时间"),
        "checkup": ("检查日期", "体检日期", "采样日期", "检验日期", "报告日期"),
    }.get(category, ("就诊日期", "就诊时间", "处方日期", "开方日期", "入院日期", "出院日期", "报告日期"))
    date_lines = [line for line in lines if not re.search(r"出生日期|出生年月|生日", line)]
    if category == "receipt":
        date_lines = [line.translate(RECEIPT_LABEL_CHARS) for line in date_lines]
    for label in priorities:
        dates = {day for line in date_lines if label in line
                 for day in (list(extract_dates(line.split(label, 1)[1]))[:1]
                             if category == "receipt" else extract_dates(line))}
        if dates:
            day = next(iter(dates)) if len(dates) == 1 else ""
            break
    else:
        dates = {day for line in date_lines if not re.search(r"复查|复诊|复检|随访", line) for day in extract_dates(line)}
        day = next(iter(dates)) if len(dates) == 1 else ""

    hospital = checkup_site(text) if category == "checkup" else ""
    if not hospital:
        for line in lines[:12]:
            match = re.search(r"([\u3400-\u9fff（）()·]{2,40}?(?:医院|卫生院|卫生服务中心|门诊部|诊所))", line)
            if match:
                hospital = re.sub(r"^(?:收费单位|医疗机构|开票单位)", "", match[1])
                break
    person = re.search(r"(?:患者姓名|病人姓名|姓名)\s*[:：]?\s*([\u3400-\u9fff·]{2,12})", text)
    number = re.search(r"(?:电子票据号码|票据号码|发票号码|发票号|收费单号|缴费单号|单据号|交易单号|商户单号|订单号)\s*[:：]?\s*([A-Za-z0-9-]{4,45})", text)
    diagnosis = re.search(r"(?:临床诊断|门诊诊断|初步诊断|^诊\s*断)\s*[:：]\s*([^\n]{1,160})", text, re.M)
    result = {"kind": category, "doc_date": day, "hospital": hospital, "patient_hint": person[1] if person else "",
              "receipt_no": number[1] if number else "", "notes": diagnosis[1] if diagnosis else "",
              "gross": "", "insurance": "", "personal": ""}
    if category == "receipt":
        receipt_lines = [line.translate(RECEIPT_LABEL_CHARS) for line in lines]
        result["gross"] = money_label(receipt_lines, ("医疗费用总额", "医疗费总额", "费用总金额", "费用总额", "医疗总费用", "总费用", "费用合计", "金额合计", "合计金额", "交易金额", "缴费金额", "合计"))
        result["insurance"] = money_label(receipt_lines, ("医保基金支付金额", "医保基金支付", "医保支付金额", "医保统筹支付金额", "医保统筹支付",
                                                             "统筹基金支付金额", "统筹基金支付", "医保支付", "医保报销"))
        result["personal"] = receipt_personal(receipt_lines, result["gross"], result["insurance"])
        if not result["personal"]:
            result["personal"] = money_label(receipt_lines, ("实付金额", "付款金额", "支付金额"))
        if not result["personal"] and re.search(r"支付成功|缴费成功|交易成功|付款成功", heading):
            result["personal"] = money_label(receipt_lines, ("金额",))
    return result


def ai_prefill(text, fields, timeout, *, review_all=False):
    """Validate model-selected excerpts against OCR before presenting them."""
    if not text.strip():
        return {}
    output = extract(text, fields["kind"], timeout, fields["patient_hint"])
    if not output:
        return {"unavailable": True}

    def compact(value):
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))

    source = compact(text)

    def excerpts(key, limit=300):
        value = output.get(key)
        candidates = value[:5] if isinstance(value, list) else [value]
        found = []
        for candidate in candidates:
            if isinstance(candidate, str):
                quote = candidate.strip()
                normalized = compact(quote)
                if 2 <= len(normalized) <= limit and normalized in source and quote not in found:
                    found.append(quote)
        accepted = []
        length = 0
        for quote in found:
            if length + len(quote) + len(accepted) <= 1500:
                accepted.append(quote)
                length += len(quote)
        return accepted

    applied = {}
    if fields["kind"] == "other":
        heading = compact("\n".join(text.splitlines()[:12]))
        for quote in excerpts("kind_hint", 80):
            kind = suggest(quote)["kind"]
            if kind != "other" and compact(quote) in heading:
                fields["kind"] = kind
                applied["kind"] = kind
                break
    if review_all or not fields["hospital"]:
        reported_site = checkup_site(text) if fields["kind"] == "checkup" else ""
        for quote in excerpts("hospital", 100):
            if (reported_site and compact(quote) == compact(reported_site)
                    or re.fullmatch(r"[\u3400-\u9fff（）()·]{2,45}(?:医院|卫生院|卫生服务中心|门诊部|诊所)", quote)):
                fields["hospital"] = applied["hospital"] = quote
                break
    if fields["kind"] == "receipt":
        lines = unicodedata.normalize("NFKC", text).translate(RECEIPT_LABEL_CHARS).splitlines()
        for key, labels in AI_AMOUNT_LABELS.items():
            if review_all or not fields[key]:
                amount = money_label(lines, labels)
                if amount and any(money_label([unicodedata.normalize("NFKC", quote).translate(RECEIPT_LABEL_CHARS)], labels) == amount
                                  for quote in excerpts(key, 100)):
                    fields[key] = applied[key] = amount
        return applied

    labeled = suggest_clinical_details(text, fields["kind"])
    clinical = {key: "\n".join(quotes) for key in (
        "department", "exams", "findings", "abnormal_findings", "diagnosis", "treatment", "followup"
    ) if (review_all or not labeled.get(key)) and (quotes := excerpts(key, 100 if key == "department" else 1500))}
    if "department" in clinical and ("\n" in clinical["department"] or len(clinical["department"]) > 100):
        clinical.pop("department")
    dates = set(extract_dates(clinical.get("followup", "")))
    if (review_all or not labeled.get("followup_date")) and len(dates) == 1:
        clinical["followup_date"] = dates.pop()
    if clinical:
        applied["clinical"] = clinical
    return applied
