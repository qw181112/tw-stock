"""Meridian 子午線 · 報告打包器與 Colab 自動斷線邏輯離線單元測試。"""

import os
import tempfile
import unittest
import zipfile

from research.report_exporter import (
    ReportBundle,
    build_inline_zip_download_html,
    create_timestamped_bundle,
    disconnect_colab_runtime,
    finish_colab_run,
)
from research.run_local_report import parse_args


class _DummyFig:
    """模擬 matplotlib Figure，不依賴 matplotlib 即可驗證存圖與打包。"""

    def savefig(self, path, dpi=150, bbox_inches="tight"):
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nDUMMY_CHART")


class _MockFiles:
    def __init__(self):
        self.downloaded_paths = []

    def download(self, path):
        self.downloaded_paths.append(path)


class _MockRuntime:
    def __init__(self):
        self.unassigned = False

    def unassign(self):
        self.unassigned = True


class _MockDrive:
    def __init__(self):
        self.mounted = False
        self.flushed = False

    def mount(self, mountpoint):
        self.mounted = True

    def flush_and_unmount(self):
        self.flushed = True


class TestReportExporter(unittest.TestCase):
    def test_01_bundle_markdown_charts_zip_and_latest_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_timestamped_bundle(
                base_dir=tmp,
                run_name="phase5-etf",
                title="測試報告",
                metadata={"模式": "離線測試"},
            )
            bundle.add_section("章節 11", "| 策略 | CAGR |\n| --- | --- |\n| 70/30 | +18.0% |")
            bundle.add_section("空白區塊", "   ")
            chart_path = bundle.save_figure(_DummyFig(), "equity_curve.png", "淨值曲線")
            self.assertTrue(os.path.exists(chart_path))

            latest_path = os.path.join(tmp, "LATEST_REPORT.md")
            md_path = bundle.write_markdown(latest_copy_path=latest_path)
            zip_path = bundle.build_zip()

            self.assertTrue(os.path.exists(md_path))
            self.assertTrue(os.path.exists(latest_path))
            self.assertTrue(os.path.exists(zip_path))
            self.assertEqual(len(bundle.sections), 1)

            with open(latest_path, "r", encoding="utf-8") as f:
                latest_text = f.read()
            self.assertIn("最新報告捷徑", latest_text)
            self.assertIn("70/30", latest_text)
            self.assertIn("charts/equity_curve.png", latest_text)

            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
            self.assertIn("report_summary.md", names)
            self.assertIn("charts/equity_curve.png", names)

    def test_02_finish_colab_default_download_and_auto_disconnect(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = ReportBundle("colab_test", os.path.join(tmp, "run1"))
            bundle.add_section("測試", "內容 OK")
            bundle.save_figure(_DummyFig(), "fig1.png", "圖一")

            mock_files = _MockFiles()
            mock_runtime = _MockRuntime()
            slept = []

            res = finish_colab_run(
                bundle,
                save_to_drive=False,
                auto_disconnect=True,
                download_wait_sec=12,
                _colab_files=mock_files,
                _colab_runtime=mock_runtime,
                _sleep_fn=lambda sec: slept.append(sec),
            )
            self.assertTrue(res["downloaded"])
            self.assertTrue(res["disconnected"])
            self.assertEqual(len(mock_files.downloaded_paths), 1)
            self.assertEqual(slept, [12])
            self.assertTrue(mock_runtime.unassigned)

    def test_03_finish_colab_skip_disconnect_when_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = ReportBundle("colab_keep", os.path.join(tmp, "run2"))
            bundle.add_section("測試", "保留連線")

            mock_files = _MockFiles()
            mock_runtime = _MockRuntime()
            slept = []

            res = finish_colab_run(
                bundle,
                save_to_drive=False,
                auto_disconnect=False,
                download_wait_sec=15,
                _colab_files=mock_files,
                _colab_runtime=mock_runtime,
                _sleep_fn=lambda sec: slept.append(sec),
            )
            self.assertTrue(res["downloaded"])
            self.assertFalse(res["disconnected"])
            self.assertEqual(slept, [])
            self.assertFalse(mock_runtime.unassigned)

    def test_04_finish_colab_save_to_drive_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = ReportBundle("colab_drive", os.path.join(tmp, "run3"))
            bundle.add_section("Drive 測試", "寫入雲端硬碟")
            bundle.save_figure(_DummyFig(), "drive_fig.png", "雲端圖")

            drive_dir = os.path.join(tmp, "mock_drive")
            mock_drive = _MockDrive()
            mock_runtime = _MockRuntime()

            res = finish_colab_run(
                bundle,
                save_to_drive=True,
                drive_folder=drive_dir,
                auto_disconnect=True,
                _colab_drive=mock_drive,
                _colab_runtime=mock_runtime,
            )
            self.assertTrue(mock_drive.mounted)
            self.assertTrue(mock_drive.flushed)
            self.assertTrue(mock_runtime.unassigned)
            self.assertTrue(os.path.exists(os.path.join(res["drive_saved_path"], "report_summary.md")))
            self.assertTrue(os.path.exists(os.path.join(res["drive_saved_path"], "charts", "drive_fig.png")))

    def test_05_run_local_report_cli_arg_parsing(self):
        args_default = parse_args([])
        self.assertEqual(args_default.task, "phase5-etf")
        self.assertFalse(args_default.no_chart)
        self.assertFalse(args_default.no_zip)

        args_custom = parse_args(["--task", "all", "--no-chart", "--no-zip", "--max-stocks", "50"])
        self.assertEqual(args_custom.task, "all")
        self.assertTrue(args_custom.no_chart)
        self.assertTrue(args_custom.no_zip)
        self.assertEqual(args_custom.max_stocks, 50)

    def test_06_inline_base64_download_and_standalone_disconnect(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = ReportBundle("colab_inline", os.path.join(tmp, "run4"))
            bundle.add_section("內嵌測試", "斷線後仍可點按鈕下載")
            bundle.save_figure(_DummyFig(), "inline_fig.png", "內嵌圖")

            rendered_html = []
            res = finish_colab_run(
                bundle,
                save_to_drive=False,
                auto_disconnect=False,
                prefer_inline_download=True,
                _colab_display=lambda h: rendered_html.append(h),
            )
            self.assertTrue(res["downloaded"])
            self.assertEqual(res["download_mode"], "inline_base64")
            self.assertFalse(res["disconnected"])
            self.assertEqual(len(rendered_html), 1)
            self.assertIn("data:application/zip;base64,", rendered_html[0])
            self.assertIn("點此下載報告包", rendered_html[0])

            html_manual = build_inline_zip_download_html(res["zip_path"], auto_trigger=False)
            self.assertNotIn("<script>", html_manual)

            mock_runtime = _MockRuntime()
            slept = []
            ok = disconnect_colab_runtime(
                wait_sec=5,
                _colab_runtime=mock_runtime,
                _sleep_fn=lambda s: slept.append(s),
            )
            self.assertTrue(ok)
            self.assertEqual(slept, [5])
            self.assertTrue(mock_runtime.unassigned)


if __name__ == "__main__":
    unittest.main()
