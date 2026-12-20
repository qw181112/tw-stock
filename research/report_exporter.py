"""Meridian 子午線 · 研究報告自動打包器與 Colab 自動斷線工具（純標準庫）。

用途：
1. 統一將回測產出的 Markdown 表格與 matplotlib 圖表（.png）彙整為單一 `report_summary.md` 與 `.zip` 報告包。
2. 支援本機輸出至 `research/outputs/`（同步更新 `LATEST_REPORT.md`，方便開發端與分析師直接讀檔免截圖）。
3. 支援 Google Colab 一鍵下載 `.zip`（或可選改存 Google Drive）後自動呼叫 `runtime.unassign()` 釋放連線，避免忘記中斷浪費額度。
"""

from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import time
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple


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


def finish_colab_run(
    bundle: ReportBundle,
    save_to_drive: bool = False,
    drive_folder: str = "/content/drive/MyDrive/Meridian_Reports",
    auto_disconnect: bool = True,
    download_wait_sec: int = 15,
    _colab_files: Any = None,
    _colab_drive: Any = None,
    _colab_runtime: Any = None,
    _sleep_fn: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """Colab 結尾收割：產出報告包、下載 ZIP（或存 Google Drive）並可選自動斷線釋放資源。

    預設行為（`save_to_drive=False, auto_disconnect=True`）：
    1. 寫出 `report_summary.md` 並打包所有圖表為 `.zip`。
    2. 觸發瀏覽器下載 `.zip`，等待 `download_wait_sec` 秒確保下載完成。
    3. 呼叫 `google.colab.runtime.unassign()` 立即釋放 Colab 連線。
    """
    sleep_fn = _sleep_fn or time.sleep
    md_path = bundle.write_markdown()
    zip_path = bundle.build_zip()

    result: Dict[str, Any] = {
        "md_path": md_path,
        "zip_path": zip_path,
        "drive_saved_path": None,
        "downloaded": False,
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
        print(f"[Meridian 報告包] 已寫入 Google Drive：{target_dir}")
        if drive_mod is not None and hasattr(drive_mod, "flush_and_unmount"):
            drive_mod.flush_and_unmount()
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
            print(f"[Meridian 報告包] 已觸發瀏覽器下載：{os.path.basename(zip_path)}")
            if auto_disconnect and download_wait_sec > 0:
                print(f"[自動斷線] 等待 {download_wait_sec} 秒確保檔案下載完成後釋放連線...")
                sleep_fn(download_wait_sec)
        else:
            print(f"[Meridian 報告包] 非 Colab 環境，報告包已存於：{zip_path}")

    if auto_disconnect:
        runtime_mod = _colab_runtime
        if runtime_mod is None:
            try:
                from google.colab import runtime as runtime_mod  # type: ignore
            except ImportError:
                runtime_mod = None
        if runtime_mod is not None and hasattr(runtime_mod, "unassign"):
            print("[自動斷線] 正在釋放 Colab 執行階段，避免背景白燒額度...")
            runtime_mod.unassign()
            result["disconnected"] = True
        else:
            print("[自動斷線] 非 Colab 環境（略過 runtime.unassign）。")

    return result
