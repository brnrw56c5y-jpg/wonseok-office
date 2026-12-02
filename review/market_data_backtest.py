"""Paper-only current-market backtest pipeline. No broker SDKs or live orders."""
from __future__ import annotations

import json
import time
from itertools import product
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import FinanceDataReader as fdr

BASE = Path(__file__).resolve().parent
DATA = BASE / "market_data" / "cache"
OUT = BASE / "market_data" / "reports"
KST = timezone(timedelta(hours=9))
UPBIT = "https://api.upbit.com/v1"


def upbit_get(path, params=None):
    r = requests.get(UPBIT + path, params=params, timeout=25)
    if r.status_code == 429:
        time.sleep(1.0)
        r = requests.get(UPBIT + path, params=params, timeout=25)
    r.raise_for_status()
    return r.json()


def latest_krx_date():
    today = datetime.now(KST).date()
    frame = fdr.DataReader("KS11", (today - timedelta(days=10)).isoformat(), today.isoformat())
    if frame is None or frame.empty:
        raise RuntimeError("Yahoo Finance KOSPI index data unavailable")
    return pd.Timestamp(frame.index[-1]).strftime("%Y%m%d")


def get_krx_universe(per_market=12):
    selected = []
    for market in ("KOSPI", "KOSDAQ"):
        listing = fdr.StockListing(market)
        if listing is None or listing.empty:
            continue
        code_col = "Code" if "Code" in listing.columns else "Symbol"
        if code_col not in listing.columns or "Marcap" not in listing.columns:
            raise RuntimeError(f"Unexpected {market} listing schema: {list(listing.columns)}")
        listing = listing.copy()
        listing["Marcap"] = pd.to_numeric(listing["Marcap"], errors="coerce")
        if "Close" in listing.columns:
            listing["Close"] = pd.to_numeric(listing["Close"], errors="coerce")
            listing = listing[listing["Close"] >= 1000]
        listing = listing[listing["Marcap"] >= 100_000_000_000]
        listing = listing.sort_values("Marcap", ascending=False).head(per_market)
        selected.extend((str(x).zfill(6), market) for x in listing[code_col])
    return selected


def fetch_krx_daily(symbols, start, end):
    frames, errors = {}, []
    for ticker, market in symbols:
        try:
            f = fdr.DataReader(
                f"NAVER:{ticker}",
                f"{start[:4]}-{start[4:6]}-{start[6:]}",
                f"{end[:4]}-{end[4:6]}-{end[6:]}"
            )
            if f is None or f.empty:
                errors.append(f"{ticker}:empty")
                continue
            f = f.rename(columns={
                "Open": "open", "High": "high", "Low": "low",
                "Close": "close", "Volume": "volume", "Amount": "turnover"
            })
            if "turnover" not in f.columns:
                f["turnover"] = f["close"] * f["volume"]
            f.index = pd.to_datetime(f.index)
            f = f[["open", "high", "low", "close", "volume", "turnover"]]
            f = f.apply(pd.to_numeric, errors="coerce").dropna()
            f = f[(f[["open", "high", "low", "close"]] > 0).all(axis=1)]
            if len(f) < 65:
                errors.append(f"{ticker}:insufficient_bars={len(f)}")
                continue
            frames[ticker] = {"frame": f, "market": market}
            f.to_csv(DATA / f"krx_{ticker}.csv")
            time.sleep(0.10)
        except Exception as e:
            errors.append(f"{ticker}:{type(e).__name__}:{e}")
    return frames, errors


def get_upbit_universe(limit=8):
    markets = upbit_get("/market/all", {"isDetails": "false"})
    pairs = [x["market"] for x in markets if x.get("market", "").startswith("KRW-")]
    rows = []
    for i in range(0, len(pairs), 80):
        batch = pairs[i:i + 80]
        for item in upbit_get("/ticker", {"markets": ",".join(batch)}):
            coin = item["market"].split("-")[-1]
            if coin in {"USDT", "USDC", "DAI", "USDS", "USDE", "TUSD", "FDUSD"}:
                continue
            rows.append((item["market"], float(item.get("acc_trade_price_24h", 0))))
        time.sleep(0.12)
    rows.sort(key=lambda x: x[1], reverse=True)
    return [x[0] for x in rows[:limit]]


def fetch_upbit_candles(market, unit, start_utc, end_utc, max_pages=100):
    path = f"/candles/minutes/{unit}" if unit else "/candles/days"
    to = end_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    previous_oldest = None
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
        if previous_oldest is not None and oldest_dt >= previous_oldest:
            break  # guard against a provider cursor that stops moving
        previous_oldest = oldest_dt
        to = (oldest_dt - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        time.sleep(0.12)
    if not chunks:
        return pd.DataFrame()
    f = pd.DataFrame(chunks)
    f["date"] = pd.to_datetime(f["candle_date_time_utc"], utc=True)
    f = f.rename(columns={
        "opening_price": "open", "high_price": "high", "low_price": "low",
        "trade_price": "close", "candle_acc_trade_volume": "volume",
        "candle_acc_trade_price": "turnover"
    })
    f = f[["date", "open", "high", "low", "close", "volume", "turnover"]]
    f = f.drop_duplicates("date").set_index("date").sort_index()
    span = pd.Timedelta(days=1) if unit == 0 else pd.Timedelta(minutes=unit)
    f = f[(f.index >= pd.Timestamp(start_utc)) & (f.index + span <= pd.Timestamp(end_utc))]
    return f.apply(pd.to_numeric, errors="coerce").dropna()


def add_features(frame, benchmark):
    x = frame.copy().sort_index()
    prev = x["close"].shift(1)
    tr = pd.concat([
        x["high"] - x["low"],
        (x["high"] - prev).abs(),
        (x["low"] - prev).abs()
    ], axis=1).max(axis=1)
    x["atr"] = tr.rolling(14).mean()
    x["ma20"] = x["close"].rolling(20).mean()
    x["ma60"] = x["close"].rolling(60).mean()
    x["vol_ratio"] = x["volume"] / x["volume"].rolling(20).mean()
    tr10 = tr.rolling(10).mean()
    x["contraction"] = tr10 / tr10.shift(10)
    x["breakout"] = x["close"] > x["high"].shift(1).rolling(20).max()
    x["relative_strength"] = x["close"].pct_change(20) - benchmark.reindex(x.index).ffill().pct_change(20)
    x["benchmark_close"] = benchmark.reindex(x.index).ffill()
    x["benchmark_ma20"] = x["benchmark_close"].rolling(20).mean()
    x["benchmark_ma60"] = x["benchmark_close"].rolling(60).mean()
    x["benchmark_ma20_prev"] = x["benchmark_ma20"].shift(5)
    return x


def regime(row):
    vals = [row.get(k, np.nan) for k in (
        "benchmark_close", "benchmark_ma20", "benchmark_ma60", "benchmark_ma20_prev"
    )]
    if not all(np.isfinite(v) and v > 0 for v in vals):
        return "unknown"
    c, m20, m60, m20p = vals
    if c > m20 > m60 and m20 > m20p:
        return "bull"
    if c < m60 and m20 < m60:
        return "bear"
    return "sideways"


def simulate_portfolio(frames, label, fee_rt, slip_rt, initial_cash=1_000_000,
                       risk_fraction=0.006, allocation_cap=0.25,
                       max_positions=4, max_hold=5, min_turnover=0,
                       atr_mult=1.5, vol_min=1.5, contraction_max=0.75,
                       sideways_min=85, bull_min=70):
    cost_rt = fee_rt + slip_rt
    side_cost = cost_rt / 2
    dates = sorted(set().union(*(set(f.index) for f in frames.values())))
    cash, positions, pending, trades, curve = float(initial_cash), {}, {}, [], []

    for idx, dt in enumerate(dates):
        # Existing positions: conservative stop-first daily-bar execution.
        for symbol in list(positions):
            f = frames[symbol]
            if dt not in f.index:
                continue
            row = f.loc[dt]
            p = positions[symbol]
            p["bars"] += 1
            op, hi, lo, close = (float(row[k]) for k in ("open", "high", "low", "close"))
            exit_px, reason = None, None
            if lo <= p["stop"]:
                exit_px, reason = min(op, p["stop"]), "STOP"
            else:
                p["max_high"] = max(p["max_high"], hi)
                r = (p["max_high"] - p["entry"]) / p["risk"]
                if r >= 1 and not p["be"]:
                    p["stop"] = max(p["stop"], p["entry"] * (1 + cost_rt))
                    p["be"] = True
                if r >= 2 and not p["partial"]:
                    q = p["qty"] * 0.5
                    px = p["entry"] + 2 * p["risk"]
                    proceeds = q * px * (1 - side_cost)
                    cash += proceeds
                    trades.append({"symbol": symbol, "entry_date": p["date"],
                                   "exit_date": str(dt), "qty": q, "entry": p["entry"],
                                   "exit": px, "net_pnl": proceeds - q * p["entry"] * (1 + side_cost),
                                   "reason": "PARTIAL_2R"})
                    p["qty"] -= q
                    p["partial"] = True
                if p["bars"] >= 2 and p["max_high"] < p["entry"] + 0.3 * p["risk"]:
                    exit_px, reason = close, "NO_MOMENTUM"
                elif p["bars"] >= max_hold:
                    exit_px, reason = close, "TIME_EXIT"
            if exit_px is not None:
                proceeds = p["qty"] * exit_px * (1 - side_cost)
                pnl = proceeds - p["qty"] * p["entry"] * (1 + side_cost)
                cash += proceeds
                trades.append({"symbol": symbol, "entry_date": p["date"],
                               "exit_date": str(dt), "qty": p["qty"], "entry": p["entry"],
                               "exit": exit_px, "net_pnl": pnl, "reason": reason})
                del positions[symbol]

        # Pending signal is filled at next session open, never at signal close.
        for symbol, score, stop_dist in sorted(pending.pop(dt, []), key=lambda z: z[1], reverse=True):
            if symbol in positions or len(positions) >= max_positions:
                continue
            row = frames[symbol].loc[dt]
            entry = float(row["open"])
            if entry <= 0 or stop_dist <= 0:
                continue
            risk_cash = cash * risk_fraction
            qty_risk = risk_cash / (stop_dist + entry * cost_rt)
            qty_cash = cash * allocation_cap / (entry * (1 + side_cost))
            qty = min(qty_risk, qty_cash)
            entry_cost = qty * entry * (1 + side_cost)
            if qty <= 0 or entry_cost > cash:
                continue
            cash -= entry_cost
            positions[symbol] = {
                "date": str(dt), "entry": entry, "qty": qty,
                "stop": entry - stop_dist, "risk": stop_dist,
                "bars": 0, "max_high": entry, "be": False, "partial": False
            }

        # Signals are computed only after the bar is complete.
        if idx + 1 < len(dates):
            next_dt, candidates = dates[idx + 1], []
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
                rg = regime(row)
                if rg not in ("bull", "sideways"):
                    continue
                score = 0
                if row["close"] > row["ma20"] > row["ma60"]: score += 20
                if row["ma20"] > row["ma60"]: score += 10
                if row["relative_strength"] > 0: score += 15
                if row["contraction"] <= contraction_max: score += 15
                if bool(row["breakout"]) and row["vol_ratio"] >= vol_min: score += 25
                score += 15  # daily OHLCV has no historic bid/ask; 0.15% spread proxy
                if score >= (sideways_min if rg == "sideways" else bull_min):
                    candidates.append((symbol, score, atr_mult * float(row["atr"])))
            if candidates:
                pending[next_dt] = candidates

        equity = cash
        for symbol, p in positions.items():
            if dt in frames[symbol].index:
                equity += p["qty"] * float(frames[symbol].loc[dt, "close"]) * (1 - side_cost)
        curve.append({"date": str(dt), "equity": equity})

    # End-of-data liquidation.
    if positions:
        dt = dates[-1]
        for symbol, p in list(positions.items()):
            px = float(frames[symbol].loc[dt, "close"])
            proceeds = p["qty"] * px * (1 - side_cost)
            pnl = proceeds - p["qty"] * p["entry"] * (1 + side_cost)
            cash += proceeds
            trades.append({"symbol": symbol, "entry_date": p["date"], "exit_date": str(dt),
                           "qty": p["qty"], "entry": p["entry"], "exit": px,
                           "net_pnl": pnl, "reason": "END_OF_DATA"})
        if curve:
            curve[-1]["equity"] = cash

    eq = pd.DataFrame(curve)
    tr = pd.DataFrame(trades)
    # Partial exits are execution legs, not independent trades. Aggregate all
    # legs from the same symbol/entry date into one position-level observation.
    if not tr.empty:
        positions_df = tr.groupby(["symbol", "entry_date"], as_index=False).agg(
            net_pnl=("net_pnl", "sum"), exit_date=("exit_date", "max")
        )
    else:
        positions_df = pd.DataFrame(columns=["symbol", "entry_date", "net_pnl", "exit_date"])
    pnls = positions_df["net_pnl"].tolist()
    wins, losses = [x for x in pnls if x > 0], [x for x in pnls if x < 0]
    recent_start = pd.Timestamp(dates[-60]) if len(dates) >= 60 else pd.Timestamp(dates[0])
    recent = positions_df[pd.to_datetime(positions_df["exit_date"]) >= recent_start] if not positions_df.empty else positions_df
    rp = recent["net_pnl"].tolist()
    dd = eq["equity"] / eq["equity"].cummax().clip(lower=initial_cash) - 1
    summary = {
        "market": label, "data_start": str(dates[0]), "data_end": str(dates[-1]),
        "sessions": len(dates), "symbols": len(frames), "trades": len(positions_df),
        "net_return_pct": round((cash / initial_cash - 1) * 100, 3),
        "profit_factor": round(sum(wins) / abs(sum(losses)), 3) if losses else None,
        "win_rate_pct": round(100 * len(wins) / len(pnls), 2) if pnls else 0,
        "expectancy_krw": round(float(np.mean(pnls)), 2) if pnls else 0,
        "max_drawdown_pct": round(float(dd.min()) * 100, 3),
        "recent_60_sessions_start": str(recent_start.date()),
        "recent_60_sessions_trades": len(rp),
        "recent_60_sessions_net_pnl": round(sum(rp), 2),
        "recent_60_sessions_expectancy_krw": round(float(np.mean(rp)), 2) if rp else 0,
        "cost_roundtrip_including_slippage": cost_rt
    }
    return summary, trades, curve


def run_upbit_intraday(frames, vol_min=1.5, atr_mult=1.5, max_bars=12,
                        start_time=None, end_time=None):
    """5m paper strategy. Indicators use only past/current completed bars."""
    out = {}
    for symbol, raw in frames.items():
        x = raw.copy()
        x["ema20"] = x["close"].ewm(span=20, adjust=False).mean()
        x["ema60"] = x["close"].ewm(span=60, adjust=False).mean()
        x["prev_high20"] = x["high"].shift(1).rolling(20).max()
        x["vol_ratio"] = x["volume"] / x["volume"].shift(1).rolling(20).mean()
        prev = x["close"].shift(1)
        tr = pd.concat([x["high"]-x["low"], (x["high"]-prev).abs(),
                        (x["low"]-prev).abs()], axis=1).max(axis=1)
        x["atr"] = tr.rolling(14).mean()
        start_i = max(65, int(x.index.searchsorted(pd.Timestamp(start_time), side="left"))) if start_time else 65
        end_i = min(len(x), int(x.index.searchsorted(pd.Timestamp(end_time), side="left"))) if end_time else len(x)
        if end_i - start_i < 3:
            out[symbol] = {"bars_5m": max(0, end_i-start_i), "trades": 0,
                           "net_pnl_per_100k_krw": 0.0, "win_rate_pct": 0,
                           "profit_factor": None, "expectancy_krw": 0,
                           "gross_profit": 0.0, "gross_loss": 0.0}
            continue
        cash, pos, pnl_list = 100_000.0, None, []
        side_cost = (0.003 + 0.002) / 2
        for i in range(start_i, end_i - 1):
            row = x.iloc[i]
            if pos:
                pos["bars"] += 1
                hi, lo, close, op = (float(row[k]) for k in ("high", "low", "close", "open"))
                exit_px, reason = None, None
                if lo <= pos["stop"]:
                    exit_px, reason = min(op, pos["stop"]), "STOP"
                else:
                    r = (hi - pos["entry"]) / pos["risk"]
                    if r >= 1 and not pos["be"]:
                        pos["stop"] = max(pos["stop"], pos["entry"] * (1 + 0.005))
                        pos["be"] = True
                    if r >= 2 and not pos["partial"]:
                        q = pos["qty"] * 0.5
                        target = pos["entry"] + 2 * pos["risk"]
                        proceeds = q * target * (1 - side_cost)
                        pnl = proceeds - q * pos["entry"] * (1 + side_cost)
                        cash += proceeds
                        pos["realized"] += pnl
                        pos["qty"] -= q
                        pos["partial"] = True
                    if pos["bars"] >= max_bars:
                        exit_px, reason = close, "TIME_EXIT"
                if exit_px is not None:
                    proceeds = pos["qty"] * exit_px * (1 - side_cost)
                    pnl = proceeds - pos["qty"] * pos["entry"] * (1 + side_cost)
                    cash += proceeds
                    pnl_list.append(pos["realized"] + pnl)
                    pos = None
            if pos is None:
                if (row["close"] > row["ema20"] > row["ema60"]
                    and row["close"] > row["prev_high20"]
                    and row["vol_ratio"] >= vol_min and pd.notna(row["atr"])
                    and row["atr"] > 0):
                    entry = float(x.iloc[i + 1]["open"])
                    stop = entry - atr_mult * float(row["atr"])
                    if entry <= 0 or stop <= 0:
                        continue
                    qty = min(cash * 0.005 / (entry - stop + entry * 0.005),
                              cash * 0.20 / (entry * (1 + side_cost)))
                    entry_cost = qty * entry * (1 + side_cost)
                    if qty > 0 and entry_cost <= cash:
                        cash -= entry_cost
                        pos = {"entry": entry, "qty": qty, "stop": stop,
                               "risk": entry - stop, "entry_cost": entry_cost,
                               "realized": 0.0, "bars": 0, "be": False,
                               "partial": False}
        if pos:
            px = float(x.iloc[end_i - 1]["close"])
            proceeds = pos["qty"] * px * (1 - side_cost)
            pnl = proceeds - pos["qty"] * pos["entry"] * (1 + side_cost)
            cash += proceeds
            pnl_list.append(pos["realized"] + pnl)
        wins = [p for p in pnl_list if p > 0]
        losses = [p for p in pnl_list if p < 0]
        out[symbol] = {
            "bars_5m": end_i - start_i, "trades": len(pnl_list),
            "net_pnl_per_100k_krw": round(cash - 100_000, 2),
            "win_rate_pct": round(100 * len(wins) / len(pnl_list), 2) if pnl_list else 0,
            "profit_factor": round(sum(wins) / abs(sum(losses)), 3) if losses else None,
            "expectancy_krw": round(float(np.mean(pnl_list)), 2) if pnl_list else 0,
            "gross_profit": round(sum(wins), 2),
            "gross_loss": round(abs(sum(losses)), 2),
            "roundtrip_cost_including_slippage": 0.005
        }
    return out


def aggregate_intraday(result):
    vals = list(result.values())
    trades = sum(x.get("trades", 0) for x in vals)
    gp = sum(x.get("gross_profit", 0) for x in vals)
    gl = sum(x.get("gross_loss", 0) for x in vals)
    net = sum(x.get("net_pnl_per_100k_krw", 0) for x in vals)
    return {
        "symbols": len(vals), "trades": trades,
        "net_pnl_sum_per_100k_each": round(net, 2),
        "profit_factor": round(gp / gl, 3) if gl else None,
        "gross_profit": round(gp, 2), "gross_loss": round(gl, 2)
    }


def run_swing_grid(frames, label, fee_rt, slip_rt, min_turnover=0):
    dates = sorted(set().union(*(set(f.index) for f in frames.values())))
    if len(dates) < 200:
        return {"status": "insufficient_history", "sessions": len(dates)}
    split_date = dates[int(len(dates) * 0.70)]
    train = {s: f[f.index < split_date] for s, f in frames.items()}
    test = {s: f[f.index >= split_date] for s, f in frames.items()}
    grid = []
    for atr_mult, vol_min, contraction_max in product(
        (1.2, 1.5, 1.8), (1.3, 1.5, 1.8), (0.65, 0.75, 0.85)
    ):
        summary, _, _ = simulate_portfolio(
            train, label, fee_rt, slip_rt, min_turnover=min_turnover,
            atr_mult=atr_mult, vol_min=vol_min, contraction_max=contraction_max
        )
        summary["parameters"] = {
            "atr_mult": atr_mult, "vol_min": vol_min,
            "contraction_max": contraction_max
        }
        grid.append(summary)
    # Select on training only. Require a minimum sample; otherwise prefer the
    # least-bad PF but explicitly flag insufficient sample size.
    eligible = [x for x in grid if x["trades"] >= 30 and x["profit_factor"] is not None]
    ranked = sorted(eligible or grid, key=lambda x: (
        x["profit_factor"] if x["profit_factor"] is not None else -1,
        x["expectancy_krw"], x["max_drawdown_pct"]
    ), reverse=True)
    top = ranked[:3]
    oos = []
    for candidate in top:
        p = candidate["parameters"]
        summary, _, _ = simulate_portfolio(
            test, label + "_OOS", fee_rt, slip_rt, min_turnover=min_turnover,
            atr_mult=p["atr_mult"], vol_min=p["vol_min"],
            contraction_max=p["contraction_max"]
        )
        summary["parameters"] = p
        oos.append(summary)
    return {
        "split_date": str(split_date),
        "training_sessions": len(dates[:int(len(dates)*0.70)]),
        "out_of_sample_sessions": len(dates[int(len(dates)*0.70):]),
        "grid_variants": len(grid),
        "eligible_training_variants": len(eligible),
        "training_top3": top,
        "out_of_sample_top3": oos
    }


def run_intraday_grid(frames):
    dates = sorted(set().union(*(set(f.index) for f in frames.values())))
    if len(dates) < 1000:
        return {"status": "insufficient_history", "bars": len(dates)}
    split_date = dates[int(len(dates) * 0.70)]
    grid = []
    for vol_min, atr_mult, max_bars in product(
        (1.2, 1.5, 2.0), (1.2, 1.5, 1.8), (6, 12, 18)
    ):
        train = run_upbit_intraday(
            frames, vol_min=vol_min, atr_mult=atr_mult,
            max_bars=max_bars, end_time=split_date
        )
        agg = aggregate_intraday(train)
        grid.append({
            "parameters": {"vol_min": vol_min, "atr_mult": atr_mult, "max_bars": max_bars},
            **agg
        })
    eligible = [x for x in grid if x["trades"] >= 50 and x["profit_factor"] is not None]
    ranked = sorted(eligible or grid, key=lambda x: (
        x["net_pnl_sum_per_100k_each"], x["profit_factor"] or -1
    ), reverse=True)
    top = ranked[:3]
    oos = []
    for candidate in top:
        p = candidate["parameters"]
        test = run_upbit_intraday(
            frames, vol_min=p["vol_min"], atr_mult=p["atr_mult"],
            max_bars=p["max_bars"], start_time=split_date
        )
        oos.append({
            "parameters": p, "aggregate": aggregate_intraday(test),
            "by_symbol": test
        })
    return {
        "split_date_utc": str(split_date),
        "grid_variants": len(grid),
        "eligible_training_variants": len(eligible),
        "training_top3": top,
        "out_of_sample_top3": oos
    }


def run():
    DATA.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    errors, results, coverage, swing_grids = [], [], {}, {}
    try:
        end = latest_krx_date()
    except Exception as exc:
        end = (datetime.now(KST).date() - timedelta(days=1)).strftime("%Y%m%d")
        errors.append(f"KRX latest date:{type(exc).__name__}:{exc}")
    end_date = datetime.strptime(end, "%Y%m%d").date()
    start = (end_date - timedelta(days=1100)).strftime("%Y%m%d")
    start_iso = f"{start[:4]}-{start[4:6]}-{start[6:]}"
    end_iso = f"{end[:4]}-{end[4:6]}-{end[6:]}"
    try:
        symbols = get_krx_universe(12)
        raw, fetch_errors = fetch_krx_daily(symbols, start, end)
        errors.extend(fetch_errors)
        krx_frames = {}
        for market in ("KOSPI", "KOSDAQ"):
            benchmark_symbol = "KS11" if market == "KOSPI" else "KQ11"
            bench_frame = fdr.DataReader(benchmark_symbol, start_iso, end_iso)
            if bench_frame is None or bench_frame.empty:
                errors.append(f"{market}: benchmark unavailable")
                continue
            bench = bench_frame["Close"].astype(float)
            for ticker, item in raw.items():
                if item["market"] == market:
                    krx_frames[ticker] = add_features(item["frame"], bench)
        if krx_frames:
            s, t, e = simulate_portfolio(
                krx_frames, "KRX_DAILY_SWING", 0.0040, 0.0015,
                min_turnover=3_000_000_000
            )
            results.append(s)
            swing_grids["KRX_DAILY_SWING"] = run_swing_grid(
                krx_frames, "KRX_DAILY_SWING", 0.0040, 0.0015,
                min_turnover=3_000_000_000
            )
            pd.DataFrame(t).to_csv(OUT / "krx_swing_trades.csv", index=False)
            pd.DataFrame(e).to_csv(OUT / "krx_swing_equity.csv", index=False)
        coverage["krx_daily_symbols"] = len(krx_frames)
    except Exception as exc:
        errors.append(f"KRX:{type(exc).__name__}:{exc}")
        coverage["krx_daily_symbols"] = 0

    now = datetime.now(timezone.utc)
    daily_start, intraday_start = now - timedelta(days=1100), now - timedelta(days=35)
    try:
        upbit_symbols = get_upbit_universe(8)
        btc = fetch_upbit_candles("KRW-BTC", 0, daily_start, now)
        if btc.empty:
            raise RuntimeError("BTC daily benchmark unavailable")
        daily_frames, intraday_frames = {}, {}
        for market in sorted(set(upbit_symbols + ["KRW-BTC"])):
            d = fetch_upbit_candles(market, 0, daily_start, now)
            if len(d) >= 65:
                daily_frames[market] = add_features(d, btc["close"])
            if market in upbit_symbols:
                m = fetch_upbit_candles(market, 5, intraday_start, now)
                if len(m) >= 100:
                    intraday_frames[market] = m
        if daily_frames:
            s, t, e = simulate_portfolio(
                daily_frames, "UPBIT_DAILY_SWING", 0.0030, 0.0015
            )
            results.append(s)
            swing_grids["UPBIT_DAILY_SWING"] = run_swing_grid(
                daily_frames, "UPBIT_DAILY_SWING", 0.0030, 0.0015
            )
            pd.DataFrame(t).to_csv(OUT / "upbit_swing_trades.csv", index=False)
            pd.DataFrame(e).to_csv(OUT / "upbit_swing_equity.csv", index=False)
        intraday = run_upbit_intraday(intraday_frames)
        intraday_grid = run_intraday_grid(intraday_frames) if intraday_frames else {}
        coverage["upbit_daily_symbols"] = len(daily_frames)
        coverage["upbit_5m_symbols"] = len(intraday_frames)
    except Exception as exc:
        errors.append(f"UPBIT:{type(exc).__name__}:{exc}")
        intraday = {}
        intraday_grid = {}
        coverage["upbit_daily_symbols"] = 0
        coverage["upbit_5m_symbols"] = 0

    report = {
        "generated_at_kst": datetime.now(KST).isoformat(),
        "latest_krx_session": end,
        "daily_swing": results,
        "upbit_5m_intraday": intraday,
        "swing_parameter_search": swing_grids,
        "upbit_5m_parameter_search": intraday_grid,
        "data_coverage": coverage,
        "errors": errors,
        "methodology": {
            "history": "up to 1,100 calendar days; current top-12 market-cap stocks per KOSPI/KOSDAQ and top-8 Upbit KRW pairs",
            "swing": "20/60 trend, relative strength, ATR contraction, 20-bar breakout, 1.5 ATR initial stop, +1R cost-adjusted breakeven, 50% at +2R, no-momentum cut after 2 bars, max 5 bars",
            "entry_fill": "signal on completed close; fill at next bar open",
            "daily_cost_stress": "KRX 0.40% fee/tax + 0.15% slippage round trip; Upbit 0.30% fee + 0.15% slippage round trip",
            "intraday": "Upbit 5-minute EMA20/60 + 20-bar breakout + prior-20-bar relative volume, 1.5 ATR stop, +1R break-even, 12-bar time exit; 0.50% total round-trip stress",
            "spread_proxy": "daily OHLCV lacks historical orderbook; score uses explicit 0.15% spread proxy, not observed spread",
            "bias": "current-universe selection is survivorship-biased; this is screening, not unbiased final validation",
        },
        "not_backtested": {
            "krx_intraday": "Historical NH 1m/5m bars or timestamped execution logs are required.",
            "nxt_afterhours": "Historical NXT candles/orderbook/fills are required; KRX daily bars cannot validate NXT execution."
        }
    }
    (OUT / "market_backtest_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
