"""Focused isolated regressions for the audited queue, records, and access boundary."""
import base64
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import secrets
import sys
import tempfile
from threading import Barrier, Lock, Thread
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app as health
import archive_review
import background_jobs as jobs
import remote_access as remote
from werkzeug.security import generate_password_hash

JPEG = base64.b64decode('/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAADAAMDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD3+iiigD//2Q==')


def receipt(number, amount='100.00', day='2026-11-18'):
    lines = ['示例医院', '门诊收费票据 票据号码：' + number]
    if day:
        lines.append('开票日期：' + day)
    return '\n'.join(lines + ['费用总额：' + amount, '个人支付：' + amount])


class CoreRegression(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='family-audit-regression-')
        self.addCleanup(self.folder.cleanup)
        self.app = health.create_app(self.folder.name, run_background=False)
        self.path = self.app.config['DB_PATH']
        self.password = secrets.token_urlsafe(14)
        # Explicit AI opt-in preserves the original queue cases; no real client may run.
        unavailable_cli = patch('ai_providers._find_cli', return_value=None)
        unavailable_cli.start()
        self.addCleanup(unavailable_cli.stop)
        with closing(health.open_db(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('ai_config',?)",
                       (json.dumps({'provider': 'codex', 'consent': True}),))
            db.executemany('INSERT INTO members(id,name) VALUES(?,?)', [(1, '上传人'), (2, '妈妈'), (3, '爸爸')])
            for account, member in [(1, 1), (2, 3)]:
                db.execute('INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES(?,?,?,?,?)',
                           (account, member, 'example' + str(account), generate_password_hash(self.password), account == 1))
        self.client = self.app.test_client()
        self.login_session(self.client)
        self.ocr_pages = {}

    def login_session(self, client, uid=1):
        with client.session_transaction() as session:
            session.update(uid=uid, version=0, csrf='regression-csrf')

    def rows(self, sql, args=()):
        with closing(health.open_db(self.path)) as db:
            return [dict(row) for row in db.execute(sql, args)]

    def execute(self, sql, args=()):
        with closing(health.open_db(self.path)) as db, db:
            return db.execute(sql, args).rowcount

    def add_doc(self, member=2, kind='record', text='诊断：健康检查', ai='', confirmed=False, source=None):
        stamp = health.now().isoformat()
        with closing(health.open_db(self.path)) as db, db:
            doc = db.execute('''INSERT INTO documents(member_id,uploader,created_at,updated_at,confirmed_at,
                  kind,doc_date,hospital,title,ocr_text,ai_draft,source_document_id)
                  VALUES(?,1,?,?,?,?,?,'示例医院','测试资料',?,?,?)''',
                  (member, stamp, stamp, stamp if confirmed else None, kind, '2026-11-18', text, ai, source)).lastrowid
        return doc, stamp

    def add_photo(self, doc, raw=b'fake-unique', thumbnail=JPEG):
        with closing(health.open_db(self.path)) as db, db:
            return db.execute('''INSERT INTO photos(document_id,filename,ext,sha,original,preview,thumbnail,ocr_text)
                 VALUES(?,'fixture.jpg','jpg',?,?,?,?,?)''',
                 (doc, hashlib.sha256(raw).hexdigest(), raw, JPEG, thumbnail, '虚构识别文字')).lastrowid

    def upload(self, pages, use_ai=False, client=None):
        raw_items = []
        for index, text in enumerate(pages):
            raw = ('fake-photo:' + text).encode()
            self.ocr_pages[raw] = text
            raw_items.append((io.BytesIO(raw), 'page' + str(index) + '.jpg'))
        data = {'csrf': 'regression-csrf', 'member': '2', 'photos': raw_items}
        if use_ai:
            data['codex'] = '1'
        return (client or self.client).post('/upload', data=data,
                      headers={'Accept': 'application/json'}, content_type='multipart/form-data')

    def fake_photo(self, raw, filename, corners=None):
        return {'text': self.ocr_pages[raw], 'recognized': True, 'ext': 'jpg', 'preview': JPEG,
                'original': raw, 'sha': hashlib.sha256(raw).hexdigest(), 'filename': filename,
                'thumbnail': JPEG, 'scan_enhanced': False, 'scan_corrected': False}

    def work(self, job):
        payload = json.loads(job['payload'])
        if job['kind'] == 'upload':
            health.process_upload_job(self.path, job)
        elif job['kind'] == archive_review.JOB_KIND:
            with closing(health.open_db(self.path)) as db:
                config = health.load_ai_config(db)
            archive_review.process_batch(self.path, job, health.now, config=config)
        else:
            health.finish_ai_draft(self.path, payload['doc_id'], payload['version'], job)

    def run_one(self):
        with patch('app.process_photo', side_effect=self.fake_photo):
            return jobs.run_once(self.path, self.work)

    def queue_ai(self, doc, stamp):
        with closing(health.open_db(self.path)) as db, db:
            return health.enqueue_ai(db, doc, stamp)

    def test_independent_receipts_split_and_same_amount_not_merged(self):
        response = self.upload([receipt('A1001'), receipt('A1002')])
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.run_one())
        docs = self.rows('SELECT id,receipt_no,gross,source_document_id FROM documents ORDER BY id')
        self.assertEqual([doc['receipt_no'] for doc in docs], ['A1001', 'A1002'])
        self.assertEqual([doc['gross'] for doc in docs], [10000, 10000])
        self.assertEqual(docs[1]['source_document_id'], docs[0]['id'])
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM upload_items')[0]['n'], 0)

    def test_mixed_record_and_title_followed_by_number_split(self):
        response = self.upload(['示例医院\n门诊病历\n诊断：健康检查', receipt('A2001', '350.00')])
        self.assertEqual(response.status_code, 200)
        self.run_one()
        docs = self.rows('SELECT kind,gross FROM documents ORDER BY id')
        self.assertEqual([doc['kind'] for doc in docs], ['record', 'receipt'])
        self.assertEqual(docs[1]['gross'], 35000)

    def test_explicit_same_bill_multipage_remains_one_record(self):
        self.upload([receipt('A3001'), receipt('A3001') + '\n第二页备注：付款渠道'])
        self.run_one()
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 1)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 2)

    def test_same_bill_continuation_without_repeated_date(self):
        self.upload([receipt('A3002'), receipt('A3002', day='') + '\n第二页备注：收费项目'])
        self.run_one()
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 1,
                         'Continuation with an explicit same bill number should not split just because date is absent')

    def test_upload_retries_share_job_and_completed_files_deduplicate(self):
        pages = [receipt('A4001')]
        first = self.upload(pages)
        second = self.upload(pages)
        self.assertEqual(first.json['next'], second.json['next'])
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM background_jobs WHERE kind='upload'")[0]['n'], 1)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM upload_items')[0]['n'], 1)
        self.run_one()
        third = self.upload(pages)
        self.assertIn('/document/', third.json['next'])
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 1)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 1)

    def test_nonclinical_continuation_with_same_number_joins_receipt(self):
        self.upload([receipt('A3003'), '票据号码：A3003\n第2页\n项目明细见附页'])
        self.run_one()
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'], 1)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM photos')[0]['n'], 2)

    def test_different_dates_with_same_receipt_number_stay_separate(self):
        groups = health.upload_groups([{'text': receipt('A3004', day='2026-11-17')},
                                       {'text': receipt('A3004', day='2026-11-18')}])
        self.assertEqual(len(groups), 2)

    def test_clinical_page_with_matching_bill_number_is_not_receipt_continuation(self):
        groups = health.upload_groups([{'text': receipt('A3005')},
            {'text': '示例医院\n门诊病历\n票据号码：A3005\n诊断：健康检查'}])
        self.assertEqual(len(groups), 2)
        self.assertEqual(health.suggest(groups[0][0]['text'])['kind'], 'record')

    def test_failed_upload_retry_reuses_active_resubmission_and_reconciles_old_url(self):
        response = self.upload([receipt('A4002')])
        old_url = response.json['next']
        old_id = old_url.rsplit('/', 1)[1]
        self.execute("UPDATE background_jobs SET state='failed',attempts=3 WHERE id=?", (old_id,))
        fresh = self.upload([receipt('A4002')])
        self.assertNotEqual(fresh.json['next'], old_url)
        retry = self.client.post(old_url, data={'csrf': 'regression-csrf'})
        self.assertEqual(retry.status_code, 302)
        self.assertTrue(retry.location.endswith(fresh.json['next']))
        self.run_one()
        old = self.client.get(old_url, headers={'Accept':'application/json'})
        self.assertEqual(old.status_code,200)
        self.assertEqual(old.json['state'],'done')
        self.assertIn('/document/',old.json['next'])
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'],1)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM upload_items')[0]['n'],0)

    def test_move_batch_updates_pending_children_and_keeps_payer(self):
        doc, stamp = self.add_doc()
        child, child_stamp = self.add_doc(kind='receipt', text=receipt('A5001'), ai=health.PENDING_AI, source=doc)
        confirmed, _ = self.add_doc(kind='receipt', confirmed=True, source=doc)
        self.add_photo(doc, b'parent-photo')
        self.add_photo(child, b'child-photo')
        response = self.client.post('/document/' + str(doc), data={'csrf':'regression-csrf','version':stamp,
            'member':'3','kind':'record','doc_date':'2026-11-18','hospital':'示例医院','move_batch':'1'})
        self.assertEqual(response.status_code, 302)
        rows = {row['id']: row for row in self.rows('SELECT * FROM documents')}
        self.assertEqual(rows[doc]['member_id'], 3)
        self.assertEqual(rows[child]['member_id'], 3)
        self.assertEqual(rows[confirmed]['member_id'], 2)
        self.assertIsNone(rows[child]['payer_member_id'])
        self.assertEqual(rows[child]['uploader'], 1)
        self.assertTrue(self.rows("SELECT id FROM background_jobs WHERE work_key=?", (f'ai:{child}:{rows[child]["updated_at"]}',)))

    def test_move_batch_photo_conflict_rolls_back_parent_too(self):
        doc, stamp = self.add_doc()
        child, _ = self.add_doc(kind='receipt', source=doc)
        target, _ = self.add_doc(member=3)
        self.add_photo(doc, b'parent-photo')
        self.add_photo(child, b'child-photo')
        self.add_photo(target, b'child-photo')
        response = self.client.post('/document/' + str(doc), data={'csrf':'regression-csrf','version':stamp,
            'member':'3','kind':'record','doc_date':'2026-11-18','hospital':'示例医院','move_batch':'1'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('同批缴费单', response.get_data(as_text=True))
        self.assertEqual(self.rows('SELECT member_id,confirmed_at FROM documents WHERE id=?',(doc,))[0],
                         {'member_id':2,'confirmed_at':None})
        self.assertEqual(self.rows('SELECT member_id FROM documents WHERE id=?',(child,))[0]['member_id'],2)

    def test_ai_temporary_failure_queues_then_succeeds_without_overwriting_fields(self):
        doc, stamp = self.add_doc(ai=health.PENDING_AI)
        job_id = self.queue_ai(doc, stamp)
        with patch('app.ai_prefill', side_effect=[{'unavailable':True}, {'clinical':{'diagnosis':'健康检查'}}]):
            self.run_one()
            state = self.rows('SELECT * FROM background_jobs WHERE id=?',(job_id,))[0]
            self.assertEqual(state['state'],'queued')
            self.assertEqual(state['attempts'],1)
            self.execute('UPDATE background_jobs SET available_at=0 WHERE id=?',(job_id,))
            self.run_one()
        row=self.rows('SELECT * FROM documents WHERE id=?',(doc,))[0]
        self.assertEqual(row['hospital'],'示例医院')
        self.assertEqual(row['updated_at'],stamp)
        self.assertEqual(json.loads(row['ai_draft'])['clinical']['diagnosis'],'健康检查')
        self.assertEqual(self.rows('SELECT state FROM background_jobs WHERE id=?',(job_id,))[0]['state'],'done')

    def test_failed_ai_can_be_manually_retried_and_restart_recovers_legacy_pending(self):
        doc, stamp=self.add_doc(ai=health.PENDING_AI)
        job_id=self.queue_ai(doc,stamp)
        self.execute("UPDATE background_jobs SET state='failed',attempts=3 WHERE id=?",(job_id,))
        response=self.client.post('/document/'+str(doc)+'/retry-ai',data={'csrf':'regression-csrf','version':stamp},headers={'Accept':'application/json'})
        self.assertEqual(response.status_code,200)
        self.assertTrue(response.json['pending'])
        self.assertEqual(len(self.rows("SELECT * FROM background_jobs WHERE work_key=? AND state='queued'",(f'ai:{doc}:{stamp}',))),1)
        legacy,legacy_stamp=self.add_doc(ai='{"unavailable":true}')
        health.create_app(self.folder.name,run_background=False)
        self.assertEqual(self.rows('SELECT ai_draft FROM documents WHERE id=?',(legacy,))[0]['ai_draft'],health.PENDING_AI)
        self.assertEqual(len(self.rows('SELECT id FROM background_jobs WHERE work_key=?',(f'ai:{legacy}:{legacy_stamp}',))),1)

    def test_ai_completion_cannot_overwrite_confirmed_or_new_version(self):
        for mutation in ['confirmed','version']:
            doc,stamp=self.add_doc(ai=health.PENDING_AI)
            self.queue_ai(doc,stamp)
            def finish_after_user_edit(*args, **kwargs):
                if mutation=='confirmed':
                    self.execute("UPDATE documents SET confirmed_at=?,hospital='人工确认医院',ai_draft='' WHERE id=?",(health.now().isoformat(),doc))
                else:
                    self.execute("UPDATE documents SET updated_at=?,hospital='人工修改医院' WHERE id=?",(health.now().isoformat(),doc))
                return {'hospital':'模型建议医院','clinical':{'diagnosis':'其他'}}
            with patch('app.ai_prefill',side_effect=finish_after_user_edit):
                self.run_one()
            row=self.rows('SELECT * FROM documents WHERE id=?',(doc,))[0]
            self.assertTrue(row['hospital'].startswith('人工'))
            self.assertNotIn('模型建议',row['ai_draft'])

    def test_ai_jobs_are_serial_across_simultaneous_claims(self):
        for _ in range(3):
            doc,stamp=self.add_doc(ai=health.PENDING_AI)
            self.queue_ai(doc,stamp)
        barrier=Barrier(2)
        lock=Lock()
        current=0
        maximum=0
        def handler(job):
            nonlocal current,maximum
            with lock:
                current+=1;maximum=max(maximum,current)
            time.sleep(.08)
            with lock:current-=1
        def claim():
            barrier.wait()
            jobs.run_once(self.path,handler)
        threads=[Thread(target=claim) for _ in range(2)]
        for thread in threads:thread.start()
        for thread in threads:thread.join()
        while jobs.run_once(self.path,handler):pass
        self.assertEqual(maximum,1)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM background_jobs WHERE state='done'")[0]['n'],3)

    def test_expired_job_is_reclaimed_and_old_owner_cannot_commit(self):
        doc,stamp=self.add_doc(ai=health.PENDING_AI)
        job_id=self.queue_ai(doc,stamp)
        self.execute("UPDATE background_jobs SET state='running',owner='dead-owner',lease_until=0,attempts=1 WHERE id=?",(job_id,))
        stale=self.rows('SELECT * FROM background_jobs WHERE id=?',(job_id,))[0]
        seen=[]
        self.assertTrue(jobs.run_once(self.path,lambda job:seen.append(job)))
        self.assertEqual(seen[0]['attempts'],2)
        self.assertNotEqual(seen[0]['owner'],'dead-owner')
        with closing(health.open_db(self.path)) as db,db:
            jobs.complete(db,stale,{'doc_id':999})
        state=self.rows('SELECT * FROM background_jobs WHERE id=?',(job_id,))[0]
        self.assertEqual(state['state'],'done')
        self.assertNotIn('999',state['result'])

    def test_upload_lease_loss_does_not_save_partial_records(self):
        self.upload([receipt('A6001')])
        def lose_lease(raw,filename,corners=None):
            self.execute("UPDATE background_jobs SET owner='replacement-owner',lease_until=? WHERE kind='upload' AND state='running'",(time.time()+90,))
            return self.fake_photo(raw,filename,corners)
        with patch('app.process_photo',side_effect=lose_lease):
            jobs.run_once(self.path,self.work)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM documents')[0]['n'],0)
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM upload_items')[0]['n'],1)
        self.assertEqual(self.rows("SELECT owner FROM background_jobs WHERE kind='upload'")[0]['owner'],'replacement-owner')

    def test_media_etag_is_private_and_checked_after_logout(self):
        doc,_=self.add_doc(confirmed=True)
        photo=self.add_photo(doc)
        first=self.client.get('/photo/'+str(photo)+'?thumbnail=1')
        self.assertEqual(first.status_code,200)
        self.assertEqual(first.headers['Cache-Control'],'private, no-cache, must-revalidate')
        self.assertIn('Cookie',first.headers['Vary'])
        self.assertTrue(first.headers.get('ETag'))
        conditional=self.client.get('/photo/'+str(photo)+'?thumbnail=1',headers={'If-None-Match':first.headers['ETag']})
        self.assertEqual(conditional.status_code,304)
        self.assertEqual(conditional.data,b'')
        self.client.post('/logout',data={'csrf':'regression-csrf'})
        denied=self.client.get('/photo/'+str(photo)+'?thumbnail=1',headers={'If-None-Match':first.headers['ETag']})
        self.assertEqual(denied.status_code,302)
        self.assertIn('/login',denied.location)

    def test_legacy_media_get_generates_and_persists_thumbnail(self):
        binary=ROOT / '.build' / 'health-ocr'
        if not binary.exists():
            self.fail('请先编译 ocr.swift 到 .build/health-ocr；此回归必须实际运行')
        doc,_=self.add_doc(confirmed=True)
        photo=self.add_photo(doc,thumbnail=None)
        with patch('app.OCR',binary):
            result=self.client.get('/photo/'+str(photo)+'?thumbnail=1')
        self.assertEqual(result.status_code,200)
        self.assertTrue(result.data.startswith(b'\xff\xd8'))
        saved=self.rows('SELECT thumbnail,original FROM photos WHERE id=?',(photo,))[0]
        self.assertEqual(saved['thumbnail'],result.data)
        self.assertEqual(saved['original'],b'fake-unique')

    def test_legacy_schema_migrates_without_losing_photo_or_member(self):
        doc,_=self.add_doc(confirmed=True)
        photo=self.add_photo(doc)
        self.execute('ALTER TABLE photos DROP COLUMN thumbnail')
        health.create_app(self.folder.name,run_background=False)
        row=self.rows('SELECT original,thumbnail FROM photos WHERE id=?',(photo,))[0]
        self.assertEqual(row['original'],b'fake-unique')
        self.assertIsNone(row['thumbnail'])
        self.assertEqual(self.rows('SELECT member_id FROM documents WHERE id=?',(doc,))[0]['member_id'],2)

    def test_account_limiter_does_not_block_other_family_account(self):
        first,second=self.app.test_client(),self.app.test_client()
        for client in [first,second]:client.get('/login')
        def sign_in(client,name,password):
            with client.session_transaction() as session:csrf=session['csrf']
            return client.post('/login',data={'csrf':csrf,'username':name,'password':password})
        for _ in range(12):sign_in(first,'example1','wrong-test-passphrase')
        blocked=sign_in(first,'example1',self.password)
        self.assertIn('尝试次数过多',blocked.get_data(as_text=True))
        accepted=sign_in(second,'example2',self.password)
        self.assertEqual(accepted.status_code,302)
        with second.session_transaction() as session:self.assertEqual(session['uid'],2)

    def test_paired_authenticated_device_renews_but_revocation_blocks_cached_photo(self):
        doc,_=self.add_doc(confirmed=True)
        photo=self.add_photo(doc)
        remote_app=health.create_app(self.folder.name,secure=True,family_remote=True,run_background=False)
        client=remote_app.test_client()
        with closing(health.open_db(self.path)) as db,db:
            token=remote.pair_device(db,remote.new_invite(db,'fixture-device'))
            near_expiry=int(time.time())+60
            db.execute('UPDATE remote_devices SET expires_at=? WHERE device_hash=?',(near_expiry,remote.digest(token)))
        client.set_cookie(remote.DEVICE_COOKIE,token,domain='localhost',secure=True)
        client.get('/login',base_url='https://localhost')
        self.assertEqual(self.rows('SELECT expires_at FROM remote_devices WHERE device_hash=?',(remote.digest(token),))[0]['expires_at'],near_expiry)
        self.login_session(client)
        first=client.get('/photo/'+str(photo)+'?thumbnail=1',base_url='https://localhost')
        self.assertEqual(first.status_code,200)
        expires=self.rows('SELECT expires_at FROM remote_devices WHERE device_hash=?',(remote.digest(token),))[0]['expires_at']
        self.assertGreater(expires,int(time.time())+remote.DEVICE_TTL//2)
        self.assertTrue(any(remote.DEVICE_COOKIE in value for value in first.headers.getlist('Set-Cookie')))
        self.execute('DELETE FROM remote_devices WHERE device_hash=?',(remote.digest(token),))
        denied=client.get('/photo/'+str(photo)+'?thumbnail=1',base_url='https://localhost',headers={'If-None-Match':first.headers['ETag']})
        self.assertEqual(denied.status_code,303)
        self.assertIn('/remote-access',denied.location)
        self.assertEqual(denied.headers['Cache-Control'],'no-store')

    def test_unpaired_device_cannot_use_conditional_photo_request(self):
        remote_app=health.create_app(self.folder.name,secure=True,family_remote=True,run_background=False)
        client=remote_app.test_client()
        self.login_session(client)
        response=client.get('/photo/1?thumbnail=1',base_url='https://localhost',headers={'If-None-Match':'"old-hash"'})
        self.assertEqual(response.status_code,303)
        self.assertIn('/remote-access',response.location)
        self.assertEqual(response.headers['Cache-Control'],'no-store')


if __name__=='__main__':
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(CoreRegression)
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    proof={'tests_run':result.testsRun,'failures':[{'test':str(test),'traceback':failure} for test,failure in result.failures],
           'errors':[{'test':str(test),'traceback':error} for test,error in result.errors],
           'skipped':[{'test':str(test),'reason':reason} for test,reason in result.skipped],
           'scope':'临时SQLite、虚构图片与可控OCR/AI，真实端点/事务/队列/访问保护，无生产数据库操作。'}
    print(json.dumps(proof, ensure_ascii=False, indent=2))
    raise SystemExit(not result.wasSuccessful())
