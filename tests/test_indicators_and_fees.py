"""基礎技術指標（MA / RSI / KD / ATR）與帳本稅費／本金熔斷邊界單元測試（純標準庫 unittest・零外部依賴）。

採用等價類劃分（Equivalence Partitioning）與邊界值分析（Boundary Value Analysis, BVA），
確保所有底層金融算式在極端行情（平盤、連續漲跌停、資料不足、最低手續費、-5%/-10% 熔斷臨界點）皆 100% 精準且不拋出例外。
"""

import os
import sys
import types
import unittest
from unittest.mock import MagicMock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

if "requests" not in sys.modules:
    try:
        import requests  # noqa: F401
    except ImportError:
        _req_stub = types.ModuleType("requests")
        _req_stub.get = MagicMock()
        sys.modules["requests"] = _req_stub

import scan_top100 as scanner
import trade_assistant as ta


class TestTechnicalIndicators(unittest.TestCase):
    def test_calc_ma_boundaries(self):
        cases = [
            ([], 5, None),
            ([100.0, 102.0, 104.0], 5, None),  # 資料不足
            ([100.0, 102.0, 104.0, 106.0, 108.0], 5, 104.0),  # 剛好滿期
            ([50.0, 100.0, 102.0, 104.0, 106.0, 108.0], 5, 104.0),  # 取尾端視窗
            ([10.0, 10.0, 11.0], 3, 10.33),  # 小數點後兩位四捨五入
        ]
        for prices, period, expected in cases:
            with self.subTest(prices=prices, period=period):
                self.assertEqual(scanner.calc_ma(prices, period), expected)

    def test_calc_rsi_boundaries(self):
        # 資料點數 <= period 回傳 None
        self.assertIsNone(scanner.calc_rsi([100.0] * 6, period=6))
        # 完全平盤不除以零，回傳中性 50.0
        self.assertEqual(scanner.calc_rsi([100.0] * 10, period=6), 50.0)
        # 連續單邊上漲 -> 100.0
        self.assertEqual(scanner.calc_rsi([100.0 + i for i in range(10)], period=6), 100.0)
        # 連續單邊下跌 -> 0.0
        self.assertEqual(scanner.calc_rsi([100.0 - i for i in range(10)], period=6), 0.0)

    def test_calc_kd_bounds_and_flat_guard(self):
        closes = [100.0 + i * 0.5 for i in range(15)]
        highs = [c + 1.0 for c in closes]
        lows = [c - 1.0 for c in closes]
        k, d = scanner.calc_kd(closes, highs, lows, period=9)
        self.assertTrue(0.0 <= k <= 100.0)
        self.assertTrue(0.0 <= d <= 100.0)
        self.assertGreaterEqual(k, d)

        # 高低價完全相同（如鎖死一字線）不得發生 ZeroDivisionError
        flat = [50.0] * 12
        kf, df = scanner.calc_kd(flat, flat, flat, period=9)
        self.assertEqual((kf, df), (50.0, 50.0))

    def test_calc_atr_boundaries(self):
        self.assertIsNone(scanner.calc_atr([], [], [], period=14))
        self.assertIsNone(scanner.calc_atr([101.0], [99.0], [100.0], period=14))
        self.assertIsNone(scanner.calc_atr([101.0] * 4, [99.0] * 4, [100.0] * 4, period=14))

        # 固定每日真實波幅 4.0 -> ATR(14) 必為 4.0
        n = 20
        self.assertEqual(scanner.calc_atr([102.0] * n, [98.0] * n, [100.0] * n, period=14), 4.0)


class TestBrokerFeeTaxAndCircuitBreaker(unittest.TestCase):
    def test_calc_fee_discounts_and_min_floor(self):
        cases = [
            (100_000, 0.6, 1, 85),   # int(100000 * 0.001425 * 0.6) = 85
            (100_000, 0.1, 1, 14),   # 1 折優惠
            (500, 0.1, 1, 1),        # 零股低消 1 元保底
            (10_000, 0.6, 20, 20),   # 整股低消 20 元保底
        ]
        for amount, discount, min_fee, expected in cases:
            with self.subTest(amount=amount, discount=discount, min_fee=min_fee):
                self.assertEqual(ta.calc_fee(amount, fee_discount=discount, min_fee=min_fee), expected)

    def test_calc_tax_stock_vs_etf(self):
        cases = [
            (100_000, "2330", 300),   # 一般個股 0.3%
            (100_000, 2330, 300),     # 數值型代號安全轉型
            (100_000, "0050", 100),   # 原型 ETF 0.1%
            (100_000, "00878", 100),  # 高股息 ETF 0.1%
        ]
        for amount, code, expected in cases:
            with self.subTest(code=code):
                self.assertEqual(ta.calc_tax(amount, code), expected)

    def test_circuit_breaker_bva_thresholds(self):
        cases = [
            (200_000, 200_000, "OK"),    # 0.00% 回撤
            (190_001, 200_000, "OK"),    # -4.9995% -> 剛高於黃燈警戒線
            (190_000, 200_000, "WARN"),  # -5.00% -> 精準觸發黃燈降速
            (180_001, 200_000, "WARN"),  # -9.9995% -> 維持黃燈
            (180_000, 200_000, "HALT"),  # -10.00% -> 精準觸發紅燈熔斷（暫停開新倉）
            (165_000, 200_000, "HALT"),  # -17.50% -> 深度熔斷保護
            (150_000, 0, "OK"),          # 異常初始本金防呆不崩潰
        ]
        for equity, initial, expected_code in cases:
            with self.subTest(equity=equity, initial=initial):
                code, msg = ta.get_circuit_breaker_status(equity, initial)
                self.assertEqual(code, expected_code)
                self.assertTrue(isinstance(msg, str) and len(msg) > 0)

    def test_thermometer_zero_breadth_guard(self):
        label, max_ratio, breadth_ratio = ta.get_thermometer_info(
            {"breadth": {"total": 0, "aboveMa20Count": 0}}, {}
        )
        self.assertTrue(isinstance(label, str) and len(label) > 0)
        self.assertTrue(0.0 <= max_ratio <= 1.0)
        self.assertIsNone(breadth_ratio)


if __name__ == "__main__":
    unittest.main()
