"""Admin-only, local, explicit preview then offline export."""
import secrets
import subprocess
import sys
import time
from flask import abort, render_template, request, session
import diagnostics


def register(app, path, *, database, admin_required, local_request):
    @app.route('/diagnostics', methods=['GET'])
    @admin_required
    def diagnostics_preview():
        if not local_request():
            abort(403)
        data = diagnostics.snapshot(path.parent, database(), app)
        session['diagnostics_preview'] = secrets.token_urlsafe(24)
        session['diagnostics_preview_at'] = time.time()
        return render_template('diagnostics.html', summary=data['summary'],
                               preview_token=session['diagnostics_preview'], issues_url=diagnostics.ISSUES_URL)

    @app.route('/diagnostics/export', methods=['POST'])
    @admin_required
    def diagnostics_export():
        if not local_request():
            abort(403)
        token = session.get('diagnostics_preview', '')
        if (request.form.get('confirm') != '1' or not token or
                not secrets.compare_digest(token, request.form.get('preview_token', '')) or
                time.time() - session.get('diagnostics_preview_at', 0) > 600):
            abort(400, '请先查看诊断包说明，再确认导出。')
        session.pop('diagnostics_preview', None)
        session.pop('diagnostics_preview_at', None)
        try:
            target = diagnostics.export_zip(path.parent, database(), app=app,
                                            destination=app.config.get('DIAGNOSTICS_DOWNLOADS'))
        except (OSError, ValueError) as exc:
            diagnostics.exception(path.parent, 'diagnostics_export', exc, service='app')
            return render_template('diagnostics.html', summary='', error='没能保存到下载文件夹，请检查可用空间和文件夹权限，再重新导出。', issues_url=diagnostics.ISSUES_URL), 500
        revealed = False
        if sys.platform == 'darwin':
            try:
                revealed = subprocess.run(['/usr/bin/open', '-R', str(target)], stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          timeout=10, check=False).returncode == 0
            except (OSError, subprocess.SubprocessError):
                pass
        return render_template('diagnostics.html', exported_name=target.name, revealed=revealed,
                               issues_url=diagnostics.ISSUES_URL)
