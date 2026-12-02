import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import sqlite3
import subprocess
import tempfile
import time as monotonic_time
import unicodedata
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from functools import wraps
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from flask import (
    Flask, Response, abort, flash, g, jsonify, redirect, render_template, request,
    send_file, session, url_for,
)
from waitress import serve
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import assessment as health
import archive_review
import background_jobs as jobs
import batch_grouping
import ai_providers
import backup
import diagnostics
import cloud_routes
import cloud_sync
import sync_runtime
from codex_ai import DEFAULT_TIMEOUT as CODEX_TIMEOUT
import insurance
import remote_access as remote
import lan_access
from care_export import CARE_SUMMARY_COLUMNS, care_summary_workbook
from duplicate_detection import closest_photo, page_text
from health_tracking import (
    ABNORMAL_TABLE_ROW, clean_measurements, describe_abnormal_findings, display_measurements,
    extract_measurements, followup_excerpt,
    followup_suggestion, reminder_calendar,
)
from recognition import TYPES, ai_prefill, checkup_site, is_checkup_report, money_to_fen, suggest, suggest_clinical_details


ROOT = Path(__file__).resolve().parent
DEFAULT_DATA = Path.home() / "Library/Application Support/FamilyHealthRecords"
OCR = ROOT / ".build" / "health-ocr"
MAX_PHOTO = 16 * 1024 * 1024
MAX_PHOTOS = 4
MAX_CHUNK_BYTES = 32 * 1024 * 1024
MAX_BATCH_PHOTOS = 120
MAX_BATCH_BYTES = 512 * 1024 * 1024
SHANGHAI = ZoneInfo("Asia/Shanghai")
EXTENSIONS = {"jpg", "jpeg", "png", "heic", "heif", "webp"}
UPLOAD_TYPES = dict(TYPES, policy="保险保单")
PENDING_AI = '{"pending":true}'
FIELDS = ("kind", "doc_date", "hospital", "title", "notes", "receipt_no", "gross", "insurance", "personal")
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE
);
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL UNIQUE REFERENCES members(id),
    username TEXT COLLATE NOCASE NOT NULL UNIQUE, password_hash TEXT NOT NULL,
    admin INTEGER NOT NULL DEFAULT 0, auth_version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS login_attempts (
    ip TEXT NOT NULL, tried_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS login_ip ON login_attempts(ip, tried_at);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL REFERENCES members(id),
    uploader INTEGER NOT NULL REFERENCES accounts(id), created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL, confirmed_at TEXT, confirmed_by INTEGER REFERENCES accounts(id),
    kind TEXT NOT NULL, doc_date TEXT NOT NULL DEFAULT '', hospital TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', receipt_no TEXT NOT NULL DEFAULT '',
    gross INTEGER, insurance INTEGER, personal INTEGER, included INTEGER NOT NULL DEFAULT 0,
    ocr_text TEXT NOT NULL DEFAULT '', ocr_partial INTEGER NOT NULL DEFAULT 0, patient_hint TEXT NOT NULL DEFAULT '',
    ai_draft TEXT NOT NULL DEFAULT '',
    source_document_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    payer_member_id INTEGER REFERENCES members(id)
);
CREATE INDEX IF NOT EXISTS documents_list ON documents(confirmed_at, member_id, doc_date);
CREATE UNIQUE INDEX IF NOT EXISTS unique_counted_receipt ON documents(member_id, receipt_no)
    WHERE included = 1 AND receipt_no <> '';
CREATE TABLE IF NOT EXISTS confirmed_ai_reviews (
    document_id INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    document_version TEXT NOT NULL,
    draft TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_attachments (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    filename TEXT NOT NULL, sha TEXT NOT NULL, original BLOB NOT NULL,
    UNIQUE(document_id, sha)
);
CREATE TABLE IF NOT EXISTS pdf_sources (
    digest TEXT PRIMARY KEY, filename TEXT NOT NULL, original BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    filename TEXT NOT NULL, ext TEXT NOT NULL, sha TEXT NOT NULL, original BLOB NOT NULL, preview BLOB NOT NULL,
    scan_enhanced INTEGER NOT NULL DEFAULT 0, scan_corrected INTEGER NOT NULL DEFAULT 0,
    ocr_text TEXT, duplicate_photo_id INTEGER REFERENCES photos(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS photos_document ON photos(document_id);
CREATE INDEX IF NOT EXISTS photos_sha ON photos(sha);
"""
DOC_QUERY = """
SELECT d.*, m.name AS member, u.id AS uploader_member_id, u.name AS uploader_name, c.name AS confirmer_name,
       (SELECT p.id FROM photos p WHERE p.document_id=d.id ORDER BY p.id LIMIT 1) AS cover_photo_id,
       (SELECT COUNT(*) FROM photos p WHERE p.document_id=d.id) AS photo_count,
       COALESCE(p.id, u.id) AS payer_id, COALESCE(p.name, u.name) AS payer_name
FROM documents d JOIN members m ON m.id = d.member_id
JOIN accounts a ON a.id = d.uploader JOIN members u ON u.id = a.member_id
LEFT JOIN accounts ca ON ca.id = d.confirmed_by LEFT JOIN members c ON c.id = ca.member_id
LEFT JOIN members p ON p.id = d.payer_member_id
"""


def now():
    return datetime.now(SHANGHAI)


def open_db(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def backfill_photo_text(db):
    legacy = db.execute("""SELECT d.ocr_text, d.ocr_partial, group_concat(p.id) AS photo_ids
                           FROM documents d JOIN photos p ON p.document_id=d.id
                           WHERE d.ocr_text <> '' GROUP BY d.id""").fetchall()
    for row in legacy:
        ids = sorted(map(int, row["photo_ids"].split(",")))
        pages = [row["ocr_text"]] if len(ids) == 1 else row["ocr_text"].split("\n\n")
        if len(pages) == len(ids) and (len(ids) == 1 or (not row["ocr_partial"] and len(row["ocr_text"]) < 50000)):
            db.executemany("UPDATE photos SET ocr_text=? WHERE id=?", zip(pages, ids))


def initialize(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = data_dir / "family.sqlite3"
    with closing(open_db(path)) as db, db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA + health.SCHEMA + remote.SCHEMA + jobs.SCHEMA + insurance.SCHEMA + archive_review.SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        health.migrate_clinical_details(db)
        for table, additions in (
            ("documents", {"ai_draft": "TEXT NOT NULL DEFAULT ''",
                           "source_document_id": "INTEGER REFERENCES documents(id) ON DELETE SET NULL",
                           "payer_member_id": "INTEGER REFERENCES members(id)",
                           "upload_job_id": "TEXT REFERENCES background_jobs(id)",
                           "visit_key": "TEXT", "group_review": "TEXT NOT NULL DEFAULT ''",
                           "assignment_pending": "INTEGER NOT NULL DEFAULT 0"}),
            ("photos", {"scan_enhanced": "INTEGER NOT NULL DEFAULT 0", "scan_corrected": "INTEGER NOT NULL DEFAULT 0",
                        "ocr_text": "TEXT", "duplicate_photo_id": "INTEGER REFERENCES photos(id) ON DELETE SET NULL",
                        "thumbnail": "BLOB", "batch_position": "INTEGER",
                        "pdf_sha": "TEXT REFERENCES pdf_sources(digest)", "pdf_page": "INTEGER"}),
            ("upload_items", {"sha": "TEXT"}),
        ):
            columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
            for name, definition in additions.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
            if table == "photos" and "ocr_text" not in columns:
                backfill_photo_text(db)
        db.execute("CREATE INDEX IF NOT EXISTS documents_source ON documents(source_document_id)")
        db.execute("CREATE INDEX IF NOT EXISTS photos_duplicate ON photos(duplicate_photo_id)")
        db.execute("CREATE INDEX IF NOT EXISTS documents_upload ON documents(upload_job_id)")
        db.execute("CREATE INDEX IF NOT EXISTS documents_visit ON documents(visit_key)")
        db.execute("CREATE INDEX IF NOT EXISTS photos_pdf ON photos(pdf_sha)")
        db.execute("""CREATE TRIGGER IF NOT EXISTS remove_unused_pdf AFTER DELETE ON photos
                      WHEN OLD.pdf_sha IS NOT NULL
                      BEGIN DELETE FROM pdf_sources WHERE digest=OLD.pdf_sha
                            AND NOT EXISTS (SELECT 1 FROM photos WHERE pdf_sha=OLD.pdf_sha); END""")
        db.execute("INSERT OR IGNORE INTO settings VALUES ('session_secret', ?)", (secrets.token_hex(32),))
        if not db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
            db.execute("INSERT OR IGNORE INTO settings VALUES ('setup_code', ?)", (secrets.token_urlsafe(24),))
    return path


def database():
    from flask import current_app
    if "db" not in g:
        g.db = open_db(current_app.config["DB_PATH"])
    return g.db


def load_ai_config(db):
    row = db.execute("SELECT value FROM settings WHERE key='ai_config'").fetchone()
    try:
        config = json.loads(row[0]) if row else {"provider": "off"}
        if not isinstance(config, dict):
            return {"provider": "off", "consent": False}
        location = db.execute('PRAGMA database_list').fetchone()[2]
        config['codebuddy_profile'] = str(Path(location).parent / 'ai' / 'codebuddy-profile') if location else ''
        normalized = ai_providers.normalize_config(config)
        if normalized["provider"] in {"codex", "antigravity", "codebuddy", "claude", "deepseek", "kimi", "custom"} and not normalized["consent"]:
            return {"provider": "off", "consent": False}
        from ai_providers.prompt_settings import load_note
        normalized['supplement'] = load_note(Path(location).parent) if location else ''
        return normalized
    except (ValueError, TypeError):
        return {"provider": "off", "consent": False}


def local_setup_request():
    """Use the socket peer and Host; forwarding headers cannot authorize setup."""
    try:
        host = urlsplit("http://" + request.host)
    except ValueError:
        return False
    if request.remote_addr != "127.0.0.1" or host.hostname not in {"127.0.0.1", "localhost"}:
        return False
    origin = request.headers.get("Origin")
    if origin and origin != request.host_url.rstrip("/"):
        return False
    return request.headers.get("Sec-Fetch-Site", "same-origin") not in {"cross-site", "none"} or request.method == "GET"


def account_required(view):
    @wraps(view)
    def protected(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return protected


def admin_required(view):
    @wraps(view)
    @account_required
    def protected(*args, **kwargs):
        if not g.user["admin"]:
            abort(403)
        return view(*args, **kwargs)
    return protected


def members():
    return database().execute("SELECT * FROM members ORDER BY id").fetchall()


def selected_member(value):
    if not value or not re.fullmatch(r"[0-9]{1,12}", str(value)):
        return None
    return database().execute("SELECT * FROM members WHERE id = ?", (int(value),)).fetchone()


def document(doc_id):
    row = database().execute(DOC_QUERY + " WHERE d.id = ?", (doc_id,)).fetchone()
    if row is None:
        abort(404)
    return row


def document_photos(doc_id):
    return database().execute("""SELECT p.id, p.filename, p.ext, p.sha, p.scan_enhanced, p.scan_corrected,
                                     p.ocr_text, p.pdf_sha, p.pdf_page, p.batch_position,
                                     q.id AS duplicate_photo_id, q.document_id AS duplicate_document_id
                              FROM photos p JOIN documents d ON d.id=p.document_id
                              LEFT JOIN photos q ON q.id=p.duplicate_photo_id AND EXISTS (
                                  SELECT 1 FROM documents a WHERE a.id=q.document_id AND a.member_id=d.member_id
                              )
                              WHERE p.document_id=? ORDER BY COALESCE(p.batch_position,p.id),p.id""", (doc_id,)).fetchall()


def format_money(fen):
    if fen is None:
        return "—"
    whole, cents = divmod(abs(fen), 100)
    return f"{'-' if fen < 0 else ''}{whole:,}.{cents:02d}"


def validate_date(value, message):
    if not value:
        return
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value and 1900 <= parsed.year <= 9998:
            return
    except ValueError:
        pass
    raise ValueError(message)


def validate_account(username, password=None):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        raise ValueError("登录名使用 3–32 个英文字母、数字、点、短横线或下划线。")
    if password is not None and not 10 <= len(password) <= 128:
        raise ValueError("密码长度应为 10–128 位。")


def photo_corner_groups(value, count, strict=False):
    """Accept camera framing hints only when aligned to the uploaded files."""
    def invalid():
        if strict:
            raise ValueError("拍照边框信息无效，请重新选择这张照片。")
        return [None] * count

    if not value:
        return [None] * count
    if len(value) > 2048:
        return invalid()
    try:
        groups = json.loads(value)
    except (ValueError, RecursionError):
        return invalid()
    if not isinstance(groups, list) or len(groups) != count:
        return invalid()
    hints = [points if isinstance(points, list) and len(points) == 4 and all(
        isinstance(point, dict) and set(point) == {"x", "y"} and all(
            type(number) in (int, float) and 0 <= number <= 1 for number in point.values()
        ) for point in points
    ) else None for points in groups]
    if strict and any(points is not None and hint is None for points, hint in zip(groups, hints)):
        return invalid()
    return hints


def process_photo(raw, filename, corners=None):
    if not raw or len(raw) > MAX_PHOTO:
        raise ValueError("每张照片需小于 16 MB，且文件不能为空。")
    try:
        with tempfile.TemporaryDirectory(prefix="family-health-") as directory:
            source, preview = Path(directory) / "source", Path(directory) / "preview.jpg"
            source.write_bytes(raw)
            command = [str(OCR), str(source), str(preview)]
            if corners:
                command.append(json.dumps(corners, separators=(",", ":")))
            result = subprocess.run(command, capture_output=True, check=True, timeout=45)
            data = json.loads(result.stdout)
            if data["ext"] not in EXTENSIONS:
                raise ValueError("请上传 JPG、PNG、HEIC 或 WebP 照片。")
            data["preview"] = preview.read_bytes()
    except subprocess.CalledProcessError as error:
        if b"photo_error:oversized" in (error.stderr or b""):
            raise ValueError("图片尺寸过大，请将长截图分段或降低照片分辨率后上传。") from error
        raise ValueError("这张照片无法读取，请重新选取完整的 JPG、PNG、HEIC 或 WebP 图片。") from error
    except (subprocess.SubprocessError, OSError, KeyError, json.JSONDecodeError) as error:
        raise ValueError("这张照片无法读取。请重拍或保存为 JPG 后再上传。") from error
    data["thumbnail"] = base64.b64decode(data.pop("thumbnail", "")) or None
    data.update(original=raw, filename=filename[:180], sha=hashlib.sha256(raw).hexdigest())
    return data


def is_pdf(raw, filename):
    return filename.lower().endswith(".pdf") or b"%PDF-" in raw[:1024]


def readable_pdf_text(native, scanned):
    def fragments(text):
        return sum(bool(re.fullmatch(r"[\u3400-\u9fff]{1,2}", line.strip())) for line in text.splitlines())

    if len(native) < 20:
        return scanned
    # Some PDF font runs put single CJK glyphs on their own line. Use the page
    # scan when it reads those lines as a continuous field instead.
    if len(scanned.strip()) >= 20 and fragments(native) >= fragments(scanned) + 3:
        return scanned
    # The PDF text layer can separate table columns. Keep named, flagged rows
    # which the page scan reads together and the native text did not retain.
    native_key = re.sub(r"\s+", "", unicodedata.normalize("NFKC", native))
    extra = []
    for line in unicodedata.normalize("NFKC", scanned).splitlines():
        row = ABNORMAL_TABLE_ROW.fullmatch(line.strip())
        if row and row["value"] and re.sub(r"\s+", "", line) not in native_key:
            extra.append(line.strip())
    return "\n".join([native, *dict.fromkeys(extra)])


def render_pdf_pages(raw, filename, remaining):
    if remaining < 1:
        raise ValueError("整组资料最多可整理 120 页，请拆成两次上传。")
    with tempfile.TemporaryDirectory(prefix="family-pdf-") as directory:
        folder = Path(directory)
        source = folder / "source.pdf"
        source.write_bytes(raw)
        try:
            result = subprocess.run([str(OCR), "--pdf-render", str(source), str(folder), str(remaining)],
                                    capture_output=True, check=True, timeout=120)
            pages = json.loads(result.stdout)
        except subprocess.CalledProcessError as exc:
            if b"pdf_error:encrypted" in (exc.stderr or b""):
                raise ValueError("此 PDF 受密码保护，请另存为已解锁的版本后上传。") from exc
            if any(marker in (exc.stderr or b"") for marker in (b"pdf_error:oversized", b"pdf_error:limit")):
                raise ValueError("此 PDF 的页数或尺寸过大，请拆开后上传。") from exc
            raise ValueError("此 PDF 无法读取，请检查文件是否完整。") from exc
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise ValueError("此 PDF 无法生成预览，请尝试分成较小的文件。") from exc
        if not 1 <= len(pages) <= remaining:
            raise ValueError("整组资料最多可整理 120 页，请拆成两次上传。")
        digest = hashlib.sha256(raw).hexdigest()
        for number, metadata in enumerate(pages, 1):
            rendered = (folder / f"page-{number}.jpg").read_bytes()
            photo = process_photo(rendered, f"{Path(filename).stem[:130]} · 第{number}页.jpg")
            text = readable_pdf_text(metadata.get("text", "").strip(), photo["text"])
            photo.update(text=text, recognized=bool(text.strip()))
            page_sha = hashlib.sha256(f"pdf:{digest}:{number}".encode()).hexdigest()
            yield dict(photo, sha=page_sha, pdf_sha=digest, pdf_page=number)


def generate_ai_draft(db, doc_id, row, *, review_all=False):
    config = load_ai_config(db)
    if config.get("provider", "off") == "off":
        return {}
    with ai_providers.using(config):
        return _generate_ai_draft(db, doc_id, row, review_all=review_all)


def _generate_ai_draft(db, doc_id, row, *, review_all=False):
    if row["kind"] == "policy":
        pages = [dict(page) for page in db.execute("""SELECT id,ocr_text FROM photos WHERE document_id=?
                                                      ORDER BY COALESCE(batch_position,id),id""", (doc_id,))]
        return insurance.ai_policy_draft(pages)
    raw_text = row["ocr_text"]
    fields = suggest(raw_text)
    if review_all:
        if row["kind"] != "other":
            fields["kind"] = row["kind"]
        return ai_prefill(raw_text, fields, timeout=max(CODEX_TIMEOUT, 150), review_all=True)
    return ai_prefill(raw_text, fields, timeout=CODEX_TIMEOUT)


def finish_ai_draft(db_path, doc_id, version, job=None):
    with closing(open_db(db_path)) as db:
        row = db.execute("""SELECT ocr_text,kind FROM documents
                            WHERE id=? AND updated_at=? AND ai_draft=? AND confirmed_at IS NULL""",
                         (doc_id, version, PENDING_AI)).fetchone()
        if not row:
            return
        bulk = bool(job and json.loads(job["payload"]).get("bulk"))
        draft = generate_ai_draft(db, doc_id, row, review_all=bulk)
        if draft is None or draft.get("unavailable"):
            raise RuntimeError("AI 整理暂未完成，稍后自动重试。")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if job and not jobs.owns(db, job):
                return
            db.execute("""UPDATE documents SET ai_draft=?
                          WHERE id=? AND updated_at=? AND ai_draft=? AND confirmed_at IS NULL""",
                       (json.dumps(draft, ensure_ascii=False) if draft else "{}",
                        doc_id, version, PENDING_AI))
            if job:
                jobs.complete(db, job)


def finish_confirmed_ai_review(db_path, doc_id, version, job):
    with closing(open_db(db_path)) as db:
        row = db.execute("""SELECT ocr_text,kind FROM documents
                            WHERE id=? AND updated_at=? AND confirmed_at IS NOT NULL""", (doc_id, version)).fetchone()
        if not row:
            return
        draft = generate_ai_draft(db, doc_id, row, review_all=True)
        if draft is None or draft.get("unavailable"):
            raise RuntimeError("AI 整理暂未完成，稍后自动重试。")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not jobs.owns(db, job):
                return
            db.execute("""INSERT INTO confirmed_ai_reviews(document_id,document_version,draft)
                          SELECT id,updated_at,? FROM documents
                          WHERE id=? AND updated_at=? AND confirmed_at IS NOT NULL
                          ON CONFLICT(document_id) DO UPDATE SET
                              document_version=excluded.document_version,draft=excluded.draft""",
                       (json.dumps(draft, ensure_ascii=False), doc_id, version))
            jobs.complete(db, job)


def review_ai_draft(row, task=None):
    if row["confirmed_at"] or not row["ai_draft"]:
        return {}
    if row["ai_draft"] == PENDING_AI and task:
        if task["state"] == "failed":
            return {"unavailable": True}
        return {"pending": True, "queued": task["state"] == "queued"}
    return json.loads(row["ai_draft"])


def upload_groups(photos):
    classified = [(photo, suggest(photo["text"])) for photo in photos]
    known_numbers = {fields["receipt_no"] for _, fields in classified
                     if fields["kind"] == "receipt" and fields["receipt_no"]}
    receipts, others = [], []
    for photo, fields in classified:
        is_continuation = fields["kind"] == "other" and fields["receipt_no"] in known_numbers
        (receipts if fields["kind"] == "receipt" or is_continuation else others).append((photo, fields))
    groups = [[photo for photo, _ in others]] if others else []
    by_number = {}
    for photo, fields in receipts:
        number, day = fields["receipt_no"], fields["doc_date"]
        match = next((entry for entry in by_number.get(number, [])
                      if not day or not entry["date"] or entry["date"] == day), None) if number else None
        if match:
            match["photos"].append(photo)
            if day:
                match["date"] = day
        else:
            group = [photo]
            groups.append(group)
            if number:
                by_number.setdefault(number, []).append({"date": day, "photos": group})
    return groups


def page_draft(texts, use_ai):
    raw_text = "\n\n".join(text for text in texts if text)[:50000]
    fields = suggest(raw_text)
    amounts = tuple(money_to_fen(fields[key]) for key in ("gross", "insurance", "personal"))
    return (fields["kind"], fields["doc_date"], fields["hospital"], fields["notes"], fields["receipt_no"].upper(),
            *amounts, raw_text, int(any(not text.strip() for text in texts)), fields["patient_hint"],
            PENDING_AI if raw_text.strip() and use_ai else "")


def create_upload_document(db, texts, member_id, uploader, timestamp, use_ai, source_id=None,
                           *, kind=None, upload_job_id=None, visit_key=None, review="", document_date=None):
    use_ai = bool(use_ai and load_ai_config(db).get("provider", "off") != "off")
    draft = list(page_draft(texts, use_ai))
    if kind:
        draft[0] = kind
    if document_date is not None:
        draft[1] = document_date
    if kind == "policy":
        draft[1:8] = ["", "", "", "", None, None, None]
        draft[10] = ""
    doc_id = db.execute("""
        INSERT INTO documents(member_id, uploader, created_at, updated_at, kind, doc_date, hospital, notes,
            receipt_no, gross, insurance, personal, ocr_text, ocr_partial, patient_hint, ai_draft, source_document_id,
            upload_job_id, visit_key, group_review)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (member_id, uploader, timestamp, timestamp, *draft, source_id, upload_job_id, visit_key, review)).lastrowid
    return doc_id, bool(draft[-1])


def save_upload_group(db, photos, member_id, uploader, timestamp, use_ai, source_id, candidates, read_media,
                      **group):
    doc_id, pending = create_upload_document(db, [photo["text"] for photo in photos], member_id, uploader,
                                             timestamp, use_ai, source_id, **group)
    for photo in photos:
        duplicate_id, profile = closest_photo(photo["text"], candidates)
        original, preview, thumbnail = read_media(photo)
        photo_id = db.execute("""INSERT INTO photos(document_id, filename, ext, sha, original, preview, thumbnail,
                                                     scan_enhanced, scan_corrected, ocr_text, duplicate_photo_id,
                                                     batch_position,pdf_sha,pdf_page)
                                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                              (doc_id, photo["filename"], photo["ext"], photo["sha"], original, preview, thumbnail,
                               int(bool(photo.get("scan_enhanced"))), int(bool(photo.get("scan_corrected"))),
                               photo["text"], duplicate_id, photo["position"] if group else None,
                               photo.get("pdf_sha"), photo.get("pdf_page"))).lastrowid
        if profile is not None and duplicate_id is None:
            candidates.append((photo_id, profile))
    return doc_id, pending


def enqueue_ai(db, doc_id, version, *, bulk=False, confirmed_review=False):
    if load_ai_config(db).get("provider", "off") == "off":
        db.execute("UPDATE documents SET ai_draft='' WHERE id=? AND updated_at=? AND ai_draft=? AND confirmed_at IS NULL",
                   (doc_id, version, PENDING_AI))
        return None
    key = "ai-review" if confirmed_review else "ai"
    payload = {"doc_id": doc_id, "version": version, "bulk": bulk, "confirmed_review": confirmed_review}
    return jobs.enqueue(db, "ai", f"{key}:{doc_id}:{version}", payload)[0]


def ai_task(db, row, *, confirmed_review=False):
    key = "ai-review" if confirmed_review else "ai"
    return db.execute("SELECT * FROM background_jobs WHERE work_key=? ORDER BY created_at DESC LIMIT 1",
                      (f'{key}:{row["id"]}:{row["updated_at"]}',)).fetchone()


def confirmed_review_context(db, row, reviewed_fields):
    if not row["confirmed_at"]:
        return None
    saved = db.execute("SELECT draft FROM confirmed_ai_reviews WHERE document_id=? AND document_version=?",
                       (row["id"], row["updated_at"])).fetchone()
    task = ai_task(db, row, confirmed_review=True)
    state = task["state"] if task else "idle"
    draft = json.loads(saved["draft"]) if saved else {}
    if row["kind"] == "policy":
        labels = insurance.FIELD_LABELS
        values = draft.get("policy", {})
    else:
        labels = {"kind": "资料类型", "hospital": "医院", "gross": "费用总额", "insurance": "医保支付",
                  "personal": "个人支付", **health.CLINICAL_LABELS}
        values = dict(draft, **draft.get("clinical", {}))
        if values.get("kind") in TYPES:
            values["kind"] = TYPES[values["kind"]]
    comparisons = [(label, str(reviewed_fields.get(key) or ""), values[key])
                   for key, label in labels.items() if values.get(key)]
    return {"state": state, "comparisons": comparisons, "has_result": saved is not None,
            "readable": bool(row["ocr_text"].strip())}


def upload_work_key(member_id, hashes):
    fingerprint = hashlib.sha256(":".join(sorted(hashes)).encode()).hexdigest()
    return f"upload:{member_id}:{fingerprint}"


def link_visit_receipts(db, job_id):
    # Link expense drafts to a clinical record only when they share a visit group.
    rows = db.execute("""SELECT id,kind,visit_key FROM documents WHERE upload_job_id=? ORDER BY id""",
                      (job_id,)).fetchall()
    roots = {}
    for row in rows:
        if row["visit_key"] and row["kind"] in ("record", "prescription", "checkup"):
            roots.setdefault(row["visit_key"], row["id"])
    db.executemany("UPDATE documents SET source_document_id=? WHERE id=?",
                   [(roots.get(row["visit_key"]), row["id"]) for row in rows if row["kind"] == "receipt"])


def process_upload_job(path, job):
    payload = json.loads(job["payload"])
    with closing(open_db(path)) as db, closing(sqlite3.connect("")) as scans:
        config = load_ai_config(db)
        use_ai = bool(payload["use_ai"] and config["provider"] != "off")
        assignment_pending = bool(payload.get("assignment_pending"))
        scans.execute("CREATE TABLE media(position INTEGER PRIMARY KEY, preview BLOB NOT NULL, thumbnail BLOB, rendered BLOB)")
        files = db.execute("SELECT position,filename,corners FROM upload_items WHERE job_id=? ORDER BY position",
                           (job["id"],)).fetchall()
        if not files:
            raise ValueError("暂时无法读取这次上传的文件，请重新选择。")

        def read_original(position):
            row = db.execute("SELECT original FROM upload_items WHERE job_id=? AND position=?",
                             (job["id"], position)).fetchone()
            if row is None:
                raise RuntimeError("Upload file is no longer available")
            return row["original"]

        def read_media(photo):
            preview, thumbnail, rendered = scans.execute(
                "SELECT preview,thumbnail,rendered FROM media WHERE position=?",
                (photo.get("media_position", photo["position"]),)).fetchone()
            return rendered if rendered is not None else read_original(photo["file_position"]), preview, thumbnail

        processed = []
        scanned_pages = 0
        pdf_files = {}
        for index, file in enumerate(files):
            position = file["position"]
            raw = read_original(position)
            corners = json.loads(file["corners"]) if file["corners"] else None
            pdf = is_pdf(raw, file["filename"])
            available = MAX_BATCH_PHOTOS - scanned_pages - (len(files) - index - 1)
            ocr_started = monotonic_time.monotonic()
            try:
                sequence = (render_pdf_pages(raw, file["filename"], available) if pdf
                            else (process_photo(raw, file["filename"], corners),))
                for photo in sequence:
                    original = photo.pop("original", None)
                    if pdf:
                        pdf_files[photo["pdf_sha"]] = (position, file["filename"])
                    page_position = scanned_pages
                    scanned_pages += 1
                    scans.execute("INSERT INTO media VALUES (?,?,?,?)",
                                  (page_position, photo.pop("preview"), photo.pop("thumbnail", None), original if pdf else None))
                    segments = (batch_grouping.split_pdf_page_text(photo["text"])
                                if pdf else [])
                    if segments:
                        for part, (day, text) in enumerate(segments):
                            digest = hashlib.sha256(f"{photo['sha']}:visit:{day}:{part}".encode()).hexdigest()
                            processed.append(dict(photo, sha=digest, text=text, visit_date=day,
                                                  position=len(processed), media_position=page_position,
                                                  file_position=position))
                    else:
                        processed.append(dict(photo, position=len(processed), media_position=page_position,
                                              file_position=position))
            except Exception as error:
                diagnostics.exception(Path(path).parent, 'ocr', error, status='error',
                                      duration_ms=int((monotonic_time.monotonic() - ocr_started) * 1000))
                raise
            diagnostics.event(Path(path).parent, 'ocr', status='success',
                              duration_ms=int((monotonic_time.monotonic() - ocr_started) * 1000))
            with db:
                if not jobs.owns(db, job):
                    return
                db.execute("UPDATE background_jobs SET result=? WHERE id=?",
                           (json.dumps({"processed": index + 1, "total": len(files)}), job["id"]))
        smart = ("total" in payload or payload.get("policy_hint") or pdf_files or
                 any(batch_grouping.is_policy_page(photo["text"]) for photo in processed))
        organized = None
        if smart:
            with db:
                if not jobs.owns(db, job):
                    return
                db.execute("UPDATE background_jobs SET result=? WHERE id=?",
                           (json.dumps({"phase": "grouping", "processed": len(files), "total": len(files)}), job["id"]))
            # Re-check consent and provider because OCR can take several minutes.
            config = load_ai_config(db)
            use_ai = use_ai and config["provider"] != "off"
            with ai_providers.using(config):
                organized = batch_grouping.organize(processed, use_ai=use_ai, policy_hint=payload.get("policy_hint", False))
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not jobs.owns(db, job):
                return
            use_ai = use_ai and load_ai_config(db)["provider"] != "off"
            auto_review = use_ai and not assignment_pending
            matches = matching_photos(db, payload["member_id"], [photo["sha"] for photo in processed],
                                      assignment_pending=assignment_pending)
            if organized is None:
                groups = [{"photos": group} for group in upload_groups([photo for photo in processed if photo["sha"] not in matches])]
            else:
                groups = []
                for group in organized:
                    pages = [photo for photo in group["photos"] if photo["sha"] not in matches]
                    if pages:
                        groups.append(dict(group, photos=pages))
            stamp = now().isoformat()
            doc_ids = []
            candidates = photo_text_candidates(db, payload["member_id"])
            saved_pdfs = set()
            for group in groups:
                for photo in group["photos"]:
                    digest = photo.get("pdf_sha")
                    if digest and digest not in saved_pdfs:
                        original_position, filename = pdf_files[digest]
                        db.execute("INSERT OR IGNORE INTO pdf_sources VALUES (?,?,?)",
                                   (digest, filename, read_original(original_position)))
                        saved_pdfs.add(digest)
                options = {}
                if organized is not None:
                    visit = group["visit"]
                    options = dict(kind=group["kind"], upload_job_id=job["id"],
                                   visit_key=f"{job['id']}:{visit}" if visit is not None else None,
                                   review=group["review"], document_date=(
                                       "" if group["review"] in batch_grouping.REVIEW_KEEP_DATE_UNKNOWN else group.get("date") or None))
                source = doc_ids[0] if doc_ids and organized is None else None
                doc_id, pending = save_upload_group(db, group["photos"], payload["member_id"], payload["uploader"],
                                                    stamp, use_ai and not auto_review,
                                                    source, candidates, read_media, **options)
                if pending:
                    enqueue_ai(db, doc_id, stamp)
                doc_ids.append(doc_id)
            if assignment_pending:
                db.executemany("UPDATE documents SET assignment_pending=1,upload_job_id=? WHERE id=?",
                               [(job["id"], identifier) for identifier in doc_ids])
            if organized is not None:
                link_visit_receipts(db, job["id"])
            first = doc_ids[0] if doc_ids else next(iter(matches.values()), None)
            if first is None:
                raise ValueError("资料保存未完成，请重试。")
            result = {"doc_id": first, "documents": len(groups),
                      "skipped": len(processed) - sum(len(group["photos"]) for group in groups)}
            if auto_review and doc_ids:
                run_id = archive_review.UPLOAD_RUN_PREFIX + job["id"]
                archive_review.enqueue_batches(db, run_id, doc_ids)
                result["automatic_review"] = run_id
            if organized is not None and len(doc_ids) > 1:
                result["review_job"] = job["id"]
            jobs.complete(db, job, result)
            db.execute("DELETE FROM upload_items WHERE job_id=?", (job["id"],))
            failed = db.execute("SELECT id FROM background_jobs WHERE work_key=? AND state='failed'",
                                (job["work_key"],)).fetchall()
            for previous in failed:
                db.execute("UPDATE background_jobs SET state='done',result=?,error='',updated_at=? WHERE id=?",
                           (json.dumps(result), jobs.timestamp(), previous["id"]))
                db.execute("DELETE FROM upload_items WHERE job_id=?", (previous["id"],))


def matching_photos(db, member_id, hashes, exclude_id=0, *, assignment_pending=False):
    if not hashes:
        return {}
    slots = ",".join("?" for _ in hashes)
    rows = db.execute(
        f"""SELECT p.sha, d.id FROM photos p JOIN documents d ON d.id = p.document_id
            WHERE d.member_id = ? AND d.id <> ? AND d.assignment_pending = ? AND p.sha IN ({slots})
            ORDER BY d.confirmed_at IS NULL, d.id, p.id""",
        (member_id, exclude_id, int(assignment_pending), *hashes),
    )
    matches = {}
    for row in rows:
        matches.setdefault(row["sha"], row["id"])
    return matches


def photo_text_candidates(db, member_id):
    rows = db.execute("""SELECT p.id, p.ocr_text FROM photos p JOIN documents d ON d.id=p.document_id
                         WHERE d.member_id=? AND p.ocr_text <> '' AND p.duplicate_photo_id IS NULL
                         ORDER BY d.confirmed_at IS NULL, p.id""", (member_id,))
    return [(row["id"], profile) for row in rows if (profile := page_text(row["ocr_text"])) is not None]


def expense_scope():
    db = database()
    current_year = now().year
    available = db.execute("""SELECT DISTINCT substr(doc_date, 1, 4) AS year FROM documents
        WHERE confirmed_at IS NOT NULL AND included = 1 AND doc_date <> ''""").fetchall()
    years = sorted({current_year, *(int(row["year"]) for row in available)}, reverse=True)
    year = request.args.get("year", current_year, type=int)
    if year not in years:
        year = current_year
    member = selected_member(request.args.get("member"))
    clause = "d.confirmed_at IS NOT NULL AND d.included = 1 AND d.doc_date >= ? AND d.doc_date < ?"
    params = [f"{year}-01-01", f"{year + 1}-01-01"]
    if member:
        clause += " AND d.member_id = ?"
        params.append(member["id"])
    payer = selected_member(request.args.get("payer"))
    if payer:
        clause += " AND COALESCE(p.id, u.id) = ?"
        params.append(payer["id"])
    rows = db.execute(DOC_QUERY + " WHERE " + clause + " ORDER BY d.doc_date DESC, d.id DESC", params).fetchall()
    return year, years, member, rows


def totals(rows):
    return {
        key: {
            "amount": sum(values) if values else None,
            "known": len(values),
            "missing": len(rows) - len(values),
        }
        for key in ("gross", "insurance", "personal")
        for values in [[row[key] for row in rows if row[key] is not None]]
    }


def create_app(data_dir=DEFAULT_DATA, secure=False, family_remote=False, run_background=True):
    if family_remote and not secure:
        raise ValueError("家庭远程入口需要 HTTPS。")
    cloud_sync.assert_local_data_dir(data_dir)
    diagnostics.configure(data_dir)
    diagnostics.event(data_dir, 'migration', status='started', service='database')
    try:
        path = initialize(Path(data_dir))
    except Exception as error:
        diagnostics.exception(data_dir, 'migration', error, status='error', service='database')
        raise
    diagnostics.event(data_dir, 'migration', status='success', service='database')
    with closing(open_db(path)) as db:
        secret = db.execute("SELECT value FROM settings WHERE key = 'session_secret'").fetchone()[0]
    app = Flask(__name__)
    # Flask normally writes exception messages and source lines to stderr. Those
    # may contain patient input; keep only the diagnostic module's safe frames.
    def safe_log_exception(exc_info):
        diagnostics.exception(path.parent, 'flask_exception', exc_info[1], status='error', service='http')
    app.log_exception = safe_log_exception
    app.config.update(
        DB_PATH=path, SECRET_KEY=secret, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SECURE=secure,
        SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=timedelta(days=7),
        MAX_CONTENT_LENGTH=MAX_PHOTOS * MAX_PHOTO + 128 * 1024, MAX_FORM_PARTS=24,
    )
    app.jinja_env.filters["money"] = format_money

    def work(job):
        with backup.data_access(path.parent):
            work_unlocked(job)

    def work_unlocked(job):
        with closing(open_db(path)) as worker_db:
            config = load_ai_config(worker_db)
        with ai_providers.using(config):
            if job["kind"] == "upload":
                process_upload_job(path, job)
            elif job["kind"] == "ai":
                payload = json.loads(job["payload"])
                finish = finish_confirmed_ai_review if payload.get("confirmed_review") else finish_ai_draft
                finish(path, payload["doc_id"], payload["version"], job)
            elif job["kind"] == archive_review.JOB_KIND:
                archive_review.process_batch(path, job, now, config=config)

    def wake_jobs():
        if run_background:
            jobs.start(path, work)

    @app.before_request
    def prepare():
        # Restore uses its own exclusive lock; every other request holds a shared lock.
        if request.endpoint != "cloud_restore":
            g.data_guard = backup.data_access(path.parent)
            g.data_guard.__enter__()
        else:
            request.max_content_length = 2 * 1024 * 1024 * 1024
        g.user = None
        g.lan_request = not family_remote and lan_access.is_lan_request(request)
        g.device_cookie = remote.LAN_DEVICE_COOKIE if g.lan_request else remote.DEVICE_COOKIE
        g.pairing_required = family_remote or g.lan_request
        ai_providers.configure(load_ai_config(database()))
        if request.endpoint in {"setup", "setup_step", "cloud_restore"} and not local_setup_request():
            abort(403, "首次设置只能在本机通过 http://127.0.0.1 打开。")
        if family_remote:
            expected = app.config.get('REMOTE_PUBLIC_HOST')
            parsed = urlsplit('https://' + request.host)
            if (expected and (parsed.hostname != expected or parsed.port not in {None, 443})) or request.headers.get('Origin', request.host_url.rstrip('/')) != request.host_url.rstrip('/') or request.headers.get('Sec-Fetch-Site', 'same-origin') == 'cross-site':
                abort(403, '外网访问地址或来源不正确。')
        if g.lan_request:
            import tailscale_access
            ts_request = bool(request.environ.get('family.tailscale_listener'))
            manager = app.extensions.get("tailscale_manager" if ts_request else "lan_manager")
            permitted = manager.bound_addresses if manager else app.config.get("LAN_TEST_ADDRESSES", [])
            access = tailscale_access if ts_request else lan_access
            if not access.enabled(database()) or not access.valid_request(
                request, permitted, app.config.get("LAN_PORT", 8787)
            ):
                abort(403, "家庭局域网访问未开启，或地址不属于这台 Mac。请在本机设置页检查。")
        if g.pairing_required:
            if request.endpoint in {"setup", "setup_step", "cloud_restore"}:
                abort(404)
            if request.endpoint not in {"static", "remote_pair"} and not remote.paired(
                database(), request.cookies.get(g.device_cookie, "")
            ):
                return redirect(url_for("remote_pair"), code=303)
        if "uid" in session and request.endpoint != "remote_pair":
            g.user = database().execute("""
                SELECT a.*, m.name FROM accounts a JOIN members m ON a.member_id = m.id
                WHERE a.id = ? AND a.auth_version = ?
            """, (session["uid"], session.get("version", -1))).fetchone()
        g.renew_device = bool(g.user and g.pairing_required and remote.renew_device(
            database(), request.cookies.get(g.device_cookie, "")))
        if request.method == "POST" and (g.user is not None or request.endpoint in {"setup", "setup_step", "login", "remote_pair", "cloud_restore"}):
            actual = request.form.get("csrf", "")
            if not session.get("csrf") or not hmac.compare_digest(session["csrf"].encode(), actual.encode()):
                abort(400, "页面已过期，请返回刷新后重试。")
        if request.endpoint != "static" and "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        if g.user and request.method == "POST" and request.endpoint in {"retry_ai", "retry_confirmed_ai"} and load_ai_config(database()).get("provider", "off") == "off":
            abort(400, "AI 整理已关闭，请由管理员在设置中选择并启用后重试。")
        if request.endpoint not in {"static", "setup", "setup_step", "login", "remote_pair", "cloud_restore"} and not database().execute(
            "SELECT 1 FROM accounts LIMIT 1"
        ).fetchone():
            return redirect(url_for("setup"), code=303)
        if g.user and g.user["admin"] and request.endpoint not in {"static", "setup", "setup_step", "login", "logout", "settings", "cloud_restore", "backup_key", "sync_settings", "backup_now", "backup_disable", "outside_settings", "outside_qr", "power_settings", "settings_center", "setup_complete", "diagnostics_preview", "diagnostics_export", "tutorial_page", "tutorial_image", "tutorial_index", "tutorial_reference"}:
            pending = database().execute("SELECT value FROM settings WHERE key='setup_step'").fetchone()
            if pending and pending[0] != "done":
                if not local_setup_request():
                    abort(403, "请在本机完成首次设置。")
                return redirect(url_for("setup_step", step=pending[0]), code=303)

    @app.teardown_appcontext
    def close_db(_error):
        if "db" in g:
            g.pop("db").close()
        if "data_guard" in g:
            g.pop("data_guard").__exit__(None, None, None)

    @app.after_request
    def response_headers(response):
        if request.method == "POST" and response.status_code < 400:
            sync_runtime.wake(path.parent)
        if getattr(g, "renew_device", False):
            response.set_cookie(g.device_cookie, request.cookies[g.device_cookie],
                                max_age=remote.DEVICE_TTL, secure=not g.lan_request, httponly=True, samesite="Lax", path="/")
        if request.endpoint == "photo" and response.status_code in {200, 304} and g.user:
            response.headers["Cache-Control"] = "private, no-cache, must-revalidate"
        elif request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        response.headers.update({
            "X-Content-Type-Options": "nosniff",
            # HTML form navigation with no-referrer serializes Origin as null.
            # Keep the real Origin for our forms without leaking URLs off-site.
            "Referrer-Policy": "same-origin",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; media-src 'self' blob:; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        })
        return response

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def show_error(error):
        messages = {400: error.description, 403: error.description if error.description != error.__class__.description else "此操作仅家庭管理员可用。",
                    404: "这份资料可能已移除。", 413: "照片太大，请确保每张小于 16 MB。"}
        upload_endpoints = {"upload", "start_upload_batch", "send_upload_chunk", "finish_upload_batch", "cancel_upload_batch"}
        if request.endpoint in upload_endpoints and request.accept_mimetypes.best == "application/json":
            return jsonify(error=messages[error.code]), error.code
        return render_template("error.html", message=messages[error.code]), error.code

    @app.context_processor
    def shared():
        context = {"types": UPLOAD_TYPES, "csrf": session.get("csrf", ""), "this_year": now().year,
                   "ui_version": "0.5.1", "lan_http": getattr(g, "lan_request", False), "ai_enabled": load_ai_config(database()).get("provider", "off") != "off"}
        if not g.user:
            return context
        navigation_people = members()
        member_id = session.get("view_member", "")
        if request.endpoint in {"archive", "expenses", "insurance_home"} or "member" in request.args:
            member_id = request.args.get("member", "")
        if request.view_args and "member_id" in request.view_args:
            member_id = request.view_args["member_id"]
        if request.endpoint in {"detail", "insurance_detail"}:
            record = database().execute("SELECT member_id FROM documents WHERE id=?",
                                        (request.view_args["doc_id"],)).fetchone()
            if record:
                member_id = record["member_id"]
        navigation_person = next((person for person in navigation_people
                                  if str(person["id"]) == str(member_id)), None)
        session["view_member"] = navigation_person["id"] if navigation_person else ""
        context.update(navigation_people=navigation_people, navigation_person=navigation_person)
        return context

    def start_session(account):
        session.clear()
        session["uid"] = account["id"]
        session["version"] = account["auth_version"]
        session["csrf"] = secrets.token_urlsafe(24)
        session.permanent = True

    @app.route("/remote-access", methods=["GET", "POST"])
    def remote_pair():
        if not g.pairing_required:
            abort(404)
        db = database()
        if remote.paired(db, request.cookies.get(g.device_cookie, "")):
            return redirect(url_for("home"), code=303)
        if request.method == "POST":
            token = remote.pair_device(db, request.form.get("code", ""))
            if not token:
                return render_template("remote_access.html", error="配对码无效或已过期，请向家人获取新的配对码。"), 403
            session.clear()
            response = redirect(url_for("login"), code=303)
            response.set_cookie(g.device_cookie, token, max_age=remote.DEVICE_TTL,
                                secure=not g.lan_request, httponly=True, samesite="Lax", path="/")
            return response
        return render_template("remote_access.html")

    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        db = database()
        if db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
            step = db.execute("SELECT value FROM settings WHERE key='setup_step'").fetchone()
            if g.user and g.user["admin"] and step and step[0] != "done":
                return redirect(url_for("setup_step", step=step[0]), code=303)
            return redirect(url_for("login"))
        error = ""
        if request.method == "POST":
            username, password = request.form.get("username", "").strip(), request.form.get("password", "")
            name = request.form.get("name", "").strip()
            try:
                validate_account(username, password)
                if not 1 <= len(name) <= 32:
                    raise ValueError("请填写您的姓名或家中称呼。")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                        raise ValueError("管理员已经建立，请登录。")
                    password_hash = generate_password_hash(password)
                    member = db.execute("INSERT INTO members(name) VALUES (?)", (name,)).lastrowid
                    account_id = db.execute("INSERT INTO accounts(member_id, username, password_hash, admin) VALUES (?, ?, ?, 1)",
                                            (member, username, password_hash)).lastrowid
                    db.execute("DELETE FROM settings WHERE key='setup_code'")
                    db.execute("INSERT OR REPLACE INTO settings VALUES ('setup_step','family')")
                start_session({"id": account_id, "auth_version": 0})
                return redirect(url_for("setup_step", step="family"), code=303)
            except ValueError as exc:
                error = str(exc)
        return render_template("auth.html", setup=True, error=error)

    def add_family_member(db, name):
        name = name.strip()
        if not 1 <= len(name) <= 32:
            raise ValueError("请填写 1–32 字的家人称呼。")
        with db:
            db.execute("INSERT INTO members(name) VALUES (?)", (name,))

    def ai_form_config():
        config = ai_providers.normalize_config({
            "provider": request.form.get("provider", "off"),
            "consent": request.form.get("consent") == "1",
            "base_url": request.form.get("base_url", "").strip(),
            "model": request.form.get("model", "").strip(),
            "codebuddy_profile": str(path.parent / 'ai' / 'codebuddy-profile'),
            "codebuddy_site": request.form.get("codebuddy_site", "cn"),
            "supplement": request.form.get("supplement", ai_providers.prompt_settings.load_note(path.parent)),
        })
        scope = str(path.resolve()) + "|" + config["provider"] + "|" + (config.get("codebuddy_site", "cn") if config['provider'] == 'codebuddy' else config.get("base_url", ""))
        config["keychain_account"] = "family-health-" + hashlib.sha256(scope.encode()).hexdigest()[:24] if config["provider"] in {"deepseek", "kimi", "custom", "codebuddy"} else ""
        if config["provider"] in {"codex", "antigravity", "codebuddy", "claude", "deepseek", "kimi", "custom"} and not config.get("consent"):
            raise ValueError("请先勾选同意云端 AI 的数据去向，或选择关闭及本机模型。")
        return config

    def save_ai_config(db, config):
        if config["provider"] in {"codex", "antigravity", "codebuddy", "claude"}:
            detected = next((item for item in ai_providers.detect(config) if item["id"] == config["provider"]), None)
            can_prepare = bool(config['provider'] == 'codebuddy' and detected and detected.get('config_save_allowed'))
            if not detected or (not detected["available"] and detected.get("state") != "not_logged_in" and not can_prepare):
                raise ValueError((detected or {}).get("reason") or "客户端不可用；请先安装并登录。")
        key = request.form.get("api_key", "").strip()
        if key:
            if config["provider"] not in {"deepseek", "kimi", "custom", "codebuddy"}:
                raise ValueError("只有 API 接口需要填写密钥。")
            if not ai_providers.save_key(config["keychain_account"], key):
                raise ValueError("钥匙串保存失败，设置未更改。请允许本机访问钥匙串后重试。")
            if config['provider'] == 'codebuddy':
                ai_providers.codebuddy.invalidate(config)
        elif request.form.get("delete_key") == "1":
            if not ai_providers.delete_key(config["keychain_account"]):
                raise ValueError("钥匙串删除失败，请重试。")
            if config['provider'] == 'codebuddy':
                ai_providers.codebuddy.invalidate(config)
        ai_providers.prompt_settings.save_note(path.parent, config.get('supplement', ''))
        with db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('ai_config',?)", (json.dumps({key: value for key, value in config.items() if key != 'supplement'}),))
        ai_providers.configure(config)

    def diagnostic_ai_category(result):
        category = result.get('category')
        if category in {'success', 'auth_required', 'timeout', 'quota', 'format_error', 'error', 'disabled', 'blocked'}:
            return category
        state = result.get('state', result.get('status', result.get('category', '')))
        if state in {'auth_required', 'unauthenticated', 'not_logged_in'}:
            return 'not_logged_in'
        if state in {'timeout', 'deadline'}:
            return 'timeout'
        if state in {'quota', 'quota_exceeded', 'rate_limit', 'rate_limited'}:
            return 'quota'
        if state in {'invalid_json', 'invalid_format', 'format_error'}:
            return 'format_error'
        return 'success' if result.get('ok', result.get('available', False)) else 'unavailable'

    def diagnostic_ai_test(config):
        started = monotonic_time.monotonic()
        try:
            result = ai_providers.test_connection(config)
        except Exception as error:
            diagnostics.exception(path.parent, 'ai_test', error, service='ai', status='error',
                                  duration_ms=int((monotonic_time.monotonic() - started) * 1000))
            raise
        diagnostics.event(path.parent, 'ai_test', service='ai',
                          status='success' if result.get('ok') else 'error',
                          category=diagnostic_ai_category(result),
                          duration_ms=int((monotonic_time.monotonic() - started) * 1000))
        return result

    def ai_page_context(db, *, initial=False, override=None):
        config = dict(override) if override is not None else load_ai_config(db)
        config['codebuddy_profile'] = str(path.parent / 'ai' / 'codebuddy-profile')
        config.setdefault('codebuddy_site', 'cn')
        detection_started = monotonic_time.monotonic()
        detected = ai_providers.detect(config)
        selected = next((item for item in detected if item['id'] == config.get('provider')), {})
        diagnostics.event(path.parent, 'ai_detection', service='ai',
                          status='success' if selected.get('available') else 'unavailable',
                          category=diagnostic_ai_category(selected),
                          duration_ms=int((monotonic_time.monotonic() - detection_started) * 1000))
        if initial and override is None and not db.execute("SELECT 1 FROM settings WHERE key='ai_config'").fetchone():
            first = next((item["id"] for item in detected if item["id"] in {"codex", "antigravity", "codebuddy", "claude"}
                          and item["available"]), "off")
            config.update(provider=first, consent=False)
        from ai_providers.prompts import catalog, VERSION
        from ai_providers.recommendations import RECOMMENDATIONS
        if override is None:
            config['supplement'] = ai_providers.prompt_settings.load_note(path.parent)
        return {"ai_config": config, "providers": detected, "prompt_catalog": catalog(), "prompt_version": VERSION,
                "ai_recommendations": RECOMMENDATIONS, "prompt_editable": not initial,
                "key_saved": bool(config.get("keychain_account") and ai_providers.has_key(config["keychain_account"]))}

    def codebuddy_login():
        if not local_setup_request():
            abort(403)
        from ai_providers import codebuddy
        import ai_login
        site = request.form.get('codebuddy_site', 'cn')
        if site not in {'cn', 'global'}:
            raise ValueError('CodeBuddy 站点不合法。')
        config = {'codebuddy_profile': str(path.parent / 'ai' / 'codebuddy-profile'),
                  'codebuddy_site': site}
        prepared = codebuddy.prepare_login(config)
        codebuddy.invalidate(config)
        ai_login.open_terminal(prepared, path.parent / 'ai' / 'login-launchers')
        flash('已打开终端。先退出 WorkBuddy 桌面版；终端问是否信任文件夹时选第 1 项，再输入 /login。浏览器登录后，终端里也要看到登录成功，再回到这里选择相同站点测试连接。作者实测尚未跑通，建议优先使用 Codex。', 'success')

    @app.route("/setup/<step>", methods=["GET", "POST"])
    @admin_required
    def setup_step(step):
        if step not in {"family", "ai", "storage"}:
            abort(404)
        db = database()
        current = db.execute("SELECT value FROM settings WHERE key='setup_step'").fetchone()
        if not current or current[0] == "done":
            return redirect(url_for("home"), code=303)
        if current[0] != step:
            return redirect(url_for("setup_step", step=current[0]), code=303)
        error, test_result = "", None
        if request.method == "POST":
            try:
                if request.form.get("action") == "skip":
                    following = {"family": "ai", "ai": "storage", "storage": "done"}[step]
                    skipped = db.execute("SELECT value FROM settings WHERE key='setup_skipped'").fetchone()
                    try:
                        skipped = json.loads(skipped[0]) if skipped else []
                    except ValueError:
                        skipped = []
                    if step not in skipped:
                        skipped.append(step)
                    with db:
                        db.execute("INSERT OR REPLACE INTO settings VALUES ('setup_skipped',?)", (json.dumps(skipped),))
                        db.execute("UPDATE settings SET value=? WHERE key='setup_step'", (following,))
                    return redirect(url_for("setup_complete") if following == "done" else url_for("setup_step", step=following), code=303)
                if step == "family":
                    name = request.form.get("name", "").strip()
                    if request.form.get("action") == "add":
                        add_family_member(db, name)
                        flash("家人档案已添加，可以继续添加。", "success")
                        return redirect(url_for("setup_step", step="family"), code=303)
                    following = "ai"
                elif step == "ai":
                    if request.form.get("action") == "codebuddy_login":
                        codebuddy_login()
                        return redirect(url_for("setup_step", step="ai"), code=303)
                    if request.form.get("action") == "refresh_detection":
                        ai_providers.cli_discovery.desktop_candidates.cache_clear()
                        return redirect(url_for("setup_step", step="ai"), code=303)
                    config = ai_form_config()
                    if request.form.get("action") == "test":
                        if request.form.get("api_key", "").strip():
                            raise ValueError("请先保存 API 密钥到钥匙串，再到设置页测试连接。")
                        test_result = diagnostic_ai_test(config)
                        return render_template("setup_wizard.html", step=step, error=error, test_result=test_result,
                                               **ai_page_context(db, initial=True, override=config))
                    save_ai_config(db, config)
                    following = "storage"
                else:
                    following = "done"
                with db:
                    db.execute("UPDATE settings SET value=? WHERE key='setup_step'", (following,))
                return redirect(url_for("setup_complete") if following == "done" else url_for("setup_step", step=following), code=303)
            except sqlite3.IntegrityError:
                error = "这个家人称呼已经存在。"
            except ValueError as exc:
                error = str(exc)
        return render_template("setup_wizard.html", step=step, error=error, test_result=test_result,
                               people=members(), data_location=str(path.parent), **ai_page_context(db, initial=True))

    @app.context_processor
    def lan_context():
        if request.endpoint != "settings":
            return {}
        manager = app.extensions.get("lan_manager")
        available = manager.bound_addresses if manager else []
        port = app.config.get("LAN_PORT", 8787)
        device_rows = database().execute(
            "SELECT id,label,device_hash IS NOT NULL AS paired FROM remote_devices WHERE expires_at>? ORDER BY id DESC",
            (int(now().timestamp()),)).fetchall() if local_setup_request() else []
        return {"lan_enabled": lan_access.enabled(database()),
                "lan_addresses": [f"http://{address}:{port}/remote-access" for address in available],
                "lan_error": app.config.get("LAN_START_ERROR", ""), "lan_devices": device_rows,
                "lan_invite": session.pop("lan_invite", ""), "lan_local": local_setup_request()}

    @app.post("/settings/lan")
    @admin_required
    def lan_settings():
        if not local_setup_request():
            abort(403, "请在本机 http://127.0.0.1 设置家庭局域网访问。")
        manager = app.extensions.get("lan_manager")
        action = request.form.get("action", "toggle")
        try:
            if action == "toggle":
                allow = request.form.get("lan_enabled") == "1"
                if manager is None:
                    raise ValueError("当前启动方式没有管理局域网监听，请重新打开应用。")
                manager.configure(allow)
                try:
                    with database() as db:
                        db.execute("INSERT OR REPLACE INTO settings VALUES ('lan_enabled',?)", ('1' if allow else '0',))
                except Exception:
                    manager.configure(not allow)
                    raise
                app.config.pop("LAN_START_ERROR", None)
                flash("家庭局域网访问已开启。手机还需配对并用家人账号登录。" if allow else "家庭局域网访问已关闭。", "success")
            elif action == "invite":
                if not lan_access.enabled(database()):
                    raise ValueError("请先开启家庭局域网访问。")
                session["lan_invite"] = remote.new_invite(database(), request.form.get("label", ""))
            elif action == "revoke":
                with database() as db:
                    db.execute("DELETE FROM remote_devices WHERE id=?", (request.form.get("device_id", ""),))
                flash("设备授权已撤销。该设备需要重新配对。", "success")
            else:
                abort(400)
        except ValueError as error:
            flash(str(error), "error")
        return redirect(url_for("settings"), code=303)

    @app.get("/settings/lan-qr/<int:index>")
    @admin_required
    def lan_qr(index):
        if not local_setup_request():
            abort(403)
        manager = app.extensions.get("lan_manager")
        choices = manager.bound_addresses if manager else []
        if not lan_access.enabled(database()) or index >= len(choices):
            abort(404)
        url = f"http://{choices[index]}:{app.config.get('LAN_PORT', 8787)}/remote-access"
        return Response(lan_access.qr_svg(url), mimetype="image/svg+xml")

    @app.route("/settings", methods=["GET", "POST"])
    @admin_required
    def settings():
        db = database()
        error, test_result, submitted = "", None, None
        remote_row = db.execute("SELECT value FROM settings WHERE key='remote_config'").fetchone()
        try:
            remote_config = json.loads(remote_row[0]) if remote_row else {}
        except ValueError:
            remote_config = {}
        if request.method == "POST":
            try:
                action = request.form.get("action", "save")
                if action == "refresh_detection":
                    ai_providers.cli_discovery.desktop_candidates.cache_clear()
                    return redirect(url_for("settings"), code=303)
                elif action == 'codebuddy_login':
                    codebuddy_login()
                elif action in {'note_save', 'note_reset'}:
                    if not local_setup_request():
                        abort(403)
                    ai_providers.prompt_settings.save_note(path.parent, '' if action == 'note_reset' else request.form.get('supplement', ''))
                    flash('已恢复默认整理指令，补充说明已清空。' if action == 'note_reset' else '补充说明已保存在这台 Mac。', 'success')
                elif action == "remote":
                    remote_config = {key: request.form.get(key, "").strip() for key in (
                        "public_url", "tunnel_name", "backend_label", "tunnel_label", "maintenance_label", "local_url")}
                    remote_config["enabled"] = request.form.get("remote_enabled") == "1"
                    for key in ("backend_label", "tunnel_label", "maintenance_label", "tunnel_name"):
                        if remote_config[key] and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", remote_config[key]):
                            raise ValueError("隧道名和服务标签只能包含英文字母、数字、下划线、点和连字符。")
                    public = urlsplit(remote_config["public_url"])
                    if remote_config["public_url"] and (public.scheme != "https" or not public.hostname or public.username
                                                         or public.password or public.query or public.fragment):
                        raise ValueError("远程网址应为不含账号、密码及查询参数的 HTTPS 地址。")
                    local_url = remote_config["local_url"] or "http://127.0.0.1:8787/remote-access"
                    local = urlsplit(local_url)
                    if local.scheme != "http" or local.hostname != "127.0.0.1" or local.username or local.password or local.query or local.fragment:
                        raise ValueError("本机维护地址必须使用 http://127.0.0.1。")
                    remote_config["local_url"] = local_url
                    if remote_config["enabled"] and not all(remote_config[key] for key in (
                        "public_url", "tunnel_name", "backend_label", "tunnel_label", "maintenance_label")):
                        raise ValueError("开启远程维护前，请填写远程网址、隧道名和全部服务标签。")
                    with db:
                        db.execute("INSERT OR REPLACE INTO settings VALUES ('remote_config',?)", (json.dumps(remote_config),))
                    flash("远程配置已保存；此页面不会安装或启动任何后台服务。", "success")
                    return redirect(url_for('settings'), code=303)
                else:
                    config = ai_form_config()
                    submitted = config
                    if action == "test":
                        if request.form.get("api_key", "").strip():
                            raise ValueError("请先保存 API 密钥到钥匙串，再测试连接。")
                        test_result = diagnostic_ai_test(config)
                    elif action == "save":
                        save_ai_config(db, config)
                        flash("AI 设置已保存。", "success")
                    else:
                        abort(400)
            except ValueError as exc:
                error = str(exc)
        context = ai_page_context(db, override=submitted)
        return render_template("settings.html", error=error, test_result=test_result, remote_config=remote_config,
                               data_location=str(path.parent), **context)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user:
            return redirect(url_for("home"))
        db = database()
        if not db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
            return redirect(url_for("setup"))
        error = ""
        if request.method == "POST":
            stamp = now()
            name = request.form.get("username", "").strip()
            device = request.cookies.get(g.device_cookie, "") if g.pairing_required else ""
            origin = remote.digest(device) if device else request.remote_addr or "unknown"
            ip = hashlib.sha256((name.casefold() + "|" + origin).encode()).hexdigest()
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM login_attempts WHERE tried_at < ?", ((stamp - timedelta(minutes=10)).isoformat(),))
                attempts = db.execute("SELECT COUNT(*) FROM login_attempts WHERE ip = ?", (ip,)).fetchone()[0]
                if attempts < 12:
                    db.execute("INSERT INTO login_attempts VALUES (?, ?)", (ip, stamp.isoformat()))
            if attempts >= 12:
                error = "尝试次数过多，请 10 分钟后再试。"
            else:
                password = request.form.get("password", "")
                account = db.execute("SELECT * FROM accounts WHERE username = ?", (name,)).fetchone()
                if account and len(password) <= 128 and check_password_hash(account["password_hash"], password):
                    with db:
                        db.execute("DELETE FROM login_attempts WHERE ip = ?", (ip,))
                    start_session(account)
                    return redirect(url_for("home"))
                error = "登录名或密码不正确。"
        return render_template("auth.html", setup=False, error=error)

    @app.post("/logout")
    @account_required
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    @account_required
    def home():
        return redirect(url_for("archive", member=session.get("view_member", "")))

    @app.route("/upload", methods=["GET", "POST"])
    @account_required
    def upload():
        db = database()
        values = request.form if request.method == "POST" else request.args
        person = selected_member(values.get("member"))
        member_id = person["id"] if person else g.user["member_id"]
        policy_hint = values.get("type") == "policy"
        error = ""
        if request.method == "POST":
            wants_json = request.accept_mimetypes.best == "application/json"

            def upload_result(doc_id):
                target = document_target(doc_id)
                return jsonify(next=target) if wants_json else redirect(target)

            files = [image for image in request.files.getlist("photos") if image.filename]
            if not person:
                error = "请选择资料所属的家人。"
            elif not 1 <= len(files) <= MAX_PHOTOS:
                error = "请上传 1–4 张照片。"
            else:
                try:
                    raw_photos = [(file.stream.read(MAX_PHOTO + 1), file.filename) for file in files]
                    if any(not raw or len(raw) > MAX_PHOTO for raw, _ in raw_photos):
                        raise ValueError("每张照片需小于 16 MB，且文件不能为空。")
                    camera_corners = photo_corner_groups(request.form.get("photo_corners", ""), len(raw_photos))
                    unique_photos = {}
                    for (raw, filename), corners in zip(raw_photos, camera_corners):
                        unique_photos.setdefault(hashlib.sha256(raw).hexdigest(), (raw, filename, corners))
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        matches = matching_photos(db, member_id, unique_photos)
                        if all(digest in matches for digest in unique_photos):
                            flash("照片已在这位家人的档案里，已打开已有资料。", "notice")
                            return upload_result(next(iter(matches.values())))
                        work_key = upload_work_key(member_id, unique_photos)
                        upload_options = {"member_id": member_id, "uploader": g.user["id"],
                                          "use_ai": request.form.get("codex") == "1" and load_ai_config(database()).get("provider", "off") != "off"}
                        if policy_hint:
                            upload_options["policy_hint"] = True
                        job_id, created = jobs.enqueue(db, "upload", work_key, upload_options)
                        if created:
                            for index, (raw, filename, corners) in enumerate(unique_photos.values()):
                                db.execute("""INSERT INTO upload_items(job_id,position,filename,original,corners)
                                              VALUES(?,?,?,?,?)""",
                                           (job_id, index, filename[:180], raw, json.dumps(corners) if corners else None))
                    wake_jobs()
                    target = url_for("upload_progress", job_id=job_id)
                    return jsonify(next=target) if wants_json else redirect(target)
                except ValueError as exc:
                    error = str(exc)
            if wants_json:
                return jsonify(error=error), 422
        return render_template("upload.html", people=members(), member_id=member_id, error=error,
                               policy_hint=policy_hint, nav="upload")

    def owned_upload_batch(db, batch_id):
        task = db.execute("SELECT * FROM background_jobs WHERE id=? AND kind='upload'", (batch_id,)).fetchone()
        payload = json.loads(task["payload"]) if task else {}
        if "total" not in payload or payload.get("uploader") != g.user["id"]:
            abort(404)
        return task, payload

    def document_target(doc_id):
        row = database().execute("SELECT kind FROM documents WHERE id=?", (doc_id,)).fetchone()
        endpoint = "insurance_detail" if row and row["kind"] == "policy" else "detail"
        return url_for(endpoint, doc_id=doc_id)

    def upload_target(result):
        if result.get("review_job"):
            return url_for("review_upload_batch", job_id=result["review_job"])
        return document_target(result["doc_id"])

    def batch_result(task):
        result = json.loads(task["result"])
        if task["state"] == "done" and result.get("automatic_review"):
            return jsonify(next=url_for("upload_progress", job_id=task["id"]))
        if task["state"] == "done" and result.get("doc_id"):
            return jsonify(next=upload_target(result))
        return jsonify(next=url_for("upload_progress", job_id=result.get("job_id", task["id"])))

    @app.post("/upload-batches")
    @account_required
    def start_upload_batch():
        batch_id = request.form.get("batch_id", "")
        count = request.form.get("count", "")
        person = selected_member(request.form.get("member"))
        if not person or not re.fullmatch(r"[0-9a-f]{32}", batch_id):
            return jsonify(error="请选择资料所属的家人，再试一次。"), 422
        if not re.fullmatch(r"[0-9]{1,3}", count) or not 1 <= int(count) <= MAX_BATCH_PHOTOS:
            return jsonify(error=f"请一次选择 1–{MAX_BATCH_PHOTOS} 张照片。"), 422
        payload = {"member_id": person["id"], "uploader": g.user["id"], "total": int(count),
                   "use_ai": request.form.get("codex") == "1" and load_ai_config(database()).get("provider", "off") != "off"}
        if request.form.get("type") == "policy":
            payload["policy_hint"] = True
        db = database()
        with db:
            db.execute("BEGIN IMMEDIATE")
            # Only abandoned, unsubmitted transfers expire. Queued and failed recognition jobs keep their originals.
            cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
            db.execute("DELETE FROM background_jobs WHERE state='staging' AND updated_at<?", (cutoff,))
            if db.execute("SELECT 1 FROM background_jobs WHERE id=?", (batch_id,)).fetchone():
                task, old_payload = owned_upload_batch(db, batch_id)
                if old_payload != payload:
                    return jsonify(error="照片或上传设置已变更，请重新开始上传。"), 409
                if task["state"] != "staging":
                    return batch_result(task)
            else:
                current = db.execute("""SELECT COUNT(*) FROM background_jobs WHERE state='staging'
                                        AND json_extract(payload, '$.uploader')=?""", (g.user["id"],)).fetchone()[0]
                if current >= 8:
                    return jsonify(error="还有几组照片正在上传，请先完成其他页面的上传再试。"), 409
                stamp = jobs.timestamp()
                db.execute("""INSERT INTO background_jobs(id,kind,work_key,payload,state,created_at,updated_at)
                              VALUES (?,'upload',?,?,'staging',?,?)""",
                           (batch_id, "stage:" + batch_id, json.dumps(payload), stamp, stamp))
            received = db.execute("SELECT COUNT(*) FROM upload_items WHERE job_id=?", (batch_id,)).fetchone()[0]
        return jsonify(received=received)

    @app.post("/upload-batches/<batch_id>/photos")
    @account_required
    def send_upload_chunk(batch_id):
        db = database()
        owned_upload_batch(db, batch_id)
        offset = request.form.get("offset", "")
        files = [photo for photo in request.files.getlist("photos") if photo.filename]
        if not re.fullmatch(r"[0-9]{1,3}", offset) or not 1 <= len(files) <= MAX_PHOTOS:
            return jsonify(error="这部分照片未能接收，请继续上传。"), 422
        offset = int(offset)
        try:
            hints = photo_corner_groups(request.form.get("photo_corners", ""), len(files), strict=True)
            pages = []
            for index, (photo, corners) in enumerate(zip(files, hints), start=offset):
                raw = photo.stream.read(MAX_PHOTO + 1)
                if not raw or len(raw) > MAX_PHOTO:
                    return jsonify(error="每张照片最多 16 MB，且文件不能为空。"), 422
                pages.append((batch_id, index, photo.filename[:180], raw, json.dumps(corners) if corners else None,
                              hashlib.sha256(raw).hexdigest()))
        except ValueError as error:
            return jsonify(error=str(error)), 422
        size = sum(len(page[3]) for page in pages)
        if size > MAX_CHUNK_BYTES:
            return jsonify(error="这部分照片过大，请重新选取或缩小照片后上传。"), 413
        with db:
            db.execute("BEGIN IMMEDIATE")
            task, payload = owned_upload_batch(db, batch_id)
            if task["state"] != "staging":
                return batch_result(task)
            end = offset + len(pages)
            received, stored = db.execute("""SELECT COUNT(*),COALESCE(SUM(length(original)),0)
                                              FROM upload_items WHERE job_id=?""", (batch_id,)).fetchone()
            if offset > received or end > payload["total"]:
                return jsonify(error="此部分照片顺序不符，请继续上传。"), 409
            if offset < received:
                saved = db.execute("""SELECT sha, filename, corners FROM upload_items
                                      WHERE job_id=? AND position>=? AND position<? ORDER BY position""",
                                   (batch_id, offset, end)).fetchall()
                if [tuple(row) for row in saved] != [(page[5], page[2], page[4]) for page in pages]:
                    return jsonify(error="这部分照片与已上传的内容不一致。"), 409
                return jsonify(received=received)
            if stored + size > MAX_BATCH_BYTES:
                return jsonify(error="这组照片总大小超过 512 MB，请拆成两次上传。"), 413
            db.executemany("INSERT INTO upload_items(job_id,position,filename,original,corners,sha) VALUES (?,?,?,?,?,?)", pages)
            db.execute("UPDATE background_jobs SET updated_at=? WHERE id=?", (jobs.timestamp(), batch_id))
        return jsonify(received=end)

    @app.post("/upload-batches/<batch_id>/finish")
    @account_required
    def finish_upload_batch(batch_id):
        db = database()
        with db:
            db.execute("BEGIN IMMEDIATE")
            task, payload = owned_upload_batch(db, batch_id)
            if task["state"] != "staging":
                return batch_result(task)
            pages = db.execute("SELECT sha,position FROM upload_items WHERE job_id=? ORDER BY position", (batch_id,)).fetchall()
            if len(pages) != payload["total"]:
                return jsonify(error="还有照片没有传完，请继续上传。"), 409

            unique = {}
            duplicates = []
            for page in pages:
                if page["sha"] in unique:
                    duplicates.append((batch_id, page["position"]))
                else:
                    unique[page["sha"]] = page["position"]
            key = upload_work_key(payload["member_id"], unique)
            matches = matching_photos(db, payload["member_id"], unique)
            active = db.execute("""SELECT id FROM background_jobs WHERE work_key=?
                                   AND state IN ('queued','running')""", (key,)).fetchone()
            if len(matches) == len(unique):
                state, result = "done", {"doc_id": matches[next(iter(unique))]}
                flash("照片已在这位家人的档案里，已打开已有资料。", "notice")
            elif active:
                state, result = "forwarded", {"job_id": active["id"]}
            else:
                state, result = "queued", {"processed": 0, "total": len(unique)}

            if state == "queued":
                db.executemany("DELETE FROM upload_items WHERE job_id=? AND position=?", duplicates)
            else:
                db.execute("DELETE FROM upload_items WHERE job_id=?", (batch_id,))
            db.execute("UPDATE background_jobs SET state=?,work_key=?,result=?,updated_at=? WHERE id=?",
                       (state, key, json.dumps(result), jobs.timestamp(), batch_id))
        if state == "queued":
            wake_jobs()
        return batch_result(dict(task, state=state, result=json.dumps(result)))

    @app.post("/upload-batches/<batch_id>/cancel")
    @account_required
    def cancel_upload_batch(batch_id):
        db = database()
        with db:
            db.execute("BEGIN IMMEDIATE")
            task, _ = owned_upload_batch(db, batch_id)
            if task["state"] != "staging":
                return batch_result(task)
            db.execute("DELETE FROM background_jobs WHERE id=?", (batch_id,))
        return jsonify(cancelled=True)

    @app.route("/upload-job/<job_id>", methods=["GET", "POST"])
    @account_required
    def upload_progress(job_id):
        db = database()
        task = db.execute("SELECT * FROM background_jobs WHERE id=? AND kind='upload'", (job_id,)).fetchone()
        if not task or task["state"] == "staging":
            abort(404)
        if task["state"] == "forwarded":
            if request.accept_mimetypes.best == "application/json":
                return batch_result(task)
            return redirect(url_for("upload_progress", job_id=json.loads(task["result"])["job_id"]), code=303)
        # Family members share medical documents, including their processing state.
        if request.method == "POST" and task["state"] == "failed":
            with db:
                db.execute("BEGIN IMMEDIATE")
                active = db.execute("SELECT id FROM background_jobs WHERE work_key=? AND state IN ('queued','running')",
                                    (task["work_key"],)).fetchone()
                if active:
                    return redirect(url_for("upload_progress", job_id=active["id"]))
                db.execute("""UPDATE background_jobs SET state='queued',attempts=0,available_at=0,error='',updated_at=?
                              WHERE id=? AND state='failed'""", (jobs.timestamp(), job_id))
            wake_jobs()
            return redirect(url_for("upload_progress", job_id=job_id))
        result = json.loads(task["result"])
        run_id = result.get("automatic_review")
        if run_id:
            if request.method == "POST":
                if load_ai_config(db)["provider"] == "off":
                    flash("请先在设置中启用 AI 整理。", "notice")
                    return redirect(url_for("upload_progress", job_id=job_id), code=303)
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    archive_review.retry_upload(db, run_id)
                wake_jobs()
                return redirect(url_for("upload_progress", job_id=job_id), code=303)
            review = archive_review.progress(db, run_id=run_id)
            if review and review["reviewed"] < review["total"]:
                failed = review["reviewed"] + review["failed"] == review["total"]
                state = "failed" if failed else "running" if review["running"] else "queued"
                message = "AI 核对暂未全部完成，原件已保存，可以重试。" if failed else ""
                progress = {"phase": "review", "processed": review["reviewed"], "total": review["total"]}
                if request.accept_mimetypes.best == "application/json":
                    return jsonify(state=state, error=message, **progress)
                return render_template("upload_progress.html", nav="upload",
                                       task={"id": job_id, "state": state, "error": message},
                                       progress=progress, auto_review=True)
            if not review:
                return redirect(url_for("archive"), code=303)
        if task["state"] == "done" and result.get("doc_id"):
            target = upload_target(result)
            if request.accept_mimetypes.best == "application/json":
                return jsonify(state="done", next=target)
            return redirect(target)
        if request.accept_mimetypes.best == "application/json":
            return jsonify(state=task["state"], error=task["error"], **result)
        payload = json.loads(task["payload"])
        auto_review = bool(payload.get("use_ai") and not payload.get("assignment_pending")
                           and load_ai_config(db)["provider"] != "off")
        return render_template("upload_progress.html", nav="upload", task=task, progress=result,
                               auto_review=auto_review)

    @app.get("/family/switch")
    @account_required
    def switch_member():
        value = request.args.get("member", "")
        person = selected_member(value)
        if value and not person:
            abort(404, "找不到这位家人。")
        section = request.args.get("section", "album")
        member_id = person["id"] if person else ""
        if section in {"assessment", "summary"}:
            if not person:
                return redirect(url_for("family", _anchor="family-profiles"), code=303)
            endpoint = "assessment" if section == "assessment" else "care_summary"
            return redirect(url_for(endpoint, member_id=member_id), code=303)
        endpoints = {"album": "archive", "cost": "expenses", "insurance": "insurance_home",
                     "upload": "upload", "family": "family", "family_admin": "family_admin"}
        params = {"member": member_id}
        if section == "upload" and request.args.get("type") == "policy":
            params["type"] = "policy"
        return redirect(url_for(endpoints.get(section, "archive"), **params), code=303)

    @app.get("/archive")
    @account_required
    def archive():
        db = database()
        state = request.args.get("state", "all")
        if state not in {"all", "pending", "confirmed"}:
            state = "all"
        kind = request.args.get("kind", "")
        person = selected_member(request.args.get("member"))
        keyword = request.args.get("q", "").strip()[:100]
        filters, parameters = ["d.kind <> 'policy'"], []
        if state == "pending":
            filters.append("d.confirmed_at IS NULL")
        if state == "confirmed":
            filters.append("d.confirmed_at IS NOT NULL")
        if kind in TYPES:
            filters.append("d.kind = ?")
            parameters.append(kind)
        if person:
            filters.append("d.member_id = ?")
            parameters.append(person["id"])
        if keyword:
            filters.append("(instr(d.title, ?) OR instr(d.hospital, ?) OR instr(d.notes, ?) OR instr(d.ocr_text, ?) OR instr(d.receipt_no, ?))")
            parameters.extend([keyword] * 5)
        clause = " WHERE " + " AND ".join(filters) if filters else ""
        limit = 30
        page = max(1, min(100000, request.args.get("page", 1, type=int)))
        rows = db.execute(DOC_QUERY + clause + " ORDER BY COALESCE(NULLIF(d.doc_date, ''), substr(d.created_at, 1, 10)) DESC, d.id DESC LIMIT ? OFFSET ?",
                          (*parameters, limit + 1, (page - 1) * limit)).fetchall()
        album_groups = []
        for row in rows[:limit]:
            album_date = row["doc_date"] or row["created_at"][:10]
            if not album_groups or album_groups[-1]["date"] != album_date:
                album_groups.append({"date": album_date, "rows": []})
            album_groups[-1]["rows"].append(row)
        count = db.execute("SELECT COUNT(*) FROM documents d" + clause, parameters).fetchone()[0]
        selection = {"state": state, "kind": kind, "member": person["id"] if person else "", "q": keyword}
        uploads = db.execute("SELECT id,payload,state FROM background_jobs WHERE kind='upload' AND state IN ('queued','running','failed') ORDER BY created_at DESC LIMIT 20").fetchall()
        uploads = [task for task in uploads if not person or json.loads(task["payload"])["member_id"] == person["id"]]
        member_id = person["id"] if person else None
        review_uploads = db.execute("""
            SELECT substr(a.run_id, 8) AS id, max(j.state='failed') AS failed
            FROM archive_ai_checks a JOIN documents d ON d.id=a.document_id
            JOIN background_jobs j ON j.id=a.job_id
            WHERE a.run_id LIKE 'upload:%' AND a.reviewed_at IS NULL AND (? IS NULL OR d.member_id=?)
            GROUP BY a.run_id ORDER BY max(d.created_at) DESC
        """, (member_id, member_id)).fetchall()
        auto_pending = {row[0] for row in db.execute("""SELECT document_id FROM archive_ai_checks
                       WHERE run_id LIKE 'upload:%' AND reviewed_at IS NULL""")}
        return render_template("archive.html", nav="archive", rows=rows[:limit], people=members(),
                               selection=selection, page=page, more=len(rows) > limit,
                               album_groups=album_groups, document_count=count, uploads=uploads,
                               review_uploads=review_uploads, auto_pending=auto_pending,
                               review_progress=archive_review.progress(db, member_id))

    @app.route("/upload-job/<job_id>/review", methods=["GET", "POST"])
    @account_required
    def review_upload_batch(job_id):
        db = database()
        task = db.execute("SELECT * FROM background_jobs WHERE id=? AND kind='upload' AND state='done'", (job_id,)).fetchone()
        if not task:
            abort(404)
        auto_review = bool(json.loads(task["result"]).get("automatic_review"))

        def snapshot():
            rows = db.execute(DOC_QUERY + " WHERE d.upload_job_id=? ORDER BY d.id", (job_id,)).fetchall()
            pages = {row["id"]: document_photos(row["id"]) for row in rows}
            version = hashlib.sha256(repr([(row["id"], row["updated_at"], row["visit_key"],
                                            [page["id"] for page in pages[row["id"]]]) for row in rows]).encode()).hexdigest()
            can_edit = bool(not auto_review and rows and (g.user["admin"] or all(row["uploader"] == g.user["id"] for row in rows))
                            and all(not row["confirmed_at"] and row["updated_at"] == row["created_at"] for row in rows))
            return rows, pages, version, can_edit

        rows, pages, version, can_edit = snapshot()
        if not rows:
            return redirect(url_for("archive"), code=303)
        if request.method == "POST":
            with db:
                db.execute("BEGIN IMMEDIATE")
                rows, pages, version, can_edit = snapshot()
                if not can_edit or request.form.get("version") != version:
                    abort(400, "资料已有更新，请刷新分组后再核对。")
                originals = {str(row["id"]): row for row in rows}
                groups = {}
                for row in rows:
                    key = str(row["id"])
                    for page in pages[row["id"]]:
                        target = request.form.get(f"page_{page['id']}", key)
                        if target not in originals and target != "new":
                            abort(400, "请选择这次上传中的资料组。")
                        groups.setdefault(target, []).append((row, page))

                visit_keys = {row["visit_key"] for row in rows if row["visit_key"]}
                new_visit = f"{job_id}:manual-{secrets.token_hex(4)}"
                payload = json.loads(task["payload"])
                kept, saved = set(), []
                stamp = now().isoformat()
                for key, entries in groups.items():
                    entries.sort(key=lambda entry: (entry[1]["batch_position"], entry[1]["id"]))
                    source = originals.get(key)
                    origin, _ = entries[0]
                    kind = request.form.get(f"kind_{key}", (source or origin)["kind"])
                    visit = request.form.get(f"visit_{key}", (source or origin)["visit_key"] or "")
                    if kind not in UPLOAD_TYPES or (visit and visit != "new" and visit not in visit_keys):
                        abort(400, "请选择有效的资料类型和就诊组。")
                    visit = None if kind == "policy" else new_visit if visit == "new" else visit or None
                    group_pages = [page for _, page in entries]
                    if source and kind == source["kind"] and group_pages == pages[source["id"]]:
                        identifier = source["id"]
                        kept.add(identifier)
                        db.execute("UPDATE documents SET visit_key=?,group_review='' WHERE id=?", (visit, identifier))
                    else:
                        identifier, pending = create_upload_document(
                            db, [page["ocr_text"] or "" for page in group_pages], origin["member_id"],
                            origin["uploader"], stamp, payload["use_ai"], kind=kind,
                            upload_job_id=job_id, visit_key=visit)
                        db.executemany("UPDATE photos SET document_id=? WHERE id=?",
                                       [(identifier, page["id"]) for page in group_pages])
                        if pending:
                            enqueue_ai(db, identifier, stamp)
                    if payload.get("assignment_pending"):
                        db.execute("UPDATE documents SET assignment_pending=1 WHERE id=? AND confirmed_at IS NULL", (identifier,))
                    saved.append(identifier)
                db.executemany("DELETE FROM documents WHERE id=?", [(row["id"],) for row in rows if row["id"] not in kept])
                link_visit_receipts(db, job_id)
                result = dict(json.loads(task["result"]), doc_id=saved[0], documents=len(saved), review_job=job_id)
                db.execute("UPDATE background_jobs SET result=?,updated_at=? WHERE id=?",
                           (json.dumps(result), jobs.timestamp(), job_id))
            wake_jobs()
            flash("分组已保存，可以逐份核对归档。", "success")
            return redirect(url_for("review_upload_batch", job_id=job_id), code=303)

        visits = list(dict.fromkeys(row["visit_key"] for row in rows if row["visit_key"]))
        return render_template("upload_review.html", rows=rows, pages=pages, can_edit=can_edit, version=version,
                               visits=visits, upload_types=UPLOAD_TYPES, auto_review=auto_review)

    def assessment_member(member_id):
        person = selected_member(member_id)
        if person is None:
            abort(404, "找不到这位家人的档案。")
        return person

    def render_assessment(person, error="", question_body="", question_source=None):
        db = database()
        current_time = now()
        context = health.assessment_context(db, person["id"], current_time.date().isoformat())
        overview = health.assessment_overview(db, person["id"], context, current_time=current_time)
        return render_template("assessment.html", nav="archive", person=person, error=error,
                               question_body=question_body, question_source=question_source, **context, **overview)

    @app.get("/member/<int:member_id>/assessment")
    @account_required
    def assessment(member_id):
        return render_assessment(assessment_member(member_id))

    @app.get("/member/<int:member_id>/care-summary")
    @account_required
    def care_summary(member_id):
        person = assessment_member(member_id)
        filters = {field: request.args.get(field, "").strip() for field in ("start", "end", "hospital", "diagnosis")}
        error = ""
        try:
            validate_date(filters["start"], "请选择有效的开始日期。")
            validate_date(filters["end"], "请选择有效的结束日期。")
            if filters["start"] and filters["end"] and filters["start"] > filters["end"]:
                raise ValueError("开始日期不能晚于结束日期。")
            if len(filters["diagnosis"]) > 150:
                raise ValueError("诊断关键词最多 150 字。")
        except ValueError as message:
            error = str(message)
        context = health.assessment_context(database(), member_id, now().date().isoformat(), filters=filters)
        if not error and request.args.get("export") == "excel":
            return send_file(care_summary_workbook(context["timeline"]), as_attachment=True,
                             download_name="就诊汇总.xlsx",
                             mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        return render_template("care_summary.html", nav="archive", person=person, filters=filters,
                               filtered=any(filters.values()), filter_error=error,
                               care_columns=CARE_SUMMARY_COLUMNS, **context), 400 if error else 200

    @app.post("/member/<int:member_id>/assessment/questions")
    @account_required
    def assessment_question(member_id):
        person = assessment_member(member_id)
        body = request.form.get("body", "").strip()
        source = request.form.get("source_id", "")
        source_id = int(source) if re.fullmatch(r"[0-9]{1,12}", source) else None
        if not 1 <= len(body) <= health.QUESTION_LIMIT:
            return render_assessment(person, "请输入 1–300 字的就诊问题。", body, source_id), 400

        db = database()
        with db:
            db.execute("BEGIN IMMEDIATE")
            if source and not any(row["id"] == source_id for row in health.care_documents(db, member_id)):
                return render_assessment(person, "这份原资料已变更。请重新选择，或直接保存问题。", body), 400
            exists = db.execute("""
                SELECT 1 FROM assessment_questions WHERE member_id = ? AND body = ? AND source_document_id IS ?
            """, (member_id, body, source_id)).fetchone()
            if not exists:
                db.execute("INSERT INTO assessment_questions (member_id, body, source_document_id) VALUES (?, ?, ?)",
                           (member_id, body, source_id))
        return redirect(url_for("assessment", member_id=member_id, _anchor="questions"))

    @app.post("/member/<int:member_id>/assessment/questions/<int:question_id>/remove")
    @account_required
    def remove_assessment_question(member_id, question_id):
        person = assessment_member(member_id)
        db = database()
        with db:
            db.execute("DELETE FROM assessment_questions WHERE member_id = ? AND id = ?", (member_id, question_id))
        return redirect(url_for("assessment", member_id=person["id"], _anchor="questions"))

    @app.post("/member/<int:member_id>/assessment/followup/<int:doc_id>")
    @account_required
    def set_followup(member_id, doc_id):
        assessment_member(member_id)
        done = request.form.get("done")
        if done not in {"0", "1"}:
            abort(400, "请选择跟进状态。")
        db = database()
        with db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute("""
                UPDATE clinical_details SET followup_done = ?
                WHERE document_id = ? AND (followup <> '' OR followup_date <> '')
                  AND EXISTS (
                    SELECT 1 FROM documents d WHERE d.id = document_id AND d.member_id = ?
                    AND d.confirmed_at IS NOT NULL AND d.kind <> 'receipt' AND d.updated_at = ?
                  )
            """, (int(done), doc_id, member_id, request.form.get("version"))).rowcount
        if not updated:
            flash("这条跟进记录已变更，请核对后再操作。", "notice")
        return redirect(url_for("assessment", member_id=member_id, _anchor="followups"))

    def followup_source(db, member_id, doc_id):
        return db.execute("""
            SELECT d.id, d.created_at, d.updated_at, d.doc_date, d.ocr_text,
                   COALESCE(c.followup, '') AS followup, COALESCE(c.followup_date, '') AS followup_date,
                   COALESCE(c.followup_done, 0) AS followup_done, COALESCE(c.reminder_at, '') AS reminder_at,
                   m.name AS member_name,d.hospital,COALESCE(c.department,'') AS department
            FROM documents d JOIN members m ON m.id=d.member_id
            LEFT JOIN clinical_details c ON c.document_id=d.id
            WHERE d.id=? AND d.member_id=? AND d.confirmed_at IS NOT NULL AND d.kind<>'receipt'
        """, (doc_id, member_id)).fetchone()

    @app.post("/member/<int:member_id>/assessment/followup/<int:doc_id>/reminder")
    @account_required
    def set_followup_reminder(member_id, doc_id):
        target = url_for("assessment", member_id=member_id, _anchor="followups")
        db = database()
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                source = followup_source(db, member_id, doc_id)
                if not source:
                    abort(404)
                if source["updated_at"] != request.form.get("version") or source["followup_done"]:
                    raise ValueError("这条跟进记录已变更，请刷新后核对。")
                if request.form.get("action") == "cancel":
                    db.execute("UPDATE clinical_details SET reminder_at='' WHERE document_id=?", (doc_id,))
                else:
                    day, clock = request.form.get("date", ""), request.form.get("time", "")
                    validate_date(day, "请选择有效的复查日期。")
                    reminder_day = request.form.get("reminder_date", "").strip() or day
                    validate_date(reminder_day, "请选择有效的提醒日期。")
                    if not day or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
                        raise ValueError("请选择复查日期和提醒时间。")
                    schedule = datetime.combine(date.fromisoformat(reminder_day), time.fromisoformat(clock), SHANGHAI)
                    if schedule <= now():
                        raise ValueError("请选择当前时间之后的提醒时间。")
                    suggestion = followup_suggestion(source["ocr_text"], source["doc_date"])
                    instruction = source["followup"] or (suggestion["quote"] if suggestion else followup_excerpt(source["ocr_text"]))
                    if not (instruction or source["followup_date"]):
                        raise ValueError("请先在原资料中核对复查医嘱。")
                    db.execute("""
                        INSERT INTO clinical_details (document_id, followup, followup_date, reminder_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(document_id) DO UPDATE SET
                            followup=excluded.followup, followup_date=excluded.followup_date, reminder_at=excluded.reminder_at
                    """, (doc_id, instruction, day, schedule.strftime("%Y-%m-%dT%H:%M")))
                db.execute("UPDATE documents SET updated_at=? WHERE id=?", (now().isoformat(), doc_id))
        except ValueError as error:
            flash(str(error), "error")
        else:
            flash("已取消档案中的提醒。" if request.form.get("action") == "cancel" else "已设置复查提醒。", "success")
        return redirect(target)

    @app.get("/member/<int:member_id>/assessment/followup/<int:doc_id>/calendar")
    @account_required
    def followup_calendar(member_id, doc_id):
        source = followup_source(database(), member_id, doc_id)
        if not source or not source["reminder_at"] or source["followup_done"]:
            abort(404)
        return Response(reminder_calendar(source, now(), SHANGHAI), content_type="text/calendar; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="followup-reminder.ics"'})

    @app.get("/document/<int:doc_id>/ai-status")
    @account_required
    def ai_status(doc_id):
        row = document(doc_id)
        state = review_ai_draft(row, ai_task(database(), row))
        return jsonify(pending=bool(state.get("pending")), unavailable=bool(state.get("unavailable")),
                       queued=bool(state.get("queued")),
                       has_suggestions=bool(state and not state.get("unavailable") and not state.get("pending")),
                       draft=state if not state.get("pending") and not state.get("unavailable") else {})

    @app.post("/document/<int:doc_id>/retry-ai")
    @account_required
    def retry_ai(doc_id):
        db = database()
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = document(doc_id)
            if row["confirmed_at"] or request.form.get("version") != row["updated_at"]:
                abort(400, "资料已更新，请刷新后操作。")
            if not row["ocr_text"].strip():
                abort(400, "暂未识别出文字，请补拍清晰照片。")
            db.execute("UPDATE documents SET ai_draft=? WHERE id=?", (PENDING_AI, doc_id))
            enqueue_ai(db, doc_id, row["updated_at"])
        wake_jobs()
        if request.accept_mimetypes.best == "application/json":
            return jsonify(pending=True)
        return redirect(url_for("detail", doc_id=doc_id))

    @app.route("/document/<int:doc_id>", methods=["GET", "POST"])
    @account_required
    def detail(doc_id):
        db = database()
        row = document(doc_id)
        if row["kind"] == "policy":
            return redirect(url_for("insurance_detail", doc_id=doc_id), code=303)
        photos = document_photos(doc_id)
        attachments = db.execute("SELECT id,filename FROM document_attachments WHERE document_id=? ORDER BY id",
                                 (doc_id,)).fetchall()
        archive_check = archive_review.document_review(db, doc_id)
        editing = (request.method == "POST" or request.args.get("edit") == "1"
                   or (not row["confirmed_at"] and not (archive_check and archive_check["automatic"])))
        screening = row["kind"] == "checkup" and is_checkup_report(row["title"], row["ocr_text"])
        stored_clinical = db.execute("SELECT * FROM clinical_details WHERE document_id = ?", (doc_id,)).fetchone()
        clinical = {field: None if field in health.REVIEWABLE_ADDITIONS else "" for field in health.CLINICAL_FIELDS}
        if stored_clinical:
            clinical.update({field: stored_clinical[field] for field in clinical})
        ai_draft = review_ai_draft(row, ai_task(db, row))
        if editing and request.method == "GET":
            unreviewed = [field for field in clinical if stored_clinical is None or clinical[field] is None]
            if unreviewed:
                suggestions = suggest_clinical_details(row["ocr_text"], row["kind"])
                suggestions.update(ai_draft.get("clinical", {}))
                if row["kind"] != "receipt":
                    suggestions["measurements"] = extract_measurements(row["ocr_text"])
                    suggestions.pop("followup_date", None)
                    timing = followup_suggestion(row["ocr_text"], row["doc_date"])
                    if not suggestions.get("followup"):
                        suggestions["followup"] = timing["quote"] if timing else followup_excerpt(row["ocr_text"])
                    if timing:
                        suggestions["followup_date"] = timing["date"]
                clinical.update({field: suggestions[field] for field in unreviewed if field in suggestions})
        fields = dict(row)
        if request.method == "GET" and screening and not fields["hospital"]:
            fields["hospital"] = checkup_site(row["ocr_text"])
        if row["assignment_pending"] and not row["confirmed_at"]:
            fields["member_id"] = None
        fields.update({key: format_money(row[key]).replace(",", "") if row[key] is not None else "" for key in ("gross", "insurance", "personal")})
        fields["included"] = row["included"] if row["confirmed_at"] else int(row["kind"] == "receipt")
        if not row["confirmed_at"] and not ai_draft.get("pending") and not ai_draft.get("unavailable"):
            for key in ("hospital", "gross", "insurance", "personal"):
                if not fields[key] and ai_draft.get(key):
                    fields[key] = ai_draft[key]
            if fields["kind"] == "other" and ai_draft.get("kind") in TYPES:
                fields["kind"] = ai_draft["kind"]
        error = ""
        duplicates = []
        if request.method == "POST":
            fields.update({key: request.form.get(key, "").strip() for key in FIELDS})
            has_clinical_input = fields["kind"] != "receipt" and any(field in request.form for field in health.CLINICAL_FIELDS)
            if has_clinical_input:
                clinical.update({field: request.form[field].strip() for field in health.CLINICAL_FIELDS if field in request.form})
            person = selected_member(request.form.get("member"))
            fields["member_id"] = person["id"] if person else None
            fields["included"] = int(fields["kind"] == "receipt" and request.form.get("included") == "1")
            payer_member_id = row["payer_member_id"]
            try:
                if not person or fields["kind"] not in TYPES:
                    raise ValueError("请选择资料所属家人和资料类型。")
                if fields["kind"] == "receipt" and "payer" in request.form:
                    payer = selected_member(request.form["payer"])
                    if not payer:
                        raise ValueError("请选择支付这笔费用的家人。")
                    fields["payer_id"] = payer["id"]
                    payer_member_id = None if payer["id"] == row["uploader_member_id"] else payer["id"]
                day = fields["doc_date"]
                validate_date(day, "请输入有效的日期。")
                if has_clinical_input:
                    validate_date(clinical["followup_date"], "请输入有效的复查或随访日期。")
                    if len(clinical["department"] or "") > health.DEPARTMENT_LIMIT:
                        raise ValueError("科室最多 100 字。")
                    if len(clinical["abnormal_findings"] or "") > health.ABNORMAL_FINDINGS_LIMIT:
                        raise ValueError("异常检查结果最多 12000 字。")
                    if any(len(value or "") > health.CLINICAL_TEXT_LIMIT
                           for key, value in clinical.items() if key != "abnormal_findings"):
                        raise ValueError("检查、诊断、处理和随访等内容每项最多 1500 字。")
                    if "measurements" in request.form:
                        clinical["measurements"] = clean_measurements(clinical["measurements"])
                if any(len(fields[key]) > maximum for key, maximum in (("title", 100), ("hospital", 100), ("notes", 3000), ("receipt_no", 60))):
                    raise ValueError("标题和医院最多 100 字，单据号最多 60 字，备注最多 3000 字。")
                amounts = {key: money_to_fen(fields[key]) if fields["kind"] == "receipt" else None for key in ("gross", "insurance", "personal")}
                if fields["included"] and not day:
                    raise ValueError("计入年度费用前，请补上单据日期。")
                if fields["included"] and all(amount is None for amount in amounts.values()):
                    raise ValueError("计入年度费用前，请至少填写一项已核实的金额。")
                receipt_no = re.sub(r"\s+", "", unicodedata.normalize("NFKC", fields["receipt_no"])).upper() if fields["kind"] == "receipt" else ""
                hospital = re.sub(r"\s+", " ", fields["hospital"])
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    current = document(doc_id)
                    if request.form.get("version") != current["updated_at"]:
                        fields["updated_at"] = current["updated_at"]
                        raise ValueError("另一位家人刚更新了这份资料。请刷新核对后再提交。")
                    if matching_photos(db, person["id"], [photo["sha"] for photo in photos], doc_id):
                        raise ValueError("这位家人已有相同照片，请核对资料归属。")
                    receipt_identity = (person["id"], day, receipt_no, amounts["gross"], amounts["personal"])
                    existing_identity = tuple(current[key] for key in ("member_id", "doc_date", "receipt_no", "gross", "personal"))
                    if fields["included"] and (not current["confirmed_at"] or not current["included"]
                                                or receipt_identity != existing_identity):
                        if receipt_no and db.execute("""SELECT id FROM documents WHERE id <> ? AND member_id = ?
                                AND included = 1 AND receipt_no = ?""", (doc_id, person["id"], receipt_no)).fetchone():
                            raise ValueError("这位家人已有相同单据号计入费用。可将这份单独归档，并取消计入年度费用。")
                        duplicates = db.execute(DOC_QUERY + """ WHERE d.id <> ? AND d.member_id = ? AND d.included = 1
                            AND d.doc_date = ? AND (
                                (d.gross IS NOT NULL AND d.gross = ?) OR
                                (d.personal IS NOT NULL AND d.personal = ? AND (d.gross IS NULL OR ? IS NULL))
                            )""", (doc_id, person["id"], day, amounts["gross"], amounts["personal"], amounts["gross"])).fetchall()
                        if duplicates and request.form.get("distinct_receipt") != "1":
                            raise ValueError("同一人同一天已有相同金额的记录。请核对下方单据后再确认。")
                    timestamp = now().isoformat()
                    db.execute("""UPDATE documents SET member_id=?, kind=?, doc_date=?, hospital=?, title=?, notes=?, receipt_no=?,
                        gross=?, insurance=?, personal=?, included=?, payer_member_id=?, updated_at=?,
                        confirmed_at=COALESCE(confirmed_at, ?), confirmed_by=?, assignment_pending=0
                        WHERE id=?""",
                               (person["id"], fields["kind"], day, hospital, fields["title"], fields["notes"], receipt_no,
                                amounts["gross"], amounts["insurance"], amounts["personal"], fields["included"], payer_member_id,
                                timestamp, timestamp, g.user["id"], doc_id))
                    db.execute("UPDATE photos SET duplicate_photo_id=NULL WHERE document_id=? AND duplicate_photo_id IS NOT NULL",
                               (doc_id,))
                    changed_member = person["id"] != current["member_id"]
                    if changed_member:
                        db.execute("UPDATE documents SET visit_key=NULL WHERE id=?", (doc_id,))
                    if changed_member and request.form.get("move_batch") == "1":
                        root_id = current["source_document_id"] or doc_id
                        children = db.execute("""SELECT id,updated_at,ai_draft FROM documents
                            WHERE id<>? AND (source_document_id=? OR id=?) AND kind='receipt'
                            AND confirmed_at IS NULL AND member_id=?""",
                            (doc_id, root_id, root_id, current["member_id"])).fetchall()
                        for child in children:
                            hashes = [photo["sha"] for photo in document_photos(child["id"])]
                            if matching_photos(db, person["id"], hashes, child["id"]):
                                raise ValueError("同批缴费单在这位家人的档案中已有相同照片，请取消一并转入并分别核对。")
                            db.execute("UPDATE documents SET member_id=?,updated_at=?,visit_key=NULL WHERE id=?",
                                       (person["id"], timestamp, child["id"]))
                            db.execute("UPDATE photos SET duplicate_photo_id=NULL WHERE document_id=?", (child["id"],))
                            if child["ai_draft"] == PENDING_AI:
                                enqueue_ai(db, child["id"], timestamp)
                    if fields["kind"] == "receipt":
                        db.execute("DELETE FROM clinical_details WHERE document_id = ?", (doc_id,))
                    elif has_clinical_input:
                        health.save_clinical_details(db, doc_id, clinical, changed_member)
                    elif changed_member:
                        db.execute("UPDATE clinical_details SET followup_done=0, reminder_at='' WHERE document_id=?", (doc_id,))
                    if changed_member or fields["kind"] == "receipt" or (
                        fields["kind"] == "other" and not any(clinical[field] for field in health.CARE_CONTENT_FIELDS)
                    ):
                        db.execute("UPDATE assessment_questions SET source_document_id = NULL WHERE source_document_id = ?", (doc_id,))
                flash("修改已保存。" if row["confirmed_at"] else "资料已确认归档。", "success")
                wake_jobs()
                if not row["confirmed_at"]:
                    root_id = row["source_document_id"] or doc_id
                    next_receipt = db.execute("""SELECT id FROM documents WHERE id<>?
                        AND (source_document_id=? OR id=?) AND kind='receipt' AND confirmed_at IS NULL
                        ORDER BY id LIMIT 1""", (doc_id, root_id, root_id)).fetchone()
                    if next_receipt:
                        flash("继续核对同批缴费单，确认后才会计入费用。", "notice")
                        return redirect(url_for("detail", doc_id=next_receipt["id"]))
                return redirect(url_for("detail", doc_id=doc_id))
            except ValueError as exc:
                error = str(exc)
        root_id = row["source_document_id"] or doc_id
        related_receipts = db.execute("""SELECT id,title,confirmed_at,member_id FROM documents
            WHERE id<>? AND (source_document_id=? OR id=?) AND kind='receipt' ORDER BY id""",
            (doc_id, root_id, root_id)).fetchall()
        visit_documents = db.execute("""SELECT id,kind,title,doc_date,confirmed_at FROM documents
            WHERE visit_key=? AND member_id=? AND id<>? AND kind NOT IN ('receipt','policy') ORDER BY doc_date,id""",
            (row["visit_key"], row["member_id"], doc_id)).fetchall() if row["visit_key"] else []
        if request.method == "GET":
            described = describe_abnormal_findings(
                row["ocr_text"], clinical["abnormal_findings"], flag_unmatched=not editing)
            if not editing or len(described) <= health.ABNORMAL_FINDINGS_LIMIT:
                clinical["abnormal_findings"] = described
        reviewed_fields = {**dict(row), **(dict(stored_clinical) if stored_clinical else {}),
                           "kind": TYPES[row["kind"]]}
        for key in ("gross", "insurance", "personal"):
            reviewed_fields[key] = format_money(row[key]) if row[key] is not None else ""
        return render_template("detail.html", nav="archive", row=row, photos=photos, attachments=attachments,
                               fields=fields, people=members(), institution_label="体检机构" if screening else "医院或机构",
                               editing=editing, error=error, duplicates=duplicates, clinical=clinical,
                               measurements=display_measurements(clinical["measurements"] or "") if not editing else (),
                               ai_draft=ai_draft, related_receipts=related_receipts, visit_documents=visit_documents,
                               clinical_labels=health.CLINICAL_LABELS, clinical_limit=health.CLINICAL_TEXT_LIMIT,
                               abnormal_limit=health.ABNORMAL_FINDINGS_LIMIT,
                               department_limit=health.DEPARTMENT_LIMIT, archive_check=archive_check,
                               confirmed_review=confirmed_review_context(db, row, reviewed_fields))

    @app.post("/document/<int:doc_id>/confirmed-ai")
    @account_required
    def retry_confirmed_ai(doc_id):
        db = database()
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = document(doc_id)
            if not row["confirmed_at"] or not row["ocr_text"].strip():
                abort(409)
            if request.form.get("version") != row["updated_at"]:
                flash("资料已有修改，请刷新后再整理。", "notice")
            else:
                enqueue_ai(db, doc_id, row["updated_at"], confirmed_review=True)
        wake_jobs()
        return redirect(document_target(doc_id), code=303)

    @app.post("/document/<int:doc_id>/delete")
    @account_required
    def delete_document(doc_id):
        db = database()
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = document(doc_id)
            if not g.user["admin"] and row["uploader"] != g.user["id"]:
                abort(403, "只有上传人或家庭管理员可以移除这份资料。")
            if request.form.get("version") != row["updated_at"]:
                flash("资料已有新的修改，请刷新核对后再移除。", "notice")
                return redirect(url_for("detail", doc_id=doc_id))
            db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        flash("资料已移除，费用汇总已更新。", "success")
        return redirect(url_for("archive"))

    @app.post("/photo/<int:photo_id>/remove-duplicate")
    @account_required
    def remove_duplicate_photo(photo_id):
        db = database()
        pending = False
        with db:
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute("SELECT document_id FROM photos WHERE id=?", (photo_id,)).fetchone()
            if not owner:
                abort(404)
            doc_id = owner["document_id"]
            current = document(doc_id)
            if not g.user["admin"] and current["uploader"] != g.user["id"]:
                abort(403)
            photo = next(row for row in document_photos(doc_id) if row["id"] == photo_id)
            if current["confirmed_at"] or not photo["duplicate_document_id"] or request.form.get("version") != current["updated_at"]:
                flash("这张照片的核对状态已变化，请查看最新资料。", "notice")
                return redirect(url_for("detail", doc_id=doc_id))

            db.execute("DELETE FROM photos WHERE id=?", (photo_id,))
            remaining = db.execute("SELECT ocr_text FROM photos WHERE document_id=? ORDER BY id", (doc_id,)).fetchall()
            if remaining:
                timestamp = now().isoformat()
                draft = page_draft([row["ocr_text"] or "" for row in remaining], bool(current["ai_draft"]))
                db.execute("""UPDATE documents SET kind=?, doc_date=?, hospital=?, notes=?, receipt_no=?, gross=?,
                              insurance=?, personal=?, ocr_text=?, ocr_partial=?, patient_hint=?, ai_draft=?, updated_at=?
                              WHERE id=?""", (*draft, timestamp, doc_id))
                pending = bool(draft[-1])
                if pending:
                    enqueue_ai(db, doc_id, timestamp)
                target_id = doc_id
            else:
                next_doc = db.execute("SELECT id FROM documents WHERE source_document_id=? ORDER BY id LIMIT 1",
                                      (doc_id,)).fetchone()
                if next_doc:
                    target_id = next_doc["id"]
                    db.execute("UPDATE documents SET source_document_id=? WHERE source_document_id=? AND id<>?",
                               (target_id, doc_id, target_id))
                else:
                    target_id = current["source_document_id"] or photo["duplicate_document_id"]
                db.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        if pending:
            wake_jobs()
        flash("已移除这张重复照片。", "success")
        return redirect(url_for("detail", doc_id=target_id))

    @app.get("/document/<int:doc_id>/attachment/<int:attachment_id>")
    @account_required
    def original_attachment(doc_id, attachment_id):
        source = database().execute("""SELECT filename,original FROM document_attachments
            WHERE document_id=? AND id=?""", (doc_id, attachment_id)).fetchone()
        if source is None:
            abort(404)
        name = source["filename"].replace("\\", "/").rsplit("/", 1)[-1]
        name = "".join(char for char in name if not unicodedata.category(char).startswith("C"))
        name = name.strip() or f"original-{attachment_id}"
        content_type = {
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }.get(Path(name).suffix.lower(), "application/octet-stream")
        response = send_file(BytesIO(source["original"]), mimetype=content_type,
                             as_attachment=True, download_name=name, etag=False, max_age=0)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/document/<int:doc_id>/source-pdf/<digest>")
    @account_required
    def original_pdf(doc_id, digest):
        source = database().execute("""SELECT s.filename,s.original FROM pdf_sources s WHERE s.digest=?
            AND EXISTS(SELECT 1 FROM photos p WHERE p.document_id=? AND p.pdf_sha=s.digest)""",
            (digest, doc_id)).fetchone()
        if not source:
            abort(404)
        name = Path(source["filename"]).name.replace("\r", "").replace("\n", "")
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        return send_file(BytesIO(source["original"]), mimetype="application/pdf",
                         as_attachment=True, download_name=name)

    @app.get("/photo/<int:photo_id>")
    @account_required
    def photo(photo_id):
        if request.args.get("original") == "1":
            data = database().execute("SELECT filename, ext, original FROM photos WHERE id = ?", (photo_id,)).fetchone()
            if data is None:
                abort(404)
            filename = secure_filename(Path(data["filename"]).stem)[:100] or f"health-photo-{photo_id}"
            response = Response(data["original"], mimetype="application/octet-stream",
                                headers={"Content-Disposition": f'attachment; filename="{filename}.{data["ext"]}"'})
        else:
            data = database().execute("SELECT preview,thumbnail,sha FROM photos WHERE id = ?", (photo_id,)).fetchone()
            if data is None:
                abort(404)
            image = data["preview"]
            if request.args.get("thumbnail") == "1":
                image = data["thumbnail"]
                if not image:
                    try:
                        with tempfile.TemporaryDirectory(prefix="family-thumb-") as folder:
                            source, output = Path(folder) / "source.jpg", Path(folder) / "thumb.jpg"
                            source.write_bytes(data["preview"])
                            subprocess.run([str(OCR), "--thumbnail", str(source), str(output)],
                                           check=True, capture_output=True, timeout=15)
                            image = output.read_bytes()
                        with database() as db:
                            db.execute("UPDATE photos SET thumbnail=? WHERE id=? AND sha=? AND thumbnail IS NULL",
                                       (image, photo_id, data["sha"]))
                    except (OSError, subprocess.SubprocessError):
                        # Existing photos remain viewable if thumbnail generation is temporarily unavailable.
                        image = data["preview"]
            response = Response(image, mimetype="image/jpeg")
        response.set_etag(hashlib.sha256(response.get_data()).hexdigest())
        response.headers["Vary"] = "Cookie"
        return response.make_conditional(request)

    @app.get("/expenses")
    @account_required
    def expenses():
        year, years, member, rows = expense_scope()
        payer = selected_member(request.args.get("payer"))
        pending_clause, pending_params = "d.kind='receipt' AND d.confirmed_at IS NULL", []
        if member:
            pending_clause += " AND d.member_id=?"
            pending_params.append(member["id"])
        if payer:
            pending_clause += " AND COALESCE(p.id,u.id)=?"
            pending_params.append(payer["id"])
        pending_receipts = len(database().execute(DOC_QUERY + " WHERE " + pending_clause, pending_params).fetchall())
        months = []
        by_person = {}
        by_payer = {}
        people = members()
        for month in range(1, 13):
            month_rows = [row for row in rows if int(row["doc_date"][5:7]) == month]
            months.append({"number": month, "count": len(month_rows), "totals": totals(month_rows)})
        chart_key = "gross" if any(row["gross"] is not None for row in rows) else "personal"
        chart_label = "费用总额" if chart_key == "gross" else "个人支付"
        peak = max(1, *(abs(month["totals"][chart_key]["amount"] or 0) for month in months))
        for month in months:
            month["bar"] = round(100 * abs(month["totals"][chart_key]["amount"] or 0) / peak)
        for person in people:
            person_rows = [row for row in rows if row["member_id"] == person["id"]]
            if person_rows:
                by_person[person["name"]] = (len(person_rows), totals(person_rows))
            payer_rows = [row for row in rows if row["payer_id"] == person["id"]]
            if payer_rows:
                by_payer[person["name"]] = (len(payer_rows), totals(payer_rows)["personal"])
        return render_template("expenses.html", nav="expenses", year=year, years=years, member=member, months=months,
                               payer=payer, pending_receipts=pending_receipts, chart_key=chart_key, chart_label=chart_label,
                               rows=rows, people=people, amounts=totals(rows), by_person=by_person, by_payer=by_payer)

    def family_people(db):
        return db.execute("""SELECT m.*, a.username, a.admin FROM members m
                             LEFT JOIN accounts a ON a.member_id=m.id ORDER BY m.id""").fetchall()

    def save_family_account(db, action):
        person = selected_member(request.form.get("member"))
        if not person:
            raise ValueError("请选择一位家人。")
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if action == "account":
            validate_account(username, password)
            password_hash = generate_password_hash(password)
            with db:
                db.execute("INSERT INTO accounts(member_id, username, password_hash) VALUES (?, ?, ?)",
                           (person["id"], username, password_hash))
            flash("账号已开通。", "success")
            return None

        if not username and not password:
            raise ValueError("请填写新登录名或新密码。")
        account = db.execute("SELECT id, username FROM accounts WHERE member_id = ?", (person["id"],)).fetchone()
        if not account:
            raise ValueError("这位家人尚未开通账号。")
        validate_account(username or account["username"], password or None)
        password_hash = generate_password_hash(password) if password else None
        with db:
            db.execute("""UPDATE accounts SET username=COALESCE(?, username),
                          password_hash=COALESCE(?, password_hash), auth_version=auth_version+1
                          WHERE id=?""", (username or None, password_hash, account["id"]))
        if g.user["id"] == account["id"]:
            session.clear()
            flash("账号已更新，请用更新后的登录信息重新登录。", "success")
            return redirect(url_for("login"), code=303)
        flash("账号已更新，该账号需要重新登录。", "success")
        return None

    @app.route("/family/admin", methods=["GET", "POST"])
    @admin_required
    def family_admin():
        db = database()
        can_manage_devices = g.pairing_required or local_setup_request()
        current_device = remote.digest(request.cookies.get(g.device_cookie, ""))
        error = invite_code = invite_label = ""
        rename_member = None
        status = 200
        if request.method == "POST":
            action = request.form.get("action")
            try:
                if action in {"invite", "revoke"} and not can_manage_devices:
                    abort(403, "请从家庭健康档案的 HTTPS 入口管理远程设备。")
                if action == "invite":
                    invite_label = request.form.get("label", "").strip()
                    invite_code = remote.new_invite(db, invite_label)
                elif action == "revoke":
                    with db:
                        result = db.execute("""DELETE FROM remote_devices WHERE id=? AND expires_at>?
                                               AND (device_hash IS NULL OR device_hash<>?)""",
                                            (request.form.get("device_id"), int(now().timestamp()), current_device))
                    if not result.rowcount:
                        raise ValueError("设备授权已失效，或属于当前设备。请用另一台已授权设备撤销当前设备。")
                    flash("设备授权已撤销。", "success")
                    return redirect(url_for("family_admin"), code=303)
                elif action in {"account", "reset"}:
                    return save_family_account(db, action) or redirect(url_for("family_admin"), code=303)
                elif action == "rename_member":
                    rename_member = request.form.get("member", "")
                    person = selected_member(rename_member)
                    if not person:
                        raise ValueError("请选择一位家人。")
                    name = request.form.get("name", "").strip()
                    if not 1 <= len(name) <= 32:
                        raise ValueError("请填写 1–32 字的姓名或称呼。")
                    with db:
                        db.execute("UPDATE members SET name=? WHERE id=?", (name, person["id"]))
                    flash("姓名或称呼已更新。", "success")
                    return redirect(url_for("family_admin"), code=303)
                else:
                    abort(400)
            except sqlite3.IntegrityError:
                error = "该姓名或称呼已被使用。" if action == "rename_member" else "该登录名已被使用，或这位家人已有账号。"
                status = 409
            except ValueError as exc:
                error, status = str(exc), 400

        devices = []
        if can_manage_devices:
            rows = db.execute("""SELECT id,label,expires_at,device_hash IS NOT NULL AS paired,
                                 device_hash=? AS is_current FROM remote_devices WHERE expires_at>?
                                 ORDER BY id DESC""", (current_device, int(now().timestamp())))
            for row in rows:
                expires = datetime.fromtimestamp(row["expires_at"], SHANGHAI)
                devices.append(dict(row, expiry=expires.strftime("%Y-%m-%d %H:%M")))
        return render_template("family_admin.html", people=family_people(db), devices=devices, error=error,
                               can_manage_devices=can_manage_devices, invite_code=invite_code,
                               invite_label=invite_label, rename_member=rename_member), status

    @app.route("/family", methods=["GET", "POST"])
    @account_required
    def family():
        db = database()
        error = ""
        if request.method == "POST":
            if not g.user["admin"]:
                abort(403)
            action = request.form.get("action")
            try:
                if action == "member":
                    name = request.form.get("name", "").strip()
                    add_family_member(db, name)
                    flash("家人档案已建立。", "success")
                elif action in {"account", "reset"}:
                    return save_family_account(db, action) or redirect(url_for("family_admin"), code=303)
                else:
                    abort(400)
                return redirect(url_for("family"))
            except sqlite3.IntegrityError:
                error = "这个称呼或登录名已存在，或这位家人已有账号。"
            except ValueError as exc:
                error = str(exc)
        people = family_people(db)
        device_clause = "expires_at>? AND device_hash IS NOT NULL"
        device_params = [int(now().timestamp())]
        if not g.user["admin"]:
            device_clause += " AND device_hash=?"
            device_params.append(remote.digest(request.cookies.get(g.device_cookie, "")))
        devices = [dict(device, expiry=datetime.fromtimestamp(device["expires_at"], SHANGHAI).date().isoformat())
                   for device in db.execute("SELECT label,expires_at FROM remote_devices WHERE " + device_clause,
                                            device_params).fetchall()]
        return render_template("family.html", nav="family", people=people, error=error, devices=devices)

    insurance.register(app, account_required=account_required, database=database, parse_member=selected_member,
                       document_photos=document_photos, now=now, confirmed_review_context=confirmed_review_context,
                       archive_check=archive_review.document_review)

    with closing(open_db(path)) as recovery_db, recovery_db:
        for row in recovery_db.execute("SELECT id,updated_at,ai_draft FROM documents WHERE confirmed_at IS NULL AND ai_draft<>''").fetchall():
            try:
                draft = json.loads(row["ai_draft"])
            except ValueError:
                continue
            key = f'ai:{row["id"]}:{row["updated_at"]}'
            if (draft.get("pending") or draft.get("unavailable")) and not recovery_db.execute(
                "SELECT 1 FROM background_jobs WHERE work_key=?", (key,)).fetchone():
                recovery_db.execute("UPDATE documents SET ai_draft=? WHERE id=?", (PENDING_AI, row["id"]))
                enqueue_ai(recovery_db, row["id"], row["updated_at"])
    cloud_routes.register(app, path, database=database, admin_required=admin_required,
                          local_request=local_setup_request, wake_jobs=wake_jobs)
    import desktop_routes
    desktop_routes.register(app, path, database=database, admin_required=admin_required,
                            local_request=local_setup_request)
    import outside_routes
    outside_routes.register(app, path, database=database, admin_required=admin_required,
                            local_request=local_setup_request)
    import tutorials
    tutorials.register_tutorial_routes(app)
    import settings_center
    settings_center.register(app, path, database=database, admin_required=admin_required,
                             local_request=local_setup_request)
    wake_jobs()
    if run_background:
        sync_runtime.start(path.parent, wake_jobs)
    return app


def main():
    parser = argparse.ArgumentParser(description="家庭健康档案")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    commands = parser.add_subparsers(dest="command", required=True)
    server = commands.add_parser("serve")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8787)
    server.add_argument("--https-proxy", action="store_true", help="由 HTTPS 反向代理提供入口，并设置安全 Cookie")
    server.add_argument("--family-remote", action="store_true", help="仅接受已配对的家人设备")
    devices = commands.add_parser("remote-device", help="在 Mac 本机管理远程设备")
    actions = devices.add_subparsers(dest="action", required=True)
    invite = actions.add_parser("invite", help="生成一次性配对码")
    invite.add_argument("label")
    actions.add_parser("list", help="查看远程设备")
    revoke = actions.add_parser("revoke", help="撤销远程设备")
    revoke.add_argument("device_id", type=int)
    args = parser.parse_args()
    os.umask(0o077)
    if args.command == "remote-device":
        with open_db(initialize(args.data_dir)) as db:
            try:
                remote.manage_devices(db, args.action, getattr(args, "label", None), getattr(args, "device_id", None))
            except ValueError as error:
                parser.error(str(error))
        return
    if args.family_remote and (not args.https_proxy or args.host != "127.0.0.1"):
        parser.error("家庭远程入口必须通过 HTTPS 代理，并且只监听 127.0.0.1。")
    if not OCR.is_file():
        parser.error("找不到识别程序，请先执行 ./start.command 完成编译。")
    app = create_app(args.data_dir, secure=args.https_proxy, family_remote=args.family_remote)
    from desktop_runtime import brand
    identity = brand()
    diagnostics.event(args.data_dir, 'application', status='started', service='local', port=args.port,
                      version=identity['version'], build=identity.get('build', identity['version']), mode='source')
    print(f"家庭健康档案运行于 http://{args.host}:{args.port}", flush=True)
    def stop_server(_signum, _frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop_server)
    try:
        if args.host == "127.0.0.1" and not args.family_remote and not args.https_proxy:
            lan_access.run_app(app, args.port)
        else:
            if args.host not in {"127.0.0.1", "::1"}:
                parser.error("请使用默认本机监听，在设置页开启家庭局域网访问。")
            serve(app, host=args.host, port=args.port, threads=8, max_request_body_size=2 * 1024 * 1024 * 1024)
    except Exception as error:
        diagnostics.exception(args.data_dir, 'application', error, status='error', service='local')
        raise
    finally:
        diagnostics.event(args.data_dir, 'application', status='stopped', service='local', port=args.port)


if __name__ == "__main__":
    main()
