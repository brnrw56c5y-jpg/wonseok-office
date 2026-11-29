"""
NH투자증권(나무/N2) Namuh PLUG + 자동 주도주 스캐너 (PC 단독 실행, 내 사용량 0)
- 공식 nhplug SDK 명세(/n2/acctinfo, /krstock/inquiry/v1/balance, /krstock/order/v1/cashBuy|cashSell) 기준
- 안전장치:
  1) 계좌구분(acct_type) 자동 확인: USE_MOCK=True면 모의계좌(03), False면 실계좌(01/02)만 허용
  2) 중복 주문 잠금(pending_orders): 주문 후 180초간 동일 종목 재주문 차단 & 실제 잔고 반영 후 추적
  3) 봇 관리 수량 분리(bot_managed_qty): 기존 보유주 및 수동 추가매수 수량은 절대 매도하지 않음
  4) 상태 파일(bot_state_nh.json) 자동 저장: 재시작 시 보호 목록·트레일링 고점 유지
- 매도 조건:
  1) +4.5% 도달 시: 2주 이상이면 절반(50%) 1차 익절 / 1주만 보유 시 트레일링 추적 시작
  2) 나머지 수량(또는 1주)은 +10.0% 도달 시 전량 익절, 또는 고점 대비 -2.0% 하락 시 자동 매도
  3) 매수가 대비 -3.5% 이탈 시 전량 손절
- 기본값: DRY_RUN = True, USE_MOCK = True
- 설치: pip install nhplug requests python-dotenv
"""

import json
import os
import time
import smtplib
from email.mime.text import MIMEText
from datetime import datetime
import requests
from dotenv import load_dotenv
from nhplug import call, NhplugError, status_of

load_dotenv()

# ========================
# 1. 안전장치 및 기본 설정
# ========================
DRY_RUN = True          # True: 테스트 로그만 / False: 실제 주문 전송
USE_MOCK = True         # True: 모의투자(moapi) / False: 실계좌(api)
ACCOUNT_NO = os.getenv("NH_ACCOUNT_NO", "").strip()

MAX_BUDGET_PER_STOCK = 450_000   # 종목당 매수 금액 (원) - 30~40만원대 주도주 포함
MAX_HOLDINGS = 2                 # 동시 최대 보유 종목 수
MAX_DAILY_BUYS = 4               # 하루 최대 신규 매수 횟수 (익절 후 회전 포함)
MAX_DAILY_STOP_LOSSES = 2        # 하루 손절 2회 발생 시 당일 신규 매수 자동 중단
MAX_DAILY_LOSS_KRW = -50_000     # 하루 누적 손절액 한도 (초과 시 당일 신규 매수 중단)
MIN_CASH_RESERVE_KRW = 10_000    # 최소 남겨둘 여유 예수금 (수수료/세금 대비)
CHECK_INTERVAL_SEC = 60          # 감시 주기 (초)
ORDER_COOLDOWN_SEC = 180         # 동일 종목 중복 주문 방지 잠금 시간 (초)

# 익절 / 트레일링 / 손절 설정
FIRST_TAKE_PROFIT_PCT = 4.5      # 1차 절반 익절 / 트레일링 활성화 기준 (%)
FINAL_TAKE_PROFIT_PCT = 10.0     # 최종 목표 익절 기준 (%)
TRAILING_DROP_PCT = 2.0          # 트레일링 활성화 후 고점 대비 하락 시 매도 (%)
STOP_LOSS_PCT = -3.5             # 손절 기준 (%)

# 스캐너 필터 (잡주/고점 추격 방지)
MIN_PRICE = 10_000               # 최소 주가 (동전주 제외)
MIN_CHANGE_PCT = 2.0             # 당일 최소 상승률 (%)
MAX_CHANGE_PCT = 12.0            # 당일 최대 상승률 (상한가 추격 방지)
PULLBACK_MIN_PCT = -3.5          # 당일 고점 대비 눌림 하한 (%)
PULLBACK_MAX_PCT = -1.5          # 당일 고점 대비 눌림 상한 (%)

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_state_nh.json")

os.environ["NHPLUG_BASE_URL"] = (
    "https://moapi.nhplug.com:8443" if USE_MOCK else "https://api.nhplug.com:8443"
)

# 상태 변수
trailing_state = {}      # {code: {"half_sold": bool, "trailing_active": bool, "peak_pnl": float}}
bot_managed_qty = {}     # {code: int} 봇이 직접 매수한 수량만 관리
pending_orders = {}      # {code: {"side": "buy"|"sell", "qty": int, "ts": float}}
daily_trades = []
summary_sent_today = False
ignored_codes = set()    # 기존 장기 보유 종목 보호 목록

NAVER_EMAIL = os.getenv("NAVER_EMAIL", "")
NAVER_APP_PW = os.getenv("NAVER_APP_PW", "")
REPORT_TO_EMAIL = os.getenv("REPORT_TO_EMAIL", NAVER_EMAIL)


def current_mode_tag() -> str:
    return "DRY_RUN" if DRY_RUN else ("MOCK" if USE_MOCK else "LIVE")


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
        "summary_sent_today": summary_sent_today,
        "ignored_codes": sorted(ignored_codes),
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


def is_response_ok(res: dict, data_key: str = "Output_0") -> tuple[bool, str]:
    if not isinstance(res, dict):
        return False, "응답 형식 오류"
    rsp_cd, rsp_msg = status_of(res)
    msg = str(rsp_msg or "")
    has_data = bool(res.get(data_key))
    bad_words = ("오류", "실패", "거부", "불가", "없습니다", "부족", "오류입니다")
    if any(w in msg for w in bad_words) and not has_data:
        return False, f"[{rsp_cd}] {msg}"
    return True, f"[{rsp_cd}] {msg}"


def normalize_acct(val: str) -> str:
    return "".join(ch for ch in str(val or "") if ch.isdigit())


def verify_account_type() -> bool:
    """/n2/acctinfo 로 계좌유형(03=모의, 01/02=실계좌) 검증"""
    target = normalize_acct(ACCOUNT_NO)
    try:
        res = call("/n2/acctinfo", {})
        items = res.get("Output_0") or []
        if isinstance(items, dict):
            items = [items]
        for row in items:
            if normalize_acct(row.get("acct_no", "")) == target:
                acct_type = str(row.get("acct_type", "")).strip()
                if USE_MOCK and acct_type != "03":
                    msg = f"[계좌불일치] USE_MOCK=True인데 계좌({ACCOUNT_NO})가 모의투자(03)가 아닙니다(acct_type={acct_type})."
                    print(msg)
                    return DRY_RUN
                if not USE_MOCK and acct_type not in ("01", "02"):
                    msg = f"[계좌불일치] USE_MOCK=False인데 계좌({ACCOUNT_NO})가 실계좌(01/02)가 아닙니다(acct_type={acct_type})."
                    print(msg)
                    return DRY_RUN
                print(f"[계좌확인] {ACCOUNT_NO} (acct_type={acct_type}, MOCK={USE_MOCK})")
                return True
        print(f"[계좌미확인] /n2/acctinfo 목록에서 계좌({ACCOUNT_NO})를 찾지 못했습니다.")
        return DRY_RUN
    except Exception as e:
        print(f"[계좌검증오류] 계좌유형 자동조회 실패({e})")
        return DRY_RUN


def is_order_pending(code: str) -> bool:
    info = pending_orders.get(code)
    if not info:
        return False
    if (time.time() - info["ts"]) < ORDER_COOLDOWN_SEC:
        return True
    del pending_orders[code]
    return False


def send_daily_summary(holdings: dict):
    """오후 15:35 이후 하루 1통 일일정산 메일 발송"""
    today_str = datetime.now().strftime("%Y-%m-%d")
    lines = [
        f"[NH 자동매매 일일정산] {today_str} (DRY_RUN={DRY_RUN}, MOCK={USE_MOCK})",
        "",
        "1. 오늘 체결/로그 내역:",
    ]
    if daily_trades:
        lines.extend(f"- {t}" for t in daily_trades)
    else:
        lines.append("- 오늘 신규 매수/매도 없음")
    lines.append("")
    lines.append("2. 장 마감 기준 봇 관리 보유 종목:")
    if holdings:
        for code, pos in holdings.items():
            lines.append(f"- {code}: {pos['qty']}주 (평단 {pos['avg_price']:,.0f}원)")
    else:
        lines.append("- 보유 종목 없음")

    body = "\n".join(lines)
    if not (NAVER_EMAIL and NAVER_APP_PW and REPORT_TO_EMAIL):
        print(f"[일일정산-메일미설정]\n{body}")
        return
    try:
        msg = MIMEText(body, _charset="utf-8")
        msg["Subject"] = f"[NH 자동매매 일일정산] {today_str}"
        msg["From"] = NAVER_EMAIL
        msg["To"] = REPORT_TO_EMAIL
        with smtplib.SMTP("smtp.naver.com", 587, timeout=10) as s:
            s.starttls()
            s.login(NAVER_EMAIL, NAVER_APP_PW)
            s.send_message(msg)
        print(f"[일일정산 메일 발송 완료] {today_str}")
    except Exception as e:
        print(f"[일일정산 메일 발송 오류] {e}")


def is_market_open() -> bool:
    now = datetime.now()
    if now.weekday() >= 5:
        return False
    hhmm = now.hour * 100 + now.minute
    return 905 <= hhmm <= 1518


def is_buy_window() -> bool:
    now = datetime.now()
    if now.weekday() >= 5:
        return False
    hhmm = now.hour * 100 + now.minute
    return 910 <= hhmm <= 1450


def scan_leading_stocks(limit: int = 30) -> list[dict]:
    """네이버 금융 상승 상위(코스피+코스닥)에서 후보 스캔"""
    candidates = []
    headers = {"User-Agent": "Mozilla/5.0"}
    urls = [
        f"https://m.stock.naver.com/api/stocks/up/KOSPI?page=1&pageSize={limit}",
        f"https://m.stock.naver.com/api/stocks/up/KOSDAQ?page=1&pageSize={limit}",
    ]
    for url in urls:
        try:
            r = requests.get(url, headers=headers, timeout=5)
            data = r.json()
            for s in data.get("stocks", []):
                code = s.get("itemCode")
                name = s.get("stockName")
                price = int(str(s.get("closePrice", "0")).replace(",", "") or 0)
                chg = float(s.get("fluctuationsRatio", 0) or 0)
                if not code or price < MIN_PRICE:
                    continue
                if not (MIN_CHANGE_PCT <= chg <= MAX_CHANGE_PCT):
                    continue
                candidates.append({"code": code, "name": name, "price": price, "chg": chg})
        except Exception:
            continue
    return candidates


def get_nh_quote(code: str) -> tuple[int, int]:
    """NH API로 현재가, 당일 고가 조회 (Output_0 기준)"""
    res = call("/krstock/quote/v1/currentPrice", {"iem_cd": code, "market_cd": "KRX"})
    o0 = res.get("Output_0") if isinstance(res, dict) else None
    if not isinstance(o0, dict):
        return 0, 0
    cur = int(float(o0.get("stck_prpr") or o0.get("main_cls_prpr") or o0.get("cur_prc") or 0))
    high = int(float(o0.get("stck_hgpr") or o0.get("hgpr") or cur))
    return cur, high


def get_holdings_and_cash() -> tuple[dict, int]:
    """NH 공식 SDK 잔고 + 예수금 조회 (/krstock/inquiry/v1/balance, aly_qut_cd='1' 필수)"""
    res = call("/krstock/inquiry/v1/balance", {
        "act_no": ACCOUNT_NO,
        "bnc_bse_cd": "5",
        "ltg_aot_dit_cd": "9",
        "aet_bse": "2",
        "qut_dit_cd": "UNT",
        "aly_qut_cd": "1",
    })
    ok, msg = is_response_ok(res, "Output_0")
    if not ok and not res.get("Output_1"):
        raise RuntimeError(f"잔고 조회 오류: {msg}")
    o0 = res.get("Output_0") or {}
    if isinstance(o0, list):
        o0 = o0[0] if o0 else {}
    cash = int(float(o0.get("ord_psbl_cash") or o0.get("dca") or o0.get("dnca_tot_amt") or 0))
    holdings = {}
    items = res.get("Output_1") or []
    if isinstance(items, dict):
        items = [items]
    for item in items:
        code = (item.get("iem_cd") or item.get("pdno") or "").strip()
        qty = int(float(item.get("hldg_qty") or item.get("bnc_qty") or 0))
        avg = float(item.get("pchs_avg_pric") or item.get("avg_pchs_pr") or 0)
        if code and qty > 0:
            holdings[code] = {"qty": qty, "avg_price": avg}
    return holdings, cash


def get_holdings() -> dict:
    holdings, _ = get_holdings_and_cash()
    return holdings


def place_order(side: str, code: str, qty: int, price: int = 0, reason: str = "") -> bool:
    """NH 공식 SDK 현금 매수/매도 (/krstock/order/v1/cashBuy, cashSell)"""
    if is_order_pending(code):
        print(f"[중복방지] {code} 주문 쿨다운 중({ORDER_COOLDOWN_SEC}초)")
        return False

    tag = "[DRY_RUN]" if DRY_RUN else ("[모의]" if USE_MOCK else "[실주문]")
    now_str = datetime.now().strftime("%H:%M:%S")
    price_str = "시장가" if price == 0 else f"{price:,}원"
    if DRY_RUN:
        daily_trades.append(f"{now_str} {tag} {side.upper()} {code} {qty}주 ({price_str}) {reason}".strip())
        print(f"[DRY_RUN] {side.upper()} {code} | {qty}주 | {price_str}")
        pending_orders[code] = {"side": side, "qty": qty, "ts": time.time()}
        return True

    endpoint = "/krstock/order/v1/cashBuy" if side == "buy" else "/krstock/order/v1/cashSell"
    is_market = (price == 0)
    payload = {
        "act_no": ACCOUNT_NO,
        "iem_cd": code,
        "orr_qty": int(qty),
        "nmn_pr_tp_cd": "05" if is_market else "01",
        "orr_cnd_dit_cd": "00",
        "ssl_nmn_pr_dit_cd": "00",
        "rmt_mkt_cd": "KRX",
        "sor_mkt_sli_yn": "N",
    }
    if not is_market:
        payload["orr_pr"] = int(price)

    res = call(endpoint, payload)
    rsp_cd, rsp_msg = status_of(res)
    o0 = res.get("Output_0") if isinstance(res, dict) else None
    msg_str = str(rsp_msg or "")
    bad_words = ("오류", "실패", "거부", "불가", "부족")
    print(f"[주문응답] {side.upper()} {code} {qty}주 -> [{rsp_cd}] {msg_str} | {o0}")
    if not o0 or any(w in msg_str for w in bad_words):
        print(f"[주문실패] {code} 주문 거부/실패: {msg_str}")
        return False

    pending_orders[code] = {"side": side, "qty": qty, "ts": time.time()}
    daily_trades.append(f"{now_str} {tag} {side.upper()} {code} {qty}주 ({price_str}) {reason}".strip())
    return True


def run_bot():
    global summary_sent_today, ignored_codes, bot_managed_qty, trailing_state, daily_trades
    if not ACCOUNT_NO:
        print("[중단] .env 파일에 NH_ACCOUNT_NO가 비어 있습니다.")
        return

    if not verify_account_type():
        return

    today_str = datetime.now().strftime("%Y-%m-%d")
    saved = load_state()
    if saved.get("last_day") == today_str and saved.get("mode_tag") == current_mode_tag():
        daily_buys = int(saved.get("daily_buys", 0))
        daily_stop_losses = int(saved.get("daily_stop_losses", 0))
        daily_realized_pnl_krw = float(saved.get("daily_realized_pnl_krw", saved.get("daily_realized_loss_krw", 0.0)))
        summary_sent_today = bool(saved.get("summary_sent_today", False))
        daily_trades = list(saved.get("daily_trades", []))
    else:
        daily_buys = 0
        daily_stop_losses = 0
        daily_realized_pnl_krw = 0.0
        summary_sent_today = False
        daily_trades = []

    ignored_codes = set(saved.get("ignored_codes", []))
    bot_managed_qty = {k: int(v) for k, v in dict(saved.get("bot_managed_qty", {})).items() if int(v) > 0}
    trailing_state = dict(saved.get("trailing_state", {}))
    last_day = datetime.now().date()

    print(f"=== NH 자동 스캐너+트레일링 봇 시작 (DRY_RUN={DRY_RUN}, MOCK={USE_MOCK}) ===")

    try:
        initial = get_holdings()
        newly_ignored = set(initial.keys()) - set(bot_managed_qty.keys())
        ignored_codes.update(newly_ignored)
        if ignored_codes:
            print(f"[보호] 기존 보유 종목은 매매 제외됨: {', '.join(sorted(ignored_codes))}")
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
                summary_sent_today = False
                last_day = today
                save_state(daily_buys, daily_stop_losses, daily_realized_pnl_krw, today_str)

            if not is_market_open():
                if now.weekday() < 5 and (now.hour * 100 + now.minute) >= 1535 and not summary_sent_today:
                    try:
                        h = get_holdings()
                        managed_h = {
                            c: {"qty": min(p["qty"], bot_managed_qty[c]), "avg_price": p["avg_price"]}
                            for c, p in h.items()
                            if c in bot_managed_qty and c not in ignored_codes
                        }
                    except Exception:
                        managed_h = {}
                    send_daily_summary(managed_h)
                    summary_sent_today = True
                    save_state(daily_buys, daily_stop_losses, daily_realized_pnl_krw, today_str)
                print(f"[{now.strftime('%H:%M:%S')}] 장 운영시간 외 대기 중")
                time.sleep(CHECK_INTERVAL_SEC)
                continue

            holdings, available_cash = get_holdings_and_cash()
            managed_holdings = {}
            for c, p in holdings.items():
                if c in bot_managed_qty and c not in ignored_codes:
                    # 봇이 산 수량과 실제 계좌 잔고 중 작은 값만 관리 (수동 추가매수 수량 보호)
                    safe_qty = min(p["qty"], bot_managed_qty[c])
                    if safe_qty > 0:
                        managed_holdings[c] = {"qty": safe_qty, "avg_price": p["avg_price"]}

            for c in list(trailing_state.keys()):
                if c not in managed_holdings:
                    del trailing_state[c]
            for c in list(bot_managed_qty.keys()):
                if c not in holdings and not DRY_RUN and not is_order_pending(c):
                    del bot_managed_qty[c]

            # 1. 봇이 매수한 수량만 분할 익절 / 트레일링 스탑 / 손절 감시
            for code, pos in list(managed_holdings.items()):
                if is_order_pending(code):
                    continue
                cur, _ = get_nh_quote(code)
                if cur <= 0:
                    continue
                qty = pos["qty"]
                pnl = ((cur - pos["avg_price"]) / pos["avg_price"]) * 100
                st = trailing_state.setdefault(code, {"half_sold": False, "trailing_active": False, "peak_pnl": pnl})
                if pnl > st["peak_pnl"]:
                    st["peak_pnl"] = pnl

                print(f"[보유] {code} {qty}주 | 평단 {pos['avg_price']:,.0f} | 현재 {cur:,} ({pnl:+.2f}%, 고점 {st['peak_pnl']:+.2f}%)")

                # 손절
                if pnl <= STOP_LOSS_PCT:
                    print(f"🛑 {code} 손절({STOP_LOSS_PCT}%) 이탈 -> {qty}주 전량 매도")
                    if place_order("sell", code, qty, price=0, reason=f"손절 {pnl:+.2f}%"):
                        daily_stop_losses += 1
                        daily_realized_pnl_krw += (cur - pos["avg_price"]) * qty
                        bot_managed_qty[code] = max(0, bot_managed_qty[code] - qty)
                    continue

                # 최종 목표 익절 (+10%)
                if pnl >= FINAL_TAKE_PROFIT_PCT:
                    print(f"🚀 {code} 최종 목표({FINAL_TAKE_PROFIT_PCT}%) 도달 -> {qty}주 전량 매도")
                    if place_order("sell", code, qty, price=0, reason=f"목표익절 {pnl:+.2f}%"):
                        daily_realized_pnl_krw += (cur - pos["avg_price"]) * qty
                        bot_managed_qty[code] = max(0, bot_managed_qty[code] - qty)
                    continue

                # 1차 익절 (+4.5%)
                if not st["trailing_active"] and pnl >= FIRST_TAKE_PROFIT_PCT:
                    if qty >= 2:
                        sell_qty = max(1, qty // 2)
                        print(f"🎯 {code} 1차 익절({FIRST_TAKE_PROFIT_PCT}%) -> {sell_qty}주 절반 매도")
                        if place_order("sell", code, sell_qty, price=0, reason=f"1차익절 {pnl:+.2f}%"):
                            st["half_sold"] = True
                            st["trailing_active"] = True
                            daily_realized_pnl_krw += (cur - pos["avg_price"]) * sell_qty
                            bot_managed_qty[code] = max(0, bot_managed_qty[code] - sell_qty)
                    else:
                        print(f"🎯 {code} +4.5% 도달 (1주 보유라 절반매도 생략, 트레일링 추적 시작)")
                        st["trailing_active"] = True
                    continue

                # 트레일링 스탑 (최고 수익률 대비 -2.0% 하락 시 잔여 전량 매도)
                if st["trailing_active"] and (st["peak_pnl"] - pnl) >= TRAILING_DROP_PCT:
                    print(f"📉 {code} 트레일링 스탑 발동 (고점 {st['peak_pnl']:+.2f}% → {pnl:+.2f}%) -> {qty}주 전량 매도")
                    if place_order("sell", code, qty, price=0, reason=f"트레일링 {pnl:+.2f}%"):
                        daily_realized_pnl_krw += (cur - pos["avg_price"]) * qty
                        bot_managed_qty[code] = max(0, bot_managed_qty[code] - qty)

            # 2. 신규 주도주 눌림목 스캔 및 매수 (횟수·손절횟수·일일손실액 서킷브레이커 + 예수금 확인)
            if (
                is_buy_window()
                and len(managed_holdings) < MAX_HOLDINGS
                and daily_buys < MAX_DAILY_BUYS
                and daily_stop_losses < MAX_DAILY_STOP_LOSSES
                and daily_realized_pnl_krw > MAX_DAILY_LOSS_KRW
            ):
                for c in scan_leading_stocks(limit=25):
                    code = c["code"]
                    if code in holdings or code in ignored_codes or code in bot_managed_qty or is_order_pending(code):
                        continue
                    if len(managed_holdings) >= MAX_HOLDINGS or daily_buys >= MAX_DAILY_BUYS:
                        break
                    cur, high = get_nh_quote(code)
                    if cur <= 0 or high <= 0 or cur > high:
                        continue
                    from_high_pct = ((cur - high) / high) * 100
                    if PULLBACK_MIN_PCT <= from_high_pct <= PULLBACK_MAX_PCT:
                        budget = min(MAX_BUDGET_PER_STOCK, max(0, available_cash - MIN_CASH_RESERVE_KRW)) if not DRY_RUN else MAX_BUDGET_PER_STOCK
                        qty = int(budget // cur)
                        if qty >= 1:
                            print(f"⚡ [스캔포착] {c['name']}({code}) 고점대비 {from_high_pct:.2f}% 눌림 -> {qty}주 매수")
                            if place_order("buy", code, qty, price=cur, reason=f"눌림 {from_high_pct:.2f}%"):
                                bot_managed_qty[code] = qty
                                daily_buys += 1
                                available_cash = max(0, available_cash - qty * cur)

            save_state(daily_buys, daily_stop_losses, daily_realized_pnl_krw, today_str)
            consecutive_errors = 0

        except NhplugError as e:
            consecutive_errors += 1
            print(f"[NH API 오류 ({consecutive_errors}회)] {e}")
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
