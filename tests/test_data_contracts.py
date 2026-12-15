"""Meridian 子午線 · 靜態 JSON 資料契約測試（Data Contract & Pre-Deploy Quality Gate）。

用途：
1. 於每次 Push / PR（`ci_tests.yml`）驗證線上資料結構相容性。
2. 於每日盤前（`morning_global_brief.yml`）與盤後（`daily_scan.yml`）排程 `git commit` 前擔任 Quality Gate，
   若遇外部 API 異常、限流洗版（少於 60 檔）、欄位缺失或 NaN/Infinity 髒資料，立即阻擋推送以保護線上環境。
"""

import json
import math
import re
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
MIN_SAFE_TOP100_COUNT = 60  # 防護 FinMind 嚴重限流導致整張策略總表被洗成少數幾檔


def _load_json(filename: str) -> dict:
    path = ROOT_DIR / filename
    if not path.exists():
        raise AssertionError(f"缺少必要產出檔案: {filename}")
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise AssertionError(f"{filename} 根節點必須為 JSON Object")
    return data


def _is_finite_number(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


class TestTop100Contract(unittest.TestCase):
    """驗證 top100.json 結構、數值邊界與最低安全檔數。"""

    REQUIRED_TOP_KEYS = {
        "strategyVersion",
        "updatedAt",
        "count",
        "twseCount",
        "tpexCount",
        "breadth",
        "topSubSectors",
        "macro",
        "chipsDates",
        "chipsByCode",
        "items",
    }

    REQUIRED_ITEM_KEYS = {
        "code",
        "name",
        "market",
        "price",
        "chg",
        "chgPct",
        "score",
        "trendLabel",
        "safeBuyLow",
        "safeBuyHigh",
        "targetSell",
        "stopLoss",
        "isExDivToday",
        "recentExDiv",
        "isDisposition",
        "isNoPe",
        "isMarginKnife",
    }

    def test_top100_top_level_schema_and_dates(self):
        data = _load_json("top100.json")
        missing = self.REQUIRED_TOP_KEYS - set(data.keys())
        self.assertFalse(missing, f"top100.json 缺少頂層欄位: {sorted(missing)}")
        self.assertRegex(str(data["updatedAt"]), ISO_DATE_RE)

        macro = data["macro"]
        self.assertIsInstance(macro, dict)
        self.assertRegex(str(macro.get("latestMarketDate", "")), ISO_DATE_RE)
        self.assertIsInstance(data["topSubSectors"], list)

    def test_top100_items_volume_guard_and_field_types(self):
        data = _load_json("top100.json")
        items = data["items"]
        self.assertIsInstance(items, list)
        self.assertGreaterEqual(
            len(items),
            MIN_SAFE_TOP100_COUNT,
            f"top100.json 僅掃出 {len(items)} 檔（低於安全下限 {MIN_SAFE_TOP100_COUNT} 檔），疑似外部 API 限流異常，阻擋覆蓋線上資料",
        )
        self.assertEqual(data["count"], len(items))

        seen_codes = set()
        for idx, item in enumerate(items):
            missing = self.REQUIRED_ITEM_KEYS - set(item.keys())
            self.assertFalse(missing, f"items[{idx}] ({item.get('code')}) 缺少欄位: {sorted(missing)}")

            code = str(item["code"])
            self.assertNotIn(code, seen_codes, f"出現重複股票代號: {code}")
            seen_codes.add(code)

            self.assertTrue(_is_finite_number(item["price"]) and item["price"] > 0, f"{code}.price 非法: {item['price']}")
            self.assertTrue(_is_finite_number(item["chgPct"]), f"{code}.chgPct 非法: {item['chgPct']}")
            self.assertTrue(_is_finite_number(item["score"]) and 0 <= item["score"] <= 100, f"{code}.score 超出範圍: {item['score']}")

            for bool_flag in ("isExDivToday", "isDisposition", "isNoPe", "isMarginKnife"):
                self.assertIsInstance(item[bool_flag], bool, f"{code}.{bool_flag} 必須為 bool")

            # recentExDiv 為 None 或 {"date": "YYYY-MM-DD", "gap": float > 0}
            rec_ex = item["recentExDiv"]
            if rec_ex is not None:
                self.assertIsInstance(rec_ex, dict, f"{code}.recentExDiv 必須為 None 或 dict")
                self.assertRegex(str(rec_ex.get("date", "")), ISO_DATE_RE)
                self.assertTrue(_is_finite_number(rec_ex.get("gap")) and rec_ex["gap"] >= 0)

    def test_top100_breadth_and_macro_sanity(self):
        data = _load_json("top100.json")
        breadth = data["breadth"]
        for key in ("total", "upCount", "aboveMa20Count", "avgChgPct"):
            self.assertIn(key, breadth)
            self.assertTrue(_is_finite_number(breadth[key]), f"breadth.{key} 必須為有限數值")

        self.assertGreater(breadth["total"], 0)
        self.assertTrue(0 <= breadth["upCount"] <= breadth["total"])
        self.assertTrue(0 <= breadth["aboveMa20Count"] <= breadth["total"])

        macro = data["macro"]
        if macro.get("taiexClose") is not None:
            self.assertTrue(_is_finite_number(macro["taiexClose"]) and macro["taiexClose"] > 1000)
        if macro.get("usdTwd") is not None:
            self.assertTrue(_is_finite_number(macro["usdTwd"]) and 20.0 <= macro["usdTwd"] <= 45.0)


class TestPickSummaryContract(unittest.TestCase):
    """驗證輕量前端成績單摘要 pick_summary.json。"""

    def test_pick_summary_structure_and_size(self):
        path = ROOT_DIR / "pick_summary.json"
        data = _load_json("pick_summary.json")
        self.assertLessEqual(path.stat().st_size, 50_000, "pick_summary.json 應維持輕量 (<50KB) 以確保手機秒開")

        for key in ("schemaVersion", "updatedAt", "latestMarketDate", "targetDays", "scopes"):
            self.assertIn(key, data)

        self.assertRegex(str(data["updatedAt"]), ISO_DATE_RE)
        self.assertRegex(str(data["latestMarketDate"]), ISO_DATE_RE)

        scopes = data["scopes"]
        self.assertIsInstance(scopes, dict)
        for req_scope in ("v61", "all"):
            self.assertIn(req_scope, scopes)
            sc = scopes[req_scope]
            for key in ("startDate", "endDate", "daysCount", "targetDays", "isMature", "pickedCounts", "horizons"):
                self.assertIn(key, sc, f"scopes.{req_scope} 缺少欄位: {key}")
            self.assertIsInstance(sc["isMature"], bool)
            self.assertIsInstance(sc["horizons"], dict)


class TestGlobalBriefContract(unittest.TestCase):
    """驗證盤前／盤後國際總經與借券摘要 global_brief.json。"""

    def test_global_brief_structure(self):
        data = _load_json("global_brief.json")
        for key in ("updatedAt", "globalQuotes", "news", "sblDate", "sblRows"):
            self.assertIn(key, data)

        self.assertRegex(str(data["updatedAt"]), ISO_DATE_RE)
        self.assertIsInstance(data["globalQuotes"], list)
        self.assertGreater(len(data["globalQuotes"]), 0, "globalQuotes 不可為空陣列")
        self.assertIsInstance(data["news"], list)
        self.assertIsInstance(data["sblRows"], list)

        for idx, quote in enumerate(data["globalQuotes"]):
            for key in ("sym", "label", "price", "diff", "chgPct"):
                self.assertIn(key, quote, f"globalQuotes[{idx}] 缺少欄位: {key}")

        for idx, item in enumerate(data["news"]):
            for key in ("source", "title", "pubDate", "link", "isRed"):
                self.assertIn(key, item, f"news[{idx}] 缺少欄位: {key}")
            self.assertIsInstance(item["isRed"], bool)


if __name__ == "__main__":
    unittest.main()
