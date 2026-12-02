"""设置中心的本地只读状态；不探测网络、客户端、钥匙串或系统登录项。"""
import json
from pathlib import Path

from flask import abort, flash, g, redirect, render_template, request, url_for


def read_object(path):
    try:
        value = Path(path).read_text(encoding='utf-8')
        item = json.loads(value)
        return item if isinstance(item, dict) else {}
    except (OSError, ValueError):
        return {}


def settings_cards(db, directory, brand=None):
    """仅根据本机保存值显示配置情况，不把配置成功当成实时连通成功。"""
    values = dict(db.execute('SELECT key,value FROM settings'))
    invalid = set()
    def config(key):
        try:
            item = json.loads(values.get(key, '{}'))
            if not isinstance(item, dict):
                raise ValueError()
            return item
        except (ValueError, TypeError):
            invalid.add(key)
            return {}
    ai, backup, cloud, outside, maintenance = [config(key) for key in
        ('ai_config', 'backup_config', 'cloud_config', 'outside_config', 'remote_config')]
    sync = read_object(Path(directory) / 'sync-state.json')
    remote_error = read_object(Path(directory) / 'remote-access/error.json')
    cards = []
    def add(key, name, description, tutorial, href, status='未设置', reason='', config_key=None):
        if config_key in invalid:
            status, reason = '有问题', '本机保存的配置格式无效，请重新设置。'
        cards.append(dict(key=key, name=name, description=description, tutorial=tutorial,
                          href=href, status=status, reason=reason, missing=status == '未设置'))
    def configured(key, enabled=True):
        return ('已设置' if enabled else '已关闭') if key in values else '未设置'
    family_count = db.execute('SELECT COUNT(*) FROM members').fetchone()[0]
    account_count = db.execute('SELECT COUNT(*) FROM accounts WHERE admin=0').fetchone()[0]
    add('family', '家人档案', '添加家人称呼，分别保存每个人的资料。', 'setup.family', url_for('family'),
        '已设置' if family_count > 1 else '未设置')
    add('accounts', '家人账号与设备', '给家人开通登录账号，管理配对和设备撤销。', 'family.accounts', url_for('family_admin'),
        '已设置' if account_count else '未设置')
    ai_status = configured('ai_config', ai.get('provider', 'off') != 'off')
    ai_reason = ('已保存提供方：' + str(ai.get('provider'))) if ai_status == '已设置' else ''
    if ai.get('provider') in {'codex','antigravity','codebuddy','deepseek','kimi','custom'} and not ai.get('consent'):
        ai_status, ai_reason = '有问题', '尚未同意所选云端 AI 的数据去向。'
    if ai.get('provider') in {'deepseek','kimi','custom'} and not ai.get('keychain_account'):
        ai_status, ai_reason = '有问题', '尚未保存接口密钥的本机引用，请在 AI 设置中补充。'
    add('ai', 'AI 整理', '选择提供方、密钥与模型，也可明确关闭。', 'ai.overview', url_for('settings', _anchor='ai-settings'), ai_status, ai_reason, 'ai_config')
    add('backup', '恢复密钥与加密备份', '另存恢复密钥，开启每天备份并查看校验结果。', 'backup.key', url_for('settings', _anchor='backup-settings'),
        configured('backup_config', backup.get('enabled')), '已启用；钥匙串可读性请在备份时核验。' if backup.get('enabled') else '', 'backup_config')
    errors = sync.get('errors') or []
    errors = errors if isinstance(errors, list) else ['本机同步结果格式无效，请重新检查。']
    local_backup_errors = [str(item) for item in errors if str(item).startswith('本机加密备份失败')]
    for card in cards:
        if card['key'] == 'backup' and backup.get('enabled') and (local_backup_errors or (isinstance(sync.get('backup'), dict) and sync['backup'].get('verified') is False)):
            card.update(status='有问题', reason='上次本机加密备份未完成，请查看备份结果和错误提示。', missing=False)
    cloud_status = configured('cloud_config', cloud.get('provider', 'off') != 'off')
    cloud_reason = '、'.join(str(item) for item in errors if str(item) not in local_backup_errors)
    if cloud.get('provider', 'off') != 'off' and not cloud.get('root'):
        cloud_status, cloud_reason = '有问题', '已选择同步方式但缺少同步文件夹，请重新设置。'
    if cloud_reason and cloud.get('provider', 'off') != 'off':
        cloud_status = '有问题'
    add('cloud', '云同步', '选择 iCloud、OneDrive 或自定义同步文件夹。', 'cloud.overview', url_for('settings', _anchor='cloud-sync'), cloud_status, cloud_reason, 'cloud_config')
    inbox = sync.get('inbox') if isinstance(sync.get('inbox'), dict) else {}
    inbox_errors = inbox.get('errors') or []
    inbox_errors = inbox_errors if isinstance(inbox_errors, list) else ['本机收件箱结果格式无效，请重新检查。']
    add('inbox', '云盘收件箱', '放入照片或 PDF，再到应用核对家人与归档内容。', 'cloud.inbox', url_for('settings', _anchor='cloud-sync'),
        '有问题' if inbox_errors and cloud.get('provider', 'off') != 'off' else cloud_status, '、'.join(str(item) for item in inbox_errors), 'cloud_config')
    add('pdf', '复诊汇总 PDF', '选择是否把明文汇总同步到云盘。', 'cloud.pdf', url_for('settings', _anchor='cloud-sync'),
        configured('cloud_config', cloud.get('provider', 'off') != 'off' and cloud.get('sync_pdf')), config_key='cloud_config')
    add('restore', '从备份恢复与换电脑', '校验加密备份并恢复；操作前保护当前档案。', 'backup.restore', url_for('cloud_restore'),
        '已设置', '需要时使用，无需预先配置。')
    lan_status = configured('lan_enabled', values.get('lan_enabled') == '1')
    add('lan', '手机在家里访问', '在同一个 Wi-Fi 下配对、登录和上传资料。', 'phone.lan', url_for('settings', _anchor='lan-access'), lan_status,
        '已保存开启；请用手机核验实际可达性。' if lan_status == '已设置' else '')
    outside_status = configured('outside_config', outside.get('enabled'))
    remote_messages = {'missing_token':'没有可用的隧道令牌，请重新保存令牌。', 'invalid_config':'外网配置无效，请检查网址、端口和安装。',
                       'keychain_unavailable':'登录钥匙串不可读，请登录并解锁后重新开启。'}
    outside_reason = remote_messages.get(remote_error.get('code'), '')
    if outside.get('enabled') and outside_reason:
        outside_status = '有问题'
    elif outside.get('enabled') and outside.get('method') in {'cloudflare', 'manual'} and not outside.get('public_url'):
        outside_status, outside_reason = '有问题', '已开启但缺少公网网址，请重新设置。'
    elif outside.get('enabled') and outside.get('last_check') and any(word in str(outside['last_check']) for word in ('失败', '无法', '不可达')):
        outside_status, outside_reason = '有问题', '上次手动连通检查：' + str(outside['last_check'])
    elif not outside.get('enabled'):
        outside_reason = ''
    add('outside', '手机在外面访问', '设置 Cloudflare 或 Tailscale，按需手动检查连接。', 'outside.overview', url_for('settings', _anchor='outside-access'), outside_status, outside_reason, 'outside_config')
    add('power', '接电防休眠与家庭服务器', '接电时保持服务可用，了解重启后的登录要求。', 'power.keep-awake', url_for('settings', _anchor='outside-access'),
        configured('power_prevent_sleep', values.get('power_prevent_sleep') == '1'),
        '已保存开启；实际生效原因在设置页查看。' if values.get('power_prevent_sleep') == '1' else '')
    startup_marker = read_object(Path(directory) / 'desktop-login.json')
    startup_status = ('已设置' if startup_marker['enabled'] else '已关闭') if isinstance(startup_marker.get('enabled'), bool) else configured('desktop_login_enabled', values.get('desktop_login_enabled') == '1')
    add('startup', '开机启动', '登录这台 Mac 后自动打开本应用。', 'desktop.startup', url_for('settings', _anchor='desktop-settings'),
        startup_status)
    update_set = bool((brand or {}).get('update_url'))
    add('update', '升级与更新', '查看版本，点击按钮后才检查在线更新。', 'desktop.update', url_for('settings', _anchor='desktop-settings'),
        '已设置' if update_set else '未设置', '' if update_set else '维护者尚未配置更新地址；可按教程本地升级。')
    add('uninstall', '卸载与数据保留', '按教程卸载，了解保留或删除档案的区别。', 'desktop.uninstall', url_for('settings', _anchor='desktop-settings'), '已设置', '按需操作，无需预先配置。')
    add('maintenance', '远程维护', '保存高级维护配置；不会自动安装或启动服务。', 'remote.maintenance', url_for('settings', _anchor='remote-maintenance'),
        configured('remote_config', maintenance.get('enabled')), config_key='remote_config')
    add('tutorials', '教程偏好', '网站打不开时，选择随应用附带的离线教程。', 'tutorials.preference', url_for('settings_center', _anchor='setting-tutorials'),
        '已设置', '只用离线教程' if values.get('tutorial_offline_only') == '1' else '优先使用已配置的网站；未配置时使用离线教程。')
    # 基础项表示需要完成的选择；按需功能关闭不构成待办，工具不带状态。
    basic = {'family', 'accounts', 'ai', 'backup'}
    tools = {'restore', 'update', 'uninstall'}
    for card in cards:
        card['group'] = 'basic' if card['key'] in basic else 'tools' if card['key'] in tools else 'optional'
        if card['group'] == 'tools':
            card['status'] = ''
        elif card['group'] == 'optional' and card['status'] in {'未设置', '已关闭'}:
            card['status'] = '未开启'
            card['reason'] = ''
        elif card['group'] == 'basic' and card['status'] == '已关闭':
            if card['key'] == 'ai':
                card.update(status='已设置', reason='已选择关闭 AI，继续使用本机识别和人工核对。')
            else:
                card.update(status='未设置', reason='尚未开启加密备份，请保存恢复密钥并开启备份。')
        card['missing'] = card['group'] == 'basic' and card['status'] in {'未设置', '有问题'}
        card['status_class'] = {'已设置': 'success', '未设置': 'pending', '未开启': 'inactive', '有问题': 'error'}.get(card['status'], '')
    return sorted(cards, key=lambda card: {'basic': 0, 'optional': 1, 'tools': 2}[card['group']])


def register(app, path, *, database, admin_required, local_request):
    import desktop_runtime
    import diagnostics_routes
    diagnostics_routes.register(app, path, database=database, admin_required=admin_required, local_request=local_request)

    def cards():
        return settings_cards(database(), path.parent, desktop_runtime.brand())

    @app.context_processor
    def reminder():
        if not g.user or not g.user['admin'] or request.endpoint != 'archive':
            return {}
        db = database()
        hidden = db.execute("SELECT value FROM settings WHERE key='settings_reminder_hidden'").fetchone()
        return {'settings_missing_count': sum(card['missing'] for card in cards()),
                'settings_reminder_hidden': bool(hidden and hidden[0] == '1')}

    @app.route('/settings-center', methods=['GET', 'POST'])
    @admin_required
    def settings_center():
        if request.method == 'POST':
            if not local_request():
                abort(403, '请在这台 Mac 的本机页面更改教程偏好。')
            if request.form.get('action') != 'tutorials':
                abort(400)
            with database() as db:
                db.execute("INSERT OR REPLACE INTO settings VALUES ('tutorial_offline_only',?)",
                           ('1' if request.form.get('offline_only') == '1' else '0',))
            flash('教程偏好已保存。', 'success')
            return redirect(url_for('settings_center', _anchor='setting-tutorials'), code=303)
        items = cards()
        offline = database().execute("SELECT value FROM settings WHERE key='tutorial_offline_only'").fetchone()
        return render_template('settings_center.html', cards=items, missing_count=sum(c['missing'] for c in items),
                               offline_only=bool(offline and offline[0] == '1'), local_settings=local_request())

    @app.post('/settings-center/hide-reminder')
    @admin_required
    def hide_settings_reminder():
        with database() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('settings_reminder_hidden','1')")
        return redirect(url_for('home'), code=303)

    @app.get('/setup/complete')
    @admin_required
    def setup_complete():
        row = database().execute("SELECT value FROM settings WHERE key='setup_step'").fetchone()
        if not row or row[0] != 'done':
            return redirect(url_for('setup'), code=303)
        skipped = database().execute("SELECT value FROM settings WHERE key='setup_skipped'").fetchone()
        try:
            skipped = json.loads(skipped[0]) if skipped else []
        except ValueError:
            skipped = []
        groups = {'family': {'family', 'accounts'}, 'ai': {'ai'},
                  'storage': {'backup', 'cloud', 'inbox', 'pdf', 'lan', 'outside', 'power', 'startup'}}
        keys = set().union(*(groups.get(step, set()) for step in skipped))
        items = cards()
        return render_template('setup_wizard.html', step='done', skipped_cards=[c for c in items if c['key'] in keys and (c['missing'] or c['status'] == '未开启')],
                               missing_count=sum(c['missing'] for c in items))
