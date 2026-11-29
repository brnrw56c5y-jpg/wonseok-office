"""
업비트(Upbit) 자동 스캐너 + 분할 익절/트레일링 스탑 봇 (PC 단독 실행, 내 사용량 0)
- ⚠️ 중요: 업비트는 모의투자 기능이 없습니다! DRY_RUN = False로 바꾸면 즉시 실전 주문이 실행됩니다.
- 안전장치:
  1) 중복 주문 잠금(pending_orders): 주문 후 180초간 동일 코인 재주문 차단
  2) 봇 관리 수량 분리(bot_managed_qty): 기존 보유 코인 및 수동 추가매수 수량 보호
  3) 전체 원화 마켓(유의종목 제외) 거래대금 상위 10개 + 완성된 15분봉 Wilder RSI 35 이하 진입
  4) 상태 파일(bot_state_upbit.json) 자동 저장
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

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_state_upbit.json")

upbit = pyupbit.Upbit(ACCESS_KEY, SECRET_KEY) if (ACCESS_KEY and SECRET_KEY) else None
trailing_state = {}
bot_managed_qty = {}     # {ticker: float} 봇이 직접 매수한 수량만 관리
pending_orders = {}      # {ticker: {"side": "buy"|"sell", "ts": float}}
daily_trades = []
summary_sent_date = None
ignored_tickers = set()

NAVER_EMAIL = os.getenv("NAVER_EMAIL", "")
NAVER_APP_PW = os.getenv("NAVER_APP_PW", "")
REPORT_TO_EMAIL = os.getenv("REPORT_TO_EMAIL", NAVER_EMAIL)


def current_mode_tag() -> str:
    return "DRY_RUN" if DRY_RUN else "LIVE"


def load_state() -> dict:
    if not os.path.exists(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(daily_buys: int, daily_stop_losses: int, daily_realized_pnl_krw: float, last_day_str: str):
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
    }
    try:
        tmp_file = f"{STATE_FILE}.tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_file, STATE_FILE)
    except Exception as e:
        print(f"[상태저장오류] {e}")


def is_order_pending(ticker: str) -> bool:
    info = pending_orders.get(ticker)
    if not info:
        return False
    if (time.time() - info["ts"]) < ORDER_COOLDOWN_SEC:
        return True
    del pending_orders[ticker]
    return False


def send_daily_summary(positions: dict):
    """매일 15:35 이후 하루 1통 일일정산 메일 발송"""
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
    """전체 KRW 마켓(유의종목 제외)을 100개씩 나눠 조회해 거래대금 상위 N개 추출"""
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
    if not upbit:
        return {}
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


def is_order_ok(res) -> bool:
    return isinstance(res, dict) and "uuid" in res and "error" not in res


def sync_bot_qty_after_fill(ticker: str, fallback_qty: float) -> float:
    """매수 후 실제 체결 수량을 잔고에서 재확인해 bot_managed_qty를 보정"""
    if DRY_RUN or not upbit:
        return fallback_qty
    try:
        time.sleep(1.0)
        latest = get_all_positions()
        if ticker in latest and latest[ticker]["qty"] > 0:
            return float(latest[ticker]["qty"])
    except Exception:
        pass
    return fallback_qty


def run_bot():
    global summary_sent_date, ignored_tickers, bot_managed_qty, trailing_state, daily_trades
    today_str = datetime.now().strftime("%Y-%m-%d")
    saved = load_state()
    if saved.get("last_day") == today_str and saved.get("mode_tag") == current_mode_tag():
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
    bot_managed_qty = {k: float(v) for k, v in dict(saved.get("bot_managed_qty", {})).items() if float(v) > 0}
    trailing_state = dict(saved.get("trailing_state", {}))
    last_day = datetime.now().date()

    mode_warn = "테스트(주문 안 나감)" if DRY_RUN else "⚠️ 실전 자동주문 활성 (업비트 모의투자 없음)"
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
            save_state(daily_buys, daily_stop_losses, daily_realized_pnl_krw, today_str)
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
                save_state(daily_buys, daily_stop_losses, daily_realized_pnl_krw, today_str)

            now_str = now.strftime("%H:%M:%S")
            positions = get_all_positions()
            managed_positions = {}
            for t, p in positions.items():
                if t in bot_managed_qty and t not in ignored_tickers:
                    safe_qty = min(p["qty"], bot_managed_qty[t])
                    if safe_qty > 0:
                        managed_positions[t] = {"qty": safe_qty, "avg_price": p["avg_price"]}

            if summary_sent_date != today_str and (now.hour * 100 + now.minute) >= 1535:
                send_daily_summary(managed_positions)
                summary_sent_date = today_str
                save_state(daily_buys, daily_stop_losses, daily_realized_pnl_krw, today_str)

            for t in list(trailing_state.keys()):
                if t not in managed_positions:
                    del trailing_state[t]
            for t in list(bot_managed_qty.keys()):
                if t not in positions and not DRY_RUN and not is_order_pending(t):
                    del bot_managed_qty[t]

            # 1. 봇이 매수한 수량만 분할 익절 / 트레일링 / 손절 감시
            for ticker, pos in list(managed_positions.items()):
                if is_order_pending(ticker):
                    continue
                cur = pyupbit.get_current_price(ticker)
                if not cur:
                    continue
                qty = pos["qty"]
                pnl = ((cur - pos["avg_price"]) / pos["avg_price"]) * 100
                st = trailing_state.setdefault(ticker, {"half_sold": False, "peak_pnl": pnl})
                if pnl > st["peak_pnl"]:
                    st["peak_pnl"] = pnl

                print(f"[{now_str}] [보유] {ticker} | 평단 {pos['avg_price']:,.1f} | 현재 {cur:,.1f} ({pnl:+.2f}%, 고점 {st['peak_pnl']:+.2f}%)")

                if pnl <= STOP_LOSS_PCT:
                    print(f"🛑 {ticker} 손절({STOP_LOSS_PCT}%) 이탈 -> 전량 매도")
                    if DRY_RUN or is_order_ok(upbit.sell_market_order(ticker, qty)):
                        pending_orders[ticker] = {"side": "sell", "ts": time.time()}
                        daily_trades.append(f"{now_str} SELL {ticker} 전량 (손절 {pnl:+.2f}%)")
                        daily_stop_losses += 1
                        daily_realized_pnl_krw += (cur - pos["avg_price"]) * qty
                        bot_managed_qty[ticker] = max(0.0, bot_managed_qty[ticker] - qty)
                elif pnl >= FINAL_TAKE_PROFIT_PCT:
                    print(f"🚀 {ticker} 최종 목표({FINAL_TAKE_PROFIT_PCT}%) 도달 -> 전량 매도")
                    if DRY_RUN or is_order_ok(upbit.sell_market_order(ticker, qty)):
                        pending_orders[ticker] = {"side": "sell", "ts": time.time()}
                        daily_trades.append(f"{now_str} SELL {ticker} 전량 (목표익절 {pnl:+.2f}%)")
                        daily_realized_pnl_krw += (cur - pos["avg_price"]) * qty
                        bot_managed_qty[ticker] = max(0.0, bot_managed_qty[ticker] - qty)
                elif not st["half_sold"] and pnl >= FIRST_TAKE_PROFIT_PCT:
                    sell_qty = qty * 0.5
                    # 업비트 최소 주문금액(5,000원) 미만 분할 방지: 절반 또는 잔여가 5,500원 미만이면 트레일링 추적만 켜기
                    if (sell_qty * cur) >= MIN_UPBIT_ORDER_KRW and ((qty - sell_qty) * cur) >= MIN_UPBIT_ORDER_KRW:
                        print(f"🎯 {ticker} 1차 익절({FIRST_TAKE_PROFIT_PCT}%) -> 절반 매도")
                        if DRY_RUN or is_order_ok(upbit.sell_market_order(ticker, sell_qty)):
                            pending_orders[ticker] = {"side": "sell", "ts": time.time()}
                            daily_trades.append(f"{now_str} SELL {ticker} 절반 (1차익절 {pnl:+.2f}%)")
                            daily_realized_pnl_krw += (cur - pos["avg_price"]) * sell_qty
                            st["half_sold"] = True
                            bot_managed_qty[ticker] = max(0.0, bot_managed_qty[ticker] - sell_qty)
                    else:
                        print(f"🎯 {ticker} +4.5% 도달 (최소 주문금액 기준 보호로 절반매도 생략, 트레일링 추적 시작)")
                        st["half_sold"] = True
                elif st["half_sold"] and (st["peak_pnl"] - pnl) >= TRAILING_DROP_PCT:
                    print(f"📉 {ticker} 트레일링 스탑 발동 (고점 {st['peak_pnl']:+.2f}% → {pnl:+.2f}%) -> 잔여 전량 매도")
                    if DRY_RUN or is_order_ok(upbit.sell_market_order(ticker, qty)):
                        pending_orders[ticker] = {"side": "sell", "ts": time.time()}
                        daily_trades.append(f"{now_str} SELL {ticker} 잔여전량 (트레일링 {pnl:+.2f}%)")
                        daily_realized_pnl_krw += (cur - pos["avg_price"]) * qty
                        bot_managed_qty[ticker] = max(0.0, bot_managed_qty[ticker] - qty)

            # 2. 거래대금 상위 코인 완성된 15분봉 Wilder RSI 눌림 스캔
            krw_cash = float(upbit.get_balance("KRW") or 0) if (not DRY_RUN and upbit) else BUDGET_PER_COIN * 2
            if (
                len(managed_positions) < MAX_HOLDINGS
                and daily_buys < MAX_DAILY_BUYS
                and daily_stop_losses < MAX_DAILY_STOP_LOSSES
                and daily_realized_pnl_krw > MAX_DAILY_LOSS_KRW
                and krw_cash >= BUDGET_PER_COIN
            ):
                for ticker in get_top_krw_tickers(TOP_N_VOLUME):
                    if (
                        ticker in positions
                        or ticker in ignored_tickers
                        or ticker in bot_managed_qty
                        or is_order_pending(ticker)
                        or len(managed_positions) >= MAX_HOLDINGS
                        or daily_buys >= MAX_DAILY_BUYS
                    ):
                        continue
                    df = pyupbit.get_ohlcv(ticker, interval="minute15", count=60)
                    if df is None or len(df) < 25:
                        continue
                    rsi = calc_wilder_rsi(df["close"].iloc[:-1], 14)
                    if rsi <= RSI_BUY_THRESHOLD:
                        print(f"⚡ [{now_str}] [스캔포착] {ticker} 15분 RSI {rsi:.1f} -> {BUDGET_PER_COIN:,}원 매수")
                        if not DRY_RUN and upbit:
                            res = upbit.buy_market_order(ticker, BUDGET_PER_COIN)
                            if not is_order_ok(res):
                                print(f"[매수실패] {ticker} 주문 오류 -> {res}")
                                continue
                        pending_orders[ticker] = {"side": "buy", "ts": time.time()}
                        daily_trades.append(f"{now_str} BUY {ticker} {BUDGET_PER_COIN:,}원 (RSI {rsi:.1f})")
                        daily_buys += 1
                        est_price = float(df["close"].iloc[-1])
                        fallback_qty = BUDGET_PER_COIN / est_price if est_price > 0 else 1.0
                        bot_managed_qty[ticker] = sync_bot_qty_after_fill(ticker, fallback_qty)

            save_state(daily_buys, daily_stop_losses, daily_realized_pnl_krw, today_str)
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
