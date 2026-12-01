"""仅读取 Tailscale 状态；绝不改变现有网络配置。"""
import ipaddress
import json
from pathlib import Path
import shutil
import subprocess

import lan_access

NETWORKS = (ipaddress.ip_network('100.64.0.0/10'), ipaddress.ip_network('fd7a:115c:a1e0::/48'))


def valid_address(value):
    try:
        address = ipaddress.ip_address(value)
        return any(address in network for network in NETWORKS)
    except ValueError:
        return False


def detect():
    command = shutil.which('tailscale')
    apps = [Path('/Applications/Tailscale.app'), Path.home() / 'Applications/Tailscale.app']
    if not command:
        command = next((str(p / 'Contents/MacOS/Tailscale') for p in apps if (p / 'Contents/MacOS/Tailscale').is_file()), None)
    if not command:
        return {'installed': any(p.exists() for p in apps), 'logged_in': False, 'addresses': [], 'message': '未检测到可读取状态的 Tailscale；未实测，请先安装并登录。'}
    try:
        # status 是只读命令；不使用 up / serve / funnel。
        result = subprocess.run([command, 'status', '--json'], capture_output=True, text=True, timeout=5, check=True)
        state = json.loads(result.stdout)
        own = state.get('Self') or {}
        addresses = [s for s in own.get('TailscaleIPs', []) if isinstance(s, str) and valid_address(s)]
        logged_in = state.get('BackendState') == 'Running' and bool(addresses)
        return {'installed': True, 'logged_in': logged_in, 'addresses': addresses if logged_in else [],
                'message': '已登录 Tailscale' if logged_in else 'Tailscale 尚未登录或未连接，请自行在客户端处理。'}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {'installed': True, 'logged_in': False, 'addresses': [], 'message': 'Tailscale 状态读取失败；未实测，请在其客户端检查登录。'}


def enabled(db):
    row = db.execute("SELECT value FROM settings WHERE key='outside_config'").fetchone()
    try:
        config = json.loads(row[0]) if row else {}
        return config.get('enabled') is True and config.get('method') == 'tailscale'
    except (TypeError, ValueError):
        return False


def valid_request(request, permitted, port):
    from urllib.parse import urlsplit
    try:
        host = urlsplit('http://' + request.host)
        return (host.hostname in permitted and (host.port or 80) == port
                and valid_address(request.remote_addr or '')
                and request.headers.get('Origin', request.host_url.rstrip('/')) == request.host_url.rstrip('/')
                and request.headers.get('Sec-Fetch-Site', 'same-origin') != 'cross-site')
    except ValueError:
        return False


def url(address, port):
    return f'http://[{address}]:{port}/remote-access' if ':' in address else f'http://{address}:{port}/remote-access'


class ListenerManager(lan_access.ListenerManager):
    marker = 'family.tailscale_listener'

    def candidates(self):
        state = detect()
        if not state['logged_in']:
            raise ValueError(state['message'])
        return state['addresses']

    def failure(self):
        return 'Tailscale 地址尚不可达，访问未开启。请检查两端登录和系统传入连接许可。'
