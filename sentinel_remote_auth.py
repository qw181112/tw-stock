#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meridian 子午線｜本機盤中哨兵遠端安全認證原型（sentinel_remote_auth.py）
- 100% Python 標準庫，零外部套件、零付費依賴
- 本機直連（127.0.0.1 / ::1 且無代理轉發標頭）免登入
- 任何經 Cloudflare Tunnel 連入的外部請求一律強制通關密碼驗證
- Session Cookie 採 HMAC-SHA256 簽章（v1.<ts>.<sig>），絕不存明文密碼
"""

import hashlib
import hmac
import html
import http.cookies
import json
import os
import time
import urllib.parse

COOKIE_NAME = "meridian_sentinel_sid"
DEFAULT_MAX_AGE = 12 * 3600  # 12 小時
TOKEN_FILENAME = ".cf_proxy_token"

LOCAL_IPS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
PROXY_HEADER_NAMES = (
    "cf-connecting-ip",
    "x-forwarded-for",
    "cf-ray",
    "true-client-ip",
    "x-real-ip",
    "forwarded",
)


def default_token_path():
    """回傳專案根目錄下的 .cf_proxy_token 預設路徑（相容 desktop_dev/ 與根目錄）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    if os.path.basename(here).lower() == "desktop_dev":
        root_dir = os.path.dirname(here)
    else:
        root_dir = here
    return os.path.join(root_dir, TOKEN_FILENAME)


def load_proxy_token(token_path=None, explicit_token=None):
    """載入通關密碼：優先使用 explicit_token，其次唯讀 .cf_proxy_token。"""
    if explicit_token is not None:
        cleaned = str(explicit_token).strip()
        return cleaned if cleaned else None

    path = token_path or default_token_path()
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            cleaned = f.read().strip()
        return cleaned if cleaned else None
    except OSError:
        return None


def _get_header(headers, name):
    """大小寫不敏感讀取 HTTP 標頭（相容 dict 與 http.client.HTTPMessage）。"""
    if not headers:
        return None
    target = name.lower()
    if hasattr(headers, "items"):
        for k, v in headers.items():
            if str(k).lower() == target:
                return v
    return None


def _extract_client_ip(client_addr):
    """將 BaseHTTPRequestHandler.client_address（tuple 或字串）正規化為 IP 字串。"""
    if isinstance(client_addr, (tuple, list)) and client_addr:
        return str(client_addr[0]).strip().lower()
    if isinstance(client_addr, str):
        return client_addr.strip().lower()
    return ""


def _extract_host_name(host_header):
    """從 Host 標頭去除埠號與 IPv6 括號，取得純主機名稱。"""
    if not host_header:
        return ""
    raw = str(host_header).strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        if end != -1:
            return raw[1:end]
    return raw.split(":", 1)[0].strip()


def is_local_request(headers, client_addr):
    """
    判定是否為純本機直連請求：
    1. 來源 IP 必須為 127.0.0.1 / ::1
    2. 不可攜帶任何反向代理 / Cloudflare 轉發標頭（CF-Connecting-IP、X-Forwarded-For 等）
    3. 若有 Host 標頭，其主機名也必須為 localhost / 127.0.0.1 / ::1
    """
    ip = _extract_client_ip(client_addr)
    if ip not in LOCAL_IPS:
        return False

    for hdr_name in PROXY_HEADER_NAMES:
        val = _get_header(headers, hdr_name)
        if val is not None and str(val).strip():
            return False

    host_hdr = _get_header(headers, "host")
    if host_hdr is not None and str(host_hdr).strip():
        host_name = _extract_host_name(host_hdr)
        if host_name not in LOCAL_HOSTS:
            return False

    return True


def is_https_request(headers):
    """判斷請求是否經由 HTTPS（如 Cloudflare Tunnel）轉發。"""
    proto = str(_get_header(headers, "x-forwarded-proto") or "").strip().lower()
    if proto == "https":
        return True
    visitor = str(_get_header(headers, "cf-visitor") or "").lower()
    if '"https"' in visitor:
        return True
    return False


def sign_session_value(token, issued_at=None):
    """使用 HMAC-SHA256 產生無明文密碼的 Session Cookie 值：v1.<ts>.<hmac_hex>。"""
    if not token or not str(token).strip():
        raise ValueError("token 不可為空")
    secret = str(token).strip().encode("utf-8")
    ts = int(time.time()) if issued_at is None else int(issued_at)
    payload = f"v1.{ts}"
    sig = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_value(cookie_val, token, max_age=DEFAULT_MAX_AGE, now=None):
    """驗證單一 Session Cookie 簽章與有效期限。"""
    if not cookie_val or not token:
        return False
    secret_str = str(token).strip()
    if not secret_str:
        return False

    parts = str(cookie_val).strip().split(".")
    if len(parts) != 3 or parts[0] != "v1":
        return False

    try:
        ts = int(parts[1])
    except ValueError:
        return False

    now_ts = int(time.time()) if now is None else int(now)
    if max_age is not None and (now_ts - ts) > int(max_age):
        return False
    if (ts - now_ts) > 300:
        return False

    expected = sign_session_value(secret_str, issued_at=ts)
    return hmac.compare_digest(str(cookie_val).strip(), expected)


def verify_session_cookie(headers, token, max_age=DEFAULT_MAX_AGE, now=None):
    """從 HTTP Cookie 標頭取出並驗證 meridian_sentinel_sid 簽章。"""
    if not token or not str(token).strip():
        return False
    raw_cookie = _get_header(headers, "cookie")
    if not raw_cookie:
        return False

    jar = http.cookies.SimpleCookie()
    try:
        jar.load(str(raw_cookie))
    except http.cookies.CookieError:
        return False

    morsel = jar.get(COOKIE_NAME)
    if morsel is None:
        return False
    return verify_session_value(morsel.value, token, max_age=max_age, now=now)


def verify_password(submitted_password, token):
    """使用常數時間比對驗證使用者提交的通關密碼。"""
    if not submitted_password or not token:
        return False
    sub = str(submitted_password).strip()
    tok = str(token).strip()
    if not sub or not tok:
        return False
    return hmac.compare_digest(sub.encode("utf-8"), tok.encode("utf-8"))


def build_set_cookie_header(token, max_age=DEFAULT_MAX_AGE, secure=False, issued_at=None):
    """組裝登入成功後的 Set-Cookie 標頭值（HttpOnly; SameSite=Lax; Path=/）。"""
    val = sign_session_value(token, issued_at=issued_at)
    parts = [
        f"{COOKIE_NAME}={val}",
        "HttpOnly",
        "SameSite=Lax",
        "Path=/",
        f"Max-Age={int(max_age)}",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def build_clear_cookie_header(secure=False):
    """組裝登出清除 Session Cookie 的 Set-Cookie 標頭值。"""
    parts = [
        f"{COOKIE_NAME}=",
        "HttpOnly",
        "SameSite=Lax",
        "Path=/",
        "Max-Age=0",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def is_authorized_request(headers, client_addr, token, max_age=DEFAULT_MAX_AGE, now=None):
    """整合守門函式：本機直連直接放行；外部連線必須通過簽章 Cookie 驗證。"""
    if is_local_request(headers, client_addr):
        return True
    return verify_session_cookie(headers, token, max_age=max_age, now=now)


def is_api_path(path):
    """判斷請求路徑是否屬於 API 端點（/api 或 /api/*）。"""
    clean_path = urllib.parse.urlparse(str(path or "")).path
    return clean_path == "/api" or clean_path.startswith("/api/")


def sanitize_next_path(next_path):
    """限制登入後導向路徑僅能為站內相對路徑，防止 Open Redirect。"""
    raw = str(next_path or "/").strip()
    if not raw.startswith("/") or raw.startswith("//"):
        return "/"
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme or parsed.netloc:
        return "/"
    return raw


def parse_login_body(raw_bytes, content_type=""):
    """解析 POST /login 請求內容（相容 HTML 表單與 JSON），回傳 (password, next_path)。"""
    text = raw_bytes.decode("utf-8", errors="replace") if isinstance(raw_bytes, (bytes, bytearray)) else str(raw_bytes or "")
    ctype = str(content_type or "").lower()
    if "application/json" in ctype:
        try:
            obj = json.loads(text or "{}")
            if isinstance(obj, dict):
                pwd = str(obj.get("password") or obj.get("token") or "")
                nxt = sanitize_next_path(obj.get("next") or "/")
                return pwd, nxt
        except Exception:
            return "", "/"
    qs = urllib.parse.parse_qs(text, keep_blank_values=True)
    pwd = (qs.get("password") or qs.get("token") or [""])[0]
    nxt = sanitize_next_path((qs.get("next") or ["/"])[0])
    return pwd, nxt


def build_unauthorized_json_bytes(message="未授權存取：遠端連線請先輸入通關密碼登入。"):
    """產出 401 API JSON 回應內容（UTF-8 bytes）。"""
    payload = {
        "ok": False,
        "error": "unauthorized",
        "message": message,
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def build_login_page_html(error_msg="", next_path="/", token_configured=True):
    """產出與 sentinel_dashboard.py 一致的白色極簡登入頁 HTML（支援 POST /login）。"""
    safe_next = html.escape(sanitize_next_path(next_path), quote=True)
    if not token_configured:
        err_block = (
            '<div class="alert">'
            "本機尚未設定通關密碼（找不到專案根目錄 <code>.cf_proxy_token</code>），"
            "為確保安全已暫停遠端登入。"
            "</div>"
        )
        disabled_attr = " disabled"
    elif error_msg:
        err_block = f'<div class="alert">{html.escape(str(error_msg))}</div>'
        disabled_attr = ""
    else:
        err_block = ""
        disabled_attr = ""

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Meridian · 盤中哨兵遠端登入</title>
<style>
  :root {{
    --bg: #F8FAFC;
    --card: #FFFFFF;
    --border: #E5E7EB;
    --text: #111827;
    --muted: #6B7280;
    --accent: #111827;
    --err-bg: #FEF2F2;
    --err-border: #FECACA;
    --err-text: #B91C1C;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 20px;
    background: var(--bg);
    color: var(--text);
    font-family: system-ui, -apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  .card {{
    width: 100%;
    max-width: 380px;
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 28px 24px 24px;
    box-shadow: 0 4px 16px rgba(15, 23, 42, 0.04);
  }}
  .brand {{
    display: flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 10px;
  }}
  .title {{ font-size: 17px; font-weight: 700; margin: 0; letter-spacing: -0.01em; }}
  .sub {{ font-size: 13px; color: var(--muted); margin: 0 0 20px; line-height: 1.5; }}
  .alert {{
    background: var(--err-bg);
    border: 1px solid var(--err-border);
    color: var(--err-text);
    border-radius: 10px;
    padding: 10px 12px;
    font-size: 13px;
    margin-bottom: 16px;
    line-height: 1.45;
  }}
  label {{ display: block; font-size: 12px; font-weight: 600; color: var(--text); margin-bottom: 6px; }}
  input[type="password"] {{
    width: 100%;
    padding: 10px 12px;
    border: 1px solid var(--border);
    border-radius: 10px;
    font-size: 14px;
    color: var(--text);
    background: #FFFFFF;
    outline: none;
    margin-bottom: 14px;
  }}
  input[type="password"]:focus {{ border-color: var(--accent); }}
  button {{
    width: 100%;
    padding: 10px 14px;
    border: 1px solid var(--accent);
    border-radius: 10px;
    background: var(--accent);
    color: #FFFFFF;
    font-size: 14px;
    font-weight: 600;
    cursor: pointer;
  }}
  button:hover {{ background: #1F2937; }}
  button:disabled {{ opacity: 0.45; cursor: not-allowed; }}
  .foot {{
    margin-top: 16px;
    font-size: 11px;
    color: var(--muted);
    text-align: center;
    line-height: 1.5;
  }}
</style>
</head>
<body>
  <main class="card">
    <div class="brand">
      <svg width="26" height="26" viewBox="0 0 64 64" aria-hidden="true" style="flex-shrink:0;border-radius:6px;">
        <rect width="64" height="64" rx="14" fill="#111318"/>
        <line x1="32" y1="10" x2="32" y2="54" stroke="#ffffff" stroke-opacity="0.45" stroke-width="4.2" stroke-linecap="round"/>
        <path d="M16 48V18l16 16 16-16v30" fill="none" stroke="#ffffff" stroke-width="4.6" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>
      <h1 class="title">Meridian · 盤中哨兵</h1>
    </div>
    <p class="sub">偵測到遠端連線，請輸入通關密碼以檢視本機盤中監控看板。</p>
    {err_block}
    <form method="POST" action="/login">
      <input type="hidden" name="next" value="{safe_next}" />
      <label for="password">通關密碼</label>
      <input id="password" name="password" type="password" autocomplete="current-password" placeholder="請輸入 .cf_proxy_token 密碼" required autofocus{disabled_attr} />
      <button type="submit"{disabled_attr}>驗證並進入</button>
    </form>
    <div class="foot">HMAC-SHA256 簽章 Session · 本機 127.0.0.1 直連免登入</div>
  </main>
</body>
</html>
"""
