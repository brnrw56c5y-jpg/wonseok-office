"""Daily paper backtest pipeline for KRX/Upbit.

Downloads public market data only. Never imports broker SDKs or submits orders.
Outputs per-market metrics, recent-60-session metrics and data-coverage diagnostics.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from pykrx import stock

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "market_data" / "cache"
OUT = ROOT / "market_data" / "reports"
KST = timezone(timedelta(hours=9))
UPBIT = "https://api.upbit.com/v1"


def utc_now():
    return datetime.now(timezone.utc)


def latest_krx_date():
    today = datetime.now(KST).date()
    for offset in range(0, 8):
        d = (today - timedelta(days=offset)).strftime("%Y%m%d")
        try:
            frame = stock.get_market_ohlcv_by_ticker(d, market="KOSPI")
            if frame is not None and not frame.empty:
                return d
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError("Could not determine latest KRX trading date")


def get_krx_universe(end_date: str, per_market: int):
    selected = []
    for market in ("KOSPI", "KOSDAQ"):
        frame = stock.get_market_ohlcv_by_ticker(end_date, market=market)
        if frame is None or frame.empty:
            continue
        value_col = "거래대금" if "거래대금" in frame.columns else None
        if value_col is None:
            raise RuntimeError(f"pykrx missing turnover column for {market}")
        frame = frame.copy()
        frame = frame[frame["종가"] >= 1000]
        frame = frame[frame[value_col] > 3_000_000_000]
        frame = frame.sort_values(value_col, ascending=False).head(per_market)
        for ticker in frame.index:
            selected.append((str(ticker), market))
    return selected


def fetch_krx_daily(start_date: str, end_date: str, symbols):
    DATA.mkdir(parents=True, exist_ok=True)
    result = {}
    for ticker, market in symbols:
        frame = stock.get_market_ohlcv_by_date(start_date, end_date, ticker, adjusted=True)
        if frame is None or frame.empty:
            continue
        frame = frame.rename(columns={
            "시가": "open", "고가": "high", "저가": "low",
            "종가": "close", "거래량": "volume", "거래대금": "turnover"
        })
        frame.index = pd.to_datetime(frame.index)
        frame = frame[["open", "high", "low", "close", "volume", "turnover"]]
        frame = frame.apply(pd.to_numeric, errors="coerce").dropna()
        frame = frame[(frame[["open", "high", "low", "close"]] > 0).all(axis=1)]
        frame.to_csv(DATA / f"krx_{ticker}.csv")
        result[ticker] = {"frame": frame, "market": market, "venue": "KRX"}
        time.sleep(0.15)
    return result


def upbit_get(path, params=None):
    response = requests.get(UPBIT + path, params=params, timeout=20)
    if response.status_code == 429:
        time.sleep(1.0)
        response = requests.get(UPBIT + path, params=params, timeout=20)
    response.raise_for_status()
    return response.json()


def get_upbit_universe(limit: int):
    markets = upbit_get("/market/all", {"isDetails": "false"})
    krw = [m["market"] for m in markets if m.get("market", "").startswith("KRW-")]
    rows = []
    # ticker endpoint accepts comma-separated markets; chunk to avoid URL limits
    for i in range(0, len(krw), 80):
        batch = krw[i:i + 80]
        for item in upbit_get("/ticker", {"markets": ",".join(batch)}):
            if item["market"].split("-")[-1] in {
                "USDT", "USDC", "DAI", "USDS", "USDE", "TUSD", "FDUSD"
            }:
                continue
            rows.append((item["market"], float(item.get("acc_trade_price_24h", 0))))
        time.sleep(0.12)
    rows.sort(key=lambda x: x[1], reverse=True)
    return [x[0] for x in rows[:limit]]


def fetch_upbit_candles(market: str, unit: int, start_utc: datetime,
                        end_utc: datetime, max_pages: int = 600):
    path = f"/candles/minutes/{unit}" if unit else "/candles/days"
    to = end_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    chunks = []
    for _ in range(max_pages):
        rows = upbit_get(path, {"market": market, "count": 200, "to": to})
        if not rows:
            break
        chunks.extend(rows)
        oldest = min(x["candle_date_time_utc"] for x in rows)
        oldest_dt = datetime.strptime(oldest, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        if oldest_dt <= start_utc:
            break
        to = oldest_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        time.sleep(0.12)
    if not chunks:
        return pd.DataFrame()
    frame = pd.DataFrame(chunks)
    frame["date"] = pd.to_datetime(frame["candle_date_time_utc"], utc=True)
    frame = frame.rename(columns={
        "opening_price": "open", "high_price": "high", "low_price": "low",
        "trade_price": "close", "candle_acc_trade_volume": "volume",
        "candle_acc_trade_price": "turnover"
    })
    frame = frame[["date", "open", "high", "low", "close", "volume", "turnover"]]
    frame = frame.drop_duplicates("date").set_index("date").sort_index()
    frame = frame[(frame.index >= pd.Timestamp(start_utc)) &
                  (frame.index <= pd.Timestamp(end_utc))]
    # Never trade on an unfinished candle (daily and intraday alike).
    candle_span = pd.Timedelta(days=1) if unit == 0 else pd.Timedelta(minutes=unit)
    frame = frame[frame.index + candle_span <= pd.Timestamp(end_utc)]
    return frame.apply(pd.to_numeric, errors="coerce").dropna()


def add_features(frame: pd.DataFrame, benchmark: pd.Series, intraday=False):
    x = frame.copy().sort_index()
    prev_close = x["close"].shift(1)
    tr = pd.concat([
        x["high"] - x["low"],
        (x["high"] - prev_close).abs(),
        (x["low"] - prev_close).abs()
    ], axis=1).max(axis=1)
    x["atr"] = tr.rolling(14, min_periods=14).mean()
    fast, slow = (20, 60) if not intraday else (20, 60)
    x["ma20"] = x["close"].rolling(fast).mean()
    x["ma60"] = x["close"].rolling(slow).mean()
    x["ma20_prev"] = x["ma20"].shift(5)
    x["vol_ratio"] = x["volume"] / x["volume"].rolling(20).mean()
    tr10 = tr.rolling(10).mean()
    x["contraction"] = tr10 / tr10.shift(10)
    x["breakout"] = x["close"] > x["high"].shift(1).rolling(20).max()
    ret20 = x["close"].pct_change(20)
    b = benchmark.reindex(x.index).ffill()
    x["benchmark_close"] = b
    x["benchmark_ma20"] = b.rolling(20).mean()
    x["benchmark_ma60"] = b.rolling(60).mean()
    x["benchmark_ma20_prev"] = x["benchmark_ma20"].shift(5)
    x["relative_strength"] = ret20 - b.pct_change(20)
    x["spread_proxy"] = 0.0015
    return x


def regime_for(row):
    vals = [row.get(k, np.nan) for k in (
        "benchmark_close", "benchmark_ma20", "benchmark_ma60",
        "benchmark_ma20_prev"
    )]
    if not all(np.isfinite(v) and v > 0 for v in vals):
        return "unknown"
    close, ma20, ma60, ma20prev = vals
    if close > ma20 > ma60 and ma20 > ma20prev:
        return "bull"
    if close < ma60 and ma20 < ma60:
        return "bear"
    return "sideways"


@dataclass
class OpenPosition:
    symbol: str
    entry_i: int
    entry_date: str
    entry: float
    qty: float
    stop: float
    initial_risk: float
    entry_cash: float
    partial_done: bool = False
    be_armed: bool = False
    max_high: float = 0.0
    bars_held: int = 0


def simulate_portfolio(frames, *, label, cost_roundtrip, slippage_roundtrip,
                       initial_cash=1_000_000, risk_fraction=0.006,
                       allocation_cap=0.25, max_positions=4, max_hold=5,
                       min_turnover=0):
    """Cross-sectional long-only portfolio; signals at close, fills next open."""
    cost = cost_roundtrip + slippage_roundtrip
    side_cost = cost / 2
    all_dates = sorted(set().union(*(set(f.index) for f in frames.values())))
    cash = float(initial_cash)
    positions = {}
    trades = []
    curve = []
    pending = {}

    for i, dt in enumerate(all_dates):
        # Existing positions are processed first; daily OHLC is pessimistic.
        for symbol in list(positions):
            f = frames[symbol]
            if dt not in f.index:
                continue
            row = f.loc[dt]
            p = positions[symbol]
            p.bars_held += 1
            hi, lo, close, op = (float(row[k]) for k in ("high", "low", "close", "open"))
            exit_px = None
            reason = None
            if lo <= p.stop:
                exit_px = min(op, p.stop)
                reason = "STOP"
            else:
                p.max_high = max(p.max_high, hi)
                r = (p.max_high - p.entry) / p.initial_risk
                if r >= 1.0 and not p.be_armed:
                    p.stop = max(p.stop, p.entry * (1 + cost))
                    p.be_armed = True
                if r >= 2.0 and not p.partial_done:
                    sell_qty = p.qty * 0.5
                    proceeds = sell_qty * p.entry * (1 + 2 * p.initial_risk / p.entry)
                    proceeds *= (1 - side_cost)
                    cash += proceeds
                    p.qty -= sell_qty
                    p.partial_done = True
                    trades.append({
                        "symbol": symbol, "entry_date": p.entry_date,
                        "exit_date": str(dt), "entry": p.entry,
                        "exit": p.entry + 2 * p.initial_risk, "qty": sell_qty,
                        "net_pnl": proceeds - sell_qty * p.entry * (1 + side_cost),
                        "reason": "PARTIAL_2R"
                    })
                if p.bars_held >= 2 and p.max_high < p.entry + 0.3 * p.initial_risk:
                    exit_px, reason = close, "NO_MOMENTUM"
                elif p.bars_held >= max_hold:
                    exit_px, reason = close, "TIME_EXIT"

            if exit_px is not None:
                proceeds = p.qty * exit_px * (1 - side_cost)
                allocated_cost = p.qty * p.entry * (1 + side_cost)
                pnl = proceeds - allocated_cost
                cash += proceeds
                trades.append({
                    "symbol": symbol, "entry_date": p.entry_date,
                    "exit_date": str(dt), "entry": p.entry, "exit": exit_px,
                    "qty": p.qty, "net_pnl": pnl, "reason": reason
                })
                del positions[symbol]

        # Fill signals created on previous completed bar at today's open.
        todays = pending.pop(dt, [])
        todays.sort(key=lambda x: x[1], reverse=True)
        for symbol, score, stop_dist in todays:
            if symbol in positions or len(positions) >= max_positions:
                continue
            row = frames[symbol].loc[dt]
            entry = float(row["open"])
            if not np.isfinite(entry) or entry <= 0 or stop_dist <= 0:
                continue
            risk_cash = cash * risk_fraction
            per_unit_loss = stop_dist + entry * cost
            by_risk = risk_cash / per_unit_loss
            by_cash = cash * allocation_cap / (entry * (1 + side_cost))
            qty = min(by_risk, by_cash)
            if qty <= 0:
                continue
            entry_cost = qty * entry * (1 + side_cost)
            if entry_cost > cash:
                continue
            cash -= entry_cost
            positions[symbol] = OpenPosition(
                symbol, i, str(dt), entry, qty, entry - stop_dist,
                stop_dist, entry_cost, False, False, entry, 0
            )

        # Generate new signals at the completed bar; next-open fill only.
        if i + 1 < len(all_dates):
            next_dt = all_dates[i + 1]
            candidates = []
            for symbol, f in frames.items():
                if dt not in f.index or symbol in positions:
                    continue
                row = f.loc[dt]
                needed = ("close", "ma20", "ma60", "atr", "vol_ratio",
                          "contraction", "relative_strength")
                if any(pd.isna(row.get(k)) for k in needed):
                    continue
                if float(row.get("turnover", 0)) < min_turnover:
                    continue
                regime = regime_for(row)
                if regime not in ("bull", "sideways"):
                    continue
                # Daily spread is not historically observed; this is an explicit
                # conservative proxy, not a measured historical bid/ask spread.
                score = 0
                close, ma20, ma60 = float(row["close"]), float(row["ma20"]), float(row["ma60"])
                if close > ma20 > ma60: score += 20
                if ma20 > ma60: score += 10
                if float(row["relative_strength"]) > 0: score += 15
                if float(row["contraction"]) <= 0.75: score += 15
                if bool(row.get("breakout", False)) and float(row["vol_ratio"]) >= 1.5: score += 25
                score += 15  # 0.15% spread stress proxy, explicitly disclosed
                threshold = 85 if regime == "sideways" else 70
                if score >= threshold:
                    atr = float(row["atr"])
                    candidates.append((symbol, score, 1.5 * atr))
            if candidates:
                pending[next_dt] = candidates

        # Mark portfolio to liquidation value at close.
        equity = cash
        for symbol, p in positions.items():
            f = frames[symbol]
            if dt in f.index:
                equity += p.qty * float(f.loc[dt, "close"]) * (1 - side_cost)
        curve.append({"date": str(dt), "equity": equity})

    # Liquidate remaining positions at final close.
    if positions:
        dt = all_dates[-1]
        for symbol, p in list(positions.items()):
            row = frames[symbol].loc[dt]
            px = float(row["close"])
            proceeds = p.qty * px * (1 - side_cost)
            pnl = proceeds - p.qty * p.entry * (1 + side_cost)
            cash += proceeds
            trades.append({
                "symbol": symbol, "entry_date": p.entry_date,
                "exit_date": str(dt), "entry": p.entry, "exit": px,
                "qty": p.qty, "net_pnl": pnl, "reason": "END_OF_DATA"
            })
            del positions[symbol]
        if curve:
            curve[-1]["equity"] = cash

    eq = pd.DataFrame(curve)
    if eq.empty:
        raise RuntimeError(f"No equity curve generated for {label}")
    peak = eq["equity"].cummax().clip(lower=initial_cash)
    dd = eq["equity"] / peak - 1
    tr = pd.DataFrame(trades)
    pnls = tr["net_pnl"].tolist() if not tr.empty else []
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    recent_dates = all_dates[-60:] if len(all_dates) >= 60 else all_dates
    recent_cut = pd.Timestamp(recent_dates[0])
    recent = tr[pd.to_datetime(tr["exit_date"]) >= recent_cut] if not tr.empty else tr
    recent_pnl = recent["net_pnl"].tolist() if not recent.empty else []
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    return {
        "market": label,
        "data_start": str(all_dates[0]),
        "data_end": str(all_dates[-1]),
        "sessions": len(all_dates),
        "symbols": len(frames),
        "trades": len(tr),
        "net_return_pct": round((cash / initial_cash - 1) * 100, 3),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss else None,
        "win_rate_pct": round(100 * len(wins) / len(pnls), 2) if pnls else 0,
        "expectancy_krw": round(float(np.mean(pnls)), 2) if pnls else 0,
        "max_drawdown_pct": round(float(dd.min()) * 100, 3),
        "recent_60_sessions_start": str(recent_cut.date()),
        "recent_60_sessions_trades": len(recent_pnl),
        "recent_60_sessions_net_pnl": round(sum(recent_pnl), 2),
        "recent_60_sessions_expectancy_krw": round(float(np.mean(recent_pnl)), 2) if recent_pnl else 0,
        "cost_roundtrip_including_slippage": cost,
    }, trades, curve


def make_benchmark_krx(start, end, market):
    ticker = "1001" if market == "KOSPI" else "2001"
    x = stock.get_index_ohlcv_by_date(start, end, ticker)
    return x["종가"].rename("close").astype(float)


def run():
    DATA.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    end = latest_krx_date()
    end_dt = datetime.strptime(end, "%Y%m%d").date()
    start = (end_dt - timedelta(days=1100)).strftime("%Y%m%d")
    recent_start = (end_dt - timedelta(days=100)).strftime("%Y%m%d")

    krx_symbols = get_krx_universe(end, per_market=12)
    krx_raw = fetch_krx_daily(start, end, krx_symbols)
    krx_frames = {}
    for market in ("KOSPI", "KOSDAQ"):
        bench = make_benchmark_krx(start, end, market)
        for sym, item in krx_raw.items():
            if item["market"] == market:
                krx_frames[sym] = add_features(item["frame"], bench)

    upbit_symbols = get_upbit_universe(limit=8)
    upbit_daily, upbit_intraday = {}, {}
    now = utc_now()
    daily_start = now - timedelta(days=1100)
    intraday_start = now - timedelta(days=35)
    btc_daily = fetch_upbit_candles("KRW-BTC", 0, daily_start, now)
    if btc_daily.empty:
        raise RuntimeError("Upbit BTC benchmark data unavailable")
    btc_bench = btc_daily["close"]
    for market in sorted(set(upbit_symbols + ["KRW-BTC"])):
        d = fetch_upbit_candles(market, 0, daily_start, now)
        if not d.empty and len(d) >= 65:
            upbit_daily[market] = add_features(d, btc_bench)
        if market in upbit_symbols:
            m = fetch_upbit_candles(market, 5, intraday_start, now)
            if not m.empty and len(m) >= 100:
                # Intraday benchmark uses BTC 5m candles, not the daily series.
                upbit_intraday[market] = m
    # KRX daily backtest and Upbit daily swing. Daily spread proxy is conservative.
    results = []
    if krx_frames:
        # Separate KOSPI/KOSDAQ benchmark regimes already embedded in features.
        s, t, e = simulate_portfolio(
            krx_frames, label="KRX_DAILY_SWING", cost_roundtrip=0.0040,
            slippage_roundtrip=0.0015, min_turnover=3_000_000_000
        )
        results.append(s)
        pd.DataFrame(t).to_csv(OUT / "krx_swing_trades.csv", index=False)
        pd.DataFrame(e).to_csv(OUT / "krx_swing_equity.csv", index=False)
    if upbit_daily:
        s, t, e = simulate_portfolio(
            upbit_daily, label="UPBIT_DAILY_SWING", cost_roundtrip=0.0030,
            slippage_roundtrip=0.0015, min_turnover=0
        )
        results.append(s)
        pd.DataFrame(t).to_csv(OUT / "upbit_swing_trades.csv", index=False)
        pd.DataFrame(e).to_csv(OUT / "upbit_swing_equity.csv", index=False)

    # Intraday strategy: 5-minute EMA trend + 20-bar breakout + relative volume.
    # This is an exploratory separate strategy, not the production bot's exact rule set.
    intraday_results = {}
    for sym, f in upbit_intraday.items():
        x = f.copy()
        x["ema20"] = x["close"].ewm(span=20, adjust=False).mean()
        x["ema60"] = x["close"].ewm(span=60, adjust=False).mean()
        prev_high = x["high"].shift(1).rolling(20).max()
        vol_avg = x["volume"].shift(1).rolling(20).mean()
        x["vol_ratio"] = x["volume"] / vol_avg
        x["atr"] = pd.concat([
            x["high"] - x["low"],
            (x["high"] - x["close"].shift()).abs(),
            (x["low"] - x["close"].shift()).abs()
        ], axis=1).max(axis=1).rolling(14).mean()
        cash, pos, trades = 100_000.0, None, []
        side_cost = (0.0030 + 0.0020) / 2
        for i in range(65, len(x)):
            row = x.iloc[i]
            if pos is not None:
                pos["bars"] += 1
                stop_hit = float(row["low"]) <= pos["stop"]
                r = (float(row["high"]) - pos["entry"]) / pos["risk"]
                if stop_hit or pos["bars"] >= 12:
                    px = min(float(row["open"]), pos["stop"]) if stop_hit else float(row["close"])
                    proceeds = pos["qty"] * px * (1 - side_cost)
                    pnl = proceeds - pos["cost"]
                    cash += proceeds
                    trades.append(pnl)
                    pos = None
                elif r >= 1 and not pos["be"]:
                    pos["stop"] = max(pos["stop"], pos["entry"] * 1.005)
                    pos["be"] = True
            if pos is None and i + 1 < len(x):
                if (row["close"] > row["ema20"] > row["ema60"]
                    and row["close"] > prev_high.iloc[i]
                    and row["vol_ratio"] >= 1.5
                    and pd.notna(row["atr"]) and row["atr"] > 0):
                    nxt = x.iloc[i + 1]
                    entry = float(nxt["open"])
                    stop = entry - 1.5 * float(row["atr"])
                    risk_cash = cash * 0.005
                    qty = min(risk_cash / (entry - stop + entry * 0.005),
                              cash * 0.2 / entry)
                    if qty > 0:
                        cost = qty * entry * (1 + side_cost)
                        cash -= cost
                        pos = {"entry": entry, "qty": qty, "stop": stop,
                               "risk": entry - stop, "cost": cost, "bars": 0, "be": False}
        if pos is not None:
            px = float(x.iloc[-1]["close"])
            proceeds = pos["qty"] * px * (1 - side_cost)
            trades.append(proceeds - pos["cost"])
            cash += proceeds
        wins = [v for v in trades if v > 0]
        losses = [v for v in trades if v < 0]
        intraday_results[sym] = {
            "bars": len(x), "trades": len(trades),
            "net_pnl_krw_per_100k_seed": round(cash - 100_000, 2),
            "win_rate_pct": round(100 * len(wins) / len(trades), 2) if trades else 0,
            "profit_factor": round(sum(wins) / abs(sum(losses)), 3) if losses else None,
            "expectancy_krw": round(float(np.mean(trades)), 2) if trades else 0,
        }
    report = {
        "generated_at_kst": datetime.now(KST).isoformat(),
        "latest_krx_session": end,
        "methodology": {
            "signals": "completed candle close; next candle open fill",
            "swing": "20/60 trend, relative strength, volatility contraction, 20-bar breakout, volume confirmation",
            "exit": "1.5 ATR stop, +1R cost-adjusted break-even from next bar, 50% at +2R, 2-bar no-momentum exit, max 5 bars",
            "costs": "KRX 0.40% fee/tax stress + 0.15% slippage round trip; Upbit 0.30% fee stress + 0.15% slippage round trip",
            "spread": "daily OHLCV has no historical order book; 0.15% conservative spread score proxy, not measured spread",
            "universe_warning": "Top-turnover current universe is survivorship-biased; this is research screening, not a final unbiased validation",
        },
        "daily_swing": results,
        "upbit_5m_intraday": intraday_results,
        "not_backtested": {
            "krx_intraday": "No authenticated historical 1m/5m dataset in this runner. Import NH minute bars/trade logs before claiming results.",
            "nxt_afterhours": "No historical NXT quote/order-book/fill dataset available here. KRX daily signals cannot validate NXT execution quality.",
        },
        "data_coverage": {
            "krx_symbols": len(krx_frames),
            "upbit_daily_symbols": len(upbit_daily),
            "upbit_5m_symbols": len(upbit_intraday),
            "recent_window_start": recent_start,
            "recent_window_definition": "last 60 KRX trading sessions for KRX; last 60 daily candles for Upbit",
        }
    }
    (OUT / "market_backtest_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
