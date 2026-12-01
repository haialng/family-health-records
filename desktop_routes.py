"""Local administrator controls. Update metadata is fetched only on a click."""
import json
import re
import urllib.request
from urllib.parse import urlsplit
from flask import abort, flash, redirect, render_template, request, url_for, g


def check_update(brand, opener=None):
    address = brand.get('update_url', '')
    if not address:
        return {'message': '尚未配置发布地址。', 'available': False}
    parsed = urlsplit(address)
    if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password or parsed.fragment:
        raise ValueError('更新地址必须是无账号信息的 HTTPS 地址。')
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            raise ValueError('更新地址发生重定向，请维护者核对配置。')
    if opener is None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open
    with opener(urllib.request.Request(address, headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'family-health-records-update'}), timeout=10) as response:
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError('更新说明过大。')
    data = json.loads(raw)
    latest = data.get('tag_name', data.get('version', ''))
    if isinstance(latest, str) and latest.startswith('v'):
        latest = latest[1:]
    pattern = r'\d{1,5}\.\d{1,5}\.\d{1,5}'
    if not isinstance(latest, str) or not re.fullmatch(pattern, latest):
        raise ValueError('更新说明中的版本号无效。')
    current = brand.get('version', '0.3.0')
    available = tuple(map(int, latest.split('.'))) > tuple(map(int, current.split('.')))
    return {'version': latest, 'available': available,
            'message': '有新版本 ' + latest + '，请按升级教程安装；安装前会自动创建加密备份。' if available else '当前已是最新版本。'}


def register(app, path, *, database, admin_required, local_request):
    import desktop_runtime

    @app.context_processor
    def brand_context():
        return {'app_brand': desktop_runtime.brand()}

    @app.get('/app.webmanifest')
    def brand_manifest():
        from flask import jsonify
        item = desktop_runtime.brand()
        return jsonify(id='/', name=item['app_name'], short_name=item['app_name'], lang='zh-CN', start_url='/', scope='/', display='standalone', background_color='#fbfbfa', theme_color='#fbfbfa', icons=[{'src': '/static/app-icon-192.png', 'sizes':'192x192','type':'image/png','purpose':'any'}, {'src':'/static/app-icon-512.png','sizes':'512x512','type':'image/png','purpose':'any maskable'}])

    @app.context_processor
    def desktop_context():
        if request.endpoint != 'settings' or not g.user or not g.user['admin']:
            return {}
        brand = desktop_runtime.brand()
        return {'desktop_brand': brand, 'desktop_login_enabled': desktop_runtime.login_enabled(path.parent)}

    @app.post('/settings/desktop-login')
    @admin_required
    def desktop_login():
        if not local_request():
            abort(403, '请在这台 Mac 的本机页面设置登录启动。')
        try:
            enabled = desktop_runtime.set_login(request.form.get('enabled') == '1', data_dir=path.parent)
            with database() as db:
                db.execute("INSERT OR REPLACE INTO settings VALUES ('desktop_login_enabled',?)", ('1' if enabled else '0',))
            flash('登录启动设置已保存。', 'success')
        except (ValueError, RuntimeError, OSError):
            flash('无法更改登录启动，请从已安装的应用打开本机页面重试。', 'error')
        return redirect(url_for('settings'), code=303)

    @app.post('/settings/check-update')
    @admin_required
    def desktop_update():
        if not local_request():
            abort(403, '请在这台 Mac 的本机页面检查更新。')
        try:
            result = check_update(desktop_runtime.brand())
            flash(result['message'], 'success')
        except Exception:
            flash('检查更新失败，请检查网络或发布地址后重试。', 'error')
        return redirect(url_for('settings'), code=303)
