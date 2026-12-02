import unittest

from unified_swing_core import (
    Book, ExecutionGate, PortfolioLedger, Regime, RiskConfig, Venue,
    classify_regime, position_size, reserve_cash, release_reservation,
    record_fill, score_swing_setup, evaluate_swing_exit,
)


class UnifiedSwingCoreTests(unittest.TestCase):
    def setUp(self):
        self.cfg = RiskConfig()
        self.ledger = PortfolioLedger({
            Book.KRX_DAY: 300_000,
            Book.KRX_SWING: 300_000,
            Book.NXT_SWING: 0,
            Book.UPBIT_DAY: 200_000,
            Book.UPBIT_SWING: 200_000,
        })

    def test_live_orders_default_off(self):
        with self.assertRaises(PermissionError):
            ExecutionGate().submit("BUY")

    def test_live_orders_config_cannot_be_enabled(self):
        cfg = RiskConfig(live_orders_enabled=True)
        with self.assertRaises(RuntimeError):
            cfg.validate()

    def test_books_do_not_share_cash(self):
        reserve_cash(self.ledger, order_id="a", book=Book.KRX_SWING,
                     symbol="005930", amount=100_000, cfg=self.cfg)
        self.assertEqual(self.ledger.available(Book.KRX_SWING), 200_000)
        self.assertEqual(self.ledger.available(Book.KRX_DAY), 300_000)

    def test_duplicate_reservation_blocked(self):
        reserve_cash(self.ledger, order_id="a", book=Book.KRX_SWING,
                     symbol="005930", amount=100_000, cfg=self.cfg)
        with self.assertRaises(ValueError):
            reserve_cash(self.ledger, order_id="a", book=Book.KRX_SWING,
                         symbol="000660", amount=10_000, cfg=self.cfg)

    def test_cash_over_reservation_blocked(self):
        with self.assertRaises(ValueError):
            reserve_cash(self.ledger, order_id="a", book=Book.KRX_SWING,
                         symbol="005930", amount=300_001, cfg=self.cfg)

    def test_release_reservation(self):
        reserve_cash(self.ledger, order_id="a", book=Book.KRX_SWING,
                     symbol="005930", amount=100_000, cfg=self.cfg)
        release_reservation(self.ledger, "a")
        self.assertEqual(self.ledger.available(Book.KRX_SWING), 300_000)

    def test_fill_requires_reservation(self):
        with self.assertRaises(ValueError):
            record_fill(self.ledger, order_id="missing", position_id="p",
                        qty=1, fill_price=100, stop_price=95,
                        entry_index=1, fee_rate=0.001)

    def test_fill_reduces_only_its_book(self):
        reserve_cash(self.ledger, order_id="a", book=Book.KRX_SWING,
                     symbol="005930", amount=120_000, cfg=self.cfg)
        record_fill(self.ledger, order_id="a", position_id="p",
                    qty=10, fill_price=10_000, stop_price=9_500,
                    entry_index=1, fee_rate=0.001)
        self.assertAlmostEqual(self.ledger.cash_by_book[Book.KRX_SWING], 199_900)
        self.assertEqual(self.ledger.cash_by_book[Book.KRX_DAY], 300_000)

    def test_fill_over_reservation_blocked(self):
        reserve_cash(self.ledger, order_id="a", book=Book.KRX_SWING,
                     symbol="005930", amount=100_000, cfg=self.cfg)
        with self.assertRaises(ValueError):
            record_fill(self.ledger, order_id="a", position_id="p",
                        qty=20, fill_price=10_000, stop_price=9_500,
                        entry_index=1, fee_rate=0.001)

    def test_bear_regime_blocks_swing_signal(self):
        s = score_swing_setup(
            close=110, ma20=105, ma60=100, relative_strength=2,
            volume_ratio=2, contraction_ratio=0.6, breakout=True,
            spread_ratio=0.001, index_regime=Regime.BEAR,
        )
        self.assertFalse(s.eligible)
        self.assertIn("bear_market", s.reasons)

    def test_missing_data_fails_closed(self):
        s = score_swing_setup(
            close=float("nan"), ma20=105, ma60=100, relative_strength=2,
            volume_ratio=2, contraction_ratio=0.6, breakout=True,
            spread_ratio=0.001, index_regime=Regime.BULL,
        )
        self.assertFalse(s.eligible)

    def test_sideways_requires_high_score(self):
        low = score_swing_setup(
            close=110, ma20=105, ma60=100, relative_strength=-1,
            volume_ratio=1, contraction_ratio=0.7, breakout=False,
            spread_ratio=0.001, index_regime=Regime.SIDEWAYS,
        )
        self.assertFalse(low.eligible)

    def test_regime_classification(self):
        self.assertEqual(classify_regime(110, 108, 100, 107, 22), Regime.BULL)
        self.assertEqual(classify_regime(90, 95, 100, 96, 25), Regime.BEAR)
        self.assertEqual(classify_regime(float("nan"), 95, 100, 96, 25), Regime.UNKNOWN)

    def test_position_size_costs_included(self):
        qty = position_size(nav=1_000_000, available_cash=300_000,
                            entry=10_000, stop=9_500, venue=Venue.KRX,
                            cfg=self.cfg, allocation_cap=0.3)
        self.assertGreater(qty, 0)
        self.assertLessEqual(qty * 10_000, 300_000)

    def test_stop_wins_when_stop_and_target_same_bar(self):
        reserve_cash(self.ledger, order_id="a", book=Book.KRX_SWING,
                     symbol="005930", amount=120_000, cfg=self.cfg)
        p = record_fill(self.ledger, order_id="a", position_id="p",
                        qty=10, fill_price=10_000, stop_price=9_500,
                        entry_index=1, fee_rate=0.001)
        result = evaluate_swing_exit(
            p, bar_index=2, high=11_100, low=9_400, close=10_500,
            cost_rate=0.005,
        )
        self.assertEqual(result[0], "STOP")

    def test_max_holding_days(self):
        reserve_cash(self.ledger, order_id="a", book=Book.KRX_SWING,
                     symbol="005930", amount=120_000, cfg=self.cfg)
        p = record_fill(self.ledger, order_id="a", position_id="p",
                        qty=10, fill_price=10_000, stop_price=9_500,
                        entry_index=1, fee_rate=0.001)
        result = evaluate_swing_exit(
            p, bar_index=6, high=10_100, low=9_900, close=10_000,
            cost_rate=0.005,
        )
        self.assertEqual(result[0], "TIME_EXIT")


if __name__ == "__main__":
    unittest.main()
