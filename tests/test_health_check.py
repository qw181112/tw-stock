#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/test_health_check.py - 一鍵健康檢查器離線單元測試"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import health_check as hc

TZ_TW = timezone(timedelta(hours=8))


class TestHealthCheck(unittest.TestCase):
    def _build_healthy_workspace(self, root: Path) -> None:
        (root / "top100.json").write_text(
            json.dumps({"updatedAt": "2026-12-26 16:20", "strategyVersion": "v6.1"}),
            encoding="utf-8",
        )
        (root / "global_brief.json").write_text(
            json.dumps({"updatedAt": "2026-12-26 08:15"}),
            encoding="utf-8",
        )
        (root / "pick_summary.json").write_text(
            json.dumps({"latestMarketDate": "2026-12-24", "scopes": {"v61": {"daysCount": 9}}}),
            encoding="utf-8",
        )
        (root / "trade_journal.json").write_text(
            json.dumps({"positions": {"0050": {}}, "trades": [{"time": "2026-12-15 13:14"}]}),
            encoding="utf-8",
        )
        (root / ".fugle_key").write_text("DUMMY_SECRET_DO_NOT_LEAK", encoding="utf-8")
        (root / ".cf_proxy_token").write_text("DUMMY_TOKEN_DO_NOT_LEAK", encoding="utf-8")
        (root / "sentinel_state.json").write_text(json.dumps({"alerts": []}), encoding="utf-8")

        (root / "local_lab").mkdir(parents=True, exist_ok=True)
        (root / "local_lab" / "news_tags.jsonl").write_text(
            json.dumps({"date": "2026-12-26", "topic": "半導體"}) + "\n",
            encoding="utf-8",
        )
        (root / "desktop_dev" / "ai_radar").mkdir(parents=True, exist_ok=True)
        (root / "desktop_dev" / "ai_radar" / "latest_ai_radar.md").write_text(
            "# AI 雷達（2026-12-27）\n", encoding="utf-8"
        )
        (root / "desktop_dev" / "ai_shorts_mvp" / "output").mkdir(parents=True, exist_ok=True)
        (root / "desktop_dev" / "ai_shorts_mvp" / "output" / "TODAY_REVIEW.md").write_text(
            "# 今日短片把關清單（2026-12-27）\n", encoding="utf-8"
        )
        (root / "desktop_dev" / "ai_shorts_mvp" / "output" / "latest_youtube_pk_report.md").write_text(
            "- 產出時間：2026-12-26 21:45\n", encoding="utf-8"
        )

    def test_01_healthy_workspace_passes_without_leaking_secrets(self) -> None:
        now = datetime(2026, 12, 27, 12, 45, tzinfo=TZ_TW)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_healthy_workspace(root)
            res = hc.run_health_check(root, now=now)
            self.assertEqual(res["overall"], "OK")
            self.assertEqual(res["counts"]["FAIL"], 0)
            self.assertEqual(res["counts"]["WARN"], 0)
            report = hc.format_report(res)
            self.assertNotIn("DUMMY_SECRET_DO_NOT_LEAK", report)
            self.assertNotIn("DUMMY_TOKEN_DO_NOT_LEAK", report)
            self.assertIn("9/60", report)

    def test_02_corrupted_core_json_triggers_fail(self) -> None:
        now = datetime(2026, 12, 27, 12, 45, tzinfo=TZ_TW)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_healthy_workspace(root)
            (root / "top100.json").write_text("{broken json", encoding="utf-8")
            res = hc.run_health_check(root, now=now)
            self.assertEqual(res["overall"], "FAIL")
            self.assertGreaterEqual(res["counts"]["FAIL"], 1)

    def test_03_stale_data_triggers_warn(self) -> None:
        now = datetime(2026, 12, 27, 12, 45, tzinfo=TZ_TW)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_healthy_workspace(root)
            (root / "global_brief.json").write_text(
                json.dumps({"updatedAt": "2026-12-10 08:15"}),
                encoding="utf-8",
            )
            res = hc.run_health_check(root, now=now)
            self.assertEqual(res["overall"], "WARN")
            self.assertGreaterEqual(res["counts"]["WARN"], 1)

    def test_04_sentinel_dashboard_integrates_system_health_tab(self) -> None:
        import sentinel_dashboard as sd

        res = sd.load_system_health()
        self.assertTrue(res.get("available"))
        self.assertIn("overall", res)
        self.assertIn("items", res)
        self.assertIn("tab-health", sd.DASHBOARD_HTML)
        self.assertIn("renderSystemHealth", sd.DASHBOARD_HTML)

    def test_05_stale_pick_summary_behind_top100_triggers_warn(self) -> None:
        now = datetime(2026, 12, 27, 12, 45, tzinfo=TZ_TW)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_healthy_workspace(root)
            (root / "top100.json").write_text(
                json.dumps(
                    {
                        "updatedAt": "2026-12-26 16:20",
                        "strategyVersion": "v6.1",
                        "macro": {"latestMarketDate": "2026-12-26"},
                    }
                ),
                encoding="utf-8",
            )
            res = hc.run_health_check(root, now=now)
            pick_item = [it for it in res["items"] if it["name"] == "pick_summary.json"][0]
            self.assertEqual(pick_item["status"], "WARN")
            self.assertIn("落後 top100", pick_item["detail"])

    def test_06_remote_cloud_priority_and_local_fallback(self) -> None:
        now = datetime(2027, 1, 1, 11, 30, tzinfo=TZ_TW)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_healthy_workspace(root)
            # 模擬雲端已有 2026-12-31 最新封關日資料，本機還停在 12-24
            cloud_data = {
                "top100.json": {
                    "updatedAt": "2027-01-01 00:49",
                    "strategyVersion": "v6.1",
                    "macro": {"latestMarketDate": "2026-12-31"},
                },
                "global_brief.json": {"updatedAt": "2027-01-01 00:49"},
                "pick_summary.json": {
                    "latestMarketDate": "2026-12-31",
                    "scopes": {"v61": {"daysCount": 13}},
                },
            }
            res_cloud = hc.run_health_check(
                root,
                now=now,
                use_remote=True,
                remote_fetcher=lambda fn: cloud_data.get(fn),
            )
            pick_c = [it for it in res_cloud["items"] if it["name"] == "pick_summary.json"][0]
            self.assertEqual(pick_c["status"], "OK")
            self.assertIn("2026-12-31（雲端）", pick_c["detail"])
            self.assertIn("13/60", pick_c["detail"])

            # 模擬斷網（remote_fetcher 回傳 None）自動降級回本機檔
            res_fb = hc.run_health_check(
                root,
                now=datetime(2026, 12, 27, 12, 45, tzinfo=TZ_TW),
                use_remote=True,
                remote_fetcher=lambda fn: None,
            )
            pick_fb = [it for it in res_fb["items"] if it["name"] == "pick_summary.json"][0]
            self.assertEqual(pick_fb["status"], "OK")
            self.assertIn("（本機）", pick_fb["detail"])


if __name__ == "__main__":
    unittest.main()
