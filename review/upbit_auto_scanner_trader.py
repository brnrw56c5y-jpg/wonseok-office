"""
업비트(Upbit) 자동 스캐너 + 분할 익절/트레일링 스탑 봇 (PC 단독 실행, 내 사용량 0)
- ⚠️ 중요: 업비트는 모의투자 기능이 없습니다! DRY_RUN = False로 바꾸면 즉시 실전 주문이 실행됩니다.
- 안전장치:
  1) 보유 한도(MAX_HOLDINGS) 엄수: 한 번의 후보 순회 중에도 매수 주문을 넣은 직후마다
     "현재 보유 코인 + 미체결 매수 예약(pending_orders)"을 다시 계산해 한도에 닿으면 즉시 순회를 멈춘다.
     봇 재시작 시에도 저장된 pending_orders와 계좌 미체결 주문을 불러와 한도에 반영한다.
  2) 주문 접수 != 체결: 주문 API 응답(uuid)만으로 보유 수량·평균단가·실현손익을 갱신하지 않는다.
     주문조회(/v1/order)로 실제 체결수량·체결가를 확인하고(안 되면 잔고 변화로 대조),
     미체결·부분체결은 pending_orders로 남겨 계속 추적한다. 실제 체결이 0이면 보유·손익을 갱신하지 않는다.
  3) DRY_RUN 안전모드: DRY_RUN=True에서는 15:35 네이버 일일정산 메일 발송과 업비트 실계좌 잔고 조회
     (get_balances/get_balance)·주문 등 외부/계정 접근을 기본 차단하고 [DRY_RUN] 로그만 남긴다.
     공개 시세 조회(현재가·차트·거래대금)는 허용되며, 보유·예수금은 모의 잔고로 시뮬레이션한다.
  4) 중복 주문 잠금(pending_orders): 주문 후 일정 시간 동일 코인 재주문 차단
  5) 봇 관리 수량 분리(bot_managed_qty): 기존 보유 코인 및 수동 추가매수 수량 보호
  6) 전체 원화 마켓(유의종목 제외) 거래대금 상위 10개 + 완성된 15분봉 Wilder RSI 35 이하 진입
  7) 상태 파일(bot_state_upbit.json) 자동 저장: 재시작 시 보호 목록·미체결 추적 유지
- 기본값: DRY_RUN = True (테스트 로그만 출력)
- 설치: pip install pyupbit pandas python-dotenv requests
"""

import json
import os
import time
import smtplib
from email.mime.text import MIMEText
from datetime import datetime

import requests
import pyupbit
from dotenv import load_dotenv

load_dotenv()

# ========================
# 1. 안전장치 및 기본 설정
# ========================
DRY_RUN = True          # True: 테스트만 / False: 즉시 실제 업비트 주문 (업비트 모의투자 없음!)
DRY_RUN_ALLOW_ACCOUNT_READ = False  # DRY_RUN 중에도 실계좌 조회를 허용할지 (기본 False = 계좌 접근 차단)
ACCESS_KEY = os.getenv("UPBIT_ACCESS_KEY", "").strip()
SECRET_KEY = os.getenv("UPBIT_SECRET_KEY", "").strip()

BUDGET_PER_COIN = 100_000   # 코인당 매수 금액 (원)
MAX_HOLDINGS = 2            # 동시 최대 보유 코인 수
MAX_DAILY_BUYS = 2          # 하루 최대 신규 매수 횟수
MAX_DAILY_STOP_LOSSES = 2   # 하루 손절 2회 시 당일 신규 매수 자동 중단
FIRST_TAKE_PROFIT_PCT = 4.5 # 1차 절반 익절 (%)
FINAL_TAKE_PROFIT_PCT = 10.0# 최종 목표 익절 (%)
TRAILING_DROP_PCT = 2.0     # 1차 익절 후 고점 대비 하락 매도 (%)
STOP_LOSS_PCT = -4.5        # 손절률 (%)
RSI_BUY_THRESHOLD = 35.0    # 15분봉 Wilder RSI 매수 기준
TOP_N_VOLUME = 10           # 거래대금 상위 10개만 감시 (잡코인 제외)
STABLECOINS = {"KRW-USDT", "KRW-USDC"}  # 단타 제외 스테이블코인
CHECK_INTERVAL_SEC = 60
ORDER_COOLDOWN_SEC = 180    # 동일 코인 중복 주문 방지 (초)
MIN_UPBIT_ORDER_KRW = 5_500 # 업비트 최소 주문 금액(5,000원) 안전 여유치
MAX_DAILY_LOSS_KRW = -15_000# 하루 누적 손절액 한도 (초과 시 당일 신규 매수 중단)

# 체결 확인 (주문 '접수'와 '체결'은 다르다)
ORDER_FILL_WAIT_SEC = 1.0            # 주문 접수 후 첫 체결조회까지 대기 (초)
ORDER_FILL_RETRIES = 5               # 체결조회 재시도 횟수
ORDER_FILL_RETRY_INTERVAL_SEC = 1.5  # 재시도 간격 (초)
PENDING_STALE_SEC = 900              # 이 시간이 지나도 미체결이면 계좌 미체결 목록으로 정리 시도 (초)

# DRY_RUN 모의 계좌 (실계좌 접근 없이 로직만 검증)
DRY_RUN_START_KRW = 300_000.0

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_state_upbit.json")

# DRY_RUN에서는 실계좌 클라이언트를 아예 만들지 않는다(계좌 접근 차단)
if DRY_RUN:
    upbit = None
    if ACCESS_KEY and SECRET_KEY:
        print("[DRY_RUN] 업비트 실계좌 클라이언트 생성 생략 - 잔고 조회·주문 접근 차단")
else:
    upbit = pyupbit.Upbit(ACCESS_KEY, SECRET_KEY) if (ACCESS_KEY and SECRET_KEY) else None

trailing_state = {}
bot_managed_qty = {}     # {ticker: float} 봇이 실제 체결로 보유한 수량만 관리
pending_orders = {}      # {ticker: {"side","qty","remaining_qty","filled_qty","ts","order_no","price_ref","avg_price","before_qty","reason"}}
last_order_ts = {}       # {ticker: float} 중복 주문 쿨다운용
dry_run_positions = {}   # {ticker: {"qty": float, "avg_price": float}} DRY_RUN 모의 보유
dry_run_cash = float(DRY_RUN_START_KRW)  # DRY_RUN 모의 원화 잔고
daily_trades = []
daily_buys = 0
daily_stop_losses = 0
daily_realized_pnl_krw = 0.0
summary_sent_date = None
ignored_tickers = set()

NAVER_EMAIL = os.getenv("NAVER_EMAIL", "")
NAVER_APP_PW = os.getenv("NAVER_APP_PW", "")
REPORT_TO_EMAIL = os.getenv("REPORT_TO_EMAIL", NAVER_EMAIL)


def current_mode_tag() -> str:
    return "DRY_RUN" if DRY_RUN else "LIVE"


def account_access_allowed() -> bool:
    """계좌/외부 계정 접근 허용 여부. DRY_RUN에서는 기본 차단(공개 시세만 허용)."""
    return (not DRY_RUN) or DRY_RUN_ALLOW_ACCOUNT_READ


def load_state() -> dict:
    if not os.path.exists(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(last_day_str: str):
    data = {
        "last_day": last_day_str,
        "mode_tag": current_mode_tag(),
        "daily_buys": daily_buys,
        "daily_stop_losses": daily_stop_losses,
        "daily_realized_pnl_krw": daily_realized_pnl_krw,
        "summary_sent_date": summary_sent_date,
        "ignored_tickers": sorted(ignored_tickers),
        "bot_managed_qty": bot_managed_qty,
        "trailing_state": trailing_state,
        "daily_trades": daily_trades,
        "pending_orders": pending_orders,
        "last_order_ts": last_order_ts,
        "dry_run_positions": dry_run_positions,
        "dry_run_cash": dry_run_cash,
    }
    try:
        tmp_file = f"{STATE_FILE}.tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_file, STATE_FILE)
    except Exception as e:
        print(f"[상태저장오류] {e}")


# =========================================================================
# 미체결(pending) 추적
# =========================================================================
def is_order_pending(ticker: str) -> bool:
    info = pending_orders.get(ticker)
    if info and float(info.get("remaining_qty", 0)) > 0:
        return True
    ts = float(last_order_ts.get(ticker, 0) or 0)
    if ts and (time.time() - ts) < ORDER_COOLDOWN_SEC:
        return True
    return False


def count_open_positions(managed_positions: dict) -> int:
    """현재 보유 코인 + 미체결 매수 예약 = 한도 계산에 쓰는 실제 점유 칸"""
    tickers = set(managed_positions.keys())
    tickers |= {t for t, q in bot_managed_qty.items() if float(q) > 0}
    tickers |= {
        t for t, o in pending_orders.items()
        if o.get("side") == "buy" and float(o.get("remaining_qty", 0)) > 0
    }
    return len(tickers)


def restore_pending_orders(saved_pending: dict):
    if not isinstance(saved_pending, dict):
        return
    now = time.time()
    restored = 0
    for ticker, info in saved_pending.items():
        if not isinstance(info, dict):
            continue
        try:
            remaining = float(info.get("remaining_qty", info.get("qty", 0)) or 0)
        except Exception:
            continue
        if remaining <= 0:
            continue
        if now - float(info.get("ts", 0) or 0) > PENDING_STALE_SEC * 4:
            continue
        pending_orders[ticker] = {
            "side": info.get("side", "buy"),
            "qty": float(info.get("qty", remaining) or remaining),
            "remaining_qty": float(remaining),
            "filled_qty": float(info.get("filled_qty", 0) or 0),
            "ts": float(info.get("ts", now) or now),
            "order_no": str(info.get("order_no", "") or ""),
            "price_ref": float(info.get("price_ref", 0) or 0),
            "avg_price": float(info.get("avg_price", 0) or 0),
            "before_qty": info.get("before_qty"),
            "reason": info.get("reason", "재시작 복원"),
        }
        restored += 1
    if restored:
        print(f"[재시작] 저장된 미체결 주문 {restored}건을 보유 한도 계산에 반영합니다.")


def fetch_open_orders():
    """계좌의 미체결 주문 목록(가능하면). 조회 불가면 None"""
    if not account_access_allowed() or not upbit:
        print("[DRY_RUN] 계좌 미체결 주문 조회 생략")
        return None
    try:
        res = upbit.get_order(state="wait")
    except Exception as e:
        print(f"[미체결조회오류] 업비트 미체결 주문 조회 실패(무시하고 저장된 기록으로 진행): {e}")
        return None
    if isinstance(res, dict):
        res = [res] if "market" in res else []
    if not isinstance(res, list):
        return None
    return [r for r in res if isinstance(r, dict)]


def sync_open_orders_from_account() -> int:
    """재시작 직후 계좌 미체결 주문을 pending_orders에 반영 (한도 초과 방지)"""
    rows = fetch_open_orders()
    if rows is None:
        return 0
    added = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("market", "") or "").strip()
        if not ticker or ticker in pending_orders:
            continue
        side = str(row.get("side", "") or "").strip().lower()
        if side not in ("bid", "ask"):
            continue
        side = "buy" if side == "bid" else "sell"
        try:
            remain = float(row.get("remaining_volume") or 0)
            ord_qty = float(row.get("volume") or 0)
            filled = float(row.get("executed_volume") or 0)
        except Exception:
            continue
        if remain <= 0:
            remain = max(0.0, ord_qty - filled)
        if remain <= 0:
            continue
        pending_orders[ticker] = {
            "side": side,
            "qty": ord_qty or remain,
            "remaining_qty": remain,
            "filled_qty": filled,
            "ts": time.time(),
            "order_no": str(row.get("uuid", "") or ""),
            "price_ref": 0.0,
            "avg_price": 0.0,
            "before_qty": None,
            "reason": "계좌 미체결 동기화",
        }
        added += 1
        print(f"[미체결동기화] {ticker} {side} {remain:.8f} 미체결 주문 → 보유 한도 계산에 반영")
    return added


def query_upbit_order(order_no: str, side: str, ordered_qty: float, est_price: float = 0.0):
    """주문조회로 실제 체결수량·체결가·남은 수량 확인. 확인 불가면 None"""
    if not account_access_allowed() or not upbit:
        return None
    if not order_no:
        # 주문번호가 없으면 엉뚱한 주문을 조회할 수 있다 → 잔고 대조로 넘긴다
        return None
    try:
        o = upbit.get_order(order_no)
    except Exception as e:
        print(f"[체결조회오류] {order_no}: {e}")
        return None
    if not isinstance(o, dict) or "uuid" not in o:
        return None
    state = str(o.get("state", "") or "")
    try:
        filled = float(o.get("executed_volume") or 0)
        remain = float(o.get("remaining_volume") or 0)
    except Exception:
        return None
    fill_price = 0.0
    vol_sum = 0.0
    amt_sum = 0.0
    trades = o.get("trades")
    if isinstance(trades, list):
        for t in trades:
            try:
                v = float(t.get("volume") or 0)
                p = float(t.get("price") or 0)
            except Exception:
                continue
            vol_sum += v
            amt_sum += v * p
    if vol_sum > 0 and amt_sum > 0:
        fill_price = amt_sum / vol_sum
    if fill_price <= 0 and filled > 0:
        if side == "buy":
            try:
                invested = float(o.get("price") or 0)
            except Exception:
                invested = 0.0
            if invested > 0:
                fill_price = invested / filled   # 시장가 매수의 price 필드는 '투입 원화 금액'
        if fill_price <= 0:
            fill_price = float(est_price or 0)
    if state in ("cancel", "cancel_wait"):
        # 취소된 주문은 더 체결되지 않는다 → 남은 수량은 0으로 정리
        return {"filled_qty": filled, "fill_price": fill_price, "remaining_qty": 0.0,
                "state": state, "source": "주문조회(취소)"}
    return {"filled_qty": filled, "fill_price": fill_price, "remaining_qty": remain,
            "state": state, "source": "주문조회"}


def balance_based_fill(ticker: str, side: str, before_qty):
    """주문조회가 안 될 때 잔고 변화로 체결수량 대조"""
    try:
        h = get_all_positions()
    except Exception as e:
        print(f"[잔고대조오류] {ticker}: {e}")
        return None
    now_qty = float(h.get(ticker, {}).get("qty", 0.0)) if ticker in h else 0.0
    base = float(before_qty) if before_qty is not None else 0.0
    delta = now_qty - base
    if side == "buy" and delta > 0:
        return {"filled_qty": delta, "fill_price": 0.0, "remaining_qty": None, "source": "잔고대조"}
    if side == "sell" and delta < 0:
        return {"filled_qty": -delta, "fill_price": 0.0, "remaining_qty": None, "source": "잔고대조"}
    return None


def record_fill(ticker: str, side: str, filled_qty, fill_price, avg_price: float = 0.0, source: str = "") -> float:
    """'실제 체결'된 수량만 보유 수량·실현손익에 반영한다. 체결 0이면 아무것도 바꾸지 않는다."""
    global daily_realized_pnl_krw, dry_run_cash
    try:
        filled_qty = float(filled_qty)
    except Exception:
        return 0.0
    if filled_qty <= 0:
        return 0.0
    fill_price = float(fill_price or 0)
    prev = float(bot_managed_qty.get(ticker, 0.0))
    if side == "buy":
        bot_managed_qty[ticker] = prev + filled_qty
        if DRY_RUN:
            pos = dry_run_positions.get(ticker, {"qty": 0.0, "avg_price": 0.0})
            new_qty = float(pos["qty"]) + filled_qty
            new_avg = ((float(pos["avg_price"]) * float(pos["qty"]) + fill_price * filled_qty) / new_qty
                       if new_qty > 0 else 0.0)
            dry_run_positions[ticker] = {"qty": new_qty, "avg_price": new_avg}
            dry_run_cash = float(dry_run_cash) - fill_price * filled_qty
    else:
        bot_managed_qty[ticker] = max(0.0, prev - filled_qty)
        if avg_price > 0 and fill_price > 0:
            daily_realized_pnl_krw += (fill_price - avg_price) * filled_qty
        if DRY_RUN:
            pos = dry_run_positions.get(ticker)
            if pos:
                pos["qty"] = max(0.0, float(pos["qty"]) - filled_qty)
                if pos["qty"] <= 1e-9:
                    dry_run_positions.pop(ticker, None)
                dry_run_cash = float(dry_run_cash) + fill_price * filled_qty
    if float(bot_managed_qty.get(ticker, 0.0)) <= 1e-9:
        bot_managed_qty[ticker] = 0.0
    print(f"[체결반영] {ticker} {side.upper()} {filled_qty:.8f} @{fill_price:,.1f}원 "
          f"(근거={source or '확인'}) → 봇관리 {float(bot_managed_qty.get(ticker, 0.0)):.8f}")
    return filled_qty


def confirm_pending_order(ticker: str, before_qty=None, out: dict = None) -> dict:
    """접수된 주문의 실제 체결을 확인해 반영. 미체결/부분체결은 pending에 남긴다."""
    info = pending_orders.get(ticker)
    if not info:
        return out or {"accepted": True, "filled_qty": 0.0, "fill_price": 0.0, "pending_qty": 0.0, "order_no": ""}
    out = out or {
        "accepted": True,
        "filled_qty": 0.0,
        "fill_price": 0.0,
        "pending_qty": float(info.get("remaining_qty", 0) or 0),
        "order_no": info.get("order_no", ""),
    }
    order_no = str(info.get("order_no", "") or "")
    ordered_qty = float(info.get("qty", 0) or 0)
    side = str(info.get("side", "buy"))

    time.sleep(ORDER_FILL_WAIT_SEC)
    q = None
    for _ in range(max(1, ORDER_FILL_RETRIES)):
        q = query_upbit_order(order_no, side, ordered_qty, float(info.get("price_ref", 0) or 0))
        if q and (float(q.get("filled_qty", 0)) > 0 or float(q.get("remaining_qty") or 0) <= 0):
            break
        time.sleep(ORDER_FILL_RETRY_INTERVAL_SEC)

    if q is None:
        q = balance_based_fill(ticker, side, before_qty if before_qty is not None else info.get("before_qty"))

    if q is None:
        stale = (time.time() - float(info.get("ts", 0) or 0)) > PENDING_STALE_SEC
        if stale:
            rows = fetch_open_orders()
            still_open = None
            if rows is not None:
                still_open = any(
                    str(r.get("uuid", "") or "").strip() == order_no
                    for r in rows if isinstance(r, dict)
                )
            if still_open is False:
                pending_orders.pop(ticker, None)
                print(f"[미체결정리] {ticker} {side} {ordered_qty:.8f}: 체결 미확인 + 계좌 미체결 목록에도 없음 "
                      f"→ 추적만 종료(보유·손익 갱신 안 함)")
                out["pending_qty"] = 0.0
                return out
        print(f"[미체결추적] {ticker} {side} {ordered_qty:.8f}: 체결 미확인 → pending 유지(보유·손익 갱신 안 함)")
        out["pending_qty"] = float(info.get("remaining_qty", 0) or 0)
        return out

    already = float(info.get("filled_qty", 0) or 0)
    cumulative = float(q.get("filled_qty", 0) or 0)
    filled_now = max(0.0, cumulative - already)
    fill_price = float(q.get("fill_price") or 0) or float(info.get("price_ref", 0) or 0)
    applied = record_fill(ticker, side, filled_now, fill_price,
                          avg_price=float(info.get("avg_price", 0) or 0), source=str(q.get("source", "")))
    info["filled_qty"] = already + applied
    remain = q.get("remaining_qty")
    if remain is None:
        remain = max(0.0, ordered_qty - float(info["filled_qty"]))
    info["remaining_qty"] = float(remain)
    if float(info["remaining_qty"]) <= 1e-9:
        pending_orders.pop(ticker, None)
        if applied <= 0:
            print(f"[체결없음] {ticker} {side} 주문이 체결 없이 종료(취소/거부) → 보유·손익 갱신 안 함")
    else:
        tag = "부분체결" if applied > 0 else "미체결"
        print(f"[{tag}] {ticker} {side} 잔량 {float(info['remaining_qty']):.8f} 미체결 → 계속 추적")
    out.update(filled_qty=applied, fill_price=fill_price,
               pending_qty=float(info.get("remaining_qty", 0) or 0) if ticker in pending_orders else 0.0)
    if applied > 0:
        daily_trades.append(f"{datetime.now().strftime('%H:%M:%S')} [체결] {side.upper()} {ticker} "
                            f"{applied:.8f} @{fill_price:,.1f}원")
    return out


def reconcile_pending_orders(positions: dict):
    for ticker in list(pending_orders.keys()):
        info = pending_orders.get(ticker)
        if not info:
            continue
        before = float(positions.get(ticker, {}).get("qty", 0.0)) if ticker in positions else 0.0
        confirm_pending_order(ticker, before_qty=before)
        info = pending_orders.get(ticker)
        if info and (time.time() - float(info.get("ts", 0) or 0)) > PENDING_STALE_SEC:
            print(f"[미체결장기] {ticker} {info.get('side')} 잔량 {float(info.get('remaining_qty', 0)):.8f} "
                  f"- 한도 계산에 계속 포함(추가 매수 차단)")


# =========================================================================
# 일일정산 메일
# =========================================================================
def send_daily_summary(positions: dict):
    """매일 15:35 이후 하루 1통 일일정산 메일 발송 (DRY_RUN에서는 실제 발송 차단)"""
    today_str = datetime.now().strftime("%Y-%m-%d")
    lines = [
        f"[업비트 자동매매 일일정산] {today_str} (DRY_RUN={DRY_RUN})",
        "",
        "1. 오늘 체결/로그 내역:",
    ]
    if daily_trades:
        lines.extend(f"- {t}" for t in daily_trades)
    else:
        lines.append("- 오늘 신규 매수/매도 없음")
    lines.append("")
    lines.append("2. 현재 봇 관리 보유 코인:")
    if positions:
        for ticker, pos in positions.items():
            lines.append(f"- {ticker}: {pos['qty']:.4f} (평단 {pos['avg_price']:,.1f}원)")
    else:
        lines.append("- 보유 코인 없음")

    body = "\n".join(lines)
    if DRY_RUN:
        print(f"[DRY_RUN] 일일정산 메일 발송 생략(SMTP 접속 안 함)\n{body}")
        return
    if not (NAVER_EMAIL and NAVER_APP_PW and REPORT_TO_EMAIL):
        print(f"[일일정산-메일미설정]\n{body}")
        return
    try:
        msg = MIMEText(body, _charset="utf-8")
        msg["Subject"] = f"[업비트 자동매매 일일정산] {today_str}"
        msg["From"] = NAVER_EMAIL
        msg["To"] = REPORT_TO_EMAIL
        with smtplib.SMTP("smtp.naver.com", 587, timeout=10) as s:
            s.starttls()
            s.login(NAVER_EMAIL, NAVER_APP_PW)
            s.send_message(msg)
        print(f"[일일정산 메일 발송 완료] {today_str}")
    except Exception as e:
        print(f"[일일정산 메일 발송 오류] {e}")


def get_top_krw_tickers(top_n: int = 10) -> list[str]:
    """전체 KRW 마켓(유의종목 제외)을 100개씩 나눠 조회해 거래대금 상위 N개 추출 (공개 시세)"""
    try:
        all_info = requests.get("https://api.upbit.com/v1/market/all?isDetails=true", timeout=5).json()
        safe_markets = [
            m["market"] for m in all_info
            if m["market"].startswith("KRW-")
            and m["market"] not in STABLECOINS
            and not m.get("market_event", {}).get("warning")
        ]
        all_tickers = []
        for i in range(0, len(safe_markets), 100):
            chunk = safe_markets[i:i + 100]
            r = requests.get("https://api.upbit.com/v1/ticker", params={"markets": ",".join(chunk)}, timeout=5)
            data = r.json()
            if isinstance(data, list):
                all_tickers.extend(data)
        all_tickers.sort(key=lambda x: x.get("acc_trade_price_24h", 0), reverse=True)
        return [d["market"] for d in all_tickers[:top_n]]
    except Exception as e:
        print(f"[거래대금 상위 조회 오류] {e}")
        return []


def calc_wilder_rsi(series, period: int = 14) -> float:
    """업비트 차트와 동일한 Wilder 지수이동평균(EMA) 기반 RSI"""
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, float("nan"))
    rsi = 100 - (100 / (1 + rs))
    val = rsi.iloc[-1]
    return float(val) if val == val else 50.0


def get_all_positions() -> dict:
    """보유 코인. DRY_RUN에서는 실계좌 조회(get_balances) 없이 모의 잔고를 돌려준다."""
    if not account_access_allowed() or not upbit:
        return {t: {"qty": float(p["qty"]), "avg_price": float(p["avg_price"])}
                for t, p in dry_run_positions.items() if float(p["qty"]) > 0}
    positions = {}
    for b in upbit.get_balances():
        if not isinstance(b, dict):
            continue
        cur = b["currency"]
        if cur == "KRW":
            continue
        qty = float(b["balance"]) + float(b["locked"])
        avg = float(b["avg_buy_price"])
        if qty > 0 and avg > 0:
            positions[f"KRW-{cur}"] = {"qty": qty, "avg_price": avg}
    return positions


def get_krw_cash() -> float:
    """원화 예수금. DRY_RUN에서는 실계좌 조회(get_balance) 없이 모의 예수금을 쓴다."""
    if not account_access_allowed() or not upbit:
        return float(dry_run_cash)
    return float(upbit.get_balance("KRW") or 0)


def is_order_ok(res) -> bool:
    return isinstance(res, dict) and "uuid" in res and "error" not in res


# =========================================================================
# 주문 실행 (접수 → 실제 체결 확인)
# =========================================================================
def execute_buy(ticker: str, krw: float, reason: str = "", est_price: float = 0.0) -> dict:
    """시장가 매수 주문 후 실제 체결을 확인해 반환. 접수만으로는 보유·손익을 갱신하지 않는다."""
    out = {"accepted": False, "filled_qty": 0.0, "fill_price": 0.0, "pending_qty": 0.0, "order_no": ""}
    if is_order_pending(ticker):
        print(f"[중복방지] {ticker} 주문 진행/쿨다운 중({ORDER_COOLDOWN_SEC}초)")
        return out
    now_str = datetime.now().strftime("%H:%M:%S")
    est_qty = (krw / est_price) if est_price > 0 else 0.0

    if DRY_RUN:
        fill_price = float(est_price or 0)
        fill_qty = (krw / fill_price) if fill_price > 0 else 0.0
        print(f"[DRY_RUN] BUY {ticker} {krw:,.0f}원 @{fill_price:,.1f} 가상체결 {fill_qty:.8f} "
              f"(실제 주문·계좌조회 없음)")
        applied = record_fill(ticker, "buy", fill_qty, fill_price, source="DRY_RUN 가상체결")
        out.update(accepted=True, filled_qty=applied, fill_price=fill_price, pending_qty=0.0,
                   order_no=f"DRY-{int(time.time())}")
        daily_trades.append(f"{now_str} [DRY_RUN] BUY {ticker} {krw:,.0f}원 ({reason})".strip())
        last_order_ts[ticker] = time.time()
        return out

    res = upbit.buy_market_order(ticker, krw)
    if not is_order_ok(res):
        print(f"[매수실패] {ticker} 주문 오류 -> {res}")
        return out
    order_no = str(res.get("uuid", "") or "")
    pending_orders[ticker] = {
        "side": "buy", "qty": est_qty, "remaining_qty": est_qty, "filled_qty": 0.0,
        "ts": time.time(), "order_no": order_no, "price_ref": float(est_price or 0),
        "avg_price": 0.0, "before_qty": None, "reason": reason,
    }
    last_order_ts[ticker] = time.time()
    daily_trades.append(f"{now_str} BUY {ticker} {krw:,.0f}원 접수 ({reason})".strip())
    out.update(accepted=True, order_no=order_no, pending_qty=est_qty)
    return confirm_pending_order(ticker, out=out)


def execute_sell(ticker: str, qty: float, reason: str = "", avg_price: float = 0.0,
                 ref_price: float = 0.0, before_qty=None) -> dict:
    """시장가 매도 주문 후 실제 체결을 확인해 반환."""
    out = {"accepted": False, "filled_qty": 0.0, "fill_price": 0.0, "pending_qty": 0.0, "order_no": ""}
    try:
        qty = float(qty)
    except Exception:
        return out
    if qty <= 0:
        return out
    if is_order_pending(ticker):
        print(f"[중복방지] {ticker} 주문 진행/쿨다운 중({ORDER_COOLDOWN_SEC}초)")
        return out
    now_str = datetime.now().strftime("%H:%M:%S")

    if DRY_RUN:
        fill_price = float(ref_price or avg_price or 0)
        print(f"[DRY_RUN] SELL {ticker} {qty:.8f} @{fill_price:,.1f} 가상체결 (실제 주문·계좌조회 없음)")
        applied = record_fill(ticker, "sell", qty, fill_price, avg_price=avg_price, source="DRY_RUN 가상체결")
        out.update(accepted=True, filled_qty=applied, fill_price=fill_price, pending_qty=0.0,
                   order_no=f"DRY-{int(time.time())}")
        daily_trades.append(f"{now_str} [DRY_RUN] SELL {ticker} {qty:.8f} ({reason})".strip())
        last_order_ts[ticker] = time.time()
        return out

    res = upbit.sell_market_order(ticker, qty)
    if not is_order_ok(res):
        print(f"[매도실패] {ticker} 주문 오류 -> {res}")
        return out
    order_no = str(res.get("uuid", "") or "")
    pending_orders[ticker] = {
        "side": "sell", "qty": qty, "remaining_qty": qty, "filled_qty": 0.0,
        "ts": time.time(), "order_no": order_no, "price_ref": float(ref_price or 0),
        "avg_price": float(avg_price or 0), "before_qty": before_qty, "reason": reason,
    }
    last_order_ts[ticker] = time.time()
    daily_trades.append(f"{now_str} SELL {ticker} {qty:.8f} 접수 ({reason})".strip())
    out.update(accepted=True, order_no=order_no, pending_qty=qty)
    return confirm_pending_order(ticker, before_qty=before_qty, out=out)


# =========================================================================
# 매도 감시 / 신규 매수
# =========================================================================
def monitor_positions(managed_positions: dict):
    global daily_stop_losses
    now_str = datetime.now().strftime("%H:%M:%S")
    for ticker, pos in list(managed_positions.items()):
        if is_order_pending(ticker):
            continue
        cur = pyupbit.get_current_price(ticker)
        if not cur:
            continue
        qty = float(pos["qty"])
        if qty <= 0:
            continue
        pnl = ((cur - pos["avg_price"]) / pos["avg_price"]) * 100 if pos["avg_price"] > 0 else 0.0
        st = trailing_state.setdefault(ticker, {"half_sold": False, "peak_pnl": pnl})
        if pnl > st["peak_pnl"]:
            st["peak_pnl"] = pnl

        print(f"[{now_str}] [보유] {ticker} | 평단 {pos['avg_price']:,.1f} | 현재 {cur:,.1f} "
              f"({pnl:+.2f}%, 고점 {st['peak_pnl']:+.2f}%)")

        def _sell(sell_qty: float, why: str) -> dict:
            return execute_sell(ticker, sell_qty, reason=why, avg_price=pos["avg_price"],
                                ref_price=float(cur), before_qty=pos["qty"])

        if pnl <= STOP_LOSS_PCT:
            print(f"🛑 {ticker} 손절({STOP_LOSS_PCT}%) 이탈 -> 전량 매도")
            res = _sell(qty, f"손절 {pnl:+.2f}%")
            if res["filled_qty"] > 0:
                daily_stop_losses += 1
            continue

        if pnl >= FINAL_TAKE_PROFIT_PCT:
            print(f"🚀 {ticker} 최종 목표({FINAL_TAKE_PROFIT_PCT}%) 도달 -> 전량 매도")
            _sell(qty, f"목표익절 {pnl:+.2f}%")
            continue

        if not st["half_sold"] and pnl >= FIRST_TAKE_PROFIT_PCT:
            sell_qty = qty * 0.5
            # 업비트 최소 주문금액(5,000원) 미만 분할 방지
            if (sell_qty * cur) >= MIN_UPBIT_ORDER_KRW and ((qty - sell_qty) * cur) >= MIN_UPBIT_ORDER_KRW:
                print(f"🎯 {ticker} 1차 익절({FIRST_TAKE_PROFIT_PCT}%) -> 절반 매도")
                res = _sell(sell_qty, f"1차익절 {pnl:+.2f}%")
                if res["filled_qty"] > 0:
                    st["half_sold"] = True
            else:
                print(f"🎯 {ticker} +4.5% 도달 (최소 주문금액 기준 보호로 절반매도 생략, 트레일링 추적 시작)")
                st["half_sold"] = True
            continue

        if st["half_sold"] and (st["peak_pnl"] - pnl) >= TRAILING_DROP_PCT:
            print(f"📉 {ticker} 트레일링 스탑 발동 (고점 {st['peak_pnl']:+.2f}% → {pnl:+.2f}%) -> 잔여 전량 매도")
            _sell(qty, f"트레일링 {pnl:+.2f}%")


def scan_and_buy(managed_positions: dict, all_positions: dict, krw_cash: float, tickers=None) -> int:
    """거래대금 상위 코인 RSI 눌림 매수. 매수 직후마다 보유+미체결 예약으로 한도를 다시 센다."""
    global daily_buys
    if not (
        daily_buys < MAX_DAILY_BUYS
        and daily_stop_losses < MAX_DAILY_STOP_LOSSES
        and daily_realized_pnl_krw > MAX_DAILY_LOSS_KRW
        and krw_cash >= BUDGET_PER_COIN
    ):
        return 0
    if count_open_positions(managed_positions) >= MAX_HOLDINGS:
        return 0

    if tickers is None:
        tickers = get_top_krw_tickers(TOP_N_VOLUME)

    bought = 0
    for ticker in tickers:
        if count_open_positions(managed_positions) >= MAX_HOLDINGS:
            print(f"[한도] 최대 보유 {MAX_HOLDINGS}코인 도달(보유+미체결 예약) → 후보 순회 중단")
            break
        if daily_buys >= MAX_DAILY_BUYS:
            print(f"[한도] 하루 최대 매수 {MAX_DAILY_BUYS}회 도달 → 후보 순회 중단")
            break
        if ticker in all_positions or ticker in ignored_tickers or ticker in bot_managed_qty or is_order_pending(ticker):
            continue
        if krw_cash < BUDGET_PER_COIN:
            break
        df = pyupbit.get_ohlcv(ticker, interval="minute15", count=60)
        if df is None or len(df) < 25:
            continue
        rsi = calc_wilder_rsi(df["close"].iloc[:-1], 14)
        if rsi > RSI_BUY_THRESHOLD:
            continue
        print(f"⚡ [{datetime.now().strftime('%H:%M:%S')}] [스캔포착] {ticker} 15분 RSI {rsi:.1f} "
              f"-> {BUDGET_PER_COIN:,}원 매수")
        est_price = float(df["close"].iloc[-1])
        res = execute_buy(ticker, BUDGET_PER_COIN, reason=f"RSI {rsi:.1f}", est_price=est_price)
        if res["accepted"]:
            daily_buys += 1
            bought += 1
            spent = res["filled_qty"] * (res["fill_price"] or est_price)
            if spent <= 0:
                spent = float(BUDGET_PER_COIN)   # 미체결 예약분도 예수금에서 빼 둔다
            krw_cash = max(0.0, krw_cash - spent)
            if count_open_positions(managed_positions) >= MAX_HOLDINGS:
                print(f"[한도] 매수 접수 후 보유+미체결 예약이 {MAX_HOLDINGS}코인 도달 → 즉시 중단")
                break
    return bought


def run_bot():
    global summary_sent_date, ignored_tickers, bot_managed_qty, trailing_state, daily_trades
    global daily_buys, daily_stop_losses, daily_realized_pnl_krw, dry_run_positions, dry_run_cash
    today_str = datetime.now().strftime("%Y-%m-%d")
    saved = load_state()
    mode_matches = saved.get("mode_tag") == current_mode_tag()
    same_day = saved.get("last_day") == today_str and mode_matches
    if same_day:
        daily_buys = int(saved.get("daily_buys", 0))
        daily_stop_losses = int(saved.get("daily_stop_losses", 0))
        daily_realized_pnl_krw = float(saved.get("daily_realized_pnl_krw", saved.get("daily_realized_loss_krw", 0.0)))
        summary_sent_date = saved.get("summary_sent_date")
        daily_trades = list(saved.get("daily_trades", []))
    else:
        daily_buys = 0
        daily_stop_losses = 0
        daily_realized_pnl_krw = 0.0
        summary_sent_date = None
        daily_trades = []

    ignored_tickers = set(saved.get("ignored_tickers", []))
    if mode_matches:
        bot_managed_qty = {k: float(v) for k, v in dict(saved.get("bot_managed_qty", {})).items() if float(v) > 0}
        trailing_state = dict(saved.get("trailing_state", {}))
        last_order_ts.clear()
        for k, v in dict(saved.get("last_order_ts", {})).items():
            try:
                last_order_ts[k] = float(v)
            except Exception:
                continue
        restore_pending_orders(saved.get("pending_orders", {}))
    else:
        bot_managed_qty = {}
        trailing_state = {}
        pending_orders.clear()
        last_order_ts.clear()
    if DRY_RUN:
        dry_run_positions = {
            k: {"qty": float(v.get("qty", 0)), "avg_price": float(v.get("avg_price", 0))}
            for k, v in dict(saved.get("dry_run_positions", {})).items()
            if isinstance(v, dict) and float(v.get("qty", 0)) > 0
        } if mode_matches else {}
        dry_run_cash = float(saved.get("dry_run_cash", DRY_RUN_START_KRW)) if mode_matches else float(DRY_RUN_START_KRW)
    last_day = datetime.now().date()

    mode_warn = "테스트(주문·계좌접근 안 함)" if DRY_RUN else "⚠️ 실전 자동주문 활성 (업비트 모의투자 없음)"
    print(f"=== 업비트 자동 스캐너+트레일링 봇 시작 (상위 {TOP_N_VOLUME}개, {mode_warn}) ===")

    if not DRY_RUN:
        if not upbit:
            print("[중단] .env 파일에 UPBIT_ACCESS_KEY / UPBIT_SECRET_KEY가 없습니다.")
            return
        try:
            initial = get_all_positions()
            newly_ignored = set(initial.keys()) - set(bot_managed_qty.keys())
            ignored_tickers.update(newly_ignored)
            if ignored_tickers:
                print(f"[보호] 기존 보유 코인은 매매 제외됨: {', '.join(sorted(ignored_tickers))}")
            synced = sync_open_orders_from_account()
            if synced:
                print(f"[재시작] 계좌 미체결 주문 {synced}건 반영 → 보유 한도 {MAX_HOLDINGS}코인 계산에 포함")
            save_state(today_str)
        except Exception as e:
            print(f"[중단] 초기 잔고 조회 실패로 안전을 위해 종료합니다: {e}")
            return

    consecutive_errors = 0
    while True:
        try:
            now = datetime.now()
            today = now.date()
            today_str = today.strftime("%Y-%m-%d")
            if today != last_day:
                daily_buys = 0
                daily_stop_losses = 0
                daily_realized_pnl_krw = 0.0
                daily_trades.clear()
                summary_sent_date = None
                last_day = today
                save_state(today_str)

            now_str = now.strftime("%H:%M:%S")
            positions = get_all_positions()
            reconcile_pending_orders(positions)

            managed_positions = {}
            for t, p in positions.items():
                if t in bot_managed_qty and t not in ignored_tickers:
                    safe_qty = min(float(p["qty"]), float(bot_managed_qty[t]))
                    if safe_qty > 0:
                        managed_positions[t] = {"qty": safe_qty, "avg_price": p["avg_price"]}

            if summary_sent_date != today_str and (now.hour * 100 + now.minute) >= 1535:
                send_daily_summary(managed_positions)
                summary_sent_date = today_str
                save_state(today_str)

            for t in list(trailing_state.keys()):
                if t not in managed_positions:
                    del trailing_state[t]
            for t in list(bot_managed_qty.keys()):
                if t not in positions and not is_order_pending(t):
                    del bot_managed_qty[t]

            # 1. 봇이 실제 체결로 보유한 수량만 분할 익절 / 트레일링 / 손절 감시
            monitor_positions(managed_positions)

            # 2. 거래대금 상위 코인 완성된 15분봉 Wilder RSI 눌림 스캔 (한도·예수금·서킷브레이커)
            krw_cash = get_krw_cash()
            scan_and_buy(managed_positions, positions, krw_cash)

            save_state(today_str)
            consecutive_errors = 0

        except Exception as e:
            consecutive_errors += 1
            print(f"[오류 ({consecutive_errors}회)] {e}")

        if consecutive_errors >= 10:
            print("[안전대기] 연속 오류 10회 초과로 5분간 대기합니다.")
            time.sleep(300)
            consecutive_errors = 0
        else:
            time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    run_bot()
