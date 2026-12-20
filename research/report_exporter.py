"""Meridian 子午線 · 研究報告自動打包器與 Colab 自動斷線工具（純標準庫）。

用途：
1. 統一將回測產出的 Markdown 表格與 matplotlib 圖表（.png）彙整為單一 `report_summary.md` 與 `.zip` 報告包。
2. 支援本機輸出至 `research/outputs/`（同步更新 `LATEST_REPORT.md`，方便開發端與分析師直接讀檔免截圖）。
3. 支援 Google Colab 一鍵下載 `.zip`（或可選改存 Google Drive）後自動呼叫 `runtime.unassign()` 釋放連線，避免忘記中斷浪費額度。
"""

from __future__ import annotations

import base64
import datetime as dt
import html
import os
import re
import shutil
import time
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

INLINE_DOWNLOAD_MAX_BYTES = 15 * 1024 * 1024  # 15 MB 以下直接內嵌 Base64 下載，斷線後仍可點按鈕重下


def _safe_slug(text: str, default: str = "report") -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_\-]+", "_", str(text or "").strip()).strip("_")
    return cleaned or default


def _taipei_now_str() -> Tuple[str, str]:
    """回傳 (人類可讀時間字串, 檔名用時間戳 YYYYMMDD_HHMM)。"""
    tz = dt.timezone(dt.timedelta(hours=8))
    now = dt.datetime.now(tz)
    return now.strftime("%Y-%m-%d %H:%M:%S (UTC+8)"), now.strftime("%Y%m%d_%H%M")


class ReportBundle:
    """收集單次或跨章節研究執行的 Markdown 報表與圖表，並一鍵匯出為資料夾與 ZIP。"""

    def __init__(
        self,
        run_name: str,
        output_dir: str,
        title: str = "Meridian 子午線 · 研究回測報告",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.run_name = _safe_slug(run_name, default="meridian_run")
        self.output_dir = os.path.abspath(output_dir)
        self.charts_dir = os.path.join(self.output_dir, "charts")
        self.title = title
        self.metadata: Dict[str, Any] = dict(metadata or {})
        self.created_at, self.stamp = _taipei_now_str()
        self.sections: List[Tuple[str, str]] = []
        self.charts: List[Tuple[str, str]] = []
        os.makedirs(self.output_dir, exist_ok=True)
        os.makedirs(self.charts_dir, exist_ok=True)

    def add_section(self, heading: str, markdown_body: str) -> None:
        """新增一段 Markdown 報告區塊（例如單一章節的完整 PK 表格與附錄）。"""
        body = str(markdown_body or "").strip()
        if not body:
            return
        self.sections.append((str(heading or "研究結果").strip(), body))

    def save_figure(
        self,
        fig: Any,
        filename: str,
        caption: str = "",
        dpi: int = 150,
    ) -> Optional[str]:
        """將 matplotlib Figure 存成高解析 PNG 並登錄至報告目錄。"""
        if fig is None:
            return None
        base = _safe_slug(os.path.splitext(filename)[0], default=f"chart_{len(self.charts) + 1}")
        png_name = f"{base}.png"
        abs_path = os.path.join(self.charts_dir, png_name)
        fig.savefig(abs_path, dpi=dpi, bbox_inches="tight")
        rel_path = f"charts/{png_name}"
        self.charts.append((caption.strip() or base, rel_path))
        return abs_path

    def render_markdown(self) -> str:
        """組裝完整的單一 Markdown 報告全文。"""
        lines: List[str] = [
            f"# {self.title}",
            "",
            f"- **產生時間**：{self.created_at}",
            f"- **任務代號**：`{self.run_name}`",
            f"- **輸出目錄**：`{os.path.basename(self.output_dir)}`",
        ]
        for k, v in self.metadata.items():
            lines.append(f"- **{k}**：{v}")
        lines.append("")

        if self.charts:
            lines.append("## 圖表索引（PNG）")
            lines.append("")
            for idx, (cap, rel_path) in enumerate(self.charts, 1):
                lines.append(f"{idx}. **{cap}**：`{rel_path}`")
            lines.append("")

        if not self.sections:
            lines.append("> 本次執行尚未登錄任何文字報表區塊。")
            lines.append("")
        else:
            for heading, body in self.sections:
                lines.append("---")
                lines.append("")
                lines.append(f"## {heading}")
                lines.append("")
                lines.append(body)
                lines.append("")

        return "\n".join(lines).rstrip() + "\n"

    def write_markdown(self, latest_copy_path: Optional[str] = None) -> str:
        """寫出 `report_summary.md`，並可選同步更新一份固定路徑捷徑（如 LATEST_REPORT.md）。"""
        md_text = self.render_markdown()
        md_path = os.path.join(self.output_dir, "report_summary.md")
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(md_text)

        if latest_copy_path:
            latest_abs = os.path.abspath(latest_copy_path)
            os.makedirs(os.path.dirname(latest_abs), exist_ok=True)
            rel_dir = os.path.relpath(self.output_dir, os.path.dirname(latest_abs)).replace("\\", "/")
            header = (
                f"> 最新報告捷徑（原始目錄：`{rel_dir}/`，圖表位於 `{rel_dir}/charts/`）\n\n"
            )
            with open(latest_abs, "w", encoding="utf-8") as f:
                f.write(header + md_text)

        return md_path

    def build_zip(self, zip_path: Optional[str] = None) -> str:
        """將 `report_summary.md` 與所有 `charts/*.png` 打包成單一 ZIP 檔。"""
        md_path = os.path.join(self.output_dir, "report_summary.md")
        if not os.path.exists(md_path):
            self.write_markdown()

        if not zip_path:
            zip_name = f"meridian_report_{self.run_name}_{self.stamp}.zip"
            zip_path = os.path.join(self.output_dir, zip_name)
        zip_abs = os.path.abspath(zip_path)
        os.makedirs(os.path.dirname(zip_abs), exist_ok=True)

        with zipfile.ZipFile(zip_abs, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(md_path, arcname="report_summary.md")
            for _, rel_path in self.charts:
                abs_chart = os.path.join(self.output_dir, rel_path.replace("/", os.sep))
                if os.path.exists(abs_chart):
                    zf.write(abs_chart, arcname=rel_path)

        return zip_abs


def create_timestamped_bundle(
    base_dir: str,
    run_name: str,
    title: str = "Meridian 子午線 · 研究回測報告",
    metadata: Optional[Dict[str, Any]] = None,
) -> ReportBundle:
    """在 `base_dir` 下建立帶時間戳的獨立報告資料夾並回傳 ReportBundle。"""
    _, stamp = _taipei_now_str()
    slug = _safe_slug(run_name, default="report")
    run_dir = os.path.join(base_dir, f"{stamp}_{slug}")
    return ReportBundle(run_name=slug, output_dir=run_dir, title=title, metadata=metadata)


def build_inline_zip_download_html(zip_path: str, auto_trigger: bool = True) -> str:
    """產生內嵌 Base64 ZIP 的下載按鈕 HTML（Colab 斷線後仍可從瀏覽器端直接點擊下載）。"""
    abs_path = os.path.abspath(zip_path)
    filename = os.path.basename(abs_path)
    with open(abs_path, "rb") as f:
        raw_bytes = f.read()
    size_kb = max(1, round(len(raw_bytes) / 1024.0))
    b64_data = base64.b64encode(raw_bytes).decode("ascii")
    safe_name = html.escape(filename, quote=True)
    elem_id = f"meridian_dl_{_safe_slug(os.path.splitext(filename)[0])}"
    auto_js = (
        f"<script>(function(){{try{{setTimeout(function(){{"
        f"var a=document.getElementById('{elem_id}');if(a)a.click();"
        f"}},150);}}catch(e){{}}}})();</script>"
        if auto_trigger
        else ""
    )
    return (
        '<div style="margin:10px 0;padding:12px 14px;border:1px solid #cbd5e1;'
        'border-radius:8px;background:#f8fafc;font-family:sans-serif;">'
        f'<a id="{elem_id}" href="data:application/zip;base64,{b64_data}" '
        f'download="{safe_name}" '
        'style="display:inline-block;padding:8px 16px;background:#2563eb;color:#ffffff;'
        'text-decoration:none;border-radius:6px;font-weight:600;">'
        f"📥 點此下載報告包（{safe_name} · {size_kb:,} KB）</a>"
        '<div style="margin-top:6px;font-size:12px;color:#475569;">'
        "已內嵌檔案至瀏覽器記憶體：若瀏覽器阻擋自動下載，或 Colab 隨後已斷開連線，點擊上方按鈕仍可完整下載。"
        "</div></div>"
        + auto_js
    )


def disconnect_colab_runtime(
    wait_sec: int = 5,
    _colab_runtime: Any = None,
    _sleep_fn: Optional[Callable[[float], None]] = None,
) -> bool:
    """緩衝指定秒數後呼叫 `google.colab.runtime.unassign()` 強制釋放 Colab 連線。"""
    sleep_fn = _sleep_fn or time.sleep
    runtime_mod = _colab_runtime
    if runtime_mod is None:
        try:
            from google.colab import runtime as runtime_mod  # type: ignore
        except ImportError:
            runtime_mod = None
    if runtime_mod is None or not hasattr(runtime_mod, "unassign"):
        print("[自動斷線] 非 Colab 環境（略過 runtime.unassign）。")
        return False
    if wait_sec > 0:
        print(f"[自動斷線] 緩衝 {wait_sec} 秒後釋放 Colab 執行階段...")
        sleep_fn(wait_sec)
    print("[自動斷線] 正在釋放 Colab 執行階段，避免背景白燒額度...")
    runtime_mod.unassign()
    return True


def finish_colab_run(
    bundle: ReportBundle,
    save_to_drive: bool = False,
    drive_folder: str = "/content/drive/MyDrive/Meridian_Reports",
    auto_disconnect: bool = True,
    download_wait_sec: int = 5,
    prefer_inline_download: bool = True,
    _colab_files: Any = None,
    _colab_drive: Any = None,
    _colab_runtime: Any = None,
    _colab_display: Optional[Callable[[Any], None]] = None,
    _sleep_fn: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """Colab 結尾收割：產出報告包、下載 ZIP（或存 Google Drive）並可選自動斷線釋放資源。

    預設行為（`save_to_drive=False, prefer_inline_download=True`）：
    1. 寫出 `report_summary.md` 並打包所有圖表為 `.zip`。
    2. 檔案 <= 15 MB 時優先以 Base64 內嵌至瀏覽器觸發下載並保留手動按鈕（斷線後仍可點按鈕下載）；
       超過 15 MB 或未啟用內嵌時才退回 `google.colab.files.download()`。
    3. 若 `auto_disconnect=True`，則緩衝後呼叫 `disconnect_colab_runtime()` 釋放連線
       （實務上建議搭配 Notebook 拆成「13A 下載 + 13B 斷線」兩個 Cell 最穩）。
    """
    sleep_fn = _sleep_fn or time.sleep
    md_path = bundle.write_markdown()
    zip_path = bundle.build_zip()

    result: Dict[str, Any] = {
        "md_path": md_path,
        "zip_path": zip_path,
        "drive_saved_path": None,
        "downloaded": False,
        "download_mode": "none",
        "disconnected": False,
        "sections_count": len(bundle.sections),
        "charts_count": len(bundle.charts),
    }

    if save_to_drive:
        drive_mod = _colab_drive
        if drive_mod is None:
            try:
                from google.colab import drive as drive_mod  # type: ignore
            except ImportError:
                drive_mod = None
        if drive_mod is not None and not os.path.isdir("/content/drive/MyDrive"):
            drive_mod.mount("/content/drive")

        target_dir = os.path.join(drive_folder, os.path.basename(bundle.output_dir))
        os.makedirs(target_dir, exist_ok=True)
        shutil.copy2(md_path, os.path.join(target_dir, "report_summary.md"))
        shutil.copy2(zip_path, os.path.join(target_dir, os.path.basename(zip_path)))
        if os.path.isdir(bundle.charts_dir):
            dst_charts = os.path.join(target_dir, "charts")
            os.makedirs(dst_charts, exist_ok=True)
            for fname in os.listdir(bundle.charts_dir):
                src_f = os.path.join(bundle.charts_dir, fname)
                if os.path.isfile(src_f):
                    shutil.copy2(src_f, os.path.join(dst_charts, fname))
        result["drive_saved_path"] = target_dir
        result["download_mode"] = "google_drive"
        print(f"[Meridian 報告包] 已寫入 Google Drive：{target_dir}")
        if drive_mod is not None and hasattr(drive_mod, "flush_and_unmount"):
            drive_mod.flush_and_unmount()
    else:
        zip_size = os.path.getsize(zip_path) if os.path.exists(zip_path) else 0
        used_inline = False

        if prefer_inline_download and zip_size <= INLINE_DOWNLOAD_MAX_BYTES:
            if _colab_display is not None:
                _colab_display(build_inline_zip_download_html(zip_path, auto_trigger=True))
                used_inline = True
            elif _colab_files is None:
                try:
                    import google.colab  # type: ignore  # noqa: F401
                    from IPython.display import HTML, display  # type: ignore

                    display(HTML(build_inline_zip_download_html(zip_path, auto_trigger=True)))
                    used_inline = True
                except ImportError:
                    used_inline = False

        if used_inline:
            result["downloaded"] = True
            result["download_mode"] = "inline_base64"
            print(f"[Meridian 報告包] 已內嵌至瀏覽器並觸發下載：{os.path.basename(zip_path)}")
        else:
            files_mod = _colab_files
            if files_mod is None:
                try:
                    from google.colab import files as files_mod  # type: ignore
                except ImportError:
                    files_mod = None
            if files_mod is not None:
                files_mod.download(zip_path)
                result["downloaded"] = True
                result["download_mode"] = "colab_files"
                print(f"[Meridian 報告包] 已觸發瀏覽器下載：{os.path.basename(zip_path)}")
            else:
                print(f"[Meridian 報告包] 非 Colab 環境，報告包已存於：{zip_path}")

    if auto_disconnect:
        wait_before_off = download_wait_sec if result["downloaded"] else 0
        result["disconnected"] = disconnect_colab_runtime(
            wait_sec=wait_before_off,
            _colab_runtime=_colab_runtime,
            _sleep_fn=sleep_fn,
        )

    return result
