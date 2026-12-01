"""独立本地假 Cloudflare API；不接触任何真实账户或本机隧道。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import sys
from pathlib import Path
import threading
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cloudflare_tunnel as cf

API_TOKEN = 'fictional-api-credential'
TUNNEL_TOKEN = 'fictional-tunnel-credential'
HOST = 'health.example.com'
OWNER = 'fictional-owner-2026'
ORIGIN = 'http://127.0.0.1:18789'


class FakeAPI:
    def __init__(self):
        self.calls, self.tunnels, self.records = [], {}, {}
        self.configs = {}
        self.fail_status = None
        self.fail_path = None
        self.zone_status = 'active'
        self.writes = []
        self.lock = threading.RLock()

    def handle(self, method, path, query, body):
        with self.lock:
            self.calls.append((method, path, query, copy.deepcopy(body)))
            if self.fail_status and (not self.fail_path or self.fail_path in path):
                return self.fail_status, {'success': False, 'errors': [{'message': API_TOKEN + TUNNEL_TOKEN}]}
            result = None
            if method == 'GET' and path == '/accounts':
                result = [{'id': 'account-one'}]
            elif method == 'GET' and path == '/zones':
                result = ([{'id': 'zone-one', 'name': 'example.com', 'status': self.zone_status,
                           'account': {'id': 'account-one'}}] if query.get('name') == ['example.com'] else [])
            elif path == '/accounts/account-one/cfd_tunnel':
                if method == 'GET':
                    result = [t for t in self.tunnels.values() if t['name'] == query.get('name', [''])[0]]
                elif method == 'POST':
                    self.writes.append(('tunnel', body))
                    ident = 'tunnel-' + str(len(self.tunnels) + 1)
                    result = dict(body, id=ident)
                    self.tunnels[ident] = result
            elif path.startswith('/accounts/account-one/cfd_tunnel/'):
                parts = path.split('/')
                ident = parts[4]
                if len(parts) == 5:
                    if method == 'GET':
                        result = self.tunnels.get(ident)
                    elif method == 'DELETE':
                        self.writes.append(('delete-tunnel', ident))
                        result = self.tunnels.pop(ident, None)
                elif parts[5] == 'token':
                    result = TUNNEL_TOKEN
                elif parts[5] == 'configurations':
                    if method == 'PUT':
                        self.writes.append(('config', body))
                        self.configs[ident] = body
                    result = self.configs.get(ident)
            elif path == '/zones/zone-one/dns_records':
                if method == 'GET':
                    result = [r for r in self.records.values() if r['name'] == query.get('name', [''])[0]]
                elif method == 'POST':
                    self.writes.append(('dns', body))
                    result = dict(body, id='dns-' + str(len(self.records) + 1))
                    self.records[result['id']] = result
            elif path.startswith('/zones/zone-one/dns_records/'):
                ident = path.split('/')[-1]
                if method == 'GET':
                    result = self.records.get(ident)
                elif method == 'DELETE':
                    self.writes.append(('delete-dns', ident))
                    result = self.records.pop(ident, None)
            if result is None:
                return 404, {'success': False}
            return 200, {'success': True, 'result': result}


@contextmanager
def fake_api():
    api = FakeAPI()
    class Handler(BaseHTTPRequestHandler):
        def do_request(self):
            assert self.headers['Authorization'] == 'Bearer ' + API_TOKEN
            parsed = urlsplit(self.path)
            data = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            body = json.loads(data) if data else None
            status, result = api.handle(self.command, parsed.path.removeprefix('/client/v4'), parse_qs(parsed.query), body)
            raw = json.dumps(result).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        do_GET = do_POST = do_PUT = do_DELETE = do_request
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    # 测试专用模块常量替换；生产没有URL配置入口或HTTP降级开关。
    with patch.object(cf, 'API_BASE', f'http://127.0.0.1:{server.server_port}/client/v4'):
        try:
            yield api, cf.CloudflareClient(API_TOKEN)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


def test_success_real_local_http_api_and_routing():
    with fake_api() as (api, client):
        result = client.provision(HOST, ORIGIN, OWNER)
        assert result.tunnel_token == TUNNEL_TOKEN
        assert result.metadata['public_url'] == 'https://' + HOST
        assert api.configs['tunnel-1'] == {'config': {'ingress': [
            {'hostname': HOST, 'service': ORIGIN}, {'service': 'http_status:404'}]}}
        assert api.records['dns-1']['content'] == 'tunnel-1.cfargotunnel.com'
        assert api.records['dns-1']['proxied'] is True
        assert api.tunnels['tunnel-1']['config_src'] == 'cloudflare'
        assert API_TOKEN not in repr(client) and TUNNEL_TOKEN not in repr(result)
        assert API_TOKEN not in json.dumps(result.metadata) and TUNNEL_TOKEN not in json.dumps(result.metadata)
        assert all(API_TOKEN not in json.dumps(call) and TUNNEL_TOKEN not in json.dumps(call) for call in api.calls)


@pytest.mark.parametrize(('status', 'code'), [(401, 'unauthorized'), (403, 'forbidden'), (429, 'rate_limited'), (500, 'api_error')])
def test_token_permissions_rate_and_sanitized_errors(status, code, caplog):
    with fake_api() as (api, client):
        api.fail_status = status
        with pytest.raises(cf.CloudflareError) as failure:
            client.provision(HOST, ORIGIN, OWNER)
        assert failure.value.code == code
        assert not api.writes
        assert API_TOKEN not in str(failure.value) + caplog.text
        assert TUNNEL_TOKEN not in str(failure.value) + caplog.text


def test_subdomain_occupied_stops_before_creating_or_modifying():
    with fake_api() as (api, client):
        api.records['old'] = {'id': 'old', 'name': HOST, 'type': 'A', 'content': '192.0.2.10'}
        old = copy.deepcopy(api.records)
        with pytest.raises(cf.CloudflareError, match='占用'):
            client.provision(HOST, ORIGIN, OWNER)
        assert api.records == old and not api.writes


def test_repeat_and_simultaneous_clicks_create_only_one_tunnel_dns():
    with fake_api() as (api, client):
        first = client.provision(HOST, ORIGIN, OWNER)
        with ThreadPoolExecutor(3) as executor:
            results = list(executor.map(lambda _: client.provision(HOST, ORIGIN, OWNER, first.metadata), range(3)))
        assert all(result.metadata == first.metadata for result in results)
        assert [name for name, _ in api.writes].count('tunnel') == 1
        assert [name for name, _ in api.writes].count('dns') == 1
        assert [name for name, _ in api.writes].count('config') == 1


def test_network_failure_and_retry_recovers_partial_creation():
    with fake_api() as (api, client):
        api.fail_status, api.fail_path = 500, '/configurations'
        with pytest.raises(cf.CloudflareError):
            client.provision(HOST, ORIGIN, OWNER)
        assert len(api.tunnels) == 1 and not api.records
        api.fail_status = None
        result = client.provision(HOST, ORIGIN, OWNER)
        assert result.metadata['tunnel_id'] == 'tunnel-1'
        assert [name for name, _ in api.writes].count('tunnel') == 1


def test_actual_connection_refused_is_sanitized_network_failure():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    with patch.object(cf, 'API_BASE', f'http://127.0.0.1:{port}/client/v4'):
        with pytest.raises(cf.CloudflareError) as failure:
            cf.CloudflareClient(API_TOKEN).provision(HOST, ORIGIN, OWNER)
        assert failure.value.code == 'network'
        assert API_TOKEN not in str(failure.value)


def test_token_fetch_failure_retry_does_not_duplicate_dns():
    with fake_api() as (api, client):
        api.fail_status, api.fail_path = 403, '/token'
        with pytest.raises(cf.CloudflareError):
            client.provision(HOST, ORIGIN, OWNER)
        assert len(api.records) == len(api.tunnels) == 1
        api.fail_status = None
        client.provision(HOST, ORIGIN, OWNER)
        assert [name for name, _ in api.writes].count('dns') == 1


def test_modified_owned_dns_does_not_get_overwritten():
    with fake_api() as (api, client):
        client.provision(HOST, ORIGIN, OWNER)
        api.records['dns-1']['content'] = 'another-tunnel.cfargotunnel.com'
        before = copy.deepcopy(api.writes)
        with pytest.raises(cf.CloudflareError):
            client.provision(HOST, ORIGIN, OWNER)
        assert api.writes == before


def test_existing_tunnel_other_routes_untouched():
    with fake_api() as (api, client):
        client.provision(HOST, ORIGIN, OWNER)
        api.configs['tunnel-1']['config']['ingress'].insert(0, {'hostname': 'other.example.com', 'service': 'http://127.0.0.1:9999'})
        before = copy.deepcopy(api.writes)
        with pytest.raises(cf.CloudflareError, match='其他路由'):
            client.provision(HOST, ORIGIN, OWNER)
        assert api.writes == before


def test_zone_not_active_no_write():
    with fake_api() as (api, client):
        api.zone_status = 'pending'
        with pytest.raises(cf.CloudflareError, match='NS'):
            client.provision(HOST, ORIGIN, OWNER)
        assert not api.writes


def test_delete_only_owned_resources_and_retry_is_safe():
    with fake_api() as (api, client):
        result = client.provision(HOST, ORIGIN, OWNER)
        assert client.delete_owned(result.metadata, OWNER)
        assert not api.records and not api.tunnels
        assert client.delete_owned(result.metadata, OWNER)


def test_delete_refuses_changed_dns_and_wrong_owner():
    with fake_api() as (api, client):
        result = client.provision(HOST, ORIGIN, OWNER)
        with pytest.raises(cf.CloudflareError):
            client.delete_owned(result.metadata, 'different-owner')
        api.records['dns-1']['comment'] = 'someone else'
        with pytest.raises(cf.CloudflareError):
            client.delete_owned(result.metadata, OWNER)
        assert len(api.records) == len(api.tunnels) == 1


@pytest.mark.parametrize('origin', ['http://localhost:8888', 'http://192.0.2.1:8888', 'https://127.0.0.1:8888', 'http://127.0.0.1:8888/path', 'http://user:password@127.0.0.1:8888'])
def test_origin_must_be_own_loopback_service(origin):
    with pytest.raises(cf.CloudflareError):
        cf.validate_origin(origin)


@pytest.mark.parametrize('hostname', ['https://health.example.com', 'health.example.com/path', '*.example.com', 'example.com', 'a..example.com'])
def test_invalid_hostname_rejected(hostname):
    with pytest.raises(cf.CloudflareError):
        cf.normalize_hostname(hostname)


def test_delete_refuses_new_routes_before_deleting_dns():
    with fake_api() as (api, client):
        result = client.provision(HOST, ORIGIN, OWNER)
        api.configs['tunnel-1']['config']['ingress'].insert(0, {'hostname': 'other.example.com', 'service': ORIGIN})
        with pytest.raises(cf.CloudflareError, match='路由已变化'):
            client.delete_owned(result.metadata, OWNER)
        assert len(api.records) == len(api.tunnels) == 1


def test_own_tunnel_extra_origin_settings_not_silently_removed():
    with fake_api() as (api, client):
        client.provision(HOST, ORIGIN, OWNER)
        api.configs['tunnel-1']['config']['ingress'][0]['originRequest'] = {'httpHostHeader': 'other.example.com'}
        before = copy.deepcopy(api.writes)
        with pytest.raises(cf.CloudflareError):
            client.provision(HOST, ORIGIN, OWNER)
        assert before == api.writes


def test_cloudflare_empty_originrequest_normalization_repeat_and_delete():
    with fake_api() as (api, client):
        result = client.provision(HOST, ORIGIN, OWNER)
        config = api.configs['tunnel-1']['config']
        config['originRequest'] = {}
        config['warp-routing'] = {'enabled': False}
        for rule in config['ingress']:
            rule['originRequest'] = {}
            rule['path'] = ''
        config['ingress'][-1]['hostname'] = ''
        before = copy.deepcopy(api.writes)
        assert client.provision(HOST, ORIGIN, OWNER).metadata == result.metadata
        assert before == api.writes
        assert client.delete_owned(result.metadata, OWNER)
        assert not api.records and not api.tunnels
