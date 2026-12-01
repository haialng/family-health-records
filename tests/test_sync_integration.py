"""Fictional HTTP, queue and scheduler integration, with isolated fake Keychain."""
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import fcntl
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as health
import backup
import cloud_sync
import sync_runtime

KEY = b'fictional-recovery-key-for-integration-42'


class SyncIntegration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='family-sync-integration-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.data = self.root / 'data'
        self.cloud = self.root / 'cloud'
        self.app = health.create_app(self.data, run_background=False)
        self.app.config['TESTING'] = True
        self.path = self.app.config['DB_PATH']
        with closing(health.open_db(self.path)) as db, db:
            db.executemany('INSERT INTO members(id,name) VALUES (?,?)', [(1,'虚构管理员'),(2,'虚构家人')])
            db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES(1,1,'sample',?,1)",
                       (generate_password_hash('fictional-password-long'),))
            db.execute("INSERT OR REPLACE INTO settings VALUES('setup_step','done')")
        self.client = self.app.test_client()
        with self.client.session_transaction() as state:
            state.update(uid=1,version=0,csrf='fictional-csrf')
        self.keys = {}
        def load(data_dir=backup.DATA):
            if str(data_dir) not in self.keys:
                raise ValueError('尚未启用')
            return self.keys[str(data_dir)]
        def save(data_dir,key):
            self.keys[str(data_dir)] = key.encode() if isinstance(key,str) else key
        self.load_patch = patch.object(backup,'load_recovery_key',side_effect=load)
        self.save_patch = patch.object(backup,'save_recovery_key',side_effect=save)
        self.load_patch.start(); self.save_patch.start()
        self.addCleanup(self.load_patch.stop); self.addCleanup(self.save_patch.stop)

    def post(self,url,data=None,client=None):
        client = client or self.client
        with client.session_transaction() as session:
            csrf = session.get('csrf','')
        return client.post(url,data={'csrf':csrf,**(data or {})})

    def configure(self,pdf=False):
        result = self.post('/settings/cloud',{'sync_provider':'custom','custom_path':str(self.cloud),
                  'delete_original':'1',**({'sync_pdf':'1','pdf_consent':'1'} if pdf else {})})
        self.assertEqual(result.status_code,303)

    def fake_photo(self,raw,filename,corners=None):
        return {'filename':filename,'ext':'png','sha':hashlib.sha256(raw).hexdigest(),'original':raw,
                'preview':b'fictional-preview','text':'虚构示例医院\n门诊病历\n诊断：健康检查','recognized':True}

    def process_queue(self):
        with patch.object(health,'process_photo',side_effect=self.fake_photo):
            return health.jobs.run_once(self.path,lambda job:health.process_upload_job(self.path,job))

    def test_key_acknowledgment_download_and_reenable_preserves_key(self):
        page=self.post('/settings/backup-key').get_data(as_text=True)
        self.assertIn('我已保存好',page)
        self.assertEqual(self.post('/settings/backup-key',{'action':'confirm'}).status_code,400)
        download=self.post('/settings/backup-key',{'action':'download'})
        key=download.get_data(as_text=True).splitlines()[2]
        with self.client.session_transaction() as session:
            self.assertNotIn(key,json.dumps(dict(session)))
        self.assertEqual(self.post('/settings/backup-key',{'action':'confirm','saved':'1'}).status_code,303)
        self.assertEqual(self.keys[str(self.data)],key.encode())
        self.post('/settings/backup-disable')
        self.assertIn(key,self.post('/settings/backup-key').get_data(as_text=True))
        with closing(health.open_db(self.path)) as db:
            self.assertNotIn(key,repr(db.execute('SELECT * FROM settings').fetchall()))

    def test_daily_verified_encrypted_backup_and_cloud_copy(self):
        self.configure()
        self.keys[str(self.data)]=KEY
        with closing(health.open_db(self.path)) as db,db:
            db.execute("INSERT OR REPLACE INTO settings VALUES('backup_config',?)",(json.dumps({'enabled':True}),))
        first=sync_runtime.tick(self.data)
        self.assertTrue(first['backup']['verified'])
        self.assertEqual(first['errors'],[])
        sync_runtime.tick(self.data)
        self.assertEqual(len(list((self.data/'backups').glob('*.fhb'))),1)
        files=list((self.cloud/'备份').iterdir())
        self.assertEqual(len(files),1)
        self.assertTrue(files[0].read_bytes().startswith(backup.MAGIC))
        self.assertNotIn(b'SQLite format 3',files[0].read_bytes())
        self.assertEqual(self.post('/settings/backup-now').status_code,303)
        self.assertEqual(len(list((self.cloud/'备份').glob('*.fhb'))),2)

    def test_root_inbox_waits_for_queue_and_requires_assignment(self):
        self.configure()
        source=self.cloud/'收件箱'/'fictional.png';source.write_bytes(b'fictional-raw')
        sync_runtime.tick(self.data);sync_runtime.tick(self.data)
        self.assertTrue(source.exists())
        self.process_queue()
        sync_runtime.tick(self.data)
        self.assertFalse(source.exists())
        with closing(health.open_db(self.path)) as db:
            row=dict(db.execute('SELECT * FROM documents').fetchone())
        self.assertEqual(row['assignment_pending'],1)
        self.assertIsNone(row['confirmed_at'])
        page=self.client.get('/document/'+str(row['id'])).get_data(as_text=True)
        self.assertIn('待分配',page)
        fields={'version':row['updated_at'],'kind':'record','doc_date':'2026-11-29','hospital':'虚构医院'}
        self.post('/document/'+str(row['id']),fields)
        with closing(health.open_db(self.path)) as db:
            self.assertIsNone(db.execute('SELECT confirmed_at FROM documents').fetchone()[0])
        fields['member']='2'
        self.assertEqual(self.post('/document/'+str(row['id']),fields).status_code,302)
        with closing(health.open_db(self.path)) as db:
            record=db.execute('SELECT * FROM documents').fetchone()
            self.assertEqual((record['member_id'],record['assignment_pending']),(2,0))
            self.assertTrue(record['confirmed_at'])

    def test_failed_import_keeps_source_and_durable_original(self):
        self.configure()
        source=self.cloud/'收件箱'/'invalid.jpg';source.write_bytes(b'invalid-fictional-image')
        sync_runtime.tick(self.data);sync_runtime.tick(self.data)
        with patch.object(health,'process_photo',side_effect=ValueError('虚构识别失败')):
            health.jobs.run_once(self.path,lambda job:health.process_upload_job(self.path,job))
        state=sync_runtime.tick(self.data)
        self.assertTrue(source.exists())
        self.assertTrue(state['inbox']['errors'])
        with closing(health.open_db(self.path)) as db:
            self.assertEqual(db.execute('SELECT original FROM upload_items').fetchone()[0],source.read_bytes())

    def test_pdf_consent_and_archive_export_refresh(self):
        self.post('/settings/cloud',{'sync_provider':'custom','custom_path':str(self.cloud),'sync_pdf':'1'})
        with closing(health.open_db(self.path)) as db:
            self.assertEqual(sync_runtime.config(db,'cloud_config'),{})
        self.configure(pdf=True)
        state=sync_runtime.tick(self.data)
        self.assertEqual(state['errors'],[])
        self.assertEqual(len(list((self.cloud/'复诊汇总').glob('*.pdf'))),2)
        self.assertTrue(all(path.read_bytes().startswith(b'%PDF') for path in (self.cloud/'复诊汇总').glob('*.pdf')))

    def test_restore_ui_wrong_key_and_pre_restore_backup(self):
        self.keys[str(self.data)]=KEY
        created=backup.backup_database(self.data)
        encrypted=(self.data/'backups'/created['file']).read_bytes()
        target_dir=self.root/'target'
        target=health.create_app(target_dir,run_background=False)
        target.config['TESTING']=True
        client=target.test_client();client.get('/restore')
        rejected=self.post('/restore',{'backup_file':(BytesIO(encrypted),'example.fhb'),'recovery_key':'wrong-key-long-enough'},client)
        self.assertEqual(rejected.status_code,400)
        verified=self.post('/restore',{'backup_file':(BytesIO(encrypted),'example.fhb'),'recovery_key':KEY.decode()},client)
        self.assertEqual(verified.status_code,200)
        self.assertIn('校验通过',verified.get_data(as_text=True))
        restored=self.post('/restore',{'action':'restore','confirm_restore':'1','recovery_key':KEY.decode()},client)
        self.assertEqual(restored.status_code,303)
        self.assertTrue(restored.location.endswith('/login'))
        self.assertEqual(len(list((target_dir/'backups').glob('*.fhb'))),1)
        with closing(health.open_db(target_dir/'family.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM members').fetchone()[0],2)
            self.assertFalse(sync_runtime.config(db,'cloud_config').get('sync_pdf'))
        client.get('/login')
        login=self.post('/login',{'username':'sample','password':'fictional-password-long'},client)
        self.assertEqual(login.status_code,302)
        self.assertEqual(client.get('/settings').status_code,200)

    def test_local_admin_csrf_and_none_disabled_boundary(self):
        self.assertEqual(self.client.post('/settings/cloud',data={}).status_code,400)
        self.assertEqual(self.client.get('/restore',environ_overrides={'REMOTE_ADDR':'192.0.2.3'}).status_code,403)
        self.post('/settings/cloud',{'sync_provider':'none'})
        with closing(health.open_db(self.path)) as db:
            self.assertEqual(sync_runtime.config(db,'cloud_config')['provider'],'off')
        self.assertEqual(sync_runtime.tick(self.data)['errors'],[])
        with closing(health.open_db(self.path)) as db,db:
            db.execute('UPDATE accounts SET admin=0')
        self.assertEqual(self.client.get('/restore').status_code,403)
        self.assertEqual(self.post('/settings/backup-key').status_code,403)

    def test_rejected_replacement_clears_previously_verified_restore(self):
        self.keys[str(self.data)]=KEY
        created=backup.backup_database(self.data)
        encrypted=(self.data/'backups'/created['file']).read_bytes()
        self.assertEqual(self.post('/restore',{'backup_file':(BytesIO(encrypted),'old-valid.fhb'),'recovery_key':KEY.decode()}).status_code,200)
        with self.client.session_transaction() as state:
            self.assertTrue(state.get('pending_restore'))
        rejected=self.post('/restore',{'backup_file':(BytesIO(b'invalid'),'new-invalid.fhb'),'recovery_key':KEY.decode()})
        self.assertEqual(rejected.status_code,400)
        self.assertNotIn('校验通过',rejected.get_data(as_text=True))
        with self.client.session_transaction() as state:
            self.assertNotIn('pending_restore',state)

    def test_missing_local_backup_is_recreated_same_day(self):
        self.keys[str(self.data)]=KEY
        with closing(health.open_db(self.path)) as db,db:
            db.execute("INSERT OR REPLACE INTO settings VALUES('backup_config',?)",(json.dumps({'enabled':True}),))
        first=sync_runtime.tick(self.data)
        (self.data/'backups'/first['backup']['file']).unlink()
        second=sync_runtime.tick(self.data)
        self.assertTrue((self.data/'backups'/second['backup']['file']).is_file())
        self.assertNotEqual(first['backup']['file'],second['backup']['file'])
        self.assertEqual(second['errors'],[])

    def test_next_local_day_triggers_new_automatic_backup(self):
        self.keys[str(self.data)]=KEY
        with closing(health.open_db(self.path)) as db,db:
            db.execute("INSERT OR REPLACE INTO settings VALUES('backup_config',?)",(json.dumps({'enabled':True}),))
        first=sync_runtime.tick(self.data)
        tomorrow=datetime.now().astimezone()+timedelta(days=1)
        with patch.object(sync_runtime,'datetime') as clock:
            clock.now.return_value=tomorrow
            second=sync_runtime.tick(self.data)
        self.assertEqual(second['backup_day'],tomorrow.date().isoformat())
        self.assertNotEqual(first['backup']['file'],second['backup']['file'])
        self.assertTrue(second['backup']['verified'])

    def test_manual_backup_busy_never_claims_success(self):
        with (self.data/'.sync.lock').open('a+') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            response=self.post('/settings/backup-now')
            self.assertEqual(response.status_code,303)
            page=self.client.get('/settings').get_data(as_text=True)
            self.assertIn('正在处理中',page)
            self.assertNotIn('本机加密备份及解密校验已完成',page)

    def test_root_policy_assignment_form_and_server_validation(self):
        stamp=health.now().isoformat()
        with closing(health.open_db(self.path)) as db,db:
            identifier=db.execute("INSERT INTO documents(member_id,uploader,created_at,updated_at,kind,assignment_pending,ocr_text) VALUES(1,1,?,?,'policy',1,'虚构保险合同')",(stamp,stamp)).lastrowid
        page=self.client.get(f'/insurance/{identifier}').get_data(as_text=True)
        self.assertIn('name="member"',page)
        fields={'version':stamp,'next_due_basis':'explicit'}
        self.assertEqual(self.post(f'/insurance/{identifier}',fields).status_code,400)
        self.assertEqual(self.post(f'/insurance/{identifier}',dict(fields,member='2')).status_code,303)
        with closing(health.open_db(self.path)) as db:
            row=db.execute('SELECT member_id,assignment_pending,confirmed_at FROM documents').fetchone()
            self.assertEqual(tuple(row)[:2],(2,0));self.assertTrue(row[2])


if __name__=='__main__':
    unittest.main()
