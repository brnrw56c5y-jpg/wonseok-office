"""
NH투자증권(나무/N2) Namuh PLUG + 자동 주도주 스캐너 (PC 단독 실행, 내 사용량 0)
- 공식 nhplug SDK 명세(/n2/acctinfo, /krstock/inquiry/v1/balance, /krstock/order/v1/cashBuy|cashSell,
  /krstock/inquiry/v1/dailyOrderExecution) 기준
- 안전장치:
  1) 계좌구분(acct_type) 자동 확인: USE_MOCK=True면 모의계좌(03), False면 실계좌(01/02)만 허용
  2) 보유 한도(MAX_HOLDINGS) 엄수: 한 번의 후보 순회 중에도 매수 주문을 넣은 직후마다
     "현재 보유 종목 + 미체결 매수 예약(pending_orders)"을 다시 계산해 한도에 닿으면 즉시 순회를 멈춘다.
     봇 재시작 시에도 저장된 pending_orders와 계좌 미체결 주문을 불러와 한도에 반영한다.
  3) 주문 접수 != 체결: 주문 API 응답(접수)만으로 보유 수량·평균단가·실현손익을 갱신하지 않는다.
     접수 후 주문체결조회로 실제 체결수량·체결가를 확인하고(안 되면 잔고 변화로 대조),
     미체결·부분체결은 pending_orders로 남겨 계속 추적한다. 실제 체결이 0주면 보유·손익을 갱신하지 않는다.
  4) DRY_RUN 안전모드: DRY_RUN=True에서는 15:35 네이버 일일정산 메일 발송과 계좌 조회·주문 등
     외부/계정 접근을 기본 차단하고 [DRY_RUN] 로그만 남긴다(공개 시세 조회는 허용).
     DRY_RUN에서는 모의 잔고(가상 체결)로 로직 전체를 검증한다.
  5) 중복 주문 잠금: 주문 후 일정 시간 동일 종목 재주문 차단
  6) 봇 관리 수량 분리(bot_managed_qty): 기존 보유주 및 수동 추가매수 수량은 절대 매도하지 않음
  7) 상태 파일(bot_state_nh.json) 자동 저장: 재시작 시 보호 목록·트레일링 고점·미체결 추적 유지
  8) 주문 의도 선기록(write-ahead): 주문 API 호출 '직전'에 pending_orders에 status="submitting"을
     기록하고 즉시 save_state() 한다. API 타임아웃·네트워크 오류·응답 유실이면 지우지 않고
     status="uncertain"으로 바꿔 저장한 뒤, 거래소 미체결/체결/잔고 대사로 접수 여부가 확인될
     때까지 해당 종목 재주문과 MAX_HOLDINGS 슬롯 해제를 하지 않는다(명시적 거절일 때만 해제).
  9) save_state() fail-closed: 주문 의도 기록 직후·주문 응답 직후·체결 반영 직후마다 저장하며,
     저장이 실패하면 경고 후 계속하지 않고 StateSaveError를 상위로 전파해 봇을 안전 정지시킨다.
- 매도 조건:
  1) +3.0% 도달 시: 2주 이상이면 절반(50%) 1차 익절 / 1주만 보유 시 트레일링 추적 시작
  2) 나머지 수량(또는 1주)은 +15.0% 도달 시 전량 익절, 또는 고점 대비 -1.5%(+6% 이상 시 -2.5%) 하락 시 자동 매도
  3) 매수가 대비 -2.5% 이탈 시 전량 손절, 15:14~15:18 당일 단타 전량 정리
- 추가 보완(2026-12-01 지시서):
  10) 반등 확인 강화: 단순 가격 유지(cur >= prev)만으로는 통과하지 않는다.
     실제 가격 상승(cur > prev) 또는 직전 1분봉 종가 상승 + 거래량 동반이 확인돼야 진입(신선도 180초 유지).
  11) 손절 체결 품질 로깅: 손절 주문 요청 시각·기준가 대비 실제 체결 시각·체결가로 소요시간(초)·
     슬리피지(%)를 계산해 logs/nh_slippage_log.jsonl 에 기록한다.
  12) 기존 보유주 수동 이관 분리: 봇이 사지 않은 기존 보유주(예: 214450)는 manual_carry_codes로
     표시해 상태·로그에 이관 구분을 남기고, 그 종목의 실현 손익은 일일 단타 손실한도 집계에서 분리한다.
     (일일 손실 한도 -50,000원 자체는 검토 후 그대로 유지 — 봇 중단 폭을 임의로 줄이지 않는다.)
  13) 트레일링 바닥(trail_floor)을 trailing_state[code]에 영구 저장 → 재시작 후에도 청산 기준이 후퇴하지 않는다.
- 기본값: DRY_RUN = True, USE_MOCK = True (실전 서버는 환경변수 DRY_RUN=false, USE_MOCK=false 명시)
- 설치: pip install nhplug requests python-dotenv
"""

import json
import os
import re
import time
import pathlib
import smtplib
from email.header import Header
from email.mime.text import MIMEText
from datetime import datetime

import requests
from dotenv import load_dotenv
from nhplug import call, NhplugError, status_of

load_dotenv()

# ========================
# 1. 안전장치 및 기본 설정
# ========================
DRY_RUN = os.getenv("DRY_RUN", "true").strip().lower() not in ("false", "0", "no")   # 'false' 등 명시 시만 실거래(기본 True: 안전모드)
USE_MOCK = os.getenv("USE_MOCK", "true").strip().lower() not in ("false", "0", "no") # 'false' 등 명시 시만 실계좌(기본 True: 모의계좌)
DRY_RUN_ALLOW_ACCOUNT_READ = False  # DRY_RUN 중에도 계좌 조회를 허용할지 (기본 False = 계좌 접근 차단)
ACCOUNT_NO = os.getenv("NH_ACCOUNT_NO", "").strip()

MAX_BUDGET_PER_STOCK = 350_000   # 종목당 매수 금액 (원) - 수익성·안정성 균형 (손절 -2.5% 시 약 8,750원)
MAX_HOLDINGS = 3                 # 동시 최대 보유 종목 수 (이관 종목 포함)
MAX_DAILY_BUYS = 10              # 하루 최대 신규 매수 횟수 (익절 후 회전 포함, 손절2회/-5만원 시 중단)
MAX_DAILY_STOP_LOSSES = 2        # 하루 손절 2회 발생 시 당일 신규 매수 자동 중단
# 일일 손실 한도 검토(2026-12-01 지시서 3-3): -50,000원은 종목당 35만원·손절 -2.5%(약 8,750원) 기준
# 약 5~6회 손절에 해당해 과도한 중단 위험이 없어 **그대로 유지**한다(임의로 중단 폭을 줄이지 않음).
# 대신 기존 보유주 수동 이관 종목(214450 등)의 실현 손익은 daily_manual_realized_pnl_krw로 분리해
# 이 한도 판정에서 제외한다(봇 단타 손익만으로 서킷브레이커 판정).
MAX_DAILY_LOSS_KRW = -50_000     # 하루 누적 손절액 한도 (초과 시 당일 신규 매수 중단)
MIN_CASH_RESERVE_KRW = 10_000    # 최소 남겨둘 여유 예수금 (수수료/세금 대비)
CHECK_INTERVAL_SEC = 60          # 감시 주기 (초)
ORDER_COOLDOWN_SEC = 180         # 동일 종목 중복 주문 방지 잠금 시간 (초)

# 익절 / 트레일링 / 손절 설정
FIRST_TAKE_PROFIT_PCT = 3.0      # 1차 절반 익절 / 트레일링 활성화 기준 (%)
FINAL_TAKE_PROFIT_PCT = 15.0     # 최종 목표 익절 기준 (%)
TRAILING_DROP_PCT = 1.5          # 트레일링 활성화 후 고점 대비 하락 시 매도 (% · +3~5% 구간)
TRAILING_DROP_WIDE_PCT = 2.5     # +6% 이상 강한 주도주 트레일링 여유폭 (%)
STOP_LOSS_PCT = -2.5             # 손절 기준 (%)

# 스캐너 필터 (잡주/고점 추격 방지)
MIN_PRICE = 5_000                # 최소 주가 (5천원 미만 저가주 제외)
MIN_CHANGE_PCT = 2.0             # 당일 최소 상승률 (%)
MAX_CHANGE_PCT = 12.0            # 당일 최대 상승률 (+12%까지 강세주 초입~중반 허용, 거래대금 300억 필터로 잡주 제외)
MIN_TRADING_VALUE_MILLION = 30_000  # 최소 거래대금 300억원 (백만원 단위: 30,000)
PULLBACK_MIN_PCT = -3.5          # 당일 고점 대비 눌림 하한 (%)
PULLBACK_MAX_PCT = -1.0          # 당일 고점 대비 눌림 상한 (%)
MARKET_PANIC_PCT = -1.5          # 코스피/코스닥 중 하나라도 이 이하 급락 시 신규 매수 정지 (%)
MAX_DATA_DELAY_SEC = 5.0         # 시세 응답 지연이 이 초를 넘으면 해당 후보 신규 매수 스킵

# 체결 확인 (주문 '접수'와 '체결'은 다르다) - 접수 직후 이만큼 기다렸다가 실제 체결을 조회
ORDER_FILL_WAIT_SEC = 2.0            # 주문 접수 후 첫 체결조회까지 대기 (초)
ORDER_FILL_RETRIES = 3               # 체결조회 재시도 횟수
ORDER_FILL_RETRY_INTERVAL_SEC = 1.5  # 재시도 간격 (초)
PENDING_STALE_SEC = 900              # 이 시간이 지나도 미체결이면 계좌 미체결 목록으로 정리 시도 (초)

# DRY_RUN 모의 계좌 (실제 계좌에 접근하지 않고 로직만 검증)
DRY_RUN_START_CASH = 1_000_000

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_state_nh.json")
BASE_DIR = pathlib.Path(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = BASE_DIR / "logs"          # 학습·손절 슬리피지 로그 디렉터리(테스트에서 임시 경로로 교체 가능)

os.environ["NHPLUG_BASE_URL"] = (
    "https://moapi.nhplug.com:8443" if USE_MOCK else "https://api.nhplug.com:8443"
)

# 주문 상태값 (pending_orders[*]["status"])
ORDER_STATUS_SUBMITTING = "submitting"   # 주문 요청 전 의도 기록(응답 미수신)
ORDER_STATUS_UNCERTAIN = "uncertain"     # 타임아웃·네트워크 오류·응답 유실 → 접수 여부 미확인
ORDER_STATUS_ACCEPTED = "accepted"       # 거래소 접수 확인(체결 추적 중)
LOCKED_STATUSES = (ORDER_STATUS_SUBMITTING, ORDER_STATUS_UNCERTAIN)


class StateSaveError(RuntimeError):
    """상태 파일 저장 실패 = fail-closed(자동매매 안전 정지) 신호"""


# 상태 변수
trailing_state = {}      # {code: {"half_sold": bool, "trailing_active": bool, "peak_pnl": float}}
bot_managed_qty = {}     # {code: int} 봇이 직접 매수한(=실제 체결된) 수량만 관리
pending_orders = {}      # {code: {"side","qty","remaining_qty","filled_qty","ts","order_no","price_ref","avg_price","before_qty","reason"}}
last_order_ts = {}       # {code: float} 중복 주문 쿨다운용 마지막 주문 시각
dry_run_positions = {}   # {code: {"qty": int, "avg_price": float}} DRY_RUN 모의 보유
dry_run_cash = float(DRY_RUN_START_CASH)  # DRY_RUN 모의 예수금
daily_trades = []
daily_buys = 0
daily_stop_losses = 0
daily_stop_loss_codes = set()
daily_realized_pnl_krw = 0.0
daily_manual_realized_pnl_krw = 0.0   # 수동 이관 종목 실현 손익(일일 손실 한도 판정에서 분리)
manual_carry_codes = set()             # 봇이 사지 않은 기존 보유주(수동 이관) 코드 — 상태·로그에 구분 기록
summary_sent_today = False
recent_outcomes = []  # 최근 매매 결과 (+1: 익절, -1: 손절, 최대 10건) -> 자동 적응용
ignored_codes = set()    # 기존 장기 보유 종목 보호 목록

NAVER_EMAIL = os.getenv("NAVER_EMAIL", "")
NAVER_APP_PW = os.getenv("NAVER_APP_PW", "")
REPORT_TO_EMAIL = os.getenv("REPORT_TO_EMAIL", NAVER_EMAIL)


def current_mode_tag() -> str:
    return "DRY_RUN" if DRY_RUN else ("MOCK" if USE_MOCK else "LIVE")


def account_access_allowed() -> bool:
    """계좌/외부 계정 접근 허용 여부. DRY_RUN에서는 기본 차단(공개 시세 조회만 허용)."""
    return (not DRY_RUN) or DRY_RUN_ALLOW_ACCOUNT_READ


class StateLoadError(RuntimeError):
    """상태 파일 손상·읽기 실패 시 fail-closed 정지를 위한 예외"""


def load_state() -> dict:
    if not os.path.exists(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        raise StateLoadError(f"{STATE_FILE} 읽기/JSON 파싱 실패: {e}") from e
    if not isinstance(data, dict):
        raise StateLoadError(f"{STATE_FILE} 최상위 구조가 객체(dict)가 아닙니다")
    return data


def save_state(last_day_str: str):
    data = {
        "last_day": last_day_str,
        "mode_tag": current_mode_tag(),
        "daily_buys": daily_buys,
        "daily_stop_losses": daily_stop_losses,
        "daily_stop_loss_codes": sorted(daily_stop_loss_codes),
        "daily_realized_pnl_krw": daily_realized_pnl_krw,
        "daily_manual_realized_pnl_krw": daily_manual_realized_pnl_krw,
        "manual_carry_codes": sorted(manual_carry_codes),
        "summary_sent_today": summary_sent_today,
        "recent_outcomes": recent_outcomes[-10:],
        "ignored_codes": sorted(ignored_codes),
        "bot_managed_qty": bot_managed_qty,
        "trailing_state": trailing_state,
        "daily_trades": daily_trades,
        "pending_orders": pending_orders,
        "last_order_ts": last_order_ts,
        "dry_run_positions": dry_run_positions,
        "dry_run_cash": dry_run_cash,
    }
    tmp_file = f"{STATE_FILE}.tmp"
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_file, STATE_FILE)
    except Exception as e:
        # fail-closed: 저장 실패를 삼키고 계속 주문하면 재시작 시 주문 의도가 사라진다 → 상위로 전파해 정지
        print(f"[상태저장실패-FAIL CLOSED] {e} → 자동매매를 중단합니다(주문 의도/체결 기록 보존 불가)")
        raise StateSaveError(f"상태 파일 저장 실패: {e}") from e


def today_str_now() -> str:
    return datetime.now().strftime("%Y-%m-%d")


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
    """/n2/acctinfo 로 계좌유형(03=모의, 01/02=실계좌) 검증 (DRY_RUN에서는 계좌 접근 안 함)"""
    if not account_access_allowed():
        print("[DRY_RUN] 계좌유형 확인(/n2/acctinfo) 생략 - 계좌 접근 차단 상태")
        return True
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
                    msg = f"[계좌불일치] USE_MOCK=True인데 계좌가 모의투자(03)가 아닙니다(acct_type={acct_type})."
                    print(msg)
                    return DRY_RUN
                if not USE_MOCK and acct_type not in ("01", "02"):
                    msg = f"[계좌불일치] USE_MOCK=False인데 계좌가 실계좌(01/02)가 아닙니다(acct_type={acct_type})."
                    print(msg)
                    return DRY_RUN
                print(f"[계좌확인] acct_type={acct_type} (MOCK={USE_MOCK})")
                return True
        print("[계좌미확인] /n2/acctinfo 목록에서 계좌를 찾지 못했습니다.")
        return DRY_RUN
    except Exception as e:
        print(f"[계좌검증오류] 계좌유형 자동조회 실패({e})")
        return DRY_RUN


# =========================================================================
# 미체결(pending) 추적
# =========================================================================
def is_sell_order_pending(code: str) -> bool:
    """매도 미체결/잠금 존재 여부 (매수 미체결이 남아 있어도 손절 감시는 막지 않음)."""
    info = pending_orders.get(code)
    if not info:
        return False
    if info.get("side") != "sell":
        return False
    if float(info.get("remaining_qty", 0) or 0) > 0:
        return True
    if str(info.get("status") or "") in LOCKED_STATUSES:
        return True
    return False


def is_order_pending(code: str) -> bool:
    """미체결 주문이 살아 있거나, 접수 미확인(submitting/uncertain) 잠금, 쿨다운 중이면 True"""
    info = pending_orders.get(code)
    if info and float(info.get("remaining_qty", 0) or 0) > 0:
        return True
    if info and str(info.get("status") or "") in LOCKED_STATUSES:
        return True
    ts = float(last_order_ts.get(code, 0) or 0)
    if ts and (time.time() - ts) < ORDER_COOLDOWN_SEC:
        return True
    return False


def count_open_positions(managed_holdings: dict) -> int:
    """현재 보유(봇 관리) 종목 + 미체결 매수 예약 종목 수 = 한도 계산에 쓰는 실제 점유 칸"""
    codes = set(managed_holdings.keys())
    codes |= {c for c, q in bot_managed_qty.items() if int(q) > 0}
    codes |= {
        c for c, o in pending_orders.items()
        if o.get("side") == "buy" and (
            float(o.get("remaining_qty", 0) or 0) > 0
            or str(o.get("status") or "") in LOCKED_STATUSES
        )
    }
    return len(codes)


def restore_pending_orders(saved_pending: dict):
    """재시작 시 저장된 미체결 주문을 복원해 보유 한도 계산에 반영"""
    if not isinstance(saved_pending, dict):
        return
    now = time.time()
    restored = 0
    for code, info in saved_pending.items():
        if not isinstance(info, dict):
            continue
        try:
            remaining = float(info.get("remaining_qty", info.get("qty", 0)) or 0)
        except Exception:
            continue
        if remaining <= 0:
            continue
        status = str(info.get("status") or ORDER_STATUS_ACCEPTED)
        # 너무 오래된 기록은 버린다(체결 여부는 계좌 미체결 조회로 다시 맞춘다).
        # 단 submitting/uncertain은 '접수 여부 미확인' 잠금이므로 절대 버리지 않는다.
        if status not in LOCKED_STATUSES and now - float(info.get("ts", 0) or 0) > PENDING_STALE_SEC * 4:
            continue
        pending_orders[code] = {
            "side": info.get("side", "buy"),
            "qty": int(float(info.get("qty", remaining) or remaining)),
            "remaining_qty": int(remaining),
            "filled_qty": int(float(info.get("filled_qty", 0) or 0)),
            "ts": float(info.get("ts", now) or now),
            "order_no": str(info.get("order_no", "") or ""),
            "price_ref": float(info.get("price_ref", 0) or 0),
            "avg_price": float(info.get("avg_price", 0) or 0),
            "before_qty": info.get("before_qty"),
            "reason": info.get("reason", "재시작 복원"),
            "status": status,
            "intent_id": str(info.get("intent_id", "") or ""),
            "error": info.get("error", ""),
            "is_stop_loss": bool(info.get("is_stop_loss", False)),
            "stop_loss_counted": bool(info.get("stop_loss_counted", False)),
        }
        restored += 1
        if status in LOCKED_STATUSES:
            print(f"[재시작] {code} {info.get('side', 'buy')} 주문이 status={status}로 남아 있습니다 "
                  f"→ 재주문 금지·한도 슬롯 유지(거래소 대사로 접수 여부 확인 필요)")
    if restored:
        print(f"[재시작] 저장된 미체결 주문 {restored}건을 보유 한도 계산에 반영합니다.")


def fetch_unfilled_rows():
    """계좌의 미체결 주문 목록(Output_0 배열). 조회 실패/불가면 None(=알 수 없음)"""
    if not account_access_allowed():
        print("[DRY_RUN] 계좌 미체결 주문 조회 생략")
        return None
    try:
        res = call("/krstock/inquiry/v1/dailyOrderExecution", {
            "orr_dt": datetime.now().strftime("%Y%m%d"),
            "act_no": ACCOUNT_NO,
            "orr_mkt_cd": "00",
            "ost_cns_dit": "2",   # 2.미체결
        })
    except Exception as e:
        print(f"[미체결조회오류] {e}")
        return None
    if not isinstance(res, dict):
        return None
    rows = res.get("Output_0")
    if isinstance(rows, dict):
        rows = [rows]
    if rows is None:
        # 응답 블록은 데이터가 있을 때만 내려온다 → 오류 메시지가 아니면 '조회 0건(미체결 없음)'으로 본다
        rsp_msg = str(res.get("rsp_msg", "") or "")
        if any(w in rsp_msg for w in ("오류", "실패", "거부", "불가", "부족")):
            print(f"[미체결조회] 조회 실패: {rsp_msg}")
            return None
        return []
    return rows


def sync_unfilled_orders_from_account() -> int:
    """재시작 직후 계좌 미체결 주문을 pending_orders에 반영 (한도 초과 방지)"""
    rows = fetch_unfilled_rows()
    if rows is None:
        return 0
    added = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("iem_cd", "") or "").strip()
        if not code or code in pending_orders:
            continue
        sby_nm = str(row.get("sby_dit_cd_nm", "") or "")
        if "매수" in sby_nm:
            side = "buy"
        elif "매도" in sby_nm:
            side = "sell"
        else:
            continue
        try:
            ord_qty = int(float(row.get("orr_qty") or 0))
            cns_qty = int(float(row.get("tot_cns_qty") or 0))
            remain = int(float(row.get("ny_cns_qty") or 0))
        except Exception:
            continue
        if remain <= 0:
            remain = max(0, ord_qty - cns_qty)
        if remain <= 0:
            continue
        pending_orders[code] = {
            "side": side,
            "qty": ord_qty or remain,
            "remaining_qty": remain,
            "filled_qty": cns_qty,
            "ts": time.time(),
            "order_no": str(row.get("itg_orr_no", "") or "").strip(),
            "price_ref": float(row.get("orr_pr") or 0),
            "avg_price": 0.0,
            "before_qty": None,
            "reason": "계좌 미체결 동기화",
            "status": ORDER_STATUS_ACCEPTED,
        }
        added += 1
        print(f"[미체결동기화] {code} {side} {remain}주 미체결 주문 → 보유 한도 계산에 반영")
    return added


def query_order_fill(code: str, order_no: str, ordered_qty: int):
    """주문체결조회로 실제 체결수량·체결가·남은 수량 확인. 확인 불가면 None"""
    if not account_access_allowed():
        return None
    if not order_no:
        # 주문번호가 없으면 하루 전체 체결내역에서 엉뚱한 주문을 집어올 수 있다 → 잔고 대조로 넘긴다
        return None
    try:
        res = call("/krstock/inquiry/v1/dailyOrderExecution", {
            "orr_dt": datetime.now().strftime("%Y%m%d"),
            "act_no": ACCOUNT_NO,
            "itg_orr_no": int(order_no) if str(order_no).strip().isdigit() else order_no,
            "orr_mkt_cd": "00",
            "ost_cns_dit": "0",   # 0.전체(체결+미체결)
        })
    except Exception as e:
        print(f"[체결조회오류] {code} {order_no}: {e}")
        return None
    if not isinstance(res, dict):
        return None
    rows = res.get("Output_0")
    if isinstance(rows, dict):
        rows = [rows]
    if not rows:
        return None
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_no = str(row.get("itg_orr_no", "") or "").strip()
        if order_no and row_no and row_no != str(order_no).strip():
            continue
        row_code = str(row.get("iem_cd", "") or "").strip()
        if code and row_code and row_code != code:
            continue
        try:
            filled = int(float(row.get("tot_cns_qty") or 0))
            avg = float(row.get("cns_avg_uit_pr") or 0)
            row_qty = int(float(row.get("orr_qty") or ordered_qty))
        except Exception:
            continue
        remain_raw = row.get("ny_cns_qty")
        try:
            remain = int(float(remain_raw)) if remain_raw not in (None, "") else max(0, row_qty - filled)
        except Exception:
            remain = max(0, row_qty - filled)
        return {
            "filled_qty": filled,
            "fill_price": avg,
            "remaining_qty": remain,
            "order_qty": row_qty,
            "rejected": str(row.get("orr_rjt_rsn_cd_nm", "") or "").strip(),
            "source": "체결조회",
        }
    return None


def balance_based_fill(code: str, side: str, before_qty):
    """주문체결조회가 안 될 때 잔고 변화로 체결수량 대조"""
    try:
        h = get_holdings()
    except Exception as e:
        print(f"[잔고대조오류] {code}: {e}")
        return None
    now_qty = int(h.get(code, {}).get("qty", 0)) if code in h else 0
    base = int(before_qty) if before_qty is not None else 0
    delta = now_qty - base
    if side == "buy" and delta > 0:
        return {"filled_qty": delta, "fill_price": 0.0, "remaining_qty": None, "source": "잔고대조"}
    if side == "sell" and delta < 0:
        return {"filled_qty": -delta, "fill_price": 0.0, "remaining_qty": None, "source": "잔고대조"}
    return None


def record_learning_outcome(code: str, outcome: int, reason: str = "") -> None:
    """최근 매매 승패(+1/-1)를 누적하고 학습 로그(logs/nh_learning_log.jsonl)에 기록한다."""
    recent_outcomes.append(1 if outcome > 0 else -1)
    if len(recent_outcomes) > 10:
        del recent_outcomes[:-10]
    try:
        log_dir = LOG_DIR
        log_dir.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "code": code,
            "outcome": 1 if outcome > 0 else -1,
            "reason": reason,
            "recent_outcomes": recent_outcomes[-10:],
        }
        with open(log_dir / "nh_learning_log.jsonl", "a", encoding="utf-8") as lf:
            lf.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def get_adaptive_scale() -> tuple[float, str]:
    """최근 성적 기반 자동 적응 비중(2연패 또는 최근 5건 승률 40% 미만 시 50% 방어)."""
    if len(recent_outcomes) >= 2 and recent_outcomes[-1] == -1 and recent_outcomes[-2] == -1:
        return 0.5, "방어50%(2연속손절)"
    if len(recent_outcomes) >= 5:
        win_rate = sum(1 for x in recent_outcomes[-5:] if x > 0) / 5.0
        if win_rate < 0.40:
            return 0.5, f"방어50%(승률{win_rate*100:.0f}%)"
    return 1.0, "정상100%"


def record_fill(code: str, side: str, filled_qty, fill_price, avg_price: float = 0.0, source: str = "") -> int:
    """'실제 체결'된 수량만 보유 수량·실현손익에 반영한다. 체결 0주면 아무것도 바꾸지 않는다."""
    global daily_realized_pnl_krw, daily_manual_realized_pnl_krw, dry_run_cash
    try:
        filled_qty = int(filled_qty)
    except Exception:
        return 0
    if filled_qty <= 0:
        return 0
    fill_price = float(fill_price or 0)
    prev = int(bot_managed_qty.get(code, 0))
    if side == "buy":
        bot_managed_qty[code] = prev + filled_qty
        if DRY_RUN:
            pos = dry_run_positions.get(code, {"qty": 0, "avg_price": 0.0})
            new_qty = int(pos["qty"]) + filled_qty
            new_avg = (
                (float(pos["avg_price"]) * int(pos["qty"]) + fill_price * filled_qty) / new_qty
                if new_qty > 0 else 0.0
            )
            dry_run_positions[code] = {"qty": new_qty, "avg_price": new_avg}
            dry_run_cash = float(dry_run_cash) - fill_price * filled_qty
    else:
        bot_managed_qty[code] = max(0, prev - filled_qty)
        if avg_price > 0 and fill_price > 0:
            realized = (fill_price - avg_price) * filled_qty
            if code in manual_carry_codes:
                # 지시서 3-3: 수동 이관 종목(봇이 사지 않은 기존 보유주)의 손익은 별도 집계해
                # 일일 단타 손실 한도(MAX_DAILY_LOSS_KRW) 판정에서 제외한다.
                daily_manual_realized_pnl_krw += realized
                print(f"[이관손익] {code} 수동 이관 종목 체결 손익 {realized:+,.0f}원 "
                      f"→ 누적 {daily_manual_realized_pnl_krw:+,.0f}원 (봇 손실한도 {MAX_DAILY_LOSS_KRW:,}원 판정 제외)")
                daily_trades.append(f"{datetime.now().strftime('%H:%M:%S')} [이관손익] {code} {side.upper()} "
                                    f"{filled_qty}주 {realized:+,.0f}원 (봇 손실한도 제외)")
            else:
                daily_realized_pnl_krw += realized
        if DRY_RUN:
            pos = dry_run_positions.get(code)
            if pos:
                pos["qty"] = max(0, int(pos["qty"]) - filled_qty)
                if pos["qty"] <= 0:
                    dry_run_positions.pop(code, None)
                dry_run_cash = float(dry_run_cash) + fill_price * filled_qty
    print(f"[체결반영] {code} {side.upper()} {filled_qty}주 @{fill_price:,.0f}원 (근거={source or '확인'}) "
          f"→ 봇관리 {bot_managed_qty.get(code, 0)}주")
    return filled_qty


def record_stop_loss_fill_quality(code: str, info: dict, filled_qty, fill_price) -> None:
    """손절 체결 품질을 logs/nh_slippage_log.jsonl 에 남긴다(지시서 3-2).

    - 요청 시각 = 주문 의도 기록 시각(pending_orders[code]["ts"])
    - 기준가 = 주문 직전 판단 기준가(pending_orders[code]["price_ref"])
    - 체결 확인 시각 = 이 함수가 호출된 시각(주문체결조회에서 실제 체결을 확인한 시점)
    - 슬리피지(%) = (체결가 - 기준가) / 기준가 × 100  (매도이므로 음수가 불리한 체결)
    """
    try:
        req_ts = float(info.get("ts", 0) or 0)
        ref_price = float(info.get("price_ref", 0) or 0)
        fill_price = float(fill_price or 0)
        now_ts = time.time()
        latency = (now_ts - req_ts) if req_ts > 0 else -1.0
        slip_pct = ((fill_price - ref_price) / ref_price) * 100.0 if (ref_price > 0 and fill_price > 0) else 0.0
        entry = {
            "logged_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "code": code,
            "side": info.get("side", "sell"),
            "qty": int(filled_qty),
            "request_ts": datetime.fromtimestamp(req_ts).strftime("%Y-%m-%d %H:%M:%S") if req_ts > 0 else "",
            "request_ref_price": round(ref_price, 2),
            "fill_checked_at": datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d %H:%M:%S"),
            "fill_price": round(fill_price, 2),
            "latency_to_confirm_sec": round(latency, 2),
            "slippage_pct": round(slip_pct, 4),
            "reason": info.get("reason", ""),
            "order_no": info.get("order_no", ""),
        }
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_DIR / "nh_slippage_log.jsonl", "a", encoding="utf-8") as lf:
            lf.write(json.dumps(entry, ensure_ascii=False) + "\n")
        print(f"[손절체결품질] {code} 요청→체결확인 {latency:.1f}초 | 기준 {ref_price:,.0f}원 → 체결 {fill_price:,.0f}원 "
              f"(슬리피지 {slip_pct:+.2f}%) → logs/nh_slippage_log.jsonl")
    except Exception as e:
        print(f"[손절체결품질] 로그 기록 실패({type(e).__name__}: {e}) — 매매 흐름은 계속")


def adopt_open_order_for_uncertain(code: str, info: dict) -> bool:
    """status=uncertain인데 주문번호가 없는 경우, 계좌 미체결 목록에서 같은 종목·방향 주문을 찾아
    주문번호를 채택한다(재시작 후 대사). 찾지 못하면 False - 잠금은 그대로 유지한다."""
    rows = fetch_unfilled_rows()
    if rows is None:
        return False
    want_side = info.get("side", "buy")
    want_qty = float(info.get("qty", 0) or 0)
    candidates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("iem_cd", "") or "").strip() != code:
            continue
        sby_nm = str(row.get("sby_dit_cd_nm", "") or "")
        row_side = "buy" if "매수" in sby_nm else ("sell" if "매도" in sby_nm else "")
        if row_side != want_side:
            continue
        try:
            ord_qty = int(float(row.get("orr_qty") or 0))
        except Exception:
            ord_qty = 0
        if want_qty > 0 and ord_qty > 0 and ord_qty != int(want_qty):
            continue   # 수량이 다르면 다른 주문일 수 있으므로 채택하지 않는다
        orr_hms = str(row.get("orr_hms") or row.get("ord_tmd") or "").strip().replace(":", "")
        sub_ts = float(info.get("submitted_at") or info.get("ts") or 0)
        if len(orr_hms) >= 6 and orr_hms[:6].isdigit() and sub_ts > 0:
            try:
                now_d = datetime.fromtimestamp(sub_ts)
                ord_dt = now_d.replace(hour=int(orr_hms[:2]), minute=int(orr_hms[2:4]), second=int(orr_hms[4:6]))
                if ord_dt.timestamp() < sub_ts - 10.0:
                    continue
            except Exception:
                pass
        candidates.append((row, ord_qty))
    if len(candidates) != 1:
        if len(candidates) >= 2:
            print(f"[불확실주문-오매칭방지] {code} {want_side}: 미체결 후보 {len(candidates)}건 → 잠금 유지")
        return False
    row, ord_qty = candidates[0]
    info["order_no"] = str(row.get("itg_orr_no", "") or "").strip()
    if ord_qty > 0:
        info["qty"] = ord_qty
        info["remaining_qty"] = ord_qty
    info["status"] = ORDER_STATUS_ACCEPTED
    print(f"[불확실주문-해소] {code} {want_side} → 계좌 미체결 단일 후보 주문번호 {info['order_no']} 채택")
    return True
    return False


def confirm_pending_order(code: str, before_qty=None, out: dict = None) -> dict:
    """접수된 주문의 실제 체결을 확인해 반영. 미체결/부분체결은 pending에 남긴다."""
    global daily_realized_pnl_krw
    info = pending_orders.get(code)
    if not info:
        return out or {"accepted": True, "filled_qty": 0, "fill_price": 0.0, "pending_qty": 0, "order_no": ""}
    out = out or {
        "accepted": True,
        "filled_qty": 0,
        "fill_price": 0.0,
        "pending_qty": int(float(info.get("remaining_qty", 0))),
        "order_no": info.get("order_no", ""),
    }
    status = str(info.get("status") or ORDER_STATUS_ACCEPTED)
    order_no = str(info.get("order_no", "") or "")
    # 응답을 받지 못한 주문(uncertain)은 주문번호가 없을 수 있다 → 계좌 미체결 목록과 대사해 채택 시도
    if status in LOCKED_STATUSES and not order_no:
        if adopt_open_order_for_uncertain(code, info):
            status = str(info.get("status") or ORDER_STATUS_ACCEPTED)
            order_no = str(info.get("order_no", "") or "")
            save_state(today_str_now())
    ordered_qty = int(float(info.get("qty", 0) or 0))

    time.sleep(ORDER_FILL_WAIT_SEC)
    q = None
    for _ in range(max(1, ORDER_FILL_RETRIES)):
        q = query_order_fill(code, order_no, ordered_qty)
        if q and (int(q.get("filled_qty", 0)) > 0 or int(q.get("remaining_qty") or 0) == 0):
            break
        time.sleep(ORDER_FILL_RETRY_INTERVAL_SEC)

    if q is None:
        q = balance_based_fill(code, info.get("side", "buy"), before_qty if before_qty is not None else info.get("before_qty"))

    if q is None:
        # 체결을 확인할 수 없으면 보유·손익을 건드리지 않고 예약만 유지한다(한도 계산에는 계속 포함).
        stale = (time.time() - float(info.get("ts", 0) or 0)) > PENDING_STALE_SEC
        # submitting/uncertain(접수 미확인)은 계좌에서 '없음'이 확인돼도 절대 해제하지 않는다
        if stale and status not in LOCKED_STATUSES:
            rows = fetch_unfilled_rows()
            still_open = None
            if rows is not None:
                still_open = any(
                    str(r.get("itg_orr_no", "") or "").strip() == order_no
                    for r in rows if isinstance(r, dict)
                )
            if still_open is False:
                pending_orders.pop(code, None)
                print(f"[미체결정리] {code} {info.get('side')} {ordered_qty}주: 체결 미확인 + 계좌 미체결 목록에도 없음 "
                      f"→ 추적만 종료(보유·손익 갱신 안 함)")
                out["pending_qty"] = 0
                save_state(today_str_now())
                return out
        if status in LOCKED_STATUSES:
            print(f"[불확실주문-잠금유지] {code} {info.get('side')} {ordered_qty}주: 접수 여부 미확인 "
                  f"(status={status}) → 재주문·한도 해제 금지, 계좌 대사로 확인될 때까지 유지")
        print(f"[미체결추적] {code} {info.get('side')} {ordered_qty}주: 체결 미확인 → pending 유지(보유·손익 갱신 안 함)")
        out["pending_qty"] = int(float(info.get("remaining_qty", 0)))
        return out

    already = int(float(info.get("filled_qty", 0) or 0))
    cumulative = int(q.get("filled_qty", 0) or 0)
    filled_now = max(0, cumulative - already)
    fill_price = float(q.get("fill_price") or 0) or float(info.get("price_ref", 0) or 0)
    applied = record_fill(
        code, info.get("side", "buy"), filled_now, fill_price,
        avg_price=float(info.get("avg_price", 0) or 0), source=str(q.get("source", "")),
    )
    if applied > 0 and info.get("side") == "sell" and info.get("is_stop_loss") and not info.get("stop_loss_counted"):
        global daily_stop_losses
        daily_stop_losses += 1
        daily_stop_loss_codes.add(code)
        info["stop_loss_counted"] = True
        record_learning_outcome(code, -1, str(info.get("reason", "손절")))
        print(f"[손절카운트] {code} 손절 체결 확인 → 오늘 손절 {daily_stop_losses}회")
    # 지시서 3-2: 손절 체결 품질(요청→체결 소요시간·기준가 대비 슬리피지) 기록
    if applied > 0 and info.get("is_stop_loss"):
        record_stop_loss_fill_quality(code, info, applied, fill_price)
    info["filled_qty"] = already + applied
    remain = q.get("remaining_qty")
    if remain is None:
        remain = max(0, ordered_qty - int(info["filled_qty"]))
    info["remaining_qty"] = int(remain)
    if int(info["remaining_qty"]) <= 0:
        pending_orders.pop(code, None)
        if applied <= 0:
            print(f"[체결없음] {code} {info.get('side')} 주문이 체결 없이 종료(취소/거부) → 보유·손익 갱신 안 함")
    else:
        tag = "부분체결" if applied > 0 else "미체결"
        print(f"[{tag}] {code} {info.get('side')} 잔량 {info['remaining_qty']}주 미체결 → 계속 추적")
    out.update(
        filled_qty=applied,
        fill_price=fill_price,
        pending_qty=int(info.get("remaining_qty", 0)) if code in pending_orders else 0,
    )
    if applied > 0:
        daily_trades.append(
            f"{datetime.now().strftime('%H:%M:%S')} [체결] {info.get('side','').upper()} {code} "
            f"{applied}주 @{fill_price:,.0f}원"
        )
    # 체결 반영 직후 즉시 저장(fail-closed)
    save_state(today_str_now())
    return out


def reconcile_pending_orders(holdings: dict):
    """남아 있는 미체결 주문의 체결 진행을 주기적으로 재확인"""
    for code in list(pending_orders.keys()):
        info = pending_orders.get(code)
        if not info:
            continue
        before = int(holdings.get(code, {}).get("qty", 0)) if code in holdings else 0
        confirm_pending_order(code, before_qty=before)
        info = pending_orders.get(code)
        if info and (time.time() - float(info.get("ts", 0) or 0)) > PENDING_STALE_SEC:
            print(f"[미체결장기] {code} {info.get('side')} 잔량 {info.get('remaining_qty')}주 "
                  f"- 한도 계산에 계속 포함(추가 매수 차단)")


# =========================================================================
# 일일정산 메일
# =========================================================================
def send_daily_summary(holdings: dict):
    """오후 15:35 이후 하루 1통 일일정산 메일 발송 (DRY_RUN에서는 실제 발송 차단)"""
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

    lines.append("")
    lines.append("3. 수동 이관 종목 손익(봇 일일 손실한도 제외):")
    if daily_manual_realized_pnl_krw:
        lines.append(f"- {daily_manual_realized_pnl_krw:+,.0f}원 (봇 단타 손익 {daily_realized_pnl_krw:+,.0f}원 / 한도 {MAX_DAILY_LOSS_KRW:,}원)")
    else:
        lines.append("- 없음")

    body = "\n".join(lines)
    if DRY_RUN:
        print(f"[DRY_RUN] 일일정산 메일 발송 생략(SMTP 접속 안 함)\n{body}")
        return
    if not (NAVER_EMAIL and NAVER_APP_PW and REPORT_TO_EMAIL):
        print(f"[일일정산-메일미설정]\n{body}")
        return
    try:
        msg = MIMEText(body, _charset="utf-8")
        msg["Subject"] = Header(f"[NH 자동매매 일일정산] {today_str}", "utf-8")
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
    return 905 <= hhmm <= 1530


def is_buy_window() -> bool:
    now = datetime.now()
    if now.weekday() >= 5:
        return False
    hhmm = now.hour * 100 + now.minute
    return 910 <= hhmm <= 1450


def is_eod_close_window() -> bool:
    """장 마감 전(15:14~15:18) 당일 단타 종목 일괄 정리 시간"""
    now = datetime.now()
    if now.weekday() >= 5:
        return False
    hhmm = now.hour * 100 + now.minute
    return 1514 <= hhmm <= 1518


def is_market_panic() -> tuple[bool, str]:
    """코스피/코스닥 중 하나라도 MARKET_PANIC_PCT 이하로 급락 중이면 신규 매수 중단"""
    headers = {"User-Agent": "Mozilla/5.0"}
    for idx in ("KOSPI", "KOSDAQ"):
        try:
            r = requests.get(f"https://m.stock.naver.com/api/index/{idx}/basic", headers=headers, timeout=5)
            d = r.json()
            ratio = float(str(d.get("fluctuationsRatio") or "0").replace(",", ""))
            if ratio <= MARKET_PANIC_PCT:
                return True, f"{idx} {ratio:+.2f}%"
        except Exception:
            continue
    return False, ""


def scan_leading_stocks(limit: int = 50) -> list[dict]:
    """네이버 금융 거래대금 상위 + 상승 상위(코스피+코스닥)에서 후보 스캔 (공개 시세 - DRY_RUN에서도 허용)"""
    candidates = []
    seen_codes = set()
    headers = {"User-Agent": "Mozilla/5.0"}
    urls = [
        f"https://m.stock.naver.com/api/stocks/quantTop/KOSPI?page=1&pageSize={limit}",
        f"https://m.stock.naver.com/api/stocks/quantTop/KOSDAQ?page=1&pageSize={limit}",
        f"https://m.stock.naver.com/api/stocks/up/KOSPI?page=1&pageSize={limit}",
        f"https://m.stock.naver.com/api/stocks/up/KOSDAQ?page=1&pageSize={limit}",
    ]
    for url in urls:
        try:
            r = requests.get(url, headers=headers, timeout=5)
            data = r.json()
            for s in data.get("stocks", []):
                code = str(s.get("itemCode") or "").strip()
                name = str(s.get("stockName") or "").strip()
                if not code or not code.isdigit() or len(code) != 6 or code in seen_codes:
                    continue
                # ETN·스팩·인버스·레버리지·선물·채권 제외 (파생ETF 미등록 계좌 거절 방지)
                if any(kw in name.upper() for kw in ("ETN", "인버스", "레버리지", "스팩", "선물", "채권")):
                    continue
                price = int(str(s.get("closePrice", "0")).replace(",", "") or 0)
                chg = float(s.get("fluctuationsRatio", 0) or 0)
                tval = int(str(s.get("accumulatedTradingValue", "0")).replace(",", "") or 0)
                if not code or price < MIN_PRICE:
                    continue
                if tval < MIN_TRADING_VALUE_MILLION:
                    continue
                if MIN_CHANGE_PCT <= chg <= MAX_CHANGE_PCT:
                    track = "leader"
                elif -7.0 <= chg <= -2.0 and "quantTop" in url:
                    track = "rebound"
                else:
                    continue
                seen_codes.add(code)
                candidates.append({"code": code, "name": name, "price": price, "chg": chg, "tval": tval, "track": track})
        except Exception:
            continue
    # 거래대금이 많이 실린 주도주 순으로 1차 정렬
    candidates.sort(key=lambda x: x.get("tval", 0), reverse=True)
    return candidates


def check_5d_trend_and_surge(code: str, cur_price: int, today_vol: int = 0) -> tuple[bool, float]:
    """네이버 금융 최근 6일 일봉으로 5일선 위 상승추세 여부와 전일 대비 거래량 급증비율 확인."""
    try:
        r = requests.get(
            f"https://m.stock.naver.com/api/stock/{code}/price?pageSize=6&page=1",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=5,
        )
        if r.status_code != 200:
            return True, 1.0
        rows = r.json()
        if not isinstance(rows, list) or len(rows) < 5:
            return True, 1.0
        closes = [int(str(x.get("closePrice") or "0").replace(",", "") or 0) for x in rows[:5]]
        closes = [c for c in closes if c > 0]
        if len(closes) < 5:
            return True, 1.0
        ma5 = sum(closes) / 5.0
        if cur_price < ma5 * 0.995:
            return False, 0.0
        prev_vols = [int(str(x.get("accumulatedTradingVolume") or "0").replace(",", "") or 0) for x in rows[1:6]]
        prev_vols = [v for v in prev_vols if v > 0]
        avg_vol = (sum(prev_vols) / len(prev_vols)) if prev_vols else 0
        surge = (today_vol / avg_vol) if (today_vol > 0 and avg_vol > 0) else 1.0
        return True, surge
    except Exception:
        return True, 1.0


def get_nh_quote_full(code: str) -> tuple[int, int, int, int, int]:
    """NH API로 현재가, 고가, 저가, 시가, 누적거래량 조회."""
    if USE_MOCK:
        cur, high = get_nh_quote(code)
        return cur, high, 0, 0, 0
    res = call("/krstock/quote/v1/currentPrice", {"iem_cd": code, "market_cd": "KRX"})
    o0 = res.get("Output_0") if isinstance(res, dict) else None
    if not isinstance(o0, dict):
        return 0, 0, 0, 0, 0
    cur = int(float(o0.get("stck_prpr") or o0.get("main_cls_prpr") or o0.get("cur_prc") or 0))
    high = int(float(o0.get("stck_hgpr") or o0.get("hgpr") or cur))
    low = int(float(o0.get("stck_lwpr") or o0.get("lwpr") or 0))
    open_p = int(float(o0.get("stck_oprc") or o0.get("oprc") or 0))
    vol = int(float(o0.get("acml_vol") or o0.get("acc_trdvol") or 0))
    return cur, high, low, open_p, vol


def get_nh_quote(code: str) -> tuple[int, int]:
    """NH API로 현재가, 당일 고가 조회 (모의서버 USE_MOCK=True 시 네이버 실시간 시세 폴백)"""
    if USE_MOCK:
        r = requests.get(
            f"https://m.stock.naver.com/api/stock/{code}/basic",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        r.raise_for_status()
        d = r.json()
        cur = int(str(d.get("closePrice") or "0").replace(",", "") or 0)
        high = int(str(d.get("highPrice") or cur).replace(",", "") or cur)
        return cur, high
    res = call("/krstock/quote/v1/currentPrice", {"iem_cd": code, "market_cd": "KRX"})
    o0 = res.get("Output_0") if isinstance(res, dict) else None
    if not isinstance(o0, dict):
        return 0, 0
    cur = int(float(o0.get("stck_prpr") or o0.get("main_cls_prpr") or o0.get("cur_prc") or 0))
    high = int(float(o0.get("stck_hgpr") or o0.get("hgpr") or cur))
    return cur, high


def get_nh_quote_with_open(code: str) -> tuple[int, int, int]:
    """NH API로 현재가, 당일 고가, 당일 시가 조회 (모의서버 시 현재가=시가 폴백)"""
    if USE_MOCK:
        cur, high = get_nh_quote(code)
        return cur, high, 0
    res = call("/krstock/quote/v1/currentPrice", {"iem_cd": code, "market_cd": "KRX"})
    o0 = res.get("Output_0") if isinstance(res, dict) else None
    if not isinstance(o0, dict):
        return 0, 0, 0
    cur = int(float(o0.get("stck_prpr") or o0.get("main_cls_prpr") or o0.get("cur_prc") or 0))
    high = int(float(o0.get("stck_hgpr") or o0.get("hgpr") or cur))
    open_p = int(float(o0.get("stck_oprc") or o0.get("oprc") or 0))
    return cur, high, open_p


def get_holdings_and_cash() -> tuple[dict, int]:
    """NH 공식 SDK 잔고 + 예수금 조회 (DRY_RUN에서는 모의 잔고 사용 - 계좌 접근 차단)"""
    if not account_access_allowed():
        pos = {c: {"qty": int(p["qty"]), "avg_price": float(p["avg_price"])}
               for c, p in dry_run_positions.items() if int(p["qty"]) > 0}
        print(f"[DRY_RUN] 모의 잔고 사용(현금 {int(dry_run_cash):,}원, 보유 {len(pos)}종목) - 계좌 조회 안 함")
        return pos, int(dry_run_cash)

    all_items = []
    o0 = {}
    cts = None
    cts_flag = None
    for _page in range(20):
        params = {
            "act_no": ACCOUNT_NO,
            "bnc_bse_cd": "5",
            "ltg_aot_dit_cd": "9",
            "aet_bse": "2",
            "qut_dit_cd": "UNT",
            "aly_qut_cd": "1",
        }
        meta = None
        try:
            res_tuple = call("/krstock/inquiry/v1/balance", params, cts=cts, cts_flag=cts_flag, want_meta=True)
            if isinstance(res_tuple, tuple) and len(res_tuple) >= 2:
                res, meta = res_tuple[0], res_tuple[1]
            else:
                res = res_tuple
        except TypeError:
            res = call("/krstock/inquiry/v1/balance", params)
        ok, msg = is_response_ok(res, "Output_0")
        if _page == 0 and not ok and not res.get("Output_1"):
            raise RuntimeError(f"잔고 조회 오류: {msg}")
        if _page == 0:
            o0 = res.get("Output_0") or {}
            if isinstance(o0, list):
                o0 = o0[0] if o0 else {}
        page_items = res.get("Output_1") or []
        if isinstance(page_items, dict):
            page_items = [page_items]
        all_items.extend(page_items)
        cts = getattr(meta, "cts", None) if meta is not None else None
        cts_flag = getattr(meta, "cts_flag", None) if meta is not None else None
        if not cts or str(cts_flag) != "Y":
            break
    cash = int(float(o0.get("orr_pbl_amt2") or o0.get("orr_pbl_amt1") or o0.get("drn_pbl_amt") or o0.get("ord_psbl_cash") or o0.get("dca") or o0.get("dnca_tot_amt") or 0))
    holdings = {}
    for item in all_items:
        code = (item.get("iem_cd") or item.get("pdno") or "").strip()
        qty = int(float(item.get("rsdl_qty") or item.get("itg_bnc_qty") or item.get("hldg_qty") or item.get("bnc_qty") or 0))
        avg = float(item.get("phs_pr") or item.get("pchs_avg_pric") or item.get("avg_pchs_pr") or 0)
        if code and qty > 0:
            holdings[code] = {"qty": qty, "avg_price": avg}
    return holdings, cash


def get_holdings() -> dict:
    holdings, _ = get_holdings_and_cash()
    return holdings


def place_order(side: str, code: str, qty: int, price: int = 0, reason: str = "",
                ref_price: float = 0, avg_price: float = 0.0, before_qty=None) -> dict:
    """주문을 보내고 '실제 체결'까지만 확인해서 반환한다.
    접수(응답)만으로는 보유 수량·평균단가·실현손익을 절대 갱신하지 않는다.
    반환: {"accepted", "filled_qty", "fill_price", "pending_qty", "order_no"}
    """
    out = {"accepted": False, "filled_qty": 0, "fill_price": 0.0, "pending_qty": 0, "order_no": ""}
    try:
        qty = int(qty)
    except Exception:
        return out
    if qty <= 0:
        return out
    is_urgent_sell = (side == "sell") and ("손절" in reason or "장마감" in reason)
    if (is_sell_order_pending(code) if is_urgent_sell else is_order_pending(code)):
        print(f"[중복방지] {code} 주문 진행/쿨다운 중({ORDER_COOLDOWN_SEC}초)")
        return out

    tag = "[DRY_RUN]" if DRY_RUN else ("[모의]" if USE_MOCK else "[실주문]")
    now_str = datetime.now().strftime("%H:%M:%S")
    price_str = "시장가" if price == 0 else f"{price:,}원"

    if DRY_RUN:
        fill_price = float(price or ref_price or 0)
        print(f"[DRY_RUN] {side.upper()} {code} | {qty}주 | {price_str} | 가상체결 {fill_price:,.0f}원 "
              f"(실제 주문·계좌접근 없음)")
        applied = record_fill(code, side, qty, fill_price, avg_price=avg_price, source="DRY_RUN 가상체결")
        out.update(accepted=True, filled_qty=applied, fill_price=fill_price, pending_qty=0,
                   order_no=f"DRY-{int(time.time())}")
        daily_trades.append(f"{now_str} {tag} {side.upper()} {code} {qty}주 ({price_str}) {reason}".strip())
        last_order_ts[code] = time.time()
        return out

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

    # ---------- ① 주문 의도 선기록 + 즉시 저장 (API 호출 직전) ----------
    # 여기서 저장이 실패하면 StateSaveError가 전파되어 주문은 전송되지 않는다(fail-closed).
    intent_id = f"SUB-{side.upper()}-{code}-{int(time.time() * 1000)}"
    pending_orders[code] = {
        "side": side,
        "qty": qty,
        "remaining_qty": qty,
        "filled_qty": 0,
        "ts": time.time(),
        "order_no": "",
        "price_ref": float(price or ref_price or 0),
        "avg_price": float(avg_price or 0),
        "before_qty": before_qty,
        "reason": reason,
        "status": ORDER_STATUS_SUBMITTING,
        "intent_id": intent_id,
        "is_stop_loss": (side == "sell" and "손절" in reason),
        "stop_loss_counted": False,
    }
    last_order_ts[code] = time.time()
    save_state(today_str_now())
    print(f"[주문의도기록] {code} {side.upper()} {qty}주 status=submitting 저장 완료(intent={intent_id})")

    try:
        res = call(endpoint, payload)
    except Exception as e:  # 타임아웃·네트워크 오류·응답 유실
        info = pending_orders.get(code)
        if not info:
            info = pending_orders[code] = {
                "side": side, "qty": qty, "remaining_qty": qty, "filled_qty": 0,
                "ts": time.time(), "order_no": "", "price_ref": float(price or ref_price or 0),
                "avg_price": float(avg_price or 0), "before_qty": before_qty, "reason": reason,
                "intent_id": intent_id,
            }
        info["status"] = ORDER_STATUS_UNCERTAIN
        info["error"] = f"{type(e).__name__}: {e}"
        info["uncertain_ts"] = time.time()
        print(f"[주문불확실] {side.upper()} {code} {qty}주: 주문 응답 없음({type(e).__name__}: {e})")
        print(f"[주문불확실] {code} 잠금 유지(status=uncertain) - 거래소 미체결/체결/잔고 대사로 "
              f"접수 여부가 확인될 때까지 재주문·한도 슬롯 해제 금지")
        save_state(today_str_now())
        out.update(accepted=False, uncertain=True, pending_qty=qty, error=str(e))
        return out

    try:
        rsp_cd, rsp_msg = status_of(res)
        o0 = res.get("Output_0") if isinstance(res, dict) else None
        msg_str = str(rsp_msg or "")
    except Exception as e:   # 응답 본문 해석 불가 = 접수 여부 불명
        rsp_cd, o0, msg_str = "", None, f"응답 해석 실패({type(e).__name__}: {e})"
    bad_words = ("오류", "실패", "거부", "불가", "부족")
    print(f"[주문응답] {side.upper()} {code} {qty}주 -> [{rsp_cd}] {msg_str} | {o0}")
    has_output = bool(o0)
    cd_str = str(rsp_cd or "").strip()
    explicit_reject = (not has_output) and (
        (bool(cd_str) and cd_str not in ("00000", "0", "200"))
        or any(w in msg_str for w in bad_words)
    )
    if explicit_reject:
        # 명시적 거절(실패 응답코드/메시지)일 때만 잠금 해제
        print(f"[주문거절] {code} 주문 거부/실패: [{rsp_cd}] {msg_str} → 잠금 해제(pending 제거)")
        pending_orders.pop(code, None)
        save_state(today_str_now())
        return out
    if not has_output:
        # 성공 코드인데 주문번호 블록이 없거나 응답을 해석할 수 없음 → 접수 여부 불명이므로 잠금 유지
        info = pending_orders.get(code) or {"side": side, "qty": qty, "remaining_qty": qty,
                                          "filled_qty": 0, "ts": time.time(), "order_no": "",
                                          "price_ref": float(price or ref_price or 0),
                                          "avg_price": float(avg_price or 0),
                                          "before_qty": before_qty, "reason": reason,
                                          "intent_id": intent_id}
        info["status"] = ORDER_STATUS_UNCERTAIN
        info["error"] = f"응답 불명: [{rsp_cd}] {msg_str}"
        info["uncertain_ts"] = time.time()
        pending_orders[code] = info
        print(f"[주문불확실] {code} 응답은 받았으나 주문번호를 확인할 수 없음([{rsp_cd}] {msg_str}) "
              f"→ 잠금 유지, 계좌 대사로 확인")
        save_state(today_str_now())
        out.update(accepted=False, uncertain=True, pending_qty=qty, error=msg_str)
        return out

    order_no = ""
    if isinstance(o0, dict):
        order_no = str(o0.get("mkt_orr_no") or o0.get("itg_orr_no") or "").strip()
    # 접수 = '예약'으로만 기록 (체결 전에는 보유·손익을 갱신하지 않는다)
    info = pending_orders.get(code) or {
        "side": side, "qty": qty, "remaining_qty": qty, "filled_qty": 0,
        "ts": time.time(), "price_ref": float(price or ref_price or 0),
        "avg_price": float(avg_price or 0), "before_qty": before_qty, "reason": reason,
        "intent_id": intent_id,
    }
    info.update(status=ORDER_STATUS_ACCEPTED, order_no=order_no, response_cd=str(rsp_cd))
    info.pop("error", None)
    pending_orders[code] = info
    # ---------- ② 주문 응답 수신 직후 즉시 저장 ----------
    save_state(today_str_now())
    daily_trades.append(f"{now_str} {tag} {side.upper()} {code} {qty}주 ({price_str}) 접수 {reason}".strip())
    out.update(accepted=True, order_no=order_no, pending_qty=qty)
    # ---------- ③ 체결 반영 직후 저장은 confirm_pending_order 내부에서 수행 ----------
    return confirm_pending_order(code, before_qty=before_qty, out=out)


# =========================================================================
# 매도 감시 / 신규 매수
# =========================================================================
consecutive_price_failures = 0


def _resolve_trail_floor(st: dict) -> float:
    """트레일링 청산 바닥을 계산하고 trailing_state[code]["trail_floor"]에 영구 저장한다.

    - +6% 이상 고점이면 -2.5% 여유를 쓰되 바닥이 +4.5% 아래로 내려가지 않는다.
    - 저장된 바닥보다 낮아지지 않게 max()로 누적해, 재시작(상태 파일 복원) 후에도
      청산 기준이 뒤로 후퇴하지 않게 보장한다.
    - 고점이 +6% 미만이면 -999(비활성) 센티넬을 쓰고, 유효한 바닥이 이미 저장돼 있으면 그 값을 유지한다.
    """
    peak = float(st.get("peak_pnl", 0.0) or 0.0)
    drop_limit = TRAILING_DROP_WIDE_PCT if peak >= 6.0 else TRAILING_DROP_PCT
    calc_floor = max(peak - drop_limit, 4.5 if peak >= 6.0 else -999.0)
    stored = st.get("trail_floor")
    try:
        stored_val = float(stored) if stored is not None else None
    except Exception:
        stored_val = None
    if calc_floor > -900.0:
        trail_floor = max(calc_floor, stored_val) if (stored_val is not None and stored_val > -900.0) else calc_floor
        st["trail_floor"] = trail_floor
    else:
        trail_floor = stored_val if (stored_val is not None and stored_val > -900.0) else calc_floor
    return trail_floor


def monitor_positions(managed_holdings: dict):
    """봇이 실제로 산 수량만 분할 익절 / 트레일링 스탑 / 손절 감시"""
    global daily_stop_losses, consecutive_price_failures
    for code, pos in list(managed_holdings.items()):
        if is_sell_order_pending(code):
            continue
        cur, _ = get_nh_quote(code)
        if cur <= 0:
            consecutive_price_failures += 1
            if consecutive_price_failures >= 3:
                print(f"[시세경고] {code} 시세 조회 연속 {consecutive_price_failures}회 실패 → 신규 매수 일시 중단")
            continue
        consecutive_price_failures = 0
        qty = int(pos["qty"])
        if qty <= 0:
            continue
        pnl = ((cur - pos["avg_price"]) / pos["avg_price"]) * 100 if pos["avg_price"] > 0 else 0.0
        st = trailing_state.setdefault(code, {"half_sold": False, "trailing_active": False, "peak_pnl": pnl})
        if pnl > st["peak_pnl"]:
            st["peak_pnl"] = pnl

        print(f"[보유] {code} {qty}주 | 평단 {pos['avg_price']:,.0f} | 현재 {cur:,} "
              f"({pnl:+.2f}%, 고점 {st['peak_pnl']:+.2f}%)")

        def _sell(sell_qty: int, why: str) -> dict:
            return place_order("sell", code, sell_qty, price=0, reason=why,
                               ref_price=cur, avg_price=pos["avg_price"], before_qty=pos["qty"])

        # 장 마감 전(15:14~15:18) 당일 단타 전량 정리 (오버나이트 갭 리스크 차단)
        if is_eod_close_window():
            print(f"🔔 {code} 장 마감 전 당일 단타 전량 정리 ({pnl:+.2f}%) -> {qty}주 전량 매도")
            _sell(qty, f"장마감전량정리 {pnl:+.2f}%")
            continue

        # 손절
        if pnl <= STOP_LOSS_PCT:
            print(f"🛑 {code} 손절({STOP_LOSS_PCT}%) 이탈 -> {qty}주 전량 매도")
            _sell(qty, f"손절 {pnl:+.2f}%")
            continue

        # 최종 목표 익절 (+10%)
        if pnl >= FINAL_TAKE_PROFIT_PCT:
            print(f"🚀 {code} 최종 목표({FINAL_TAKE_PROFIT_PCT}%) 도달 -> {qty}주 전량 매도")
            _sell(qty, f"목표익절 {pnl:+.2f}%")
            continue

        # 1차 익절 (+4.5%)
        if not st["trailing_active"] and pnl >= FIRST_TAKE_PROFIT_PCT:
            if qty >= 2:
                sell_qty = max(1, qty // 2)
                print(f"🎯 {code} 1차 익절({FIRST_TAKE_PROFIT_PCT}%) -> {sell_qty}주 절반 매도")
                res = _sell(sell_qty, f"1차익절 {pnl:+.2f}%")
                if res["filled_qty"] > 0:
                    st["half_sold"] = True
                    record_learning_outcome(code, 1, "1차익절확정")
                    st["trailing_active"] = True
            else:
                print(f"🎯 {code} +4.5% 도달 (1주 보유라 절반매도 생략, 트레일링 추적 시작)")
                st["trailing_active"] = True
            continue

        # 동적 트레일링 스탑 (+6% 이상 시 최소 +4.5% 수익 바닥 보장)
        trail_floor = _resolve_trail_floor(st)
        if st["trailing_active"] and pnl <= trail_floor:
            print(f"📉 {code} 트레일링 스탑 발동 (고점 {st['peak_pnl']:+.2f}% → {pnl:+.2f}%, 하한 {trail_floor:+.2f}%) -> {qty}주 전량 매도")
            _sell(qty, f"트레일링 {pnl:+.2f}%")


_prev_scan_prices: dict[str, tuple[int, float]] = {}
BOUNCE_MAX_AGE_SEC = 180
_MINUTE_BAR_CACHE: dict[str, tuple[float, bool]] = {}
MINUTE_BAR_CACHE_SEC = 55   # 1분봉 조회 캐시(종목당) — 스캔 순회에서 반복 호출 비용 제한


def _minute_bar_bounce_confirmed(code: str) -> bool:
    """직전 1분봉 확인(지시서 3-1 보조 경로): 마지막 완성 1분봉이 양봉이고,
    직전 봉 고가를 회복했으며, 거래량이 직전 4개 봉 평균 이상일 때만 True.

    조회 실패·데이터 부족은 False(보수적). 즉 '가격 유지'만으로는 절대 진입하지 않는다.
    """
    now_ts = time.time()
    cached = _MINUTE_BAR_CACHE.get(code)
    if cached and (now_ts - cached[0]) < MINUTE_BAR_CACHE_SEC:
        return cached[1]
    result = False
    try:
        getter = getattr(requests, "get", None)
        if getter is None:
            raise RuntimeError("requests.get 없음")
        r = getter(f"https://api.stock.naver.com/chart/domestic/item/{code}/minute",
                   headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
        rows = r.json()
        if not isinstance(rows, list):
            raise RuntimeError("응답 형식 오류")
        bars = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                bars.append({
                    "t": str(row.get("localDateTime") or ""),
                    "open": float(row.get("openPrice") or 0),
                    "high": float(row.get("highPrice") or 0),
                    "close": float(row.get("currentPrice") or 0),
                    "vol": float(row.get("accumulatedTradingVolume") or 0),
                })
            except Exception:
                continue
        closed = bars[:-1]   # 마지막 항목은 형성 중인 봉 → 완성봉만 사용
        if len(closed) < 5:
            result = False
        else:
            last, prev = closed[-1], closed[-2]
            rise_1m = last["close"] > last["open"]                 # 1분봉 양봉
            high_hold = prev["high"] > 0 and last["close"] >= prev["high"]   # 직전 1분봉 고가 회복
            vols = [b["vol"] for b in closed[-5:-1] if b["vol"] > 0]
            avg_vol = sum(vols) / len(vols) if vols else 0.0
            vol_ok = last["vol"] > 0 and (avg_vol <= 0 or last["vol"] >= avg_vol)
            result = bool(rise_1m and high_hold and vol_ok)
    except Exception as e:
        print(f"[반등확인] {code} 1분봉 조회 실패({type(e).__name__}: {e}) → 가격 유지만으로는 진입 안 함")
        result = False
    _MINUTE_BAR_CACHE[code] = (now_ts, result)
    return result


def is_bounce_confirmed(code: str, cur: int) -> bool:
    """직전 신선한 관측(180초 이내) 대비 '실제 가격 상승'이 확인됐는지 판단한다(지시서 3-1).

    - `cur > prev` (엄격한 상승) → 통과
    - `cur == prev` (가격 유지) → 직전 1분봉 양봉 + 직전 봉 고가 회복 + 거래량 동반일 때만 통과
    - `cur < prev` (하락) → 불통과
    - 관측이 180초보다 오래됐거나 첫 관측이면 불통과(신선도 유지)
    """
    now_ts = time.time()
    prev = _prev_scan_prices.get(code)
    _prev_scan_prices[code] = (cur, now_ts)
    if prev is None:
        return False
    prev_p, prev_ts = prev
    if (now_ts - prev_ts) > BOUNCE_MAX_AGE_SEC:
        return False
    if cur > prev_p:
        return True
    if cur == prev_p:
        return _minute_bar_bounce_confirmed(code)
    return False


def scan_and_buy(managed_holdings: dict, all_holdings: dict, available_cash: int, candidates=None) -> int:
    """신규 주도주 눌림목 스캔 및 매수.
    매수 주문을 넣은 직후마다 '보유 + 미체결 매수 예약'을 다시 계산해 MAX_HOLDINGS를 넘지 않는다.
    """
    global daily_buys
    if consecutive_price_failures >= 3:
        print(f"[매수중단] 시세 조회 연속 {consecutive_price_failures}회 실패 상태 → 신규 매수 스킵")
        return 0
    if not (
        is_buy_window()
        and daily_buys < MAX_DAILY_BUYS
        and daily_stop_losses < MAX_DAILY_STOP_LOSSES
        and daily_realized_pnl_krw > MAX_DAILY_LOSS_KRW
    ):
        return 0
    if count_open_positions(managed_holdings) >= MAX_HOLDINGS:
        return 0
    if candidates is None:
        panic, panic_msg = is_market_panic()
        if panic:
            print(f"[급락방어] 지수 급락({panic_msg} <= {MARKET_PANIC_PCT}%) → 신규 매수 중단")
            return 0
        candidates = scan_leading_stocks(limit=50)

    bought = 0
    for c in candidates:
        # 후보를 볼 때마다 한도를 다시 센다(직전 매수/미체결 예약 포함) → 순회 중 초과 불가
        if count_open_positions(managed_holdings) >= MAX_HOLDINGS:
            print(f"[한도] 최대 보유 {MAX_HOLDINGS}종목 도달(보유+미체결 예약) → 후보 순회 중단")
            break
        if daily_buys >= MAX_DAILY_BUYS:
            print(f"[한도] 하루 최대 매수 {MAX_DAILY_BUYS}회 도달 → 후보 순회 중단")
            break
        code = c["code"]
        if code in all_holdings or code in ignored_codes or code in bot_managed_qty or code in daily_stop_loss_codes or is_order_pending(code):
            continue
        t0 = time.monotonic()
        cur, high, low_p, open_p, acml_vol = get_nh_quote_full(code)
        if time.monotonic() - t0 > MAX_DATA_DELAY_SEC:
            continue
        if cur <= 0 or high <= 0 or cur > high:
            continue
        track = c.get("track", "leader")
        if track == "rebound":
            if low_p <= 0 or ((cur - low_p) / low_p) * 100.0 < 1.0:
                _prev_scan_prices[code] = (cur, time.time())
                continue
            _, surge_ratio = check_5d_trend_and_surge(code, cur, acml_vol)
            if surge_ratio < 0.8:
                continue  # 거래량 동반 없는 약한 반등 제외
            if not is_bounce_confirmed(code, cur):
                continue
            budget = min(int(MAX_BUDGET_PER_STOCK * 0.5), max(0, available_cash - MIN_CASH_RESERVE_KRW))
            tag_desc = f"저점대비 +{((cur - low_p) / low_p) * 100:.2f}% 반등·50%"
            reason_tag = "하락반등"
        else:
            if open_p > 0 and cur <= open_p:
                continue  # 당일 시가 아래로 밀린 종목(음봉 전환) 제외
            if open_p > 0 and low_p > 0 and low_p < open_p * 0.985:
                continue  # 장중 시가 대비 -1.5% 넘게 깊게 깨진 종목 제외
            ok_trend, surge_ratio = check_5d_trend_and_surge(code, cur, acml_vol)
            if not ok_trend:
                continue  # 5일선 아래 하락 추세 제외
            from_high_pct = ((cur - high) / high) * 100
            if not (PULLBACK_MIN_PCT <= from_high_pct <= PULLBACK_MAX_PCT):
                _prev_scan_prices[code] = (cur, time.time())
                continue
            if not is_bounce_confirmed(code, cur):
                continue
            # 예수금(DRY_RUN에서는 모의 예수금)을 넘지 않게 매수 금액 계산
            budget = min(MAX_BUDGET_PER_STOCK, max(0, available_cash - MIN_CASH_RESERVE_KRW))
            tag_desc = f"고점대비 {from_high_pct:.2f}% 눌림"
            reason_tag = f"눌림 {from_high_pct:.2f}%"
        adaptive_scale, adaptive_label = get_adaptive_scale()
        budget = int(budget * adaptive_scale)
        tag_desc = f"{tag_desc} · {adaptive_label}"
        qty = int(budget // cur)
        if qty < 1:
            continue
        print(f"⚡ [스캔포착] {c['name']}({code}) {tag_desc} -> {qty}주 매수")
        res = place_order("buy", code, qty, price=cur, reason=reason_tag, ref_price=cur)
        if res["accepted"] or res.get("uncertain"):
            daily_buys += 1
            bought += 1
            spent = res["filled_qty"] * (res["fill_price"] or cur)
            if spent <= 0:
                spent = qty * cur   # 미체결·불확실 예약분도 예수금에서 빼 둔다
            available_cash = max(0, available_cash - int(spent))
            if count_open_positions(managed_holdings) >= MAX_HOLDINGS:
                print(f"[한도] 매수 접수 후 보유+미체결 예약이 {MAX_HOLDINGS}종목 도달 → 즉시 중단")
                break
    return bought


def run_bot():
    global summary_sent_today, ignored_codes, bot_managed_qty, trailing_state, daily_trades
    global daily_buys, daily_stop_losses, daily_stop_loss_codes, daily_realized_pnl_krw, dry_run_positions, dry_run_cash
    global daily_manual_realized_pnl_krw, manual_carry_codes
    if not ACCOUNT_NO and account_access_allowed():
        print("[중단] .env 파일에 NH_ACCOUNT_NO가 비어 있습니다.")
        return
    if not ACCOUNT_NO:
        print("[DRY_RUN] NH_ACCOUNT_NO 없이 모의 모드로 실행합니다(계좌 접근 없음).")

    if not verify_account_type():
        return

    today_str = datetime.now().strftime("%Y-%m-%d")
    saved = load_state()
    mode_matches = saved.get("mode_tag") == current_mode_tag()
    same_day = saved.get("last_day") == today_str and mode_matches
    if same_day:
        daily_buys = int(saved.get("daily_buys", 0))
        daily_stop_losses = int(saved.get("daily_stop_losses", 0))
        daily_stop_loss_codes = set(saved.get("daily_stop_loss_codes", []))
        daily_realized_pnl_krw = float(saved.get("daily_realized_pnl_krw", saved.get("daily_realized_loss_krw", 0.0)))
        daily_manual_realized_pnl_krw = float(saved.get("daily_manual_realized_pnl_krw", 0.0) or 0.0)
        summary_sent_today = bool(saved.get("summary_sent_today", False))
        daily_trades = list(saved.get("daily_trades", []))
        recent_outcomes.clear()
        for x in list(saved.get("recent_outcomes", []))[-10:]:
            try:
                recent_outcomes.append(1 if int(x) > 0 else -1)
            except Exception:
                pass
    else:
        daily_buys = 0
        daily_stop_losses = 0
        daily_stop_loss_codes = set()
        daily_realized_pnl_krw = 0.0
        daily_manual_realized_pnl_krw = 0.0
        summary_sent_today = False
        daily_trades = []

    ignored_codes = set(saved.get("ignored_codes", []))
    manual_carry_codes = set(saved.get("manual_carry_codes", [])) if mode_matches else set()
    if mode_matches:
        bot_managed_qty = {k: int(v) for k, v in dict(saved.get("bot_managed_qty", {})).items() if int(v) > 0}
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
            k: {"qty": int(float(v.get("qty", 0))), "avg_price": float(v.get("avg_price", 0))}
            for k, v in dict(saved.get("dry_run_positions", {})).items()
            if isinstance(v, dict) and float(v.get("qty", 0)) > 0
        } if mode_matches else {}
        dry_run_cash = float(saved.get("dry_run_cash", DRY_RUN_START_CASH)) if mode_matches else float(DRY_RUN_START_CASH)
    last_day = datetime.now().date()

    print(f"=== NH 자동 스캐너+트레일링 봇 시작 (DRY_RUN={DRY_RUN}, MOCK={USE_MOCK}) ===")

    try:
        initial = get_holdings()
        if account_access_allowed():
            newly_ignored = set(initial.keys()) - set(bot_managed_qty.keys())
            ignored_codes.update(newly_ignored)
            # 지시서 3-3: 봇이 사지 않은 기존 보유주(예: 214450)를 '수동 이관'으로 구분해 상태·로그에 남긴다.
            # 기존 단타 로직은 건드리지 않고(bot_managed_qty에 없으므로 감시·매도 대상 아님) 손익 집계만 분리한다.
            for code in sorted(newly_ignored - manual_carry_codes):
                manual_carry_codes.add(code)
                held = initial.get(code, {}) or {}
                print(f"[이관구분] {code} 기존 보유주 수동 이관 — {held.get('qty', '?')}주 "
                      f"(평단 {float(held.get('avg_price', 0) or 0):,.0f}원) | 봇 매매 제외·일일 손실한도 집계 분리")
            if ignored_codes:
                print(f"[보호] 기존 보유 종목은 매매 제외됨: {', '.join(sorted(ignored_codes))}")
            print(f"[손실한도] 일일 단타 손실 한도 {MAX_DAILY_LOSS_KRW:,}원 유지(과도한 중단 없음) · "
                  f"수동 이관 종목 손익은 별도 집계로 제외(현재 이관 {len(manual_carry_codes)}종목)")
            synced = sync_unfilled_orders_from_account()
            if synced:
                print(f"[재시작] 계좌 미체결 주문 {synced}건 반영 → 보유 한도 {MAX_HOLDINGS}종목 계산에 포함")
        save_state(today_str)
    except StateSaveError as e:
        print(f"[안전정지] 초기 상태 저장 실패로 봇을 종료합니다(주문 없음): {e}")
        return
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
                daily_stop_loss_codes.clear()
                daily_realized_pnl_krw = 0.0
                daily_manual_realized_pnl_krw = 0.0
                daily_trades.clear()
                summary_sent_today = False
                last_day = today
                save_state(today_str)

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
                    save_state(today_str)
                print(f"[{now.strftime('%H:%M:%S')}] 장 운영시간 외 대기 중")
                time.sleep(CHECK_INTERVAL_SEC)
                continue

            holdings, available_cash = get_holdings_and_cash()
            reconcile_pending_orders(holdings)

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
                if c not in holdings and not is_order_pending(c):
                    del bot_managed_qty[c]

            # 1. 봇이 실제 체결로 보유한 수량만 분할 익절 / 트레일링 스탑 / 손절 감시
            monitor_positions(managed_holdings)

            # 2. 신규 주도주 눌림목 스캔 및 매수 (횟수·손절횟수·일일손실액 서킷브레이커 + 예수금 + 보유 한도)
            scan_and_buy(managed_holdings, holdings, available_cash)

            save_state(today_str)
            consecutive_errors = 0

        except StateSaveError as e:
            # fail-closed: 저장이 안 되면 이번 순회·이후 신규 매수를 즉시 중단하고 봇을 정지한다.
            print(f"[안전정지] 상태 저장 실패로 자동매매를 중단합니다: {e}")
            print("[안전정지] 디스크·권한·경로를 확인한 뒤 재시작하세요. 재시작 시 pending_orders로 계좌와 대사합니다.")
            return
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
