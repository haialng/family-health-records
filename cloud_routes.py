"""Local administrator UI for cloud folders and authenticated backup recovery."""
from contextlib import closing
import json
from pathlib import Path
import secrets
import time

from flask import abort, flash, g, redirect, render_template, request, Response, session, url_for

import backup
import cloud_sync
import sync_runtime


def register(app, path, *, database, admin_required, local_request, wake_jobs):
    directory = path.parent
    pending_keys = {}
    pending_restores = {}

    def require_local():
        if not local_request():
            abort(403, '云盘路径、恢复密钥和恢复操作仅可在本机 http://127.0.0.1 页面管理。')

    def prune():
        for token, item in list(pending_keys.items()):
            if item['expires'] < time.time():
                pending_keys.pop(token, None)
        for token, item in list(pending_restores.items()):
            if item['expires'] < time.time():
                item['path'].unlink(missing_ok=True)
                pending_restores.pop(token, None)

    @app.context_processor
    def cloud_context():
        if request.endpoint not in {'settings', 'setup_step'}:
            return {}
        return {'cloud_config': sync_runtime.config(database(), 'cloud_config', {'provider': 'off', 'delete_original': True}),
                'backup_config': sync_runtime.config(database(), 'backup_config'),
                'sync_status': sync_runtime.status(directory),
                'cloud_locations': cloud_sync.detect_locations()}

    @app.get('/cloud-sync-help/<provider>')
    @admin_required
    def cloud_help(provider):
        if provider not in {'icloud', 'onedrive'}:
            abort(404)
        return render_template('cloud_help.html', provider=provider)

    @app.post('/settings/cloud')
    @admin_required
    def sync_settings():
        require_local()
        try:
            provider = request.form.get('sync_provider', 'off')
            provider = 'off' if provider == 'none' else provider
            root = cloud_sync.resolve_sync_root(provider, directory,
                onedrive_root=request.form.get('onedrive_root') or None,
                custom_path=request.form.get('custom_path') or None,
                folder_name=request.form.get('folder_name', '家庭健康档案'))
            if root:
                cloud_sync.prepare_sync_root(root, directory)
            pdf = request.form.get('sync_pdf') == '1'
            if pdf and request.form.get('pdf_consent') != '1':
                raise ValueError('请先确认：复诊汇总 PDF 是明文，会保存在云盘公司的服务器上。')
            value = {'provider': provider, 'root': str(root) if root else '', 'sync_pdf': pdf,
                     'delete_original': request.form.get('delete_original') == '1',
                     'folder_name': request.form.get('folder_name', '家庭健康档案'),
                     'onedrive_root': request.form.get('onedrive_root', ''),
                     'custom_path': request.form.get('custom_path', '')}
            db = database()
            with db:
                db.execute("INSERT OR REPLACE INTO settings VALUES ('cloud_config',?)", (json.dumps(value),))
            sync_runtime.wake(directory)
            flash('云同步设置已保存。应用运行时每分钟扫描收件箱；数据库始终只在本机。', 'success')
        except ValueError as error:
            flash(str(error), 'error')
        except OSError:
            flash('无法创建云盘子文件夹，请检查云盘连接与写入权限。', 'error')
        return redirect(url_for('settings'), code=303)

    @app.route('/settings/backup-key', methods=['POST'])
    @admin_required
    def backup_key():
        require_local()
        prune()
        action = request.form.get('action', 'generate')
        token = session.get('pending_backup_key', '')
        item = pending_keys.get(token)
        if action == 'generate':
            if sync_runtime.config(database(), 'backup_config').get('enabled'):
                abort(400, '备份已开启；请使用已保存的恢复密钥。')
            if not item:
                token = secrets.token_urlsafe(24)
                try:
                    key = backup.load_recovery_key(directory).decode()
                except ValueError:
                    key = backup.generate_recovery_key()
                except Exception:
                    abort(400, '登录钥匙串暂不可用，未生成或替换已有恢复密钥。')
                item = {'key': key, 'expires': time.time() + 1800}
                pending_keys[token] = item
                session['pending_backup_key'] = token
        elif not item:
            abort(400, '密钥页面已过期，请重新生成并保存。')
        if action == 'download':
            return Response('家庭健康档案恢复密钥\n\n' + item['key'] + '\n\n请保存在安全位置。恢复加密备份时需要此密钥。\n',
                            mimetype='text/plain; charset=utf-8',
                            headers={'Content-Disposition': 'attachment; filename="family-health-recovery-key.txt"'})
        if action == 'confirm':
            if request.form.get('saved') != '1':
                return render_template('backup_key.html', recovery_key=item['key'], error='请先保存密钥，再勾选「我已保存好」。'), 400
            try:
                backup.save_recovery_key(directory, item['key'])
            except ValueError:
                pending_keys.pop(token, None)
                session.pop('pending_backup_key', None)
                flash('另一页面已保存了本机恢复密钥，请重新开启备份并保存已有密钥。', 'error')
                return redirect(url_for('settings'), code=303)
            except Exception:
                return render_template('backup_key.html', recovery_key=item['key'], error='无法保存到登录钥匙串，备份尚未开启；请允许钥匙串访问后重试。'), 400
            db = database()
            with db:
                db.execute("INSERT OR REPLACE INTO settings VALUES ('backup_config',?)", (json.dumps({'enabled': True}),))
            pending_keys.pop(token, None)
            session.pop('pending_backup_key', None)
            sync_runtime.wake(directory)
            flash('恢复密钥已保存到本机钥匙串，自动备份已开启。', 'success')
            return redirect(url_for('settings'), code=303)
        return render_template('backup_key.html', recovery_key=item['key'])

    @app.post('/settings/backup-now')
    @admin_required
    def backup_now():
        require_local()
        # tick acquires its own shared data lock, separate from this request's lock.
        try:
            result = sync_runtime.tick(directory, wake_jobs, force_backup=True)
            for error in result.get('errors', []):
                flash(error, 'error')
            if not result.get('errors'):
                flash('本机加密备份及解密校验已完成。已选择云盘时同时复制加密备份。', 'success')
        except ValueError as error:
            flash(str(error), 'error')
        return redirect(url_for('settings'), code=303)

    @app.post('/settings/backup-disable')
    @admin_required
    def backup_disable():
        require_local()
        db = database()
        with db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('backup_config',?)", (json.dumps({'enabled': False}),))
        flash('自动备份已关闭，已有加密备份和钥匙串密钥仍保留。', 'success')
        return redirect(url_for('settings'), code=303)

    @app.route('/restore', methods=['GET', 'POST'])
    def cloud_restore():
        require_local()
        prune()
        db = database()
        existing = db.execute('SELECT 1 FROM accounts LIMIT 1').fetchone()
        if existing and not (g.user and g.user['admin']):
            abort(403)
        error = ''
        token = session.get('pending_restore', '')
        staged = pending_restores.get(token)
        if request.method == 'POST':
            action = request.form.get('action', 'verify')
            # Any new verification attempt disarms an older file, even if the new key is blank.
            if action == 'verify' and staged:
                staged['path'].unlink(missing_ok=True)
                pending_restores.pop(token, None)
                session.pop('pending_restore', None)
                staged = None
            key = request.form.get('recovery_key', '').strip()
            if not key or len(key) > 512:
                error = '请输入恢复密钥。'
            elif action == 'verify':
                upload = request.files.get('backup_file')
                if not upload or not upload.filename.lower().endswith('.fhb'):
                    error = '请选择一个 .fhb 加密备份文件。'
                else:
                    token = secrets.token_urlsafe(24)
                    local = directory / 'restore-staging'
                    local.mkdir(mode=0o700, exist_ok=True)
                    candidate = local / (token + '.fhb')
                    try:
                        upload.save(candidate)
                        result = backup.verify_backup(candidate, key.encode(), directory, validate_schema=True)
                        if staged:
                            staged['path'].unlink(missing_ok=True)
                            pending_restores.pop(session.get('pending_restore', ''), None)
                        staged = {'path': candidate, 'filename': Path(upload.filename).name, 'verification': result, 'expires': time.time() + 1800}
                        pending_restores[token] = staged
                        session['pending_restore'] = token
                    except Exception:
                        candidate.unlink(missing_ok=True)
                        error = '备份校验失败：密钥不符、文件损坏或不是受支持的档案备份。当前档案没有更改。'
            elif action == 'restore':
                if not staged or request.form.get('confirm_restore') != '1':
                    error = '请先校验文件，并勾选确认恢复。'
                else:
                    try:
                        # No request/job may keep an open SQLite handle while acquiring the exclusive recovery lock.
                        if 'db' in g:
                            g.pop('db').close()
                        result = backup.restore_backup(staged['path'], key.encode(), directory)
                        with closing(backup.sqlite3.connect(path)) as restored:
                            app.config['SECRET_KEY'] = restored.execute("SELECT value FROM settings WHERE key='session_secret'").fetchone()[0]
                        staged['path'].unlink(missing_ok=True)
                        pending_restores.pop(token, None)
                        session.clear()
                        flash('恢复完成。恢复前已自动保存当前数据的加密备份；请用备份内原有账号登录，并重新设置这台 Mac 的 AI、云同步和备份。', 'success')
                        return redirect(url_for('login'), code=303)
                    except Exception:
                        error = '恢复未完成：密钥不符、档案格式不支持、当前数据备份失败或仍有任务占用；当前档案受保护，请稍后重试。'
            else:
                abort(400)
        return render_template('restore.html', error=error, staged=staged, first_run=not existing), 400 if error else 200
