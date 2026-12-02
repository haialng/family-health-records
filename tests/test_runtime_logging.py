"""Exercise real failure paths with fictional sensitive text and isolated storage."""
from contextlib import closing
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest
from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health
import background_jobs as jobs
import backup
import desktop_runtime

PRIVATE = '虚构患者青岚，病历内容肺部随访，手机号13912345678，token=fictional-sensitive-token'


def application(tmp_path):
    instance = health.create_app(tmp_path, run_background=False)
    with closing(health.open_db(instance.config['DB_PATH'])) as db, db:
        db.execute("INSERT INTO members VALUES (1,'虚构管理员')")
        db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES (1,1,'fictional-admin',?,1)",
                   (generate_password_hash('fictional-password-long'),))
        db.execute("INSERT OR REPLACE INTO settings VALUES ('setup_step','done')")
    return instance


def records(tmp_path):
    raw = (tmp_path / 'logs/app.log').read_text()
    assert PRIVATE not in raw
    for private in ('虚构患者青岚', '肺部随访', '13912345678', 'fictional-sensitive-token'):
        assert private not in raw
    return [json.loads(line) for line in raw.splitlines()]


def test_flask_unhandled_exception_has_safe_stack_and_preserves_500(tmp_path):
    instance = application(tmp_path)
    instance.config['PROPAGATE_EXCEPTIONS'] = False

    @instance.route('/runtime-failure')
    def runtime_failure():
        raise RuntimeError(PRIVATE)

    client = instance.test_client()
    with client.session_transaction() as state:
        state['uid'], state['version'] = 1, 0
    response = client.get('/runtime-failure')
    assert response.status_code == 500
    assert PRIVATE not in response.get_data(as_text=True)
    entry = next(item for item in records(tmp_path) if item['event'] == 'flask_exception')
    assert entry['error_type'] == 'RuntimeError'
    assert entry['stack']
    assert all(set(frame) == {'file', 'line', 'function'} for frame in entry['stack'])


def test_backup_failure_records_fixed_metadata_and_no_password(tmp_path):
    application(tmp_path)
    with patch.object(backup, '_create_backup', side_effect=ValueError(PRIVATE)):
        with pytest.raises(ValueError):
            backup.backup_database(tmp_path, password='fictional-backup-password')
    entries = [entry for entry in records(tmp_path) if entry['event'] == 'backup']
    assert [entry['status'] for entry in entries] == ['started', 'error']
    assert entries[-1]['error_type'] == 'ValueError'
    assert 'fictional-backup-password' not in (tmp_path / 'logs/app.log').read_text()


def test_upload_ocr_failure_and_job_failure_omit_original_input(tmp_path):
    instance = application(tmp_path)
    path = instance.config['DB_PATH']
    with closing(health.open_db(path)) as db, db:
        job_id, _ = jobs.enqueue(db, 'upload', 'fictional-upload',
                                 {'member_id': 1, 'uploader': 1, 'use_ai': False})
        db.execute('INSERT INTO upload_items(job_id,position,filename,original) VALUES (?,0,?,?)',
                   (job_id, 'fictional-photo.jpg', b'fictional-image-bytes'))
    with patch.object(health, 'process_photo', side_effect=ValueError(PRIVATE)):
        assert jobs.run_once(path, lambda job: health.process_upload_job(path, job))
    entries = records(tmp_path)
    assert any(item['event'] == 'ocr' and item['status'] == 'error' for item in entries)
    assert any(item['event'] == 'background_job' and item['status'] == 'error' for item in entries)
    assert 'fictional-photo.jpg' not in (tmp_path / 'logs/app.log').read_text()


def test_startup_error_does_not_log_launch_item_or_exception_input(tmp_path):
    with patch.object(desktop_runtime, '_set_login', side_effect=ValueError(PRIVATE)):
        with pytest.raises(ValueError):
            desktop_runtime.set_login(True, tmp_path)
    entries = records(tmp_path)
    assert [item['status'] for item in entries if item['event'] == 'startup'] == ['starting', 'error']
