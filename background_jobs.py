"""Durable, leased local work queue shared by the app's serving processes."""

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import sqlite3
from threading import Event, Lock, Thread
import time

import diagnostics


SCHEMA = """
CREATE TABLE IF NOT EXISTS background_jobs (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, work_key TEXT NOT NULL,
    payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL DEFAULT 0,
    owner TEXT NOT NULL DEFAULT '', lease_until REAL NOT NULL DEFAULT 0,
    result TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_active_key ON background_jobs(work_key)
    WHERE state IN ('queued','running');
CREATE INDEX IF NOT EXISTS jobs_ready ON background_jobs(state, available_at, lease_until);
CREATE TABLE IF NOT EXISTS upload_items (
    job_id TEXT NOT NULL REFERENCES background_jobs(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, filename TEXT NOT NULL, original BLOB NOT NULL, corners TEXT, sha TEXT,
    PRIMARY KEY(job_id, position)
);
"""
LEASE_SECONDS = 90
_registry = {}
_registry_lock = Lock()


def connect(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def enqueue(db, kind, work_key, payload):
    row = db.execute("SELECT id FROM background_jobs WHERE work_key=? AND state IN ('queued','running')",
                     (work_key,)).fetchone()
    if row:
        return row["id"], False
    job_id = secrets.token_urlsafe(24)
    stamp = timestamp()
    db.execute("""INSERT INTO background_jobs(id,kind,work_key,payload,created_at,updated_at)
                  VALUES(?,?,?,?,?,?)""", (job_id, kind, work_key, json.dumps(payload), stamp, stamp))
    return job_id, True


def owns(db, job):
    return db.execute("SELECT 1 FROM background_jobs WHERE id=? AND owner=? AND state='running'",
                      (job["id"], job["owner"])).fetchone() is not None


def complete(db, job, result=None):
    db.execute("""UPDATE background_jobs SET state='done', result=?, owner='', lease_until=0, error='', updated_at=?
                  WHERE id=? AND owner=? AND state='running'""",
               (json.dumps(result or {}), timestamp(), job["id"], job["owner"]))


def run_once(path, handler):
    # Claim, processing and completion all drain before an exclusive restore.
    from backup import data_access
    with data_access(Path(path).parent):
        return _run_once_unlocked(path, handler)


def _run_once_unlocked(path, handler):
    with closing(connect(path)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT * FROM background_jobs
                                WHERE ((state='queued' AND available_at<=?)
                                   OR (state='running' AND lease_until<?))
                                  AND (kind<>'ai' OR NOT EXISTS (
                                      SELECT 1 FROM background_jobs active
                                      WHERE active.kind='ai' AND active.state='running' AND active.lease_until>?
                                  ))
                                ORDER BY CASE
                                    WHEN kind='upload' THEN 0
                                    WHEN kind='archive_review' THEN 3
                                    WHEN kind='ai' AND json_extract(payload,'$.bulk')=1 THEN 2
                                    ELSE 1 END, created_at,id LIMIT 1""",
                             (time.time(), time.time(), time.time())).fetchone()
            if not row:
                return False
            job = dict(row, owner=secrets.token_hex(16), attempts=row["attempts"] + 1)
            db.execute("""UPDATE background_jobs SET state='running',owner=?,attempts=?,lease_until=?,updated_at=?
                          WHERE id=?""",
                       (job["owner"], job["attempts"], time.time() + LEASE_SECONDS, timestamp(), job["id"]))
    stop = Event()

    def heartbeat():
        while not stop.wait(20):
            try:
                with closing(connect(path)) as db, db:
                    updated = db.execute("""UPDATE background_jobs SET lease_until=?
                                            WHERE id=? AND owner=? AND state='running'""",
                                         (time.time() + LEASE_SECONDS, job["id"], job["owner"])).rowcount
                    if not updated:
                        return
            except sqlite3.Error:
                continue

    keeper = Thread(target=heartbeat, daemon=True)
    keeper.start()
    try:
        handler(job)
        with closing(connect(path)) as db, db:
            if owns(db, job):
                complete(db, job)
    except Exception as error:
        diagnostics.exception(Path(path).parent, 'background_job', error, status='error', service='jobs')
        message = str(error) if isinstance(error, ValueError) else "处理暂未完成，请重试。"
        message = message[:180]
        with closing(connect(path)) as db, db:
            if owns(db, job):
                retry = job["attempts"] < 3 and not isinstance(error, ValueError)
                db.execute("""UPDATE background_jobs SET state=?,error=?,available_at=?,owner='',
                              lease_until=0,updated_at=? WHERE id=? AND owner=?""",
                           ("queued" if retry else "failed", message,
                            time.time() + 10 * job["attempts"], timestamp(), job["id"], job["owner"]))
    finally:
        stop.set()
        keeper.join(timeout=1)
    return True


def start(path, handler):
    path = str(Path(path).resolve())
    with _registry_lock:
        entry = _registry.get(path)
        if entry and entry[1].is_alive():
            entry[0].set()
            return
        wake = Event()

        def serve():
            diagnostics.event(Path(path).parent, 'background_service', status='started', service='jobs')
            try:
                while Path(path).exists():
                    try:
                        worked = run_once(path, handler)
                    except sqlite3.Error as error:
                        diagnostics.exception(Path(path).parent, 'background_service', error, status='error', service='jobs')
                        worked = False
                    if not worked:
                        wake.wait(2)
                        wake.clear()
            finally:
                diagnostics.event(Path(path).parent, 'background_service', status='stopped', service='jobs')
                with _registry_lock:
                    _registry.pop(path, None)

        thread = Thread(target=serve, daemon=True, name="family-background-jobs")
        _registry[path] = (wake, thread)
        thread.start()
