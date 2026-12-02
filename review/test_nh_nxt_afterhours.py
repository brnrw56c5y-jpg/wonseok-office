"""`nh_nxt_afterhours` 독립 모듈 단위 테스트.

실행: python3 -m unittest trading_bot/test_nh_nxt_afterhours.py
- 실제 계좌·네트워크·파일 상태를 건드리지 않는다(모든 API는 스텁).
- 실전 봇(nh_auto_scanner_trader.py)을 import하지 않는다.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

# 장외 진입 판정 테스트는 '휴장일 달력 미연동 → 진입 차단(fail-closed)'에 걸리지 않도록
# 모듈을 읽기 전에 명시적으로 허용한다(실운영 기본값은 차단).
# fail-closed 자체는 CalendarFailClosedTest가 allow_unverified=False로 검증한다.
os.environ.setdefault("NXT_ALLOW_UNVERIFIED_CALENDAR", "true")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import trading_bot.nh_nxt_afterhours as nxt
except ImportError:      # trading_bot/ 안에서 직접 실행할 때
    import nh_nxt_afterhours as nxt

# 2026-12-02(수) 16:00 KST — 애프터마켓 진입 구간
NOW = datetime(2026, 12, 2, 16, 0, 0, tzinfo=nxt.KST)
NOW_TS = NOW.timestamp()


def dt(h, m, s=0, day=2):
    return datetime(2026, 12, day, h, m, s, tzinfo=nxt.KST)


# 테스트용 '연간 달력 완전성' 픽스처. 실제 KRX 거래일력이 아니라 형식·최소 요건 검증용이다.
HOLIDAYS_2026 = frozenset({
    "2026-01-01", "2026-02-16", "2026-02-17", "2026-02-18", "2026-03-01",
    "2026-03-02", "2026-05-05", "2026-05-24", "2026-05-25", "2026-06-06",
    "2026-08-15", "2026-08-17", "2026-09-24", "2026-09-25", "2026-09-26",
    "2026-10-03", "2026-10-05", "2026-10-09", "2026-12-25",
})
# 정상(VI·단일가 아님) 상태 필드 — make_quote 기본값
VI_NORMAL = {"vi_type_code": "0", "vi_static_yn": "N", "vi_dynamic_yn": "N",
             "single_price_yn": "N"}


def make_quote(**over):
    """기본으로 '모든 필터를 통과하는' 애프터마켓 시세. 각 테스트는 필요한 값만 덮어쓴다."""
    base = dict(
        code="005930",
        last=61_200.0,
        high=62_500.0,             # 눌림 -2.08%
        prev_close=60_000.0,
        change_pct=2.0,
        cum_value_krw=50_000_000_000.0,      # 500억
        bid1=60_000.0,
        ask1=60_100.0,                       # 스프레드 0.166%
        bid_qty=(120.0, 80.0, 60.0, 50.0, 40.0),
        ask_qty=(300.0, 200.0, 150.0, 100.0, 50.0),
        session_value_krw=2_000_000_000.0,   # 20억
        last_trade_ts=NOW_TS - 10,
        quote_ts=NOW_TS,
        recent_trade_count=50,
        regular_close=59_800.0,
        session_open=60_500.0,
        is_etf_or_etn=False,
        name="삼성전자",
        vi_state=dict(VI_NORMAL),
    )
    base.update(over)
    return nxt.Quote(**base)


def stub_call(response=None, recorder=None):
    def _call(endpoint, payload):
        if recorder is not None:
            recorder.append((endpoint, payload))
        return response if response is not None else {"Output_0": {"mkt_orr_no": "ORD-1"},
                                                      "rsp_cd": "00000", "rsp_msg": "OK"}
    return _call


def order(**over):
    base = dict(code="005930", side="buy", qty=10, limit_price=60_100, created_ts=NOW_TS,
                filled_qty=0, order_no="ORD-1", state=nxt.ORDER_PENDING, intent_id="I-1")
    base.update(over)
    return nxt.PendingOrder(**base)


class FakeLimiter:
    """guarded_call이 요구하는 CallLimiter 인터페이스만 흔내내는 스텁(호출 횟수 기록)."""

    def __init__(self, blocked=False):
        self.blocked = blocked
        self.acquires = 0
        self.notes = 0

    def check(self, now=None):
        return {"blocked": bool(self.blocked),
                "reason": "테스트 차단" if self.blocked else "",
                "retry_after_sec": 60 if self.blocked else 0}

    def acquire(self, now=None, sleep=None):
        self.acquires += 1
        return 0.0

    def note_response(self, res, now=None):
        self.notes += 1
        return False

    def note_exception(self, exc, now=None):
        self.notes += 1
        return False


class TimeWindowTest(unittest.TestCase):
    """1번: 장외 시간 구분."""

    def check(self, when, session, phase):
        s = nxt.classify_session(when)
        self.assertEqual((s.session, s.phase), (session, phase), msg=f"{when}: {s.reason}")
        return s

    def test_premarket_start_boundary(self):
        self.check(dt(8, 4, 59), nxt.SESSION_CLOSED, nxt.PHASE_CLOSED)
        self.check(dt(8, 5), nxt.SESSION_PREMARKET, nxt.PHASE_ENTRY)
        self.check(dt(8, 44, 59), nxt.SESSION_PREMARKET, nxt.PHASE_ENTRY)

    def test_premarket_flatten_and_end(self):
        self.check(dt(8, 45), nxt.SESSION_PREMARKET, nxt.PHASE_FLATTEN)
        self.check(dt(8, 49, 59), nxt.SESSION_PREMARKET, nxt.PHASE_FLATTEN)
        self.check(dt(8, 50), nxt.SESSION_CLOSED, nxt.PHASE_CLOSED)

    def test_regular_market_blocked(self):
        self.check(dt(10, 0), nxt.SESSION_CLOSED, nxt.PHASE_CLOSED)
        self.check(dt(15, 44, 59), nxt.SESSION_CLOSED, nxt.PHASE_CLOSED)

    def test_afterhours_windows(self):
        self.check(dt(15, 45), nxt.SESSION_AFTERHOURS, nxt.PHASE_ENTRY)
        self.check(dt(19, 39, 59), nxt.SESSION_AFTERHOURS, nxt.PHASE_ENTRY)
        self.check(dt(19, 40), nxt.SESSION_AFTERHOURS, nxt.PHASE_NO_ENTRY)
        self.check(dt(19, 44, 59), nxt.SESSION_AFTERHOURS, nxt.PHASE_NO_ENTRY)
        self.check(dt(19, 45), nxt.SESSION_AFTERHOURS, nxt.PHASE_FLATTEN)
        self.check(dt(19, 49, 59), nxt.SESSION_AFTERHOURS, nxt.PHASE_FLATTEN)
        # 2026-12-02: 실제 애프터마켓 종료(20:00)까지 청산 감시를 유지한다(신규 진입은 19:40 마감 그대로)
        self.check(dt(19, 50), nxt.SESSION_AFTERHOURS, nxt.PHASE_FLATTEN)
        self.check(dt(19, 59, 59), nxt.SESSION_AFTERHOURS, nxt.PHASE_FLATTEN)
        self.check(dt(20, 0), nxt.SESSION_CLOSED, nxt.PHASE_CLOSED)

    def test_weekend_blocked(self):
        sat = datetime(2026, 12, 5, 16, 0, tzinfo=nxt.KST)   # 토요일
        s = self.check(sat, nxt.SESSION_CLOSED, nxt.PHASE_CLOSED)
        self.assertIn("주말", s.reason)

    def test_naive_datetime_is_kst(self):
        self.check(datetime(2026, 12, 2, 16, 0), nxt.SESSION_AFTERHOURS, nxt.PHASE_ENTRY)

    def test_utc_aware_converted_to_kst(self):
        utc = datetime(2026, 12, 2, 7, 0, tzinfo=timezone.utc)   # 16:00 KST
        self.check(utc, nxt.SESSION_AFTERHOURS, nxt.PHASE_ENTRY)

    def test_entry_allowed_flag(self):
        self.assertTrue(nxt.classify_session(dt(16, 0)).entry_allowed)
        self.assertFalse(nxt.classify_session(dt(19, 42)).entry_allowed)


class HolidayHookTest(unittest.TestCase):
    """1번: 휴장일·조기폐장 훅."""

    def test_holiday_blocked(self):
        r = nxt.is_holiday_or_early_close(dt(16, 0), holidays=HOLIDAYS_2026 | {"2026-12-02"})
        self.assertTrue(r["blocked"])
        self.assertEqual(r["kind"], "holiday")

    def test_normal_day_not_blocked(self):
        r = nxt.is_holiday_or_early_close(dt(16, 0), holidays=HOLIDAYS_2026)
        self.assertFalse(r["blocked"], r["reason"])

    def test_empty_calendar_is_fail_closed(self):
        # 달력이 비어 있으면 기본은 차단(fail-closed)
        r = nxt.is_holiday_or_early_close(dt(16, 0), holidays=set(), early_close={},
                                          allow_unverified=False)
        self.assertTrue(r["blocked"])
        self.assertEqual(r["kind"], "calendar_missing")
        self.assertFalse(r["calendar_loaded"])

    def test_empty_calendar_explicit_allow(self):
        # 드라이런/모의테스트에서만 명시적으로 우회
        r = nxt.is_holiday_or_early_close(dt(16, 0), holidays=set(), early_close={},
                                          allow_unverified=True)
        self.assertFalse(r["blocked"])
        self.assertFalse(r["calendar_loaded"])

    def test_early_close_buffer(self):
        early = {"2026-12-02": "15:30"}
        r1 = nxt.is_holiday_or_early_close(dt(15, 19, 59), holidays=HOLIDAYS_2026, early_close=early)
        self.assertFalse(r1["blocked"], "조기폐장 10분 전 이전인데 차단됨")
        r2 = nxt.is_holiday_or_early_close(dt(15, 20), holidays=HOLIDAYS_2026, early_close=early)
        self.assertTrue(r2["blocked"])
        self.assertEqual(r2["kind"], "early_close")

    def test_unparsable_early_close_fails_closed(self):
        r = nxt.is_holiday_or_early_close(dt(16, 0), holidays=HOLIDAYS_2026,
                                          early_close={"2026-12-02": "??"})
        self.assertTrue(r["blocked"])

    def test_entry_rejected_on_holiday(self):
        d = nxt.evaluate_entry(make_quote(), NOW, holidays=HOLIDAYS_2026 | {"2026-12-02"})
        self.assertFalse(d.ok)
        self.assertEqual(d.reason, nxt.REJECT_HOLIDAY)

    def test_partial_calendar_is_blocked_even_with_allow(self):
        """챗GPT 지적(2026-12-02): 1~2일만 넣은 반쪽 달력은 '연동'으로 통과시키지 않는다."""
        for allow in (True, False):
            r = nxt.is_holiday_or_early_close(dt(16, 0), holidays={"2026-12-02"},
                                              allow_unverified=allow)
            self.assertTrue(r["blocked"], f"부분 등록 달력이 통과됨(allow={allow}): {r}")
            self.assertEqual(r["kind"], "calendar_partial", r)

    def test_calendar_with_only_other_year_is_partial(self):
        r = nxt.is_holiday_or_early_close(dt(16, 0),
                                          holidays={"2025-01-01", "2025-03-01", "2025-05-05"},
                                          allow_unverified=True)
        self.assertTrue(r["blocked"])
        self.assertEqual(r["kind"], "calendar_partial")
        self.assertEqual(r["calendar_year"], 2026)

    def test_invalid_calendar_dates_are_blocked(self):
        r = nxt.is_holiday_or_early_close(dt(16, 0),
                                          holidays=HOLIDAYS_2026 | {"2026-02-30", "2026-13-01"},
                                          allow_unverified=True)
        self.assertTrue(r["blocked"])
        self.assertEqual(r["kind"], "calendar_invalid", r)

    def test_verified_year_metadata_passes_small_calendar(self):
        # 메타데이터로 그 연도를 검증 완료했으면 최소 개수 미달이어도 통과(검증된 달력만)
        r = nxt.is_holiday_or_early_close(dt(16, 0), holidays={"2026-12-24"},
                                          calendar_verified=True)
        self.assertFalse(r["blocked"], r)
        self.assertTrue(r["calendar_loaded"])
        r2 = nxt.is_holiday_or_early_close(dt(16, 0), holidays={"2026-12-02"},
                                           calendar_verified=True)
        self.assertTrue(r2["blocked"])
        self.assertEqual(r2["kind"], "holiday")

    def test_validate_holiday_calendar_reports_min_requirements(self):
        ok = nxt.validate_holiday_calendar(2026, HOLIDAYS_2026)
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["verified_by"], "min_requirements")
        self.assertGreaterEqual(ok["count"], nxt.MIN_HOLIDAYS_PER_YEAR)
        bad = nxt.validate_holiday_calendar(2026, {"2026-01-01", "2026-03-01"})
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["kind"], "calendar_partial")
        empty = nxt.validate_holiday_calendar(2026, set())
        self.assertEqual(empty["kind"], "calendar_missing")

    def test_entry_rejected_on_partial_calendar(self):
        d = nxt.evaluate_entry(make_quote(), NOW, holidays={"2026-12-25"},
                               allow_unverified_calendar=True)
        self.assertFalse(d.ok)
        self.assertEqual(d.reason, nxt.REJECT_CALENDAR)


class ViGuardTest(unittest.TestCase):
    """VI(정적·동적)·단일가매매 감지 → 신규 진입 차단(2026-12-02 챗GPT 지적)."""

    def test_detect_vi_type_codes(self):
        for code, label in (("1", "KRX"), ("2", "NXT")):
            r = nxt.detect_vi_state({"vi_type_code": code})
            self.assertTrue(r["active"], r)
            self.assertIn(f"VI발동({label}", r["reason"])

    def test_detect_static_dynamic_and_single_price(self):
        self.assertTrue(nxt.detect_vi_state({"vi_static_yn": "Y"})["active"])
        self.assertTrue(nxt.detect_vi_state({"vi_dynamic_cls_code": "2"})["active"])
        r = nxt.detect_vi_state({"single_price_yn": "Y"})
        self.assertTrue(r["active"] and r["single_price"])
        self.assertIn("단일가", r["reason"])
        self.assertTrue(nxt.detect_vi_state({"seln_sltr_yn": "Y"})["single_price"])

    def test_detect_normal_and_unknown(self):
        normal = nxt.detect_vi_state(dict(VI_NORMAL))
        self.assertFalse(normal["active"] or normal["unknown"], normal)
        unknown = nxt.detect_vi_state(None)
        self.assertTrue(unknown["unknown"])
        self.assertFalse(unknown["active"])
        self.assertTrue(nxt.detect_vi_state({})["unknown"])

    def test_entry_rejected_when_vi_active(self):
        for state in ({"vi_type_code": "1"}, {"vi_static_yn": "Y"},
                      {"vi_dynamic_yn": "Y"}, {"single_price_yn": "Y"}):
            d = nxt.evaluate_entry(make_quote(vi_state=state), NOW, holidays=HOLIDAYS_2026)
            self.assertFalse(d.ok, f"VI·단일가 상태를 통과시킴: {state}")
            self.assertEqual(d.reason, nxt.REJECT_VI, state)

    def test_entry_blocks_unknown_vi_by_default(self):
        orig = nxt.REQUIRE_VI_VERIFICATION
        try:
            nxt.REQUIRE_VI_VERIFICATION = True
            d = nxt.evaluate_entry(make_quote(vi_state=None), NOW, holidays=HOLIDAYS_2026)
            self.assertFalse(d.ok, "VI 미확인을 진입 허용함(fail-closed 위반)")
            self.assertEqual(d.reason, nxt.REJECT_VI)
            nxt.REQUIRE_VI_VERIFICATION = False
            d2 = nxt.evaluate_entry(make_quote(vi_state=None), NOW, holidays=HOLIDAYS_2026)
            self.assertTrue(d2.ok, d2.detail)
        finally:
            nxt.REQUIRE_VI_VERIFICATION = orig

    def test_parse_quote_collects_vi_fields(self):
        o0 = {"stck_prpr": "61,200", "stck_hgpr": "62,500", "stck_prdy_clpr": "60,000",
              "prdy_ctrt": "2.0", "acml_tr_pbmn": "50000",
              "bidp1": "60000", "bidp2": "59900", "bidp3": "59800", "bidp4": "59700", "bidp5": "59600",
              "askp1": "60100", "askp2": "60200", "askp3": "60300", "askp4": "60400", "askp5": "60500",
              "bidp_rsqn1": "120", "bidp_rsqn2": "80", "bidp_rsqn3": "60", "bidp_rsqn4": "50", "bidp_rsqn5": "40",
              "askp_rsqn1": "300", "askp_rsqn2": "200", "askp_rsqn3": "150", "askp_rsqn4": "100", "askp_rsqn5": "50",
              "hoga_bsop_hour": "15:59:59", "vi_type_code": "0"}
        q = nxt.parse_quote("005930", o0, vi_state={"vi_type_code": "1"}, now=NOW)
        self.assertIsNotNone(q)
        self.assertEqual(q.vi_state, {"vi_type_code": "1"})
        self.assertEqual(nxt.detect_vi_state(q.vi_state)["active"], True)
        q2 = nxt.parse_quote("005930", o0, now=NOW)
        self.assertEqual(q2.vi_state, {"vi_type_code": "0"})
        self.assertFalse(nxt.detect_vi_state(q2.vi_state)["active"])


class QuoteIntegrityTest(unittest.TestCase):
    """2번: 시세·호가 무결성(fail-closed)."""

    def test_stale_quote_rejected(self):
        d = nxt.evaluate_entry(make_quote(quote_ts=NOW_TS - 6), NOW)
        self.assertEqual(d.reason, nxt.REJECT_STALE)

    def test_fresh_quote_passes(self):
        d = nxt.evaluate_entry(make_quote(quote_ts=NOW_TS - 4.9), NOW)
        self.assertTrue(d.ok, d.detail)

    def test_missing_quote_ts_rejected(self):
        d = nxt.evaluate_entry(make_quote(quote_ts=None), NOW)
        self.assertEqual(d.reason, nxt.REJECT_STALE)

    def test_trade_gap_rejected(self):
        d = nxt.evaluate_entry(make_quote(last_trade_ts=NOW_TS - 121), NOW)
        self.assertEqual(d.reason, nxt.REJECT_STALE)

    def test_trade_gap_within_limit_passes(self):
        d = nxt.evaluate_entry(make_quote(last_trade_ts=NOW_TS - 120), NOW)
        self.assertTrue(d.ok, d.detail)

    def test_missing_last_trade_rejected(self):
        d = nxt.evaluate_entry(make_quote(last_trade_ts=None), NOW)
        self.assertEqual(d.reason, nxt.REJECT_STALE)

    def test_one_sided_bid_rejected(self):
        d = nxt.evaluate_entry(make_quote(bid_qty=(0.0, 80.0, 60.0, 50.0, 40.0)), NOW)
        self.assertEqual(d.reason, nxt.REJECT_ONE_SIDED)

    def test_one_sided_ask_rejected(self):
        d = nxt.evaluate_entry(make_quote(ask_qty=(0.0, 200.0, 150.0, 100.0, 50.0)), NOW)
        self.assertEqual(d.reason, nxt.REJECT_ONE_SIDED)

    def test_missing_depth_rejected(self):
        d = nxt.evaluate_entry(make_quote(bid_qty=()), NOW)
        self.assertEqual(d.reason, nxt.REJECT_INVALID_QUOTE)

    def test_zero_ask_price_rejected(self):
        d = nxt.evaluate_entry(make_quote(ask1=0.0), NOW)
        self.assertEqual(d.reason, nxt.REJECT_INVALID_QUOTE)

    def test_crossed_book_rejected(self):
        d = nxt.evaluate_entry(make_quote(bid1=60_200.0, ask1=60_100.0), NOW)
        self.assertEqual(d.reason, nxt.REJECT_INVALID_QUOTE)

    def test_nan_bid_rejected(self):
        d = nxt.evaluate_entry(make_quote(bid1=float("nan")), NOW)
        self.assertEqual(d.reason, nxt.REJECT_INVALID_QUOTE)

    def test_inf_ask_rejected(self):
        d = nxt.evaluate_entry(make_quote(ask1=float("inf")), NOW)
        self.assertEqual(d.reason, nxt.REJECT_INVALID_QUOTE)

    def test_session_not_entry_rejected(self):
        d = nxt.evaluate_entry(make_quote(), dt(19, 42))
        self.assertEqual(d.reason, nxt.REJECT_SESSION)


class LiquidityTest(unittest.TestCase):
    """3~4번: 유동성·오신호 차단."""

    def test_low_cumulative_value(self):
        d = nxt.evaluate_entry(make_quote(cum_value_krw=20_000_000_000.0), NOW)
        self.assertEqual(d.reason, nxt.REJECT_VALUE)

    def test_missing_cumulative_value(self):
        d = nxt.evaluate_entry(make_quote(cum_value_krw=None), NOW)
        self.assertEqual(d.reason, nxt.REJECT_VALUE)

    def test_low_session_turnover(self):
        d = nxt.evaluate_entry(make_quote(session_value_krw=500_000_000.0), NOW)
        self.assertEqual(d.reason, nxt.REJECT_SESSION_VALUE)

    def test_missing_session_turnover_fails_closed(self):
        d = nxt.evaluate_entry(make_quote(session_value_krw=None), NOW)
        self.assertEqual(d.reason, nxt.REJECT_SESSION_VALUE)

    def test_few_recent_trades(self):
        d = nxt.evaluate_entry(make_quote(recent_trade_count=19), NOW)
        self.assertEqual(d.reason, nxt.REJECT_RECENT_TRADES)

    def test_min_recent_trades_boundary_passes(self):
        d = nxt.evaluate_entry(make_quote(recent_trade_count=20), NOW)
        self.assertTrue(d.ok, d.detail)

    def test_missing_recent_trades_fails_closed(self):
        d = nxt.evaluate_entry(make_quote(recent_trade_count=None), NOW)
        self.assertEqual(d.reason, nxt.REJECT_RECENT_TRADES)

    def test_thin_bid_depth_qty(self):
        d = nxt.evaluate_entry(make_quote(bid_qty=(10.0, 5.0, 5.0, 50.0, 40.0)), NOW)
        self.assertEqual(d.reason, nxt.REJECT_DEPTH)

    def test_thin_bid_depth_value(self):
        # 수량은 충족하지만 1호가 기준 금액이 하한(50만 원) 미만
        q = make_quote(last=3_100.0, high=3_150.0, bid1=3_100.0, ask1=3_105.0,
                       regular_close=3_050.0, session_open=3_070.0,
                       bid_qty=(30.0, 30.0, 30.0, 30.0, 30.0), ask_qty=(40.0, 30.0, 20.0, 10.0, 10.0))
        d = nxt.evaluate_entry(q, NOW)
        self.assertEqual(d.reason, nxt.REJECT_DEPTH)
        self.assertIn("원 <", d.detail)

    def test_order_to_depth_ratio(self):
        # 매수잔량 1~3호가 70주 × 10,000원 = 700,000원 → 25%는 175,000원
        # 250,000원 예산이면 24주(240,480원) 주문 → 잔량 대비 과다로 거부
        q = make_quote(last=10_100.0, high=10_300.0, bid1=10_000.0, ask1=10_020.0,
                       regular_close=9_950.0, session_open=10_050.0, change_pct=1.5,
                       bid_qty=(50.0, 10.0, 10.0, 10.0, 10.0),
                       ask_qty=(50.0, 30.0, 20.0, 10.0, 10.0))
        d = nxt.evaluate_entry(q, NOW, budget=250_000)
        self.assertEqual(d.reason, nxt.REJECT_ORDER_DEPTH)

    def test_order_to_ask_depth_ratio(self):
        # 매수잔량은 깊지만 매도 1~3호가 잔량이 얇을 때(주문이 호가창을 긁는 크기)
        q = make_quote(last=10_100.0, high=10_300.0, bid1=10_000.0, ask1=10_020.0,
                       regular_close=9_950.0, session_open=10_050.0, change_pct=1.5,
                       bid_qty=(500.0, 300.0, 300.0, 200.0, 200.0),
                       ask_qty=(10.0, 10.0, 10.0, 10.0, 10.0))
        d = nxt.evaluate_entry(q, NOW)
        self.assertEqual(d.reason, nxt.REJECT_ORDER_DEPTH)
        self.assertIn("매도 1~3호가", d.detail)

    def test_sell_wall_rejected(self):
        # 매도 1~5 = 2,000주 > 매수 350주 × 2.5
        d = nxt.evaluate_entry(make_quote(ask_qty=(800.0, 500.0, 400.0, 200.0, 100.0)), NOW)
        self.assertEqual(d.reason, nxt.REJECT_WALL)

    def test_zero_bid_depth_is_wall(self):
        d = nxt.evaluate_entry(make_quote(bid_qty=(5.0, 5.0, 5.0, 5.0, 5.0)), NOW)
        self.assertIn(d.reason, (nxt.REJECT_DEPTH, nxt.REJECT_WALL))

    def test_empty_both_sides_is_wall_unknown(self):
        q = make_quote(bid_qty=(0.0, 0.0, 0.0, 0.0, 0.0), ask_qty=(0.0, 0.0, 0.0, 0.0, 0.0))
        self.assertIsNone(nxt.is_sell_wall(q))


class SpreadAndOverheatTest(unittest.TestCase):
    """4번: 스프레드·과열·눌림·갭."""

    def test_spread_over_limit(self):
        # 50 / 24,950 = 0.2004% > 0.20%
        d = nxt.evaluate_entry(make_quote(last=25_000.0, high=25_500.0, bid1=24_900.0,
                                          ask1=24_950.0, regular_close=24_800.0,
                                          session_open=24_950.0), NOW)
        self.assertEqual(d.reason, nxt.REJECT_SPREAD)

    def test_spread_under_limit_passes(self):
        self.assertTrue(nxt.evaluate_entry(make_quote(), NOW).ok)

    def test_change_upper_bound(self):
        d = nxt.evaluate_entry(make_quote(change_pct=8.1), NOW)
        self.assertEqual(d.reason, nxt.REJECT_OVERHEAT)

    def test_change_lower_bound(self):
        d = nxt.evaluate_entry(make_quote(change_pct=0.5), NOW)
        self.assertEqual(d.reason, nxt.REJECT_OVERHEAT)

    def test_at_high_rejected(self):
        d = nxt.evaluate_entry(make_quote(last=62_500.0), NOW)
        self.assertEqual(d.reason, nxt.REJECT_PULLBACK)

    def test_too_deep_pullback_rejected(self):
        d = nxt.evaluate_entry(make_quote(last=60_000.0), NOW)
        self.assertEqual(d.reason, nxt.REJECT_PULLBACK)

    def test_pullback_boundaries_pass(self):
        q = make_quote(last=62_500.0 * (1 - 0.005))   # 정확히 -0.5%
        self.assertTrue(nxt.evaluate_entry(q, NOW).ok)
        q2 = make_quote(last=62_500.0 * (1 - 0.03), bid1=60_000.0, ask1=60_100.0)  # -3.0%
        self.assertTrue(nxt.evaluate_entry(q2, NOW).ok)

    def test_regular_close_gap_rejected(self):
        d = nxt.evaluate_entry(make_quote(regular_close=57_000.0), NOW)
        self.assertEqual(d.reason, nxt.REJECT_GAP)
        d2 = nxt.evaluate_entry(make_quote(regular_close=65_000.0), NOW)
        self.assertEqual(d2.reason, nxt.REJECT_GAP)

    def test_regular_close_missing_fails_closed(self):
        d = nxt.evaluate_entry(make_quote(regular_close=None), NOW)
        self.assertEqual(d.reason, nxt.REJECT_GAP)

    def test_session_runup_rejected(self):
        d = nxt.evaluate_entry(make_quote(session_open=59_000.0), NOW)
        self.assertEqual(d.reason, nxt.REJECT_SESSION_RUNUP)
        d2 = nxt.evaluate_entry(make_quote(session_open=63_300.0), NOW)
        self.assertEqual(d2.reason, nxt.REJECT_SESSION_RUNUP)

    def test_session_open_missing_fails_closed(self):
        d = nxt.evaluate_entry(make_quote(session_open=None), NOW)
        self.assertEqual(d.reason, nxt.REJECT_SESSION_RUNUP)

    def test_min_price(self):
        d = nxt.evaluate_entry(make_quote(last=2_900.0, high=3_000.0, bid1=2_900.0,
                                          ask1=2_905.0, regular_close=2_850.0,
                                          session_open=2_870.0), NOW)
        self.assertEqual(d.reason, nxt.REJECT_PRICE)


class LimitPriceTest(unittest.TestCase):
    """7번: 지정가 계산."""

    def test_limit_uses_ask1(self):
        self.assertEqual(nxt.compute_limit_price(make_quote()), 60_100)

    def test_limit_capped_by_chase(self):
        # 매수1 60,000 × 1.002 = 60,120 < 매도1 60,500 → 60,120 내림(호가 100) = 60,100
        self.assertEqual(nxt.compute_limit_price(make_quote(ask1=60_500.0)), 60_100)

    def test_limit_never_below_bid1(self):
        q = make_quote(bid1=60_050.0, ask1=60_150.0)   # 호가 단위 50원대 아님(비정상 입력)
        price = nxt.compute_limit_price(q)
        self.assertGreaterEqual(price, 60_050)

    def test_limit_tick_floor(self):
        # 10,000원대는 10원 단위 → 10,020 내림
        q = make_quote(last=10_010.0, high=10_200.0, bid1=10_000.0, ask1=10_020.0,
                       regular_close=9_900.0, session_open=10_000.0,
                       bid_qty=(200.0, 100.0, 100.0, 50.0, 50.0))
        self.assertEqual(nxt.compute_limit_price(q), 10_020)

    def test_invalid_quote_returns_zero(self):
        self.assertEqual(nxt.compute_limit_price(make_quote(ask1=None)), 0)
        self.assertEqual(nxt.compute_limit_price(None), 0)

    def test_negative_chase_returns_zero(self):
        self.assertEqual(nxt.compute_limit_price(make_quote(), max_chase_pct=-1), 0)

    def test_order_qty_budget(self):
        self.assertEqual(nxt.compute_order_qty(60_100), 2)      # 125,000 // 60,100
        self.assertEqual(nxt.compute_order_qty(200_000), 0)

    def test_baseline_decision_numbers(self):
        d = nxt.evaluate_entry(make_quote(), NOW)
        self.assertTrue(d.ok, d.detail)
        self.assertEqual(d.limit_price, 60_100)
        self.assertEqual(d.qty, 2)
        self.assertEqual(d.notional_krw, 120_200)

    def test_stop_loss_aggressive_limit(self):
        # 60,000 × (1-0.3%) = 59,820 → 호가 100원 내림 = 59,800
        self.assertEqual(nxt.compute_stop_loss_limit_price(make_quote()), 59_800)

    def test_stop_loss_falls_back_to_last(self):
        q = make_quote(bid1=None)
        # 61,200 × 0.997 = 61,016.4 → 61,000
        self.assertEqual(nxt.compute_stop_loss_limit_price(q), 61_000)

    def test_stop_loss_invalid_inputs(self):
        self.assertEqual(nxt.compute_stop_loss_limit_price(None), 0)
        self.assertEqual(nxt.compute_stop_loss_limit_price(make_quote(), slippage_pct=-0.1), 0)
        self.assertEqual(nxt.compute_stop_loss_limit_price(make_quote(), slippage_pct=6), 0)


class RiskStateTest(unittest.TestCase):
    """7번: 보수적 리스크·자금 관리."""

    def test_concurrent_position_limit(self):
        d = nxt.evaluate_entry(make_quote(), NOW, open_positions=2)
        self.assertEqual(d.reason, nxt.REJECT_MAX_POS)

    def test_stop_loss_halts_session(self):
        st = nxt.SessionRiskState()
        out = st.register_exit(-1.5, -2_100, NOW)
        self.assertTrue(out["stop_loss"])
        self.assertTrue(out["halted"])
        d = nxt.evaluate_entry(make_quote(), NOW, state=st)
        self.assertEqual(d.reason, nxt.REJECT_HALT)

    def test_soft_loss_does_not_halt(self):
        st = nxt.SessionRiskState()
        out = st.register_exit(-0.4, -800, NOW)
        self.assertFalse(out["halted"])
        self.assertTrue(nxt.evaluate_entry(make_quote(), NOW, state=st).ok)

    def test_cumulative_loss_halts(self):
        st = nxt.SessionRiskState()
        out = st.register_exit(-0.5, -31_000, NOW)
        self.assertTrue(out["halted"])
        self.assertIn("누적 손실", out["reason"])

    def test_session_entry_limit(self):
        st = nxt.SessionRiskState(trade_date=NOW.date().isoformat(), entries=2)
        d = nxt.evaluate_entry(make_quote(), NOW, state=st)
        self.assertEqual(d.reason, nxt.REJECT_HALT)
        self.assertIn("소진", d.detail)

    def test_quote_failure_stops_entries(self):
        st = nxt.SessionRiskState()
        for _ in range(nxt.MAX_QUOTE_FAILURES):
            st.register_quote_failure()
        self.assertFalse(st.can_open(0)[0])
        st.register_quote_success()
        self.assertTrue(st.can_open(0)[0])

    def test_roll_day_resets_daily_halt(self):
        st = nxt.SessionRiskState()
        st.register_exit(-1.5, -2_000, NOW)
        self.assertTrue(st.halted)
        st.trade_date = "2026-12-01"
        self.assertTrue(st.roll_day(NOW))
        self.assertFalse(st.halted)
        self.assertEqual(st.stop_losses, 0)

    def test_emergency_stop_blocks_and_survives_roll_day(self):
        st = nxt.SessionRiskState()
        st.trigger_emergency_stop("시세 이상")
        d = nxt.evaluate_entry(make_quote(), NOW, state=st)
        self.assertEqual(d.reason, nxt.REJECT_EMERGENCY)
        self.assertIn("시세 이상", d.detail)
        st.trade_date = "2026-12-01"
        st.roll_day(NOW)
        self.assertTrue(st.emergency_stop, "비상정지가 날짜 변경으로 풀림")
        self.assertFalse(st.can_open(0)[0])

    def test_clear_emergency_stop(self):
        st = nxt.SessionRiskState()
        st.trigger_emergency_stop("수동")
        st.clear_emergency_stop()
        self.assertTrue(st.can_open(0)[0])

    def test_exit_rules(self):
        self.assertEqual(nxt.evaluate_exit(-1.5, NOW)["reason"], "stop_loss")
        self.assertEqual(nxt.evaluate_exit(2.5, NOW)["reason"], "take_profit")
        self.assertEqual(nxt.evaluate_exit(0.3, NOW)["action"], "hold")
        self.assertEqual(nxt.evaluate_exit(-1.0, dt(19, 46))["reason"], "session_end")
        self.assertEqual(nxt.evaluate_exit(None, NOW)["reason"], "pnl_unknown")


class UnfilledOrderTest(unittest.TestCase):
    """7번: 미체결 자동 취소."""

    def setUp(self):
        self.session = nxt.classify_session(NOW)     # 애프터마켓 진입 구간

    def test_wait_before_timeout(self):
        r = nxt.plan_unfilled_order(order(), NOW_TS + 89, session=self.session)
        self.assertEqual(r["action"], "wait")

    def test_cancel_at_timeout(self):
        r = nxt.plan_unfilled_order(order(), NOW_TS + 90, session=self.session)
        self.assertEqual(r["action"], "cancel")
        self.assertEqual(r["remaining"], 10)
        self.assertIn("취소", r["reason"])

    def test_partial_fill_cancels_remaining(self):
        r = nxt.plan_unfilled_order(order(filled_qty=4), NOW_TS + 95, session=self.session)
        self.assertEqual(r["action"], "cancel")
        self.assertEqual(r["remaining"], 6)

    def test_done_when_fully_filled(self):
        r = nxt.plan_unfilled_order(order(filled_qty=10), NOW_TS + 10, session=self.session)
        self.assertEqual(r["action"], "done")

    def test_cancel_confirm_window(self):
        r = nxt.plan_unfilled_order(order(cancel_requested_ts=NOW_TS + 80), NOW_TS + 85,
                                    session=self.session)
        self.assertEqual(r["action"], "await_cancel")
        r2 = nxt.plan_unfilled_order(order(cancel_requested_ts=NOW_TS + 80), NOW_TS + 96,
                                     session=self.session)
        self.assertEqual(r2["action"], "escalate")

    def test_cancel_unavailable_escalates(self):
        r = nxt.plan_unfilled_order(order(), NOW_TS + 90, session=self.session,
                                    cancel_available=False)
        self.assertEqual(r["action"], "escalate")
        self.assertIn("계좌 미체결", r["reason"])

    def test_cancel_at_flatten_window(self):
        flat = nxt.classify_session(dt(19, 46))
        r = nxt.plan_unfilled_order(order(), NOW_TS + 5, session=flat)
        self.assertEqual(r["action"], "cancel")
        self.assertIn("청산", r["reason"])

    def test_timeout_range_validation(self):
        self.assertEqual(nxt.validate_cancel_timeout(60), 60)
        self.assertEqual(nxt.validate_cancel_timeout(120), 120)
        for bad in (59, 121, "abc", None, float("nan")):
            with self.assertRaises(ValueError):
                nxt.validate_cancel_timeout(bad)


class OrderStateMachineTest(unittest.TestCase):
    """5번: 주문 상태 머신·중복 방지."""

    def test_submitting_to_pending(self):
        self.assertEqual(nxt.apply_order_event(nxt.ORDER_SUBMITTING, nxt.ORDER_ACCEPT),
                         nxt.ORDER_PENDING)

    def test_submitting_to_rejected(self):
        self.assertEqual(nxt.apply_order_event(nxt.ORDER_SUBMITTING, nxt.ORDER_REJECT),
                         nxt.ORDER_REJECTED)

    def test_partial_then_filled(self):
        st = nxt.apply_order_event(nxt.ORDER_PENDING, nxt.ORDER_PARTIAL_FILL)
        self.assertEqual(st, nxt.ORDER_PARTIAL)
        self.assertEqual(nxt.apply_order_event(st, nxt.ORDER_FILL), nxt.ORDER_FILLED)

    def test_cancel_flow(self):
        st = nxt.apply_order_event(nxt.ORDER_PENDING, nxt.ORDER_CANCEL_REQUEST)
        self.assertEqual(st, nxt.ORDER_CANCELING)
        self.assertEqual(nxt.apply_order_event(st, nxt.ORDER_CANCEL_CONFIRM), nxt.ORDER_CANCELED)

    def test_cancel_reject_returns_to_partial(self):
        st = nxt.ORDER_CANCELING
        self.assertEqual(nxt.apply_order_event(st, nxt.ORDER_CANCEL_REJECT, filled_qty=2),
                         nxt.ORDER_PARTIAL)
        self.assertEqual(nxt.apply_order_event(st, nxt.ORDER_CANCEL_REJECT, filled_qty=0),
                         nxt.ORDER_PENDING)

    def test_invalid_transition_raises(self):
        with self.assertRaises(ValueError):
            nxt.apply_order_event(nxt.ORDER_FILLED, nxt.ORDER_CANCEL_REQUEST)
        with self.assertRaises(ValueError):
            nxt.apply_order_event("BOGUS", nxt.ORDER_ACCEPT)

    def test_state_classification(self):
        self.assertTrue(nxt.is_open_order(nxt.ORDER_CANCELING))
        self.assertFalse(nxt.is_open_order(nxt.ORDER_CANCELED))
        self.assertTrue(nxt.is_terminal_order(nxt.ORDER_REJECTED))
        self.assertFalse(nxt.is_terminal_order(nxt.ORDER_PARTIAL))

    def test_duplicate_open_order_blocked(self):
        orders = [{"code": "005930", "intent_id": "other", "state": nxt.ORDER_PARTIAL}]
        dup, why = nxt.is_duplicate_order("005930", "I-1", orders)
        self.assertTrue(dup)
        self.assertIn("미종결", why)

    def test_duplicate_same_intent_blocked(self):
        orders = [{"code": "005930", "intent_id": "I-1", "state": nxt.ORDER_FILLED}]
        dup, _ = nxt.is_duplicate_order("005930", "I-1", orders)
        self.assertTrue(dup)

    def test_different_code_allowed(self):
        orders = [{"code": "000660", "intent_id": "I-1", "state": nxt.ORDER_CANCELED}]
        dup, _ = nxt.is_duplicate_order("005930", "I-1", orders)
        self.assertFalse(dup)

    def test_cancel_all_open_orders(self):
        rec = []
        orders = [order(state=nxt.ORDER_PENDING), order(code="000660", state=nxt.ORDER_PARTIAL,
                                                        filled_qty=2, qty=5)]
        r = nxt.cancel_all_open_orders(orders, api_call=stub_call(recorder=rec),
                                       dry_run=False, account_no="12345678-01",
                                       endpoint="/krstock/order/v1/cancel")
        self.assertEqual(r["requested"], 2)
        self.assertEqual(r["sent"], 2)
        self.assertEqual(len(rec), 2)
        self.assertEqual(rec[0][1]["orr_qty"], 10)
        self.assertEqual(rec[1][1]["orr_qty"], 3)

    def test_cancel_all_reports_unknown_endpoint(self):
        r = nxt.cancel_all_open_orders([order()], dry_run=False, account_no="123",
                                       endpoint="")
        self.assertEqual(r["requested"], 1)
        self.assertEqual(r["results"][0]["error"], "cancel_endpoint_unknown")

    def test_cancel_all_skips_terminal(self):
        r = nxt.cancel_all_open_orders([order(state=nxt.ORDER_FILLED),
                                        order(state=nxt.ORDER_CANCELED)], endpoint="/x")
        self.assertEqual(r["requested"], 0)


class OrderPayloadTest(unittest.TestCase):
    """6~7번: 지정가 payload·전송 안전장치."""

    def test_payload_fields(self):
        p = nxt.build_limit_order_payload("005930", 2, 60_150, "buy")
        self.assertEqual(p["iem_cd"], "005930")
        self.assertEqual(p["orr_qty"], 2)
        self.assertEqual(p["nmn_pr_tp_cd"], "01")
        self.assertEqual(p["rmt_mkt_cd"], nxt.NXT_MARKET_CD)
        self.assertEqual(p["sor_mkt_sli_yn"], "N")
        self.assertEqual(p["orr_pr"], 60_100, "지정가가 호가 단위로 내림 정렬되지 않음")

    def test_market_order_forbidden(self):
        with self.assertRaises(ValueError):
            nxt.build_limit_order_payload("005930", 2, 0, "buy")

    def test_invalid_side_and_code(self):
        with self.assertRaises(ValueError):
            nxt.build_limit_order_payload("005930", 2, 60_100, "hold")
        with self.assertRaises(ValueError):
            nxt.build_limit_order_payload("5930", 2, 60_100, "buy")

    def test_zero_qty_rejected(self):
        with self.assertRaises(ValueError):
            nxt.build_limit_order_payload("005930", 0, 60_100, "buy")

    def test_dry_run_default_does_not_send(self):
        rec = []
        r = nxt.submit_limit_order("buy", "005930", 2, 60_100,
                                   account_no="12345678-01", api_call=stub_call(recorder=rec))
        self.assertFalse(r["sent"])
        self.assertTrue(r["dry_run"])
        self.assertEqual(rec, [])

    def test_missing_account_rejected(self):
        r = nxt.submit_limit_order("buy", "005930", 2, 60_100, account_no="", dry_run=False,
                                   api_call=stub_call())
        self.assertEqual(r["error"], "no_account_no")

    def test_missing_api_client(self):
        r = nxt.submit_limit_order("sell", "005930", 2, 60_100, account_no="123", dry_run=False,
                                   live_enabled=True)
        self.assertEqual(r["error"], "no_api_client")

    def test_live_switch_off_blocks_order(self):
        # DRY_RUN을 껐어도 이중 잠금(LIVE_ORDERS_ENABLED)이 꺼져 있으면 실주문이 나가지 않는다.
        rec = []
        r = nxt.submit_limit_order("buy", "005930", 2, 60_100, account_no="123", dry_run=False,
                                   live_enabled=False, api_call=stub_call(recorder=rec))
        self.assertFalse(r["sent"])
        self.assertEqual(r["error"], "live_orders_disabled")
        self.assertEqual(rec, [])

    def test_submit_accepted(self):
        rec = []
        r = nxt.submit_limit_order("buy", "005930", 2, 60_100, account_no="123", dry_run=False,
                                   live_enabled=True, api_call=stub_call(recorder=rec))
        self.assertTrue(r["sent"])
        self.assertTrue(r["accepted"])
        self.assertEqual(r["order_no"], "ORD-1")
        self.assertEqual(rec[0][0], nxt.ORDER_BUY_ENDPOINT)

    def test_submit_exception_is_uncertain(self):
        def boom(endpoint, payload):
            raise TimeoutError("timed out")
        r = nxt.submit_limit_order("buy", "005930", 2, 60_100, account_no="123",
                                   dry_run=False, live_enabled=True, api_call=boom)
        self.assertTrue(r["sent"])
        self.assertTrue(r["uncertain"])
        self.assertFalse(r["accepted"])

    def test_parse_response(self):
        self.assertTrue(nxt.parse_order_response(
            {"Output_0": {"mkt_orr_no": "9"}, "rsp_cd": "00000"})["accepted"])
        rej = nxt.parse_order_response({"rsp_cd": "9999", "rsp_msg": "주문 오류"})
        self.assertFalse(rej["accepted"])
        self.assertFalse(rej["uncertain"])
        unc = nxt.parse_order_response({})
        self.assertTrue(unc["uncertain"])
        self.assertTrue(nxt.parse_order_response(None)["uncertain"])

    def test_parse_error_code_with_output_is_rejected(self):
        """Output_0가 있어도 rsp_cd가 성공 코드가 아니면 거절(키링 지적 #2)."""
        r = nxt.parse_order_response({"rsp_cd": "9999", "rsp_msg": "주문 오류",
                                      "Output_0": {"mkt_orr_no": "ORD-9"}})
        self.assertTrue(r["rejected"])
        self.assertFalse(r["accepted"])
        self.assertFalse(r["uncertain"])

    def test_parse_error_message_with_output_is_rejected(self):
        for msg in ("주문 불가", "잔고 부족", "처리 실패"):
            r = nxt.parse_order_response({"rsp_cd": "00000", "rsp_msg": msg,
                                          "Output_0": {"mkt_orr_no": "ORD-9"}})
            self.assertTrue(r["rejected"], msg)
            self.assertFalse(r["accepted"], msg)

    def test_parse_output_without_order_no_is_uncertain(self):
        for o0 in ({}, {"mkt_orr_no": "  "}, {"unknown": "x"}, []):
            r = nxt.parse_order_response({"rsp_cd": "00000", "rsp_msg": "OK", "Output_0": o0})
            self.assertFalse(r["accepted"], repr(o0))
            self.assertTrue(r["uncertain"], repr(o0))
            self.assertFalse(r["rejected"], repr(o0))

    def test_submit_error_code_with_output_rejected(self):
        rec = []
        r = nxt.submit_limit_order("buy", "005930", 2, 60_100, account_no="123",
                                   dry_run=False, live_enabled=True,
                                   api_call=stub_call(response={"rsp_cd": "9999", "rsp_msg": "주문 오류",
                                                                "Output_0": {"mkt_orr_no": "ORD-9"}},
                                                      recorder=rec))
        self.assertTrue(r["sent"])
        self.assertTrue(r["rejected"])
        self.assertFalse(r["accepted"])
        self.assertEqual(len(rec), 1)

    def test_submit_output_without_order_no_is_uncertain(self):
        r = nxt.submit_limit_order("buy", "005930", 2, 60_100, account_no="123",
                                   dry_run=False, live_enabled=True,
                                   api_call=stub_call(response={"rsp_cd": "00000", "Output_0": {}}))
        self.assertTrue(r["sent"])
        self.assertTrue(r["uncertain"])
        self.assertFalse(r["accepted"])

    # ---- 전송 제한기 경유(키링 지적 #4): 주문·취소는 guarded_call을 반드시 거친다 ----

    def test_submit_goes_through_limiter(self):
        lim = FakeLimiter()
        rec = []
        r = nxt.submit_limit_order("buy", "005930", 2, 60_100, account_no="123",
                                   dry_run=False, live_enabled=True, limiter=lim,
                                   now_ts=NOW_TS, api_call=stub_call(recorder=rec))
        self.assertTrue(r["accepted"])
        self.assertEqual(lim.acquires, 1, "주문 전송이 CallLimiter를 거치지 않음")
        self.assertEqual(lim.notes, 1)
        self.assertEqual(len(rec), 1)

    def test_submit_blocked_by_limiter_sends_nothing(self):
        lim = FakeLimiter(blocked=True)
        rec = []
        r = nxt.submit_limit_order("buy", "005930", 2, 60_100, account_no="123",
                                   dry_run=False, live_enabled=True, limiter=lim,
                                   api_call=stub_call(recorder=rec))
        self.assertFalse(r["sent"])
        self.assertTrue(r["blocked"])
        self.assertEqual(r["error"], "api_rate_limited")
        self.assertFalse(r["uncertain"], "요청이 안 나갔는데 불명으로 둘 이유 없음")
        self.assertEqual(rec, [], "제한 중인데 실제 주문이 나감")
        self.assertEqual(lim.acquires, 0)

    def test_cancel_goes_through_limiter(self):
        lim = FakeLimiter()
        rec = []
        r = nxt.cancel_unfilled_order("005930", "ORD-1", 3, dry_run=False, account_no="123",
                                      endpoint="/cancel", limiter=lim, now_ts=NOW_TS,
                                      api_call=stub_call(recorder=rec))
        self.assertTrue(r["sent"])
        self.assertEqual(lim.acquires, 1, "취소 전송이 CallLimiter를 거치지 않음")
        self.assertEqual(len(rec), 1)

    def test_cancel_blocked_by_limiter_sends_nothing(self):
        lim = FakeLimiter(blocked=True)
        rec = []
        r = nxt.cancel_unfilled_order("005930", "ORD-1", 3, dry_run=False, account_no="123",
                                      endpoint="/cancel", limiter=lim,
                                      api_call=stub_call(recorder=rec))
        self.assertFalse(r["sent"])
        self.assertTrue(r["blocked"])
        self.assertFalse(r["uncertain"])
        self.assertEqual(rec, [])

    def test_submit_without_limiter_uses_module_default(self):
        lim = nxt.default_call_limiter()
        self.assertIs(lim, nxt.default_call_limiter(), "기본 제한기는 싱글톤이어야 함")
        with mock.patch.object(lim, "acquire", wraps=lim.acquire) as acq:
            r = nxt.submit_limit_order("buy", "005930", 2, 60_100, account_no="123",
                                       dry_run=False, live_enabled=True, api_call=stub_call())
        self.assertTrue(r["accepted"])
        acq.assert_called_once()

    def test_cancel_without_endpoint(self):
        r = nxt.cancel_unfilled_order("005930", "ORD-1", 3, dry_run=False, account_no="123")
        self.assertFalse(r["sent"])
        self.assertEqual(r["error"], "cancel_endpoint_unknown")

    def test_cancel_dry_run(self):
        r = nxt.cancel_unfilled_order("005930", "ORD-1", 3, dry_run=True,
                                      endpoint="/cancel")
        self.assertTrue(r["dry_run"])

    def test_cancel_sent_with_endpoint(self):
        rec = []
        r = nxt.cancel_unfilled_order("005930", "ORD-1", 3, dry_run=False, account_no="123",
                                      endpoint="/cancel", api_call=stub_call(recorder=rec))
        self.assertTrue(r["sent"])
        self.assertEqual(rec[0][0], "/cancel")
        self.assertEqual(rec[0][1]["mkt_orr_no"], "ORD-1")


class FlattenTest(unittest.TestCase):
    """7번: 종료 전 청산·오버나잇 분리."""

    HOLDINGS = {
        "005930": {"qty": 2, "avg_price": 60_000.0, "last": 61_000.0},
        "000660": {"qty": 1, "avg_price": 60_000.0, "last": 59_000.0},
    }

    def test_no_actions_outside_flatten(self):
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(16, 0))
        self.assertEqual(r["actions"], [])
        self.assertIn("청산 구간 아님", r["note"])

    def test_flatten_sells_all_by_default(self):
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(19, 46))
        types = [(a["type"], a["code"]) for a in r["actions"]]
        self.assertEqual(types, [("sell", "005930"), ("sell", "000660")])

    def test_swing_policy_holds_winners_only(self):
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(19, 46),
                                     policy=nxt.OVERNIGHT_POLICY_SWING)
        by_code = {a["code"]: a for a in r["actions"]}
        self.assertEqual(by_code["005930"]["type"], "hold")
        self.assertEqual(by_code["000660"]["type"], "sell")

    def test_unknown_price_is_manual(self):
        r = nxt.plan_session_flatten({"005930": {"qty": 2, "avg_price": 60_000.0, "last": None}},
                                     dt(19, 46))
        self.assertEqual(r["actions"][0]["type"], "manual")

    def test_pending_buy_cancelled_first(self):
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(19, 46), pending_buy_codes={"005930"})
        self.assertEqual(r["actions"][0]["type"], "cancel")
        self.assertEqual(r["actions"][0]["code"], "005930")
        self.assertEqual(r["actions"][1]["type"], "sell")


class ParseQuoteTest(unittest.TestCase):
    """2번: NH 실응답 필드 파싱."""

    def sample(self, **over):
        o0 = {
            "stck_prpr": 16540, "prdy_ctrt": 14.46, "acml_tr_pbmn": 2260,
            "stck_hgpr": 16700, "stck_prdy_clpr": 14450, "hoga_bsop_hour": "12:17:12",
            "askp1": 16550, "askp2": 16560, "askp3": 16580, "askp4": 16610, "askp5": 16620,
            "bidp1": 16540, "bidp2": 16510, "bidp3": 16500, "bidp4": 16490, "bidp5": 16480,
            "askp_rsqn1": 214, "askp_rsqn2": 36, "askp_rsqn3": 34, "askp_rsqn4": 14,
            "askp_rsqn5": 1,
            "bidp_rsqn1": 56, "bidp_rsqn2": 1, "bidp_rsqn3": 4, "bidp_rsqn4": 318,
            "bidp_rsqn5": 32,
        }
        o0.update(over)
        return o0

    def test_real_sample_fields(self):
        q = nxt.parse_quote("033240", self.sample(), quote_ts=NOW_TS, now=NOW)
        self.assertEqual(q.last, 16540)
        self.assertEqual(q.bid1, 16540)
        self.assertEqual(q.ask1, 16550)
        self.assertAlmostEqual(q.cum_value_krw, 2.26e9)     # 2,260백만원
        self.assertAlmostEqual(q.change_pct, 14.46)
        self.assertIsNotNone(q.last_trade_ts)

    def test_missing_ask_rejected(self):
        q = nxt.parse_quote("033240", self.sample(askp1=""), quote_ts=NOW_TS, now=NOW)
        self.assertIsNone(q.ask1)
        q2 = nxt.parse_quote("033240", self.sample(askp2=None), quote_ts=NOW_TS, now=NOW)
        self.assertIsNone(q2.ask1, "2~5호가 누락 시 1호가만으로 통과시킴")

    def test_nan_price_rejected(self):
        q = nxt.parse_quote("033240", self.sample(askp1=float("nan")), quote_ts=NOW_TS, now=NOW)
        self.assertIsNone(q.ask1)

    def test_change_from_prev_close(self):
        o0 = self.sample()
        o0.pop("prdy_ctrt")
        q = nxt.parse_quote("033240", o0, quote_ts=NOW_TS, now=NOW)
        self.assertAlmostEqual(q.change_pct, (16540 - 14450) / 14450 * 100, places=4)

    def test_change_unknown_returns_none(self):
        o0 = self.sample()
        o0.pop("prdy_ctrt")
        o0.pop("stck_prdy_clpr")
        self.assertIsNone(nxt.parse_quote("033240", o0, quote_ts=NOW_TS, now=NOW))

    def test_negative_qty_rejected(self):
        q = nxt.parse_quote("033240", self.sample(bidp_rsqn1=-1), quote_ts=NOW_TS, now=NOW)
        self.assertEqual(q.bid_qty, ())

    def test_bad_hoga_time(self):
        q = nxt.parse_quote("033240", self.sample(hoga_bsop_hour="??"), quote_ts=NOW_TS, now=NOW)
        self.assertIsNone(q.last_trade_ts)

    def test_not_a_dict(self):
        self.assertIsNone(nxt.parse_quote("033240", None, quote_ts=NOW_TS, now=NOW))


class StructuredLogTest(unittest.TestCase):
    """8번: 구조화 로그."""

    def test_record_fields(self):
        rec = nxt.make_log_record("test", now=NOW, reason="x")
        self.assertEqual(rec["event"], "test")
        self.assertEqual(rec["reason"], "x")
        self.assertIn("ts", rec)
        self.assertIn("epoch", rec)

    def test_quote_snapshot_has_spread(self):
        snap = nxt.quote_snapshot(make_quote())
        self.assertEqual(snap["code"], "005930")
        self.assertAlmostEqual(snap["spread_pct"], 0.1664, places=3)
        self.assertAlmostEqual(snap["pullback_pct"], -2.08, places=2)
        self.assertEqual(snap["ask_depth_1_5_qty"], 800.0)

    def test_ask_depth_helper(self):
        qty, value = nxt.ask_depth_1_3(make_quote())
        self.assertEqual(qty, 650.0)                 # 300+200+150
        self.assertAlmostEqual(value, 650.0 * 60_100)

    def test_signal_record_reason_and_quote(self):
        decision = nxt.evaluate_entry(make_quote(change_pct=9.0), NOW)
        rec = nxt.signal_record(decision, make_quote(), now=NOW)
        self.assertEqual(rec["decision"], "reject")
        self.assertEqual(rec["reason"], nxt.REJECT_OVERHEAT)
        self.assertIn("spread_pct", rec["quote"])

    def test_order_record(self):
        r = {"sent": True, "accepted": True, "order_no": "1", "rsp_cd": "00000"}
        rec = nxt.order_record(r, side="buy", code="005930", qty=2, price=60_100, now=NOW)
        self.assertEqual(rec["event"], "order")
        self.assertTrue(rec["accepted"])
        self.assertEqual(rec["qty"], 2)

    def test_event_logger_jsonl(self):
        tmp = tempfile.mkdtemp(prefix="nxt_log_")
        path = os.path.join(tmp, "events.jsonl")
        logger = nxt.EventLogger(path)
        logger.log_signal(nxt.evaluate_entry(make_quote(), NOW), make_quote(), now=NOW)
        logger.log_order({"sent": False, "dry_run": True}, side="buy", code="005930",
                         qty=2, price=60_100, now=NOW)
        self.assertEqual(len(logger.records), 2)
        with open(path, encoding="utf-8") as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["event"], "signal")
        self.assertEqual(lines[1]["event"], "order")
        self.assertEqual(lines[1]["code"], "005930")

    def test_logger_without_path_keeps_memory_only(self):
        logger = nxt.EventLogger()
        logger.emit("note", now=NOW, msg="hi")
        self.assertEqual(logger.records[0]["msg"], "hi")
        self.assertIsNone(logger.path)


class SessionSpecTest(unittest.TestCase):
    """세션 추상화(SessionSpec): 지정가 전용·주문/취소 허용·데이터 파라미터 명시."""

    def test_afterhours_is_limit_only(self):
        spec = nxt.get_session_spec(nxt.SESSION_AFTERHOURS)
        self.assertIsNotNone(spec)
        self.assertFalse(spec.market_order_ok, "장외에서 시장가가 허용됨")
        self.assertTrue(spec.allow_new_orders)
        self.assertTrue(spec.allow_cancel)
        self.assertEqual(spec.price_type_cd, "01")

    def test_premarket_is_limit_only(self):
        spec = nxt.get_session_spec(nxt.SESSION_PREMARKET)
        self.assertFalse(spec.market_order_ok)
        self.assertEqual((spec.entry_start, spec.entry_end),
                         (nxt.PREMARKET_ENTRY_START, nxt.PREMARKET_ENTRY_END))

    def test_regular_allows_market(self):
        self.assertTrue(nxt.get_session_spec("regular").market_order_ok,
                        "정규장 시장가 허용 설정이 되돌아갔음")

    def test_closed_blocks_new_orders(self):
        self.assertFalse(nxt.get_session_spec(nxt.SESSION_CLOSED).allow_new_orders)

    def test_unknown_session_returns_none(self):
        self.assertIsNone(nxt.get_session_spec("aftermarket"))

    def test_spec_is_frozen(self):
        spec = nxt.get_session_spec(nxt.SESSION_AFTERHOURS)
        with self.assertRaises(Exception):
            spec.market_order_ok = True   # frozen dataclass

    def test_classify_attaches_spec(self):
        self.assertEqual(nxt.classify_session(NOW).spec.name, nxt.SESSION_AFTERHOURS)
        self.assertEqual(nxt.classify_session(dt(8, 30)).spec.name, nxt.SESSION_PREMARKET)
        self.assertEqual(nxt.classify_session(dt(10, 0)).spec.name, "regular")
        self.assertEqual(nxt.classify_session(dt(20, 0)).spec.name, nxt.SESSION_CLOSED)

    def test_order_params(self):
        params = nxt.get_session_spec(nxt.SESSION_AFTERHOURS).order_params()
        self.assertEqual(params["market_cd"], nxt.NXT_MARKET_CD)
        self.assertEqual(params["view_main_yn"], "N")
        self.assertEqual(params["price_type_cd"], "01")
        self.assertEqual(nxt.get_session_spec("regular").order_params()["view_main_yn"], "Y")


class CallLimiterTest(unittest.TestCase):
    """NH API 호출 속도 제한 + 429 오류 시 진입 차단."""

    def test_allowed_rate_has_safety_margin(self):
        lim = nxt.CallLimiter()
        self.assertEqual(lim.allowed_per_sec, 3)          # 4 × 0.85 = 3.4 → 3
        self.assertGreater(lim.min_interval, 0.25)        # 간격도 안전 마진 반영

    def test_fourth_call_in_same_second_is_delayed(self):
        lim = nxt.CallLimiter()
        self.assertEqual(lim.acquire(now=100.0, sleep=False), 0.0)
        self.assertGreater(lim.acquire(now=100.0, sleep=False), 0.0, "연속 호출 간격이 지켜지지 않음")
        self.assertEqual(lim.acquire(now=100.3, sleep=False), 0.0)
        self.assertEqual(lim.acquire(now=100.6, sleep=False), 0.0)
        wait = lim.acquire(now=100.7, sleep=False)
        self.assertGreater(wait, 0.0, "같은 초에 4번째 호출이 제한되지 않음")
        self.assertEqual(lim.acquire(now=101.01, sleep=False), 0.0)

    def test_min_interval_between_burst_calls(self):
        lim = nxt.CallLimiter()
        lim.acquire(now=200.0, sleep=False)
        wait = lim.acquire(now=200.0, sleep=False)
        self.assertGreater(wait, 0.0)

    def test_429_response_trips_cooldown(self):
        lim = nxt.CallLimiter(cooldown_sec=60)
        self.assertTrue(lim.note_response({"http_status": 429}, now=300.0))
        chk = lim.check(now=310.0)
        self.assertTrue(chk["blocked"])
        self.assertAlmostEqual(chk["retry_after_sec"], 50.0, places=1)
        self.assertFalse(lim.check(now=361.0)["blocked"])

    def test_429_exception_trips(self):
        class HttpError(Exception):
            status_code = 429
        lim = nxt.CallLimiter()
        self.assertTrue(lim.note_exception(HttpError("too many requests"), now=10.0))
        self.assertTrue(lim.check(now=11.0)["blocked"])

    def test_normal_response_does_not_trip(self):
        lim = nxt.CallLimiter()
        self.assertFalse(lim.note_response({"rsp_cd": "00000", "rsp_msg": "OK"}, now=1.0))
        self.assertFalse(lim.check(now=1.0)["blocked"])

    def test_entry_rejected_while_tripped(self):
        lim = nxt.CallLimiter()
        lim.trip("API 429", now=NOW_TS - 10)
        d = nxt.evaluate_entry(make_quote(), NOW, call_limiter=lim)
        self.assertFalse(d.ok)
        self.assertEqual(d.reason, nxt.REJECT_API_LIMIT)
        self.assertIn("재시도", d.detail)

    def test_guarded_call_blocks_after_429(self):
        lim = nxt.CallLimiter()
        calls = []

        def api(endpoint, payload):
            calls.append(endpoint)
            return {"http_status": 429, "rsp_msg": "Too Many Requests"}

        nxt.guarded_call(api, "/x", {}, lim, now=NOW_TS)
        nxt.guarded_call(api, "/x", {}, lim, now=NOW_TS + 1)
        self.assertEqual(len(calls), 1, "429 이후에도 API를 다시 호출함(신규 진입 차단 실패)")
        again = nxt.guarded_call(api, "/x", {}, lim, now=NOW_TS + 2)
        self.assertEqual(again["error"], "api_rate_limited")

    def test_guarded_call_passes_through(self):
        lim = nxt.CallLimiter()
        res = nxt.guarded_call(stub_call(), "/y", {}, lim, now=NOW_TS)
        self.assertIn("Output_0", res)

    def test_guarded_call_surfaces_exception(self):
        def boom(endpoint, payload):
            raise TimeoutError("timeout")
        r = nxt.guarded_call(boom, "/z", {}, nxt.CallLimiter(), now=NOW_TS)
        self.assertTrue(r.get("exception"))
        self.assertIn("TimeoutError", r["error"])

    def test_invalid_config(self):
        with self.assertRaises(ValueError):
            nxt.CallLimiter(max_calls_per_sec=0)
        with self.assertRaises(ValueError):
            nxt.CallLimiter(safety=1.5)


class DecimalTickTest(unittest.TestCase):
    """Decimal 기반 호가 정렬(부동소수점 오차 없음)."""

    def test_modes(self):
        self.assertEqual(nxt.round_to_krx_tick(60_150, "floor"), 60_100)
        self.assertEqual(nxt.round_to_krx_tick(60_150, "nearest"), 60_200)
        self.assertEqual(nxt.round_to_krx_tick(60_150, "ceil"), 60_200)

    def test_float_artifact_floor(self):
        self.assertEqual(nxt.floor_to_krx_tick(59_819.99999999999), 59_800)
        self.assertEqual(nxt.floor_to_krx_tick(5_004.999999999999), 5_000)
        self.assertEqual(nxt.floor_to_krx_tick("10019.999999999998"), 10_010)

    def test_invalid_mode_and_values(self):
        with self.assertRaises(ValueError):
            nxt.round_to_krx_tick(10_000, "down")
        self.assertEqual(nxt.round_to_krx_tick(0), 0)
        self.assertEqual(nxt.round_to_krx_tick(float("nan")), 0)
        self.assertEqual(nxt.round_to_krx_tick(-100), 0)

    def test_limit_price_uses_decimal_tick(self):
        # 매도1 10,020 · 매수1 10,000(10원 단위) → 10,020 그대로
        q = make_quote(last=10_010.0, high=10_200.0, bid1=10_000.0, ask1=10_020.0,
                       regular_close=9_900.0, session_open=10_000.0,
                       bid_qty=(200.0, 100.0, 100.0, 50.0, 50.0))
        self.assertEqual(nxt.compute_limit_price(q), 10_020)
        self.assertEqual(nxt.compute_stop_loss_limit_price(q), 9_970)   # 10,000×0.997=9,970


class EtfEtnTest(unittest.TestCase):
    """ETF/ETN은 장외 진입에서 제외(부이 보완)."""

    def test_flag_true_excluded(self):
        d = nxt.evaluate_entry(make_quote(is_etf_or_etn=True, name="KODEX 200"), NOW)
        self.assertFalse(d.ok)
        self.assertEqual(d.reason, nxt.REJECT_PRODUCT)
        self.assertIn("ETF/ETN", d.detail)

    def test_name_keyword_detected(self):
        self.assertTrue(nxt.is_etf_or_etn(name="TIGER 2차전지TOP10"))
        self.assertTrue(nxt.is_etf_or_etn(name="신한 레버리지 ETN"))
        self.assertFalse(nxt.is_etf_or_etn(name="삼성전자"))

    def test_unknown_classification_fails_closed(self):
        d = nxt.evaluate_entry(make_quote(is_etf_or_etn=None, name=""), NOW)
        self.assertFalse(d.ok)
        self.assertEqual(d.reason, nxt.REJECT_PRODUCT)
        self.assertIn("미확인", d.detail)

    def test_flag_false_passes(self):
        q = make_quote(is_etf_or_etn=False, name="삼성전자")
        self.assertTrue(nxt.evaluate_entry(q, NOW).ok)


class OrderChurnGuardTest(unittest.TestCase):
    """9번: 시세조종·시장질서 교란 방지(주문·취소 반복 제한)."""

    def test_cooldown_after_max_events_exceeded(self):
        g = nxt.OrderChurnGuard()
        for i in range(nxt.MAX_CHURN_EVENTS_PER_STOCK):
            r = g.record("005930", NOW_TS + i)
            self.assertFalse(r["blocked"], f"{i + 1}회째에 쿨다운")
        self.assertFalse(g.check("005930", NOW_TS + 6)["blocked"], "5회까지는 허용해야 함")
        r = g.record("005930", NOW_TS + 7)          # 6회째
        self.assertTrue(r["blocked"])
        self.assertIn("쿨다운", r["reason"])
        chk = g.check("005930", NOW_TS + 10)
        self.assertTrue(chk["blocked"])
        self.assertGreater(chk["retry_after_sec"], 0)

    def test_cooldown_expires(self):
        g = nxt.OrderChurnGuard()
        for i in range(nxt.MAX_CHURN_EVENTS_PER_STOCK + 1):
            g.record("005930", NOW_TS + i)
        self.assertTrue(g.check("005930", NOW_TS + 60)["blocked"])
        self.assertFalse(g.check("005930", NOW_TS + nxt.CHURN_COOLDOWN_SEC + 10)["blocked"])

    def test_old_events_pruned(self):
        g = nxt.OrderChurnGuard()
        for i in range(5):
            g.record("005930", NOW_TS - nxt.CHURN_WINDOW_SEC - 100 + i)
        self.assertEqual(g.events_in_window("005930", NOW_TS), 0)
        self.assertFalse(g.check("005930", NOW_TS)["blocked"])

    def test_per_stock_isolation(self):
        g = nxt.OrderChurnGuard()
        for i in range(nxt.MAX_CHURN_EVENTS_PER_STOCK + 1):
            g.record("005930", NOW_TS + i)
        self.assertTrue(g.check("005930", NOW_TS + 10)["blocked"])
        self.assertFalse(g.check("000660", NOW_TS + 10)["blocked"])

    def test_entry_rejected_in_cooldown(self):
        g = nxt.OrderChurnGuard()
        for i in range(nxt.MAX_CHURN_EVENTS_PER_STOCK + 1):
            g.record("005930", NOW_TS + i)
        d = nxt.evaluate_entry(make_quote(), NOW, churn_guard=g)
        self.assertFalse(d.ok)
        self.assertEqual(d.reason, nxt.REJECT_CHURN)
        self.assertIn("쿨다운", d.detail)

    def test_invalid_config(self):
        with self.assertRaises(ValueError):
            nxt.OrderChurnGuard(max_events=0)
        with self.assertRaises(ValueError):
            nxt.OrderChurnGuard(window_sec=0)


class IndependenceTest(unittest.TestCase):
    """실전 봇과 완전히 분리돼 있는지(경계 준수)."""

    def test_no_production_import(self):
        path = os.path.abspath(nxt.__file__)
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("import nh_auto_scanner_trader", src)
        self.assertNotIn("from nh_auto_scanner_trader", src)
        self.assertNotIn("from nhplug", src)
        self.assertNotIn("import nhplug", src)
        self.assertNotIn("bot_state_nh", src)

    def test_dry_run_default_true(self):
        self.assertTrue(nxt.DRY_RUN, "기본이 실거래면 안 된다")

    def test_no_market_order_helper(self):
        # 장외 모듈은 시장가 주문을 만들 수단을 제공하지 않는다
        self.assertFalse(hasattr(nxt, "build_market_order_payload"))

    def test_constants_match_brief(self):
        self.assertEqual(nxt.MAX_BUDGET_PER_TRADE, 125_000)
        self.assertEqual(nxt.MAX_CONCURRENT_POSITIONS, 2)
        self.assertEqual(nxt.SPREAD_MAX_PCT, 0.20)
        self.assertEqual(nxt.SELL_WALL_RATIO, 2.5)
        self.assertEqual(nxt.MAX_TRADE_GAP_SEC, 120)
        self.assertEqual(nxt.MAX_QUOTE_AGE_SEC, 5.0)
        self.assertEqual(nxt.MIN_SESSION_TURNOVER_KRW, 1_000_000_000)
        self.assertEqual(nxt.MAX_ORDER_TO_DEPTH_RATIO, 0.25)
        self.assertEqual(nxt.CHURN_WINDOW_SEC, 600)
        self.assertEqual(nxt.CHURN_COOLDOWN_SEC, 1_800)
        self.assertEqual(nxt.NH_MAX_CALLS_PER_SEC, 4)
        self.assertTrue(nxt.REQUIRE_PRODUCT_CLASSIFICATION)
        self.assertTrue(60 <= nxt.CANCEL_UNFILLED_SEC <= 120)


class EnvFlagStrictTest(unittest.TestCase):
    """부이#395 1번: 오타(`ture` 등)로 실거래가 열리지 않는 엄격 판정."""

    def _flag(self, value, default=False):
        with mock.patch.dict(os.environ, {"NXT_TEST_FLAG": value}):
            return nxt._env_flag("NXT_TEST_FLAG", default)

    def test_only_exact_true_opens_switch(self):
        for value in ("1", "true", "TRUE", "yes", "on", " on "):
            self.assertTrue(self._flag(value), value)
        for value in ("", " ", "ture", "tru", "onn", "yess", "2", "0.0"):
            self.assertFalse(self._flag(value), value)

    def test_explicit_false_values(self):
        for value in ("0", "false", "No", "OFF"):
            self.assertFalse(self._flag(value, default=True), value)

    def test_unset_uses_default(self):
        self.assertFalse(nxt._env_flag("NXT_TEST_FLAG_NOT_SET_395", False))
        self.assertTrue(nxt._env_flag("NXT_TEST_FLAG_NOT_SET_395", True))

    def test_dry_run_typo_keeps_dry(self):
        for value in ("flase", "fales", "nope", ""):
            with mock.patch.dict(os.environ, {"NXT_TEST_DRY": value}):
                self.assertTrue(nxt._env_dry_run("NXT_TEST_DRY", True), value)
        for value in ("false", "0", "no", "off"):
            with mock.patch.dict(os.environ, {"NXT_TEST_DRY": value}):
                self.assertFalse(nxt._env_dry_run("NXT_TEST_DRY", True), value)

    def test_live_switch_default_off(self):
        self.assertFalse(nxt.LIVE_ORDERS_ENABLED, "기본 실주문 잠금이 꺼져 있으면 안 된다")


class CalendarFailClosedTest(unittest.TestCase):
    """부이#395 3번: 휴장일 달력 미연동 시 진입 차단(fail-closed)."""

    def test_entry_blocked_when_calendar_missing(self):
        d = nxt.evaluate_entry(make_quote(), NOW, holidays=set(), early_close={},
                               allow_unverified_calendar=False)
        self.assertFalse(d.ok)
        self.assertEqual(d.reason, nxt.REJECT_CALENDAR)
        self.assertIn("달력", d.detail)

    def test_entry_allowed_with_loaded_calendar(self):
        d = nxt.evaluate_entry(make_quote(), NOW, holidays=HOLIDAYS_2026, early_close={},
                               allow_unverified_calendar=False)
        self.assertTrue(d.ok, d.detail)

    def test_explicit_allow_only_for_dry_run(self):
        d = nxt.evaluate_entry(make_quote(), NOW, holidays=set(),
                               allow_unverified_calendar=True)
        self.assertTrue(d.ok, d.detail)

    def test_module_default_is_fail_closed(self):
        # 환경변수가 없는 순수 상태에서 모듈 기본값을 확인한다(테스트 파일이 허용으로 띄워 놓았으므로 별도 프로세스).
        import subprocess
        env = {k: v for k, v in os.environ.items()
               if k not in ("NXT_ALLOW_UNVERIFIED_CALENDAR", "NXT_DRY_RUN",
                            "NXT_LIVE_ORDERS_ENABLED")}
        code = ("import nh_nxt_afterhours as m; "
                "print(m.ALLOW_UNVERIFIED_CALENDAR, m.DRY_RUN, m.LIVE_ORDERS_ENABLED)")
        out = subprocess.run([sys.executable, "-c", code],
                             cwd=os.path.dirname(os.path.abspath(nxt.__file__)),
                             env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["False", "True", "False"])


class LateFlattenTest(unittest.TestCase):
    """부이#395 2번: 침산 창을 놓친 뒤에도 침묵하지 않는다."""

    HOLDINGS = {
        "005930": {"qty": 2, "avg_price": 60_000.0, "last": 61_000.0},
        "000660": {"qty": 1, "avg_price": 60_000.0, "last": 59_000.0},
    }

    def test_after_close_plans_force_exit(self):
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(20, 1))
        self.assertTrue(r["overdue"])
        types = [(a["type"], a["code"]) for a in r["actions"]]
        self.assertEqual(types, [("force_exit", "005930"), ("force_exit", "000660")])
        self.assertTrue(r["escalate"])
        self.assertEqual(r["remaining_qty"], 3)
        self.assertIn("놓침", r["note"])
        self.assertTrue(all(a["overdue"] for a in r["actions"]))

    def test_after_premarket_close_plans_force_exit(self):
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(8, 55))
        self.assertTrue(r["overdue"])
        self.assertEqual({a["type"] for a in r["actions"]}, {"force_exit"})

    def test_weekend_plans_force_exit(self):
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(12, 0, day=5))     # 2026-12-05 토
        self.assertTrue(r["overdue"])
        self.assertIn("주말", r["note"])

    def test_unknown_price_still_reports_overdue(self):
        r = nxt.plan_session_flatten({"005930": {"qty": 2, "avg_price": 60_000.0, "last": None}},
                                     dt(20, 1))
        self.assertEqual(r["actions"][0]["type"], "manual")
        self.assertTrue(r["actions"][0]["overdue"])

    def test_swing_policy_may_hold_after_window(self):
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(20, 1),
                                     policy=nxt.OVERNIGHT_POLICY_SWING)
        by_code = {a["code"]: a for a in r["actions"]}
        self.assertEqual(by_code["005930"]["type"], "hold")
        self.assertEqual(by_code["000660"]["type"], "force_exit")

    def test_pending_buy_cancelled_even_when_overdue(self):
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(20, 1), pending_buy_codes={"005930"})
        self.assertEqual(r["actions"][0]["type"], "cancel")
        self.assertEqual(r["actions"][1]["type"], "force_exit")

    def test_no_holdings_no_escalation(self):
        r = nxt.plan_session_flatten({}, dt(20, 1))
        self.assertEqual(r["actions"], [])
        self.assertNotIn("escalate", r)

    def test_no_entry_window_is_not_overdue(self):
        # 19:40\~19:45는 아직 청산 전 — '놓침'으로 보지 않는다
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(19, 42))
        self.assertFalse(r["overdue"])
        self.assertIn("청산 구간 아님", r["note"])

    def test_exit_unknown_pnl_still_flattens_after_close(self):
        d = nxt.evaluate_exit(None, dt(20, 1))
        self.assertEqual(d["action"], "exit")
        self.assertEqual(d["reason"], "session_end")
        self.assertTrue(d["pnl_unknown"])
        self.assertTrue(d["overdue"])

    def test_exit_unknown_pnl_still_flattens_in_window(self):
        d = nxt.evaluate_exit(None, dt(19, 46))
        self.assertEqual(d["action"], "exit")
        self.assertEqual(d["reason"], "session_end")

    def test_flatten_watch_stays_until_2000(self):
        """2026-12-02 챗GPT 지적: 19:50~20:00에도 청산 감시가 살아 있어야 한다(놓친 것이 아님)."""
        r = nxt.plan_session_flatten(self.HOLDINGS, dt(19, 51))
        self.assertFalse(r["overdue"], f"실제 종료(20:00) 전인데 청산 창을 놓친 것으로 처리: {r}")
        self.assertEqual({a["type"] for a in r["actions"]}, {"sell"},
                         f"19:51에는 청산 매도 계획이어야 함: {r['actions']}")
        d = nxt.evaluate_exit(0.3, dt(19, 55))
        self.assertEqual(d["action"], "exit")
        self.assertEqual(d["reason"], "session_end")
        self.assertFalse(d.get("overdue"))
        # 신규 진입은 19:40부터 계속 막힌다
        self.assertEqual(nxt.evaluate_entry(make_quote(), dt(19, 41)).reason, nxt.REJECT_SESSION)
        # 20:00 이후는 '놓침(force_exit)'
        late = nxt.plan_session_flatten(self.HOLDINGS, dt(20, 0))
        self.assertTrue(late["overdue"])
        self.assertEqual({a["type"] for a in late["actions"]}, {"force_exit"})

    def test_exit_unknown_pnl_holds_in_entry_window(self):
        d = nxt.evaluate_exit(None, NOW)
        self.assertEqual(d["action"], "hold")
        self.assertEqual(d["reason"], "pnl_unknown")

    def test_exit_profit_position_still_flattens_after_close(self):
        d = nxt.evaluate_exit(0.3, dt(20, 1))
        self.assertEqual(d["reason"], "session_end")
        self.assertTrue(d["overdue"])

    def test_stop_loss_wins_over_session_end(self):
        d = nxt.evaluate_exit(-1.5, dt(20, 1))
        self.assertEqual(d["reason"], "stop_loss")


if __name__ == "__main__":
    unittest.main(verbosity=2)
