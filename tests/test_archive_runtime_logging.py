"""Automatic archive outcomes survive diagnostic export without source contents."""
from contextlib import closing
import json
from pathlib import Path
from unittest.mock import patch
import zipfile

import pytest

import app as health
import archive_review
import archive_review_ai
import diagnostics


PRIVATE_SOURCE = '虚构病历正文ArchiveSensitiveSource'
PRIVATE_MODEL = 'FictionalSensitiveModelAndCredential'
PRIVATE_RUN = 'upload:FictionalSensitiveRunIdentifier'
SOURCE = '体检报告\n检查日期：2026-04-05\n检查结果：无明显异常\n' + PRIVATE_SOURCE
CONFIG = {'provider': 'ollama', 'model': PRIVATE_MODEL}


def instance(root, *, count=1, text=SOURCE):
    web = health.create_app(root, run_background=False)
    path = web.config['DB_PATH']
    with closing(health.open_db(path)) as db, db:
        db.execute("INSERT INTO members VALUES(1,'虚构家人ArchiveSensitiveMember')")
        db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES(1,1,'fixture','unused',1)")
        for number in range(1, count + 1):
            db.execute("""INSERT INTO documents(id,member_id,uploader,created_at,updated_at,kind,title,ocr_text)
                          VALUES(?,1,1,'2026-04-05','2026-04-05','checkup','虚构体检报告',?)""", (number, text))
        if count:
            archive_review.enqueue_batches(db, PRIVATE_RUN)
            db.execute("UPDATE background_jobs SET state='running',owner='FictionalPrivateOwner',attempts=1")
            job = dict(db.execute('SELECT * FROM background_jobs').fetchone())
        else:
            job = {'id': 'FictionalEmptyJob', 'owner': 'FictionalPrivateOwner', 'attempts': 1}
            from background_jobs import enqueue
            job['id'], _ = enqueue(db, archive_review.JOB_KIND, 'fictional-empty-work', {})
            db.execute("UPDATE background_jobs SET state='running',owner=?,attempts=1", (job['owner'],))
    return web, path, job


def structured(data, *_args, **_kwargs):
    return {'documents': [
        {'id': row['id'], 'fields': {key: [] for key in archive_review_ai.FIELDS},
         'abnormal_status': 'none_visible', 'abnormal_items': [], 'unresolved_excerpts': []}
        for row in data['documents']
    ]}


def invoke(path, job, *, config=CONFIG, response=structured):
    with patch('archive_review_ai.codex_ai.structured', side_effect=response), \
         patch('archive_review.monotonic', side_effect=[100, 100.125]):
        archive_review.process_batch(path, job, health.now, config=config)


def last_record(path):
    raw = (Path(path).parent / 'logs/app.log').read_text()
    rows = [json.loads(line) for line in raw.splitlines()]
    records = [row for row in rows if row['event'] == 'archive_review']
    assert len(records) == 1  # One aggregate outcome, no per-document identifiers.
    record = records[0]
    assert record['duration_ms'] == 125
    assert record['service'] == 'ai'
    assert set(record) <= {'event', 'time', 'service', 'status', 'category', 'duration_ms', 'error_type', 'stack'}
    assert all(private not in raw for private in
               (PRIVATE_SOURCE, PRIVATE_MODEL, PRIVATE_RUN, 'ArchiveSensitiveMember',
                'FictionalPrivateOwner', str(Path(path).parent)))
    return record


def test_successful_automatic_archive_and_export_keep_only_safe_status(tmp_path):
    web, path, job = instance(tmp_path / 'data')
    invoke(path, job)
    record = last_record(path)
    assert (record['status'], record['category']) == ('success', 'archive_applied')
    with closing(health.open_db(path)) as db:
        assert db.execute('SELECT confirmed_at FROM documents').fetchone()[0]
        assert db.execute('SELECT state FROM background_jobs').fetchone()[0] == 'done'
        # Even a historical/caller-provided extra field is projected away on export.
        poison = dict(record, document_id=PRIVATE_RUN, model=PRIVATE_MODEL, content=PRIVATE_SOURCE)
        with (tmp_path / 'data/logs/app.log').open('a') as stream:
            stream.write(json.dumps(poison, ensure_ascii=False) + '\n')
        package = diagnostics.export_zip(tmp_path / 'data', db, app=web, destination=tmp_path / 'Downloads')
    with zipfile.ZipFile(package) as archive:
        contents = '\n'.join(archive.read(name).decode() for name in archive.namelist())
        assert all(private not in contents for private in (PRIVATE_SOURCE, PRIVATE_MODEL, PRIVATE_RUN))
        exported = [json.loads(line) for line in archive.read('logs/app.log').decode().splitlines()]
    saved = [row for row in exported if row['event'] == 'archive_review']
    assert len(saved) == 2 and all(row == record for row in saved)


@pytest.mark.parametrize(('mode', 'status', 'category'), [
    ('no_work', 'skipped', 'archive_no_work'),
    ('lease_lost', 'cancelled', 'archive_lease_lost'),
    ('source_changed', 'pending', 'archive_source_changed'),
    ('unreadable', 'success', 'archive_unreadable'),
    ('retry', 'pending', 'archive_retry'),
])
def test_nonfinal_outcomes_have_distinct_safe_categories(tmp_path, mode, status, category):
    _, path, job = instance(tmp_path, count=0 if mode == 'no_work' else 2 if mode == 'retry' else 1,
                            text='' if mode == 'unreadable' else SOURCE)
    with closing(health.open_db(path)) as db, db:
        if mode == 'lease_lost':
            db.execute("UPDATE background_jobs SET owner='FictionalDifferentOwner'")
        elif mode == 'source_changed':
            db.execute("UPDATE documents SET updated_at='2026-04-06'")
        elif mode == 'retry':
            job['attempts'] = 2
    response = (lambda *_args, **_kwargs: {}) if mode == 'retry' else structured
    invoke(path, job, response=response)
    record = last_record(path)
    assert (record['status'], record['category']) == (status, category)


@pytest.mark.parametrize(('mode', 'category', 'error_type'), [
    ('disabled', 'archive_disabled', ValueError),
    ('unassigned', 'archive_unassigned', ValueError),
    ('incomplete', 'archive_incomplete', RuntimeError),
    ('private_error', 'archive_review_failed', RuntimeError),
])
def test_error_category_and_safe_stack_without_exception_message(tmp_path, mode, category, error_type):
    web, path, job = instance(tmp_path)
    if mode == 'unassigned':
        with closing(health.open_db(path)) as db, db:
            db.execute('UPDATE documents SET assignment_pending=1')
    config = {'provider': 'off'} if mode == 'disabled' else CONFIG
    response = (lambda *_args, **_kwargs: {}) if mode == 'incomplete' else structured
    if mode == 'private_error':
        response = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError(PRIVATE_SOURCE + PRIVATE_MODEL))
    with pytest.raises(error_type):
        invoke(path, job, config=config, response=response)
    record = last_record(path)
    assert record['status'] == 'error' and record['category'] == category
    assert record['error_type'] == error_type.__name__ and record['stack']
    with closing(health.open_db(path)) as db:
        package = diagnostics.export_zip(tmp_path, db, app=web, destination=tmp_path / 'Downloads')
    with zipfile.ZipFile(package) as archive:
        contents = '\n'.join(archive.read(name).decode() for name in archive.namelist())
    assert all(private not in contents for private in (PRIVATE_SOURCE, PRIVATE_MODEL, PRIVATE_RUN))
    assert category in contents
