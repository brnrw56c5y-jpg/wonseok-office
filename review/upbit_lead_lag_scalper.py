"""
업비트 Lead-Lag + OBI 스캘퍼 (독립 모듈 · 실전 미접목 · 2026-12-02)

제미나이 「Upbit Pro Lead-Lag & OBI Scalping Bot」 원안을 바탕으로, 실전 봇
(`upbit_auto_scanner_trader.py`, systemd `trading-bot-upbit.service`)에 붙이지 않고
**완전히 독립된 모듈**로 정리·보완한 것이다.

안전 경계
---------
1. 기본값은 `LIVE_TRADING=0`(Dry-Run/모의). 실주문은 `LIVE_TRADING=1` + 키가 있어야만 나간다.
2. 실전 봇의 상태 파일(`bot_state_upbit.json` / `bot_state_upbit_dry.json`)과 서비스는
   읽지도 쓰지도 않는다. 이 모듈의 상태는 `scalper_state_lead_lag*.json` 하나뿐이며,
   `StateStore`가 실전 봇 파일명을 경로로 받으면 **ValueError로 거부**한다.
3. 15분/1시간 캔들·이동평균 등 실전 봇의 판단 재료를 공유하지 않는다. 이 모듈은
   초 단위 리드-래그 신호, 호가 불균형(OBI), 스프레드, 그리고 자체 포지션 상태만 쓴다.
4. 주문은 `identifier`로 1건 1식별자. 같은 식별자를 다시 보내지 못하게 실행기에서 막고,
   응답을 못 받은 주문은 `uncertain`으로 잠가 재주문·슬롯 해제를 하지 않는다(수동 대사).

원안에서 보완한 것
------------------
- `myOrder`(UP_PRIV) 실시간 이벤트로 **실제 체결 수량·평균가·상태**를 반영한다.
  부분체결 → 포지션 즉시 생성/수량 갱신, `done` → 확정, `cancel`/`prevented` → 부분분만 남기고 정리.
  추적하지 않는 주문의 체결은 조용히 버리지 않고 `[미추적체결]`로 남긴다.
- `submitting`/`uncertain` 주문은 REST 재조회로 대사하고, 확인되지 않으면 잠금을 유지한 채
  `[수동대사필요]`로 넘긴다(추측 채택·자동 재전송 금지).
- 진입/청산 주문의 예외(타임아웃·전송오류·5xx)를 `uncertain`으로 분류해 중복 주문을 막는다.
- 호가 단위 라운딩을 `Decimal`로 계산해 부동소수 경계 오차를 없앤다.
- 시세 지연(`stale_quote_ms`)·리드 신호 지연(`max_lead_age_ms`)·호가 5단 미만·호가 깊이 부족·
  리드 과열(데이터 오류 방지) 게이트를 추가했다.
- 킬스위치는 실현손익뿐 아니라 **미실현 평가손익까지** 합산해 판정한다(보수적).
- 리드 피드(선행 거래소)를 교체 가능하게 분리했다: `binance`(원안 기본) / `bybit`(대체 검증용).
- **1000배수 리디노미네이션 심볼 매핑**: 바이낸스/바이비트가 `1000PEPEUSDT`처럼 1000개를
  1계약으로 묶어 상장한 종목은 심볼만 바꿔 구독하면 가격이 현물의 1000배로 들어온다.
  `leader_symbol_for()`가 심볼을 매핑하고(원안은 소문자+usdt만 붙였음), `leader_price_scale()`이
  배수를 읽어 수신 가격을 1/1000로 정규화한다(상승률 bp는 비율이라 영향 없음, 로그·비교용 가격이 일치).
- **1초 taker 매수주도 필터**: 업비트 체결 틱 버퍼에서 최근 `taker_window_sec`(기본 1초) 동안의
  **taker 매수 체결 금액 비율**이 `min_taker_buy_ratio`(기본 0.65) 이상일 때만 진입한다.
  표본이 `min_taker_sample_krw`보다 적으면 판정하지 않고 진입을 막는다(가짜 펌핑·매도폭탄 직전
  추격 진입 차단, fail-closed). `require_taker_buy_ratio=0`으로 끌 수 있다.
- **시장가 매수 REST 대사 평단 복원(부이 #426)**: 업비트 시장가 매수(`ord_type="price"`) 완료 응답에는
  `avg_price`가 없고 총 주문금액(`price`)과 `trades` 배열만 온다. `reconcile_pending()`은
  `resolve_order_avg_price()`로 ① trades 거래량 가중평균 ② 비어 있으면 `price / executed_volume`
  순서로 진입 평단을 복원한다(못 하면 `entry_price_missing`으로 체결·포지션이 누락됐다).

의존성
------
    pip install "httpx[http2]" websockets PyJWT orjson
설치돼 있지 않아도 모듈 import와 순수 로직 단위테스트는 동작하고, 실제 네트워크 경로를
쓸 때만 명확한 안내와 함께 실패한다.

실행
----
    # 모의(기본): 실제 시세만 연결, 주문은 가상 체결
    python3 upbit_lead_lag_scalper.py --duration 30 --top-n 10

    # 선행 피드 교체(바이낸스 접속이 막힌 환경의 파이프라인 검증용)
    python3 upbit_lead_lag_scalper.py --duration 30 --lead-feed bybit

    # 실전은 환경변수로만 (권장하지 않음, 별도 검토 후)
    LIVE_TRADING=1 UPBIT_ACCESS_KEY=... UPBIT_SECRET_KEY=... python3 upbit_lead_lag_scalper.py

    # 1초 taker 매수주도 필터 조정(기본값: 켜짐·1초·0.65·표본 1만원)
    TAKER_FILTER=0 MIN_TAKER_BUY_RATIO=0.70 TAKER_WINDOW_SEC=1.0 MIN_TAKER_SAMPLE_KRW=10000 \
        python3 upbit_lead_lag_scalper.py --duration 30
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import os
import pathlib
import re
import signal
import sys
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_UP, Decimal, InvalidOperation
from typing import Any, Deque, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlencode

# --------------------------------------------------------------------------
# 선택 의존성 (없으면 import는 되고, 네트워크 경로에서만 안내 후 실패)
# --------------------------------------------------------------------------
try:  # pragma: no cover - 환경 의존
    import httpx
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

try:  # pragma: no cover
    import jwt
except Exception:  # pragma: no cover
    jwt = None  # type: ignore[assignment]

try:  # pragma: no cover
    import websockets
except Exception:  # pragma: no cover
    websockets = None  # type: ignore[assignment]

try:  # pragma: no cover
    import orjson as _orjson
except Exception:  # pragma: no cover
    _orjson = None


def json_loads(data: Any) -> Any:
    if _orjson is not None:
        return _orjson.loads(data)
    return json.loads(data)


def json_dumps(data: Any) -> str:
    if _orjson is not None:
        return _orjson.dumps(data).decode("utf-8")
    return json.dumps(data, separators=(",", ":"))


log = logging.getLogger("upbit_lead_lag")

_WARN_THROTTLE_TS: Dict[str, float] = {}


def _warn_throttled(key: str, msg: str, interval: float = 600.0) -> None:
    """같은 진단 경고를 interval 초에 1회만 남긴다(수신 틱마다 반복되는 자리에서 로그 스팸 방지)."""
    now = time.time()
    if now - float(_WARN_THROTTLE_TS.get(key, 0.0) or 0.0) < interval:
        return
    _WARN_THROTTLE_TS[key] = now
    log.warning(msg)

# --------------------------------------------------------------------------
# 상수
# --------------------------------------------------------------------------
UPBIT_REST_BASE = "https://api.upbit.com"
UPBIT_WS_PUBLIC = "wss://api.upbit.com/websocket/v1"
UPBIT_WS_PRIVATE = "wss://api.upbit.com/websocket/v1/private"
BINANCE_FUTURES_WS = "wss://fstream.binance.com/stream"
BYBIT_LINEAR_WS = "wss://stream.bybit.com/v5/public/linear"

UPBIT_MIN_ORDER_KRW = 5_000.0          # 업비트 KRW 마켓 최소 주문금액
UPBIT_ORDER_RATE = 7.5                 # /v1/orders 초당 8회 → 여유 7.5
UPBIT_ORDER_BURST = 8.0
DUST_KRW = 5_000.0                     # 잔여 평가액이 이보다 작으면 정리 대상
BPS_EPS = 1e-6                         # bp 임계값 비교 오차 허용(부동소수 방지)

STATE_BASENAME_DRY = "scalper_state_lead_lag.json"
STATE_BASENAME_LIVE = "scalper_state_lead_lag_live.json"

# 실전 봇과 절대 섞이면 안 되는 상태 파일 이름
FORBIDDEN_STATE_BASENAMES = {
    "bot_state_upbit.json",
    "bot_state_upbit_dry.json",
    "bot_state_nh.json",
    "bot_state_nh_dry.json",
    "bot_state.json",
}

# KRW 마켓 스테이블/화폐성 코인 (리드-래그 대상에서 제외)
STABLE_COINS = {
    "USDT", "USDC", "USDS", "USDE", "USDD", "DAI", "TUSD", "FDUSD", "BUSD",
    "PYUSD", "RLUSD", "USD1", "USDR", "USDG", "EURC", "EURT", "GYEN",
}

# 1000배수 리디노미네이션 계약으로 상장된 바이낸스/바이비트 선물 심볼 보정
# (원안은 단순 소문자+usdt만 써서 PEPE 같은 종목이 "pepeusdt"로 구독 실패했다)
LEADER_SYMBOL_OVERRIDES = {
    "PEPE": "1000pepeusdt",
    "BONK": "1000bonkusdt",
    "SHIB": "1000shibusdt",
    "FLOKI": "1000flokiusdt",
    "LUNC": "1000luncusdt",
    "XEC": "1000xecusdt",
    "SATS": "1000satsusdt",
    "RATS": "1000ratsusdt",
    "CAT": "1000catusdt",
    "CHEEMS": "1000cheemsusdt",
    "WHY": "1000whyusdt",
}

# 심볼 앞자리 배수(1000/10000)만 가격 정규화 대상으로 인정한다(예: 1INCH는 해당 없음)
_REDENOM_PATTERN = re.compile(r"^(\d{3,5})(.+)$")
_REDENOM_MULTIPLIERS = (1000, 10000)

ORDER_ACTIVE_STATES = {"submitting", "open", "uncertain"}
ORDER_FINAL_STATES = {"done", "cancel", "rejected"}


# --------------------------------------------------------------------------
# 1. 업비트 KRW 호가 단위 (10단계) — Decimal 정확 계산
# --------------------------------------------------------------------------
_KRW_TICKS: Tuple[Tuple[Decimal, Decimal], ...] = (
    (Decimal("2000000"), Decimal("1000")),
    (Decimal("1000000"), Decimal("500")),
    (Decimal("500000"), Decimal("100")),
    (Decimal("100000"), Decimal("50")),
    (Decimal("10000"), Decimal("10")),
    (Decimal("1000"), Decimal("1")),
    (Decimal("100"), Decimal("0.1")),
    (Decimal("10"), Decimal("0.01")),
    (Decimal("1"), Decimal("0.001")),
    (Decimal("0"), Decimal("0.0001")),
)


def _to_decimal(price: Any) -> Decimal:
    """가격을 Decimal로. NaN/inf/비수치는 ValueError(fail-closed)."""
    if price is None or isinstance(price, bool):
        raise ValueError(f"가격이 올바르지 않습니다: {price!r}")
    try:
        value = float(price)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"가격이 올바르지 않습니다: {price!r}") from exc
    if not math.isfinite(value):
        raise ValueError(f"가격이 유한수가 아닙니다: {price!r}")
    d = Decimal(str(value))
    try:
        return Decimal(d)
    except InvalidOperation as exc:  # pragma: no cover - 방어
        raise ValueError(f"가격 변환 실패: {price!r}") from exc


def leader_symbol_for(coin: str) -> str:
    """업비트 코인 코드 → 선행 거래소 USDT 선물 심볼(소문자).

    1000배수 계약(PEPE→1000PEPEUSDT 등)은 오버라이드 표로, 나머지는 ``<coin>usdt``로 만든다.
    """
    code = str(coin or "").strip().upper()
    if not code:
        raise ValueError("코인 코드가 비었습니다")
    return LEADER_SYMBOL_OVERRIDES.get(code, f"{code.lower()}usdt")


def leader_price_scale(symbol: str) -> float:
    """선행 심볼의 리디노미네이션 배수. 1000배수 계약이면 1000.0, 아니면 1.0.

    ``1000PEPEUSDT``의 체결가는 현물 PEPE 가격의 1000배이므로, 수신가를 이 값으로 나눠
    현물과 같은 스케일로 맞춘다. ``10000LADYSUSDT`` 같은 10000배수 계약도 같은 규칙으로 읽는다.
    """
    match = _REDENOM_PATTERN.match(str(symbol or "").strip().lower())
    if not match:
        return 1.0
    multiplier = int(match.group(1))
    return float(multiplier) if multiplier in _REDENOM_MULTIPLIERS else 1.0


def normalize_leader_price(symbol: str, price: float) -> float:
    """1000배수 계약 체결가를 현물 스케일로 정규화(그 외 심볼은 그대로)."""
    scale = leader_price_scale(symbol)
    return float(price) / scale if scale > 1.0 else float(price)


def get_krw_tick_size(price: float) -> float:
    """업비트 KRW 마켓 10단계 호가 단위."""
    d = _to_decimal(price)
    if d <= 0:
        raise ValueError(f"가격은 0보다 커야 합니다: {price!r}")
    for minimum, tick in _KRW_TICKS:
        if d >= minimum:
            return float(tick)
    return float(_KRW_TICKS[-1][1])  # pragma: no cover - 도달 불가


def round_krw_price(price: float, up: bool = False) -> float:
    """호가 단위로 정렬. up=False는 내림(매수 지정가), up=True는 올림(매도 지정가).

    원안의 ``int(steps)`` 방식은 0.1/0.001 구간에서 부동소수 오차가 생기고
    경계값(예: 1,999,999.9)에서 단위가 어긋날 수 있어 Decimal로 다시 계산한다.
    """
    d = _to_decimal(price)
    if d <= 0:
        raise ValueError(f"가격은 0보다 커야 합니다: {price!r}")
    tick = Decimal(str(get_krw_tick_size(float(d))))
    steps = (d / tick).quantize(Decimal("1"), rounding=ROUND_UP if up else ROUND_DOWN)
    return float(steps * tick)


# --------------------------------------------------------------------------
# 2. 토큰 버킷 (업비트 호출 제한)
# --------------------------------------------------------------------------
class TokenBucket:
    """초당 rate개, 최대 capacity개까지 순간 허용하는 비동기 토큰 버킷.

    테스트를 위해 clock/sleep을 주입할 수 있다(가짜 시계로 대기 시간 검증).
    """

    def __init__(
        self,
        rate_per_sec: float,
        capacity: float,
        *,
        clock: Optional[Any] = None,
        sleep: Optional[Any] = None,
    ) -> None:
        if rate_per_sec <= 0 or capacity <= 0:
            raise ValueError("rate/capacity는 0보다 커야 합니다")
        self.rate = float(rate_per_sec)
        self.capacity = float(capacity)
        self.tokens = float(capacity)
        self._clock = clock or time.monotonic
        self._sleep = sleep or asyncio.sleep
        self._updated = self._clock()
        self._lock = asyncio.Lock()
        self.total_wait_sec = 0.0

    def _refill(self, now: float) -> None:
        if now > self._updated:
            self.tokens = min(self.capacity, self.tokens + (now - self._updated) * self.rate)
            self._updated = now

    @property
    def available(self) -> float:
        self._refill(self._clock())
        return self.tokens

    def try_acquire(self, n: float = 1.0) -> bool:
        self._refill(self._clock())
        if self.tokens >= n:
            self.tokens -= n
            return True
        return False

    async def acquire(self, n: float = 1.0) -> None:
        if n > self.capacity:
            raise ValueError(f"요청 토큰({n})이 용량({self.capacity})보다 큽니다")
        async with self._lock:
            while True:
                now = self._clock()
                self._refill(now)
                if self.tokens >= n:
                    self.tokens -= n
                    return
                wait = (n - self.tokens) / self.rate
                self.total_wait_sec += wait
                await self._sleep(wait)


# --------------------------------------------------------------------------
# 3. 모델
# --------------------------------------------------------------------------
@dataclass
class BotConfig:
    live_trading: bool = False
    access_key: str = ""
    secret_key: str = ""
    lead_feed: str = "binance"            # "binance" | "bybit"
    top_n_markets: int = 10
    min_trade_krw_24h: float = 0.0        # 24시간 거래대금 하한(원)
    order_krw: float = 100_000.0          # 1회 진입 금액
    max_open_positions: int = 2
    lead_window_ms: int = 500             # 선행 거래소 관측 윈도우
    lead_trigger_bps: float = 18.0        # 관측 윈도우 내 급등 임계치
    lead_max_bps: float = 150.0           # 이보다 큰 급등은 데이터 오류로 보고 차단
    max_abs_change_pct: float = 0.0       # 24h 등락률 절대값 상한(0=끔). 급등락 코인 갭손절 회피
    max_lead_age_ms: int = 700            # 마지막 리드 틱 최신성
    max_spread_bps: float = 8.0
    min_obi: float = 0.25
    obi_depth: int = 5                    # OBI 계산 호가 단수
    # 1초 taker 매수주도 필터(가짜 펌핑·매도폭탄 추격 차단)
    require_taker_buy_ratio: bool = True
    taker_window_sec: float = 1.0         # 체결 주도 판정 윈도우(초)
    min_taker_buy_ratio: float = 0.65     # 이 비율 미만이면 진입 금지(0.65~0.70 권장)
    min_taker_sample_krw: float = 10_000.0  # 윈도우 내 최소 체결 표본(원), 미달이면 판정 보류
    min_depth_mult: float = 3.0           # 매도 1~3호가 잔량(원) ≥ 주문금액 × 배수
    stale_quote_ms: int = 1500            # 이보다 오래된 호가로는 판단하지 않음
    take_profit_bps: float = 28.0
    trailing_arm_bps: float = 20.0
    trailing_drop_bps: float = 8.0
    hard_stop_bps: float = -22.0
    time_cut_sec: float = 25.0
    intraday_max_loss_krw: float = -50_000.0
    include_unrealized_in_kill: bool = True
    entry_cooldown_sec: float = 3.0
    fee_rate_per_side: float = 0.0005     # 업비트 KRW 기본 0.05%
    min_net_edge_bps: float = 4.0         # 왕복 수수료 위에 남겨야 하는 최소 여유
    dry_slippage_bps: float = 2.0         # 모의 체결 슬리피지
    order_timeout_sec: float = 3.0
    reconcile_interval_sec: float = 2.0
    uncertain_stale_sec: float = 15 * 60
    state_path: str = ""
    lock_path: str = ""

    # ---- 파생 값 -------------------------------------------------------
    def fee_round_trip_bps(self) -> float:
        return self.fee_rate_per_side * 2.0 * 10_000.0

    def state_file(self) -> str:
        if self.state_path:
            return self.state_path
        name = STATE_BASENAME_LIVE if self.live_trading else STATE_BASENAME_DRY
        return str(pathlib.Path(__file__).resolve().parent / name)

    def validate(self) -> List[Tuple[str, str]]:
        """(수준, 메시지) 목록. level: "error" | "warn"."""
        out: List[Tuple[str, str]] = []
        if self.order_krw < UPBIT_MIN_ORDER_KRW:
            out.append(("error", f"order_krw({self.order_krw:.0f}) < 업비트 최소 주문 {UPBIT_MIN_ORDER_KRW:.0f}원"))
        if self.max_open_positions < 1:
            out.append(("error", "max_open_positions는 1 이상이어야 합니다"))
        if self.lead_feed not in ("binance", "bybit"):
            out.append(("error", f"지원하지 않는 lead_feed: {self.lead_feed}"))
        if self.hard_stop_bps >= 0 or self.take_profit_bps <= 0:
            out.append(("error", "손절은 음수, 익절은 양수여야 합니다"))
        need = self.fee_round_trip_bps() + self.min_net_edge_bps
        if self.take_profit_bps < need:
            out.append(("warn", f"익절 {self.take_profit_bps:.1f}bp < 왕복수수료+여유 {need:.1f}bp (기대값 음수)"))
        if self.time_cut_sec < 5:
            out.append(("warn", f"타임컷 {self.time_cut_sec:.0f}s는 주문 왕복 지연 대비 너무 짧습니다"))
        if self.taker_window_sec <= 0:
            out.append(("error", "taker_window_sec는 0보다 커야 합니다"))
        if not (0.0 < self.min_taker_buy_ratio <= 1.0):
            out.append(("error", f"min_taker_buy_ratio는 0~1 사이여야 합니다: {self.min_taker_buy_ratio}"))
        if self.min_taker_sample_krw < 0:
            out.append(("error", "min_taker_sample_krw는 0 이상이어야 합니다"))
        if self.require_taker_buy_ratio and self.min_taker_sample_krw < UPBIT_MIN_ORDER_KRW:
            out.append(("warn", f"taker 표본 하한 {self.min_taker_sample_krw:.0f}원이 업비트 최소 주문보다 작습니다"))
        if self.live_trading and not (self.access_key and self.secret_key):
            out.append(("error", "LIVE_TRADING=1 이지만 API 키가 없습니다"))
        if not self.live_trading and (self.access_key or self.secret_key):
            out.append(("warn", "키가 있지만 LIVE_TRADING=0 (모의 실행)"))
        return out


@dataclass
class PositionState:
    market: str
    entry_price: float
    qty: float
    entry_ts: float                       # monotonic
    entry_wall_ts: float = 0.0
    entry_identifier: str = ""
    peak_price: float = 0.0
    trailing_armed: bool = False
    exit_identifier: str = ""
    exit_reason: str = ""
    fills: int = 0

    def __post_init__(self) -> None:
        if not self.peak_price:
            self.peak_price = self.entry_price

    @property
    def notional_krw(self) -> float:
        return self.entry_price * self.qty

    def unrealized_net_pnl(self, mark_price: float, fee_rate: float) -> float:
        if mark_price <= 0 or self.qty <= 0 or self.entry_price <= 0:
            return 0.0
        gross = self.qty * (mark_price - self.entry_price)
        fees = self.qty * self.entry_price * fee_rate + self.qty * mark_price * fee_rate
        return gross - fees


@dataclass
class MarketContext:
    upbit_market: str                     # "KRW-SOL"
    leader_symbol: str                    # "solusdt"
    leader_scale: float = 1.0             # 1000배수 계약이면 1000.0 (수신가를 나눔)
    leader_ticks: Deque[Tuple[int, float]] = field(default_factory=lambda: deque(maxlen=300))
    best_bid: float = 0.0
    best_ask: float = 0.0
    obi: float = 0.0
    bid_depth_krw: float = 0.0            # 매수 1~obi_depth 잔량(원)
    ask_depth_krw: float = 0.0            # 매도 1~3호가 잔량(원)
    book_units: int = 0
    quote_mono: float = 0.0               # 호가 도착(monotonic)
    quote_exchange_ms: int = 0
    change_rate_pct: float = 0.0          # 24h 등락률(%)
    last_price: float = 0.0
    last_signal_ts: float = 0.0           # monotonic
    last_entry_attempt_ts: float = 0.0
    rejected_once: bool = False
    leader_last_mono: float = 0.0         # 마지막 리드 틱 도착(monotonic) — 시계 오차 영향 없음
    trade_buy_krw_1s: float = 0.0
    trade_sell_krw_1s: float = 0.0
    taker_buy_ratio: Optional[float] = None   # 최근 taker_window_sec 매수주도 비율(참고·로그용)
    recent_trades: Deque[Tuple[float, float, bool]] = field(default_factory=lambda: deque(maxlen=300))

    def quote_age_ms(self, now_mono: float) -> Optional[int]:
        if self.quote_mono <= 0:
            return None
        return int(max(0.0, (now_mono - self.quote_mono) * 1000.0))


@dataclass
class PendingOrder:
    identifier: str
    market: str
    side: str                             # "bid" | "ask"
    ord_type: str                         # "price" | "market"
    request_krw: float = 0.0
    request_qty: float = 0.0
    reason: str = ""                      # 청산 사유
    uuid: str = ""
    state: str = "submitting"             # submitting|open|uncertain|done|cancel|rejected
    filled_qty: float = 0.0               # 거래소 누적 체결 수량
    avg_price: float = 0.0
    remaining_qty: float = 0.0
    accounted_qty: float = 0.0            # 손익 반영을 마친 수량
    created_ts: float = 0.0               # monotonic
    created_wall: float = 0.0
    updated_ts: float = 0.0
    last_query_ts: float = 0.0
    query_attempts: int = 0
    manual_reconcile: bool = False
    settled: bool = False
    error: str = ""

    @property
    def active(self) -> bool:
        return self.state in ORDER_ACTIVE_STATES and not self.settled


@dataclass(frozen=True)
class SignalDecision:
    passed: bool
    lead_bps: Optional[float]
    spread_bps: Optional[float]
    obi: Optional[float]
    quote_age_ms: Optional[int]
    reasons: Tuple[str, ...] = ()
    taker_buy_ratio: Optional[float] = None

    def reason_text(self) -> str:
        return ",".join(self.reasons) if self.reasons else "OK"


@dataclass
class OrderResult:
    ok: bool
    identifier: str
    state: str                            # dry|accepted|rejected|uncertain
    uuid: str = ""
    qty: float = 0.0
    price: float = 0.0
    error: str = ""
    body: Dict[str, Any] = field(default_factory=dict)

    @property
    def uncertain(self) -> bool:
        return self.state == "uncertain"


# --------------------------------------------------------------------------
# 4. 순수 신호 계산 (테스트 대상)
# --------------------------------------------------------------------------
def spread_bps(best_bid: float, best_ask: float) -> Optional[float]:
    if best_bid <= 0 or best_ask <= 0 or best_ask < best_bid:
        return None
    return (best_ask - best_bid) / best_bid * 10_000.0


def _unit_field(unit: Dict[str, Any], long_key: str, short_key: str) -> Any:
    """업비트 DEFAULT/SIMPLE 포맷 공통 처리 (예: bid_price ↔ bp)."""
    if long_key in unit:
        return unit[long_key]
    return unit[short_key]


def orderbook_stats(units: Sequence[Dict[str, Any]], depth: int = 5) -> Optional[Dict[str, float]]:
    """호가 단위 목록 → 최우선 호가/OBI/깊이(원). 5단 미만이면 None(fail-closed).

    업비트 SIMPLE 포맷은 호가 단위를 ``ap``/``bp``/``as``/``bs``로 축약해 보내므로
    두 표기를 모두 받는다.
    """
    if not units or len(units) < depth:
        return None
    try:
        best_bid = float(_unit_field(units[0], "bid_price", "bp"))
        best_ask = float(_unit_field(units[0], "ask_price", "ap"))
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(best_bid) and math.isfinite(best_ask)) or best_bid <= 0 or best_ask <= 0:
        return None
    bid_size = 0.0
    ask_size = 0.0
    bid_depth_krw = 0.0
    ask_depth_krw = 0.0
    for idx, unit in enumerate(units[:depth]):
        try:
            bp = float(_unit_field(unit, "bid_price", "bp"))
            ap = float(_unit_field(unit, "ask_price", "ap"))
            bs = float(_unit_field(unit, "bid_size", "bs"))
            as_ = float(_unit_field(unit, "ask_size", "as"))
        except (KeyError, TypeError, ValueError) as e:
            _warn_throttled("ob_unit_parse", f"[호가경고] 호가 단위 파싱 실패({type(e).__name__}: {e}) "
                                              f"→ 지표 없음(fail-closed)")
            return None
        if not all(math.isfinite(v) for v in (bp, ap, bs, as_)) or bs < 0 or as_ < 0:
            return None
        bid_size += bs
        ask_size += as_
        if idx < min(3, depth):
            bid_depth_krw += bs * bp
            ask_depth_krw += as_ * ap
    total = bid_size + ask_size
    obi = 0.0 if total <= 0 else (bid_size - ask_size) / total
    return {
        "best_bid": best_bid,
        "best_ask": best_ask,
        "obi": obi,
        "bid_depth_krw": bid_depth_krw,
        "ask_depth_krw": ask_depth_krw,
        "units": float(len(units)),
    }


def compute_lead_bps(
    ticks: Sequence[Tuple[int, float]],
    window_ms: int,
    now_ms: Optional[int] = None,
    max_age_ms: int = 0,
) -> Optional[float]:
    """선행 거래소 체결가의 window_ms 상승률(bp). 조건이 안 되면 None.

    윈도우는 **마지막 틱 시각** 기준으로 잡는다(로컬 시계 오차에 영향을 받지 않게).
    - now_ms/max_age_ms를 주면 마지막 틱 최신성까지 검사한다.
    - window 안에 틱이 2개 미만이면 None(신호 아님)
    """
    if not ticks or window_ms <= 0:
        return None
    newest_ts, newest_px = ticks[-1]
    if now_ms is not None and max_age_ms > 0 and now_ms - newest_ts > max_age_ms:
        return None
    # 로컬 시계가 거래소보다 뒤처져 있으면 now_ms가 마지막 틱보다 과거일 수 있으므로
    # 기준 시각은 max(now_ms, newest_ts)로 잡는다.
    anchor = max(int(now_ms), newest_ts) if now_ms is not None else newest_ts
    start_ms = anchor - window_ms
    window = [(ts, px) for ts, px in ticks if ts >= start_ms]
    if len(window) < 2:
        return None
    base_px = window[0][1]
    if base_px <= 0 or not math.isfinite(base_px) or not math.isfinite(newest_px):
        return None
    return (newest_px - base_px) / base_px * 10_000.0


def taker_flow(
    trades: Sequence[Tuple[float, float, bool]],
    now_mono: float,
    window_sec: float,
) -> Optional[Dict[str, float]]:
    """최근 window_sec 내 체결을 taker 방향으로 집계(순수 함수).

    ``trades``는 ``(monotonic_ts, 체결금액_원, taker가 매수인지)`` 튜플이다.
    업비트 체결 메시지의 ``ask_bid == "BID"``는 **taker가 매수**한 체결이다.
    윈도우 안에 유효 체결이 없으면 None(판정 불가 → 호출측에서 fail-closed).
    """
    if window_sec <= 0 or not math.isfinite(now_mono):
        return None
    cutoff = now_mono - window_sec
    buy_krw = 0.0
    sell_krw = 0.0
    count = 0
    for row in trades or ():
        try:
            ts, krw, is_buy = float(row[0]), float(row[1]), bool(row[2])
        except (TypeError, ValueError, IndexError):
            continue
        if not (math.isfinite(ts) and math.isfinite(krw)) or krw <= 0:
            continue
        # 로컬 시계보다 미래인 틱은 다른 시계의 값으로 보고 버린다
        if ts < cutoff or ts > now_mono + 1e-6:
            continue
        count += 1
        if is_buy:
            buy_krw += krw
        else:
            sell_krw += krw
    total = buy_krw + sell_krw
    if count == 0 or total <= 0:
        return None
    return {
        "buy_krw": buy_krw,
        "sell_krw": sell_krw,
        "total_krw": total,
        "ratio": buy_krw / total,
        "trades": float(count),
    }


def resolve_order_avg_price(
    body: Mapping[str, Any],
    *,
    side: str = "",
    ord_type: str = "",
    executed_qty: float = 0.0,
) -> float:
    """주문조회 응답에서 체결 평단을 복원한다(재시작·REST 대사 공용 순수 함수).

    업비트 **시장가 매수(ord_type="price")** 완료 응답에는 `avg_price`가 없고
    총 주문금액(`price`)과 `trades` 배열만 온다. 이때 avg_price를 0으로 두면
    대사(done) 경로가 `entry_price_missing`으로 포지션을 만들지 못해 매수 체결이 누락된다.

    1) 응답의 avg_price가 유효하면 그대로 쓴다(지정가·시장가 매도).
    2) trades 배열의 거래량 가중평균을 쓴다(부분체결 누적 반영).
    3) trades가 비었으면 시장가 매수의 price(투입 원화) / executed_volume으로 복원한다.
    복원할 수 없으면 0.0(호출측 fail-closed 판단).
    """
    if not isinstance(body, Mapping):
        return 0.0
    try:
        avg = float(body.get("avg_price") or 0.0)
    except (TypeError, ValueError):
        avg = 0.0
    if math.isfinite(avg) and avg > 0:
        return avg

    vol_sum = 0.0
    amt_sum = 0.0
    trades = body.get("trades")
    if isinstance(trades, (list, tuple)):
        for row in trades:
            if not isinstance(row, Mapping):
                continue
            try:
                vol = float(row.get("volume") or 0.0)
                price = float(row.get("price") or 0.0)
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(vol) and math.isfinite(price)) or vol <= 0 or price <= 0:
                continue
            vol_sum += vol
            amt_sum += vol * price
    if vol_sum > 0 and amt_sum > 0:
        return amt_sum / vol_sum

    # 시장가 매수(ord_type == "price")의 price 필드는 단가가 아니라 '투입 원화 금액'이다.
    #  지정가(limit)·최유리(best)의 price는 단가라서 나누면 안 되므로 ord_type == "price"로 한정한다(제미나이 최종 리뷰).
    if side == "bid" and str(ord_type or "") == "price":
        try:
            invested = float(body.get("price") or 0.0)
            qty = float(executed_qty or 0.0)
        except (TypeError, ValueError):
            invested, qty = 0.0, 0.0
        if math.isfinite(invested) and math.isfinite(qty) and invested > 0 and qty > 0:
            return invested / qty
    return 0.0


def evaluate_entry_signal(
    *,
    leader_ticks: Sequence[Tuple[int, float]],
    leader_age_ms: Optional[int] = None,
    now_ms: Optional[int] = None,
    best_bid: float = 0.0,
    best_ask: float,
    obi: Optional[float],
    book_units: int,
    quote_age_ms: Optional[int],
    cfg: BotConfig,
    ask_depth_krw: Optional[float] = None,
    required_depth_krw: Optional[float] = None,
    change_rate_pct: Optional[float] = None,
    recent_trades: Optional[Sequence[Tuple[float, float, bool]]] = None,
    now_mono: Optional[float] = None,
) -> SignalDecision:
    """진입 조건 판정(순수 함수). 차단 사유를 전부 모아 돌려준다."""
    reasons: List[str] = []
    if quote_age_ms is None or quote_age_ms > cfg.stale_quote_ms:
        reasons.append("시세지연")
    if leader_age_ms is None or leader_age_ms > cfg.max_lead_age_ms:
        reasons.append("리드지연")
    if book_units < cfg.obi_depth:
        reasons.append("호가부족")
    spread = spread_bps(best_bid, best_ask)
    if spread is None:
        reasons.append("호가비정상")
    elif spread > cfg.max_spread_bps + BPS_EPS:
        reasons.append("스프레드과다")

    lead = compute_lead_bps(leader_ticks, cfg.lead_window_ms, now_ms, cfg.max_lead_age_ms)
    if lead is None:
        if "리드지연" not in reasons:
            reasons.append("리드지연")
    elif lead < cfg.lead_trigger_bps - BPS_EPS:
        reasons.append("리드부족")
    elif lead > cfg.lead_max_bps + BPS_EPS:
        reasons.append("리드과열")

    if obi is None or obi < cfg.min_obi - BPS_EPS:
        reasons.append("OBI부족")

    if (
        ask_depth_krw is not None
        and required_depth_krw is not None
        and ask_depth_krw < required_depth_krw
    ):
        reasons.append("깊이부족")

    if (
        cfg.max_abs_change_pct > 0
        and change_rate_pct is not None
        and abs(change_rate_pct) > cfg.max_abs_change_pct
    ):
        reasons.append("변동성과다")

    # 1초 taker 매수주도: 매수 체결 금액 비율이 기준 미만이면 추격 진입 금지.
    # 표본이 없거나 너무 적으면 판정하지 않고 막는다(fail-closed).
    taker_ratio: Optional[float] = None
    if cfg.require_taker_buy_ratio:
        flow = (
            taker_flow(recent_trades or (), now_mono, cfg.taker_window_sec)
            if (recent_trades is not None and now_mono is not None)
            else None
        )
        if flow is None or flow["total_krw"] < cfg.min_taker_sample_krw - 1e-9:
            reasons.append("체결표본부족")
        else:
            taker_ratio = flow["ratio"]
            if taker_ratio < cfg.min_taker_buy_ratio - BPS_EPS:
                reasons.append("매수주도부족")

    return SignalDecision(
        passed=not reasons,
        lead_bps=lead,
        spread_bps=spread,
        obi=obi,
        quote_age_ms=quote_age_ms,
        reasons=tuple(reasons),
        taker_buy_ratio=taker_ratio,
    )


def compute_exit_reason(pos: PositionState, best_bid: float, now_mono: float, cfg: BotConfig) -> Optional[str]:
    """하드손절 → 익절 → 트레일링 순 우선순위. 고점(peak) 갱신 포함.

    임계값 비교에는 ``BPS_EPS``를 둔다. 부동소수 연산에서 정확히 -22.0bp가
    -21.99999999999932로 나오면 손절이 한 틱 늦게 걸릴 수 있기 때문이다.
    """
    if best_bid <= 0 or pos.entry_price <= 0:
        return None
    if best_bid > pos.peak_price:
        pos.peak_price = best_bid
    curr_bps = (best_bid - pos.entry_price) / pos.entry_price * 10_000.0
    peak_bps = (pos.peak_price - pos.entry_price) / pos.entry_price * 10_000.0
    drop_from_peak_bps = (best_bid - pos.peak_price) / pos.peak_price * 10_000.0

    if cfg.hard_stop_bps < 0 and curr_bps <= cfg.hard_stop_bps + BPS_EPS:
        return "HARD_STOP"
    if cfg.take_profit_bps > 0 and curr_bps >= cfg.take_profit_bps - BPS_EPS:
        return "TAKE_PROFIT"
    if peak_bps >= cfg.trailing_arm_bps - BPS_EPS:
        pos.trailing_armed = True
        if drop_from_peak_bps <= -cfg.trailing_drop_bps + BPS_EPS:
            return "TRAILING_STOP"
    return None


def time_cut_due(pos: PositionState, now_mono: float, cfg: BotConfig) -> bool:
    return cfg.time_cut_sec > 0 and (now_mono - pos.entry_ts) >= cfg.time_cut_sec


def compute_closed_pnl(
    entry_price: float,
    exit_price: float,
    qty: float,
    fee_rate: float,
) -> Dict[str, float]:
    """부분청산 1건의 손익. gross/net/fees(원)."""
    if qty <= 0 or entry_price <= 0 or exit_price <= 0:
        return {"gross_krw": 0.0, "fees_krw": 0.0, "net_krw": 0.0, "gross_bps": 0.0, "net_bps": 0.0}
    gross = qty * (exit_price - entry_price)
    fees = qty * entry_price * fee_rate + qty * exit_price * fee_rate
    net = gross - fees
    entry_notional = qty * entry_price
    return {
        "gross_krw": gross,
        "fees_krw": fees,
        "net_krw": net,
        "gross_bps": gross / entry_notional * 10_000.0,
        "net_bps": net / entry_notional * 10_000.0,
    }


# --------------------------------------------------------------------------
# 5. 상태 저장 (독립 파일 · 원자적 쓰기)
# --------------------------------------------------------------------------
def ensure_independent_state_path(path: str) -> pathlib.Path:
    p = pathlib.Path(path)
    if p.name in FORBIDDEN_STATE_BASENAMES or p.name.startswith("bot_state"):
        raise ValueError(
            f"실전 봇 상태 파일은 이 모듈이 쓸 수 없습니다: {p.name} "
            "(독립 스캘퍼 상태 파일을 지정하세요)"
        )
    return p


class StateStore:
    def __init__(self, path: str) -> None:
        self.path = ensure_independent_state_path(path)

    def save(self, payload: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        data = json.dumps(payload, ensure_ascii=False, indent=2)
        tmp.write_text(data, encoding="utf-8")
        os.replace(tmp, self.path)

    def load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # pragma: no cover - 손상 파일
            log.warning("[상태파일손상] %s: %s", self.path, exc)
            return {}


class InstanceLock:
    """같은 스캘퍼가 두 번 돌지 않게 하는 fcntl 잠금(선택)."""

    def __init__(self, path: str) -> None:
        self.path = pathlib.Path(path)
        self._fh: Any = None

    def acquire(self) -> bool:
        try:
            import fcntl  # noqa: PLC0415 (리눅스 전용)
        except Exception:  # pragma: no cover - 비리눅스
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+")
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self._fh.close()
            self._fh = None
            return False

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            import fcntl

            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except Exception:  # pragma: no cover
            pass
        self._fh.close()
        self._fh = None


# --------------------------------------------------------------------------
# 6. 업비트 REST 실행기
# --------------------------------------------------------------------------
class DuplicateIdentifierError(RuntimeError):
    pass


class UpbitExecutor:
    """업비트 주문/조회. 예외는 상태로 바꿔 돌려주고(추측 재전송 금지), 식별자 재사용을 막는다."""

    def __init__(
        self,
        cfg: BotConfig,
        *,
        client: Any = None,
        clock: Any = time.monotonic,
        order_bucket: Optional[TokenBucket] = None,
    ) -> None:
        self.cfg = cfg
        self._client = client
        self._owns_client = client is None
        self._clock = clock
        self.order_bucket = order_bucket or TokenBucket(UPBIT_ORDER_RATE, UPBIT_ORDER_BURST)
        self.sent_identifiers: Dict[str, str] = {}
        self.http_calls = 0
        self.errors: List[str] = []

    # ---- 준비/정리 -----------------------------------------------------
    async def prepare(self) -> None:
        if self._client is not None:
            return
        if httpx is None:
            raise RuntimeError('httpx가 없습니다. pip install "httpx[http2]" 후 실행하세요.')
        self._client = httpx.AsyncClient(
            base_url=UPBIT_REST_BASE,
            http2=True,
            timeout=self.cfg.order_timeout_sec,
            headers={"Accept": "application/json"},
        )

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            close = getattr(self._client, "aclose", None)
            if close:
                await close()

    # ---- 인증 ----------------------------------------------------------
    def _auth_headers(self, query_string: Optional[str] = None) -> Dict[str, str]:
        if jwt is None:
            raise RuntimeError("PyJWT가 없습니다. pip install PyJWT 후 실행하세요.")
        payload: Dict[str, str] = {"access_key": self.cfg.access_key, "nonce": str(uuid.uuid4())}
        if query_string:
            payload["query_hash"] = hashlib.sha512(query_string.encode()).hexdigest()
            payload["query_hash_alg"] = "SHA512"
        # 업비트 문서는 HS512를 권장한다(HS256도 허용). 원안의 HS256에서 맞춘다.
        token = jwt.encode(payload, self.cfg.secret_key, algorithm="HS512")
        if isinstance(token, bytes):  # PyJWT < 2.0
            token = token.decode("utf-8")
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _claim_identifier(self, identifier: str) -> None:
        if not identifier:
            raise ValueError("identifier가 필요합니다")
        if identifier in self.sent_identifiers:
            raise DuplicateIdentifierError(f"이미 사용한 주문 식별자입니다: {identifier}")

    # ---- 저수준 HTTP ---------------------------------------------------
    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
        auth: bool = False,
    ) -> Tuple[Optional[int], Any, str]:
        """(status_code|None, parsed_body(list/dict), error). status None이면 전송 자체 실패(불확실)."""
        if self._client is None:
            await self.prepare()
        query_string = ""
        body_str: Optional[str] = None
        url = path
        if params:
            query_string = urlencode(params)
            url = f"{path}?{query_string}"
        if body is not None:
            body_str = json.dumps(body, separators=(",", ":"))
            query_string = body_str
        headers = {"Accept": "application/json"}
        if auth:
            headers = self._auth_headers(query_string or None)
        self.http_calls += 1
        try:
            resp = await self._client.request(method, url, headers=headers, content=body_str)
        except Exception as exc:  # 타임아웃·전송오류·DNS 등 → 접수 여부 불명
            msg = f"{type(exc).__name__}: {exc}"
            self.errors.append(msg)
            return None, {}, msg
        status = getattr(resp, "status_code", 0)
        text = getattr(resp, "text", "") or ""
        try:
            parsed = resp.json() if text else {}
        except Exception:
            parsed = {"raw": text[:500]}
        if status < 400:
            return status, parsed, ""
        # 오류 본문은 dict({"error": {...}}) 또는 문자열일 수 있다.
        if isinstance(parsed, dict):
            detail = parsed.get("error") or parsed
        else:
            detail = parsed
        return status, parsed, str(detail)[:300]

    # ---- 시장 선정 -----------------------------------------------------
    async def fetch_krw_markets(self) -> List[str]:
        status, body, err = await self._request("GET", "/v1/market/all", params={"is_details": "false"})
        if status != 200 or not isinstance(body, list):
            raise RuntimeError(f"마켓 목록 조회 실패: status={status} {err}")
        return [m["market"] for m in body if str(m.get("market", "")).startswith("KRW-")]

    async def fetch_tickers(self, markets: Sequence[str]) -> List[Dict[str, Any]]:
        status, body, err = await self._request("GET", "/v1/ticker", params={"markets": ",".join(markets)})
        if status != 200 or not isinstance(body, list):
            raise RuntimeError(f"시세 조회 실패: status={status} {err}")
        return body

    async def select_top_markets(self, top_n: int, min_trade_krw_24h: float = 0.0) -> List[Dict[str, Any]]:
        """거래대금 상위 KRW 마켓(스테이블 제외). 원안은 상위 N개를 그대로 썼다."""
        markets = await self.fetch_krw_markets()
        tickers = await self.fetch_tickers(markets)
        rows: List[Dict[str, Any]] = []
        for t in sorted(tickers, key=lambda x: float(x.get("acc_trade_price_24h") or 0.0), reverse=True):
            market = str(t.get("market", ""))
            coin = market.split("-", 1)[1] if "-" in market else ""
            if not coin or coin.upper() in STABLE_COINS:
                continue
            if float(t.get("acc_trade_price_24h") or 0.0) < min_trade_krw_24h:
                continue
            rows.append(t)
            if len(rows) >= top_n:
                break
        return rows

    # ---- 주문 ----------------------------------------------------------
    def _new_identifier(self, prefix: str) -> str:
        return f"{prefix}-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"

    def _dry_fill(self, ref_price: float, side: str, krw: float = 0.0, qty: float = 0.0) -> Tuple[float, float]:
        slip = self.cfg.dry_slippage_bps / 10_000.0
        if side == "bid":
            px = ref_price * (1.0 + slip)
            return px, (krw / px if px > 0 else 0.0)
        px = ref_price * (1.0 - slip)
        return px, qty

    async def enter_price_order(
        self,
        market: str,
        krw_amount: float,
        ref_price: float,
        *,
        identifier: Optional[str] = None,
    ) -> OrderResult:
        """시장가 매수(ord_type=price). 모의 모드에서는 즉시 가상 체결을 돌려준다."""
        ident = identifier or self._new_identifier("LLE")
        self._claim_identifier(ident)
        if krw_amount < UPBIT_MIN_ORDER_KRW:
            return OrderResult(False, ident, "rejected", error=f"주문금액 {krw_amount:.0f}원 < 최소 {UPBIT_MIN_ORDER_KRW:.0f}원")
        if not self.cfg.live_trading:
            px, qty = self._dry_fill(ref_price, "bid", krw=krw_amount)
            self.sent_identifiers[ident] = "dry"
            log.info("[DRY-RUN 진입] %s %.0f원 @ %.8f (qty=%.8f)", market, krw_amount, px, qty)
            return OrderResult(True, ident, "dry", qty=qty, price=px)

        body = {
            "market": market,
            "side": "bid",
            "ord_type": "price",
            "price": str(int(krw_amount)),
            "identifier": ident,
        }
        await self.order_bucket.acquire()
        status, resp, err = await self._request("POST", "/v1/orders", body=body, auth=True)
        return self._classify_order_response(ident, status, resp, err)

    async def exit_market_order(
        self,
        market: str,
        qty: float,
        ref_price: float,
        reason: str,
        *,
        identifier: Optional[str] = None,
    ) -> OrderResult:
        """시장가 매도(ord_type=market)."""
        ident = identifier or self._new_identifier("LLX")
        self._claim_identifier(ident)
        if qty <= 0:
            return OrderResult(False, ident, "rejected", error="매도 수량이 0입니다")
        if not self.cfg.live_trading:
            px, q = self._dry_fill(ref_price, "ask", qty=qty)
            self.sent_identifiers[ident] = "dry"
            log.info("[DRY-RUN 청산:%s] %s @ %.8f (qty=%.8f)", reason, market, px, q)
            return OrderResult(True, ident, "dry", qty=q, price=px)

        body = {
            "market": market,
            "side": "ask",
            "ord_type": "market",
            "volume": f"{qty:.8f}",
            "identifier": ident,
        }
        await self.order_bucket.acquire()
        status, resp, err = await self._request("POST", "/v1/orders", body=body, auth=True)
        return self._classify_order_response(ident, status, resp, err)

    def _classify_order_response(
        self, ident: str, status: Optional[int], resp: Dict[str, Any], err: str
    ) -> OrderResult:
        if status is None:
            self.sent_identifiers[ident] = "uncertain"
            log.error("[주문불확실] %s 전송 결과 미확인(재전송 금지): %s", ident, err)
            return OrderResult(False, ident, "uncertain", error=err)
        if status >= 500:
            self.sent_identifiers[ident] = "uncertain"
            log.error("[주문불확실] %s HTTP %s(서버 오류, 재전송 금지): %s", ident, status, err)
            return OrderResult(False, ident, "uncertain", error=f"HTTP {status} {err}")
        if status >= 400:
            self.sent_identifiers[ident] = "rejected"
            log.warning("[주문거절] %s HTTP %s %s", ident, status, err)
            return OrderResult(False, ident, "rejected", error=f"HTTP {status} {err}", body=resp)
        self.sent_identifiers[ident] = "accepted"
        return OrderResult(
            True,
            ident,
            "accepted",
            uuid=str(resp.get("uuid") or ""),
            qty=float(resp.get("executed_volume") or 0.0),
            price=float(resp.get("avg_price") or resp.get("price") or 0.0),
            body=resp,
        )

    async def query_order(self, *, uuid_value: str = "", identifier: str = "") -> Tuple[str, Dict[str, Any]]:
        """주문 조회. ("found"|"not_found"|"unknown", body)."""
        if not uuid_value and not identifier:
            raise ValueError("uuid 또는 identifier가 필요합니다")
        params = {"identifier": identifier} if identifier else {"uuid": uuid_value}
        status, body, err = await self._request("GET", "/v1/order", params=params, auth=True)
        if status == 200 and isinstance(body, dict) and body.get("uuid"):
            return "found", body
        if status == 404 or (status and 400 <= status < 500 and "주문" in str(err)):
            return "not_found", body
        if status and 400 <= status < 500:
            # 업비트는 없는 주문을 404 + error.name 으로 준다. 그 외 4xx는 알 수 없음.
            return ("not_found", body) if "not_found" in str(body).lower() else ("unknown", body)
        return "unknown", body

    async def cancel_order(self, uuid_value: str) -> Tuple[bool, Dict[str, Any]]:
        status, driver = await self._request("DELETE", "/v1/order", params={"uuid": uuid_value}, auth=True)
        return status == 200, driver

    async def fetch_balance(self) -> List[Dict[str, Any]]:
        status, body, err = await self._request("GET", "/v1/accounts", auth=True)
        if status != 200 or not isinstance(body, list):
            raise RuntimeError(f"잔고 조회 실패: status={status} {err}")
        return body


# --------------------------------------------------------------------------
# 7. 선행 거래소 피드 (교체 가능)
# --------------------------------------------------------------------------
class BinanceFuturesFeed:
    """바이낸스 USDT-M 선물 aggTrade. 원안과 같은 소스, 결합 스트림 URL."""

    name = "binance"

    def __init__(self, ping_interval: float = 20.0) -> None:
        self.ping_interval = ping_interval

    def stream_url(self, symbols: Sequence[str]) -> str:
        streams = "/".join(f"{s.lower()}@aggTrade" for s in symbols)
        return f"{BINANCE_FUTURES_WS}?streams={streams}"

    def subscription_messages(self, symbols: Sequence[str]) -> List[str]:
        return []  # 결합 스트림은 URL에 심볼을 넣는다

    def parse(self, msg: Dict[str, Any]) -> List[Tuple[str, int, float]]:
        data = msg.get("data") if isinstance(msg, dict) else None
        if not data or data.get("e") != "aggTrade":
            return []
        try:
            return [(str(data["s"]).lower(), int(data["T"]), float(data["p"]))]
        except (KeyError, TypeError, ValueError):
            return []


class BybitLinearFeed:
    """바이비트 USDT 무기한 publicTrade. 바이낸스에 접속할 수 없는 환경의 대체 선행 피드.

    ※ 원안의 기본은 바이낸스다. 이 클래스는 기본값을 바꾸지 않고 `--lead-feed bybit`로만 쓴다.
    """

    name = "bybit"

    def __init__(self, ping_interval: float = 20.0) -> None:
        self.ping_interval = ping_interval

    def stream_url(self, symbols: Sequence[str]) -> str:
        return BYBIT_LINEAR_WS

    def subscription_messages(self, symbols: Sequence[str]) -> List[str]:
        # 바이비트는 없는 심볼이 하나라도 섞이면 그 요청 전체를 거절한다
        # ("error:handler not found,topic:publicTrade.XXX"). 종목별로 따로 구독한다.
        return [json_dumps({"op": "subscribe", "args": [f"publicTrade.{s.upper()}"]}) for s in symbols]

    def parse(self, msg: Dict[str, Any]) -> List[Tuple[str, int, float]]:
        topic = str(msg.get("topic", "")) if isinstance(msg, dict) else ""
        if not topic.startswith("publicTrade."):
            return []
        symbol = topic.split(".", 1)[1].lower()
        out: List[Tuple[str, int, float]] = []
        for row in msg.get("data") or []:
            try:
                out.append((symbol, int(row["T"]), float(row["p"])))
            except (KeyError, TypeError, ValueError):
                continue
        return out


def build_leader_feed(name: str) -> Any:
    if name == "bybit":
        return BybitLinearFeed()
    return BinanceFuturesFeed()


# --------------------------------------------------------------------------
# 8. 스캘퍼 본체
# --------------------------------------------------------------------------
class LeadLagScalper:
    """독립 상태: positions / pending / realized. 실전 봇 상태와 접점 없음."""

    def __init__(
        self,
        cfg: Optional[BotConfig] = None,
        *,
        executor: Optional[UpbitExecutor] = None,
        clock: Any = time.monotonic,
        wall_clock: Any = time.time,
        feed: Any = None,
    ) -> None:
        self.cfg = cfg or BotConfig()
        self.clock = clock
        self.wall_clock = wall_clock
        self.feed = feed or build_leader_feed(self.cfg.lead_feed)
        self.executor = executor or UpbitExecutor(self.cfg, clock=clock)
        self.store = StateStore(self.cfg.state_file())

        self.contexts: Dict[str, MarketContext] = {}
        self.leader_to_market: Dict[str, str] = {}
        self.positions: Dict[str, PositionState] = {}
        self.pending: Dict[str, PendingOrder] = {}
        self.market_pending: Dict[str, str] = {}
        self.orphan_fills: List[Dict[str, Any]] = []
        self.realized_pnl_krw: float = 0.0
        self.closed_trades: List[Dict[str, Any]] = []
        self.trade_date: str = self._kst_date()
        self.kill_switch: bool = False
        self.trip_reason: str = ""
        self.started_wall: float = 0.0
        self.ended_wall: float = 0.0
        self.event_queue: asyncio.Queue = asyncio.Queue(maxsize=20_000)
        self.stop_event = asyncio.Event()
        self.metrics: Dict[str, Any] = {
            "leader_msgs": 0,
            "leader_ticks": 0,
            "up_msgs": {"orderbook": 0, "trade": 0, "other": 0},
            "private_msgs": 0,
            "orb_incomplete": 0,
            "signals_evaluated": 0,
            "signals_passed": 0,
            "taker_blocked": 0,
            "taker_sample_blocked": 0,
            "leader_ticks_scaled": 0,
            "entries": 0,
            "exits": 0,
            "rejected": 0,
            "uncertain": 0,
            "reconcile_queries": 0,
            "ws_reconnects": 0,
            "feed_rejections": 0,
            "leader_silent_symbols": [],
            "errors": 0,
            "leader_symbols_seen": set(),
        }
        self._latency_leader: Deque[float] = deque(maxlen=2000)
        self._latency_upbit: Deque[float] = deque(maxlen=2000)
        self._reported_errors: List[str] = []
        self._silent_reported = False

    # ---- 공통 ----------------------------------------------------------
    @staticmethod
    def _kst_date() -> str:
        try:
            from datetime import datetime
            from zoneinfo import ZoneInfo

            return datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d")
        except Exception:  # pragma: no cover - tzdata 없음
            _warn_throttled("kst_fallback", "[시각경고] tzdata(Asia/Seoul) 없음 → UTC+9 고정 계산으로 대체")
            return time.strftime("%Y-%m-%d", time.gmtime(time.time() + 9 * 3600))

    def _note_error(self, message: str) -> None:
        self.metrics["errors"] += 1
        if len(self._reported_errors) < 50:
            self._reported_errors.append(message)

    def _new_identifier(self, prefix: str) -> str:
        return self.executor._new_identifier(prefix)

    # ---- 초기화 --------------------------------------------------------
    async def initialize_universe(self) -> List[str]:
        rows = await self.executor.select_top_markets(
            self.cfg.top_n_markets, self.cfg.min_trade_krw_24h
        )
        for row in rows:
            market = str(row["market"])
            coin = market.split("-", 1)[1].upper()
            symbol = leader_symbol_for(coin)
            scale = leader_price_scale(symbol)
            ctx = MarketContext(upbit_market=market, leader_symbol=symbol.lower(), leader_scale=scale)
            ctx.last_price = float(row.get("trade_price") or 0.0)
            ctx.change_rate_pct = float(row.get("signed_change_rate") or 0.0) * 100.0
            self.contexts[market] = ctx
            self.leader_to_market[symbol.lower()] = market
        scaled = [f"{m}({c.leader_symbol}/÷{int(c.leader_scale)})" for m, c in self.contexts.items() if c.leader_scale > 1.0]
        if scaled:
            log.info("[리디노미네이션] 1000배수 계약 가격 정규화: %s", ", ".join(scaled))
        log.info(
            "[유니버스] 상위 %d개: %s",
            len(self.contexts),
            ", ".join(f"{m}({c.leader_symbol})" for m, c in self.contexts.items()),
        )
        return list(self.contexts)

    # ---- 스트림 --------------------------------------------------------
    async def stream_leader(self) -> None:
        if websockets is None:
            raise RuntimeError("websockets가 없습니다. pip install websockets 후 실행하세요.")
        symbols = list(self.leader_to_market)
        if not symbols:
            return
        url = self.feed.stream_url(symbols)
        subs = self.feed.subscription_messages(symbols)
        while not self.stop_event.is_set() and not self.kill_switch:
            try:
                async with websockets.connect(
                    url, ping_interval=self.feed.ping_interval, ping_timeout=10, open_timeout=10
                ) as ws:
                    for payload in subs:
                        await ws.send(payload)
                        await asyncio.sleep(0)
                    log.info("[리드피드] %s 연결: %d 심볼", self.feed.name, len(symbols))
                    async for raw in ws:
                        if self.stop_event.is_set():
                            break
                        try:
                            msg = json_loads(raw)
                        except Exception:
                            continue
                        self.metrics["leader_msgs"] += 1
                        parsed = self.feed.parse(msg)
                        if not parsed and isinstance(msg, dict) and msg.get("success") is False:
                            detail = str(msg.get("ret_msg") or msg)[:160]
                            self.metrics["feed_rejections"] += 1
                            log.warning("[리드구독거절] %s", detail)
                            continue
                        for symbol, ts_ms, price in parsed:
                            await self.event_queue.put(("LEAD", (symbol, ts_ms, price)))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.metrics["ws_reconnects"] += 1
                self._note_error(f"leader:{type(exc).__name__}: {exc}")
                log.warning("[리드피드 재연결] %s: %s", self.feed.name, exc)
                await self._sleep(1.5)

    async def stream_upbit_public(self) -> None:
        if websockets is None:
            raise RuntimeError("websockets가 없습니다. pip install websockets 후 실행하세요.")
        codes = list(self.contexts)
        if not codes:
            return
        sub = json_dumps(
            [
                {"ticket": f"ll-pub-{uuid.uuid4().hex[:8]}"},
                {"type": "orderbook", "codes": [f"{c}.15" for c in codes], "is_only_realtime": True},
                {"type": "trade", "codes": codes, "is_only_realtime": True},
                {"format": "SIMPLE"},
            ]
        )
        while not self.stop_event.is_set() and not self.kill_switch:
            try:
                async with websockets.connect(
                    UPBIT_WS_PUBLIC, ping_interval=30, ping_timeout=10, open_timeout=10
                ) as ws:
                    await ws.send(sub)
                    log.info("[업비트 공개WS] 연결: %d 마켓", len(codes))
                    async for raw in ws:
                        if self.stop_event.is_set():
                            break
                        try:
                            await self.event_queue.put(("UP_PUB", json_loads(raw)))
                        except Exception:
                            continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.metrics["ws_reconnects"] += 1
                self._note_error(f"upbit_pub:{type(exc).__name__}: {exc}")
                log.warning("[업비트 공개WS 재연결] %s", exc)
                await self._sleep(1.5)

    async def stream_upbit_private(self) -> None:
        if not self.cfg.live_trading:
            log.info("[업비트 사설WS] 모의 실행이라 연결하지 않습니다(체결 이벤트는 가상 체결로 대체)")
            return
        if websockets is None or jwt is None:
            raise RuntimeError("websockets/PyJWT가 필요합니다.")
        sub = json_dumps(
            [
                {"ticket": f"ll-priv-{uuid.uuid4().hex[:8]}"},
                {"type": "myOrder"},
                {"format": "DEFAULT"},
            ]
        )
        while not self.stop_event.is_set() and not self.kill_switch:
            try:
                headers = self.executor._auth_headers(None)
                async with websockets.connect(
                    UPBIT_WS_PRIVATE,
                    additional_headers=headers,
                    ping_interval=30,
                    ping_timeout=10,
                    open_timeout=10,
                ) as ws:
                    await ws.send(sub)
                    log.info("[업비트 사설WS] myOrder 연결(DEFAULT 포맷)")
                    async for raw in ws:
                        if self.stop_event.is_set():
                            break
                        try:
                            await self.event_queue.put(("UP_PRIV", json_loads(raw)))
                        except Exception:
                            continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.metrics["ws_reconnects"] += 1
                self._note_error(f"upbit_priv:{type(exc).__name__}: {exc}")
                log.warning("[업비트 사설WS 재연결] %s", exc)
                await self._sleep(1.5)

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self.stop_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    # ---- 이벤트 처리 ---------------------------------------------------
    async def process_events(self) -> None:
        while not self.stop_event.is_set():
            try:
                src, msg = await asyncio.wait_for(self.event_queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            try:
                if src == "LEAD":
                    self.handle_leader_tick(*msg)
                elif src == "UP_PUB":
                    await self.handle_upbit_public(msg)
                elif src == "UP_PRIV":
                    await self.handle_upbit_private(msg)
            except Exception as exc:  # 이벤트 하나가 루프를 죽이면 안 됨
                self._note_error(f"event:{src}:{type(exc).__name__}: {exc}")
                log.exception("[이벤트오류] %s", src)

    def handle_leader_tick(self, symbol: str, ts_ms: int, price: float, recv_wall: Optional[float] = None) -> None:
        market = self.leader_to_market.get(symbol.lower())
        if not market:
            return
        if not math.isfinite(price) or price <= 0:
            return
        ctx = self.contexts[market]
        scale = ctx.leader_scale if ctx.leader_scale > 0 else 1.0
        normalized = float(price) / scale
        if scale > 1.0:
            self.metrics["leader_ticks_scaled"] += 1
        ctx.leader_ticks.append((int(ts_ms), normalized))
        ctx.leader_last_mono = self.clock()
        self.metrics["leader_ticks"] += 1
        self.metrics["leader_symbols_seen"].add(symbol.lower())
        now_wall = (recv_wall or self.wall_clock()) * 1000.0
        if ts_ms > 0:
            self._latency_leader.append(now_wall - ts_ms)

    async def handle_upbit_public(self, msg: Dict[str, Any]) -> None:
        if not isinstance(msg, dict):
            return
        ty = msg.get("ty") or msg.get("type")
        code = msg.get("cd") or msg.get("code")
        ctx = self.contexts.get(str(code))
        if not ctx:
            return
        if ty == "orderbook":
            self.metrics["up_msgs"]["orderbook"] += 1
            units = msg.get("obu") or msg.get("orderbook_units") or []
            stats = orderbook_stats(units, self.cfg.obi_depth)
            if stats is None:
                self.metrics["orb_incomplete"] += 1
                return
            ctx.best_bid = stats["best_bid"]
            ctx.best_ask = stats["best_ask"]
            ctx.obi = stats["obi"]
            ctx.bid_depth_krw = stats["bid_depth_krw"]
            ctx.ask_depth_krw = stats["ask_depth_krw"]
            ctx.book_units = int(stats["units"])
            ctx.quote_mono = self.clock()
            ctx.quote_exchange_ms = int(msg.get("tms") or msg.get("timestamp") or 0)
            if ctx.quote_exchange_ms:
                self._latency_upbit.append(self.wall_clock() * 1000.0 - ctx.quote_exchange_ms)
            await self.evaluate_exit(ctx)
            await self.evaluate_entry(ctx)
        elif ty == "trade":
            self.metrics["up_msgs"]["trade"] += 1
            try:
                px = float(msg.get("tp") or msg.get("trade_price") or 0.0)
                vol = float(msg.get("tv") or msg.get("trade_volume") or 0.0)
            except (TypeError, ValueError):
                return
            if not math.isfinite(px) or px <= 0:
                return
            ctx.last_price = px
            is_bid = (msg.get("ab") or msg.get("ask_bid")) == "BID"
            now = self.clock()
            window = max(self.cfg.taker_window_sec, 1.0)
            ctx.recent_trades.append((now, px * vol, is_bid))
            while len(ctx.recent_trades) > 1 and now - ctx.recent_trades[0][0] > window:
                ctx.recent_trades.popleft()
            flow = taker_flow(ctx.recent_trades, now, self.cfg.taker_window_sec)
            ctx.trade_buy_krw_1s = flow["buy_krw"] if flow else 0.0
            ctx.trade_sell_krw_1s = flow["sell_krw"] if flow else 0.0
            ctx.taker_buy_ratio = flow["ratio"] if flow else None
        else:
            self.metrics["up_msgs"]["other"] += 1

    # ---- 진입 ----------------------------------------------------------
    def _count_pending_entries(self) -> int:
        return sum(1 for p in self.pending.values() if p.active and p.side == "bid")

    def has_active_order(self, market: str) -> bool:
        ident = self.market_pending.get(market)
        if not ident:
            return False
        order = self.pending.get(ident)
        if order and order.active:
            return True
        self.market_pending.pop(market, None)
        return False

    async def evaluate_entry(self, ctx: MarketContext) -> None:
        if self.kill_switch or self.stop_event.is_set():
            return
        now = self.clock()
        self._reset_daily_if_needed()
        if ctx.upbit_market in self.positions or self.has_active_order(ctx.upbit_market):
            return
        if len(self.positions) + self._count_pending_entries() >= self.cfg.max_open_positions:
            return
        if now - ctx.last_signal_ts < self.cfg.entry_cooldown_sec:
            return
        if now - ctx.last_entry_attempt_ts < self.cfg.entry_cooldown_sec:
            return
        leader_age_ms = (
            int(max(0.0, (now - ctx.leader_last_mono) * 1000.0)) if ctx.leader_last_mono > 0 else None
        )
        decision = evaluate_entry_signal(
            leader_ticks=list(ctx.leader_ticks),
            leader_age_ms=leader_age_ms,
            best_bid=ctx.best_bid,
            best_ask=ctx.best_ask,
            obi=ctx.obi,
            book_units=ctx.book_units,
            quote_age_ms=ctx.quote_age_ms(now),
            cfg=self.cfg,
            ask_depth_krw=ctx.ask_depth_krw,
            required_depth_krw=self.cfg.order_krw * self.cfg.min_depth_mult,
            change_rate_pct=ctx.change_rate_pct,
            recent_trades=ctx.recent_trades,
            now_mono=now,
        )
        self.metrics["signals_evaluated"] += 1
        if not decision.passed:
            reason_set = set(decision.reasons)
            taker_reasons = {"매수주도부족", "체결표본부족"}
            # 다른 게이트는 모두 통과했는데 taker 주도 때문에 막힌 경우만 따로 센다
            if reason_set & taker_reasons and not (reason_set - taker_reasons):
                if "매수주도부족" in reason_set:
                    self.metrics["taker_blocked"] += 1
                    if self.metrics["taker_blocked"] <= 5 or self.metrics["taker_blocked"] % 20 == 0:
                        log.info(
                            "[매수주도차단] %s taker매수=%.2f (<%.2f) OBI=%+.2f 리드=%+.1fbp",
                            ctx.upbit_market,
                            decision.taker_buy_ratio or 0.0,
                            self.cfg.min_taker_buy_ratio,
                            decision.obi or 0.0,
                            decision.lead_bps or 0.0,
                        )
                else:
                    self.metrics["taker_sample_blocked"] += 1
            return
        self.metrics["signals_passed"] += 1
        ctx.last_signal_ts = now
        ctx.last_entry_attempt_ts = now
        await self.open_position(ctx, decision)

    async def open_position(self, ctx: MarketContext, decision: SignalDecision) -> None:
        market = ctx.upbit_market
        ident = self._new_identifier("LLE")
        pending = PendingOrder(
            identifier=ident,
            market=market,
            side="bid",
            ord_type="price",
            request_krw=self.cfg.order_krw,
            created_ts=self.clock(),
            created_wall=self.wall_clock(),
            updated_ts=self.clock(),
        )
        self.pending[ident] = pending
        self.market_pending[market] = ident
        try:
            res = await self.executor.enter_price_order(
                market, self.cfg.order_krw, ctx.best_ask, identifier=ident
            )
        except DuplicateIdentifierError as exc:  # pragma: no cover - 방어
            self._settle_pending(pending, "rejected", str(exc))
            return
        except Exception as exc:
            self._note_error(f"enter_exc:{type(exc).__name__}: {exc}")
            self._settle_pending(pending, "uncertain", str(exc))
            return

        if res.state == "dry":
            self._apply_fill(
                pending,
                executed_qty=res.qty,
                avg_price=res.price,
                state="done",
                exchange_fee=res.qty * res.price * self.cfg.fee_rate_per_side,
            )
            self._settle_pending(pending, "done", "")
            log.info(
                "[진입] %s %.0f원 @ %.8f | 리드=%+.1fbp OBI=%+.2f 스프레드=%.1fbp taker=%.2f (모의)",
                market, self.cfg.order_krw, res.price,
                decision.lead_bps or 0.0, decision.obi or 0.0, decision.spread_bps or 0.0,
                decision.taker_buy_ratio or 0.0,
            )
            return

        if res.state == "accepted":
            pending.uuid = res.uuid
            pending.state = "open"
            pending.remaining_qty = 0.0 if pending.ord_type == "price" else pending.request_qty
            log.info(
                "[진입접수] %s uuid=%s id=%s | 리드=%+.1fbp OBI=%+.2f 스프레드=%.1fbp taker=%.2f",
                market, res.uuid, ident, decision.lead_bps or 0.0, decision.obi or 0.0,
                decision.spread_bps or 0.0, decision.taker_buy_ratio or 0.0,
            )
            return

        if res.state == "uncertain":
            self.metrics["uncertain"] += 1
            self._settle_pending(pending, "uncertain", res.error)
            return

        # rejected
        self.metrics["rejected"] += 1
        ctx.rejected_once = True
        self._settle_pending(pending, "rejected", res.error)
        log.warning("[진입거절] %s %s", market, res.error)

    # ---- 청산 ----------------------------------------------------------
    async def evaluate_exit(self, ctx: MarketContext) -> None:
        pos = self.positions.get(ctx.upbit_market)
        if not pos:
            return
        reason = compute_exit_reason(pos, ctx.best_bid, self.clock(), self.cfg)
        if reason:
            await self.close_position(ctx.upbit_market, ctx.best_bid, reason)

    async def close_position(
        self, market: str, ref_price: float, reason: str, qty: Optional[float] = None
    ) -> None:
        pos = self.positions.get(market)
        if not pos or pos.qty <= 0:
            return
        if self.has_active_order(market):
            return  # 이미 청산 주문이 나가 있음(중복 매도 금지)
        if ref_price <= 0:
            return
        sell_qty = pos.qty if qty is None else min(qty, pos.qty)
        if sell_qty * ref_price < DUST_KRW * 0.5:
            log.info("[먼지정리] %s 잔여 %.0f원 → 청산 생략", market, sell_qty * ref_price)
            self.positions.pop(market, None)
            return

        ident = self._new_identifier("LLX")
        pending = PendingOrder(
            identifier=ident,
            market=market,
            side="ask",
            ord_type="market",
            request_qty=sell_qty,
            reason=reason,
            created_ts=self.clock(),
            created_wall=self.wall_clock(),
            updated_ts=self.clock(),
            remaining_qty=sell_qty,
        )
        self.pending[ident] = pending
        self.market_pending[market] = ident
        pos.exit_identifier = ident
        pos.exit_reason = reason
        try:
            res = await self.executor.exit_market_order(market, sell_qty, ref_price, reason, identifier=ident)
        except DuplicateIdentifierError as exc:  # pragma: no cover
            self._settle_pending(pending, "rejected", str(exc))
            return
        except Exception as exc:
            self._note_error(f"exit_exc:{type(exc).__name__}: {exc}")
            self._settle_pending(pending, "uncertain", str(exc))
            return

        if res.state == "dry":
            self._apply_fill(pending, executed_qty=res.qty, avg_price=res.price, state="done")
            self._settle_pending(pending, "done", "")
            return
        if res.state == "accepted":
            pending.uuid = res.uuid
            pending.state = "open"
            log.info("[청산접수:%s] %s %.8f @ %.8f uuid=%s", reason, market, sell_qty, ref_price, res.uuid)
            return
        if res.state == "uncertain":
            self.metrics["uncertain"] += 1
            self._settle_pending(pending, "uncertain", res.error)
            return
        self.metrics["rejected"] += 1
        self._settle_pending(pending, "rejected", res.error)
        log.warning("[청산거절:%s] %s %s — 포지션 유지", reason, market, res.error)

    # ---- 체결 반영 -----------------------------------------------------
    def _resolve_fill_price(
        self, pending: PendingOrder, body: Dict[str, Any], executed_qty: float
    ) -> float:
        """주문조회 응답 → 체결 평단. 이미 알고 있는 값(WS·직전 대사)은 덮어쓰지 않는다.

        시장가 매수(ord_type="price") 완료 응답은 avg_price가 없어 진입 평단을 복원해야 한다.
        복원에 실패하면 보유 중인 포지션의 평단(REST 대사 재조회)을 유지하고, 그것도 없으면 0.0.
        """
        avg = resolve_order_avg_price(
            body,
            side=pending.side,
            ord_type=pending.ord_type,
            executed_qty=executed_qty,
        )
        if avg > 0:
            return avg
        if pending.avg_price and math.isfinite(pending.avg_price) and pending.avg_price > 0:
            return float(pending.avg_price)
        pos = self.positions.get(pending.market)
        if pending.side == "bid" and pos is not None and pos.entry_price > 0:
            return float(pos.entry_price)
        return 0.0

    def _apply_fill(
        self,
        pending: PendingOrder,
        *,
        executed_qty: float,
        avg_price: float,
        state: str,
        trade_price: Optional[float] = None,
        exchange_fee: Optional[float] = None,
    ) -> None:
        """UP_PRIV/REST/모의 체결을 포지션·손익에 반영한다(멱등: 누적 수량 기준)."""
        if not math.isfinite(executed_qty) or executed_qty < 0:
            self._note_error(f"fill_qty_invalid:{executed_qty}")
            return
        executed_qty = float(executed_qty)
        if executed_qty < pending.filled_qty - 1e-12:
            # 누적 수량이 줄어드는 이벤트는 무시(순서 뒤바뀜 방지)
            executed_qty = pending.filled_qty
        pending.filled_qty = executed_qty
        if avg_price and math.isfinite(avg_price) and avg_price > 0:
            pending.avg_price = float(avg_price)
        pending.updated_ts = self.clock()

        price_for_pnl = pending.avg_price or (trade_price or 0.0)
        if pending.side == "bid":
            if executed_qty <= 0:
                return
            entry_px = pending.avg_price or price_for_pnl
            if entry_px <= 0:
                self._note_error(f"entry_price_missing:{pending.identifier}")
                return
            pos = self.positions.get(pending.market)
            if pos is None:
                self.positions[pending.market] = PositionState(
                    market=pending.market,
                    entry_price=entry_px,
                    qty=executed_qty,
                    entry_ts=pending.created_ts or self.clock(),
                    entry_wall_ts=pending.created_wall or self.wall_clock(),
                    entry_identifier=pending.identifier,
                    fills=1,
                )
                self.metrics["entries"] += 1
            else:
                pos.qty = executed_qty
                pos.entry_price = entry_px
                pos.fills += 1
                if pos.peak_price <= 0:
                    pos.peak_price = entry_px
            return

        # 매도(청산)
        new_qty = max(0.0, executed_qty - pending.accounted_qty)
        if new_qty <= 0:
            return
        pos = self.positions.get(pending.market)
        if pos is None:
            log.warning(
                "[청산미귀속] %s 매도 체결 %.8f를 반영할 포지션이 없습니다(수동 확인 필요, id=%s)",
                pending.market, executed_qty, pending.identifier,
            )
            self._note_error(f"exit_without_position:{pending.identifier}")
            return
        exit_px = price_for_pnl or pos.entry_price
        pnl = compute_closed_pnl(pos.entry_price, exit_px, new_qty, self.cfg.fee_rate_per_side)
        if exchange_fee is not None and math.isfinite(exchange_fee) and exchange_fee >= 0:
            # 거래소가 알려준 실제 수수료로 매도측 추정치를 대체
            adjust = new_qty * exit_px * self.cfg.fee_rate_per_side - float(exchange_fee)
            pnl["fees_krw"] -= adjust
            pnl["net_krw"] += adjust
            pnl["net_bps"] = pnl["net_krw"] / (new_qty * pos.entry_price) * 10_000.0 if new_qty * pos.entry_price else 0.0
        self.realized_pnl_krw += pnl["net_krw"]
        pending.accounted_qty = executed_qty
        pos.qty = max(0.0, pos.qty - new_qty)
        pos.fills += 1
        self.closed_trades.append(
            {
                "market": pending.market,
                "reason": pending.reason,
                "entry_price": pos.entry_price,
                "exit_price": exit_px,
                "qty": new_qty,
                "gross_krw": pnl["gross_krw"],
                "fees_krw": pnl["fees_krw"],
                "net_krw": pnl["net_krw"],
                "net_bps": pnl["net_bps"],
                "closed_wall": self.wall_clock(),
            }
        )
        log.info(
            "[청산:%s] %s %.8f @ %.8f | 순 %+.1fbp %+.0f원 (누적 %+.0f원)",
            pending.reason, pending.market, new_qty, exit_px, pnl["net_bps"], pnl["net_krw"],
            self.realized_pnl_krw,
        )
        if pos.qty * (exit_px or pos.entry_price) < DUST_KRW * 0.5:
            log.info("[잔여먼지] %s 남은 %.8f(%.0f원) — 포지션 정리", pending.market, pos.qty, pos.qty * exit_px)
            self.positions.pop(pending.market, None)

    def _settle_pending(self, pending: PendingOrder, state: str, error: str = "") -> None:
        pending.state = state
        pending.error = error or pending.error
        pending.updated_ts = self.clock()
        if state in ORDER_FINAL_STATES:
            pending.settled = True
        if pending.settled and self.market_pending.get(pending.market) == pending.identifier:
            self.market_pending.pop(pending.market, None)

    async def handle_upbit_private(self, msg: Dict[str, Any]) -> None:
        if not isinstance(msg, dict):
            return
        ty = self._msg_get(msg, "type")
        if ty and ty != "myOrder":
            return
        self.metrics["private_msgs"] += 1
        identifier = str(self._msg_get(msg, "identifier") or "")
        uuid_value = str(self._msg_get(msg, "uuid") or "")
        state = str(self._msg_get(msg, "state") or "")
        market = str(self._msg_get(msg, "code") or "")
        side_raw = str(self._msg_get(msg, "ask_bid") or "").upper()
        side = "bid" if side_raw == "BID" else "ask" if side_raw == "ASK" else ""

        pending = self.pending.get(identifier) if identifier else None
        if pending is None and uuid_value:
            pending = next((p for p in self.pending.values() if p.uuid and p.uuid == uuid_value), None)
        if pending is None:
            self._record_orphan(msg, identifier, uuid_value, market, state)
            return
        if not uuid_value and pending.uuid:
            uuid_value = pending.uuid
        if uuid_value and not pending.uuid:
            pending.uuid = uuid_value
        if side and pending.side != side:
            log.warning("[주문방향불일치] %s %s != %s", identifier, pending.side, side)

        try:
            executed = float(self._msg_get(msg, "executed_volume") or 0.0)
            avg_price = float(self._msg_get(msg, "avg_price") or 0.0)
            remaining = float(self._msg_get(msg, "remaining_volume") or 0.0)
            trade_price = float(self._msg_get(msg, "price") or 0.0)
            fee = self._msg_get(msg, "trade_fee")
            fee_val = float(fee) if fee is not None else None
        except (TypeError, ValueError):
            self._note_error(f"fill_parse:{identifier}")
            return

        pending.remaining_qty = remaining
        if state in ("trade", "done"):
            fill_price = trade_price if state == "trade" and trade_price > 0 else avg_price
            self._apply_fill(
                pending,
                executed_qty=executed,
                avg_price=avg_price,
                state=state,
                trade_price=fill_price,
                exchange_fee=fee_val,
            )
            if state == "done":
                self._settle_pending(pending, "done")
                log.info(
                    "[체결확정] %s %s 체결=%.8f 평균=%.8f (id=%s)",
                    pending.market, pending.side, executed, avg_price, pending.identifier,
                )
        elif state in ("cancel", "prevented"):
            if pending.side == "ask":
                # 부분 체결분만 손익 반영(이미 반영됨) → 남은 수량은 포지션에 유지
                self._settle_pending(pending, "cancel")
                log.warning(
                    "[청산취소:%s] %s 체결=%.8f 잔량=%.8f — 남은 수량은 재시도 대상",
                    pending.reason, pending.market, executed, remaining,
                )
            else:
                self._settle_pending(pending, "cancel")
                pos = self.positions.get(pending.market)
                log.warning(
                    "[진입취소] %s 체결=%.8f 잔량=%.8f %s",
                    pending.market, executed, remaining,
                    "부분 체결분만 보유" if pos else "체결 없음",
                )
        elif state in ("wait", "watch"):
            if pending.state == "submitting":
                pending.state = "open"
        else:
            log.warning("[주문상태미상] %s state=%r (잠금 유지)", pending.identifier, state)
            pending.state = "uncertain"

    def _record_orphan(self, msg: Dict[str, Any], identifier: str, uuid_value: str, market: str, state: str) -> None:
        entry = {
            "identifier": identifier,
            "uuid": uuid_value,
            "market": market,
            "state": state,
            "received_wall": self.wall_clock(),
            "raw": {k: v for k, v in list(msg.items())[:20]},
        }
        self.orphan_fills.append(entry)
        if len(self.orphan_fills) > 200:
            self.orphan_fills.pop(0)
        log.warning(
            "[미추적체결] id=%s uuid=%s %s state=%s — 자동 반영하지 않고 기록만 합니다",
            identifier or "-", uuid_value or "-", market or "-", state or "-",
        )

    @staticmethod
    def _msg_get(msg: Dict[str, Any], field_name: str) -> Any:
        aliases = {
            "type": ("type", "ty"),
            "code": ("code", "cd"),
            "uuid": ("uuid", "uid"),
            "ask_bid": ("ask_bid", "ab"),
            "state": ("state", "s"),
            "price": ("price", "p"),
            "avg_price": ("avg_price", "ap"),
            "executed_volume": ("executed_volume", "ev"),
            "remaining_volume": ("remaining_volume", "rv"),
            "trade_fee": ("trade_fee", "tf"),
            "identifier": ("identifier", "id"),
            "timestamp": ("timestamp", "tms"),
        }
        for key in aliases.get(field_name, (field_name,)):
            if key in msg:
                return msg[key]
        return None

    # ---- 대사 ----------------------------------------------------------
    def _uncertain_orders(self) -> List[PendingOrder]:
        return [p for p in self.pending.values() if p.state == "uncertain" and not p.settled]

    async def reconcile_pending(self) -> None:
        """submitting/uncertain 주문을 REST로 재조회. 확인 안 되면 잠금 유지(추측·재전송 금지)."""
        now = self.clock()
        for pending in list(self.pending.values()):
            if not pending.active:
                continue
            if now - pending.last_query_ts < self.cfg.reconcile_interval_sec:
                continue
            stale = (self.wall_clock() - pending.created_wall) >= self.cfg.uncertain_stale_sec
            if not self.cfg.live_trading:
                if stale and not pending.manual_reconcile:
                    pending.manual_reconcile = True
                continue
            pending.last_query_ts = now
            pending.query_attempts += 1
            self.metrics["reconcile_queries"] += 1
            outcome, body = await self.executor.query_order(
                uuid_value=pending.uuid, identifier=pending.identifier
            )
            if outcome == "found":
                pending.uuid = str(body.get("uuid") or pending.uuid)
                state = str(body.get("state") or "")
                if state in ("wait", "watch"):
                    executed = float(body.get("executed_volume") or 0.0)
                    if executed > pending.filled_qty:
                        # 부분체결이 쌓였는데 WS 이벤트를 놓친 경우 REST 값으로 보충
                        self._apply_fill(
                            pending,
                            executed_qty=executed,
                            avg_price=self._resolve_fill_price(pending, body, executed),
                            state=state,
                        )
                    pending.state = "open"
                elif state in ("cancel", "prevented"):
                    self._settle_pending(pending, "cancel", "조회: 취소")
                elif state == "done":
                    executed = float(body.get("executed_volume") or 0.0)
                    self._apply_fill(
                        pending,
                        executed_qty=executed,
                        avg_price=self._resolve_fill_price(pending, body, executed),
                        state="done",
                    )
                    self._settle_pending(pending, "done")
                else:
                    pending.state = "uncertain"
                continue
            if outcome == "not_found":
                # 주문이 실제로 없음이 확인된 경우에만 잠금 해제. 단, 제출 직후 오탐을 피하려
                # 최초 1회는 보류하고 두 번째 확인에서 해제한다.
                if pending.query_attempts >= 2:
                    self._settle_pending(pending, "rejected", "조회: 주문 없음(미접수)")
                    log.warning("[대사-미접수확정] %s 주문이 거래소에 없습니다(잠금 해제)", pending.identifier)
                continue
            # unknown → 잠금 유지
            if stale and not pending.manual_reconcile:
                pending.manual_reconcile = True
                log.error(
                    "[수동대사필요] %s %s 주문 상태를 확인할 수 없습니다(15분 경과). "
                    "업비트 주문내역에서 확인 전까지 재주문·슬롯해제 금지",
                    pending.market, pending.identifier,
                )

    # ---- 킬스위치/워치독 -------------------------------------------------
    def mark_to_market_pnl(self) -> float:
        total = 0.0
        for market, pos in self.positions.items():
            ctx = self.contexts.get(market)
            mark = ctx.best_bid if ctx and ctx.best_bid > 0 else pos.entry_price
            total += pos.unrealized_net_pnl(mark, self.cfg.fee_rate_per_side)
        return total

    def effective_pnl(self) -> float:
        pnl = self.realized_pnl_krw
        if self.cfg.include_unrealized_in_kill:
            pnl += self.mark_to_market_pnl()
        return pnl

    def trip_kill_switch(self, reason: str) -> None:
        if self.kill_switch:
            return
        self.kill_switch = True
        self.trip_reason = reason
        log.error("[킬스위치] %s | 실현=%+.0f원 평가=%+.0f원", reason, self.realized_pnl_krw, self.mark_to_market_pnl())

    def _reset_daily_if_needed(self) -> None:
        today = self._kst_date()
        if today != self.trade_date:
            log.info("[일일리셋] %s → %s (실현 %+.0f원)", self.trade_date, today, self.realized_pnl_krw)
            self.trade_date = today
            self.realized_pnl_krw = 0.0
            self.closed_trades.clear()
            self.kill_switch = False
            self.trip_reason = ""

    async def watchdog(self) -> None:
        while not self.stop_event.is_set():
            await self._sleep(0.5)
            if self.stop_event.is_set():
                break
            try:
                await self.watchdog_tick()
            except Exception as exc:  # 워치독은 절대 죽지 않는다
                self._note_error(f"watchdog:{type(exc).__name__}: {exc}")
                log.exception("[워치독오류]")

    async def watchdog_tick(self) -> None:
        """워치독 1회 순회(킬스위치 → 타임컷 → 주문 대사). 테스트에서 직접 호출한다."""
        self._reset_daily_if_needed()
        if not self.kill_switch and self.effective_pnl() <= self.cfg.intraday_max_loss_krw:
            self.trip_kill_switch(
                f"일중 손실 한도 도달(실효 {self.effective_pnl():+.0f}원 ≤ {self.cfg.intraday_max_loss_krw:+.0f}원)"
            )
        if not self._silent_reported and self.started_wall and self.wall_clock() - self.started_wall >= 12:
            self._silent_reported = True
            missing = sorted(set(self.leader_to_market) - self.metrics["leader_symbols_seen"])
            self.metrics["leader_silent_symbols"] = missing
            if missing:
                log.warning(
                    "[리드무응답] 12초간 체결 틱이 없는 심볼 %d개: %s",
                    len(missing), ",".join(missing),
                )
        now = self.clock()
        for market, pos in list(self.positions.items()):
            ctx = self.contexts.get(market)
            if not ctx:
                continue
            age = ctx.quote_age_ms(now)
            if time_cut_due(pos, now, self.cfg):
                if age is None or age > self.cfg.stale_quote_ms * 4:
                    log.warning("[타임컷보류] %s 시세가 오래되어 청산가를 정할 수 없습니다(age=%s)", market, age)
                    continue
                await self.close_position(market, ctx.best_bid, "TIME_CUT")
        await self.reconcile_pending()

    # ---- 상태 저장/복원 -------------------------------------------------
    def snapshot(self) -> Dict[str, Any]:
        return {
            "version": 1,
            "module": "upbit_lead_lag_scalper",
            "trade_date": self.trade_date,
            "realized_pnl_krw": self.realized_pnl_krw,
            "kill_switch": self.kill_switch,
            "trip_reason": self.trip_reason,
            "positions": {
                m: {
                    "market": p.market,
                    "entry_price": p.entry_price,
                    "qty": p.qty,
                    "entry_wall_ts": p.entry_wall_ts,
                    "entry_identifier": p.entry_identifier,
                    "peak_price": p.peak_price,
                    "trailing_armed": p.trailing_armed,
                }
                for m, p in self.positions.items()
            },
            # 모의 주문은 즉시 정산되므로 상태 파일에 남기지 않는다(재시작 잠금 방지).
            "pending": {
                i: {
                    "identifier": p.identifier,
                    "market": p.market,
                    "side": p.side,
                    "ord_type": p.ord_type,
                    "request_krw": p.request_krw,
                    "request_qty": p.request_qty,
                    "reason": p.reason,
                    "uuid": p.uuid,
                    "state": p.state,
                    "filled_qty": p.filled_qty,
                    "avg_price": p.avg_price,
                    "remaining_qty": p.remaining_qty,
                    "accounted_qty": p.accounted_qty,
                    "created_wall": p.created_wall,
                    "manual_reconcile": p.manual_reconcile,
                    "settled": p.settled,
                    "error": p.error,
                }
                for i, p in self.pending.items()
                if self.cfg.live_trading and (p.active or p.filled_qty > 0)
            },
            "closed_trades": self.closed_trades[-50:],
            "orphan_fills": self.orphan_fills[-50:],
        }

    def save_state(self) -> None:
        try:
            self.store.save(self.snapshot())
        except Exception as exc:
            self._note_error(f"state_save:{type(exc).__name__}: {exc}")
            log.error("[상태저장실패] %s", exc)

    def load_state(self) -> None:
        data = self.store.load()
        if not data:
            return
        self.trade_date = str(data.get("trade_date") or self.trade_date)
        try:
            self.realized_pnl_krw = float(data.get("realized_pnl_krw") or 0.0)
        except (TypeError, ValueError):
            self.realized_pnl_krw = 0.0
        self.closed_trades = list(data.get("closed_trades") or [])
        self.orphan_fills = list(data.get("orphan_fills") or [])
        now = self.clock()
        wall = self.wall_clock()
        for market, row in (data.get("positions") or {}).items():
            try:
                entry = float(row["entry_price"])
                qty = float(row["qty"])
            except (KeyError, TypeError, ValueError):
                continue
            if entry <= 0 or qty <= 0:
                continue
            wall_ts = float(row.get("entry_wall_ts") or 0.0)
            self.positions[market] = PositionState(
                market=market,
                entry_price=entry,
                qty=qty,
                entry_ts=now - max(0.0, wall - wall_ts) if wall_ts else now,
                entry_wall_ts=wall_ts,
                entry_identifier=str(row.get("entry_identifier") or ""),
                peak_price=float(row.get("peak_price") or entry),
                trailing_armed=bool(row.get("trailing_armed")),
            )
        for ident, row in (data.get("pending") or {}).items():
            try:
                pending = PendingOrder(
                    identifier=ident,
                    market=str(row["market"]),
                    side=str(row["side"]),
                    ord_type=str(row.get("ord_type") or ""),
                    request_krw=float(row.get("request_krw") or 0.0),
                    request_qty=float(row.get("request_qty") or 0.0),
                    reason=str(row.get("reason") or ""),
                    uuid=str(row.get("uuid") or ""),
                    state=str(row.get("state") or "uncertain"),
                    filled_qty=float(row.get("filled_qty") or 0.0),
                    avg_price=float(row.get("avg_price") or 0.0),
                    remaining_qty=float(row.get("remaining_qty") or 0.0),
                    accounted_qty=float(row.get("accounted_qty") or 0.0),
                    created_ts=now,
                    created_wall=float(row.get("created_wall") or wall),
                    updated_ts=now,
                    manual_reconcile=bool(row.get("manual_reconcile")),
                    settled=bool(row.get("settled")),
                    error=str(row.get("error") or ""),
                )
            except (KeyError, TypeError, ValueError):
                continue
            if pending.active:
        # 재시작 직후에는 체결 여부를 알 수 없으므로 잠금 유지(불확실)
                pending.state = "uncertain"
                pending.settled = False
            self.pending[ident] = pending
            if pending.active:
                self.market_pending[pending.market] = ident

    # ---- 실행 ----------------------------------------------------------
    def _tasks(self) -> List[asyncio.Task]:
        tasks = [
            asyncio.create_task(self.stream_leader(), name="leader"),
            asyncio.create_task(self.stream_upbit_public(), name="upbit_public"),
            asyncio.create_task(self.process_events(), name="events"),
            asyncio.create_task(self.watchdog(), name="watchdog"),
        ]
        # 모의 모드에서는 사설 WS를 태스크로 넣지 않는다(즉시 끝나면 실행 전체가 종료된다)
        if self.cfg.live_trading:
            tasks.append(asyncio.create_task(self.stream_upbit_private(), name="upbit_private"))
        return tasks

    async def run(self, duration: Optional[float] = None) -> None:
        problems = self.cfg.validate()
        for level, message in problems:
            (log.warning if level == "warn" else log.error)("[설정%s] %s", level, message)
        if any(level == "error" for level, _ in problems):
            raise SystemExit("설정 오류로 시작하지 않습니다")
        self.started_wall = self.wall_clock()
        self.ended_wall = 0.0
        self.load_state()
        await self.executor.prepare()
        await self.initialize_universe()
        if self.positions:
            log.warning("[재시작] 이전 포지션 %d개 복원: %s", len(self.positions), list(self.positions))
        if self.pending:
            log.warning("[재시작] 미확정 주문 %d개 잠금 유지: %s", len(self.pending), list(self.pending))
        self.save_state()
        tasks = self._tasks()
        try:
            if duration:
                try:
                    await asyncio.wait_for(self._gather(tasks), timeout=duration)
                except asyncio.TimeoutError:
                    log.info("[종료] 지정 시간(%.0fs) 도달", duration)
            else:
                await self._gather(tasks)
        finally:
            await self.shutdown(tasks)

    async def _gather(self, tasks: List[asyncio.Task]) -> None:
        stop_task = asyncio.create_task(self.stop_event.wait())
        try:
            done, _pending = await asyncio.wait([*tasks, stop_task], return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task is stop_task:
                    continue
                exc = task.exception() if not task.cancelled() else None
                if exc is not None:
                    self._note_error(f"task:{task.get_name()}:{type(exc).__name__}: {exc}")
                    log.error("[태스크종료] %s: %s", task.get_name(), exc)
                else:
                    log.warning("[태스크종료] %s가 정상 종료했습니다", task.get_name())
        finally:
            stop_task.cancel()

    async def shutdown(self, tasks: Sequence[asyncio.Task]) -> None:
        self.stop_event.set()
        self.ended_wall = self.wall_clock()
        for task in tasks:
            task.cancel()
        # websockets는 close 핸드셰이크에 최대 10초를 쓸 수 있어, 종료가 길어지지 않게 끊는다.
        await asyncio.wait(tasks, timeout=3.0)
        self.save_state()
        try:
            await asyncio.wait_for(self.executor.close(), timeout=3.0)
        except Exception:  # pragma: no cover - 종료 지연은 무시
            pass

    # ---- 요약 ----------------------------------------------------------
    @staticmethod
    def _pct(values: Iterable[float], q: float) -> Optional[float]:
        data = sorted(values)
        if not data:
            return None
        idx = min(len(data) - 1, max(0, int(round(q * (len(data) - 1)))))
        return data[idx]

    def summary(self) -> Dict[str, Any]:
        lat_leader = list(self._latency_leader)
        lat_upbit = list(self._latency_upbit)
        traded = len(self.closed_trades)
        wins = sum(1 for t in self.closed_trades if t.get("net_krw", 0) > 0)
        return {
            "duration_sec": round(
                (self.ended_wall or self.wall_clock()) - self.started_wall, 1
            ) if self.started_wall else 0.0,
            "lead_feed": self.feed.name,
            "live_trading": self.cfg.live_trading,
            "markets": list(self.contexts),
            "leader_symbols_seen": sorted(self.metrics["leader_symbols_seen"]),
            "leader_msgs": self.metrics["leader_msgs"],
            "leader_ticks": self.metrics["leader_ticks"],
            "upbit_msgs": dict(self.metrics["up_msgs"]),
            "private_msgs": self.metrics["private_msgs"],
            "orderbook_incomplete": self.metrics["orb_incomplete"],
            "signals_evaluated": self.metrics["signals_evaluated"],
            "signals_passed": self.metrics["signals_passed"],
            "taker_blocked": self.metrics["taker_blocked"],
            "taker_sample_blocked": self.metrics["taker_sample_blocked"],
            "leader_ticks_scaled": self.metrics["leader_ticks_scaled"],
            "taker_filter": {
                "enabled": self.cfg.require_taker_buy_ratio,
                "min_ratio": self.cfg.min_taker_buy_ratio,
                "window_sec": self.cfg.taker_window_sec,
                "min_sample_krw": self.cfg.min_taker_sample_krw,
            },
            "positions_open": len(self.positions),
            "closed_trades": traded,
            "win_rate": (wins / traded * 100.0) if traded else None,
            "realized_pnl_krw": round(self.realized_pnl_krw, 2),
            "rejected": self.metrics["rejected"],
            "uncertain": self.metrics["uncertain"],
            "reconcile_queries": self.metrics["reconcile_queries"],
            "ws_reconnects": self.metrics["ws_reconnects"],
            "feed_rejections": self.metrics["feed_rejections"],
            "leader_silent_symbols": self.metrics["leader_silent_symbols"],
            "errors": self.metrics["errors"],
            "error_samples": self._reported_errors[:8],
            "latency_leader_ms": {
                "p50": self._pct(lat_leader, 0.5),
                "p95": self._pct(lat_leader, 0.95),
                "n": len(lat_leader),
            },
            "latency_upbit_ms": {
                "p50": self._pct(lat_upbit, 0.5),
                "p95": self._pct(lat_upbit, 0.95),
                "n": len(lat_upbit),
            },
            "kill_switch": self.kill_switch,
            "trip_reason": self.trip_reason,
        }


# --------------------------------------------------------------------------
# 9. CLI
# --------------------------------------------------------------------------
def _configure_logging(level: str, log_file: str = "") -> None:
    handlers: List[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        pathlib.Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )


def _env_float(name: str, default: float) -> float:
    """환경변수 숫자 읽기. 없거나 잘못된 값이면 기본값(경고 로그)."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        log.warning("[설정경고] %s=%r 는 숫자가 아니라 기본값 %s 사용", name, raw, default)
        return default


def build_config_from_env(args: argparse.Namespace) -> BotConfig:
    live = os.getenv("LIVE_TRADING", "0") == "1"
    if args.live:  # pragma: no cover - CLI로는 실전을 열지 않는다
        log.error("--live 플래그는 지원하지 않습니다. 실전은 LIVE_TRADING=1 환경변수로만 열 수 있습니다.")
    cfg = BotConfig(
        live_trading=live,
        access_key=os.getenv("UPBIT_ACCESS_KEY", ""),
        secret_key=os.getenv("UPBIT_SECRET_KEY", ""),
        lead_feed=args.lead_feed,
        top_n_markets=args.top_n,
        order_krw=args.order_krw,
        state_path=args.state or "",
        lock_path=args.lock or "",
        require_taker_buy_ratio=os.getenv("TAKER_FILTER", "1").strip() != "0",
        taker_window_sec=_env_float("TAKER_WINDOW_SEC", BotConfig.taker_window_sec),
        min_taker_buy_ratio=_env_float("MIN_TAKER_BUY_RATIO", BotConfig.min_taker_buy_ratio),
        min_taker_sample_krw=_env_float("MIN_TAKER_SAMPLE_KRW", BotConfig.min_taker_sample_krw),
    )
    return cfg


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="업비트 Lead-Lag + OBI 스캘퍼 (독립 모듈, 기본 모의)")
    parser.add_argument("--duration", type=float, default=0.0, help="지정 초 후 종료(0=무한)")
    parser.add_argument("--top-n", type=int, default=10, help="거래대금 상위 마켓 수")
    parser.add_argument("--order-krw", type=float, default=100_000.0, help="1회 진입 금액(원)")
    parser.add_argument("--lead-feed", choices=["binance", "bybit"], default="binance", help="선행 거래소 피드")
    parser.add_argument("--state", default="", help="상태 파일 경로(실전 봇 상태 파일 금지)")
    parser.add_argument("--lock", default="", help="단일 인스턴스 잠금 파일")
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--log-file", default="")
    parser.add_argument("--live", action="store_true", help="(무시) 실전은 LIVE_TRADING=1 환경변수만")
    parser.add_argument("--json-summary", default="", help="요약 JSON을 저장할 경로")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    _configure_logging(args.log_level, args.log_file)
    cfg = build_config_from_env(args)
    log.warning(
        "=== Lead-Lag 스캘퍼 시작 (모드=%s, 피드=%s, 주문=%.0f원, 상위=%d) ===",
        "실전" if cfg.live_trading else "모의(DRY-RUN)",
        cfg.lead_feed,
        cfg.order_krw,
        cfg.top_n_markets,
    )
    if cfg.live_trading:
        log.error("!!! LIVE_TRADING=1 — 실제 주문이 나갑니다. 이 모듈은 아직 실전 편입 검증 전입니다. !!!")

    lock = InstanceLock(cfg.lock_path or str(pathlib.Path(cfg.state_file()).with_suffix(".lock")))
    if not lock.acquire():
        log.error("[단일인스턴스] 이미 실행 중입니다: %s", lock.path)
        return 2

    scalper = LeadLagScalper(cfg)

    async def _run() -> Dict[str, Any]:
        await scalper.run(duration=args.duration or None)
        return scalper.summary()

    try:
        summary = asyncio.run(_run())
    except KeyboardInterrupt:  # pragma: no cover
        summary = scalper.summary()
    finally:
        lock.release()

    print("\n=== SMOKE SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    if args.json_summary:
        pathlib.Path(args.json_summary).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.json_summary).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
