"""Meridian 子午線 · Pick Tracker 背景 T+10 與除權息還原 MFE/MAE 單元測試。"""

import io
import json
import unittest
from unittest.mock import patch

import pick_tracker as pt


def _make_trading_dates(n: int) -> list[str]:
    return [f"2026-12-{i + 1:02d}" for i in range(n)]


class TestPickTrackerT10AndMfeMae(unittest.TestCase):
    """驗證 T+10、盤中 High/Low MFE/MAE、除權息還原防呆與舊資料向下相容。"""

    def test_legacy_history_backward_compatible_and_summary_unchanged(self):
        """舊快照無 ohlcMap / exDivEvents / evalT10 時須 100% 向下相容，且 pick_summary 結構不變。"""
        dates = _make_trading_dates(12)  # T=0 .. T=11
        days = {}
        for idx, d in enumerate(dates):
            px_stock = 100.0 + idx
            px_0050 = 100.0 + idx * 0.5
            days[d] = {
                "date": d,
                "strategyVersion": "v6.1",
                "priceMap": {"2330": px_stock, "0050": px_0050},
                "strategyA": [
                    {
                        "code": "2330",
                        "name": "台積電",
                        "price": px_stock,
                        "isEtf": False,
                        "score": 88,
                        "hasWarning": False,
                    }
                ]
                if idx == 0
                else [],
                "strategyB": [],
                "warnedHighScore": [],
            }
        history = {"schemaVersion": 1, "tradingDates": dates, "days": days}

        with patch.object(pt.os.path, "exists", return_value=False):
            updated = pt.enrich_history_t10_metrics(history)
            summary = pt.build_web_summary(history)

        self.assertEqual(updated, 1)
        eval_t10 = history["days"][dates[0]]["strategyA"][0]["evalT10"]
        # T+1 收盤=101, T+11 收盤=111 -> (111/101 - 1)*100 = +9.90%
        self.assertEqual(eval_t10["entryDate"], dates[1])
        self.assertEqual(eval_t10["exitDate"], dates[11])
        self.assertEqual(eval_t10["entryPrice"], 101.0)
        self.assertAlmostEqual(eval_t10["t10RetPct"], 9.90, places=2)
        self.assertEqual(eval_t10["intradayOhlcDays"], 0)  # 舊資料退回使用收盤價估算
        self.assertIsNotNone(eval_t10["mfePct"])
        self.assertIsNotNone(eval_t10["maePct"])

        # pick_summary 既有結構零變動
        self.assertIn("v61", summary["scopes"])
        self.assertIn("all", summary["scopes"])
        self.assertIn("h5", summary["scopes"]["v61"]["horizons"])
        self.assertIn("h10", summary["scopes"]["v61"]["horizons"])

    def test_t10_intraday_high_low_mfe_mae_window_exact(self):
        """驗證進場基準為 T+1 收盤，觀察區間嚴格為 T+2 ～ T+11 之盤中 High / Low，不混入 T+1。"""
        dates = _make_trading_dates(12)  # index 0=T, 1=T+1, 2..11=T+2..T+11
        days = {}
        for idx, d in enumerate(dates):
            close_px = 100.0
            hi_px = 101.0
            lo_px = 99.0
            if idx == 1:
                # T+1 故意放極端盤中高低，不應被計入 T+2~T+11 的 MFE/MAE
                close_px, hi_px, lo_px = 100.0, 150.0, 50.0
            elif idx == 4:
                # T+4 盤中最高 112.0 -> MFE = +12.0%
                close_px, hi_px, lo_px = 105.0, 112.0, 102.0
            elif idx == 7:
                # T+7 盤中最低 94.0 -> MAE = -6.0%
                close_px, hi_px, lo_px = 98.0, 101.0, 94.0
            elif idx == 11:
                # T+11 收盤 108.0 -> T+10 報酬 = +8.0%
                close_px, hi_px, lo_px = 108.0, 109.0, 104.0

            b_close = 100.0 if idx <= 1 else (103.0 if idx == 11 else 101.0)
            days[d] = {
                "date": d,
                "strategyVersion": "v6.1",
                "priceMap": {"2317": close_px, "0050": b_close},
                "ohlcMap": {
                    "2317": {"h": hi_px, "l": lo_px, "c": close_px},
                    "0050": {"h": b_close, "l": b_close, "c": b_close},
                },
                "strategyA": [{"code": "2317", "name": "鴻海", "price": 99.0, "score": 85}] if idx == 0 else [],
                "strategyB": [],
                "warnedHighScore": [],
            }
        history = {"schemaVersion": 1, "tradingDates": dates, "days": days}

        with patch.object(pt.os.path, "exists", return_value=False):
            pt.enrich_history_t10_metrics(history)

        ev = history["days"][dates[0]]["strategyA"][0]["evalT10"]
        self.assertEqual(ev["entryDate"], dates[1])
        self.assertEqual(ev["exitDate"], dates[11])
        self.assertAlmostEqual(ev["t10RetPct"], 8.0, places=2)
        self.assertAlmostEqual(ev["bench0050RetPct"], 3.0, places=2)
        self.assertAlmostEqual(ev["t10ExcessPct"], 5.0, places=2)
        self.assertAlmostEqual(ev["mfePct"], 12.0, places=2)
        self.assertAlmostEqual(ev["maePct"], -6.0, places=2)
        self.assertEqual(ev["exDivGapTotal"], 0.0)
        self.assertEqual(ev["intradayOhlcDays"], 10)

    def test_ex_dividend_adjustment_prevents_fake_mae_and_fixes_return(self):
        """驗證 T+2 ～ T+11 期間除息時，High / Low / Close 同步加回除息缺口，避免假 MAE。"""
        dates = _make_trading_dates(12)
        ex_div_date = dates[5]  # T+5 除息 5.0 元
        days = {}
        for idx, d in enumerate(dates):
            if idx < 5:
                # 除息前：T+1 收盤 100，T+2~T+4 在 99~102 之間
                c_px, h_px, l_px = 100.0, 102.0, 99.0
            else:
                # 除息後：參考價掉 5 元至 95；盤中最低 94（還原=99 -> MAE=-1%）、最高 98（還原=103 -> MFE=+3%）、T+11 收 97（還原=102 -> +2%）
                c_px = 97.0 if idx == 11 else 96.0
                h_px = 98.0
                l_px = 94.0

            snap = {
                "date": d,
                "strategyVersion": "v6.1",
                "priceMap": {"2603": c_px, "0050": 100.0},
                "ohlcMap": {"2603": {"h": h_px, "l": l_px, "c": c_px}},
                "strategyA": [{"code": "2603", "name": "長榮", "price": 100.0, "score": 82}] if idx == 0 else [],
                "strategyB": [],
                "warnedHighScore": [],
            }
            if idx == 5:
                snap["exDivEvents"] = {"2603": {"date": ex_div_date, "gap": 5.0}}
            days[d] = snap

        # 額外放一個 T+1 當日的舊除息事件（不應重複加回）
        days[dates[1]]["exDivEvents"] = {"2603": {"date": dates[1], "gap": 3.0}}
        history = {"schemaVersion": 1, "tradingDates": dates, "days": days}

        with patch.object(pt.os.path, "exists", return_value=False):
            pt.enrich_history_t10_metrics(history)

        ev = history["days"][dates[0]]["strategyA"][0]["evalT10"]
        self.assertEqual(ev["exDivGapTotal"], 5.0)
        self.assertEqual(ev["exitPriceAdj"], 102.0)
        self.assertAlmostEqual(ev["t10RetPct"], 2.0, places=2)
        self.assertAlmostEqual(ev["mfePct"], 3.0, places=2)
        self.assertAlmostEqual(ev["maePct"], -1.0, places=2)  # 若沒還原會被誤算成 -6.0%

    def test_not_mature_t10_skipped_cleanly(self):
        """僅累積到 T+10（不足 T+11）時不寫入 evalT10。"""
        dates = _make_trading_dates(11)  # 只有 T=0 .. T=10
        days = {
            d: {
                "date": d,
                "strategyVersion": "v6.1",
                "priceMap": {"2330": 100.0, "0050": 100.0},
                "strategyA": [{"code": "2330", "name": "台積電", "price": 100.0}] if idx == 0 else [],
                "strategyB": [],
                "warnedHighScore": [],
            }
            for idx, d in enumerate(dates)
        }
        history = {"schemaVersion": 1, "tradingDates": dates, "days": days}

        with patch.object(pt.os.path, "exists", return_value=False):
            updated = pt.enrich_history_t10_metrics(history)

        self.assertEqual(updated, 0)
        self.assertNotIn("evalT10", history["days"][dates[0]]["strategyA"][0])

    def test_supplement_missing_pick_prices_captures_ohlc_with_guard(self):
        """驗證 TWSE/TPEx 補價同時擷取 ohlcMap，且異常 '--' 欄位安全退回收盤價。"""
        history = {
            "days": {
                "2026-12-17": {
                    "date": "2026-12-17",
                    "strategyA": [{"code": "2882", "name": "國泰金"}],
                    "strategyB": [],
                    "warnedHighScore": [],
                }
            }
        }
        snap = {
            "date": "2026-12-18",
            "priceMap": {"2330": 1000.0},
        }
        twse_payload = json.dumps(
            [
                {"Code": "2330", "ClosingPrice": "1,000.0", "HighestPrice": "1,015.0", "LowestPrice": "995.0"},
                {"Code": "2882", "ClosingPrice": "68.5", "HighestPrice": "--", "LowestPrice": "--"},
                {"Code": "0050", "ClosingPrice": "195.0", "HighestPrice": "196.5", "LowestPrice": "194.0"},
            ]
        ).encode("utf-8")

        class _FakeResp(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch.object(pt.urllib.request, "urlopen", side_effect=[_FakeResp(twse_payload), _FakeResp(b"[]")]):
            added = pt.supplement_missing_pick_prices(history, snap)

        self.assertEqual(added, 1)
        self.assertEqual(snap["priceMap"]["2882"], 68.5)
        self.assertEqual(snap["ohlcMap"]["2330"], {"h": 1015.0, "l": 995.0, "c": 1000.0})
        self.assertEqual(snap["ohlcMap"]["2882"], {"h": 68.5, "l": 68.5, "c": 68.5})
        self.assertEqual(snap["ohlcMap"]["0050"], {"h": 196.5, "l": 194.0, "c": 195.0})


if __name__ == "__main__":
    unittest.main()
