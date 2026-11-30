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

try:
    import trading_bot.nh_auto_scanner_trader as nh
except ImportError:
    import nh_auto_scanner_trader as nh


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

    def test_default_fail_closed_flags_true(self):
        # 환경변수 미설정 시 기본값은 True (안전모드)여야 함
        import importlib
        orig_dry = os.environ.pop("DRY_RUN", None)
        orig_mock = os.environ.pop("USE_MOCK", None)
        try:
            importlib.reload(nh)
            self.assertTrue(nh.DRY_RUN)
            self.assertTrue(nh.USE_MOCK)
        finally:
            if orig_dry is not None:
                os.environ["DRY_RUN"] = orig_dry
            if orig_mock is not None:
                os.environ["USE_MOCK"] = orig_mock

    def test_adopt_open_order_rejects_ambiguous_two_candidates(self):
        orig_fetch = nh.fetch_unfilled_rows
        nh.fetch_unfilled_rows = lambda: [
            {"iem_cd": "005930", "sby_dit_cd_nm": "매수", "orr_qty": "5", "itg_orr_no": "O1"},
            {"iem_cd": "005930", "sby_dit_cd_nm": "매수", "orr_qty": "5", "itg_orr_no": "O2"},
        ]
        try:
            info = {"side": "buy", "qty": 5, "status": nh.ORDER_STATUS_UNCERTAIN}
            self.assertFalse(nh.adopt_open_order_for_uncertain("005930", info))
            self.assertEqual(info.get("status"), nh.ORDER_STATUS_UNCERTAIN)
        finally:
            nh.fetch_unfilled_rows = orig_fetch


if __name__ == "__main__":
    unittest.main()
