"""미장(미국주식) 봇 독립 모듈 단위 테스트.

실행: python3 -m unittest trading_bot/test_nh_us_auto_trader.py
- 외부 네트워크·계좌·파일을 건드리지 않는다(표준 라이브러리만 사용하는 모듈).
- 실전 봇(`nh_auto_scanner_trader.py`)·NXT 모듈(`nh_nxt_afterhours.py`)은 import하지 않는다.
"""

import os
import sys
import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import trading_bot.nh_us_auto_trader as us
except ImportError:      # 저장소 루트에서 직접 실행하는 경우
    import nh_us_auto_trader as us

ET = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")


def et(y, m, d, hh=0, mm=0, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=ET)


def make_quote(**over):
    """진입 판정을 통과하는 기본 시세(AAPL $20, 스프레드 0.1%, 눌림 -1.5%)."""
    base = dict(
        ticker="AAPL", last=20.0, bid1=19.99, ask1=20.01, high=20.3, low=19.5,
        prev_close=19.4, change_pct=3.09, volume=1_000_000, dollar_volume=5_000_000,
        fetched_ts=1000.0, exchange="NAS",
    )
    base.update(over)
    return us.Quote(**base)


# =========================================================================
# 1. 미국 장 시간·서머타임·휴장일
# =========================================================================


class TestUSSession(unittest.TestCase):
    def test_winter_preopen_before_0930(self):
        s = us.classify_session(et(2026, 12, 2, 9, 29, 59))
        self.assertEqual(s.phase, us.PHASE_PREOPEN)
        self.assertFalse(s.entry_allowed)

    def test_opening_wait_from_0930_to_0935(self):
        for hh, mm, ss in ((9, 30, 0), (9, 32, 0), (9, 34, 59)):
            s = us.classify_session(et(2026, 12, 2, hh, mm, ss))
            self.assertEqual(s.phase, us.PHASE_OPENING_WAIT, f"{hh}:{mm}:{ss}")
            self.assertFalse(s.entry_allowed)

    def test_entry_window_bounds(self):
        self.assertEqual(us.classify_session(et(2026, 12, 2, 9, 35, 0)).phase, us.PHASE_ENTRY)
        self.assertEqual(us.classify_session(et(2026, 12, 2, 12, 0, 0)).phase, us.PHASE_ENTRY)
        self.assertEqual(us.classify_session(et(2026, 12, 2, 15, 44, 59)).phase, us.PHASE_ENTRY)

    def test_flatten_window_1545_to_1555(self):
        s = us.classify_session(et(2026, 12, 2, 15, 45, 0))
        self.assertEqual(s.phase, us.PHASE_FLATTEN)
        self.assertFalse(s.entry_allowed)
        self.assertTrue(s.flatten_allowed)
        self.assertEqual(us.classify_session(et(2026, 12, 2, 15, 54, 59)).phase, us.PHASE_FLATTEN)

    def test_close_only_then_afterhours(self):
        s = us.classify_session(et(2026, 12, 2, 15, 55, 0))
        self.assertEqual(s.phase, us.PHASE_CLOSE_ONLY)
        self.assertTrue(s.flatten_allowed)
        a = us.classify_session(et(2026, 12, 2, 16, 0, 0))
        self.assertEqual(a.phase, us.PHASE_AFTERHOURS)
        self.assertEqual(a.session, us.SESSION_AFTERHOURS)
        self.assertTrue(a.limit_only)
        self.assertFalse(a.entry_allowed)
        self.assertEqual(us.classify_session(et(2026, 12, 2, 20, 0, 0)).phase, us.PHASE_CLOSED)

    def test_weekend_closed(self):
        s = us.classify_session(et(2026, 12, 5, 12, 0))     # 토요일
        self.assertEqual(s.phase, us.PHASE_CLOSED)
        self.assertIn("주말", s.reason)

    def test_holidays_closed(self):
        for d in ((2026, 12, 25), (2026, 7, 3), (2026, 1, 19), (2026, 4, 3)):
            s = us.classify_session(et(*d, 10, 0))
            self.assertEqual(s.phase, us.PHASE_CLOSED, d)
            self.assertIn("휴장", s.reason)

    def test_early_close_moves_windows(self):
        # 2026-11-27(추수감사절 다음 날) 13:00 ET 조기폐장
        self.assertEqual(us.classify_session(et(2026, 11, 27, 12, 44, 0)).phase, us.PHASE_ENTRY)
        s = us.classify_session(et(2026, 11, 27, 12, 45, 0))
        self.assertEqual(s.phase, us.PHASE_FLATTEN)
        self.assertTrue(s.is_half_day)
        self.assertEqual(us.classify_session(et(2026, 11, 27, 12, 55, 0)).phase, us.PHASE_CLOSE_ONLY)
        self.assertEqual(us.classify_session(et(2026, 11, 27, 13, 0, 0)).phase, us.PHASE_AFTERHOURS)
        self.assertEqual(us.classify_session(et(2026, 11, 27, 17, 0, 0)).phase, us.PHASE_CLOSED)

    def test_early_close_christmas_eve_2026(self):
        self.assertEqual(us.classify_session(et(2026, 12, 24, 12, 44, 0)).phase, us.PHASE_ENTRY)
        self.assertEqual(us.classify_session(et(2026, 12, 24, 12, 45, 0)).phase, us.PHASE_FLATTEN)
        self.assertEqual(us.classify_session(et(2026, 12, 24, 13, 0, 0)).phase, us.PHASE_AFTERHOURS)
        self.assertEqual(us.classify_session(et(2026, 12, 24, 17, 0, 0)).phase, us.PHASE_CLOSED)

    def test_kst_bounds_winter(self):
        open_kst, close_kst = us.session_kst_bounds(date(2026, 12, 2))
        self.assertEqual(open_kst.strftime("%Y-%m-%d %H:%M %z"), "2026-12-02 23:30 +0900")
        self.assertEqual(close_kst.strftime("%Y-%m-%d %H:%M %z"), "2026-12-03 06:00 +0900")

    def test_kst_bounds_summer_dst(self):
        open_kst, close_kst = us.session_kst_bounds(date(2026, 7, 15))
        self.assertEqual(open_kst.strftime("%Y-%m-%d %H:%M %z"), "2026-07-15 22:30 +0900")
        self.assertEqual(close_kst.strftime("%Y-%m-%d %H:%M %z"), "2026-07-16 05:00 +0900")

    def test_dst_switch_automatic(self):
        before, _ = us.session_kst_bounds(date(2026, 10, 30))    # EDT
        after, _ = us.session_kst_bounds(date(2026, 11, 2))      # EST
        self.assertEqual(before.hour, 22)
        self.assertEqual(before.minute, 30)
        self.assertEqual(after.hour, 23)
        self.assertEqual(after.minute, 30)

    def test_naive_datetime_treated_as_et(self):
        s = us.classify_session(datetime(2026, 12, 2, 9, 35))
        self.assertEqual(s.phase, us.PHASE_ENTRY)
        self.assertEqual(s.now_et.utcoffset().total_seconds(), -5 * 3600)

    def test_extra_holiday_override(self):
        d = date(2026, 12, 3)
        self.assertEqual(us.classify_session(et(2026, 12, 3, 10, 0)).phase, us.PHASE_ENTRY)
        s = us.classify_session(et(2026, 12, 3, 10, 0), extra_holidays={d})
        self.assertEqual(s.phase, us.PHASE_CLOSED)

    def test_extra_half_day_override(self):
        d = date(2026, 12, 3)
        s = us.classify_session(et(2026, 12, 3, 12, 50), extra_half_days={d})
        self.assertEqual(s.phase, us.PHASE_FLATTEN)
        self.assertTrue(s.is_half_day)

    def test_holiday_calendar_2026_matches_nyse(self):
        expected = {
            date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
            date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
            date(2026, 11, 26), date(2026, 12, 25),
        }
        self.assertEqual(us.us_market_holidays(2026), expected)
        self.assertEqual(len(us.us_market_holidays(2026)), 10)

    def test_holiday_calendar_2027_observed_rules(self):
        h = us.us_market_holidays(2027)
        self.assertIn(date(2027, 6, 18), h)      # Juneteenth(6/19 토) → 6/18
        self.assertIn(date(2027, 7, 5), h)       # Independence(7/4 일) → 7/5
        self.assertIn(date(2027, 12, 24), h)     # Christmas(12/25 토) → 12/24
        self.assertIn(date(2027, 3, 26), h)      # Good Friday
        self.assertNotIn(date(2027, 6, 19), h)
        self.assertNotIn(date(2027, 12, 31), h)

    def test_new_year_saturday_not_observed_2028(self):
        self.assertNotIn(date(2028, 1, 1), us.us_market_holidays(2028))
        self.assertNotIn(date(2027, 12, 31), us.us_market_holidays(2027))

    def test_early_close_calendar(self):
        self.assertEqual(us.us_early_close_dates(2026), {date(2026, 11, 27), date(2026, 12, 24)})
        self.assertEqual(us.us_early_close_dates(2027), {date(2027, 11, 26)})
        self.assertIn(date(2028, 7, 3), us.us_early_close_dates(2028))

    def test_market_close_et(self):
        self.assertEqual(us.market_close_et(date(2026, 12, 2)), us.REGULAR_CLOSE_ET)
        self.assertEqual(us.market_close_et(date(2026, 11, 27)), us.EARLY_CLOSE_ET)

    def test_describe_session_contains_both_timezones(self):
        text = us.describe_session(et(2026, 12, 2, 10, 0))
        self.assertIn("ET", text)
        self.assertIn("KST", text)
        self.assertIn("진입", text)

    def test_describe_plan_mentions_market_order_ban(self):
        text = us.describe_plan(et(2026, 12, 2, 10, 0))
        self.assertIn("23:30", text)
        self.assertIn("06:00", text)
        self.assertIn("시장가 금지", text)


# =========================================================================
# 2. 달러 호가 단위·스프레드
# =========================================================================


class TestTickAndSpread(unittest.TestCase):
    def test_tick_size_rules(self):
        self.assertEqual(us.us_tick_size(100), Decimal("0.01"))
        self.assertEqual(us.us_tick_size(1), Decimal("0.01"))
        self.assertEqual(us.us_tick_size(0.99), Decimal("0.0001"))
        self.assertEqual(us.us_tick_size("2.5"), Decimal("0.01"))

    def test_align_price_down(self):
        self.assertEqual(us.align_price_down(12.349), Decimal("12.34"))
        self.assertEqual(us.align_price_down(100), Decimal("100.00"))
        self.assertEqual(us.align_price_down(0.12345), Decimal("0.1234"))
        self.assertEqual(us.align_price_down("20.019"), Decimal("20.01"))

    def test_align_rejects_invalid(self):
        for bad in (None, 0, -1, float("nan"), float("inf"), "abc", ""):
            self.assertIsNone(us.align_price_down(bad), repr(bad))

    def test_is_aligned_price(self):
        self.assertTrue(us.is_aligned_price(12.34))
        self.assertFalse(us.is_aligned_price(12.345))
        self.assertFalse(us.is_aligned_price(0))
        self.assertFalse(us.is_aligned_price("NaN"))

    def test_compute_limit_price_caps_at_ask_and_chase(self):
        self.assertEqual(us.compute_limit_price(100.00, 100.10), Decimal("100.10"))
        # 매도1호가가 멀면 매수1호가 +0.15%까지만
        self.assertEqual(us.compute_limit_price(100.00, 101.00), Decimal("100.15"))

    def test_compute_limit_price_fail_closed(self):
        self.assertIsNone(us.compute_limit_price(101.0, 100.0))   # 교차
        self.assertIsNone(us.compute_limit_price(0, 100.0))
        self.assertIsNone(us.compute_limit_price(100.0, float("nan")))
        self.assertIsNone(us.compute_limit_price(100.0, 100.1, chase_pct=-1))

    def test_spread_pct(self):
        self.assertAlmostEqual(us.spread_pct(100.02, 100.10), 0.07995, places=4)
        self.assertIsNone(us.spread_pct(101, 100))       # 역전
        self.assertIsNone(us.spread_pct(0, 100))
        self.assertIsNone(us.spread_pct(None, 100))
        self.assertIsNone(us.spread_pct(float("inf"), 100))


# =========================================================================
# 3. 시세 파싱·신선도
# =========================================================================


class TestQuoteParsing(unittest.TestCase):
    def test_parse_valid(self):
        q = us.parse_us_quote(
            {"stck_prpr": "123.45", "bidp1": "123.40", "askp1": "123.50",
             "stck_hgpr": "125.0", "stck_prdy_clpr": "120.0", "acml_vol": "1000"},
            "aapl", exchange="NASDAQ", fetched_ts=1000.0)
        self.assertIsNotNone(q)
        self.assertEqual(q.ticker, "AAPL")
        self.assertEqual(q.exchange, "NAS")
        self.assertAlmostEqual(q.last, 123.45)
        self.assertAlmostEqual(q.change_pct, 2.875, places=3)
        self.assertAlmostEqual(q.spread_pct(), 0.08097, places=4)

    def test_parse_overseas_candidate_fields(self):
        q = us.parse_us_quote(
            {"ovrs_now_pric1": "55.5", "ovrs_bidp1": "55.4", "ovrs_askp1": "55.6",
             "ovrs_hgpr": "56.0", "ovrs_prdy_clpr": "54.0"},
            "MSFT", exchange="NYS", fetched_ts=1.0)
        self.assertIsNotNone(q)
        self.assertAlmostEqual(q.last, 55.5)
        self.assertAlmostEqual(q.high, 56.0)

    def test_parse_rejects_bad_last_or_ticker(self):
        self.assertIsNone(us.parse_us_quote({"bidp1": "1", "askp1": "1.1"}, "AAPL"))
        self.assertIsNone(us.parse_us_quote({"stck_prpr": "0", "bidp1": "1"}, "AAPL"))
        self.assertIsNone(us.parse_us_quote({"stck_prpr": "10"}, "AAPL US"))
        self.assertIsNone(us.parse_us_quote({"stck_prpr": "10"}, ""))
        self.assertIsNone(us.parse_us_quote("not a dict", "AAPL"))

    def test_parse_missing_ask_is_none(self):
        q = us.parse_us_quote({"stck_prpr": "10", "bidp1": "9.99"}, "AAPL", fetched_ts=1.0)
        self.assertIsNotNone(q)
        self.assertIsNone(q.ask1)
        self.assertIsNone(q.spread_pct())

    def test_parse_nan_bid_is_none(self):
        q = us.parse_us_quote({"stck_prpr": "10", "bidp1": "NaN", "askp1": "10.01"}, "AAPL",
                              fetched_ts=1.0)
        self.assertIsNone(q.bid1)

    def test_freshness(self):
        q = make_quote(fetched_ts=1000.0)
        self.assertTrue(q.is_fresh(1004.9))
        self.assertFalse(q.is_fresh(1005.1))
        self.assertFalse(make_quote(fetched_ts=None).is_fresh(1000.0))
        self.assertFalse(q.is_fresh(1000.0, max_age_sec=0))

    def test_dollar_volume_krw_field_not_misused(self):
        # 국장 acml_tr_pbmn은 '백만원' 단위 — 달러 거래대금으로 쓰면 100만 배 오차가 난다.
        q = us.parse_us_quote({"stck_prpr": "10", "bidp1": "9.99", "askp1": "10.01",
                               "acml_tr_pbmn": "50000"}, "AAPL", fetched_ts=1.0)
        self.assertIsNone(q.dollar_volume)

    def test_dollar_volume_explicit_usd_field(self):
        q = us.parse_us_quote({"stck_prpr": "10", "bidp1": "9.99", "askp1": "10.01",
                               "dollar_volume": "2500000"}, "AAPL", fetched_ts=1.0)
        self.assertEqual(q.dollar_volume, 2_500_000.0)


# =========================================================================
# 4. 통합증거금 예산·수량
# =========================================================================


class TestBudget(unittest.TestCase):
    def test_budget_from_krw_cash_with_haircut_and_cap(self):
        # 140만원 → 5% 여유 133만원 ÷ 1400 = $950 → 여유 $5 → 상한 $70
        self.assertEqual(us.compute_us_budget(1_400_000, 0, 1400), 70.0)

    def test_budget_cap_argument(self):
        self.assertEqual(us.compute_us_budget(1_400_000, 0, 1400, cap=10), 10.0)

    def test_budget_without_fx_is_zero(self):
        with mock.patch.dict(os.environ, {"NH_US_FX_KRW_PER_USD": ""}, clear=False):
            self.assertEqual(us.compute_us_budget(1_400_000, 0, None), 0.0)

    def test_budget_fx_from_env(self):
        with mock.patch.dict(os.environ, {"NH_US_FX_KRW_PER_USD": "1400"}, clear=False):
            self.assertEqual(us.compute_us_budget(1_400_000, 0), 70.0)

    def test_budget_rejects_bad_fx(self):
        self.assertEqual(us.compute_us_budget(1_000_000, 0, 10), 0.0)
        self.assertEqual(us.compute_us_budget(1_000_000, 0, 100_000), 0.0)
        self.assertEqual(us.compute_us_budget(1_000_000, 0, float("nan")), 0.0)

    def test_budget_rejects_negative_or_invalid_cash(self):
        self.assertEqual(us.compute_us_budget(-1, 10, 1400), 0.0)
        self.assertEqual(us.compute_us_budget(1000, -1, 1400), 0.0)
        self.assertEqual(us.compute_us_budget(1000, float("inf"), 1400), 0.0)

    def test_budget_reserves_minimum_usd(self):
        self.assertEqual(us.compute_us_budget(0, 10, 1400, cap=100), 5.0)
        self.assertEqual(us.compute_us_budget(0, 3, 1400, cap=100), 0.0)

    def test_budget_invalid_haircut(self):
        self.assertEqual(us.compute_us_budget(1_000_000, 0, 1400, haircut_pct=120), 0.0)

    def test_budget_floors_to_cents(self):
        self.assertEqual(us.compute_us_budget(0, 100, 1400, cap=12.345),
                         float(Decimal("12.34")))

    def test_order_qty(self):
        self.assertEqual(us.compute_order_qty(Decimal("20.01"), 70), 3)
        self.assertEqual(us.compute_order_qty(Decimal("20.01"), 20.01), 1)
        self.assertEqual(us.compute_order_qty(Decimal("20.01"), 20.00), 0)
        self.assertEqual(us.compute_order_qty(0, 70), 0)
        self.assertEqual(us.compute_order_qty(Decimal("20"), -1), 0)
        self.assertEqual(us.compute_order_qty("NaN", 70), 0)


# =========================================================================
# 5. 진입 판정
# =========================================================================


class TestEntryDecision(unittest.TestCase):
    NOW = et(2026, 12, 2, 10, 0)
    TS = 1000.0

    def evaluate(self, quote=None, **kw):
        kw.setdefault("now", self.NOW)
        kw.setdefault("now_ts", self.TS)
        return us.evaluate_entry(quote if quote is not None else make_quote(), **kw)

    def test_valid_entry(self):
        d = self.evaluate()
        self.assertTrue(d.ok, d.detail)
        self.assertEqual(d.reason, us.REJECT_OK)
        self.assertEqual(d.limit_price, Decimal("20.01"))
        self.assertEqual(d.qty, 3)
        self.assertAlmostEqual(d.notional_usd, 60.03, places=2)

    def test_outside_session_rejected(self):
        d = us.evaluate_entry(make_quote(), now=et(2026, 12, 2, 9, 32), now_ts=self.TS)
        self.assertFalse(d.ok)
        self.assertEqual(d.reason, us.REJECT_SESSION)
        self.assertEqual(us.REJECT_LABEL[us.REJECT_SESSION], "미장 진입 시간 아님")

    def test_stale_quote_rejected(self):
        d = self.evaluate(make_quote(fetched_ts=990.0))
        self.assertEqual(d.reason, us.REJECT_STALE_QUOTE)

    def test_unknown_quote_time_rejected(self):
        d = self.evaluate(make_quote(fetched_ts=None))
        self.assertEqual(d.reason, us.REJECT_STALE_QUOTE)

    def test_quote_none_rejected(self):
        d = us.evaluate_entry(None, now=self.NOW, now_ts=self.TS)
        self.assertEqual(d.reason, us.REJECT_INVALID_QUOTE)

    def test_one_sided_quote_rejected(self):
        self.assertEqual(self.evaluate(make_quote(ask1=None)).reason, us.REJECT_INVALID_QUOTE)
        self.assertEqual(self.evaluate(make_quote(bid1=0)).reason, us.REJECT_INVALID_QUOTE)

    def test_crossed_quote_rejected(self):
        d = self.evaluate(make_quote(bid1=20.10, ask1=20.00))
        self.assertEqual(d.reason, us.REJECT_INVALID_QUOTE)

    def test_nan_price_rejected(self):
        self.assertEqual(self.evaluate(make_quote(last=float("nan"))).reason,
                         us.REJECT_INVALID_QUOTE)

    def test_wide_spread_rejected(self):
        d = self.evaluate(make_quote(bid1=20.00, ask1=20.06))
        self.assertEqual(d.reason, us.REJECT_SPREAD)

    def test_spread_exactly_limit_passes(self):
        q = make_quote(last=100.0, bid1=99.875, ask1=100.125, high=101.5, change_pct=3.0)
        d = self.evaluate(q, budget_usd=200)
        self.assertTrue(d.ok, d.detail)
        self.assertEqual(d.reason, us.REJECT_OK)

    def test_min_price_rejected(self):
        d = self.evaluate(make_quote(last=2.99, bid1=2.98, ask1=3.00, high=3.2))
        self.assertEqual(d.reason, us.REJECT_PRICE)

    def test_overheated_rejected(self):
        d = self.evaluate(make_quote(last=23.0, bid1=22.99, ask1=23.01, high=23.5,
                                     change_pct=13.0))
        self.assertEqual(d.reason, us.REJECT_OVERHEAT)

    def test_no_momentum_rejected(self):
        d = self.evaluate(make_quote(change_pct=0.5))
        self.assertEqual(d.reason, us.REJECT_OVERHEAT)

    def test_missing_change_rejected(self):
        q = make_quote(change_pct=None, prev_close=None)
        self.assertEqual(self.evaluate(q).reason, us.REJECT_INVALID_QUOTE)

    def test_at_high_rejected(self):
        d = self.evaluate(make_quote(last=20.3, bid1=20.29, ask1=20.31, high=20.3))
        self.assertEqual(d.reason, us.REJECT_PULLBACK)

    def test_too_deep_pullback_rejected(self):
        d = self.evaluate(make_quote(last=19.0, bid1=18.99, ask1=19.01, high=20.3))
        self.assertEqual(d.reason, us.REJECT_PULLBACK)

    def test_budget_too_small(self):
        q = make_quote(last=100.0, bid1=99.99, ask1=100.01, high=101.5, change_pct=3.0)
        d = self.evaluate(q, budget_usd=70)
        self.assertEqual(d.reason, us.REJECT_BUDGET)

    def test_dollar_volume_gate(self):
        q = make_quote(dollar_volume=500_000)
        self.assertEqual(self.evaluate(q, min_dollar_volume=1_000_000).reason, us.REJECT_VOLUME)
        q2 = make_quote(dollar_volume=None)
        self.assertEqual(self.evaluate(q2, min_dollar_volume=1_000_000).reason, us.REJECT_VOLUME)
        q3 = make_quote(dollar_volume=2_000_000)
        self.assertTrue(self.evaluate(q3, min_dollar_volume=1_000_000).ok)

    def test_max_positions(self):
        d = self.evaluate(open_positions=us.MAX_HOLDINGS)
        self.assertEqual(d.reason, us.REJECT_MAX_POS)

    def test_halted_state_blocks(self):
        # 같은 ET 거래일의 중단 상태는 그대로 차단되어야 한다(일일 초기화는 날짜가 바뀔 때만).
        st = us.RiskState(trade_date=us.trade_date_et(self.NOW))
        st.halt("테스트 중단")
        d = self.evaluate(state=st)
        self.assertEqual(d.reason, us.REJECT_HALT)

    def test_daily_entry_limit(self):
        st = us.RiskState(trade_date=us.trade_date_et(self.NOW))
        st.entries = us.MAX_DAILY_BUYS
        self.assertEqual(self.evaluate(state=st).reason, us.REJECT_HALT)

    def test_quote_failures_block(self):
        st = us.RiskState(trade_date=us.trade_date_et(self.NOW))
        for _ in range(us.MAX_QUOTE_FAILURES):
            st.register_quote_failure()
        self.assertEqual(self.evaluate(state=st).reason, us.REJECT_HALT)

    def test_new_et_day_rolls_state_before_entry(self):
        """전날 halt·진입 횟수가 새 ET 거래일 진입을 막지 않아야 한다(키링 지적 #1)."""
        prev = us.trade_date_et(datetime(2026, 12, 1, 10, 0, tzinfo=ET))
        st = us.RiskState(trade_date=prev, entries=us.MAX_DAILY_BUYS, stop_losses=2)
        st.halt("전날 손절 2회")
        d = self.evaluate(state=st)
        self.assertTrue(d.ok, d.detail)
        self.assertEqual(st.trade_date, us.trade_date_et(self.NOW))
        self.assertFalse(st.halted)
        self.assertEqual(st.entries, 0)
        self.assertEqual(st.stop_losses, 0)

    def test_reject_labels_complete(self):
        for code in (us.REJECT_SESSION, us.REJECT_HALT, us.REJECT_MAX_POS,
                     us.REJECT_INVALID_QUOTE, us.REJECT_STALE_QUOTE, us.REJECT_PRICE,
                     us.REJECT_OVERHEAT, us.REJECT_PULLBACK, us.REJECT_VOLUME,
                     us.REJECT_SPREAD, us.REJECT_BUDGET):
            self.assertIn(code, us.REJECT_LABEL)


# =========================================================================
# 6. 리스크 상태·지수 킬스위치
# =========================================================================


class TestRiskState(unittest.TestCase):
    def test_et_trade_date_across_kst_midnight(self):
        st = us.RiskState(trade_date="2026-12-02", entries=3)
        # 2026-12-03 00:30 KST = 2026-12-02 10:30 ET → 같은 미장 거래일
        self.assertFalse(st.roll_day(datetime(2026, 12, 3, 0, 30, tzinfo=KST)))
        self.assertEqual(st.entries, 3)
        # 2026-12-03 10:00 ET → 새 거래일
        self.assertTrue(st.roll_day(datetime(2026, 12, 3, 10, 0, tzinfo=ET)))
        self.assertEqual(st.entries, 0)

    def test_two_stop_losses_halt(self):
        st = us.RiskState()
        r1 = st.register_exit(-2.3, -6.0)
        self.assertTrue(r1["stop_loss"])
        self.assertFalse(r1["halted"])
        r2 = st.register_exit(-2.4, -5.0)
        self.assertTrue(r2["halted"])
        self.assertIn("손절 2회", r2["reason"])

    def test_pnl_above_threshold_not_counted(self):
        st = us.RiskState()
        r = st.register_exit(-2.0, -5.0)     # 기본 손절 -2.2%
        self.assertFalse(r["stop_loss"])
        self.assertFalse(r["halted"])

    def test_custom_stop_threshold_used(self):
        st = us.RiskState()
        r = st.register_exit(-2.1, -5.0, stop_loss_pct=-2.0)
        self.assertTrue(r["stop_loss"])

    def test_daily_loss_limit_halts(self):
        st = us.RiskState()
        r = st.register_exit(1.0, us.MAX_DAILY_LOSS_USD)
        self.assertFalse(r["stop_loss"])
        self.assertTrue(r["halted"])
        self.assertIn("누적 손실", r["reason"])

    def test_new_day_resets_halt(self):
        st = us.RiskState(trade_date=us.trade_date_et(datetime(2026, 12, 2, 10, 0, tzinfo=ET)))
        st.halt("중단")
        st.register_exit(-2.5, -5.0)
        self.assertTrue(st.roll_day(datetime(2026, 12, 3, 10, 0, tzinfo=ET)))
        self.assertFalse(st.halted)
        self.assertEqual(st.stop_losses, 0)

    def test_quote_failure_counter(self):
        st = us.RiskState()
        for i in range(us.MAX_QUOTE_FAILURES - 1):
            st.register_quote_failure()
        self.assertFalse(st.halted)
        st.register_quote_failure()
        self.assertTrue(st.halted)
        st.register_quote_success()
        self.assertEqual(st.quote_failures, 0)

    def test_can_open_limits(self):
        st = us.RiskState()
        self.assertEqual(st.can_open(0), (True, us.REJECT_OK))
        self.assertEqual(st.can_open(us.MAX_HOLDINGS)[1], us.REJECT_MAX_POS)
        st.entries = us.MAX_DAILY_BUYS
        self.assertEqual(st.can_open(0)[1], us.REJECT_HALT)

    def test_index_crash(self):
        r = us.evaluate_index_crash({"SPY": -1.0, "QQQ": -2.1})
        self.assertTrue(r["halted"])
        self.assertEqual(r["symbol"], "QQQ")
        self.assertFalse(us.evaluate_index_crash({"SPY": -0.5, "QQQ": -1.0})["halted"])

    def test_index_missing_data_fails_closed(self):
        for bad in ({}, None, {"SPY": float("nan")}, {"QQQ": "abc"}, "nope"):
            self.assertTrue(us.evaluate_index_crash(bad)["halted"], repr(bad))

    def test_index_invalid_threshold(self):
        self.assertTrue(us.evaluate_index_crash({"SPY": -3.0}, threshold_pct=0)["halted"])

    def test_normalize_stop_loss_clamps(self):
        self.assertEqual(us.normalize_stop_loss_pct(-3.0), -2.5)
        self.assertEqual(us.normalize_stop_loss_pct(-1.0), -2.0)
        self.assertEqual(us.normalize_stop_loss_pct(None), -2.2)
        self.assertEqual(us.normalize_stop_loss_pct("-2.3"), -2.3)
        self.assertEqual(us.normalize_stop_loss_pct("abc"), -2.2)


# =========================================================================
# 7. ATR·포지션 청산
# =========================================================================


def flat_bars(n=15, h=11.0, l=9.0, c=10.0):
    return [{"high": h, "low": l, "close": c} for _ in range(n)]


class TestAtrAndPosition(unittest.TestCase):
    def test_atr14_constant_bars(self):
        self.assertAlmostEqual(us.compute_atr14(flat_bars(15)), 2.0)

    def test_atr_insufficient_or_invalid(self):
        self.assertIsNone(us.compute_atr14(flat_bars(14)))
        self.assertIsNone(us.compute_atr14([]))
        self.assertIsNone(us.compute_atr14(None))
        bars = flat_bars(15)
        bars[3] = {"high": float("nan"), "low": 9, "close": 10}
        self.assertIsNone(us.compute_atr14(bars))
        self.assertIsNone(us.compute_atr14(flat_bars(15), period=0))

    def test_atr_accepts_tuple_bars(self):
        bars = [(11.0, 9.0, 10.0)] * 15
        self.assertAlmostEqual(us.compute_atr14(bars), 2.0)

    def test_atr_tp1_clamp(self):
        self.assertEqual(us.atr_tp1_pct(0.2, 100), 2.0)     # 0.5%×2.5=1.25 → 하한 2.0
        self.assertEqual(us.atr_tp1_pct(3.0, 100), 5.0)     # 7.5 → 상한 5.0
        self.assertAlmostEqual(us.atr_tp1_pct(1.0, 100), 2.5)
        self.assertEqual(us.atr_tp1_pct(None, 100), us.FIRST_TAKE_PROFIT_PCT)
        self.assertEqual(us.atr_tp1_pct(1.0, 0), us.FIRST_TAKE_PROFIT_PCT)

    def test_trailing_drop(self):
        self.assertEqual(us.trailing_drop_pct(7.0), 2.5)
        self.assertEqual(us.trailing_drop_pct(5.0), 1.5)
        self.assertEqual(us.trailing_drop_pct(None), 1.5)

    def test_position_normalizes_inputs(self):
        p = us.Position("aapl", "4", "100", tp1_pct=999, stop_loss_pct=-9)
        self.assertEqual(p.ticker, "AAPL")
        self.assertEqual(p.qty, 4)
        self.assertEqual(p.tp1_pct, us.FIRST_TAKE_PROFIT_PCT)
        self.assertEqual(p.stop_loss_pct, -2.5)

    def test_stop_loss_default_threshold(self):
        p = us.Position("AAPL", 4, 100.0)
        self.assertEqual(us.evaluate_position(p, 97.8)["reason"], "stop_loss")
        self.assertEqual(us.evaluate_position(us.Position("AAPL", 4, 100.0), 97.9)["action"], "hold")

    def test_stop_loss_wider_setting(self):
        p = us.Position("AAPL", 4, 100.0, stop_loss_pct=-2.5)
        self.assertEqual(us.evaluate_position(p, 97.6)["action"], "hold")
        self.assertEqual(us.evaluate_position(us.Position("AAPL", 4, 100.0, stop_loss_pct=-2.5),
                                              97.5)["reason"], "stop_loss")

    def test_half_take_profit_and_floor(self):
        p = us.Position("AAPL", 4, 100.0, tp1_pct=3.0)
        d = us.evaluate_position(p, 103.1)
        self.assertEqual(d["action"], "take_profit_half")
        self.assertEqual(d["qty"], 2)
        self.assertAlmostEqual(p.peak_pnl_pct, 3.1)
        self.assertAlmostEqual(d["floor_pct"], 1.6)

    def test_single_share_starts_trailing(self):
        p = us.Position("AAPL", 1, 100.0, tp1_pct=3.0)
        d = us.evaluate_position(p, 103.1)
        self.assertEqual(d["action"], "start_trailing")
        self.assertAlmostEqual(d["floor_pct"], 1.6)

    def test_trailing_exit_after_half(self):
        p = us.Position("AAPL", 2, 100.0, tp1_pct=3.0, half_sold=True)
        p.peak_pnl_pct = 3.1
        d = us.evaluate_position(p, 101.5)      # +1.5% ≤ 바닥 1.6%
        self.assertEqual(d["action"], "exit_all")
        self.assertEqual(d["reason"], "trailing_stop")

    def test_trailing_hold_above_floor(self):
        p = us.Position("AAPL", 2, 100.0, tp1_pct=3.0, half_sold=True)
        p.peak_pnl_pct = 3.1
        d = us.evaluate_position(p, 102.0)
        self.assertEqual(d["action"], "hold")
        self.assertEqual(d["reason"], "trailing")

    def test_wide_trailing_on_strong_peak(self):
        p = us.Position("AAPL", 2, 100.0, half_sold=True)
        p.peak_pnl_pct = 10.0
        self.assertEqual(us.evaluate_position(p, 107.0)["action"], "exit_all")   # 7.0 ≤ 7.5
        p2 = us.Position("AAPL", 2, 100.0, half_sold=True)
        p2.peak_pnl_pct = 10.0
        self.assertEqual(us.evaluate_position(p2, 108.0)["action"], "hold")      # 8.0 > 7.5

    def test_final_take_profit(self):
        p = us.Position("AAPL", 4, 100.0)
        d = us.evaluate_position(p, 115.1)
        self.assertEqual(d["reason"], "final_take_profit")

    def test_peak_updates(self):
        p = us.Position("AAPL", 4, 100.0, tp1_pct=5.0)
        us.evaluate_position(p, 101.0)
        self.assertAlmostEqual(p.peak_pnl_pct, 1.0)
        us.evaluate_position(p, 102.0)
        self.assertAlmostEqual(p.peak_pnl_pct, 2.0)
        us.evaluate_position(p, 100.5)
        self.assertAlmostEqual(p.peak_pnl_pct, 2.0)

    def test_invalid_price_skips(self):
        p = us.Position("AAPL", 4, 100.0)
        self.assertEqual(us.evaluate_position(p, 0)["action"], "skip")
        self.assertEqual(us.evaluate_position(p, float("nan"))["action"], "skip")
        self.assertEqual(us.evaluate_position(us.Position("AAPL", 0, 100.0), 101)["action"], "skip")


# =========================================================================
# 8. 주문 상태 머신·중복 방지
# =========================================================================


def new_record(book=None, **kw):
    book = book or us.OrderBook()
    params = dict(ticker="AAPL", side="buy", qty=5, limit_price=Decimal("20.01"),
                  exchange="NAS", now_ts=1000.0)
    params.update(kw)
    return book, book.new_order(**params)


class TestOrderStateMachine(unittest.TestCase):
    def test_transition_table(self):
        self.assertTrue(us.can_transition(us.STATE_SUBMITTING, us.STATE_PENDING))
        self.assertTrue(us.can_transition(us.STATE_PENDING, us.STATE_PARTIAL))
        self.assertTrue(us.can_transition(us.STATE_PARTIAL, us.STATE_CANCELING))
        self.assertTrue(us.can_transition(us.STATE_CANCELING, us.STATE_CANCELED))
        self.assertTrue(us.can_transition(us.STATE_CANCELING, us.STATE_PENDING))
        self.assertFalse(us.can_transition(us.STATE_FILLED, us.STATE_CANCELED))
        self.assertFalse(us.can_transition(us.STATE_REJECTED, us.STATE_PENDING))
        self.assertFalse(us.can_transition("NOPE", us.STATE_PENDING))

    def test_transition_raises_on_illegal(self):
        _, rec = new_record()
        us.transition(rec, us.STATE_PENDING)
        with self.assertRaises(us.InvalidTransition):
            us.transition(rec, us.STATE_SUBMITTING)

    def test_transition_protects_identity(self):
        _, rec = new_record()
        with self.assertRaises(ValueError):
            us.transition(rec, us.STATE_PENDING, ticker="MSFT")

    def test_new_order_and_duplicate_block(self):
        book, rec = new_record()
        self.assertEqual(rec.state, us.STATE_SUBMITTING)
        self.assertTrue(rec.is_active)
        self.assertFalse(book.can_submit("AAPL"))
        with self.assertRaises(us.DuplicateOrderError):
            book.new_order("AAPL", "sell", 1, Decimal("20.01"), "NAS")

    def test_terminal_state_frees_ticker(self):
        book, rec = new_record()
        book.reject(rec.order_id, "test")
        self.assertTrue(book.can_submit("AAPL"))
        book.new_order("AAPL", "buy", 1, Decimal("20.01"), "NAS")

    def test_ack_and_partial_fill(self):
        book, rec = new_record()
        book.mark_ack(rec.order_id, "ORD-1")
        self.assertEqual(rec.state, us.STATE_PENDING)
        self.assertEqual(rec.order_no, "ORD-1")
        book.apply_fill(rec.order_id, 2, 20.0)
        self.assertEqual(rec.state, us.STATE_PARTIAL)
        self.assertEqual(rec.filled_qty, 2)
        self.assertEqual(rec.remaining_qty, 3)
        self.assertAlmostEqual(rec.avg_fill_price, 20.0)

    def test_full_fill_weighted_average(self):
        book, rec = new_record()
        book.apply_fill(rec.order_id, 2, 20.0)
        book.apply_fill(rec.order_id, 5, 20.5)
        self.assertEqual(rec.state, us.STATE_FILLED)
        self.assertAlmostEqual(rec.avg_fill_price, 20.3)
        self.assertEqual(rec.remaining_qty, 0)
        self.assertFalse(rec.is_active)

    def test_fill_before_ack_allowed(self):
        book, rec = new_record()
        book.apply_fill(rec.order_id, 5, 20.0)
        self.assertEqual(rec.state, us.STATE_FILLED)

    def test_fill_validation(self):
        book, rec = new_record()
        book.apply_fill(rec.order_id, 3, 20.0)
        with self.assertRaises(ValueError):
            book.apply_fill(rec.order_id, 2, 20.0)      # 수량 감소
        with self.assertRaises(ValueError):
            book.apply_fill(rec.order_id, 6, 20.0)      # 주문 수량 초과
        with self.assertRaises(ValueError):
            book.apply_fill(rec.order_id, "abc", 20.0)

    def test_fill_without_price_rejected(self):
        book, rec = new_record()
        with self.assertRaises(ValueError):
            book.apply_fill(rec.order_id, 2, None)
        with self.assertRaises(ValueError):
            book.apply_fill(rec.order_id, 2, float("nan"))
        self.assertEqual(rec.filled_qty, 0)

    def test_cancel_flow(self):
        book, rec = new_record()
        with self.assertRaises(us.InvalidTransition):
            book.request_cancel(rec.order_id)           # 접수 전 취소 불가
        book.mark_ack(rec.order_id, "ORD-1")
        book.request_cancel(rec.order_id, now_ts=1010.0)
        self.assertEqual(rec.state, us.STATE_CANCELING)
        self.assertEqual(rec.cancel_requested_ts, 1010.0)
        book.confirm_cancel(rec.order_id)
        self.assertEqual(rec.state, us.STATE_CANCELED)
        self.assertFalse(rec.is_active)

    def test_unknown_order_id(self):
        book = us.OrderBook()
        with self.assertRaises(KeyError):
            book.mark_ack("NOPE")

    def test_timeout_validation(self):
        self.assertEqual(us.validate_order_timeout(90), 90)
        self.assertEqual(us.validate_order_timeout("60"), 60)
        for bad in (29, 181, None, "abc"):
            with self.assertRaises(ValueError):
                us.validate_order_timeout(bad)

    def test_plan_unfilled_wait_cancel_escalate(self):
        book, rec = new_record()
        book.mark_ack(rec.order_id, "ORD-1")
        self.assertEqual(us.plan_unfilled_order(rec, 1010.0)["action"], "wait")
        self.assertEqual(us.plan_unfilled_order(rec, 1090.0)["action"], "cancel")
        escalated = us.plan_unfilled_order(rec, 1090.0, cancel_available=False)
        self.assertEqual(escalated["action"], "escalate")
        self.assertIn("취소 경로", escalated["reason"])

    def test_plan_submitting_needs_manual_reconcile(self):
        _, rec = new_record()          # 접수 여부 미확인(SUBMITTING)
        self.assertEqual(us.plan_unfilled_order(rec, 1010.0)["action"], "wait")
        late = us.plan_unfilled_order(rec, 1090.0)
        self.assertEqual(late["action"], "escalate")
        self.assertIn("접수 미확인", late["reason"])

    def test_plan_canceling_grace(self):
        book, rec = new_record()
        book.mark_ack(rec.order_id, "ORD-1")
        book.request_cancel(rec.order_id, now_ts=1000.0)
        self.assertEqual(us.plan_unfilled_order(rec, 1005.0)["action"], "await_cancel")
        self.assertEqual(us.plan_unfilled_order(rec, 1016.0)["action"], "escalate")

    def test_plan_terminal_done(self):
        book, rec = new_record()
        book.apply_fill(rec.order_id, 5, 20.0)
        self.assertEqual(us.plan_unfilled_order(rec, 2000.0)["action"], "done")

    def test_plan_invalid_timeout(self):
        _, rec = new_record()
        with self.assertRaises(ValueError):
            us.plan_unfilled_order(rec, 1000.0, timeout_sec=5)


# =========================================================================
# 9. 주문 payload·응답·전송 이중 잠금
# =========================================================================


class TestOrderPayloadAndSubmit(unittest.TestCase):
    def test_payload_fields_and_tick_alignment(self):
        p = us.build_limit_order_payload("aapl", 3, "20.019", "buy", "NASDAQ",
                                         account_no="TEST-ACCOUNT")
        self.assertEqual(p["act_no"], "TEST-ACCOUNT")
        self.assertEqual(p["iem_cd"], "AAPL")
        self.assertEqual(p["orr_qty"], 3)
        self.assertEqual(p["orr_pr"], 20.01)
        self.assertEqual(p["rmt_mkt_cd"], "NAS")
        self.assertEqual(p["nmn_pr_tp_cd"], us.US_PRICE_TYPE_LIMIT)
        self.assertEqual(p["sor_mkt_sli_yn"], "N")

    def test_payload_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            us.build_limit_order_payload("AAPL", 0, "20", "buy", "NAS")
        with self.assertRaises(ValueError):
            us.build_limit_order_payload("AAPL", True, "20", "buy", "NAS")
        with self.assertRaises(ValueError):
            us.build_limit_order_payload("AAPL", 1, "0", "buy", "NAS")
        with self.assertRaises(ValueError):
            us.build_limit_order_payload("AAPL", 1, "20", "hold", "NAS")
        with self.assertRaises(ValueError):
            us.build_limit_order_payload("AAPL", 1, "20", "buy", "ARCA")
        with self.assertRaises(ValueError):
            us.build_limit_order_payload("AAPL US", 1, "20", "buy", "NAS")

    def test_parse_order_response_accepted(self):
        r = us.parse_order_response({"rsp_cd": "00000", "rsp_msg": "정상",
                                     "Output_0": {"mkt_orr_no": "12345"}})
        self.assertTrue(r["accepted"])
        self.assertEqual(r["state"], us.STATE_PENDING)
        self.assertEqual(r["order_no"], "12345")

    def test_parse_order_response_rejected(self):
        r = us.parse_order_response({"rsp_cd": "99999", "rsp_msg": "주문 불가"})
        self.assertTrue(r["rejected"])
        self.assertEqual(r["state"], us.STATE_REJECTED)

    def test_parse_order_response_uncertain(self):
        for res in ({"rsp_cd": "00000", "rsp_msg": "정상"},
                    {"rsp_cd": "00000", "rsp_msg": "데이터가 존재하지 않습니다"},
                    "not a dict", None):
            r = us.parse_order_response(res)
            self.assertTrue(r["uncertain"], repr(res))
            self.assertEqual(r["state"], us.STATE_SUBMITTING)

    def test_parse_error_code_with_output_is_rejected(self):
        """Output_0가 있어도 rsp_cd가 성공 코드가 아니면 거절(키링 지적 #2)."""
        r = us.parse_order_response({"rsp_cd": "99999", "rsp_msg": "주문 거부",
                                     "Output_0": {"mkt_orr_no": "12345"}})
        self.assertTrue(r["rejected"])
        self.assertFalse(r["accepted"])
        self.assertFalse(r["uncertain"])
        self.assertEqual(r["state"], us.STATE_REJECTED)

    def test_parse_error_message_with_output_is_rejected(self):
        for msg in ("주문 불가", "잔고 부족", "처리 실패", "오류 발생"):
            r = us.parse_order_response({"rsp_cd": "00000", "rsp_msg": msg,
                                         "Output_0": {"mkt_orr_no": "12345"}})
            self.assertTrue(r["rejected"], msg)
            self.assertFalse(r["accepted"], msg)
            self.assertEqual(r["state"], us.STATE_REJECTED)

    def test_parse_output_without_order_no_is_uncertain(self):
        """Output_0가 있어도 주문번호가 비면 accepted가 아니라 불명(잠금 유지)."""
        for o0 in ({}, {"mkt_orr_no": "   "}, {"unknown_field": "x"}, []):
            r = us.parse_order_response({"rsp_cd": "00000", "rsp_msg": "정상", "Output_0": o0})
            self.assertFalse(r["accepted"], repr(o0))
            self.assertTrue(r["uncertain"], repr(o0))
            self.assertFalse(r["rejected"], repr(o0))
            self.assertEqual(r["state"], us.STATE_SUBMITTING)

    def test_parse_order_no_fallback_fields(self):
        for field in ("itg_orr_no", "ovrs_orr_no", "order_no"):
            r = us.parse_order_response({"rsp_cd": "00000",
                                         "Output_0": {field: " O-77 "}})
            self.assertTrue(r["accepted"], field)
            self.assertEqual(r["order_no"], "O-77")

    def test_submit_dry_run_by_default(self):
        calls = []
        r = us.submit_limit_order("buy", "AAPL", 3, Decimal("20.01"), "NAS",
                                  api_call=lambda *a: calls.append(a))
        self.assertFalse(r["sent"])
        self.assertTrue(r["dry_run"])
        self.assertEqual(calls, [])

    def test_submit_live_disabled_by_default(self):
        calls = []
        r = us.submit_limit_order("buy", "AAPL", 3, Decimal("20.01"), "NAS",
                                  book=us.OrderBook(),
                                  api_call=lambda *a: calls.append(a),
                                  dry_run=False, account_no="TEST-ACCOUNT")
        self.assertFalse(r["sent"])
        self.assertEqual(r["error"], "live_orders_disabled")
        self.assertEqual(calls, [])

    def test_submit_live_without_order_book_is_rejected(self):
        """챗GPT 지적(2026-12-02): 실거래(dry_run=False)에서 book=None이면 주문을 보내지 않는다."""
        calls = []
        for extra in ({"account_no": "TEST-ACCOUNT"},
                      {"account_no": ""},
                      {"account_no": "TEST-ACCOUNT", "live": False}):
            kwargs = {k: v for k, v in extra.items() if k != "live"}
            r = us.submit_limit_order("buy", "AAPL", 3, Decimal("20.01"), "NAS",
                                      api_call=lambda *a: calls.append(a), dry_run=False,
                                      live_enabled=extra.get("live", True), **kwargs)
            self.assertFalse(r["sent"], f"book 없이 실주문을 보냄: {kwargs} → {r}")
            self.assertEqual(r["error"], "order_book_required", f"거부 사유 오류: {kwargs} → {r}")
            self.assertEqual(r.get("order_id"), None, f"book 없이 주문 기록을 만듦: {r}")
        self.assertEqual(calls, [], f"book 없이 주문 API를 호출함: {calls}")
        # 드라이런은 book 없이도 그대로 동작한다(회귀 방지)
        r = us.submit_limit_order("buy", "AAPL", 3, Decimal("20.01"), "NAS", dry_run=True)
        self.assertTrue(r["dry_run"])

    def test_submit_requires_account_when_live(self):
        calls = []
        r = us.submit_limit_order("buy", "AAPL", 3, Decimal("20.01"), "NAS",
                                  book=us.OrderBook(),
                                  api_call=lambda *a: calls.append(a),
                                  dry_run=False, live_enabled=True, account_no="")
        self.assertEqual(r["error"], "no_account_no")
        self.assertEqual(calls, [])

    def test_submit_requires_api_client(self):
        r = us.submit_limit_order("buy", "AAPL", 3, Decimal("20.01"), "NAS",
                                  book=us.OrderBook(),
                                  dry_run=False, live_enabled=True, account_no="TEST-ACCOUNT")
        self.assertEqual(r["error"], "no_api_client")

    def test_submit_sends_and_tracks(self):
        calls = []

        def api(ep, payload):
            calls.append((ep, payload))
            return {"rsp_cd": "00000", "Output_0": {"mkt_orr_no": "O-1"}}

        book = us.OrderBook()
        r = us.submit_limit_order("sell", "AAPL", 3, Decimal("20.01"), "NAS",
                                  book=book, api_call=api, dry_run=False,
                                  live_enabled=True, account_no="TEST-ACCOUNT", now_ts=1000.0)
        self.assertTrue(r["sent"])
        self.assertTrue(r["accepted"])
        self.assertEqual(calls[0][0], us.US_ORDER_SELL_ENDPOINT)
        self.assertEqual(len(book.records), 1)
        rec = book.get(r["order_id"])
        self.assertEqual(rec.state, us.STATE_PENDING)
        self.assertEqual(rec.order_no, "O-1")

    def test_submit_network_error_keeps_lock(self):
        def api(ep, payload):
            raise TimeoutError("no response")

        book = us.OrderBook()
        r = us.submit_limit_order("buy", "AAPL", 3, Decimal("20.01"), "NAS",
                                  book=book, api_call=api, dry_run=False,
                                  live_enabled=True, account_no="TEST-ACCOUNT", now_ts=1000.0)
        self.assertTrue(r["sent"])
        self.assertTrue(r["uncertain"])
        rec = book.get(r["order_id"])
        self.assertEqual(rec.state, us.STATE_SUBMITTING)
        self.assertFalse(book.can_submit("AAPL"))
        # 같은 종목 재주문은 접수 여부가 확인될 때까지 차단
        r2 = us.submit_limit_order("buy", "AAPL", 1, Decimal("20.01"), "NAS",
                                   book=book, api_call=api, dry_run=False,
                                   live_enabled=True, account_no="TEST-ACCOUNT")
        self.assertEqual(r2["error"], "duplicate_order")

    def test_submit_rejected_response_frees_ticker(self):
        def api(ep, payload):
            return {"rsp_cd": "99999", "rsp_msg": "주문 거부"}

        book = us.OrderBook()
        r = us.submit_limit_order("buy", "AAPL", 3, Decimal("20.01"), "NAS",
                                  book=book, api_call=api, dry_run=False,
                                  live_enabled=True, account_no="TEST-ACCOUNT", now_ts=1000.0)
        self.assertTrue(r["rejected"])
        self.assertTrue(book.can_submit("AAPL"))

    def test_submit_error_cd_with_output_frees_ticker(self):
        """Output_0가 와도 오류 코드면 거절로 처리해 같은 종목 재주문을 막지 않는다."""
        book = us.OrderBook()
        r = us.submit_limit_order("buy", "AAPL", 3, Decimal("20.01"), "NAS",
                                  book=book, dry_run=False, live_enabled=True,
                                  account_no="TEST-ACCOUNT", now_ts=1000.0,
                                  api_call=lambda ep, p: {"rsp_cd": "99999", "rsp_msg": "주문 거부",
                                                          "Output_0": {"mkt_orr_no": "O-1"}})
        self.assertTrue(r["rejected"])
        self.assertTrue(book.can_submit("AAPL"))

    def test_submit_output_without_order_no_keeps_lock(self):
        """주문번호가 비면 accepted가 아니라 불명 → 종목 잠금 유지(중복 주문 금지)."""
        book = us.OrderBook()
        r = us.submit_limit_order("buy", "AAPL", 3, Decimal("20.01"), "NAS",
                                  book=book, dry_run=False, live_enabled=True,
                                  account_no="TEST-ACCOUNT", now_ts=1000.0,
                                  api_call=lambda ep, p: {"rsp_cd": "00000", "rsp_msg": "정상",
                                                          "Output_0": {}})
        self.assertTrue(r["uncertain"])
        self.assertFalse(r["accepted"])
        rec = book.get(r["order_id"])
        self.assertEqual(rec.state, us.STATE_SUBMITTING)
        self.assertFalse(book.can_submit("AAPL"))

    def test_submit_validates_before_duplicate(self):
        book = us.OrderBook()
        with self.assertRaises(ValueError):
            us.submit_limit_order("buy", "AAPL", 0, Decimal("20.01"), "NAS", book=book)

    def test_cancel_unknown_endpoint(self):
        book, rec = new_record()
        book.mark_ack(rec.order_id, "ORD-1")
        r = us.cancel_unfilled_order(book, rec.order_id)
        self.assertEqual(r["error"], "cancel_endpoint_unknown")
        self.assertEqual(rec.state, us.STATE_PENDING)

    def test_cancel_dry_run(self):
        calls = []
        book, rec = new_record()
        book.mark_ack(rec.order_id, "ORD-1")
        r = us.cancel_unfilled_order(book, rec.order_id, endpoint="/cancel",
                                     api_call=lambda *a: calls.append(a))
        self.assertTrue(r["dry_run"])
        self.assertEqual(rec.state, us.STATE_PENDING)
        self.assertEqual(calls, [])

    def test_cancel_sends_and_awaits_confirmation(self):
        calls = []

        def api(ep, payload):
            calls.append((ep, payload))
            return {"rsp_cd": "00000", "Output_0": {"mkt_orr_no": "C-1"}}

        book, rec = new_record()
        book.mark_ack(rec.order_id, "ORD-1")
        r = us.cancel_unfilled_order(book, rec.order_id, endpoint="/cancel",
                                     api_call=api, dry_run=False, live_enabled=True,
                                     account_no="TEST-ACCOUNT", now_ts=1020.0)
        self.assertTrue(r["sent"])
        self.assertEqual(calls[0][0], "/cancel")
        self.assertEqual(rec.state, us.STATE_CANCELING)
        book.confirm_cancel(rec.order_id)
        self.assertEqual(rec.state, us.STATE_CANCELED)

    def test_cancel_nothing_to_cancel(self):
        book, rec = new_record()
        book.apply_fill(rec.order_id, 5, 20.0)
        self.assertEqual(us.cancel_unfilled_order(book, rec.order_id)["error"],
                         "nothing_to_cancel")
        self.assertEqual(us.cancel_unfilled_order(book, "NOPE")["error"], "order_not_found")

    def test_cancel_rejected_returns_to_pending(self):
        def api(ep, payload):
            return {"rsp_cd": "99999", "rsp_msg": "취소 불가"}

        book, rec = new_record()
        book.mark_ack(rec.order_id, "ORD-1")
        r = us.cancel_unfilled_order(book, rec.order_id, endpoint="/cancel", api_call=api,
                                     dry_run=False, live_enabled=True,
                                     account_no="TEST-ACCOUNT", now_ts=1020.0)
        self.assertTrue(r["rejected"])
        self.assertEqual(rec.state, us.STATE_PENDING)
        self.assertIsNone(rec.cancel_requested_ts)
        self.assertTrue(book.can_submit("AAPL") is False)   # 주문은 아직 살아 있음

    def test_fetch_quote_fail_closed(self):
        self.assertIsNone(us.fetch_us_quote("AAPL", "NAS"))
        self.assertIsNone(us.fetch_us_quote("AAPL", "ARCA"))

        def api(ep, payload):
            return {"Output_0": {"stck_prpr": "20", "bidp1": "19.99", "askp1": "20.01"}}

        q = us.fetch_us_quote("aapl", "NASDAQ", api_call=api, now_ts=1000.0)
        self.assertIsNotNone(q)
        self.assertEqual(q.ticker, "AAPL")

        def boom(ep, payload):
            raise RuntimeError("down")

        self.assertIsNone(us.fetch_us_quote("AAPL", "NAS", api_call=boom))


# =========================================================================
# 10. 잔고 스냅샷 무결성·수동 보유 보호
# =========================================================================


class TestBalanceSnapshot(unittest.TestCase):
    def test_valid_snapshot(self):
        snap = us.parse_balance_response({
            "Output_0": {"usd_cash": "100.5", "krw_cash": "500,000"},
            "Output_1": [{"ticker": "AAPL", "qty": "3", "avg_price": "190.2",
                          "exchange": "NAS"}],
        })
        self.assertEqual(snap.usd_cash, 100.5)
        self.assertEqual(snap.krw_cash, 500000.0)
        self.assertEqual(snap.holdings["AAPL"]["qty"], 3)
        self.assertAlmostEqual(snap.holdings["AAPL"]["avg_price"], 190.2)
        self.assertFalse(snap.holdings["AAPL"]["avg_unknown"])

    def test_empty_holdings(self):
        snap = us.parse_balance_response({"Output_0": {"usd_cash": 0}, "Output_1": []})
        self.assertEqual(snap.holdings, {})
        self.assertEqual(snap.usd_cash, 0.0)

    def test_missing_cash_fields(self):
        with self.assertRaises(us.BalanceSnapshotError):
            us.parse_balance_response({"Output_0": {}, "Output_1": []})

    def test_invalid_cash_values(self):
        for cash in ("NaN", "Inf", -1, "abc"):
            with self.assertRaises(us.BalanceSnapshotError, msg=repr(cash)):
                us.parse_balance_response({"Output_0": {"usd_cash": cash}, "Output_1": []})

    def test_non_dict_response(self):
        with self.assertRaises(us.BalanceSnapshotError):
            us.parse_balance_response([1, 2, 3])

    def test_row_not_dict(self):
        with self.assertRaises(us.BalanceSnapshotError):
            us.parse_balance_response({"Output_0": {"usd_cash": 1},
                                       "Output_1": [["AAPL", 1]]})

    def test_duplicate_ticker(self):
        with self.assertRaises(us.BalanceSnapshotError):
            us.parse_balance_response({
                "Output_0": {"usd_cash": 1},
                "Output_1": [{"ticker": "AAPL", "qty": 1, "avg_price": 10},
                             {"ticker": "AAPL", "qty": 2, "avg_price": 11}],
            })

    def test_invalid_ticker(self):
        for t in ("AAPL US", "1234", "", "TOOLONGTICKER"):
            if t == "":
                continue
            with self.assertRaises(us.BalanceSnapshotError, msg=repr(t)):
                us.parse_balance_response({"Output_0": {"usd_cash": 1},
                                           "Output_1": [{"ticker": t, "qty": 1,
                                                         "avg_price": 10}]})

    def test_empty_ticker_zero_qty_skipped(self):
        snap = us.parse_balance_response({
            "Output_0": {"usd_cash": 1},
            "Output_1": [{"ticker": "", "qty": "0", "avg_price": "0",
                          "exchange": "NAS"}],
        })
        self.assertEqual(snap.holdings, {})

    def test_empty_ticker_with_qty_is_error(self):
        with self.assertRaises(us.BalanceSnapshotError):
            us.parse_balance_response({
                "Output_0": {"usd_cash": 1},
                "Output_1": [{"qty": "2"}],
            })

    def test_empty_row_without_qty_field_is_error(self):
        with self.assertRaises(us.BalanceSnapshotError):
            us.parse_balance_response({"Output_0": {"usd_cash": 1}, "Output_1": [{}]})

    def test_invalid_qty(self):
        for q in ("NaN", "Inf", -1, "abc"):
            with self.assertRaises(us.BalanceSnapshotError, msg=repr(q)):
                us.parse_balance_response({"Output_0": {"usd_cash": 1},
                                           "Output_1": [{"ticker": "AAPL", "qty": q,
                                                         "avg_price": 10}]})

    def test_invalid_avg(self):
        for a in ("NaN", "Inf", -1, "abc"):
            with self.assertRaises(us.BalanceSnapshotError, msg=repr(a)):
                us.parse_balance_response({"Output_0": {"usd_cash": 1},
                                           "Output_1": [{"ticker": "AAPL", "qty": 1,
                                                         "avg_price": a}]})

    def test_zero_avg_keeps_position_with_unknown_avg(self):
        snap = us.parse_balance_response({
            "Output_0": {"usd_cash": 1},
            "Output_1": [{"ticker": "AAPL", "qty": 3, "avg_price": 0}],
        })
        self.assertEqual(snap.holdings["AAPL"]["qty"], 3)
        self.assertIsNone(snap.holdings["AAPL"]["avg_price"])
        self.assertTrue(snap.holdings["AAPL"]["avg_unknown"])

    def test_exchange_normalization(self):
        snap = us.parse_balance_response({
            "Output_0": {"usd_cash": 1},
            "Output_1": [{"ticker": "AAPL", "qty": 1, "avg_price": 10,
                          "exchange": "NASDAQ"}],
        })
        self.assertEqual(snap.holdings["AAPL"]["exchange"], "NAS")
        with self.assertRaises(us.BalanceSnapshotError):
            us.parse_balance_response({"Output_0": {"usd_cash": 1},
                                       "Output_1": [{"ticker": "AAPL", "qty": 1,
                                                     "avg_price": 10, "exchange": "ARCA"}]})

    def test_single_row_dict_and_krw_field(self):
        snap = us.parse_balance_response({
            "Output_0": {"dnca": "1,000,000"},
            "Output_1": {"iem_cd": "MSFT", "hldg_qty": "2", "pchs_avg_pric": "400",
                         "rmt_mkt_cd": "NYS"},
        })
        self.assertEqual(snap.krw_cash, 1_000_000.0)
        self.assertEqual(snap.holdings["MSFT"]["qty"], 2)
        self.assertEqual(snap.holdings["MSFT"]["exchange"], "NYS")

    def test_fx_hint(self):
        snap = us.parse_balance_response({"Output_0": {"usd_cash": 1, "fx_rate": "1400"},
                                          "Output_1": []})
        self.assertEqual(snap.fx_hint, 1400.0)
        with self.assertRaises(us.BalanceSnapshotError):
            us.parse_balance_response({"Output_0": {"usd_cash": 1, "fx_rate": "10"},
                                       "Output_1": []})


class TestIgnoredTickers(unittest.TestCase):
    def test_is_ignored_case_insensitive(self):
        self.assertTrue(us.is_ignored("aapl", {"AAPL"}))
        self.assertFalse(us.is_ignored("MSFT", {"AAPL"}))

    def test_sellable_qty_intersection(self):
        self.assertEqual(us.sellable_qty("AAPL", 10, 4), 4)
        self.assertEqual(us.sellable_qty("AAPL", 3, 5), 3)
        self.assertEqual(us.sellable_qty("AAPL", 0, 5), 0)
        self.assertEqual(us.sellable_qty("AAPL", 5, -1), 0)
        self.assertEqual(us.sellable_qty("AAPL", "NaN", 5), 0)

    def test_ignored_ticker_never_sold(self):
        self.assertEqual(us.sellable_qty("AAPL", 10, 10, {"aapl"}), 0)

    def test_filter_ignored(self):
        holdings = {"AAPL": {"qty": 1}, "TSLA": {"qty": 2}}
        self.assertEqual(set(us.filter_ignored(holdings, {"AAPL"})), {"TSLA"})


# =========================================================================
# 11. 세션 명세·확장시간 지정가 강제 (레퍼런스 보완)
# =========================================================================


class TestUSSessionSpec(unittest.TestCase):
    def test_three_sessions_and_limit_only(self):
        pre = us.classify_session(et(2026, 12, 2, 5, 0))
        self.assertEqual(pre.session, us.SESSION_PREMARKET)
        self.assertTrue(pre.limit_only)
        self.assertFalse(pre.entry_allowed)
        self.assertTrue(pre.is_extended)

        reg = us.classify_session(et(2026, 12, 2, 10, 0))
        self.assertEqual(reg.session, us.SESSION_REGULAR)
        self.assertFalse(reg.limit_only)
        self.assertTrue(reg.entry_allowed)

        ah = us.classify_session(et(2026, 12, 2, 18, 0))
        self.assertEqual(ah.session, us.SESSION_AFTERHOURS)
        self.assertTrue(ah.limit_only)
        self.assertFalse(ah.entry_allowed)
        self.assertTrue(ah.is_extended)

    def test_extended_entry_switch(self):
        self.assertTrue(us.classify_session(et(2026, 12, 2, 5, 0), extended_entry=True).entry_allowed)
        # 개장 15분 전(09:15 ET) 이후 프리마켓 진입 금지
        self.assertFalse(us.classify_session(et(2026, 12, 2, 9, 20), extended_entry=True).entry_allowed)
        # 애프터마켓: 마감 직후 5분은 관망, 종료 15분 전 이후 금지
        self.assertFalse(us.classify_session(et(2026, 12, 2, 16, 2), extended_entry=True).entry_allowed)
        self.assertTrue(us.classify_session(et(2026, 12, 2, 18, 0), extended_entry=True).entry_allowed)
        self.assertFalse(us.classify_session(et(2026, 12, 2, 19, 50), extended_entry=True).entry_allowed)

    def test_kst_windows_winter(self):
        d = date(2026, 12, 2)
        self.assertEqual([x.strftime("%m-%d %H:%M") for x in us.session_kst_window("premarket", d)],
                         ["12-02 18:00", "12-02 23:30"])
        self.assertEqual([x.strftime("%m-%d %H:%M") for x in us.session_kst_window("regular", d)],
                         ["12-02 23:30", "12-03 06:00"])
        self.assertEqual([x.strftime("%m-%d %H:%M") for x in us.session_kst_window("afterhours", d)],
                         ["12-03 06:00", "12-03 10:00"])

    def test_kst_windows_summer_shift_one_hour(self):
        d = date(2026, 7, 15)
        self.assertEqual([x.strftime("%m-%d %H:%M") for x in us.session_kst_window("premarket", d)],
                         ["07-15 17:00", "07-15 22:30"])
        self.assertEqual([x.strftime("%m-%d %H:%M") for x in us.session_kst_window("regular", d)],
                         ["07-15 22:30", "07-16 05:00"])
        self.assertEqual([x.strftime("%m-%d %H:%M") for x in us.session_kst_window("afterhours", d)],
                         ["07-16 05:00", "07-16 09:00"])

    def test_spec_kst_window(self):
        pre = us.classify_session(et(2026, 12, 2, 5, 0))
        window = pre.kst_window()
        self.assertEqual([x.strftime("%m-%d %H:%M") for x in window], ["12-02 18:00", "12-02 23:30"])
        self.assertIsNone(us.classify_session(et(2026, 12, 2, 21, 0)).kst_window())

    def test_invalid_session_name(self):
        with self.assertRaises(ValueError):
            us.session_kst_window("overnight", date(2026, 12, 2))

    def test_limit_only_enforced(self):
        pre = us.classify_session(et(2026, 12, 2, 5, 0))
        self.assertTrue(us.enforce_limit_only(pre, "limit"))
        with self.assertRaises(ValueError):
            us.enforce_limit_only(pre, "market")
        with self.assertRaises(ValueError):
            us.enforce_limit_only(pre, "stop")
        reg = us.classify_session(et(2026, 12, 2, 10, 0))
        with self.assertRaises(ValueError):
            us.enforce_limit_only(reg, "market")     # 정규장도 시장가 금지

    def test_payload_and_submit_reject_market_type(self):
        with self.assertRaises(ValueError):
            us.build_limit_order_payload("AAPL", 1, "20", "buy", "NAS", order_type="market")
        with self.assertRaises(ValueError):
            us.submit_limit_order("buy", "AAPL", 1, Decimal("20"), "NAS", order_type="market")

    def test_as_dict_contains_session_and_kst(self):
        d = us.classify_session(et(2026, 12, 2, 10, 0)).as_dict()
        self.assertEqual(d["session"], us.SESSION_REGULAR)
        self.assertFalse(d["limit_only"])
        self.assertEqual(d["kst_window"], ["2026-12-02 23:30", "2026-12-03 06:00"])


# =========================================================================
# 12. Decimal 지정가(limit_from_market)·비용·순기대수익
# =========================================================================


class TestLimitFromMarket(unittest.TestCase):
    def test_buy_limit(self):
        self.assertEqual(us.limit_from_market("buy", 20.00, 20.02), Decimal("20.02"))
        self.assertEqual(us.limit_from_market("buy", 20.00, 21.00), Decimal("20.02"))

    def test_sell_limit(self):
        self.assertEqual(us.limit_from_market("sell", 20.00, 20.02), Decimal("20.00"))
        self.assertEqual(us.limit_from_market("sell", 19.99, 20.02), Decimal("20.00"))

    def test_invalid_inputs(self):
        self.assertIsNone(us.limit_from_market("buy", 21.0, 20.0))
        self.assertIsNone(us.limit_from_market("buy", 0, 20.0))
        self.assertIsNone(us.limit_from_market("buy", 20.0, float("nan")))
        self.assertIsNone(us.limit_from_market("hold", 20.0, 20.1))
        self.assertIsNone(us.limit_from_market("buy", 20.0, 20.1, slippage_pct=0.6))
        self.assertIsNone(us.limit_from_market("buy", 20.0, 20.1, slippage_pct=-1))

    def test_align_price_up(self):
        self.assertEqual(us.align_price_up(12.341), Decimal("12.35"))
        self.assertEqual(us.align_price_up(12.34), Decimal("12.34"))
        self.assertIsNone(us.align_price_up(0))


class TestStopLossLimit(unittest.TestCase):
    """부이#395 4번: 손절 매도는 매도1호가가 아니라 매수1호가 기준 하향 지정가."""

    def test_below_bid_not_ask(self):
        # 매수 20.00 / 매도 20.02, 기본 하향 0.3% → 19.94 (기존 sell 지정가는 20.00)
        self.assertEqual(us.stop_loss_limit_from_market(20.00, 20.02), Decimal("19.94"))
        self.assertEqual(us.limit_from_market("sell", 20.00, 20.02), Decimal("20.00"))
        self.assertLess(us.stop_loss_limit_from_market(20.00, 20.02),
                        us.limit_from_market("sell", 20.00, 20.02))

    def test_wider_slippage(self):
        self.assertEqual(us.stop_loss_limit_from_market(100.00, 100.05, 0.5), Decimal("99.50"))
        self.assertEqual(us.stop_loss_limit_from_market(100.00, 100.05, us.STOP_LOSS_MAX_SLIPPAGE_PCT),
                         Decimal("99.00"))

    def test_sub_dollar_tick(self):
        self.assertEqual(us.stop_loss_limit_from_market(0.5000, 0.5002), Decimal("0.4985"))

    def test_invalid_inputs(self):
        self.assertIsNone(us.stop_loss_limit_from_market(21.0, 20.0))        # 교차 호가
        self.assertIsNone(us.stop_loss_limit_from_market(0, 20.0))
        self.assertIsNone(us.stop_loss_limit_from_market(None, 20.0))
        self.assertIsNone(us.stop_loss_limit_from_market(20.0, 20.1, float("nan")))
        self.assertIsNone(us.stop_loss_limit_from_market(20.0, 20.1, -1))
        self.assertIsNone(us.stop_loss_limit_from_market(20.0, 20.1, 1.5))   # 상한 초과

    def test_missing_ask_still_computes_from_bid(self):
        # 급락장에서 매도 호가가 비어도 매수1호가 기준으로 손절 가격을 낸다
        self.assertEqual(us.stop_loss_limit_from_market(20.0, None), Decimal("19.94"))
        self.assertEqual(us.stop_loss_limit_from_market(20.0, 0), Decimal("19.94"))

    def test_exit_limit_dispatch(self):
        self.assertEqual(us.exit_limit_from_market("stop_loss", 20.00, 20.02),
                         us.stop_loss_limit_from_market(20.00, 20.02))
        self.assertEqual(us.exit_limit_from_market("take_profit", 20.00, 20.02),
                         us.limit_from_market("sell", 20.00, 20.02))
        self.assertEqual(us.exit_limit_from_market("trailing_stop", 20.00, 20.02),
                         us.limit_from_market("sell", 20.00, 20.02))
        self.assertEqual(us.exit_limit_from_market("stop_loss", 20.00, 20.02, slippage_pct=0.5),
                         Decimal("19.90"))

    def test_stop_loss_decision_carries_price_basis(self):
        pos = us.Position("AAPL", 4, 100.0)
        d = us.evaluate_position(pos, 97.8)
        self.assertEqual(d["reason"], "stop_loss")
        self.assertEqual(d["price_basis"], "stop_loss_bid_down")
        pos2 = us.Position("AAPL", 4, 100.0, tp1_pct=3.0)
        d2 = us.evaluate_position(pos2, 103.1)
        self.assertNotIn("price_basis", d2)


class TestEnvFlagStrict(unittest.TestCase):
    """부이#395 1번: 오타(`ture`)로 실주문이 열리지 않는 엄격 판정."""

    def _flag(self, value, default=False):
        with mock.patch.dict(os.environ, {"US_TEST_FLAG": value}):
            return us._env_flag("US_TEST_FLAG", default)

    def test_only_exact_true_opens_switch(self):
        for value in ("1", "true", "TRUE", "yes", "on", " on "):
            self.assertTrue(self._flag(value), value)
        for value in ("", " ", "ture", "trrue", "onn", "yess", "2"):
            self.assertFalse(self._flag(value), value)

    def test_unset_uses_default(self):
        self.assertFalse(us._env_flag("US_TEST_FLAG_NOT_SET_395", False))

    def test_dry_run_typo_keeps_dry(self):
        for value in ("flase", "fales", "nope", ""):
            with mock.patch.dict(os.environ, {"US_TEST_DRY": value}):
                self.assertTrue(us._env_dry_run("US_TEST_DRY", True), value)
        for value in ("false", "0", "no", "off"):
            with mock.patch.dict(os.environ, {"US_TEST_DRY": value}):
                self.assertFalse(us._env_dry_run("US_TEST_DRY", True), value)


class TestFeesAndNetReturn(unittest.TestCase):
    def test_fee_normalization(self):
        self.assertEqual(us.normalize_round_trip_fee_pct(None), 0.25)
        self.assertEqual(us.normalize_round_trip_fee_pct(0.1), 0.18)
        self.assertEqual(us.normalize_round_trip_fee_pct(0.9), 0.50)

    def test_net_expected_return(self):
        self.assertAlmostEqual(us.net_expected_return_pct(1.0), 0.74722, places=5)
        self.assertAlmostEqual(us.net_expected_return_pct(2.0, 0.18, 0.0), 1.82, places=6)
        self.assertIsNone(us.net_expected_return_pct(None))
        self.assertIsNone(us.net_expected_return_pct(1.0, sec_fee_rate=-1))

    def test_net_target_filter(self):
        self.assertFalse(us.meets_net_target(0.5, 0.3))
        self.assertTrue(us.meets_net_target(1.0, 0.3))
        self.assertFalse(us.meets_net_target(None, 0.3))
        self.assertFalse(us.meets_net_target(1.0, None))

    def test_cost_estimate(self):
        self.assertEqual(us.estimate_round_trip_cost_usd(1000, 1010), 5.0530)
        self.assertIsNone(us.estimate_round_trip_cost_usd(None))
        self.assertIsNone(us.estimate_round_trip_cost_usd(-1))

    def test_entry_rejects_low_net_return(self):
        now = et(2026, 12, 2, 10, 0)
        low = us.evaluate_entry(make_quote(), now=now, now_ts=1000.0, expected_gross_pct=0.4)
        self.assertEqual(low.reason, us.REJECT_NET_RETURN)
        ok = us.evaluate_entry(make_quote(), now=now, now_ts=1000.0, expected_gross_pct=2.0)
        self.assertTrue(ok.ok, ok.detail)


# =========================================================================
# 13. 호출 제한·장애 차단·재연결 복원 훅
# =========================================================================


class _FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, sec):
        self.sleeps.append(sec)
        self.t += sec


class TestCallLimiter(unittest.TestCase):
    def test_four_calls_per_second_then_wait(self):
        fc = _FakeClock()
        lim = us.CallLimiter(4, 1.0, clock=fc.now, sleeper=fc.sleep)
        for _ in range(4):
            lim.acquire()
        self.assertEqual(fc.sleeps, [])
        lim.acquire()
        self.assertEqual(len(fc.sleeps), 1)
        self.assertAlmostEqual(fc.sleeps[0], 1.0)

    def test_try_acquire(self):
        fc = _FakeClock()
        lim = us.CallLimiter(2, 1.0, clock=fc.now, sleeper=fc.sleep)
        self.assertTrue(lim.try_acquire())
        self.assertTrue(lim.try_acquire())
        self.assertFalse(lim.try_acquire())
        fc.t = 1.01
        self.assertTrue(lim.try_acquire())

    def test_max_wait_exceeded(self):
        fc = _FakeClock()
        lim = us.CallLimiter(4, 1.0, max_wait_sec=0.5, clock=fc.now, sleeper=fc.sleep)
        for _ in range(4):
            lim.acquire()
        with self.assertRaises(us.RateLimitExceeded):
            lim.acquire()

    def test_defaults(self):
        self.assertEqual(us.CallLimiter().max_calls, us.NH_MAX_CALLS_PER_SEC)
        self.assertEqual(us.CallLimiter().max_calls, 4)


class TestApiFailSafe(unittest.TestCase):
    def test_consecutive_failures_block(self):
        g = us.ApiFailSafe(2)
        self.assertFalse(g.record_failure("boom"))
        self.assertTrue(g.record_failure("boom"))
        self.assertTrue(g.blocked)
        self.assertFalse(g.can_enter())
        self.assertIn("boom", g.last_error)

    def test_success_does_not_unblock(self):
        g = us.ApiFailSafe(1)
        g.record_failure("boom")
        g.record_success()
        self.assertEqual(g.failures, 0)
        self.assertTrue(g.blocked)

    def test_recover_requires_hooks(self):
        g = us.ApiFailSafe(1)
        g.record_failure("boom")
        self.assertFalse(g.recover()["ok"])
        self.assertTrue(g.blocked)

    def test_recover_with_success_hook(self):
        g = us.ApiFailSafe(1)
        g.record_failure("boom")
        g.add_recovery_hook("orders+balance", lambda: {"ok": True, "orders": 2, "balance": 1})
        r = g.recover()
        self.assertTrue(r["ok"])
        self.assertFalse(g.blocked)
        self.assertTrue(g.can_enter())

    def test_recover_with_failing_hook(self):
        g = us.ApiFailSafe(1)
        g.record_failure("boom")
        g.add_recovery_hook("orders", lambda: {"ok": False, "detail": "mismatch"})
        self.assertFalse(g.recover()["ok"])
        self.assertTrue(g.blocked)

    def test_recover_with_exception(self):
        def boom():
            raise RuntimeError("db down")
        g = us.ApiFailSafe(1)
        g.record_failure("boom")
        g.add_recovery_hook("orders", boom)
        r = g.recover()
        self.assertFalse(r["ok"])
        self.assertTrue(g.blocked)
        self.assertIn("db down", g.last_error)

    def test_invalid_hook(self):
        with self.assertRaises(TypeError):
            us.ApiFailSafe().add_recovery_hook("bad", 123)


class TestGuardedCall(unittest.TestCase):
    def test_success_and_failure(self):
        calls = []

        def api(path, params):
            calls.append(path)
            if len(calls) == 1:
                return {"ok": 1}
            raise TimeoutError("no response")

        g = us.ApiFailSafe(2)
        self.assertEqual(us.guarded_call(api, "/ovstock/quote", {}, failsafe=g), {"ok": 1})
        with self.assertRaises(TimeoutError):
            us.guarded_call(api, "/ovstock/quote", {}, failsafe=g)
        with self.assertRaises(TimeoutError):
            us.guarded_call(api, "/ovstock/quote", {}, failsafe=g)
        self.assertTrue(g.blocked)
        before = len(calls)
        with self.assertRaises(us.ApiBlockedError):
            us.guarded_call(api, "/ovstock/quote", {}, failsafe=g)
        self.assertEqual(len(calls), before)      # 차단 중에는 요청하지 않음

    def test_limiter_is_used(self):
        class Lim:
            def __init__(self):
                self.n = 0

            def acquire(self):
                self.n += 1

        lim = Lim()
        us.guarded_call(lambda p, q: {}, "/ovstock/quote", {}, limiter=lim)
        self.assertEqual(lim.n, 1)

    def test_kis_path_rejected(self):
        for path in ("/uapi/overseas-stock/v1/trading/order-cash",
                     "/uapi/overseas-price/v1/quotations/price",
                     "TTTS6036U"):
            with self.assertRaises(ValueError):
                us.guarded_call(lambda p, q: {}, path, {})

    def test_missing_api_call(self):
        with self.assertRaises(ValueError):
            us.guarded_call(None, "/ovstock/quote", {})

    def test_entry_blocked_by_api_guard(self):
        g = us.ApiFailSafe(1)
        g.record_failure("down")
        d = us.evaluate_entry(make_quote(), now=et(2026, 12, 2, 10, 0), now_ts=1000.0,
                              api_guard=g)
        self.assertEqual(d.reason, us.REJECT_API_HALT)


# =========================================================================
# 14. NH Namuh PLUG 어댑터 (KIS 스펙 혼용 금지)
# =========================================================================


def fake_nh_api(calls):
    def api(path, params):
        calls.append((path, params))
        if path == us.US_QUOTE_ENDPOINT:
            return {"Output_0": {"stck_prpr": "180.5", "bidp1": "180.4",
                                 "askp1": "180.6", "stck_hgpr": "182"}}
        if path == us.US_BALANCE_ENDPOINT:
            return {"Output_0": {"usd_cash": "50.25"},
                    "Output_1": [{"ticker": "AAPL", "qty": 2, "avg_price": 180,
                                  "exchange": "NAS"}]}
        if path == us.US_UNFILLED_ENDPOINT:
            return {"Output_0": [], "rsp_cd": "00000"}
        if path in (us.US_ORDER_BUY_ENDPOINT, us.US_ORDER_SELL_ENDPOINT):
            return {"rsp_cd": "00000", "Output_0": {"mkt_orr_no": "O-9"}}
        raise AssertionError(f"unexpected path: {path}")
    return api


def recovery_api(rows=None, holdings=None, usd_cash="50.25"):
    """복구 훅 테스트용 NH 스텁 — 미체결·잔고 응답을 지정한 값으로 돌려준다."""
    def api(path, params):
        if path == us.US_UNFILLED_ENDPOINT:
            return {"rsp_cd": "00000", "Output_0": rows if rows is not None else []}
        if path == us.US_BALANCE_ENDPOINT:
            return {"Output_0": {"usd_cash": usd_cash},
                    "Output_1": holdings if holdings is not None else []}
        raise AssertionError(f"unexpected path: {path}")
    return api


class TestAdapter(unittest.TestCase):
    def test_requires_api_call(self):
        with self.assertRaises(ValueError):
            us.NHNamuhPlugAdapter(None)

    def test_quote_balance_submit(self):
        calls = []
        adapter = us.NHNamuhPlugAdapter(fake_nh_api(calls), account_no="TEST-ACCOUNT")
        q = adapter.quote("aapl", "NASDAQ", now_ts=1000.0)
        self.assertIsNotNone(q)
        self.assertEqual(q.ticker, "AAPL")
        snap = adapter.balance()
        self.assertEqual(snap.usd_cash, 50.25)
        self.assertEqual(snap.holdings["AAPL"]["qty"], 2)
        self.assertEqual(adapter.unfilled()["rsp_cd"], "00000")
        book = us.OrderBook()
        r = adapter.submit_limit("buy", "AAPL", 1, Decimal("180.60"), "NAS", book=book,
                                 dry_run=False, live_enabled=True, now_ts=1000.0)
        self.assertTrue(r["accepted"])
        self.assertEqual(book.get(r["order_id"]).state, us.STATE_PENDING)
        self.assertEqual(calls[-1][0], us.US_ORDER_BUY_ENDPOINT)

    def test_failsafe_records_failure(self):
        def api(path, params):
            raise RuntimeError("api down")
        guard = us.ApiFailSafe(1)
        adapter = us.NHNamuhPlugAdapter(api, account_no="TEST-ACCOUNT", failsafe=guard)
        self.assertIsNone(adapter.quote("AAPL", "NAS"))
        self.assertTrue(guard.blocked)
        with self.assertRaises(us.ApiBlockedError):
            adapter.balance()

    def test_limiter_called(self):
        class Lim:
            def __init__(self):
                self.n = 0

            def acquire(self):
                self.n += 1

        lim = Lim()
        adapter = us.NHNamuhPlugAdapter(fake_nh_api([]), account_no="1", limiter=lim)
        adapter.balance()
        self.assertEqual(lim.n, 1)

    def test_kis_spec_never_mixed(self):
        self.assertEqual(us.assert_nh_endpoint("/ovstock/quote/v1/currentPrice"),
                         "/ovstock/quote/v1/currentPrice")
        for path in ("/uapi/overseas-stock/v1/trading/order-cash", "TTTS6036U"):
            with self.assertRaises(ValueError):
                us.assert_nh_endpoint(path)

    def test_recovery_hooks_requery_orders_and_balance(self):
        calls = []
        guard = us.ApiFailSafe(1)
        guard.record_failure("api down")
        self.assertTrue(guard.blocked)
        adapter = us.NHNamuhPlugAdapter(fake_nh_api(calls), account_no="TEST-ACCOUNT",
                                        failsafe=guard)
        us.register_recovery_hooks(guard, adapter)
        r = guard.recover()
        self.assertTrue(r["ok"], r)
        self.assertFalse(guard.blocked)
        self.assertTrue(guard.can_enter())
        paths = [p for p, _ in calls]
        self.assertIn(us.US_UNFILLED_ENDPOINT, paths)
        self.assertIn(us.US_BALANCE_ENDPOINT, paths)

    def test_recovery_hook_failure_keeps_block(self):
        def api(path, params):
            if path == us.US_UNFILLED_ENDPOINT:
                return {"Output_0": []}
            return {"Output_0": {"usd_cash": "NaN"}, "Output_1": []}

        guard = us.ApiFailSafe(1)
        guard.record_failure("api down")
        adapter = us.NHNamuhPlugAdapter(api, account_no="TEST-ACCOUNT", failsafe=guard)
        us.register_recovery_hooks(guard, adapter)
        r = guard.recover()
        self.assertFalse(r["ok"])
        self.assertTrue(guard.blocked)

    # ---- 복구 대사(키링 지적 #3): 응답 형식만 보지 않고 OrderBook과 실제 대사한다 ----

    def _recover(self, api, *, book=None, expected_holdings=None):
        guard = us.ApiFailSafe(1)
        guard.record_failure("api down")
        adapter = us.NHNamuhPlugAdapter(api, account_no="TEST-ACCOUNT", failsafe=guard)
        us.register_recovery_hooks(guard, adapter, book=book,
                                   expected_holdings=expected_holdings)
        return guard, guard.recover()

    def test_recovery_passes_when_orders_match(self):
        book = us.OrderBook()
        rec = book.new_order("AAPL", "buy", 3, Decimal("20.01"), "NAS", now_ts=1000.0)
        book.mark_ack(rec.order_id, "O-1")
        guard, r = self._recover(recovery_api(
            rows=[{"mkt_orr_no": "O-1", "iem_cd": "AAPL", "nccs_qty": "3"}]), book=book)
        self.assertTrue(r["ok"], r)
        self.assertFalse(guard.blocked)
        self.assertTrue(guard.can_enter())

    def test_recovery_blocks_unknown_broker_order(self):
        book = us.OrderBook()
        guard, r = self._recover(recovery_api(
            rows=[{"mkt_orr_no": "O-9", "iem_cd": "AAPL", "nccs_qty": "1"}]), book=book)
        self.assertFalse(r["ok"], r)
        self.assertTrue(guard.blocked)
        self.assertIn("불명 주문", r["results"][0]["detail"])
        self.assertEqual(r["results"][0]["result"]["unknown_orders"], ["O-9"])

    def test_recovery_blocks_local_order_missing_at_broker(self):
        book = us.OrderBook()
        rec = book.new_order("AAPL", "buy", 3, Decimal("20.01"), "NAS", now_ts=1000.0)
        book.mark_ack(rec.order_id, "O-1")
        guard, r = self._recover(recovery_api(rows=[]), book=book)
        self.assertFalse(r["ok"])
        self.assertTrue(guard.blocked)
        self.assertIn("브로커 미체결에 없음", r["results"][0]["detail"])
        self.assertEqual(r["results"][0]["result"]["unresolved_orders"], [rec.order_id])

    def test_recovery_blocks_submitting_order_without_order_no(self):
        book = us.OrderBook()
        rec = book.new_order("AAPL", "buy", 3, Decimal("20.01"), "NAS", now_ts=1000.0)
        self.assertTrue(rec.is_active)
        guard, r = self._recover(recovery_api(rows=[]), book=book)
        self.assertFalse(r["ok"])
        self.assertIn("주문번호 미확인", r["results"][0]["detail"])

    def test_recovery_blocks_quantity_mismatch(self):
        book = us.OrderBook()
        rec = book.new_order("AAPL", "buy", 3, Decimal("20.01"), "NAS", now_ts=1000.0)
        book.mark_ack(rec.order_id, "O-1")
        guard, r = self._recover(recovery_api(
            rows=[{"mkt_orr_no": "O-1", "iem_cd": "AAPL", "nccs_qty": "2"}]), book=book)
        self.assertFalse(r["ok"])
        self.assertIn("미체결 수량 불일치", r["results"][0]["detail"])

    def test_recovery_blocks_ticker_mismatch(self):
        book = us.OrderBook()
        rec = book.new_order("AAPL", "buy", 3, Decimal("20.01"), "NAS", now_ts=1000.0)
        book.mark_ack(rec.order_id, "O-1")
        guard, r = self._recover(recovery_api(
            rows=[{"mkt_orr_no": "O-1", "iem_cd": "TSLA", "nccs_qty": "3"}]), book=book)
        self.assertFalse(r["ok"])
        self.assertIn("종목 불일치", r["results"][0]["detail"])

    def test_recovery_blocks_unreadable_row(self):
        for row in ({"iem_cd": "AAPL", "nccs_qty": "1"},        # 주문번호 없음
                    {"mkt_orr_no": "O-1", "nccs_qty": "1"},     # 종목 없음
                    "not a dict"):
            guard, r = self._recover(recovery_api(rows=[row]), book=us.OrderBook())
            self.assertFalse(r["ok"], repr(row))
            self.assertIn("판독 실패", r["results"][0]["detail"])

    def test_recovery_blocks_when_book_absent_but_orders_open(self):
        guard, r = self._recover(recovery_api(
            rows=[{"mkt_orr_no": "O-1", "iem_cd": "AAPL", "nccs_qty": "1"}]), book=None)
        self.assertFalse(r["ok"])
        self.assertIn("대사 불가", r["results"][0]["detail"])

    def test_recovery_blocks_expected_holdings_mismatch(self):
        book = us.OrderBook()
        guard, r = self._recover(recovery_api(
            rows=[], holdings=[{"ticker": "AAPL", "qty": 2, "avg_price": 20}]),
            book=book, expected_holdings={"AAPL": 3})
        self.assertFalse(r["ok"])
        self.assertTrue(guard.blocked)
        detail = r["results"][1]["detail"]
        self.assertIn("보유 불일치", detail)

    def test_recovery_blocks_untracked_holding(self):
        guard, r = self._recover(recovery_api(
            rows=[], holdings=[{"ticker": "AAPL", "qty": 2, "avg_price": 20}]),
            book=us.OrderBook(), expected_holdings={})
        self.assertFalse(r["ok"])
        self.assertIn("기대에 없는 보유", r["results"][1]["detail"])

    def test_recovery_passes_with_matching_holdings(self):
        book = us.OrderBook()
        guard, r = self._recover(recovery_api(
            rows=[], holdings=[{"ticker": "AAPL", "qty": 3, "avg_price": 20}]),
            book=book, expected_holdings={"AAPL": 3})
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["results"][1]["result"]["holdings_checked"])

    def test_api_change_date_documented(self):
        self.assertEqual(us.NH_OVERSEAS_API_CHANGE_DATE, "2026-12-06")


# =========================================================================
# 15. 모듈 안전 기본값
# =========================================================================


class TestModuleSafety(unittest.TestCase):
    def test_defaults_are_safe(self):
        self.assertTrue(us.DRY_RUN)
        self.assertFalse(us.LIVE_ORDERS_ENABLED)

    def test_env_typos_do_not_open_live(self):
        # 모듈을 따로 띄워 오타 환경변수로 실주문이 열리지 않는지 확인
        import subprocess
        env = {k: v for k, v in os.environ.items()
               if k not in ("NH_US_DRY_RUN", "NH_US_LIVE_ORDERS_ENABLED",
                            "NH_US_EXTENDED_ENTRY")}
        env.update({"NH_US_DRY_RUN": "flase", "NH_US_LIVE_ORDERS_ENABLED": "ture"})
        code = ("import nh_us_auto_trader as m; "
                "print(m.DRY_RUN, m.LIVE_ORDERS_ENABLED)")
        out = subprocess.run([sys.executable, "-c", code],
                             cwd=os.path.dirname(os.path.abspath(us.__file__)),
                             env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["True", "False"])

    def test_env_exact_values_work(self):
        import subprocess
        env = {k: v for k, v in os.environ.items()
               if k not in ("NH_US_DRY_RUN", "NH_US_LIVE_ORDERS_ENABLED")}
        env.update({"NH_US_DRY_RUN": "false", "NH_US_LIVE_ORDERS_ENABLED": "TRUE"})
        code = ("import nh_us_auto_trader as m; "
                "print(m.DRY_RUN, m.LIVE_ORDERS_ENABLED)")
        out = subprocess.run([sys.executable, "-c", code],
                             cwd=os.path.dirname(os.path.abspath(us.__file__)),
                             env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["False", "True"])

    def test_live_checklist_complete(self):
        self.assertGreaterEqual(len(us.LIVE_CHECKLIST), 6)
        for item in us.LIVE_CHECKLIST:
            self.assertEqual(len(item), 3)
            self.assertTrue(all(isinstance(x, str) and x.strip() for x in item))

    def test_endpoints_are_overridable_constants(self):
        for name in ("US_QUOTE_ENDPOINT", "US_BALANCE_ENDPOINT", "US_UNFILLED_ENDPOINT",
                     "US_ORDER_BUY_ENDPOINT", "US_ORDER_SELL_ENDPOINT"):
            self.assertTrue(str(getattr(us, name)).startswith("/"), name)

    def test_stop_loss_is_tight(self):
        self.assertGreaterEqual(us.STOP_LOSS_PCT_DEFAULT, us.STOP_LOSS_PCT_MIN)
        self.assertLessEqual(us.STOP_LOSS_PCT_DEFAULT, us.STOP_LOSS_PCT_MAX)
        self.assertLessEqual(us.STOP_LOSS_PCT_MAX, -2.0)

    def test_spread_limit_is_quarter_percent(self):
        self.assertEqual(us.SPREAD_MAX_PCT, 0.25)

    def test_order_timeout_bounds(self):
        self.assertTrue(us.ORDER_TIMEOUT_MIN_SEC < us.ORDER_UNFILLED_TIMEOUT_SEC
                        < us.ORDER_TIMEOUT_MAX_SEC)


if __name__ == "__main__":
    unittest.main(verbosity=2)
