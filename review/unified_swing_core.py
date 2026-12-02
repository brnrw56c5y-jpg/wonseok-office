"""Shared, broker-neutral swing/risk core. No broker imports and no live-order path."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from math import isfinite
from typing import Dict, Iterable, Mapping, Optional, Sequence


class Venue(str, Enum):
    KRX = "krx"
    NXT = "nxt"
    UPBIT = "upbit"


class Book(str, Enum):
    KRX_DAY = "krx_day"
    KRX_SWING = "krx_swing"
    NXT_SWING = "nxt_swing"
    UPBIT_DAY = "upbit_day"
    UPBIT_SWING = "upbit_swing"


class Regime(str, Enum):
    BULL = "bull"
    SIDEWAYS = "sideways"
    BEAR = "bear"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class RiskConfig:
    # All rates are decimal fractions, not percentage points.
    stock_round_trip_cost: float = 0.0040
    crypto_round_trip_cost: float = 0.0030
    stock_slippage_round_trip: float = 0.0010
    crypto_slippage_round_trip: float = 0.0015
    risk_per_trade_nav: float = 0.006
    max_open_risk_nav: float = 0.025
    max_positions_per_book: int = 3
    max_holding_days: int = 5
    sideways_min_score: float = 85.0
    bull_min_score: float = 70.0
    bear_entries_allowed: bool = False
    live_orders_enabled: bool = False

    def validate(self) -> None:
        rates = (
            self.stock_round_trip_cost, self.crypto_round_trip_cost,
            self.stock_slippage_round_trip, self.crypto_slippage_round_trip,
            self.risk_per_trade_nav, self.max_open_risk_nav,
        )
        if any(not isfinite(x) or x < 0 for x in rates):
            raise ValueError("risk/cost rates must be finite and non-negative")
        if self.max_positions_per_book < 1 or self.max_holding_days < 1:
            raise ValueError("position and holding limits must be positive")
        if self.live_orders_enabled:
            raise RuntimeError("Live orders are deliberately disabled in this build")


@dataclass(frozen=True)
class Signal:
    score: float
    regime: Regime
    eligible: bool
    reasons: tuple[str, ...] = ()


@dataclass
class Position:
    position_id: str
    book: Book
    symbol: str
    qty: float
    entry_price: float
    stop_price: float
    initial_risk_per_unit: float
    entry_index: int
    entry_fee_paid: float
    highest_price: float
    partial_taken: bool = False
    break_even_armed: bool = False


@dataclass
class Reservation:
    order_id: str
    book: Book
    symbol: str
    cash: float
    status: str = "reserved"


@dataclass
class PortfolioLedger:
    # Virtual books share one broker account but never share spendable cash.
    cash_by_book: Dict[Book, float]
    positions: Dict[str, Position] = field(default_factory=dict)
    reservations: Dict[str, Reservation] = field(default_factory=dict)
    realized_pnl: Dict[Book, float] = field(default_factory=dict)

    def available(self, book: Book) -> float:
        reserved = sum(
            r.cash for r in self.reservations.values()
            if r.book == book and r.status == "reserved"
        )
        return max(0.0, self.cash_by_book.get(book, 0.0) - reserved)

    def book_positions(self, book: Book) -> list[Position]:
        return [p for p in self.positions.values() if p.book == book]

    def open_risk(self) -> float:
        return sum(max(0.0, p.entry_price - p.stop_price) * p.qty
                   for p in self.positions.values())


def classify_regime(close: float, ma20: float, ma60: float,
                    ma20_prev: float, adx14: float) -> Regime:
    values = (close, ma20, ma60, ma20_prev, adx14)
    if any(not isfinite(v) or v <= 0 for v in values):
        return Regime.UNKNOWN
    if close > ma20 > ma60 and ma20 > ma20_prev and adx14 >= 18:
        return Regime.BULL
    if close < ma60 and ma20 < ma60:
        return Regime.BEAR
    return Regime.SIDEWAYS


def score_swing_setup(*, close: float, ma20: float, ma60: float,
                      relative_strength: float, volume_ratio: float,
                      contraction_ratio: float, breakout: bool,
                      spread_ratio: float, index_regime: Regime) -> Signal:
    """Score only fully-closed bars. Missing/invalid inputs fail closed."""
    vals = (close, ma20, ma60, relative_strength, volume_ratio,
            contraction_ratio, spread_ratio)
    if any(not isfinite(v) for v in vals):
        return Signal(0.0, index_regime, False, ("invalid_data",))
    if min(close, ma20, ma60, volume_ratio, contraction_ratio) <= 0:
        return Signal(0.0, index_regime, False, ("non_positive_data",))
    if spread_ratio < 0 or spread_ratio > 0.01:
        return Signal(0.0, index_regime, False, ("spread_out_of_range",))

    score = 0.0
    reasons = []
    if index_regime == Regime.BEAR:
        return Signal(0.0, index_regime, False, ("bear_market",))
    if close > ma20 > ma60:
        score += 20; reasons.append("trend_template")
    if ma20 > ma60:
        score += 10; reasons.append("moving_average_alignment")
    if relative_strength > 0:
        score += 15; reasons.append("relative_strength")
    if contraction_ratio <= 0.75:
        score += 15; reasons.append("volatility_contraction")
    if breakout and volume_ratio >= 1.5:
        score += 25; reasons.append("volume_breakout")
    if spread_ratio <= 0.002:
        score += 15; reasons.append("liquid_spread")

    threshold = 85.0 if index_regime == Regime.SIDEWAYS else 70.0
    return Signal(score, index_regime, score >= threshold, tuple(reasons))


def round_trip_cost(venue: Venue, cfg: RiskConfig) -> float:
    if venue == Venue.UPBIT:
        return cfg.crypto_round_trip_cost + cfg.crypto_slippage_round_trip
    return cfg.stock_round_trip_cost + cfg.stock_slippage_round_trip


def position_size(*, nav: float, available_cash: float, entry: float,
                  stop: float, venue: Venue, cfg: RiskConfig,
                  allocation_cap: float) -> float:
    cfg.validate()
    if not all(isfinite(x) for x in (nav, available_cash, entry, stop, allocation_cap)):
        return 0.0
    if nav <= 0 or available_cash <= 0 or entry <= 0 or stop <= 0 or stop >= entry:
        return 0.0
    risk_cash = nav * cfg.risk_per_trade_nav
    cost = round_trip_cost(venue, cfg)
    loss_per_unit = entry - stop + entry * cost
    by_risk = risk_cash / loss_per_unit
    by_cash = min(available_cash, nav * allocation_cap) / (entry * (1 + cost / 2))
    return max(0.0, min(by_risk, by_cash))


def reserve_cash(ledger: PortfolioLedger, *, order_id: str, book: Book,
                 symbol: str, amount: float, cfg: RiskConfig) -> None:
    cfg.validate()
    if order_id in ledger.reservations:
        raise ValueError("duplicate order_id")
    if not isfinite(amount) or amount <= 0 or amount > ledger.available(book):
        raise ValueError("insufficient virtual-book cash")
    if len(ledger.book_positions(book)) >= cfg.max_positions_per_book:
        raise ValueError("book position limit")
    ledger.reservations[order_id] = Reservation(order_id, book, symbol, amount)


def release_reservation(ledger: PortfolioLedger, order_id: str) -> None:
    reservation = ledger.reservations.get(order_id)
    if reservation is None:
        raise KeyError(order_id)
    reservation.status = "released"


def record_fill(ledger: PortfolioLedger, *, order_id: str, position_id: str,
                qty: float, fill_price: float, stop_price: float,
                entry_index: int, fee_rate: float) -> Position:
    reservation = ledger.reservations.get(order_id)
    if reservation is None or reservation.status != "reserved":
        raise ValueError("fill requires an active reservation")
    if position_id in ledger.positions:
        raise ValueError("duplicate position_id")
    if not all(isfinite(x) for x in (qty, fill_price, stop_price, fee_rate)):
        raise ValueError("non-finite fill")
    if qty <= 0 or fill_price <= 0 or stop_price <= 0 or stop_price >= fill_price:
        raise ValueError("invalid fill")
    gross = qty * fill_price
    fee = gross * fee_rate
    total = gross + fee
    if total > reservation.cash + 1e-8:
        raise ValueError("fill exceeds reserved cash")
    book = reservation.book
    ledger.cash_by_book[book] -= total
    reservation.status = "filled"
    p = Position(position_id, book, reservation.symbol, qty, fill_price,
                 stop_price, fill_price - stop_price, entry_index, fee, fill_price)
    ledger.positions[position_id] = p
    return p


def evaluate_swing_exit(p: Position, *, bar_index: int, high: float,
                        low: float, close: float, cost_rate: float,
                        max_days: int = 5) -> tuple[str, float] | None:
    """Conservative OHLC rule: if stop and target occur in one bar, stop wins."""
    if not all(isfinite(x) for x in (high, low, close, cost_rate)):
        return ("DATA_ERROR", 0.0)
    if low <= p.stop_price:
        return ("STOP", p.stop_price)
    p.highest_price = max(p.highest_price, high)
    r = (p.highest_price - p.entry_price) / p.initial_risk_per_unit
    if r >= 1.0 and not p.break_even_armed:
        p.stop_price = max(p.stop_price, p.entry_price * (1 + cost_rate))
        p.break_even_armed = True
    if r >= 2.0 and not p.partial_taken:
        p.partial_taken = True
        return ("PARTIAL", close)
    if bar_index - p.entry_index >= max_days:
        return ("TIME_EXIT", close)
    return None


class ExecutionGate:
    """Explicitly blocks all broker order calls in this development branch."""
    def __init__(self, live_orders_enabled: bool = False):
        self.live_orders_enabled = live_orders_enabled

    def submit(self, *_args, **_kwargs):
        if not self.live_orders_enabled:
            raise PermissionError("LIVE_ORDERS_DISABLED: paper/backtest only")
        raise PermissionError("No live broker adapter is implemented in this module")
