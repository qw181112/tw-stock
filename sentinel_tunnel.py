#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meridian 子午線｜免費 Cloudflare Quick Tunnel 封裝原型（sentinel_tunnel.py）
- 100% Python 標準庫，封裝免費 cloudflared Quick Tunnel（免買網域、免綁卡）
- 預設轉發本機 http://127.0.0.1:8765，從 stderr/stdout 正則擷取 *.trycloudflare.com 網址
- 提供啟動、查狀態、優雅關閉與「未安裝 cloudflared 時的友善提示」
"""

import collections
import os
import re
import shutil
import subprocess
import sys
import threading
import time

DEFAULT_LOCAL_URL = "http://127.0.0.1:8765"
TRYCLOUDFLARE_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)

INSTALL_HINT = (
    "尚未偵測到 cloudflared。請於 PowerShell 執行："
    "winget install Cloudflare.cloudflared"
    "（100% 免費、免買網域、免綁卡），安裝後重開終端機即可啟用遠端通道。"
)

WINDOWS_COMMON_PATHS = (
    r"C:\Program Files\cloudflared\cloudflared.exe",
    r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
)


def extract_tunnel_url(text):
    """從 cloudflared 輸出文字中正則擷取 https://<id>.trycloudflare.com 網址。"""
    if not text:
        return None
    match = TRYCLOUDFLARE_URL_RE.search(str(text))
    if not match:
        return None
    return match.group(0).lower()


def find_cloudflared(executable=None):
    """尋找本機 cloudflared 執行檔；找不到時回傳 None。"""
    if executable:
        if os.path.isfile(executable):
            return executable
        found_custom = shutil.which(executable)
        if found_custom:
            return found_custom
        return None

    found = shutil.which("cloudflared")
    if found:
        return found

    if sys.platform.startswith("win"):
        for candidate in WINDOWS_COMMON_PATHS:
            if os.path.isfile(candidate):
                return candidate
    return None


def build_tunnel_command(local_url=DEFAULT_LOCAL_URL, executable="cloudflared"):
    """組裝免費 Quick Tunnel 啟動命令列。"""
    return [
        str(executable),
        "tunnel",
        "--url",
        str(local_url),
        "--no-autoupdate",
    ]


class QuickTunnelManager:
    """管理單一 cloudflared Quick Tunnel 子程序的啟動、狀態查詢與優雅關閉。"""

    def __init__(
        self,
        local_url=DEFAULT_LOCAL_URL,
        executable=None,
        popen_factory=None,
        max_log_lines=60,
    ):
        self.local_url = str(local_url or DEFAULT_LOCAL_URL)
        self.executable = executable
        self._popen_factory = popen_factory or subprocess.Popen
        self._has_custom_factory = popen_factory is not None

        self._lock = threading.Lock()
        self._proc = None
        self._reader_thread = None
        self._url_ready = threading.Event()
        self._url = None
        self._error = None
        self._installed = True
        self._started_at = None
        self._logs = collections.deque(maxlen=max(10, int(max_log_lines)))

    def _is_proc_alive(self, proc):
        return proc is not None and proc.poll() is None

    def _reader_loop(self, proc):
        stream = getattr(proc, "stdout", None)
        if stream is None:
            return
        try:
            for raw_line in stream:
                line = str(raw_line).rstrip("\r\n")
                if not line:
                    continue
                found = extract_tunnel_url(line)
                with self._lock:
                    self._logs.append(line)
                    if found and not self._url:
                        self._url = found
                        self._url_ready.set()
        except Exception as exc:
            with self._lock:
                if not self._error:
                    self._error = f"讀取 cloudflared 輸出發生異常：{exc}"
        finally:
            self._url_ready.set()

    def start(self, timeout=20.0):
        """
        啟動免費 Quick Tunnel 並等待公開網址就緒。
        若未安裝 cloudflared，不拋例外，改回傳含友善提示的狀態字典。
        """
        with self._lock:
            if self._is_proc_alive(self._proc):
                return self._snapshot_locked()

        exe_path = self.executable if self._has_custom_factory else find_cloudflared(self.executable)
        if not exe_path:
            if self._has_custom_factory:
                exe_path = "cloudflared"
            else:
                with self._lock:
                    self._installed = False
                    self._url = None
                    self._error = INSTALL_HINT
                    return self._snapshot_locked()

        cmd = build_tunnel_command(self.local_url, executable=exe_path)
        popen_kwargs = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "stdin": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if sys.platform.startswith("win") and hasattr(subprocess, "CREATE_NO_WINDOW"):
            popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        with self._lock:
            self._installed = True
            self._url = None
            self._error = None
            self._logs.clear()
            self._url_ready.clear()

        try:
            proc = self._popen_factory(cmd, **popen_kwargs)
        except FileNotFoundError:
            with self._lock:
                self._installed = False
                self._error = INSTALL_HINT
                return self._snapshot_locked()
        except OSError as exc:
            with self._lock:
                self._error = f"無法啟動 cloudflared：{exc}"
                return self._snapshot_locked()

        with self._lock:
            self._proc = proc
            self._started_at = time.time()

        reader = threading.Thread(target=self._reader_loop, args=(proc,), daemon=True)
        with self._lock:
            self._reader_thread = reader
        reader.start()

        self._url_ready.wait(timeout=max(0.1, float(timeout)))

        with self._lock:
            if not self._url:
                if not self._is_proc_alive(self._proc):
                    code = self._proc.poll() if self._proc is not None else None
                    self._error = f"cloudflared 啟動後提前結束（exit code={code}），請檢查網路或日誌。"
                else:
                    self._error = f"等待 {timeout:.1f} 秒仍未取得 trycloudflare.com 網址，可稍後查詢 status() 或重試。"
            return self._snapshot_locked()

    def _snapshot_locked(self):
        alive = self._is_proc_alive(self._proc)
        pid = getattr(self._proc, "pid", None) if alive else None
        return {
            "ok": bool(alive and self._url),
            "installed": self._installed,
            "running": alive,
            "url": self._url,
            "local_url": self.local_url,
            "pid": pid,
            "error": self._error,
            "started_at": self._started_at,
            "recent_logs": list(self._logs),
        }

    def status(self):
        """執行緒安全查詢目前 Tunnel 運行狀態、公開網址與診斷資訊。"""
        with self._lock:
            return self._snapshot_locked()

    def stop(self, timeout=5.0):
        """優雅關閉 cloudflared 子程序（先 terminate，逾時才 kill），防止殘留程序。"""
        with self._lock:
            proc = self._proc
            reader = self._reader_thread

        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=max(0.5, float(timeout)))
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            except Exception:
                pass

        if proc is not None:
            stream = getattr(proc, "stdout", None)
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

        if reader is not None and reader.is_alive():
            reader.join(timeout=1.0)

        with self._lock:
            self._proc = None
            self._reader_thread = None
            self._url = None
            self._started_at = None
            return self._snapshot_locked()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        return False
