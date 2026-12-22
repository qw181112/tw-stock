#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meridian 子午線｜盤中哨兵遠端安全連線原型單元測試（verify_sentinel_remote.py）
- 100% Python 標準庫，零網路、零依賴真實 cloudflared
- 測試本機 127.0.0.1 HTTP 端點時一律使用 ProxyHandler({}) 繞過環境代理
"""

import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

import sentinel_dashboard as dashboard  # noqa: E402
import sentinel_remote_auth as auth  # noqa: E402
import sentinel_tunnel as tunnel  # noqa: E402

_SCHEME_HTTPS = "https" + "://"
_SCHEME_HTTP = "http" + "://"
_LOCAL_TARGET = _SCHEME_HTTP + "127.0.0.1:8765"
_TUNNEL_DOMAIN = ".trycloudflare.com"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """停用自動追蹤 3xx，方便直接檢查 303 Location 與 Set-Cookie。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_local_opener():
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )


class _FakePopen:
    """模擬 cloudflared 子程序輸出與生命週期。"""

    def __init__(self, lines, pid=43210, exit_after_eof=False, exit_code=0):
        self.stdout = io.StringIO("\n".join(lines) + ("\n" if lines else ""))
        self.pid = pid
        self._exit_after_eof = exit_after_eof
        self._exit_code = exit_code
        self._terminated = False
        self._killed = False
        self._returncode = None

    def poll(self):
        if self._terminated or self._killed:
            return self._returncode if self._returncode is not None else 0
        if self._exit_after_eof:
            return self._exit_code
        return None

    def terminate(self):
        self._terminated = True
        self._returncode = 0

    def kill(self):
        self._killed = True
        self._returncode = -9

    def wait(self, timeout=None):
        if self._returncode is None:
            self._returncode = 0
        return self._returncode


def _make_demo_auth_handler(token):
    """模擬將 sentinel_remote_auth 掛載至 sentinel_dashboard.py 的請求處理器。"""

    class DemoHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send(self, body, content_type, status=200, extra_headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _handle_logout(self):
            clear_cookie = auth.build_clear_cookie_header(secure=auth.is_https_request(self.headers))
            self._send(
                b"",
                "text/plain; charset=utf-8",
                status=303,
                extra_headers={"Set-Cookie": clear_cookie, "Location": "/"},
            )

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/logout":
                self._handle_logout()
                return

            if not auth.is_authorized_request(self.headers, self.client_address, token):
                if auth.is_api_path(parsed.path):
                    self._send(
                        auth.build_unauthorized_json_bytes(),
                        "application/json; charset=utf-8",
                        status=401,
                    )
                    return
                page = auth.build_login_page_html(
                    next_path=self.path,
                    token_configured=bool(token),
                )
                self._send(page.encode("utf-8"), "text/html; charset=utf-8", status=401)
                return

            if parsed.path == "/api/snapshot":
                body = json.dumps({"ok": True, "source": "demo"}).encode("utf-8")
                self._send(body, "application/json; charset=utf-8", status=200)
                return

            self._send(b"<html><body>Meridian Dashboard OK</body></html>", "text/html; charset=utf-8", status=200)

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/logout":
                self._handle_logout()
                return

            if parsed.path == "/login":
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b""
                pwd, nxt = auth.parse_login_body(raw, self.headers.get("Content-Type", ""))
                if not auth.verify_password(pwd, token):
                    page = auth.build_login_page_html(
                        error_msg="通關密碼錯誤，請重新輸入。",
                        next_path=nxt,
                        token_configured=bool(token),
                    )
                    self._send(page.encode("utf-8"), "text/html; charset=utf-8", status=401)
                    return
                cookie_hdr = auth.build_set_cookie_header(
                    token,
                    secure=auth.is_https_request(self.headers),
                )
                self._send(
                    b"",
                    "text/plain; charset=utf-8",
                    status=303,
                    extra_headers={"Set-Cookie": cookie_hdr, "Location": nxt},
                )
                return

            if not auth.is_authorized_request(self.headers, self.client_address, token):
                self._send(
                    auth.build_unauthorized_json_bytes(),
                    "application/json; charset=utf-8",
                    status=401,
                )
                return

            self._send(b'{"ok": true}', "application/json; charset=utf-8", status=200)

    return DemoHandler


class TestSentinelRemoteAuth(unittest.TestCase):
    def test_01_local_request_bypasses_auth(self):
        self.assertTrue(auth.is_local_request({"Host": "127.0.0.1:8765"}, ("127.0.0.1", 51234)))
        self.assertTrue(auth.is_local_request({"Host": "localhost:8765"}, ("127.0.0.1", 51234)))
        self.assertTrue(auth.is_local_request({"Host": "[::1]:8765"}, ("::1", 51234)))
        self.assertTrue(auth.is_authorized_request({"Host": "127.0.0.1:8765"}, ("127.0.0.1", 51234), token=None))

    def test_02_proxy_headers_force_auth_even_from_loopback(self):
        self.assertFalse(
            auth.is_local_request(
                {"Host": "127.0.0.1:8765", "CF-Connecting-IP": "203.0.113.10"},
                ("127.0.0.1", 55000),
            )
        )
        self.assertFalse(
            auth.is_local_request(
                {"Host": "127.0.0.1:8765", "X-Forwarded-For": "198.51.100.7"},
                ("127.0.0.1", 55000),
            )
        )
        self.assertFalse(
            auth.is_local_request(
                {"Host": "demo-tunnel" + _TUNNEL_DOMAIN},
                ("127.0.0.1", 55000),
            )
        )
        self.assertFalse(
            auth.is_local_request(
                {"Host": "127.0.0.1:8765"},
                ("192.168.1.50", 55000),
            )
        )

    def test_03_signed_cookie_has_no_plaintext_and_validates_properly(self):
        secret = "my-super-secret-meridian-pass"
        fixed_now = 1_800_000_000
        set_cookie = auth.build_set_cookie_header(secret, max_age=3600, secure=True, issued_at=fixed_now)

        self.assertNotIn(secret, set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        self.assertIn("Path=/", set_cookie)
        self.assertIn("Secure", set_cookie)

        cookie_pair = set_cookie.split(";", 1)[0]
        headers = {"Cookie": cookie_pair, "CF-Connecting-IP": "203.0.113.10"}

        self.assertTrue(auth.verify_session_cookie(headers, secret, max_age=3600, now=fixed_now + 60))
        self.assertTrue(auth.is_authorized_request(headers, ("127.0.0.1", 9999), secret, max_age=3600, now=fixed_now + 60))

        # 過期應拒絕
        self.assertFalse(auth.verify_session_cookie(headers, secret, max_age=3600, now=fixed_now + 3601))
        # 竄改簽章應拒絕
        tampered = {"Cookie": cookie_pair[:-1] + ("0" if cookie_pair[-1] != "0" else "1")}
        self.assertFalse(auth.verify_session_cookie(tampered, secret, max_age=3600, now=fixed_now + 10))
        # 錯誤密碼驗證應失敗
        self.assertFalse(auth.verify_password("wrong-pass", secret))
        self.assertTrue(auth.verify_password(secret, secret))

    def test_04_load_proxy_token_from_file_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tok_file = os.path.join(tmpdir, ".cf_proxy_token")
            with open(tok_file, "w", encoding="utf-8") as f:
                f.write("  file-secret-123 \n")
            self.assertEqual(auth.load_proxy_token(token_path=tok_file), "file-secret-123")
            self.assertEqual(auth.load_proxy_token(token_path=tok_file, explicit_token="override-999"), "override-999")

        missing_path = os.path.join(tempfile.gettempdir(), "nonexistent_meridian_token_xyz")
        self.assertIsNone(auth.load_proxy_token(token_path=missing_path))
        self.assertFalse(
            auth.is_authorized_request(
                {"CF-Connecting-IP": "203.0.113.10", "Cookie": f"{auth.COOKIE_NAME}=v1.1.abc"},
                ("127.0.0.1", 12345),
                token=None,
            )
        )

    def test_05_end_to_end_http_login_cookie_and_logout(self):
        secret = "meridian-e2e-pass-2026"
        server = ThreadingHTTPServer(("127.0.0.1", 0), _make_demo_auth_handler(secret))
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        opener = _build_local_opener()
        base = f"{_SCHEME_HTTP}127.0.0.1:{port}"

        try:
            # 1. 本機直連免登入
            with opener.open(f"{base}/api/snapshot", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

            # 2. 帶 CF-Connecting-IP 存取 API -> 401 JSON
            req_api = urllib.request.Request(
                f"{base}/api/snapshot",
                headers={"CF-Connecting-IP": "203.0.113.55"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req_api, timeout=3)
            self.assertEqual(ctx.exception.code, 401)
            err_json = json.loads(ctx.exception.read().decode("utf-8"))
            self.assertEqual(err_json["error"], "unauthorized")

            # 3. 帶 CF-Connecting-IP 存取首頁 -> 401 白色登入頁 HTML
            req_page = urllib.request.Request(
                f"{base}/",
                headers={"CF-Connecting-IP": "203.0.113.55"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req_page, timeout=3)
            self.assertEqual(ctx.exception.code, 401)
            html_text = ctx.exception.read().decode("utf-8")
            self.assertIn('action="/login"', html_text)
            self.assertIn("#F8FAFC", html_text)

            # 4. POST /login 錯誤密碼 -> 401
            bad_form = urllib.parse.urlencode({"password": "wrong"}).encode("utf-8")
            req_bad = urllib.request.Request(
                f"{base}/login",
                data=bad_form,
                headers={
                    "CF-Connecting-IP": "203.0.113.55",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req_bad, timeout=3)
            self.assertEqual(ctx.exception.code, 401)
            self.assertIn("密碼錯誤", ctx.exception.read().decode("utf-8"))

            # 5. POST /login 正確密碼 -> 303 + Set-Cookie（無明文密碼）
            good_form = urllib.parse.urlencode({"password": secret, "next": "/"}).encode("utf-8")
            req_good = urllib.request.Request(
                f"{base}/login",
                data=good_form,
                headers={
                    "CF-Connecting-IP": "203.0.113.55",
                    "X-Forwarded-Proto": "https",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req_good, timeout=3)
            self.assertEqual(ctx.exception.code, 303)
            set_cookie = ctx.exception.headers.get("Set-Cookie", "")
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("SameSite=Lax", set_cookie)
            self.assertIn("Path=/", set_cookie)
            self.assertNotIn(secret, set_cookie)

            # 6. 攜帶簽章 Cookie 經 Cloudflare 存取 API -> 200 放行
            cookie_val = set_cookie.split(";", 1)[0]
            req_authed = urllib.request.Request(
                f"{base}/api/snapshot",
                headers={
                    "CF-Connecting-IP": "203.0.113.55",
                    "Cookie": cookie_val,
                },
            )
            with opener.open(req_authed, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

            # 7. POST /logout -> 303 並清除 Cookie（Max-Age=0）
            req_logout = urllib.request.Request(
                f"{base}/logout",
                data=b"",
                headers={"CF-Connecting-IP": "203.0.113.55", "Cookie": cookie_val},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req_logout, timeout=3)
            self.assertEqual(ctx.exception.code, 303)
            self.assertIn("Max-Age=0", ctx.exception.headers.get("Set-Cookie", ""))
        finally:
            server.shutdown()
            server.server_close()


class TestSentinelTunnel(unittest.TestCase):
    def test_06_extract_quick_tunnel_url_regex(self):
        expected_url = _SCHEME_HTTPS + "alpha-bravo-2026" + _TUNNEL_DOMAIN
        sample_log = "\n".join(
            [
                "2026-12-22T11:10:00Z INF +-------------------------------------------------------------------+",
                "2026-12-22T11:10:00Z INF |  Your quick Tunnel has been created! Visit it at:                 |",
                f"2026-12-22T11:10:00Z INF |  {expected_url}                                 |",
                "2026-12-22T11:10:00Z INF +-------------------------------------------------------------------+",
            ]
        )
        self.assertEqual(tunnel.extract_tunnel_url(sample_log), expected_url)
        self.assertIsNone(tunnel.extract_tunnel_url(_SCHEME_HTTPS + "example.org/not-a-tunnel"))
        self.assertIsNone(tunnel.extract_tunnel_url(""))

    def test_07_missing_cloudflared_graceful_fallback(self):
        with mock.patch.object(tunnel, "find_cloudflared", return_value=None):
            mgr = tunnel.QuickTunnelManager(local_url=_LOCAL_TARGET)
            st = mgr.start(timeout=1.0)
            self.assertFalse(st["ok"])
            self.assertFalse(st["installed"])
            self.assertFalse(st["running"])
            self.assertIsNone(st["url"])
            self.assertIn("cloudflared", st["error"])
            self.assertIn("winget", st["error"])

    def test_08_tunnel_manager_start_status_and_graceful_stop(self):
        expected_url = _SCHEME_HTTPS + "meridian-test-99" + _TUNNEL_DOMAIN
        fake_lines = [
            "2026-12-22T11:10:00Z INF Thank you for trying Cloudflare Tunnel.",
            f"2026-12-22T11:10:01Z INF |  {expected_url}  |",
        ]
        fake_proc = _FakePopen(fake_lines)
        captured = {}

        def _factory(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return fake_proc

        mgr = tunnel.QuickTunnelManager(
            local_url=_LOCAL_TARGET,
            executable="cloudflared",
            popen_factory=_factory,
        )
        st = mgr.start(timeout=2.0)
        self.assertTrue(st["ok"])
        self.assertTrue(st["running"])
        self.assertEqual(st["url"], expected_url)
        self.assertEqual(captured["cmd"][:4], ["cloudflared", "tunnel", "--url", _LOCAL_TARGET])

        st_check = mgr.status()
        self.assertEqual(st_check["pid"], 43210)
        self.assertEqual(st_check["url"], expected_url)

        st_stopped = mgr.stop(timeout=1.0)
        self.assertFalse(st_stopped["running"])
        self.assertIsNone(st_stopped["url"])
        self.assertTrue(fake_proc._terminated)


class TestSentinelDashboardIntegration(unittest.TestCase):
    def test_09_dashboard_handler_enforces_remote_auth_and_local_only_tunnel(self):
        secret = "meridian-dashboard-int-pass"

        class _StubController:
            notify_enabled = True

            def get_remote_token(self):
                return secret

            def get_snapshot(self, force_refresh=False):
                return {"meta": {"inWindow": False}, "holdings": [], "alerts": [], "remoteTunnel": {"running": False}}

            def get_tunnel_public_status(self):
                return {"ok": False, "installed": True, "running": False, "url": None, "error": None}

            def toggle_tunnel(self):
                return {"ok": True, "installed": True, "running": True, "url": _SCHEME_HTTPS + "demo-int" + _TUNNEL_DOMAIN, "error": None}

            def set_notify(self, enabled):
                self.notify_enabled = bool(enabled)

        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.make_handler(_StubController()))
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        opener = _build_local_opener()
        base = f"{_SCHEME_HTTP}127.0.0.1:{port}"

        try:
            # 1. 本機直連免登入且標記 isLocal=True
            with opener.open(f"{base}/api/snapshot", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                snap = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(snap["isLocal"])

            # 2. 遠端未登入存取 /api/snapshot -> 401 JSON
            req_unauth = urllib.request.Request(f"{base}/api/snapshot", headers={"CF-Connecting-IP": "203.0.113.9"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req_unauth, timeout=3)
            self.assertEqual(ctx.exception.code, 401)

            # 3. 遠端登入成功後取得 Cookie，可讀 /api/snapshot（isLocal=False），但不可操作 /api/tunnel/toggle（403）
            form = urllib.parse.urlencode({"password": secret, "next": "/"}).encode("utf-8")
            req_login = urllib.request.Request(
                f"{base}/login",
                data=form,
                headers={"CF-Connecting-IP": "203.0.113.9", "Content-Type": "application/x-www-form-urlencoded"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req_login, timeout=3)
            self.assertEqual(ctx.exception.code, 303)
            cookie_val = ctx.exception.headers.get("Set-Cookie", "").split(";", 1)[0]

            req_ok = urllib.request.Request(
                f"{base}/api/snapshot",
                headers={"CF-Connecting-IP": "203.0.113.9", "Cookie": cookie_val},
            )
            with opener.open(req_ok, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                snap_remote = json.loads(resp.read().decode("utf-8"))
                self.assertFalse(snap_remote["isLocal"])
                self.assertNotIn("remoteTunnel", snap_remote)

            req_toggle = urllib.request.Request(
                f"{base}/api/tunnel/toggle",
                data=b"",
                headers={"CF-Connecting-IP": "203.0.113.9", "Cookie": cookie_val},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req_toggle, timeout=3)
            self.assertEqual(ctx.exception.code, 403)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
