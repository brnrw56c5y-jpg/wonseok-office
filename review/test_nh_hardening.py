import json
import os
import sys
import tempfile
import types
import unittest

if "requests" not in sys.modules:
    sys.modules["requests"] = types.ModuleType("requests")
if "dotenv" not in sys.modules:
    dm = types.ModuleType("dotenv")
    dm.load_dotenv = lambda *a, **k: None
    sys.modules["dotenv"] = dm
if "nhplug" not in sys.modules:
    nm = types.ModuleType("nhplug")
    nm.NhplugError = RuntimeError
    nm.call = lambda *a, **k: {}
    nm.status_of = lambda *a, **k: "0"
    sys.modules["nhplug"] = nm
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trading_bot.nh_auto_scanner_trader as nh


class NhHardeningTest(unittest.TestCase):
    def setUp(self):
        self.orig_state_file = nh.STATE_FILE
        self.orig_dry = nh.DRY_RUN
        nh.DRY_RUN = True
        nh.pending_orders.clear()
        nh.bot_managed_qty.clear()
        nh.daily_stop_losses = 0
        nh.daily_stop_loss_codes.clear()

    def tearDown(self):
        nh.STATE_FILE = self.orig_state_file
        nh.DRY_RUN = self.orig_dry

    def test_load_state_corrupt_json_raises(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            f.write("{broken json")
            tmp = f.name
        try:
            nh.STATE_FILE = tmp
            with self.assertRaises(nh.StateLoadError):
                nh.load_state()
        finally:
            os.remove(tmp)

    def test_load_state_non_dict_raises(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump([1, 2, 3], f)
            tmp = f.name
        try:
            nh.STATE_FILE = tmp
            with self.assertRaises(nh.StateLoadError):
                nh.load_state()
        finally:
            os.remove(tmp)

    def test_delayed_stop_loss_counted_once(self):
        nh.DRY_RUN = False
        nh.bot_managed_qty["005930"] = 5
        nh.pending_orders["005930"] = {
            "side": "sell",
            "qty": 5,
            "remaining_qty": 5,
            "filled_qty": 0,
            "ts": 1000.0,
            "order_no": "ORD1",
            "price_ref": 70000.0,
            "avg_price": 72000.0,
            "before_qty": 5,
            "reason": "손절 -2.8%",
            "status": nh.ORDER_STATUS_ACCEPTED,
            "intent_id": "SUB-S-005930-1",
            "is_stop_loss": True,
            "stop_loss_counted": False,
        }
        orig_query = nh.query_order_fill
        orig_sleep = nh.time.sleep
        orig_save = nh.save_state
        nh.query_order_fill = lambda c, o, q: {"filled_qty": 5, "fill_price": 70000.0, "remaining_qty": 0, "source": "테스트"}
        nh.time.sleep = lambda _: None
        nh.save_state = lambda *a, **k: None
        try:
            nh.confirm_pending_order("005930")
            self.assertEqual(nh.daily_stop_losses, 1)
            self.assertIn("005930", nh.daily_stop_loss_codes)
        finally:
            nh.query_order_fill = orig_query
            nh.time.sleep = orig_sleep
            nh.save_state = orig_save


if __name__ == "__main__":
    unittest.main()
