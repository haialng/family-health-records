"""Discover executable CLIs without shell startup files or model requests."""
import os
import json
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from contextvars import ContextVar
from contextlib import contextmanager
from time import monotonic
from threading import Lock

_VERIFIED = {}
_VERIFIED_LOCK = Lock()


def remember_connection(provider, path, success):
    if not path:
        return
    key = (provider, str(Path(path).resolve()), str(Path.home()))
    with _VERIFIED_LOCK:
        if success:
            _VERIFIED[key] = monotonic()
        else:
            _VERIFIED.pop(key, None)


def recently_connected(provider, path):
    key = (provider, str(Path(path).resolve()), str(Path.home()))
    with _VERIFIED_LOCK:
        stamp = _VERIFIED.get(key)
    return stamp is not None and monotonic() - stamp < 300


_DEADLINE = ContextVar("family_cli_deadline", default=None)


@contextmanager
def bounded(seconds):
    existing = _DEADLINE.get()
    token = _DEADLINE.set(min(existing, monotonic() + seconds) if existing else monotonic() + seconds)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def _timeout(seconds):
    deadline = _DEADLINE.get()
    return min(seconds, max(0, deadline - monotonic())) if deadline else seconds


# Bundle identifiers locate renamed/moved apps via Spotlight. Only known CLI entry
# points qualify; a desktop GUI executable is never treated as a structured CLI.
BUNDLES = {
    'codex': (('com.openai.codex', 'com.openai.chat', 'com.openai.chatgpt'),
              ('Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex',
               'Contents/Resources/codex', 'Contents/Resources/bin/codex', 'Contents/MacOS/codex')),
    'claude': (('com.anthropic.claudefordesktop',),
               ('Contents/Resources/claude-code/claude', 'Contents/Resources/bin/claude')),
    'antigravity': (('com.google.antigravity',),
                    ('Contents/Resources/antigravity-cli/agy', 'Contents/Resources/bin/agy')),
}
NAMES = {'codex':'codex', 'claude':'claude', 'antigravity':'agy', 'codebuddy':'codebuddy'}


def folders():
    return (Path.home()/'.local/bin', Path.home()/'.npm-global/bin', Path('/opt/homebrew/bin'), Path('/usr/local/bin'))


def native(path):
    try:
        with Path(path).open('rb') as f:
            return f.read(4) in {b'\xcf\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca', b'\x7fELF'}
    except OSError:
        return False


def node_path():
    candidates = [shutil.which('node')]
    candidates += [str(p/'node') for p in folders()]
    # Common version-manager installs, discovered without sourcing shell scripts.
    for pattern in ('.nvm/versions/node/*/bin/node', '.volta/bin/node', '.fnm/node-versions/*/installation/bin/node'):
        candidates += [str(p) for p in sorted(Path.home().glob(pattern), reverse=True)]
    candidates = sorted(dict.fromkeys(item for item in candidates if item), key=lambda item: not native(item))
    for item in candidates:
        if _timeout(.5) <= 0:
            break
        if Path(item).is_file() and os.access(item, os.X_OK):
            actual = str(Path(item).resolve())
            clean = {k: v for k, v in os.environ.items() if k not in {'NODE_OPTIONS', 'NODE_PATH'}}
            code, output = probe([actual, '--version'], timeout=.5, env=clean, stdout_only=True)
            if code == 0 and re.fullmatch(r'v\d+\.\d+\.\d+\s*', output):
                return actual
    return None


def environment(executable=None):
    env = os.environ.copy()
    parts = []
    node = node_path()
    if node:
        parts.append(str(Path(node).parent))
    parts += env.get('PATH', '').split(os.pathsep)
    parts += [str(p) for p in folders()] + ['/usr/bin', '/bin', '/usr/sbin', '/sbin']
    env['PATH'] = os.pathsep.join(dict.fromkeys(p for p in parts if p))
    for key in ('CODEBUDDY_ENV_FILE', 'NODE_OPTIONS', 'NODE_PATH'):
        env.pop(key, None)
    return env


def probe(command, timeout=2, *, stdout_only=False, env=None):
    """Bound the whole command group; never persist stdout/stderr (may identify accounts)."""
    timeout = _timeout(timeout)
    if timeout <= 0:
        return None, ''
    deadline = monotonic() + timeout
    try:
        with bounded(timeout):
            child_env = environment(command[0]) if env is None else env
        timeout = min(_timeout(timeout), deadline - monotonic())
        if timeout <= 0:
            return None, ''
        with tempfile.TemporaryDirectory(prefix='family-cli-status-') as directory:
            with subprocess.Popen(command, cwd=directory, env=child_env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True) as proc:
                try:
                    stdout, stderr = proc.communicate(timeout=timeout)
                    return proc.returncode, (stdout if stdout_only else stdout + '\n' + stderr)[:65536]
                except subprocess.TimeoutExpired:
                    try: os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError: pass
                    proc.communicate()
                    return None, ''
    except (OSError, ValueError):
        return None, ''


_DESKTOP_CACHE = {}


def _clear_desktop_cache():
    _DESKTOP_CACHE.clear()


def desktop_candidates(provider):
    if sys.platform != 'darwin' or provider not in BUNDLES:
        return ()
    cached = _DESKTOP_CACHE.get(provider)
    if cached and monotonic() - cached[0] < 30:
        return cached[1]
    ids, suffixes = BUNDLES[provider]
    paths = []
    complete = True
    for identifier in ids:
        if _timeout(2) <= 0:
            complete = False
            break
        try:
            result = subprocess.run(['/usr/bin/mdfind', f"kMDItemCFBundleIdentifier == '{identifier}'"],
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=max(.001, _timeout(2)), check=False)
        except (OSError, subprocess.SubprocessError):
            complete = False
            continue
        if result.returncode:
            complete = False
            continue
        for line in result.stdout.splitlines():
            app = Path(line)
            if app.is_absolute() and app.suffix == '.app':
                paths += [str(app/suffix) for suffix in suffixes]
    found = tuple(paths)
    if complete:
        _DESKTOP_CACHE[provider] = (monotonic(), found)
    return found


desktop_candidates.cache_clear = _clear_desktop_cache


def candidates(provider):
    name = NAMES.get(provider)
    if not name:
        return []
    paths = [shutil.which(name), *desktop_candidates(provider), *(str(folder/name) for folder in folders())]
    found = []
    for path in paths:
        if path and Path(path).is_file() and os.access(path, os.X_OK) and path not in found:
            found.append(path)
    if provider == 'codebuddy':
        found = [path for path in found if not any(part.lower().endswith('.app') for part in Path(path).resolve().parts)]
    return sorted(found, key=lambda path: not native(path))


def safe_capabilities(provider, path):
    if provider != 'codex':
        return True
    code, output = probe([path, 'exec', '--help'])
    return code == 0 and all(flag in output for flag in
                            ('--ignore-user-config', '--ignore-rules', '--ephemeral',
                             '--output-schema', '--output-last-message', '--skip-git-repo-check'))


def find(provider):
    if provider == 'codebuddy':
        from . import codebuddy
        return codebuddy.find()
    fallback = None
    for path in candidates(provider):
        if _timeout(2) <= 0:
            break
        code, output = probe([path, '--version'])
        if code != 0 or not re.search(r'\d+\.\d+', output) or not safe_capabilities(provider, path):
            continue
        if provider != 'codex':
            return path
        logged, _ = login_state(provider, path)
        if logged is True:
            return path
        fallback = fallback or path
    return fallback


def login_state(provider, path):
    """Positive status evidence is required. No prompt, credential reads, or login flow."""
    if provider == 'codex':
        code, output = probe([path, 'login', 'status'])
        if code == 0 and 'logged in' in output.lower() and 'not logged in' not in output.lower():
            return True, ''
        if 'not logged in' in output.lower() or 'not authenticated' in output.lower():
            return False, '尚未登录或登录已失效。'
        return None, '登录状态检查超时或未能确认；请先在客户端确认登录，再重新检测。'
    code, help_text = probe([path, '--help'])
    # Older versions treat unknown subcommands as prompts. Never send status as
    # a model request: check the advertised subcommand first.
    if code == 0 and re.search(r'^\s+auth\s', help_text, re.M):
        subcode, auth_help = probe([path, 'auth', '--help'])
        if subcode == 0 and re.search(r'^\s+status\s', auth_help, re.M):
            status, output = probe([path, 'auth', 'status'], stdout_only=True)
            try:
                import json
                result = json.loads(output.strip())
                if result.get('loggedIn') is True or result.get('logged_in') is True:
                    return (True, '') if status == 0 else (None, '状态命令异常退出，未能确认登录。')
                if result.get('loggedIn') is False or result.get('logged_in') is False:
                    return False, '尚未登录或登录已失效。'
            except (ValueError, TypeError, AttributeError):
                pass
            if status == 0 and re.search(r'logged in|authenticated', output, re.I) and not re.search(r'not logged|not authenticated|unauthenticated', output, re.I):
                return True, ''
            if re.search(r'not logged|not authenticated|unauthenticated|login required', output, re.I):
                return False, '尚未登录或登录已失效。'
            return None, '未能确认登录，请在客户端确认后重新检测。'
    if provider == 'claude' and all(flag in help_text for flag in
            ('--input-format', '--no-session-persistence', '--strict-mcp-config', '--setting-sources', '--no-chrome')):
        try:
            with tempfile.TemporaryDirectory(prefix='family-claude-status-') as directory:
                result = _legacy_claude_probe(path, environment(path), directory)
        except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
            result = {}
        if result.get('known'):
            return result['logged_in'], '' if result['logged_in'] else '客户端本地状态报告尚未登录。'
    return None, '当前版本未提供可安全调用的登录状态命令，尚未确认登录；请升级客户端或用虚构报告测试连接。'


TOKEN_SOURCES = {'none', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN',
                 'CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR', 'apiKeyHelper', 'claude.ai'}
KEY_SOURCES = {'none', 'ANTHROPIC_API_KEY', 'apiKeyHelper', '/login managed key'}


def _legacy_claude_probe(executable, env, cwd, timeout=4):
    timeout = _timeout(timeout)
    if timeout <= 0:
        return {'known': False, 'logged_in': False}
    command = [executable, '-p', '--input-format', 'stream-json', '--output-format', 'stream-json',
               '--verbose', '--no-session-persistence', '--permission-mode', 'dontAsk',
               '--tools', '', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
               '--setting-sources', '', '--settings', '{"disableAllHooks":true}',
               '--disable-slash-commands', '--no-chrome']
    child_env = dict(env)
    child_env.update(CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', DISABLE_TELEMETRY='1',
                     DISABLE_ERROR_REPORTING='1')
    # This SDK handshake is completely local; disallow background external calls too.
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
        child_env[key] = 'http://127.0.0.1:9'
    child_env['NO_PROXY'] = child_env['no_proxy'] = ''
    request_id = 'family-health-local-auth-status'
    payload = json.dumps({'type': 'control_request', 'request_id': request_id,
                          'request': {'subtype': 'initialize'}}) + '\n'
    result = {'method': 'sdk-initialize-only', 'user_messages': 0, 'model_requests': 0,
              'known': False, 'logged_in': False}
    with subprocess.Popen(command, cwd=cwd, env=child_env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                          start_new_session=True) as process:
        try:
            stdout, _ = process.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            result['reason'] = 'timeout'
            return result
        result['returncode'] = process.returncode
        if process.returncode or len(stdout) > 65536:
            result['reason'] = 'invalid-handshake'
            return result
    for line in stdout.splitlines():
        try:
            envelope = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(envelope, dict):
            continue
        if envelope.get('type') != 'control_response':
            continue
        response = envelope.get('response', {})
        if not isinstance(response, dict):
            continue
        if response.get('request_id') != request_id or response.get('subtype') != 'success':
            continue
        body = response.get('response', {})
        if not isinstance(body, dict) or not isinstance(body.get('account'), dict):
            continue
        account = body['account']
        token = account.get('tokenSource')
        key = account.get('apiKeySource')
        token_ok = token is None or (isinstance(token, str) and token in TOKEN_SOURCES)
        key_ok = key is None or (isinstance(key, str) and key in KEY_SOURCES)
        if not token_ok or not key_ok:
            result['reason'] = 'unknown-auth-source'
            return result
        # A known subscription is a boolean only. Raw value is not retained.
        subscription = bool(account.get('subscriptionType'))
        if token == 'none' and key in (None, 'none') and not subscription:
            result.update(known=True, logged_in=False, token_source='none', key_source='none')
        elif token not in (None, 'none') or key not in (None, 'none') or subscription:
            result.update(known=True, logged_in=True,
                          token_source=token or 'none', key_source=key or 'none')
        else:
            result['reason'] = 'empty-auth-status'
        return result
    result['reason'] = 'missing-handshake'
    return result
