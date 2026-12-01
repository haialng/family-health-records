"""Opt-in private IPv4 listeners; loopback administration stays available."""
from contextlib import closing
from io import BytesIO
import http.client
import ipaddress
from pathlib import Path
import re
import secrets
import subprocess
import threading
from urllib.parse import urlsplit

from waitress.server import create_server
from waitress import wasyncore

NETWORKS = tuple(ipaddress.ip_network(value) for value in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


def private_address(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return any(address in network for network in NETWORKS)


def addresses():
    """Read interface addresses locally; never contact an Internet discovery service."""
    try:
        result = subprocess.run(['/sbin/ifconfig'], capture_output=True, text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted({value for value in re.findall(r'^\s+inet\s+([\d.]+)\s', result.stdout, re.M)
                   if private_address(value)})


def enabled(db):
    row = db.execute("SELECT value FROM settings WHERE key='lan_enabled'").fetchone()
    return bool(row and row[0] == '1')


def is_lan_request(request):
    try:
        host = urlsplit('http://' + request.host).hostname
    except ValueError:
        host = None
    return bool(request.environ.get('family.lan_listener') or private_address(host or '')
                or request.remote_addr not in {'127.0.0.1', '::1'})


def valid_request(request, permitted, port):
    try:
        host = urlsplit('http://' + request.host)
        valid = host.hostname in permitted and (host.port or 80) == port
    except ValueError:
        return False
    origin = request.headers.get('Origin')
    return bool(valid and private_address(request.remote_addr or '')
                and (not origin or origin == request.host_url.rstrip('/'))
                and request.headers.get('Sec-Fetch-Site', 'same-origin') != 'cross-site')


def qr_svg(url):
    import qrcode
    import qrcode.image.svg
    image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=4)
    stream = BytesIO()
    image.save(stream)
    return stream.getvalue()


class ListenerManager:
    """Create/close only this instance's sockets; never modify system services."""
    def __init__(self, app, port):
        self.app, self.port = app, int(port)
        self.listeners = []
        self.lock = threading.RLock()
        self.change_lock = threading.Lock()
        self.probe_path = '/__family_lan_probe/' + secrets.token_urlsafe(32)

    @property
    def bound_addresses(self):
        with self.lock:
            return [item[0] for item in self.listeners]

    @staticmethod
    def _close(server, socket_map):
        # Only the thread running select closes its descriptors. Closing them
        # from the setting-request thread races select on macOS (EBADF).
        wasyncore.close_all(map=socket_map)
        server.task_dispatcher.shutdown(timeout=2)

    def _loop(self, server, socket_map, stopped):
        try:
            while not stopped.is_set() and socket_map:
                wasyncore.loop(timeout=.5, count=1, map=socket_map)
        finally:
            self._close(server, socket_map)

    def _stop(self, listeners):
        for _, server, _, _, stopped in listeners:
            stopped.set()
            # Wake select without closing a descriptor from another thread.
            server.trigger.pull_trigger()
        for _, server, socket_map, thread, _ in listeners:
            if thread.ident is not None:
                thread.join(timeout=4)
            else:
                self._close(server, socket_map)

    def _probe(self, address):
        # A bind/listen result is insufficient: macOS can queue a flow before
        # Python sees it. Probe our fixed, data-free response over the LAN IP.
        connection = http.client.HTTPConnection(address, self.port, timeout=1.5)
        try:
            connection.request('GET', self.probe_path)
            response = connection.getresponse()
            return response.status == 204 and response.read(1) == b''
        finally:
            connection.close()

    marker = 'family.lan_listener'

    def candidates(self):
        return addresses()

    def failure(self):
        return '局域网地址无法响应，手机访问尚未开启。请在「系统设置 → 网络 → 防火墙 → 选项」中允许本应用及其 Python 运行环境的传入连接；如有系统询问，请选择允许，再重试。无需关闭防火墙。'

    def configure(self, allow):
        with self.change_lock:
            if not allow:
                with self.lock:
                    old, self.listeners = self.listeners, []
                self._stop(old)
                return
            with self.lock:
                if self.listeners:
                    return
            candidates = self.candidates()
            if not candidates:
                raise ValueError('没有找到家庭局域网 IPv4 地址，请先连接家里的 Wi-Fi 或有线网络。')
            started = []
            def application(environ, start_response):
                if environ.get('PATH_INFO') == self.probe_path:
                    # This unguessable endpoint neither enters the application
                    # nor reads a database, account, request body or credential.
                    start_response('204 No Content', [('Content-Length', '0'), ('Cache-Control', 'no-store')])
                    return [b'']
                environ[self.marker] = True
                return self.app(environ, start_response)
            try:
                for address in candidates:
                    socket_map = {}
                    server = create_server(application, host=address, port=self.port, map=socket_map,
                                           threads=4, max_request_body_size=2 * 1024 * 1024 * 1024)
                    stopped = threading.Event()
                    thread = threading.Thread(target=self._loop, args=(server, socket_map, stopped),
                                              daemon=True, name='family-lan-http')
                    started.append((address, server, socket_map, thread, stopped))
                with self.lock:
                    self.listeners = started
                for _, _, _, thread, _ in started:
                    thread.start()
                for address in candidates:
                    if not self._probe(address):
                        raise OSError('LAN response unavailable')
            except (OSError, http.client.HTTPException) as error:
                with self.lock:
                    self.listeners = []
                self._stop(started)
                raise ValueError(self.failure()) from error


def run_app(app, port, ready_callback=None):
    """Serve loopback plus explicitly enabled LAN sockets on the same port."""
    socket_map = {}
    local = create_server(app, host='127.0.0.1', port=port, map=socket_map,
                          threads=8, max_request_body_size=2 * 1024 * 1024 * 1024)
    manager = ListenerManager(app, port)
    app.extensions['lan_manager'] = manager
    app.config['LAN_PORT'] = int(port)
    from app import open_db
    with closing(open_db(app.config['DB_PATH'])) as db:
        allow = enabled(db)
    if allow:
        try:
            manager.configure(True)
        except ValueError as error:
            app.config['LAN_START_ERROR'] = str(error)
            with closing(open_db(app.config['DB_PATH'])) as db, db:
                db.execute("INSERT OR REPLACE INTO settings VALUES ('lan_enabled','0')")
    import tailscale_access
    outside = tailscale_access.ListenerManager(app, port)
    app.extensions['tailscale_manager'] = outside
    with closing(open_db(app.config['DB_PATH'])) as db:
        ts_allow = tailscale_access.enabled(db)
    if ts_allow:
        try:
            outside.configure(True)
        except ValueError as error:
            app.config['OUTSIDE_START_ERROR'] = str(error)
            # 用户登录时网卡可能还未就绪；保留开关，由同一主进程低频重试。
    import threading
    outside_stopping = threading.Event()
    def retry_outside():
        while not outside_stopping.wait(5):
            try:
                import remote_runtime
                # 和本机开关共用操作锁，避免读到旧开关后重新打开已关闭的监听。
                with remote_runtime.operation(Path(app.config['DB_PATH']).parent):
                    if outside_stopping.is_set():
                        return
                    with closing(open_db(app.config['DB_PATH'])) as db:
                        retry_enabled = tailscale_access.enabled(db)
                    if retry_enabled and not outside.listeners:
                        outside.configure(True)
                        app.config.pop('OUTSIDE_START_ERROR', None)
                    elif not retry_enabled and outside.listeners:
                        outside.configure(False)
                    if outside_stopping.is_set():
                        outside.configure(False)
            except (ValueError, OSError):
                app.config['OUTSIDE_START_ERROR'] = 'Tailscale 网络尚未就绪，后台稍后重试。'
    outside_retry = threading.Thread(target=retry_outside, daemon=True)
    import power_runtime
    power = power_runtime.Manager(Path(app.config['DB_PATH']).parent, role='desktop')
    try:
        power.start()
        outside_retry.start()
        if ready_callback:
            ready_callback()
        local.run()
    finally:
        outside_stopping.set()
        if outside_retry.ident is not None:
            outside_retry.join(timeout=7)
        power.stop()
        manager.configure(False)
        outside.configure(False)
        wasyncore.close_all(map=socket_map)
        local.task_dispatcher.shutdown(timeout=2)


def serve_desktop(data_dir, port, ready_callback=None):
    from app import create_app
    run_app(create_app(Path(data_dir)), int(port), ready_callback)
