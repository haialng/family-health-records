"""Shared OCR redaction and extraction contract, preserved from the original recognizer."""
import re
import unicodedata

FIELDS = (
    "kind_hint", "hospital", "department", "exams", "findings",
    "abnormal_findings", "diagnosis", "treatment", "followup",
    "gross", "insurance", "personal",
)
SCHEMA = {
    "type": "object",
    "properties": {key: {"type": "array", "items": {"type": "string"}, "maxItems": 5}
                   if key in {"exams", "findings", "abnormal_findings", "diagnosis", "treatment", "followup"}
                   else {"type": "string"} for key in FIELDS},
    "required": list(FIELDS),
    "additionalProperties": False,
}
from .prompts import INSTRUCTIONS

IDENTIFIER_LABEL = re.compile(
    r"姓\s*名|患者\s*[：:]|病人\s*[：:]|联系人|家属|签名|医[师生]\s*[：:]|技师\s*[：:]|"
    r"出生|身份证|证件号|联系电话|手\s*机|电\s*话|住\s*址|地\s*址|"
    r"门诊号|住院号|就诊号|病历号|病案号|档案号|检查号|检验号|标本号|申请单号|报告编号|报告单号|医保卡|卡号|床号|条码|"
    r"票据号码|发票号|单据号|交易号|缴费单号|收费单号|订单号|流水号|"
    r"处\s*方\s*(?:编\s*号|号)|收\s*据\s*(?:编\s*号|号|:)|\bI\s*D\b\s*(?::|\d)",
    re.IGNORECASE,
)
IDENTIFIER_NUMBER = re.compile(r"(?<!\d)(?:\d{17}[\dXx]|1[3-9]\d{9})(?![\dXx])")
CLINICAL_LABEL = re.compile(
    r"(?:就诊科室|门诊科室|送检科室|科室|科别|医院|体检机构(?:名称)?|体检单位|临床诊断|门诊诊断|初步诊断|诊断|"
    r"检查项目|检验项目|检查所见|检查结果|报告结果|影像所见|超声提示|影像提示|病理诊断|"
    r"印象|处理意见|处理方案|治疗方案|用法用量|药品名称|复查建议|随访计划|复查|随访|"
    r"费用总额|费用合计|合计金额|个人支付|医保支付|现金支付)\s*[:：]"
)


def normalize_source(text):
    """Normalize OCR layout forms while retaining the report's question-mark glyph."""
    return '？'.join(unicodedata.normalize('NFKC', part) for part in text.split('？'))


def filtered_source(text, patient_hint):
    text = normalize_source(text)
    lines = []
    identifier_on_next_line = False
    for line in text.splitlines():
        if identifier_on_next_line and line.strip():
            identifier_on_next_line = False
            if not CLINICAL_LABEL.search(line) and not IDENTIFIER_LABEL.search(line):
                continue
        pieces = []
        cursor = 0
        for match in IDENTIFIER_LABEL.finditer(line):
            if match.start() < cursor:
                continue
            pieces.append(line[cursor:match.start()])
            following = CLINICAL_LABEL.search(line, match.end())
            cursor = following.start() if following else len(line)
            if not following and not line[match.end():].strip(" :：\t"):
                identifier_on_next_line = True
        pieces.append(line[cursor:])
        value = " ".join(piece.strip() for piece in pieces if piece.strip())
        if value:
            lines.append(value)
    source = IDENTIFIER_NUMBER.sub("", "\n".join(lines))
    if patient_hint:
        source = source.replace(normalize_source(patient_hint), "")
    return source.strip()

