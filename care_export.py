"""Excel export of the filtered care summary."""

from datetime import date
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


CARE_SUMMARY_COLUMNS = ("日期", "机构／科室", "诊断", "异常检查结果", "处理方案")


def institution_lines(doc):
    doc = dict(doc)
    return "\n".join(doc.get("origin") or (
        doc.get("hospital") or "医院待补充", doc.get("department") or "科室待补充",
    ))


def care_summary_workbook(timeline):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "就诊汇总"
    sheet.freeze_panes = "A2"
    sheet.append(CARE_SUMMARY_COLUMNS)
    sheet.row_dimensions[1].height = 26
    for cell in sheet[1]:
        cell.fill = PatternFill("solid", fgColor="175A47")
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(vertical="center")
    for index, width in enumerate((16, 28, 28, 44, 44), start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width

    text_alignment = Alignment(vertical="top", wrap_text=True)
    for row_number, doc in enumerate(timeline, start=2):
        values = (
            date.fromisoformat(doc["doc_date"]) if doc["doc_date"] else "日期待补充",
            institution_lines(doc),
            doc["diagnosis"] or "未记录",
            doc["abnormal_findings"] or "未记录",
            doc["treatment"] or "未记录",
        )
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(row_number, column)
            if isinstance(value, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                cell.data_type = "s"  # Keep imported text literal, including a leading '='.
            else:
                cell.value = value
                cell.number_format = "yyyy-mm-dd"
            cell.alignment = text_alignment

    sheet.auto_filter.ref = sheet.dimensions
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output
