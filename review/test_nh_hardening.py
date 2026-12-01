import json
import os
import pathlib
import sys
import tempfile
import time
import types
import unittest

if "requests" not in sys.modules:
    sys.modules["requests"] = types.ModuleType("requests")
if "dotenv" not in sys.modules:
    dm = types.ModuleType("dotenv")
    dm.load_dotenv = lambda *a, **k: None
    sys.modules["dotenv"] = dm
if "nhplug" not in sys.modules:
    nm = types.ModuleType("nhplug")
    nm.NhplugError = RuntimeError
    nm.call = lambda *a, **k: {}
    nm.status_of = lambda *a, **k: "0"
    sys.modules["nhplug"] = nm
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import trading_bot.nh_auto_scanner_trader as nh
except ImportError:
    import nh_auto_scanner_trader as nh


class NhHardeningTest(unittest.TestCase):
    def setUp(self):
        self.orig_state_file = nh.STATE_FILE
        self.orig_dry = nh.DRY_RUN
        self.orig_log_dir = nh.LOG_DIR
        self.tmpdir = tempfile.mkdtemp(prefix="nh_hardening_")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)      # 학습·손절품질 로그가 실제 logs/를 더럽히지 않게
        nh.DRY_RUN = True
        nh.pending_orders.clear()
        nh.bot_managed_qty.clear()
        nh.daily_stop_losses = 0
        nh.daily_stop_loss_codes.clear()

    def tearDown(self):
        nh.STATE_FILE = self.orig_state_file
        nh.DRY_RUN = self.orig_dry
        nh.LOG_DIR = self.orig_log_dir

    def test_load_state_corrupt_json_raises(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            f.write("{broken json")
            tmp = f.name
        try:
            nh.STATE_FILE = tmp
            with self.assertRaises(nh.StateLoadError):
                nh.load_state()
        finally:
            os.remove(tmp)

    def test_load_state_non_dict_raises(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump([1, 2, 3], f)
            tmp = f.name
        try:
            nh.STATE_FILE = tmp
            with self.assertRaises(nh.StateLoadError):
                nh.load_state()
        finally:
            os.remove(tmp)

    def test_delayed_stop_loss_counted_once(self):
        nh.DRY_RUN = False
        nh.bot_managed_qty["005930"] = 5
        nh.pending_orders["005930"] = {
            "side": "sell",
            "qty": 5,
            "remaining_qty": 5,
            "filled_qty": 0,
            "ts": 1000.0,
            "order_no": "ORD1",
            "price_ref": 70000.0,
            "avg_price": 72000.0,
            "before_qty": 5,
            "reason": "손절 -2.8%",
            "status": nh.ORDER_STATUS_ACCEPTED,
            "intent_id": "SUB-S-005930-1",
            "is_stop_loss": True,
            "stop_loss_counted": False,
        }
        orig_query = nh.query_order_fill
        orig_sleep = nh.time.sleep
        orig_save = nh.save_state
        nh.query_order_fill = lambda c, o, q: {"filled_qty": 5, "fill_price": 70000.0, "remaining_qty": 0, "source": "테스트"}
        nh.time.sleep = lambda _: None
        nh.save_state = lambda *a, **k: None
        try:
            nh.confirm_pending_order("005930")
            self.assertEqual(nh.daily_stop_losses, 1)
            self.assertIn("005930", nh.daily_stop_loss_codes)
        finally:
            nh.query_order_fill = orig_query
            nh.time.sleep = orig_sleep
            nh.save_state = orig_save

    def test_default_fail_closed_flags_true(self):
        # 환경변수 미설정 시 기본값은 True (안전모드)여야 함
        import importlib
        orig_dry = os.environ.pop("DRY_RUN", None)
        orig_mock = os.environ.pop("USE_MOCK", None)
        try:
            importlib.reload(nh)
            self.assertTrue(nh.DRY_RUN)
            self.assertTrue(nh.USE_MOCK)
        finally:
            if orig_dry is not None:
                os.environ["DRY_RUN"] = orig_dry
            if orig_mock is not None:
                os.environ["USE_MOCK"] = orig_mock

    def test_adopt_open_order_rejects_ambiguous_two_candidates(self):
        orig_fetch = nh.fetch_unfilled_rows
        nh.fetch_unfilled_rows = lambda: [
            {"iem_cd": "005930", "sby_dit_cd_nm": "매수", "orr_qty": "5", "itg_orr_no": "O1"},
            {"iem_cd": "005930", "sby_dit_cd_nm": "매수", "orr_qty": "5", "itg_orr_no": "O2"},
        ]
        try:
            info = {"side": "buy", "qty": 5, "status": nh.ORDER_STATUS_UNCERTAIN}
            self.assertFalse(nh.adopt_open_order_for_uncertain("005930", info))
            self.assertEqual(info.get("status"), nh.ORDER_STATUS_UNCERTAIN)
        finally:
            nh.fetch_unfilled_rows = orig_fetch


class NhDirectiveTest(unittest.TestCase):
    """2026-12-01 지시서 반영분 검증: 반등 엄격 상승 / 손절 체결 품질 로그 /
    수동 이관 손익 분리 / 트레일링 바닥 영구 저장."""

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE,
            "LOG_DIR": nh.LOG_DIR,
            "DRY_RUN": nh.DRY_RUN,
            "requests": nh.requests,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_test_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.DRY_RUN = True
        nh.pending_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh._prev_scan_prices.clear()
        nh._MINUTE_BAR_CACHE.clear()
        nh.manual_carry_codes = set()
        nh.daily_stop_losses = 0
        nh.daily_stop_loss_codes.clear()
        nh.daily_realized_pnl_krw = 0.0
        nh.daily_manual_realized_pnl_krw = 0.0
        nh.daily_trades.clear()

    def tearDown(self):
        nh.STATE_FILE = self.orig["STATE_FILE"]
        nh.LOG_DIR = self.orig["LOG_DIR"]
        nh.DRY_RUN = self.orig["DRY_RUN"]
        nh.requests = self.orig["requests"]
        nh.manual_carry_codes = set()

    # ---------------- 3-1 반등 확인 강화 ----------------
    def test_bounce_requires_actual_price_rise(self):
        """가격 유지(cur == prev)만으로는 통과하지 않고, 실제 상승(cur > prev)이어야 통과"""
        nh._prev_scan_prices["A"] = (10_000, time.time())
        self.assertFalse(nh.is_bounce_confirmed("A", 10_000), "가격 유지가 반등으로 통과됨")
        self.assertTrue(nh.is_bounce_confirmed("A", 10_050), "실제 상승인데 통과 안 됨")
        self.assertFalse(nh.is_bounce_confirmed("A", 9_900), "하락인데 통과됨")

    def test_bounce_rejects_stale_observation(self):
        nh._prev_scan_prices["B"] = (10_000, time.time() - nh.BOUNCE_MAX_AGE_SEC - 1)
        self.assertFalse(nh.is_bounce_confirmed("B", 10_100), "180초 신선도가 지난 관측으로 통과됨")

    def test_bounce_flat_price_requires_minute_bar_and_volume(self):
        """가격 유지라도 직전 1분봉 양봉 + 직전 봉 고가 회복 + 거래량 동반이면 통과"""
        bars = [
            {"localDateTime": "20261201111000", "openPrice": 9990.0, "highPrice": 10000.0,
             "currentPrice": 10000.0, "lowPrice": 9980.0, "accumulatedTradingVolume": 100},
            {"localDateTime": "20261201111100", "openPrice": 10000.0, "highPrice": 10000.0,
             "currentPrice": 9995.0, "lowPrice": 9990.0, "accumulatedTradingVolume": 100},
            {"localDateTime": "20261201111200", "openPrice": 9995.0, "highPrice": 10000.0,
             "currentPrice": 10000.0, "lowPrice": 9995.0, "accumulatedTradingVolume": 100},
            {"localDateTime": "20261201111300", "openPrice": 10000.0, "highPrice": 10000.0,
             "currentPrice": 10000.0, "lowPrice": 9990.0, "accumulatedTradingVolume": 100},
            {"localDateTime": "20261201111400", "openPrice": 9990.0, "highPrice": 10010.0,
             "currentPrice": 10005.0, "lowPrice": 9990.0, "accumulatedTradingVolume": 200},
            {"localDateTime": "20261201111500", "openPrice": 10005.0, "highPrice": 10010.0,
             "currentPrice": 10005.0, "lowPrice": 10000.0, "accumulatedTradingVolume": 10},
        ]

        class _Resp:
            def json(self):
                return bars

        nh.requests = types.SimpleNamespace(get=lambda url, headers=None, timeout=5: _Resp())
        nh._MINUTE_BAR_CACHE.clear()
        nh._prev_scan_prices["C"] = (10_000, time.time())
        self.assertTrue(nh.is_bounce_confirmed("C", 10_000), "1분봉·거래량 동반인데 가격 유지가 통과 안 됨")

        # 거래량이 죽은 봉이면 통과하지 않는다
        bars[4] = dict(bars[4], accumulatedTradingVolume=5)
        nh._MINUTE_BAR_CACHE.clear()
        nh._prev_scan_prices["D"] = (10_000, time.time())
        self.assertFalse(nh.is_bounce_confirmed("D", 10_000), "거래량 없는 봉으로 통과됨")

    def test_bounce_minute_api_failure_is_fail_closed(self):
        nh.requests = types.SimpleNamespace()   # get 없음 → 조회 실패
        nh._MINUTE_BAR_CACHE.clear()
        nh._prev_scan_prices["E"] = (10_000, time.time())
        self.assertFalse(nh.is_bounce_confirmed("E", 10_000), "1분봉 조회 실패인데 가격 유지로 진입함")

    # ---------------- 3-2 손절 체결 품질 로그 ----------------
    def test_stop_loss_slippage_log_written(self):
        """손절 주문 요청 시각·기준가 대비 체결 확인 시각·체결가로 소요시간·슬리피지를 남긴다"""
        nh.DRY_RUN = False
        nh.bot_managed_qty["005930"] = 5
        nh.pending_orders["005930"] = {
            "side": "sell", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
            "ts": time.time() - 3.0, "order_no": "O-SL-1", "price_ref": 10_000.0,
            "avg_price": 10_200.0, "before_qty": 5, "reason": "손절 -2.6%",
            "status": nh.ORDER_STATUS_ACCEPTED, "intent_id": "SUB-SELL-005930-1",
            "is_stop_loss": True, "stop_loss_counted": False,
        }
        orig_query, orig_sleep, orig_save = nh.query_order_fill, nh.time.sleep, nh.save_state
        nh.query_order_fill = lambda c, o, q: {"filled_qty": 5, "fill_price": 9_500.0,
                                              "remaining_qty": 0, "source": "테스트"}
        nh.time.sleep = lambda _: None
        nh.save_state = lambda *a, **k: None
        try:
            out = nh.confirm_pending_order("005930")
        finally:
            nh.query_order_fill, nh.time.sleep, nh.save_state = orig_query, orig_sleep, orig_save
        self.assertEqual(out["filled_qty"], 5)
        log_path = pathlib.Path(self.tmpdir) / "nh_slippage_log.jsonl"
        self.assertTrue(log_path.exists(), "logs/nh_slippage_log.jsonl 이 생성되지 않음")
        entry = json.loads(log_path.read_text(encoding="utf-8").strip().splitlines()[0])
        self.assertEqual(entry["code"], "005930")
        self.assertEqual(entry["qty"], 5)
        self.assertEqual(entry["request_ref_price"], 10_000.0)
        self.assertEqual(entry["fill_price"], 9_500.0)
        self.assertAlmostEqual(entry["slippage_pct"], -5.0, places=4)
        self.assertGreaterEqual(entry["latency_to_confirm_sec"], 3.0)
        self.assertIn("order_no", entry)

    # ---------------- 3-3 수동 이관 손익 분리 ----------------
    def test_manual_carry_pnl_separated_from_daily_loss_limit(self):
        nh.manual_carry_codes = {"214450"}
        nh.record_fill("214450", "sell", 1, 266_000.0, avg_price=280_000.0, source="테스트")
        self.assertEqual(nh.daily_manual_realized_pnl_krw, -14_000.0)
        self.assertEqual(nh.daily_realized_pnl_krw, 0.0, "수동 이관 손익이 봇 손실한도 집계에 들어감")
        self.assertTrue(any("[이관손익]" in t for t in nh.daily_trades), "이관 손익 로그 없음")

        nh.record_fill("005930", "sell", 1, 70_000.0, avg_price=69_000.0, source="테스트")
        self.assertEqual(nh.daily_realized_pnl_krw, 1_000.0, "봇 단타 손익이 정상 집계되지 않음")
        self.assertEqual(nh.MAX_DAILY_LOSS_KRW, -50_000, "일일 손실 한도가 임의로 바뀜")

    def test_manual_carry_codes_persisted_in_state(self):
        nh.manual_carry_codes = {"214450"}
        nh.daily_manual_realized_pnl_krw = -14_000.0
        nh.save_state("2026-12-01")
        with open(nh.STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["manual_carry_codes"], ["214450"])
        self.assertEqual(data["daily_manual_realized_pnl_krw"], -14_000.0)

    # ---------------- 공통: 트레일링 바닥 영구 저장 ----------------
    def test_trail_floor_persisted_and_no_retreat(self):
        st = {"half_sold": True, "trailing_active": True, "peak_pnl": 8.0}
        floor = nh._resolve_trail_floor(st)
        self.assertAlmostEqual(floor, 5.5, places=6)
        self.assertAlmostEqual(st["trail_floor"], 5.5, places=6)

        nh.trailing_state["005930"] = st
        nh.save_state("2026-12-01")
        with open(nh.STATE_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertAlmostEqual(saved["trailing_state"]["005930"]["trail_floor"], 5.5, places=6)

        # 복원된 상태에서 고점이 낮게 잡혀도 바닥은 후퇴하지 않는다
        restored = {"half_sold": True, "trailing_active": True, "peak_pnl": 6.5,
                    "trail_floor": saved["trailing_state"]["005930"]["trail_floor"]}
        self.assertAlmostEqual(nh._resolve_trail_floor(restored), 5.5, places=6)

    def test_trailing_sell_uses_restored_floor(self):
        """재시작 복원 상태(peak 8%·바닥 5.5%)에서 현재 +5.0%면 트레일링 매도"""
        nh.DRY_RUN = True
        nh.trailing_state["000660"] = {"half_sold": True, "trailing_active": True,
                                       "peak_pnl": 8.0, "trail_floor": 5.5}
        orig_quote = nh.get_nh_quote
        nh.get_nh_quote = lambda code: (10_500, 10_600)
        try:
            nh.monitor_positions({"000660": {"qty": 3, "avg_price": 10_000.0}})
        finally:
            nh.get_nh_quote = orig_quote
        self.assertTrue(any("트레일링" in t for t in nh.daily_trades), nh.daily_trades)
        self.assertAlmostEqual(nh.trailing_state["000660"]["trail_floor"], 5.5, places=6)


if __name__ == "__main__":
    unittest.main()
