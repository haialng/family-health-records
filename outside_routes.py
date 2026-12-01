"""外网设置和首次向导入口，仅实际本机管理员可以更改。"""
from datetime import datetime, timezone
import re
from urllib.parse import urlsplit
from flask import abort, flash, g, redirect, request, session, Response, url_for

import ai_providers
import remote_access
import remote_runtime as runtime
import tailscale_access
import lan_access
import power_runtime


def default_port(directory):
    return 20000 + int(runtime.owner_id(directory)[:6], 16) % 20000


def register(app, path, *, database, admin_required, local_request):
    directory = path.parent

    def destination():
        pending = database().execute("SELECT value FROM settings WHERE key='setup_step'").fetchone()
        return url_for('setup_step', step='storage') if pending and pending[0] == 'storage' else url_for('settings')

    @app.context_processor
    def context():
        if request.endpoint not in {'settings', 'setup_step'} or not g.user or not g.user['admin'] or not local_request():
            return {}
        config = runtime.load_config(database())
        ts = tailscale_access.detect()
        manager = app.extensions.get('tailscale_manager')
        addresses = manager.bound_addresses if manager else []
        port = app.config.get('LAN_PORT', 8787)
        urls = [tailscale_access.url(s, port) for s in addresses] if config.get('method') == 'tailscale' else ([config['public_url'] + '/remote-access'] if config.get('public_url') else [])
        devices = database().execute('SELECT id,label,device_hash IS NOT NULL AS paired FROM remote_devices ORDER BY id DESC').fetchall()
        return {'outside_config': config, 'outside_local': True, 'outside_ts': ts,
                'outside_urls': urls, 'outside_running': runtime.running(directory) if config.get('method') in {'cloudflare', 'manual'} else bool(addresses),
                'outside_origin': 'http://127.0.0.1:' + str(config.get('port') or default_port(directory)),
                'outside_devices': devices, 'outside_invite': session.pop('outside_invite', ''),
                'outside_error': app.config.get('OUTSIDE_START_ERROR', ''),
                'outside_service_message': runtime.status_message(directory),
                'power_status': power_runtime.status(directory)}

    def save_power():
        # 单独提交事务，外网配置或联网失败不撤销户主选择的防休眠设置。
        power_runtime.save_enabled(database(), request.form.get('power_enabled') == '1')
        power_runtime.notify(directory)

    @app.post('/settings/power')
    @admin_required
    def power_settings():
        if not local_request():
            abort(403, '请在这台 Mac 的本机页面管理接电源时防止休眠。')
        save_power()
        flash('防休眠设置已保存。只在接电源时生效，显示器仍可关闭。', 'success')
        return redirect(destination(), code=303)

    def stop_local(config):
        runtime.set_agent(directory, False)
        manager = app.extensions.get('tailscale_manager')
        if manager:
            manager.configure(False)
        config['enabled'] = False
        runtime.save_config(database(), config)

    @app.post('/settings/outside')
    @admin_required
    def outside_settings():
        if not local_request():
            abort(403, '请在这台 Mac 的本机页面管理外网访问。')
        try:
            with runtime.operation(directory):
                config = runtime.load_config(database())
                action = request.form.get('action', 'enable')
                if action == 'invite':
                    if not config.get('enabled'):
                        raise ValueError('请先开启外网访问。')
                    session['outside_invite'] = remote_access.new_invite(database(), request.form.get('label', ''))
                elif action == 'revoke':
                    with database() as db:
                        db.execute('DELETE FROM remote_devices WHERE id=?', (request.form.get('device_id', ''),))
                elif action == 'check':
                    if config.get('method') not in {'cloudflare', 'manual'} or not config.get('enabled'):
                        raise ValueError('请先开启 Cloudflare 访问。')
                    config.update(last_check=runtime.check_connectivity(config), check_at=datetime.now(timezone.utc).isoformat())
                    runtime.save_config(database(), config)
                elif action == 'disable':
                    stop_local(config)
                    if request.form.get('delete_cloud') == '1':
                        if config.get('method') != 'cloudflare' or not config.get('metadata'):
                            raise ValueError('只有应用自动建立的隧道支持删除云端资源。')
                        from cloudflare_tunnel import CloudflareClient
                        api = ai_providers.load_key(runtime.key_account(directory, 'api'))
                        if not api:
                            raise ValueError('缺少 API 令牌；本机访问已关闭，请在 Cloudflare 后台手动删除。')
                        CloudflareClient(api).delete_owned(config['metadata'], runtime.owner_id(directory))
                        config.pop('metadata', None)
                        config.pop('public_url', None)
                        runtime.save_config(database(), config)
                        ai_providers.delete_key(runtime.key_account(directory, 'tunnel'))
                        ai_providers.delete_key(runtime.key_account(directory, 'api'))
                    flash('外网访问已关闭。', 'success')
                elif action == 'enable':
                    if request.form.get('power_present') == '1':
                        save_power()
                    method = request.form.get('method', 'off')
                    if method not in {'off', 'cloudflare', 'manual', 'tailscale'}:
                        raise ValueError('请选择一种访问方式。')
                    stop_local(config)
                    if method == 'off':
                        return redirect(destination(), code=303)
                    if method == 'tailscale':
                        state = tailscale_access.detect()
                        if not state['logged_in']:
                            raise ValueError(state['message'])
                        manager = app.extensions.get('tailscale_manager')
                        if not manager:
                            raise ValueError('当前运行方式没有 Tailscale listener，请从客户端打开。')
                        manager.configure(True)
                        config.update(method=method, enabled=True)
                        runtime.save_config(database(), config)
                    else:
                        runtime.binary_path()
                        address = runtime.public_url(request.form.get('public_url', ''))
                        port = int(config.get('port') or default_port(directory))
                        if method == 'cloudflare':
                            from cloudflare_tunnel import CloudflareClient
                            api = request.form.get('api_token', '').strip() or ai_providers.load_key(runtime.key_account(directory, 'api'))
                            if not api:
                                raise ValueError('请粘贴 Cloudflare API 令牌。')
                            if not ai_providers.save_key(runtime.key_account(directory, 'api'), api):
                                raise ValueError('API 令牌未能保存到钥匙串，请处理系统授权后重试。')
                            provisioned = CloudflareClient(api).provision(urlsplit(address).hostname, f'http://127.0.0.1:{port}', runtime.owner_id(directory), existing=config.get('metadata'))
                            config['metadata'] = provisioned.metadata
                            token = provisioned.tunnel_token
                        else:
                            token = request.form.get('tunnel_token', '').strip() or ai_providers.load_key(runtime.key_account(directory, 'tunnel'))
                            if not token or len(token) > 8192 or not re.fullmatch(r'[A-Za-z0-9_+/=-]+', token):
                                raise ValueError('请粘贴完整的隧道运行令牌。')
                        if not ai_providers.save_key(runtime.key_account(directory, 'tunnel'), token):
                            config['enabled'] = False
                            runtime.save_config(database(), config)
                            raise ValueError('隧道令牌未能保存到钥匙串，请处理系统授权后重试。')
                        config.update(enabled=True, method=method, public_url=address, port=port, last_check='', check_at='')
                        runtime.save_config(database(), config)
                        try:
                            runtime.set_agent(directory, True)
                            if not runtime.wait_started(directory, port):
                                runtime.set_agent(directory, False)
                                raise ValueError('远程服务启动失败，已关闭并移除本应用登录项。请检查端口、钥匙串及令牌后重试。')
                        except Exception:
                            config['enabled'] = False
                            runtime.save_config(database(), config)
                            raise
                        config.update(last_check=runtime.check_connectivity(config), check_at=datetime.now(timezone.utc).isoformat())
                        runtime.save_config(database(), config)
                    flash('访问设置已保存。请核对连接状态，再扫码配对。', 'success')
                else:
                    raise ValueError('操作无效。')
        except Exception as error:
            # 仅输出本应用明确的安全错误；第三方响应、令牌和网络异常不可回显。
            from cloudflare_tunnel import CloudflareError
            if isinstance(error, (ValueError, CloudflareError)):
                flash(str(error), 'error')
            else:
                flash('设置失败，已停止本次操作。请检查网络、令牌权限和应用安装位置后重试。', 'error')
        return redirect(destination(), code=303)

    @app.get('/settings/outside-qr/<int:index>')
    @admin_required
    def outside_qr(index):
        if not local_request():
            abort(403)
        config = runtime.load_config(database())
        if not config.get('enabled'):
            abort(404)
        if config.get('method') == 'tailscale':
            manager = app.extensions.get('tailscale_manager')
            urls = [tailscale_access.url(s, app.config.get('LAN_PORT', 8787)) for s in manager.bound_addresses] if manager else []
        else:
            urls = [config.get('public_url', '') + '/remote-access']
        if index >= len(urls):
            abort(404)
        return Response(lan_access.qr_svg(urls[index]), mimetype='image/svg+xml')
