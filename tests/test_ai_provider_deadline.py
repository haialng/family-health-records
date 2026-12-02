"""Absolute API deadline regressions using fictional reports and disposable workers."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_providers as providers

SCHEMA = {"type": "object", "properties": {"hospital": {"type": "string"}},
          "required": ["hospital"], "additionalProperties": False}
SOURCE = {"source": "虚构示例医院；测试使用的模拟报告。"}
RESULT = {"hospital": "虚构示例医院"}


class AbsoluteDeadline(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="fictional-api-deadline-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.addCleanup(providers.configure, {"provider": "off"})

    def server(self, slow_headers=False, slow_body=False):
        started, closed = Event(), Event()
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                started.set()
                response = json.dumps({"choices": [{"message": {"content": json.dumps(RESULT)}}]}).encode()
                try:
                    if slow_headers:
                        for byte in b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n':
                            self.wfile.write(bytes([byte])); self.wfile.flush(); sleep(0.02)
                    else:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                    if slow_body:
                        for byte in response:
                            self.wfile.write(bytes([byte])); self.wfile.flush(); sleep(0.02)
                    else:
                        self.wfile.write(response)
                except (BrokenPipeError, ConnectionResetError):
                    closed.set()
            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/v1", started, closed

    def call(self, config, timeout):
        start = monotonic()
        with providers.using(config):
            result = providers.structured(SOURCE, SCHEMA, "逐字复制医院名称，仅返回 JSON。", timeout=timeout)
        return result, monotonic() - start

    def assert_lock_free(self):
        acquired = providers.EXTRACTION_LOCK.acquire(timeout=0.02)
        self.assertTrue(acquired, "Timeout must release the shared extraction lock")
        if acquired:
            providers.EXTRACTION_LOCK.release()

    def test_slow_drip_body_and_headers_have_total_deadline_and_close_socket(self):
        for headers, body in ((False, True), (True, False)):
            with self.subTest(slow_headers=headers, slow_body=body):
                endpoint, started, closed = self.server(headers, body)
                result, elapsed = self.call({"provider": "ollama", "base_url": endpoint, "model": "fictional-model"}, 0.35)
                self.assertTrue(started.is_set(), "The real worker must have sent a request before cutoff")
                self.assertEqual(result, {})
                self.assertLess(elapsed, 0.8, "A slow peer must not renew the total timeout")
                self.assertTrue(closed.wait(0.5), "Killed worker must close its connection, without a live network thread")
                self.assert_lock_free()

    def test_worker_startup_and_keychain_descendants_are_bounded_and_reaped(self):
        marker = self.root / "fake-keychain-pid"
        sleeper = self.root / "fake-keychain.py"
        sleeper.write_text("import os,time\nfrom pathlib import Path\nPath(" + repr(str(marker)) + ").write_text(str(os.getpid()))\ntime.sleep(5)\n")
        wrapper = self.root / "keychain-worker.py"
        wrapper.write_text("import sys,subprocess\nsys.path.insert(0," + repr(str(Path(providers.__file__).resolve().parents[1])) + ")\n"
                           "import ai_providers as p\n"
                           "def slow_key(account):\n    return subprocess.run([sys.executable," + repr(str(sleeper)) + "],capture_output=True,text=True).stdout\n"
                           "p.load_key=slow_key\nfrom ai_providers.api_worker import main\nmain()\n")
        config = {"provider": "custom", "consent": True, "base_url": "https://example.invalid/v1", "model": "fictional-model", "keychain_account": "fictional-account"}
        with patch.object(providers, "_api_worker_command", return_value=[sys.executable, str(wrapper)]):
            result, elapsed = self.call(config, 0.35)
        self.assertTrue(marker.exists(), "Simulated keychain subprocess must actually start")
        self.assertEqual(result, {})
        self.assertLess(elapsed, 0.8)
        pid = int(marker.read_text())
        # A killed orphan may briefly remain as a zombie until the OS reaps it.
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=1).stdout.strip()
        self.assertTrue(not state or state.startswith("Z"), "A keychain descendant must no longer execute")
        self.assert_lock_free()

    def test_child_stall_before_network_is_bounded_and_next_request_succeeds(self):
        marker = self.root / "worker-pid"
        wrapper = self.root / "stalled-worker.py"
        wrapper.write_text("import os,time\nfrom pathlib import Path\nPath(" + repr(str(marker)) + ").write_text(str(os.getpid()))\ntime.sleep(5)\n")
        endpoint, started, _ = self.server()
        config = {"provider": "lmstudio", "base_url": endpoint, "model": "fictional-model"}
        with patch.object(providers, "_api_worker_command", return_value=[sys.executable, str(wrapper)]):
            result, elapsed = self.call(config, 0.2)
        self.assertEqual(result, {})
        self.assertLess(elapsed, 0.6)
        self.assertFalse(started.is_set())
        with self.assertRaises(ProcessLookupError):
            os.kill(int(marker.read_text()), 0)
        self.assert_lock_free()
        result, _ = self.call(config, 2)
        self.assertEqual(result, RESULT, "The next real API request must succeed after a timeout")


if __name__ == "__main__":
    unittest.main(verbosity=2)


def test_real_api_worker_retains_http_and_json_error_categories(tmp_path):
    response_state = {'code': 429, 'body': b'FICTIONAL_PRIVATE_RESPONSE_DO_NOT_LOG'}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(response_state['code'])
            self.end_headers()
            self.wfile.write(response_state['body'])
        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for code, expected in ((401, 'auth_required'), (403, 'auth_required'),
                               (429, 'quota'), (503, 'error'), (200, 'format_error')):
            response_state['code'] = code
            directory = tmp_path/str(code)
            config = {'provider': 'ollama', 'model': 'fictional',
                      'base_url': f'http://127.0.0.1:{server.server_port}/v1',
                      'codebuddy_profile': str(directory/'ai/codebuddy-profile')}
            with providers.using(config):
                assert providers.structured(SOURCE, SCHEMA, 'fictional', timeout=3) == {}
            log = (directory/'logs/app.log').read_text()
            assert json.loads(log.splitlines()[-1])['status'] == expected
            assert 'FICTIONAL_PRIVATE_RESPONSE_DO_NOT_LOG' not in log
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    assert not thread.is_alive()


def test_real_api_worker_preserves_typed_timeouts_and_network_errors(tmp_path):
    for mode, expected in (('timeout', 'timeout'), ('url-timeout', 'timeout'), ('network', 'error')):
        wrapper = tmp_path/(mode+'.py')
        wrapper.write_text('import sys\nfrom urllib.error import URLError\n'
                           'sys.path.insert(0,'+repr(str(Path(providers.__file__).resolve().parents[1]))+')\n'
                           'import ai_providers as p\n'
                           'def fail(*args, **kwargs):\n'
                           '    reason = TimeoutError("FICTIONAL_PRIVATE_ERROR_DO_NOT_LOG")\n'
                           + ('    raise reason\n' if mode == 'timeout' else
                              '    raise URLError(reason)\n' if mode == 'url-timeout' else
                              '    raise URLError(OSError("FICTIONAL_PRIVATE_ERROR_DO_NOT_LOG"))\n') +
                           'p._api_request_sync=fail\nfrom ai_providers.api_worker import main\nmain()\n')
        directory = tmp_path/mode
        config = {'provider': 'ollama', 'model': 'fictional',
                  'codebuddy_profile': str(directory/'ai/codebuddy-profile')}
        with providers.using(config), patch.object(providers, '_api_worker_command', return_value=[sys.executable, str(wrapper)]):
            assert providers.structured(SOURCE, SCHEMA, 'fictional', timeout=3) == {}
        log = (directory/'logs/app.log').read_text()
        assert json.loads(log.splitlines()[-1])['status'] == expected
        assert 'FICTIONAL_PRIVATE_ERROR_DO_NOT_LOG' not in log


def test_parent_structured_classifies_typed_failures_without_raw_errors(tmp_path):
    from urllib.error import HTTPError, URLError
    sentinel = 'FICTIONAL_ERROR_DETAIL_DO_NOT_LOG'
    cases = [(HTTPError('https://invalid.example', 401, sentinel, {}, None), 'auth_required'),
             (HTTPError('https://invalid.example', 403, sentinel, {}, None), 'auth_required'),
             (HTTPError('https://invalid.example', 429, sentinel, {}, None), 'quota'),
             (HTTPError('https://invalid.example', 503, sentinel, {}, None), 'error'),
             (TimeoutError(sentinel), 'timeout'),
             (URLError(TimeoutError(sentinel)), 'timeout'),
             (URLError(OSError(sentinel)), 'error'),
             (json.JSONDecodeError(sentinel, sentinel, 0), 'format_error')]
    for number, (error, expected) in enumerate(cases):
        directory = tmp_path/str(number)
        config = {'provider': 'ollama', 'model': 'fictional',
                  'codebuddy_profile': str(directory/'ai/codebuddy-profile')}
        with providers.using(config), patch.object(providers, '_api_request', side_effect=error):
            assert providers.structured(SOURCE, SCHEMA, 'fictional', timeout=1) == {}
        log = (directory/'logs/app.log').read_text()
        assert json.loads(log.splitlines()[-1])['status'] == expected
        assert sentinel not in log
