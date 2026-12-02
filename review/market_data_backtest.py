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
import FinanceDataReader as fdr

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "market_data" / "cache"
OUT = ROOT / "market_data" / "reports"
KST = timezone(timedelta(hours=9))
UPBIT = "https://api.upbit.com/v1"


def utc_now():
    return datetime.now(timezone.utc)


def latest_krx_date():
    today = datetime.now(KST).date()
    start = (today - timedelta(days=10)).isoformat()
    end = today.isoformat()
    frame = fdr.DataReader("KS11", start, end)
    if frame is None or frame.empty:
        raise RuntimeError("FinanceDataReader could not retrieve KOSPI index dates")
    return pd.Timestamp(frame.index[-1]).strftime("%Y%m%d")


def get_krx_universe(end_date: str, per_market: int):
    selected = []
    for market in ("KOSPI", "KOSDAQ"):
        frame = fdr.StockListing(market)
        if frame is None or frame.empty:
            continue
        code_col = "Code" if "Code" in frame.columns else "Symbol"
        cap_col = "Marcap" if "Marcap" in frame.columns else None
        close_col = "Close" if "Close" in frame.columns else None
        if code_col not in frame.columns or cap_col is None:
            raise RuntimeError(f"FinanceDataReader listing schema changed for {market}: {list(frame.columns)}")
        frame = frame.copy()
        frame[cap_col] = pd.to_numeric(frame[cap_col], errors="coerce")
        if close_col:
            frame[close_col] = pd.to_numeric(frame[close_col], errors="coerce")
            frame = frame[frame[close_col] >= 1000]
        frame = frame[frame[cap_col] > 100_000_000_000]
        frame = frame.sort_values(cap_col, ascending=False).head(per_market)
        for ticker in frame[code_col].astype(str):
            selected.append((ticker.zfill(6), market))
    return selected


def fetch_krx_daily(start_date: str, end_date: str, symbols):
    DATA.mkdir(parents=True, exist_ok=True)
    result = {}
    for ticker, market in symbols:
        frame = fdr.DataReader(
            f"NAVER:{ticker}", start_date[:4] + "-" + start_date[4:6] + "-" + start_date[6:],
            end_date[:4] + "-" + end_date[4:6] + "-" + end_date[6:]
        )
        if frame is None or frame.empty:
            continue
        frame = frame.rename(columns={
            "Open": "open", "High": "high", "Low": "low",
            "Close": "close", "Volume": "volume", "Amount": "turnover"
        })
        if "turnover" not in frame.columns:
            frame["turnover"] = frame["close"] * frame["volume"]
        frame.index = pd.to_datetime(frame.index)
        frame = frame[["open", "high", "low", "close", "volume", "turnover"]]
        frame = frame.apply(pd.to_numeric, errors="coerce").dropna()
        frame = frame[(frame[["open", "high", "low", "close"]] > 0).all(axis=1)]
        frame.to_csv(DATA / f"krx_{ticker}.csv")
        result[ticker] = {"frame": frame, "market": market, "venue": "KRX"}
        time.sleep(0.12)
    return result

def make_benchmark_krx(start, end, market):
    symbol = "KS11" if market == "KOSPI" else "KQ11"
    x = fdr.DataReader(symbol, start[:4] + "-" + start[4:6] + "-" + start[6:],
                       end[:4] + "-" + end[4:6] + "-" + end[6:])
    if x is None or x.empty:
        raise RuntimeError(f"Missing {market} benchmark history")
    return x["Close"].rename("close").astype(float)


