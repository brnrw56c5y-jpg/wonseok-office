"""CSV OHLCV walk-forward backtest. No network, broker or live-order imports.

CSV columns: date,open,high,low,close,volume,ma20,ma60,ma20_prev,
relative_strength,volume_ratio,contraction_ratio,breakout,index_regime.
Signals are evaluated at a completed bar; entry is next bar open. Stop is
checked before targets when both are touched in one bar (conservative).
"""
from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from unified_swing_core import Regime, RiskConfig, classify_regime, score_swing_setup


@dataclass
class Trade:
    entry_date: str
    exit_date: str
    side: str
    entry: float
    exit: float
    qty: float
    net_pnl: float
    net_return: float
    exit_reason: str


def number(row, key, default=None):
    raw = row.get(key, "")
    if raw in (None, ""):
        return default
    return float(raw)


def load_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    required = {"date", "open", "high", "low", "close", "volume"}
    if not rows or not required.issubset(rows[0]):
        raise ValueError(f"CSV must contain columns: {sorted(required)}")
    rows.sort(key=lambda r: r["date"])
    return rows


def run_backtest(rows, *, initial_cash=1_000_000, risk_fraction=0.006,
                 fee_round_trip=0.004, slippage_round_trip=0.001,
                 max_hold=5, allocation_cap=0.25):
    if len(rows) < 65:
        raise ValueError("At least 65 daily bars are required")
    cash = float(initial_cash)
    position = None
    trades = []
    equity = []
    cost_side = (fee_round_trip + slippage_round_trip) / 2

    for i, row in enumerate(rows):
        o, h, l, c = (number(row, k) for k in ("open", "high", "low", "close"))
        if min(o, h, l, c) <= 0 or l > min(o, c) or h < max(o, c):
            raise ValueError(f"Invalid OHLC at {row['date']}")

        # Manage an existing position using today's OHLC.
        if position is not None:
            exit_price = None
            reason = None
            if l <= position["stop"]:
                # Gap through stop is filled at open; otherwise stop price.
                exit_price = min(o, position["stop"])
                reason = "STOP"
            elif i - position["entry_i"] >= max_hold:
                exit_price = c
                reason = "TIME_EXIT"

            if exit_price is not None:
                qty = position["qty"]
                gross_exit = qty * exit_price
                net_exit = gross_exit * (1 - cost_side)
                pnl = net_exit - position["entry_cost"]
                cash += net_exit
                trades.append(Trade(
                    position["date"], row["date"], "LONG",
                    position["entry"], exit_price, qty, pnl,
                    pnl / position["entry_cost"], reason
                ))
                position = None

        # Evaluate signal after close; if triggered, enter at next day's open.
        if position is None and i + 1 < len(rows):
            regime_text = row.get("index_regime", "unknown").upper()
            try:
                regime = Regime(regime_text.lower())
            except ValueError:
                regime = Regime.UNKNOWN
            score = score_swing_setup(
                close=c,
                ma20=number(row, "ma20", float("nan")),
                ma60=number(row, "ma60", float("nan")),
                relative_strength=number(row, "relative_strength", float("nan")),
                volume_ratio=number(row, "volume_ratio", float("nan")),
                contraction_ratio=number(row, "contraction_ratio", float("nan")),
                breakout=str(row.get("breakout", "")).lower() in ("1", "true", "yes"),
                spread_ratio=number(row, "spread_ratio", 0.001),
                index_regime=regime,
            )
            if score.eligible:
                nxt = rows[i + 1]
                entry = number(nxt, "open")
                atr = number(row, "atr14")
                if atr is not None and atr > 0 and entry > 0:
                    stop = entry - 1.5 * atr
                    if 0 < stop < entry:
                        risk_cash = cash * risk_fraction
                        cost_per_unit = entry - stop + entry * cost_side
                        qty_risk = risk_cash / cost_per_unit
                        qty_cash = cash * allocation_cap / (entry * (1 + cost_side))
                        qty = min(qty_risk, qty_cash)
                        if qty > 0:
                            entry_cost = qty * entry * (1 + cost_side)
                            cash -= entry_cost
                            position = {
                                "date": nxt["date"], "entry_i": i + 1,
                                "entry": entry, "stop": stop, "qty": qty,
                                "entry_cost": entry_cost,
                            }

        marked = cash
        if position is not None:
            marked += position["qty"] * c * (1 - cost_side)
        equity.append({"date": row["date"], "equity": marked})

    # End-of-data liquidation, including exit-side costs.
    if position is not None:
        last = rows[-1]
        px = number(last, "close")
        net_exit = position["qty"] * px * (1 - cost_side)
        pnl = net_exit - position["entry_cost"]
        cash += net_exit
        trades.append(Trade(
            position["date"], last["date"], "LONG",
            position["entry"], px, position["qty"], pnl,
            pnl / position["entry_cost"], "END_OF_DATA"
        ))
        equity[-1]["equity"] = cash

    pnls = [t.net_pnl for t in trades]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    peak = initial_cash
    max_dd = 0.0
    for point in equity:
        peak = max(peak, point["equity"])
        if peak:
            max_dd = min(max_dd, point["equity"] / peak - 1)

    summary = {
        "initial_cash": initial_cash,
        "final_equity": round(cash, 2),
        "net_return_pct": round((cash / initial_cash - 1) * 100, 4),
        "trades": len(trades),
        "win_rate_pct": round(100 * len(wins) / len(trades), 2) if trades else 0,
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else None,
        "expectancy_per_trade": round(sum(pnls) / len(pnls), 2) if trades else 0,
        "max_drawdown_pct": round(max_dd * 100, 4),
        "fee_round_trip": fee_round_trip,
        "slippage_round_trip": slippage_round_trip,
    }
    return summary, trades, equity


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv_path")
    ap.add_argument("--cash", type=float, default=1_000_000)
    ap.add_argument("--fee", type=float, default=0.004)
    ap.add_argument("--slippage", type=float, default=0.001)
    ap.add_argument("--trades-out", default="backtest_trades.csv")
    ap.add_argument("--equity-out", default="backtest_equity.csv")
    args = ap.parse_args()

    summary, trades, equity = run_backtest(
        load_rows(args.csv_path), initial_cash=args.cash,
        fee_round_trip=args.fee, slippage_round_trip=args.slippage,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    with open(args.trades_out, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(asdict(trades[0]).keys()) if trades else
                                ["entry_date", "exit_date", "side", "entry", "exit",
                                 "qty", "net_pnl", "net_return", "exit_reason"])
        writer.writeheader()
        writer.writerows(asdict(t) for t in trades)
    with open(args.equity_out, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=["date", "equity"])
        writer.writeheader()
        writer.writerows(equity)


if __name__ == "__main__":
    main()
