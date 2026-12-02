"""Offline, Chinese, paginated care summaries; no AI, browser or network calls.

SQLite and source images stay local. Only the final plaintext PDF is exported to
cloud storage, and only after the user has opted in to plaintext PDF syncing.
ReportLab embeds a subset of a local macOS TrueType font; no font is downloaded.
"""
from contextlib import closing
from io import BytesIO
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from threading import Lock
import unicodedata
from urllib.parse import quote

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.pdfgen import canvas

from assessment import care_documents, summary_document
from care_export import CARE_SUMMARY_COLUMNS, institution_lines


_FONT = "FamilyCareCJK"
_FONT_LOCK = Lock()
_FONT_FILES = (
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/STHeiti Light.ttc",
)
_INVALID_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_CONTROLS = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_INK = colors.HexColor("#173A33")
_GRID = colors.HexColor("#C7D6D1")
_FONT_SIZE = 9.5
_LEADING = 14.5
_PADDING = 7


def _font():
    with _FONT_LOCK:
        if _FONT not in pdfmetrics.getRegisteredFontNames():
            for path in _FONT_FILES:
                if Path(path).is_file():
                    try:
                        pdfmetrics.registerFont(TTFont(_FONT, path))
                        break
                    except (OSError, ValueError, TTFError):
                        continue
            else:
                raise RuntimeError("本机缺少可嵌入的中文字体，暂未导出复诊汇总。")
    return _FONT


def summary_filename(member_name):
    """Keep normal family names readable while blocking path traversal."""
    name = _INVALID_FILENAME.sub("_", unicodedata.normalize("NFKC", str(member_name)))
    name = name.strip(" .")[:64] or "未命名家人"
    return name + "-复诊汇总.pdf"


def _wrap(value, width, font, size=_FONT_SIZE):
    text = _CONTROLS.sub("", str(value or "未记录")).replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    lines = []
    for paragraph in text.split("\n"):
        current = ""
        for char in paragraph:
            if current and pdfmetrics.stringWidth(current + char, font, size) > width:
                lines.append(current)
                current = ""
            current += char
        lines.append(current)
    return lines or [""]


def _pdf_bytes(member_name, timeline):
    """Draw parallel cell lines explicitly, so even one huge row can paginate."""
    font = _font()
    stream = BytesIO()
    pdf = canvas.Canvas(stream, pagesize=landscape(A4), pageCompression=1)
    pdf.setTitle(str(member_name) + " - 复诊汇总")
    pdf.setAuthor("家庭健康档案")
    page_width, page_height = landscape(A4)
    margin = 30
    widths = (79, 147, 147, 204, page_width - 2 * margin - 577)
    xs = [margin]
    for width in widths:
        xs.append(xs[-1] + width)
    bottom = 44
    page = 0

    def new_page():
        nonlocal page
        if page:
            pdf.showPage()
        page += 1
        pdf.setFillColor(_INK)
        pdf.setFont(font, 18)
        pdf.drawString(margin, page_height - 38, "复诊汇总")
        # Family names are limited to 32 characters in the app; wrap defensively.
        name_lines = _wrap(str(member_name), page_width - 2 * margin - 140, font, 10)
        pdf.setFont(font, 10)
        pdf.drawRightString(page_width - margin, page_height - 38, name_lines[0])
        pdf.setFillColor(colors.HexColor("#52645D"))
        pdf.setFont(font, 8)
        pdf.drawString(margin, page_height - 57, "仅含已核对归档资料；缺失字段以“未记录”显示。原件请在应用中按资料编号查看。")
        pdf.drawRightString(page_width - margin, 23, f"第 {page} 页")
        y = page_height - 73
        pdf.setFillColor(_INK)
        pdf.rect(margin, y - 28, page_width - 2 * margin, 28, fill=1, stroke=0)
        pdf.setFillColor(colors.white)
        pdf.setFont(font, 10)
        for i, label in enumerate(CARE_SUMMARY_COLUMNS):
            pdf.drawString(xs[i] + _PADDING, y - 18, label)
        return y - 28

    y = new_page()
    ordered = sorted((dict(row) for row in timeline), key=lambda row: (not bool(row.get("doc_date")), row.get("doc_date") or "", row.get("id") or 0))
    if not ordered:
        pdf.setFillColor(_INK)
        pdf.setFont(font, 11)
        pdf.drawString(margin + _PADDING, y - 30, "暂无已核对归档的就诊资料。")
    for row_index, row in enumerate(ordered):
        date = row.get("doc_date") or "日期待补充"
        if row.get("id") is not None:
            date += f"\n资料 #{row['id']}"
        values = (
            date,
            institution_lines(row),
            row.get("diagnosis") or "未记录",
            row.get("abnormal_findings") or "未记录",
            row.get("treatment") or "未记录",
        )
        cells = [_wrap(value, width - 2 * _PADDING, font) for value, width in zip(values, widths)]
        count = max(map(len, cells))
        offset = 0
        while offset < count:
            capacity = int((y - bottom - 2 * _PADDING) // _LEADING)
            if capacity < 1:
                y = new_page()
                capacity = int((y - bottom - 2 * _PADDING) // _LEADING)
            size = min(count - offset, capacity)
            height = size * _LEADING + 2 * _PADDING
            if row_index % 2 == 0:
                pdf.setFillColor(colors.HexColor("#F1F6F3"))
                pdf.rect(margin, y - height, page_width - 2 * margin, height, fill=1, stroke=0)
            pdf.setStrokeColor(_GRID)
            pdf.setLineWidth(0.5)
            pdf.rect(margin, y - height, page_width - 2 * margin, height, fill=0, stroke=1)
            for x in xs[1:-1]:
                pdf.line(x, y, x, y - height)
            pdf.setFillColor(_INK)
            pdf.setFont(font, _FONT_SIZE)
            for i, lines in enumerate(cells):
                selected = lines[offset:offset + size]
                if offset and i == 0 and not selected:
                    selected = ["（接上页）"]
                for index, line in enumerate(selected):
                    pdf.drawString(xs[i] + _PADDING, y - _PADDING - _FONT_SIZE - index * _LEADING, line)
            y -= height
            offset += size
            if offset < count:
                y = new_page()
    pdf.save()
    return stream.getvalue()


def generate_pdf(member_name, timeline, target):
    """Atomically publish a complete PDF, preserving the old PDF on failure.

    The short-lived sibling is itself a complete PDF, never HTML, SQLite or a
    source image. All layout and font processing happen in memory before writing.
    """
    target = Path(target)
    if target.suffix.lower() != ".pdf":
        raise ValueError("复诊汇总文件必须使用 PDF 扩展名。")
    if target.is_symlink() or target.parent.is_symlink():
        raise ValueError("复诊汇总位置不能是符号链接。")
    content = _pdf_bytes(member_name, timeline)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".family-care-", suffix=".pdf", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def export_care_summaries(db_path, output_dir):
    """Export every family's reviewed timeline using one local read snapshot."""
    output_dir = Path(output_dir)
    if output_dir.is_symlink():
        raise ValueError("复诊汇总位置不能是符号链接。")
    address = "file:" + quote(str(Path(db_path).resolve()), safe="/") + "?mode=ro"
    with closing(sqlite3.connect(address, uri=True, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        members = db.execute("SELECT id, name FROM members ORDER BY id").fetchall()
        prepared = [
            (dict(member), [summary_document(row) for row in care_documents(db, member["id"], include_report_text=True)])
            for member in members
        ]
    names = [summary_filename(member["name"]) for member, _ in prepared]
    duplicates = {name.casefold() for name in names if sum(other.casefold() == name.casefold() for other in names) > 1}
    result = []
    for (member, timeline), filename in zip(prepared, names):
        if filename.casefold() in duplicates:
            filename = filename[:-4] + f"-档案{member['id']}.pdf"
        target = generate_pdf(member["name"], timeline, output_dir / filename)
        result.append({"member_id": member["id"], "name": member["name"], "file": target.name, "records": len(timeline)})
    return result
