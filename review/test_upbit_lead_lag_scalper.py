"""
upbit_lead_lag_scalper 단위 테스트 (네트워크 불필요)

검증 범위
---------
1. 업비트 KRW 10단계 호가 단위·라운딩 (경계/소수/부동소수/비정상값)
2. TokenBucket 속도 제한 (버스트·리필·용량·동시성)
3. 진입 신호: 선행 급등 + OBI + 스프레드 (+ 지연·호가부족·깊이·과열 게이트)
4. 청산: 하드손절 / 익절 / 트레일링 / 25초 타임컷 / 일중손실 킬스위치
5. myOrder(UP_PRIV) 체결 반영: 부분체결·확정·취소·부분청산·미추적·멱등
6. 중복 주문 차단(식별자·시장 잠금·슬롯)과 주문 불확실/대사 경로
7. 독립 상태 파일(실전 봇 상태 파일 거부)과 저장/복원

실행: python3 -m unittest test_upbit_lead_lag_scalper -v
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import pathlib
import sys
import tempfile
import time
import unittest
import unittest.mock
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import upbit_lead_lag_scalper as ll  # noqa: E402


# --------------------------------------------------------------------------
# 테스트 더블
# --------------------------------------------------------------------------
class FakeClock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeWallClock(FakeClock):
    def __init__(self, start: float = 1_796_000_000.0) -> None:
        super().__init__(start)


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None) -> None:
        self.status_code = status_code
        self._payload = {} if payload is None else payload
        self.text = json.dumps(self._payload)

    def json(self):
        return self._payload


class FakeClient:
    """httpx.AsyncClient 대체. handler(method, url, content)로 응답을 정한다."""

    def __init__(self, handler=None, error: Exception | None = None) -> None:
        self.handler = handler
        self.error = error
        self.calls = []
        self.closed = False

    async def request(self, method, url, headers=None, content=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "content": content})
        if self.error is not None:
            raise self.error
        if self.handler is not None:
            return self.handler(method, url, content)
        if method == "POST":
            return FakeResponse(
                200,
                {"uuid": f"uuid-{uuid.uuid4().hex[:6]}", "state": "wait", "executed_volume": 0.0, "avg_price": 0.0},
            )
        if method == "GET" and "/v1/order" in url:
            return FakeResponse(404, {"error": {"name": "order_not_found", "message": "주문을 찾지 못했습니다."}})
        return FakeResponse(200, [])

    async def aclose(self):
        self.closed = True


class BaseCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp(prefix="ll_test_")

    def tearDown(self) -> None:
        for path in pathlib.Path(self.tmpdir).glob("*"):
            try:
                path.unlink()
            except OSError:
                pass
        try:
            os.rmdir(self.tmpdir)
        except OSError:
            pass

    # ---- 헬퍼 ---------------------------------------------------------
    def make_cfg(self, **kwargs) -> ll.BotConfig:
        defaults = dict(
            live_trading=False,
            access_key="test-access",
            secret_key="test-secret",
            state_path=os.path.join(self.tmpdir, f"state_{uuid.uuid4().hex[:6]}.json"),
            order_krw=100_000.0,
            top_n_markets=3,
        )
        defaults.update(kwargs)
        return ll.BotConfig(**defaults)

    def make_bot(self, cfg=None, client=None, handler=None, error=None, feed=None):
        cfg = cfg or self.make_cfg()
        self.clock = FakeClock()
        self.wall = FakeWallClock()
        if client is None:
            client = FakeClient(handler=handler, error=error)
        self.client = client
        executor = ll.UpbitExecutor(cfg, client=client, clock=self.clock)
        bot = ll.LeadLagScalper(
            cfg,
            executor=executor,
            clock=self.clock,
            wall_clock=self.wall,
            feed=feed or ll.BinanceFuturesFeed(),
        )
        return bot

    def add_ctx(self, bot, market="KRW-SOL", *, bid=1000.0, ask=1000.5, obi=0.5, units=15,
                ask_depth=2_000_000.0, bid_depth=2_000_000.0):
        ctx = ll.MarketContext(
            upbit_market=market,
            leader_symbol=f"{market.split('-')[1].lower()}usdt",
            best_bid=bid,
            best_ask=ask,
            obi=obi,
            book_units=units,
            ask_depth_krw=ask_depth,
            bid_depth_krw=bid_depth,
            quote_mono=bot.clock(),
        )
        bot.contexts[market] = ctx
        bot.leader_to_market[ctx.leader_symbol] = market
        return ctx

    def prime_signal(self, bot, ctx, rise_bps=20.0, age_ms=100, *, taker_buy_krw=80_000.0,
                     taker_sell_krw=20_000.0):
        now_ms = int(bot.wall_clock() * 1000)
        base = 100.0
        ctx.leader_ticks.clear()
        ctx.leader_ticks.append((now_ms - 500, base))
        ctx.leader_ticks.append((now_ms - age_ms, base * (1 + rise_bps / 10_000.0)))
        ctx.leader_last_mono = bot.clock()
        self.prime_taker_flow(bot, ctx, buy_krw=taker_buy_krw, sell_krw=taker_sell_krw)

    def prime_taker_flow(self, bot, ctx, *, buy_krw=80_000.0, sell_krw=20_000.0):
        """최근 1초 taker 체결 버퍼를 채운다(진입 게이트 통과용 기본값: 매수 80%)."""
        now = bot.clock()
        ctx.recent_trades.clear()
        if buy_krw > 0:
            ctx.recent_trades.append((now - 0.2, buy_krw, True))
        if sell_krw > 0:
            ctx.recent_trades.append((now - 0.2, sell_krw, False))
        flow = ll.taker_flow(ctx.recent_trades, now, bot.cfg.taker_window_sec)
        ctx.trade_buy_krw_1s = flow["buy_krw"] if flow else 0.0
        ctx.trade_sell_krw_1s = flow["sell_krw"] if flow else 0.0
        ctx.taker_buy_ratio = flow["ratio"] if flow else None

    def myorder_msg(self, *, ident, market="KRW-SOL", side="BID", state="done",
                    executed=1.0, avg_price=1000.0, remaining=0.0, uuid_value="uuid-1", price=None):
        return {
            "type": "myOrder",
            "code": market,
            "uuid": uuid_value,
            "ask_bid": side,
            "state": state,
            "price": avg_price if price is None else price,
            "avg_price": avg_price,
            "executed_volume": executed,
            "remaining_volume": remaining,
            "identifier": ident,
        }


# --------------------------------------------------------------------------
# 1. 호가 단위
# --------------------------------------------------------------------------
class TickSizeTests(unittest.TestCase):
    def test_all_ten_bands(self):
        cases = [
            (3_000_000, 1000.0),
            (2_000_000, 1000.0),
            (1_500_000, 500.0),
            (1_000_000, 500.0),
            (700_000, 100.0),
            (500_000, 100.0),
            (250_000, 50.0),
            (100_000, 50.0),
            (50_000, 10.0),
            (10_000, 10.0),
            (5_000, 1.0),
            (1_000, 1.0),
            (500, 0.1),
            (100, 0.1),
            (50, 0.01),
            (10, 0.01),
            (5, 0.001),
            (1, 0.001),
            (0.5, 0.0001),
            (0.0001, 0.0001),
        ]
        for price, tick in cases:
            with self.subTest(price=price):
                self.assertEqual(ll.get_krw_tick_size(price), tick)

    def test_round_down_up_large(self):
        # 8천만원대는 1,000원 단위
        self.assertEqual(ll.round_krw_price(80_234_567), 80_234_000.0)
        self.assertEqual(ll.round_krw_price(80_234_567, up=True), 80_235_000.0)
        # 10만~50만원대는 50원 단위
        self.assertEqual(ll.round_krw_price(234_567), 234_550.0)
        self.assertEqual(ll.round_krw_price(234_567, up=True), 234_600.0)

    def test_round_boundary_between_bands(self):
        # 1,999,950 → 500원 단위(내림) 1,999,500 / 올림 2,000,000
        self.assertEqual(ll.round_krw_price(1_999_950), 1_999_500.0)
        self.assertEqual(ll.round_krw_price(1_999_950, up=True), 2_000_000.0)

    def test_round_sub_won(self):
        # 1원 미만은 0.0001원 단위
        self.assertEqual(ll.round_krw_price(0.012345), 0.0123)
        self.assertEqual(ll.round_krw_price(0.012345, up=True), 0.0124)

    def test_round_exact_multiple_unchanged(self):
        self.assertEqual(ll.round_krw_price(2_000_000), 2_000_000.0)
        self.assertEqual(ll.round_krw_price(2_000_000, up=True), 2_000_000.0)

    def test_round_float_noise(self):
        # 0.1/0.001 구간에서 float 곱셈 오차로 단위가 틀어지지 않아야 한다
        self.assertEqual(ll.round_krw_price(0.3), 0.3)
        self.assertEqual(ll.round_krw_price(1600.7), 1600.0)
        self.assertEqual(ll.round_krw_price(1600.7, up=True), 1601.0)
        self.assertEqual(ll.round_krw_price(1250.999), 1250.0)

    def test_invalid_prices_raise(self):
        for bad in (0, -1, float("nan"), float("inf"), None, "abc", True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ll.get_krw_tick_size(bad)  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# 2. 토큰 버킷
# --------------------------------------------------------------------------
class TokenBucketTests(unittest.IsolatedAsyncioTestCase):
    async def test_burst_then_wait(self):
        clock = FakeClock(0.0)
        waits = []

        async def sleeper(d):
            waits.append(d)
            clock.advance(d)

        bucket = ll.TokenBucket(2.0, 2.0, clock=clock, sleep=sleeper)
        await bucket.acquire()
        await bucket.acquire()
        self.assertEqual(waits, [])
        await bucket.acquire()
        self.assertAlmostEqual(waits[0], 0.5, places=6)
        self.assertEqual(len(waits), 1)

    async def test_refill_by_elapsed_time(self):
        clock = FakeClock(0.0)
        bucket = ll.TokenBucket(2.0, 1.0, clock=clock, sleep=lambda d: None)
        self.assertTrue(bucket.try_acquire())
        self.assertFalse(bucket.try_acquire())
        clock.advance(0.25)
        self.assertFalse(bucket.try_acquire())
        clock.advance(0.25)
        self.assertTrue(bucket.try_acquire())

    async def test_capacity_exceeded_rejected(self):
        bucket = ll.TokenBucket(1.0, 1.0, clock=FakeClock(0.0), sleep=lambda d: None)
        with self.assertRaises(ValueError):
            await bucket.acquire(2.0)

    async def test_invalid_params(self):
        with self.assertRaises(ValueError):
            ll.TokenBucket(0, 1)
        with self.assertRaises(ValueError):
            ll.TokenBucket(1, 0)

    async def test_concurrent_acquires_are_serialized(self):
        clock = FakeClock(0.0)
        waits = []

        async def sleeper(d):
            waits.append(d)
            clock.advance(d)
            await asyncio.sleep(0)

        bucket = ll.TokenBucket(10.0, 1.0, clock=clock, sleep=sleeper)

        async def worker():
            await bucket.acquire()

        await asyncio.gather(*[worker() for _ in range(4)])
        # 첫 1개는 즉시, 나머지 3개는 0.1초 간격
        self.assertEqual(len(waits), 3)
        for w in waits:
            self.assertAlmostEqual(w, 0.1, places=6)

    async def test_real_time_wait_is_applied(self):
        bucket = ll.TokenBucket(20.0, 1.0)
        await bucket.acquire()
        start = time.monotonic()
        await bucket.acquire()
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.03)


# --------------------------------------------------------------------------
# 3. 진입 신호
# --------------------------------------------------------------------------
class EntrySignalTests(unittest.TestCase):
    def setUp(self):
        self.cfg = ll.BotConfig(order_krw=100_000.0)

    def decision(self, *, ticks, bid=1000.0, ask=1000.5, obi=0.5, units=15,
                 quote_age=0, leader_age=50, depth=2_000_000.0, required=300_000.0,
                 trades=None, now_mono=0.5):
        if trades is None:
            # 기본: 최근 1초 매수 70% (게이트 통과)
            trades = [(0.0, 70_000.0, True), (0.0, 30_000.0, False)]
        return ll.evaluate_entry_signal(
            leader_ticks=ticks,
            leader_age_ms=leader_age,
            best_bid=bid,
            best_ask=ask,
            obi=obi,
            book_units=units,
            quote_age_ms=quote_age,
            cfg=self.cfg,
            ask_depth_krw=depth,
            required_depth_krw=required,
            recent_trades=trades,
            now_mono=now_mono,
        )

    @staticmethod
    def ticks(rise_bps=20.0, t0=1_700_000_000_000):
        return [(t0, 100.0), (t0 + 400, 100.0 * (1 + rise_bps / 10_000.0))]

    def test_pass_when_all_conditions_met(self):
        d = self.decision(ticks=self.ticks(20.0))
        self.assertTrue(d.passed, d.reasons)
        self.assertAlmostEqual(d.lead_bps, 20.0, places=6)
        self.assertAlmostEqual(d.spread_bps, 5.0, places=6)

    def test_block_when_lead_below_trigger(self):
        d = self.decision(ticks=self.ticks(17.9))
        self.assertFalse(d.passed)
        self.assertIn("리드부족", d.reasons)

    def test_block_when_obi_below(self):
        d = self.decision(ticks=self.ticks(), obi=0.24)
        self.assertFalse(d.passed)
        self.assertIn("OBI부족", d.reasons)

    def test_block_when_spread_too_wide(self):
        d = self.decision(ticks=self.ticks(), bid=1000.0, ask=1001.0)  # 10bp
        self.assertFalse(d.passed)
        self.assertIn("스프레드과다", d.reasons)

    def test_block_when_quote_stale(self):
        d = self.decision(ticks=self.ticks(), quote_age=5000)
        self.assertFalse(d.passed)
        self.assertIn("시세지연", d.reasons)

    def test_block_when_leader_stale(self):
        d = self.decision(ticks=self.ticks(), leader_age=5000)
        self.assertFalse(d.passed)
        self.assertIn("리드지연", d.reasons)

    def test_block_when_orderbook_units_insufficient(self):
        d = self.decision(ticks=self.ticks(), units=4)
        self.assertFalse(d.passed)
        self.assertIn("호가부족", d.reasons)

    def test_block_when_depth_insufficient(self):
        d = self.decision(ticks=self.ticks(), depth=100_000)
        self.assertFalse(d.passed)
        self.assertIn("깊이부족", d.reasons)

    def test_volatility_filter_off_by_default(self):
        d = self.decision(ticks=self.ticks())
        self.assertTrue(d.passed, d.reasons)
        d2 = ll.evaluate_entry_signal(
            leader_ticks=self.ticks(), leader_age_ms=50, best_bid=1000.0, best_ask=1000.5,
            obi=0.5, book_units=15, quote_age_ms=0,
            cfg=ll.BotConfig(max_abs_change_pct=8.0),
            ask_depth_krw=2_000_000.0, required_depth_krw=300_000.0,
            change_rate_pct=10.5,
            recent_trades=[(0.0, 70_000.0, True), (0.0, 30_000.0, False)], now_mono=0.5,
        )
        self.assertFalse(d2.passed)
        self.assertIn("변동성과다", d2.reasons)
        d3 = ll.evaluate_entry_signal(
            leader_ticks=self.ticks(), leader_age_ms=50, best_bid=1000.0, best_ask=1000.5,
            obi=0.5, book_units=15, quote_age_ms=0,
            cfg=ll.BotConfig(max_abs_change_pct=8.0),
            ask_depth_krw=2_000_000.0, required_depth_krw=300_000.0,
            change_rate_pct=-3.0,
            recent_trades=[(0.0, 70_000.0, True), (0.0, 30_000.0, False)], now_mono=0.5,
        )
        self.assertTrue(d3.passed, d3.reasons)

    def test_block_when_lead_overheated(self):
        d = self.decision(ticks=self.ticks(300.0))
        self.assertFalse(d.passed)
        self.assertIn("리드과열", d.reasons)

    def test_block_when_too_few_ticks_in_window(self):
        d = self.decision(ticks=[(1_700_000_000_000, 100.0)])
        self.assertFalse(d.passed)
        self.assertIn("리드지연", d.reasons)

    def test_lead_window_ignores_old_ticks(self):
        t0 = 1_700_000_000_000
        # 오래된 100 → 90 급등은 윈도우(500ms) 밖이므로 무시되고, 최근 90 → 90.1은 11bp
        ticks = [(t0 - 2000, 100.0), (t0 - 3000, 90.0), (t0 - 400, 90.0), (t0 - 100, 90.1)]
        lead = ll.compute_lead_bps(ticks, 500)
        self.assertAlmostEqual(lead, 11.111, places=2)

    def test_compute_lead_bps_uses_last_tick_as_anchor(self):
        # 로컬 now가 거래소 시각보다 5초 뒤처져도 윈도우 계산은 마지막 틱 기준
        t0 = 1_700_000_000_000
        ticks = [(t0, 100.0), (t0 + 400, 100.2)]
        self.assertAlmostEqual(ll.compute_lead_bps(ticks, 500, now_ms=t0 - 5000), 20.0, places=6)

    def test_spread_bps_guards(self):
        self.assertIsNone(ll.spread_bps(0, 100))
        self.assertIsNone(ll.spread_bps(100, 99))
        self.assertAlmostEqual(ll.spread_bps(1000, 1000.5), 5.0, places=9)

    def test_orderbook_stats_obi_and_depth(self):
        units = [
            {"bid_price": 1000.0, "bid_size": 3.0, "ask_price": 1000.5, "ask_size": 1.0},
            {"bid_price": 999.0, "bid_size": 2.0, "ask_price": 1001.0, "ask_size": 1.0},
            {"bid_price": 998.0, "bid_size": 1.0, "ask_price": 1001.5, "ask_size": 1.0},
            {"bid_price": 997.0, "bid_size": 1.0, "ask_price": 1002.0, "ask_size": 1.0},
            {"bid_price": 996.0, "bid_size": 1.0, "ask_price": 1002.5, "ask_size": 1.0},
        ]
        stats = ll.orderbook_stats(units, 5)
        self.assertIsNotNone(stats)
        assert stats is not None
        self.assertAlmostEqual(stats["obi"], (8 - 5) / 13, places=6)
        self.assertAlmostEqual(stats["ask_depth_krw"], 1000.5 + 1001.0 + 1001.5, places=3)
        self.assertAlmostEqual(stats["bid_depth_krw"], 3000.0 + 1998.0 + 998.0, places=3)

    def test_orderbook_stats_accepts_simple_short_keys(self):
        # 업비트 SIMPLE 포맷 실응답: obu 항목이 ap/bp/as/bs
        units = [
            {"ap": 1000.5, "bp": 1000.0, "as": 1.0, "bs": 3.0},
            {"ap": 1001.0, "bp": 999.0, "as": 1.0, "bs": 2.0},
            {"ap": 1001.5, "bp": 998.0, "as": 1.0, "bs": 1.0},
            {"ap": 1002.0, "bp": 997.0, "as": 1.0, "bs": 1.0},
            {"ap": 1002.5, "bp": 996.0, "as": 1.0, "bs": 1.0},
        ]
        stats = ll.orderbook_stats(units, 5)
        self.assertIsNotNone(stats)
        assert stats is not None
        self.assertEqual(stats["best_bid"], 1000.0)
        self.assertEqual(stats["best_ask"], 1000.5)

    def test_orderbook_stats_rejects_incomplete(self):
        units = [{"bid_price": 1.0, "bid_size": 1.0, "ask_price": 1.1, "ask_size": 1.0}] * 4
        self.assertIsNone(ll.orderbook_stats(units, 5))
        broken = [{"bid_price": "nan", "bid_size": 1.0, "ask_price": 1.1, "ask_size": 1.0}] * 5
        self.assertIsNone(ll.orderbook_stats(broken, 5))


# --------------------------------------------------------------------------
# 4. 청산 규칙
# --------------------------------------------------------------------------
class ExitRuleTests(unittest.TestCase):
    def setUp(self):
        self.cfg = ll.BotConfig()

    def pos(self, entry=1000.0, qty=10.0, ts=0.0):
        return ll.PositionState(market="KRW-SOL", entry_price=entry, qty=qty, entry_ts=ts)

    def test_hard_stop_at_threshold(self):
        pos = self.pos()
        self.assertEqual(ll.compute_exit_reason(pos, 1000.0 * (1 - 0.0022), 1.0, self.cfg), "HARD_STOP")

    def test_no_exit_just_inside_hard_stop(self):
        pos = self.pos()
        self.assertIsNone(ll.compute_exit_reason(pos, 1000.0 * (1 - 0.00219), 1.0, self.cfg))

    def test_take_profit_at_threshold(self):
        pos = self.pos()
        self.assertEqual(ll.compute_exit_reason(pos, 1002.8, 1.0, self.cfg), "TAKE_PROFIT")

    def test_no_take_profit_below(self):
        pos = self.pos()
        self.assertIsNone(ll.compute_exit_reason(pos, 1002.7, 1.0, self.cfg))

    def test_trailing_arms_then_exits(self):
        pos = self.pos()
        # +20bp 도달 → 트레일링 무장, 청산 아님
        self.assertIsNone(ll.compute_exit_reason(pos, 1002.0, 1.0, self.cfg))
        self.assertTrue(pos.trailing_armed)
        # 고점 1002에서 -8bp(1001.1984) 이하 → 트레일링 청산
        self.assertEqual(ll.compute_exit_reason(pos, 1001.19, 1.1, self.cfg), "TRAILING_STOP")

    def test_trailing_not_armed_below_20bp(self):
        pos = self.pos()
        self.assertIsNone(ll.compute_exit_reason(pos, 1001.9, 1.0, self.cfg))
        self.assertFalse(pos.trailing_armed)
        self.assertIsNone(ll.compute_exit_reason(pos, 1001.0, 1.1, self.cfg))

    def test_peak_never_decreases(self):
        pos = self.pos()
        ll.compute_exit_reason(pos, 1003.0, 1.0, self.cfg)
        self.assertEqual(pos.peak_price, 1003.0)
        ll.compute_exit_reason(pos, 1001.0, 1.1, self.cfg)
        self.assertEqual(pos.peak_price, 1003.0)

    def test_hard_stop_priority_over_others(self):
        pos = self.pos()
        pos.trailing_armed = True
        pos.peak_price = 1010.0
        self.assertEqual(ll.compute_exit_reason(pos, 997.8, 1.0, self.cfg), "HARD_STOP")

    def test_time_cut_threshold(self):
        pos = self.pos(ts=0.0)
        self.assertFalse(ll.time_cut_due(pos, 24.9, self.cfg))
        self.assertTrue(ll.time_cut_due(pos, 25.0, self.cfg))

    def test_time_cut_disabled(self):
        cfg = ll.BotConfig(time_cut_sec=0)
        self.assertFalse(ll.time_cut_due(self.pos(ts=0.0), 10_000.0, cfg))

    def test_closed_pnl_net_of_fee(self):
        pnl = ll.compute_closed_pnl(1000.0, 1002.8, 10.0, 0.0005)
        self.assertAlmostEqual(pnl["gross_krw"], 28.0, places=6)
        self.assertAlmostEqual(pnl["fees_krw"], 10.014, places=6)
        self.assertAlmostEqual(pnl["net_krw"], 17.986, places=6)
        self.assertAlmostEqual(pnl["net_bps"], 17.986, places=3)

    def test_closed_pnl_zero_guards(self):
        pnl = ll.compute_closed_pnl(1000.0, 1000.0, 0.0, 0.0005)
        self.assertEqual(pnl["net_krw"], 0.0)


# --------------------------------------------------------------------------
# 5. 킬스위치
# --------------------------------------------------------------------------
class KillSwitchTests(BaseCase):
    async def test_realized_loss_trips_kill_switch(self):
        bot = self.make_bot()
        self.add_ctx(bot)
        bot.realized_pnl_krw = -50_001.0
        await bot.watchdog_tick()
        self.assertTrue(bot.kill_switch)
        self.assertIn("일중 손실", bot.trip_reason)

    async def test_unrealized_loss_trips_kill_switch(self):
        bot = self.make_bot()
        ctx = self.add_ctx(bot, bid=900.0, ask=900.5)
        bot.positions["KRW-SOL"] = ll.PositionState(
            market="KRW-SOL", entry_price=1000.0, qty=600.0, entry_ts=bot.clock()
        )
        self.assertEqual(bot.realized_pnl_krw, 0.0)
        self.assertLess(bot.effective_pnl(), -50_000.0)
        await bot.watchdog_tick()
        self.assertTrue(bot.kill_switch)
        # 평가손익 제외 옵션이면 실현 0이라 트립하지 않는다
        cfg = self.make_cfg(include_unrealized_in_kill=False)
        bot2 = self.make_bot(cfg)
        self.add_ctx(bot2, bid=900.0, ask=900.5)
        bot2.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 600.0, bot2.clock())
        await bot2.watchdog_tick()
        self.assertFalse(bot2.kill_switch)

    async def test_no_entry_after_kill_switch(self):
        bot = self.make_bot()
        ctx = self.add_ctx(bot)
        self.prime_signal(bot, ctx, rise_bps=30.0)
        bot.trip_kill_switch("test")
        await bot.evaluate_entry(ctx)
        self.assertEqual(bot.pending, {})
        self.assertEqual(bot.positions, {})


class TimeCutWatchdogTests(BaseCase):
    async def test_watchdog_time_cuts_after_25s(self):
        bot = self.make_bot(self.make_cfg(dry_slippage_bps=0.0))
        ctx = self.add_ctx(bot, bid=1000.0, ask=1000.5)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 10.0, bot.clock())
        self.clock.advance(25.1)
        ctx.quote_mono = bot.clock()
        await bot.watchdog_tick()
        self.assertEqual(bot.positions, {})
        self.assertEqual(bot.closed_trades[-1]["reason"], "TIME_CUT")

    async def test_time_cut_postponed_when_quote_is_stale(self):
        bot = self.make_bot(self.make_cfg(dry_slippage_bps=0.0))
        ctx = self.add_ctx(bot, bid=1000.0, ask=1000.5)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 10.0, bot.clock())
        self.clock.advance(25.1)
        ctx.quote_mono = bot.clock() - 30.0  # 30초 전 호가 → 청산가 확정 불가
        await bot.watchdog_tick()
        self.assertIn("KRW-SOL", bot.positions)
        self.assertEqual(bot.closed_trades, [])

    async def test_hard_stop_via_orderbook_update(self):
        bot = self.make_bot(self.make_cfg(dry_slippage_bps=0.0))
        ctx = self.add_ctx(bot, bid=1000.0, ask=1000.5)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 10.0, bot.clock())
        ctx.best_bid = 997.5  # -25bp
        await bot.evaluate_exit(ctx)
        self.assertEqual(bot.positions, {})
        self.assertEqual(bot.closed_trades[-1]["reason"], "HARD_STOP")

    async def test_no_double_sell_while_exit_pending(self):
        bot = self.make_bot(self.make_cfg(live_trading=True))
        self.add_ctx(bot, bid=1010.0, ask=1010.5)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 10.0, bot.clock())
        await bot.close_position("KRW-SOL", 1010.0, "TAKE_PROFIT")
        active = len([p for p in bot.pending.values() if p.active and p.side == "ask"])
        self.assertEqual(active, 1)
        await bot.close_position("KRW-SOL", 1009.0, "TRAILING_STOP")
        self.assertEqual(len([p for p in bot.pending.values() if p.side == "ask"]), 1)


# --------------------------------------------------------------------------
# 6. 모의 실행기
# --------------------------------------------------------------------------
class DryRunExecutorTests(BaseCase):
    async def test_dry_entry_does_not_call_http(self):
        cfg = self.make_cfg(live_trading=False, dry_slippage_bps=2.0)
        client = FakeClient(error=AssertionError("HTTP 호출이 발생했습니다"))
        bot = self.make_bot(cfg, client=client)
        ctx = self.add_ctx(bot)
        self.prime_signal(bot, ctx)
        await bot.evaluate_entry(ctx)
        self.assertEqual(client.calls, [])
        self.assertIn("KRW-SOL", bot.positions)
        pos = bot.positions["KRW-SOL"]
        self.assertAlmostEqual(pos.entry_price, 1000.5 * 1.0002, places=6)
        self.assertAlmostEqual(pos.qty, 100_000.0 / pos.entry_price, places=6)

    async def test_dry_exit_pnl_net_of_fees(self):
        cfg = self.make_cfg(dry_slippage_bps=0.0)
        bot = self.make_bot(cfg)
        ctx = self.add_ctx(bot, bid=1000.5, ask=1000.6)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 50.0, bot.clock())
        await bot.close_position("KRW-SOL", 1000.0, "TEST")
        self.assertEqual(bot.positions, {})
        trade = bot.closed_trades[-1]
        self.assertAlmostEqual(trade["gross_krw"], 0.0, places=6)
        self.assertAlmostEqual(trade["net_krw"], -(50 * 1000 * 0.0005 * 2), places=4)
        self.assertAlmostEqual(bot.realized_pnl_krw, -(50 * 1000 * 0.0005 * 2), places=4)

    async def test_dry_take_profit_is_about_17bp_net(self):
        cfg = self.make_cfg(dry_slippage_bps=0.0)
        bot = self.make_bot(cfg)
        ctx = self.add_ctx(bot, bid=1002.8, ask=1002.9)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 10.0, bot.clock())
        await bot.evaluate_exit(ctx)
        trade = bot.closed_trades[-1]
        self.assertEqual(trade["reason"], "TAKE_PROFIT")
        self.assertAlmostEqual(trade["net_bps"], 17.986, places=2)

    async def test_min_order_amount_rejected(self):
        cfg = self.make_cfg(live_trading=False, order_krw=1_000.0)
        bot = self.make_bot(cfg)
        res = await bot.executor.enter_price_order("KRW-SOL", 1_000.0, 1000.0)
        self.assertEqual(res.state, "rejected")
        self.assertTrue(bot.executor.sent_identifiers == {})


# --------------------------------------------------------------------------
# 7. 중복 주문 차단·불확실 대사
# --------------------------------------------------------------------------
class OrderSafetyTests(BaseCase):
    async def test_duplicate_identifier_blocked(self):
        cfg = self.make_cfg(live_trading=False)
        bot = self.make_bot(cfg)
        await bot.executor.enter_price_order("KRW-SOL", 100_000.0, 1000.0, identifier="FIXED-1")
        with self.assertRaises(ll.DuplicateIdentifierError):
            await bot.executor.enter_price_order("KRW-SOL", 100_000.0, 1000.0, identifier="FIXED-1")

    async def test_pending_blocks_second_entry(self):
        cfg = self.make_cfg(live_trading=True, entry_cooldown_sec=0.0)
        bot = self.make_bot(cfg)
        ctx = self.add_ctx(bot)
        self.prime_signal(bot, ctx)
        await bot.evaluate_entry(ctx)
        self.assertEqual(len([p for p in bot.pending.values() if p.active]), 1)
        self.assertTrue(bot.has_active_order("KRW-SOL"))
        # 쿨다운이 지나고 신호가 다시 와도, 미체결 주문이 있으면 재진입 금지
        self.clock.advance(10)
        self.prime_signal(bot, ctx)
        await bot.evaluate_entry(ctx)
        self.assertEqual(len([p for p in bot.pending.values() if p.active]), 1)

    async def test_position_blocks_reentry(self):
        bot = self.make_bot(self.make_cfg(entry_cooldown_sec=0.0))
        ctx = self.add_ctx(bot)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 10.0, bot.clock())
        self.prime_signal(bot, ctx, rise_bps=50.0)
        await bot.evaluate_entry(ctx)
        self.assertEqual(bot.pending, {})

    async def test_max_open_positions_counts_pending(self):
        cfg = self.make_cfg(live_trading=True, max_open_positions=1, entry_cooldown_sec=0.0)
        bot = self.make_bot(cfg)
        ctx1 = self.add_ctx(bot, "KRW-SOL")
        ctx2 = self.add_ctx(bot, "KRW-XRP")
        self.prime_signal(bot, ctx1)
        await bot.evaluate_entry(ctx1)
        self.prime_signal(bot, ctx2)
        await bot.evaluate_entry(ctx2)
        self.assertEqual(len(bot.pending), 1)
        self.assertEqual(bot.pending[list(bot.pending)[0]].market, "KRW-SOL")

    async def test_rejected_entry_clears_lock(self):
        handler = lambda method, url, content: FakeResponse(400, {"error": {"name": "insufficient_funds"}})
        cfg = self.make_cfg(live_trading=True, entry_cooldown_sec=0.0)
        bot = self.make_bot(cfg, handler=handler)
        ctx = self.add_ctx(bot)
        self.prime_signal(bot, ctx)
        await bot.evaluate_entry(ctx)
        self.assertFalse(bot.has_active_order("KRW-SOL"))
        self.assertEqual(bot.metrics["rejected"], 1)
        self.assertEqual(bot.positions, {})
        # 다음 신호에는 다시 시도할 수 있다(새 식별자)
        self.prime_signal(bot, ctx)
        await bot.evaluate_entry(ctx)
        self.assertEqual(len(bot.pending), 2)

    async def test_timeout_marks_uncertain_and_keeps_lock(self):
        cfg = self.make_cfg(live_trading=True, entry_cooldown_sec=0.0)
        bot = self.make_bot(cfg, error=TimeoutError("read timeout"))
        ctx = self.add_ctx(bot)
        self.prime_signal(bot, ctx)
        await bot.evaluate_entry(ctx)
        pendings = list(bot.pending.values())
        self.assertEqual(len(pendings), 1)
        self.assertEqual(pendings[0].state, "uncertain")
        self.assertTrue(bot.has_active_order("KRW-SOL"))
        self.assertEqual(bot.metrics["uncertain"], 1)
        # 재전송하지 않는다
        self.clock.advance(10)
        self.prime_signal(bot, ctx)
        await bot.evaluate_entry(ctx)
        self.assertEqual(len(bot.pending), 1)

    async def test_uncertain_marked_manual_after_stale(self):
        cfg = self.make_cfg(live_trading=True, uncertain_stale_sec=60.0)
        bot = self.make_bot(cfg, handler=lambda m, u, c: FakeResponse(500, {"error": "boom"}))
        ctx = self.add_ctx(bot)
        self.prime_signal(bot, ctx)
        await bot.evaluate_entry(ctx)
        pending = next(iter(bot.pending.values()))
        self.assertEqual(pending.state, "uncertain")
        self.wall.advance(120)
        self.clock.advance(5)
        await bot.reconcile_pending()
        self.assertTrue(pending.manual_reconcile)


# --------------------------------------------------------------------------
# 8. myOrder 체결 반영
# --------------------------------------------------------------------------
class PrivateFillTests(BaseCase):
    async def _open_pending(self, bot, market="KRW-SOL"):
        ctx = self.add_ctx(bot, market)
        self.prime_signal(bot, ctx)
        await bot.evaluate_entry(ctx)
        return ctx, next(p for p in bot.pending.values() if p.market == market)

    async def test_partial_trade_creates_position(self):
        bot = self.make_bot(self.make_cfg(live_trading=True, entry_cooldown_sec=0.0))
        ctx, pending = await self._open_pending(bot)
        await bot.handle_upbit_private(
            self.myorder_msg(ident=pending.identifier, state="trade", executed=0.4, avg_price=1000.4, remaining=0.6)
        )
        pos = bot.positions["KRW-SOL"]
        self.assertAlmostEqual(pos.qty, 0.4, places=9)
        self.assertAlmostEqual(pos.entry_price, 1000.4, places=9)
        self.assertEqual(pending.state, "open")
        self.assertTrue(bot.has_active_order("KRW-SOL"))

    async def test_done_finalizes_and_unlocks(self):
        bot = self.make_bot(self.make_cfg(live_trading=True, entry_cooldown_sec=0.0))
        ctx, pending = await self._open_pending(bot)
        await bot.handle_upbit_private(
            self.myorder_msg(ident=pending.identifier, state="trade", executed=0.4, avg_price=1000.4, remaining=0.6)
        )
        await bot.handle_upbit_private(
            self.myorder_msg(ident=pending.identifier, state="done", executed=1.0, avg_price=1000.5, remaining=0.0)
        )
        pos = bot.positions["KRW-SOL"]
        self.assertAlmostEqual(pos.qty, 1.0, places=9)
        self.assertAlmostEqual(pos.entry_price, 1000.5, places=9)
        self.assertEqual(pending.state, "done")
        self.assertTrue(pending.settled)
        self.assertFalse(bot.has_active_order("KRW-SOL"))

    async def test_cancel_with_partial_keeps_partial_position(self):
        bot = self.make_bot(self.make_cfg(live_trading=True, entry_cooldown_sec=0.0))
        ctx, pending = await self._open_pending(bot)
        await bot.handle_upbit_private(
            self.myorder_msg(ident=pending.identifier, state="trade", executed=0.6, avg_price=1000.0, remaining=0.4)
        )
        await bot.handle_upbit_private(
            self.myorder_msg(ident=pending.identifier, state="cancel", executed=0.6, avg_price=1000.0, remaining=0.0)
        )
        self.assertIn("KRW-SOL", bot.positions)
        self.assertAlmostEqual(bot.positions["KRW-SOL"].qty, 0.6, places=9)
        self.assertEqual(pending.state, "cancel")
        self.assertFalse(bot.has_active_order("KRW-SOL"))

    async def test_cancel_without_fill_leaves_no_position(self):
        bot = self.make_bot(self.make_cfg(live_trading=True, entry_cooldown_sec=0.0))
        ctx, pending = await self._open_pending(bot)
        await bot.handle_upbit_private(
            self.myorder_msg(ident=pending.identifier, state="cancel", executed=0.0, avg_price=0.0, remaining=0.0)
        )
        self.assertEqual(bot.positions, {})
        self.assertEqual(pending.state, "cancel")
        self.assertFalse(bot.has_active_order("KRW-SOL"))

    async def test_exit_fill_uses_actual_avg_price(self):
        bot = self.make_bot(self.make_cfg(live_trading=True, entry_cooldown_sec=0.0))
        ctx = self.add_ctx(bot, bid=1010.0, ask=1010.5)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 10.0, bot.clock())
        await bot.close_position("KRW-SOL", 1010.0, "TAKE_PROFIT")
        pending = next(p for p in bot.pending.values() if p.side == "ask")
        # 거래소가 실제 평균 1009.0에 체결했다고 알려옴 → 참조가(1010)가 아니라 실제가로 손익
        await bot.handle_upbit_private(
            self.myorder_msg(ident=pending.identifier, side="ASK", state="done",
                             executed=10.0, avg_price=1009.0, remaining=0.0)
        )
        self.assertEqual(bot.positions, {})
        self.assertEqual(pending.settled, True)
        trade = bot.closed_trades[-1]
        self.assertAlmostEqual(trade["exit_price"], 1009.0, places=9)
        expected = 10 * (1009.0 - 1000.0) - (10 * 1000.0 * 0.0005 + 10 * 1009.0 * 0.0005)
        self.assertAlmostEqual(bot.realized_pnl_krw, expected, places=4)

    async def test_partial_exit_realizes_only_sold_part(self):
        bot = self.make_bot(self.make_cfg(live_trading=True, entry_cooldown_sec=0.0))
        self.add_ctx(bot, bid=1010.0, ask=1010.5)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 10.0, bot.clock())
        await bot.close_position("KRW-SOL", 1010.0, "TAKE_PROFIT", qty=4.0)
        pending = next(p for p in bot.pending.values() if p.side == "ask")
        await bot.handle_upbit_private(
            self.myorder_msg(ident=pending.identifier, side="ASK", state="done",
                             executed=4.0, avg_price=1010.0, remaining=0.0)
        )
        self.assertIn("KRW-SOL", bot.positions)
        self.assertAlmostEqual(bot.positions["KRW-SOL"].qty, 6.0, places=9)
        expected = 4 * 10.0 - (4 * 1000.0 * 0.0005 + 4 * 1010.0 * 0.0005)
        self.assertAlmostEqual(bot.realized_pnl_krw, expected, places=4)

    async def test_duplicate_done_event_is_idempotent(self):
        bot = self.make_bot(self.make_cfg(live_trading=True, entry_cooldown_sec=0.0))
        self.add_ctx(bot, bid=1010.0, ask=1010.5)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 10.0, bot.clock())
        await bot.close_position("KRW-SOL", 1010.0, "TAKE_PROFIT")
        pending = next(p for p in bot.pending.values() if p.side == "ask")
        msg = self.myorder_msg(ident=pending.identifier, side="ASK", state="done",
                               executed=10.0, avg_price=1010.0, remaining=0.0)
        await bot.handle_upbit_private(msg)
        first = bot.realized_pnl_krw
        await bot.handle_upbit_private(msg)
        self.assertAlmostEqual(bot.realized_pnl_krw, first, places=6)

    async def test_short_key_message_is_parsed(self):
        bot = self.make_bot(self.make_cfg(live_trading=True, entry_cooldown_sec=0.0))
        ctx, pending = await self._open_pending(bot)
        short = {
            "ty": "myOrder", "cd": "KRW-SOL", "uid": "uuid-short", "ab": "BID", "s": "done",
            "ev": "2.0", "ap": "1001.0", "rv": "0", "id": pending.identifier, "p": "1001.0",
        }
        await bot.handle_upbit_private(short)
        self.assertAlmostEqual(bot.positions["KRW-SOL"].qty, 2.0, places=9)
        self.assertAlmostEqual(bot.positions["KRW-SOL"].entry_price, 1001.0, places=9)
        self.assertEqual(pending.state, "done")

    async def test_unknown_identifier_recorded_as_orphan(self):
        bot = self.make_bot(self.make_cfg(live_trading=True))
        await bot.handle_upbit_private(
            self.myorder_msg(ident="NOT-MINE", state="done", executed=1.0, avg_price=1000.0)
        )
        self.assertEqual(len(bot.orphan_fills), 1)
        self.assertEqual(bot.orphan_fills[0]["identifier"], "NOT-MINE")
        self.assertEqual(bot.positions, {})

    async def test_unknown_state_keeps_lock(self):
        bot = self.make_bot(self.make_cfg(live_trading=True, entry_cooldown_sec=0.0))
        ctx, pending = await self._open_pending(bot)
        await bot.handle_upbit_private(
            self.myorder_msg(ident=pending.identifier, state="weird", executed=0.0, avg_price=0.0)
        )
        self.assertEqual(pending.state, "uncertain")
        self.assertTrue(bot.has_active_order("KRW-SOL"))


# --------------------------------------------------------------------------
# 9. 대사·상태 파일
# --------------------------------------------------------------------------
class ReconcileAndStateTests(BaseCase):
    async def test_reconcile_adopts_done_order(self):
        ident = "LLE-RECON"

        def handler(method, url, content):
            if method == "GET" and "/v1/order" in url:
                return FakeResponse(200, {
                    "uuid": "uuid-recon", "identifier": ident, "state": "done",
                    "executed_volume": 1.0, "avg_price": 1000.0, "remaining_volume": 0.0,
                })
            return FakeResponse(200, {})

        cfg = self.make_cfg(live_trading=True)
        bot = self.make_bot(cfg, handler=handler)
        self.add_ctx(bot)
        pending = ll.PendingOrder(
            identifier=ident, market="KRW-SOL", side="bid", ord_type="price",
            request_krw=100_000.0, state="uncertain", uuid="uuid-recon",
            created_ts=bot.clock(), created_wall=bot.wall_clock(), updated_ts=bot.clock(),
        )
        bot.pending[ident] = pending
        bot.market_pending["KRW-SOL"] = ident
        bot.clock.advance(5)
        await bot.reconcile_pending()
        self.assertEqual(pending.state, "done")
        self.assertIn("KRW-SOL", bot.positions)
        self.assertFalse(bot.has_active_order("KRW-SOL"))

    async def test_reconcile_partial_fill_adopted_from_rest(self):
        ident = "LLE-PART"

        def handler(method, url, content):
            return FakeResponse(200, {
                "uuid": "uuid-part", "identifier": ident, "state": "wait",
                "executed_volume": 0.3, "avg_price": 1000.0, "remaining_volume": 0.7,
            })

        bot = self.make_bot(self.make_cfg(live_trading=True), handler=handler)
        self.add_ctx(bot)
        pending = ll.PendingOrder(
            identifier=ident, market="KRW-SOL", side="bid", ord_type="price",
            state="open", uuid="uuid-part", created_ts=bot.clock(),
            created_wall=bot.wall_clock(), updated_ts=bot.clock(),
        )
        bot.pending[ident] = pending
        bot.market_pending["KRW-SOL"] = ident
        bot.clock.advance(5)
        await bot.reconcile_pending()
        self.assertIn("KRW-SOL", bot.positions)
        self.assertAlmostEqual(bot.positions["KRW-SOL"].qty, 0.3, places=9)
        self.assertEqual(pending.state, "open")

    async def test_reconcile_market_buy_restores_entry_price_from_trades(self):
        """업비트 시장가 매수(ord_type=price) done 응답엔 avg_price가 없다 → trades 가중평균으로 진입 평단 복원"""
        ident = "LLE-MKT-TRADES"

        def handler(method, url, content):
            return FakeResponse(200, {
                "uuid": "uuid-mkt", "identifier": ident, "state": "done", "ord_type": "price",
                "price": "100000.0", "executed_volume": "100.0", "remaining_volume": "0.0",
                "trades": [
                    {"volume": "60.0", "price": "990.0"},
                    {"volume": "40.0", "price": "1015.0"},
                ],
            })

        bot = self.make_bot(self.make_cfg(live_trading=True), handler=handler)
        self.add_ctx(bot)
        pending = ll.PendingOrder(
            identifier=ident, market="KRW-SOL", side="bid", ord_type="price",
            request_krw=100_000.0, state="uncertain", uuid="uuid-mkt",
            created_ts=bot.clock(), created_wall=bot.wall_clock(), updated_ts=bot.clock(),
        )
        bot.pending[ident] = pending
        bot.market_pending["KRW-SOL"] = ident
        bot.clock.advance(5)
        await bot.reconcile_pending()
        pos = bot.positions.get("KRW-SOL")
        self.assertIsNotNone(pos, "시장가 매수 대사가 포지션을 만들지 못함(entry_price_missing)")
        self.assertAlmostEqual(pos.entry_price, (60 * 990.0 + 40 * 1015.0) / 100.0, places=6)
        self.assertAlmostEqual(pos.qty, 100.0, places=9)
        self.assertFalse(bot.has_active_order("KRW-SOL"))

    async def test_reconcile_market_buy_entry_price_falls_back_to_price_over_volume(self):
        """trades 배열이 비어 있으면 시장가 매수의 price(투입 원화) / executed_volume으로 진입 평단 복원"""
        ident = "LLE-MKT-NOTRADES"

        def handler(method, url, content):
            return FakeResponse(200, {
                "uuid": "uuid-mkt2", "identifier": ident, "state": "done", "ord_type": "price",
                "price": "100000.0", "executed_volume": "80.0", "remaining_volume": "0.0",
                "trades": [],
            })

        bot = self.make_bot(self.make_cfg(live_trading=True), handler=handler)
        self.add_ctx(bot)
        pending = ll.PendingOrder(
            identifier=ident, market="KRW-SOL", side="bid", ord_type="price",
            request_krw=100_000.0, state="uncertain", uuid="uuid-mkt2",
            created_ts=bot.clock(), created_wall=bot.wall_clock(), updated_ts=bot.clock(),
        )
        bot.pending[ident] = pending
        bot.market_pending["KRW-SOL"] = ident
        bot.clock.advance(5)
        await bot.reconcile_pending()
        pos = bot.positions.get("KRW-SOL")
        self.assertIsNotNone(pos, "trades 비어 있을 때 시장가 매수 평단 복원 실패")
        self.assertAlmostEqual(pos.entry_price, 100_000.0 / 80.0, places=6)
        self.assertAlmostEqual(pos.qty, 80.0, places=9)

    def test_resolve_order_avg_price_prefers_avg_price_and_ignores_bad_rows(self):
        """순수 함수: avg_price 우선, 비정상 trades 행 무시, 매도는 price/volume 폴백 금지"""
        self.assertAlmostEqual(
            ll.resolve_order_avg_price({"avg_price": "1000.0", "trades": [{"volume": "1", "price": "9"}]},
                                       side="bid", ord_type="price", executed_qty=1.0),
            1000.0, places=9)
        self.assertAlmostEqual(
            ll.resolve_order_avg_price({"trades": [{"volume": "0", "price": "1000"},
                                                   {"volume": "2", "price": "1000.0"},
                                                   {"volume": "x", "price": "1"},
                                                   "bad-row"]},
                                       side="bid", ord_type="price", executed_qty=2.0),
            1000.0, places=9)
        # 시장가 매도(market)는 price 필드가 없어 폴백하지 않는다(0.0 → 호출측 fail-closed)
        self.assertEqual(
            ll.resolve_order_avg_price({"price": "100000.0", "trades": []},
                                       side="ask", ord_type="market", executed_qty=100.0),
            0.0)
        self.assertEqual(ll.resolve_order_avg_price(None, side="bid", ord_type="price", executed_qty=1.0), 0.0)

    def test_resolve_order_avg_price_third_fallback_only_for_market_buy(self):
        """③ price/executed_volume 복원은 '시장가 매수(ord_type="price"·bid)'에만 적용한다(제미나이 최종 리뷰).

        지정가·최유리 주문의 price는 '단가'라서 나누면 평단이 1/n로 왜곡된다.
        """
        # 지정가 매수: price는 단가(10,000원) → 폴백 금지
        self.assertEqual(
            ll.resolve_order_avg_price({"price": "10000", "ord_type": "limit", "trades": []},
                                       side="bid", ord_type="limit", executed_qty=2.0),
            0.0)
        # ord_type 미상: 단가/투입금액 구분 불가 → 폴백 금지(fail-closed)
        self.assertEqual(
            ll.resolve_order_avg_price({"price": "10000", "trades": []},
                                       side="bid", ord_type="", executed_qty=2.0),
            0.0)
        # 시장가 매수는 기존처럼 투입 원화/체결수량으로 복원
        self.assertAlmostEqual(
            ll.resolve_order_avg_price({"price": "100000", "trades": []},
                                       side="bid", ord_type="price", executed_qty=80.0),
            1250.0, places=9)
        # 매도는 ord_type이 price여도 복원하지 않는다
        self.assertEqual(
            ll.resolve_order_avg_price({"price": "100000", "trades": []},
                                       side="ask", ord_type="price", executed_qty=80.0),
            0.0)

    async def test_exit_fill_without_position_is_logged_not_applied(self):
        bot = self.make_bot(self.make_cfg(live_trading=True))
        ident = "LLX-ORPHAN"
        pending = ll.PendingOrder(
            identifier=ident, market="KRW-SOL", side="ask", ord_type="market",
            request_qty=1.0, reason="TEST", state="open", created_ts=bot.clock(),
            created_wall=bot.wall_clock(), updated_ts=bot.clock(),
        )
        bot.pending[ident] = pending
        await bot.handle_upbit_private(
            self.myorder_msg(ident=ident, side="ASK", state="done", executed=1.0, avg_price=1000.0)
        )
        self.assertEqual(bot.realized_pnl_krw, 0.0)
        self.assertGreaterEqual(bot.metrics["errors"], 1)

    async def test_reconcile_not_found_twice_releases_lock(self):
        cfg = self.make_cfg(live_trading=True)
        bot = self.make_bot(cfg, handler=lambda m, u, c: FakeResponse(
            404, {"error": {"name": "order_not_found", "message": "주문을 찾지 못했습니다."}}
        ))
        self.add_ctx(bot)
        ident = "LLE-GONE"
        pending = ll.PendingOrder(
            identifier=ident, market="KRW-SOL", side="bid", ord_type="price",
            state="submitting", created_ts=bot.clock(), created_wall=bot.wall_clock(), updated_ts=bot.clock(),
        )
        bot.pending[ident] = pending
        bot.market_pending["KRW-SOL"] = ident
        bot.clock.advance(5)
        await bot.reconcile_pending()
        self.assertTrue(bot.has_active_order("KRW-SOL"))  # 1회차는 보류
        bot.clock.advance(5)
        await bot.reconcile_pending()
        self.assertEqual(pending.state, "rejected")
        self.assertFalse(bot.has_active_order("KRW-SOL"))

    async def test_reconcile_makes_no_live_calls_in_dry_mode(self):
        cfg = self.make_cfg(live_trading=False)
        client = FakeClient(error=AssertionError("모의 모드에서 HTTP 호출"))
        bot = self.make_bot(cfg, client=client)
        self.add_ctx(bot)
        ident = "LLE-DRY"
        pending = ll.PendingOrder(
            identifier=ident, market="KRW-SOL", side="bid", ord_type="price",
            state="uncertain", created_ts=bot.clock(), created_wall=bot.wall_clock(), updated_ts=bot.clock(),
        )
        bot.pending[ident] = pending
        bot.clock.advance(5)
        await bot.reconcile_pending()
        self.assertEqual(client.calls, [])

    def test_state_path_guard(self):
        for forbidden in ("bot_state_upbit.json", "bot_state_upbit_dry.json", "/tmp/bot_state_nh.json"):
            with self.subTest(path=forbidden):
                with self.assertRaises(ValueError):
                    ll.StateStore(forbidden)

    def test_state_roundtrip_keeps_position_and_lock(self):
        cfg = self.make_cfg(live_trading=True, state_path=os.path.join(self.tmpdir, "s.json"))
        bot = self.make_bot(cfg)
        self.add_ctx(bot)
        bot.positions["KRW-SOL"] = ll.PositionState("KRW-SOL", 1000.0, 3.0, bot.clock(), entry_wall_ts=bot.wall_clock())
        pending = ll.PendingOrder(
            identifier="LLE-P", market="KRW-XRP", side="bid", ord_type="price",
            state="uncertain", created_ts=bot.clock(), created_wall=bot.wall_clock(), updated_ts=bot.clock(),
        )
        bot.pending["LLE-P"] = pending
        bot.market_pending["KRW-XRP"] = "LLE-P"
        bot.realized_pnl_krw = 1234.0
        bot.save_state()

        bot2 = self.make_bot(cfg)
        bot2.load_state()
        self.assertAlmostEqual(bot2.realized_pnl_krw, 1234.0)
        self.assertAlmostEqual(bot2.positions["KRW-SOL"].qty, 3.0)
        restored = bot2.pending["LLE-P"]
        self.assertEqual(restored.state, "uncertain")  # 재시작 시 잠금 유지
        self.assertTrue(restored.active)
        self.assertTrue(bot2.has_active_order("KRW-XRP"))

    def test_state_file_is_independent_of_live_bot(self):
        cfg = ll.BotConfig(live_trading=True)
        path = pathlib.Path(cfg.state_file())
        self.assertNotIn(path.name, ll.FORBIDDEN_STATE_BASENAMES)
        self.assertTrue(path.name.startswith("scalper_state_lead_lag"))


# --------------------------------------------------------------------------
# 10. 1000배수 리디노미네이션 매핑·가격 정규화 (v2-1)
# --------------------------------------------------------------------------
class LeaderSymbolMappingTests(unittest.TestCase):
    def test_brief_mapping_complete(self):
        expected = {
            "PEPE": "1000pepeusdt",
            "SHIB": "1000shibusdt",
            "BONK": "1000bonkusdt",
            "FLOKI": "1000flokiusdt",
            "LUNC": "1000luncusdt",
            "XEC": "1000xecusdt",
            "SATS": "1000satsusdt",
            "RATS": "1000ratsusdt",
            "CAT": "1000catusdt",
        }
        for coin, symbol in expected.items():
            with self.subTest(coin=coin):
                self.assertEqual(ll.leader_symbol_for(coin), symbol)
                self.assertEqual(ll.leader_symbol_for(coin.lower()), symbol)

    def test_unmapped_coin_falls_back_to_lower_usdt(self):
        self.assertEqual(ll.leader_symbol_for("SOL"), "solusdt")
        self.assertEqual(ll.leader_symbol_for(" eth "), "ethusdt")

    def test_empty_coin_raises(self):
        for bad in ("", "   ", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ll.leader_symbol_for(bad)  # type: ignore[arg-type]

    def test_scale_reads_redonomination_multiplier(self):
        self.assertEqual(ll.leader_price_scale("1000pepeusdt"), 1000.0)
        self.assertEqual(ll.leader_price_scale("1000SATSUSDT"), 1000.0)
        self.assertEqual(ll.leader_price_scale("10000ladysusdt"), 10000.0)

    def test_scale_is_one_for_plain_symbols(self):
        for symbol in ("solusdt", "1inchusdt", "btcusdt", "", None):
            with self.subTest(symbol=symbol):
                self.assertEqual(ll.leader_price_scale(symbol), 1.0)  # type: ignore[arg-type]

    def test_normalize_price_1000_contract(self):
        # 1000PEPEUSDT 체결가 0.012345 → 현물 환산 0.000012345
        self.assertAlmostEqual(ll.normalize_leader_price("1000pepeusdt", 0.012345), 0.000012345, places=15)
        self.assertAlmostEqual(ll.normalize_leader_price("solusdt", 123.45), 123.45, places=9)

    def test_normalization_keeps_lead_bps(self):
        """1000배수 정규화는 비율(bp) 계산을 바꾸지 않는다."""
        t0 = 1_700_000_000_000
        raw = [(t0, 0.0100), (t0 + 400, 0.0102)]
        scaled = [(ts, ll.normalize_leader_price("1000pepeusdt", px)) for ts, px in raw]
        self.assertAlmostEqual(
            ll.compute_lead_bps(scaled, 500), ll.compute_lead_bps(raw, 500), places=9
        )


# --------------------------------------------------------------------------
# 11. 1초 taker 매수주도 필터 (v2-2)
# --------------------------------------------------------------------------
class TakerFlowTests(unittest.TestCase):
    def test_ratio_and_amounts(self):
        flow = ll.taker_flow([(10.0, 70_000.0, True), (10.1, 30_000.0, False)], 10.5, 1.0)
        self.assertIsNotNone(flow)
        self.assertAlmostEqual(flow["buy_krw"], 70_000.0)
        self.assertAlmostEqual(flow["sell_krw"], 30_000.0)
        self.assertAlmostEqual(flow["ratio"], 0.7, places=9)
        self.assertEqual(flow["trades"], 2.0)

    def test_window_excludes_old_trades(self):
        flow = ll.taker_flow([(8.0, 90_000.0, True), (9.8, 10_000.0, True), (9.9, 10_000.0, False)], 10.0, 1.0)
        self.assertAlmostEqual(flow["total_krw"], 20_000.0)
        self.assertAlmostEqual(flow["ratio"], 0.5, places=9)

    def test_future_and_invalid_rows_ignored(self):
        flow = ll.taker_flow(
            [(10.5, 50_000.0, True), (9.9, -1.0, True), (9.9, float("nan"), True), (9.9, 10_000.0, True)],
            10.0, 1.0,
        )
        self.assertEqual(flow["trades"], 1.0)
        self.assertAlmostEqual(flow["ratio"], 1.0)

    def test_empty_or_zero_window_returns_none(self):
        self.assertIsNone(ll.taker_flow([], 10.0, 1.0))
        self.assertIsNone(ll.taker_flow([(9.9, 10_000.0, True)], 10.0, 0.0))
        self.assertIsNone(ll.taker_flow([(9.9, 0.0, True)], 10.0, 1.0))


class TakerEntryGateTests(unittest.TestCase):
    TICKS = [(1_700_000_000_000, 100.0), (1_700_000_000_400, 100.2)]

    def verdict(self, *, trades, now_mono=0.5, cfg=None):
        return ll.evaluate_entry_signal(
            leader_ticks=self.TICKS, leader_age_ms=50, best_bid=1000.0, best_ask=1000.5,
            obi=0.5, book_units=15, quote_age_ms=0,
            cfg=cfg or ll.BotConfig(order_krw=100_000.0),
            ask_depth_krw=2_000_000.0, required_depth_krw=300_000.0,
            recent_trades=trades, now_mono=now_mono,
        )

    def test_default_config_enables_gate(self):
        cfg = ll.BotConfig()
        self.assertTrue(cfg.require_taker_buy_ratio)
        self.assertAlmostEqual(cfg.min_taker_buy_ratio, 0.65)
        self.assertAlmostEqual(cfg.taker_window_sec, 1.0)

    def test_pass_when_buy_dominant(self):
        d = self.verdict(trades=[(0.0, 70_000.0, True), (0.0, 30_000.0, False)])
        self.assertTrue(d.passed, d.reasons)
        self.assertAlmostEqual(d.taker_buy_ratio, 0.7, places=9)

    def test_block_when_sell_heavy(self):
        d = self.verdict(trades=[(0.0, 40_000.0, True), (0.0, 60_000.0, False)])
        self.assertFalse(d.passed)
        self.assertIn("매수주도부족", d.reasons)
        self.assertAlmostEqual(d.taker_buy_ratio, 0.4, places=9)

    def test_boundary_exactly_threshold_passes(self):
        d = self.verdict(trades=[(0.0, 65_000.0, True), (0.0, 35_000.0, False)])
        self.assertTrue(d.passed, d.reasons)

    def test_block_when_sample_too_small(self):
        d = self.verdict(trades=[(0.0, 9_000.0, True)])
        self.assertFalse(d.passed)
        self.assertIn("체결표본부족", d.reasons)

    def test_block_when_no_trades(self):
        d = self.verdict(trades=[])
        self.assertFalse(d.passed)
        self.assertIn("체결표본부족", d.reasons)
        d2 = ll.evaluate_entry_signal(
            leader_ticks=self.TICKS, leader_age_ms=50, best_bid=1000.0, best_ask=1000.5,
            obi=0.5, book_units=15, quote_age_ms=0, cfg=ll.BotConfig(),
            ask_depth_krw=2_000_000.0, required_depth_krw=300_000.0,
        )
        self.assertFalse(d2.passed)
        self.assertIn("체결표본부족", d2.reasons)

    def test_stale_trades_outside_window_block(self):
        d = self.verdict(trades=[(0.0, 80_000.0, True), (0.0, 20_000.0, False)], now_mono=5.0)
        self.assertFalse(d.passed)
        self.assertIn("체결표본부족", d.reasons)

    def test_gate_can_be_disabled(self):
        d = self.verdict(trades=[], cfg=ll.BotConfig(require_taker_buy_ratio=False))
        self.assertTrue(d.passed, d.reasons)
        self.assertIsNone(d.taker_buy_ratio)

    def test_threshold_tunable(self):
        cfg = ll.BotConfig(min_taker_buy_ratio=0.75)
        d = self.verdict(trades=[(0.0, 70_000.0, True), (0.0, 30_000.0, False)], cfg=cfg)
        self.assertFalse(d.passed)
        self.assertIn("매수주도부족", d.reasons)


class LeaderScalingInBotTests(BaseCase):
    async def test_initialize_universe_maps_symbols_and_scale(self):
        def handler(method, url, content):
            if "/v1/market/all" in url:
                return FakeResponse(200, [
                    {"market": "KRW-PEPE"}, {"market": "KRW-SOL"}, {"market": "KRW-USDT"},
                ])
            if "/v1/ticker" in url:
                return FakeResponse(200, [
                    {"market": "KRW-PEPE", "acc_trade_price_24h": 9e9, "trade_price": 0.000012, "signed_change_rate": 0.12},
                    {"market": "KRW-SOL", "acc_trade_price_24h": 5e9, "trade_price": 123.4, "signed_change_rate": -0.03},
                    {"market": "KRW-USDT", "acc_trade_price_24h": 9.9e9, "trade_price": 1400.0, "signed_change_rate": 0.0},
                ])
            return FakeResponse(404, {"error": "unexpected"})

        bot = self.make_bot(handler=handler)
        markets = await bot.initialize_universe()
        self.assertEqual(markets, ["KRW-PEPE", "KRW-SOL"])
        self.assertNotIn("KRW-USDT", bot.contexts)
        pepe = bot.contexts["KRW-PEPE"]
        self.assertEqual(pepe.leader_symbol, "1000pepeusdt")
        self.assertEqual(pepe.leader_scale, 1000.0)
        self.assertEqual(bot.contexts["KRW-SOL"].leader_scale, 1.0)
        self.assertEqual(bot.leader_to_market["1000pepeusdt"], "KRW-PEPE")

    async def test_leader_tick_is_normalized_before_lead_bps(self):
        bot = self.make_bot()
        ctx = ll.MarketContext(upbit_market="KRW-PEPE", leader_symbol="1000pepeusdt", leader_scale=1000.0)
        bot.contexts["KRW-PEPE"] = ctx
        bot.leader_to_market["1000pepeusdt"] = "KRW-PEPE"
        now_ms = int(bot.wall_clock() * 1000)
        bot.handle_leader_tick("1000pepeusdt", now_ms - 400, 0.012000)
        bot.handle_leader_tick("1000pepeusdt", now_ms - 50, 0.012024)  # +20bp
        self.assertAlmostEqual(ctx.leader_ticks[-1][1], 0.000012024, places=15)
        self.assertEqual(bot.metrics["leader_ticks_scaled"], 2)
        lead = ll.compute_lead_bps(list(ctx.leader_ticks), bot.cfg.lead_window_ms)
        self.assertAlmostEqual(lead, 20.0, places=6)

    async def test_plain_symbol_tick_not_scaled(self):
        bot = self.make_bot()
        ctx = self.add_ctx(bot)
        now_ms = int(bot.wall_clock() * 1000)
        bot.handle_leader_tick("solusdt", now_ms, 123.45)
        self.assertAlmostEqual(ctx.leader_ticks[-1][1], 123.45, places=9)
        self.assertEqual(bot.metrics["leader_ticks_scaled"], 0)


class TakerGateInBotTests(BaseCase):
    async def test_sell_heavy_flow_blocks_entry(self):
        bot = self.make_bot(self.make_cfg(entry_cooldown_sec=0.0))
        ctx = self.add_ctx(bot)
        self.prime_signal(bot, ctx, taker_buy_krw=10_000.0, taker_sell_krw=90_000.0)
        await bot.evaluate_entry(ctx)
        self.assertEqual(bot.positions, {})
        self.assertEqual(bot.pending, {})
        self.assertEqual(bot.metrics["signals_passed"], 0)
        self.assertEqual(bot.metrics["taker_blocked"], 1)

    async def test_buy_dominant_flow_allows_entry(self):
        bot = self.make_bot(self.make_cfg(entry_cooldown_sec=0.0))
        ctx = self.add_ctx(bot)
        self.prime_signal(bot, ctx, taker_buy_krw=75_000.0, taker_sell_krw=25_000.0)
        await bot.evaluate_entry(ctx)
        self.assertIn("KRW-SOL", bot.positions)
        self.assertEqual(bot.metrics["signals_passed"], 1)

    async def test_empty_trade_buffer_blocks_entry(self):
        bot = self.make_bot(self.make_cfg(entry_cooldown_sec=0.0))
        ctx = self.add_ctx(bot)
        self.prime_signal(bot, ctx)
        ctx.recent_trades.clear()
        await bot.evaluate_entry(ctx)
        self.assertEqual(bot.positions, {})
        self.assertEqual(bot.metrics["taker_sample_blocked"], 1)

    async def test_trade_messages_fill_taker_ratio(self):
        bot = self.make_bot()
        ctx = self.add_ctx(bot)
        self.clock.advance(1.0)
        await bot.handle_upbit_public({"ty": "trade", "cd": "KRW-SOL", "tp": 1000.0, "tv": 10.0, "ab": "BID"})
        await bot.handle_upbit_public({"ty": "trade", "cd": "KRW-SOL", "tp": 1000.0, "tv": 5.0, "ab": "ASK"})
        self.assertAlmostEqual(ctx.taker_buy_ratio, 10_000.0 / 15_000.0, places=9)
        self.assertAlmostEqual(ctx.trade_buy_krw_1s, 10_000.0)
        self.assertAlmostEqual(ctx.trade_sell_krw_1s, 5_000.0)
        # 1초 넘게 지난 체결은 평가지점에서 제외된다
        self.clock.advance(2.0)
        self.assertIsNone(ll.taker_flow(ctx.recent_trades, bot.clock(), bot.cfg.taker_window_sec))


# --------------------------------------------------------------------------
# 12. 설정·CLI
# --------------------------------------------------------------------------
class ConfigTests(unittest.TestCase):
    def test_default_is_dry_run(self):
        self.assertFalse(ll.BotConfig().live_trading)

    def test_validate_flags_low_order_and_fee_edge(self):
        cfg = ll.BotConfig(order_krw=1_000.0, take_profit_bps=8.0)
        messages = [m for level, m in cfg.validate() if level in ("error", "warn")]
        joined = " | ".join(messages)
        self.assertIn("최소 주문", joined)
        self.assertIn("기대값", joined)

    def test_live_without_keys_is_error(self):
        cfg = ll.BotConfig(live_trading=True, access_key="", secret_key="")
        self.assertTrue(any(level == "error" for level, _ in cfg.validate()))

    def test_parse_args_defaults(self):
        args = ll.parse_args([])
        self.assertEqual(args.lead_feed, "binance")
        self.assertEqual(args.duration, 0.0)
        self.assertFalse(args.live)

    def test_leader_symbol_overrides(self):
        self.assertEqual(ll.LEADER_SYMBOL_OVERRIDES["PEPE"], "1000pepeusdt")
        self.assertEqual(ll.LEADER_SYMBOL_OVERRIDES["CAT"], "1000catusdt")

    def test_validate_flags_bad_taker_settings(self):
        for kwargs in (
            {"taker_window_sec": 0.0},
            {"min_taker_buy_ratio": 0.0},
            {"min_taker_buy_ratio": 1.5},
            {"min_taker_sample_krw": -1.0},
        ):
            with self.subTest(kwargs=kwargs):
                errors = [m for level, m in ll.BotConfig(**kwargs).validate() if level == "error"]
                self.assertTrue(errors, kwargs)

    def test_env_overrides_taker_filter(self):
        with unittest.mock.patch.dict(os.environ, {
            "TAKER_FILTER": "0",
            "TAKER_WINDOW_SEC": "2.5",
            "MIN_TAKER_BUY_RATIO": "0.7",
            "MIN_TAKER_SAMPLE_KRW": "25000",
        }):
            cfg = ll.build_config_from_env(ll.parse_args([]))
        self.assertFalse(cfg.require_taker_buy_ratio)
        self.assertAlmostEqual(cfg.taker_window_sec, 2.5)
        self.assertAlmostEqual(cfg.min_taker_buy_ratio, 0.7)
        self.assertAlmostEqual(cfg.min_taker_sample_krw, 25_000.0)

    def test_env_bad_number_falls_back(self):
        with unittest.mock.patch.dict(os.environ, {"MIN_TAKER_BUY_RATIO": "abc"}):
            cfg = ll.build_config_from_env(ll.parse_args([]))
        self.assertAlmostEqual(cfg.min_taker_buy_ratio, ll.BotConfig.min_taker_buy_ratio)


if __name__ == "__main__":
    unittest.main(verbosity=2)
