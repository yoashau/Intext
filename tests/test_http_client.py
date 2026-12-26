import json
import select
import threading
import time
import unittest
from concurrent.futures import CancelledError, ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from intext.http_client import CancellationToken, PooledHttpClient
from intext.translate import TranslationError


class LocalApi(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self):
        super().__init__(('127.0.0.1', 0), Handler)
        self.lock = threading.Lock()
        self.calls = []
        self.active = self.peak = 0
        self.two_active = threading.Event()
        self.three_active = threading.Event()
        self.release = threading.Event()
        self.holding = threading.Event()
        self.disconnected = threading.Event()

    @property
    def url(self):
        return f'http://127.0.0.1:{self.server_port}'


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        server = self.server
        with server.lock:
            server.calls.append((self.path, self.client_address, body))
            server.active += 1
            server.peak = max(server.peak, server.active)
            if server.active >= 2:
                server.two_active.set()
            if server.active >= 3:
                server.three_active.set()
        try:
            hold = self.path == '/hold' or (self.path == '/cancel-once' and len(server.calls) == 1)
            if hold:
                self.send_response(200)
                self.send_header('Content-Length', '1000')
                self.end_headers()
                self.wfile.write(b'{')
                self.wfile.flush()
                server.holding.set()
                if select.select([self.connection], [], [], 3)[0] and self.connection.recv(1) == b'':
                    server.disconnected.set()
                self.close_connection = True
                return
            if self.path == '/gate':
                server.release.wait(3)
            if self.path == '/drop':
                self.close_connection = True
                return
            if self.path == '/redirect':
                self.send_response(307)
                self.send_header('Location', '/echo')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            raw = json.dumps({'value': body.get('value'), 'choices': [{'message': {'content': '译文'}}]}).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # Cancelling before the peer has consumed the partial response
            # can produce TCP reset rather than a graceful EOF. Both close
            # the request; don't mistake reset for a still-open socket.
            server.disconnected.set()
        finally:
            with server.lock:
                server.active -= 1


class HttpClientTests(unittest.TestCase):
    def setUp(self):
        self.server = LocalApi()
        self.worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.worker.start()
        self.client = PooledHttpClient(trust_env=False)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.server.release.set()
        self.client.close()
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(3)

    def test_sequential_requests_reuse_one_connection_and_preserve_unicode(self):
        for value in ['你好', 'second', 'third']:
            response = self.client.post_json(self.server.url + '/echo', {}, {'value': value}, 3)
            self.assertEqual(response['value'], value)
        self.assertEqual(len({peer for _, peer, _ in self.server.calls}), 1)

    def test_running_cancel_closes_socket_and_next_request_starts_promptly(self):
        token = CancellationToken()
        with ThreadPoolExecutor(max_workers=1) as workers:
            pending = workers.submit(self.client.post_json, self.server.url + '/hold', {}, {}, 3, cancellation=token)
            self.assertTrue(self.server.holding.wait(2))
            start = time.monotonic()
            token.cancel()
            with self.assertRaises(CancelledError):
                pending.result(timeout=1)
            self.assertTrue(self.server.disconnected.wait(1), 'server did not observe socket closure')
            response = self.client.post_json(self.server.url + '/echo', {}, {'value': 'new'}, 2)
            self.assertEqual(response['value'], 'new')
            self.assertLess(time.monotonic() - start, 1)

    def test_requests_have_a_global_concurrency_limit(self):
        barrier = threading.Barrier(7)
        def send(value):
            barrier.wait(timeout=3)
            return self.client.post_json(self.server.url + '/gate', {}, {'value': value}, 3)
        with ThreadPoolExecutor(max_workers=6) as workers:
            pending = [workers.submit(send, i) for i in range(6)]
            barrier.wait(timeout=3)
            try:
                self.assertTrue(self.server.two_active.wait(2))
                self.assertFalse(self.server.three_active.wait(.1))
            finally:
                self.server.release.set()
            self.assertEqual([p.result(timeout=3)['value'] for p in pending], list(range(6)))
        self.assertLessEqual(self.server.peak, 2)

    def test_queued_cancel_never_reaches_server(self):
        client = PooledHttpClient(max_concurrency=1, trust_env=False)
        self.addCleanup(client.close)
        token = CancellationToken()
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(client.post_json, self.server.url + '/gate', {}, {'value': 1}, 3)
            # The single active request holds the pool slot until released.
            end = time.monotonic() + 2
            while not self.server.calls and time.monotonic() < end:
                time.sleep(.005)
            self.assertTrue(self.server.calls)
            second = workers.submit(client.post_json, self.server.url + '/echo', {}, {'value': 2}, 3, cancellation=token)
            token.cancel()
            try:
                with self.assertRaises(CancelledError):
                    second.result(timeout=1)
            finally:
                self.server.release.set()
            first.result(timeout=2)
        self.assertEqual([path for path, _, _ in self.server.calls], ['/gate'])

    def test_total_timeout_closes_stalled_response(self):
        with self.assertRaisesRegex(TranslationError, '^请求超时$'):
            self.client.post_json(self.server.url + '/hold', {}, {}, .2)
        self.assertTrue(self.server.disconnected.wait(1))

    def test_post_is_not_automatically_retried_after_disconnect(self):
        with self.assertRaisesRegex(TranslationError, '无法连接模型服务'):
            self.client.post_json(self.server.url + '/drop', {}, {}, 2)
        self.assertEqual([path for path, _, _ in self.server.calls], ['/drop'])
        self.assertEqual(self.client.post_json(self.server.url + '/echo', {}, {'value': 'retry'}, 2)['value'], 'retry')

    def test_redirect_preserves_post_body(self):
        self.assertEqual(self.client.post_json(self.server.url + '/redirect', {}, {'value': 'redirect'}, 2)['value'], 'redirect')
        self.assertEqual([body for _, _, body in self.server.calls], [{'value': 'redirect'}] * 2)

    def test_redirect_cannot_resend_body_outside_origin(self):
        import httpx

        for status in (307, 308):
            for target in ('//other.test/echo', 'http://model.test/echo', 'https://model.test:8443/echo'):
                with self.subTest(status=status, target=target):
                    requests = []

                    def redirect(request):
                        requests.append(str(request.url))
                        return httpx.Response(status, headers={'Location': target})

                    client = PooledHttpClient(transport=httpx.MockTransport(redirect), trust_env=False)
                    try:
                        with self.assertRaisesRegex(TranslationError, '重定向到其他地址'):
                            client.post_json('https://model.test/translate', {}, {'value': 'original text'}, 2)
                    finally:
                        client.close()
                    self.assertEqual(requests, ['https://model.test/translate'])

    def test_close_cancels_inflight_request_and_stops_io_thread(self):
        with ThreadPoolExecutor(max_workers=1) as workers:
            pending = workers.submit(self.client.post_json, self.server.url + '/hold', {}, {}, 3)
            self.assertTrue(self.server.holding.wait(2))
            self.client.close()
            with self.assertRaises(CancelledError):
                pending.result(timeout=1)
        self.assertFalse(self.client._thread.is_alive())
        self.assertTrue(self.server.disconnected.wait(1))
        with self.assertRaises(CancelledError):
            self.client.post_json(self.server.url + '/echo', {}, {}, 1)

    def test_unused_client_does_not_start_a_thread(self):
        unused = PooledHttpClient()
        self.assertIsNone(unused._thread)
        unused.close()

    def test_app_new_generation_cancels_old_same_key_and_only_caches_current_result(self):
        import os
        import tempfile
        from unittest.mock import patch
        from intext.app import App
        from intext.config import Settings

        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'APPDATA': folder}):
            app = App(Settings(model='fixture', endpoint=self.server.url + '/cancel-once'))
            app._http.close()
            app._http = self.client
            states = []
            app._push = lambda state, **_: states.append(state)
            try:
                with ThreadPoolExecutor(max_workers=2) as workers, patch('intext.app.log_error') as log:
                    old = workers.submit(app._finish, 'same text', 0)
                    self.assertTrue(self.server.holding.wait(2),
                        f'worker_done={old.done()}, states={states}, errors={log.call_args_list}')
                    generation = app._next_generation()
                    new = workers.submit(app._finish, 'same text', generation)
                    old.result(timeout=1)
                    new.result(timeout=2)
                    log.assert_not_called()
                self.assertTrue(self.server.disconnected.wait(1))
                self.assertEqual(len(self.server.calls), 2)
                self.assertEqual([(s['seq'], s['result']) for s in states], [(generation, '译文')])
                self.assertEqual(app.cache._pending, {})
                self.assertEqual(app._cached('same text').text, '译文')
            finally:
                app.cache.disk.close()

    def test_total_deadline_also_applies_while_waiting_for_a_pool_slot(self):
        client = PooledHttpClient(max_concurrency=1, trust_env=False)
        self.addCleanup(client.close)
        with ThreadPoolExecutor(max_workers=1) as workers:
            first = workers.submit(client.post_json, self.server.url + '/gate', {}, {}, 3)
            end = time.monotonic() + 2
            while not self.server.calls and time.monotonic() < end:
                time.sleep(.005)
            self.assertTrue(self.server.calls)
            try:
                with self.assertRaisesRegex(TranslationError, '^请求超时$'):
                    client.post_json(self.server.url + '/echo', {}, {}, .05)
            finally:
                self.server.release.set()
            first.result(timeout=2)
        self.assertEqual([path for path, _, _ in self.server.calls], ['/gate'])

    def test_repeated_identical_selection_joins_request_instead_of_cancelling_it(self):
        import os
        import tempfile
        from concurrent.futures import Future
        from unittest.mock import patch
        from intext.app import App
        from intext.config import Settings

        joined = threading.Event()
        completed = threading.Event()
        threads = []
        class Pending(Future):
            def result(self, timeout=None):
                joined.set()
                return super().result(timeout=3)

        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'APPDATA': folder}):
            app = App(Settings(model='fixture', endpoint=self.server.url + '/gate'))
            app._http.close()
            app._http = self.client
            states = []
            app._push = lambda state, **_: states.append(state)
            finish = app._finish
            def track(*args, **kwargs):
                threads.append(threading.current_thread())
                try:
                    finish(*args, **kwargs)
                finally:
                    completed.set()
            app._finish = track
            try:
                with patch('intext.cache.Future', Pending):
                    self.assertTrue(app._capture(lambda: 'same text'))
                    end = time.monotonic() + 2
                    while not self.server.calls and time.monotonic() < end:
                        time.sleep(.005)
                    self.assertTrue(self.server.calls)
                    self.assertTrue(app._capture(lambda: 'same text'))
                    self.assertTrue(joined.wait(2), 'identical selection did not join the pending cache load')
                    obsolete_waiter = threads[-1]
                    joined.clear()
                    self.assertTrue(app._capture(lambda: 'same text'))
                    self.assertTrue(joined.wait(2))
                    obsolete_waiter.join(1)
                    self.assertFalse(obsolete_waiter.is_alive(), 'obsolete cache waiter kept a background thread alive')
                    self.server.release.set()
                    self.assertTrue(completed.wait(2))
                    for thread in threads:
                        thread.join(2)
                self.assertEqual(len(self.server.calls), 1)
                self.assertEqual([s['seq'] for s in states if s.get('result')], [app._gen])
            finally:
                self.server.release.set()
                for thread in threads:
                    thread.join(2)
                app.cache.disk.close()


class ProxyAndLimitsTests(unittest.TestCase):
    def test_windows_proxy_server_parsing_handles_single_multi_trailing_and_socks(self):
        from intext.http_client import _parse_proxy_server

        self.assertEqual(
            _parse_proxy_server('127.0.0.1:7890'),
            {'http': 'http://127.0.0.1:7890', 'https': 'http://127.0.0.1:7890'},
        )
        self.assertEqual(
            _parse_proxy_server('http=127.0.0.1:7890;https=127.0.0.1:7891;'),
            {'http': 'http://127.0.0.1:7890', 'https': 'http://127.0.0.1:7891'},
        )
        self.assertEqual(
            _parse_proxy_server('socks=127.0.0.1:10808;'),
            {'socks': 'socks5://127.0.0.1:10808', 'http': 'socks5://127.0.0.1:10808', 'https': 'socks5://127.0.0.1:10808'},
        )
        self.assertEqual(_parse_proxy_server('   '), {})

    def test_host_matches_bypass_supports_windows_override_and_no_proxy_rules(self):
        from intext.http_client import _host_matches_bypass

        rules = ['localhost', '127.*', '192.168.*', '172.16.0.0/12', '*zhihu.com', '*.local', '<local>', 'api.internal:8080']
        self.assertTrue(_host_matches_bypass('localhost', 11434, rules))
        self.assertTrue(_host_matches_bypass('127.0.0.1', 1234, rules))
        self.assertTrue(_host_matches_bypass('192.168.1.25', 8080, rules))
        self.assertTrue(_host_matches_bypass('172.20.10.1', 443, rules))
        self.assertTrue(_host_matches_bypass('www.zhihu.com', 443, rules))
        self.assertTrue(_host_matches_bypass('printer.local', 80, rules))
        self.assertTrue(_host_matches_bypass('local', 80, rules))
        self.assertTrue(_host_matches_bypass('intranet', 80, rules))
        self.assertTrue(_host_matches_bypass('api.internal', 8080, rules))
        self.assertFalse(_host_matches_bypass('api.internal', 9090, rules))
        self.assertFalse(_host_matches_bypass('api.openai.com', 443, rules))
        self.assertFalse(_host_matches_bypass('8.8.8.8', 443, rules))

    def test_socks_fallback_prefers_http_proxy_when_socksio_unavailable(self):
        import os
        from unittest.mock import patch
        from intext.http_client import _resolve_proxy_for_url

        env = {'HTTP_PROXY': 'http://127.0.0.1:7890', 'HTTPS_PROXY': 'http://127.0.0.1:7890', 'ALL_PROXY': 'socks5://127.0.0.1:10808'}
        with patch.dict(os.environ, env, clear=True), patch('intext.http_client._socks_available', return_value=False):
            self.assertEqual(_resolve_proxy_for_url('https://api.openai.com/v1/chat/completions'), 'http://127.0.0.1:7890')
        with patch.dict(os.environ, {'ALL_PROXY': 'socks5://127.0.0.1:10808'}, clear=True), \
             patch('intext.http_client._socks_available', return_value=False):
            self.assertEqual(_resolve_proxy_for_url('https://api.openai.com/v1/chat/completions'), 'socks5://127.0.0.1:10808')

    def test_winhttp_pac_proxy_string_parsing(self):
        from intext.http_client import _parse_winhttp_proxy_string

        self.assertEqual(_parse_winhttp_proxy_string('PROXY 127.0.0.1:7890; DIRECT'), 'http://127.0.0.1:7890')
        self.assertEqual(_parse_winhttp_proxy_string('HTTPS proxy.example.com:8443'), 'https://proxy.example.com:8443')
        self.assertEqual(_parse_winhttp_proxy_string('SOCKS 127.0.0.1:10808'), 'socks5://127.0.0.1:10808')
        self.assertIsNone(_parse_winhttp_proxy_string('DIRECT'))
        self.assertIsNone(_parse_winhttp_proxy_string(''))

    def test_dynamic_proxy_switching_uses_new_proxy_without_restart(self):
        from unittest.mock import patch

        server = LocalApi()
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        worker.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), worker.join(3)))

        proxy_calls = []

        class ProxyHandler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def log_message(self, *_):
                pass
            def do_POST(self):
                length = int(self.headers.get('Content-Length', 0))
                self.rfile.read(length)
                proxy_calls.append(self.server.server_port)
                raw = json.dumps({'via': self.server.server_port, 'choices': [{'message': {'content': 'proxied'}}]}).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        p1 = ThreadingHTTPServer(('127.0.0.1', 0), ProxyHandler)
        p2 = ThreadingHTTPServer(('127.0.0.1', 0), ProxyHandler)
        t1 = threading.Thread(target=p1.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        t2 = threading.Thread(target=p2.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        t1.start(); t2.start()
        self.addCleanup(lambda: (p1.shutdown(), p1.server_close(), t1.join(3), p2.shutdown(), p2.server_close(), t2.join(3)))

        active_proxy = [None]
        client = PooledHttpClient(trust_env=True)
        self.addCleanup(client.close)

        def fake_resolve(_url):
            return True, active_proxy[0], None, False

        with patch('intext.http_client._resolve_static_proxy_for_url', side_effect=fake_resolve):
            r_direct = client.post_json(server.url + '/echo', {}, {'value': 'd'}, 3)
            self.assertEqual(r_direct['value'], 'd')
            active_proxy[0] = f'http://127.0.0.1:{p1.server_port}'
            r_p1 = client.post_json('http://model.invalid/v1/chat/completions', {}, {'value': '1'}, 3)
            self.assertEqual(r_p1['via'], p1.server_port)
            active_proxy[0] = f'http://127.0.0.1:{p2.server_port}'
            r_p2 = client.post_json('http://model.invalid/v1/chat/completions', {}, {'value': '2'}, 3)
            self.assertEqual(r_p2['via'], p2.server_port)
            active_proxy[0] = None
            r_direct2 = client.post_json(server.url + '/echo', {}, {'value': 'd2'}, 3)
            self.assertEqual(r_direct2['value'], 'd2')
        self.assertEqual(proxy_calls, [p1.server_port, p2.server_port])
        self.assertIn(None, client._clients)
        self.assertNotIn(f'http://127.0.0.1:{p1.server_port}', client._clients)

    def test_oversized_response_is_rejected(self):
        import httpx
        from intext.http_client import MAX_RESPONSE_BYTES

        class HugeStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                chunk = b'a' * (1024 * 1024)
                for _ in range((MAX_RESPONSE_BYTES // len(chunk)) + 2):
                    yield chunk

        client = PooledHttpClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=HugeStream())), trust_env=False)
        self.addCleanup(client.close)
        with self.assertRaisesRegex(TranslationError, '模型返回内容过大'):
            client.post_json('https://example.test', {}, {}, 3)

    def test_proxy_and_ssl_errors_have_actionable_messages(self):
        import ssl
        import httpx

        proxy_client = PooledHttpClient(
            transport=httpx.MockTransport(lambda req: (_ for _ in ()).throw(httpx.ProxyError('boom', request=req))),
            trust_env=False,
        )
        self.addCleanup(proxy_client.close)
        with self.assertRaisesRegex(TranslationError, '无法连接代理服务器'):
            proxy_client.post_json('https://example.test', {}, {}, 2)

        def raise_ssl(req):
            cause = ssl.SSLCertVerificationError('cert failed')
            err = httpx.ConnectError('tls failed', request=req)
            err.__cause__ = cause
            raise err

        ssl_client = PooledHttpClient(transport=httpx.MockTransport(raise_ssl), trust_env=False)
        self.addCleanup(ssl_client.close)
        with self.assertRaisesRegex(TranslationError, 'TLS 证书验证失败'):
            ssl_client.post_json('https://example.test', {}, {}, 2)
