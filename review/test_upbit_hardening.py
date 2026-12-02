"""
업비트 봇 '실전 전 보완' 검증 테스트 (실계좌·실제 주문·네트워크 없이 전부 모의)

검증 항목
  구) 셋톡 키링 지적 3건
  1) 지연/부분 손절 체결 시 daily_stop_losses 누락 방지 → 첫 확인 체결에서만 정확히 1회 집계
  2) 불확실 주문(uncertain) 오매칭 방지 → identifier 최우선, 폴백은 '정확히 1건'일 때만 채택
  3) 주문번호 없는 uncertain 영구 잠금 → identifier·완료/취소 이력 재확인 + 매 순회 [수동대사필요] 경고
     (잠금은 임의 해제하지 않음 = 중복 주문 방지)
  신) 셋톡 큐(id 147) 지적 4건
  1) identifier 실제 전송·조회: build_order_params/place_market_order/upbit_api_call로 POST /v1/orders에
     identifier를 싣고, GET /v1/order?identifier=로 조회·채택(reconcile 포함)이 동작하는지
  2) LIVE/DRY_RUN 상태 파일 분리: 모드별 파일 저장, 모드 전환이 실전 미결 잠금을 초기화하지 않는지
  3) 상태 파일 손상 시 fail-closed(StateLoadError·비던어쓰기) + 지연 체결 시 daily_buys 1회·half_sold=True 갱신

실행: python3 test_upbit_hardening.py
"""
import inspect
import io
import json
import os
import pathlib
import sys
import tempfile
import time
import types
import py_compile
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

# ---------------- 외부 패키지 스텁 (네트워크·계좌 접근 없이 import) ----------------
_requests = types.ModuleType("requests")


def _no_http(*a, **k):
    raise RuntimeError("테스트에서는 실제 HTTP를 쓰지 않습니다")


_requests.get = _no_http
_requests.post = _no_http
_requests.delete = _no_http
sys.modules["requests"] = _requests

_dotenv = types.ModuleType("dotenv")
_dotenv.load_dotenv = lambda *a, **k: None
sys.modules["dotenv"] = _dotenv

_pyupbit = types.ModuleType("pyupbit")


class _StubUpbit:
    def __init__(self, *a, **k):
        pass


_pyupbit.Upbit = _StubUpbit
_pyupbit.get_current_price = lambda *a, **k: None
_pyupbit.get_ohlcv = lambda *a, **k: None
sys.modules["pyupbit"] = _pyupbit

import upbit_auto_scanner_trader as up  # noqa: E402

# 다른 테스트가 monkeypatch하는 계산 함수의 원본 참조(테스트 간 오염 방지용)
_ORIGINAL_CALC_RSI = up.calc_wilder_rsi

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


# ---------------- 모의 업비트 ----------------
def iso(ts):
    return datetime.fromtimestamp(ts, up.KST).isoformat()


class FakeUpbit:
    """업비트 REST 응답을 흉내내는 모의 객체 (주문/조회만, 실제 호출 없음)"""

    def __init__(self, cash=1_000_000.0, balances=None, price=1_000.0):
        self.cash = float(cash)
        self.balances = {k: list(v) for k, v in (balances or {}).items()}   # currency -> [qty, avg]
        self.price = float(price)
        self.orders = {}            # uuid -> order dict
        self.seq = 0
        self.account_calls = []
        self.buy_behavior = "full"      # full | none | partial
        self.sell_behavior = "full"     # full | none | partial
        self.order_error = None
        self.ambiguous = False
        self.reject = False
        self.next_created_at = None     # 새 주문의 created_at(epoch) 강제 지정
        self.order_by_identifier = {}   # identifier -> order dict (identifier 조회 지원 흉내)
        self.sent_identifiers = []      # 실제 주문 요청에 실린 identifier 기록
        self.cancel_behavior = "ok"     # ok | fail  (fail = 취소가 무시되어 주문이 살아있는 상황)

    # --- 계좌 ---
    def get_balances(self):
        self.account_calls.append("get_balances")
        rows = [{"currency": "KRW", "balance": str(self.cash), "locked": "0", "avg_buy_price": "0"}]
        for cur, (qty, avg) in self.balances.items():
            rows.append({"currency": cur, "balance": str(qty), "locked": "0", "avg_buy_price": str(avg)})
        return rows

    def get_balance(self, cur="KRW"):
        self.account_calls.append(f"get_balance:{cur}")
        return str(self.cash) if cur == "KRW" else str(self.balances.get(cur, [0, 0])[0])

    # --- 주문 생성 ---
    def _mk(self, ticker, side, vol, identifier=None):
        self.seq += 1
        uuid = f"u{self.seq}"
        created = self.next_created_at if self.next_created_at is not None else time.time()
        o = {"uuid": uuid, "market": ticker, "side": side, "state": "wait", "price": "0",
             "volume": str(vol), "executed_volume": "0", "remaining_volume": str(vol),
             "created_at": iso(created), "trades": []}
        if identifier:
            o["identifier"] = identifier
            self.order_by_identifier[identifier] = o
        self.orders[uuid] = o
        return o

    def _fill(self, o, qty):
        qty = float(qty)
        o["executed_volume"] = str(qty)
        o["remaining_volume"] = str(max(0.0, float(o["volume"]) - qty))
        o["state"] = "done" if float(o["remaining_volume"]) <= 0 else "wait"
        o["trades"] = [{"price": str(self.price), "volume": str(qty)}]

    def buy_market_order(self, ticker, krw, identifier=None):
        self.account_calls.append(("buy", ticker, krw, identifier))
        if identifier:
            self.sent_identifiers.append(identifier)
        if self.order_error is not None:
            raise self.order_error
        if self.reject:
            return {"error": {"name": "insufficient_funds", "message": "주문가능 금액 부족"}}
        if self.ambiguous:
            return {}
        vol = float(krw) / self.price
        o = self._mk(ticker, "bid", vol, identifier=identifier)
        if self.buy_behavior in ("full", "partial"):
            done = vol if self.buy_behavior == "full" else vol / 2
            self._fill(o, done)
            self.balances[ticker.split("-")[1]] = [done, self.price]
            self.cash -= float(krw) * (done / vol)
        return {"uuid": o["uuid"], "market": ticker, "side": "bid"}

    def sell_market_order(self, ticker, qty, identifier=None):
        self.account_calls.append(("sell", ticker, qty, identifier))
        if identifier:
            self.sent_identifiers.append(identifier)
        if self.order_error is not None:
            raise self.order_error
        if self.reject:
            return {"error": {"name": "insufficient_funds", "message": "주문가능 수량 부족"}}
        if self.ambiguous:
            return {}
        o = self._mk(ticker, "ask", qty, identifier=identifier)
        if self.sell_behavior in ("full", "partial"):
            done = float(qty) if self.sell_behavior == "full" else float(qty) / 2
            self._fill(o, done)
            self.cash += done * self.price
        return {"uuid": o["uuid"], "market": ticker, "side": "ask"}

    # --- 취소 ---
    def cancel_order(self, uuid):
        self.account_calls.append(("cancel", uuid))
        if self.cancel_behavior == "fail":
            return {"error": {"name": "order_not_found", "message": "취소 실패(테스트)"}}
        o = self.orders.get(uuid)
        if not isinstance(o, dict):
            return {"error": {"name": "order_not_found", "message": "없는 주문"}}
        o["state"] = "cancel"
        o["remaining_volume"] = "0"
        return {"uuid": uuid, "state": "cancel"}

    # --- 조회 ---
    def get_order(self, uuid=None, state=None, market=None, identifier=None):
        self.account_calls.append(("get_order", uuid, state, market, identifier))
        if identifier is not None:
            return self.order_by_identifier.get(identifier, {})
        if uuid:
            return self.orders.get(uuid, {})
        rows = list(self.orders.values())
        if state:
            rows = [r for r in rows if r["state"] == state]
        if market:
            rows = [r for r in rows if r["market"] == market]
        return rows

    def get_orders(self, state=None, market=None, limit=100, identifiers=None, **kwargs):
        self.account_calls.append(("get_orders", state, market, identifiers))
        if identifiers:
            return [o for i in identifiers for o in [self.order_by_identifier.get(i)] if o]
        rows = list(self.orders.values())
        if state:
            rows = [r for r in rows if r["state"] == state]
        if market:
            rows = [r for r in rows if r["market"] == market]
        return rows[:limit]

    # --- 테스트 조작 ---
    def add_order(self, ticker, side, vol, state="wait", created_at=None, filled=0.0, identifier=None):
        self.seq += 1
        uuid = f"x{self.seq}"
        created = created_at if created_at is not None else time.time()
        remain = max(0.0, float(vol) - float(filled))
        o = {"uuid": uuid, "market": ticker, "side": side, "state": state, "price": "0",
             "volume": str(vol), "executed_volume": str(filled), "remaining_volume": str(remain),
             "created_at": iso(created), "trades": ([{"price": str(self.price), "volume": str(filled)}]
                                                    if filled > 0 else [])}
        if identifier:
            o["identifier"] = identifier
            self.order_by_identifier[identifier] = o
        self.orders[uuid] = o
        return o

    def fill_order(self, uuid, qty=None):
        o = self.orders[uuid]
        self._fill(o, qty if qty is not None else float(o["volume"]))


class FakeClose(list):
    @property
    def iloc(self):
        return self

    def __getitem__(self, key):
        val = list.__getitem__(self, key)
        return FakeClose(val) if isinstance(key, slice) else val

    # 판다스 Series처럼 구간 슬라이스에서 바로 집계할 수 있게 한다(확정봉[-2] 계산용)
    def max(self):
        return max(list(self)) if len(self) else 0.0

    def mean(self):
        return (sum(list(self)) / float(len(self))) if len(self) else 0.0

    # 1시간봉 20EMA·변동폭 계산 테스트용 pandas Series 흉내(2026-12-01)
    def ewm(self, span=20, adjust=False):
        return _Ewm(self, span)

    def replace(self, old, new):
        return FakeClose([new if v == old else v for v in list(self)])

    def __sub__(self, other):
        return FakeClose([a - b for a, b in zip(list(self), list(other))])

    def __truediv__(self, other):
        out = []
        for a, b in zip(list(self), list(other)):
            try:
                out.append(float(a) / float(b))
            except ZeroDivisionError:
                out.append(float("nan"))
        return FakeClose(out)


class _Ewm:
    """pandas `Series.ewm(...).mean()`처럼 'EMA 시리즈'를 돌려주는 테스트 스텁."""

    def __init__(self, values, span):
        alpha = 2.0 / (float(span) + 1.0)
        prev = None
        self._out = []
        for v in list(values):
            prev = float(v) if prev is None else prev + alpha * (float(v) - prev)
            self._out.append(prev)

    def mean(self):
        return FakeClose(self._out)


class FakeDF:
    def __init__(self, price):
        self._s = FakeClose([price] * 60)

    def __len__(self):
        return 60

    def __getitem__(self, key):
        return self._s


TMP_STATE = os.path.join(tempfile.gettempdir(), f"bot_state_upbit_hardening_{os.getpid()}.json")
TMP_LOCK_DIR = tempfile.mkdtemp(prefix="upbit_lock_")
# 로그도 임시 경로로 격리한다(2026-12-02): 종전에는 reset()이 LOG_DIR을 그대로 두어 테스트가 만든
#  청산·학습 로그가 실운영 logs/upbit_exit_log.jsonl·upbit_learning_log.jsonl에 직접 쌓였고,
#  그 가짜 티커(KRW-Z·KRW-PF·KRW-OK2·KRW-NP 등)가 봇 집계(summarize_exit_log·최근 승패)를 부풀렸다.
TMP_LOG_DIR = pathlib.Path(tempfile.mkdtemp(prefix="upbit_logs_hardening_"))


def _clean_test_logs():
    for name in ("upbit_exit_log.jsonl", "upbit_learning_log.jsonl"):
        p = TMP_LOG_DIR / name
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass



def reset():
    for p in (TMP_STATE, f"{TMP_STATE}.tmp"):
        if os.path.exists(p):
            os.remove(p)
    _clean_test_logs()
    up.LOG_DIR = TMP_LOG_DIR   # 로그는 임시 경로로 격리 — 실운영 logs/를 건드리지 않는다
    up.STATE_FILE = TMP_STATE
    up.LOCK_FILE = os.path.join(TMP_LOCK_DIR, "upbit_bot.lock")   # 실제 봇 잠금과 간섭 없게 분리
    up.DRY_RUN = False
    up.DRY_RUN_ALLOW_ACCOUNT_READ = False
    up.API_CALL_TRANSPORT = None
    up._CLIENT_OPEN_ORDER_WARNED = False   # 미체결조회 경고 1회 제한 플래그도 테스트 간 초기화
    up.API_THROTTLE = up.ApiThrottle(0.0)   # 테스트에서는 호출 간 최소 간격 대기 없이(실제 sleep 금지)
    up.ORDER_FILL_WAIT_SEC = 0.0
    up.ORDER_FILL_RETRY_INTERVAL_SEC = 0.0
    up.ORDER_FILL_RETRIES = 2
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
    up.consecutive_price_failures = 0
    up.ignored_tickers.clear()
    up.stop_loss_cooldown.clear()   # 앞선 테스트의 24시간 쿨다운이 다음 테스트 후보를 건너뛰지 않게
    up.profit_exit_ts.clear()       # 익절 30분 재진입 잠금도 테스트 간 초기화
    up.pnl_unresolved_block_buys = False   # 손익 미반영 매수 보류 플래그도 초기화(부이 #433)
    up.pnl_unresolved_tickers.clear()
    up.dust_tickers.clear()
    # 부이 #310: 잔고 응답 방어·매수 추적 보존 상태도 테스트 간에 새로 시작한다
    up.parked_buy_orders.clear()
    up.BALANCE_PARSE_ERROR_TICKERS.clear()
    up.BALANCE_SEEN_TICKERS.clear()
    up.BALANCE_MISSING_STREAK.clear()
    up.BALANCE_SNAPSHOT_OK = False
    # 개선 1~3순위: 트랙별 성과·BTC 쿨다운도 테스트마다 초기화
    up.recent_outcomes.clear()
    up.recent_outcomes_a.clear()
    up.recent_outcomes_b.clear()
    up.btc_cooldown_until = 0.0


def quotes(prices):
    _pyupbit.get_current_price = lambda t: prices.get(t)
    _pyupbit.get_ohlcv = lambda ticker, interval="minute15", count=60: FakeDF(prices.get(ticker, 1.0))
    up.calc_wilder_rsi = lambda series, period=14: 20.0


def read_state():
    with open(up.STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def capture_stdout(fn):
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        fn()
    finally:
        sys.stdout = old
    return buf.getvalue()


# =====================================================================
# ① 지연·부분 손절 체결 카운트 (주문 1건당 1회)
# =====================================================================
def test_stop_loss_immediate_fill_counted_once():
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    fake.sell_behavior = "full"
    up.upbit = fake
    quotes({"KRW-Z": 900.0})
    up.bot_managed_qty["KRW-Z"] = 100.0
    up.monitor_positions({"KRW-Z": {"qty": 100.0, "avg_price": 1000.0}})
    assert up.daily_stop_losses == 1, f"즉시 체결 손절 집계 {up.daily_stop_losses}회 (기대 1회)"
    assert not up.pending_orders, f"전량 체결인데 pending 남음: {up.pending_orders}"


def test_stop_loss_delayed_fill_counted_once():
    """손절 주문이 미체결로 남았다가 나중에 체결돼도 카운터가 정확히 1회 오른다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    fake.sell_behavior = "none"
    up.upbit = fake
    quotes({"KRW-Z": 900.0})
    up.bot_managed_qty["KRW-Z"] = 100.0
    up.monitor_positions({"KRW-Z": {"qty": 100.0, "avg_price": 1000.0}})
    assert up.daily_stop_losses == 0, "미체결인데 손절로 집계됨"
    info = up.pending_orders["KRW-Z"]
    assert info["is_stop_loss"] is True and info["stop_loss_counted"] is False, f"손절 플래그 미기록: {info}"
    on_disk = read_state()["pending_orders"]["KRW-Z"]
    assert on_disk["is_stop_loss"] is True and on_disk["stop_loss_counted"] is False, \
        f"상태 파일에 손절 플래그 없음: {on_disk}"

    fake.fill_order(info["order_no"], 100.0)          # 뒤늦게 전량 체결
    up.reconcile_pending_orders({"KRW-Z": {"qty": 100.0, "avg_price": 1000.0}})
    assert up.daily_stop_losses == 1, f"지연 체결 손절 집계 {up.daily_stop_losses}회 (기대 1회)"
    assert not up.pending_orders, "지연 체결 후 pending이 남음"

    up.reconcile_pending_orders({})                    # 추가 호출에도 중복 집계 금지
    assert up.daily_stop_losses == 1, f"중복 집계 발생: {up.daily_stop_losses}회"
    assert any("[손절집계]" in t for t in up.daily_trades), "손절 집계 로그 없음"


def test_stop_loss_partial_then_rest_counted_once():
    reset()
    fake = FakeUpbit(cash=0.0, balances={"P": [100.0, 1000.0]}, price=900.0)
    fake.sell_behavior = "partial"                     # 절반만 체결
    up.upbit = fake
    quotes({"KRW-P": 900.0})
    up.bot_managed_qty["KRW-P"] = 100.0
    up.monitor_positions({"KRW-P": {"qty": 100.0, "avg_price": 1000.0}})
    assert up.daily_stop_losses == 1, f"부분 체결 첫 손절 집계 {up.daily_stop_losses}회"
    info = up.pending_orders["KRW-P"]
    assert info["stop_loss_counted"] is True and info["remaining_qty"] > 0

    fake.fill_order(info["order_no"], 100.0)           # 잔량까지 체결
    up.reconcile_pending_orders({"KRW-P": {"qty": 100.0, "avg_price": 1000.0}})
    assert up.daily_stop_losses == 1, f"잔량 체결에서 중복 집계: {up.daily_stop_losses}회"


def test_stop_loss_state_restored_after_restart():
    """재시작 복원한 손절 주문도 집계되고, 이미 집계된 건은 다시 세지 않는다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"R": [10.0, 1000.0]}, price=900.0)
    up.upbit = fake
    o = fake.add_order("KRW-R", "ask", 10.0, state="wait", filled=0.0)
    up.restore_pending_orders({
        "KRW-R": {"side": "sell", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
                  "ts": time.time(), "order_no": o["uuid"], "price_ref": 900.0,
                  "avg_price": 1000.0, "before_qty": 10.0, "reason": "손절 -10.00%",
                  "status": "accepted"},
    })
    assert up.pending_orders["KRW-R"]["is_stop_loss"] is True, "재시작 복원 시 손절 플래그 유실(구버전 상태파일 호환 실패)"
    fake.fill_order(o["uuid"], 10.0)
    up.reconcile_pending_orders({"KRW-R": {"qty": 10.0, "avg_price": 1000.0}})
    assert up.daily_stop_losses == 1, f"재시작 후 지연 손절 집계 {up.daily_stop_losses}회 (기대 1회)"

    reset()
    up.upbit = fake
    o2 = fake.add_order("KRW-S", "ask", 10.0, state="done", filled=10.0)
    up.restore_pending_orders({
        "KRW-S": {"side": "sell", "qty": 10.0, "remaining_qty": 5.0, "filled_qty": 5.0,
                  "ts": time.time(), "order_no": o2["uuid"], "price_ref": 900.0,
                  "avg_price": 1000.0, "before_qty": 10.0, "reason": "손절 -10.00%",
                  "status": "accepted", "is_stop_loss": True, "stop_loss_counted": True},
    })
    up.reconcile_pending_orders({"KRW-S": {"qty": 10.0, "avg_price": 1000.0}})
    assert up.daily_stop_losses == 0, f"이미 집계된 손절을 재집계: {up.daily_stop_losses}회"


def test_stop_loss_count_blocks_new_buys():
    """지연 체결로 늘어난 손절 횟수가 당일 신규 매수 중단(서킷브레이커)에 반영된다"""
    reset()
    fake = FakeUpbit(cash=1_000_000.0, price=1_000.0)
    up.upbit = fake
    quotes({"KRW-A": 1_000.0})
    up.daily_stop_losses = up.MAX_DAILY_STOP_LOSSES
    bought = up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-A"])
    assert bought == 0 and fake.account_calls == [], f"손절 한도 도달인데 매수 시도: {fake.account_calls}"


# =====================================================================
# ② 불확실 주문 오매칭 방지
# =====================================================================
def _uncertain_info(intent_ts, qty=10.0, intent_id="SUB-BUY-KRW-X-1"):
    return {"side": "buy", "qty": qty, "remaining_qty": qty, "filled_qty": 0.0,
            "ts": intent_ts, "order_no": "", "price_ref": 1000.0, "avg_price": 0.0,
            "before_qty": None, "reason": "테스트", "status": "uncertain",
            "intent_id": intent_id}


def test_uncertain_two_candidates_not_adopted():
    """같은 코인·방향·수량 후보가 2건이면(수동 주문 혼동 위험) 채택하지 않고 잠금 유지"""
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    intent_ts = time.time() - 60
    fake.add_order("KRW-X", "bid", 10.0, state="wait", created_at=intent_ts + 3)
    fake.add_order("KRW-X", "bid", 10.0, state="wait", created_at=intent_ts + 4)
    info = _uncertain_info(intent_ts)
    adopted = up.adopt_open_order_for_uncertain("KRW-X", info)
    assert adopted is False, "후보 2건인데 채택됨(오매칭)"
    assert info["order_no"] == "" and info["status"] == "uncertain", f"잠금이 풀림: {info}"


def test_uncertain_zero_candidates_not_adopted():
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    info = _uncertain_info(time.time() - 60)
    assert up.adopt_open_order_for_uncertain("KRW-X", info) is False
    assert info["status"] == "uncertain" and info["order_no"] == ""


def test_uncertain_single_candidate_adopted():
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    intent_ts = time.time() - 60
    o = fake.add_order("KRW-X", "bid", 10.0, state="wait", created_at=intent_ts + 3)
    info = _uncertain_info(intent_ts)
    assert up.adopt_open_order_for_uncertain("KRW-X", info) is True, "후보 1건인데 채택 실패"
    assert info["order_no"] == o["uuid"] and info["status"] == "accepted", f"채택 정보 오류: {info}"


def test_uncertain_candidate_created_before_intent_rejected():
    """주문 의도 시각보다 먼저 만들어진 주문(사용자 기존 주문)은 내 주문이 아니다"""
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    intent_ts = time.time() - 60
    fake.add_order("KRW-X", "bid", 10.0, state="wait", created_at=intent_ts - 600)
    info = _uncertain_info(intent_ts)
    assert up.adopt_open_order_for_uncertain("KRW-X", info) is False, "의도 시각 이전 주문을 채택함"
    assert info["status"] == "uncertain"


def test_uncertain_candidate_without_created_at_rejected():
    """생성시각을 확인할 수 없는 후보는 '내 주문'이라 단정하지 않는다"""
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    o = fake.add_order("KRW-X", "bid", 10.0, state="wait")
    o["created_at"] = ""
    info = _uncertain_info(time.time() - 60)
    assert up.adopt_open_order_for_uncertain("KRW-X", info) is False, "시각 미상 후보를 채택함"


def test_uncertain_identifier_match_wins():
    """identifier(고유 intent_id)가 일치하면 생성시각·후보 수와 무관하게 최우선 채택"""
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    intent_id = "SUB-BUY-KRW-X-777"
    intent_ts = time.time() - 60
    o = fake.add_order("KRW-X", "bid", 10.0, state="wait", created_at=intent_ts - 600, identifier=intent_id)
    fake.add_order("KRW-X", "bid", 10.0, state="wait", created_at=intent_ts + 1)   # 경쟁 후보(2건 상황)
    info = _uncertain_info(intent_ts, intent_id=intent_id)
    assert up.adopt_open_order_for_uncertain("KRW-X", info) is True, "identifier 일치 주문 채택 실패"
    assert info["order_no"] == o["uuid"], f"엉뚱한 주문 채택: {info['order_no']} != {o['uuid']}"


def test_reconcile_keeps_lock_with_two_candidates():
    """reconcile 경로에서도 후보 2건이면 잠금 유지 + 재주문 금지"""
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    intent_ts = time.time() - 30
    fake.add_order("KRW-X", "bid", 10.0, state="wait", created_at=intent_ts + 1)
    fake.add_order("KRW-X", "bid", 10.0, state="wait", created_at=intent_ts + 2)
    up.pending_orders["KRW-X"] = _uncertain_info(intent_ts)
    up.reconcile_pending_orders({"KRW-X": {"qty": 10.0, "avg_price": 1000.0}})
    info = up.pending_orders.get("KRW-X")
    assert info and info["status"] == "uncertain" and info["order_no"] == "", f"잠금 해제됨: {info}"
    assert up.is_order_pending("KRW-X"), "잠금 주문이 재주문 차단을 못 함"
    assert up.count_open_positions({}) >= 1, "잠금 주문이 한도 슬롯을 잃음"


def test_uncertain_without_order_no_ignores_balance_change():
    """주문번호 없는 uncertain은 잔고 증가만으로 '내 체결'이라 단정하지 않는다(수동 매수 오매칭 방지)"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"X": [10.0, 1000.0]}, price=1000.0)
    up.upbit = fake
    up.pending_orders["KRW-X"] = _uncertain_info(time.time() - 30)
    up.reconcile_pending_orders({})
    assert float(up.bot_managed_qty.get("KRW-X", 0) or 0) == 0.0, \
        f"주문번호 없는 uncertain인데 잔고 변화로 체결 반영: {up.bot_managed_qty}"
    assert up.pending_orders["KRW-X"]["status"] == "uncertain"


# =====================================================================
# ③ 주문번호 없는 uncertain 영구 잠금 → 수동 대사 경고
# =====================================================================
def test_uncertain_stale_warns_manual_reconcile_every_loop():
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    up.pending_orders["KRW-W"] = _uncertain_info(time.time() - up.PENDING_STALE_SEC - 300, qty=5.0)
    out = capture_stdout(lambda: (up.reconcile_pending_orders({}), up.reconcile_pending_orders({})))
    assert out.count("[수동대사필요]") == 2, f"매 순회 [수동대사필요] 경고 {out.count('[수동대사필요]')}회 (기대 2회)"
    info = up.pending_orders.get("KRW-W")
    assert info and info["status"] == "uncertain" and info["order_no"] == "", f"잠금이 임의 해제됨: {info}"
    assert up.is_order_pending("KRW-W") and up.count_open_positions({}) == 1, "잠금 슬롯 유지 실패"
    assert "완료/취소" in out, "완료/취소 이력 확인 안내가 경고에 없음"
    assert any("[수동대사필요]" in t for t in up.daily_trades), "일일정산 로그에 수동대사 항목이 없음"
    on_disk = read_state()["pending_orders"]["KRW-W"]
    assert on_disk["manual_reconcile_warned"] is True, "경고 1회 표시 플래그가 저장되지 않음"


def test_uncertain_short_age_no_manual_warning_yet():
    """아직 PENDING_STALE_SEC이 지나지 않았으면 수동 대사 경고는 나오지 않는다(미체결 추적 단계)"""
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    up.pending_orders["KRW-N"] = _uncertain_info(time.time() - 10, qty=5.0)
    out = capture_stdout(lambda: up.reconcile_pending_orders({}))
    assert "[수동대사필요]" not in out, "아직 stale이 아닌데 수동 대사 경고가 나옴"
    assert "잠금유지" in out, "불확실 잠금 유지 로그가 없음"


def test_uncertain_closed_history_candidate_reported_not_adopted():
    """완료/취소 이력에 후보 1건만 보여도 식별자 불일치면 채택하지 않고 안내만 한다"""
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    intent_ts = time.time() - up.PENDING_STALE_SEC - 120
    o = fake.add_order("KRW-H", "ask", 10.0, state="cancel", created_at=intent_ts + 2)
    up.pending_orders["KRW-H"] = {"side": "sell", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
                                 "ts": intent_ts, "order_no": "", "price_ref": 1000.0, "avg_price": 1000.0,
                                 "before_qty": 10.0, "reason": "손절 -10.00%", "status": "uncertain",
                                 "intent_id": "SUB-SELL-KRW-H-42"}
    out = capture_stdout(lambda: up.reconcile_pending_orders({}))
    info = up.pending_orders.get("KRW-H")
    assert info and info["status"] == "uncertain" and info["order_no"] == "", f"이력 후보를 자동 채택함: {info}"
    assert o["uuid"][:8] in out, "이력 후보 uuid가 경고에 안내되지 않음"
    assert "[수동대사필요]" in out


def test_uncertain_identifier_found_in_history_is_adopted():
    """identifier로 완료/취소 이력에서 정확히 찾으면 uuid를 채택해 정상 대사로 넘긴다"""
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    intent_id = "SUB-SELL-KRW-I-9"
    intent_ts = time.time() - up.PENDING_STALE_SEC - 60
    o = fake.add_order("KRW-I", "ask", 10.0, state="cancel", created_at=intent_ts + 1, identifier=intent_id)
    up.pending_orders["KRW-I"] = {"side": "sell", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
                                 "ts": intent_ts, "order_no": "", "price_ref": 1000.0, "avg_price": 1000.0,
                                 "before_qty": 10.0, "reason": "손절 -10.00%", "status": "uncertain",
                                 "intent_id": intent_id}
    up.reconcile_pending_orders({"KRW-I": {"qty": 10.0, "avg_price": 1000.0}})
    assert "KRW-I" not in up.pending_orders, "취소로 확인된 주문이 pending에 남음"
    assert float(up.bot_managed_qty.get("KRW-I", 0) or 0) == 0.0
    assert up.daily_stop_losses == 0, "체결 없는 취소인데 손절로 집계됨"
    assert o["uuid"] not in [r.get("order_no") for r in up.pending_orders.values()]


# =====================================================================
# ④ 봇 전체 순회 경로 확인 (DRY_RUN=False, 모의 업비트)
# =====================================================================
class StopRun(BaseException):
    """순회 1바퀴만 돌리고 빠져나오기 위한 신호(봇의 except Exception에는 안 걸림)"""


def test_run_bot_live_loop_warns_stale_uncertain():
    """봇 전체 순회에서도 주문번호 없는 stale uncertain이 [수동대사필요]로 매번 경고되고 잠금이 유지된다"""
    import contextlib
    reset()
    fake = FakeUpbit(cash=1_000_000.0, price=1_000.0)
    up.upbit = fake
    stale_ts = time.time() - up.PENDING_STALE_SEC - 200
    with open(up.STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_day": datetime.now().strftime("%Y-%m-%d"),
                   "mode_tag": "LIVE",
                   "pending_orders": {"KRW-W": {
                       "side": "buy", "qty": 5.0, "remaining_qty": 5.0, "filled_qty": 0.0,
                       "ts": stale_ts, "order_no": "", "price_ref": 1000.0, "avg_price": 0.0,
                       "before_qty": None, "reason": "RSI 20.00", "status": "uncertain",
                       "intent_id": "SUB-BUY-KRW-W-1"}},
                   "bot_managed_qty": {}, "ignored_tickers": [], "trailing_state": {},
                   "daily_trades": [], "daily_buys": 0, "daily_stop_losses": 0,
                   "daily_realized_pnl_krw": 0.0}, f, ensure_ascii=False)
    _pyupbit.get_current_price = lambda t: 1_000.0
    _pyupbit.get_ohlcv = lambda ticker, interval="minute15", count=60: FakeDF(1_000.0)
    up.calc_wilder_rsi = lambda series, period=14: 80.0     # 신규 매수 안 되게
    old_top = up.get_top_krw_tickers
    up.get_top_krw_tickers = lambda top_n=10: []
    buf = io.StringIO()
    old_save = up.save_state

    def _save(day):
        old_save(day)
        if "[수동대사필요]" in buf.getvalue():
            raise StopRun()

    up.save_state = _save
    try:
        with contextlib.redirect_stdout(buf):
            up.run_bot()
    except StopRun:
        pass
    finally:
        up.save_state = old_save
        up.get_top_krw_tickers = old_top
    out = buf.getvalue()
    assert "[수동대사필요]" in out, "봇 순회에서 수동 대사 경고가 출력되지 않음"
    info = up.pending_orders.get("KRW-W")
    assert info and info["status"] == "uncertain", f"순회 중 잠금이 풀림: {info}"
    assert up.is_order_pending("KRW-W"), "순회 후 재주문 차단이 사라짐"
    assert read_state()["pending_orders"]["KRW-W"]["manual_reconcile_warned"] is True


# =====================================================================
# ⑤ 컴파일·민감정보
# =====================================================================
class ModeFiles:
    """LIVE/DRY_RUN 상태 파일 경로를 임시 파일로 바꿔 분리 동작을 검사하는 컨텍스트."""

    def __enter__(self):
        self.live = os.path.join(tempfile.gettempdir(), f"bot_state_live_{os.getpid()}.json")
        self.dry = os.path.join(tempfile.gettempdir(), f"bot_state_dry_{os.getpid()}.json")
        for p in (self.live, self.dry, f"{self.live}.tmp", f"{self.dry}.tmp"):
            if os.path.exists(p):
                os.remove(p)
        self.old = (up.STATE_FILE, up.STATE_FILE_LIVE, up.STATE_FILE_DRY)
        up.STATE_FILE = ""
        up.STATE_FILE_LIVE = self.live
        up.STATE_FILE_DRY = self.dry
        return self

    def __exit__(self, *exc):
        up.STATE_FILE, up.STATE_FILE_LIVE, up.STATE_FILE_DRY = self.old


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# =====================================================================
# ⑥ identifier 실제 전송·조회 (큐 지적 1)
# =====================================================================
def test_order_params_include_identifier():
    p = up.build_order_params("buy", "KRW-BTC", krw=100_000, identifier="SUB-B-BTC-1")
    assert p["market"] == "KRW-BTC" and p["side"] == "bid" and p["ord_type"] == "price"
    assert p["price"] == "100000" and p["identifier"] == "SUB-B-BTC-1", f"매수 파라미터 오류: {p}"
    s = up.build_order_params("sell", "KRW-ETH", qty=0.123456789, identifier="SUB-S-ETH-2")
    assert s["side"] == "ask" and s["ord_type"] == "market" and s["identifier"] == "SUB-S-ETH-2"
    assert s["volume"] == "0.12345678", f"매도 수량 문자열(보유량 초과 금지·내림) 오류: {s['volume']}"
    assert up.format_qty(50.0) == "50" and up.format_qty(0.000000001) == "0", "수량 문자열 변환 오류"
    assert "price" not in s, "시장가 매도에 price가 들어감"


def test_intent_id_is_unique_and_short():
    ids = {up.make_intent_id("buy", "KRW-BTC") for _ in range(50)}
    assert len(ids) == 50, "identifier(intent_id)가 중복 생성됨"
    for i in ids:
        assert len(i) <= 36, f"identifier가 36자를 넘음: {i} ({len(i)}자)"
        assert i.startswith("SUB-B-") and i.replace("-", "").isalnum(), f"identifier 형식 오류: {i}"
    assert up.make_intent_id("sell", "KRW-ETH").startswith("SUB-S-")


def test_buy_and_sell_requests_carry_identifier():
    """execute_buy/execute_sell이 실제 주문 요청에 identifier를 실어 보낸다"""
    reset()
    fake = FakeUpbit(cash=1_000_000.0, balances={"Z": [100.0, 1000.0]}, price=1_000.0)
    up.upbit = fake
    res = up.execute_buy("KRW-B", 100_000, reason="테스트", est_price=1_000.0)
    assert res["accepted"] and res["filled_qty"] > 0, f"매수 실패: {res}"
    assert len(fake.sent_identifiers) == 1, f"주문 요청에 identifier 미전달: {fake.sent_identifiers}"
    buy_id = fake.sent_identifiers[0]
    assert buy_id.startswith("SUB-B-KRW-B-") or buy_id.startswith("SUB-B-B-"), f"identifier 형식 오류: {buy_id}"
    assert buy_id in fake.order_by_identifier, "identifier가 주문에 기록되지 않음"

    up.last_order_ts.clear()
    up.bot_managed_qty["KRW-Z"] = 100.0
    up.trailing_state["KRW-Z"] = {"half_sold": False, "peak_pnl": 0.0}
    res = up.execute_sell("KRW-Z", 50.0, reason="1차익절 +3.00%", avg_price=1000.0,
                          ref_price=1_000.0, before_qty=100.0, is_half_tp=True)
    assert res["accepted"], f"매도 실패: {res}"
    assert len(fake.sent_identifiers) == 2 and fake.sent_identifiers[1].startswith("SUB-S-"), \
        f"매도 요청에 identifier 미전달: {fake.sent_identifiers}"


def test_signed_post_used_when_client_lacks_identifier():
    """pyupbit처럼 identifier를 지원하지 않는 실클라이언트 → 서명 POST /v1/orders에 identifier 포함"""
    reset()
    captured = {}

    class NoIdClient:
        def buy_market_order(self, ticker, krw):
            raise AssertionError("identifier를 못 싣는 클라이언트 메서드가 호출됨")

        def sell_market_order(self, ticker, qty):
            raise AssertionError("identifier를 못 싣는 클라이언트 메서드가 호출됨")

        def get_order(self, uuid=None):
            return {}

    def transport(method, path, params):
        captured.update(method=method, path=path, params=dict(params))
        return {"uuid": "ord-1", "market": "KRW-BTC", "side": "bid", "state": "wait",
                "volume": "0.1", "executed_volume": "0", "remaining_volume": "0.1",
                "created_at": iso(time.time())}

    old_real = up._is_real_upbit_client
    up.upbit = NoIdClient()
    up._is_real_upbit_client = lambda: True
    up.API_CALL_TRANSPORT = transport
    try:
        out = up.execute_buy("KRW-BTC", 100_000, reason="테스트", est_price=1_000.0)
    finally:
        up._is_real_upbit_client = old_real
    assert captured.get("method") == "post" and captured.get("path") == "/v1/orders", \
        f"직접 서명 주문 경로를 쓰지 않음: {captured}"
    params = captured["params"]
    assert params.get("identifier", "").startswith("SUB-B-"), f"identifier 누락: {params}"
    assert params["side"] == "bid" and params["ord_type"] == "price" and params["price"] == "100000"
    assert out["accepted"] and out["order_no"] == "ord-1", f"주문 접수 처리 오류: {out}"


def test_query_order_by_intent_uses_signed_get():
    """클라이언트가 identifier 조회를 지원하지 않아도 GET /v1/order?identifier=로 찾는다"""
    reset()
    seen = {}

    class NoIdClient:
        def get_order(self, uuid=None):
            return {}

    def transport(method, path, params):
        seen.update(method=method, path=path, params=dict(params))
        return {"uuid": "u-9", "market": "KRW-X", "side": "bid", "state": "wait",
                "volume": "10", "executed_volume": "0", "remaining_volume": "10"}

    up.upbit = NoIdClient()
    up.API_CALL_TRANSPORT = transport
    row = up.query_order_by_intent("SUB-B-KRW-X-123")
    assert seen.get("path") == "/v1/order", f"identifier 직접 조회를 쓰지 않음: {seen}"
    assert seen["params"].get("identifier") == "SUB-B-KRW-X-123", f"identifier 미전달: {seen}"
    assert row and row["uuid"] == "u-9", f"identifier 조회 결과 없음: {row}"


def test_uncertain_order_adopted_by_identifier_then_fill_confirmed():
    """reconcile 경로: identifier로 내 주문을 찾아 채택 → 체결 확인까지 동작"""
    reset()
    intent_id = "SUB-B-KRW-Q-777"
    pending = _uncertain_info(time.time() - 30, qty=10.0, intent_id=intent_id)
    up.pending_orders["KRW-Q"] = pending

    class NoIdClient:
        def __init__(self):
            self.order = {"uuid": "u-adopted", "market": "KRW-Q", "side": "bid", "state": "done",
                          "volume": "10", "executed_volume": "10", "remaining_volume": "0",
                          "price": "10000", "created_at": iso(time.time()),
                          "trades": [{"price": "1000", "volume": "10"}]}

        def get_order(self, uuid=None):
            return self.order if uuid == "u-adopted" else {}

        def get_balances(self):
            return []

    def transport(method, path, params):
        if path == "/v1/order" and params.get("identifier") == intent_id:
            return {"uuid": "u-adopted", "market": "KRW-Q", "side": "bid", "state": "wait",
                    "volume": "10", "executed_volume": "0", "remaining_volume": "10",
                    "identifier": intent_id, "created_at": iso(time.time())}
        if path == "/v1/orders/open":
            return []
        return {}

    up.upbit = NoIdClient()
    up.API_CALL_TRANSPORT = transport
    up.reconcile_pending_orders({})
    assert "KRW-Q" not in up.pending_orders, f"체결 확인 후에도 pending이 남음: {up.pending_orders}"
    assert float(up.bot_managed_qty.get("KRW-Q", 0) or 0) == 10.0, \
        f"identifier 채택 후 체결 반영 실패: {up.bot_managed_qty}"
    assert up.daily_buys == 1, f"지연 체결 매수 집계 {up.daily_buys}회 (기대 1회)"


# =====================================================================
# ⑦ LIVE / DRY_RUN 상태 파일 분리 (큐 지적 2)
# =====================================================================
def test_state_path_switches_by_mode():
    reset()
    old = up.STATE_FILE
    up.STATE_FILE = ""
    try:
        up.DRY_RUN = True
        assert up.state_file_path() == up.STATE_FILE_DRY, "DRY_RUN 상태 파일 경로 오류"
        up.DRY_RUN = False
        assert up.state_file_path() == up.STATE_FILE_LIVE, "실전 상태 파일 경로 오류"
        assert up.STATE_FILE_LIVE.endswith("bot_state_upbit.json")
        assert up.STATE_FILE_DRY.endswith("bot_state_upbit_dry.json")
        assert up.STATE_FILE_LIVE != up.STATE_FILE_DRY
    finally:
        up.STATE_FILE = old


def test_state_files_written_separately_per_mode():
    reset()
    with ModeFiles() as mf:
        up.DRY_RUN = True
        up.save_state("2026-11-30")
        assert os.path.exists(mf.dry), "DRY_RUN 상태 파일이 생성되지 않음"
        assert not os.path.exists(mf.live), "DRY_RUN인데 실전 상태 파일이 생성됨"
        assert read_json(mf.dry)["mode_tag"] == "DRY_RUN"

        up.DRY_RUN = False
        up.save_state("2026-11-30")
        assert os.path.exists(mf.live), "실전 상태 파일이 생성되지 않음"
        assert read_json(mf.live)["mode_tag"] == "LIVE"
        assert read_json(mf.dry)["mode_tag"] == "DRY_RUN", "실전 저장이 DRY 파일을 바꿈"


def test_mode_switch_does_not_clear_live_pending_locks():
    """DRY_RUN으로 전환해 실행해도 실전 미결 잠금이 남은 파일은 읽지도 쓰지도 않는다"""
    reset()
    with ModeFiles() as mf:
        lock = {"side": "buy", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
                "ts": time.time(), "order_no": "", "price_ref": 1000.0, "avg_price": 0.0,
                "before_qty": None, "reason": "RSI 20.00", "status": "uncertain",
                "intent_id": "SUB-B-KRW-L-1"}
        write_json(mf.live, {"last_day": datetime.now().strftime("%Y-%m-%d"),
                             "mode_tag": "LIVE", "pending_orders": {"KRW-L": lock},
                             "bot_managed_qty": {"KRW-L": 0.0}, "daily_buys": 1})
        before = read_json(mf.live)

        up.DRY_RUN = True
        saved = up.load_state()
        assert saved == {}, f"DRY_RUN이 실전 상태 파일을 읽음: {saved}"
        up.save_state("2026-11-30")
        after = read_json(mf.live)
        assert after == before, "DRY_RUN 실행이 실전 상태 파일을 덮어씀"
        assert after["pending_orders"]["KRW-L"]["status"] == "uncertain", "실전 미결 잠금이 사라짐"
        assert os.path.exists(mf.dry) and read_json(mf.dry)["pending_orders"] == {}


def test_save_refuses_to_overwrite_other_mode_file():
    reset()
    with ModeFiles() as mf:
        up.DRY_RUN = False
        write_json(mf.live, {"mode_tag": "DRY_RUN", "pending_orders": {"KRW-X": {"status": "uncertain"}}})
        before = read_json(mf.live)
        try:
            up.save_state("2026-11-30")
        except up.StateSaveError:
            pass
        else:
            raise AssertionError("다른 모드 파일을 덮어씀(StateSaveError 없음)")
        assert read_json(mf.live) == before, "다른 모드 파일 내용이 바뀜"


# =====================================================================
# ⑧ 상태 파일 손상 시 fail-closed (큐 지적 3)
# =====================================================================
def test_load_state_missing_file_is_empty():
    reset()
    assert up.load_state() == {}, "파일이 없을 때 초기 상태가 아님"


def test_load_state_corrupt_json_raises():
    reset()
    with open(up.STATE_FILE, "w", encoding="utf-8") as f:
        f.write('{"pending_orders": {"KRW-X": ')
    try:
        up.load_state()
    except up.StateLoadError:
        pass
    else:
        raise AssertionError("손상 JSON인데 빈 상태로 시작함(fail-closed 아님)")
    with open(up.STATE_FILE, "r", encoding="utf-8") as f:
        assert f.read().startswith('{"pending_orders"'), "손상 파일이 변경됨"


def test_load_state_non_dict_raises():
    reset()
    with open(up.STATE_FILE, "w", encoding="utf-8") as f:
        f.write("[1, 2, 3]")
    try:
        up.load_state()
    except up.StateLoadError:
        return
    raise AssertionError("최상위가 객체가 아닌데 예외 없이 통과")


def test_load_state_read_error_raises():
    reset()
    os.makedirs(up.STATE_FILE, exist_ok=True)      # 파일 자리에 디렉터리 → 읽기 오류
    try:
        up.load_state()
    except up.StateLoadError:
        return
    finally:
        os.rmdir(up.STATE_FILE)
    raise AssertionError("읽기 오류인데 예외 없이 통과")


def test_run_bot_stops_on_corrupt_state_without_overwrite():
    reset()
    up.DRY_RUN = True
    corrupt = '{"pending_orders": {"KRW-W": '
    with open(up.STATE_FILE, "w", encoding="utf-8") as f:
        f.write(corrupt)
    saved_calls = []
    old_save = up.save_state
    up.save_state = lambda day: saved_calls.append(day)
    out = capture_stdout(up.run_bot)
    up.save_state = old_save
    assert "[안전정지]" in out and "[상태로드실패-FAIL CLOSED]" in out, f"손상 상태 정지 로그 없음:\n{out}"
    assert saved_calls == [], f"손상 상태인데 저장을 시도함: {saved_calls}"
    with open(up.STATE_FILE, "r", encoding="utf-8") as f:
        assert f.read() == corrupt, "손상 파일을 덮어씀"


# =====================================================================
# ⑨ 지연 체결 시 daily_buys / half_sold 일관 갱신 (큐 지적 3)
# =====================================================================
def test_delayed_buy_fill_counts_daily_buy_once():
    reset()
    fake = FakeUpbit(cash=0.0, balances={"D": [0.0, 0.0]}, price=1_000.0)
    up.upbit = fake
    o = fake.add_order("KRW-D", "bid", 100.0, state="wait", filled=0.0)
    up.pending_orders["KRW-D"] = {
        "side": "buy", "qty": 100.0, "remaining_qty": 100.0, "filled_qty": 0.0,
        "ts": time.time(), "order_no": o["uuid"], "price_ref": 1_000.0, "avg_price": 0.0,
        "before_qty": 0.0, "reason": "재시작 복원", "status": "accepted",
        "intent_id": "SUB-B-KRW-D-1"}
    assert up.daily_buys == 0
    fake.fill_order(o["uuid"], 100.0)
    up.reconcile_pending_orders({"KRW-D": {"qty": 100.0, "avg_price": 1_000.0}})
    assert up.daily_buys == 1, f"지연 체결 매수 집계 {up.daily_buys}회 (기대 1회)"
    up.reconcile_pending_orders({"KRW-D": {"qty": 100.0, "avg_price": 1_000.0}})
    assert up.daily_buys == 1, f"중복 집계 발생: {up.daily_buys}회"


def test_accepted_unfilled_buy_then_fill_counts_once():
    """접수 시 1회, 이후 지연 체결에서도 추가 집계 없음"""
    reset()
    fake = FakeUpbit(cash=1_000_000.0, price=1_000.0)
    fake.buy_behavior = "none"
    up.upbit = fake
    res = up.execute_buy("KRW-E", 100_000, reason="테스트", est_price=1_000.0)
    assert res["accepted"] and up.daily_buys == 1, f"접수 매수 집계 {up.daily_buys}회 (기대 1회)"
    info = up.pending_orders["KRW-E"]
    fake.fill_order(info["order_no"], float(info["qty"]))
    up.reconcile_pending_orders({})
    assert up.daily_buys == 1, f"지연 체결에서 중복 집계: {up.daily_buys}회"
    assert float(up.bot_managed_qty.get("KRW-E", 0) or 0) > 0, "지연 체결이 보유에 반영되지 않음"


def test_delayed_half_take_profit_sets_half_sold():
    """(규칙 교체 전 주문 호환) 남아 있던 1차 익절 주문이 지연 체결되면 half_sold=True로 전환·저장

    2026-12-02 청산 규칙 교체로 봇은 더 이상 절반 익절을 내지 않는다. 다만 배포 전에 나간 1차 익절
    주문이 미체결로 남아 뒤늦게 체결되는 경우를 위해 그 대사 경로는 그대로 검증한다.
    """
    reset()
    fake = FakeUpbit(cash=0.0, balances={"H": [100.0, 1000.0]}, price=1040.0)
    fake.sell_behavior = "none"
    up.upbit = fake
    up.bot_managed_qty["KRW-H"] = 100.0
    up.trailing_state["KRW-H"] = {"half_sold": False, "peak_pnl": 4.0, "entered_at": time.time()}
    res = up.execute_sell("KRW-H", 50.0, reason="1차익절 +4.00%", avg_price=1000.0,
                          ref_price=1040.0, before_qty=100.0, is_half_tp=True)
    assert res.get("accepted"), res
    info = up.pending_orders.get("KRW-H")
    assert info is not None, "교체 전 1차 익절 주문이 기록되지 않음"
    assert info["is_half_tp"] is True, f"1차 익절 플래그 미기록: {info}"
    assert up.trailing_state["KRW-H"]["half_sold"] is False, "미체결인데 half_sold가 켜짐"

    fake.fill_order(info["order_no"], float(info["qty"]))
    up.reconcile_pending_orders({"KRW-H": {"qty": 100.0, "avg_price": 1000.0}})
    assert up.trailing_state["KRW-H"]["half_sold"] is True, \
        f"지연 체결 1차 익절인데 half_sold 미갱신: {up.trailing_state.get('KRW-H')}"
    assert "KRW-H" not in up.pending_orders, "체결 후 pending이 남음"
    assert read_state()["trailing_state"]["KRW-H"]["half_sold"] is True, "half_sold가 파일에 저장되지 않음"


def test_no_half_take_profit_holds_until_2r_target_upbit():
    """청산 교체: 1차(절반) 익절 없음 — +2R 목표에서만 전량 매도

    ATR을 못 구하는 테스트 환경(FakeDF 균일가)은 손절률 2.5% 폴백 → 목표 +5.0%(2R).
    +4%에서는 아무 매도도 없고, +5%에서 100주 전량이 매도된다(절반이 아니라).
    """
    reset()
    fake = FakeUpbit(cash=0.0, balances={"T": [100.0, 1000.0]}, price=1040.0)
    up.upbit = fake
    quotes({"KRW-T": 1040.0})
    up.bot_managed_qty["KRW-T"] = 100.0
    up.monitor_positions({"KRW-T": {"qty": 100.0, "avg_price": 1000.0}})
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        f"+4%에서 매도가 나감(목표 +5%): {fake.account_calls}"
    assert up.trailing_state["KRW-T"]["half_sold"] is False, "절반 익절 플래그가 켜짐(폐지된 규칙)"

    quotes({"KRW-T": 1050.0})
    fake.price = 1050.0
    up.monitor_positions({"KRW-T": {"qty": 100.0, "avg_price": 1000.0}})
    sells = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"]
    assert len(sells) == 1 and abs(float(sells[0][2]) - 100.0) < 1e-9, \
        f"+2R 목표에서 전량 매도가 아님: {sells}"
    assert any("목표익절 +2R" in str(t) for t in up.daily_trades), up.daily_trades

# =====================================================================
# ⑩ 2026-12-01 지시서: 손절 24시간 쿨다운 / 수수료 차감 / 시간청산 구분 / 트레일링 바닥 영구 저장
# =====================================================================
def test_stop_loss_cooldown_is_24h_and_blocks_reentry():
    """지시서 2-1: 손절 코인은 24시간 재진입 금지(86400초)로 원상 복구"""
    reset()
    assert up.STOP_LOSS_COOLDOWN_SEC == 86400, f"손절 쿨다운이 24시간이 아님: {up.STOP_LOSS_COOLDOWN_SEC}"
    fake = FakeUpbit(cash=1_000_000.0, balances={"C": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    quotes({"KRW-C": 900.0})
    up.bot_managed_qty["KRW-C"] = 100.0
    up.monitor_positions({"KRW-C": {"qty": 100.0, "avg_price": 1000.0}})
    assert up.daily_stop_losses == 1, f"손절 집계 {up.daily_stop_losses}회"
    remaining = float(up.stop_loss_cooldown.get("KRW-C", 0)) - time.time()
    assert 86_000 < remaining <= 86_400, f"쿨다운 잔여 {remaining:.0f}초 (기대 약 86400초)"

    # 쿨다운 중인 코인은 같은 조건이어도 신규 매수 후보에서 제외된다
    up.bot_managed_qty.clear()
    up.pending_orders.clear()
    up.last_order_ts.clear()
    quotes({"KRW-C": 1_000.0})
    bought = up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-C"])
    assert bought == 0, "손절 쿨다운 중인 코인을 다시 매수함"
    assert not any(isinstance(c, tuple) and c[0] == "buy" for c in fake.account_calls), \
        f"쿨다운 중 매수 주문 발생: {fake.account_calls}"


def test_daily_realized_pnl_deducts_round_trip_fee():
    """지시서 2-2: 일일 실현 손익에서 업비트 왕복 수수료(0.05%+0.05%)를 차감"""
    reset()
    assert abs(up.UPBIT_ROUND_TRIP_FEE_RATE - 0.001) < 1e-12, up.UPBIT_ROUND_TRIP_FEE_RATE
    up.upbit = FakeUpbit(cash=0.0, price=1010.0)
    up.bot_managed_qty["KRW-F"] = 100.0
    up.record_fill("KRW-F", "sell", 100.0, 1010.0, avg_price=1000.0, source="테스트")
    gross = (1010.0 - 1000.0) * 100.0
    fees = 100.0 * (1000.0 + 1010.0) * up.UPBIT_FEE_RATE_PER_SIDE
    assert abs(up.daily_realized_pnl_krw - (gross - fees)) < 1e-6, \
        f"수수료 차감 후 손익 {up.daily_realized_pnl_krw} (기대 {gross - fees})"
    assert up.daily_realized_pnl_krw < gross, "수수료가 반영되지 않음"


def test_trail_floor_saved_and_never_retreats():
    """지시서 공통: 트레일링 바닥(trail_floor)을 상태 파일에 영구 저장해 청산 기준 후퇴 방지"""
    reset()
    st = {"half_sold": True, "peak_pnl": 8.0, "entered_at": time.time()}
    up.trailing_state["KRW-TF"] = st
    floor1 = up._resolve_trail_floor(st)
    assert abs(floor1 - 5.5) < 1e-9, f"고점 8% → 바닥 {floor1} (기대 5.5)"
    up.save_state("2026-12-01")
    on_disk = read_state()["trailing_state"]["KRW-TF"]["trail_floor"]
    assert abs(float(on_disk) - 5.5) < 1e-9, f"상태 파일에 trail_floor 미저장: {on_disk}"
    # 비정상적으로 고점이 낮게 복원돼도 저장된 바닥 아래로 내려가지 않는다
    st2 = {"half_sold": True, "peak_pnl": 6.5, "trail_floor": float(on_disk), "entered_at": time.time()}
    assert abs(up._resolve_trail_floor(st2) - 5.5) < 1e-9, "복원 후 바닥이 후퇴함"

    # 재시작 복원 상태에서도 바닥(5.5%)·고점·본절잠금 값은 그대로 계산·보존된다(헬퍼 계약 유지).
    reset()
    st3 = {"half_sold": True, "peak_pnl": 8.0, "trail_floor": 5.5, "entered_at": time.time()}
    assert abs(up._resolve_trail_floor(st3) - 5.5) < 1e-9, "복원된 trail_floor 계산이 달라짐"
    # 청산 규칙 교체(2026-12-02): 트레일링은 청산 경로에서 폐지됐다. 바닥(5.5%) 아래인 +4%에서도
    # 매도하지 않고 -1R/+2R/4시간 규칙만 적용된다(상태·헬퍼는 과거 포지션 호환용으로 남김).
    fake = FakeUpbit(cash=0.0, balances={"G": [10.0, 1000.0]}, price=1040.0)
    up.upbit = fake
    quotes({"KRW-G": 1040.0})
    up.bot_managed_qty["KRW-G"] = 10.0
    up.trailing_state["KRW-G"] = {"half_sold": True, "peak_pnl": 8.0, "trail_floor": 5.5,
                                  "entered_at": time.time(), "hold_base_ts": time.time()}
    up.monitor_positions({"KRW-G": {"qty": 10.0, "avg_price": 1000.0}})
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        f"트레일링은 폐지됐는데 바닥 이탈로 매도함: {fake.account_calls}"


def test_atr_exit_plan_helpers_upbit():
    """청산 계획 헬퍼: 1시간봉 ATR(14) → R%, 1.2~10% 클램프, ATR 실패는 None·폴백"""
    reset()
    assert (up.ATR_1H_PERIOD, up.ATR_STOP_MULT, up.TARGET_R_MULT) == (14, 1.0, 2.0)
    assert (up.R_PCT_MIN, up.R_PCT_MAX, up.MAX_HOLD_SEC) == (1.2, 10.0, 14_400)
    assert abs(up.R_COST_PCT - 0.3) < 1e-9, up.R_COST_PCT
    # 고저폭 200원(가격 10,000) 1시간봉 20개 → TR=200 → ATR=200 → 2.00%
    bars = BarsDF([10_000.0] * 20, width=100.0)
    atr_pct = up.compute_atr_1h_pct("KRW-A", 10_000.0, df=bars)
    assert atr_pct is not None and abs(atr_pct - 2.0) < 0.05, atr_pct
    plan = up.build_exit_plan("KRW-A", 10_000.0, df=bars)
    assert abs(plan["r_pct"] - 2.0) < 0.05 and abs(plan["atr_1h_pct"] - 2.0) < 0.05, plan
    assert plan["clamped"] is False and plan["target_r"] == 2.0, plan
    # 진입가를 기준으로 %를 계산한다(같은 ATR도 가격이 높으면 손절폭 %는 작아진다)
    high_px = up.compute_atr_1h_pct("KRW-A", 20_000.0, df=bars)
    assert high_px is not None and abs(high_px - 1.0) < 0.05, high_px
    # 상하한·비정상
    assert up.clamp_r_pct(0.05) == 1.2, up.clamp_r_pct(0.05)
    assert up.clamp_r_pct(1.5) == 1.5, up.clamp_r_pct(1.5)
    assert up.clamp_r_pct(30.0) == 10.0, up.clamp_r_pct(30.0)
    assert up.clamp_r_pct(float("nan")) == 2.5, up.clamp_r_pct(float("nan"))
    assert up.clamp_r_pct(None) == 2.5, up.clamp_r_pct(None)
    # 봉 부족·변동 0 → None(호출부는 2.5% 폴백)
    assert up.compute_atr_1h_pct("KRW-A", 10_000.0, df=BarsDF([10_000.0] * 5, width=100.0)) is None
    assert up.build_exit_plan("KRW-A", 10_000.0, df=BarsDF([10_000.0] * 20, width=0.0)) is None
    # 1시간봉 조회 예외도 None(예외를 밖으로 던지지 않는다)
    orig = _pyupbit.get_ohlcv
    _pyupbit.get_ohlcv = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("network"))
    try:
        assert up.compute_atr_1h_pct("KRW-A", 10_000.0) is None
    finally:
        _pyupbit.get_ohlcv = orig


def test_monitor_atr_stop_and_2r_target_upbit():
    """monitor: 저장된 r_pct로 -1R 손절 / +2R 목표 전량 매도(그 사이는 유지)"""
    # ① r_pct 4.0% → 손절 -4.0%
    reset()
    fake = FakeUpbit(cash=0.0, balances={"S": [100.0, 1000.0]}, price=959.0)
    up.upbit = fake
    quotes({"KRW-S": 959.0})
    up.bot_managed_qty["KRW-S"] = 100.0
    up.trailing_state["KRW-S"] = {"half_sold": False, "peak_pnl": 0.0, "entered_at": time.time(),
                                  "hold_base_ts": time.time(), "r_pct": 4.0}
    out = capture_stdout(lambda: up.monitor_positions({"KRW-S": {"qty": 100.0, "avg_price": 1000.0}}))
    sells = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"]
    assert sells and abs(float(sells[0][2]) - 100.0) < 1e-9, f"-4.1%(r 4%)인데 전량 손절 없음: {sells}"
    assert any("손절 -1R" in str(t) for t in up.daily_trades), up.daily_trades
    assert "손절(-1R -4.00%)" in out, out[-400:]

    # ② -3.9%는 손절 아님(경계 안쪽)
    reset()
    fake2 = FakeUpbit(cash=0.0, balances={"S2": [100.0, 1000.0]}, price=961.0)
    up.upbit = fake2
    quotes({"KRW-S2": 961.0})
    up.bot_managed_qty["KRW-S2"] = 100.0
    up.trailing_state["KRW-S2"] = {"half_sold": False, "peak_pnl": 0.0, "entered_at": time.time(),
                                   "hold_base_ts": time.time(), "r_pct": 4.0}
    up.monitor_positions({"KRW-S2": {"qty": 100.0, "avg_price": 1000.0}})
    assert not [c for c in fake2.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        f"-3.9%인데 손절(r 4%): {fake2.account_calls}"

    # ③ r_pct 4.0% → 목표 +8.0%에서 전량 매도
    reset()
    fake3 = FakeUpbit(cash=0.0, balances={"T": [100.0, 1000.0]}, price=1079.0)
    up.upbit = fake3
    quotes({"KRW-T": 1079.0})
    up.bot_managed_qty["KRW-T"] = 100.0
    up.trailing_state["KRW-T"] = {"half_sold": False, "peak_pnl": 7.9, "entered_at": time.time(),
                                  "hold_base_ts": time.time(), "r_pct": 4.0}
    up.monitor_positions({"KRW-T": {"qty": 100.0, "avg_price": 1000.0}})
    assert not [c for c in fake3.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        f"+7.9%인데 목표(+8%) 전 매도: {fake3.account_calls}"
    quotes({"KRW-T": 1081.0})
    fake3.price = 1081.0
    up.monitor_positions({"KRW-T": {"qty": 100.0, "avg_price": 1000.0}})
    sells3 = [c for c in fake3.account_calls if isinstance(c, tuple) and c[0] == "sell"]
    assert sells3 and abs(float(sells3[0][2]) - 100.0) < 1e-9, f"+8.1%에서 2R 목표 전량 매도 없음: {sells3}"
    assert any("목표익절 +2R" in str(t) for t in up.daily_trades), up.daily_trades
    # 목표 매도는 체결 시에만 30분 재진입 잠금
    assert up.profit_reentry_blocked("KRW-T") is True, "목표익절 체결인데 재진입 잠금 없음"


def test_monitor_4h_time_exit_upbit():
    """최대 4시간 보유 → 시간청산(4h). 3시간 50분은 유지하고 60분(구 기준)에도 팔지 않는다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"H": [100.0, 1000.0]}, price=1003.0)
    up.upbit = fake
    quotes({"KRW-H": 1003.0})
    up.bot_managed_qty["KRW-H"] = 100.0
    base = time.time() - 61 * 60   # 61분 보유(구 60분 시간청산 구간)
    up.trailing_state["KRW-H"] = {"half_sold": False, "peak_pnl": 0.2, "entered_at": base,
                                  "hold_base_ts": base, "r_pct": 2.5}
    up.monitor_positions({"KRW-H": {"qty": 100.0, "avg_price": 1000.0}})
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        f"61분에 매도함(구 60분 청산이 남아 있음): {fake.account_calls}"

    # 3시간 50분 → 유지
    up.trailing_state["KRW-H"] = {"half_sold": False, "peak_pnl": 0.2, "entered_at": base,
                                  "hold_base_ts": time.time() - 230 * 60, "r_pct": 2.5}
    up.monitor_positions({"KRW-H": {"qty": 100.0, "avg_price": 1000.0}})
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        f"3시간 50분에 시간청산함: {fake.account_calls}"

    # 4시간 경과 → 시간청산 전량 매도
    up.trailing_state["KRW-H"] = {"half_sold": False, "peak_pnl": 0.2, "entered_at": base,
                                  "hold_base_ts": time.time() - up.MAX_HOLD_SEC - 10, "r_pct": 2.5}
    out = capture_stdout(lambda: up.monitor_positions({"KRW-H": {"qty": 100.0, "avg_price": 1000.0}}))
    sells = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"]
    assert sells and abs(float(sells[0][2]) - 100.0) < 1e-9, f"4시간 경과인데 시간청산 없음: {sells}"
    assert any("시간청산-4h" in str(t) for t in up.daily_trades), up.daily_trades
    assert "시간청산(4시간 경과" in out, out[-400:]
    # 시간청산은 익절 잠금 대상이 아니다(30분 재진입 잠금 없음)
    assert up.profit_reentry_blocked("KRW-H") is False


def test_migration_existing_position_gets_atr_plan_upbit():
    """기존 포지션(r_pct 없음) → 1h ATR로 손절폭 자동 계산·저장([청산이관] 1회)·재시작 후에도 유지"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"M": [10.0, 10_000.0]}, price=10_050.0)
    up.upbit = fake
    quotes({"KRW-M": 10_050.0})
    _pyupbit.get_ohlcv = lambda t, interval="minute60", count=60: BarsDF([10_000.0] * 20, width=100.0)
    up.bot_managed_qty["KRW-M"] = 10.0
    up.trailing_state["KRW-M"] = {"half_sold": False, "peak_pnl": 0.5,
                                  "entered_at": time.time() - 600}
    out = capture_stdout(lambda: up.monitor_positions({"KRW-M": {"qty": 10.0, "avg_price": 10_000.0}}))
    st = up.trailing_state["KRW-M"]
    assert abs(float(st["r_pct"]) - 2.0) < 0.05, f"ATR 2%인데 r_pct {st.get('r_pct')}"
    assert abs(float(st["atr_1h_pct"]) - 2.0) < 0.05, st
    assert st["exit_source"] == "atr" and st["exit_plan_logged"] is True, st
    assert "[청산이관] KRW-M" in out and "손절 -2.00%" in out, out[-500:]
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"], "이관만 하고 매도함"
    # 상태 파일에 고정 저장 → 다음 순회·재시작에서도 ATR을 다시 읽지 않고 같은 값
    up.save_state(up.today_str_now())
    saved = read_state()["trailing_state"]["KRW-M"]
    assert abs(float(saved["r_pct"]) - float(st["r_pct"])) < 1e-9, saved
    out2 = capture_stdout(lambda: up.monitor_positions({"KRW-M": {"qty": 10.0, "avg_price": 10_000.0}}))
    assert "[청산이관]" not in out2, f"이관 로그가 반복 출력됨: {out2[-300:]}"


def test_migration_old_position_gets_fresh_4h_window_upbit():
    """이미 4시간 넘게 보유한 기존 포지션은 이관 시점부터 4시간을 새로 받는다(배포 직후 투매 방지)"""
    # ① ATR 성공 이관
    reset()
    fake = FakeUpbit(cash=0.0, balances={"O": [10.0, 10_000.0]}, price=10_050.0)
    up.upbit = fake
    quotes({"KRW-O": 10_050.0})
    _pyupbit.get_ohlcv = lambda t, interval="minute60", count=60: BarsDF([10_000.0] * 20, width=100.0)
    up.bot_managed_qty["KRW-O"] = 10.0
    up.trailing_state["KRW-O"] = {"half_sold": False, "peak_pnl": 0.5,
                                  "entered_at": time.time() - 6 * 3600}
    out = capture_stdout(lambda: up.monitor_positions({"KRW-O": {"qty": 10.0, "avg_price": 10_000.0}}))
    st = up.trailing_state["KRW-O"]
    assert st["hold_base_ts"] > time.time() - 60, f"6시간 보유인데 4시간 기준을 새로 안 줌: {st}"
    assert "이관 시점부터" in out, out[-500:]
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        "이관 직후 시장가 청산함(4시간 유예 없음)"

    # ② ATR을 못 구해 2.5% 폴백이어도 4시간 유예는 똑같이 준다
    reset()
    fake2 = FakeUpbit(cash=0.0, balances={"OF": [10.0, 10_000.0]}, price=9_700.0)
    up.upbit = fake2
    quotes({"KRW-OF": 9_700.0})   # -3% (폴백 손절 -2.5%보다 아래)
    _pyupbit.get_ohlcv = lambda t, interval="minute60", count=60: BarsDF([10_000.0] * 20, width=0.0)
    up.bot_managed_qty["KRW-OF"] = 10.0
    up.trailing_state["KRW-OF"] = {"half_sold": False, "peak_pnl": 0.0,
                                   "entered_at": time.time() - 6 * 3600}
    out2 = capture_stdout(lambda: up.monitor_positions({"KRW-OF": {"qty": 10.0, "avg_price": 10_000.0}}))
    st2 = up.trailing_state["KRW-OF"]
    assert st2["exit_source"] == "fallback" and st2["hold_base_ts"] > time.time() - 60, st2
    assert "기존 손절률" in out2, out2[-500:]
    # 폴백 손절선(-2.5%)은 그대로 적용된다 — 손절 규칙이 사라지지는 않는다
    assert any("손절 -1R" in str(t) for t in up.daily_trades), up.daily_trades
    # ATR을 못 구한 것은 저장하지 않아 다음 순회에 다시 시도한다
    assert "r_pct" not in st2, st2



def test_py_compile():
    py_compile.compile(os.path.join(BASE, "upbit_auto_scanner_trader.py"), doraise=True)


# =====================================================================
# ⑪ 최종본 지시서(2026-12-01): KST 타임존 / flock / 손절 레이스 / 먼지·수동청산 /
#    원화 trailing_stop_price / 절반익절 하한
# =====================================================================
def test_today_kst_uses_asia_seoul():
    """지시서 1: 모든 날짜 경계를 KST(Asia/Seoul)로 명시 — 서버 TZ(UTC)와 무관"""
    from zoneinfo import ZoneInfo
    assert str(up.KST) == "Asia/Seoul", f"KST가 Asia/Seoul이 아님: {up.KST}"
    now_kst = up.now_kst()
    assert now_kst.tzinfo is not None and now_kst.utcoffset().total_seconds() == 9 * 3600, \
        f"now_kst() 오프셋 오류: {now_kst}"
    expected = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d")
    assert up.today_kst_str() == expected, f"today_kst_str {up.today_kst_str()} ≠ {expected}"
    assert up.today_str_now() == expected, "today_str_now가 KST 기준이 아님"
    assert up.get_kst_now().utcoffset().total_seconds() == 9 * 3600


def test_single_instance_lock_blocks_duplicate_run():
    """지시서 1: flock 단일 인스턴스 잠금 — 두 번째 실행은 즉시 종료"""
    reset()
    assert up.acquire_single_instance_lock() is True, "첫 잠금 획득 실패"
    try:
        out = capture_stdout(lambda: up.acquire_single_instance_lock())
        assert "중복실행방지" in out, f"중복 실행 차단 로그 없음: {out}"
    finally:
        up.release_single_instance_lock()
    assert up.acquire_single_instance_lock() is True, "잠금 해제 후 재획득 실패"
    up.release_single_instance_lock()
    assert os.path.basename(up.lock_file_path()) == "upbit_bot.lock", up.lock_file_path()


def test_pending_stop_loss_blocks_new_buy_immediately():
    """지시서 2-1: 손절 매도가 전송 중(submitting)/미체결(accepted)/불확실이면 잠정 손절 +1로 신규 매수 차단"""
    reset()
    assert up.MAX_DAILY_STOP_LOSSES == 2, up.MAX_DAILY_STOP_LOSSES
    up.daily_stop_losses = 1            # 오늘 손절 1회 + 전송 중인 손절 1건 = 한도 도달
    up.pending_orders["KRW-SL"] = {
        "side": "sell", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
        "ts": time.time(), "order_no": "", "status": up.ORDER_STATUS_SUBMITTING,
        "is_stop_loss": True, "stop_loss_counted": False,
    }
    assert up.pending_stop_loss_reserve() == 1, "손절 전송 중 잠정 카운트가 안 잡힘"
    assert up.get_effective_daily_stop_losses() == 2, \
        f"실효 손절 {up.get_effective_daily_stop_losses()}회 (기대 확정1 + 잠정1)"
    fake = FakeUpbit(cash=1_000_000.0, price=1_000.0)
    up.upbit = fake
    quotes({"KRW-N": 1_000.0})
    bought = up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-N"])
    assert bought == 0, "손절 전송 중인데 신규 매수가 나감"
    assert not any(isinstance(c, tuple) and c[0] == "buy" for c in fake.account_calls), fake.account_calls

    # uncertain 상태도 동일하게 차단
    up.pending_orders["KRW-SL"]["status"] = up.ORDER_STATUS_UNCERTAIN
    assert up.pending_stop_loss_reserve() == 1

    # 체결 대사로 확정(잔량 0·집계 완료)되면 잠정 카운트가 풀린다
    up.pending_orders["KRW-SL"]["remaining_qty"] = 0.0
    up.pending_orders["KRW-SL"]["status"] = up.ORDER_STATUS_ACCEPTED
    up.pending_orders["KRW-SL"]["stop_loss_counted"] = True
    assert up.pending_stop_loss_reserve() == 0, "확정된 손절 주문이 잠정 카운트로 남음"


def test_dust_position_excluded_from_holdings_limit():
    """지시서 2-2: 5,500원 미만 먼지 잔고는 동시 보유 한도(3개)에서 제외"""
    reset()
    assert up.DUST_MIN_KRW == 5_500, up.DUST_MIN_KRW
    up.upbit = FakeUpbit(cash=1_000_000.0,
                         balances={"D": [3.0, 1_000.0], "E": [100.0, 1_000.0], "F": [2_000.0, 1.0]},
                         price=1_000.0)
    quotes({"KRW-D": 1_000.0, "KRW-E": 1_000.0, "KRW-F": 1.0})
    positions = up.get_all_positions()
    assert positions["KRW-D"].get("dust") is True, "3,000원 잔고가 먼지로 분류되지 않음"
    assert "KRW-D" in up.dust_tickers
    assert not positions["KRW-E"].get("dust"), "100,000원 잔고가 먼지로 분류됨"
    up.bot_managed_qty.update({"KRW-D": 3.0, "KRW-E": 100.0})
    assert up.count_open_positions({}) == 1, f"먼지 포함 한도 계산: {up.count_open_positions({})}"
    up.bot_managed_qty.clear()


def test_manual_liquidation_sync_clears_internal_position():
    """지시서 2-2: 사용자가 앱에서 전량 매도해 잔고 0이면 재매도 없이 내부 포지션 정리 + 로그"""
    reset()
    up.upbit = FakeUpbit(cash=1_000_000.0, balances={}, price=1_000.0)
    quotes({"KRW-M": 1_000.0, "KRW-K": 1_000.0})
    up.bot_managed_qty.update({"KRW-M": 5.0, "KRW-K": 7.0})
    up.trailing_state.update({"KRW-M": {"half_sold": True, "peak_pnl": 3.0, "trail_floor": 1.5},
                              "KRW-K": {"half_sold": False, "peak_pnl": 0.1}})
    # K는 매도 미체결이 살아 있음 → 정리 보류
    up.pending_orders["KRW-K"] = {"side": "sell", "qty": 7.0, "remaining_qty": 7.0, "filled_qty": 0.0,
                                  "ts": time.time(), "status": up.ORDER_STATUS_ACCEPTED,
                                  "is_stop_loss": False, "stop_loss_counted": False}
    # 부이 #310: 잔고 응답에서 코인이 빠진 것은 연속 2회 확인 뒤에만 수동청산으로 인정한다
    up.sync_manual_liquidations(up.get_all_positions())
    cleared = up.sync_manual_liquidations(up.get_all_positions())
    assert cleared == 1, f"정리 건수 {cleared}"
    assert "KRW-M" not in up.bot_managed_qty, "수동 청산 코인이 내부 포지션에 남음"
    assert "KRW-M" not in up.trailing_state, "수동 청산 코인 트레일링 상태가 남음"
    assert "KRW-K" in up.bot_managed_qty, "미체결 주문이 있는 코인을 정리함"
    assert any("[수동청산동기화]" in str(t) for t in up.daily_trades), up.daily_trades
    assert not any(isinstance(c, tuple) and c[0] == "sell" and c[1] == "KRW-M"
                   for c in up.upbit.account_calls), "수동 청산에 재매도 주문을 보냄"


def test_trailing_stop_price_is_krw_floored_and_never_retreats():
    """지시서 4-2: trailing_stop_price를 실제 원화 가격(호가 단위 내림)으로 저장하고 후퇴를 금지"""
    reset()
    assert up.floor_to_upbit_tick(1_055.0) == 1_050.0, up.floor_to_upbit_tick(1_055.0)
    assert up.floor_to_upbit_tick(1_234_567.0) == 1_230_000.0, up.floor_to_upbit_tick(1_234_567.0)
    st = {"half_sold": True, "peak_pnl": 8.0, "entered_at": time.time()}
    stop = up._resolve_trailing_stop_price(st, 1_000.0)
    assert stop == 1_050.0, f"고점 8%·평단 1,000원 → 기준가 {stop} (기대 1,050)"
    assert st["trailing_stop_price"] == 1_050.0
    up.trailing_state["KRW-TS"] = st
    up.save_state("2026-12-01")
    assert read_state()["trailing_state"]["KRW-TS"]["trailing_stop_price"] == 1_050.0
    # 재시작 후 고점이 낮게 복원돼도(후보 1,045) 저장된 기준가 아래로 내려가지 않는다
    restored = {"half_sold": True, "peak_pnl": 6.5, "trailing_stop_price": 1_050.0, "entered_at": time.time()}
    assert up._resolve_trailing_stop_price(restored, 1_000.0) == 1_050.0, "기준가가 후퇴함"


def test_skip_entry_below_half_exit_minimum():
    """지시서 5: 실효 예산이 12,000원 미만이면(절반 익절 후 6,000원 미만) 진입하지 않는다"""
    reset()
    assert up.MIN_ENTRY_BUDGET_KRW == 12_000, up.MIN_ENTRY_BUDGET_KRW
    # 100만 × 0.35% ÷ 총위험률 2.8%(손절 2.5 + 왕복 0.1 + 슬리피지 0.2) = 125,000원
    assert abs(up.risk_budget_cap() - 125_000) <= 2, up.risk_budget_cap()
    fake = FakeUpbit(cash=1_000_000.0, price=1_000.0)
    up.upbit = fake
    quotes({"KRW-EB": 1_000.0})
    orig = {n: getattr(up, n) for n in ("analyze_1h_regime", "is_uptrend_pullback_ready",
                                        "get_orderbook_spread_pct", "is_btc_panic",
                                        "get_adaptive_scale", "is_us_open_volatility_window",
                                        "upbit_entry_strategy_check", "check_btc_crash_cooldown",
                                        "get_orderbook_metrics", "is_night_defense_window")}
    up.upbit_entry_strategy_check = lambda df, price: (True, 3.0, "테스트")   # 매정 전략 필터는 별도 검증
    up.is_btc_panic = lambda threshold_pct=None: (False, 0.0)
    up.check_btc_crash_cooldown = lambda now_ts=None: 0.0
    up.is_us_open_volatility_window = lambda now_kst=None: False
    up.get_orderbook_spread_pct = lambda ticker: 0.05
    up.get_orderbook_metrics = lambda ticker: {
        "spread_pct": 0.05, "ask_qty_5": 10_000.0, "bid_qty_5": 9_000.0, "ask_krw_3": 90_000_000.0}
    up.is_night_defense_window = lambda now=None: False
    up.calc_wilder_rsi = lambda series, period=14: 45.0
    up.is_uptrend_pullback_ready = lambda df, rsi: (True, -1.5)
    up.get_adaptive_scale = lambda track=None: (1.0, "정상100%")
    try:
        # 변동성 배수 0.05 → 예산 6,250원 < 12,000원 → 스킵
        up.analyze_1h_regime = lambda ticker: (True, 0.05)
        assert up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-EB"]) == 0, \
            "12,000원 미만 예산인데 진입함"
        assert not any(isinstance(c, tuple) and c[0] == "buy" for c in fake.account_calls), \
            fake.account_calls
        # 변동성 배수 1.0 → 예산 125,000원 → 정상 진입
        up.analyze_1h_regime = lambda ticker: (True, 1.0)
        assert up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-EB"]) == 1, \
            "정상 예산인데 진입하지 않음"
    finally:
        for n, f in orig.items():
            setattr(up, n, f)


def test_no_half_take_profit_micro_position_sells_full_at_2r_upbit():
    """(교체) 극소액 포지션도 절반익절 하한 없이 +2R에서 전량 매도한다

    절반 익절이 폐지돼 '총 12,000원 미만이면 분할익절 스킵' 규칙도 함께 사라졌다.
    11,000원(10주×1,100원) 짜리 포지션도 목표(+5%, r 2.5% 폴백)에 닿으면 업비트 최소주문(5,500원)을
    넘는 전량 매도이므로 정상 청산된다.
    """
    reset()
    up.upbit = FakeUpbit(cash=0.0, balances={"P": [10.0, 1_000.0]}, price=1_100.0)
    quotes({"KRW-P": 1_100.0})
    up.bot_managed_qty["KRW-P"] = 10.0
    up.trailing_state["KRW-P"] = {"half_sold": False, "peak_pnl": 0.0, "entered_at": time.time(),
                                   "hold_base_ts": time.time(), "r_pct": 2.5}
    up.monitor_positions({"KRW-P": {"qty": 10.0, "avg_price": 1_000.0}})
    sells = [c for c in up.upbit.account_calls if isinstance(c, tuple) and c[0] == "sell"]
    assert sells and abs(float(sells[0][2]) - 10.0) < 1e-9, \
        f"11,000원 포지션의 +2R 전량 매도가 실행되지 않음: {up.upbit.account_calls}"
    assert up.trailing_state["KRW-P"].get("half_sold") is False, "절반 익절 플래그가 켜짐(폐지된 규칙)"


def test_no_hardcoded_secrets():
    import re
    email_re = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
    phone_re = re.compile(r"\b01\d[-\\s]?\d{3,4}[-\\s]?\d{4}\b")
    long_digits = re.compile(r"(?<!\d)\d{10,}(?!\d)")
    token_re = re.compile(r"(AKIA[0-9A-Z]{12,}|eyJ[A-Za-z0-9_\-]{10,}|-----BEGIN)")
    problems = []
    with open(os.path.join(BASE, "upbit_auto_scanner_trader.py"), "r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            for label, rx in (("이메일", email_re), ("전화번호", phone_re),
                              ("10자리 이상 숫자", long_digits), ("토큰/키", token_re)):
                if rx.search(line):
                    problems.append(f"{lineno}:{label}")
    assert not problems, "민감정보 하드코딩 의심: " + ", ".join(problems)


def test_functions_exist():
    for name in ("count_stop_loss_once", "adopt_open_order_for_uncertain",
                 "resolve_uncertain_without_order_no", "warn_manual_reconcile",
                 "query_order_by_intent", "fetch_orders_by_state",
                 "make_intent_id", "build_order_params", "place_market_order",
                 "upbit_api_call", "count_daily_buy_once", "mark_half_sold",
                 "state_file_path", "load_state", "save_state"):
        assert callable(getattr(up, name, None)), f"{name} 함수 없음"
    src = inspect.getsource(up.monitor_positions)
    assert "daily_stop_losses += 1" not in src, "monitor_positions에 즉시 집계가 남아 중복 집계 위험"


# =====================================================================
# ⑫ 부이(#229)·키링·큐 리뷰 반영분: 로그 경로 / NaN 방어 / 매수취소 확인·덮어쓰기 방지 /
#    보유 0개 시세 실패 차단 / 수동 부분청산 동기화 / 미결 손절 복수 합산
# =====================================================================
def test_log_dir_is_path_and_learning_log_written():
    """BASE_DIR(문자열) / "logs" TypeError로 학습 로그가 통째로 삼켜지던 문제"""
    reset()
    tmp = tempfile.mkdtemp(prefix="upbit_logs_")
    orig = up.LOG_DIR
    up.LOG_DIR = pathlib.Path(tmp)
    try:
        up.record_learning_outcome("KRW-Z", -1, "테스트손절")
        path = os.path.join(tmp, "upbit_learning_log.jsonl")
        assert os.path.exists(path), "학습 로그가 생성되지 않음(로그 디렉터리 경로 오류)"
        entry = json.loads(open(path, encoding="utf-8").read().strip().splitlines()[-1])
        assert entry["ticker"] == "KRW-Z" and entry["outcome"] == -1, entry
    finally:
        up.LOG_DIR = orig
    assert isinstance(up.LOG_DIR, pathlib.Path), f"LOG_DIR가 Path가 아님: {type(up.LOG_DIR)}"
    assert up.LOG_DIR == TMP_LOG_DIR, f"테스트 로그 경로가 임시 경로가 아님(실운영 logs/ 오염): {up.LOG_DIR}"
    assert 'BASE_DIR / "logs"' not in inspect.getsource(up.record_learning_outcome)


def test_nan_or_inf_price_skips_judgement_and_counts_failure():
    """NaN·inf 시세는 비교가 전부 False라 손절이 사라진다 → 판단 건너뜜 + 실패 카운터"""
    for bad in (float("nan"), float("inf"), 0.0, None):
        reset()
        fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
        up.upbit = fake
        quotes({"KRW-Z": bad})
        up.bot_managed_qty["KRW-Z"] = 100.0
        up.consecutive_price_failures = 0
        up.monitor_positions({"KRW-Z": {"qty": 100.0, "avg_price": 1000.0}})
        assert not any(isinstance(c, tuple) and c[0] == "sell" for c in fake.account_calls), \
            f"시세 {bad!r}로 매도 주문이 나감"
        assert up.consecutive_price_failures == 1, f"시세 {bad!r} 실패 카운터 {up.consecutive_price_failures}"

    # 평단가가 NaN이면 손익률을 만들지 않고 건너뛰며 카운터를 올린다
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    quotes({"KRW-Z": 900.0})
    up.bot_managed_qty["KRW-Z"] = 100.0
    up.consecutive_price_failures = 0
    up.monitor_positions({"KRW-Z": {"qty": 100.0, "avg_price": float("nan")}})
    assert not any(isinstance(c, tuple) and c[0] == "sell" for c in fake.account_calls)
    assert up.consecutive_price_failures == 1


def test_nan_fill_and_nan_order_price_rejected():
    reset()
    up.upbit = FakeUpbit(cash=0.0, price=1000.0)
    assert up.record_fill("KRW-N", "buy", 10.0, float("nan")) == 0.0, "NaN 체결가가 보유에 반영됨"
    assert "KRW-N" not in up.bot_managed_qty
    assert up.record_fill("KRW-N", "buy", float("nan"), 1000.0) == 0.0
    out = up.execute_buy("KRW-N", 100_000, reason="NaN", est_price=float("inf"))
    assert out["accepted"] is False, "inf 추정가로 매수 주문 접수"
    assert "KRW-N" not in up.pending_orders


def test_quote_failures_block_buys_with_zero_holdings():
    """보유 0개일 때도 스캔 루프에서 실패 카운터가 올라 MAX_QUOTE_FAILURES에서 매수가 멈춰야 한다"""
    reset()
    fake = FakeUpbit(cash=1_000_000.0, price=1_000.0)
    up.upbit = fake
    orig_ohlcv = _pyupbit.get_ohlcv
    orig_btc = up.is_btc_panic
    _pyupbit.get_ohlcv = lambda *a, **k: None     # 봉(시세) 조회 연속 실패
    up.is_btc_panic = lambda *a, **k: (False, 0.0)
    up.consecutive_price_failures = 0
    try:
        up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-A", "KRW-B", "KRW-C"])
    finally:
        _pyupbit.get_ohlcv = orig_ohlcv
        up.is_btc_panic = orig_btc
    assert up.consecutive_price_failures >= up.MAX_QUOTE_FAILURES, \
        f"보유 0개인데 실패 카운터 {up.consecutive_price_failures} (기준 {up.MAX_QUOTE_FAILURES})"
    bought = up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-N"])
    assert bought == 0, "시세 장애 상태인데 신규 매수가 나감"
    assert not any(isinstance(c, tuple) and c[0] == "buy" for c in fake.account_calls), fake.account_calls

    # 정상 시세가 들어오면 카운터가 초기화된다
    up.note_quote_success()
    assert up.consecutive_price_failures == 0


def _seed_live_buy_pending(ticker, fake, qty=10.0, price=900.0):
    order = fake.add_order(ticker, "bid", qty, state="wait", identifier=f"SUB-BUY-{ticker}-1")
    up.pending_orders[ticker] = {
        "side": "buy", "qty": qty, "remaining_qty": qty, "filled_qty": 0.0,
        "ts": time.time(), "order_no": order["uuid"], "price_ref": price,
        "avg_price": 0.0, "before_qty": None, "reason": "테스트매수",
        "status": up.ORDER_STATUS_ACCEPTED, "intent_id": f"SUB-BUY-{ticker}-1",
        "is_stop_loss": False, "stop_loss_counted": False,
    }
    return order


def test_stop_loss_cancels_and_confirms_buy_order_first():
    """손절 전 기존 매수 미체결을 실제로 취소하고 종료를 확인한 뒤 매도한다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    quotes({"KRW-Z": 900.0})
    up.bot_managed_qty["KRW-Z"] = 100.0
    order = _seed_live_buy_pending("KRW-Z", fake)
    up.monitor_positions({"KRW-Z": {"qty": 100.0, "avg_price": 1000.0}})
    assert ("cancel", order["uuid"]) in fake.account_calls, f"매수 미체결 취소를 호출하지 않음: {fake.account_calls}"
    assert fake.orders[order["uuid"]]["state"] == "cancel", "취소가 실제로 적용되지 않음"
    assert any(isinstance(c, tuple) and c[0] == "sell" for c in fake.account_calls), \
        f"취소 확인 후 손절 매도가 나가지 않음: {fake.account_calls}"
    assert up.daily_stop_losses == 1, f"손절 집계 {up.daily_stop_losses}"
    assert not up.pending_orders, f"전량 체결 후 pending 잔존: {up.pending_orders}"


def test_stop_loss_proceeds_and_parks_when_buy_cancel_not_confirmed():
    """부이 #310: 취소가 확인되지 않아도 손절은 나가고, 매수 추적은 보존 목록으로 옮겨 잃지 않는다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    fake.cancel_behavior = "fail"
    up.upbit = fake
    quotes({"KRW-Z": 900.0})
    up.bot_managed_qty["KRW-Z"] = 100.0
    order = _seed_live_buy_pending("KRW-Z", fake)
    up.monitor_positions({"KRW-Z": {"qty": 100.0, "avg_price": 1000.0}})
    assert any(isinstance(c, tuple) and c[0] == "sell" for c in fake.account_calls), \
        f"매수 취소 미확인을 이유로 손절이 막힘: {fake.account_calls}"
    parked = up.parked_buy_orders.get("KRW-Z") or {}
    assert parked.get("side") == "buy", f"매수 추적이 보존되지 않음: {up.parked_buy_orders}"
    assert parked.get("order_no") == order["uuid"], "보존한 매수 uuid가 유실됨"
    assert up.daily_stop_losses == 1, f"손절 집계 {up.daily_stop_losses}"


def test_sell_parks_live_buy_pending_instead_of_overwriting():
    """안전망: 취소 확인을 건너뛰는 경로가 생기더라도 매수 pending 추적을 버리지 않고 보존 목록에 남긴다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    quotes({"KRW-Z": 900.0})
    up.bot_managed_qty["KRW-Z"] = 100.0
    order = _seed_live_buy_pending("KRW-Z", fake)
    orig = up.cancel_live_buy_before_sell
    up.cancel_live_buy_before_sell = lambda ticker: True     # 이상 상황 강제(확인 없이 통과)
    try:
        out = up.execute_sell("KRW-Z", 100.0, reason="손절 -10%", avg_price=1000.0, ref_price=900.0)
    finally:
        up.cancel_live_buy_before_sell = orig
    assert out["accepted"] is True, f"손절 매도가 막힘: {out}"
    assert (up.parked_buy_orders.get("KRW-Z") or {}).get("order_no") == order["uuid"], \
        f"매수 추적이 보존되지 않음(덮어쓰기): {up.parked_buy_orders}"
    assert any(isinstance(c, tuple) and c[0] == "sell" for c in fake.account_calls), "매도 주문 미전송"


def test_duplicate_sell_pending_blocks_second_sell_upbit():
    """같은 코인에 살아있는 매도 추적(sell·ask)이 있으면 중복 매도는 막는다(부이 #310)"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    quotes({"KRW-Z": 900.0})
    up.pending_orders["KRW-Z"] = {
        "side": "sell", "qty": 100.0, "remaining_qty": 100.0, "filled_qty": 0.0,
        "ts": time.time(), "order_no": "SL1", "price_ref": 900.0, "avg_price": 1000.0,
        "before_qty": 100.0, "reason": "손절 -10%", "status": up.ORDER_STATUS_ACCEPTED,
        "intent_id": "SUB-SL-Z-1", "is_stop_loss": True, "stop_loss_counted": False,
    }
    out = up.execute_sell("KRW-Z", 100.0, reason="손절 -11%", avg_price=1000.0, ref_price=880.0)
    assert out.get("blocked") is True, f"중복 매도가 차단되지 않음: {out}"
    assert not any(isinstance(c, tuple) and c[0] == "sell" for c in fake.account_calls), "매도 중복 주문을 보냄"
    assert up.pending_orders["KRW-Z"]["order_no"] == "SL1", "기존 매도 추적이 덮어써짐"
    # 거래소 복원 등으로 내부 표기가 'ask'인 매도 추적도 중복 매도로 차단한다
    up.pending_orders["KRW-Z"]["side"] = "ask"
    up.last_order_ts.clear()
    out2 = up.execute_sell("KRW-Z", 100.0, reason="손절 -12%", avg_price=1000.0, ref_price=870.0)
    assert out2.get("blocked") is True, f"ask 매도 추적을 덮어씀: {out2}"


def test_parked_buy_fill_recorded_and_cleared_upbit():
    """보존한 매수 추적은 체결/취소가 확정되면 그때 체결분을 반영하고 정리한다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    quotes({"KRW-Z": 900.0, "KRW-Q": 1000.0})
    order = fake._mk("KRW-Q", "bid", 10.0, identifier="SUB-BUY-Q-1")
    fake._fill(order, 10.0)
    up.parked_buy_orders["KRW-Q"] = {
        "side": "buy", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
        "ts": time.time(), "order_no": order["uuid"], "price_ref": 1000.0, "avg_price": 0.0,
        "before_qty": 0.0, "reason": "t", "status": up.ORDER_STATUS_ACCEPTED,
        "intent_id": "SUB-BUY-Q-1", "is_stop_loss": False, "stop_loss_counted": False,
    }
    done = up.reconcile_parked_buy_orders()
    assert done == 1, "보존 매수 추적 정리 건수"
    assert "KRW-Q" not in up.parked_buy_orders, "종료된 보존 추적이 남음"
    assert abs(float(up.bot_managed_qty.get("KRW-Q", 0)) - 10.0) < 1e-9, "보존 추적의 체결이 반영되지 않음"


def test_balance_missing_coin_needs_two_confirmations_before_liquidation():
    """부이 #310: 잔고 응답에서 코인이 한 번 빠진 것은 '잔고 0'이 아니다(연속 2회여야 수동청산 동기화)"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={}, price=1000.0)   # KRW 행만 내려옴 = 코인 누락
    up.upbit = fake
    quotes({"KRW-M": 1000.0})
    up.bot_managed_qty["KRW-M"] = 5.0
    up.trailing_state["KRW-M"] = {"half_sold": False, "peak_pnl": 1.0}
    cleared = up.sync_manual_liquidations(up.get_all_positions())    # 1회 누락
    assert cleared == 0, "한 번의 응답 누락을 수동청산으로 단정함"
    assert "KRW-M" in up.bot_managed_qty and "KRW-M" in up.trailing_state, "1회 누락으로 포지션·추적 삭제"
    cleared = up.sync_manual_liquidations(up.get_all_positions())    # 2회 연속 누락
    assert cleared == 1, "연속 2회 잔고 0 확인에도 수동청산 동기화가 안 됨"
    assert "KRW-M" not in up.bot_managed_qty
    assert "KRW-M" not in up.trailing_state


def test_empty_balance_response_skips_liquidation_sync():
    """빈 잔고 응답은 '모름' → 수동청산 동기화·포지션 정리를 통째로 건너뛴다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={}, price=1000.0)
    up.upbit = fake
    quotes({"KRW-E": 1000.0})
    fake.get_balances = lambda: []
    up.bot_managed_qty["KRW-E"] = 5.0
    up.trailing_state["KRW-E"] = {"half_sold": False, "peak_pnl": 2.0}
    pos = up.get_all_positions()
    assert pos == {}, f"빈 응답인데 보유로 계산됨: {pos}"
    cleared = up.sync_manual_liquidations(pos)
    assert cleared == 0, "빈 응답으로 수동청산 처리함"
    assert up.balance_zero_confirmed("KRW-E") is False, "빈 응답을 잔고 0 확정으로 봄"
    assert "KRW-E" in up.bot_managed_qty and "KRW-E" in up.trailing_state, "빈 응답으로 상태 삭제"


def test_manual_partial_liquidation_syncs_managed_qty():
    """거래소 잔고 < 봇 관리 수량(미체결 없음) → 봇 관리 수량을 실제 잔고로 동기화, 먼지면 정리"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"P": [30.0, 1000.0]}, price=1000.0)
    up.upbit = fake
    quotes({"KRW-P": 1000.0})
    up.bot_managed_qty["KRW-P"] = 100.0
    up.trailing_state["KRW-P"] = {"half_sold": False, "peak_pnl": 1.0, "entered_at": time.time()}
    cleared = up.sync_manual_liquidations(up.get_all_positions())
    assert cleared == 1, f"부분청산 동기화 건수 {cleared}"
    assert up.bot_managed_qty["KRW-P"] == 30.0, f"봇ᅡ리 {up.bot_managed_qty['KRW-P']} (기대 30.0)"
    assert any("[수동부분청산동기화]" in str(t) for t in up.daily_trades), up.daily_trades
    assert not any(isinstance(c, tuple) and c[0] == "sell" for c in fake.account_calls), "수동 부분청산에 매도 주문"

    # 남은 잔량이 먼지 기준(5,500원) 미만이면 포지션 정리
    up.bot_managed_qty["KRW-P"] = 10.0
    fake.balances["P"] = [2.0, 1000.0]
    up.last_order_ts.clear()
    up.sync_manual_liquidations(up.get_all_positions())
    assert "KRW-P" not in up.bot_managed_qty, "먼지 잔량인데 포지션이 남음"
    assert "KRW-P" not in up.trailing_state


def test_effective_stop_losses_sums_multiple_pending_orders():
    """미집계 손절 주문이 2건 동시에 떠 있으면 둘 다 합산해 신규 매수를 막는다"""
    reset()
    up.daily_stop_losses = 0
    for t in ("KRW-S1", "KRW-S2"):
        up.pending_orders[t] = {
            "side": "sell", "qty": 1.0, "remaining_qty": 1.0, "filled_qty": 0.0,
            "ts": time.time(), "order_no": "", "status": up.ORDER_STATUS_SUBMITTING,
            "is_stop_loss": True, "stop_loss_counted": False,
        }
    assert up.pending_stop_loss_reserve() == 2, up.pending_stop_loss_reserve()
    assert up.get_effective_daily_stop_losses() == 2, up.get_effective_daily_stop_losses()
    up.pending_orders["KRW-S2"]["stop_loss_counted"] = True       # 이미 집계된 1건은 세지 않는다
    assert up.pending_stop_loss_reserve() == 1
    up.pending_orders["KRW-S2"]["stop_loss_counted"] = False

    fake = FakeUpbit(cash=1_000_000.0, price=1_000.0)
    up.upbit = fake
    quotes({"KRW-N": 1_000.0})
    assert up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-N"]) == 0
    assert not any(isinstance(c, tuple) and c[0] == "buy" for c in fake.account_calls)


def test_stop_loss_uses_identifier_when_order_query_fails():
    """pyupbit 개별 조회가 비어도 identifier(서명 조회)로 종료를 확인해 손절이 막히지 않는다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    quotes({"KRW-Z": 900.0})
    up.bot_managed_qty["KRW-Z"] = 100.0
    order = _seed_live_buy_pending("KRW-Z", fake)
    fake.fill_order(order["uuid"], 10.0)          # 실제로는 이미 체결 완료
    orig_q = up.query_upbit_order
    up.query_upbit_order = lambda *a, **k: None    # pyupbit 개별 조회 불가 상황
    try:
        up.monitor_positions({"KRW-Z": {"qty": 100.0, "avg_price": 1000.0}})
    finally:
        up.query_upbit_order = orig_q
    assert any(isinstance(c, tuple) and c[0] == "sell" for c in fake.account_calls), \
        f"identifier 대사 후에도 손절이 막힘: {fake.account_calls}"
    # 매수 체결분이 반영되고, 매도 pending이 그 자리를 이어받는다(추적 유지)
    assert up.bot_managed_qty.get("KRW-Z") == 110.0, up.bot_managed_qty.get("KRW-Z")
    assert up.pending_orders["KRW-Z"]["side"] == "sell"


def test_cancel_wait_is_not_zero_remaining():
    """cancel_wait(취소 진행중)은 아직 종료가 아니다 → 잔량 0으로 보지 않는다(큐 지적 1)"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    o = fake.add_order("KRW-Z", "bid", 10.0, state="cancel_wait", filled=0.0)
    q = up.query_upbit_order(o["uuid"], "buy", 10.0, 900.0)
    assert q is not None, "주문조회 결과 없음"
    assert q.get("cancel_pending") is True, f"cancel_wait을 취소완료로 판단: {q}"
    assert q["remaining_qty"] > 0, f"cancel_wait 잔량을 0으로 정리: {q}"
    o["state"] = "cancel"                      # 취소가 실제로 끝나면 잔량 0이 맞다
    q2 = up.query_upbit_order(o["uuid"], "buy", 10.0, 900.0)
    assert q2["remaining_qty"] == 0.0 and not q2.get("cancel_pending"), f"취소완료 처리 오류: {q2}"


def test_sell_blocked_while_buy_cancel_wait():
    """매수 주문이 cancel_wait에 머물면 매도를 보류하고 매수 추적을 보존한다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    order = _seed_live_buy_pending("KRW-Z", fake)

    def _cancel_wait(uuid):
        o = fake.orders[uuid]
        o["state"] = "cancel_wait"
        o["remaining_volume"] = str(o["volume"])
        return {"uuid": uuid, "state": "cancel_wait"}
    fake.cancel_order = _cancel_wait
    ok = up.cancel_live_buy_before_sell("KRW-Z")
    assert ok is False, "취소 진행중인데 매도 진행 가능으로 반환"
    assert up.pending_orders["KRW-Z"]["side"] == "buy", "매수 추적이 사라짐"
    assert up.pending_orders["KRW-Z"]["order_no"] == order["uuid"]


def test_buy_cancel_unconfirmed_keeps_pending():
    """주문 상세 조회 실패 + 미체결 목록에 없음 + 잔고 기준 없음 → pending 삭제 금지"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    order = _seed_live_buy_pending("KRW-Z", fake)
    # 거래소에서 주문 상세가 사라지고(조회 {}), 미체결 목록에도 안 보이는 상황
    fake.orders.pop(order["uuid"], None)
    fake.order_by_identifier.clear()
    ok = up.cancel_live_buy_before_sell("KRW-Z")
    assert ok is False, "체결량을 모르는데 매도를 진행함"
    assert up.pending_orders["KRW-Z"]["side"] == "buy", "체결량 미확인인데 pending을 삭제함"


def test_buy_cancel_confirmed_by_balance_then_sell():
    """상세 조회가 안 돼도 잔고 변화로 체결이 확정되면 체결 반영 후 추적 정리·매도 진행"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    order = _seed_live_buy_pending("KRW-Z", fake)
    up.pending_orders["KRW-Z"]["before_qty"] = 100.0     # 주문 전 잔고
    fake.balances["Z"] = [110.0, 900.0]                  # 10주 체결됨
    fake.orders.pop(order["uuid"], None)
    fake.order_by_identifier.clear()
    ok = up.cancel_live_buy_before_sell("KRW-Z")
    assert ok is True, "잔고로 체결이 확정됐는데 매도를 막음"
    assert up.bot_managed_qty.get("KRW-Z") == 10.0, f"체결 10주 미반영: {up.bot_managed_qty.get('KRW-Z')}"
    assert "KRW-Z" not in up.pending_orders, "종료가 확정됐는데 pending이 남음"


def test_stale_pending_kept_without_fill_evidence():
    """stale + 계좌 목록에 없음이라도 체결량을 모르면 pending을 지우지 않고 잠금으로 승격"""
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    up.pending_orders["KRW-Q"] = {
        "side": "buy", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
        "ts": time.time() - up.PENDING_STALE_SEC * 3, "order_no": "gone-1", "price_ref": 900.0,
        "avg_price": 0.0, "before_qty": None, "reason": "테스트", "status": up.ORDER_STATUS_ACCEPTED,
        "intent_id": "SUB-B-Q-1",
    }
    capture_stdout(lambda: up.confirm_pending_order("KRW-Q"))
    info = up.pending_orders.get("KRW-Q")
    assert info is not None, "체결량 확인 없이 pending을 삭제함"
    assert info.get("status") == up.ORDER_STATUS_UNCERTAIN, f"불확실 잠금으로 승격되지 않음: {info}"
    assert any("[수동대사필요]" in str(t) for t in up.daily_trades), up.daily_trades


def test_sync_open_orders_preserves_stop_loss_metadata():
    """거래소 미체결 복원에서 봇 손절 매도의 is_stop_loss·intent_id를 보존한다"""
    reset()
    fake = FakeUpbit()
    up.upbit = fake
    sl_id = "SUB-SL-Z-1796000000000-abcd"
    fake.add_order("KRW-Z", "ask", 10.0, state="wait", filled=0.0, identifier=sl_id)
    n = up.sync_open_orders_from_account()
    assert n == 1, f"복원 건수 {n}"
    info = up.pending_orders["KRW-Z"]
    assert info["is_stop_loss"] is True, f"손절 표식 유실: {info}"
    assert info["intent_id"] == sl_id, f"intent_id 유실: {info}"

    # 기존 상태 파일 메타데이터(사유 손절·집계 완료)가 있으면 덮어쓰지 않는다
    reset()
    fake2 = FakeUpbit()
    up.upbit = fake2
    fake2.add_order("KRW-Y", "ask", 5.0, state="wait", identifier="SUB-S-Y-1796000000001-beef")
    up.pending_orders["KRW-Y"] = {
        "side": "sell", "qty": 5.0, "remaining_qty": 5.0, "filled_qty": 0.0, "ts": time.time(),
        "order_no": "old", "price_ref": 900.0, "avg_price": 1000.0, "before_qty": 5.0,
        "reason": "손절 -3.00%", "status": up.ORDER_STATUS_ACCEPTED, "intent_id": "SUB-S-Y-OLD",
        "is_stop_loss": True, "stop_loss_counted": True,
    }
    up.sync_open_orders_from_account()
    info2 = up.pending_orders["KRW-Y"]
    assert info2["is_stop_loss"] is True and info2["stop_loss_counted"] is True, f"기존 메타 유실: {info2}"
    assert info2["reason"] == "손절 -3.00%", f"사유 유실: {info2}"
    assert info2["before_qty"] == 5.0, f"before_qty 유실: {info2}"


def test_stop_loss_sell_identifier_carries_sl_tag():
    """손절 매도 주문 identifier에 -SL- 표식이 실려 재시작 복원에서도 손절을 알아본다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    fake.sell_behavior = "none"       # 미체결로 남겨 identifier를 관찰
    up.upbit = fake
    up.bot_managed_qty["KRW-Z"] = 100.0
    out = up.execute_sell("KRW-Z", 100.0, reason="손절 -3.00%", avg_price=1000.0, ref_price=900.0)
    assert out["accepted"], out
    assert fake.sent_identifiers and "-SL-" in fake.sent_identifiers[-1], \
        f"손절 identifier에 표식 없음: {fake.sent_identifiers}"
    assert up.pending_orders["KRW-Z"]["is_stop_loss"] is True


def test_negative_balance_change_fails_closed_keeps_pending():
    """키링 #242: 잔고가 주문과 반대 방향으로 변하면(new_fill < 0) 종료 확정 금지 → pending 보존·매도 보류"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    order = _seed_live_buy_pending("KRW-Z", fake)
    up.pending_orders["KRW-Z"]["before_qty"] = 100.0
    fake.balances["Z"] = [90.0, 1000.0]      # 매수 주문인데 잔고가 줄었다(수동 매도·다른 주문 혼입 등)
    fake.orders.pop(order["uuid"], None)
    fake.order_by_identifier.clear()

    captured = {}
    out_log = capture_stdout(
        lambda: captured.__setitem__("res", up.reconcile_closed_order_with_balance("KRW-Z", up.pending_orders["KRW-Z"]))
    )
    res = captured["res"]
    assert res == (False, 0.0), f"방향 불일치인데 종료 확정(True)을 반환함: {res}"
    assert "방향불일치" in out_log, f"방향 불일치 로그가 없음: {out_log!r}"

    ok = up.cancel_live_buy_before_sell("KRW-Z")
    assert ok is False, "방향 불일치인데 매도로 진행함"
    assert up.pending_orders["KRW-Z"]["side"] == "buy", "방향 불일치인데 pending을 삭제함"
    assert not any(isinstance(c, tuple) and c[0] == "sell" for c in fake.account_calls), \
        f"매도 주문이 나감: {fake.account_calls}"
    assert up.bot_managed_qty.get("KRW-Z", 0) == 0, "잔고 감소를 매수 체결로 반영함"


def test_negative_balance_change_stale_pending_promoted_uncertain():
    """키링 #242: 방향 불일치는 체결 미확인으로 보고, 오래되면 pending 유지 + uncertain(수동 대사) 승격"""
    reset()
    fake = FakeUpbit(cash=0.0)                # 보유 0 → 주문 전 100 대비 반대 방향
    up.upbit = fake
    up.pending_orders["KRW-N"] = {
        "side": "buy", "qty": 100.0, "remaining_qty": 100.0, "filled_qty": 0.0,
        "ts": time.time() - up.PENDING_STALE_SEC * 3, "order_no": "gone-242", "price_ref": 900.0,
        "avg_price": 0.0, "before_qty": 100.0, "reason": "테스트", "status": up.ORDER_STATUS_ACCEPTED,
        "intent_id": "SUB-B-N-242",
    }
    capture_stdout(lambda: up.confirm_pending_order("KRW-N"))
    info = up.pending_orders.get("KRW-N")
    assert info is not None, "방향 불일치인데 pending을 삭제함"
    assert info.get("status") == up.ORDER_STATUS_UNCERTAIN, f"불확실 잠금으로 승격되지 않음: {info}"
    assert any("[수동대사필요]" in str(t) for t in up.daily_trades), up.daily_trades


def test_zero_balance_change_still_confirms_close():
    """부이 #267: 잔고 변화 0만으로는 종료를 확정하지 않는다(fail-closed·pending 보존)."""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    order = _seed_live_buy_pending("KRW-Z", fake)
    up.pending_orders["KRW-Z"]["before_qty"] = 100.0
    fake.orders.pop(order["uuid"], None)
    fake.order_by_identifier.clear()
    captured = {}
    log = capture_stdout(lambda: captured.__setitem__(
        "res", up.reconcile_closed_order_with_balance("KRW-Z", up.pending_orders["KRW-Z"])))
    assert captured["res"] == (False, 0.0), f"잔고 무변화만으로 종료를 확정함: {captured['res']}"
    assert "종료미확정" in log, f"fail-closed 로그 없음: {log!r}"


def test_scan_stops_when_quote_failure_limit_reached():
    """스캔 중 시세 실패가 MAX_QUOTE_FAILURES에 달하면 남은 후보를 돌지 않고 즉시 중단"""
    reset()
    fake = FakeUpbit(cash=1_000_000.0, price=1_000.0)
    up.upbit = fake
    calls = []
    orig_ohlcv = _pyupbit.get_ohlcv
    orig_btc = up.is_btc_panic
    orig_cool = up.check_btc_crash_cooldown

    def _fail(ticker, interval="minute15", count=60):
        calls.append(ticker)
        return None
    _pyupbit.get_ohlcv = _fail
    up.is_btc_panic = lambda *a, **k: (False, 0.0)
    up.check_btc_crash_cooldown = lambda now_ts=None: 0.0
    up.consecutive_price_failures = 0
    try:
        up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-A", "KRW-B", "KRW-C", "KRW-D", "KRW-E"])
    finally:
        _pyupbit.get_ohlcv = orig_ohlcv
        up.is_btc_panic = orig_btc
        up.check_btc_crash_cooldown = orig_cool
    assert len(calls) == up.MAX_QUOTE_FAILURES, \
        f"실패 한도({up.MAX_QUOTE_FAILURES}) 후에도 후보를 계속 순회: {calls}"
    assert not any(isinstance(c, tuple) and c[0] == "buy" for c in fake.account_calls)


def test_balance_fill_over_remaining_capped_and_warns():
    """큐 #247: 잔고 변화가 주문 수량을 넘으면 남은 수량까지만 반영하고 경고(초과분 봇 귀속 금지)"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    order = _seed_live_buy_pending("KRW-Z", fake, qty=10.0)
    up.pending_orders["KRW-Z"]["before_qty"] = 100.0
    fake.balances["Z"] = [112.0, 1000.0]        # 잔고로는 12개 체결(수동 매수 2개 혼입)
    fake.orders.pop(order["uuid"], None)
    fake.order_by_identifier.clear()
    captured = {}
    log = capture_stdout(lambda: captured.__setitem__(
        "res", up.reconcile_closed_order_with_balance("KRW-Z", up.pending_orders["KRW-Z"])))
    ok, applied = captured["res"]
    assert ok is True, "상한 초과에서 종료 확정을 막음(매도가 영원히 보류됨)"
    assert abs(applied - 10.0) < 1e-9, f"초과분까지 이 주문 체결로 반영: {applied}"
    assert abs(up.bot_managed_qty.get("KRW-Z", 0.0) - 10.0) < 1e-9, f"봇 보유 부풀림: {up.bot_managed_qty}"
    assert abs(float(up.pending_orders.get("KRW-Z", {}).get("filled_qty", 10.0)) - 10.0) < 1e-9
    assert "수량초과경고" in log, f"초과 경고 로그 없음: {log!r}"
    assert any("수량초과경고" in str(t) for t in up.daily_trades), up.daily_trades


def test_balance_overflow_before_sell_proceeds_capped():
    """큐 #247: 손절 전 매수 취소 대사는 상한 초과라도 종료 확인됐으면 상한 반영 후 매도 진행"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    order = _seed_live_buy_pending("KRW-Z", fake, qty=10.0)
    up.pending_orders["KRW-Z"]["before_qty"] = 100.0
    fake.balances["Z"] = [115.0, 1000.0]        # 주문 10개보다 5개 더 늘어 있음
    fake.orders.pop(order["uuid"], None)
    fake.order_by_identifier.clear()
    captured = {}
    log = capture_stdout(lambda: captured.__setitem__("ok", up.cancel_live_buy_before_sell("KRW-Z")))
    assert captured["ok"] is True, "상한 초과에서 매도가 영원히 보류됨(손절 불가)"
    assert abs(up.bot_managed_qty.get("KRW-Z", 0.0) - 10.0) < 1e-9, f"초과분까지 반영: {up.bot_managed_qty}"
    assert "KRW-Z" not in up.pending_orders, "종료 확인됐는데 매수 추적이 남음"
    assert "수량초과경고" in log, f"초과 경고 로그 없음: {log!r}"


def test_balance_fill_within_remaining_not_capped():
    """큐 #247 회귀: 잔고 변화가 주문 남은 수량 이내면 그대로 반영하고 경고하지 않는다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    order = _seed_live_buy_pending("KRW-Z", fake, qty=10.0)
    up.pending_orders["KRW-Z"]["before_qty"] = 100.0
    fake.balances["Z"] = [108.0, 1000.0]        # 10개 중 8개 체결
    fake.orders.pop(order["uuid"], None)
    fake.order_by_identifier.clear()
    captured = {}
    log = capture_stdout(lambda: captured.__setitem__(
        "res", up.reconcile_closed_order_with_balance("KRW-Z", up.pending_orders["KRW-Z"])))
    ok, applied = captured["res"]
    assert ok is True
    assert abs(applied - 8.0) < 1e-9, f"체결량 {applied}"
    assert abs(up.bot_managed_qty.get("KRW-Z", 0.0) - 8.0) < 1e-9
    assert "수량초과경고" not in log, f"정상 체결인데 초과 경고: {log!r}"


def test_confirm_pending_balance_overflow_capped():
    """큐 #247: confirm_pending_order의 잔고 대조 경로도 수량 상한을 지킨다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [100.0, 1000.0]}, price=900.0)
    up.upbit = fake
    order = _seed_live_buy_pending("KRW-Z", fake, qty=10.0)
    up.pending_orders["KRW-Z"]["before_qty"] = 100.0
    fake.balances["Z"] = [125.0, 1000.0]        # 잔고로는 25개 체결로 보이지만 주문은 10개
    fake.orders.pop(order["uuid"], None)
    fake.order_by_identifier.clear()
    captured = {}
    log = capture_stdout(lambda: captured.__setitem__("out", up.confirm_pending_order("KRW-Z")))
    assert abs(up.bot_managed_qty.get("KRW-Z", 0.0) - 10.0) < 1e-9, f"봇 보유 부풀림: {up.bot_managed_qty}"
    assert abs(float(captured["out"].get("filled_qty", 0.0)) - 10.0) < 1e-9, f"반영 수량 {captured['out']}"
    assert "수량초과경고" in log, f"초과 경고 로그 없음: {log!r}"


def test_balance_reconcile_counts_stop_loss_once():
    """큐 #247 회귀: 잔고 대사로 확정된 손절도 daily_stop_losses에 정확히 1회 집계"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [20.0, 1000.0]}, price=900.0)
    up.upbit = fake
    up.pending_orders["KRW-Z"] = {
        "side": "sell", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
        "ts": time.time(), "order_no": "sl-247", "price_ref": 900.0, "avg_price": 1000.0,
        "before_qty": 20.0, "reason": "손절 -3.00%", "status": up.ORDER_STATUS_ACCEPTED,
        "intent_id": "SUB-SL-247", "is_stop_loss": True, "stop_loss_counted": False,
    }
    fake.balances["Z"] = [10.0, 1000.0]          # 20 → 10 : 손절 매도 10개 전량 체결
    captured = {}
    capture_stdout(lambda: captured.__setitem__(
        "res", up.reconcile_closed_order_with_balance("KRW-Z", up.pending_orders["KRW-Z"])))
    ok, applied = captured["res"]
    assert ok is True
    assert abs(applied - 10.0) < 1e-9, f"반영 수량 {applied}"
    assert up.daily_stop_losses == 1, f"잔고 대사 손절 집계 {up.daily_stop_losses}"
    assert up.pending_orders["KRW-Z"]["stop_loss_counted"] is True
    # 같은 주문이 다시 확정돼도 중복 집계하지 않는다
    capture_stdout(lambda: up.count_stop_loss_once(up.pending_orders["KRW-Z"], "KRW-Z", 10.0))
    assert up.daily_stop_losses == 1, f"손절 중복 집계 {up.daily_stop_losses}"


# =====================================================================
# ⑮ 2026-12-01 매정 트레이더 전략집(ATR 1차익절·본절잠금·Zero Lag MACD) + 안전 보완 4건
# =====================================================================
class BarsDF(dict):
    """df['high'/'low'/'close'].iloc[-1]을 지원하는 15분봉 스텁(len은 봉 개수)."""

    def __init__(self, closes, width=2.0):
        super().__init__({
            "open": FakeClose(list(closes)),
            "high": FakeClose([c + width for c in closes]),
            "low": FakeClose([c - width for c in closes]),
            "close": FakeClose(list(closes)),
            "volume": FakeClose([1000.0] * len(closes)),
        })
        self._n = len(closes)

    def __len__(self):
        return self._n


def _scan_stubs(ticker, series, price, width=2.0, exit_r_pct=2.5, real_exit_plan=False):
    """scan_and_buy가 진입 판단까지 도달하도록 필요한 외부 함수를 모두 스텁한다.

    exit_r_pct: 사이징이 쓰는 1h ATR 손절폭(%)을 고정한다. 기본 2.5는 종전 고정 2.8%
      (손절 2.5 + 비용 0.3)과 같은 값이라 금액 산식 검증 기대값이 그대로 유지된다.
      None이면 build_exit_plan이 None(=ATR 실패) → 2.5% 폴백 경로를 탄다.
    real_exit_plan: True면 실제 build_exit_plan(1h ATR 계산)을 쓴다.
    """
    orig = {n: getattr(up, n) for n in (
        "analyze_1h_regime", "is_uptrend_pullback_ready", "get_orderbook_spread_pct",
        "is_btc_panic", "get_adaptive_scale", "is_us_open_volatility_window",
        "calc_wilder_rsi", "is_downtrend_bounce_ready", "check_btc_crash_cooldown",
        "get_orderbook_metrics", "is_night_defense_window")}
    if not real_exit_plan:
        orig["build_exit_plan"] = up.build_exit_plan
        up.build_exit_plan = lambda t, ref_price=None, df=None: (
            None if exit_r_pct is None else
            {"r_pct": float(exit_r_pct), "atr_1h_pct": float(exit_r_pct),
             "target_r": 2.0, "clamped": False})
    orig_ohlcv = _pyupbit.get_ohlcv
    _pyupbit.get_ohlcv = lambda t, interval="minute15", count=60: BarsDF(series, width)
    _pyupbit.get_current_price = lambda t: price
    up.is_btc_panic = lambda threshold_pct=None: (False, 0.0)
    up.check_btc_crash_cooldown = lambda now_ts=None: 0.0
    up.is_us_open_volatility_window = lambda now_kst=None: False
    up.get_orderbook_spread_pct = lambda t: 0.05
    # 호가 지표: 스프레드 0.05% · 매도/매수 잔량 균형 · 매도 1~3호가 원화잔량 충분(3배 커버)
    up.get_orderbook_metrics = lambda t: {
        "spread_pct": 0.05, "ask_qty_5": 10_000.0, "bid_qty_5": 9_000.0, "ask_krw_3": 90_000_000.0}
    up.is_night_defense_window = lambda now=None: False
    up.calc_wilder_rsi = lambda series_, period=14: 45.0
    up.analyze_1h_regime = lambda t: (True, 1.0)
    up.is_uptrend_pullback_ready = lambda df, rsi: (True, -1.5)
    up.get_adaptive_scale = lambda track=None: (1.0, "정상100%")
    up.is_downtrend_bounce_ready = lambda df, rsi: False

    def restore():
        for n, f in orig.items():
            setattr(up, n, f)
        _pyupbit.get_ohlcv = orig_ohlcv
    return restore


def test_atr_tp1_and_zl_macd_helpers():
    reset()
    flat = [{"high": 10_005.0, "low": 9_995.0, "close": 10_000.0} for _ in range(20)]
    assert up.atr_take_profit_pct(flat, 10_000.0) == 2.0, up.atr_take_profit_pct(flat, 10_000.0)
    wide = [{"high": 10_300.0, "low": 9_700.0, "close": 10_000.0} for _ in range(20)]
    assert up.atr_take_profit_pct(wide, 10_000.0) == 5.0, up.atr_take_profit_pct(wide, 10_000.0)
    assert up.atr_take_profit_pct(flat[:5], 10_000.0) is None, "봉 부족인데 ATR 계산"
    ok, reason = up.zerolag_macd_entry_ok([100.0 + i for i in range(10)])
    assert ok and "폴백" in reason, f"데이터 부족은 폴백이어야 함: {reason}"
    overheated = [100 + i * 2.0 for i in range(55)] + [210.0] * 5
    ok2, reason2 = up.zerolag_macd_entry_ok(overheated)
    assert not ok2, f"과열·모멘텀 꺾임을 통과시킴: {reason2}"


def test_scan_entry_filter_passes_and_stores_exit_plan():
    """진입 통과 시 1시간봉 ATR로 손절폭(r_pct)·보유 기준 시각을 함께 고정한다(2R 청산 계획)"""
    reset()
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-MJ", series, price, real_exit_plan=True)
    try:
        bought = up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-MJ"])
    finally:
        restore()
    assert bought == 1, f"모멘텀 상향 종목이 진입하지 못함: {fake.account_calls}"
    st = up.trailing_state.get("KRW-MJ") or {}
    assert 2.0 <= float(st.get("tp1_pct", 0)) <= 5.0, f"ATR 1차 익절 기준 저장 실패: {st}"
    # 15분봉 고저폭 4원(가격 162.5) → 1시간봉 ATR 4원 ≈ 2.46% → 손절폭 2.4~2.5%
    r_pct = float(st.get("r_pct") or 0)
    assert 2.0 <= r_pct <= 3.0, f"진입 시 1h ATR 손절폭이 저장되지 않음: {st}"
    assert abs(float(st.get("atr_1h_pct") or 0) - r_pct) < 0.06, st
    assert st.get("exit_source") == "atr" and st.get("hold_base_ts") == st.get("entered_at"), st
    assert st.get("half_sold") is False and float(st.get("peak_pnl", -1)) == 0.0, st


def test_scan_entry_filter_blocks_overheated():
    reset()
    series = [100 + i * 2.0 for i in range(55)] + [210.0] * 4 + [210.0]
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-OV", series, price)
    try:
        bought = up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-OV"])
    finally:
        restore()
    assert bought == 0, "과열 종목의 모멘텀 꺾임을 통과시킴"
    assert not any(isinstance(c, tuple) and c[0] == "buy" for c in fake.account_calls), fake.account_calls


def test_monitor_uses_stored_r_pct_upbit():
    """monitor: 상태에 고정된 r_pct를 그대로 쓴다(ATR 재조회 없이 손절 -1R / 목표 +2R)"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"T": [100.0, 1000.0]}, price=1035.0)
    up.upbit = fake
    quotes({"KRW-T": 1035.0})
    up.bot_managed_qty["KRW-T"] = 100.0
    up.trailing_state["KRW-T"] = {"half_sold": False, "peak_pnl": 3.0, "entered_at": time.time(),
                                   "hold_base_ts": time.time(), "r_pct": 4.5}
    up.monitor_positions({"KRW-T": {"qty": 100.0, "avg_price": 1000.0}})
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        f"+3.5%(목표 +9%)인데 매도함: {fake.account_calls}"
    assert float(up.trailing_state["KRW-T"]["r_pct"]) == 4.5, "저장된 r_pct가 바뀜"
    quotes({"KRW-T": 1091.0})   # +9.1% >= +9.0% (2R)
    fake.price = 1091.0
    up.monitor_positions({"KRW-T": {"qty": 100.0, "avg_price": 1000.0}})
    sells = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"]
    assert sells and abs(float(sells[0][2]) - 100.0) < 1e-9, \
        f"r_pct 4.5%의 2R(+9%)에 전량 매도가 없음: {fake.account_calls}"


def test_no_trailing_exit_on_legacy_half_sold_position_upbit():
    """+1R 미도달 시 예전 트레일링 바닥(+0.3%) 매도 없음 / +1R 도달 후 +0.5% 이탈 시 본절잠금 매도"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"B": [50.0, 1000.0]}, price=1002.0)
    up.upbit = fake
    quotes({"KRW-B": 1002.0})
    up.bot_managed_qty["KRW-B"] = 50.0
    # +1R(2.5%) 미도달(peak_pnl=1.0) → 예전 trail_floor=0.3으로 팔지 않음
    up.trailing_state["KRW-B"] = {"half_sold": True, "peak_pnl": 1.0, "entered_at": time.time(),
                                   "hold_base_ts": time.time(), "trail_floor": 0.3, "r_pct": 2.5}
    up.monitor_positions({"KRW-B": {"qty": 50.0, "avg_price": 1000.0}})
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        f"+1R 미도달인데 매도됨: {fake.account_calls}"
    st = up.trailing_state.get("KRW-B") or {}
    assert float(st.get("trail_floor", -999)) == 0.3, "기존 트레일링 상태를 임의로 지우지 않는다"
    # +1R(2.5%) 이상 도달(peak_pnl=4.0) → 본절잠금(+0.5%) 활성화 후 +0.2% 이탈 시 전량 매도
    up.trailing_state["KRW-B"]["peak_pnl"] = 4.0
    up.monitor_positions({"KRW-B": {"qty": 50.0, "avg_price": 1000.0}})
    sells = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"]
    assert len(sells) == 1 and sells[0][1] == "KRW-B", f"+1R 본절잠금 매도 누락: {fake.account_calls}"


def test_open_risk_snapshot_uses_dynamic_r_pct_and_reconcile_unresolved_pnl():
    """동시위험 합산이 보유 코인의 동적 r_pct를 쓰고, 미반영 잠금은 재조회로 당일 해제된다"""
    reset()
    up.bot_managed_qty["KRW-R"] = 10.0
    up.trailing_state["KRW-R"] = {"entry_krw": 100_000.0, "r_pct": 6.0}
    snap = up.open_risk_snapshot({"KRW-R": {"qty": 10.0, "avg_price": 10_000.0}})
    # 100,000 * (6.0 + 0.30)% = 6,300원 (고정 2.8%면 2,800원이었을 것)
    assert abs(snap["risk_krw"] - 6300.0) < 1e-6, f"동적 r_pct 미반영: {snap}"

    # pnl_unresolved_block_buys 당일 재조회 해제
    fake = FakeUpbit(cash=0.0, balances={}, price=1000.0)
    fake.get_order = lambda t, state="done": (
        [{"side": "ask", "executed_volume": "10", "avg_price": "1100", "trades": []}]
        if t == "KRW-U" and state == "done" else []
    )
    up.upbit = fake
    up.mark_pnl_unresolved("KRW-U", "sell", 10.0, 0.0, 1000.0)
    assert up.pnl_unresolved_block_buys is True
    assert up.reconcile_unresolved_pnl(force=True) is True
    assert up.pnl_unresolved_block_buys is False
    assert abs(up.daily_realized_pnl_krw - 989.5) < 1e-6, f"보정 손익 오류: {up.daily_realized_pnl_krw}"


def test_zero_balance_change_keeps_pending_in_confirm_upbit():
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Z": [10.0, 900.0]}, price=900.0)
    up.upbit = fake
    order = _seed_live_buy_pending("KRW-Z", fake, qty=10.0, price=900.0)
    up.pending_orders["KRW-Z"]["before_qty"] = 10.0
    up.pending_orders["KRW-Z"]["ts"] = time.time() - up.PENDING_STALE_SEC * 3
    fake.orders.pop(order["uuid"], None)
    fake.order_by_identifier.clear()
    out = capture_stdout(lambda: up.confirm_pending_order("KRW-Z"))
    info = up.pending_orders.get("KRW-Z")
    assert info is not None, "잔고 무변화를 종료로 단정해 pending 삭제"
    assert info["status"] == up.ORDER_STATUS_UNCERTAIN, f"불확실/수동 대사로 가지 않음: {info}"
    assert float(up.bot_managed_qty.get("KRW-Z", 0) or 0) == 0.0, "체결 없이 보유 반영"
    assert out is None or True


def test_cap_balance_fill_fail_closed_unknown_qty_upbit():
    reset()
    fake = FakeUpbit(cash=0.0, balances={"X": [5.0, 1000.0]}, price=1000.0)
    up.upbit = fake
    info = {"side": "buy", "remaining_qty": 5.0, "filled_qty": 0.0, "before_qty": 0.0,
            "order_no": "U-X", "price_ref": 1000.0, "status": up.ORDER_STATUS_ACCEPTED}
    assert up.cap_balance_fill("KRW-X", info, "buy", 5.0) == (False, 0), \
        "주문 수량 상한 미상인데 잔고 변화를 인정"
    res = up.reconcile_closed_order_with_balance("KRW-X", info)
    assert res == (False, 0.0), f"상한 미상인데 종료/체결 확인: {res}"
    assert float(up.bot_managed_qty.get("KRW-X", 0) or 0) == 0.0


def test_guard_pending_overwrite_blocks_active_order_upbit():
    reset()
    up.pending_orders["KRW-G"] = {
        "side": "buy", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
        "ts": time.time(), "order_no": "U-1", "price_ref": 1000.0, "avg_price": 0.0,
        "before_qty": 0.0, "reason": "x", "status": up.ORDER_STATUS_ACCEPTED,
        "intent_id": "SUB-OLD", "is_stop_loss": False, "stop_loss_counted": False,
    }
    assert up.guard_pending_overwrite("KRW-G", "buy", "SUB-NEW") is False, "활성 주문 덮어쓰기 허용"
    assert up.guard_pending_overwrite("KRW-G", "buy", "SUB-OLD") is True, "같은 intent 재진입 차단"
    assert up.pending_orders["KRW-G"]["order_no"] == "U-1"
    # 잔량 0 + 잠금 아님 = 끝난 기록 → 진행 가능
    up.pending_orders["KRW-G"]["remaining_qty"] = 0.0
    assert up.guard_pending_overwrite("KRW-G", "buy", "SUB-NEW2") is True
    # uncertain 잠금은 잔량 0이어도 살아있는 주문
    up.pending_orders["KRW-G"]["status"] = up.ORDER_STATUS_UNCERTAIN
    assert up.guard_pending_overwrite("KRW-G", "buy", "SUB-NEW3") is False, "uncertain 잠금 덮어씀"


def test_balance_parse_error_preserves_position_state():
    reset()
    fake = FakeUpbit(cash=0.0, balances={"BB": [10.0, 1000.0]}, price=1000.0)
    up.upbit = fake
    rows = fake.get_balances()
    for r in rows:
        if r["currency"] == "BB":
            r["balance"] = "oops"          # 비정상 행
    fake.get_balances = lambda: rows
    up.bot_managed_qty["KRW-BB"] = 10.0
    up.trailing_state["KRW-BB"] = {"half_sold": False, "peak_pnl": 1.0, "tp1_pct": 3.0}
    pos = capture_stdout(lambda: None) or up.get_all_positions()
    assert "KRW-BB" not in pos, f"비정상 행이 보유로 잡힘: {pos}"
    assert "KRW-BB" in up.BALANCE_PARSE_ERROR_TICKERS, "파싱 실패 코인 기록 없음"
    up.sync_manual_liquidations(pos)
    assert float(up.bot_managed_qty.get("KRW-BB", 0) or 0) == 10.0, \
        f"잔고 파싱 실패로 봇 관리 수량을 지움: {up.bot_managed_qty}"
    assert "KRW-BB" in up.trailing_state, "잔고 파싱 실패로 트레일링 상태를 지움"


def test_daily_summary_written_to_file_without_smtp_upbit():
    reset()
    class _NoSMTP:
        def __init__(self, *a, **k):
            raise AssertionError("일일정산에서 SMTP를 열었습니다(메일 발송 중지 위반)")
    orig = {
        "smtp": up.smtplib, "log": up.LOG_DIR, "flag": up.EMAIL_SENDING_ENABLED,
        "dry": up.DRY_RUN, "mail": (up.NAVER_EMAIL, up.NAVER_APP_PW, up.REPORT_TO_EMAIL),
    }
    tmp = tempfile.mkdtemp(prefix="upbit_summary_")
    up.LOG_DIR = pathlib.Path(tmp)
    up.smtplib = types.SimpleNamespace(SMTP=_NoSMTP)
    up.NAVER_EMAIL, up.NAVER_APP_PW, up.REPORT_TO_EMAIL = "a@b.c", "pw", "a@b.c"
    up.EMAIL_SENDING_ENABLED = False
    up.DRY_RUN = False
    try:
        up.daily_trades.append("09:00 [체결] BUY KRW-X 1.0")
        up.send_daily_summary({"KRW-X": {"qty": 1.0, "avg_price": 1000.0}})
        path = pathlib.Path(tmp) / f"daily_summary_upbit_{up.now_kst().strftime('%Y-%m-%d')}.md"
        assert path.exists(), "일일정산 파일이 생성되지 않음"
        text = path.read_text(encoding="utf-8")
        assert "업비트 자동매매 일일정산" in text and "KRW-X" in text, text[:200]
    finally:
        up.smtplib = orig["smtp"]
        up.LOG_DIR = orig["log"]
        up.EMAIL_SENDING_ENABLED = orig["flag"]
        up.DRY_RUN = orig["dry"]
        up.NAVER_EMAIL, up.NAVER_APP_PW, up.REPORT_TO_EMAIL = orig["mail"]


class BarsAt:
    """open/high/low/close/volume 리스트를 .iloc로 흉내내는 15분봉 스텁(확정봉[-2] 검증용)."""

    def __init__(self, **cols):
        self._cols = {k: FakeClose(list(v)) for k, v in cols.items()}

    def __getitem__(self, key):
        return self._cols[key]

    def __len__(self):
        return len(next(iter(self._cols.values())))


def _trk_entry(ticker, track="A", entry_krw=125_000):
    up.trailing_state[ticker] = {"half_sold": False, "peak_pnl": 0.0, "entered_at": time.time(),
                                 "track": track, "entry_krw": float(entry_krw)}


# =====================================================================
# ⑰ 개선 1~3순위 (트랙 분리 · 100만 원/B안 · BTC 쿨다운 · 확정봉)
# =====================================================================
def test_track_outcomes_isolated():
    """1순위: 한 트랙의 2연패·승률 미달이 다른 트랙의 진입 비중을 줄이지 않는다."""
    reset()
    tmp = tempfile.mkdtemp(prefix="upbit_log_")
    old_log = up.LOG_DIR
    up.LOG_DIR = pathlib.Path(tmp)
    try:
        _trk_entry("KRW-TA1", "A")
        _trk_entry("KRW-TA2", "A")
        up.record_learning_outcome("KRW-TA1", -1, "손절")          # 트랙은 trailing_state에서 읽는다
        up.record_learning_outcome("KRW-TA2", -1, "손절")
    finally:
        up.LOG_DIR = old_log
    assert up.recent_outcomes_a == [-1, -1], up.recent_outcomes_a
    assert up.recent_outcomes_b == [], up.recent_outcomes_b
    assert up.recent_outcomes == [-1, -1], up.recent_outcomes
    assert up.get_adaptive_scale("A")[0] == 0.5, "A 트랙 2연패인데 방어 50% 미적용"
    assert up.get_adaptive_scale("B")[0] == 1.0, "A의 2연패가 B의 비중을 깎음(트랙 미분리)"
    # B 트랙만 승률 20% → B만 방어, A는 3연승으로 정상 복귀
    up.recent_outcomes_b.extend([1, -1, -1, -1, -1])
    up.recent_outcomes_a.clear()
    up.recent_outcomes_a.extend([1, 1, 1])
    assert up.get_adaptive_scale("A")[0] == 1.0, up.get_adaptive_scale("A")
    assert up.get_adaptive_scale("B")[0] == 0.5, "B 승률 20%인데 방어 미적용"
    # 트랙 기록이 없는 새 트랙은 전체 기록을 빌려오지 않고 정상 100%로 시작
    up.recent_outcomes.clear()
    up.recent_outcomes.extend([-1, -1])
    up.recent_outcomes_b.clear()
    assert up.get_adaptive_scale(up.TRACK_B)[0] == 1.0, "기록 없는 트랙이 다른 기록으로 축소됨"


def test_track_state_saved_and_restored():
    """1순위: 트랙별 성과와 BTC 쿨다운이 상태 파일에 저장되고 재시작 때 복원된다."""
    reset()
    up.recent_outcomes_a = [-1, -1]
    up.recent_outcomes_b = [1, -1, 1]
    up.btc_cooldown_until = time.time() + 600
    up.save_state(up.today_kst_str())
    data = read_state()
    assert data.get("recent_outcomes_a") == [-1, -1], data.get("recent_outcomes_a")
    assert data.get("recent_outcomes_b") == [1, -1, 1], data.get("recent_outcomes_b")
    assert float(data.get("btc_cooldown_until") or 0) > time.time(), data.get("btc_cooldown_until")
    # 재시작(상태 파일 → 메모리) 복원 확인: 첫 순회 저장 직전에 빠져나온다
    up.recent_outcomes_a = []
    up.recent_outcomes_b = []
    up.btc_cooldown_until = 0.0
    up.upbit = FakeUpbit(cash=1_000_000.0, price=1_000.0)
    _pyupbit.get_current_price = lambda t: 1_000.0
    _pyupbit.get_ohlcv = lambda t, interval="minute15", count=60: FakeDF(1_000.0)
    up.calc_wilder_rsi = lambda series, period=14: 80.0
    old_top = up.get_top_krw_tickers
    up.get_top_krw_tickers = lambda top_n=10: []
    old_save = up.save_state

    def _save(day):
        raise StopRun()

    up.save_state = _save
    try:
        up.run_bot()
    except StopRun:
        pass
    finally:
        up.save_state = old_save
        up.get_top_krw_tickers = old_top
    assert up.recent_outcomes_a == [-1, -1], f"트랙 A 성과 복원 실패: {up.recent_outcomes_a}"
    assert up.recent_outcomes_b == [1, -1, 1], f"트랙 B 성과 복원 실패: {up.recent_outcomes_b}"
    assert up.btc_cooldown_active(), "BTC 쿨다운이 재시작 후 사라짐"


def test_exit_summary_has_track_and_net_pnl():
    """1순위: 전량 청산 시 [청산요약] 1줄(트랙·진입/청산가·보유분·사유·순손익)을 남긴다."""
    reset()
    tmp = tempfile.mkdtemp(prefix="upbit_exit_")
    old_log = up.LOG_DIR
    up.LOG_DIR = pathlib.Path(tmp)
    try:
        fake = FakeUpbit(cash=0.0, balances={"S": [10.0, 1000.0]}, price=970.0)
        up.upbit = fake
        quotes({"KRW-S": 970.0})
        up.bot_managed_qty["KRW-S"] = 10.0
        up.trailing_state["KRW-S"] = {"half_sold": False, "peak_pnl": 1.0,
                                      "entered_at": time.time() - 600, "track": "B", "tp1_pct": 3.0}
        out = capture_stdout(lambda: up.monitor_positions({"KRW-S": {"qty": 10.0, "avg_price": 1000.0}}))
    finally:
        up.LOG_DIR = old_log
    assert "[청산요약] KRW-S [Track=B]" in out, out[-800:]
    assert "진입 1,000.0 → 청산 970.0" in out, out[-800:]
    assert "보유 10분" in out, out[-800:]
    assert "사유=손절 -1R -3.00%" in out, out[-800:]
    # 평가 -300원 - 왕복수수료 9.85원 = -309.85원 → -310원 (-3.10%)
    assert "순손익 -310원 (-3.10%)" in out, out[-800:]
    log_path = pathlib.Path(tmp) / "upbit_exit_log.jsonl"
    assert log_path.exists(), "청산 요약 jsonl 미기록"
    row = json.loads(log_path.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert row["ticker"] == "KRW-S" and row["track"] == "B" and row["reason"].startswith("손절")
    assert abs(float(row["net_krw"]) + 309.85) < 0.05, row["net_krw"]


def test_seed_1m_risk_budget_and_third_entry_discount():
    """2순위: 100만 원 시드 → 1회 125,000원, 보유+미체결 2개 이상이면 3번째는 62,500원."""
    reset()
    assert up.UPBIT_SEED_KRW == 1_000_000, up.UPBIT_SEED_KRW
    assert abs(up.TOTAL_RISK_PCT - 2.8) < 1e-9, up.TOTAL_RISK_PCT
    assert up.risk_budget_cap() == 125_000, up.risk_budget_cap()
    assert up.risk_entry_floor_krw() == 125_000, up.risk_entry_floor_krw()
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-K1", series, price)
    try:
        assert up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-K1"]) == 1, fake.account_calls
    finally:
        restore()
    buys = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"]
    assert buys and abs(float(buys[0][2]) - 125_000) <= 1, buys
    st = up.trailing_state.get("KRW-K1") or {}
    assert st.get("track") == "A", f"트랙 A 미기록: {st}"
    assert abs(float(st.get("entry_krw") or 0) - 125_000) <= 1, st

    # 보유 2개 → 3번째 진입은 50% 할인(62,500원), 총 예상손실 8,750원 = 0.875%
    reset()
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    up.bot_managed_qty.update({"KRW-P1": 0.1, "KRW-P2": 0.1})
    _trk_entry("KRW-P1", "A", 125_000)
    _trk_entry("KRW-P2", "A", 125_000)
    managed = {"KRW-P1": {"qty": 0.1, "avg_price": 1_250_000.0},
               "KRW-P2": {"qty": 0.1, "avg_price": 1_250_000.0}}
    restore = _scan_stubs("KRW-K3", series, price)
    try:
        assert up.scan_and_buy(managed, {}, 1_000_000, tickers=["KRW-K3"]) == 1, fake.account_calls
    finally:
        restore()
    buys = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"]
    assert buys and abs(float(buys[0][2]) - 62_500) <= 1, buys
    snap = up.open_risk_snapshot(managed)
    assert snap["count"] == 3, f"보유 2 + 신규 1 = 3개여야 함: {snap}"
    assert abs(snap["amount_krw"] - 312_500) < 1e-6, snap
    assert abs(snap["risk_krw"] - snap["cap_krw"]) < 0.01, snap   # 312,500 × 2.8% = 8,750원(0.875%)


def test_concurrent_risk_cap_blocks_new_buys():
    """2순위: 보유+미체결 예상손실이 계좌 0.875%(8,750원)를 채우면 신규 매수를 차단한다."""
    reset()
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    up.bot_managed_qty.update({"KRW-P1": 0.1, "KRW-P2": 0.1})
    _trk_entry("KRW-P1", "A", 156_250)   # 4,375원씩 = 이미 8,750원(상한) 도달
    _trk_entry("KRW-P2", "A", 156_250)
    managed = {"KRW-P1": {"qty": 0.1, "avg_price": 1_562_500.0},
               "KRW-P2": {"qty": 0.1, "avg_price": 1_562_500.0}}
    restore = _scan_stubs("KRW-K4", series, price)
    try:
        out = capture_stdout(lambda: up.scan_and_buy(managed, {}, 1_000_000, tickers=["KRW-K4"]))
    finally:
        restore()
    assert "[동시위험한도]" in out, out[-600:]
    assert not any(isinstance(c, tuple) and c[0] == "buy" for c in fake.account_calls), fake.account_calls


def test_btc_crash_cooldown_20min_blocks_buys_only():
    """3순위: BTC 15분봉 -1.5% 이하 급락 확인 → 20분 쿨다운(신규 매수만 차단, 손절 매도는 정상)."""
    reset()
    orig_ohlcv = _pyupbit.get_ohlcv
    _pyupbit.get_ohlcv = lambda t, interval="minute15", count=3: BarsAt(open=[100.0, 100.0],
                                                                         close=[100.0, 98.0])
    try:
        remaining = up.check_btc_crash_cooldown()
    finally:
        _pyupbit.get_ohlcv = orig_ohlcv
    assert 1100 <= remaining <= 1200, remaining
    assert up.btc_cooldown_active(), "쿨다운이 걸리지 않음"
    assert float(read_state().get("btc_cooldown_until") or 0) > time.time(), "쿨다운 미저장"
    # 쿨다운 중 신규 매수는 전면 차단
    fake = FakeUpbit(cash=1_000_000.0, price=1_000.0)
    up.upbit = fake
    out = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-C1"]))
    assert "[BTC쿨다운]" in out and "남은" in out, out[-500:]
    assert not any(isinstance(c, tuple) and c[0] == "buy" for c in fake.account_calls), fake.account_calls
    # 보유 포지션의 손절 매도는 쿨다운과 무관하게 정상 동작
    quotes({"KRW-D1": 960.0})
    up.bot_managed_qty["KRW-D1"] = 10.0
    up.trailing_state["KRW-D1"] = {"half_sold": False, "peak_pnl": 0.0,
                                   "entered_at": time.time(), "track": "A"}
    up.monitor_positions({"KRW-D1": {"qty": 10.0, "avg_price": 1000.0}})
    assert any(isinstance(c, tuple) and c[0] == "sell" for c in fake.account_calls), \
        f"쿨다운 중 손절 매도가 막힘: {fake.account_calls}"
    # 만료 후에는 다시 매수 가능
    assert not up.btc_cooldown_active(now_ts=time.time() + 1300), "쿨다운이 만료되지 않음"


def test_entry_indicators_use_confirmed_bar():
    """3순위(B안): 진입 지표가 진행 중인 봉(-1)이 아니라 확정봉(-2) 기준으로 계산된다."""
    reset()
    # (1) 눌림: 확정봉(-2)은 -1.0% 눌림, 진행봉(-1)은 +68% 급등 스파이크 → 확정봉 기준으로 통과해야 함
    highs = [100.0] * 9 + [120.0, 300.0]
    closes = [100.0] * 8 + [118.0, 118.8, 200.0]
    df = BarsAt(high=highs, close=closes, low=[c - 1 for c in closes], volume=[1000.0] * 11)
    ok, pct = up.is_uptrend_pullback_ready(df, 50.0)
    assert ok and abs(pct + 1.0) < 0.05, f"확정봉 눌림(-1.0%)을 못 읽음: ok={ok} pct={pct}"
    # (2) 반등: 확정봉은 직전봉 고가를 회복했지만 진행봉은 급락 → 확정봉 기준 통과
    n = 30
    closes2 = [100.0] * n
    closes2[-2], closes2[-1] = 100.5, 95.0
    highs2 = [99.0] * n
    highs2[-2] = 100.0
    vols = [1000.0] * n
    vols[-2] = 1500.0
    df2 = BarsAt(high=highs2, close=closes2, low=[c - 1 for c in closes2], volume=vols)
    orig_rsi = up.calc_wilder_rsi
    up.calc_wilder_rsi = lambda series, period=14: 30.0
    try:
        assert up.is_downtrend_bounce_ready(df2, 34.0) is True, "확정봉 반등 양봉을 못 읽음"
    finally:
        up.calc_wilder_rsi = orig_rsi
    # (3) ATR(1차 익절): 진행봉(-1)의 폭발적 변동은 제외하고 확정봉까지만 계산
    n = 60
    base = [10_200.0 - i for i in range(n)]   # 완만한 하락(Zero Lag MACD 과열 아님 → 진입 허용)
    hs = [c + 5 for c in base]
    ls = [c - 5 for c in base]
    hs[-1], ls[-1] = 20_000.0, 5_000.0
    df3 = BarsAt(high=hs, low=ls, close=base)
    ok3, tp1, note = up.upbit_entry_strategy_check(df3, base[-1])
    bars_confirmed = [{"high": hs[i], "low": ls[i], "close": base[i]} for i in range(n - 1)]
    assert ok3 is True, note
    assert abs(tp1 - up.atr_take_profit_pct(bars_confirmed, base[-1])) < 1e-9, \
        f"ATR이 진행봉을 포함함: tp1={tp1}"
    assert tp1 == up.TP1_MIN_PCT, f"진행봉 폭발이 ATR 1차 익절에 섞임: {tp1}"


def test_balance_parse_error_not_marked_seen_upbit():
    """부이 #324: 잔고 파싱에 실패한 코인은 '응답에 있었던 코인(잔고 0)'으로 기록하지 않는다."""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"OK": [5.0, 1000.0], "BAD": [10.0, 1000.0]}, price=1000.0)
    up.upbit = fake
    up.bot_managed_qty["KRW-BAD"] = 10.0
    up.trailing_state["KRW-BAD"] = {"half_sold": False, "peak_pnl": 1.0}
    quotes({"KRW-OK": 1000.0, "KRW-BAD": 1000.0})
    rows = fake.get_balances()
    for r in rows:
        if r["currency"] == "BAD":
            r["balance"] = "oops"     # 평단·수량 파싱 실패
    fake.get_balances = lambda: rows
    pos = up.get_all_positions()
    assert "KRW-BAD" in up.BALANCE_PARSE_ERROR_TICKERS, "파싱 실패 코인 기록 없음"
    assert "KRW-OK" in up.BALANCE_SEEN_TICKERS, "정상 파싱 코인이 seen에 없음"
    assert "KRW-BAD" not in up.BALANCE_SEEN_TICKERS, "파싱 실패 코인을 '응답에 있었던 코인'으로 기록"
    assert up.balance_zero_confirmed("KRW-BAD") is False, "파싱 실패를 잔고 0 확정으로 오인"
    up.sync_manual_liquidations(pos)
    assert float(up.bot_managed_qty.get("KRW-BAD") or 0) == 10.0, "파싱 실패로 보유·손절 감시가 끊김"


def test_parked_buy_reconcile_persists_state_upbit():
    """부이 #324: 보존 매수 대사에서 체결 반영·정리 직후 save_state로 즉시 저장(재시작 이중 반영 방지)."""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"Q": [0.0, 0.0]}, price=1000.0)
    up.upbit = fake
    order = fake._mk("KRW-Q", "bid", 10.0, identifier="SUB-BUY-Q-2")
    fake._fill(order, 10.0)
    up.parked_buy_orders["KRW-Q"] = {
        "side": "buy", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
        "ts": time.time(), "order_no": order["uuid"], "price_ref": 1000.0, "avg_price": 0.0,
        "before_qty": 0.0, "reason": "t", "status": up.ORDER_STATUS_ACCEPTED,
        "intent_id": "SUB-BUY-Q-2", "is_stop_loss": False, "stop_loss_counted": False,
    }
    up.save_state(up.today_kst_str())
    done = up.reconcile_parked_buy_orders()
    assert done == 1, "보존 매수 추적 정리 실패"
    data = read_state()
    assert abs(float((data.get("bot_managed_qty") or {}).get("KRW-Q", 0)) - 10.0) < 1e-9, \
        "체결 반영이 상태 파일에 즉시 저장되지 않음(재시작 시 이중 반영 위험)"
    assert "KRW-Q" not in (data.get("parked_buy_orders") or {}), "종료된 보존 추적이 상태 파일에 남음"


def test_sell_duplicate_guard_side_normalized_upbit():
    """부이 #324: 매도 중복 차단은 side가 sell/ask일 때만. bid·빈 값은 매도로 오인하지 않는다."""
    reset()

    def seed(side):
        up.pending_orders.clear()
        up.parked_buy_orders.clear()
        up.pending_orders["KRW-G"] = {
            "side": side, "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
            "ts": time.time(), "order_no": "U-9", "price_ref": 1000.0, "avg_price": 0.0,
            "before_qty": 0.0, "reason": "x", "status": up.ORDER_STATUS_ACCEPTED,
            "intent_id": "SUB-OLD-9", "is_stop_loss": False, "stop_loss_counted": False,
        }

    seed("ask")
    assert up.has_active_pending_order("KRW-G", side="sell") is True, "ask 매도 추적을 매도로 못 봄"
    seed("ask")
    assert up.guard_pending_overwrite("KRW-G", "sell", "SUB-NEW") is False, "ask 매도 추적을 중복 매도로 못 막음"
    seed("sell")
    assert up.guard_pending_overwrite("KRW-G", "sell", "SUB-NEW") is False, "sell 매도 중복 차단 실패"
    seed("bid")
    assert up.guard_pending_overwrite("KRW-G", "sell", "SUB-NEW") is True, "bid(매수)를 매도로 오인해 손절을 막음"
    assert (up.parked_buy_orders.get("KRW-G") or {}).get("side") == "buy", "bid 매수 추적이 보존되지 않음"
    seed("")
    assert up.guard_pending_overwrite("KRW-G", "sell", "SUB-NEW") is True, "빈 side를 매도로 오인해 손절을 막음"
    seed("bid")
    assert up.has_live_buy_pending("KRW-G") is True, "bid 매수 미체결을 매수로 못 봄"


def test_parked_buy_warning_not_spammed_upbit():
    """부이 #324: 30분 경과 [수동대사필요] 경고는 매 순회가 아니라 10분에 1회만."""
    reset()
    up.parked_buy_orders["KRW-W"] = {
        "side": "buy", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
        "ts": time.time() - up.PENDING_STALE_SEC * 3, "order_no": "", "price_ref": 1000.0,
        "avg_price": 0.0, "before_qty": None, "reason": "t", "status": up.ORDER_STATUS_ACCEPTED,
        "intent_id": "SUB-BUY-W", "is_stop_loss": False, "stop_loss_counted": False,
    }
    out1 = capture_stdout(up.reconcile_parked_buy_orders)
    out2 = capture_stdout(up.reconcile_parked_buy_orders)
    assert out1.count("[수동대사필요]") == 1, f"첫 경고가 1회가 아님: {out1[-500:]}"
    assert out2.count("[수동대사필요]") == 0, f"같은 경고가 순회마다 반복됨: {out2[-500:]}"
    assert "수동 대사 대기" in out2, out2[-300:]
    assert float(up.parked_buy_orders["KRW-W"].get("warned_uncertain_ts") or 0) > 0, "경고 시각 미기록"


def test_empty_or_partial_balance_resets_missing_streak_upbit():
    """부이 #327: '누락 → 빈 응답 → 누락'을 연속 2회로 합산하지 않는다(빈·불완전 응답 시 카운트 초기화)."""
    reset()
    fake = FakeUpbit(cash=0.0, balances={}, price=1000.0)
    up.upbit = fake
    quotes({"KRW-R": 1000.0})
    up.bot_managed_qty["KRW-R"] = 5.0
    up.trailing_state["KRW-R"] = {"half_sold": False, "peak_pnl": 1.0}
    orig_balances = fake.get_balances
    # ① 1회 누락 → 연속 카운트 1
    up.sync_manual_liquidations(up.get_all_positions())
    assert up.BALANCE_MISSING_STREAK.get("KRW-R") == 1, up.BALANCE_MISSING_STREAK
    # ② 빈 응답 → 확정 불가 + 카운트 초기화
    fake.get_balances = lambda: []
    pos = up.get_all_positions()
    assert up.BALANCE_SNAPSHOT_OK is False, "빈 응답을 유효 스냅샷으로 봄"
    assert up.BALANCE_MISSING_STREAK.get("KRW-R", 0) == 0, "빈 응답에서 누락 연속 카운트가 이어짐"
    assert up.sync_manual_liquidations(pos) == 0
    assert "KRW-R" in up.bot_managed_qty
    # ③ 다시 누락 1회 → 아직 1회(연속 2회 아님) → 수동청산 확정 금지
    fake.get_balances = orig_balances
    up.sync_manual_liquidations(up.get_all_positions())
    assert up.BALANCE_MISSING_STREAK.get("KRW-R") == 1, up.BALANCE_MISSING_STREAK
    assert up.balance_zero_confirmed("KRW-R") is False, "빈 응답을 사이에 둔 누락 2회를 연속으로 오인"
    assert "KRW-R" in up.bot_managed_qty and "KRW-R" in up.trailing_state
    # ④ 불완전 응답(통화 누락·파싱 실패 행)도 같은 규칙
    up.sync_manual_liquidations(up.get_all_positions())   # 2회 연속 누락 → 정리
    assert "KRW-R" not in up.bot_managed_qty
    up.bot_managed_qty["KRW-R"] = 5.0
    up.trailing_state["KRW-R"] = {"half_sold": False, "peak_pnl": 1.0}
    up.BALANCE_MISSING_STREAK.clear()
    up.get_all_positions()
    assert up.BALANCE_MISSING_STREAK.get("KRW-R") == 1
    rows = [{"currency": "", "balance": "1", "locked": "0", "avg_buy_price": "1"}]
    fake.get_balances = lambda: rows
    up.get_all_positions()
    assert up.BALANCE_SNAPSHOT_OK is False, "통화 누락 행이 섞인 응답을 유효로 봄"
    assert up.BALANCE_MISSING_STREAK.get("KRW-R", 0) == 0, "불완전 응답에서 누락 연속 카운트가 이어짐"
    fake.get_balances = orig_balances


def test_parked_uncertain_expires_after_2h_upbit():
    """부이 #337-1·키링 #336-2: 2시간이 지나도 자동 pop하지 않고 수동 대사 이관으로 남긴다."""
    reset()
    fake = FakeUpbit(cash=0.0, balances={}, price=1000.0)
    up.upbit = fake
    base = {"side": "buy", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
            "order_no": "", "price_ref": 1000.0, "avg_price": 0.0, "before_qty": None,
            "reason": "t", "status": up.ORDER_STATUS_UNCERTAIN,
            "intent_id": "SUB-BUY-U", "is_stop_loss": False, "stop_loss_counted": False}
    up.parked_buy_orders["KRW-U1"] = dict(base, ts=time.time() - 7300)
    up.parked_buy_orders["KRW-U2"] = dict(base, ts=time.time() - 60)     # 아직 2시간 미만
    up.save_state(up.today_kst_str())
    orig = up.reconcile_closed_order_with_balance
    up.reconcile_closed_order_with_balance = lambda t, info: (False, 0.0)   # 잔고 대사 실패
    try:
        out = capture_stdout(up.reconcile_parked_buy_orders)
    finally:
        up.reconcile_closed_order_with_balance = orig
    assert "[수동대사이관] KRW-U1" in out, out[-600:]
    assert "[보존만료해제] KRW-U1" not in out, "2시간 경과 자동 해제가 다시 살아남(추적 소실 위험)"
    assert "KRW-U1" in up.parked_buy_orders, "2시간 경과 미확정 추적을 지워버림(슬롯·추적 유지 필요)"
    assert up.parked_buy_orders["KRW-U1"].get("manual_reconcile_required"), "수동 대사 표시 없음"
    data = read_state()
    assert "KRW-U1" in (data.get("parked_buy_orders") or {}), "수동 대사 이관이 저장되지 않음"


def test_parked_release_guard_upbit():
    """부이 #337-1·키링 #336-2: 잔고 대사 실패·uuid 빈 값+활성 미체결이면 자동 해제 금지."""
    info = {"order_no": "uuid-1", "status": up.ORDER_STATUS_UNCERTAIN}
    assert up.parked_release_allowed(info, rows=[], still_open=False, balance_ok=False)[0] is False
    assert up.parked_release_allowed(info, rows=None, still_open=None, balance_ok=True)[0] is False
    assert up.parked_release_allowed({"order_no": ""}, rows=[{"uuid": "uuid-1"}], still_open=True,
                                     balance_ok=True)[0] is False
    assert up.parked_release_allowed({"order_no": ""}, rows=[], still_open=False,
                                     balance_ok=True)[0] is False
    ok, why = up.parked_release_allowed(info, rows=[], still_open=False, balance_ok=True)
    assert ok, f"모두 확인됐는데 해제를 막음: {why}"


def test_bid_pending_counts_slot_and_risk_upbit():
    """키링 #336-1·부이 #337-2: side='bid' 매수 미체결도 보유 슬롯·동시위험에 포함된다."""
    reset()
    up.pending_orders["KRW-BID"] = {"side": "bid", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
                                     "ts": time.time(), "status": up.ORDER_STATUS_ACCEPTED,
                                     "price_ref": 100_000.0}
    assert up.count_open_positions({}) == 1, "bid 매수 미체결이 슬롯에서 빠짐"
    snap = up.open_risk_snapshot({})
    assert snap["count"] == 1 and snap["risk_krw"] > 0, snap
    up.pending_orders.clear()


def test_non_dict_balance_rows_mark_snapshot_incomplete_upbit():
    """키링 #336-3: dict가 아닌 행이 섞인 잔고 응답은 완전 스냅샷으로 보지 않는다."""
    reset()
    fake = FakeUpbit(cash=1_000_000.0, balances={}, price=1000.0)
    fake.get_balances = lambda: [{"currency": "XRP", "balance": "10", "locked": "0", "avg_buy_price": "1000"},
                                 "garbage-row"]
    up.upbit = fake
    up.BALANCE_MISSING_STREAK["KRW-XRP"] = 1
    orig_prices = up._current_prices
    up._current_prices = lambda tickers: {}
    try:
        out = capture_stdout(up.get_all_positions)
    finally:
        up._current_prices = orig_prices
    assert up.BALANCE_SNAPSHOT_OK is False, "비-dict 행이 섞였는데 완전 스냅샷으로 판정"
    assert not up.BALANCE_MISSING_STREAK, "누락 연속 카운트가 초기화되지 않음"
    assert "dict가 아닌 행" in out, out[-400:]


def test_balance_duplicate_currency_rows_mark_snapshot_incomplete_upbit():
    """셋톡 큐 #373·키링 #371: 같은 통화 행이 둘 이상인 잔고 응답은 모순된 스냅샷으로 보고 잔고 0 확정·수동청산을 하지 않는다."""
    reset()
    fake = FakeUpbit(cash=1_000_000.0, balances={"DUP": [10.0, 1000.0]}, price=1000.0)
    up.upbit = fake
    quotes({"KRW-DUP": 1000.0})
    up.bot_managed_qty["KRW-DUP"] = 10.0
    up.trailing_state["KRW-DUP"] = {"half_sold": False, "peak_pnl": 1.0}
    rows = fake.get_balances() + [{"currency": "DUP", "balance": "99", "locked": "0", "avg_buy_price": "1000"}]
    fake.get_balances = lambda: rows
    out = capture_stdout(up.get_all_positions)
    assert up.BALANCE_SNAPSHOT_OK is False, "통화 중복 응답을 완전한 스냅샷으로 봄"
    assert "중복" in out, out[-400:]
    assert "KRW-DUP" in up.BALANCE_PARSE_ERROR_TICKERS, "중복 통화 코인을 파싱 실패로 기록하지 않음"
    assert up.balance_zero_confirmed("KRW-DUP") is False, "중복 응답을 잔고 0 확정으로 오인"
    pos = up.get_all_positions()
    assert float(pos.get("KRW-DUP", {}).get("qty", 0) or 0) == 10.0, f"중복 행을 두 번 계산했거나 누락: {pos}"
    assert up.sync_manual_liquidations(pos) == 0
    assert float(up.bot_managed_qty.get("KRW-DUP") or 0) == 10.0, "중복 응답으로 포지션을 지움"
    assert "KRW-DUP" in up.trailing_state


def test_balance_row_field_missing_negative_nan_mark_incomplete_upbit():
    """셋톡 큐 #373: balance·locked 누락/비숫자/NaN·Inf/음수 행은 불완전으로 보아 해당 코인 상태를 보존한다."""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"MISS": [10.0, 1000.0], "NEG": [5.0, 1000.0],
                                        "NAN": [7.0, 1000.0], "TXT": [3.0, 1000.0]}, price=1000.0)
    up.upbit = fake
    rows = fake.get_balances()
    for r in rows:
        if r["currency"] == "MISS":
            r.pop("locked")                  # 필드 누락
        elif r["currency"] == "NEG":
            r["balance"] = "-5"              # 음수
        elif r["currency"] == "NAN":
            r["balance"] = "nan"             # NaN
        elif r["currency"] == "TXT":
            r["locked"] = "oops"             # 비숫자
    fake.get_balances = lambda: rows
    quotes({"KRW-MISS": 1000.0, "KRW-NEG": 1000.0, "KRW-NAN": 1000.0, "KRW-TXT": 1000.0})
    for t in ("KRW-MISS", "KRW-NEG", "KRW-NAN", "KRW-TXT"):
        up.bot_managed_qty[t] = 10.0
        up.trailing_state[t] = {"half_sold": False, "peak_pnl": 1.0}
    out = capture_stdout(up.get_all_positions)
    pos = up.get_all_positions()
    assert up.BALANCE_SNAPSHOT_OK is False, "비정상 잔고 필드가 섞였는데 완전 스냅샷으로 봄"
    assert pos == {}, f"비정상 행이 보유로 잡힘: {pos}"
    for t in ("KRW-MISS", "KRW-NEG", "KRW-NAN", "KRW-TXT"):
        assert t in up.BALANCE_PARSE_ERROR_TICKERS, f"{t} 파싱 실패 기록 없음"
        assert t not in up.BALANCE_SEEN_TICKERS, f"{t}을 '응답에 있었던 코인(잔고 0)'으로 기록"
        assert up.balance_zero_confirmed(t) is False, f"{t} 비정상 행을 잔고 0 확정으로 오인"
    assert "잔고 필드 누락·비정상" in out, out[-600:]
    assert up.sync_manual_liquidations(pos) == 0
    for t in ("KRW-MISS", "KRW-NEG", "KRW-NAN", "KRW-TXT"):
        assert float(up.bot_managed_qty.get(t) or 0) == 10.0, f"{t} 비정상 행으로 보유·손절 감시가 끊김"
        assert t in up.trailing_state, f"{t} 트레일링 상태 삭제"


def test_balance_missing_krw_row_marks_snapshot_incomplete_upbit():
    """셋톡 큐 #373: 유효한 KRW 행이 없는 응답은 '잘린 목록'일 수 있어 완전 스냅샷으로 보지 않는다."""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"K": [10.0, 1000.0]}, price=1000.0)
    up.upbit = fake
    fake.get_balances = lambda: [{"currency": "K", "balance": "10", "locked": "0", "avg_buy_price": "1000"}]
    quotes({"KRW-K": 1000.0})
    up.bot_managed_qty["KRW-K"] = 10.0
    up.trailing_state["KRW-K"] = {"half_sold": False, "peak_pnl": 1.0}
    up.BALANCE_MISSING_STREAK["KRW-K"] = 1
    out = capture_stdout(up.get_all_positions)
    pos = up.get_all_positions()
    assert up.BALANCE_SNAPSHOT_OK is False, "KRW 행이 없는데 완전 스냅샷으로 봄"
    assert "KRW(원화) 행이 없음" in out, out[-400:]
    assert not up.BALANCE_MISSING_STREAK, "불완전 응답에서 누락 연속 카운트가 이어짐"
    assert up.balance_zero_confirmed("KRW-K") is False
    assert float(pos.get("KRW-K", {}).get("qty", 0) or 0) == 10.0, f"정상 행을 버림: {pos}"
    assert up.sync_manual_liquidations(pos) == 0
    assert float(up.bot_managed_qty.get("KRW-K") or 0) == 10.0, "KRW 행 누락으로 포지션을 지움"


def test_balance_krw_only_response_still_clears_sold_coin_upbit():
    """셋톡 큐 #373 주의사항: 정상 응답에서 전량 매도된 코인(응답에서 빠짐)은 종전대로 잔고 0 정리가 돼야 한다."""
    reset()
    up.upbit = FakeUpbit(cash=500_000.0, balances={}, price=1000.0)   # KRW 행만 있는 정상 응답
    quotes({"KRW-SOLD": 1000.0})
    up.bot_managed_qty["KRW-SOLD"] = 10.0
    up.trailing_state["KRW-SOLD"] = {"half_sold": False, "peak_pnl": 1.0}
    pos = up.get_all_positions()
    assert up.BALANCE_SNAPSHOT_OK is True, "KRW 행이 있는 정상 응답을 불완전으로 봄"
    assert up.sync_manual_liquidations(pos) == 0, "1회 누락을 수동청산으로 단정함"
    assert "KRW-SOLD" in up.bot_managed_qty
    cleared = up.sync_manual_liquidations(up.get_all_positions())   # 2회 연속 누락
    assert cleared == 1, "정상 응답의 전량 매도(응답 누락)를 잔고 0으로 정리하지 못함"
    assert "KRW-SOLD" not in up.bot_managed_qty and "KRW-SOLD" not in up.trailing_state


def test_exchange_holding_qty_rejects_invalid_row_fields_upbit():
    """셋톡 큐 #373: 잔고 대사도 필드가 비정상인 행은 0이 아니라 None(알 수 없음)으로 돌려 종료 확정을 막는다."""
    reset()
    fake = FakeUpbit(cash=0.0, price=1000.0)
    up.upbit = fake
    for bad in ({"currency": "Q", "balance": "-1", "locked": "0"},
                {"currency": "Q", "balance": "x", "locked": "0"},
                {"currency": "Q", "balance": "1"},
                {"currency": "Q", "balance": "inf", "locked": "0"}):
        fake.get_balances = (lambda rows: (lambda: rows))([dict(bad)])
        assert up.exchange_holding_qty("KRW-Q") is None, f"비정상 행을 0/수치로 통과시킴: {bad}"
    fake.get_balances = lambda: [{"currency": "Q", "balance": "4", "locked": "1"}]
    assert abs(up.exchange_holding_qty("KRW-Q") - 5.0) < 1e-9, "정상 행(잔고+잠금) 합산 실패"
    fake.get_balances = lambda: [{"currency": "KRW", "balance": "0", "locked": "0"}]
    assert up.exchange_holding_qty("KRW-Q") == 0.0, "응답에 없는 코인(전량 매도)은 0이어야 함"


def test_concurrent_risk_excess_continues_to_next_candidate_upbit():
    """부이 #337-3: 동시위험 초과는 break가 아니라 continue(다른 후보 검토 계속)."""
    reset()
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    up.bot_managed_qty.update({"KRW-P1": 0.1, "KRW-P2": 0.1})
    _trk_entry("KRW-P1", "A", 156_250)
    _trk_entry("KRW-P2", "A", 156_250)
    managed = {"KRW-P1": {"qty": 0.1, "avg_price": 1_562_500.0},
               "KRW-P2": {"qty": 0.1, "avg_price": 1_562_500.0}}
    restore = _scan_stubs("KRW-K4", series, price)
    try:
        out = capture_stdout(lambda: up.scan_and_buy(managed, {}, 1_000_000, tickers=["KRW-K4", "KRW-K5"]))
    finally:
        restore()
    assert out.count("[동시위험한도]") >= 2, f"break로 첫 후보에서 멈춤(다른 후보 미검토): {out[-600:]}"
    assert "KRW-K5" in out, out[-600:]


# =====================================================================
# 2026-12-01 수익성+안정성 최종 통합 패치(프로 기법·호가방어·기회비용회전)
# =====================================================================
def _rot_state(elapsed_min, half_sold=False):
    return {"half_sold": half_sold, "peak_pnl": 1.0,
            "entered_at": time.time() - elapsed_min * 60.0, "tp1_pct": 3.0}


def test_rotation_and_60m_time_exit_abolished_upbit():
    """30/45분 기회비용회전·60분 시간청산 폐지: 46분 +1.2%·61분 +0.2% 모두 매도하지 않는다"""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"R": [100.0, 1_000.0]}, price=1_012.0)
    up.upbit = fake
    quotes({"KRW-R": 1_012.0})
    up.bot_managed_qty["KRW-R"] = 100.0
    up.trailing_state["KRW-R"] = {"half_sold": False, "peak_pnl": 1.2,
                                   "entered_at": time.time() - 46 * 60,
                                   "hold_base_ts": time.time() - 46 * 60, "r_pct": 2.5}
    out = capture_stdout(lambda: up.monitor_positions({"KRW-R": {"qty": 100.0, "avg_price": 1_000.0}}))
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        f"46분 +1.2%인데 매도(회전 폐지): {fake.account_calls}"
    assert "기회비용회전" not in out, out[-400:]

    # 61분·+0.2% (구 60분 시간청산 구간) → 유지
    quotes({"KRW-R": 1_002.0})
    up.trailing_state["KRW-R"] = {"half_sold": False, "peak_pnl": 0.2,
                                   "entered_at": time.time() - 61 * 60,
                                   "hold_base_ts": time.time() - 61 * 60, "r_pct": 2.5}
    up.monitor_positions({"KRW-R": {"qty": 100.0, "avg_price": 1_000.0}})
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"], \
        f"61분 +0.2%인데 매도(60분 청산 폐지): {fake.account_calls}"
    # 폐지된 판정 함수는 청산 경로에서 사라졌다
    assert not hasattr(up, "evaluate_time_rotation"), "기회비용회전 판정이 남아 있음"
    assert not hasattr(up, "evaluate_time_exit"), "60분 시간청산 판정이 남아 있음"


def test_top_volume_candidates_limited_to_20_upbit():
    """거래대금 상위 20위 정예화: 25 → 20"""
    assert up.TOP_N_VOLUME == 20, up.TOP_N_VOLUME

    class _R:
        def __init__(self, payload):
            self._p = payload

        def json(self):
            return self._p

    markets = [{"market": f"KRW-C{i:02d}", "market_event": {}} for i in range(30)]
    tickers = [{"market": f"KRW-C{i:02d}", "acc_trade_price_24h": 1e12 - i * 1e10,
                "signed_change_rate": 0.02} for i in range(30)]

    def _get(url, params=None, timeout=None):
        return _R(markets if "market/all" in url else tickers)

    orig_requests = up.requests
    up.requests = types.SimpleNamespace(get=_get)
    try:
        picked = up.get_top_krw_tickers(up.TOP_N_VOLUME)
    finally:
        up.requests = orig_requests
    assert len(picked) == 20, f"상위 20위로 좁히지 않음: {len(picked)}개"
    assert picked[0] == "KRW-C00" and "KRW-C20" not in picked, picked


def test_sell_wall_blocks_entry_and_metrics_parsed_upbit():
    """매도 1~5호가 잔량 > 매수 1~5호가 × SELL_WALL_RATIO(현행 4.5) → [매도벽회피] 진입 스킵"""
    reset()
    units = []
    for i in range(5):
        units.append({"ask_price": 1_000.0 + i, "ask_size": 10_000.0, "bid_price": 999.0 - i, "bid_size": 100.0})
    orig_ob = getattr(_pyupbit, "get_orderbook", None)
    _pyupbit.get_orderbook = lambda t, **k: [{"orderbook_units": units}]
    try:
        m = up.get_orderbook_metrics("KRW-W")
    finally:
        if orig_ob is None:
            del _pyupbit.get_orderbook
        else:
            _pyupbit.get_orderbook = orig_ob
    assert m and m["ask_qty_5"] == 50_000.0 and m["bid_qty_5"] == 500.0, m
    assert up.is_sell_wall(m) is True, f"매도벽인데 통과: {m}"
    balanced = {"ask_qty_5": 1_000.0, "bid_qty_5": 900.0, "ask_krw_3": 1e9}
    assert up.is_sell_wall(balanced) is False, "균형 호가를 매도벽으로 오판"

    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-W", series, price)
    up.get_orderbook_metrics = lambda t: {"spread_pct": 0.05, "ask_qty_5": 50_000.0,
                                          "bid_qty_5": 500.0, "ask_krw_3": 9e7}
    try:
        out = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-W"]))
    finally:
        restore()
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"], \
        f"매도벽 종목을 매수함: {fake.account_calls}"
    assert "[매도벽회피]" in out, out[-400:]


def test_sell_wall_ratio_relaxed_to_4_5_upbit():
    """2026-12-02 원석님 요청: 매도벽 회피 배수 3.0 → 4.5 (5배 이상 극단적 벽만 회피)"""
    reset()
    assert up.SELL_WALL_RATIO == 4.5, f"매도벽 배수가 4.5가 아님: {up.SELL_WALL_RATIO}"
    # 4.0배 불균형은 통과(종전 3.0에서는 막혔을 물량)
    assert up.is_sell_wall({"ask_qty_5": 4_000.0, "bid_qty_5": 1_000.0}) is False, \
        "4.0배 매도 물량을 매도벽으로 오판"
    # 정확히 4.5배는 경계값 — 초과만 벽으로 본다(기존 3.0 거동과 동일한 부등호)
    assert up.is_sell_wall({"ask_qty_5": 4_500.0, "bid_qty_5": 1_000.0}) is False, \
        "4.5배 경계값을 매도벽으로 오판"
    assert up.is_sell_wall({"ask_qty_5": 4_600.0, "bid_qty_5": 1_000.0}) is True, \
        "4.6배 매도벽을 통과시킴"
    # 5배 이상 극단적 벽은 그대로 회피
    assert up.is_sell_wall({"ask_qty_5": 5_000.0, "bid_qty_5": 1_000.0}) is True, \
        "5배 매도벽을 통과시킴"
    # 호가 미확인은 종전대로 벽 판단 안 함
    assert up.is_sell_wall(None) is False
    # 매수 잔량 0은 종전대로 벽
    assert up.is_sell_wall({"ask_qty_5": 1_000.0, "bid_qty_5": 0.0}) is True


def test_depth_three_times_blocks_entry_upbit():
    """매도 1~3호가 원화 잔량 < 주문금액 × 3.0 → [호가깊이부족] 스킵"""
    reset()
    assert up.has_depth_for_order({"ask_krw_3": 300_000.0}, 100_000.0) is True
    assert up.has_depth_for_order({"ask_krw_3": 299_999.0}, 100_000.0) is False
    assert up.has_depth_for_order(None, 100_000.0) is False, "호가 미상인데 깊이 통과"
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-D", series, price)
    up.get_orderbook_metrics = lambda t: {"spread_pct": 0.05, "ask_qty_5": 1_000.0,
                                          "bid_qty_5": 900.0, "ask_krw_3": 1_000.0}
    try:
        out = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-D"]))
    finally:
        restore()
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"], \
        f"호가 깊이 부족인데 매수함: {fake.account_calls}"
    assert "[호가깊이부족]" in out, out[-400:]


def test_vwap_above_filter_for_track_a_upbit():
    """트랙 A는 현재가 >= VWAP일 때만 진입(아래면 보류), 계산 불가면 안전 패스"""
    reset()
    flat_vol = BarsDF([100.0] * 60)
    vwap = up.compute_vwap_15m(flat_vol)
    assert vwap is not None and abs(vwap - 100.0) < 1e-6, f"VWAP 계산 오류: {vwap}"
    # 마지막(형성 중) 봉은 제외한다: 마지막 봉만 200이면 VWAP은 100 그대로
    last_big = BarsDF([100.0] * 59 + [200.0])
    assert abs(up.compute_vwap_15m(last_big) - 100.0) < 1e-6, "진행 중 봉을 VWAP에 넣음"
    assert up.compute_vwap_15m(BarsDF([100.0] * 3)) is None, "봉 부족인데 VWAP 반환"

    # 고점에서 밀려 현재가가 VWAP 아래인 종목 → 트랙 A 진입 보류
    series = [200.0] * 40 + [150.0] * 20
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-V", series, price)
    try:
        out = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-V"]))
    finally:
        restore()
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"], \
        f"VWAP 아래인데 트랙 A 매수함: {fake.account_calls}"
    assert "[VWAP아래]" in out, out[-400:]


def test_profit_exit_reentry_cooldown_30min_upbit():
    """익절 코인은 30분 재진입 금지, 30분 뒤 재눌림 공략 허용(손절 24시간 금지는 유지)"""
    reset()
    assert up.PROFIT_REENTRY_COOLDOWN_SEC == 1800
    up.note_profit_exit("KRW-P")
    assert up.profit_reentry_blocked("KRW-P") is True, "익절 직후 재진입이 막히지 않음"
    assert up.profit_reentry_blocked("KRW-P", now_ts=time.time() + 1799) is True
    assert up.profit_reentry_blocked("KRW-P", now_ts=time.time() + 1801) is False, "30분 뒤에도 막힘"
    assert up.profit_reentry_blocked("KRW-NONE") is False
    # 손절 쿨다운(24시간)은 그대로
    assert up.STOP_LOSS_COOLDOWN_SEC == 86400

    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-P", series, price)
    up.profit_exit_ts["KRW-P"] = time.time()          # 방금 익절 → 재진입 금지
    try:
        up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-P"])
    finally:
        restore()
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"], \
        "익절 30분 이내인데 재진입함"
    up.profit_exit_ts["KRW-P"] = time.time() - 1801    # 30분 경과 → 재눌림 공략 허용
    restore = _scan_stubs("KRW-P", series, price)
    try:
        up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-P"])
    finally:
        restore()
    assert [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"], \
        "30분 지났는데 재진입을 막음"


def test_night_defense_halves_entry_upbit():
    """KST 02:00~07:00 야간 반비중: 진입 금액 50% (최소 진입금액 미달이면 스킵)"""
    reset()
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-N", series, price)
    up.is_night_defense_window = lambda now=None: True
    try:
        out = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-N"]))
    finally:
        restore()
    buys = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"]
    assert buys, f"야간이라고 진입 자체를 막음(반비중이어야 함): {out[-400:]}"
    assert abs(float(buys[0][2]) - 62_500.0) <= 1.0, f"야간 50% 반비중이 아님: {buys[0]}"
    assert "[야간반비중]" in out, out[-400:]
    # 반비중 결과가 최소 진입금액(12,000원) 미달이면 스킵 (예산 12,499원 → 6,249원)
    reset()
    fake2 = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake2
    restore = _scan_stubs("KRW-N2", series, price)
    up.is_night_defense_window = lambda now=None: True
    # 사이징은 ATR 손절폭 기반 risk_budget_cap_for_r을 쓴다(2026-12-02) → 그 함수를 스텁
    orig_rbc = up.risk_budget_cap_for_r
    up.risk_budget_cap_for_r = lambda r_pct=None, seed=None, risk_pct=None: 19_999
    try:
        out2 = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-N2"]))
    finally:
        up.risk_budget_cap_for_r = orig_rbc
        restore()
    assert not [c for c in fake2.account_calls if isinstance(c, tuple) and c[0] == "buy"], \
        f"야간 반비중으로 12,000원 미달인데 진입함: {fake2.account_calls}"
    assert "[최소진입]" in out2, out2[-400:]


# =====================================================================
# 2026-12-01 레퍼런스 보완(ChatGPT·제미나이) + 셋톡 키링#352·부이#353
# =====================================================================
def _ohlcv_df(closes, highs=None, lows=None, opens=None):
    """1시간봉 스텁: ewm·iloc·사칙연산을 지원하는 FakeClose로 OHLCV 프레임을 만든다."""
    closes = [float(c) for c in closes]
    return {
        "open": FakeClose(list(opens) if opens else list(closes)),
        "high": FakeClose(list(highs) if highs else [c + 1.0 for c in closes]),
        "low": FakeClose(list(lows) if lows else [c - 1.0 for c in closes]),
        "close": FakeClose(list(closes)),
        "volume": FakeClose([1000.0] * len(closes)),
    }


def test_analyze_1h_regime_uses_confirmed_bars_only_upbit():
    """1시간봉 추세·변동성 판정은 확정봉([:-1])만 쓴다 — 형성 중 봉이 판정을 흔들지 않는다"""
    reset()
    orig_ohlcv = _pyupbit.get_ohlcv
    try:
        # ① 형성 중 마지막 봉이 폭락해도 확정봉은 상승추세 → True
        rising = [90.0 + i for i in range(30)] + [5.0]      # 확정 30봉 우상향 + 형성봉 5
        _pyupbit.get_ohlcv = lambda t, interval="minute60", count=31: _ohlcv_df(rising)
        uptrend, vol_scale = up.analyze_1h_regime("KRW-A")
        assert uptrend is True, "형성 중 봉(폭락)을 20EMA·추세에 섞어 확정 상승추세를 놓쳤음"
        assert vol_scale == 1.0, f"변동성 배율이 1.0이 아님: {vol_scale}"

        # ② 형성 중 마지막 봉이 폭등해도 확정봉은 하락추세 → False
        falling = [130.0 - i for i in range(30)] + [999.0]
        _pyupbit.get_ohlcv = lambda t, interval="minute60", count=31: _ohlcv_df(falling)
        uptrend2, _ = up.analyze_1h_regime("KRW-B")
        assert uptrend2 is False, "형성 중 봉(폭등)을 보고 하락추세를 상승추세로 판정함"

        # ③ 확정봉이 20개 미만이면 fail-closed (판정 불가 → 신규 매수 보류)
        _pyupbit.get_ohlcv = lambda t, interval="minute60", count=31: _ohlcv_df([100.0] * 20)
        assert up.analyze_1h_regime("KRW-C") == (False, 0.0), "확정봉 부족인데 판정을 돌려줌"
        _pyupbit.get_ohlcv = lambda t, interval="minute60", count=31: None
        assert up.analyze_1h_regime("KRW-D") == (False, 0.0), "시세 없음인데 판정을 돌려줌"

        # ④ 변동성: 확정 마지막 봉 변동폭이 평균의 3배 초과면 주문비율 0(진입 보류)
        closes = [100.0] * 29 + [102.0, 101.0]          # 확정 30봉(마지막 확정봉 102) + 형성봉
        highs = [100.5] * 29 + [142.0, 102.0]
        lows = [99.5] * 29 + [62.0, 100.0]
        _pyupbit.get_ohlcv = lambda t, interval="minute60", count=31: _ohlcv_df(
            closes, highs=highs, lows=lows, opens=closes)
        _trend, vol_scale2 = up.analyze_1h_regime("KRW-E")
        assert vol_scale2 == 0.0, f"확정봉 변동폭 급등(3배 초과)을 걸러내지 못함: {vol_scale2}"
        # 형성 중인 마지막 봉만 큰 변동이면 확정 변동성은 그대로다(진행봉은 제외)
        closes2 = [100.0] * 30 + [101.0]
        highs2 = [100.5] * 30 + [200.0]
        lows2 = [99.5] * 30 + [20.0]
        _pyupbit.get_ohlcv = lambda t, interval="minute60", count=31: _ohlcv_df(
            closes2, highs=highs2, lows=lows2, opens=closes2)
        _trend2, vol_scale3 = up.analyze_1h_regime("KRW-F")
        assert vol_scale3 == 1.0, f"형성봉 변동폭을 확정 변동성에 섞음: {vol_scale3}"
    finally:
        _pyupbit.get_ohlcv = orig_ohlcv


def test_risk_per_trade_pct_env_namespace_upbit():
    """업비트는 UPBIT_RISK_PER_TRADE_PCT 우선(0.35) → 공용 RISK_PER_TRADE_PCT → 기본값 순으로 읽는다"""
    import os as _os
    keep = {k: _os.environ.get(k) for k in ("UPBIT_RISK_PER_TRADE_PCT", "RISK_PER_TRADE_PCT")}
    try:
        for k in keep:
            _os.environ.pop(k, None)
        assert up.env_risk_per_trade_pct(0.35) == 0.35, "기본값이 0.35가 아님"
        _os.environ["RISK_PER_TRADE_PCT"] = "0.6"            # 같은 .env에 NH 값이 있어도
        assert up.env_risk_per_trade_pct(0.35) == 0.6, "공용 값(하위 호환)을 읽지 않음"
        _os.environ["UPBIT_RISK_PER_TRADE_PCT"] = "0.35"     # 업비트 전용 값이 우선
        assert up.env_risk_per_trade_pct(0.35) == 0.35, "NH 값(0.6)이 업비트(0.35)를 덮어씀"
        _os.environ["UPBIT_RISK_PER_TRADE_PCT"] = ""          # 빈 값이면 공용 값으로 폴백
        assert up.env_risk_per_trade_pct(0.35) == 0.6, "빈 전용 값에서 공용 값 폴백 실패"
        _os.environ["UPBIT_RISK_PER_TRADE_PCT"] = "abc"       # 숫자 아님 → 기본값
        assert up.env_risk_per_trade_pct(0.35) == 0.35, "잘못된 값에서 기본값 폴백 실패"
        assert up.RISK_PER_TRADE_PCT == 0.35, f"업비트 기본 허용손실이 0.35%가 아님: {up.RISK_PER_TRADE_PCT}"
    finally:
        for k, v in keep.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v


def test_legacy_rotation_fill_still_sets_profit_lock_upbit():
    """(호환) 교체 전에 나간 기회비용회전 매도가 지연 체결로 확정되면 30분 재진입 잠금은 그대로 건다"""
    reset()
    assert up.profit_reentry_blocked("KRW-RD") is False
    info = {"side": "sell", "qty": 100.0, "remaining_qty": 50.0, "filled_qty": 50.0,
            "reason": "기회비용회전-45m +1.20%"}
    assert up.is_rotation_exit_reason(info["reason"]) is True
    assert up.note_rotation_exit_fill_once("KRW-RD", info) is True, "교체 전 회전 매도 지연 체결에 잠금이 안 걸림"
    assert up.profit_reentry_blocked("KRW-RD") is True
    assert up.note_rotation_exit_fill_once("KRW-RD", info) is False, "같은 주문에서 잠금을 반복 기록함"
    # 손절은 회전 잠금 대상이 아니다
    assert up.note_rotation_exit_fill_once("KRW-XX", {"side": "sell", "reason": "손절 -1R -2.6%"}) is False


def test_module_import_survives_non_numeric_common_risk_env_upbit():
    """공용 RISK_PER_TRADE_PCT가 비숫자여도 import 단계에서 죽지 않고 기본 0.35로 폴백(셋톡 키링 #362-2)"""
    import subprocess
    code = (
        "import sys, types\n"
        "sys.modules['requests'] = types.ModuleType('requests')\n"
        "dm = types.ModuleType('dotenv'); dm.load_dotenv = lambda *a, **k: None; sys.modules['dotenv'] = dm\n"
        "pu = types.ModuleType('pyupbit')\n"
        "pu.Upbit = type('U', (), {'__init__': lambda self, *a, **k: None})\n"
        "pu.get_current_price = lambda *a, **k: None; pu.get_ohlcv = lambda *a, **k: None\n"
        "sys.modules['pyupbit'] = pu\n"
        "import upbit_auto_scanner_trader as m\n"
        "print('RISK=%s' % m.RISK_PER_TRADE_PCT)\n"
    )
    env = dict(os.environ)
    env["RISK_PER_TRADE_PCT"] = "abc"          # 같은 .env에 비숫자 공용 값
    env.pop("UPBIT_RISK_PER_TRADE_PCT", None)
    proc = subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(os.path.abspath(__file__)),
                          env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, f"비숫자 공용 값에서 모듈 import가 죽었습니다: {(proc.stderr or '')[-400:]}"
    assert "RISK=0.35" in proc.stdout, f"기본값(0.35) 폴백 실패: {proc.stdout}"


def test_orderbook_requires_five_units_upbit():
    """호가 응답이 5호가 미만이면 불완전 응답으로 보고 None(fail-closed)"""
    reset()
    orig_ob = getattr(_pyupbit, "get_orderbook", None)

    def _units(n):
        return [{"ask_price": 1_000.0 + i, "ask_size": 10.0, "bid_price": 999.0 - i, "bid_size": 9.0}
                for i in range(n)]

    try:
        _pyupbit.get_orderbook = lambda t, **k: [{"orderbook_units": _units(4)}]
        assert up.get_orderbook_metrics("KRW-OB") is None, "4호가 불완전 응답을 지표로 계산함"
        _pyupbit.get_orderbook = lambda t, **k: [{"orderbook_units": _units(5)}]
        m = up.get_orderbook_metrics("KRW-OB")
        assert m and abs(m["ask_qty_5"] - 50.0) < 1e-9, f"5호가 정상 응답을 거부함: {m}"
        _pyupbit.get_orderbook = lambda t, **k: [{"orderbook_units": _units(2)}]
        assert up.get_orderbook_metrics("KRW-OB") is None, "2호가 응답 통과"
    finally:
        if orig_ob is None:
            del _pyupbit.get_orderbook
        else:
            _pyupbit.get_orderbook = orig_ob


def test_vwap_nan_current_price_blocks_entry_upbit():
    """VWAP 비교 현재가가 NaN·0이면 'VWAP 위'로 통과시키지 않고 트랙 A 진입을 보류한다"""
    reset()
    series = [100.0 + i for i in range(50)] + [float("nan")]
    price = float("nan")
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-NAN", series, price)
    try:
        out = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-NAN"]))
    finally:
        restore()
    assert not [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"], \
        f"VWAP 비교 현재가가 NaN인데 트랙 A 매수함: {fake.account_calls}"
    assert "[시세비정상]" in out, out[-400:]


def test_vwap_none_blocks_track_a_entry_upbit():
    """VWAP 계산 불가(None·거래량 0)는 '안전 패스'가 아니라 트랙 A 진입 보류(fail-closed)"""
    reset()
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    # ① 대조군: 같은 봉에서 거래량이 정상이면 VWAP이 계산돼 [VWAP위]까지 간다
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-VN", series, price)
    try:
        control = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-VN"]))
    finally:
        restore()
    assert "[VWAP위]" in control, f"대조군이 VWAP 판단까지 가지 못함: {control[-400:]}"

    # ② 거래량 0 → VWAP None → 진입 보류(매수 없음)
    reset()
    zero_vol = BarsDF(series)
    zero_vol["volume"] = FakeClose([0.0] * len(series))
    fake2 = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake2
    restore = _scan_stubs("KRW-VN", series, price)
    _pyupbit.get_ohlcv = lambda t, interval="minute15", count=60: zero_vol
    try:
        out = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-VN"]))
    finally:
        restore()
    assert not [c for c in fake2.account_calls if isinstance(c, tuple) and c[0] == "buy"], \
        f"VWAP 계산 불가인데 트랙 A 매수함: {fake2.account_calls}"
    assert "[VWAP스킵]" in out and "[VWAP위]" not in out, out[-400:]
    assert "진입 보류" in out, out[-400:]
    # 계산 범위 명칭 명확화용 별칭은 같은 함수여야 한다(기존 이름 호환 유지)
    assert up.compute_vwap_24h is up.compute_vwap_15m, "compute_vwap_24h 별칭이 원본과 다름"


def test_krw_tick_size_and_rounding_upbit():
    """원화 호가 단위(2025-07-31 현행 표)와 반올림/올림이 업비트 규격과 일치하는지"""
    reset()
    cases = [
        (2_500_000, 1_000.0), (2_000_000, 1_000.0), (1_000_000, 1_000.0), (999_999, 500.0),
        (500_000, 500.0), (100_000, 100.0), (99_999, 50.0), (50_000, 50.0), (10_000, 10.0),
        (9_999, 5.0), (5_000, 5.0), (4_999, 1.0), (1_000, 1.0), (550, 1.0), (100, 1.0),
        (99.9, 0.1), (15, 0.1), (10, 0.1), (9.99, 0.01), (1, 0.01), (0.5, 0.001),
        (0.05, 0.0001), (0.005, 0.00001), (0.0005, 0.000001), (0.00005, 0.0000001),
    ]
    for price, want in cases:
        got = up.get_krw_tick_size(price)
        assert abs(got - want) < 1e-12, f"{price:,}원 호가 단위 {got} (기대 {want})"
    # 0·음수·NaN은 가장 촘촘한 단위(유효 호가 보장)
    for bad in (0, -1, float("nan"), float("inf")):
        assert up.get_krw_tick_size(bad) == 1e-08, f"비정상 가격 {bad!r} 호가 단위"

    # 반올림(기본) / 올림(up=True)
    assert up.round_krw_price(15.04) == 15.0, up.round_krw_price(15.04)
    assert up.round_krw_price(15.06) == 15.1, up.round_krw_price(15.06)
    assert up.round_krw_price(15.01, up=True) == 15.1, up.round_krw_price(15.01, up=True)
    assert up.round_krw_price(550.5) == 551.0, up.round_krw_price(550.5)
    assert up.round_krw_price(1_234_567) == 1_235_000.0, up.round_krw_price(1_234_567)
    assert up.round_krw_price(1_234_100) == 1_234_000.0, up.round_krw_price(1_234_100)
    assert up.round_krw_price(1_234_100, up=True) == 1_235_000.0, up.round_krw_price(1_234_100, up=True)
    assert up.round_krw_price(0) == 0.0 and up.round_krw_price(float("nan")) == 0.0
    # 결과는 항상 그 가격대 호가 단위의 배수(지정가 invalid_price_* 회귀 방지)
    for price in (15.03, 550.7, 1_055.5, 12_345.6, 123_456.7, 987_654.3, 0.0432, 0.0000432):
        for up_flag in (False, True):
            r = up.round_krw_price(price, up=up_flag)
            tick = up.get_krw_tick_size(price)
            assert abs((r / tick) - round(r / tick)) < 1e-6, f"{price} → {r} (tick {tick}) 배수 아님"
    # 기존 트레일링용 보수적 내림은 그대로(청산 트리거 동작 불변)
    assert up.floor_to_upbit_tick(1_055.0) == 1_050.0, up.floor_to_upbit_tick(1_055.0)
    assert up.floor_to_upbit_tick(1_234_567.0) == 1_230_000.0, up.floor_to_upbit_tick(1_234_567.0)


class _HttpResp:
    """requests.Response 최소 흉내(상태·본문·Retry-After)"""

    def __init__(self, status=200, body=None, headers=None, json_error=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._body


class _FakeHttp:
    """requests 모듈 대체(호출 순서대로 응답·예외를 돌려준다)"""

    class RequestException(Exception):
        pass

    def __init__(self, seq):
        self.seq = list(seq)
        self.calls = []

    def _next(self, method, params):
        self.calls.append((method, dict(params or {})))
        item = self.seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def get(self, url, params=None, headers=None, timeout=None):
        return self._next("get", params)

    def post(self, url, data=None, headers=None, timeout=None):
        return self._next("post", json.loads(data or "{}"))

    def delete(self, url, params=None, headers=None, timeout=None):
        return self._next("delete", params)


def _api_test_env(fake_http):
    """upbit_api_call 테스트용 환경(실제 대기·서명·네트워크 없음). 반환값은 restore 함수."""
    old = {"requests": up.requests, "signed": up._signed_headers, "sleep": up.API_SLEEP_FN,
           "throttle": up.API_THROTTLE, "ak": up.ACCESS_KEY, "sk": up.SECRET_KEY}
    delays = []
    up.requests = fake_http
    up._signed_headers = lambda params: {}
    up.API_SLEEP_FN = lambda s: delays.append(float(s))
    up.API_THROTTLE = up.ApiThrottle(0.0)
    up.ACCESS_KEY = "test-access"
    up.SECRET_KEY = "test-secret"

    def restore():
        up.requests = old["requests"]
        up._signed_headers = old["signed"]
        up.API_SLEEP_FN = old["sleep"]
        up.API_THROTTLE = old["throttle"]
        up.ACCESS_KEY = old["ak"]
        up.SECRET_KEY = old["sk"]
    return restore, delays


def test_api_throttle_interval_and_429_cooldown_upbit():
    """스로틀러: 호출 간 최소 간격을 지키고 429 쿨다운을 건다"""
    reset()
    old_sleep = up.API_SLEEP_FN
    delays = []
    up.API_SLEEP_FN = lambda s: delays.append(float(s))
    try:
        th = up.ApiThrottle(0.12)
        assert th.wait() == 0.0, "첫 호출인데 대기함"
        assert th.wait() > 0.0, "연속 호출인데 최소 간격을 지키지 않음"
        assert delays and abs(delays[-1] - 0.12) < 0.05, delays
        th.reset()
        cooldown = th.note_rate_limited("0.5")
        assert cooldown >= 0.5, cooldown
        assert th.wait() > 0.0, "429 쿨다운이 다음 호출에 적용되지 않음"
        th2 = up.ApiThrottle(0.0)
        assert th2.note_rate_limited("9999") <= up.API_RETRY_MAX_SLEEP_SEC, "Retry-After 상한 미적용"
    finally:
        up.API_SLEEP_FN = old_sleep


def test_upbit_api_call_retries_transient_and_never_resends_timeout_order_upbit():
    """GET는 429·파싱 실패를 백오프 재시도, POST는 429만 재시도하고 타임아웃은 재전송하지 않는다"""
    reset()
    # ① GET 429 → 재시도 → 성공
    http = _FakeHttp([
        _HttpResp(429, {"error": {"name": "too_many_requests"}}, headers={"Retry-After": "0"}),
        _HttpResp(200, {"uuid": "u-1", "state": "wait"}),
    ])
    restore, delays = _api_test_env(http)
    try:
        body = up.upbit_api_call("get", "/v1/order", {"identifier": "SUB-B-1"})
    finally:
        restore()
    assert body.get("uuid") == "u-1", body
    assert len(http.calls) == 2, f"429 후 재시도하지 않음: {http.calls}"
    assert delays, "429 백오프·쿨다운 대기가 없음"

    # ② GET 응답 본문 파싱 실패 → 재시도 → 성공
    http = _FakeHttp([
        _HttpResp(200, None, json_error=ValueError("Expecting value")),
        _HttpResp(200, {"uuid": "u-2"}),
    ])
    restore, _ = _api_test_env(http)
    try:
        body = up.upbit_api_call("get", "/v1/orders/open")
    finally:
        restore()
    assert body.get("uuid") == "u-2", body
    assert len(http.calls) == 2, http.calls

    # ③ POST 429(거래소 거절)는 재시도하되, 한도를 넘으면 명시적 거절명을 돌려준다
    http = _FakeHttp([_HttpResp(429, {"error": {"name": "too_many_requests"}}) for _ in range(3)])
    restore, _ = _api_test_env(http)
    try:
        body = up.upbit_api_call("post", "/v1/orders", {"market": "KRW-BTC"})
    finally:
        restore()
    assert body["error"]["name"] == "too_many_requests", body
    assert len(http.calls) == 1 + up.API_MAX_RETRIES, http.calls
    assert up.is_definite_order_rejection(body) is True, "429를 명시적 거절로 보지 않음(불필요한 잠금 위험)"

    # ④ POST 타임아웃 = 접수 여부 불명 → 재전송 금지(중복 주문 방지)
    http = _FakeHttp([OSError("read timeout")])
    restore, _ = _api_test_env(http)
    try:
        raised = False
        try:
            up.upbit_api_call("post", "/v1/orders", {"market": "KRW-BTC"})
        except OSError:
            raised = True
        assert raised, "POST 타임아웃을 빈 응답으로 삼킴"
    finally:
        restore()
    assert len(http.calls) == 1, f"타임아웃 주문을 재전송함: {len(http.calls)}회"

    # ⑤ POST 응답 파싱 실패는 재시도 없이 예외 — {}로 삼키면 호출부가 '주문 거부'로 오인해
    #    uncertain 잠금을 건너뛴다(부이 #414). 접수 여부 불명으로 올려 fail-closed 경로를 타야 한다.
    http = _FakeHttp([_HttpResp(200, None, json_error=ValueError("bad json"))])
    restore, _ = _api_test_env(http)
    try:
        raised = None
        try:
            body = up.upbit_api_call("post", "/v1/orders", {"market": "KRW-BTC"})
        except RuntimeError as e:
            raised = e
        assert raised is not None, "POST 응답 파싱 실패를 {}로 삼킴(불명 주문이 잠금 없이 통과)"
        assert "접수 여부 불명" in str(raised), raised
    finally:
        restore()
    assert len(http.calls) == 1, f"파싱 실패한 주문을 재전송함: {http.calls}"
    # DELETE(취소)도 같은 규칙 — 재전송하지 않고 예외
    http = _FakeHttp([_HttpResp(200, None, json_error=ValueError("bad json"))])
    restore, _ = _api_test_env(http)
    try:
        try:
            up.upbit_api_call("delete", "/v1/order", {"uuid": "u-9"})
            assert False, "DELETE 파싱 실패를 삼킴"
        except RuntimeError:
            pass
    finally:
        restore()
    assert len(http.calls) == 1, http.calls


class _TestDF:
    """pyupbit OHLCV DataFrame 스텁(오래된 순, 마지막 행 = 형성 중 봉)."""

    def __init__(self, cols):
        self._cols = cols
        self.columns = list(cols.keys())

    def __len__(self):
        return len(next(iter(self._cols.values())))

    @property
    def iloc(self):
        return self

    def __getitem__(self, key):
        if isinstance(key, slice):
            return _TestDF({k: v[key] for k, v in self._cols.items()})
        if isinstance(key, str):
            return self._cols[key]
        raise TypeError(key)


def _trend_df(n, close, value=None):
    vals = [float(value) if value is not None else 1_000.0] * n
    return _TestDF({"close": [float(close)] * n, "value": vals})


def test_query_order_by_intent_retries_transient_parse_error_upbit():
    """pyupbit 주문조회 JSONDecodeError 같은 일시 오류는 재시도해 주문을 찾아낸다"""
    reset()
    calls = {"n": 0}

    class FlakyClient:
        def get_order(self, identifier=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ValueError("Expecting value: line 1 column 1 (char 0)")
            return {"uuid": "u-flaky", "identifier": identifier, "state": "wait",
                    "volume": "10", "executed_volume": "0", "remaining_volume": "10"}

    old_sleep = up.API_SLEEP_FN
    up.API_SLEEP_FN = lambda s: None
    up.upbit = FlakyClient()
    try:
        row = up.query_order_by_intent("SUB-B-KRW-BTC-1")
    finally:
        up.API_SLEEP_FN = old_sleep
    assert row and row.get("uuid") == "u-flaky", f"일시 오류 재시도로 주문을 찾지 못함: {row}"
    assert calls["n"] == 2, calls


def test_exit_reason_summary_upbit():
    """청산 로그를 사유별 건수·승률·순손익으로 집계하고 가짜 티커는 제외한다"""
    reset()
    entries = [
        {"ticker": "KRW-BTC", "reason": "트레일링 +3.20%", "net_krw": 1500.0, "net_pct": 3.2,
         "ts": "2026-12-02 01:00:00"},
        {"ticker": "KRW-XRP", "reason": "손절 -2.50%", "net_krw": -500.0, "net_pct": -2.5,
         "ts": "2026-12-02 02:00:00"},
        {"ticker": "KRW-SOL", "reason": "시간청산-고점미달 -0.30%", "net_krw": -30.0, "net_pct": -0.3,
         "ts": "2026-12-02 03:00:00"},
        {"ticker": "KRW-VANA", "reason": "기회비용회전-45m +0.56%", "net_krw": 143.0, "net_pct": 0.56,
         "ts": "2026-12-02 04:00:00"},
        {"ticker": "KRW-ENSO", "reason": "목표익절 +5.00%", "net_krw": 800.0, "net_pct": 5.0,
         "ts": "2026-12-02 05:00:00"},
        # 테스트·모의 실행이 남긴 가짜 티커 → 제외
        {"ticker": "KRW-X2", "reason": "트레일링 +2.00%", "net_krw": 9999.0, "net_pct": 2.0},
        {"ticker": "KRW-S", "reason": "손절 -3.00%", "net_krw": -310.0, "net_pct": -3.0},
        {"ticker": "KRW-MISS", "reason": "손절", "net_krw": -1.0},
    ]
    stats = up.summarize_exit_log(entries=entries)
    assert stats["total"] == 5, stats
    assert stats["wins"] == 3, stats
    assert abs(stats["win_rate"] - 60.0) < 1e-9, stats
    assert abs(stats["net_krw"] - 1913.0) < 1e-6, stats
    assert abs(stats["avg_net_krw"] - 1913.0 / 5) < 1e-6, stats
    assert stats["skipped_fake"] == 3, stats
    labels = {g["reason"]: g for g in stats["by_reason"]}
    assert set(labels) == {"트레일링(구)", "하드손절", "시간청산", "기회비용회전(구)", "목표익절"}, labels
    assert labels["하드손절"]["count"] == 1 and labels["하드손절"]["wins"] == 0, labels["하드손절"]
    assert abs(labels["트레일링(구)"]["net_krw"] - 1500.0) < 1e-9, labels["트레일링(구)"]
    # since 필터(문자열 비교, KST 표기)
    only_later = up.summarize_exit_log(entries=entries, since="2026-12-02 04:00:00")
    assert only_later["total"] == 2, only_later
    # include_fake=True면 가짜 티커도 포함
    assert up.summarize_exit_log(entries=entries, include_fake=True)["total"] == 8
    # 손익이 비정상(NaN·문자)인 행은 건너뛴다
    broken = up.summarize_exit_log(entries=[{"ticker": "KRW-BTC", "reason": "트레일링", "net_krw": "nan"},
                                            {"ticker": "KRW-BTC", "reason": "트레일링", "net_krw": "x"}])
    assert broken["total"] == 0 and broken["skipped_invalid"] == 2, broken
    # 빈 로그·사유 분류
    assert up.summarize_exit_log(entries=[]) == {
        "total": 0, "wins": 0, "win_rate": 0.0, "net_krw": 0.0, "avg_net_krw": 0.0,
        "avg_net_pct": 0.0, "by_reason": [], "skipped_fake": 0, "skipped_invalid": 0}
    assert up.classify_exit_reason("하드손절? 아니고 손절 -2.5%") == "하드손절"
    assert up.classify_exit_reason("") == "기타"
    lines = up.format_exit_reason_summary(stats)
    assert any("트레일링" in ln for ln in lines), lines
    assert "청산 기록 없음" in up.format_exit_reason_summary(up.summarize_exit_log(entries=[]))[0]


def test_daily_summary_includes_exit_reason_section_upbit():
    """일일정산 파일 4장에 오늘의 청산 사유별 성과가 들어간다"""
    reset()
    tmp = tempfile.mkdtemp(prefix="upbit_daily_exit_")
    old_log = up.LOG_DIR
    old_dry = up.DRY_RUN
    up.LOG_DIR = pathlib.Path(tmp)
    up.DRY_RUN = True
    today = up.now_kst().strftime("%Y-%m-%d")
    try:
        with open(pathlib.Path(tmp) / "upbit_exit_log.jsonl", "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": f"{today} 01:10:00", "ticker": "KRW-VANA",
                                "reason": "트레일링 +3.10%", "net_krw": 120.0, "net_pct": 3.1},
                               ensure_ascii=False) + "\n")
            f.write(json.dumps({"ts": f"{today} 02:10:00", "ticker": "KRW-ENSO",
                                "reason": "손절 -2.50%", "net_krw": -410.0, "net_pct": -2.5},
                               ensure_ascii=False) + "\n")
            f.write(json.dumps({"ts": f"{today} 03:10:00", "ticker": "KRW-X2",
                                "reason": "트레일링 +9.99%", "net_krw": 8888.0, "net_pct": 9.99},
                               ensure_ascii=False) + "\n")
        out = capture_stdout(lambda: up.send_daily_summary({}))
        body = up.daily_summary_path(today).read_text(encoding="utf-8")
    finally:
        up.LOG_DIR = old_log
        up.DRY_RUN = old_dry
    assert "## 4. 청산 사유별 성과(오늘)" in body, body[-500:]
    assert "총 2건" in body and "승률 50.0%" in body, body[-500:]
    assert "트레일링(구): 1건" in body and "하드손절: 1건" in body, body[-500:]
    assert "8,888" not in body, "테스트 가짜 티커 수익이 일일정산에 섞임"
    assert "[일일정산]" in out, out[-300:]


def test_pyupbit_account_call_retries_and_throttles_upbit():
    """pyupbit 계정 호출도 스로틀·일시 오류 재시도를 타고, retry=False면 재시도하지 않는다"""
    reset()
    delays = []
    old_sleep = up.API_SLEEP_FN
    up.API_SLEEP_FN = lambda s: delays.append(float(s))
    try:
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise ValueError("Expecting value: line 1 column 1 (char 0)")
            return ["ok"]

        assert up.pyupbit_account_call("잔고조회", flaky) == ["ok"], "일시 오류 재시도 실패"
        assert calls["n"] == 2, calls
        assert delays, "재시도 백오프 대기가 없음"

        def boom():
            raise ValueError("429 non-json body")

        raised = False
        try:
            up.pyupbit_account_call("매수취소", boom, retry=False)
        except ValueError:
            raised = True
        assert raised, "retry=False인데 예외를 삼킴"

        # 호출 간 최소 간격(스로틀) 적용
        up.API_THROTTLE = up.ApiThrottle(0.05)
        delays.clear()
        up.pyupbit_account_call("잔고조회", lambda: [])
        up.pyupbit_account_call("잔고조회", lambda: [])
        assert any(abs(d - 0.05) < 0.03 for d in delays), f"최소 간격 미적용: {delays}"
    finally:
        up.API_SLEEP_FN = old_sleep
        up.API_THROTTLE = up.ApiThrottle(0.0)


def test_query_upbit_order_falls_back_to_signed_get_upbit():
    """pyupbit 주문조회가 JSONDecodeError로 막히면 서명 GET /v1/order?uuid=로 체결을 확인한다"""
    reset()
    pyupbit_calls = {"n": 0}

    class BrokenClient:
        def get_order(self, order_no):
            pyupbit_calls["n"] += 1
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    seen = {}

    def transport(method, path, params):
        seen.update(method=method, path=path, params=dict(params))
        return {"uuid": "u-abc", "market": "KRW-BTC", "side": "bid", "state": "done",
                "volume": "10", "executed_volume": "10", "remaining_volume": "0",
                "trades": [{"price": "1000", "volume": "10"}]}

    old_sleep = up.API_SLEEP_FN
    up.API_SLEEP_FN = lambda s: None
    up.upbit = BrokenClient()
    up.API_CALL_TRANSPORT = transport
    try:
        row = up.query_upbit_order("u-abc", "buy", 10.0, 1_000.0)
    finally:
        up.API_SLEEP_FN = old_sleep
        up.API_CALL_TRANSPORT = None
    assert pyupbit_calls["n"] == 1 + up.API_MAX_RETRIES, f"pyupbit 재시도 횟수가 다름: {pyupbit_calls}"
    assert seen.get("path") == "/v1/order" and seen["params"].get("uuid") == "u-abc", seen
    assert row and abs(row["filled_qty"] - 10.0) < 1e-9 and abs(row["fill_price"] - 1000.0) < 1e-9, row
    assert row["remaining_qty"] == 0.0 and row["source"].startswith("주문조회"), row


# =====================================================================
# 제미나이 진단 5건 보완(2026-12-02) 회귀 테스트
# =====================================================================
def test_trailing_state_kept_while_buy_pending_upbit():
    """매수 미체결(pending/parked) 중에는 tp1_pct·track·entry_krw·entered_at을 지우지 않는다"""
    reset()
    state = {"half_sold": False, "peak_pnl": 0.0, "entered_at": 111.0,
             "tp1_pct": 4.2, "track": "A", "entry_krw": 250_000.0}
    up.trailing_state["KRW-BUY"] = dict(state)
    up.pending_orders["KRW-BUY"] = {
        "side": "buy", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
        "status": up.ORDER_STATUS_ACCEPTED, "ts": time.time(), "reason": "주도눌림",
    }
    up.prune_stale_trailing_state({})   # 아직 체결 전(보유 0)
    assert up.trailing_state.get("KRW-BUY") == state, \
        f"매수 미체결 중 진입 상태가 삭제됨: {up.trailing_state}"

    # 매도 때문에 보존한 매수 추적(parked_buy_orders)도 아직 체결 전이다
    up.parked_buy_orders["KRW-BUY"] = dict(up.pending_orders.pop("KRW-BUY"))
    up.prune_stale_trailing_state({})
    assert up.trailing_state.get("KRW-BUY") == state, "parked 매수 추적 중 상태가 삭제됨"

    # 추적이 끝나고 보유·봇관리에도 없으면 정리한다
    up.parked_buy_orders.clear()
    up.prune_stale_trailing_state({})
    assert "KRW-BUY" not in up.trailing_state, "체결·보유·주문 모두 없는데 상태가 남음"


def test_public_quote_throttle_and_session_reuse_upbit():
    """공개 시세는 재사용 세션으로 조회하고 호출 간 최소 간격을 지킨다(429 예방)"""
    reset()
    old = {"sleep": up.API_SLEEP_FN, "throttle": up.PUBLIC_QUOTE_THROTTLE,
           "session": up._QUOTE_SESSION, "unavail": up._QUOTE_SESSION_UNAVAILABLE,
           "requests": up.requests}
    delays = []
    calls = []
    markets = [{"market": "KRW-AAA", "market_event": {"warning": False}},
               {"market": "KRW-BBB", "market_event": {"warning": False}}]
    tickers = [{"market": "KRW-BBB", "acc_trade_price_24h": 9e11, "signed_change_rate": 0.01},
               {"market": "KRW-AAA", "acc_trade_price_24h": 1e12, "signed_change_rate": 0.02}]

    class _Resp:
        status_code = 200

        def __init__(self, data):
            self._d = data

        def json(self):
            return self._d

    class _Sess:
        def get(self, url, **kw):
            calls.append(url)
            return _Resp(tickers if url.endswith("/v1/ticker") else markets)

    def _no_direct_get(*a, **k):
        raise AssertionError("공개 시세는 재사용 세션을 써야 합니다")

    up._QUOTE_SESSION = _Sess()
    up._QUOTE_SESSION_UNAVAILABLE = False
    up.PUBLIC_QUOTE_THROTTLE = up.ApiThrottle(0.05)
    up.API_SLEEP_FN = lambda s: delays.append(float(s))
    up.requests = types.SimpleNamespace(get=_no_direct_get)
    try:
        got = up.get_top_krw_tickers(1)
    finally:
        up.API_SLEEP_FN = old["sleep"]
        up.PUBLIC_QUOTE_THROTTLE = old["throttle"]
        up._QUOTE_SESSION = old["session"]
        up._QUOTE_SESSION_UNAVAILABLE = old["unavail"]
        up.requests = old["requests"]
    assert got == ["KRW-AAA"], f"거래대금 상위 추출 실패: {got}"
    assert len(calls) == 2, f"시장·티커 2회 모두 세션으로 가야 함: {calls}"
    assert any(d > 0 for d in delays), f"공개 시세 스로틀 대기가 없음: {delays}"

    # Session이 없는 환경(테스트 스텁 등)에서는 기존 requests.get으로 폴백한다
    calls2 = []

    def _direct(url, **kw):
        calls2.append(url)
        return _Resp(markets if url.endswith("isDetails=true") else [])

    up._QUOTE_SESSION = None
    up._QUOTE_SESSION_UNAVAILABLE = False
    up.PUBLIC_QUOTE_THROTTLE = up.ApiThrottle(0.0)
    up.requests = types.SimpleNamespace(get=_direct)
    try:
        assert up.quote_session() is None, "Session 없는 환경에서 세션을 만들어선 안 됨"
        up.get_top_krw_tickers(1)
    finally:
        up.PUBLIC_QUOTE_THROTTLE = old["throttle"]
        up._QUOTE_SESSION = old["session"]
        up._QUOTE_SESSION_UNAVAILABLE = old["unavail"]
        up.requests = old["requests"]
    assert calls2 and calls2[0].endswith("isDetails=true"), f"폴백 조회 실패: {calls2}"


def test_quote_wrappers_throttle_pyupbit_calls_upbit():
    """pyupbit 공개 시세 호출도 같은 스로틀을 거친다(인자 전달 포함)"""
    reset()
    old = {"sleep": up.API_SLEEP_FN, "throttle": up.PUBLIC_QUOTE_THROTTLE,
           "ohlcv": _pyupbit.get_ohlcv}
    delays = []
    seen = {}

    def _ohlcv(ticker, interval="minute15", count=60):
        seen["args"] = (ticker, interval, count)
        return "df"

    _pyupbit.get_ohlcv = _ohlcv
    up.PUBLIC_QUOTE_THROTTLE = up.ApiThrottle(0.05)
    up.API_SLEEP_FN = lambda s: delays.append(float(s))
    try:
        assert up.quote_ohlcv("KRW-AAA", "minute60", 31) == "df"
        up.quote_ohlcv("KRW-AAA", "minute15", 96)
    finally:
        up.API_SLEEP_FN = old["sleep"]
        up.PUBLIC_QUOTE_THROTTLE = old["throttle"]
        _pyupbit.get_ohlcv = old["ohlcv"]
    assert seen["args"] == ("KRW-AAA", "minute15", 96), f"pyupbit 인자 전달 오류: {seen}"
    assert any(d > 0 for d in delays), f"pyupbit 공개 시세 스로틀 없음: {delays}"


def test_warn_manual_reconcile_prints_kst_time_upbit():
    """[수동대사필요] 의도시각은 KST 기준으로 표시한다(UTC 서버 9시간 오차 제거)"""
    from zoneinfo import ZoneInfo
    reset()
    ts = 1_764_633_600.0   # 2025-12-02 06:00 KST = 2025-12-01 21:00 UTC
    old_kst = up.KST
    up.KST = ZoneInfo("UTC")   # 봇이 '설정된 시간대'를 실제로 쓰는지로 검증한다
    try:
        out = capture_stdout(lambda: up.warn_manual_reconcile(
            "KRW-X", {"ts": ts, "qty": 1.0, "side": "buy", "intent_id": "T-1"}, 1800, True))
    finally:
        up.KST = old_kst
    utc_txt = datetime.fromtimestamp(ts, tz=ZoneInfo("UTC")).strftime("%m-%d %H:%M:%S")
    kst_naive_txt = datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S")
    assert f"의도시각 {utc_txt}" in out, f"tz=KST(현재 패치된 UTC) 적용 안 됨: {out}"
    assert f"의도시각 {kst_naive_txt}" not in out or utc_txt == kst_naive_txt, \
        "서버 로컬시각(naive)으로 출력됨"


def test_note_profit_exit_only_on_confirmed_fill_upbit():
    """목표익절(+2R)만 실제 체결이 확인된 경우 30분 재진입 잠금 / 손절·시간청산은 잠그지 않는다"""
    reset()
    orig_sell = up.execute_sell

    def _accepted_unfilled(*a, **k):
        return {"accepted": True, "filled_qty": 0.0, "fill_price": 0.0,
                "pending_qty": 10.0, "order_no": "u-1"}

    def _filled(qty=10.0):
        return lambda *a, **k: {"accepted": True, "filled_qty": qty, "fill_price": 1_160.0,
                                "pending_qty": 0.0, "order_no": "u-2"}

    try:
        # ① 목표익절(+2R, r 2.5% → +5%): 접수만 되고 미체결 → 잠금 없음
        quotes({"KRW-F": 1_160.0})   # +16% ≥ +5%(2R)
        up.execute_sell = _accepted_unfilled
        up.monitor_positions({"KRW-F": {"qty": 10.0, "avg_price": 1_000.0}})
        assert "KRW-F" not in up.profit_exit_ts, "미체결 목표익절인데 30분 재진입 잠금이 걸림"

        # ② 목표익절: 체결 확인 → 잠금
        up.trailing_state.clear()
        up.pending_orders.clear()
        up.execute_sell = _filled()
        up.monitor_positions({"KRW-F": {"qty": 10.0, "avg_price": 1_000.0}})
        assert "KRW-F" in up.profit_exit_ts, "체결됐는데 30분 재진입 잠금이 없음"

        # ③ 손절·시간청산은 체결돼도 익절 잠금 대상이 아니다
        up.profit_exit_ts.clear()
        up.pending_orders.clear()
        up.execute_sell = _filled()
        up.trailing_state["KRW-SL2"] = {"half_sold": False, "peak_pnl": 0.0, "entered_at": time.time(),
                                        "hold_base_ts": time.time(), "r_pct": 2.5}
        quotes({"KRW-SL2": 970.0})   # -3% ≤ -2.5%(1R)
        up.monitor_positions({"KRW-SL2": {"qty": 10.0, "avg_price": 1_000.0}})
        assert "KRW-SL2" not in up.profit_exit_ts, "손절 체결에 익절 재진입 잠금이 걸림"
        up.trailing_state["KRW-TX"] = {"half_sold": False, "peak_pnl": 0.1,
                                        "entered_at": time.time() - up.MAX_HOLD_SEC - 5,
                                        "hold_base_ts": time.time() - up.MAX_HOLD_SEC - 5, "r_pct": 2.5}
        quotes({"KRW-TX": 1_001.0})
        up.monitor_positions({"KRW-TX": {"qty": 10.0, "avg_price": 1_000.0}})
        assert "KRW-TX" not in up.profit_exit_ts, "시간청산 체결에 익절 재진입 잠금이 걸림"
    finally:
        up.execute_sell = orig_sell


def test_calc_wilder_rsi_fails_closed_on_nan_upbit():
    """RSI 계산 불가(NaN·무변동)는 50.0이 아니라 None → 진입 건너뜀"""
    import pandas as pd
    reset()
    _patched_rsi = up.calc_wilder_rsi
    up.calc_wilder_rsi = _ORIGINAL_CALC_RSI   # 앞선 테스트가 남긴 monkeypatch 제거
    try:
        _assert_rsi_fail_closed(pd)
    finally:
        up.calc_wilder_rsi = _patched_rsi


def _assert_rsi_fail_closed(pd):
    nan_tail = pd.Series([float("nan")] * 25)
    assert up.calc_wilder_rsi(nan_tail, 14) is None, "NaN 시계열인데 숫자를 돌려줌(예전 50.0 폴백)"
    inf_series = pd.Series([float("inf")] * 25)
    assert up.calc_wilder_rsi(inf_series, 14) is None, "inf 시계열인데 숫자를 돌려줌"
    # 봉이 period보다 적으면 계산 불가 → None
    assert up.calc_wilder_rsi(pd.Series([100.0, 101.0, 102.0]), 14) is None, "봉 부족인데 숫자를 돌려줌"
    # 부이 #426: 무변동(avg_gain=avg_loss=0)은 결측이 아니라 중립 50.0
    flat = pd.Series([100.0] * 25)
    val_flat = up.calc_wilder_rsi(flat, 14)
    assert val_flat == 50.0, f"무변동(avg_loss=0·avg_gain=0)은 50.0이어야 함: {val_flat!r}"
    # 부이 #426: 전부 상승(avg_loss == 0·avg_gain > 0)은 정상 100.0 — None이면 강종목 진입이 막힌다
    rising = pd.Series([100.0 + i for i in range(25)])
    assert up.calc_wilder_rsi(rising, 14) == 100.0, f"전부 상승인데 RSI가 100이 아님: {up.calc_wilder_rsi(rising, 14)!r}"
    falling = pd.Series([100.0 - i for i in range(25)])
    assert up.calc_wilder_rsi(falling, 14) == 0.0, f"전부 하락인데 RSI가 0이 아님: {up.calc_wilder_rsi(falling, 14)!r}"
    mixed = pd.Series([100.0 + (5.0 if i % 2 else -5.0) for i in range(40)])
    val = up.calc_wilder_rsi(mixed, 14)
    assert val is not None and 0.0 <= val <= 100.0, f"정상 시계열 RSI 계산 실패: {val!r}"

    class _DF(dict):
        def __len__(self):
            return 40

    df = _DF(close=pd.Series([100.0] * 40), high=pd.Series([101.0] * 40),
             low=pd.Series([99.0] * 40), open=pd.Series([100.0] * 40),
             volume=pd.Series([1.0] * 40))
    assert up.is_downtrend_bounce_ready(df, None) is False, "RSI None인데 트랙 B 비교로 들어감"
    assert up.is_uptrend_pullback_ready(df, None) == (False, 0.0), "RSI None인데 트랙 A 판정 통과"


def test_public_quote_get_counts_second_429_cooldown_upbit():
    """public_quote_get 2차 429에서도 note_rate_limited()로 쿨다운을 누적한다(부이 #426)"""
    reset()
    orig_throttle = up.PUBLIC_QUOTE_THROTTLE
    orig_session = up.quote_session

    class _Resp:
        def __init__(self, status):
            self.status_code = status
            self.headers = {}

    calls = {"n": 0, "notes": 0}

    class _Throttle:
        def wait(self):
            return 0.0

        def note_rate_limited(self, retry_after=None):
            calls["notes"] += 1
            return 2.0

    class _Sess:
        def get(self, url, **kwargs):
            calls["n"] += 1
            return _Resp(429)

    up.PUBLIC_QUOTE_THROTTLE = _Throttle()
    up.quote_session = lambda: _Sess()
    try:
        out = capture_stdout(lambda: up.public_quote_get("https://api.upbit.com/test"))
        assert out is not None and calls["n"] == 2, f"429 재시도 횟수가 1회가 아님: {calls}"
        assert calls["notes"] == 2, f"2차 429에서 쿨다운을 기록하지 않음(기록 {calls['notes']}회)"
        # 1차 429 후 정상 응답이면 재시도 후 반환하고 기록은 1회
        calls.update(n=0, notes=0)

        class _SessOK:
            def get(self, url, **kwargs):
                calls["n"] += 1
                return _Resp(429 if calls["n"] == 1 else 200)

        up.quote_session = lambda: _SessOK()
        resp = capture_stdout(lambda: up.public_quote_get("https://api.upbit.com/test"))
        assert resp is not None and calls["notes"] == 1, f"정상 복구 시 쿨다운 기록 {calls['notes']}회"
    finally:
        up.PUBLIC_QUOTE_THROTTLE = orig_throttle
        up.quote_session = orig_session


def test_delayed_target_or_trailing_fill_sets_profit_lock_upbit():
    """목표익절·트레일링 매도가 pending → 지연 체결 확정되어도 30분 재진입 잠금(부이 #426)"""
    reset()
    for reason in ("목표익절 +15.20%", "트레일링 +4.80%", "1차익절 +3.10%"):
        up.profit_exit_ts.clear()
        info = {"side": "sell", "qty": 10.0, "remaining_qty": 10.0, "filled_qty": 0.0,
                "ts": time.time(), "order_no": "O-PROFIT", "price_ref": 1_150.0,
                "avg_price": 1_000.0, "reason": reason, "status": up.ORDER_STATUS_ACCEPTED}
        assert up.is_profit_exit_reason(reason), f"익절 사유로 분류되지 않음: {reason}"
        assert up.note_profit_exit_fill_once("KRW-PF", info) is True, f"{reason} 지연 체결 잠금이 안 걸림"
        assert up.profit_reentry_blocked("KRW-PF") is True, f"{reason} 재진입 잠금 없음"
        # 같은 주문의 추가 체결로 잠금 시각을 밀지 않는다
        first = up.profit_exit_ts["KRW-PF"]
        assert up.note_profit_exit_fill_once("KRW-PF", info) is False
        assert up.profit_exit_ts["KRW-PF"] == first
    # 손절·시간청산은 익절 잠금 대상이 아니다
    for reason in ("손절 -2.60%", "시간청산 -0.20%"):
        assert up.is_profit_exit_reason(reason) is False, reason
        assert up.note_profit_exit_fill_once("KRW-NP", {"side": "sell", "reason": reason}) is False
        assert up.profit_reentry_blocked("KRW-NP") is False

    # confirm_pending_order 지연 체결 경로에서도 동일하게 걸린다
    up.profit_exit_ts.clear()
    fake = FakeUpbit(cash=0.0, balances={"PF": [10.0, 1_000.0]}, price=1_150.0)
    fake.sell_behavior = "none"
    up.upbit = fake
    quotes({"KRW-PF": 1_150.0})
    up.bot_managed_qty["KRW-PF"] = 10.0
    up.trailing_state["KRW-PF"] = {"half_sold": False, "trailing_active": True,
                                  "peak_pnl": 16.0, "trail_floor": 4.5, "entered_at": time.time()}
    pos = {"KRW-PF": {"qty": 10.0, "avg_price": 1_000.0}}
    capture_stdout(lambda: up.monitor_positions(pos))
    info = up.pending_orders.get("KRW-PF")
    assert info is not None, "목표익절 매도가 pending에 남지 않음"
    assert up.profit_reentry_blocked("KRW-PF") is False, "아직 미체결인데 잠금이 걸림"
    fake.fill_order(info["order_no"], 10.0)
    out = capture_stdout(lambda: up.reconcile_pending_orders(pos))
    assert up.profit_reentry_blocked("KRW-PF") is True, f"지연 체결된 목표익절에 잠금이 안 걸림: {out[-300:]}"
    assert "익절잠금" in out or "회전잠금" in out, f"잠금 로그가 없음: {out[-300:]}"


def test_sell_fill_without_avg_price_blocks_new_buys_upbit():
    """매도 체결의 평단·체결가 미상 → [손익미반영] 경고 + 당일 신규 매수 보류(fail-closed, 부이 #433)"""
    reset()
    up.DRY_RUN = False
    up.bot_managed_qty["KRW-NP"] = 100.0
    first = _capture("sell_no_fill_price", lambda: up.record_fill(
        "KRW-NP", "sell", 100.0, 0.0, avg_price=1_000.0, source="테스트"))
    assert up.pnl_unresolved_block_buys is True, "평단·체결가 미상 매도인데 매수 보류 플래그가 안 섰음"
    assert "KRW-NP" in up.pnl_unresolved_tickers
    assert "[손익미반영]" in first, "경고 로그가 없음"
    second = _capture("sell_no_avg_price", lambda: up.record_fill(
        "KRW-NP2", "sell", 1.0, 1_000.0, avg_price=0.0, source="테스트"))
    assert "[손익미반영]" in second, "평단 미상 경고가 없음"
    assert up.daily_realized_pnl_krw == 0.0, "계산 불가인데 손익을 반영함"
    # 신규 매수 순회는 즉시 중단
    up.ignored_tickers.clear()
    up.daily_buys = 0
    blocked_out = _capture("scan_blocked", lambda: up.scan_and_buy({}, {}, 10_000_000, tickers=[]))
    assert "[매수중단]" in blocked_out, f"순손익 미반영 상태인데 신규 매수 순회가 돌아감: {blocked_out[-300:]}"
    assert up.scan_and_buy({}, {}, 10_000_000, tickers=[]) == 0
    # 상태 파일에 보존되어 재시작해도 풀리지 않는다
    up.save_state("2026-12-02")
    saved = read_state()
    assert saved.get("pnl_unresolved_block_buys") is True, "상태 파일에 보류 플래그가 없음"
    assert "KRW-NP" in saved.get("pnl_unresolved_tickers", [])
    # 정상 매도(평단·체결가 모두 유효)는 플래그를 세우지 않고 손익을 반영한다
    reset()
    up.bot_managed_qty["KRW-OK2"] = 1.0
    capture_stdout(lambda: up.record_fill("KRW-OK2", "sell", 1.0, 1_010.0, avg_price=1_000.0, source="테스트"))
    assert up.pnl_unresolved_block_buys is False, "정상 매도인데 매수 보류가 걸림"
    assert up.daily_realized_pnl_krw != 0.0, "정상 매도의 손익이 반영되지 않음"


def _capture(tag, fn):
    """capture_stdout 결과를 문자열로 돌려주는 테스트 도우미."""
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        fn()
    finally:
        sys.stdout = old
    return buf.getvalue()


def test_max_daily_buys_is_50_and_blocks_scan_upbit():
    """2026-12-02 원석님 요청: 업비트 하루 신규 매수 한도 20 → 50회(손절·손실 한도는 그대로)"""
    reset()
    assert up.MAX_DAILY_BUYS == 50, f"하루 매수 한도가 50회가 아님: {up.MAX_DAILY_BUYS}"
    assert up.MAX_DAILY_STOP_LOSSES == 2, f"일일 손절 한도가 바뀜: {up.MAX_DAILY_STOP_LOSSES}"
    assert up.MAX_DAILY_LOSS_KRW == -10_000, f"일일 손실 한도가 바뀜: {up.MAX_DAILY_LOSS_KRW}"
    up.daily_buys = up.MAX_DAILY_BUYS
    assert up.scan_and_buy({}, {}, 10_000_000) == 0, "한도 도달인데 신규 매수 순회가 돌아감"


class Pyupbit0233SigClient:
    """pyupbit 0.2.33 `Upbit`의 get_order 시그니처를 그대로 흉내낸 클라이언트.

    `get_order(state="wait")`처럼 ticker_or_uuid 없이 호출하면 실서버와 같은 TypeError가 난다.
    전체 미체결 목록 메서드(get_orders)는 없다.
    """

    def __init__(self):
        self.order_calls = []

    def get_order(self, ticker_or_uuid, state="wait", page=1, limit=100, contain_req=False):
        self.order_calls.append((ticker_or_uuid, state))
        return {}


def test_fetch_open_orders_no_client_typeerror_warning():
    """회귀(2026-12-02 VM 로그): pyupbit 0.2.33에서 `get_order(state=...)` TypeError를 내던 호출을 없애고

    서명 GET /v1/orders/open 한 번으로 미체결 목록을 받는다(실패 호출 0회·경고 0건)."""
    reset()
    client = Pyupbit0233SigClient()
    up.upbit = client
    calls = []
    row = {"uuid": "u-open-1", "market": "KRW-OPEN", "side": "bid", "state": "wait",
           "volume": "10", "executed_volume": "0", "remaining_volume": "10",
           "identifier": "SUB-B-KRW-OPEN-1-abcd", "created_at": iso(time.time())}

    def transport(method, path, params):
        calls.append((method, path, dict(params)))
        return [row]

    up.API_CALL_TRANSPORT = transport
    got = {}
    out = _capture("fetch", lambda: got.update(rows=up.fetch_open_orders()))
    rows = got.get("rows")
    assert rows == [row], f"서명 조회로 미체결 목록을 받지 못함: {rows}"
    assert calls == [("get", "/v1/orders/open", {"state": "wait"})], \
        f"미체결 목록이 정확히 1회 호출이 아님(실패 호출 잔존?): {calls}"
    assert client.order_calls == [], f"전체 목록 조회에 단건용 get_order를 씀: {client.order_calls}"
    assert "클라이언트 조회 불가" not in out and "TypeError" not in out, f"TypeError 경고가 남음: {out}"


def test_fetch_open_orders_client_list_failure_warns_once_then_signed():
    """클라이언트 목록 조회가 실패해도 서명 조회로 넘어가고, 경고는 프로세스당 1회만 남긴다."""
    reset()

    class BrokenListClient(Pyupbit0233SigClient):
        def get_orders(self, state=None, **kwargs):
            raise RuntimeError("목록 조회 미지원")

    up.upbit = BrokenListClient()
    up.API_CALL_TRANSPORT = lambda method, path, params: []
    first = _capture("1회차", lambda: up.fetch_open_orders())
    second = _capture("2회차", lambda: up.fetch_open_orders())
    assert first.count("[미체결조회] 클라이언트 목록 조회 실패") == 1, f"1회차 경고 누락/중복: {first}"
    assert "클라이언트 목록 조회 실패" not in second, f"매 순회 같은 경고를 반복함: {second}"


def test_fetch_open_orders_signed_failure_returns_none_without_crash():
    """서명 조회도 실패하면 None을 돌려 저장된 기록으로 진행한다(기존 동작 유지·예외 전파 없음)."""
    reset()
    up.upbit = Pyupbit0233SigClient()

    def transport(method, path, params):
        raise RuntimeError("업비트 서버 오류 503")

    up.API_CALL_TRANSPORT = transport
    seen = {}
    log = _capture("실패", lambda: seen.update(rows=up.fetch_open_orders()))
    assert seen.get("rows") is None, f"조회 실패인데 목록을 돌려줌: {seen}"
    assert "[미체결조회오류]" in log, f"조회 실패 안내가 없음: {log}"
    assert up.sync_open_orders_from_account() == 0, "조회 실패인데 pending을 복원함"


def test_sync_open_orders_from_signed_list_keeps_stop_loss_metadata():
    """서명 목록 조회 경로로도 손절 표식(identifier -SL-) pending 복원이 그대로 동작한다."""
    reset()
    up.upbit = Pyupbit0233SigClient()
    sl_id = "SUB-SL-KRW-SL-1796000000000-abcd"
    up.API_CALL_TRANSPORT = lambda method, path, params: [
        {"uuid": "u-sl-1", "market": "KRW-SL", "side": "ask", "state": "wait",
         "volume": "3", "executed_volume": "0", "remaining_volume": "3",
         "identifier": sl_id, "created_at": iso(time.time())},
    ]
    assert up.sync_open_orders_from_account() == 1, "미체결 복원 건수 불일치"
    info = up.pending_orders.get("KRW-SL") or {}
    assert info.get("side") == "sell" and info.get("is_stop_loss") is True, f"손절 표식 유실: {info}"
    assert info.get("intent_id") == sl_id and float(info.get("remaining_qty")) == 3.0, f"복원 메타 불일치: {info}"


def test_query_upbit_order_single_order_path_unchanged():
    """단일 주문 조회는 pyupbit 시그니처에 맞춰 주문번호를 위치 인자로 넘긴다(변경 없음)."""
    reset()

    class SingleOrderClient(Pyupbit0233SigClient):
        def get_order(self, ticker_or_uuid, state="wait", page=1, limit=100, contain_req=False):
            self.order_calls.append((ticker_or_uuid, state))
            return {"uuid": ticker_or_uuid, "state": "done", "executed_volume": "2",
                    "remaining_volume": "0", "price": "2000",
                    "trades": [{"price": "1000", "volume": "2"}]}

    client = SingleOrderClient()
    up.upbit = client
    q = up.query_upbit_order("u-42", "buy", 2.0)
    assert q is not None and q["filled_qty"] == 2.0 and q["fill_price"] == 1000.0, f"단건 조회 결과 오류: {q}"
    assert client.order_calls and client.order_calls[0][0] == "u-42", f"주문번호를 위치 인자로 넘기지 않음: {client.order_calls}"


def test_calc_wilder_rsi_nan_last_bar_is_none_upbit():
    """마지막 봉이 NaN이면 ewm(adjust=False)이 직전 값을 이월해 숫자가 나온다 → None으로 막는다(제미나이 최종 리뷰)."""
    import pandas as pd
    reset()
    patched = up.calc_wilder_rsi
    up.calc_wilder_rsi = _ORIGINAL_CALC_RSI
    try:
        base = pd.Series([100.0 + (1.0 if i % 3 else -1.0) for i in range(30)])
        assert up.calc_wilder_rsi(base, 14) is not None, "정상 시계열 RSI가 None"
        tail_nan = base.copy()
        tail_nan.iloc[-1] = float("nan")
        assert up.calc_wilder_rsi(tail_nan, 14) is None, "마지막 봉 NaN을 이월해 숫자 RSI를 돌려줌(과거 봉 기준 진입)"
        # 강종목(직전까지 전부 상승) 뒤에 NaN이 붙어도 100.0으로 통과하지 않는다
        rising_nan = pd.Series([100.0 + i for i in range(30)])
        rising_nan.iloc[-1] = float("nan")
        assert up.calc_wilder_rsi(rising_nan, 14) is None, "상승 시계열 끝 NaN인데 100.0을 돌려줌"
    finally:
        up.calc_wilder_rsi = patched


def test_log_rotation_keeps_disk_bounded_upbit():
    """jsonl 기록이 LOG_MAX_BYTES를 넘으면 .1~.N 백업으로 돌려 원본을 비운다(무인 가동 디스크 보호)."""
    reset()
    old_max, old_backups = up.LOG_MAX_BYTES, up.LOG_BACKUPS
    tmpdir = tempfile.mkdtemp(prefix="upbit_rot_")
    try:
        up.LOG_MAX_BYTES = 100
        up.LOG_BACKUPS = 2
        p = pathlib.Path(tmpdir) / "x.jsonl"
        p.write_text("a" * 200, encoding="utf-8")
        up.rotate_log_if_needed(p)
        assert not p.exists(), "로테이션 후 원본 파일이 그대로 남아 있음"
        bak1 = p.with_name("x.jsonl.1")
        assert bak1.exists() and bak1.stat().st_size == 200, "백업 .1이 없거나 크기가 다름"
        assert p.with_name("x.jsonl.2").exists() is False
        p.write_text("b" * 200, encoding="utf-8")
        up.rotate_log_if_needed(p)
        assert p.with_name("x.jsonl.2").exists(), "두 번째 로테이션에서 .2 백업이 만들어지지 않음"
        assert not p.with_name("x.jsonl.3").exists(), "LOG_BACKUPS(2)를 넘는 백업이 생김"
        # 임계 이하 파일은 건드리지 않는다
        small = pathlib.Path(tmpdir) / "small.jsonl"
        small.write_text("c" * 10, encoding="utf-8")
        up.rotate_log_if_needed(small)
        assert small.stat().st_size == 10 and not small.with_name("small.jsonl.1").exists()
    finally:
        up.LOG_MAX_BYTES, up.LOG_BACKUPS = old_max, old_backups


# =====================================================================
# 2026-12-02 제미나이 냉정 검증 급소 3종(ATR 사이징·시간청산 손실 쿨다운)
# =====================================================================
def test_risk_budget_cap_for_r_sizes_with_atr_stop_upbit():
    """매수금액 상한을 'r_pct + 왕복비용 0.30%'로 계산한다(손실 한도 3,500원 고정)."""
    reset()
    assert abs(up.TOTAL_RISK_PCT - 2.8) < 1e-9, up.TOTAL_RISK_PCT
    assert up.risk_budget_cap() == 125_000, up.risk_budget_cap()
    # 고정 2.5% 손절 → 종전과 같은 125,000원(하위 호환)
    assert up.risk_budget_cap_for_r(2.5) == 125_000, up.risk_budget_cap_for_r(2.5)
    # 1.2% → 3,500 ÷ 1.50% = 233,333원(칸 상한 200,000원이 실제로 적용됨)
    assert up.risk_budget_cap_for_r(1.2) == 233_333, up.risk_budget_cap_for_r(1.2)
    # 5.0% → 3,500 ÷ 5.30% = 66,038원
    assert up.risk_budget_cap_for_r(5.0) == 66_038, up.risk_budget_cap_for_r(5.0)
    # 비정상·ATR 실패 → 고정 2.8% 기준(안전 폴백)
    for bad in (None, "abc", float("nan"), float("inf"), 0, -1.0):
        assert up.risk_budget_cap_for_r(bad) == 125_000, f"비정상 r_pct({bad!r}) 폴백 오류"
    # 시드·허용손실 인자 반영
    assert up.risk_budget_cap_for_r(2.5, seed=2_000_000) == 250_000
    assert up.risk_budget_cap_for_r(2.5, risk_pct=0.7) == 250_000
    # 예상손실 = 금액 × (r + 0.30%)
    assert abs(up.position_risk_with_r(125_000, 2.5) - 3_500) < 1e-6
    assert abs(up.position_risk_with_r(200_000, 1.2) - 3_000) < 1e-6
    assert abs(up.position_risk_with_r(125_000, 5.0) - 6_625) < 1e-6
    assert abs(up.position_risk_with_r(125_000, None) - 3_500) < 1e-6, "r 미상은 고정 2.8%로 폴백"


def test_scan_sizes_entry_by_atr_stop_upbit():
    """진입 금액이 1h ATR 손절폭에 따라 조절된다 — 좁으면 칸 상한까지, 넓으면 줄어든다."""
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    # ① 좁은 손절 1.2% → 계산상 233,333원이나 칸당 상한 200,000원
    reset()
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-SZ1", series, price, exit_r_pct=1.2)
    try:
        out = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-SZ1"]))
    finally:
        restore()
    buys = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"]
    assert buys, f"ATR 1.2%에서 진입 자체가 막힘: {out[-400:]}"
    assert abs(float(buys[0][2]) - 200_000) <= 1, f"칸 상한 200,000원이 아님: {buys[0]}"
    st = up.trailing_state.get("KRW-SZ1") or {}
    assert abs(float(st.get("entry_krw") or 0) - 200_000) <= 1, st
    assert abs(float(st.get("r_pct") or 0) - 1.2) < 1e-9, st
    assert "[사이징]" in out, f"사이징 근거 로그가 없음: {out[-500:]}"
    # ② 넓은 손절 5.0% → 66,038원(3,500 ÷ 5.30%)
    reset()
    fake2 = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake2
    restore = _scan_stubs("KRW-SZ2", series, price, exit_r_pct=5.0)
    try:
        capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-SZ2"]))
    finally:
        restore()
    buys2 = [c for c in fake2.account_calls if isinstance(c, tuple) and c[0] == "buy"]
    assert buys2, "ATR 5.0%에서 진입이 막힘"
    assert abs(float(buys2[0][2]) - 66_038) <= 1, f"넓은 손절 사이징 오류: {buys2[0]}"
    # ③ 손익비 확인: 1회 진입의 예상손실이 허용 한도(3,500원)를 넘지 않는다
    for amount, r in ((200_000.0, 1.2), (66_038.0, 5.0)):
        assert up.position_risk_with_r(amount, r) <= 3_500 + 1.0, (amount, r)


def test_scan_sizes_with_fallback_when_atr_missing_upbit():
    """ATR 조회 실패 → 2.5% 폴백으로 매수금액 125,000원(종전과 동일)·진입은 막지 않는다."""
    reset()
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    restore = _scan_stubs("KRW-SZ3", series, price, exit_r_pct=None)
    try:
        out = capture_stdout(lambda: up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-SZ3"]))
    finally:
        restore()
    buys = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"]
    assert buys, f"ATR 실패라고 진입을 막음(안전 폴백이어야 함): {out[-400:]}"
    assert abs(float(buys[0][2]) - 125_000) <= 1, f"ATR 실패 폴백 금액이 다름: {buys[0]}"
    st = up.trailing_state.get("KRW-SZ3") or {}
    assert "r_pct" not in st, f"ATR을 못 구했는데 r_pct를 고정 저장함: {st}"
    assert "ATR 계산 불가" in out, out[-400:]


def test_concurrent_risk_uses_atr_stop_pct_upbit():
    """동시위험 판정도 신규 진입의 실제 손절폭(r+0.30%)으로 잰다(고정 2.8% 과대계상 방지)."""
    reset()
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake
    up.bot_managed_qty["KRW-P1"] = 0.1
    _trk_entry("KRW-P1", "A", 125_000)          # 기존 위험 125,000×2.8% = 3,500원
    managed = {"KRW-P1": {"qty": 0.1, "avg_price": 1_250_000.0}}
    restore = _scan_stubs("KRW-CR", series, price, exit_r_pct=1.2)
    try:
        out = capture_stdout(lambda: up.scan_and_buy(managed, {}, 1_000_000, tickers=["KRW-CR"]))
    finally:
        restore()
    # 200,000×1.5% = 3,000원 → 기존 3,500 + 3,000 = 6,500 ≤ 8,750원(통과).
    # 고정 2.8%로 쟀다면 200,000×2.8% = 5,600 → 9,100원으로 잘못 막혔을 것이다.
    buys = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "buy"]
    assert buys, f"실제 위험이 한도 안인데 동시위험으로 막힘: {out[-600:]}"
    assert "[동시위험한도]" not in out, out[-600:]


def test_time_exit_is_loss_judges_net_of_fee_upbit():
    """시간청산 손실 판정: 가격 손익 − 왕복 수수료 0.10% < 0 이면 순손실."""
    reset()
    assert up.time_exit_is_loss(-0.01) is True
    assert up.time_exit_is_loss(0.0) is True          # 수수료 빼면 -0.10%
    assert up.time_exit_is_loss(0.05) is True         # +0.05% − 0.10% = -0.05%
    assert up.time_exit_is_loss(0.10) is False        # 본전
    assert up.time_exit_is_loss(0.5) is False
    for bad in (None, "abc", float("nan")):
        assert up.time_exit_is_loss(bad) is False, bad


def test_time_exit_loss_sets_24h_cooldown_upbit():
    """시간청산이 순손실이면 24시간 재진입 금지 — 즉시 체결·익절 예외·일일 손절 횟수 불변."""
    # ① -1.0% 시간청산 → 쿨다운 24시간
    reset()
    fake = FakeUpbit(cash=0.0, balances={"H": [100.0, 1000.0]}, price=990.0)
    up.upbit = fake
    quotes({"KRW-H": 990.0})
    up.bot_managed_qty["KRW-H"] = 100.0
    up.trailing_state["KRW-H"] = {"half_sold": False, "peak_pnl": 0.0, "entered_at": time.time(),
                                  "hold_base_ts": time.time() - up.MAX_HOLD_SEC - 5, "r_pct": 1.2}
    pos = {"KRW-H": {"qty": 100.0, "avg_price": 1000.0}}
    out = capture_stdout(lambda: up.monitor_positions(pos))
    sells = [c for c in fake.account_calls if isinstance(c, tuple) and c[0] == "sell"]
    assert sells, f"4시간 경과인데 시간청산 없음: {fake.account_calls}"
    until = up.stop_loss_cooldown.get("KRW-H")
    assert until, f"손실 시간청산인데 24시간 재진입 금지가 없음: {out[-400:]}"
    assert until - time.time() > up.STOP_LOSS_COOLDOWN_SEC - 60, until - time.time()
    assert "[시간청산손실쿨다운]" in out, out[-400:]
    assert up.daily_stop_losses == 0, "시간청산은 일일 손절 횟수를 올리지 않는다"
    # 재시작해도 유지되게 상태 파일에 저장된다(실제 루프는 monitor_positions 직후 save_state를 부른다)
    up.save_state(up.today_str_now())
    saved = read_state()
    assert "KRW-H" in (saved.get("stop_loss_cooldown") or {}), "쿨다운이 상태 파일에 없음"
    # 쿨다운 중에는 같은 코인을 다시 사지 않는다
    series = ([100 + i * 1.0 for i in range(50)]
              + [150.0, 147.0, 146.0, 149.0, 152.0, 155.0, 158.0, 160.0, 161.5, 162.5])
    price = series[-1]
    fake2 = FakeUpbit(cash=1_000_000.0, price=price)
    up.upbit = fake2
    restore = _scan_stubs("KRW-H", series, price)
    try:
        bought = up.scan_and_buy({}, {}, 1_000_000, tickers=["KRW-H"])
    finally:
        restore()
    assert bought == 0, "쿨다운 중인 코인을 다시 매수함"
    assert not [c for c in fake2.account_calls if isinstance(c, tuple) and c[0] == "buy"]

    # ② 가격 손익 +0.05%도 수수료 빼면 순손실 → 쿨다운
    reset()
    fake = FakeUpbit(cash=0.0, balances={"H2": [100.0, 1000.0]}, price=1000.5)
    up.upbit = fake
    quotes({"KRW-H2": 1000.5})
    up.bot_managed_qty["KRW-H2"] = 100.0
    up.trailing_state["KRW-H2"] = {"half_sold": False, "peak_pnl": 0.0, "entered_at": time.time(),
                                   "hold_base_ts": time.time() - up.MAX_HOLD_SEC - 5, "r_pct": 1.2}
    capture_stdout(lambda: up.monitor_positions({"KRW-H2": {"qty": 100.0, "avg_price": 1000.0}}))
    assert up.stop_loss_cooldown.get("KRW-H2"), "수수료 반영 순손실(+0.05%)인데 쿨다운이 없음"

    # ③ +0.5% 시간청산은 수수료 빼도 이익 → 쿨다운 없음
    reset()
    fake = FakeUpbit(cash=0.0, balances={"H3": [100.0, 1000.0]}, price=1005.0)
    up.upbit = fake
    quotes({"KRW-H3": 1005.0})
    up.bot_managed_qty["KRW-H3"] = 100.0
    up.trailing_state["KRW-H3"] = {"half_sold": False, "peak_pnl": 0.0, "entered_at": time.time(),
                                   "hold_base_ts": time.time() - up.MAX_HOLD_SEC - 5, "r_pct": 1.2}
    out3 = capture_stdout(lambda: up.monitor_positions({"KRW-H3": {"qty": 100.0, "avg_price": 1000.0}}))
    assert any("시간청산-4h" in str(t) for t in up.daily_trades), out3[-300:]
    assert "KRW-H3" not in up.stop_loss_cooldown, "이익 시간청산인데 재진입 금지가 걸림"
    assert up.profit_reentry_blocked("KRW-H3") is False, "시간청산은 익절 30분 잠금 대상이 아니다"


def test_time_exit_loss_delayed_fill_sets_cooldown_upbit():
    """손실 시간청산 주문이 미체결로 남았다가 체결 확정되면 그때 24시간 재진입 금지를 건다."""
    reset()
    fake = FakeUpbit(cash=0.0, balances={"HD": [10.0, 1000.0]}, price=990.0)
    fake.sell_behavior = "none"
    up.upbit = fake
    quotes({"KRW-HD": 990.0})
    up.bot_managed_qty["KRW-HD"] = 10.0
    up.trailing_state["KRW-HD"] = {"half_sold": False, "peak_pnl": 0.0, "entered_at": time.time(),
                                   "hold_base_ts": time.time() - up.MAX_HOLD_SEC - 5, "r_pct": 1.2}
    pos = {"KRW-HD": {"qty": 10.0, "avg_price": 1000.0}}
    out = capture_stdout(lambda: up.monitor_positions(pos))
    info = up.pending_orders.get("KRW-HD")
    assert info is not None, f"시간청산 매도가 pending에 남지 않음: {out[-400:]}"
    assert info.get("time_exit_loss") is True, info
    assert "KRW-HD" not in up.stop_loss_cooldown, "아직 미체결인데 쿨다운이 걸림"
    assert "[시간청산손실지연]" in out, out[-400:]
    fake.fill_order(info["order_no"], 10.0)
    out2 = capture_stdout(lambda: up.reconcile_pending_orders(pos))
    until = up.stop_loss_cooldown.get("KRW-HD")
    assert until and until - time.time() > up.STOP_LOSS_COOLDOWN_SEC - 60, \
        f"지연 체결된 손실 시간청산에 쿨다운이 안 걸림: {out2[-400:]}"
    assert "시간청산손실쿨다운" in out2, out2[-400:]


if __name__ == "__main__":
    tests = [        ("① 손절 즉시 체결 → 1회 집계", test_stop_loss_immediate_fill_counted_once),
        ("⑱ RSI 마지막 봉 NaN → None(fail-closed)", test_calc_wilder_rsi_nan_last_bar_is_none_upbit),
        ("⑱ 로그 로테이션(용량 초과 시 .N 백업)", test_log_rotation_keeps_disk_bounded_upbit),
        ("⑰ 미체결조회: pyupbit TypeError 없이 서명 GET 1회", test_fetch_open_orders_no_client_typeerror_warning),
        ("⑰ 미체결조회: 클라이언트 실패 → 서명 조회·경고 1회", test_fetch_open_orders_client_list_failure_warns_once_then_signed),
        ("⑰ 미체결조회: 서명 조회 실패 → None·예외 없음", test_fetch_open_orders_signed_failure_returns_none_without_crash),
        ("⑰ 미체결조회: 서명 목록으로 손절 메타 복원", test_sync_open_orders_from_signed_list_keeps_stop_loss_metadata),
        ("⑰ 단일 주문 조회 경로 유지", test_query_upbit_order_single_order_path_unchanged),
        ("⑬ cancel_wait을 잔량 0으로 보지 않음", test_cancel_wait_is_not_zero_remaining),
        ("⑬ 취소 진행중(cancel_wait)이면 매도 보류", test_sell_blocked_while_buy_cancel_wait),
        ("⑬ 주문상세·목록 모두 미확인 → 추적 보존", test_buy_cancel_unconfirmed_keeps_pending),
        ("⑬ 잔고 대사로 체결 확정 후 매도 진행", test_buy_cancel_confirmed_by_balance_then_sell),
        ("⑬ stale pending: 체결량 모르면 삭제 금지", test_stale_pending_kept_without_fill_evidence),
        ("⑬ 미체결 복원 시 손절 식별자·메타 보존", test_sync_open_orders_preserves_stop_loss_metadata),
        ("⑬ 손절 매도 identifier에 -SL- 표식", test_stop_loss_sell_identifier_carries_sl_tag),
        ("⑬ 스캔 중 시세 실패 한도 도달 → 즉시 중단", test_scan_stops_when_quote_failure_limit_reached),
        ("⑭ #242 반대 방향 잔고 변화 → fail-closed·pending 보존·매도 보류", test_negative_balance_change_fails_closed_keeps_pending),
        ("⑭ #242 방향 불일치 stale → uncertain 승격·pending 유지", test_negative_balance_change_stale_pending_promoted_uncertain),
        ("⑭ #242 회귀: 잔고 무변화는 종료 확정 금지(부이 #267 fail-closed)", test_zero_balance_change_still_confirms_close),
        ("① 손절 지연 체결 → 1회 집계·중복 없음", test_stop_loss_delayed_fill_counted_once),
        ("① 손절 부분 체결 → 첫 체결 1회만", test_stop_loss_partial_then_rest_counted_once),
        ("① 재시작 복원 손절 주문 집계/중복 방지", test_stop_loss_state_restored_after_restart),
        ("① 손절 집계가 당일 매수 중단에 반영", test_stop_loss_count_blocks_new_buys),
        ("② 후보 2건 → 채택 금지(잠금 유지)", test_uncertain_two_candidates_not_adopted),
        ("② 후보 0건 → 채택 금지", test_uncertain_zero_candidates_not_adopted),
        ("② 후보 1건 → 채택", test_uncertain_single_candidate_adopted),
        ("② 의도 시각 이전 주문 → 채택 금지", test_uncertain_candidate_created_before_intent_rejected),
        ("② 생성시각 미상 후보 → 채택 금지", test_uncertain_candidate_without_created_at_rejected),
        ("② identifier 일치 → 최우선 채택", test_uncertain_identifier_match_wins),
        ("② reconcile 경로에서도 후보 2건 잠금 유지", test_reconcile_keeps_lock_with_two_candidates),
        ("② 주문번호 없는 uncertain은 잔고 변화로 체결 단정 안 함", test_uncertain_without_order_no_ignores_balance_change),
        ("③ stale uncertain → 매 순회 [수동대사필요] 경고", test_uncertain_stale_warns_manual_reconcile_every_loop),
        ("③ 아직 stale 아니면 잠금유지 로그만", test_uncertain_short_age_no_manual_warning_yet),
        ("③ 완료/취소 이력 후보 → 안내만(자동 채택 금지)", test_uncertain_closed_history_candidate_reported_not_adopted),
        ("③ identifier 이력 일치 → 채택 후 정상 대사", test_uncertain_identifier_found_in_history_is_adopted),
        ("④ 봇 전체 순회에서도 [수동대사필요] 경고·잠금 유지", test_run_bot_live_loop_warns_stale_uncertain),
        ("⑥ 주문 파라미터에 identifier 포함", test_order_params_include_identifier),
        ("⑥ intent_id 유일성·36자 이내", test_intent_id_is_unique_and_short),
        ("⑥ 매수·매도 실제 요청에 identifier 전달", test_buy_and_sell_requests_carry_identifier),
        ("⑥ identifier 미지원 클라이언트 → 서명 POST에 identifier", test_signed_post_used_when_client_lacks_identifier),
        ("⑥ identifier 직접 GET 조회", test_query_order_by_intent_uses_signed_get),
        ("⑥ identifier 채택 → 지연 체결 확정(reconcile)", test_uncertain_order_adopted_by_identifier_then_fill_confirmed),
        ("⑦ DRY_RUN/LIVE 상태 파일 경로 분리", test_state_path_switches_by_mode),
        ("⑦ 모드별 상태 파일 분리 저장", test_state_files_written_separately_per_mode),
        ("⑦ 모드 전환이 실전 미결 잠금을 지우지 않음", test_mode_switch_does_not_clear_live_pending_locks),
        ("⑦ 다른 모드 파일은 저장 거부", test_save_refuses_to_overwrite_other_mode_file),
        ("⑧ 상태 파일 없음 → 초기 상태", test_load_state_missing_file_is_empty),
        ("⑧ 손상 JSON → StateLoadError(fail-closed)", test_load_state_corrupt_json_raises),
        ("⑧ 최상위 비객체 → StateLoadError", test_load_state_non_dict_raises),
        ("⑧ 읽기 오류(디렉터리) → StateLoadError", test_load_state_read_error_raises),
        ("⑧ run_bot이 손상 상태에서 정지·비덮어쓰기", test_run_bot_stops_on_corrupt_state_without_overwrite),
        ("⑨ 지연 매수 체결 → daily_buys 1회", test_delayed_buy_fill_counts_daily_buy_once),
        ("⑨ 접수 후 지연 체결 → daily_buys 중복 없음", test_accepted_unfilled_buy_then_fill_counts_once),
        ("⑨ 지연 1차 익절 → half_sold=True", test_delayed_half_take_profit_sets_half_sold),
        ("⑨ 1차 익절 폐지 → +2R까지 유지·전량 매도", test_no_half_take_profit_holds_until_2r_target_upbit),
        ("⑩ 손절 24시간 쿨다운·재진입 차단", test_stop_loss_cooldown_is_24h_and_blocks_reentry),
        ("⑩ 일일 실현손익 왕복 수수료 차감", test_daily_realized_pnl_deducts_round_trip_fee),
        ("⑩ 트레일링 바닥 영구 저장·후퇴 방지", test_trail_floor_saved_and_never_retreats),
        ("⑩ ATR 손절폭(1h)·2R·클램프 헬퍼", test_atr_exit_plan_helpers_upbit),
        ("⑩ monitor -1R 손절·+2R 목표 전량 매도", test_monitor_atr_stop_and_2r_target_upbit),
        ("⑩ 4시간 시간청산(61분·3h50m 유지)", test_monitor_4h_time_exit_upbit),
        ("⑩ 기존 포지션 1h ATR 이관·상태 저장", test_migration_existing_position_gets_atr_plan_upbit),
        ("⑩ 이관 포지션 4시간 유예·ATR 폴백", test_migration_old_position_gets_fresh_4h_window_upbit),
        ("⑪ KST(Asia/Seoul) 날짜 기준 통일", test_today_kst_uses_asia_seoul),
        ("⑪ flock 단일 인스턴스 중복 실행 차단", test_single_instance_lock_blocks_duplicate_run),
        ("⑪ 손절 전송 중 신규 매수 잠정 차단", test_pending_stop_loss_blocks_new_buy_immediately),
        ("⑪ 먼지 잔고 한도 제외", test_dust_position_excluded_from_holdings_limit),
        ("⑪ 수동 청산 동기화(잔고 0 → 내부 정리)", test_manual_liquidation_sync_clears_internal_position),
        ("⑪ 원화 trailing_stop_price 호가 내림·후퇴 방지", test_trailing_stop_price_is_krw_floored_and_never_retreats),
        ("⑪ 극소액 포지션도 +2R 전량 매도(절반익절 폐지)", test_no_half_take_profit_micro_position_sells_full_at_2r_upbit),
        ("⑪ 최소 진입금액(12,000원) 미달 스킵", test_skip_entry_below_half_exit_minimum),
        ("⑫ 로그 디렉터리 Path·학습 로그 기록", test_log_dir_is_path_and_learning_log_written),
        ("⑫ NaN/inf 시세 판단 스킵·실패 카운터", test_nan_or_inf_price_skips_judgement_and_counts_failure),
        ("⑫ NaN 체결가·NaN 주문가 거부", test_nan_fill_and_nan_order_price_rejected),
        ("⑫ 보유 0개 시세 실패 차단", test_quote_failures_block_buys_with_zero_holdings),
        ("⑫ 손절 전 매수취소·종료확인 후 매도", test_stop_loss_cancels_and_confirms_buy_order_first),
        ("⑫ 개별조회 불가 시 identifier로 종료 확인", test_stop_loss_uses_identifier_when_order_query_fails),
        ("⑯ #310 매수취소 미확인 → 손절 진행·매수 추적 보존", test_stop_loss_proceeds_and_parks_when_buy_cancel_not_confirmed),
        ("⑯ #310 매수 pending 덮어쓰기 대신 보존", test_sell_parks_live_buy_pending_instead_of_overwriting),
        ("⑯ #310 매도 중복만 차단", test_duplicate_sell_pending_blocks_second_sell_upbit),
        ("⑯ #310 보존 매수 체결 반영·정리", test_parked_buy_fill_recorded_and_cleared_upbit),
        ("⑯ #310 잔고 누락은 연속 2회 확인 후 수동청산", test_balance_missing_coin_needs_two_confirmations_before_liquidation),
        ("⑯ #310 빈 잔고 응답 → 수동청산 동기화 건너뜀", test_empty_balance_response_skips_liquidation_sync),
        ("⑫ 수동 부분청산 동기화", test_manual_partial_liquidation_syncs_managed_qty),
        ("⑫ 미결 손절 복수 합산 차단", test_effective_stop_losses_sums_multiple_pending_orders),
        ("④ py_compile 통과", test_py_compile),
        ("④ 민감정보 하드코딩 0건", test_no_hardcoded_secrets),
        ("④ 필수 함수·중복집계 제거 확인", test_functions_exist),
        ("⑬ 잔고 대사 수량 상한(초과분 미귀속·경고)", test_balance_fill_over_remaining_capped_and_warns),
        ("⑬ 상한 초과라도 손절 전 매수 대사는 매도 진행", test_balance_overflow_before_sell_proceeds_capped),
        ("⑬ 수량 이내 체결은 상한 없이 반영", test_balance_fill_within_remaining_not_capped),
        ("⑬ confirm 잔고 대조 경로도 수량 상한", test_confirm_pending_balance_overflow_capped),
        ("⑬ 잔고 대사 손절 집계 1회(중복 없음)", test_balance_reconcile_counts_stop_loss_once),
        ("⑮ ATR 1차익절·Zero Lag MACD 헬퍼", test_atr_tp1_and_zl_macd_helpers),
        ("⑮ 스캔: 모멘텀 통과 + 진입 시 1h ATR 손절폭 고정", test_scan_entry_filter_passes_and_stores_exit_plan),
        ("⑮ 스캔: 과열·모멘텀 꺾임 진입 차단", test_scan_entry_filter_blocks_overheated),
        ("⑮ 모니터: 저장된 r_pct로 -1R/+2R 적용", test_monitor_uses_stored_r_pct_upbit),
        ("⑮ 예전 half_sold +1R 미도달 유지 & +1R 도달 본절잠금", test_no_trailing_exit_on_legacy_half_sold_position_upbit),
        ("㉘ 동적 r_pct 동시위험 & 손익미반영 당일 재조회 해제", test_open_risk_snapshot_uses_dynamic_r_pct_and_reconcile_unresolved_pnl),
        ("⑮ 잔고 무변화 0 → 종료 확정 금지·pending 보존(confirm)", test_zero_balance_change_keeps_pending_in_confirm_upbit),
        ("⑮ 주문 수량 상한 미상 → fail-closed", test_cap_balance_fill_fail_closed_unknown_qty_upbit),
        ("⑮ 활성 pending 덮어쓰기 차단 가드", test_guard_pending_overwrite_blocks_active_order_upbit),
        ("⑮ 잔고 파싱 오류 → 포지션·트레일링 보존", test_balance_parse_error_preserves_position_state),
        ("⑮ 일일정산 파일 저장·SMTP 미호출", test_daily_summary_written_to_file_without_smtp_upbit),
        ("⑰ 트랙 A/B 연패·승률 분리 계산", test_track_outcomes_isolated),
        ("⑰ 트랙 성과·BTC 쿨다운 상태 저장·재시작 복원", test_track_state_saved_and_restored),
        ("⑰ 전량 청산 [청산요약] 1줄(Track·보유분·순손익)", test_exit_summary_has_track_and_net_pnl),
        ("⑰ 100만 시드·리스크 상한 125,000원·3번째 62,500원", test_seed_1m_risk_budget_and_third_entry_discount),
        ("⑰ 동시위험 0.875% 상한 차단·손절은 정상", test_concurrent_risk_cap_blocks_new_buys),
        ("⑰ BTC 15분 -1.5% → 20분 쿨다운(매수만 차단)", test_btc_crash_cooldown_20min_blocks_buys_only),
        ("⑰ 진입 지표 [-2] 확정봉 통일", test_entry_indicators_use_confirmed_bar),
        ("⑱ #324 잔고 파싱 실패 코인은 잔고 0 확정 아님", test_balance_parse_error_not_marked_seen_upbit),
        ("⑱ #324 보존 매수 대사 즉시 저장", test_parked_buy_reconcile_persists_state_upbit),
        ("⑱ #324 매도 중복 차단 side 정규화(bid·빈 값)", test_sell_duplicate_guard_side_normalized_upbit),
        ("⑱ #324 보존 매수 경고 스팸 방지(10분 1회)", test_parked_buy_warning_not_spammed_upbit),
        ("⑲ #327 빈·불완전 잔고 응답 → 누락 연속 카운트 초기화", test_empty_or_partial_balance_resets_missing_streak_upbit),
        ("⑲ #336/#337 uncertain 보존 매수 2시간 후에도 자동 해제 금지(수동 대사 이관)", test_parked_uncertain_expires_after_2h_upbit),
        ("⑳ #336/#337 보존 추적 자동 해제 가드(잔고 대사·uuid·미체결)", test_parked_release_guard_upbit),
        ("⑳ #336/#337 bid 매수 미체결 슬롯·동시위험 포함", test_bid_pending_counts_slot_and_risk_upbit),
        ("⑳ #336 비-dict 잔고 행 → 완전 스냅샷 아님", test_non_dict_balance_rows_mark_snapshot_incomplete_upbit),
        ("⑳ #337 동시위험 초과는 continue(다른 후보 계속)", test_concurrent_risk_excess_continues_to_next_candidate_upbit),
        ("㉑ 회전·60분 시간청산 폐지(46분·61분 유지)", test_rotation_and_60m_time_exit_abolished_upbit),
        ("㉑ 거래대금 상위 20위 정예화", test_top_volume_candidates_limited_to_20_upbit),
        ("㉑ 매도벽(극단 불균형) 회피", test_sell_wall_blocks_entry_and_metrics_parsed_upbit),
        ("㉗ 매도벽 배수 4.5 완화·4.5배 초과만 회피", test_sell_wall_ratio_relaxed_to_4_5_upbit),
        ("㉑ 호가 깊이 주문금액 3배 방어", test_depth_three_times_blocks_entry_upbit),
        ("㉑ 트랙 A VWAP 위 진입 필터", test_vwap_above_filter_for_track_a_upbit),
        ("㉑ 익절 30분 재진입 금지·이후 허용", test_profit_exit_reentry_cooldown_30min_upbit),
        ("㉑ KST 02~07시 야간 반비중", test_night_defense_halves_entry_upbit),
        ("㉒ 1시간봉 추세·변동성 확정봉 기준", test_analyze_1h_regime_uses_confirmed_bars_only_upbit),
        ("㉒ RISK_PER_TRADE_PCT 네임스페이스 분리", test_risk_per_trade_pct_env_namespace_upbit),
        ("㉓ (호환) 교체 전 회전 매도 지연 체결 30분 잠금", test_legacy_rotation_fill_still_sets_profit_lock_upbit),
        ("㉓ 공용 RISK_PER_TRADE_PCT 비숫자 import 폴백", test_module_import_survives_non_numeric_common_risk_env_upbit),
        ("㉒ 호가 5호가 미만 불완전 응답 거부", test_orderbook_requires_five_units_upbit),
        ("㉒ VWAP NaN 현재가 진입 보류", test_vwap_nan_current_price_blocks_entry_upbit),
        ("㉓ 통화 중복 잔고 행 → 완전 스냅샷 아님", test_balance_duplicate_currency_rows_mark_snapshot_incomplete_upbit),
        ("㉓ 잔고 행 필드 누락/음수/NaN → 상태 보존·보류", test_balance_row_field_missing_negative_nan_mark_incomplete_upbit),
        ("㉓ KRW 행 누락 → 완전 스냅샷 아님", test_balance_missing_krw_row_marks_snapshot_incomplete_upbit),
        ("㉓ KRW만 있는 정상 응답은 잔고 0 정리 유지", test_balance_krw_only_response_still_clears_sold_coin_upbit),
        ("㉓ 잔고 대사 필드 비정상 → None(알 수 없음)", test_exchange_holding_qty_rejects_invalid_row_fields_upbit),
        ("㉔ VWAP 계산 불가 → 트랙 A 진입 보류(fail-closed)", test_vwap_none_blocks_track_a_entry_upbit),
        ("㉔ 원화 호가 단위·정밀 반올림/올림", test_krw_tick_size_and_rounding_upbit),
        ("㉔ API 스로틀 간격·429 쿨다운", test_api_throttle_interval_and_429_cooldown_upbit),
        ("㉔ API 재시도: GET만 백오프·POST 타임아웃 미재전송",
         test_upbit_api_call_retries_transient_and_never_resends_timeout_order_upbit),
        ("㉔ identifier 조회 일시 파싱 오류 재시도", test_query_order_by_intent_retries_transient_parse_error_upbit),
        ("㉔ 청산 사유별 건수·승률·순손익 집계(가짜 티커 제외)", test_exit_reason_summary_upbit),
        ("㉔ 일일정산 4장 청산 사유별 성과", test_daily_summary_includes_exit_reason_section_upbit),
        ("㉔ pyupbit 계정 호출 스로틀·재시도", test_pyupbit_account_call_retries_and_throttles_upbit),
        ("㉔ 주문조회 예외 → 서명 GET uuid 폴백", test_query_upbit_order_falls_back_to_signed_get_upbit),
        ("㉗ 매수 미체결 중 trailing_state 보존", test_trailing_state_kept_while_buy_pending_upbit),
        ("㉗ 공개 시세 스로틀·세션 재사용", test_public_quote_throttle_and_session_reuse_upbit),
        ("㉗ pyupbit 공개 시세도 스로틀 경유", test_quote_wrappers_throttle_pyupbit_calls_upbit),
        ("㉗ 수동대사 경고 의도시각 KST 표시", test_warn_manual_reconcile_prints_kst_time_upbit),
        ("㉗ 목표익절·트레일링 재진입 잠금은 체결 확인 시만",
         test_note_profit_exit_only_on_confirmed_fill_upbit),
        ("㉗ RSI NaN → None(fail-closed)", test_calc_wilder_rsi_fails_closed_on_nan_upbit),
        ("㉘ 하루 매수 한도 50회(손절·손실 한도 불변)", test_max_daily_buys_is_50_and_blocks_scan_upbit),
        ("㉙ 공개시세 2차 429도 쿨다운 누적", test_public_quote_get_counts_second_429_cooldown_upbit),
        ("㉙ 목표익절·트레일링 지연 체결도 30분 재진입 잠금",
         test_delayed_target_or_trailing_fill_sets_profit_lock_upbit),
        ("㉙ 평단·체결가 미상 매도 → 손익미반영 경고·신규 매수 보류",
         test_sell_fill_without_avg_price_blocks_new_buys_upbit),
        ("㉚ ATR 손절폭 연동 매수금액 상한(risk_budget_cap_for_r)",
         test_risk_budget_cap_for_r_sizes_with_atr_stop_upbit),
        ("㉚ 진입 금액이 1h ATR 손절폭에 따라 조절(좁으면 상한·넓으면 축소)",
         test_scan_sizes_entry_by_atr_stop_upbit),
        ("㉚ ATR 실패 → 2.5% 폴백 125,000원·진입 유지",
         test_scan_sizes_with_fallback_when_atr_missing_upbit),
        ("㉚ 동시위험도 실제 손절폭(r+0.30%)으로 계산",
         test_concurrent_risk_uses_atr_stop_pct_upbit),
        ("㉚ 시간청산 손실 판정(수수료 0.10% 차감)", test_time_exit_is_loss_judges_net_of_fee_upbit),
        ("㉚ 손실 시간청산 → 24시간 재진입 금지", test_time_exit_loss_sets_24h_cooldown_upbit),
        ("㉚ 손실 시간청산 지연 체결 → 그때 쿨다운", test_time_exit_loss_delayed_fill_sets_cooldown_upbit),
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


# =====================================================================
# unittest 러너 지원: python3 -m unittest test_upbit_hardening -v
# =====================================================================
import unittest  # noqa: E402


def _as_case(fn):
    def _run(self):
        fn()
    return _run


class HardeningTest(unittest.TestCase):
    """위 test_* 함수를 unittest 케이스로 노출한다(전수 실행 확인용)."""


for _n, _f in sorted((n, f) for n, f in list(globals().items())
                     if n.startswith("test_") and callable(f)
                     and getattr(f, "__module__", None) == __name__):
    setattr(HardeningTest, _n, _as_case(_f))
