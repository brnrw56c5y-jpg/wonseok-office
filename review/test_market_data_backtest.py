import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from market_data_backtest import (
    add_features, simulate_portfolio, run_swing_grid, run_intraday_grid
)


class MarketBacktestTests(unittest.TestCase):
    def make_frame(self, n=140):
        dates = pd.bdate_range("2025-01-02", periods=n)
        close = np.linspace(100, 260, n)
        return pd.DataFrame({
            "open": close - 0.2,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": np.full(n, 1000.0),
            "turnover": np.full(n, 5_000_000_000.0),
            "atr": np.full(n, 1.0),
            "ma20": close - 5,
            "ma60": close - 10,
            "relative_strength": np.full(n, 0.05),
            "contraction": np.full(n, 0.7),
            "vol_ratio": np.full(n, 2.0),
            "breakout": np.ones(n, dtype=bool),
            "benchmark_close": close - 2,
            "benchmark_ma20": close - 7,
            "benchmark_ma60": close - 12,
            "benchmark_ma20_prev": close - 8,
        }, index=dates)

    def test_features_do_not_use_future_bars(self):
        dates = pd.bdate_range("2025-01-02", periods=100)
        close = np.linspace(100, 150, 100)
        frame = pd.DataFrame({
            "open": close, "high": close + 1, "low": close - 1,
            "close": close, "volume": np.full(100, 1000.0),
            "turnover": np.full(100, 1_000_000_000.0),
        }, index=dates)
        benchmark = pd.Series(close - 2, index=dates)
        a = add_features(frame, benchmark)
        altered = frame.copy()
        altered.iloc[-10:, :] *= 3
        b = add_features(altered, benchmark)
        pd.testing.assert_series_equal(
            a.iloc[:-10]["ma20"], b.iloc[:-10]["ma20"]
        )
        pd.testing.assert_series_equal(
            a.iloc[:-10]["breakout"], b.iloc[:-10]["breakout"]
        )

    def test_costs_reduce_net_performance(self):
        f = self.make_frame()
        no_cost, no_trades, _ = simulate_portfolio(
            {"TEST": f}, label="no_cost", fee_rt=0,
            slip_rt=0, min_turnover=0
        )
        with_cost, with_trades, _ = simulate_portfolio(
            {"TEST": f}, label="with_cost", fee_rt=0.004,
            slip_rt=0.002, min_turnover=0
        )
        self.assertGreater(len(no_trades), 0)
        self.assertEqual(len(no_trades), len(with_trades))
        self.assertLess(with_cost["net_return_pct"], no_cost["net_return_pct"])
        self.assertLess(no_cost["trades"], len(no_trades))  # partial exit legs are grouped into positions

    def test_last_60_sessions_reported(self):
        f = self.make_frame()
        summary, _, _ = simulate_portfolio(
            {"TEST": f}, label="test", fee_rt=0.004,
            slip_rt=0.001
        )
        self.assertEqual(summary["sessions"], 140)
        self.assertEqual(summary["recent_60_sessions_start"], str(f.index[-60].date()))
        self.assertIn("recent_60_sessions_expectancy_krw", summary)

    def test_swing_grid_has_out_of_sample_results(self):
        f = self.make_frame(n=260)
        result = run_swing_grid(
            {"TEST": f}, "TEST", fee_rt=0.004, slip_rt=0.001
        )
        self.assertEqual(result["grid_variants"], 27)
        self.assertEqual(len(result["training_top3"]), 3)
        self.assertEqual(len(result["out_of_sample_top3"]), 3)

    def test_intraday_grid_runs_walk_forward(self):
        n = 1100
        dates = pd.date_range("2026-01-01", periods=n, freq="5min")
        close = np.linspace(100, 130, n)
        frame = pd.DataFrame({
            "open": close, "high": close + 0.5, "low": close - 0.5,
            "close": close, "volume": np.full(n, 1000.0),
            "turnover": np.full(n, 1_000_000.0),
        }, index=dates)
        result = run_intraday_grid({"KRW-TEST": frame})
        self.assertEqual(result["grid_variants"], 27)
        self.assertEqual(len(result["out_of_sample_top3"]), 3)


if __name__ == "__main__":
    unittest.main()
