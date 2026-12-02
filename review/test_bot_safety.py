"""
자동매매 봇 안전장치 검증 테스트 (실계좌·실제 주문·실제 메일 없이 전부 모의)

검증 항목
  ① 다중 후보 순회 시 MAX_HOLDINGS 절대 초과 안 함 (미체결 예약 포함)
  ② 미체결/부분체결 시 보유 수량·실현손익 오반영 안 함
  ③ DRY_RUN=True 시 네이버 일일정산 메일 발송·실계좌 조회·주문 차단
  ④ py_compile 통과, 민감정보 하드코딩 0건

실행: python3 test_bot_safety.py
"""
import json
import os
import pathlib
import re
import sys
import tempfile
import time
import types
import py_compile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.environ.setdefault("NH_ACCOUNT_NO", "12345678901")

# ---------------- 외부 패키지 스텁 (네트워크·계좌 접근 없이 import) ----------------
_requests = types.ModuleType("requests")


def _no_http(*a, **k):
    raise RuntimeError("테스트에서는 실제 HTTP를 쓰지 않습니다")


_requests.get = _no_http
sys.modules["requests"] = _requests

_dotenv = types.ModuleType("dotenv")
_dotenv.load_dotenv = lambda *a, **k: None
sys.modules["dotenv"] = _dotenv

_nhplug = types.ModuleType("nhplug")


class NhplugError(Exception):
    pass


def _stub_call(path, payload):
    raise RuntimeError(f"테스트: nhplug.call 미주입({path})")


def _stub_status_of(res):
    if isinstance(res, dict):
        return res.get("rsp_cd", ""), res.get("rsp_msg", "")
    return "", ""


_nhplug.call = _stub_call
_nhplug.NhplugError = NhplugError
_nhplug.status_of = _stub_status_of
sys.modules["nhplug"] = _nhplug

_pyupbit = types.ModuleType("pyupbit")


class _StubUpbit:
    def __init__(self, *a, **k):
        pass

    def get_balances(self):
        raise AssertionError("DRY_RUN에서 get_balances가 호출되었습니다")

    def get_balance(self, *a, **k):
        raise AssertionError("DRY_RUN에서 get_balance가 호출되었습니다")

    def buy_market_order(self, *a, **k):
        raise AssertionError("DRY_RUN에서 buy_market_order가 호출되었습니다")

    def sell_market_order(self, *a, **k):
        raise AssertionError("DRY_RUN에서 sell_market_order가 호출되었습니다")

    def get_order(self, *a, **k):
        raise AssertionError("DRY_RUN에서 get_order가 호출되었습니다")


_pyupbit.Upbit = _StubUpbit
_pyupbit.get_current_price = lambda *a, **k: None
_pyupbit.get_ohlcv = lambda *a, **k: None
sys.modules["pyupbit"] = _pyupbit

import nh_auto_scanner_trader as nh          # noqa: E402
import upbit_auto_scanner_trader as up       # noqa: E402

PASSED = []
FAILED = []


def check(name, fn):
    try:
        fn()
        PASSED.append(name)
        print(f"PASS  {name}")
    except AssertionError as e:
        FAILED.append((name, str(e)))
        print(f"FAIL  {name}  -> {e}")
    except Exception as e:  # noqa: BLE001
        FAILED.append((name, f"{type(e).__name__}: {e}"))
        print(f"FAIL  {name}  -> {type(e).__name__}: {e}")


# ---------------- NH 모의 브로커 ----------------
class FakeNHBroker:
    def __init__(self, cash=2_000_000, holdings=None, quotes=None, fill="full", partial_qty=0,
                 order_error=None, reject_order=False, ambiguous_order=False):
        self.cash = int(cash)
        self.holdings = {c: dict(h) for c, h in (holdings or {}).items()}
        self.quotes = dict(quotes or {})
        self.fill = fill                 # "full" | "none" | "partial"
        self.partial_qty = partial_qty
        self.order_error = order_error   # 주문 API가 던질 예외(타임아웃/네트워크)
        self.reject_order = reject_order # 주문 API가 명시적 거절 응답을 줄지
        self.ambiguous_order = ambiguous_order  # 성공 코드인데 주문번호 블록이 없는 불명 응답
        self.orders = {}
        self.order_attempts = 0          # 주문 API 호출 시도 횟수(예외/거절 포함)
        self.attempts_by_code = {}       # 종목별 주문 시도 횟수(중복 주문 판정용)
        self.account_calls = []
        self.quote_calls = []

    # ----- 내부 -----
    def _apply(self, code, side, qty, price):
        h = self.holdings.setdefault(code, {"qty": 0, "avg_price": 0.0})
        if side == "buy":
            new_qty = h["qty"] + qty
            h["avg_price"] = ((h["avg_price"] * h["qty"]) + price * qty) / new_qty if new_qty else 0.0
            h["qty"] = new_qty
            self.cash -= int(price * qty)
        else:
            h["qty"] = max(0, h["qty"] - qty)
            self.cash += int(price * qty)

    def fill_order(self, order_no):
        """나중에 체결시키기 (미체결 → 체결 재확인 테스트용)"""
        o = self.orders[order_no]
        remain = o["qty"] - o["filled"]
        if remain > 0:
            o["filled"] = o["qty"]
            o["state"] = "filled"
            self._apply(o["code"], o["side"], remain, o["price"])

    def _row(self, o):
        return {
            "itg_orr_no": o["order_no"],
            "iem_cd": o["code"],
            "sby_dit_cd_nm": "매수" if o["side"] == "buy" else "매도",
            "orr_qty": str(o["qty"]),
            "tot_cns_qty": str(o["filled"]),
            "cns_avg_uit_pr": str(o["price"]),
            "ny_cns_qty": str(o["qty"] - o["filled"]),
        }

    # ----- nhplug.call 대체 -----
    def call(self, path, payload):
        payload = payload or {}
        if path.startswith("/krstock/quote"):
            self.quote_calls.append(payload.get("iem_cd"))
            cur, high = self.quotes.get(payload.get("iem_cd"), (0, 0))
            return {"Output_0": {"stck_prpr": str(cur), "stck_hgpr": str(high)},
                    "rsp_cd": "00000", "rsp_msg": "정상처리 되었습니다."}
        if path in ("/krstock/order/v1/cashBuy", "/krstock/order/v1/cashSell"):
            self.account_calls.append(path)
            self.order_attempts += 1
            self.attempts_by_code[payload.get("iem_cd")] = self.attempts_by_code.get(payload.get("iem_cd"), 0) + 1
            if self.order_error is not None:
                raise self.order_error
            if self.reject_order:
                return {"rsp_cd": "99999", "rsp_msg": "주문가능금액이 부족합니다(거절)", "Output_0": None}
            if self.ambiguous_order:
                return {"rsp_cd": "00000", "rsp_msg": "정상처리 되었습니다.", "Output_0": None}
            side = "buy" if path.endswith("cashBuy") else "sell"
            code = payload["iem_cd"]
            qty = int(payload["orr_qty"])
            price = float(payload.get("orr_pr") or self.quotes.get(code, (0, 0))[0])
            order_no = f"O{len(self.orders) + 1:04d}"
            if self.fill == "full":
                filled = qty
            elif self.fill == "partial":
                filled = min(qty, self.partial_qty)
            else:
                filled = 0
            self.orders[order_no] = {
                "code": code, "side": side, "qty": qty, "filled": filled,
                "price": price, "order_no": order_no,
                "state": "filled" if filled == qty else ("open" if filled == 0 else "partial"),
            }
            if filled > 0:
                self._apply(code, side, filled, price)
            return {"Output_0": {"mkt_orr_no": order_no}, "rsp_cd": "00000",
                    "rsp_msg": "정상처리 되었습니다."}
        if path == "/krstock/inquiry/v1/dailyOrderExecution":
            self.account_calls.append(path)
            no = str(payload.get("itg_orr_no", "") or "")
            rows = []
            for o in self.orders.values():
                if no and o["order_no"] != no:
                    continue
                if payload.get("ost_cns_dit") == "2":
                    if o["qty"] - o["filled"] > 0:
                        rows.append(self._row(o))
                elif no and o["order_no"] == no:
                    rows.append(self._row(o))
            if not rows:
                return {"rsp_cd": "00000", "rsp_msg": "조회할 내역이 없습니다."}
            return {"Output_0": rows, "rsp_cd": "00000", "rsp_msg": "조회 완료"}
        if path == "/krstock/inquiry/v1/balance":
            self.account_calls.append(path)
            items = [
                {"iem_cd": c, "itg_bnc_qty": str(h["qty"]), "phs_pr": str(h["avg_price"])}
                for c, h in self.holdings.items() if h["qty"] > 0
            ]
            return {"Output_0": {"ord_psbl_cash": str(self.cash)}, "Output_1": items,
                    "rsp_cd": "00000", "rsp_msg": "정상처리 되었습니다."}
        if path == "/n2/acctinfo":
            self.account_calls.append(path)
            return {"Output_0": [{"acct_no": "12345678901", "acct_type": "03"}],
                    "rsp_cd": "00000", "rsp_msg": "정상"}
        raise AssertionError(f"예상치 못한 NH API 경로: {path}")


class RaisingSmtp:
    """SMTP가 실제로 열리면 실패시키는 감시자"""

    def __init__(self, *a, **k):
        raise AssertionError("DRY_RUN인데 SMTP 접속이 발생했습니다")


TMP_NH_STATE = os.path.join(tempfile.gettempdir(), f"bot_state_nh_reset_{os.getpid()}.json")
TMP_UP_STATE = os.path.join(tempfile.gettempdir(), f"bot_state_upbit_reset_{os.getpid()}.json")
# 로그 경로도 임시 경로로 격리(2026-12-02): 종전에는 테스트가 만든 청산·학습 로그와 일일정산
#  파일이 실운영 logs/nh_*.jsonl·upbit_*.jsonl·daily_summary_*.md에 직접 썪혔다.
TMP_LOG_DIR = pathlib.Path(tempfile.mkdtemp(prefix="bot_safety_logs_"))


def _fresh_state_path(path):
    for p in (path, f"{path}.tmp"):
        if os.path.exists(p):
            os.remove(p)
    return path


def reset_nh(dry_run=False):
    nh.LOG_DIR = TMP_LOG_DIR          # 로그·일일정산 파일은 임시 경로로 격리(실운영 logs/ 오염 방지)
    nh.STATE_FILE = _fresh_state_path(TMP_NH_STATE)
    nh.DRY_RUN = dry_run
    nh.USE_MOCK = True
    nh.DRY_RUN_ALLOW_ACCOUNT_READ = False
    nh.ORDER_FILL_WAIT_SEC = 0.0
    nh.ORDER_FILL_RETRY_INTERVAL_SEC = 0.0
    nh.ORDER_FILL_RETRIES = 2
    nh.trailing_state.clear()
    nh.bot_managed_qty.clear()
    nh.pending_orders.clear()
    nh.last_order_ts.clear()
    nh.dry_run_positions.clear()
    nh.dry_run_cash = float(nh.DRY_RUN_START_CASH)
    nh.daily_trades.clear()
    nh.daily_buys = 0
    nh.daily_stop_losses = 0
    nh.daily_realized_pnl_krw = 0.0
    nh.ignored_codes.clear()
    nh.is_buy_window = lambda: True


def reset_up(dry_run=True):
    up.LOG_DIR = TMP_LOG_DIR          # 학습·청산·일일정산 로그를 실운영 logs/에 쓰지 않는다
    up.STATE_FILE = _fresh_state_path(TMP_UP_STATE)
    up.DRY_RUN = dry_run
    up.DRY_RUN_ALLOW_ACCOUNT_READ = False
    up.ORDER_FILL_WAIT_SEC = 0.0
    up.ORDER_FILL_RETRY_INTERVAL_SEC = 0.0
    up.ORDER_FILL_RETRIES = 2
    up.API_THROTTLE = up.ApiThrottle(0.0)   # 호출 간 최소 간격 대기(실제 sleep) 없이
    up.upbit = None
    up.trailing_state.clear()
    up.bot_managed_qty.clear()
    up.pending_orders.clear()
    up.last_order_ts.clear()
    up.dry_run_positions.clear()
    up.dry_run_cash = float(up.DRY_RUN_START_KRW)
    up.daily_trades.clear()
    up.daily_buys = 0
    up.daily_stop_losses = 0
    up.daily_realized_pnl_krw = 0.0
    up.ignored_tickers.clear()


def nh_candidates(codes, price=50_000):
    return [{"code": c, "name": f"종목{c}", "price": price, "chg": 5.0} for c in codes]


def quote_map(codes, price=50_000, high=51_546):
    return {c: (price, high) for c in codes}


# =====================================================================
# ① MAX_HOLDINGS 절대 초과 금지
# =====================================================================
def test_nh_max_holdings_full_fill():
    reset_nh(dry_run=False)
    codes = ["A001", "A002", "A003", "A004", "A005"]
    broker = FakeNHBroker(cash=3_000_000, quotes=quote_map(codes), fill="full")
    nh.call = broker.call
    bought = nh.scan_and_buy({}, {}, broker.cash, nh_candidates(codes))
    assert bought == nh.MAX_HOLDINGS, f"매수 {bought}건 (기대 {nh.MAX_HOLDINGS}건)"
    assert len(broker.orders) == nh.MAX_HOLDINGS, f"주문 {len(broker.orders)}건 발생"
    assert nh.count_open_positions({}) == nh.MAX_HOLDINGS, "보유+미체결 예약이 한도를 넘음"
    assert len(nh.bot_managed_qty) <= nh.MAX_HOLDINGS


def test_nh_max_holdings_unfilled_orders():
    """체결이 하나도 안 돼도 '미체결 매수 예약'이 칸을 차지해야 한다"""
    reset_nh(dry_run=False)
    codes = ["B001", "B002", "B003", "B004", "B005"]
    broker = FakeNHBroker(cash=3_000_000, quotes=quote_map(codes), fill="none")
    nh.call = broker.call
    bought = nh.scan_and_buy({}, {}, broker.cash, nh_candidates(codes))
    assert bought == nh.MAX_HOLDINGS, f"접수 {bought}건 (기대 {nh.MAX_HOLDINGS}건)"
    assert len(broker.orders) == nh.MAX_HOLDINGS, f"주문 {len(broker.orders)}건 발생"
    assert nh.bot_managed_qty == {}, f"미체결인데 보유로 반영됨: {nh.bot_managed_qty}"
    assert len(nh.pending_orders) == nh.MAX_HOLDINGS, "미체결 예약이 기록되지 않음"
    assert nh.count_open_positions({}) == nh.MAX_HOLDINGS
    assert nh.daily_realized_pnl_krw == 0.0


def test_nh_max_holdings_dry_run():
    reset_nh(dry_run=True)
    codes = ["C001", "C002", "C003", "C004"]
    broker = FakeNHBroker(quotes=quote_map(codes))
    nh.call = broker.call
    bought = nh.scan_and_buy({}, {}, 3_000_000, nh_candidates(codes))
    assert bought == nh.MAX_HOLDINGS, f"가상매수 {bought}건 (기대 {nh.MAX_HOLDINGS}건)"
    assert broker.account_calls == [], f"DRY_RUN인데 계좌/주문 API 호출: {broker.account_calls}"
    assert len(nh.dry_run_positions) == nh.MAX_HOLDINGS
    assert nh.count_open_positions({}) == nh.MAX_HOLDINGS


def test_nh_max_holdings_existing_holdings():
    """이미 1종목 보유 중이면 추가 매수는 1건까지만"""
    reset_nh(dry_run=False)
    codes = ["D001", "D002", "D003"]
    broker = FakeNHBroker(cash=3_000_000, quotes=quote_map(codes), fill="full",
                          holdings={"D001": {"qty": 5, "avg_price": 49_000}})
    nh.call = broker.call
    nh.bot_managed_qty["D001"] = 5
    managed = {"D001": {"qty": 5, "avg_price": 49_000}}
    bought = nh.scan_and_buy(managed, {"D001": {"qty": 5, "avg_price": 49_000}},
                             broker.cash, nh_candidates(codes))
    assert bought == 1, f"추가 매수 {bought}건 (기대 1건)"
    assert nh.count_open_positions(managed) == nh.MAX_HOLDINGS


# =====================================================================
# ② 접수 != 체결 (미체결·부분체결 오반영 금지)
# =====================================================================
def test_nh_zero_fill_not_applied():
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["E001"]), fill="none")
    nh.call = broker.call
    res = nh.place_order("buy", "E001", 10, price=50_000, reason="테스트", ref_price=50_000)
    assert res["accepted"] is True, "주문 접수 실패"
    assert res["filled_qty"] == 0, f"체결 0주인데 {res['filled_qty']}주 반영"
    assert "E001" not in nh.bot_managed_qty, "체결 0주인데 보유 수량이 생성됨"
    assert nh.daily_realized_pnl_krw == 0.0, "체결 0주인데 손익이 변경됨"
    info = nh.pending_orders.get("E001")
    assert info and info["remaining_qty"] == 10, f"미체결 추적 실패: {info}"
    assert not any("[체결]" in t for t in nh.daily_trades), "체결 로그가 남음"


def test_nh_partial_buy_applied_only_filled():
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["F001"]), fill="partial", partial_qty=3)
    nh.call = broker.call
    res = nh.place_order("buy", "F001", 10, price=50_000, reason="테스트", ref_price=50_000)
    assert res["filled_qty"] == 3, f"부분체결 3주인데 {res['filled_qty']}주 반영"
    assert nh.bot_managed_qty.get("F001") == 3, f"보유 수량 {nh.bot_managed_qty.get('F001')}"
    info = nh.pending_orders.get("F001")
    assert info and info["remaining_qty"] == 7, f"잔량 추적 실패: {info}"
    assert nh.daily_realized_pnl_krw == 0.0


def test_nh_partial_sell_realized_only_filled():
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes={"G001": (12_000, 12_500)},
                          holdings={"G001": {"qty": 5, "avg_price": 10_000}},
                          fill="partial", partial_qty=2)
    nh.call = broker.call
    nh.bot_managed_qty["G001"] = 5
    res = nh.place_order("sell", "G001", 5, price=0, reason="테스트",
                         ref_price=12_000, avg_price=10_000, before_qty=5)
    assert res["filled_qty"] == 2, f"부분체결 2주인데 {res['filled_qty']}주 반영"
    assert nh.bot_managed_qty.get("G001") == 3, f"보유 수량 {nh.bot_managed_qty.get('G001')}"
    # 2026-12-01 최종본 지시서 3-2: 증권거래세 0.20%(매도) + 왕복수수료 0.03% 차감한 실질 손익으로 집계
    _net = (12_000 - 10_000) * 2 - (12_000 * 2) * 0.0020 - (10_000 * 2 + 12_000 * 2) * 0.00015
    assert abs(nh.daily_realized_pnl_krw - _net) < 0.01, \
        f"실현손익 {nh.daily_realized_pnl_krw} (기대 {_net:.1f})"
    assert nh.pending_orders["G001"]["remaining_qty"] == 3


def test_nh_reconcile_later_fill():
    """미체결로 남았다가 나중에 체결된 건은 다음 순회에서 반영되어야 한다"""
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["H001"]), fill="none")
    nh.call = broker.call
    nh.place_order("buy", "H001", 10, price=50_000, reason="테스트", ref_price=50_000)
    assert nh.bot_managed_qty == {}
    broker.fill_order("O0001")          # 뒤늦게 전량 체결
    nh.reconcile_pending_orders(nh.get_holdings())
    assert nh.bot_managed_qty.get("H001") == 10, f"사후 체결 미반영: {nh.bot_managed_qty}"
    assert "H001" not in nh.pending_orders, "체결 완료 후에도 pending이 남음"


def test_nh_restart_pending_blocks_slots():
    """재시작 시 저장된 미체결 주문이 한도 계산에 반영되어야 한다"""
    reset_nh(dry_run=False)
    nh.restore_pending_orders({
        "I001": {"side": "buy", "qty": 9, "remaining_qty": 9, "filled_qty": 0,
                 "ts": __import__("time").time(), "order_no": "O9001"},
        "I002": {"side": "buy", "qty": 9, "remaining_qty": 9, "filled_qty": 0,
                 "ts": __import__("time").time(), "order_no": "O9002"},
    })
    assert nh.count_open_positions({}) == nh.MAX_HOLDINGS, "재시작 미체결이 한도에 반영되지 않음"
    codes = ["J001", "J002", "J003"]
    broker = FakeNHBroker(cash=3_000_000, quotes=quote_map(codes), fill="full")
    nh.call = broker.call
    bought = nh.scan_and_buy({}, {}, broker.cash, nh_candidates(codes))
    assert bought == 0, f"미체결 예약 2건인데 {bought}건 추가 매수"


def test_nh_balance_sync_on_restart():
    """계좌 미체결 주문도 재시작 시 한도에 반영되어야 한다"""
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=3_000_000, quotes=quote_map(["K001"]), fill="none")
    nh.call = broker.call
    nh.place_order("buy", "K001", 5, price=50_000, reason="테스트", ref_price=50_000)
    added = nh.sync_unfilled_orders_from_account()
    assert added == 0, "이미 추적 중인 주문을 중복 등록함"
    nh.pending_orders.clear()           # 저장 기록이 유실된 상황 가정
    added = nh.sync_unfilled_orders_from_account()
    assert added == 1, f"계좌 미체결 1건인데 {added}건 반영"
    assert nh.count_open_positions({}) == 1


# =====================================================================
# ③ DRY_RUN 부작용 차단
# =====================================================================
def test_nh_dry_run_no_account_no_mail():
    reset_nh(dry_run=True)
    broker = FakeNHBroker(quotes=quote_map(["L001"]))
    nh.call = broker.call
    smtp_calls = []
    nh.smtplib = types.SimpleNamespace(SMTP=lambda *a, **k: smtp_calls.append((a, k)))
    nh.NAVER_EMAIL = "test@example.com"
    nh.NAVER_APP_PW = "dummy"
    nh.REPORT_TO_EMAIL = "test@example.com"

    holdings, cash = nh.get_holdings_and_cash()
    assert holdings == {} and cash == nh.DRY_RUN_START_CASH
    assert nh.verify_account_type() is True
    res = nh.place_order("buy", "L001", 3, price=50_000, reason="테스트", ref_price=50_000)
    assert res["accepted"] and res["filled_qty"] == 3
    nh.send_daily_summary({"L001": {"qty": 3, "avg_price": 50_000}})
    assert smtp_calls == [], f"DRY_RUN인데 SMTP 접속: {smtp_calls}"
    assert broker.account_calls == [], f"DRY_RUN인데 계좌/주문 API 호출: {broker.account_calls}"


def test_nh_live_mode_still_uses_account():
    """DRY_RUN=False일 때는 기존처럼 계좌 조회·주문을 실제로 호출하는지 확인(회귀 방지)"""
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["M001"]), fill="full")
    nh.call = broker.call
    holdings, cash = nh.get_holdings_and_cash()
    assert cash == 1_000_000 and "/krstock/inquiry/v1/balance" in broker.account_calls
    res = nh.place_order("buy", "M001", 2, price=50_000, reason="테스트", ref_price=50_000)
    assert res["filled_qty"] == 2
    assert "/krstock/order/v1/cashBuy" in broker.account_calls


# ---------------- 업비트 ----------------
class FakeUpbit:
    def __init__(self, cash=300_000.0, balances=None, price=1_000.0, fill_mode="full",
                 order_error=None, reject_order=False, ambiguous_order=False):
        self.cash = float(cash)
        self.balances = {k: list(v) for k, v in (balances or {}).items()}   # currency -> [qty, avg]
        self.price = float(price)
        self.fill_mode = fill_mode
        self.order_error = order_error
        self.reject_order = reject_order
        self.ambiguous_order = ambiguous_order
        self.orders = {}
        self.order_attempts = 0
        self.account_calls = []

    def get_balances(self):
        self.account_calls.append("get_balances")
        rows = [{"currency": "KRW", "balance": str(self.cash), "locked": "0", "avg_buy_price": "0"}]
        for cur, (qty, avg) in self.balances.items():
            rows.append({"currency": cur, "balance": str(qty), "locked": "0", "avg_buy_price": str(avg)})
        return rows

    def get_balance(self, cur="KRW"):
        self.account_calls.append(f"get_balance:{cur}")
        return str(self.cash) if cur == "KRW" else str(self.balances.get(cur, [0, 0])[0])

    def _new(self, ticker, side, vol, krw):
        uuid = f"u{len(self.orders) + 1}"
        o = {"uuid": uuid, "market": ticker, "side": side, "state": "wait",
             "price": str(krw), "volume": str(vol), "executed_volume": "0",
             "remaining_volume": str(vol), "trades": []}
        self.orders[uuid] = o
        return o

    def buy_market_order(self, ticker, krw):
        self.account_calls.append(("buy", ticker, krw))
        self.order_attempts += 1
        if self.order_error is not None:
            raise self.order_error
        if self.reject_order:
            return {"error": {"name": "insufficient_funds", "message": "주문가능 금액이 부족합니다"}}
        if self.ambiguous_order:
            return {}
        vol = float(krw) / self.price
        o = self._new(ticker, "bid", vol, krw)
        if self.fill_mode == "full":
            o.update(state="done", executed_volume=str(vol), remaining_volume="0",
                     trades=[{"price": str(self.price), "volume": str(vol)}])
            self.balances[ticker.split("-")[1]] = [vol, self.price]
            self.cash -= float(krw)
        elif self.fill_mode == "partial":
            half = vol / 2
            o.update(state="wait", executed_volume=str(half), remaining_volume=str(half))
            self.balances[ticker.split("-")[1]] = [half, self.price]
            self.cash -= float(krw) / 2
        return {"uuid": o["uuid"], "market": ticker, "side": "bid"}

    def sell_market_order(self, ticker, qty):
        self.account_calls.append(("sell", ticker, qty))
        self.order_attempts += 1
        if self.order_error is not None:
            raise self.order_error
        if self.reject_order:
            return {"error": {"name": "insufficient_funds", "message": "주문가능 수량이 부족합니다"}}
        o = self._new(ticker, "ask", qty, 0)
        if self.fill_mode in ("full", "partial"):
            done = float(qty) if self.fill_mode == "full" else float(qty) / 2
            o.update(state="done" if done == float(qty) else "wait",
                     executed_volume=str(done), remaining_volume=str(float(qty) - done),
                     trades=[{"price": str(self.price), "volume": str(done)}])
            self.cash += done * self.price
        return {"uuid": o["uuid"], "market": ticker, "side": "ask"}

    def get_order(self, uuid):
        self.account_calls.append(("get_order", uuid))
        return self.orders.get(uuid, {})


class FakeClose(list):
    """pandas Series 대체(iloc 지원)"""

    @property
    def iloc(self):
        return self

    def __getitem__(self, key):
        val = list.__getitem__(self, key)
        return FakeClose(val) if isinstance(key, slice) else val


class FakeDF:
    def __init__(self, price):
        self._s = FakeClose([price] * 60)

    def __len__(self):
        return 60

    def __getitem__(self, key):
        return self._s


def setup_up_quotes(prices):
    _pyupbit.get_current_price = lambda t: prices.get(t)
    _pyupbit.get_ohlcv = lambda ticker, interval="minute15", count=60: FakeDF(prices.get(ticker, 1.0))
    up.calc_wilder_rsi = lambda series, period=14: 20.0


def test_up_max_holdings_full_fill():
    reset_up(dry_run=False)
    prices = {"KRW-A": 1_000.0, "KRW-B": 2_000.0, "KRW-C": 3_000.0, "KRW-D": 4_000.0}
    setup_up_quotes(prices)
    fake = FakeUpbit(cash=1_000_000, price=1_000.0, fill_mode="full")
    up.upbit = fake
    bought = up.scan_and_buy({}, {}, 1_000_000, tickers=list(prices))
    assert bought == up.MAX_HOLDINGS, f"매수 {bought}건 (기대 {up.MAX_HOLDINGS}건)"
    assert up.count_open_positions({}) == up.MAX_HOLDINGS
    assert len(up.bot_managed_qty) == up.MAX_HOLDINGS


def test_up_max_holdings_unfilled():
    reset_up(dry_run=False)
    prices = {"KRW-A": 1_000.0, "KRW-B": 2_000.0, "KRW-C": 3_000.0, "KRW-D": 4_000.0}
    setup_up_quotes(prices)
    fake = FakeUpbit(cash=1_000_000, price=1_000.0, fill_mode="none")
    up.upbit = fake
    bought = up.scan_and_buy({}, {}, 1_000_000, tickers=list(prices))
    assert bought == up.MAX_HOLDINGS, f"접수 {bought}건 (기대 {up.MAX_HOLDINGS}건)"
    assert up.bot_managed_qty == {}, f"미체결인데 보유 반영: {up.bot_managed_qty}"
    assert len(up.pending_orders) == up.MAX_HOLDINGS
    assert up.count_open_positions({}) == up.MAX_HOLDINGS
    assert up.daily_realized_pnl_krw == 0.0


def test_up_zero_fill_not_applied():
    reset_up(dry_run=False)
    setup_up_quotes({"KRW-X": 1_000.0})
    fake = FakeUpbit(cash=1_000_000, price=1_000.0, fill_mode="none")
    up.upbit = fake
    res = up.execute_buy("KRW-X", 100_000, reason="테스트", est_price=1_000.0)
    assert res["accepted"] is True
    assert res["filled_qty"] == 0, f"체결 0인데 {res['filled_qty']} 반영"
    assert "KRW-X" not in up.bot_managed_qty
    assert up.pending_orders["KRW-X"]["remaining_qty"] > 0


def test_up_partial_fill_applied_only_filled():
    reset_up(dry_run=False)
    setup_up_quotes({"KRW-Y": 1_000.0})
    fake = FakeUpbit(cash=1_000_000, price=1_000.0, fill_mode="partial")
    up.upbit = fake
    res = up.execute_buy("KRW-Y", 100_000, reason="테스트", est_price=1_000.0)
    assert res["filled_qty"] == 50.0, f"부분체결 50개인데 {res['filled_qty']}"
    assert abs(up.bot_managed_qty.get("KRW-Y", 0) - 50.0) < 1e-6
    assert up.pending_orders["KRW-Y"]["remaining_qty"] > 0


def test_up_partial_sell_realized_only_filled():
    reset_up(dry_run=False)
    setup_up_quotes({"KRW-Z": 1_100.0})
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1_000.0]}, price=1_100.0, fill_mode="partial")
    up.upbit = fake
    up.bot_managed_qty["KRW-Z"] = 100.0
    res = up.execute_sell("KRW-Z", 100.0, reason="테스트", avg_price=1_000.0, ref_price=1_100.0, before_qty=100.0)
    assert res["filled_qty"] == 50.0, f"부분체결 50개인데 {res['filled_qty']}"
    assert abs(up.bot_managed_qty["KRW-Z"] - 50.0) < 1e-6
    # 2026-12-01 지시서: 일일 실현 손익은 업비트 왕복 수수료(매수 0.05% + 매도 0.05%)를 차감한 순손익
    expected = (1_100.0 - 1_000.0) * 50.0 - 50.0 * (1_000.0 + 1_100.0) * up.UPBIT_FEE_RATE_PER_SIDE
    assert abs(up.daily_realized_pnl_krw - expected) < 1e-6, f"수수료 차감 손익 {up.daily_realized_pnl_krw} (기대 {expected})"


def test_up_dry_run_blocks_account_and_mail():
    reset_up(dry_run=True)
    setup_up_quotes({"KRW-BTC": 50_000_000.0})
    smtp_calls = []
    up.smtplib = types.SimpleNamespace(SMTP=lambda *a, **k: smtp_calls.append((a, k)))
    up.NAVER_EMAIL = "test@example.com"
    up.NAVER_APP_PW = "dummy"
    up.REPORT_TO_EMAIL = "test@example.com"

    assert up.upbit is None, "DRY_RUN인데 실계좌 클라이언트가 생성됨"
    assert up.get_all_positions() == {}
    assert up.get_krw_cash() == up.DRY_RUN_START_KRW
    res = up.execute_buy("KRW-BTC", 100_000, reason="테스트", est_price=50_000_000.0)
    assert res["accepted"] and abs(res["filled_qty"] - 0.002) < 1e-12
    assert "KRW-BTC" in up.dry_run_positions
    up.send_daily_summary({"KRW-BTC": {"qty": 0.002, "avg_price": 50_000_000.0}})
    assert smtp_calls == [], f"DRY_RUN인데 SMTP 접속: {smtp_calls}"
    # 실계좌 클라이언트를 강제로 꽂아도 DRY_RUN이면 호출되지 않아야 한다
    up.upbit = FakeUpbit(fill_mode="full")
    up.get_all_positions()
    up.execute_buy("KRW-ETH", 100_000, reason="테스트", est_price=1_000.0)
    assert up.upbit.account_calls == [], f"DRY_RUN인데 계좌/주문 호출: {up.upbit.account_calls}"


def test_up_restart_pending_blocks_slots():
    reset_up(dry_run=False)
    up.restore_pending_orders({
        "KRW-P": {"side": "buy", "qty": 0.1, "remaining_qty": 0.1, "filled_qty": 0.0,
                  "ts": __import__("time").time(), "order_no": "u9001"},
        "KRW-Q": {"side": "buy", "qty": 0.1, "remaining_qty": 0.1, "filled_qty": 0.0,
                  "ts": __import__("time").time(), "order_no": "u9002"},
    })
    assert up.count_open_positions({}) == up.MAX_HOLDINGS
    prices = {"KRW-R": 1_000.0, "KRW-S": 2_000.0}
    setup_up_quotes(prices)
    up.upbit = FakeUpbit(cash=1_000_000, price=1_000.0, fill_mode="full")
    bought = up.scan_and_buy({}, {}, 1_000_000, tickers=list(prices))
    assert bought == 0, f"미체결 예약 2건인데 {bought}건 추가 매수"


# =====================================================================
# ④ 주문 타임아웃·저장실패 방어 (submitting / uncertain / fail-closed)
# =====================================================================
def _read_state(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def test_nh_timeout_leaves_uncertain_lock():
    """주문 API 타임아웃 → uncertain 잠금이 유지되고 상태 파일에 남아 다음 순회 중복 주문을 막는다"""
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["T001", "T002"]),
                          order_error=TimeoutError("read timeout"))
    nh.call = broker.call
    res = nh.place_order("buy", "T001", 5, price=50_000, reason="테스트", ref_price=50_000)
    assert res.get("uncertain") is True, f"uncertain 표시가 없음: {res}"
    assert broker.order_attempts == 1, f"주문 시도 {broker.order_attempts}회"
    info = nh.pending_orders.get("T001")
    assert info and info["status"] == "uncertain", f"uncertain 잠금 없음: {info}"
    assert nh.is_order_pending("T001"), "uncertain 주문이 재주문 차단을 하지 않음"
    assert nh.count_open_positions({}) == 1, "uncertain 주문이 한도 슬롯을 차지하지 않음"
    on_disk = _read_state(nh.STATE_FILE)
    assert on_disk["pending_orders"]["T001"]["status"] == "uncertain", "상태 파일에 uncertain이 저장되지 않음"
    # 쿨다운을 지워도 '잠금' 자체로 같은 종목 중복 주문이 막혀야 한다
    nh.last_order_ts.clear()
    nh.scan_and_buy({}, {}, broker.cash, nh_candidates(["T001", "T002"]))
    tried = broker.attempts_by_code.get("T001", 0)
    assert tried == 1, f"uncertain 종목 T001에 중복 주문 시도 {tried}회"
    assert nh.pending_orders["T001"]["status"] == "uncertain"
    assert nh.count_open_positions({}) <= nh.MAX_HOLDINGS


def test_up_timeout_leaves_uncertain_lock():
    reset_up(dry_run=False)
    setup_up_quotes({"KRW-T": 1_000.0})
    fake = FakeUpbit(cash=1_000_000, price=1_000.0, fill_mode="full",
                     order_error=ConnectionError("connection reset"))
    up.upbit = fake
    res = up.execute_buy("KRW-T", 100_000, reason="테스트", est_price=1_000.0)
    assert res.get("uncertain") is True, f"uncertain 표시가 없음: {res}"
    assert fake.order_attempts == 1, f"주문 시도 {fake.order_attempts}회"
    info = up.pending_orders.get("KRW-T")
    assert info and info["status"] == "uncertain", f"uncertain 잠금 없음: {info}"
    assert up.count_open_positions({}) == 1, "uncertain 주문이 한도 슬롯을 차지하지 않음"
    on_disk = _read_state(up.STATE_FILE)
    assert on_disk["pending_orders"]["KRW-T"]["status"] == "uncertain"
    up.last_order_ts.clear()
    bought = up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-T"])
    assert bought == 0, f"uncertain 코인에 {bought}건 중복 매수"
    assert fake.order_attempts == 1, f"중복 주문이 발생함(시도 {fake.order_attempts}회)"


def test_nh_ambiguous_response_keeps_lock():
    """성공 코드지만 주문번호 블록이 없는 응답은 거절이 아니다 → 잠금 유지(중복 주문 금지)"""
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["Q001"]), ambiguous_order=True)
    nh.call = broker.call
    res = nh.place_order("buy", "Q001", 2, price=50_000, reason="테스트", ref_price=50_000)
    assert res.get("uncertain") is True, f"불명 응답이 불확실로 처리되지 않음: {res}"
    info = nh.pending_orders.get("Q001")
    assert info and info["status"] == "uncertain", f"잠금이 해제됨: {info}"
    assert nh.count_open_positions({}) == 1


def test_up_ambiguous_response_keeps_lock():
    reset_up(dry_run=False)
    setup_up_quotes({"KRW-Q": 1_000.0})
    fake = FakeUpbit(cash=1_000_000, price=1_000.0, ambiguous_order=True)
    up.upbit = fake
    res = up.execute_buy("KRW-Q", 100_000, reason="테스트", est_price=1_000.0)
    assert res.get("uncertain") is True, f"불명 응답이 불확실로 처리되지 않음: {res}"
    info = up.pending_orders.get("KRW-Q")
    assert info and info["status"] == "uncertain", f"잠금이 해제됨: {info}"
    assert up.count_open_positions({}) == 1


def test_nh_save_state_failure_blocks_order():
    """save_state() 실패(OSError) → 주문 직전 중단(fail-closed), 실주문 0건"""
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["S001", "S002"]), fill="full")
    nh.call = broker.call
    nh.STATE_FILE = os.path.join(tempfile.gettempdir(), "no_such_dir_nh_xyz", "state.json")
    try:
        nh.place_order("buy", "S001", 5, price=50_000, reason="테스트", ref_price=50_000)
    except nh.StateSaveError:
        pass
    else:
        raise AssertionError("save_state 실패인데 예외가 전파되지 않음(fail-closed 아님)")
    assert broker.order_attempts == 0, "상태 저장에 실패했는데 실제 주문이 나감"
    # 신규 매수 스캔 단계에서도 같은 규칙으로 중단되어야 한다
    nh.pending_orders.clear()
    nh.last_order_ts.clear()
    try:
        nh.scan_and_buy({}, {}, 1_000_000, nh_candidates(["S002"]))
    except nh.StateSaveError:
        pass
    else:
        raise AssertionError("신규 매수 경로에서 저장 실패가 전파되지 않음")
    assert broker.order_attempts == 0, "저장 실패 후에도 주문이 나감"


def test_up_save_state_failure_blocks_order():
    reset_up(dry_run=False)
    setup_up_quotes({"KRW-S": 1_000.0})
    fake = FakeUpbit(cash=1_000_000, price=1_000.0, fill_mode="full")
    up.upbit = fake
    up.STATE_FILE = os.path.join(tempfile.gettempdir(), "no_such_dir_up_xyz", "state.json")
    try:
        up.execute_buy("KRW-S", 100_000, reason="테스트", est_price=1_000.0)
    except up.StateSaveError:
        pass
    else:
        raise AssertionError("save_state 실패인데 예외가 전파되지 않음(fail-closed 아님)")
    assert fake.order_attempts == 0, "상태 저장에 실패했는데 실제 주문이 나감"


def test_nh_save_failure_after_response_keeps_on_disk_lock():
    """주문 응답 직후 저장이 실패해도 디스크에는 submitting 의도가 남아
    재시작 시 잠금이 복원되어야 한다(주문 유실로 인한 중복 주문 방지)"""
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["Y001"]), fill="none")
    nh.call = broker.call
    real_save = nh.save_state
    calls = {"n": 0}

    def flaky(day):
        calls["n"] += 1
        if calls["n"] >= 2:      # 1번=주문 의도 저장, 2번=응답 직후 저장 → 여기서 실패
            raise nh.StateSaveError("디스크 오류(테스트)")
        real_save(day)

    nh.save_state = flaky
    try:
        try:
            nh.place_order("buy", "Y001", 3, price=50_000, reason="테스트", ref_price=50_000)
        except nh.StateSaveError:
            pass
        else:
            raise AssertionError("응답 직후 저장 실패가 전파되지 않음")
    finally:
        nh.save_state = real_save
    assert broker.order_attempts == 1, "주문은 이미 전송되었어야 함"
    on_disk = _read_state(nh.STATE_FILE)
    assert on_disk["pending_orders"]["Y001"]["status"] == "submitting", f"디스크 상태: {on_disk['pending_orders']}"
    # 재시작 시 복원 → 계좌 대사 전까지 재주문·슬롯 해제 금지
    nh.pending_orders.clear()
    nh.last_order_ts.clear()
    nh.restore_pending_orders(on_disk["pending_orders"])
    assert nh.pending_orders["Y001"]["status"] == "submitting"
    assert nh.count_open_positions({}) == 1, "재시작 후 잠금이 한도에 반영되지 않음"


def test_nh_run_bot_stops_when_state_save_fails():
    """저장 실패 시 전체 루프가 예외로 죽지 않고 안전 정지(주문 없음)해야 한다"""
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["Z001"]), fill="full")
    nh.call = broker.call
    old_scan, old_market, real_save = nh.scan_leading_stocks, nh.is_market_open, nh.save_state
    nh.scan_leading_stocks = lambda limit=25: nh_candidates(["Z001"])
    nh.is_market_open = lambda: True

    def broken_save(day):
        raise nh.StateSaveError("디스크 오류(테스트)")

    nh.save_state = broken_save
    try:
        nh.run_bot()      # 예외로 죽지 않고 안전 정지 후 정상 반환해야 함
    finally:
        nh.save_state = real_save
        nh.scan_leading_stocks, nh.is_market_open = old_scan, old_market
    assert broker.order_attempts == 0, "저장 실패 상태에서 주문이 나감"


def test_nh_restart_preserves_locked_orders():
    """오래된 submitting/uncertain도 재시작 시 복원되어 한도·재주문 차단이 유지된다"""
    reset_nh(dry_run=False)
    old_ts = time.time() - 10 * 86400
    with open(nh.STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({
            "last_day": nh.datetime.now().strftime("%Y-%m-%d"),
            "mode_tag": nh.current_mode_tag(),
            "pending_orders": {
                "U101": {"side": "buy", "qty": 4, "remaining_qty": 4, "filled_qty": 0,
                         "ts": old_ts, "order_no": "", "status": "submitting"},
                "U102": {"side": "buy", "qty": 6, "remaining_qty": 6, "filled_qty": 0,
                         "ts": old_ts, "order_no": "O5555", "status": "uncertain"},
            },
        }, f, ensure_ascii=False)
    saved = nh.load_state()
    nh.restore_pending_orders(saved.get("pending_orders", {}))
    assert set(nh.pending_orders) == {"U101", "U102"}, f"잠금 주문이 버려짐: {list(nh.pending_orders)}"
    assert nh.pending_orders["U101"]["status"] == "submitting"
    assert nh.pending_orders["U102"]["status"] == "uncertain"
    assert nh.count_open_positions({}) == nh.MAX_HOLDINGS, "재시작 잠금이 한도에 반영되지 않음"
    broker = FakeNHBroker(cash=3_000_000, quotes=quote_map(["U201"]), fill="full")
    nh.call = broker.call
    bought = nh.scan_and_buy({}, {}, broker.cash, nh_candidates(["U201"]))
    assert bought == 0 and broker.order_attempts == 0, "재시작 잠금 중에 신규 매수가 나감"


def test_up_restart_preserves_locked_orders():
    reset_up(dry_run=False)
    old_ts = time.time() - 10 * 86400
    with open(up.STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({
            "last_day": up.datetime.now().strftime("%Y-%m-%d"),
            "mode_tag": up.current_mode_tag(),
            "pending_orders": {
                "KRW-U1": {"side": "buy", "qty": 0.1, "remaining_qty": 0.1, "filled_qty": 0.0,
                           "ts": old_ts, "order_no": "", "status": "submitting"},
                "KRW-U2": {"side": "buy", "qty": 0.2, "remaining_qty": 0.2, "filled_qty": 0.0,
                           "ts": old_ts, "order_no": "u5555", "status": "uncertain"},
            },
        }, f, ensure_ascii=False)
    saved = up.load_state()
    up.restore_pending_orders(saved.get("pending_orders", {}))
    assert set(up.pending_orders) == {"KRW-U1", "KRW-U2"}, f"잠금 주문이 버려짐: {list(up.pending_orders)}"
    assert up.count_open_positions({}) == up.MAX_HOLDINGS, "재시작 잠금이 한도에 반영되지 않음"
    setup_up_quotes({"KRW-U3": 1_000.0})
    fake = FakeUpbit(cash=1_000_000, price=1_000.0, fill_mode="full")
    up.upbit = fake
    bought = up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-U3"])
    assert bought == 0 and fake.order_attempts == 0, "재시작 잠금 중에 신규 매수가 나감"


def test_nh_uncertain_adopts_order_from_account():
    """주문번호를 못 받은 uncertain도 계좌 미체결 목록과 대사해 접수 사실을 확인한다"""
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["V001"]), fill="none")
    nh.call = broker.call
    nh.place_order("buy", "V001", 3, price=50_000, reason="테스트", ref_price=50_000)
    info = nh.pending_orders["V001"]
    info.update(status="uncertain", order_no="", error="TimeoutError")
    nh.reconcile_pending_orders(nh.get_holdings())
    info = nh.pending_orders.get("V001")
    assert info is not None, "대사 후 미체결 추적이 사라짐"
    assert info["status"] == "accepted", f"계좌 미체결과 대사 실패: {info}"
    assert info["order_no"] == "O0001", f"주문번호 채택 실패: {info}"
    assert info["remaining_qty"] == 3


def test_nh_uncertain_not_released_by_absence():
    """계좌 미체결 목록에 없다는 것만으로는 uncertain 잠금을 풀지 않는다(명시적 거절만 해제)"""
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["W001"]), fill="none")
    nh.call = broker.call
    nh.pending_orders["W001"] = {
        "side": "buy", "qty": 2, "remaining_qty": 2, "filled_qty": 0,
        "ts": time.time() - nh.PENDING_STALE_SEC * 5, "order_no": "O7777",
        "price_ref": 50_000, "avg_price": 0.0, "before_qty": None,
        "reason": "타임아웃", "status": "uncertain",
    }
    nh.confirm_pending_order("W001", before_qty=0)
    info = nh.pending_orders.get("W001")
    assert info is not None and info["status"] == "uncertain", f"uncertain 잠금이 해제됨: {info}"
    assert nh.is_order_pending("W001")


def test_nh_explicit_rejection_releases_lock():
    reset_nh(dry_run=False)
    broker = FakeNHBroker(cash=1_000_000, quotes=quote_map(["R001"]), reject_order=True)
    nh.call = broker.call
    res = nh.place_order("buy", "R001", 3, price=50_000, reason="테스트", ref_price=50_000)
    assert res["accepted"] is False, "거절인데 접수로 반환됨"
    assert "R001" not in nh.pending_orders, "명시적 거절인데 잠금이 남음"
    assert nh.count_open_positions({}) == 0, "거절 후에도 한도 슬롯이 잡혀 있음"


def test_up_explicit_rejection_releases_lock():
    reset_up(dry_run=False)
    setup_up_quotes({"KRW-R": 1_000.0})
    fake = FakeUpbit(cash=1_000.0, price=1_000.0, reject_order=True)
    up.upbit = fake
    res = up.execute_buy("KRW-R", 100_000, reason="테스트", est_price=1_000.0)
    assert res["accepted"] is False, "거절인데 접수로 반환됨"
    assert "KRW-R" not in up.pending_orders, "명시적 거절인데 잠금이 남음"
    assert up.count_open_positions({}) == 0


# =====================================================================
# ⑤ 봇 전체 루프 통합 점검 (DRY_RUN, 상태파일 임시 경로)
# =====================================================================
class StopRun(BaseException):
    """루프 1바퀴만 돌리고 빠져나오기 위한 신호(봇의 except Exception에는 잡히지 않음)"""


def test_nh_run_bot_dry_run_integration():
    import tempfile
    import json as _json

    reset_nh(dry_run=True)
    old_state, old_save, old_scan, old_market = nh.STATE_FILE, nh.save_state, nh.scan_leading_stocks, nh.is_market_open
    tmp = os.path.join(tempfile.gettempdir(), f"bot_state_nh_test_{os.getpid()}.json")
    if os.path.exists(tmp):
        os.remove(tmp)
    codes = ["N001", "N002", "N003"]
    broker = FakeNHBroker(quotes=quote_map(codes))
    nh.STATE_FILE = tmp
    nh.call = broker.call
    nh.scan_leading_stocks = lambda limit=25: nh_candidates(codes)
    nh.is_market_open = lambda: True
    counter = {"n": 0}

    def _save(day):
        counter["n"] += 1
        old_save(day)
        if counter["n"] >= 2:      # 1번은 시작 시 저장, 2번째는 루프 1바퀴 끝
            raise StopRun()

    nh.save_state = _save
    try:
        nh.run_bot()
    except StopRun:
        pass
    finally:
        nh.STATE_FILE, nh.save_state = old_state, old_save
        nh.scan_leading_stocks, nh.is_market_open = old_scan, old_market

    assert len(nh.dry_run_positions) == nh.MAX_HOLDINGS, f"가상 보유 {nh.dry_run_positions}"
    assert broker.account_calls == [], f"DRY_RUN인데 계좌 API 호출: {broker.account_calls}"
    with open(tmp, "r", encoding="utf-8") as f:
        data = _json.load(f)
    assert "pending_orders" in data and "dry_run_positions" in data, "상태 파일에 미체결/모의잔고가 없음"
    os.remove(tmp)


def test_up_run_bot_dry_run_integration():
    import tempfile
    import json as _json

    reset_up(dry_run=True)
    old_state, old_save, old_top = up.STATE_FILE, up.save_state, up.get_top_krw_tickers
    tmp = os.path.join(tempfile.gettempdir(), f"bot_state_upbit_test_{os.getpid()}.json")
    if os.path.exists(tmp):
        os.remove(tmp)
    prices = {"KRW-A": 1_000.0, "KRW-B": 2_000.0, "KRW-C": 3_000.0}
    setup_up_quotes(prices)
    up.STATE_FILE = tmp
    up.get_top_krw_tickers = lambda top_n=10: list(prices)
    counter = {"n": 0}

    def _save(day):
        counter["n"] += 1
        old_save(day)
        if counter["n"] >= 1:
            raise StopRun()

    up.save_state = _save
    try:
        up.run_bot()
    except StopRun:
        pass
    finally:
        up.STATE_FILE, up.save_state = old_state, old_save
        up.get_top_krw_tickers = old_top

    assert len(up.dry_run_positions) == up.MAX_HOLDINGS, f"가상 보유 {up.dry_run_positions}"
    with open(tmp, "r", encoding="utf-8") as f:
        data = _json.load(f)
    assert "pending_orders" in data and "dry_run_positions" in data
    os.remove(tmp)


def test_nh_run_bot_live_loop_sell_path():
    """DRY_RUN=False(모의서버 대체) 전체 루프 - 익절 매도가 실제 체결가로 손익에 반영되는지"""
    import tempfile
    import json as _json
    reset_nh(dry_run=False)
    old_state, old_save, old_scan, old_market = nh.STATE_FILE, nh.save_state, nh.scan_leading_stocks, nh.is_market_open
    tmp = os.path.join(tempfile.gettempdir(), f"bot_state_nh_live_test_{os.getpid()}.json")
    if os.path.exists(tmp):
        os.remove(tmp)
    broker = FakeNHBroker(cash=1_000_000, quotes={"P001": (56_000, 56_500)},
                          holdings={"P001": {"qty": 9, "avg_price": 50_000}}, fill="full")
    nh.STATE_FILE = tmp
    nh.call = broker.call
    nh.scan_leading_stocks = lambda limit=25: []
    nh.is_market_open = lambda: True
    # 봇이 이미 9주를 관리 중인 상태로 재시작하는 상황 (기존 보유로 오인해 보호목록에 넣지 않도록)
    with open(tmp, "w", encoding="utf-8") as f:
        _json.dump({"last_day": nh.datetime.now().strftime("%Y-%m-%d"),
                    "mode_tag": nh.current_mode_tag(),
                    "bot_managed_qty": {"P001": 9},
                    "ignored_codes": [], "trailing_state": {}, "daily_trades": [],
                    "pending_orders": {}, "last_order_ts": {}}, f, ensure_ascii=False)
    def _save(day):
        old_save(day)
        # 주문 의도·응답·체결 저장이 새로 늘었으므로 '매도 체결이 반영된 뒤'에만 루프를 끊는다
        if nh.daily_realized_pnl_krw != 0 and not nh.pending_orders:
            raise StopRun()

    nh.save_state = _save
    try:
        nh.run_bot()
    except StopRun:
        pass
    finally:
        nh.STATE_FILE, nh.save_state = old_state, old_save
        nh.scan_leading_stocks, nh.is_market_open = old_scan, old_market
        if os.path.exists(tmp):
            os.remove(tmp)

    assert "/krstock/order/v1/cashSell" in broker.account_calls, "익절 매도 주문이 나가지 않음"
    assert nh.bot_managed_qty.get("P001", 0) == 0, f"매도 후 봇관리 {nh.bot_managed_qty.get('P001')}주 남음"
    _net2 = (56_000 - 50_000) * 9 - (56_000 * 9) * 0.0020 - (50_000 * 9 + 56_000 * 9) * 0.00015
    assert abs(nh.daily_realized_pnl_krw - _net2) < 0.01, f"실현손익 {nh.daily_realized_pnl_krw} (기대 {_net2:.1f})"


# =====================================================================
# ④ 컴파일·민감정보
# =====================================================================
def test_py_compile():
    for name in ("nh_auto_scanner_trader.py", "upbit_auto_scanner_trader.py"):
        py_compile.compile(os.path.join(BASE, name), doraise=True)


def test_no_hardcoded_secrets():
    email_re = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
    phone_re = re.compile(r"\b01\d[-\s]?\d{3,4}[-\s]?\d{4}\b")
    long_digits = re.compile(r"(?<!\d)\d{10,}(?!\d)")
    token_re = re.compile(r"(AKIA[0-9A-Z]{12,}|eyJ[A-Za-z0-9_\-]{10,}|-----BEGIN)")
    problems = []
    for name in ("nh_auto_scanner_trader.py", "upbit_auto_scanner_trader.py"):
        path = os.path.join(BASE, name)
        with open(path, "r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if email_re.search(line):
                    problems.append(f"{name}:{lineno} 이메일")
                if phone_re.search(line):
                    problems.append(f"{name}:{lineno} 전화번호")
                if long_digits.search(line):
                    problems.append(f"{name}:{lineno} 10자리 이상 숫자(계좌/키 의심)")
                if token_re.search(line):
                    problems.append(f"{name}:{lineno} 토큰/키 의심 문자열")
    assert not problems, "민감정보 하드코딩 의심: " + ", ".join(problems)


if __name__ == "__main__":
    tests = [
        ("① NH 다중 후보 순회 - 전량체결 시 한도 준수", test_nh_max_holdings_full_fill),
        ("① NH 다중 후보 순회 - 전부 미체결이어도 한도 준수", test_nh_max_holdings_unfilled_orders),
        ("① NH DRY_RUN 다중 후보 순회 - 한도 준수", test_nh_max_holdings_dry_run),
        ("① NH 기존 보유 1종목 + 추가 1건까지만", test_nh_max_holdings_existing_holdings),
        ("② NH 체결 0주 → 보유·손익 갱신 안 함", test_nh_zero_fill_not_applied),
        ("② NH 부분체결 → 체결분만 반영", test_nh_partial_buy_applied_only_filled),
        ("② NH 매도 부분체결 → 체결분 손익만 반영", test_nh_partial_sell_realized_only_filled),
        ("② NH 사후 체결 → 다음 순회에서 반영", test_nh_reconcile_later_fill),
        ("② NH 재시작 미체결 → 한도 반영", test_nh_restart_pending_blocks_slots),
        ("② NH 계좌 미체결 동기화", test_nh_balance_sync_on_restart),
        ("③ NH DRY_RUN - 계좌조회·주문·메일 차단", test_nh_dry_run_no_account_no_mail),
        ("③ NH DRY_RUN=False - 계좌 조회·주문 정상 동작", test_nh_live_mode_still_uses_account),
        ("① 업비트 다중 후보 순회 - 한도 준수", test_up_max_holdings_full_fill),
        ("① 업비트 미체결이어도 한도 준수", test_up_max_holdings_unfilled),
        ("② 업비트 체결 0 → 보유·손익 갱신 안 함", test_up_zero_fill_not_applied),
        ("② 업비트 부분체결 → 체결분만 반영", test_up_partial_fill_applied_only_filled),
        ("② 업비트 매도 부분체결 → 체결분 손익만 반영", test_up_partial_sell_realized_only_filled),
        ("③ 업비트 DRY_RUN - 잔고조회·주문·메일 차단", test_up_dry_run_blocks_account_and_mail),
        ("② 업비트 재시작 미체결 → 한도 반영", test_up_restart_pending_blocks_slots),
        ("④ NH 주문 타임아웃 → uncertain 잠금·중복주문 차단", test_nh_timeout_leaves_uncertain_lock),
        ("④ 업비트 주문 타임아웃 → uncertain 잠금·중복주문 차단", test_up_timeout_leaves_uncertain_lock),
        ("④ NH 불명 응답(성공코드·주문번호 없음) → 잠금 유지", test_nh_ambiguous_response_keeps_lock),
        ("④ 업비트 불명 응답(uuid 없음) → 잠금 유지", test_up_ambiguous_response_keeps_lock),
        ("④ NH save_state 실패 → 주문 직전 중단(fail-closed)", test_nh_save_state_failure_blocks_order),
        ("④ 업비트 save_state 실패 → 주문 직전 중단(fail-closed)", test_up_save_state_failure_blocks_order),
        ("④ NH 응답 직후 저장 실패 → 디스크 submitting 유지·재시작 잠금", test_nh_save_failure_after_response_keeps_on_disk_lock),
        ("④ NH 저장 실패 시 전체 루프 안전 정지(주문 없음)", test_nh_run_bot_stops_when_state_save_fails),
        ("④ NH 재시작 시 submitting/uncertain 잠금 유지", test_nh_restart_preserves_locked_orders),
        ("④ 업비트 재시작 시 submitting/uncertain 잠금 유지", test_up_restart_preserves_locked_orders),
        ("④ NH uncertain → 계좌 미체결과 대사해 주문번호 채택", test_nh_uncertain_adopts_order_from_account),
        ("④ NH uncertain → 계좌 부재만으로 잠금 해제 안 함", test_nh_uncertain_not_released_by_absence),
        ("④ NH 명시적 거절 → 잠금 해제", test_nh_explicit_rejection_releases_lock),
        ("④ 업비트 명시적 거절 → 잠금 해제", test_up_explicit_rejection_releases_lock),
        ("⑤ NH 봇 전체 루프(DRY_RUN) 정상 동작", test_nh_run_bot_dry_run_integration),
        ("⑤ 업비트 봇 전체 루프(DRY_RUN) 정상 동작", test_up_run_bot_dry_run_integration),
        ("⑤ NH 봇 전체 루프 - 익절 매도·손익 반영", test_nh_run_bot_live_loop_sell_path),
        ("④ py_compile 통과", test_py_compile),
        ("④ 민감정보 하드코딩 0건", test_no_hardcoded_secrets),
    ]
    for name, fn in tests:
        check(name, fn)

    print("\n" + "=" * 60)
    print(f"총 {len(tests)}건 | PASS {len(PASSED)} | FAIL {len(FAILED)}")
    if FAILED:
        for name, reason in FAILED:
            print(f"  FAIL {name}: {reason}")
        sys.exit(1)
    print("RESULT: PASS (전체 통과)")
