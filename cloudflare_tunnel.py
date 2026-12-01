"""Cloudflare 官方 API；凭据只留在调用栈，由调用方存入钥匙串。

本模块不读本机 cloudflared 配置、不启动命令，也不记录请求或原始错误。
"""
from dataclasses import dataclass, field
import hashlib
import json
import re
import threading
from urllib import error, parse, request

API_BASE = 'https://api.cloudflare.com/client/v4'
MAX_RESPONSE = 2 * 1024 * 1024
_PROVISION_LOCK = threading.RLock()


class CloudflareError(ValueError):
    """只包含预定义中文提示，不向页面回传上游正文、请求头或令牌。"""
    def __init__(self, message, code='api_error', status=None):
        super().__init__(message)
        self.code, self.status = code, status


@dataclass(repr=False)
class Provisioned:
    metadata: dict
    tunnel_token: str = field(repr=False)

    def __repr__(self):
        return 'Provisioned(隧道元数据已准备，令牌已隐藏)'


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def normalize_hostname(value):
    try:
        hostname = str(value).strip().rstrip('.').encode('idna').decode('ascii').lower()
    except (UnicodeError, ValueError):
        raise CloudflareError('请输入完整子域名，例如 health.example.com。', 'hostname') from None
    labels = hostname.split('.')
    if len(hostname) > 253 or len(labels) < 3 or any(
        not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part) for part in labels
    ):
        raise CloudflareError('请输入完整子域名，例如 health.example.com；不要填写协议或路径。', 'hostname')
    return hostname


def validate_origin(value):
    try:
        url = parse.urlsplit(value)
        valid = (url.scheme == 'http' and url.hostname == '127.0.0.1'
                 and url.port and 1024 <= url.port <= 65535 and not url.username
                 and not url.password and url.path in {'', '/'} and not url.query and not url.fragment)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise CloudflareError('隧道只能连接应用专用的本机回环端口。', 'origin')
    return 'http://127.0.0.1:' + str(url.port)


def _normalized_configuration(config):
    """Cloudflare 可规范化补空 originRequest；空值没有额外配置语义。"""
    if not isinstance(config, dict):
        raise CloudflareError('Cloudflare 配置响应不完整。', 'response')
    result = dict(config)
    if result.get('originRequest') in ({}, None):
        result.pop('originRequest', None)
    if result.get('warp-routing') in ({}, {'enabled': False}):
        result.pop('warp-routing')
    ingress = result.get('ingress')
    if isinstance(ingress, list):
        rules = []
        for rule in ingress:
            if isinstance(rule, dict):
                rule = dict(rule)
                if rule.get('originRequest') in ({}, None):
                    rule.pop('originRequest', None)
                if rule.get('path') == '':
                    rule.pop('path')
                if rule.get('hostname') == '' and rule.get('service') == 'http_status:404':
                    rule.pop('hostname')
            rules.append(rule)
        result['ingress'] = rules
    return result


def _safe_loopback_origin(value):
    try:
        validate_origin(value)
        return True
    except CloudflareError:
        return False


def _owner(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{8,64}', value):
        raise CloudflareError('本机隧道归属标识无效。', 'owner')
    return value


def tunnel_name(owner_id, hostname):
    return 'family-health-' + _owner(owner_id)[:24] + '-' + hashlib.sha256(
        normalize_hostname(hostname).encode()).hexdigest()[:12]


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,64}', value):
        raise CloudflareError('Cloudflare 返回的资源标识不完整。', 'response')
    return value


class CloudflareClient:
    """固定官方 HTTPS 入口。opener 仅用于独立假服务器协议测试。"""
    def __init__(self, api_token, *, opener=None):
        if not isinstance(api_token, str) or not 10 <= len(api_token) <= 4096 or any(
            ord(c) < 33 or ord(c) > 126 for c in api_token
        ):
            raise CloudflareError('API 令牌格式不正确，请重新粘贴。', 'token')
        self._token = api_token
        self._opener = opener or request.build_opener(request.ProxyHandler({}), _NoRedirect())

    def __repr__(self):
        return 'CloudflareClient(令牌已隐藏)'

    def _request(self, method, path, payload=None, query=None, *, missing_ok=False):
        url = API_BASE + path + ('?' + parse.urlencode(query) if query else '')
        data = None if payload is None else json.dumps(payload).encode()
        req = request.Request(url, data=data, method=method, headers={
            'Authorization': 'Bearer ' + self._token, 'Content-Type': 'application/json',
            'Accept': 'application/json', 'User-Agent': 'FamilyHealthRecords/remote-access',
        })
        try:
            with self._opener.open(req, timeout=12) as response:
                raw = response.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise CloudflareError('Cloudflare 响应过大，请稍后重试。', 'response')
                result = json.loads(raw)
        except error.HTTPError as exc:
            # 不读取错误正文，避免 Cloudflare 把凭据或请求内容回显进异常。
            status = exc.code
            exc.close()
            if status == 404 and missing_ok:
                return None
            if status == 401:
                raise CloudflareError('API 令牌无效或已过期，请重新创建。', 'unauthorized', status) from None
            if status == 403:
                raise CloudflareError('API 令牌权限不足，请按教程核对账户和域名权限。', 'forbidden', status) from None
            if status == 429:
                raise CloudflareError('Cloudflare 请求过于频繁，请稍后再试。', 'rate_limited', status) from None
            raise CloudflareError('Cloudflare 未接受这次操作，请检查域名及隧道状态后重试。', 'api_error', status) from None
        except (OSError, error.URLError, TimeoutError):
            raise CloudflareError('无法连接 Cloudflare，请检查网络后重试。', 'network') from None
        except (ValueError, UnicodeError):
            raise CloudflareError('Cloudflare 返回的内容无法识别，请稍后重试。', 'response') from None
        if not isinstance(result, dict) or result.get('success') is not True:
            raise CloudflareError('Cloudflare 未完成操作，请核对令牌、权限和域名后重试。', 'api_error')
        return result

    def _list(self, path, query=None):
        values, page = [], 1
        while page <= 100:
            params = dict(query or {}, page=page, per_page=50)
            response = self._request('GET', path, query=params)
            batch = response.get('result')
            if not isinstance(batch, list) or any(not isinstance(item, dict) for item in batch):
                raise CloudflareError('Cloudflare 列表响应不完整。', 'response')
            values.extend(batch)
            info = response.get('result_info') or {}
            total_pages = info.get('total_pages')
            total_count = info.get('total_count')
            if ((isinstance(total_pages, int) and page >= total_pages)
                    or (isinstance(total_count, int) and len(values) >= total_count)
                    or len(batch) < 50):
                return values
            page += 1
        raise CloudflareError('Cloudflare 资源过多，请缩小 API 令牌的账户和域名范围。', 'scope')

    def _zone(self, hostname):
        # 按完整后缀查询，优先最具体的已托管区域，避免猜测公共后缀。
        accounts = self._list('/accounts')
        account_ids = {_identifier(item.get('id')) for item in accounts}
        for index in range(1, len(hostname.split('.')) - 1):
            name = '.'.join(hostname.split('.')[index:])
            zones = [item for item in self._list('/zones', {'name': name}) if item.get('name') == name]
            if len(zones) > 1:
                raise CloudflareError('此域名对应多个区域，请缩小令牌的授权范围。', 'scope')
            if zones:
                zone = zones[0]
                account = zone.get('account') or {}
                if not isinstance(account, dict):
                    raise CloudflareError('Cloudflare 区域账户响应不完整。', 'response')
                if account.get('id') not in account_ids:
                    raise CloudflareError('令牌无法读取此域名所属账户，请核对账户读取权限。', 'forbidden')
                if zone.get('status') != 'active':
                    raise CloudflareError('Cloudflare 尚未确认域名有效，请先完成 NS 设置并等待生效。', 'zone_inactive')
                return _identifier(zone.get('id')), _identifier(account.get('id'))
        raise CloudflareError('没有找到已授权的域名，请先将域名加入 Cloudflare 并授予读取权限。', 'zone_missing')

    @staticmethod
    def _marker(owner_id, hostname):
        return 'family-health-records:' + _owner(owner_id) + ':' + hostname

    @staticmethod
    def _owned_dns(record, hostname, tunnel_id, marker):
        return (record.get('name') == hostname and record.get('type') == 'CNAME'
                and str(record.get('content', '')).lower().rstrip('.') == tunnel_id.lower() + '.cfargotunnel.com'
                and record.get('comment') == marker and record.get('proxied') is True)

    def provision(self, hostname, origin, owner_id, existing=None):
        """只接管本应用同归属的资源；重复点击和中断重试复用稳定名称。"""
        hostname, origin, owner_id = normalize_hostname(hostname), validate_origin(origin), _owner(owner_id)
        name, marker = tunnel_name(owner_id, hostname), self._marker(owner_id, hostname)
        with _PROVISION_LOCK:
            zone_id, account_id = self._zone(hostname)
            dns_path = '/zones/' + zone_id + '/dns_records'
            records = self._list(dns_path, {'name': hostname})
            records = [item for item in records if item.get('name') == hostname]
            # 同名任何既有记录（包括TXT）都停下，绝不覆盖。
            if any(item.get('comment') != marker for item in records):
                raise CloudflareError('这个子域名已被其他 DNS 记录占用，请换一个名称；原记录未修改。', 'hostname_occupied')
            tunnel_path = '/accounts/' + account_id + '/cfd_tunnel'
            tunnels = [item for item in self._list(tunnel_path, {'name': name, 'is_deleted': 'false'})
                       if item.get('name') == name and not item.get('deleted_at')]
            if len(tunnels) > 1:
                raise CloudflareError('发现多个同名隧道，请在 Cloudflare 后台核对后重试。', 'scope')
            if tunnels:
                tunnel = tunnels[0]
                if tunnel.get('config_src') != 'cloudflare':
                    raise CloudflareError('同名隧道不是远程管理隧道，已停止操作。', 'ownership')
            else:
                if records:
                    raise CloudflareError('既有 DNS 指向的本应用隧道已不存在，请先在 Cloudflare 后台核对。', 'ownership')
                tunnel = self._request('POST', tunnel_path, {'name': name, 'config_src': 'cloudflare'}).get('result')
                if not isinstance(tunnel, dict):
                    raise CloudflareError('Cloudflare 创建隧道的响应不完整，请重试；不会重复建同名隧道。', 'response')
            tunnel_id = _identifier(tunnel.get('id'))
            if existing and existing.get('hostname') == hostname and any(
                existing.get(key) and existing[key] != value for key, value in
                [('account_id', account_id), ('zone_id', zone_id), ('tunnel_id', tunnel_id)]
            ):
                raise CloudflareError('已保存资源与 Cloudflare 不一致，已停止以免修改其他隧道。', 'ownership')
            if any(not self._owned_dns(item, hostname, tunnel_id, marker) for item in records) or len(records) > 1:
                raise CloudflareError('子域名记录已被改动，已停止操作，请换一个名称或先核对原记录。', 'hostname_occupied')
            base = tunnel_path + '/' + tunnel_id
            current = self._request('GET', base + '/configurations', missing_ok=True)
            current_result = (current or {}).get('result') or {}
            if not isinstance(current_result, dict):
                raise CloudflareError('Cloudflare 配置响应不完整。', 'response')
            config = _normalized_configuration(current_result.get('config') or {})
            if set(config) - {'ingress'}:
                raise CloudflareError('同名隧道有额外配置，已停止操作，原配置未修改。', 'ownership')
            ingress = config.get('ingress') or []
            # 替换整份配置前拒绝其他主机、路径或额外源站参数。
            if not isinstance(ingress, list) or len(ingress) > 2:
                raise CloudflareError('同名隧道存在其他路由，已停止操作，原配置未修改。', 'ownership')
            for rule in ingress:
                if not isinstance(rule, dict) or not (
                    set(rule) == {'hostname', 'service'} and rule.get('hostname') == hostname
                    and _safe_loopback_origin(rule.get('service'))
                    or rule == {'service': 'http_status:404'}
                ):
                    raise CloudflareError('同名隧道存在其他路由，已停止操作，原配置未修改。', 'ownership')
            desired = {'ingress': [{'hostname': hostname, 'service': origin}, {'service': 'http_status:404'}]}
            if config != desired:
                self._request('PUT', base + '/configurations', {'config': desired})
            if not records:
                result = self._request('POST', dns_path, {'type': 'CNAME', 'name': hostname,
                    'content': tunnel_id + '.cfargotunnel.com', 'proxied': True, 'ttl': 1, 'comment': marker}).get('result')
                if not isinstance(result, dict) or not self._owned_dns(result, hostname, tunnel_id, marker):
                    raise CloudflareError('DNS 创建响应不完整，请重试以核对已创建记录。', 'response')
                records = [result]
            token = self._request('GET', base + '/token').get('result')
            if not isinstance(token, str) or not token.strip() or len(token) > 16384 or any(ord(c) < 33 for c in token):
                raise CloudflareError('未取得可用的隧道运行令牌，请重试。', 'response')
            return Provisioned({'hostname': hostname, 'public_url': 'https://' + hostname,
                'origin': origin, 'account_id': account_id, 'zone_id': zone_id,
                'tunnel_id': tunnel_id, 'tunnel_name': name, 'dns_id': _identifier(records[0].get('id')),
                'owner_id': owner_id}, token)

    def delete_owned(self, metadata, owner_id):
        """仅删除自动模式建立且仍能核对归属的DNS/隧道；允许中途重试。"""
        hostname = normalize_hostname(metadata.get('hostname', ''))
        owner_id = _owner(owner_id)
        name, marker = tunnel_name(owner_id, hostname), self._marker(owner_id, hostname)
        if metadata.get('owner_id') != owner_id or metadata.get('tunnel_name') != name:
            raise CloudflareError('隧道归属核对失败，未删除远程资源。', 'ownership')
        account_id, zone_id, tunnel_id, dns_id = [_identifier(metadata.get(key))
            for key in ('account_id', 'zone_id', 'tunnel_id', 'dns_id')]
        base = '/accounts/' + account_id + '/cfd_tunnel/' + tunnel_id
        dns_path = '/zones/' + zone_id + '/dns_records/' + dns_id
        with _PROVISION_LOCK:
            tunnel_response = self._request('GET', base, missing_ok=True)
            dns_response = self._request('GET', dns_path, missing_ok=True)
            tunnel = (tunnel_response or {}).get('result')
            record = (dns_response or {}).get('result')
            if tunnel and (not isinstance(tunnel, dict) or tunnel.get('name') != name or tunnel.get('config_src') != 'cloudflare'):
                raise CloudflareError('远程隧道归属已变化，未删除。', 'ownership')
            if record and (not isinstance(record, dict) or not self._owned_dns(record, hostname, tunnel_id, marker)):
                raise CloudflareError('远程 DNS 记录已变化，未删除任何资源。', 'ownership')
            if tunnel:
                configuration = self._request('GET', base + '/configurations', missing_ok=True)
                configuration_result = (configuration or {}).get('result') or {}
                expected = {'ingress': [{'hostname': hostname, 'service': validate_origin(metadata.get('origin'))},
                                        {'service': 'http_status:404'}]}
                if (not isinstance(configuration_result, dict)
                        or _normalized_configuration(configuration_result.get('config') or {}) not in ({}, expected)):
                    raise CloudflareError('远程隧道路由已变化，未删除任何资源。', 'ownership')
            # 不会清理连接或强制终止Cloudflare端运行连接；调用方先停自己的本地服务。
            if record:
                self._request('DELETE', dns_path)
            if tunnel:
                self._request('DELETE', base)
            return True
