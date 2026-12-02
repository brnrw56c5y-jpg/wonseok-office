import json
import inspect
import io
import math
import os
import pathlib
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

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
        nh.parked_buy_orders.clear()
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
            "LOCK_FILE": nh.LOCK_FILE,
            "USE_MOCK": nh.USE_MOCK,
            "call": nh.call,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_test_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.LOCK_FILE = os.path.join(self.tmpdir, "locks", "nh_bot.lock")
        nh.DRY_RUN = True
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh._prev_scan_prices.clear()
        nh._MINUTE_BAR_CACHE.clear()
        nh._MINUTE_BAR_SOURCE.clear()
        nh._NH_MINUTE_INSUFFICIENT.clear()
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
        nh.LOCK_FILE = self.orig["LOCK_FILE"]
        nh.USE_MOCK = self.orig["USE_MOCK"]
        nh.call = self.orig["call"]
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
        # 지시서 3-2: gross - 매수수수료 - 매도수수료 - 매도세 (= compute_net_pnl)
        expect_carry = nh.compute_net_pnl(280_000.0, 266_000.0, 1)["net_pnl_krw"]
        self.assertAlmostEqual(nh.daily_manual_realized_pnl_krw, expect_carry, places=2)
        self.assertEqual(nh.daily_realized_pnl_krw, 0.0, "수동 이관 손익이 봇 손실한도 집계에 들어감")
        self.assertTrue(any("[이관손익]" in t for t in nh.daily_trades), "이관 손익 로그 없음")

        nh.record_fill("005930", "sell", 1, 70_000.0, avg_price=69_000.0, source="테스트")
        expect_bot = nh.compute_net_pnl(69_000.0, 70_000.0, 1)["net_pnl_krw"]
        self.assertAlmostEqual(nh.daily_realized_pnl_krw, expect_bot, places=2)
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


class NhFinalDirectiveTest(unittest.TestCase):
    """최종본 지시서(2026-12-01) 반영분 검증: KST 날짜 / flock 잠금 / 공식 분봉+거래량 1.2배 /
    세금·수수료 순손익 / 수동 매도 동기화 / 리스크 기반 예산·최소 2주 / 원화 trailing_stop_price."""

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE,
            "LOG_DIR": nh.LOG_DIR,
            "DRY_RUN": nh.DRY_RUN,
            "requests": nh.requests,
            "LOCK_FILE": nh.LOCK_FILE,
            "USE_MOCK": nh.USE_MOCK,
            "call": nh.call,
            "check_vi_halt_nh": nh.check_vi_halt_nh,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_final_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.LOCK_FILE = os.path.join(self.tmpdir, "locks", "nh_bot.lock")
        nh.DRY_RUN = True
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.last_order_ts.clear()
        nh._prev_scan_prices.clear()
        nh._MINUTE_BAR_CACHE.clear()
        nh._MINUTE_BAR_SOURCE.clear()
        nh._NH_MINUTE_INSUFFICIENT.clear()
        nh.manual_carry_codes = set()
        nh.daily_trades.clear()
        nh.daily_realized_pnl_krw = 0.0
        nh.daily_manual_realized_pnl_krw = 0.0
        nh.daily_stop_losses = 0
        nh.daily_buys = 0
        nh.ignored_codes = set()
        nh.consecutive_price_failures = 0
        # VI 상태는 별도 테스트가 다룬다 — 매수 시나리오 테스트는 '정상'으로 고정한다.
        nh.check_vi_halt_nh = lambda code: {"halted": False, "unknown": False, "note": "정상(테스트 stub)"}

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)

    # ---------------- 공통: KST 타임존 ----------------
    def test_kst_daily_reset_across_utc_midnight(self):
        """UTC 15:30(= KST 다음날 00:30)에 일일 리셋 날짜가 KST 기준으로 넘어간다"""
        self.assertEqual(str(nh.KST), "Asia/Seoul")
        self.assertEqual(str(nh.KST_TZ), "Asia/Seoul")
        now = nh.now_kst()
        self.assertEqual(now.utcoffset().total_seconds(), 9 * 3600)
        expected = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d")
        self.assertEqual(nh.today_kst_str(), expected)
        self.assertEqual(nh.today_str_now(), expected)

        # UTC로는 아직 12/1 15:30인데 KST로는 이미 12/2 00:30 → 일일 리셋 날짜가 12/2로 넘어간다
        utc_midnight = datetime(2026, 12, 1, 15, 30, tzinfo=ZoneInfo("UTC"))
        kst_time = utc_midnight.astimezone(ZoneInfo("Asia/Seoul"))
        self.assertEqual(utc_midnight.strftime("%Y-%m-%d"), "2026-12-01")
        self.assertEqual(kst_time.strftime("%Y-%m-%d"), "2026-12-02")
        orig_now = nh.get_kst_now
        nh.get_kst_now = lambda: utc_midnight.astimezone(ZoneInfo("Asia/Seoul"))
        try:
            self.assertEqual(nh.today_str_now(), "2026-12-02", "KST 00:00 리셋이 적용되지 않음")
            self.assertEqual(nh.now_kst().strftime("%Y-%m-%d"), "2026-12-02")
            # 장 시간 판정도 KST 기준(00:30은 장 시간 아님)
            self.assertFalse(nh.is_market_open())
            self.assertFalse(nh.is_buy_window())
        finally:
            nh.get_kst_now = orig_now
        # KST 2026-12-02 09:30(= UTC 00:30)은 장 시간으로 판정된다
        nh.get_kst_now = lambda: datetime(2026, 12, 2, 9, 30 or 0, tzinfo=ZoneInfo("Asia/Seoul"))
        try:
            self.assertTrue(nh.is_market_open(), "KST 장 시간 판정 실패")
        finally:
            nh.get_kst_now = orig_now

    # ---------------- 공통: flock 단일 인스턴스 ----------------
    def test_single_instance_flock_blocks_duplicate(self):
        self.assertTrue(nh.acquire_single_instance_lock(), "첫 잠금 획득 실패")
        try:
            self.assertFalse(nh.acquire_single_instance_lock(), "두 번째 인스턴스가 통과됨")
        finally:
            nh.release_single_instance_lock()
        self.assertTrue(nh.acquire_single_instance_lock(), "잠금 해제 후 재획득 실패")
        nh.release_single_instance_lock()
        self.assertEqual(os.path.basename(nh.lock_file_path()), "nh_bot.lock")

    # ---------------- 3-1 공식 분봉 + 거래량 1.2배 ----------------
    def test_official_nh_minute_bars_used_first(self):
        """NH 공식 당일시간대별체결을 1분봉으로 집계해 우선 사용하고 출처를 남긴다"""
        nh.USE_MOCK = False

        def fake_call(path, payload=None, **kw):
            self.assertEqual(path, "/krstock/quote/v1/currentExecution")
            rows = []
            for hhmm in ("09:31", "09:32", "09:33", "09:34", "09:35"):
                rows.append({"bsop_hour": hhmm + ":00", "stck_prpr": 10_000, "cntg_vol": 100})
            # 09:36분: 시가 10,000 → 종가 10,010(양봉), 거래량 300(직전 100의 3배)
            rows.append({"bsop_hour": "09:36:00", "stck_prpr": 10_000, "cntg_vol": 100})
            rows.append({"bsop_hour": "09:36:30", "stck_prpr": 10_010, "cntg_vol": 200})
            # 09:37분은 아직 형성 중인 봉 → 판정에서 제외돼야 한다
            rows.append({"bsop_hour": "09:37:05", "stck_prpr": 10_010, "cntg_vol": 5})
            return {"Output_0": rows, "rsp_cd": "00000"}

        nh.call = fake_call
        nh.requests = types.SimpleNamespace()      # 네이버 폴백으로 가면 실패하게 둔다
        nh._MINUTE_BAR_CACHE.clear()
        nh._prev_scan_prices["005930"] = (10_010, time.time())
        self.assertTrue(nh.is_bounce_confirmed("005930", 10_010), "공식 분봉 양봉·거래량 조건인데 불통과")
        self.assertIn("NH공식", nh._MINUTE_BAR_SOURCE["005930"])

    def test_bounce_requires_volume_1_2x_of_previous_bar(self):
        """직전 1분봉 대비 거래량 1.2배 미만이면 통과하지 않는다(기존 평균 비교만으로는 부족)"""
        def make_bars(last_vol):
            return [
                {"localDateTime": "20261201111000", "openPrice": 9_990.0, "highPrice": 10_000.0,
                 "currentPrice": 10_000.0, "accumulatedTradingVolume": 100},
                {"localDateTime": "20261201111100", "openPrice": 10_000.0, "highPrice": 10_000.0,
                 "currentPrice": 9_995.0, "accumulatedTradingVolume": 100},
                {"localDateTime": "20261201111200", "openPrice": 9_995.0, "highPrice": 10_000.0,
                 "currentPrice": 10_000.0, "accumulatedTradingVolume": 100},
                {"localDateTime": "20261201111300", "openPrice": 10_000.0, "highPrice": 10_000.0,
                 "currentPrice": 10_000.0, "accumulatedTradingVolume": 100},
                {"localDateTime": "20261201111400", "openPrice": 9_990.0, "highPrice": 10_010.0,
                 "currentPrice": 10_005.0, "accumulatedTradingVolume": last_vol},
                {"localDateTime": "20261201111500", "openPrice": 10_005.0, "highPrice": 10_010.0,
                 "currentPrice": 10_005.0, "accumulatedTradingVolume": 10},
            ]

        for vol, expected in ((110, False), (119, False), (120, True), (300, True)):
            bars = make_bars(vol)
            nh.requests = types.SimpleNamespace(
                get=lambda url, headers=None, timeout=5, _b=bars: type("_R", (), {"json": lambda s: _b})())
            nh._MINUTE_BAR_CACHE.clear()
            nh._prev_scan_prices["A"] = (10_000, time.time())
            self.assertEqual(nh.is_bounce_confirmed("A", 10_000), expected,
                             f"거래량 {vol} / 직전 100 → 기대 {expected}")

    # ---------------- 3-2 세금·수수료 포함 실질손익 ----------------
    def test_net_pnl_includes_tax_and_round_trip_fee(self):
        info = nh.compute_net_pnl(10_000.0, 10_500.0, 10)
        gross = 5_000.0
        tax = 105_000.0 * 0.002              # 매도금액 × 증권거래세 0.20%
        buy_fee = 100_000.0 * 0.0001         # 매수금액 × 0.01%
        sell_fee = 105_000.0 * 0.0001        # 매도금액 × 0.01%
        fee = buy_fee + sell_fee
        self.assertAlmostEqual(info["gross_krw"], gross, places=2)
        self.assertAlmostEqual(info["tax_krw"], tax, places=2)
        self.assertAlmostEqual(info["fee_krw"], fee, places=2)
        self.assertAlmostEqual(info["net_pnl_krw"], gross - tax - fee, places=2)
        self.assertAlmostEqual(info["net_pnl_pct"], (gross - tax - fee) / 100_000.0 * 100.0, places=4)

    def test_stop_loss_log_includes_tax_and_net_pnl(self):
        nh.DRY_RUN = False
        info = {"side": "sell", "ts": time.time() - 1.0, "price_ref": 10_000.0,
                "avg_price": 10_200.0, "reason": "손절 -2.6%", "order_no": "O1"}
        nh.record_stop_loss_fill_quality("005930", info, 5, 9_500.0)
        log_path = pathlib.Path(self.tmpdir) / "nh_slippage_log.jsonl"
        entry = json.loads(log_path.read_text(encoding="utf-8").strip().splitlines()[-1])
        expect = nh.compute_net_pnl(10_200.0, 9_500.0, 5)
        self.assertAlmostEqual(entry["net_pnl_krw"], expect["net_pnl_krw"], places=2)
        self.assertAlmostEqual(entry["net_pnl_pct"], expect["net_pnl_pct"], places=4)
        self.assertGreater(entry["tax_krw"], 0)
        self.assertGreater(entry["fee_krw"], 0)
        self.assertLess(entry["net_pnl_krw"], entry["gross_pnl_krw"])
        # 지시서 4: 손절 로그에 평단·수량·비용률·실질 손실률·손절한도 초과 여부가 함께 남는다
        self.assertEqual(entry["avg_price"], 10_200.0)
        self.assertEqual(entry["filled_qty"], 5)
        self.assertAlmostEqual(entry["fee_and_tax_pct"], expect["fee_and_tax_pct"], places=4)
        self.assertGreater(entry["fee_and_tax_pct"], 0)
        self.assertEqual(entry["exceeds_stop_limit"], bool(expect["net_pnl_pct"] < nh.STOP_LOSS_PCT))
        self.assertTrue(entry["exceeds_stop_limit"], "실질 -6%대 손절인데 한도 초과 표시가 없음")
        self.assertEqual(nh.KRX_SELL_TAX_RATE, 0.0020)
        self.assertEqual(nh.NH_FEE_RATE_PER_SIDE, 0.0001)

    # ---------------- 3-3 수동 매도 동기화 ----------------
    def test_manual_sell_sync_clears_internal_position(self):
        nh.bot_managed_qty.update({"005930": 3, "000660": 2})
        nh.trailing_state.update({"005930": {"half_sold": True, "trailing_active": True,
                                              "peak_pnl": 4.0, "trailing_stop_price": 10_300},
                                  "000660": {"half_sold": False, "peak_pnl": 0.5}})
        # 000660은 매도 미체결이 살아 있음 → 정리 보류
        nh.pending_orders["000660"] = {"side": "sell", "qty": 2, "remaining_qty": 2, "filled_qty": 0,
                                       "ts": time.time(), "status": nh.ORDER_STATUS_ACCEPTED,
                                       "is_stop_loss": False, "stop_loss_counted": False}
        # 부이 #426: 잔고 목록에서 종목이 '빠진' 것은 연속 BALANCE_ZERO_CONFIRM회 확인 후에만 수동청산으로 인정한다
        nh.balance_zero_streak.clear()
        nh.update_balance_zero_streaks({})
        cleared = nh.sync_manual_liquidations({})
        self.assertEqual(cleared, 0)
        self.assertIn("005930", nh.bot_managed_qty)
        self.assertIn("005930", nh.trailing_state)
        nh.update_balance_zero_streaks({})
        cleared = nh.sync_manual_liquidations({})
        self.assertEqual(cleared, 1)
        self.assertNotIn("005930", nh.bot_managed_qty)
        self.assertNotIn("005930", nh.trailing_state)
        self.assertIn("000660", nh.bot_managed_qty)
        self.assertTrue(any("[수동청산동기화]" in t for t in nh.daily_trades), nh.daily_trades)
        nh.balance_zero_streak.clear()

    # ---------------- 부이 #426: 1차 절반 익절 지연 체결 동기화 ----------------
    def _confirm_with_fill(self, info: dict, fill: dict) -> None:
        nh.pending_orders["005930"] = info
        orig_query = nh.query_order_fill
        orig_sleep = nh.time.sleep
        orig_save = nh.save_state
        nh.query_order_fill = lambda c, o, q: dict(fill)
        nh.time.sleep = lambda _: None
        nh.save_state = lambda *a, **k: None
        try:
            nh.confirm_pending_order("005930")
        finally:
            nh.query_order_fill = orig_query
            nh.time.sleep = orig_sleep
            nh.save_state = orig_save

    def _half_tp_info(self, *, is_half_tp=True, reason="1차익절 +3.20%", qty=2) -> dict:
        return {"side": "sell", "qty": qty, "remaining_qty": qty, "filled_qty": 0,
                "ts": time.time(), "order_no": "HALF1", "price_ref": 10_320.0,
                "avg_price": 10_000.0, "before_qty": 4, "reason": reason,
                "status": nh.ORDER_STATUS_ACCEPTED, "intent_id": "SUB-SELL-005930-H",
                "is_stop_loss": False, "is_half_tp": is_half_tp, "stop_loss_counted": False}

    def test_half_tp_delayed_fill_syncs_trailing_and_breakeven(self):
        """1차 절반 익절이 pending으로 남았다가 체결 확정 → half_sold·trailing_active·본절 잠금"""
        nh.DRY_RUN = False
        nh.bot_managed_qty["005930"] = 4
        nh.trailing_state["005930"] = {"half_sold": False, "trailing_active": False,
                                      "peak_pnl": 3.2, "tp1_pct": 3.0}
        self._confirm_with_fill(
            self._half_tp_info(),
            {"filled_qty": 2, "fill_price": 10_320.0, "remaining_qty": 0, "source": "테스트"},
        )
        st = nh.trailing_state["005930"]
        self.assertTrue(st.get("half_sold"), "지연 체결된 1차 익절인데 half_sold가 False")
        self.assertTrue(st.get("trailing_active"), "남은 절반의 트레일링 추적이 켜지지 않음")
        self.assertGreaterEqual(float(st.get("trail_floor")), float(nh.BEP_LOCK_PCT),
                                "1차 익절 후 본절 잠금이 걸리지 않음")

    def test_half_tp_partial_fill_also_syncs_once(self):
        """절반 익절이 부분 체결(1/2주)로 확정돼도 동기화하고, 추가 체결에서 중복 반영하지 않는다"""
        nh.DRY_RUN = False
        nh.bot_managed_qty["005930"] = 4
        nh.trailing_state["005930"] = {"half_sold": False, "trailing_active": False, "peak_pnl": 3.2}
        info = self._half_tp_info()
        self._confirm_with_fill(
            info,
            {"filled_qty": 1, "fill_price": 10_320.0, "remaining_qty": 1, "source": "테스트"},
        )
        self.assertTrue(nh.trailing_state["005930"].get("half_sold"))
        self.assertTrue(info.get("half_tp_synced"))
        # 남은 1주가 뒤늦게 체결되고 pending에서 사라진 뒤 다시 동기화를 시도해도 새로 쓰지 않는다
        self.assertFalse(nh.sync_half_tp_fill("005930", info, 1))

    def test_non_half_sell_fill_does_not_start_trailing(self):
        """손절 등 일반 매도 체결은 half_sold·트레일링을 켜지 않는다"""
        nh.DRY_RUN = False
        nh.bot_managed_qty["005930"] = 4
        nh.trailing_state["005930"] = {"half_sold": False, "trailing_active": False, "peak_pnl": -2.5}
        self._confirm_with_fill(
            self._half_tp_info(is_half_tp=False, reason="손절 -2.60%", qty=4),
            {"filled_qty": 4, "fill_price": 9_740.0, "remaining_qty": 0, "source": "테스트"},
        )
        st = nh.trailing_state["005930"]
        self.assertFalse(st.get("half_sold"))
        self.assertFalse(st.get("trailing_active"))

    def test_place_order_persists_is_half_tp_flag(self):
        """place_order가 is_half_tp를 pending·상태 파일에 남겨 재시작·지연 체결에서도 구분된다"""
        nh.DRY_RUN = False
        nh.bot_managed_qty["005930"] = 4
        orig_call = nh.call
        orig_sleep = nh.time.sleep
        try:
            nh.STATE_FILE = os.path.join(self.tmpdir, "half_tp_state.json")
            nh.call = lambda *a, **k: (_ for _ in ()).throw(TimeoutError("응답 없음"))
            nh.time.sleep = lambda _: None
            nh.place_order("sell", "005930", 2, price=0, reason="1차익절 +3.2%",
                           ref_price=10_320.0, avg_price=10_000.0, before_qty=4, is_half_tp=True)
            info = nh.pending_orders.get("005930") or {}
            self.assertTrue(info.get("is_half_tp"), "pending에 is_half_tp가 없음")
            saved = pathlib.Path(nh.STATE_FILE).read_text(encoding="utf-8")
            self.assertIn("is_half_tp", saved, "상태 파일에 is_half_tp가 저장되지 않음")
        finally:
            nh.call = orig_call
            nh.time.sleep = orig_sleep

    def test_adopt_open_order_has_no_unreachable_return(self):
        """도달 불가 코드 정리: return 뒤에 실행되지 않는 문장이 남아 있지 않다"""
        import ast
        tree = ast.parse(inspect.getsource(nh.adopt_open_order_for_uncertain).lstrip())
        func = tree.body[0]

        def _dead_after_return(node) -> bool:
            for field in ("body", "orelse", "finalbody"):
                block = getattr(node, field, None)
                if not isinstance(block, list):
                    continue
                for idx, stmt in enumerate(block):
                    if isinstance(stmt, ast.Return) and idx != len(block) - 1:
                        return True
                    if _dead_after_return(stmt):
                        return True
            return False

        self.assertFalse(_dead_after_return(func), "return 뒤에 도달 불가능한 문장이 남아 있음")

    def test_balance_zero_needs_two_confirmed_snapshots(self):
        """브로커 일시 빈 잔고 1회로 수동청산·포지션 정리를 확정하지 않는다(부이 #426)"""
        nh.bot_managed_qty["005930"] = 3
        nh.trailing_state["005930"] = {"half_sold": False, "peak_pnl": 1.0}
        nh.balance_zero_streak.clear()
        nh.update_balance_zero_streaks({})
        self.assertEqual(nh.sync_manual_liquidations({}), 0)
        self.assertTrue(nh.balance_zero_confirmed("005930") is False)
        self.assertIn("005930", nh.bot_managed_qty)
        # 불완전 응답이 끼면 연속 카운트가 끊긴다
        nh._reset_balance_zero_streaks("테스트 불완전 응답")
        nh.update_balance_zero_streaks({})
        self.assertFalse(nh.balance_zero_confirmed("005930"))
        self.assertEqual(nh.sync_manual_liquidations({}), 0)
        # 두 번째 연속 확인 → 정리
        nh.update_balance_zero_streaks({})
        self.assertTrue(nh.balance_zero_confirmed("005930"))
        self.assertEqual(nh.sync_manual_liquidations({}), 1)
        self.assertNotIn("005930", nh.bot_managed_qty)
        # 목록에 '수량 0'으로 실제 있었으면 즉시 확정(빈 응답과 구분)
        nh.bot_managed_qty["000660"] = 2
        nh.balance_zero_streak.clear()
        nh.update_balance_zero_streaks({"000660": {"qty": 0, "avg_price": 10_000.0}})
        self.assertEqual(nh.sync_manual_liquidations({"000660": {"qty": 0, "avg_price": 10_000.0}}), 1)

    # ---------------- 3-4 / 4-1 리스크 기반 예산·최소 2주 ----------------
    def test_risk_based_budget_matches_seed(self):
        """2026-12-02 사용자 선택: 35만 원 × 최대 4종목 ≈ 137만 원(시드 166만 = 실계좌 예수금 1,660,977원 기준)."""
        self.assertEqual(nh.NH_SEED_KRW, 1_660_000)
        self.assertEqual(nh.MAX_BUDGET_PER_STOCK, 350_000)
        self.assertEqual(nh.MAX_HOLDINGS, 4)
        # 166만 × 0.6% = 9,960원 ÷ (손절 2.5% + 비용 0.22% + 예상슬리피지 0.18% = 2.90%) ≈ 343,448원
        self.assertAlmostEqual(nh.risk_based_budget(50_000), 343_448, delta=10)
        self.assertEqual(min(nh.MAX_BUDGET_PER_STOCK, nh.risk_based_budget(50_000)), 343_448)
        # 4종목 합계가 시드(166만) 안에 들어오고, 종목당 상한 35만 원을 넘지 않는다
        self.assertLessEqual(min(nh.MAX_BUDGET_PER_STOCK, nh.risk_based_budget(50_000)), 350_000)
        self.assertLessEqual(min(nh.MAX_BUDGET_PER_STOCK, nh.risk_based_budget(50_000)) * nh.MAX_HOLDINGS, nh.NH_SEED_KRW)
        # 동시위험: 9,960원 × 4 = 39,840원 ≤ 시드 2.5%(41,500원)
        self.assertAlmostEqual(nh.total_risk_limit_krw(), 41_500, delta=1)
        self.assertLessEqual(nh.risk_based_budget(50_000) * (nh.risk_per_position_pct() / 100.0) * nh.MAX_HOLDINGS,
                             nh.total_risk_limit_krw())

    def test_skip_single_share_high_price_stock(self):
        """예산으로 2주가 안 되는 고가주는 스킵, 2주 이상이면 매수"""
        orig = {"quote": nh.get_nh_quote_full, "trend": nh.check_5d_trend_and_surge,
                "bounce": nh.is_bounce_confirmed, "buywin": nh.is_buy_window,
                "order": nh.place_order, "cash": nh.get_holdings_and_cash,
                "strat": nh.entry_strategy_check_nh}
        placed = []
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 1.5)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")   # 매정 전략 필터는 별도 테스트
        nh.get_adaptive_scale = lambda track=None: (1.0, "정상100%")
        nh.place_order = lambda side, code, qty, price=0, reason="", **kw: (
            placed.append((side, code, qty, price)) or {"accepted": True, "filled_qty": qty,
                                                      "fill_price": float(price), "pending_qty": 0})
        try:
            # 고가주(300,000원): 한도 343,448 ÷ 300,000 = 1주 → 스킵(2주 미만)
            nh.get_nh_quote_full = lambda code: (300_000, 310_000, 295_000, 290_000, 1_000_000)
            bought = nh.scan_and_buy({}, {}, 10_000_000, candidates=[{"code": "005930", "name": "삼성전자"}])
            self.assertEqual(bought, 0, f"1주만 살 수 있는 고가주를 매수함: {placed}")
            self.assertEqual(placed, [])
            # 100,000원: 343,448 ÷ 100,000 = 3주 → 매수(35만 원 한도)
            nh.get_nh_quote_full = lambda code: (100_000, 103_500, 99_000, 97_000, 1_000_000)
            bought = nh.scan_and_buy({}, {}, 10_000_000, candidates=[{"code": "000660", "name": "SK하이닉스"}])
            self.assertEqual(bought, 1, f"2주 이상 가능한 종목이 막힘: {placed}")
            self.assertEqual(placed[0][2], 3)
        finally:
            nh.get_nh_quote_full = orig["quote"]
            nh.check_5d_trend_and_surge = orig["trend"]
            nh.is_bounce_confirmed = orig["bounce"]
            nh.is_buy_window = orig["buywin"]
            nh.place_order = orig["order"]
            nh.get_holdings_and_cash = orig["cash"]
            nh.entry_strategy_check_nh = orig["strat"]

    # ---------------- 공통: 원화 trailing_stop_price ----------------
    def test_trailing_stop_price_krw_tick_and_no_retreat(self):
        self.assertEqual(nh.floor_to_krx_tick(10_678.9), 10_670)
        self.assertEqual(nh.floor_to_krx_tick(2_047), 2_045)
        self.assertEqual(nh.floor_to_krx_tick(234_567), 234_500)
        st = {"half_sold": True, "trailing_active": True, "peak_pnl": 8.0}
        stop = nh._resolve_trailing_stop_price(st, 10_123.0)
        self.assertEqual(stop, 10_670)          # 10,123 × 1.055 = 10,679.8 → 호가 10원 내림
        self.assertEqual(st["trailing_stop_price"], 10_670)
        nh.trailing_state["005930"] = st
        nh.save_state("2026-12-01")
        with open(nh.STATE_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["trailing_state"]["005930"]["trailing_stop_price"], 10_670)
        # 고점이 낮게 복원돼도(후보 10,570) 저장된 기준가 아래로 내려가지 않는다
        restored = {"half_sold": True, "trailing_active": True, "peak_pnl": 6.5,
                    "trailing_stop_price": 10_670}
        self.assertEqual(nh._resolve_trailing_stop_price(restored, 10_123.0), 10_670)

    def test_trailing_sell_uses_krw_stop_price(self):
        """원화 기준가(10,670) 아래로 내려가면 매도 — % 기준(4.5%)만으로는 걸리지 않는 지점"""
        nh.DRY_RUN = True
        nh.trailing_state["005930"] = {"half_sold": True, "trailing_active": True,
                                       "peak_pnl": 8.0, "trailing_stop_price": 10_670}
        orig_quote = nh.get_nh_quote
        nh.get_nh_quote = lambda code: (10_600, 10_700)
        try:
            nh.monitor_positions({"005930": {"qty": 3, "avg_price": 10_123.0}})
        finally:
            nh.get_nh_quote = orig_quote
        self.assertTrue(any("트레일링" in t for t in nh.daily_trades), nh.daily_trades)
        self.assertEqual(nh.trailing_state["005930"]["trailing_stop_price"], 10_670)


class NhReviewPatchTest(unittest.TestCase):
    """부이(#229)·키링·큐 리뷰 반영분: 분봉 누적거래량 차분 / NaN 시세 방어 /
    매도 전 매수 미체결 대사(덮어쓰기 방지) / 보유 0개 시세 실패 차단 / 긴급매도 쿨다운 예외."""

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "DRY_RUN": nh.DRY_RUN,
            "requests": nh.requests, "LOCK_FILE": nh.LOCK_FILE, "USE_MOCK": nh.USE_MOCK,
            "call": nh.call,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_patch_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.LOCK_FILE = os.path.join(self.tmpdir, "locks", "nh_bot.lock")
        nh.DRY_RUN = True
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.last_order_ts.clear()
        nh._prev_scan_prices.clear()
        nh._MINUTE_BAR_CACHE.clear()
        nh._MINUTE_BAR_SOURCE.clear()
        nh._NH_MINUTE_INSUFFICIENT.clear()
        nh.daily_trades.clear()
        nh.daily_buys = 0
        nh.daily_stop_losses = 0
        nh.daily_realized_pnl_krw = 0.0
        nh.consecutive_price_failures = 0

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)

    # ---------------- 5번: 네이버 분봉 거래량 ----------------
    @staticmethod
    def _naver_rows(vols, last_open=9_990.0, last_close=10_100.0):
        rows = []
        for i, v in enumerate(vols):
            if i == len(vols) - 2:
                op, cp, hp = last_open, last_close, last_close
            else:
                op = cp = hp = 10_000.0
            rows.append({"localDateTime": f"2026120111{i:02d}00", "openPrice": op,
                         "highPrice": hp, "currentPrice": cp,
                         "accumulatedTradingVolume": v})
        return rows

    def _serve(self, rows):
        class _Resp:
            def json(self_inner):
                return rows
        nh.requests = types.SimpleNamespace(get=lambda url, headers=None, timeout=5: _Resp())

    def test_naver_cumulative_volume_is_diffed_before_1_2x_check(self):
        """누적거래량 응답이면 직전 봉 차분으로 바꿔 1.2배 비교가 의미를 갖게 한다"""
        # 누적: 1000→1100→1200→1300→1400→1520→1560 (마지막 분 120, 그 전 분 100)
        cum = [1000, 1100, 1200, 1300, 1400, 1520, 1560]
        self._serve(self._naver_rows(cum))
        bars = nh._bars_from_naver("005930")
        self.assertEqual([b["vol"] for b in bars], [1000, 100, 100, 100, 100, 120, 40])

        self._serve(self._naver_rows(cum))
        nh._MINUTE_BAR_CACHE.clear()
        nh._prev_scan_prices["005930"] = (10_100, time.time())
        self.assertTrue(nh.is_bounce_confirmed("005930", 10_100),
                        "누적거래량 차분 후 1.2배 조건을 만족하는데 불통과")

        # 누적이지만 마지막 분 거래량이 직전 분과 같은 경우 → 1.2배 미달로 통과되지 않는다
        cum2 = [1000, 1100, 1200, 1300, 1400, 1500, 1510]
        self._serve(self._naver_rows(cum2))
        nh._MINUTE_BAR_CACHE.clear()
        nh._prev_scan_prices["005930"] = (10_100, time.time())
        self.assertFalse(nh.is_bounce_confirmed("005930", 10_100),
                         "누적거래량을 그대로 비교해 거래량 조건이 무력화됨")

    def test_naver_per_bar_volume_not_modified(self):
        """실측대로 봉별(증감 반복) 거래량이면 값을 그대로 파생해 쓴다"""
        per_bar = [786_535, 151_299, 89_240, 37_344, 17_316, 26_420, 1_236]
        self._serve(self._naver_rows(per_bar))
        bars = nh._bars_from_naver("005930")
        self.assertEqual([b["vol"] for b in bars], [float(v) for v in per_bar])

    # ---------------- 3번: NaN 시세 방어 ----------------
    def test_nan_quote_skips_judgement_and_counts_failure(self):
        for bad in (float("nan"), float("inf"), 0, -1):
            nh.consecutive_price_failures = 0
            orig = nh.get_nh_quote
            nh.get_nh_quote = lambda code: (bad, 0)
            nh.bot_managed_qty["005930"] = 5
            try:
                nh.monitor_positions({"005930": {"qty": 5, "avg_price": 10_000.0}})
            finally:
                nh.get_nh_quote = orig
            self.assertEqual(nh.consecutive_price_failures, 1, f"시세 {bad!r} 실패 카운터")
            self.assertFalse(any("매도" in t for t in nh.daily_trades), f"시세 {bad!r}로 매도 판단")

    def test_nan_fill_price_rejected_and_to_amount_safe(self):
        self.assertEqual(nh.to_amount("NaN"), 0)
        self.assertEqual(nh.to_amount("inf"), 0)
        self.assertEqual(nh.to_amount("1,234"), 1234)
        self.assertEqual(nh.record_fill("005930", "buy", 5, float("nan")), 0)
        self.assertNotIn("005930", nh.bot_managed_qty)

    # ---------------- 4번: 보유 0개 시세 실패 차단 ----------------
    def test_quote_failures_block_buys_with_zero_holdings(self):
        orig = (nh.get_nh_quote_full, nh.is_buy_window, nh.is_market_panic)
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        nh.get_nh_quote_full = lambda code: (0, 0, 0, 0, 0)
        try:
            nh.scan_and_buy({}, {}, 10_000_000,
                            candidates=[{"code": c, "name": c} for c in ("005930", "000660", "035420")])
            self.assertGreaterEqual(nh.consecutive_price_failures, nh.MAX_QUOTE_FAILURES,
                                    f"보유 0개인데 실패 카운터 {nh.consecutive_price_failures}")
            bought = nh.scan_and_buy({}, {}, 10_000_000, candidates=[{"code": "051910", "name": "LG화학"}])
            self.assertEqual(bought, 0, "시세 장애 상태인데 신규 매수")
        finally:
            nh.get_nh_quote_full, nh.is_buy_window, nh.is_market_panic = orig

    # ---------------- 1·2번: 매도 전 매수 미체결 대사 ----------------
    def _seed_buy_pending(self, order_no="B1", qty=5):
        nh.pending_orders["005930"] = {
            "side": "buy", "qty": qty, "remaining_qty": qty, "filled_qty": 0,
            "ts": time.time(), "order_no": order_no, "price_ref": 10_000.0,
            "avg_price": 0.0, "before_qty": None, "reason": "테스트매수",
            "status": nh.ORDER_STATUS_ACCEPTED, "intent_id": "SUB-BUY-005930-1",
            "is_stop_loss": False, "stop_loss_counted": False,
        }

    def test_sell_proceeds_when_buy_unfilled_still_open(self):
        """부이 #310: 매수 미체결이 계좌에 남아 있어도 손절 매도는 진행하고, 매수 추적은 보존 목록으로 옮긴다."""
        nh.DRY_RUN = False
        self._seed_buy_pending()
        sent = []
        orig = (nh.fetch_unfilled_rows, nh.call, nh.save_state, nh.confirm_pending_order, nh.status_of)
        nh.fetch_unfilled_rows = lambda: [{"iem_cd": "005930", "sby_dit_cd_nm": "매수 주문",
                                           "orr_qty": "5", "ny_cns_qty": "5", "itg_orr_no": "B1"}]
        nh.call = lambda path, payload=None, **kw: (sent.append(path) or {"Output_0": {"mkt_orr_no": "S1"}})
        nh.status_of = lambda res: ("00000", "성공")
        nh.save_state = lambda *a, **k: None
        nh.confirm_pending_order = lambda code, before_qty=None, out=None: out
        try:
            out = nh.place_order("sell", "005930", 5, price=0, reason="손절 -3.0%",
                                 ref_price=9_700.0, avg_price=10_000.0)
        finally:
            (nh.fetch_unfilled_rows, nh.call, nh.save_state, nh.confirm_pending_order, nh.status_of) = orig
        self.assertTrue(out["accepted"], f"매수 미체결을 이유로 손절 매도가 막힘: {out}")
        self.assertTrue(any("cashSell" in p for p in sent), f"매도 주문이 전송되지 않음: {sent}")
        self.assertEqual(nh.pending_orders["005930"]["side"], "sell", "매도 추적이 등록되지 않음")
        self.assertEqual(nh.parked_buy_orders.get("005930", {}).get("side"), "buy", "매수 추적이 보존되지 않음")
        self.assertEqual(nh.parked_buy_orders["005930"]["order_no"], "B1", "보존한 매수 주문번호가 유실됨")

    def test_sell_proceeds_when_unfilled_query_unknown(self):
        """부이 #310: 계좌 미체결 조회가 실패해도 손절은 나가야 한다 → 매수 추적 보존 후 매도 진행."""
        nh.DRY_RUN = False
        self._seed_buy_pending()
        sent = []
        orig = (nh.fetch_unfilled_rows, nh.call, nh.save_state, nh.confirm_pending_order, nh.status_of)
        nh.fetch_unfilled_rows = lambda: None      # 조회 불가 = 알 수 없음
        nh.call = lambda path, payload=None, **kw: (sent.append(path) or {"Output_0": {"mkt_orr_no": "S2"}})
        nh.status_of = lambda res: ("00000", "성공")
        nh.save_state = lambda *a, **k: None
        nh.confirm_pending_order = lambda code, before_qty=None, out=None: out
        try:
            out = nh.place_order("sell", "005930", 5, price=0, reason="손절 -3.0%",
                                 ref_price=9_700.0, avg_price=10_000.0)
        finally:
            (nh.fetch_unfilled_rows, nh.call, nh.save_state, nh.confirm_pending_order, nh.status_of) = orig
        self.assertTrue(out["accepted"], f"조회 실패를 이유로 손절 매도가 막힘: {out}")
        self.assertTrue(any("cashSell" in p for p in sent), "매도 주문이 전송되지 않음")
        self.assertIn("005930", nh.parked_buy_orders, "매수 추적이 보존되지 않음")

    def test_duplicate_sell_pending_blocks_second_sell(self):
        """같은 종목에 살아있는 매도 추적이 있으면 중복 매도는 막는다(부이 #310)."""
        nh.DRY_RUN = False
        nh.pending_orders["005930"] = {
            "side": "sell", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
            "ts": time.time(), "order_no": "S9", "price_ref": 9_800.0, "avg_price": 10_000.0,
            "before_qty": 5, "reason": "손절 -2.6%", "status": nh.ORDER_STATUS_ACCEPTED,
            "intent_id": "SUB-SELL-1", "is_stop_loss": True, "stop_loss_counted": False,
        }
        sent = []
        orig = (nh.call, nh.save_state)
        nh.call = lambda path, payload=None, **kw: (sent.append(path) or {})
        nh.save_state = lambda *a, **k: None
        try:
            out = nh.place_order("sell", "005930", 5, price=0, reason="손절 -3.0%",
                                 ref_price=9_700.0, avg_price=10_000.0)
        finally:
            nh.call, nh.save_state = orig
        self.assertTrue(out.get("blocked"), f"중복 매도가 차단되지 않음: {out}")
        self.assertEqual(sent, [], "매도 중복 주문을 보냄")
        self.assertEqual(nh.pending_orders["005930"]["order_no"], "S9", "기존 매도 추적이 덮어써짐")
        self.assertFalse(nh.guard_pending_overwrite("005930", "sell", "SUB-NEW"), "가드가 매도 중복을 허용")

    def test_parked_buy_fill_recorded_and_cleared(self):
        """보존한 매수 추적은 체결/취소가 확정되면 그때 체결분을 반영하고 정리한다."""
        nh.DRY_RUN = True
        nh.parked_buy_orders["005930"] = {
            "side": "buy", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
            "ts": time.time(), "order_no": "B9", "price_ref": 10_000.0, "avg_price": 0.0,
            "before_qty": None, "reason": "t", "status": nh.ORDER_STATUS_ACCEPTED,
            "intent_id": "SUB-BUY-9", "is_stop_loss": False, "stop_loss_counted": False,
        }
        orig = nh.query_order_fill
        nh.query_order_fill = lambda code, order_no, qty: {
            "filled_qty": 5, "fill_price": 10_000.0, "remaining_qty": 0, "source": "테스트"}
        try:
            done = nh.reconcile_parked_buy_orders()
        finally:
            nh.query_order_fill = orig
        self.assertEqual(done, 1, "보존 매수 추적 정리 건수")
        self.assertNotIn("005930", nh.parked_buy_orders, "종료된 보존 추적이 남음")
        self.assertEqual(nh.bot_managed_qty.get("005930"), 5, "보존 추적의 체결이 반영되지 않음")

    def test_parked_buy_kept_while_still_open(self):
        """보존한 매수 주문이 계좌에 살아 있으면 버리지 않고 유지한다."""
        nh.DRY_RUN = True
        nh.parked_buy_orders["005930"] = {
            "side": "buy", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
            "ts": time.time(), "order_no": "B7", "price_ref": 10_000.0, "avg_price": 0.0,
            "before_qty": None, "reason": "t", "status": nh.ORDER_STATUS_ACCEPTED,
            "intent_id": "SUB-BUY-7", "is_stop_loss": False, "stop_loss_counted": False,
        }
        orig = (nh.query_order_fill, nh.fetch_unfilled_rows)
        nh.query_order_fill = lambda code, order_no, qty: None
        nh.fetch_unfilled_rows = lambda: [{"iem_cd": "005930", "sby_dit_cd_nm": "매수 주문",
                                           "orr_qty": "5", "ny_cns_qty": "5", "itg_orr_no": "B7"}]
        try:
            done = nh.reconcile_parked_buy_orders()
        finally:
            nh.query_order_fill, nh.fetch_unfilled_rows = orig
        self.assertEqual(done, 0)
        self.assertIn("005930", nh.parked_buy_orders, "살아있는 보존 매수 추적을 지움")
        # 보존 중인 종목은 신규 매수 후보에서도 제외된다(같은 종목 중복 매수 방지)
        self.assertGreaterEqual(nh.count_open_positions({}), 1, "보존 매수 추적이 한도 계산에서 빠짐")

    def test_sell_proceeds_after_buy_pending_reconciled(self):
        nh.DRY_RUN = False
        self._seed_buy_pending(order_no="B2")
        orig = (nh.fetch_unfilled_rows, nh.query_order_fill, nh.call,
                nh.save_state, nh.confirm_pending_order, nh.status_of)
        nh.fetch_unfilled_rows = lambda: []        # 계좌에 매수 미체결 없음(체결/취소 확정)
        nh.query_order_fill = lambda code, order_no, qty: {"filled_qty": 5, "fill_price": 10_000.0,
                                                           "remaining_qty": 0, "source": "테스트"}
        nh.call = lambda path, payload=None, **kw: {"rsp_cd": "00000", "rsp_msg": "성공",
                                                   "Output_0": {"mkt_orr_no": "S1"}}
        nh.status_of = lambda res: ("00000", "성공")
        nh.save_state = lambda *a, **k: None
        nh.confirm_pending_order = lambda code, before_qty=None, out=None: out
        try:
            out = nh.place_order("sell", "005930", 5, price=0, reason="손절 -3.0%",
                                 ref_price=9_700.0, avg_price=10_000.0)
        finally:
            (nh.fetch_unfilled_rows, nh.query_order_fill, nh.call,
             nh.save_state, nh.confirm_pending_order, nh.status_of) = orig
        self.assertTrue(out["accepted"], f"대사 완료 후 매도가 막힘: {out}")
        self.assertEqual(nh.bot_managed_qty.get("005930"), 5, "매수 체결분이 반영되지 않음")
        self.assertEqual(nh.pending_orders["005930"]["side"], "sell")

    def test_urgent_sell_skips_cooldown_but_respects_sell_pending(self):
        """긴급 매도(손절·장마감)는 180초 쿨다운 예외(의도된 설계), 매도 미체결은 여전히 차단"""
        nh.DRY_RUN = True
        nh.last_order_ts["005930"] = time.time()     # 방금 매수 → 180초 쿨다운 중
        out = nh.place_order("sell", "005930", 3, price=0, reason="손절 -3.0%",
                             ref_price=9_700.0, avg_price=10_000.0)
        self.assertTrue(out["accepted"], "쿨다운 중 긴급 손절이 막힘")

        nh.last_order_ts["005930"] = time.time()
        out2 = nh.place_order("sell", "005930", 3, price=0, reason="목표익절 +5.0%",
                              ref_price=10_500.0, avg_price=10_000.0)
        self.assertFalse(out2["accepted"], "일반 매도(익절)는 쿨다운에 막혀야 한다")

        # 매도 주문 자체가 이미 미체결이면 긴급 매도도 막힌다
        nh.pending_orders["005930"] = {"side": "sell", "qty": 3, "remaining_qty": 3, "filled_qty": 0,
                                       "ts": time.time(), "order_no": "S1", "status": nh.ORDER_STATUS_ACCEPTED,
                                       "is_stop_loss": True, "stop_loss_counted": False}
        out3 = nh.place_order("sell", "005930", 3, price=0, reason="손절 -4.0%",
                              ref_price=9_600.0, avg_price=10_000.0)
        self.assertFalse(out3["accepted"])

    def test_log_dir_is_pathlib_path(self):
        self.assertIsInstance(nh.LOG_DIR, pathlib.Path)
        nh.record_learning_outcome("005930", 1, "테스트")
        self.assertTrue((pathlib.Path(self.tmpdir) / "nh_learning_log.jsonl").exists())

    # ---------------- ⑬ 큐(#235) 경계조건 3건 ----------------
    def test_sell_blocked_when_unfilled_gone_but_fill_unverified(self):
        """미체결 목록에서 사라져도 체결내역·잔고 어느 쪽으로도 못 밝히면 pending을 지우지 않는다"""
        nh.DRY_RUN = False
        self._seed_buy_pending(order_no="B3")
        orig = (nh.fetch_unfilled_rows, nh.query_order_fill, nh.get_holdings, nh.save_state)
        nh.fetch_unfilled_rows = lambda: []
        nh.query_order_fill = lambda code, order_no, qty: None

        def _boom():
            raise RuntimeError("잔고 조회 실패(테스트)")
        nh.get_holdings = _boom
        nh.save_state = lambda *a, **k: None
        try:
            ok = nh.reconcile_buy_before_sell("005930")
        finally:
            (nh.fetch_unfilled_rows, nh.query_order_fill, nh.get_holdings, nh.save_state) = orig
        self.assertFalse(ok, "체결량을 모르는데 매도를 진행함")
        self.assertEqual(nh.pending_orders["005930"]["side"], "buy", "체결 미확인인데 pending 삭제")

    def test_sell_proceeds_after_balance_reconcile(self):
        """체결내역 조회가 실패해도 잔고 변화로 체결이 확정되면 반영 후 추적 정리"""
        nh.DRY_RUN = False
        self._seed_buy_pending(order_no="B4")
        nh.pending_orders["005930"]["before_qty"] = 0
        orig = (nh.fetch_unfilled_rows, nh.query_order_fill, nh.get_holdings, nh.save_state)
        nh.fetch_unfilled_rows = lambda: []
        nh.query_order_fill = lambda code, order_no, qty: None
        nh.get_holdings = lambda: {"005930": {"qty": 5, "avg_price": 10_000.0}}
        nh.save_state = lambda *a, **k: None
        try:
            ok = nh.reconcile_buy_before_sell("005930")
        finally:
            (nh.fetch_unfilled_rows, nh.query_order_fill, nh.get_holdings, nh.save_state) = orig
        self.assertTrue(ok, "잔고로 체결이 확정됐는데 매도를 막음")
        self.assertEqual(nh.bot_managed_qty.get("005930"), 5, "체결 5주 미반영")
        self.assertNotIn("005930", nh.pending_orders)

    def test_negative_balance_change_fails_closed_keeps_pending(self):
        """키링 #242: 잔고가 주문과 반대 방향으로 변하면(new_fill < 0) 종료 확정 금지 → pending 보존·매도 보류"""
        import io
        from contextlib import redirect_stdout

        nh.DRY_RUN = False
        self._seed_buy_pending(order_no="B242")
        nh.pending_orders["005930"]["before_qty"] = 5
        orig = (nh.fetch_unfilled_rows, nh.query_order_fill, nh.get_holdings, nh.save_state)
        nh.fetch_unfilled_rows = lambda: []
        nh.query_order_fill = lambda code, order_no, qty: None
        nh.get_holdings = lambda: {"005930": {"qty": 3, "avg_price": 10_000.0}}   # 매수인데 2주 감소
        nh.save_state = lambda *a, **k: None
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                res = nh.reconcile_closed_order_with_balance("005930", nh.pending_orders["005930"])
                ok = nh.reconcile_buy_before_sell("005930")
        finally:
            (nh.fetch_unfilled_rows, nh.query_order_fill, nh.get_holdings, nh.save_state) = orig
        self.assertEqual(res, (False, 0), f"방향 불일치인데 종료 확정(True)을 반환함: {res}")
        self.assertIn("방향불일치", buf.getvalue(), "방향 불일치 로그가 없음")
        self.assertFalse(ok, "방향 불일치인데 매도로 진행함")
        self.assertEqual(nh.pending_orders["005930"]["side"], "buy", "방향 불일치인데 pending 삭제")
        self.assertEqual(nh.bot_managed_qty.get("005930", 0), 0, "잔고 감소를 매수 체결로 반영함")

    def test_negative_balance_change_stale_pending_promoted_uncertain(self):
        """키링 #242: 방향 불일치는 체결 미확인으로 보고, 오래되면 pending 유지 + uncertain(수동 대사) 승격"""
        import io
        from contextlib import redirect_stdout

        nh.DRY_RUN = False
        nh.pending_orders["005930"] = {
            "side": "buy", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
            "ts": time.time() - nh.PENDING_STALE_SEC * 3, "order_no": "GONE242",
            "price_ref": 10_000.0, "avg_price": 0.0, "before_qty": 5,
            "reason": "테스트", "status": nh.ORDER_STATUS_ACCEPTED,
        }
        orig = (nh.fetch_unfilled_rows, nh.query_order_fill, nh.get_holdings, nh.save_state)
        nh.fetch_unfilled_rows = lambda: []
        nh.query_order_fill = lambda code, order_no, qty: None
        nh.get_holdings = lambda: {"005930": {"qty": 0, "avg_price": 10_000.0}}   # 반대 방향(5주 감소)
        nh.save_state = lambda *a, **k: None
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                nh.confirm_pending_order("005930")
        finally:
            (nh.fetch_unfilled_rows, nh.query_order_fill, nh.get_holdings, nh.save_state) = orig
        info = nh.pending_orders.get("005930")
        self.assertIsNotNone(info, "방향 불일치인데 pending을 삭제함")
        self.assertEqual(info.get("status"), nh.ORDER_STATUS_UNCERTAIN, f"불확실 잠금 미적용: {info}")
        self.assertIn("수동대사필요", buf.getvalue(), "수동 대사 경고가 없음")

    def test_zero_balance_change_still_confirms_close(self):
        """부이 #267: 잔고 변화 0만으로는 종료를 확정하지 않는다(fail-closed·pending 보존).

        취소·미체결 종료일 수도 있지만, 주문 ID별 체결/취소 확정 증거 없이 pending을 지우면
        그 주문의 체결을 영영 놓친다 → (False, 0) 반환 + uncertain/수동 대사 경로로 남긴다.
        """
        import io
        from contextlib import redirect_stdout

        nh.DRY_RUN = False
        self._seed_buy_pending(order_no="B243")
        nh.pending_orders["005930"]["before_qty"] = 5
        orig = nh.get_holdings
        nh.get_holdings = lambda: {"005930": {"qty": 5, "avg_price": 10_000.0}}
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                res = nh.reconcile_closed_order_with_balance("005930", nh.pending_orders["005930"])
        finally:
            nh.get_holdings = orig
        self.assertEqual(res, (False, 0), f"잔고 무변화만으로 종료를 확정함: {res}")
        self.assertIn("종료미확정", buf.getvalue(), "fail-closed 로그 없음")

    def test_stale_pending_kept_without_fill_evidence(self):
        """stale + 미체결 목록에 없어도 체결량을 모르면 pending 삭제 대신 불확실 잠금 유지"""
        nh.DRY_RUN = False
        nh.pending_orders["005930"] = {
            "side": "buy", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
            "ts": time.time() - nh.PENDING_STALE_SEC * 3, "order_no": "GONE",
            "price_ref": 10_000.0, "avg_price": 0.0, "before_qty": None,
            "reason": "테스트", "status": nh.ORDER_STATUS_ACCEPTED,
        }
        orig = (nh.fetch_unfilled_rows, nh.query_order_fill, nh.get_holdings, nh.save_state)
        nh.fetch_unfilled_rows = lambda: []
        nh.query_order_fill = lambda code, order_no, qty: None

        def _boom():
            raise RuntimeError("잔고 조회 실패(테스트)")
        nh.get_holdings = _boom
        nh.save_state = lambda *a, **k: None
        try:
            nh.confirm_pending_order("005930")
        finally:
            (nh.fetch_unfilled_rows, nh.query_order_fill, nh.get_holdings, nh.save_state) = orig
        info = nh.pending_orders.get("005930")
        self.assertIsNotNone(info, "체결량 확인 없이 pending을 삭제함")
        self.assertEqual(info.get("status"), nh.ORDER_STATUS_UNCERTAIN, f"불확실 잠금 미적용: {info}")

    def test_sync_unfilled_preserves_stop_loss_metadata(self):
        """거래소 미체결 복원에서 기존 손절 메타데이터(is_stop_loss·reason·집계 여부)를 보존"""
        nh.pending_orders["005930"] = {
            "side": "sell", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
            "ts": time.time(), "order_no": "S0", "price_ref": 70_000.0, "avg_price": 72_000.0,
            "before_qty": 5, "reason": "손절 -2.80%", "status": nh.ORDER_STATUS_ACCEPTED,
            "intent_id": "SUB-SELL-005930-1", "is_stop_loss": True, "stop_loss_counted": True,
        }
        orig = nh.fetch_unfilled_rows
        nh.fetch_unfilled_rows = lambda: [{"iem_cd": "005930", "sby_dit_cd_nm": "매도 주문",
                                           "orr_qty": "5", "tot_cns_qty": "0", "ny_cns_qty": "5",
                                           "itg_orr_no": "S9", "orr_pr": "70,000"}]
        try:
            n = nh.sync_unfilled_orders_from_account()
        finally:
            nh.fetch_unfilled_rows = orig
        self.assertEqual(n, 1)
        info = nh.pending_orders["005930"]
        self.assertTrue(info["is_stop_loss"], f"손절 메타 유실: {info}")
        self.assertTrue(info["stop_loss_counted"], f"손절 집계 상태 유실: {info}")
        self.assertEqual(info["reason"], "손절 -2.80%")
        self.assertEqual(info["before_qty"], 5)
        self.assertEqual(info["avg_price"], 72_000.0)

    def test_scan_stops_when_quote_failure_limit_reached(self):
        """스캔 중 시세 실패가 MAX_QUOTE_FAILURES에 달하면 남은 후보 순회를 즉시 중단"""
        orig = (nh.get_nh_quote_full, nh.is_buy_window, nh.is_market_panic)
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        calls = []

        def _fail(code):
            calls.append(code)
            return (0, 0, 0, 0, 0)
        nh.get_nh_quote_full = _fail
        nh.consecutive_price_failures = 0
        try:
            nh.scan_and_buy({}, {}, 10_000_000,
                            candidates=[{"code": c, "name": c} for c in
                                        ("005930", "000660", "035420", "051910", "005380")])
        finally:
            nh.get_nh_quote_full, nh.is_buy_window, nh.is_market_panic = orig
        self.assertEqual(len(calls), nh.MAX_QUOTE_FAILURES,
                         f"실패 한도 후에도 후보를 계속 순회: {calls}")

    def test_fee_text_matches_fee_constants(self):
        """수수료 안내 문구와 계산 상수 일치(왕복 0.02% + 매도세 0.20% = 0.22%)"""
        self.assertAlmostEqual(nh.NH_FEE_RATE_PER_SIDE * 2 * 100.0, 0.02, places=6)
        self.assertAlmostEqual(nh.NH_COST_PCT, 0.22, places=6)
        src = inspect.getsource(nh)
        self.assertNotIn("왕복 수수료 0.03%", src, "0.03% 혼재 문구 미정리")
        self.assertNotIn("비용 0.23%", src, "0.23% 혼재 문구 미정리")
        self.assertNotIn("2.73%", src, "2.73% 혼재 문구 미정리")


class NhQueue247Test(unittest.TestCase):
    """셋톡 큐(#247·#248) 잔여 지적 2건.

    ① 잔고 대사 체결량을 주문 남은 수량으로 상한 대조(초과분은 봇 보유·손익에 귀속 금지,
       단 매도/손절 전 매수 대사가 무한 보류되지 않게 상한까지만 반영하고 진행·경고)
    ② NH 잔고 대사 경로에서 손절 횟수(daily_stop_losses) 누락·중복 없이 1회 집계
    """

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "LOCK_FILE": nh.LOCK_FILE,
            "DRY_RUN": nh.DRY_RUN, "get_holdings": nh.get_holdings, "save_state": nh.save_state,
            "fetch_unfilled_rows": nh.fetch_unfilled_rows, "query_order_fill": nh.query_order_fill,
            "balance_based_fill": nh.balance_based_fill,
            "record_learning_outcome": nh.record_learning_outcome,
            "ORDER_FILL_WAIT_SEC": nh.ORDER_FILL_WAIT_SEC,
            "ORDER_FILL_RETRIES": nh.ORDER_FILL_RETRIES,
            "ORDER_FILL_RETRY_INTERVAL_SEC": nh.ORDER_FILL_RETRY_INTERVAL_SEC,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_q247_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.LOCK_FILE = os.path.join(self.tmpdir, "locks", "nh_bot.lock")
        nh.DRY_RUN = False                      # 계좌 접근 허용 경로(실호출은 전부 스텁)
        nh.ORDER_FILL_WAIT_SEC = 0
        nh.ORDER_FILL_RETRIES = 1
        nh.ORDER_FILL_RETRY_INTERVAL_SEC = 0
        nh.save_state = lambda *a, **k: None
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.last_order_ts.clear()
        nh.daily_trades.clear()
        nh.daily_stop_loss_codes.clear()
        nh.daily_buys = 0
        nh.daily_stop_losses = 0
        nh.daily_realized_pnl_krw = 0.0
        nh.record_learning_outcome = lambda *a, **k: None   # 학습 로그 파일 미기록

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)
        # 다음 테스트 클래스로 상태가 새지 않게 전역 상태를 비운다(손절 종목·pending 잔존 방지)
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.last_order_ts.clear()
        nh.daily_trades.clear()
        nh.daily_stop_loss_codes.clear()
        nh.daily_buys = 0
        nh.daily_stop_losses = 0
        nh.daily_realized_pnl_krw = 0.0

    def _seed(self, side="buy", qty=5, is_stop_loss=False, before_qty=0, avg_price=0.0,
              age_sec=0.0):
        nh.pending_orders["005930"] = {
            "side": side, "qty": qty, "remaining_qty": qty, "filled_qty": 0,
            "ts": time.time() - age_sec, "order_no": "Q247", "price_ref": 10_000.0,
            "avg_price": avg_price, "before_qty": before_qty,
            "reason": "손절 -3.00%" if is_stop_loss else "테스트매수",
            "status": nh.ORDER_STATUS_ACCEPTED, "intent_id": "SUB-Q247",
            "is_stop_loss": is_stop_loss, "stop_loss_counted": False,
        }
        return nh.pending_orders["005930"]

    @staticmethod
    def _holdings(qty):
        return lambda: {"005930": {"qty": qty, "avg_price": 10_000.0}}

    # ---------------- ① 수량 상한 대조 ----------------
    def test_balance_fill_over_remaining_capped_and_warns(self):
        """잔고 변화 8주 > 주문 5주(수동 매수 3주 혼입) → 5주만 반영·경고·종료는 확정"""
        import io
        from contextlib import redirect_stdout

        self._seed(qty=5, before_qty=0)
        nh.get_holdings = self._holdings(8)
        buf = io.StringIO()
        with redirect_stdout(buf):
            ok, applied = nh.reconcile_closed_order_with_balance("005930", nh.pending_orders["005930"])
        log = buf.getvalue()
        self.assertTrue(ok, "잔고 무변화가 아닌데 종료 확정을 막음(매도가 영원히 보류됨)")
        self.assertEqual(applied, 5, f"초과분까지 이 주문 체결로 반영: {applied}")
        self.assertEqual(nh.bot_managed_qty.get("005930"), 5, f"봇 보유 부풀림: {nh.bot_managed_qty}")
        self.assertEqual(nh.pending_orders["005930"]["filled_qty"], 5)
        self.assertIn("수량초과경고", log, f"초과 경고 로그 없음: {log!r}")
        self.assertTrue(any("수량초과경고" in str(t) for t in nh.daily_trades), nh.daily_trades)

    def test_balance_overflow_before_sell_proceeds_capped(self):
        """매도/손절 전 매수 대사: 상한 초과라도 매수 취소가 종료 확인됐다면 상한 반영 후 매도 진행"""
        import io
        from contextlib import redirect_stdout

        self._seed(qty=5, before_qty=0)
        nh.fetch_unfilled_rows = lambda: []
        nh.query_order_fill = lambda code, order_no, qty: None
        nh.get_holdings = self._holdings(9)          # 주문 5주보다 4주 더 늘어 있음
        buf = io.StringIO()
        with redirect_stdout(buf):
            ok = nh.reconcile_buy_before_sell("005930")
        log = buf.getvalue()
        self.assertTrue(ok, "상한 초과에서 매도가 영원히 보류됨(손절 불가)")
        self.assertEqual(nh.bot_managed_qty.get("005930"), 5, f"초과분까지 반영: {nh.bot_managed_qty}")
        self.assertNotIn("005930", nh.pending_orders, "종료 확인됐는데 매수 추적이 남음")
        self.assertIn("수량초과경고", log, f"초과 경고 로그 없음: {log!r}")

    def test_balance_fill_within_remaining_not_capped(self):
        """잔고 변화가 주문 남은 수량 이내(4주 ≤ 5주)면 기존처럼 그대로 반영·경고 없음"""
        import io
        from contextlib import redirect_stdout

        self._seed(qty=5, before_qty=0)
        nh.get_holdings = self._holdings(4)
        buf = io.StringIO()
        with redirect_stdout(buf):
            ok, applied = nh.reconcile_closed_order_with_balance("005930", nh.pending_orders["005930"])
        self.assertTrue(ok)
        self.assertEqual(applied, 4)
        self.assertEqual(nh.bot_managed_qty.get("005930"), 4)
        self.assertNotIn("수량초과경고", buf.getvalue(), "정상 체결인데 초과 경고")

    def test_confirm_pending_balance_overflow_capped(self):
        """confirm_pending_order의 잔고 대조(잔고대조 소스) 경로도 수량 상한을 지킨다"""
        import io
        from contextlib import redirect_stdout

        self._seed(qty=5, before_qty=0)
        nh.query_order_fill = lambda code, order_no, qty: None
        nh.get_holdings = self._holdings(12)           # 잔고로는 12주 체결로 보이지만 주문은 5주
        buf = io.StringIO()
        with redirect_stdout(buf):
            out = nh.confirm_pending_order("005930")
        self.assertEqual(nh.bot_managed_qty.get("005930"), 5, f"봇 보유 부풀림: {nh.bot_managed_qty}")
        self.assertEqual(out.get("filled_qty"), 5, f"반영 수량 {out}")
        self.assertIn("수량초과경고", buf.getvalue())

    # ---------------- ② 손절 집계 누락 방지 ----------------
    def test_balance_reconcile_counts_stop_loss_once(self):
        """손절 매도가 잔고 대사로 확정돼도 오늘 손절 1회 집계(중복 없음)"""
        import io
        from contextlib import redirect_stdout

        info = self._seed(side="sell", qty=5, is_stop_loss=True, before_qty=5, avg_price=10_000.0)
        nh.get_holdings = self._holdings(0)            # 5주 → 0주 (손절 매도 5주 전량 체결)
        buf = io.StringIO()
        with redirect_stdout(buf):
            ok, applied = nh.reconcile_closed_order_with_balance("005930", info)
        self.assertTrue(ok)
        self.assertEqual(applied, 5)
        self.assertEqual(nh.daily_stop_losses, 1, f"잔고 대사 손절 집계 누락: {nh.daily_stop_losses}")
        self.assertTrue(info["stop_loss_counted"])
        self.assertIn("005930", nh.daily_stop_loss_codes)
        self.assertIn("손절카운트", buf.getvalue())
        # 같은 주문이 다른 경로에서 다시 확정돼도 중복 집계되지 않는다
        nh.count_stop_loss_once("005930", info, 5)
        self.assertEqual(nh.daily_stop_losses, 1, "손절 중복 집계")

    def test_confirm_pending_balance_path_counts_stop_loss(self):
        """확인 경로 전체: 주문체결·단순 잔고대조가 빈 뒤 잔고 대사(reconcile)로 손절이 확정돼도 1회 집계"""
        import io
        from contextlib import redirect_stdout

        self._seed(side="sell", qty=5, is_stop_loss=True, before_qty=5, avg_price=10_000.0,
                   age_sec=nh.PENDING_STALE_SEC * 3)
        nh.fetch_unfilled_rows = lambda: []
        nh.query_order_fill = lambda code, order_no, qty: None
        nh.balance_based_fill = lambda *a, **k: None      # 이 단계 잔고 대조 실패 → reconcile 경로로
        nh.get_holdings = self._holdings(0)
        buf = io.StringIO()
        with redirect_stdout(buf):
            nh.confirm_pending_order("005930")
        self.assertEqual(nh.daily_stop_losses, 1,
                         f"잔고 대사로 손절이 확정됐는데 집계 누락: {nh.daily_stop_losses}")
        self.assertNotIn("005930", nh.pending_orders, "종료 확정 후에도 pending 잔존")
        self.assertIn("손절카운트", buf.getvalue())

    def test_buy_balance_reconcile_does_not_count_stop_loss(self):
        """매수(일반) 잔고 대사는 손절로 집계되지 않는다(오집계 방지)"""
        self._seed(qty=5, before_qty=0)
        nh.get_holdings = self._holdings(5)
        nh.reconcile_closed_order_with_balance("005930", nh.pending_orders["005930"])
        self.assertEqual(nh.daily_stop_losses, 0, "매수 체결을 손절로 집계함")


class NhMaejeongStrategyTest(unittest.TestCase):
    """매정 트레이더 전략집(Trend Standard Pro) 반영 검증.

    ① ATR(14) 기반 동적 1차 익절(tp1_pct 2.0~5.0% 클램프 · 계산 불가 시 3.0% 폴백)
    ② 1차 익절 후 본절 잠금(+0.3% 최소 바닥 · 트레일링 중 후퇴 금지)
    ③ Zero Lag MACD(12/26/12) + 직전 확정봉([-2]) 모멘텀 필터(데이터 부족 시 폴백, 조회 실패는 진입 보류)
    """

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "DRY_RUN": nh.DRY_RUN,
            "LOG_DIR_STR": str(nh.LOG_DIR), "get_nh_quote": nh.get_nh_quote,
            "place_order": nh.place_order, "fetch_daily": nh.fetch_daily_bars_naver,
            "is_eod": nh.is_eod_close_window,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_maejeong_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.DRY_RUN = True
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.last_order_ts.clear()
        nh.daily_trades.clear()
        nh._DAILY_BAR_CACHE.clear()
        self.sold = []
        nh.place_order = lambda side, code, qty, price=0, reason="", **kw: (
            self.sold.append((side, code, qty, reason))
            or {"accepted": True, "filled_qty": qty, "fill_price": float(kw.get("ref_price") or 0),
                "pending_qty": 0})

    def tearDown(self):
        for k, v in self.orig.items():
            if k == "LOG_DIR_STR":
                continue
            setattr(nh, k, v)
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.daily_trades.clear()
        nh._DAILY_BAR_CACHE.clear()

    @staticmethod
    def _bars(closes, width=2.0):
        return [{"open": c, "high": c + width, "low": c - width, "close": c} for c in closes]

    # ---------------- ③ Zero Lag MACD ----------------
    def test_zerolag_ema_matches_formula(self):
        vals = [100 + (i % 7) * 0.5 for i in range(60)]
        zl = nh.zerolag_ema(vals, 12)
        first = nh.ema_series(vals, 12)
        valid = [v for v in first if v is not None]
        second = nh._ema_running(valid, 12)
        self.assertEqual(len(zl), len(vals))
        self.assertAlmostEqual(zl[-1], 2.0 * first[-1] - second[-1], places=9)

    def test_zerolag_macd_uses_confirmed_bar_only(self):
        """진행 중인 봉([-1])이 아니라 직전 확정봉([-2]) 기준으로 판정해야 한다."""
        closes = [100 + (i % 11) * 0.8 for i in range(60)]
        m = nh.compute_zerolag_macd(closes)
        self.assertTrue(m.get("hist"), "MACD 계산 실패")
        base_ok, base_reason = nh.zerolag_macd_entry_ok(closes)
        expect_ok = bool(m["hist"][-2] > m["hist"][-3] or m["macd"][-2] < 0)
        self.assertEqual(base_ok, expect_ok, f"확정봉 판정 불일치: {base_reason}")
        # 마지막 봉(형성 중)만 크게 바꿔도 판정은 그대로여야 한다
        wild = list(closes)
        wild[-1] = closes[-1] * 1.35
        self.assertEqual(nh.zerolag_macd_entry_ok(wild)[0], base_ok,
                         "형성 중 봉([-1])이 필터 판정에 영향을 줌")

    def test_zerolag_macd_blocks_overheated_stall(self):
        """MACD가 과열(>0)인데 확정봉 모멘텀이 꺾이면 진입을 막는다."""
        overheated = [100 + i * 2.0 for i in range(55)] + [210.0] * 5
        ok, reason = nh.zerolag_macd_entry_ok(overheated)
        self.assertFalse(ok, f"과열 종목의 모멘텀 꺾임을 통과시킴: {reason}")
        self.assertIn("hist[-2]", reason)

    def test_zerolag_macd_allows_momentum_turn_up_or_not_overheated(self):
        """hist 상향 전환 또는 과열 아님(macd<0)이면 통과 — 둘 다 아닐 때만 막는다."""
        dip_then_accel = ([100 + i * 1.0 for i in range(50)]
                          + [150.0, 147.0, 146.0, 150.0, 156.0, 163.0, 171.0, 180.0])
        self.assertTrue(nh.zerolag_macd_entry_ok(dip_then_accel)[0],
                        "확정봉 모멘텀 상향 전환인데 막음")
        steady_down = [300 - i * 1.5 for i in range(60)]
        macd_state = nh.compute_zerolag_macd(steady_down)
        if macd_state and macd_state["macd"][-2] < 0:
            self.assertTrue(nh.zerolag_macd_entry_ok(steady_down)[0],
                            "과열 아님(macd<0) 조건이 적용되지 않음")

    def test_zerolag_macd_short_data_falls_back(self):
        ok, reason = nh.zerolag_macd_entry_ok([100.0 + i for i in range(10)])
        self.assertTrue(ok, f"데이터 부족은 기존 로직 폴백이어야 함: {reason}")
        self.assertIn("폴백", reason)

    # ---------------- ① ATR 1차 익절 ----------------
    def test_atr_tp1_clamped_between_2_and_5(self):
        low = self._bars([10_000] * 20, width=5.0)      # ATR 5원 → 0.05%×2.5 = 0.13% → 하한 2.60
        self.assertEqual(nh.atr_take_profit_pct(low, 10_000), 2.0)
        mid = self._bars([10_000] * 20, width=60.0)     # ATR 120원 → 1.2%×2.5 = 3.0%
        self.assertEqual(nh.atr_take_profit_pct(mid, 10_000), 3.0)
        high = self._bars([10_000] * 20, width=300.0)   # ATR 600원 → 6.0%×2.5 = 15% → 상한 5.0
        self.assertEqual(nh.atr_take_profit_pct(high, 10_000), 5.0)
        self.assertIsNone(nh.atr_take_profit_pct(self._bars([10_000] * 5), 10_000),
                          "봉 부족인데 ATR을 계산함")

    def test_entry_filter_stores_atr_tp1_and_fails_closed(self):
        closes = [100 + (i % 9) * 0.6 for i in range(60)]
        nh.fetch_daily_bars_naver = lambda code, count=60: self._bars(closes, width=40.0)
        ok, tp1, _ = nh.entry_strategy_check_nh("005930", 10_000)
        self.assertTrue(ok)
        self.assertTrue(2.0 <= tp1 <= 5.0, f"ATR 1차 익절이 범위를 벗어남: {tp1}")
        self.assertAlmostEqual(tp1, round(nh.compute_atr14(self._bars(closes, width=40.0))
                                         / 10_000 * 100 * 2.5, 2))
        # 일봉 조회 실패 → 진입 보류(fail-closed)
        nh.fetch_daily_bars_naver = lambda code, count=60: None
        ok, tp1, why = nh.entry_strategy_check_nh("005930", 10_000)
        self.assertFalse(ok, "일봉 조회 실패인데 진입 허용(fail-closed 위반)")
        self.assertEqual(tp1, nh.FIRST_TAKE_PROFIT_PCT)
        self.assertEqual(why, "일봉조회실패")
        # 봉 부족 → MACD 필터 폴백(허용) + ATR 불가 → 3.0% 폴백
        nh.fetch_daily_bars_naver = lambda code, count=60: self._bars(closes[:10], width=40.0)
        ok, tp1, _ = nh.entry_strategy_check_nh("005930", 10_000)
        self.assertTrue(ok)
        self.assertEqual(tp1, 3.0)

    def test_monitor_uses_stored_tp1_pct(self):
        """진입 시 고정한 tp1_pct(4.5%)를 기준으로 1차 익절한다(고정 3.0% 아님)"""
        nh.get_nh_quote = lambda code: (10_350, 10_400)      # +3.5%
        nh.trailing_state["005930"] = {"half_sold": False, "trailing_active": False,
                                       "peak_pnl": 3.5, "tp1_pct": 4.5}
        nh.monitor_positions({"005930": {"qty": 4, "avg_price": 10_000.0}})
        self.assertEqual(self.sold, [], f"tp1(4.5%) 미도달인데 1차 익절함: {self.sold}")
        nh.get_nh_quote = lambda code: (10_470, 10_500)      # +4.7%
        nh.trailing_state["005930"] = {"half_sold": False, "trailing_active": False,
                                       "peak_pnl": 3.5, "tp1_pct": 4.5}
        nh.monitor_positions({"005930": {"qty": 4, "avg_price": 10_000.0}})
        self.assertEqual(len(self.sold), 1, f"tp1 도달인데 1차 익절 없음: {self.sold}")
        self.assertIn("1차익절", self.sold[0][3])
        self.assertTrue(nh.trailing_state["005930"]["half_sold"])

    # ---------------- ② 본절 잠금 ----------------
    def test_bep_lock_floor_after_half_sold(self):
        st = {"half_sold": True, "trailing_active": True, "peak_pnl": 1.0}
        self.assertAlmostEqual(nh._resolve_trail_floor(st), nh.BEP_LOCK_PCT, places=6)
        self.assertAlmostEqual(st["trail_floor"], nh.BEP_LOCK_PCT, places=6)
        # 고점이 낮아져도(추적 중) 0.3% 아래로 내려가지 않는다
        st["peak_pnl"] = -0.5
        self.assertAlmostEqual(nh._resolve_trail_floor(st), nh.BEP_LOCK_PCT, places=6)
        # 원화 기준가도 평단×1.003으로 계산된다
        stop = nh._resolve_trailing_stop_price({"half_sold": True, "peak_pnl": 1.0}, 10_000.0)
        self.assertEqual(stop, nh.floor_to_krx_tick(10_030.0))

    def test_bep_lock_not_applied_before_half_sold(self):
        st = {"half_sold": False, "trailing_active": False, "peak_pnl": 0.2}
        floor = nh._resolve_trail_floor(st)
        self.assertAlmostEqual(floor, 0.2 - nh.TRAILING_DROP_PCT, places=6,
                               msg=f"1차 익절 전 바닥이 기존 계산식과 다름: {floor}")
        self.assertLess(floor, nh.BEP_LOCK_PCT, "1차 익절 전인데 본절 잠금이 걸림")
        self.assertAlmostEqual(st["trail_floor"], floor, places=6)

    def test_half_sold_sets_lock_and_keeps_remaining_above_breakeven(self):
        """1차 절반 익절 체결 → 본절 잠금, 이후 +0.2%면 잔여 매도(본전 이상 청산)"""
        nh.get_nh_quote = lambda code: (10_500, 10_600)     # +5.0%
        nh.trailing_state["005930"] = {"half_sold": False, "trailing_active": False,
                                       "peak_pnl": 5.0, "tp1_pct": 3.0}
        nh.monitor_positions({"005930": {"qty": 4, "avg_price": 10_000.0}})
        st = nh.trailing_state["005930"]
        self.assertTrue(st["half_sold"])
        self.assertGreaterEqual(st["trail_floor"], nh.BEP_LOCK_PCT - 1e-9,
                                f"본절 잠금 미적용: {st}")
        self.sold.clear()
        nh.get_nh_quote = lambda code: (10_020, 10_100)     # +0.2% → 본절 바닥 아래
        nh.monitor_positions({"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual(len(self.sold), 1, f"본절 바닥 이탈인데 잔여 매도 없음: {self.sold}")
        self.assertIn("트레일링", self.sold[0][3])


class NhSafetyPatchTest(unittest.TestCase):
    """셋톡 AI비서실 안전 보완 4건(큐 #278·키링 #277·부이 #267) + 일일정산 메일 중지."""

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "LOCK_FILE": nh.LOCK_FILE,
            "DRY_RUN": nh.DRY_RUN, "get_holdings": nh.get_holdings, "save_state": nh.save_state,
            "fetch_unfilled_rows": nh.fetch_unfilled_rows, "query_order_fill": nh.query_order_fill,
            "balance_based_fill": nh.balance_based_fill, "requests": nh.requests,
            "get_nh_quote": nh.get_nh_quote, "place_order": nh.place_order,
            "smtp": nh.smtplib, "NAVER_EMAIL": nh.NAVER_EMAIL,
            "NAVER_APP_PW": nh.NAVER_APP_PW, "REPORT_TO_EMAIL": nh.REPORT_TO_EMAIL,
            "EMAIL_SENDING_ENABLED": nh.EMAIL_SENDING_ENABLED,
            "ORDER_FILL_WAIT_SEC": nh.ORDER_FILL_WAIT_SEC, "ORDER_FILL_RETRIES": nh.ORDER_FILL_RETRIES,
            "ORDER_FILL_RETRY_INTERVAL_SEC": nh.ORDER_FILL_RETRY_INTERVAL_SEC,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_safety267_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.LOCK_FILE = os.path.join(self.tmpdir, "locks", "nh_bot.lock")
        nh.DRY_RUN = False
        nh.ORDER_FILL_WAIT_SEC = 0
        nh.ORDER_FILL_RETRIES = 1
        nh.ORDER_FILL_RETRY_INTERVAL_SEC = 0
        nh.save_state = lambda *a, **k: None
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.last_order_ts.clear()
        nh.daily_trades.clear()
        nh.daily_stop_loss_codes.clear()
        nh.daily_buys = 0
        nh.daily_stop_losses = 0
        nh.daily_realized_pnl_krw = 0.0
        nh.consecutive_price_failures = 0

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.last_order_ts.clear()
        nh.daily_trades.clear()
        nh.daily_stop_losses = 0
        nh.consecutive_price_failures = 0

    def _seed(self, side="buy", qty=5, before_qty=5, order_no="K277", extra=None):
        info = {
            "side": side, "qty": qty, "remaining_qty": qty, "filled_qty": 0,
            "ts": time.time(), "order_no": order_no, "price_ref": 10_000.0,
            "avg_price": 10_000.0, "before_qty": before_qty, "reason": "테스트",
            "status": nh.ORDER_STATUS_ACCEPTED, "intent_id": "SUB-OLD-1",
            "is_stop_loss": False, "stop_loss_counted": False,
        }
        if extra:
            info.update(extra)
        nh.pending_orders["005930"] = info
        return info

    # ---------------- ① 잔고 변화 0은 종료 확정 금지 ----------------
    def test_zero_balance_change_keeps_pending_in_confirm(self):
        import io
        from contextlib import redirect_stdout

        self._seed(qty=5, before_qty=5, order_no="Z277")
        nh.pending_orders["005930"]["ts"] = time.time() - nh.PENDING_STALE_SEC * 3
        nh.fetch_unfilled_rows = lambda: []
        nh.query_order_fill = lambda code, order_no, qty: None
        nh.balance_based_fill = lambda *a, **k: None
        nh.get_holdings = lambda: {"005930": {"qty": 5, "avg_price": 10_000.0}}   # 변화 0
        buf = io.StringIO()
        with redirect_stdout(buf):
            out = nh.confirm_pending_order("005930")
        self.assertIn("005930", nh.pending_orders, "잔고 무변화를 종료로 단정해 pending을 지움")
        self.assertEqual(nh.pending_orders["005930"]["status"], nh.ORDER_STATUS_UNCERTAIN,
                         f"수동 대사/불확실 경로로 가지 않음: {nh.pending_orders['005930']}")
        self.assertEqual(nh.bot_managed_qty.get("005930", 0), 0, "체결 없이 보유를 반영함")
        self.assertIn("종료미확정", buf.getvalue())

    # ---------------- ② 잔고 대사 수량 상한 미상 → fail-closed ----------------
    def test_cap_balance_fill_fail_closed_when_order_qty_unknown(self):
        info = self._seed(qty=5, before_qty=0)
        info.pop("qty")
        info.pop("remaining_qty")
        capped = nh.cap_balance_fill("005930", info, "buy", 5)
        self.assertEqual(capped, (False, 0), f"수량 상한 미상인데 잔고 변화를 인정: {capped}")
        nh.get_holdings = lambda: {"005930": {"qty": 5, "avg_price": 10_000.0}}
        res = nh.reconcile_closed_order_with_balance("005930", info)
        self.assertEqual(res, (False, 0), f"상한 미상인데 종료/체결 확정: {res}")
        self.assertEqual(nh.bot_managed_qty.get("005930", 0), 0, "상한 미상인데 보유 반영")

    def test_confirm_balance_path_fail_closed_when_qty_unknown(self):
        info = self._seed(qty=5, before_qty=0, order_no="Q267")
        info.pop("qty")
        info.pop("remaining_qty")
        nh.query_order_fill = lambda code, order_no, qty: None
        nh.balance_based_fill = lambda *a, **k: {"filled_qty": 5, "fill_price": 0.0,
                                                 "remaining_qty": None, "source": "잔고대조"}
        out = nh.confirm_pending_order("005930")
        self.assertEqual(nh.bot_managed_qty.get("005930", 0), 0,
                         f"상한 미상인데 잔고 변화로 보유 반영: {nh.bot_managed_qty}")
        self.assertIn("005930", nh.pending_orders, "상한 미상인데 pending 삭제")
        self.assertEqual(out.get("filled_qty"), 0)

    # ---------------- ③ 동일 종목 복수 미체결 덮어쓰기 방지 ----------------
    def test_guard_pending_overwrite_blocks_active_other_order(self):
        info = self._seed(side="sell", qty=5)
        self.assertFalse(nh.guard_pending_overwrite("005930", "buy", "SUB-NEW-9"),
                         "활성 매도 주문이 있는데 신규 매수 pending 등록 허용")
        self.assertTrue(nh.guard_pending_overwrite("005930", "sell", "SUB-OLD-1"),
                        "같은 intent 재진입까지 막음")
        # 잔량 0 + 잠금 아님 = 끝난 기록 → 진행 가능
        info["remaining_qty"] = 0
        self.assertTrue(nh.guard_pending_overwrite("005930", "buy", "SUB-NEW-10"))
        # 접수 미확인(uncertain)은 잔량 0이어도 살아있는 주문으로 본다
        info["remaining_qty"] = 0
        info["status"] = nh.ORDER_STATUS_UNCERTAIN
        self.assertFalse(nh.guard_pending_overwrite("005930", "buy", "SUB-NEW-11"),
                         "uncertain 잠금을 덮어씀")

    def test_place_order_does_not_overwrite_active_pending(self):
        info = self._seed(side="buy", qty=5, before_qty=0, order_no="KEEP-1")
        out = nh.place_order("buy", "005930", 3, price=10_000, reason="테스트", ref_price=10_000.0)
        self.assertFalse(out["accepted"])
        self.assertEqual(nh.pending_orders["005930"]["order_no"], "KEEP-1", "기존 주문 추적이 덮어써짐")
        self.assertEqual(nh.pending_orders["005930"]["intent_id"], info["intent_id"])

    # ---------------- ④ 조회 오류 fail-closed ----------------
    def test_trend_check_returns_false_on_exception(self):
        class _Boom:
            def get(self, *a, **k):
                raise RuntimeError("네트워크 오류")
        nh.requests = _Boom()
        ok, surge = nh.check_5d_trend_and_surge("005930", 10_000, 100_000)
        self.assertFalse(ok, "추세 조회 예외인데 통과(True)시킴")
        self.assertEqual(surge, 0.0)

    def test_trend_check_returns_false_on_http_error_and_short_data(self):
        class _Resp:
            def __init__(self, status, rows):
                self.status_code = status
                self._rows = rows

            def json(self):
                return self._rows
        nh.requests = types.SimpleNamespace(get=lambda *a, **k: _Resp(500, []))
        self.assertFalse(nh.check_5d_trend_and_surge("005930", 10_000, 100_000)[0],
                         "HTTP 오류인데 통과")
        nh.requests = types.SimpleNamespace(get=lambda *a, **k: _Resp(200, [{"closePrice": "10000"}] * 3))
        self.assertFalse(nh.check_5d_trend_and_surge("005930", 10_000, 100_000)[0],
                         "일봉 부족인데 통과")

    def test_monitor_quote_failure_logs_warning_and_counts(self):
        import io
        from contextlib import redirect_stdout

        nh.bot_managed_qty["005930"] = 5
        nh.get_nh_quote = lambda code: (0, 0)
        buf = io.StringIO()
        with redirect_stdout(buf):
            nh.monitor_positions({"005930": {"qty": 5, "avg_price": 10_000.0}})
        log = buf.getvalue()
        self.assertEqual(nh.consecutive_price_failures, 1, "시세 실패 집계 누락")
        self.assertIn("시세경고", log, f"조용히 건너뛰었음(경고 없음): {log!r}")
        self.assertEqual(nh.daily_trades, [])

    def test_monitor_quote_exception_logs_warning(self):
        import io
        from contextlib import redirect_stdout

        def _boom(code):
            raise RuntimeError("quote down")
        nh.get_nh_quote = _boom
        buf = io.StringIO()
        with redirect_stdout(buf):
            nh.monitor_positions({"005930": {"qty": 5, "avg_price": 10_000.0}})
        self.assertEqual(nh.consecutive_price_failures, 1, "시세 예외 집계 누락")
        self.assertIn("시세경고", buf.getvalue())

    # ---------------- 일일정산: 메일 중지·파일 저장 ----------------
    def test_daily_summary_written_to_file_without_smtp(self):
        class _NoSMTP:
            def __init__(self, *a, **k):
                raise AssertionError("일일정산에서 SMTP를 열었습니다(메일 발송 중지 위반)")
        nh.smtplib = types.SimpleNamespace(SMTP=_NoSMTP)
        nh.NAVER_EMAIL = "test@naver.com"
        nh.NAVER_APP_PW = "pw"
        nh.REPORT_TO_EMAIL = "test@naver.com"
        nh.EMAIL_SENDING_ENABLED = False
        nh.DRY_RUN = False
        nh.daily_trades.append("09:10:00 [체결] BUY 005930 3주")
        nh.send_daily_summary({"005930": {"qty": 3, "avg_price": 10_000.0}})
        path = pathlib.Path(self.tmpdir) / f"daily_summary_nh_{nh.now_kst().strftime('%Y-%m-%d')}.md"
        self.assertTrue(path.exists(), "일일정산 파일이 생성되지 않음")
        text = path.read_text(encoding="utf-8")
        self.assertIn("NH 자동매매 일일정산", text)
        self.assertIn("005930", text)
        self.assertIn("오늘 집계", text)


class NhSwingModeTest(unittest.TestCase):
    """단타+스윙 겸용: 15:14~15:18 수익 상위 최대 2종목만 오버나잇 유지, 나머지 정리."""

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "DRY_RUN": nh.DRY_RUN,
            "get_nh_quote": nh.get_nh_quote, "place_order": nh.place_order,
            "is_eod_close_window": nh.is_eod_close_window,
            "fetch_day_change_pct": nh.fetch_day_change_pct,
            "fetch_index_change_pct": nh.fetch_index_change_pct,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_swing_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.DRY_RUN = True
        # 2순위 3중 선별의 거시 입력은 기본 '정상'(당일 +3%, 지수 양호)으로 고정한다 — 각 테스트가 필요한 부분만 바꾼다.
        nh.fetch_day_change_pct = lambda code: 3.0
        nh.fetch_index_change_pct = lambda: {"KOSPI": 0.4, "KOSDAQ": 0.1}
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.last_order_ts.clear()
        nh.daily_trades.clear()
        nh.daily_buys = 0
        nh.daily_stop_losses = 0
        nh.daily_stop_loss_codes.clear()
        nh.daily_realized_pnl_krw = 0.0
        nh.daily_manual_realized_pnl_krw = 0.0
        nh.summary_sent_today = False
        self.sold = []
        nh.place_order = lambda side, code, qty, price=0, reason="", **kw: (
            self.sold.append((side, code, qty, reason))
            or {"accepted": True, "filled_qty": qty, "fill_price": float(kw.get("ref_price") or 0),
                "pending_qty": 0})

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.daily_trades.clear()

    def _quotes(self, prices):
        nh.get_nh_quote = lambda code: (prices.get(code, 0), prices.get(code, 0))

    def test_eod_keeps_only_top_two_swing_candidates(self):
        import io
        from contextlib import redirect_stdout

        nh.is_eod_close_window = lambda: True
        self._quotes({"A": 10_500, "B": 10_300, "C": 10_100, "D": 9_900})
        holdings = {c: {"qty": 2, "avg_price": 10_000.0} for c in ("A", "B", "C", "D")}
        buf = io.StringIO()
        with redirect_stdout(buf):
            nh.monitor_positions(holdings)
        log = buf.getvalue()
        sold_codes = {c for _, c, _, _ in self.sold}
        self.assertEqual(sold_codes, {"C", "D"}, f"수익 상위 2종목 외 정리가 안 됨: {self.sold}")
        self.assertTrue(all("장마감정리" in r for _, _, _, r in self.sold))
        self.assertIn("[스윙유지] A", log, f"1위 종목 스윙 유지 로그 없음: {log!r}")
        self.assertIn("[스윙유지] B", log, "2위 종목 스윙 유지 로그 없음")
        self.assertIn("[장마감정리] C", log, "3위(수익이지만 상위 2개 밖) 정리 로그 없음")

    def test_eod_keeps_positive_positions_when_two_or_fewer(self):
        nh.is_eod_close_window = lambda: True
        self._quotes({"A": 10_200, "B": 10_050})
        holdings = {c: {"qty": 2, "avg_price": 10_000.0} for c in ("A", "B")}
        nh.monitor_positions(holdings)
        self.assertEqual(self.sold, [], f"2종목 이하인데 정리 매도함: {self.sold}")

    def test_eod_sells_negative_even_if_few(self):
        nh.is_eod_close_window = lambda: True
        self._quotes({"A": 10_200, "B": 9_900})
        nh.monitor_positions({c: {"qty": 2, "avg_price": 10_000.0} for c in ("A", "B")})
        self.assertEqual([c for _, c, _, _ in self.sold], ["B"], f"손실 종목이 정리되지 않음: {self.sold}")

    def test_eod_kept_swing_still_runs_trailing_and_bep(self):
        """부이 #310: 오버나잇 유지 종목도 15:14~15:18에 트레일링·본절잠금·손절 검사를 계속 받는다."""
        nh.is_eod_close_window = lambda: True
        # A는 세후 +0.28%로 유지 후보이지만, 고점 +5%에서 내려와 트레일링 기준가(10,300)를 이탈함
        nh.trailing_state["A"] = {"half_sold": True, "trailing_active": True, "peak_pnl": 5.0,
                                  "tp1_pct": 3.0, "trail_floor": 3.0, "trailing_stop_price": 10_300}
        self._quotes({"A": 10_050})
        nh.monitor_positions({"A": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual([c for _, c, _, r in self.sold if "트레일링" in r], ["A"],
                         f"유지 종목의 트레일링 매도가 15:14~15:18에 건너뛰어짐: {self.sold}")

    def test_eod_kept_swing_skips_half_take_profit(self):
        """유지 종목은 장 마감 창에서 1차 분할 익절만 생략하고(남길 종목을 덜어내지 않음) 감시는 계속한다."""
        import io
        from contextlib import redirect_stdout

        nh.is_eod_close_window = lambda: True
        self._quotes({"A": 10_500})
        buf = io.StringIO()
        with redirect_stdout(buf):
            nh.monitor_positions({"A": {"qty": 4, "avg_price": 10_000.0}})
        self.assertEqual(self.sold, [], f"유지 종목을 장 마감 창에서 분할 매도함: {self.sold}")
        self.assertIn("분할매도는 생략", buf.getvalue())

    def test_swing_selection_uses_net_pnl_after_cost(self):
        """부이 #310: 평가 +0.1%는 세후 손실이라 오버나잇 유지하지 않는다(세후 0% 이상만)."""
        nh.is_eod_close_window = lambda: True
        self._quotes({"A": 10_010, "B": 10_050})     # A +0.10%(세후 -0.12%) · B +0.50%(세후 +0.28%)
        nh.monitor_positions({c: {"qty": 2, "avg_price": 10_000.0} for c in ("A", "B")})
        sold = [c for _, c, _, _ in self.sold]
        self.assertIn("A", sold, f"세후 손실 종목이 오버나잇 유지됨: {self.sold}")
        self.assertNotIn("B", sold, f"세후 수익 종목이 정리됨: {self.sold}")

    def test_daily_reset_keeps_swing_state(self):
        nh.trailing_state["A"] = {"half_sold": True, "trailing_active": True, "peak_pnl": 3.2,
                                  "tp1_pct": 2.8, "trail_floor": 0.3, "trailing_stop_price": 10_300}
        nh.bot_managed_qty["A"] = 2
        nh.daily_buys = 7
        nh.daily_stop_losses = 2
        nh.daily_stop_loss_codes.add("A")
        nh.daily_realized_pnl_krw = -1234.0
        nh.daily_trades.append("어제 체결")
        nh.summary_sent_today = True
        nh.reset_daily_counters_for_new_day()
        self.assertEqual(nh.daily_buys, 0)
        self.assertEqual(nh.daily_stop_losses, 0)
        self.assertEqual(nh.daily_stop_loss_codes, set())
        self.assertEqual(nh.daily_realized_pnl_krw, 0.0)
        self.assertEqual(nh.daily_trades, [])
        self.assertFalse(nh.summary_sent_today)
        # 스윙 상태·봇 관리 수량은 그대로
        self.assertEqual(nh.trailing_state["A"]["peak_pnl"], 3.2, "일일 리셋이 peak_pnl을 지움")
        self.assertTrue(nh.trailing_state["A"]["half_sold"])
        self.assertEqual(nh.trailing_state["A"]["tp1_pct"], 2.8)
        self.assertEqual(nh.bot_managed_qty["A"], 2, "일일 리셋이 봇 관리 수량을 지움")

    def test_next_day_swing_applies_stop_loss_and_bep(self):
        nh.reset_daily_counters_for_new_day()
        # ① 다음 날 손절선(-2.5%) 그대로 적용
        nh.trailing_state["A"] = {"half_sold": False, "trailing_active": False, "peak_pnl": 1.0, "tp1_pct": 3.0}
        self._quotes({"A": 9_700})
        nh.monitor_positions({"A": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual([c for _, c, _, r in self.sold if "손절" in r], ["A"],
                         f"다음 날 스윙 손절 미적용: {self.sold}")
        # ② 1차 익절 후 본절 잠금(+0.3%)도 그대로 적용
        self.sold.clear()
        nh.trailing_state["B"] = {"half_sold": True, "trailing_active": True, "peak_pnl": 4.0,
                                  "tp1_pct": 3.0, "trail_floor": 0.3}
        self._quotes({"B": 10_020})
        nh.monitor_positions({"B": {"qty": 1, "avg_price": 10_000.0}})
        self.assertEqual(len(self.sold), 1, f"다음 날 본절 잠금이 작동하지 않음: {self.sold}")
        self.assertIn("트레일링", self.sold[0][3])

    def test_swing_keep_exits_on_stop_loss(self):
        """스윙 유지(keep_for_swing) 종목도 -2.5%면 장마감정리가 아니라 손절로 전량 매도된다."""
        nh.is_eod_close_window = lambda: True
        orig = nh.select_swing_overnight_codes
        nh.select_swing_overnight_codes = lambda holdings: {"A": 1.0}
        try:
            self._quotes({"A": 9_740})      # -2.60%
            nh.monitor_positions({"A": {"qty": 2, "avg_price": 10_000.0}})
        finally:
            nh.select_swing_overnight_codes = orig
        self.assertEqual(len(self.sold), 1, f"스윙 유지 종목 손절이 나가지 않음: {self.sold}")
        self.assertIn("손절", self.sold[0][3])
        self.assertNotIn("장마감정리", self.sold[0][3])

    def test_swing_keep_exits_on_breakeven_floor(self):
        """스윙 유지 종목도 1차 익절 후 본절 바닥(+0.3%)을 이틀하면 트레일링으로 전량 매도된다."""
        nh.is_eod_close_window = lambda: True
        orig = nh.select_swing_overnight_codes
        nh.select_swing_overnight_codes = lambda holdings: {"A": 1.0}
        nh.trailing_state["A"] = {"half_sold": True, "trailing_active": True, "peak_pnl": 4.0,
                                  "tp1_pct": 3.0, "trail_floor": 0.3}
        try:
            self._quotes({"A": 10_020})     # +0.20% < 본절 바닥 +0.3%
            nh.monitor_positions({"A": {"qty": 1, "avg_price": 10_000.0}})
        finally:
            nh.select_swing_overnight_codes = orig
        self.assertEqual(len(self.sold), 1, f"본절 바닥 이틀인데 매도 없음: {self.sold}")
        self.assertIn("트레일링", self.sold[0][3])

    def test_swing_keep_exits_on_final_take_profit(self):
        """스윙 유지 종목도 +15% 최종 익절 목표에 닿으면 전량 매도된다."""
        nh.is_eod_close_window = lambda: True
        orig = nh.select_swing_overnight_codes
        nh.select_swing_overnight_codes = lambda holdings: {"A": 1.0}
        try:
            self._quotes({"A": 11_600})     # +16.00%
            nh.monitor_positions({"A": {"qty": 2, "avg_price": 10_000.0}})
        finally:
            nh.select_swing_overnight_codes = orig
        self.assertEqual(len(self.sold), 1, f"스윙 유지 종목 최종 익절이 나가지 않음: {self.sold}")
        self.assertIn("목표익절", self.sold[0][3])

    def test_swing_state_persisted_across_restart(self):
        nh.trailing_state["A"] = {"half_sold": True, "trailing_active": True, "peak_pnl": 3.2,
                                  "tp1_pct": 2.8, "trail_floor": 0.3}
        nh.bot_managed_qty["A"] = 2
        nh.save_state("2026-12-01")
        saved = nh.load_state()
        self.assertEqual(saved["trailing_state"]["A"]["tp1_pct"], 2.8)
        self.assertTrue(saved["trailing_state"]["A"]["half_sold"])
        self.assertEqual(saved["bot_managed_qty"]["A"], 2)



class NhBui324Test(unittest.TestCase):
    """부이 #324: 보존 매수 대사 즉시 저장 / 매도 중복 차단 side 정규화 / 경고 스팸 방지."""

    def setUp(self):
        self.orig = {"STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "DRY_RUN": nh.DRY_RUN,
                     "LOCK_FILE": nh.LOCK_FILE}
        self.tmpdir = tempfile.mkdtemp(prefix="nh_324_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.LOCK_FILE = os.path.join(self.tmpdir, "locks", "nh_bot.lock")
        nh.DRY_RUN = True
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.daily_trades.clear()

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)

    def test_parked_buy_reconcile_persists_state(self):
        """보존 매수 체결 반영·정리 직후 상태 파일에 즉시 저장(재시작 이중 반영 방지)."""
        nh.parked_buy_orders["005930"] = {
            "side": "buy", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
            "ts": time.time(), "order_no": "B9", "price_ref": 10_000.0, "avg_price": 0.0,
            "before_qty": None, "reason": "t", "status": nh.ORDER_STATUS_ACCEPTED,
            "intent_id": "SUB-BUY-9", "is_stop_loss": False, "stop_loss_counted": False,
        }
        nh.save_state("2026-12-01")
        orig = nh.query_order_fill
        nh.query_order_fill = lambda code, order_no, qty: {
            "filled_qty": 5, "fill_price": 10_000.0, "remaining_qty": 0, "source": "테스트"}
        try:
            done = nh.reconcile_parked_buy_orders()
        finally:
            nh.query_order_fill = orig
        self.assertEqual(done, 1)
        with open(nh.STATE_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved.get("bot_managed_qty", {}).get("005930"), 5,
                         "체결 반영이 상태 파일에 즉시 저장되지 않음(재시작 이중 반영 위험)")
        self.assertNotIn("005930", saved.get("parked_buy_orders") or {}, "종료된 보존 추적이 상태에 남음")

    def test_sell_duplicate_guard_side_normalized(self):
        """매도 중복 차단은 side가 sell/ask일 때만. bid·빈 값은 매도로 오인하지 않는다."""
        def seed(side):
            nh.pending_orders.clear()
            nh.parked_buy_orders.clear()
            nh.pending_orders["005930"] = {
                "side": side, "qty": 5, "remaining_qty": 5, "filled_qty": 0,
                "ts": time.time(), "order_no": "S9", "price_ref": 10_000.0, "avg_price": 0.0,
                "before_qty": None, "reason": "x", "status": nh.ORDER_STATUS_ACCEPTED,
                "intent_id": "SUB-OLD-9", "is_stop_loss": False, "stop_loss_counted": False,
            }

        seed("ask")
        self.assertTrue(nh.is_sell_order_pending("005930"), "ask 매도 추적을 매도로 못 봄")
        self.assertFalse(nh.guard_pending_overwrite("005930", "sell", "SUB-NEW"),
                         "ask 매도 추적을 중복 매도로 못 막음")
        seed("sell")
        self.assertFalse(nh.guard_pending_overwrite("005930", "sell", "SUB-NEW"), "sell 매도 중복 차단 실패")
        seed("bid")
        self.assertTrue(nh.guard_pending_overwrite("005930", "sell", "SUB-NEW"),
                        "bid(매수)를 매도로 오인해 손절을 막음")
        self.assertEqual((nh.parked_buy_orders.get("005930") or {}).get("side"), "buy",
                         "bid 매수 추적이 보존되지 않음")
        seed("")
        self.assertTrue(nh.guard_pending_overwrite("005930", "sell", "SUB-NEW"),
                        "빈 side를 매도로 오인해 손절을 막음")

    def test_parked_buy_warning_not_spammed(self):
        """30분 경과 [수동대사필요] 경고는 매 순회가 아니라 10분에 1회만."""
        nh.parked_buy_orders["005930"] = {
            "side": "buy", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
            "ts": time.time() - nh.PENDING_STALE_SEC * 3, "order_no": "", "price_ref": 10_000.0,
            "avg_price": 0.0, "before_qty": None, "reason": "t", "status": nh.ORDER_STATUS_ACCEPTED,
            "intent_id": "SUB-BUY-W", "is_stop_loss": False, "stop_loss_counted": False,
        }
        orig = (nh.query_order_fill, nh.fetch_unfilled_rows)
        nh.query_order_fill = lambda *a, **k: None
        nh.fetch_unfilled_rows = lambda: None
        import io
        import contextlib
        try:
            buf1 = io.StringIO()
            with contextlib.redirect_stdout(buf1):
                nh.reconcile_parked_buy_orders()
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                nh.reconcile_parked_buy_orders()
        finally:
            nh.query_order_fill, nh.fetch_unfilled_rows = orig
        self.assertEqual(buf1.getvalue().count("[수동대사필요]"), 1, buf1.getvalue()[-500:])
        self.assertEqual(buf2.getvalue().count("[수동대사필요]"), 0,
                         f"같은 경고가 순회마다 반복됨: {buf2.getvalue()[-500:]}")
        self.assertIn("수동 대사 대기", buf2.getvalue())



    def test_parked_uncertain_expires_after_2h(self):
        """부이 #337-1·키링 #336-2: 2시간이 지나도 자동 pop하지 않고 수동 대사 이관으로 남긴다(슬롯 유지)."""
        base = {"side": "buy", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
                "order_no": "", "price_ref": 10_000.0, "avg_price": 0.0, "before_qty": None,
                "reason": "t", "status": nh.ORDER_STATUS_UNCERTAIN,
                "intent_id": "SUB-BUY-U", "is_stop_loss": False, "stop_loss_counted": False}
        nh.parked_buy_orders["005930"] = dict(base, ts=time.time() - 7300)
        nh.parked_buy_orders["000660"] = dict(base, ts=time.time() - 60)
        nh.save_state("2026-12-01")
        orig = (nh.query_order_fill, nh.fetch_unfilled_rows, nh.reconcile_closed_order_with_balance)
        nh.query_order_fill = lambda *a, **k: None
        nh.fetch_unfilled_rows = lambda: []
        # 바로 앞 잔고 대사 실패 → 체결 여부 미확정
        nh.reconcile_closed_order_with_balance = lambda code, info: (False, 0)
        import io
        import contextlib
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                nh.reconcile_parked_buy_orders()
        finally:
            nh.query_order_fill, nh.fetch_unfilled_rows, nh.reconcile_closed_order_with_balance = orig
        log = buf.getvalue()
        self.assertIn("[수동대사이관] 005930", log, f"2시간 경과 미확정 추적을 수동 대사로 이관하지 않음: {log!r}")
        self.assertNotIn("[보존만료해제] 005930", log, "자동 해제가 다시 살아남(추적 삭제로 손절 감시 이탈 위험)")
        self.assertIn("005930", nh.parked_buy_orders, "2시간 경과 미확정 추적을 지워버렸음(슬롯·추적 유지 필요)")
        self.assertTrue(nh.parked_buy_orders["005930"].get("manual_reconcile_required"),
                        "수동 대사 필요 표시가 남지 않음")
        self.assertIn("000660", nh.parked_buy_orders, "2시간 미만 추적을 해제함")
        with open(nh.STATE_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertIn("005930", saved.get("parked_buy_orders") or {},
                      "수동 대사 이관이 상태 파일에 저장되지 않음(재시작 시 재판정 위험)")

    # ---------------- 부이 #337-1·키링 #336-2: 보존 추적 자동 해제 금지 ----------------
    def test_parked_release_blocked_when_balance_reconcile_failed(self):
        """잔고 대사(ok)가 실패했으면 미체결 없음·주문번호 있음이어도 자동 해제 금지."""
        info = {"order_no": "12345", "status": nh.ORDER_STATUS_UNCERTAIN}
        allowed, why = nh.parked_release_allowed(info, rows=[], still_open=False, balance_ok=False)
        self.assertFalse(allowed, "잔고 대사 실패인데 자동 해제를 허용함")
        self.assertIn("잔고 대사", why)

    def test_parked_release_blocked_when_order_no_empty_and_open_buy_exists(self):
        """주문번호가 빈 값인데 같은 종목 활성 매수가 거래소 미체결에 있으면 자동 해제 금지."""
        info = {"order_no": "", "status": nh.ORDER_STATUS_UNCERTAIN}
        allowed, why = nh.parked_release_allowed(info, rows=[{"iem_cd": "005930"}], still_open=True,
                                                balance_ok=True)
        self.assertFalse(allowed, "주문번호 미확인+활성 미체결인데 자동 해제를 허용함")
        self.assertIn("미체결", why)
        # 잔고 대사는 성공했지만 주문번호가 비어 있으면 여전히 해제 금지
        allowed2, why2 = nh.parked_release_allowed(info, rows=[], still_open=False, balance_ok=True)
        self.assertFalse(allowed2, "주문번호 미확인인데 자동 해제를 허용함")
        self.assertIn("주문번호", why2)

    def test_parked_release_allowed_only_when_all_confirmed(self):
        info = {"order_no": "12345", "status": nh.ORDER_STATUS_UNCERTAIN}
        allowed, why = nh.parked_release_allowed(info, rows=[], still_open=False, balance_ok=True)
        self.assertTrue(allowed, f"모두 확인됐는데 해제를 막음: {why}")
        # 미체결 목록 조회 실패(None)도 해제 금지
        allowed2, why2 = nh.parked_release_allowed(info, rows=None, still_open=None, balance_ok=True)
        self.assertFalse(allowed2, "미체결 목록 조회 실패인데 해제를 허용함")

    def test_bid_side_pending_occupies_slot(self):
        """키링 #336-1·부이 #337-2: side='bid'로 기록된 매수 미체결도 보유 슬롯·동시위험에 포함."""
        nh.pending_orders["005930"] = {"side": "bid", "qty": 5, "remaining_qty": 5, "filled_qty": 0,
                                        "ts": time.time(), "status": nh.ORDER_STATUS_ACCEPTED,
                                        "price_ref": 10_000.0}
        self.assertEqual(nh.count_open_positions({}), 1, "bid 매수 미체결이 슬롯에서 빠짐")
        self.assertGreater(nh.concurrent_risk_krw({}), 0, "bid 매수 미체결이 동시위험 합계에서 빠짐")
        # 대문자·공백 표기도 정규화돼 포함된다
        nh.pending_orders.clear()
        nh.pending_orders["000660"] = {"side": " BUY ", "qty": 2, "remaining_qty": 2, "filled_qty": 0,
                                        "ts": time.time(), "status": nh.ORDER_STATUS_ACCEPTED,
                                        "price_ref": 20_000.0}
        self.assertEqual(nh.count_open_positions({}), 1)

    def test_pending_guard_preserves_empty_side_tracking(self):
        """부이 #337-5: 빈 값 side 추적은 매도가 자리를 비울 때 버리지 않고 보존한다."""
        nh.pending_orders["005930"] = {"side": "", "qty": 3, "remaining_qty": 3, "filled_qty": 0,
                                        "ts": time.time(), "status": nh.ORDER_STATUS_UNCERTAIN,
                                        "order_no": "999", "price_ref": 10_000.0, "intent_id": "X"}
        # 빈 값 side는 매수로 단정하지 않으므로(키링 #336-1) 슬롯 계산에선 빠진다.
        self.assertEqual(nh.count_open_positions({}), 0)
        allowed = nh.guard_pending_overwrite("005930", "sell", "Y")
        self.assertTrue(allowed, "방향 미분류 추적이 매도(손절)를 막음")
        self.assertIn("005930", nh.unresolved_side_orders, "빈 값 side 추적이 보존되지 않고 사라짐")
        self.assertEqual(nh.unresolved_side_orders["005930"].get("order_no"), "999")
        self.assertEqual(nh.count_open_positions({}), 1, "보존된 방향 미분류 추적이 슬롯을 놓침")
        nh.save_state("2026-12-01")
        with open(nh.STATE_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertIn("005930", saved.get("unresolved_side_orders") or {},
                      "방향 미분류 보존 추적이 상태 파일에 저장되지 않음")


class NhPriority123Test(unittest.TestCase):
    """2026-12-01 1~3순위: 25만×4종목·동시위험한도 / 오버나이트 3중 선별·익일 갭 손절 / 트랙 A·B 분리."""

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "DRY_RUN": nh.DRY_RUN,
            "get_nh_quote": nh.get_nh_quote, "get_nh_quote_full": nh.get_nh_quote_full,
            "place_order": nh.place_order, "is_eod_close_window": nh.is_eod_close_window,
            "is_opening_gap_window": nh.is_opening_gap_window,
            "is_opening_early_window": nh.is_opening_early_window,
            "get_nh_quote_with_open": nh.get_nh_quote_with_open,
            "is_bounce_confirmed": nh.is_bounce_confirmed,
            "check_5d_trend_and_surge": nh.check_5d_trend_and_surge,
            "entry_strategy_check_nh": nh.entry_strategy_check_nh,
            "is_buy_window": nh.is_buy_window, "is_market_panic": nh.is_market_panic,
            "fetch_day_change_pct": nh.fetch_day_change_pct,
            "fetch_index_change_pct": nh.fetch_index_change_pct,
            "get_adaptive_scale": nh.get_adaptive_scale,
            "check_vi_halt_nh": nh.check_vi_halt_nh,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_p123_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.DRY_RUN = True
        for store in (nh.pending_orders, nh.parked_buy_orders, nh.unresolved_side_orders,
                      nh.bot_managed_qty, nh.trailing_state, nh.last_order_ts):
            store.clear()
        nh.daily_trades.clear()
        nh.daily_buys = 0
        nh.daily_stop_losses = 0
        nh.daily_stop_loss_codes.clear()
        nh.ignored_codes.clear()
        nh.daily_realized_pnl_krw = 0.0
        nh.daily_manual_realized_pnl_krw = 0.0
        nh.consecutive_price_failures = 0
        nh.recent_outcomes.clear()
        nh.recent_outcomes_a.clear()
        nh.recent_outcomes_b.clear()
        nh.is_eod_close_window = lambda: False
        nh.is_opening_gap_window = lambda: False
        nh.is_opening_early_window = lambda: False
        nh.check_vi_halt_nh = lambda code: {"halted": False, "unknown": False, "note": "정상(테스트 stub)"}
        self.sold = []
        nh.place_order = lambda side, code, qty, price=0, reason="", **kw: (
            self.sold.append((side, code, qty, reason))
            or {"accepted": True, "filled_qty": qty, "fill_price": float(kw.get("ref_price") or 0),
                "pending_qty": 0})

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)
        for store in (nh.pending_orders, nh.parked_buy_orders, nh.unresolved_side_orders,
                      nh.bot_managed_qty, nh.trailing_state, nh.last_order_ts):
            store.clear()
        nh.daily_trades.clear()
        nh.recent_outcomes.clear()
        nh.recent_outcomes_a.clear()
        nh.recent_outcomes_b.clear()

    def _quiet(self, fn, *a, **k):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            out = fn(*a, **k)
        return out, buf.getvalue()

    # ---------------- 1순위: 35만 원 × 4종목 · 동시위험한도 ----------------
    def test_holdings_limit_is_four(self):
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        holdings = {c: {"qty": 2, "avg_price": 10_000.0} for c in ("A", "B", "C", "D")}
        for c in holdings:
            nh.bot_managed_qty[c] = 2
        nh.get_nh_quote_full = lambda code: (10_000, 10_100, 9_900, 9_900, 1_000_000)
        bought, log = self._quiet(nh.scan_and_buy, holdings, {k: dict(v) for k, v in holdings.items()},
                                  10_000_000, [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought, 0, "MAX_HOLDINGS=4인데 5번째 종목을 매수함")
        self.assertEqual(self.sold, [], "보유 한도가 찼는데 주문이 나감")

    def test_concurrent_risk_limit_blocks_new_buy(self):
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        holdings = {c: {"qty": 50, "avg_price": 10_000.0} for c in ("A", "B", "C")}   # 각 50만원
        for c in holdings:
            nh.bot_managed_qty[c] = 50
        self.assertGreater(nh.concurrent_risk_krw(holdings), nh.total_risk_limit_krw())
        nh.get_nh_quote_full = lambda code: (9_850, 10_000, 9_800, 9_840, 1_000_000)   # 고점 대비 -1.5% 눌림
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 1.5)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        bought, log = self._quiet(nh.scan_and_buy, holdings, {k: dict(v) for k, v in holdings.items()},
                                  10_000_000, [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought, 0, "동시위험 한도를 넘었는데 신규 매수함")
        self.assertIn("[동시위험한도]", log, f"동시위험 한도 방어 로그가 없음: {log!r}")

    def test_four_positions_risk_within_limit(self):
        """35만 원 상한 × 4종목 = 총 위험 39,840원 ≤ 41,500원(시드 2.5%)."""
        budget = min(nh.MAX_BUDGET_PER_STOCK, nh.risk_based_budget(50_000))
        self.assertLessEqual(budget * (nh.risk_per_position_pct() / 100.0) * 4, nh.total_risk_limit_krw() + 1e-6)
        holdings = {c: {"qty": budget // 10_000, "avg_price": 10_000.0} for c in ("A", "B", "C")}
        self.assertLess(nh.concurrent_risk_krw(holdings), nh.total_risk_limit_krw())

    # ---------------- 2순위: 오버나이트 3중 선별 ----------------
    def test_swing_conditions_score(
            self):
        index_ok = {"KOSPI": 0.5, "KOSDAQ": 0.2}
        n, ok, fail = nh._swing_overnight_conditions("005930", 1.2, 10_000, 10_050, 3.0, index_ok)
        self.assertEqual(n, 4, f"모든 조건 충족인데 점수가 다름: {ok}/{fail}")
        n, ok, fail = nh._swing_overnight_conditions("005930", 0.2, 10_000, 10_050, 3.0, index_ok)
        self.assertEqual(n, 3, "세후 +0.5% 미만은 조건①만 빠져야 함")
        n, _ok, fail = nh._swing_overnight_conditions("005930", 1.2, 9_900, 10_100, 3.0, index_ok)
        self.assertEqual(n, 3, "고점 대비 -1.0% 초과는 조건②만 빠져야 함")
        self.assertTrue(any("고점" in f for f in fail), fail)
        n, _ok, fail = nh._swing_overnight_conditions("005930", 1.2, 10_000, 10_050, 12.0, index_ok)
        self.assertEqual(n, 3, "당일 +10% 초과 급등은 조건③만 빠져야 함")
        n, _ok, fail = nh._swing_overnight_conditions("005930", 1.2, 10_000, 10_050, 3.0,
                                                     {"KOSPI": -0.9, "KOSDAQ": 0.2})
        self.assertEqual(n, 3, "지수 약세는 조건④만 빠져야 함")
        self.assertTrue(any("지수" in f for f in fail), fail)
        # 데이터가 없는 조건은 미충족(안전 판정)
        n, _ok, fail = nh._swing_overnight_conditions("005930", 1.2, 10_000, 0, None, {})
        self.assertEqual(n, 1, f"고점·등략·지수 미확인은 미충족이어야 함: {fail}")
        self.assertLess(n, nh.SWING_MIN_CONDITIONS)

    def test_swing_selection_drops_two_or_more_failures(self):
        """급등(+12%) + 고점 밀림(-1.5%) 2개 미충족 → 3개 기준 미달로 정리."""
        nh.is_eod_close_window = lambda: True
        nh.get_nh_quote = lambda code: (9_850, 10_000)      # +5.26%(세후 5.04%)·고점 -1.5%
        nh.fetch_day_change_pct = lambda code: 12.0
        nh.fetch_index_change_pct = lambda: {"KOSPI": 0.3, "KOSDAQ": 0.1}
        _out, log = self._quiet(nh.monitor_positions, {"005930": {"qty": 2, "avg_price": 9_357.0}})
        self.assertEqual([c for _, c, _, _ in self.sold], ["005930"], f"조건 미달 종목을 정리하지 않음: {self.sold}")
        self.assertIn("조건", log)

    def test_swing_selection_keeps_survivor_once(self):
        """조건 3개를 충족하면 세후 수익 종목은 유지한다."""
        nh.is_eod_close_window = lambda: True
        nh.get_nh_quote = lambda code: (10_300, 10_320)
        nh.fetch_day_change_pct = lambda code: 12.0     # 조건③만 미충족
        nh.fetch_index_change_pct = lambda: {"KOSPI": 0.3, "KOSDAQ": 0.1}
        keep = None
        _out, log = self._quiet(nh.monitor_positions, {"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual(self.sold, [], f"3조건 충족 종목을 정리함: {self.sold}")
        self.assertIn("[스윙유지] 005930", log)

    # ---------------- 2순위: 익일 시초가 갭 손절 ----------------
    def _overnight_state(self, entry_day="2026-11-28"):
        nh.trailing_state["005930"] = {"half_sold": False, "trailing_active": False, "peak_pnl": 1.0,
                                        "tp1_pct": 3.0, "track": "A", "entry_day": entry_day,
                                        "entered_at": time.time() - 90_000, "name": "삼성전자"}

    def test_next_day_gap_stop_sells_with_tag(self):
        self._overnight_state()
        nh.is_opening_gap_window = lambda: True
        nh.get_nh_quote = lambda code: (9_600, 9_900)     # -4.0%
        _out, log = self._quiet(nh.monitor_positions, {"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual([(c, r) for _, c, _, r in self.sold], [("005930", "익일갭손절 -4.00%")],
                         f"시초 갭 하락 전용 손절이 작동하지 않음: {self.sold}")
        self.assertIn("🛑 [익일갭손절]", log)

    def test_next_day_gap_early_exit_below_open(self):
        self._overnight_state()
        nh.is_opening_early_window = lambda: True
        nh.get_nh_quote = lambda code: (9_800, 10_200)
        nh.get_nh_quote_with_open = lambda code: (9_800, 10_200, 10_200)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: False
        _out, log = self._quiet(nh.monitor_positions, {"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual([r for _, _, _, r in self.sold], ["익일갭조기정리 -2.00%"],
                         f"시초가 아래 음봉 지속인데 조기 정리하지 않음: {self.sold}")
        self.assertIn("[익일갭조기정리] 005930", log)

    def test_next_day_gap_early_exit_skipped_on_rebound(self):
        self._overnight_state()
        nh.is_opening_early_window = lambda: True
        nh.get_nh_quote = lambda code: (9_800, 10_200)
        nh.get_nh_quote_with_open = lambda code: (9_800, 10_200, 10_200)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True     # 반등 확인 → 손절 감시 유지
        _out, log = self._quiet(nh.monitor_positions, {"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual(self.sold, [], f"반등 중인데 조기 정리함: {self.sold}")
        self.assertIn("반등 확인", log)

    def test_same_day_position_skips_gap_early_exit(self):
        self._overnight_state(entry_day=nh.today_str_now())   # 오늘 매수 → 익일 갭 로직 대상 아님
        nh.is_opening_early_window = lambda: True
        nh.is_opening_gap_window = lambda: True
        nh.get_nh_quote = lambda code: (9_800, 10_200)
        nh.get_nh_quote_with_open = lambda code: (9_800, 10_200, 10_200)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: False
        _out, log = self._quiet(nh.monitor_positions, {"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual(self.sold, [], f"당일 매수 종목에 익일 갭 조기정리를 적용함: {self.sold}")
        self.assertNotIn("[익일갭조기정리]", log)

    def test_no_averaging_down_on_held_code(self):
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        nh.bot_managed_qty["005930"] = 2
        nh.get_nh_quote_full = lambda code: (10_000, 10_100, 9_900, 9_900, 1_000_000)
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 1.5)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        bought = nh.scan_and_buy({}, {}, 10_000_000, [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought, 0, "이미 보유한 종목에 물타기 매수를 함")

    # ---------------- 3순위: 트랙 A·B 분리 ----------------
    def test_track_outcomes_split_and_adaptive_scale(self):
        nh.record_learning_outcome("005930", -1, "손절", track="A")
        nh.record_learning_outcome("000660", -1, "손절", track="A")
        scale_a, label_a = nh.get_adaptive_scale("A")
        scale_b, label_b = nh.get_adaptive_scale("B")
        self.assertEqual(scale_a, 0.5, f"A 2연패인데 방어 미적용: {label_a}")
        self.assertEqual(scale_b, 1.0, f"A의 연패가 B 비중을 깎음(트랙 미분리): {label_b}")
        self.assertEqual(nh.recent_outcomes, [-1, -1], "전체 기록(호환)이 유지되지 않음")
        self.assertEqual(nh.recent_outcomes_a, [-1, -1])
        self.assertEqual(nh.recent_outcomes_b, [])
        # B 트랙 5건 중 1승(20%) → B만 방어 50%
        for v in (1, -1, -1, -1, -1):
            nh.record_learning_outcome("000660", v, "테스트", track="B")
        self.assertEqual(nh.get_adaptive_scale("B")[0], 0.5)
        self.assertEqual(nh.get_adaptive_scale("A")[0], 0.5)

    def test_track_outcomes_saved_in_state(self):
        nh.recent_outcomes_a.extend([1, -1])
        nh.recent_outcomes_b.extend([-1])
        nh.save_state("2026-12-01")
        with open(nh.STATE_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved.get("recent_outcomes_a"), [1, -1])
        self.assertEqual(saved.get("recent_outcomes_b"), [-1])
        self.assertEqual(nh._restore_outcome_list(saved.get("recent_outcomes_a")), [1, -1])

    def test_scan_buy_records_track_b_and_entry_day(self):
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        nh.get_nh_quote_full = lambda code: (50_000, 51_000, 49_000, 49_500, 2_000_000)
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 1.5)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        rec = []
        nh.place_order = lambda side, code, qty, price=0, reason="", **kw: (
            rec.append((side, code, qty)) or {"accepted": True, "filled_qty": qty,
                                             "fill_price": float(price), "pending_qty": 0})
        bought = nh.scan_and_buy({}, {}, 10_000_000,
                                 [{"code": "000660", "name": "SK하이닉스", "track": "rebound"}])
        self.assertEqual(bought, 1, f"하락반등 후보가 매수되지 않음: {rec}")
        st = nh.trailing_state.get("000660") or {}
        self.assertEqual(st.get("track"), "B", "반등 트랙이 B로 기록되지 않음")
        self.assertEqual(st.get("entry_day"), nh.today_str_now())
        self.assertEqual(st.get("name"), "SK하이닉스")
        # 트랙 B는 50% 예산(175,000원) → 50,000원 × 3주
        self.assertEqual(rec[0][2], 3, f"하락반등 50% 예산이 적용되지 않음: {rec}")

    def test_exit_summary_line_and_jsonl_on_full_liquidation(self):
        nh.bot_managed_qty["005930"] = 3
        nh.trailing_state["005930"] = {"half_sold": True, "trailing_active": True, "peak_pnl": 4.0,
                                        "track": "A", "entry_day": "2026-11-28",
                                        "entered_at": time.time() - 45 * 60, "name": "삼성전자"}
        nh.pending_orders["005930"] = {"side": "sell", "qty": 3, "remaining_qty": 3, "filled_qty": 0,
                                        "ts": time.time(), "status": nh.ORDER_STATUS_ACCEPTED,
                                        "reason": "목표익절 +3.00%"}
        _out, log = self._quiet(nh.record_fill, "005930", "sell", 3, 10_300, 10_000.0, "테스트")
        self.assertIn("[청산요약] 005930 삼성전자 [Track=A]", log, f"청산요약 1줄이 없음: {log!r}")
        self.assertIn("보유 45분", log)
        self.assertIn("사유=목표익절", log)
        path = pathlib.Path(self.tmpdir) / "nh_exit_log.jsonl"
        self.assertTrue(path.exists(), "logs/nh_exit_log.jsonl 이 생성되지 않음")
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["track"], "A")
        self.assertEqual(rows[0]["code"], "005930")
        self.assertGreater(rows[0]["net_krw"], 0, "세금·수수료 차감 순손익이 계산되지 않음")


class NhFinalProPatchTest(unittest.TestCase):
    """2026-12-01 수익성+안정성 최종 통합 패치: 45분 회전·상위20위·VWAP·매도벽·09:05 이후 진입·상한 10%·거래량 눌림."""

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "DRY_RUN": nh.DRY_RUN,
            "get_nh_quote": nh.get_nh_quote, "get_nh_quote_full": nh.get_nh_quote_full,
            "place_order": nh.place_order, "is_eod_close_window": nh.is_eod_close_window,
            "is_opening_gap_window": nh.is_opening_gap_window,
            "is_opening_early_window": nh.is_opening_early_window,
            "is_opening_quiet_window": nh.is_opening_quiet_window,
            "is_buy_window": nh.is_buy_window, "is_market_panic": nh.is_market_panic,
            "check_5d_trend_and_surge": nh.check_5d_trend_and_surge,
            "is_bounce_confirmed": nh.is_bounce_confirmed,
            "entry_strategy_check_nh": nh.entry_strategy_check_nh,
            "get_adaptive_scale": nh.get_adaptive_scale,
            "get_intraday_vwap_nh": nh.get_intraday_vwap_nh,
            "get_minute_bars": nh.get_minute_bars,
            "requests": nh.requests,
            "check_vi_halt_nh": nh.check_vi_halt_nh,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_pro_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.DRY_RUN = True
        for store in (nh.pending_orders, nh.parked_buy_orders, nh.unresolved_side_orders,
                      nh.bot_managed_qty, nh.trailing_state, nh.last_order_ts):
            store.clear()
        nh.daily_trades.clear()
        nh.daily_buys = 0
        nh.daily_stop_losses = 0
        nh.daily_stop_loss_codes.clear()
        nh.ignored_codes.clear()
        nh.daily_realized_pnl_krw = 0.0
        nh.consecutive_price_failures = 0
        nh._MINUTE_BAR_CACHE.clear()
        nh._LAST_QUOTE_DEPTH.clear()
        nh._VWAP_CACHE.clear()
        nh._OPENING_QUIET_LOGGED["logged"] = False
        nh.is_eod_close_window = lambda: False
        nh.is_opening_gap_window = lambda: False
        nh.is_opening_early_window = lambda: False
        nh.is_opening_quiet_window = lambda: False
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        nh.check_vi_halt_nh = lambda code: {"halted": False, "unknown": False, "note": "정상(테스트 stub)"}
        self.sold = []
        nh.place_order = lambda side, code, qty, price=0, reason="", **kw: (
            self.sold.append((side, code, qty, reason))
            or {"accepted": True, "filled_qty": qty, "fill_price": float(kw.get("ref_price") or 0),
                "pending_qty": 0})

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)
        for store in (nh.pending_orders, nh.parked_buy_orders, nh.unresolved_side_orders,
                      nh.bot_managed_qty, nh.trailing_state, nh.last_order_ts):
            store.clear()
        nh._MINUTE_BAR_CACHE.clear()
        nh._LAST_QUOTE_DEPTH.clear()
        nh._VWAP_CACHE.clear()

    def _quiet(self, fn, *a, **k):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            out = fn(*a, **k)
        return out, buf.getvalue()

    # ---------------- 45분 기회비용 회전 ----------------
    def _held_state(self, elapsed_min, pnl_now=1.0):
        nh.trailing_state["005930"] = {"half_sold": False, "trailing_active": False,
                                        "peak_pnl": max(pnl_now, 1.0), "tp1_pct": 3.0, "track": "A",
                                        "entry_day": nh.today_str_now(),
                                        "entered_at": time.time() - elapsed_min * 60, "name": "삼성전자"}

    def test_rotation_exits_stagnant_position_nh(self):
        self._held_state(46, 1.2)
        nh.get_nh_quote = lambda code: (10_120, 10_200)      # +1.2%
        _out, log = self._quiet(nh.monitor_positions, {"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual([r for _, _, _, r in self.sold], ["기회비용회전-45m +1.20%"],
                         f"45분 회전 청산이 작동하지 않음: {self.sold}")
        self.assertIn("🔄 [기회비용회전-45m]", log)

    def test_rotation_stage1_30min_takes_1_5pct_nh(self):
        """1단계: 30분 경과 + >= +1.5%면 [기회비용회전-30m] 전량 익절"""
        self.assertEqual(nh.ROTATION_STAGE1_SEC, 1800)
        self.assertEqual(nh.ROTATION_STAGE1_MIN_PNL_PCT, 1.5)
        st = {"half_sold": False, "trailing_active": False, "peak_pnl": 1.6}
        self.assertEqual(nh.evaluate_time_rotation(st, 1.5, 1800)["stage"], 30)
        self.assertEqual(nh.evaluate_time_rotation(st, 1.49, 1800)["action"], "hold")
        self.assertEqual(nh.evaluate_time_rotation(st, 2.0, 1799)["action"], "hold")
        self.assertEqual(nh.evaluate_time_rotation({"trailing_active": True}, 2.0, 1900)["action"], "hold")

        self._held_state(31, 1.6)
        nh.get_nh_quote = lambda code: (10_160, 10_200)      # +1.6%
        _out, log = self._quiet(nh.monitor_positions, {"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual([r for _, _, _, r in self.sold], ["기회비용회전-30m +1.60%"],
                         f"30분 +1.6% 회전이 작동하지 않음: {self.sold}")
        self.assertIn("🔄 [기회비용회전-30m]", log)

    def test_rotation_respects_window_and_swing_keep(self):
        # 40분이면 아직 회전 아님
        self._held_state(40, 1.2)
        nh.get_nh_quote = lambda code: (10_120, 10_200)
        nh.monitor_positions({"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual(self.sold, [], f"40분인데 회전 청산: {self.sold}")

        # 15:14~15:18 스윙 유지 대상은 회전 제외
        self.sold.clear()
        self._held_state(60, 1.2)
        nh.is_eod_close_window = lambda: True
        nh.get_nh_quote = lambda code: (10_120, 10_200)
        nh.fetch_day_change_pct = lambda code: 3.0
        nh.fetch_index_change_pct = lambda: {"KOSPI": 0.3, "KOSDAQ": 0.1}
        _out, log = self._quiet(nh.monitor_positions, {"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual(self.sold, [], f"스윙 유지 종목을 회전으로 팔았음: {self.sold}")
        self.assertIn("[스윙유지] 005930", log)

        # +0.3%면 2단계 기준(0.5%) 미달로 유지
        self.sold.clear()
        nh.is_eod_close_window = lambda: False
        self._held_state(50, 0.3)
        nh.get_nh_quote = lambda code: (10_030, 10_100)
        nh.monitor_positions({"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual(self.sold, [], f"+0.3%(45분 기준 미달)를 회전 청산: {self.sold}")

    def test_rotation_skips_position_without_entered_at_immediately(self):
        """진입 시각을 모르는(수동 이관) 종목을 즉시 회전하지 않는다."""
        nh.trailing_state["000660"] = {"half_sold": False, "trailing_active": False, "peak_pnl": 1.0,
                                        "tp1_pct": 3.0}
        nh.get_nh_quote = lambda code: (10_120, 10_200)
        nh.monitor_positions({"000660": {"qty": 2, "avg_price": 10_000.0}})
        self.assertEqual(self.sold, [], f"진입시각 없는 종목을 즉시 회전함: {self.sold}")
        self.assertIn("entered_at", nh.trailing_state["000660"])

    # ---------------- 거래대금 상위 20위 · 상한 10% ----------------
    def _fake_naver(self, stocks):
        class _R:
            def __init__(self, payload):
                self._p = payload
            def json(self):
                return self._p

        def _get(url, headers=None, timeout=None, **kw):
            return _R({"stocks": stocks})
        nh.requests = types.SimpleNamespace(get=_get)

    def test_candidate_limit_and_change_cap(self):
        self.assertEqual(nh.MAX_CHANGE_PCT, 10.0, f"트랙 A 상한이 10%가 아님: {nh.MAX_CHANGE_PCT}")
        self.assertEqual(nh.SCAN_CANDIDATE_LIMIT, 20)
        stocks = [{"itemCode": f"{i:06d}", "stockName": f"종목{i}", "closePrice": "10000",
                   "fluctuationsRatio": 3.0, "accumulatedTradingValue": str(100_000 - i * 100)}
                  for i in range(1, 41)]
        stocks.append({"itemCode": "999999", "stockName": "과열주", "closePrice": "10000",
                       "fluctuationsRatio": 11.0, "accumulatedTradingValue": "999999"})
        self._fake_naver(stocks)
        cands = nh.scan_leading_stocks(limit=50)
        self.assertEqual(len(cands), 20, f"상위 20위로 정예화되지 않음: {len(cands)}종목")
        self.assertNotIn("999999", [c["code"] for c in cands], "+11% 과열주가 후보에 들어옴(상한 10%)")

    # ---------------- 거대 매도벽 ----------------
    def _depth_quote(self, ask5, bid5):
        o0 = {"stck_prpr": 10_000}
        for i in range(1, 6):
            o0[f"askp_rsqn{i}"] = ask5
            o0[f"bidp_rsqn{i}"] = bid5
        return o0

    def test_sell_wall_from_current_price_depth(self):
        nh._record_quote_depth("005930", self._depth_quote(10_000, 500))   # 매도 5단 50,000 vs 매수 2,500
        self.assertEqual(nh.get_nh_depth("005930"), (50_000.0, 2_500.0))
        self.assertTrue(nh.is_sell_wall_nh("005930"), "3배 초과 매도벽을 통과시킴")
        nh._record_quote_depth("000660", self._depth_quote(1_000, 900))
        self.assertFalse(nh.is_sell_wall_nh("000660"), "균형 호가를 매도벽으로 오판")
        self.assertIsNone(nh.is_sell_wall_nh("035420"), "호가 잔량 미상은 None(폴백)이어야 함")
        # 매수 잔량 0은 비교 불가 → 벽으로 본다
        nh._record_quote_depth("051910", self._depth_quote(1_000, 0))
        self.assertTrue(nh.is_sell_wall_nh("051910"))

    def test_sell_wall_blocks_scan_entry(self):
        nh._record_quote_depth("005930", self._depth_quote(10_000, 500))   # 매도벽 상태
        nh.get_nh_quote_full = lambda code: (9_850, 10_000, 9_800, 9_840, 1_000_000)   # -1.5% 눌림
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 1.5)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.get_intraday_vwap_nh = lambda code: None
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought, 0, "매도벽 종목을 매수함")
        self.assertIn("[매도벽회피]", log, f"매도벽 회피 로그가 없음: {log!r}")

    # ---------------- 트랙 A VWAP ----------------
    def test_intraday_vwap_and_gate(self):
        bars = [{"open": 10_000, "high": 10_100, "low": 9_900, "close": 10_000, "vol": 100}
                for _ in range(5)]
        bars.append({"open": 10_000, "high": 10_000, "low": 10_000, "close": 10_000, "vol": 9_999})  # 형성 중
        nh.get_minute_bars = lambda code: (bars, "테스트")
        self.assertAlmostEqual(nh.get_intraday_vwap_nh("005930"), 10_000.0, places=3)
        # 봉 부족 → None(기존 필터 유지)
        nh._VWAP_CACHE.clear()
        nh.get_minute_bars = lambda code: (bars[:3], "테스트")
        self.assertIsNone(nh.get_intraday_vwap_nh("000660"))

        # 현재가 < VWAP → 트랙 A 진입 보류
        nh._LAST_QUOTE_DEPTH.clear()
        nh.get_nh_quote_full = lambda code: (9_850, 10_000, 9_800, 9_840, 1_000_000)
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 1.5)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        nh.get_intraday_vwap_nh = lambda code: 9_900.0      # 현재가 9,850 < VWAP 9,900
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought, 0, "VWAP 아래인데 트랙 A 진입함")
        self.assertIn("[VWAP아래]", log, f"VWAP 보류 로그가 없음: {log!r}")

        # VWAP 계산 불가 → 차단하지 않고 기존 필터로 진입
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        self.sold.clear()
        nh.get_intraday_vwap_nh = lambda code: None
        bought2, log2 = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                    [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought2, 1, f"VWAP 미확인을 차단으로 처리함: {log2[-500:]}")
        self.assertIn("[VWAP미확인]", log2)

    # ---------------- 09:00~09:05 시초가 흔들림 ----------------
    def test_opening_quiet_window_blocks_new_buys(self):
        nh.is_opening_quiet_window = lambda: True
        nh.get_nh_quote_full = lambda code: (10_000, 10_100, 9_900, 9_900, 1_000_000)
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought, 0, "09:00~09:05에 신규 매수함")
        self.assertIn("[장초반대기] 09:00~09:05", log, log[-400:])
        self.assertIn("09:05 이후 신규 진입", log)
        # 같은 구간에서 보유 감시(monitor_positions)는 정상 동작
        nh.trailing_state["005930"] = {"half_sold": False, "trailing_active": False, "peak_pnl": 0.0,
                                        "tp1_pct": 3.0, "entered_at": time.time()}
        nh.get_nh_quote = lambda code: (9_700, 10_000)     # -3.0% 손절
        nh.monitor_positions({"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertTrue([r for _, _, _, r in self.sold if r.startswith("손절")],
                        f"시초 흔들림 구간에서 보유 손절 감시가 멈춤: {self.sold}")

    # ---------------- 눌림 거래량 수축 → 반등 재증가 ----------------
    def _minute_series(self, pull_vol=500, rebound_vol=900, prev_vol=600, peak_vol=1_000):
        bars = [{"open": 9_900, "high": 10_000, "low": 9_900, "close": 10_000, "vol": peak_vol}]
        for _ in range(5):
            bars.append({"open": 9_950, "high": 9_950, "low": 9_450, "close": 9_500, "vol": pull_vol})
        bars.append({"open": 9_450, "high": 9_500, "low": 9_400, "close": 9_450, "vol": prev_vol})
        bars.append({"open": 9_450, "high": 9_600, "low": 9_450, "close": 9_550, "vol": rebound_vol})
        bars.append({"open": 9_550, "high": 9_560, "low": 9_540, "close": 9_555, "vol": 10})   # 형성 중
        return bars

    def test_pullback_volume_pattern(self):
        closed = self._minute_series()[:-1]
        ok, note = nh._pullback_volume_pattern(closed)
        self.assertTrue(ok, f"눌림 거래량 수축→반등 재증가를 인정하지 않음: {note}")
        # 눌림 구간 거래량이 고점보다 크면 수축이 아니다
        closed2 = self._minute_series(pull_vol=1_500)[:-1]
        ok2, note2 = nh._pullback_volume_pattern(closed2)
        self.assertFalse(ok2, f"거래량 수축이 없는데 통과: {note2}")
        # 반등 봉 거래량이 직전 봉보다 줄면 재증가 아님
        closed3 = self._minute_series(rebound_vol=300)[:-1]
        ok3, _n3 = nh._pullback_volume_pattern(closed3)
        self.assertFalse(ok3, "반등 거래량이 줄었는데 통과")

    def test_minute_bounce_requires_volume_pattern_only_for_track_a(self):
        nh.get_minute_bars = lambda code: (self._minute_series(), "테스트")
        self.assertTrue(nh._minute_bar_bounce_confirmed("005930", pullback_volume=True),
                        "눌림 거래량 패턴 충족인데 탈락")
        nh._MINUTE_BAR_CACHE.clear()
        nh.get_minute_bars = lambda code: (self._minute_series(pull_vol=1_500), "테스트")
        self.assertFalse(nh._minute_bar_bounce_confirmed("005930", pullback_volume=True),
                         "트랙 A에 거래량 수축 확인을 요구하지 않음")
        nh._MINUTE_BAR_CACHE.clear()
        self.assertTrue(nh._minute_bar_bounce_confirmed("005930", pullback_volume=False),
                        "트랙 A 아닌 경우까지 거래량 패턴을 요구함")


class NhReferencePatchTest(unittest.TestCase):
    """2026-12-01 레퍼런스 보완(ChatGPT·제미나이) + 셋톡 키링#352·부이#353: 호가단위·VI제외·환경변수·반등확인·빈 호가."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="nh_ref_")
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "DRY_RUN": nh.DRY_RUN,
            "USE_MOCK": nh.USE_MOCK, "ACCOUNT_NO": nh.ACCOUNT_NO, "call": nh.call,
            "get_nh_quote": nh.get_nh_quote, "get_nh_quote_full": nh.get_nh_quote_full,
            "place_order": nh.place_order, "is_eod_close_window": nh.is_eod_close_window,
            "is_opening_gap_window": nh.is_opening_gap_window,
            "is_opening_early_window": nh.is_opening_early_window,
            "is_opening_quiet_window": nh.is_opening_quiet_window,
            "is_buy_window": nh.is_buy_window, "is_market_panic": nh.is_market_panic,
            "check_5d_trend_and_surge": nh.check_5d_trend_and_surge,
            "is_bounce_confirmed": nh.is_bounce_confirmed,
            "entry_strategy_check_nh": nh.entry_strategy_check_nh,
            "get_intraday_vwap_nh": nh.get_intraday_vwap_nh,
            "get_minute_bars": nh.get_minute_bars,
            "status_of": nh.status_of,
        }
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.DRY_RUN = True
        for store in (nh.pending_orders, nh.parked_buy_orders, nh.unresolved_side_orders,
                      nh.bot_managed_qty, nh.trailing_state, nh.last_order_ts,
                      nh._LAST_QUOTE_DEPTH, nh._MINUTE_BAR_CACHE, nh._VWAP_CACHE,
                      nh._prev_scan_prices):
            store.clear()
        nh.daily_buys = 0
        nh.daily_stop_losses = 0
        nh.daily_stop_loss_codes.clear()
        nh.ignored_codes.clear()
        nh.daily_realized_pnl_krw = 0.0
        nh.consecutive_price_failures = 0
        nh._VI_WARN_TS["ts"] = 0.0
        nh._OPENING_QUIET_LOGGED["logged"] = False
        nh.is_eod_close_window = lambda: False
        nh.is_opening_gap_window = lambda: False
        nh.is_opening_early_window = lambda: False
        nh.is_opening_quiet_window = lambda: False
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        self.sold = []
        nh.place_order = lambda side, code, qty, price=0, reason="", **kw: (
            self.sold.append((side, code, qty, reason))
            or {"accepted": True, "filled_qty": qty, "fill_price": float(kw.get("ref_price") or 0),
                "pending_qty": 0})

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)
        for store in (nh.pending_orders, nh.parked_buy_orders, nh.unresolved_side_orders,
                      nh.bot_managed_qty, nh.trailing_state, nh.last_order_ts,
                      nh._LAST_QUOTE_DEPTH, nh._MINUTE_BAR_CACHE, nh._VWAP_CACHE,
                      nh._prev_scan_prices):
            store.clear()

    def _quiet(self, fn, *a, **k):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            out = fn(*a, **k)
        return out, buf.getvalue()

    # ---------------- KRX 7단계 호가 단위 ----------------
    def test_krx_tick_size_seven_steps_and_boundaries(self):
        table = [
            (1, 1), (1_999, 1), (2_000, 5), (4_999, 5), (5_000, 10), (19_999, 10),
            (20_000, 50), (49_999, 50), (50_000, 100), (199_999, 100),
            (200_000, 500), (499_999, 500), (500_000, 1_000), (1_000_000, 1_000),
        ]
        for price, expect in table:
            self.assertEqual(nh.krx_tick_size(price), expect, f"호가단위 오류: {price:,}원 → {expect}원이어야 함")
        self.assertEqual(nh.krx_tick_size(None), 1, "None 가격은 1원 단위로 안전 처리")
        self.assertEqual(nh.krx_tick_size(float("nan")), 1, "NaN 가격은 1원 단위로 안전 처리")
        # 내림 정렬: 호가에 없는 가격이 나가지 않게 한다
        self.assertEqual(nh.floor_to_krx_tick(2_003), 2_000)
        self.assertEqual(nh.floor_to_krx_tick(5_019), 5_010)
        self.assertEqual(nh.floor_to_krx_tick(20_099), 20_050)
        self.assertEqual(nh.floor_to_krx_tick(499_999), 499_500)
        self.assertEqual(nh.floor_to_krx_tick(500_999), 500_000)
        self.assertEqual(nh.floor_to_krx_tick(2_000), 2_000, "경계값 자체가 내림으로 바뀌면 안 된다")
        self.assertEqual(nh.floor_to_krx_tick(None), 0, "잘못된 가격은 0 → 주문 보류")
        self.assertEqual(nh.floor_to_krx_tick(float("nan")), 0, "NaN 가격은 0 → 주문 보류")

    def test_place_order_aligns_limit_price_to_tick(self):
        nh.DRY_RUN = False
        nh.USE_MOCK = False
        nh.ACCOUNT_NO = "210-01-000000"
        sent = {}

        def _call(endpoint, payload, *a, **k):
            sent["endpoint"] = endpoint
            sent["payload"] = payload
            raise RuntimeError("테스트: 주문 전송 직전 캡처 후 중단")

        nh.call = _call
        real_place_order = self.orig["place_order"]
        _out, log = self._quiet(real_place_order, "buy", "005930", 2, price=5_003,
                                reason="호가정렬테스트", before_qty=0)
        self.assertEqual(sent.get("payload", {}).get("orr_pr"), 5_000,
                         f"지정가가 KRX 호가 단위로 정렬되지 않음: {sent.get('payload')}")
        self.assertIn("[호가정렬]", log)

        # 호가로 만들 수 없는 가격(NaN)은 주문 전에 거부
        sent.clear()
        res = real_place_order("buy", "005930", 2, price=float("nan"), reason="NaN가격", before_qty=0)
        self.assertTrue(res.get("blocked"), f"NaN 지정가를 막지 않음: {res}")
        self.assertEqual(sent, {}, "NaN 가격인데 주문 API를 호출함")

    # ---------------- VI·정리매매 제외 ----------------
    def test_check_vi_halt_nh_uses_real_fields(self):
        nh.USE_MOCK = False
        calls = []

        def _call(endpoint, params, *a, **k):
            calls.append((endpoint, params))
            return {"Output_0": {"stck_prpr": 10_000, "sltr_yn": ""},
                    "Output_2": {"vi_type_code": "0"}, "rsp_cd": "00000", "rsp_msg": "조회가 완료되었습니다."}

        nh.call = _call
        self.assertFalse(nh.check_vi_halt_nh("005930")["halted"], "정상 종목을 VI로 막음")
        self.assertEqual(calls[0][1].get("market_cd"), "UNT",
                         "VI 필드는 UNT 조회에서만 내려온다(실응답 확인)")

        nh.call = lambda *a, **k: {"Output_0": {"stck_prpr": 10_000},
                                   "Output_2": {"vi_type_code": "1"}, "rsp_cd": "00000"}
        vi = nh.check_vi_halt_nh("000660")
        self.assertTrue(vi["halted"], f"VI발동(KRX)을 통과시킴: {vi}")
        self.assertIn("VI발동(KRX", vi["note"])

        nh.call = lambda *a, **k: {"Output_0": {"stck_prpr": 10_000},
                                   "Output_2": {"vi_type_code": "2"}, "rsp_cd": "00000"}
        self.assertIn("VI발동(NXT", nh.check_vi_halt_nh("000660")["note"])

        # 정리매매 종목도 진입 제외
        nh.call = lambda *a, **k: {"Output_0": {"stck_prpr": 1_000, "sltr_yn": "Y"},
                                   "Output_2": {"vi_type_code": "0"}, "rsp_cd": "00000"}
        self.assertTrue(nh.check_vi_halt_nh("123456")["halted"], "정리매매종목을 통과시킴")

        # 필드 없음·조회 실패 → unknown(기존 필터 유지), halted 아님
        nh.call = lambda *a, **k: {"Output_0": {"stck_prpr": 10_000}, "rsp_cd": "00000"}
        self.assertTrue(nh.check_vi_halt_nh("035420")["unknown"], "VI 필드 없음을 unknown으로 표시 안 함")

        def _boom(*a, **k):
            raise RuntimeError("네트워크 오류")
        nh.call = _boom
        vi_err = nh.check_vi_halt_nh("035420")
        self.assertTrue(vi_err["unknown"] and not vi_err["halted"], f"조회 실패 처리 오류: {vi_err}")

        nh.USE_MOCK = True
        nh.call = _boom
        self.assertTrue(nh.check_vi_halt_nh("035420")["unknown"], "모의서버는 VI 미확인으로 처리")

    def test_scan_skips_vi_active_stock(self):
        nh.get_nh_quote_full = lambda code: (9_850, 10_000, 9_800, 9_840, 1_000_000)   # -1.5% 눌림
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 1.5)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.get_intraday_vwap_nh = lambda code: None
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        nh.check_vi_halt_nh = lambda code: {"halted": True, "unknown": False,
                                           "note": "VI발동(KRX, vi_type_code=1)"}
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought, 0, "VI 발동 종목을 신규 매수함")
        self.assertEqual(self.sold, [], f"VI 발동 종목에 주문을 넣음: {self.sold}")
        self.assertIn("[VI발동제외]", log, f"VI 제외 로그가 없음: {log[-300:]}")

    def test_scan_blocks_entry_when_vi_unknown(self):
        """챗GPT 지적(2026-12-02): 실전(USE_MOCK=False)은 VI 미확인을 '기존 필터 유지'가 아니라 신규 진입 차단(fail-closed)."""
        nh.USE_MOCK = False   # 2026-12-02: VI 미확인 차단은 실전 전용(모의는 통과 — test_scan_allows_entry_when_vi_unknown_in_mock)
        nh.get_nh_quote_full = lambda code: (9_850, 10_000, 9_800, 9_840, 1_000_000)
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 1.5)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.get_intraday_vwap_nh = lambda code: None
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        for note in ("vi_type_code 필드 없음", "VI 조회 실패(TimeoutError: timeout)"):
            if hasattr(nh, "_VI_WARN_BY_CODE"):
                nh._VI_WARN_BY_CODE.clear()
            nh.check_vi_halt_nh = lambda code, _n=note: {"halted": False, "unknown": True, "note": _n}
            bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                      [{"code": "005930", "name": "삼성전자"}])
            self.assertEqual(bought, 0, f"VI 미확인인데 신규 매수함({note}): {log[-400:]}")
            self.assertEqual(self.sold, [], f"VI 미확인인데 주문을 넣음({note}): {self.sold}")
            self.assertIn("[VI미확인차단]", log, f"VI 미확인 차단 로그가 없음({note}): {log[-300:]}")

    def test_scan_allows_entry_when_vi_unknown_in_mock(self):
        """모의투자(USE_MOCK=True)는 VI 조회가 막혀 늘 unknown → 매수를 막지 않는다(2026-12-02 원석님 승인).

        실전(USE_MOCK=False)은 종전대로 fail-closed, VI '발동(halted)'은 모의에서도 계속 제외한다.
        """
        nh.USE_MOCK = True
        if hasattr(nh, "_VI_WARN_BY_CODE"):
            nh._VI_WARN_BY_CODE.clear()
        nh.get_nh_quote_full = lambda code: (9_850, 10_000, 9_800, 9_840, 1_000_000)
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 1.5)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.get_intraday_vwap_nh = lambda code: None
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        nh.check_vi_halt_nh = lambda code: {"halted": False, "unknown": True, "note": "vi_type_code 필드 없음(모의)"}
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought, 1, f"모의투자에서 VI 미확인으로 매수가 막힘: {log[-400:]}")
        self.assertTrue([s for s in self.sold if s[0] == "buy" and s[1] == "005930"], self.sold)
        self.assertIn("[VI미확인-모의통과]", log, f"모의 통과 로그가 없음: {log[-300:]}")
        self.assertNotIn("[VI미확인차단]", log, "모의인데 fail-closed 차단 로그가 남음")

        # VI '발동(halted)'은 모의에서도 신규 매수 제외
        nh.check_vi_halt_nh = lambda code: {"halted": True, "unknown": False, "note": "VI발동(KRX, vi_type_code=1)"}
        self.sold.clear()
        bought2, log2 = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                    [{"code": "000660", "name": "SK하이닉스"}])
        self.assertEqual(bought2, 0, f"VI 발동 종목을 모의에서 매수함: {log2[-300:]}")
        self.assertIn("[VI발동제외]", log2, log2[-300:])

        # 실전(USE_MOCK=False)은 여전히 fail-closed
        nh.USE_MOCK = False
        if hasattr(nh, "_VI_WARN_BY_CODE"):
            nh._VI_WARN_BY_CODE.clear()
        nh.check_vi_halt_nh = lambda code: {"halted": False, "unknown": True, "note": "vi_type_code 필드 없음"}
        self.sold.clear()
        bought3, log3 = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                    [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought3, 0, f"실전에서 VI 미확인을 통과시킴: {log3[-400:]}")
        self.assertIn("[VI미확인차단]", log3, log3[-300:])

    def test_vi_unknown_block_does_not_stop_sell_monitoring(self):
        """신규 진입만 막고, 보유 종목 손절·트레일링 매도 감시는 계속 돈다(실전 USE_MOCK=False)."""
        nh.USE_MOCK = False
        if hasattr(nh, "_VI_WARN_BY_CODE"):
            nh._VI_WARN_BY_CODE.clear()
        nh.check_vi_halt_nh = lambda code: {"halted": False, "unknown": True, "note": "vi_type_code 필드 없음"}
        nh.get_nh_quote_full = lambda code: (9_850, 10_000, 9_800, 9_840, 1_000_000)
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 1.5)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.get_intraday_vwap_nh = lambda code: None
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        bought, _log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                   [{"code": "005930", "name": "삼성전자"}])
        self.assertEqual(bought, 0)
        # 손절선(-2.5% 이하)을 밑도는 보유 종목은 VI 미확인과 무관하게 매도돼야 한다
        nh.get_nh_quote = lambda code: (9_700, 9_700)
        nh.monitor_positions({"005930": {"qty": 2, "avg_price": 10_000.0}})
        self.assertTrue(any(side == "sell" and code == "005930" for side, code, _q, _r in self.sold),
                        f"VI 미확인 차단이 손절 매도까지 막음: {self.sold}")

    # ---------------- 트랙 A 반등 확인 우회 버그 ----------------
    def test_bounce_confirmed_pullback_requires_volume_pattern_even_when_price_rises(self):
        nh._prev_scan_prices["005930"] = (10_000, time.time())
        orig = nh._minute_bar_bounce_confirmed
        try:
            nh._minute_bar_bounce_confirmed = lambda code, pullback_volume=False: False
            _out, log = self._quiet(nh.is_bounce_confirmed, "005930", 10_100, pullback_volume=True)
            self.assertFalse(_out, "가격 상승만으로 트랙 A 거래량 패턴 검사를 건너뜀")
            self.assertIn("[눌림거래량제외]", log)

            nh._prev_scan_prices["005930"] = (10_000, time.time())
            self.assertTrue(nh.is_bounce_confirmed("005930", 10_100, pullback_volume=False),
                            "트랙 B(가격 상승)까지 분봉 확인을 요구함")

            nh._minute_bar_bounce_confirmed = lambda code, pullback_volume=False: pullback_volume
            nh._prev_scan_prices["005930"] = (10_000, time.time())
            self.assertTrue(nh.is_bounce_confirmed("005930", 10_100, pullback_volume=True),
                            "패턴을 통과했는데도 진입을 막음")
        finally:
            nh._minute_bar_bounce_confirmed = orig

    # ---------------- 빈 호가 방어 ----------------
    def test_quote_depth_empty_orderbook_goes_unconfirmed(self):
        def _quote(ask, bid):
            o0 = {"stck_prpr": 10_000}
            for i in range(1, 6):
                o0[f"askp_rsqn{i}"] = ask
                o0[f"bidp_rsqn{i}"] = bid
            return o0

        nh._record_quote_depth("005930", _quote(0, 0))
        self.assertIsNone(nh.get_nh_depth("005930"), "매수·매도 0 잔량을 호가로 저장함")
        self.assertIsNone(nh.is_sell_wall_nh("005930"), "빈 호가를 '벽 없음'으로 통과시킴")

        nh._record_quote_depth("000660", _quote("", ""))
        self.assertIsNone(nh.is_sell_wall_nh("000660"), "빈 문자열 호가를 통과시킴")

        nh._record_quote_depth("035420", _quote(1_000, 0))
        self.assertTrue(nh.is_sell_wall_nh("035420"), "매수 잔량 0(비교 불가)은 벽으로 봐야 함")

    # ---------------- 잔고 연속조회 완결성 ----------------
    class _Meta:
        def __init__(self, cts=None, cts_flag=None, has_next=False):
            self.cts = cts
            self.cts_flag = cts_flag
            self.has_next = has_next

    def test_balance_pagination_must_complete(self):
        """연속조회 키(cts)가 남아 있는데 끊기면 부분 목록으로 보유를 판단하지 않는다(fail-closed)"""
        nh.DRY_RUN = False
        nh.status_of = lambda res: (res.get("rsp_cd"), res.get("rsp_msg"))

        def _row(code):
            return {"iem_cd": code, "rsdl_qty": 1, "itg_bnc_qty": 1, "phs_pr": 10_000}

        # ① 3페이지 끝까지 받아야 보유 3종목이 모두 잡힌다
        pages = [
            ({"Output_0": {"orr_pbl_amt2": 100_000}, "Output_1": [_row("005930")],
              "rsp_cd": "00218", "rsp_msg": "계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다."}, self._Meta("C1", "Y", True)),
            ({"Output_0": {"orr_pbl_amt2": 100_000}, "Output_1": [_row("000660")],
              "rsp_cd": "00218", "rsp_msg": "계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다."}, self._Meta("C2", "Y", True)),
            ({"Output_0": {"orr_pbl_amt2": 100_000}, "Output_1": [_row("281820")],
              "rsp_cd": "00166", "rsp_msg": "조회가 완료되었습니다."}, self._Meta(None, "N", False)),
        ]
        seq = {"i": 0}

        def _call(endpoint, params, *a, **k):
            res, meta = pages[seq["i"]]
            seq["i"] += 1
            return (res, meta) if k.get("want_meta") else res

        nh.call = _call
        holdings, cash = nh.get_holdings_and_cash()
        self.assertEqual(sorted(holdings), ["000660", "005930", "281820"],
                         f"연속조회 페이지 누락: {holdings}")
        self.assertEqual(cash, 100_000)

        # ② 20페이지를 다 돌아도 cts가 계속 남아 있으면 예외(fail-closed)로 보류
        def _endless(endpoint, params, *a, **k):
            res = {"Output_0": {"orr_pbl_amt2": 1}, "Output_1": [_row("005930")], "rsp_cd": "00218",
                   "rsp_msg": "계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다."}
            return (res, self._Meta(f"C{time.time_ns()}", "Y", True)) if k.get("want_meta") else res

        nh.call = _endless
        with self.assertRaises(RuntimeError):
            nh.get_holdings_and_cash()

        # ③ cts가 같은 값으로 반복되면 무한루프 대신 중단하고 보류
        same = {"n": 0}

        def _same(endpoint, params, *a, **k):
            same["n"] += 1
            res = {"Output_0": {"orr_pbl_amt2": 1}, "Output_1": [_row("005930")], "rsp_cd": "00218",
                   "rsp_msg": "계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다."}
            return (res, self._Meta("SAME", "Y", True)) if k.get("want_meta") else res

        nh.call = _same
        with self.assertRaises(RuntimeError):
            nh.get_holdings_and_cash()
        self.assertLess(same["n"], 20, "cts 반복을 감지하지 못해 20페이지를 다 돌았습니다")

        # ④ 2페이지 응답 실패 → 부분 목록으로 넘기지 않고 보류
        def _fail_page2(endpoint, params, *a, **k):
            if str(k.get("cts") or ""):
                return ({"rsp_cd": "13642", "rsp_msg": "입력된 일자가 일자 정합성에 맞지 않습니다."}, self._Meta(None, "N", False)) \
                    if k.get("want_meta") else {"rsp_cd": "13642"}
            res = {"Output_0": {"orr_pbl_amt2": 1}, "Output_1": [_row("005930")], "rsp_cd": "00218",
                   "rsp_msg": "계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다."}
            return (res, self._Meta("C1", "Y", True)) if k.get("want_meta") else res

        nh.call = _fail_page2
        with self.assertRaises(RuntimeError):
            nh.get_holdings_and_cash()

    def test_empty_response_rejects_error_code_with_not_found_message(self):
        """오류 코드 + '계좌가 존재하지 않습니다' 문구를 정상 0건으로 통과시키지 않는다(셋톡 부이 #361-1)"""
        nh.DRY_RUN = False
        # 판정 함수: 화이트리스트 코드만 True
        self.assertFalse(nh._ok_empty_response("13642", "계좌가 존재하지 않습니다."),
                         "오류 코드(13642)를 '존재하지 않습니다' 문구만으로 정상 0건 처리함")
        self.assertFalse(nh._ok_empty_response("99999", "데이터가 없습니다."),
                         "허용되지 않은 코드를 메시지 문구만으로 통과시킴")
        self.assertTrue(nh._ok_empty_response("11512", "데이터가 존재하지 않습니다."),
                        "정상 0건(11512)을 거부함")
        self.assertTrue(nh._ok_empty_response("00166", "조회가 완료되었습니다."), "정상 코드(00166) 거부")

        def _stub(payload):
            return lambda *a, **k: payload

        # 미체결 조회: 실패 코드 + '계좌가 존재하지 않습니다' → '미체결 없음'으로 단정하지 않는다
        nh.call = _stub({"Output_0": [], "rsp_cd": "13642", "rsp_msg": "계좌가 존재하지 않습니다."})
        self.assertIsNone(nh.fetch_unfilled_rows(),
                          "오류 코드 + '계좌가 존재하지 않습니다' 응답을 미체결 0건으로 통과시킴")
        nh.call = _stub({"rsp_cd": "99999", "rsp_msg": "계좌가 존재하지 않습니다."})
        self.assertIsNone(nh.fetch_unfilled_rows(), "응답 블록 없는 오류를 0건으로 통과시킴")
        # 정상 0건은 그대로 통과
        nh.call = _stub({"Output_0": [], "rsp_cd": "11512", "rsp_msg": "데이터가 존재하지 않습니다."})
        self.assertEqual(nh.fetch_unfilled_rows(), [], "정상 0건(11512)을 거부함")

    def test_balance_has_next_without_cts_is_incomplete(self):
        """has_next=True(또는 cts_flag=Y)인데 cts가 비면 완료로 보지 않고 잔고불완전으로 보류한다(셋톡 키링 #362-1)"""
        nh.DRY_RUN = False
        nh.status_of = lambda res: (res.get("rsp_cd"), res.get("rsp_msg"))

        def _row(code):
            return {"iem_cd": code, "rsdl_qty": 1, "itg_bnc_qty": 1, "phs_pr": 10_000}

        ok_res = {"Output_0": {"orr_pbl_amt2": 100_000}, "Output_1": [_row("005930")],
                  "rsp_cd": "00218", "rsp_msg": "계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다."}

        # ① has_next=True + cts 없음 → 1페이지 목록을 전체 잔고로 쓰지 않고 보류
        nh.call = lambda endpoint, params, *a, **k: (ok_res, self._Meta(None, None, True)) \
            if k.get("want_meta") else ok_res
        with self.assertRaises(RuntimeError):
            nh.get_holdings_and_cash()

        # ② cts_flag='Y' + cts 없음 → 동일하게 보류
        nh.call = lambda endpoint, params, *a, **k: (ok_res, self._Meta(None, "Y", False)) \
            if k.get("want_meta") else ok_res
        with self.assertRaises(RuntimeError):
            nh.get_holdings_and_cash()

        # ③ 다음 페이지가 없다고 응답(has_next=False·cts_flag='N'·cts 없음)하면 1페이지로 정상 완료
        single = {"Output_0": {"orr_pbl_amt2": 100_000}, "Output_1": [_row("005930")],
                  "rsp_cd": "00166", "rsp_msg": "조회가 완료되었습니다."}
        nh.call = lambda endpoint, params, *a, **k: (single, self._Meta(None, "N", False)) \
            if k.get("want_meta") else single
        holdings, cash = nh.get_holdings_and_cash()
        self.assertEqual(sorted(holdings), ["005930"], f"1페이지 정상 완료를 거부함: {holdings}")
        self.assertEqual(cash, 100_000)

    def test_balance_summary_field_integrity_holds(self):
        """예수금(요약) 필드가 없거나 비숫자·NaN·Inf·음수면 이번 순회를 보류한다(셋톡 큐 #373·키링 #371)."""
        nh.DRY_RUN = False
        nh.status_of = lambda res: (res.get("rsp_cd"), res.get("rsp_msg"))

        def _row(code="005930"):
            return {"iem_cd": code, "rsdl_qty": 1, "itg_bnc_qty": 1, "phs_pr": 10_000}

        def _stub(res):
            nh.call = (lambda endpoint, params, *a, **k:
                       (res, self._Meta(None, "N", False)) if k.get("want_meta") else res)

        def _resp(o0):
            return {"Output_0": o0, "Output_1": [_row()], "rsp_cd": "00166", "rsp_msg": "조회가 완료되었습니다."}

        # ① 예수금·주문가능현금 필드가 하나도 없는 요약 → 예수금 0으로 뭉개지 않고 보류
        for o0 in ({}, {"tot_aet_amt": 100_000, "pft_rt": 1.2}):
            _stub(_resp(o0))
            with self.assertRaises(RuntimeError, msg=f"예수금 필드 없는 요약을 통과시킴: {o0}"):
                nh.get_holdings_and_cash()

        # ② 비숫자·NaN·Inf·음수 예수금 → 보류
        for bad in ("abc", "nan", "inf", -1, "-100"):
            _stub(_resp({"orr_pbl_amt2": bad}))
            with self.assertRaises(RuntimeError, msg=f"비정상 예수금({bad!r})을 통과시킴"):
                nh.get_holdings_and_cash()

        # ③ 쉼표가 들어간 금액 문자열은 정상 해석(실응답 포맷 방어)
        _stub(_resp({"orr_pbl_amt2": "100,000"}))
        holdings, cash = nh.get_holdings_and_cash()
        self.assertEqual(cash, 100_000, f"쉼표 금액 해석 오류: {cash}")
        self.assertEqual(sorted(holdings), ["005930"])

        # ④ 앞 필드가 비어 있으면 다음 후보 필드 사용(종전 순서 유지)
        _stub(_resp({"orr_pbl_amt2": "", "drn_pbl_amt": "55,555"}))
        _, cash = nh.get_holdings_and_cash()
        self.assertEqual(cash, 55_555)

    def test_balance_row_field_and_duplicate_holds(self):
        """종목 행의 코드·수량·평단·중복 무결성 검사 — 불완전·모순 스냅샷이면 매매를 보류한다(셋톡 큐 #373)."""
        nh.DRY_RUN = False
        nh.status_of = lambda res: (res.get("rsp_cd"), res.get("rsp_msg"))

        def _stub(rows):
            res = {"Output_0": {"orr_pbl_amt2": 100_000}, "Output_1": rows,
                   "rsp_cd": "00166", "rsp_msg": "조회가 완료되었습니다."}
            nh.call = (lambda endpoint, params, *a, **k:
                       (res, self._Meta(None, "N", False)) if k.get("want_meta") else res)

        bad_cases = [
            ([{"iem_cd": "5930", "rsdl_qty": 1, "phs_pr": 10_000}], "종목코드 5자리"),
            ([{"iem_cd": "A005930", "rsdl_qty": 1, "phs_pr": 10_000}], "종목코드 접두 문자"),
            ([{"iem_cd": "005930", "phs_pr": 10_000}], "수량 필드 누락"),
            ([{"iem_cd": "005930", "rsdl_qty": "nan", "phs_pr": 10_000}], "수량 NaN"),
            ([{"iem_cd": "005930", "rsdl_qty": "inf", "phs_pr": 10_000}], "수량 Inf"),
            ([{"iem_cd": "005930", "rsdl_qty": -1, "phs_pr": 10_000}], "수량 음수"),
            ([{"iem_cd": "005930", "rsdl_qty": 1, "phs_pr": "nan"}], "평단 NaN"),
            ([{"iem_cd": "005930", "rsdl_qty": 1, "phs_pr": -10_000}], "평단 음수"),
            ([{"iem_cd": "005930", "rsdl_qty": 1, "phs_pr": 10_000},
              {"iem_cd": "005930", "rsdl_qty": 2, "phs_pr": 9_000}], "종목코드 중복"),
            (["garbage-row"], "행이 객체가 아님"),
        ]
        for rows, label in bad_cases:
            _stub(rows)
            out, exc = self._quiet_exc(nh.get_holdings_and_cash)
            self.assertIsInstance(exc, RuntimeError, f"{label} 행을 통과시킴(출력: {out[-300:]})")

        # 정상 행은 종전과 동일하게 반환: 값이 있는 첫 수량 필드(0이면 다음 필드)를 쓰고, 수량 0 행은 보유가 아니다
        _stub([{"iem_cd": "005930", "rsdl_qty": "0", "itg_bnc_qty": "5", "phs_pr": "10,000"},
               {"iem_cd": "000660", "rsdl_qty": "3", "phs_pr": "9,500"},
               {"iem_cd": "035420", "rsdl_qty": "0", "phs_pr": ""},
               {"iem_cd": "068270", "rsdl_qty": "2", "phs_pr": ""},
               # VM 실응답에 정상으로 섞여 오는 '종목·수량 비어 있는 대응 행' → 건너뜀
               {"iem_nm": "", "iem_cd": "", "rsdl_qty": "0", "itg_bnc_qty": "0", "phs_pr": "0"}])
        holdings, cash = nh.get_holdings_and_cash()
        self.assertEqual(cash, 100_000)
        self.assertEqual(sorted(holdings), ["000660", "005930", "068270"], f"행 처리 오류: {holdings}")
        self.assertEqual(holdings["005930"]["qty"], 5, f"수량 필드 선택 오류: {holdings}")
        self.assertEqual(holdings["005930"]["avg_price"], 10_000.0)
        self.assertEqual(holdings["000660"]["qty"], 3)
        self.assertNotIn("035420", holdings, "수량 0 행을 보유로 넣음")
        # 평단이 비어 있는 보유 행은 '오염'이 아니라 '평단 미제공'으로 보아 포지션을 버리지 않는다(그 종목만 판단 생략)
        self.assertEqual(holdings["068270"]["qty"], 2, "평단 미제공만으로 보유를 누락시킴")
        self.assertEqual(holdings["068270"]["avg_price"], 0.0)

        # 종목코드가 비었는데 수량이 살아 있는 행은 종목을 식별할 수 없으므로 보류한다
        _stub([{"iem_nm": "", "iem_cd": "", "rsdl_qty": "7", "phs_pr": "1000"}])
        out, exc = self._quiet_exc(nh.get_holdings_and_cash)
        self.assertIsInstance(exc, RuntimeError, f"종목코드 없는 보유 행을 통과시킴(출력: {out[-300:]})")

    def test_balance_empty_code_row_qty_must_be_valid_zero(self):
        """종목코드가 빈 행은 '수량 필드가 실제로 존재하고 유효한 0'일 때만 건너뛴다(셋톡 키링 #375)."""
        nh.DRY_RUN = False
        nh.status_of = lambda res: (res.get("rsp_cd"), res.get("rsp_msg"))

        def _stub(rows):
            res = {"Output_0": {"orr_pbl_amt2": 100_000}, "Output_1": rows,
                   "rsp_cd": "00166", "rsp_msg": "조회가 완료되었습니다."}
            nh.call = (lambda endpoint, params, *a, **k:
                       (res, self._Meta(None, "N", False)) if k.get("want_meta") else res)

        live_row = {"iem_cd": "005930", "rsdl_qty": "3", "itg_bnc_qty": "3", "phs_pr": "10,000"}

        # ① VM 실응답과 같은 정상 0수량 빈 코드 행(rsdl_qty=itg_bnc_qty=0)은 계속 건너뛴다
        for zero in ("0", 0, 0.0, "0.0", "0.00", " 0 "):
            _stub([live_row, {"iem_nm": "", "iem_cd": "", "rsdl_qty": zero, "itg_bnc_qty": zero,
                              "phs_pr": 0, "ny_stl_qty": -22.0}])
            holdings, cash = nh.get_holdings_and_cash()
            self.assertEqual(sorted(holdings), ["005930"], f"정상 0수량 빈 코드 행({zero!r})을 거부함: {holdings}")
            self.assertEqual(holdings["005930"]["qty"], 3)
            self.assertEqual(cash, 100_000)

        # ② 수량 필드가 비었거나 아예 없으면 0수량으로 단정할 수 없어 보류
        for extra, label in (
            ({"rsdl_qty": "", "itg_bnc_qty": None}, "수량 필드 비움"),
            ({"iem_cd": ""}, "수량 필드 없음"),
        ):
            row = {"iem_nm": "", "iem_cd": ""}
            row.update(extra)
            _stub([live_row, row])
            out, exc = self._quiet_exc(nh.get_holdings_and_cash)
            self.assertIsInstance(exc, RuntimeError, f"빈 코드 행 {label}을 통과시킴(출력: {out[-300:]})")

        # ③ 수량 필드가 비숫자·NaN·Inf·음수면 파싱 실패(None·음수)로 보아 보류한다
        bad_qty_cases = [
            ({"rsdl_qty": "abc"}, "비숫자"),
            ({"rsdl_qty": "nan"}, "NaN"),
            ({"rsdl_qty": "NaN"}, "NaN 대문자"),
            ({"rsdl_qty": "inf"}, "Inf"),
            ({"rsdl_qty": "-inf"}, "-Inf"),
            ({"rsdl_qty": -1}, "음수"),
            ({"rsdl_qty": "-0.5"}, "음수 문자열"),
            ({"rsdl_qty": True}, "bool"),
            ({"rsdl_qty": "0", "itg_bnc_qty": "nan"}, "다른 수량 필드 NaN"),
            ({"rsdl_qty": "0", "itg_bnc_qty": "-2"}, "다른 수량 필드 음수"),
        ]
        for extra, label in bad_qty_cases:
            row = {"iem_nm": "", "iem_cd": "", "phs_pr": 0}
            row.update(extra)
            _stub([live_row, row])
            out, exc = self._quiet_exc(nh.get_holdings_and_cash)
            self.assertIsInstance(exc, RuntimeError, f"빈 코드 행 {label} 수량을 통과시킴(출력: {out[-300:]})")

        # ④ 식별된 종목 행의 수량 파싱 실패도 종전대로 보류(같은 경계가 두 경로에서 일관되게 적용되는지 확인)
        _stub([{"iem_cd": "005930", "rsdl_qty": "nan", "phs_pr": 10_000}])
        out, exc = self._quiet_exc(nh.get_holdings_and_cash)
        self.assertIsInstance(exc, RuntimeError, f"종목코드 있는 NaN 수량 행을 통과시킴(출력: {out[-300:]})")

    def _quiet_exc(self, fn, *a, **k):
        """출력을 모으며 호출하고 (output, 예외 혹은 None)을 돌린다."""
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        err = None
        with redirect_stdout(buf):
            try:
                fn(*a, **k)
            except Exception as e:  # noqa: BLE001
                err = e
        return buf.getvalue(), err

    def test_module_import_survives_non_numeric_common_risk_env(self):
        """공용 RISK_PER_TRADE_PCT가 비숫자여도 import 단계에서 죽지 않고 기본 0.6으로 폴백(셋톡 키링 #362-2)"""
        import subprocess
        code = (
            "import sys, types\n"
            "sys.modules['requests'] = types.ModuleType('requests')\n"
            "dm = types.ModuleType('dotenv'); dm.load_dotenv = lambda *a, **k: None; sys.modules['dotenv'] = dm\n"
            "nm = types.ModuleType('nhplug'); nm.NhplugError = RuntimeError; "
            "nm.call = lambda *a, **k: {}; nm.status_of = lambda *a, **k: '0'; sys.modules['nhplug'] = nm\n"
            "import nh_auto_scanner_trader as m\n"
            "print('RISK=%s' % m.RISK_PER_TRADE_PCT)\n"
        )
        env = dict(os.environ)
        env["RISK_PER_TRADE_PCT"] = "abc"          # 같은 .env에 비숫자 공용 값
        env.pop("NH_RISK_PER_TRADE_PCT", None)
        proc = subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(os.path.abspath(__file__)),
                              env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0,
                         f"비숫자 공용 값에서 모듈 import가 죽었습니다: {(proc.stderr or '')[-400:]}")
        self.assertIn("RISK=0.6", proc.stdout, f"기본값(0.6) 폴백 실패: {proc.stdout}")

    def test_unfilled_empty_list_with_failure_is_unknown(self):
        """미체결 조회가 실패해도 Output_0=[]로 오면 '미체결 없음'으로 통과시키지 않는다(VM 실응답 근거)"""
        nh.DRY_RUN = False

        def _stub(payload):
            return lambda *a, **k: payload

        nh.call = _stub({"Output_0": [], "rsp_cd": "11512", "rsp_msg": "데이터가 존재하지 않습니다."})
        self.assertEqual(nh.fetch_unfilled_rows(), [], "실제 정상 0건 응답(11512)을 거부함")

        nh.call = _stub({"Output_0": [], "rsp_cd": "1364", "rsp_msg": "입력된 일자가 일자 정합성에 맞지 않습니다."})
        self.assertIsNone(nh.fetch_unfilled_rows(), "실패 응답(일자 오류)을 '미체결 없음'으로 통과시킴")

        nh.call = _stub({"rsp_cd": "10006", "rsp_msg": "주문일자 항목을 입력하세요."})
        self.assertIsNone(nh.fetch_unfilled_rows(), "응답 블록 없는 실패를 '미체결 없음'으로 통과시킴")

        nh.call = _stub({"Output_0": []})
        self.assertIsNone(nh.fetch_unfilled_rows(), "판정 불가한 빈 응답을 '미체결 없음'으로 통과시킴")

        rows = [{"iem_cd": "005930", "sby_dit_cd_nm": "매수 주문", "orr_qty": 2, "tot_cns_qty": 0, "ny_cns_qty": 2}]
        nh.call = _stub({"Output_0": rows, "rsp_cd": "00166", "rsp_msg": "조회가 완료되었습니다."})
        self.assertEqual(nh.fetch_unfilled_rows(), rows, "정상 미체결 목록을 거부함")

    # ---------------- 환경변수 네임스페이스 ----------------
    def test_risk_per_trade_pct_env_namespace_nh(self):
        keep = {k: os.environ.get(k) for k in ("NH_RISK_PER_TRADE_PCT", "RISK_PER_TRADE_PCT")}
        try:
            for k in keep:
                os.environ.pop(k, None)
            self.assertAlmostEqual(nh.env_risk_per_trade_pct(0.6), 0.6)
            os.environ["RISK_PER_TRADE_PCT"] = "0.35"           # 같은 .env의 업비트 값
            self.assertAlmostEqual(nh.env_risk_per_trade_pct(0.6), 0.35)
            os.environ["NH_RISK_PER_TRADE_PCT"] = "0.6"        # NH 전용 값이 우선
            self.assertAlmostEqual(nh.env_risk_per_trade_pct(0.6), 0.6,
                                   msg="업비트 값(0.35)이 NH(0.6)를 덮어씀")
            os.environ["NH_RISK_PER_TRADE_PCT"] = "not-a-number"
            self.assertAlmostEqual(nh.env_risk_per_trade_pct(0.6), 0.6)
            self.assertAlmostEqual(nh.RISK_PER_TRADE_PCT, 0.6,
                                   msg=f"NH 기본 허용손실이 0.6%가 아님: {nh.RISK_PER_TRADE_PCT}")
        finally:
            for k, v in keep.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class NhGeminiPatchTest(unittest.TestCase):
    """제미나이 진단 4건(2026-12-02) 회귀 테스트.

    ① 09:00~09:04 익일 갭 손절 사각지대(장 시간 09:00부터·신규 매수만 09:00~09:05 차단)
    ② 시각 표기 `tz=KST`(UTC 서버 9시간 오차 제거)
    ③ USE_MOCK 시세 파싱을 실전과 같은 5개 값으로 일치
    ④ 네이버 조회 requests.Session 재사용 + 호출 간 최소 간격
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="nh_gemini_")
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "DRY_RUN": nh.DRY_RUN,
            "USE_MOCK": nh.USE_MOCK, "requests": nh.requests, "get_kst_now": nh.get_kst_now,
            "KST": nh.KST, "SESSION": nh._NAVER_SESSION, "UNAVAIL": nh._NAVER_SESSION_UNAVAILABLE,
            "WAIT": nh._naver_polite_wait, "FAILS": nh.consecutive_price_failures,
            "is_sell_pending": nh.is_sell_order_pending, "get_nh_quote": nh.get_nh_quote,
        }
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.DRY_RUN = True
        nh.consecutive_price_failures = 0
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.daily_trades.clear()
        nh._DAILY_BAR_CACHE.clear()

    def tearDown(self):
        for k, v in self.orig.items():
            attr = {"SESSION": "_NAVER_SESSION", "UNAVAIL": "_NAVER_SESSION_UNAVAILABLE",
                    "WAIT": "_naver_polite_wait", "FAILS": "consecutive_price_failures",
                    "is_sell_pending": "is_sell_order_pending"}.get(k, k)
            setattr(nh, attr, v)

    # ---------------- ① 09:00~09:04 갭 손절 사각지대 ----------------
    def test_market_opens_at_0900_so_gap_stop_runs(self):
        kst = ZoneInfo("Asia/Seoul")

        def _at(hh, mm):
            return datetime(2026, 12, 2, hh, mm, tzinfo=kst)

        try:
            nh.get_kst_now = lambda: _at(8, 59)
            self.assertFalse(nh.is_market_open(), "08:59는 장 시간이 아님")
            nh.get_kst_now = lambda: _at(9, 0)
            self.assertTrue(nh.is_market_open(), "09:00에 보유 감시(익일갭손절)가 열려야 함")
            self.assertTrue(nh.is_opening_quiet_window(), "09:00~09:05는 시초가 흔들림 구간")
            self.assertEqual(nh.scan_and_buy({}, {}, 10_000_000), 0,
                             "09:00~09:05에 신규 매수가 나가면 안 됨(감시만)")
            nh.get_kst_now = lambda: _at(9, 4)
            self.assertTrue(nh.is_market_open(), "09:04도 보유 감시는 돌아야 함")
            nh.get_kst_now = lambda: _at(9, 6)
            self.assertFalse(nh.is_opening_quiet_window(), "09:05 이후는 신규 진입 창")
            nh.get_kst_now = lambda: _at(15, 30)
            self.assertTrue(nh.is_market_open())
            nh.get_kst_now = lambda: _at(15, 31)
            self.assertFalse(nh.is_market_open(), "15:30 이후 장 종료")

            # 09:00에 전일 보유 종목이 -3%면 갭 손절이 실제로 나간다
            nh.get_kst_now = lambda: _at(9, 0)
            nh.trailing_state["005930"] = {"half_sold": False, "entry_day": "2026-12-01",
                                          "entered_at": time.time() - 86400}
            nh.get_nh_quote = lambda code: (97_000, 100_000)
            nh.is_sell_order_pending = lambda code: False
            out = io.StringIO()
            old_stdout = sys.stdout
            sys.stdout = out
            try:
                nh.monitor_positions({"005930": {"qty": 10, "avg_price": 100_000.0}})
            finally:
                sys.stdout = old_stdout
            self.assertIn("익일갭손절", out.getvalue(), "09:00 갭 하락인데 갭 손절이 돌지 않음")
        finally:
            nh.get_kst_now = self.orig["get_kst_now"]

    # ---------------- ② 시각 표기 KST ----------------
    def test_slippage_log_timestamps_use_kst(self):
        ts = 1_764_633_600.0   # 2025-12-02 06:00 KST = 2025-12-01 21:00 UTC
        nh.KST = ZoneInfo("UTC")   # 봇이 '설정된 시간대'를 쓰는지로 검증(서버 TZ 무관)
        try:
            nh.record_stop_loss_fill_quality(
                "005930",
                {"ts": ts, "price_ref": 10_000.0, "avg_price": 10_000.0, "side": "sell",
                 "reason": "손절 -2.7%", "order_no": "X1"},
                10, 9_700.0,
            )
        finally:
            nh.KST = self.orig["KST"]
        rows = (nh.LOG_DIR / "nh_slippage_log.jsonl").read_text(encoding="utf-8").strip().splitlines()
        row = json.loads(rows[-1])
        want = datetime.fromtimestamp(ts, tz=ZoneInfo("UTC")).strftime("%Y-%m-%d %H:%M:%S")
        naive = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(row["request_ts"], want, f"요청시각이 tz=KST로 기록되지 않음: {row['request_ts']}")
        if want != naive:
            self.assertNotEqual(row["request_ts"], naive, "서버 로컬시각(naive)으로 기록됨")

    # ---------------- ③ USE_MOCK 시세 파싱 일치 ----------------
    def test_use_mock_quote_parses_all_five_fields(self):
        row = [{"closePrice": "200,500", "openPrice": "196,000", "highPrice": "202,500",
                "lowPrice": "194,400", "accumulatedTradingVolume": 9_774_167}]
        urls = []

        class _Resp:
            status_code = 200

            def raise_for_status(self):
                return None

            def json(self):
                return row

        def _get(url, headers=None, timeout=5):
            urls.append(url)
            return _Resp()

        nh.requests = types.SimpleNamespace(get=_get)   # Session 없음 → 단발 GET 폴백
        nh._NAVER_SESSION = None
        nh._NAVER_SESSION_UNAVAILABLE = False
        nh.USE_MOCK = True
        self.assertEqual(nh.get_nh_quote_full("005930"), (200_500, 202_500, 194_400, 196_000, 9_774_167),
                         "모의 시세가 실전과 같은 5개 값으로 파싱되지 않음")
        self.assertEqual(nh.get_nh_quote("005930"), (200_500, 202_500),
                         "모의 고가가 현재가로 대체됨(basic 응답에는 highPrice가 없음)")
        self.assertEqual(nh.get_nh_quote_with_open("005930"), (200_500, 202_500, 196_000),
                         "모의 시가가 0으로 남음")
        self.assertTrue(urls and all("/price?pageSize=1&page=1" in u for u in urls), urls)

    # ---------------- ④ 네이버 세션 재사용 ----------------
    def test_naver_session_reuse_and_polite_wait(self):
        calls = []
        waits = []
        rows = [{"closePrice": "10,000", "highPrice": "10,100", "lowPrice": "9,900",
                 "openPrice": "9,950"} for _ in range(3)]

        class _Resp:
            status_code = 200

            def json(self):
                return rows

        class _Sess:
            def get(self, url, **kw):
                calls.append(url)
                return _Resp()

        def _no_direct(*a, **k):
            raise AssertionError("세션을 두고 단발 GET을 씀")

        nh._NAVER_SESSION = _Sess()
        nh._NAVER_SESSION_UNAVAILABLE = False
        nh.requests = types.SimpleNamespace(get=_no_direct)
        nh._naver_polite_wait = lambda: waits.append(1)
        nh._DAILY_BAR_CACHE.clear()
        bars = nh.fetch_daily_bars_naver("005930", count=3)
        self.assertTrue(bars and len(bars) == 3, f"일봉 조회 실패: {bars}")
        self.assertEqual(len(calls), 1, f"세션 재사용 대신 다른 경로를 씀: {calls}")
        self.assertEqual(len(waits), 1, "네이버 호출 간 최소 간격 대기가 없음")


class NhDryRunHalfTpTest(unittest.TestCase):
    """DRY_RUN 가상체결의 1차 절반익절도 실전과 같은 트레일링·본절 잠금을 동기화한다(제미나이 최종 리뷰)."""

    def setUp(self):
        self.orig = {k: getattr(nh, k) for k in ("DRY_RUN", "STATE_FILE", "LOG_DIR")}
        self.tmpdir = tempfile.mkdtemp(prefix="nh_dry_halftp_")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh_dry.json")
        nh.DRY_RUN = True
        nh.pending_orders.clear()
        nh.parked_buy_orders.clear()
        nh.bot_managed_qty.clear()
        nh.trailing_state.clear()
        nh.daily_trades.clear()
        nh.last_order_ts.clear()

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)
        nh.pending_orders.clear()
        nh.trailing_state.clear()
        nh.bot_managed_qty.clear()

    def test_dry_run_half_take_profit_syncs_trailing_and_breakeven(self):
        nh.trailing_state["A"] = {"half_sold": False, "trailing_active": False, "peak_pnl": 3.0,
                                  "entered_at": time.time()}
        nh.bot_managed_qty["A"] = 10
        out = nh.place_order("sell", "A", 5, price=0, reason="1차익절 +3.00%",
                             ref_price=10_300, avg_price=10_000, is_half_tp=True)
        self.assertTrue(out.get("accepted"), f"DRY_RUN 가상체결 실패: {out}")
        st = nh.trailing_state.get("A") or {}
        self.assertTrue(st.get("half_sold"), f"DRY_RUN 절반익절인데 half_sold 미동기화: {st}")
        self.assertTrue(st.get("trailing_active"), f"DRY_RUN 절반익절인데 트레일링 미시작: {st}")
        self.assertGreaterEqual(float(st.get("trail_floor") if st.get("trail_floor") is not None else -999),
                                float(nh.BEP_LOCK_PCT), f"본절 잠금이 걸리지 않음: {st}")

    def test_dry_run_plain_sell_does_not_touch_half_tp_state(self):
        nh.trailing_state["B"] = {"half_sold": False, "trailing_active": False, "peak_pnl": -1.0,
                                  "entered_at": time.time()}
        nh.bot_managed_qty["B"] = 10
        out = nh.place_order("sell", "B", 10, price=0, reason="손절 -2.50%",
                             ref_price=9_750, avg_price=10_000, is_half_tp=False)
        self.assertTrue(out.get("accepted"), out)
        st = nh.trailing_state.get("B") or {}
        self.assertFalse(st.get("half_sold"), f"일반 매도인데 half_sold가 켜짐: {st}")
        self.assertFalse(st.get("trailing_active"), f"일반 매도인데 트레일링이 켜짐: {st}")


class NhEtfExclusionTest(unittest.TestCase):
    """2026-12-02: ETF·ETN·스팩 신규 매수 차단 + 보유 ETF 매도·청산 감시 유지 회귀 테스트."""

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "DRY_RUN": nh.DRY_RUN,
            "get_nh_quote": nh.get_nh_quote, "get_nh_quote_full": nh.get_nh_quote_full,
            "place_order": nh.place_order, "is_eod_close_window": nh.is_eod_close_window,
            "is_opening_gap_window": nh.is_opening_gap_window,
            "is_opening_early_window": nh.is_opening_early_window,
            "is_opening_quiet_window": nh.is_opening_quiet_window,
            "is_buy_window": nh.is_buy_window, "is_market_panic": nh.is_market_panic,
            "check_5d_trend_and_surge": nh.check_5d_trend_and_surge,
            "is_bounce_confirmed": nh.is_bounce_confirmed,
            "entry_strategy_check_nh": nh.entry_strategy_check_nh,
            "get_intraday_vwap_nh": nh.get_intraday_vwap_nh,
            "requests": nh.requests,
            "check_vi_halt_nh": nh.check_vi_halt_nh,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_etf_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.DRY_RUN = True
        for store in (nh.pending_orders, nh.parked_buy_orders, nh.unresolved_side_orders,
                      nh.bot_managed_qty, nh.trailing_state, nh.last_order_ts):
            store.clear()
        nh.daily_trades.clear()
        nh.daily_buys = 0
        nh.daily_stop_losses = 0
        nh.daily_stop_loss_codes.clear()
        nh.ignored_codes.clear()
        nh.daily_realized_pnl_krw = 0.0
        nh.consecutive_price_failures = 0
        nh._WARN_THROTTLE_TS.clear()
        nh._LAST_QUOTE_DEPTH.clear()
        nh._VWAP_CACHE.clear()
        nh._OPENING_QUIET_LOGGED["logged"] = False
        nh._NAVER_SESSION = None
        nh._NAVER_SESSION_UNAVAILABLE = False
        nh._NAVER_LAST_CALL = 0.0
        nh.is_eod_close_window = lambda: False
        nh.is_opening_gap_window = lambda: False
        nh.is_opening_early_window = lambda: False
        nh.is_opening_quiet_window = lambda: False
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        self.orders = []
        nh.place_order = lambda side, code, qty, price=0, reason="", **kw: (
            self.orders.append((side, code, qty, reason))
            or {"accepted": True, "filled_qty": qty, "fill_price": float(kw.get("ref_price") or 0),
                "pending_qty": 0})
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 2.0)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.get_intraday_vwap_nh = lambda code: None
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        nh.check_vi_halt_nh = lambda code: {"halted": False, "unknown": False, "note": "정상(테스트 stub)"}

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)
        for store in (nh.pending_orders, nh.parked_buy_orders, nh.unresolved_side_orders,
                      nh.bot_managed_qty, nh.trailing_state, nh.last_order_ts):
            store.clear()
        nh._WARN_THROTTLE_TS.clear()
        nh._LAST_QUOTE_DEPTH.clear()
        nh._VWAP_CACHE.clear()

    def _quiet(self, fn, *a, **k):
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            out = fn(*a, **k)
        return out, buf.getvalue()

    # ---------------- 필터 판정 ----------------
    def test_exclusion_reason_for_held_etfs_and_etn_spac(self):
        held = (("069500", "KODEX 200"), ("102110", "TIGER 200"), ("396500", "TIGER 반도체TOP10"),
                ("487240", "KODEX AI전력핵심설비"))
        for code, name in held:
            self.assertTrue(nh.new_buy_exclusion_reason(name, "etf"),
                            f"보유 ETF {name}({code})가 신규 매수 필터를 통과함")
            self.assertTrue(nh.new_buy_exclusion_reason(name, ""),
                            f"종목유형이 비어 있을 때 이름으로 ETF {name}({code})를 못 걸렀음")
        for name, et in (("삼성 인버스 2X 코스닥150 선물 ETN", "etn"),
                         ("미래에셋 인버스 2X 반도체 ETN", ""),
                         ("하나스팩24호", "stock"), ("KB제9호스팩", ""),
                         ("SOL 조선TOP3플러스", ""), ("RISE 2차전지", ""),
                         ("ACE 테크", ""), ("PLUS 고배당주", "")):
            self.assertTrue(nh.new_buy_exclusion_reason(name, et),
                            f"ETF/ETN/스팩 {name!r}(유형 {et!r})가 필터를 통과함")
        for name, et in (("대한전선", "stock"), ("삼성전자", "stock"), ("HD현대일렉트릭", ""),
                         ("BNK금융지주", "stock"), ("SK하이닉스", "stock")):
            self.assertEqual(nh.new_buy_exclusion_reason(name, et), "",
                             f"개별 주도주 {name!r}를 ETF로 오판해 차단함")

    # ---------------- 브랜드 fallback: 접두어 판정 ----------------
    def test_brand_fallback_is_prefix_only_and_passes_individual_stocks(self):
        """2026-12-02: 종목유형이 비어 있을 때 브랜드는 '접두어'만 보고, 한글 브랜드('파워')는 뒤에 한글이 붙으면 개별주로 본다."""
        # 실제 ETF(교보악사 '파워' 포함)는 브랜드 뒤를 띄어 쓴다 → 유형 누락에도 차단돼야 한다
        for name in ("파워 200", "파워 고배당저변동성", "파워 K-주주가치액티브",
                     "KODEX AI전력핵심설비", "TIGER 반도체TOP10", "히어로즈 반도체TOP10",
                     "마이다스 코리아", "KIWOOM 200", "RISE 2차전지"):
            self.assertTrue(nh.new_buy_exclusion_reason(name, ""),
                            f"유형 누락 시 ETF {name!r}를 브랜드로 못 걸렀음")
        # 개별주: 브랜드 글자가 이름 앞에 와도 바로 한글이 이어지면 통과(파워로직스·파워넷)
        for name in ("파워로직스", "파워넷", "솔브레인", "대한전선", "HPSP", "리노공업"):
            self.assertEqual(nh.new_buy_exclusion_reason(name, ""), "",
                             f"유형 누락 시 개별주 {name!r}를 ETF로 오판해 차단함")
        # 접두어 판정: 이름 중간에 브랜드 글자가 들어간 종목은 브랜드로 보지 않는다(부분일치 오탐 방지)
        for name in ("미래에셋TIGER200", "에스솔루션ACE테크", "동원BNK지주"):
            self.assertEqual(nh.new_buy_exclusion_reason(name, ""), "",
                             f"이름 중간의 브랜드 글자로 {name!r}를 차단함(접두어 판정 아님)")
        # 대조: 같은 브랜드라도 접두어이고 뒤가 구분자면 ETF로 차단
        self.assertTrue(nh.new_buy_exclusion_reason("TIGER 200", ""))
        self.assertTrue(nh.new_buy_exclusion_reason("ACE 테크", ""))

    def test_scan_carries_missing_end_type_and_buy_time_fallback_lets_individual_stock(self):
        """네이버 응답에 stockEndType이 없으면 후보 end_type은 ''로 전달되고, 매수 직전 fallback에서도 개별주는 통과한다."""
        base = {"closePrice": "20000", "fluctuationsRatio": 3.0, "accumulatedTradingValue": "90000"}
        self._fake_naver([
            dict(base, itemCode="005070", stockName="파워로직스"),          # 유형 필드 없음(개별주)
            dict(base, itemCode="152870", stockName="파워 200"),            # 유형 필드 없음(ETF)
            dict(base, itemCode="357780", stockName="솔브레인"),            # 유형 필드 없음(개별주)
        ])
        cands, log = self._quiet(nh.scan_leading_stocks, limit=50)
        codes = sorted(c["code"] for c in cands)
        self.assertEqual(codes, ["005070", "357780"],
                         f"유형 누락 후보 판정이 틀림: {[(c['code'], c['name']) for c in cands]} / {log!r}")
        self.assertTrue(all(c.get("end_type") == "" for c in cands),
                        f"유형 누락이 후보에 ''로 전달되지 않음: {cands}")

        # 매수 직전 경로(이중 방어)도 같은 판정: 파워로직스는 사고, '파워 200'은 막는다
        #  (스캔 단계에서 같은 종목 [ETF제외] 로그가 이미 나가 30분 스로틀에 걸리므로 초기화 후 확인)
        nh._WARN_THROTTLE_TS.clear()
        nh.get_nh_quote_full = lambda code: (19_700, 20_000, 19_600, 19_650, 1_000_000)
        bought, blog = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000, [
            {"code": "005070", "name": "파워로직스"},
            {"code": "152870", "name": "파워 200"},
        ])
        self.assertEqual([(s, c) for s, c, _, _ in self.orders], [("buy", "005070")],
                         f"유형 누락 개별주 매수/ETF 차단이 틀림: {self.orders} / {blog!r}")
        self.assertEqual(bought, 1)
        self.assertIn("[ETF제외]", blog, f"'파워 200' 제외 로그가 없음: {blog!r}")

    # ---------------- 스캔 단계 제외 ----------------
    def _fake_naver(self, stocks):
        class _R:
            def __init__(self, payload):
                self._p = payload

            def json(self):
                return self._p

        nh.requests = types.SimpleNamespace(get=lambda url, headers=None, timeout=None, **kw: _R({"stocks": stocks}))

    def test_scan_excludes_etf_etn_spac_and_logs_skip(self):
        base = {"closePrice": "20000", "fluctuationsRatio": 3.0, "accumulatedTradingValue": "90000"}
        stocks = [
            dict(base, itemCode="069500", stockName="KODEX 200", stockEndType="etf"),
            dict(base, itemCode="102110", stockName="TIGER 200", stockEndType="etf"),
            dict(base, itemCode="396500", stockName="TIGER 반도체TOP10", stockEndType="etf"),
            dict(base, itemCode="487240", stockName="AI전력핵심설비", stockEndType="etf"),   # 이름만 봐선 모름
            dict(base, itemCode="530107", stockName="삼성 인버스 2X 코스닥150 선물 ETN", stockEndType="etn"),
            dict(base, itemCode="430690", stockName="하나스팩24호", stockEndType="stock"),
            dict(base, itemCode="001440", stockName="대한전선", stockEndType="stock"),
            dict(base, itemCode="010140", stockName="삼성중공업", stockEndType="stock"),
        ]
        self._fake_naver(stocks)
        cands, log = self._quiet(nh.scan_leading_stocks, limit=50)
        codes = [c["code"] for c in cands]
        self.assertEqual(sorted(codes), ["001440", "010140"],
                         f"ETF/ETN/스팩이 후보로 남음: {[(c['code'], c['name']) for c in cands]}")
        self.assertIn("[ETF제외]", log, f"ETF 제외 스킵 로그가 없음: {log!r}")
        self.assertIn("069500", log, "보유 ETF(KODEX 200) 제외 로그가 없음")
        self.assertTrue(all(c.get("end_type") == "stock" for c in cands),
                        f"후보에 종목유형이 전달되지 않음: {cands}")

    # ---------------- 매수 직전 제외(이중 방어) ----------------
    def test_scan_buy_blocks_etf_by_name_only(self):
        nh.get_nh_quote_full = lambda code: (19_700, 20_000, 19_600, 19_650, 1_000_000)   # -1.5% 눌림
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "069500", "name": "KODEX 200"}])
        self.assertEqual(bought, 0, f"ETF(KODEX 200)를 신규 매수함: {self.orders}")
        self.assertEqual(self.orders, [], f"ETF에 주문이 나감: {self.orders}")
        self.assertIn("[ETF제외]", log, f"ETF 제외 스킵 로그가 없음: {log!r}")

    def test_scan_buy_blocks_etf_by_end_type_only(self):
        nh.get_nh_quote_full = lambda code: (27_600, 28_100, 27_500, 27_550, 1_000_000)
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "487240", "name": "AI전력핵심설비", "end_type": "etf"}])
        self.assertEqual(bought, 0, f"종목유형이 ETF인 종목을 매수함: {self.orders}")
        self.assertIn("종목유형=etf", log, f"종목유형 제외 사유가 로그에 없음: {log!r}")

    def test_scan_buy_still_buys_individual_leader(self):
        nh.get_nh_quote_full = lambda code: (19_700, 20_000, 19_600, 19_650, 1_000_000)
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "010140", "name": "삼성중공업", "end_type": "stock"}])
        self.assertEqual(bought, 1, f"개별 주도주 매수가 ETF 필터에 막힘: {self.orders} / {log!r}")
        self.assertEqual([(s, c) for s, c, _, _ in self.orders], [("buy", "010140")])
        self.assertNotIn("[ETF제외]", log)

    # ---------------- 보유 ETF 매도·청산 감시는 그대로 ----------------
    def test_held_etf_stop_loss_still_sells(self):
        nh.get_nh_quote = lambda code: (81_900, 82_000)     # 평단 85,100 대비 -3.76% → 손절
        out, log = self._quiet(nh.monitor_positions, {"069500": {"qty": 4, "avg_price": 85_100.0}})
        self.assertEqual([(s, c) for s, c, _, _ in self.orders], [("sell", "069500")],
                         f"보유 ETF(KODEX 200) 손절 매도가 막힘: {self.orders} / {log!r}")
        self.assertIn("손절", self.orders[0][3])

    def test_held_etf_trailing_still_sells(self):
        nh.trailing_state["396500"] = {"half_sold": True, "trailing_active": True, "peak_pnl": 8.0,
                                       "tp1_pct": 5.0, "track": "A", "entry_day": nh.today_str_now(),
                                       "entered_at": time.time(), "name": "TIGER 반도체TOP10"}
        nh.get_nh_quote = lambda code: (27_900, 28_000)     # 평단 28,100 대비 -0.71% (고점 8%→트레일링 발동)
        out, log = self._quiet(nh.monitor_positions, {"396500": {"qty": 11, "avg_price": 28_100.0}})
        self.assertEqual([(s, c) for s, c, _, _ in self.orders], [("sell", "396500")],
                         f"보유 ETF(TIGER 반도체TOP10) 트레일링 매도가 막힘: {self.orders} / {log!r}")
        self.assertIn("트레일링", self.orders[0][3])

    def test_held_etf_half_take_profit_still_sells(self):
        nh.trailing_state["102110"] = {"half_sold": False, "trailing_active": False, "peak_pnl": 3.0,
                                       "tp1_pct": 3.0, "track": "A", "entry_day": nh.today_str_now(),
                                       "entered_at": time.time(), "name": "TIGER 200"}
        nh.get_nh_quote = lambda code: (87_500, 87_600)     # 평단 84,900 대비 +3.06% → 1차 절반 익절
        out, log = self._quiet(nh.monitor_positions, {"102110": {"qty": 4, "avg_price": 84_900.0}})
        self.assertEqual([(s, c) for s, c, _, _ in self.orders], [("sell", "102110")],
                         f"보유 ETF(TIGER 200) 1차 익절이 막힘: {self.orders} / {log!r}")


class NhBuyLimitRelaxTest(unittest.TestCase):
    """2026-12-02 원석님 요청: NH 일일 매수 한도 10 → 20 상향, 안전장치는 그대로."""

    def setUp(self):
        self.orig = {
            "STATE_FILE": nh.STATE_FILE, "LOG_DIR": nh.LOG_DIR, "DRY_RUN": nh.DRY_RUN,
            "get_nh_quote_full": nh.get_nh_quote_full, "place_order": nh.place_order,
            "is_buy_window": nh.is_buy_window, "is_market_panic": nh.is_market_panic,
            "check_5d_trend_and_surge": nh.check_5d_trend_and_surge,
            "is_bounce_confirmed": nh.is_bounce_confirmed,
            "entry_strategy_check_nh": nh.entry_strategy_check_nh,
            "get_intraday_vwap_nh": nh.get_intraday_vwap_nh,
            "get_adaptive_scale": nh.get_adaptive_scale,
            "check_vi_halt_nh": nh.check_vi_halt_nh,
        }
        self.tmpdir = tempfile.mkdtemp(prefix="nh_buylimit_")
        nh.STATE_FILE = os.path.join(self.tmpdir, "bot_state_nh.json")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        nh.DRY_RUN = True
        for store in (nh.pending_orders, nh.parked_buy_orders, nh.unresolved_side_orders,
                      nh.bot_managed_qty, nh.trailing_state, nh.last_order_ts):
            store.clear()
        nh.daily_trades.clear()
        nh.daily_buys = 0
        nh.daily_stop_losses = 0
        nh.daily_stop_loss_codes.clear()
        nh.ignored_codes.clear()
        nh.daily_realized_pnl_krw = 0.0
        nh.consecutive_price_failures = 0
        nh._WARN_THROTTLE_TS.clear()
        nh._LAST_QUOTE_DEPTH.clear()
        nh._VWAP_CACHE.clear()
        self.orders = []
        nh.is_buy_window = lambda: True
        nh.is_market_panic = lambda: (False, "")
        nh.get_nh_quote_full = lambda code: (19_700, 20_000, 19_600, 19_650, 1_000_000)   # -1.5% 눌림
        nh.check_5d_trend_and_surge = lambda code, cur, vol=0: (True, 2.0)
        nh.is_bounce_confirmed = lambda code, cur, pullback_volume=False: True
        nh.get_intraday_vwap_nh = lambda code: None
        nh.entry_strategy_check_nh = lambda code, price: (True, 3.0, "테스트")
        nh.get_adaptive_scale = lambda track=None: (1.0, "정상100%")
        nh.check_vi_halt_nh = lambda code: {"halted": False, "unknown": False, "note": "정상(테스트 stub)"}
        nh.place_order = lambda side, code, qty, price=0, reason="", **kw: (
            self.orders.append((side, code, qty, reason))
            or {"accepted": True, "filled_qty": qty, "fill_price": float(kw.get("ref_price") or 0),
                "pending_qty": 0})

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(nh, k, v)
        for store in (nh.pending_orders, nh.parked_buy_orders, nh.unresolved_side_orders,
                      nh.bot_managed_qty, nh.trailing_state, nh.last_order_ts):
            store.clear()
        nh._WARN_THROTTLE_TS.clear()
        nh._LAST_QUOTE_DEPTH.clear()
        nh._VWAP_CACHE.clear()
        nh.daily_buys = 0

    def _quiet(self, fn, *a, **k):
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            out = fn(*a, **k)
        return out, buf.getvalue()

    def test_daily_buys_limit_raised_to_20(self):
        self.assertEqual(nh.MAX_DAILY_BUYS, 20, f"일일 매수 한도가 20이 아님: {nh.MAX_DAILY_BUYS}")
        # 상향과 함께 손실 한도·손절 횟수·손절 폭 등 핵심 안전장치는 종전 값 유지
        self.assertEqual(nh.MAX_DAILY_LOSS_KRW, -50_000, "일일 손실 한도가 바뀜")
        self.assertEqual(nh.MAX_DAILY_STOP_LOSSES, 2, "하루 손절 중단 횟수가 바뀜")
        self.assertAlmostEqual(nh.STOP_LOSS_PCT, -2.5, places=6, msg="손절 폭이 바뀜")

    def test_buy_15th_allowed_and_20th_blocked(self):
        """한도 경계: 종전 10회를 넘긴 15회째도 매수되고, 20회 도달 시 신규 매수가 중단된다."""
        nh.daily_buys = 15
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "010140", "name": "삼성중공업"}])
        self.assertEqual(bought, 1, f"15회째 매수가 한도에 막힘: {self.orders} / {log!r}")
        self.assertEqual([(s, c) for s, c, _, _ in self.orders], [("buy", "010140")])

        nh.daily_buys = 20
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "000660", "name": "SK하이닉스"}])
        self.assertEqual(bought, 0, f"20회 도달 후에도 매수함: {self.orders}")
        self.assertEqual(len(self.orders), 1, f"한도 초과 주문 발생: {self.orders}")

    def test_daily_loss_limit_still_blocks_buys(self):
        """매수 한도를 20으로 늘려도 일일 손실 -5만원 도달 시 신규 매수는 계속 중단된다."""
        nh.daily_buys = 3
        nh.daily_realized_pnl_krw = -50_000.0
        bought, log = self._quiet(nh.scan_and_buy, {}, {}, 10_000_000,
                                  [{"code": "010140", "name": "삼성중공업"}])
        self.assertEqual(bought, 0, f"손실 한도 초과인데 매수함: {self.orders}")
        self.assertEqual(self.orders, [], f"손실 한도 초과 주문 발생: {self.orders} / {log!r}")

class NhGhostZeroBalanceTest(unittest.TestCase):
    """D+2 결제 전 전량매도(유령 잔고) 행을 보유로 착각하지 않는다(2026-12-02 실계좌 버그).

    VM 원본 응답(2026-12-02 16:1x)에서 11-30 매수·12-01 전량 매도한 281820 케이씨텍 2주와
    214450 파마리서치 1주가 `itg_bnc_qty=2/1, ny_stl_qty=-2/-1, rsdl_qty=0`으로 계속 내려왔고,
    종전 파서는 rsdl_qty가 0이면 itg_bnc_qty로 폴백해 실제 0주를 보유로 착각했다(재시작 때마다
    '수동 이관'으로 ignored_codes에 재등록 → 해당 종목 영구 제외).
    """

    class _Meta:
        def __init__(self, cts=None, cts_flag="N", has_next=False):
            self.cts, self.cts_flag, self.has_next = cts, cts_flag, has_next

    def setUp(self):
        self.orig = {"DRY_RUN": nh.DRY_RUN, "call": nh.call, "status_of": nh.status_of,
                     "LOG_DIR": nh.LOG_DIR}
        nh.DRY_RUN = False
        nh.status_of = lambda res: (res.get("rsp_cd"), res.get("rsp_msg"))
        self.tmpdir = tempfile.mkdtemp(prefix="nh_ghost_")
        nh.LOG_DIR = pathlib.Path(self.tmpdir)
        getattr(nh, "_ghost_zero_noted", set()).clear()

    def tearDown(self):
        nh.DRY_RUN = self.orig["DRY_RUN"]
        nh.call = self.orig["call"]
        nh.status_of = self.orig["status_of"]
        nh.LOG_DIR = self.orig["LOG_DIR"]
        getattr(nh, "_ghost_zero_noted", set()).clear()
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _stub(self, rows, o0=None):
        res = {"Output_0": o0 if o0 is not None else {"orr_pbl_amt2": 1_000_000},
               "Output_1": rows, "rsp_cd": "00166", "rsp_msg": "조회가 완료되었습니다."}
        nh.call = (lambda endpoint, params, *a, **k:
                   (res, self._Meta(None, "N", False)) if k.get("want_meta") else res)

    def _quiet(self, fn, *a, **k):
        buf = io.StringIO()
        err = None
        from contextlib import redirect_stdout
        with redirect_stdout(buf):
            try:
                out = fn(*a, **k)
            except Exception as e:  # noqa: BLE001
                out, err = None, e
        return out, buf.getvalue(), err

    def test_full_sell_unsettled_rows_are_not_holdings(self):
        """rsdl_qty=0·ny_stl_qty<0 행은 itg_bnc_qty가 살아 있어도 보유 0주."""
        self._stub([
            {"iem_nm": "SK하이닉스", "iem_cd": "000660", "itg_bnc_qty": 1.0, "ny_stl_qty": 0.0,
             "rsdl_qty": 1.0, "phs_pr": 2_919_000},
            {"iem_nm": "파마리서치", "iem_cd": "214450", "itg_bnc_qty": 1.0, "ny_stl_qty": -1.0,
             "rsdl_qty": 0.0, "phs_pr": 280_500},
            {"iem_nm": "케이씨텍", "iem_cd": "281820", "itg_bnc_qty": 2.0, "ny_stl_qty": -2.0,
             "rsdl_qty": 0.0, "phs_pr": 92_300},
        ])
        holdings, cash = nh.get_holdings_and_cash()
        self.assertEqual(sorted(holdings), ["000660"], f"유령 잔고를 보유로 넣음: {holdings}")
        self.assertEqual(holdings["000660"]["qty"], 1)
        self.assertEqual(cash, 1_000_000)

    def test_ghost_correction_log_printed_once(self):
        """유령 정정 로그는 코드당 1회만 남긴다(순회마다 찍히는 로그 폭증 방지)."""
        rows = [{"iem_cd": "281820", "itg_bnc_qty": 2.0, "ny_stl_qty": -2.0, "rsdl_qty": 0.0,
                 "phs_pr": 92_300}]
        self._stub(rows)
        _, first, err1 = self._quiet(nh.get_holdings_and_cash)
        self.assertIsNone(err1, first)
        self.assertIn("[잔고정정] 281820", first)
        _, second, err2 = self._quiet(nh.get_holdings_and_cash)
        self.assertIsNone(err2, second)
        self.assertNotIn("[잔고정정]", second, "같은 코드 정정 로그가 반복 출력됨")

    def test_partial_sell_keeps_remaining_and_positive_settlement(self):
        """일부만 팔아 잔량이 남는 행은 잔량 그대로, 미결제가 +면 종전과 동일하게 0주."""
        self._stub([
            # 어제 5주 보유 중 2주 매도(미결제) → 잔량 3주는 보유
            {"iem_cd": "005930", "itg_bnc_qty": 5.0, "ny_stl_qty": -2.0, "rsdl_qty": 3.0,
             "phs_pr": 70_000},
            # 오늘 16주 매수·전량 매도(미결제 +16) → 종전대로 보유 아님
            {"iem_cd": "001440", "itg_bnc_qty": 0.0, "ny_stl_qty": 16.0, "rsdl_qty": 0.0,
             "phs_pr": 20_650},
            # 실응답의 '종목코드 빈 매도측 행' → 건너뜀
            {"iem_nm": "", "iem_cd": "", "itg_bnc_qty": 0.0, "ny_stl_qty": -16.0, "rsdl_qty": 0.0,
             "phs_pr": 0},
        ])
        holdings, _ = nh.get_holdings_and_cash()
        self.assertEqual(sorted(holdings), ["005930"], f"행 처리 오류: {holdings}")
        self.assertEqual(holdings["005930"]["qty"], 3)

    def test_rsdl_zero_without_ny_stl_keeps_old_fallback(self):
        """ny_stl_qty가 아예 없는 행은 종전 규칙(다음 수량 필드) 그대로 둔다(회귀 방지)."""
        self._stub([{"iem_cd": "005930", "rsdl_qty": "0", "itg_bnc_qty": "5", "phs_pr": "10,000"}])
        holdings, _ = nh.get_holdings_and_cash()
        self.assertEqual(holdings.get("005930", {}).get("qty"), 5, f"종전 폴백이 바뀜: {holdings}")

    def test_bad_ny_stl_qty_halts_cycle(self):
        """미결제수량이 비정상 값이면 0주로 단정하지 않고 이번 순회를 보류한다(fail-closed)."""
        for bad in ("abc", "nan", "inf", True):
            self._stub([{"iem_cd": "281820", "itg_bnc_qty": 2.0, "ny_stl_qty": bad, "rsdl_qty": 0.0,
                         "phs_pr": 92_300}])
            _, out, err = self._quiet(nh.get_holdings_and_cash)
            self.assertIsInstance(err, RuntimeError, f"비정상 ny_stl_qty({bad!r})를 통과시킴: {out[-300:]}")

    def test_vm_snapshot_20261202_page1_shapes(self):
        """2026-12-02 VM 원본 응답 모양 그대로: 결제된 실보유 3종목만 남는다."""
        self._stub([
            {"iem_nm": "SK하이닉스", "iem_cd": "000660", "itg_bnc_qty": 1.0, "ny_stl_qty": 0.0,
             "rsdl_qty": 1.0, "phs_pr": 2_919_000},
            {"iem_nm": "대한전선", "iem_cd": "001440", "itg_bnc_qty": 0.0, "ny_stl_qty": 16.0,
             "rsdl_qty": 0.0, "phs_pr": 20_650},
            {"iem_nm": "", "iem_cd": "", "itg_bnc_qty": 0.0, "ny_stl_qty": -16.0, "rsdl_qty": 0.0,
             "phs_pr": 0},
            {"iem_nm": "삼성전자", "iem_cd": "005930", "itg_bnc_qty": 25.0, "ny_stl_qty": 0.0,
             "rsdl_qty": 25.0, "phs_pr": 334_600},
            {"iem_nm": "LS ELECTRIC", "iem_cd": "010120", "itg_bnc_qty": 0.0, "ny_stl_qty": 4.0,
             "rsdl_qty": 0.0, "phs_pr": 152_700},
            {"iem_nm": "", "iem_cd": "", "itg_bnc_qty": 0.0, "ny_stl_qty": -4.0, "rsdl_qty": 0.0,
             "phs_pr": 0},
            {"iem_nm": "파마리서치", "iem_cd": "214450", "itg_bnc_qty": 1.0, "ny_stl_qty": -1.0,
             "rsdl_qty": 0.0, "phs_pr": 280_500},
            {"iem_nm": "케이씨텍", "iem_cd": "281820", "itg_bnc_qty": 2.0, "ny_stl_qty": -2.0,
             "rsdl_qty": 0.0, "phs_pr": 92_300},
            {"iem_nm": "HD현대일렉트릭", "iem_cd": "402340", "itg_bnc_qty": 1.0, "ny_stl_qty": 0.0,
             "rsdl_qty": 1.0, "phs_pr": 2_234_000},
        ])
        holdings, _ = nh.get_holdings_and_cash()
        self.assertEqual(sorted(holdings), ["000660", "005930", "402340"], f"VM 응답 해석 오류: {holdings}")
        self.assertEqual({c: h["qty"] for c, h in holdings.items()},
                         {"000660": 1, "005930": 25, "402340": 1})


if __name__ == "__main__":
    unittest.main()