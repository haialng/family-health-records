"""End-to-end regressions for resumable multi-request medical-photo uploads."""
import importlib.util
import io
import json
from pathlib import Path
import secrets
import sys
from threading import Barrier, Lock, Thread
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

fixture_spec = importlib.util.spec_from_file_location(
    'family_core_regression_helpers', ROOT / 'tests/audit-core-regression.py'
)
fixtures = importlib.util.module_from_spec(fixture_spec)
fixture_spec.loader.exec_module(fixtures)
health = fixtures.health


class BulkUploadRegression(fixtures.CoreRegression):
    """Reuse the existing isolated fixture, running only new bulk-specific cases."""

    def batch(self, count=11, batch_id=None, client=None, **changes):
        batch_id = batch_id or secrets.token_hex(16)
        payload = {
            'batch_id': batch_id,
            'count': count,
            'member': 2,
            'codex': False,
            'csrf': 'regression-csrf',
        }
        payload.update(changes)
        payload['codex'] = '1' if payload['codex'] else '0'
        response = (client or self.client).post('/upload-batches', data=payload, headers={'Accept': 'application/json'})
        return batch_id, response

    def page(self, number, text=None, raw=None):
        raw = raw or ('bulk-fixture-photo-' + str(number)).encode()
        text = text or (
            '示例医院\n门诊病历\n资料页码：' + str(number)
            + '\n主诉：归档资料核对\n诊断：健康检查'
        )
        self.ocr_pages[raw] = text
        return {'raw': raw, 'filename': 'page-' + str(number).zfill(3) + '.jpg'}

    def pages(self, count):
        return [self.page(index) for index in range(count)]

    def chunk(self, batch_id, offset, pages, corners=None, client=None, csrf='regression-csrf'):
        data = {
            'csrf': csrf,
            'offset': str(offset),
            'photos': [(io.BytesIO(page['raw']), page['filename']) for page in pages],
        }
        if corners is not None:
            data['photo_corners'] = corners if isinstance(corners, str) else json.dumps(corners)
        return (client or self.client).post(
            '/upload-batches/' + batch_id + '/photos',
            data=data,
            content_type='multipart/form-data',
        )

    def finish(self, batch_id, client=None, csrf='regression-csrf'):
        return (client or self.client).post(
            '/upload-batches/' + batch_id + '/finish', data={'csrf': csrf}, headers={'Accept': 'application/json'}
        )

    def cancel(self, batch_id, client=None, csrf='regression-csrf'):
        return (client or self.client).post(
            '/upload-batches/' + batch_id + '/cancel', data={'csrf': csrf}, headers={'Accept': 'application/json'}
        )

    def assert_received(self, response, count):
        self.assertTrue(200 <= response.status_code < 300, response.get_data(as_text=True))
        self.assertIsNotNone(response.json)
        self.assertEqual(response.json.get('received'), count)

    def complete_staging(self, pages, batch_id=None):
        batch_id, response = self.batch(count=len(pages), batch_id=batch_id)
        self.assert_received(response, 0)
        for offset in range(0, len(pages), 4):
            self.assert_received(self.chunk(batch_id, offset, pages[offset:offset + 4]), min(offset + 4, len(pages)))
        response = self.finish(batch_id)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertTrue(response.json['next'].startswith(('/upload-job/', '/document/')))
        return batch_id, response.json['next']

    def test_bulk_eleven_pages_are_one_ordered_document_after_three_requests(self):
        pages = self.pages(11)
        batch_id, target = self.complete_staging(pages)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM background_jobs WHERE kind='upload' AND state IN ('queued','running')")[0]['n'], 1)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 0)
        staged = self.rows('SELECT position,original FROM upload_items ORDER BY position')
        self.assertEqual([item['position'] for item in staged], list(range(11)))
        self.assertEqual([item['original'] for item in staged], [page['raw'] for page in pages])
        self.assertTrue(self.run_one())
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 1)
        saved = self.rows('SELECT original FROM photos ORDER BY id')
        self.assertEqual([item['original'] for item in saved], [page['raw'] for page in pages])
        progress = self.client.get(target, headers={'Accept': 'application/json'})
        self.assertEqual(progress.json['state'], 'done')
        self.assertIn('/document/', progress.json['next'])
        resumed_id, resumed = self.batch(count=11, batch_id=batch_id)
        self.assertEqual(resumed_id, batch_id)
        self.assertEqual(resumed.status_code, 200)
        self.assertIn('next', resumed.json)

    def test_bulk_exact_chunk_replay_is_idempotent_after_lost_response(self):
        pages = self.pages(11)
        batch_id, started = self.batch()
        self.assert_received(started, 0)
        self.assert_received(self.chunk(batch_id, 0, pages[:4]), 4)
        self.assert_received(self.chunk(batch_id, 0, pages[:4]), 4)
        self.assert_received(self.chunk(batch_id, 4, pages[4:8]), 8)
        # A delayed retry of the first chunk reports the current complete prefix.
        self.assert_received(self.chunk(batch_id, 0, pages[:4]), 8)
        _, resumed = self.batch(batch_id=batch_id)
        self.assert_received(resumed, 8)
        self.assert_received(self.chunk(batch_id, 8, pages[8:]), 11)
        first = self.finish(batch_id)
        replay = self.finish(batch_id)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(first.json['next'], replay.json['next'])
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM upload_items')[0]['n'], 11)
        self.run_one()
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 11)

    def test_bulk_mismatched_replay_or_hole_returns_conflict_without_mutation(self):
        pages = self.pages(11)
        batch_id, _ = self.batch()
        missing_prefix = self.chunk(batch_id, 4, pages[4:8])
        self.assertEqual(missing_prefix.status_code, 409)
        self.assert_received(self.chunk(batch_id, 0, pages[:4]), 4)
        changed = [self.page(900)] + pages[1:4]
        self.assertEqual(self.chunk(batch_id, 0, changed).status_code, 409)
        self.assertEqual(self.chunk(batch_id, 8, pages[8:]).status_code, 409)
        _, resumed = self.batch(batch_id=batch_id)
        self.assert_received(resumed, 4)
        self.assert_received(self.chunk(batch_id, 4, pages[4:8]), 8)
        self.assert_received(self.chunk(batch_id, 8, pages[8:]), 11)
        self.assertEqual(self.finish(batch_id).status_code, 200)
        self.run_one()
        saved = self.rows('SELECT original FROM photos ORDER BY id')
        self.assertEqual([row['original'] for row in saved], [page['raw'] for page in pages])

    def test_bulk_premature_finish_preserves_staging_and_can_resume(self):
        pages = self.pages(7)
        batch_id, _ = self.batch(count=7)
        self.assertEqual(self.finish(batch_id).status_code, 409)
        self.assert_received(self.chunk(batch_id, 0, pages[:4]), 4)
        self.assertEqual(self.finish(batch_id).status_code, 409)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM background_jobs WHERE state IN ('queued','running')")[0]['n'], 0)
        self.assert_received(self.chunk(batch_id, 4, pages[4:]), 7)
        self.assertEqual(self.finish(batch_id).status_code, 200)
        self.run_one()
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 7)

    def test_bulk_corner_hints_are_chunk_local_and_follow_each_page(self):
        pages = self.pages(11)
        hints = []
        for index in range(11):
            left = round(0.10 + index * 0.001, 3)
            hints.append([
                {'x': left, 'y': 0.1}, {'x': 0.9, 'y': 0.1},
                {'x': 0.9, 'y': 0.9}, {'x': left, 'y': 0.9},
            ])
        batch_id, _ = self.batch()
        for offset in (0, 4, 8):
            response = self.chunk(batch_id, offset, pages[offset:offset + 4], hints[offset:offset + 4])
            self.assert_received(response, min(offset + 4, 11))
        self.assertEqual(self.finish(batch_id).status_code, 200)
        seen = []

        def observe(raw, filename, corners=None):
            seen.append((raw, corners))
            return self.fake_photo(raw, filename, corners)

        with patch('app.process_photo', side_effect=observe):
            self.assertTrue(fixtures.jobs.run_once(self.path, self.work))
        self.assertEqual([raw for raw, _ in seen], [page['raw'] for page in pages])
        self.assertEqual([corners for _, corners in seen], hints)

    def test_bulk_receipt_split_spans_request_boundary_and_continuation_stays_together(self):
        pages = self.pages(11)
        pages[3] = self.page(103, fixtures.receipt('CROSS001', '150.00'))
        pages[4] = self.page(104, '票据号码：CROSS001\n第2页\n收费项目明细')
        pages[8] = self.page(108, fixtures.receipt('CROSS002', '175.00'))
        self.complete_staging(pages)
        self.run_one()
        docs = self.rows('SELECT id,kind,receipt_no,gross FROM documents ORDER BY id')
        self.assertEqual(len(docs), 3)
        self.assertEqual(docs[0]['kind'], 'record')
        self.assertEqual([doc['receipt_no'] for doc in docs[1:]], ['CROSS001', 'CROSS002'])
        self.assertEqual([doc['gross'] for doc in docs[1:]], [15000, 17500])
        per_doc = self.rows('SELECT document_id,COUNT(*) AS n FROM photos GROUP BY document_id ORDER BY document_id')
        self.assertEqual([row['n'] for row in per_doc], [8, 2, 1])
        clinical_raw = self.rows('SELECT original FROM photos WHERE document_id=? ORDER BY id', (docs[0]['id'],))
        self.assertEqual([row['original'] for row in clinical_raw], [page['raw'] for index, page in enumerate(pages) if index not in (3, 4, 8)])

    def test_bulk_other_account_cannot_resume_append_finish_or_cancel_owned_draft(self):
        pages = self.pages(3)
        batch_id, _ = self.batch(count=3)
        self.assert_received(self.chunk(batch_id, 0, pages[:2]), 2)
        other = self.app.test_client()
        self.login_session(other, uid=2)
        responses = [
            self.batch(count=3, batch_id=batch_id, client=other)[1],
            self.chunk(batch_id, 2, pages[2:], client=other),
            self.finish(batch_id, client=other), self.cancel(batch_id, client=other),
        ]
        self.assertEqual([response.status_code for response in responses], [404, 404, 404, 404])
        _, own_status = self.batch(count=3, batch_id=batch_id)
        self.assert_received(own_status, 2)
        self.assert_received(self.chunk(batch_id, 2, pages[2:]), 3)
        self.assertEqual(self.finish(batch_id).status_code, 200)

    def test_bulk_owner_can_cancel_unfinished_draft_and_finished_cancel_keeps_work(self):
        pages = self.pages(3)
        batch_id, _ = self.batch(count=3)
        self.assert_received(self.chunk(batch_id, 0, pages[:2]), 2)
        cancelled = self.cancel(batch_id)
        self.assertTrue(200 <= cancelled.status_code < 300)
        self.assertEqual(self.chunk(batch_id, 2, pages[2:]).status_code, 404)
        self.assertEqual(self.finish(batch_id).status_code, 404)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM background_jobs')[0]['n'], 0)
        finished, target = self.complete_staging(pages)
        cancel_finished = self.cancel(finished)
        self.assertEqual(cancel_finished.status_code, 200)
        self.assertEqual(cancel_finished.json['next'], target)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM upload_items')[0]['n'], 3)
        self.run_one()
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 3)

    def test_bulk_start_replay_cannot_change_count_member_or_ai_mode(self):
        batch_id, _ = self.batch(count=11)
        variants = [
            {'count': 10}, {'member': 3}, {'codex': True},
        ]
        for changes in variants:
            count = changes.pop('count', 11)
            with self.subTest(changes=changes, count=count):
                _, response = self.batch(count=count, batch_id=batch_id, **changes)
                self.assertEqual(response.status_code, 409)
        _, unchanged = self.batch(batch_id=batch_id)
        self.assert_received(unchanged, 0)

    def test_bulk_mutating_requests_require_csrf_and_login(self):
        _, bad_start = self.batch(count=2, csrf='wrong')
        self.assertEqual(bad_start.status_code, 400)
        batch_id, _ = self.batch(count=2)
        pages = self.pages(2)
        self.assertEqual(self.chunk(batch_id, 0, pages, csrf='wrong').status_code, 400)
        self.assertEqual(self.finish(batch_id, csrf='wrong').status_code, 400)
        self.assertEqual(self.cancel(batch_id, csrf='wrong').status_code, 400)
        outsider = self.app.test_client()
        _, denied = self.batch(count=2, client=outsider)
        self.assertIn(denied.status_code, (302, 303))
        self.assertIn('/login', denied.location)
        _, status = self.batch(count=2, batch_id=batch_id)
        self.assert_received(status, 0)

    def test_bulk_invalid_batch_bounds_chunk_size_and_corner_bounds_are_rejected(self):
        for identifier in ('X' * 32, 'a' * 31, '../bad', 'g' * 32):
            with self.subTest(identifier=identifier):
                _, response = self.batch(count=2, batch_id=identifier)
                self.assertTrue(400 <= response.status_code < 500)
        for count in (0, -1, 121, 2.5):
            with self.subTest(count=count):
                _, response = self.batch(count=count)
                self.assertTrue(400 <= response.status_code < 500)
        pages = self.pages(5)
        batch_id, _ = self.batch(count=5)
        self.assertTrue(400 <= self.chunk(batch_id, 0, pages).status_code < 500)
        self.assertTrue(400 <= self.chunk(batch_id, -1, pages[:1]).status_code < 500)
        self.assertTrue(400 <= self.chunk(batch_id, 0, []).status_code < 500)
        invalid_corners = [[{'x': -0.1, 'y': 0.2}, {'x': 0.9, 'y': 0.2},
                            {'x': 0.9, 'y': 0.9}, {'x': 0.1, 'y': 0.9}]]
        self.assertTrue(400 <= self.chunk(batch_id, 0, pages[:1], invalid_corners).status_code < 500)
        self.assertTrue(400 <= self.chunk(batch_id, 0, pages[:1], '{broken').status_code < 500)
        self.assertTrue(400 <= self.chunk(batch_id, 0, pages[:2], [None]).status_code < 500)
        _, status = self.batch(count=5, batch_id=batch_id)
        self.assert_received(status, 0)
        self.assert_received(self.chunk(batch_id, 0, pages[:4]), 4)
        self.assert_received(self.chunk(batch_id, 4, pages[4:]), 5)

    def test_bulk_oversize_photo_and_chunk_are_rejected_without_partial_append(self):
        batch_id, _ = self.batch(count=4)
        oversized = self.page(501, raw=b'x' * (16 * 1024 * 1024 + 1))
        response = self.chunk(batch_id, 0, [oversized])
        self.assertTrue(400 <= response.status_code < 500)
        too_big_chunk = [self.page(601 + index, raw=bytes([65 + index]) * (12 * 1024 * 1024)) for index in range(3)]
        response = self.chunk(batch_id, 0, too_big_chunk)
        self.assertTrue(400 <= response.status_code < 500)
        _, status = self.batch(count=4, batch_id=batch_id)
        self.assert_received(status, 0)

    def test_bulk_parallel_finish_reuses_one_job_and_one_ordered_set(self):
        pages = self.pages(11)
        batch_id, _ = self.batch()
        for offset in (0, 4, 8):
            self.assert_received(self.chunk(batch_id, offset, pages[offset:offset + 4]), min(offset + 4, 11))
        barrier = Barrier(2)
        mutex = Lock()
        responses = []
        exceptions = []

        def finish_together():
            try:
                client = self.app.test_client()
                self.login_session(client)
                barrier.wait(timeout=5)
                response = self.finish(batch_id, client=client)
                with mutex:
                    responses.append((response.status_code, response.json))
            except Exception as error:
                with mutex:
                    exceptions.append(repr(error))

        threads = [Thread(target=finish_together) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertFalse(exceptions, exceptions)
        self.assertEqual(len(responses), 2)
        self.assertEqual([status for status, _ in responses], [200, 200])
        self.assertEqual(responses[0][1]['next'], responses[1][1]['next'])
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM background_jobs WHERE kind='upload' AND state IN ('queued','running')")[0]['n'], 1)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM upload_items')[0]['n'], 11)
        self.run_one()
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 1)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 11)

    def test_bulk_two_batches_with_exact_same_collection_share_active_job(self):
        pages = self.pages(11)
        _, first_target = self.complete_staging(pages)
        _, second_target = self.complete_staging(pages)
        self.assertEqual(first_target, second_target)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM background_jobs WHERE kind='upload' AND state IN ('queued','running')")[0]['n'], 1)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM upload_items')[0]['n'], 11)
        self.run_one()
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 11)
        _, after_completion = self.complete_staging(pages)
        self.assertIn('/document/', after_completion)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 11)

    def test_bulk_unfinished_staging_is_not_claimed_by_background_worker(self):
        pages = self.pages(5)
        batch_id, _ = self.batch(count=5)
        self.assert_received(self.chunk(batch_id, 0, pages[:4]), 4)
        handler = unittest.mock.Mock()
        self.assertFalse(fixtures.jobs.run_once(self.path, handler))
        handler.assert_not_called()
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 0)
        self.assert_received(self.chunk(batch_id, 4, pages[4:]), 5)
        self.assertEqual(self.finish(batch_id).status_code, 200)
        self.assertTrue(self.run_one())
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 5)

    def test_bulk_repeated_photo_across_chunks_is_saved_once_in_first_seen_order(self):
        unique = self.pages(7)
        pages = unique[:4] + [unique[2]] + unique[4:]
        self.complete_staging(pages)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM upload_items')[0]['n'], 7)
        self.assertTrue(self.run_one())
        saved = self.rows('SELECT original FROM photos ORDER BY id')
        self.assertEqual([row['original'] for row in saved], [page['raw'] for page in unique])
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 1)

    def test_bulk_simultaneous_distinct_batches_with_same_photos_create_one_job(self):
        pages = self.pages(5)
        identifiers = []
        for _ in range(2):
            batch_id, response = self.batch(count=5)
            self.assert_received(response, 0)
            self.assert_received(self.chunk(batch_id, 0, pages[:4]), 4)
            self.assert_received(self.chunk(batch_id, 4, pages[4:]), 5)
            identifiers.append(batch_id)
        barrier = Barrier(2)
        responses, errors = [], []
        mutex = Lock()

        def submit(batch_id):
            try:
                client = self.app.test_client()
                self.login_session(client)
                barrier.wait(timeout=5)
                response = self.finish(batch_id, client=client)
                with mutex:
                    responses.append((response.status_code, response.json))
            except Exception as error:
                with mutex:
                    errors.append(repr(error))

        threads = [Thread(target=submit, args=(identifier,)) for identifier in identifiers]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertFalse(errors, errors)
        self.assertEqual([status for status, _ in responses], [200, 200])
        self.assertEqual(responses[0][1]['next'], responses[1][1]['next'])
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM background_jobs WHERE state IN ('queued','running')")[0]['n'], 1)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM upload_items')[0]['n'], 5)
        self.assertTrue(self.run_one())
        self.assertFalse(self.run_one())
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 5)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 1)

    def test_bulk_legacy_single_request_upload_remains_compatible(self):
        response = self.upload(['示例医院\n门诊病历\n诊断：健康检查'])
        self.assertEqual(response.status_code, 200)
        self.assertIn('/upload-job/', response.json['next'])
        self.assertTrue(self.run_one())
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 1)


if __name__ == '__main__':
    test_names = sorted(name for name in dir(BulkUploadRegression) if name.startswith('test_bulk_'))
    suite = unittest.TestSuite(BulkUploadRegression(name) for name in test_names)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    summary = {
        'tests_run': result.testsRun,
        'test_names': test_names,
        'failures': [{'test': str(test), 'traceback': detail} for test, detail in result.failures],
        'errors': [{'test': str(test), 'traceback': detail} for test, detail in result.errors],
        'skipped': [{'test': str(test), 'reason': detail} for test, detail in result.skipped],
        'scope': '临时SQLite和虚构照片，真实分批上传控制器及持久队列，OCR替身验证完整集合分类、顺序和幂等，无生产数据。',
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    raise SystemExit(not result.wasSuccessful())
