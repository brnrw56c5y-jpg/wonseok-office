"""NH투자증권 NXT 장외(프리마켓·애프터마켓) 단타 — **독립 실험 모듈**.

이 파일은 실전 가동 중인 `nh_auto_scanner_trader.py`(정규장 봇)와 **완전히 분리된 사본**이다.
- `nh_auto_scanner_trader.py`, 오라클 VM(158.101.74.230) 서비스는 이 모듈에서 import·수정·재시작하지 않는다.
- 주문 전송은 기본이 `DRY_RUN=True`(안전모드)이며, 호출자가 `api_call`을 넣고 `dry_run=False`를
  명시하지 않으면 어떤 외부 요청도 보내지 않는다.
- 상태 파일·로그·계좌를 건드리지 않는다(모든 상태는 호출자가 들고 있는 객체/딕셔너리).

설계 기준(2026-12-02 사용자 지시: "실제로 접목하진 말고 코드부터 만들자" + 장외 단타 설계 체크리스트 1~10):

[1~2] 세션·시세·호가 무결성
   - 장외 매매 시간(KST, 평일): 프리마켓 08:05~08:45 진입 / 08:45~08:50 청산 전용,
     애프터마켓 15:45~19:40 진입 / 19:40~19:45 진입 마감 / 19:45~20:00 청산(실제 애프터마켓 종료까지) / 20:00 이후 차단.
     정규장(08:50~15:45)·주말은 진입 차단.
   - 휴장일·조기폐장 훅 `is_holiday_or_early_close()` — 달력 미연동·부분 등록이면 **진입 차단(fail-closed)**,
     드라이런/모의테스트에서도 '일부 날짜만 넣은' 달력은 허용하지 않는다(2026-12-02 챗GPT 지적).
     연간 달력 완전성은 `NXT_HOLIDAY_CALENDAR_YEARS=2026`(검증 완료 연도) 또는 최소 휴장일 수로 판정한다.
   - VI(정적·동적)·단일가매매 상태가 감지되면 신규 진입 차단(`vi_state`, `REQUIRE_VI_VERIFICATION` 기본 True=fail-closed).
   - 한쪽 호가만 존재(bid/ask 가격·잔량 ≤ 0)하면 즉시 거부.
   - 시세 지연(`MAX_QUOTE_AGE_SEC=5.0`), 최근 체결 공백(`MAX_TRADE_GAP_SEC=120`)이면 fail-closed.

[3~4] 유동성·오신호 차단
   - 최근 체결 건수(`MIN_RECENT_TRADES`) + 누적·장외 거래대금(`MIN_SESSION_TURNOVER_KRW`) 조건.
   - 주문 금액이 매수·매도 1~3호가 잔량 대비 과도하면 제한(`MAX_ORDER_TO_DEPTH_RATIO`).
   - 정규장 종가(`regular_close`)·장외 세션 시작가(`session_open`) 대비 변동률 밴드.
   - 호가 스프레드(매도1-매수1)/매도1 ≤ 0.20%, 0·NaN·Inf·역전 호가는 거부.
   - 매도 1~5호가 잔량 > 매수 1~5호가 잔량 × 2.5 → 매도벽 회피. 급등 과열 추격 금지 + 눌림 확인.

[5~6] 주문 상태 머신·비상정지
   - 상태: SUBMITTING / PENDING / PARTIAL / FILLED / CANCELING / CANCELED / REJECTED.
     미종결(취소 확인 전) 동일 종목·동일 의도 중복 주문 재전송 차단.
   - 안전 스위치 이중 잠금: `DRY_RUN`(기본 True, 정확한 `false/0/no/off`만 해제) +
     `LIVE_ORDERS_ENABLED`(기본 False, 정확한 `1/true/yes/on`만 켜짐 — 오타는 꺼짐).
   - 청산 창을 놓쳐 마감 이후가 돼도 보유 포지션이 남아 있으면 `plan_session_flatten`·`evaluate_exit`이
     침묵하지 않고 `force_exit`/`session_end`(수동 확인 포함)를 돌려준다.
   - `emergency_stop` 플래그, 미체결 일괄 취소 `cancel_all_open_orders()`.
   - 장외 손절은 시장가 대신 "매수1호가 또는 허용 슬리피지 하한" 공격적 지정가(`compute_stop_loss_limit_price`).
   - **[9번] 시세조종·시장질서 교란 방지**: 종목별 10분 내 주문·취소 5회 초과 시 30분 진입 쿨다운
     (`OrderChurnGuard`, `evaluate_entry(churn_guard=...)` → `order_churn` 거부).
   - **ETF/ETN 제외**: 장외에서는 ETF/ETN 거래가 제한되므로 종목 유형 플래그/이름 판별로 진입에서 뺀다
     (`is_etf_or_etn`, 유형 미확인은 fail-closed → `etf_etn_excluded`).

[7~8] 지정가·미체결·리스크·로그
   - 장외 시장가 금지. 지정가 상한 = min(매도1호가, 매수1호가 × 1.002), KRX 호가 단위 내림.
   - 미체결 90초(허용 60~120초) 자동 취소 판정, 취소 확인 실패는 '수동 대사' escalate.
     **주의**: NH 오픈API 취소 경로는 아직 확인되지 않았다(정규장 봇도 계좌 미체결 조회로 대사).
     엔드포인트가 설정되지 않으면 요청하지 않고 `cancel_endpoint_unknown`을 돌려준다.
   - 1회 125,000원 · 동시 2종목 · 1일 진입 2회 · 1일 손절 1회 또는 -30,000원에서 중단.
   - 청산 구간(19:45~20:00) 미청산 정리(기본). 청산 창을 놓친 경우도 다음 장 시작 강제정리 계획을 낸다.
     오버나잇은 정책을 명시적으로 켠 경우 +0.5% 이상만.
   - 신호·거부 사유·당시 호가/스프레드·주문/체결/취소 결과를 구조화 dict + JSONL(`EventLogger`).

[9~10] NH 오픈API 연동 준비
   - 정규장 봇과 같은 호출 형태(`/krstock/quote/v1/currentPrice`, `/krstock/order/v1/cashBuy|cashSell`).
   - 거래소 구분(`rmt_mkt_cd`)·취소 경로 등 **실응답으로 확인되지 않은 값은 추측하지 않고**
     `NXT_*` 상수 + `LIVE_CHECKLIST`로 분리했다. 실전 접목 전 프로브로 확인할 것.

[11] 세션 추상화·호출 제한·Decimal 정렬(레퍼런스 보완)
   - `SessionSpec`(불변 dataclass): 정규장/프리마켓/애프터마켓/휴장의 `market_order_ok`(장외 False=지정가 전용),
     주문·취소 허용 여부, 데이터 파라미터(`view_main_yn` 등)를 한 곳에서 구분. `classify_session(...).spec`으로 첨부.
   - `CallLimiter`: NH Namuh PLUG 초당 4회 기준에 안전 마진 85%(3회/초)를 적용한 속도 제한,
     429·호출제한 응답/예외면 60초 동안 신규 진입 차단(`guarded_call`, `evaluate_entry(call_limiter=...)`).
   - 호가 정렬은 `Decimal` 기반 `round_to_krx_tick(price, mode=floor|nearest|ceil)`으로 부동소수점 오차 제거.
- 설치: 표준 라이브러리만 사용(요청은 호출자가 주입).
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import time
from dataclasses import dataclass
from datetime import datetime, time as dtime
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, ROUND_CEILING
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")

# =========================================================================
# 0. 안전 스위치
# =========================================================================


ENV_TRUE_VALUES = ("1", "true", "yes", "on")
ENV_FALSE_VALUES = ("0", "false", "no", "off")


def _env_flag(name: str, default: bool = False) -> bool:
    """환경변수 on/off 스위치를 **엄격하게** 읽는다(오타로 실거래가 열리지 않게).

    - 정확히 `1/true/yes/on`일 때만 True.
    - 정확히 `0/false/no/off`면 False.
    - 그 밖의 값(오타 `ture`·`onn` 등)과 미설정은 **default**.
      안전 스위치는 default를 False로 두어 '알 수 없는 값'이 켜짐으로 해석되지 않게 한다.
    """
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return bool(default)
    value = str(raw).strip().lower()
    if value in ENV_TRUE_VALUES:
        return True
    if value in ENV_FALSE_VALUES:
        return False
    return bool(default)


def _env_dry_run(name: str, default: bool = True) -> bool:
    """드라이런 스위치는 정확히 `0/false/no/off`일 때만 꺼진다(그 외는 드라이런 유지).

    `NXT_DRY_RUN=flase` 같은 오타·알 수 없는 값이 실주문으로 이어지지 않게 한다.
    """
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return bool(default)
    return str(raw).strip().lower() not in ENV_FALSE_VALUES


DRY_RUN = _env_dry_run("NXT_DRY_RUN", True)       # 기본 안전모드(주문 미전송)
# 이중 잠금: DRY_RUN을 껐더라도 이 스위치가 켜지지 않으면 실주문을 보내지 않는다(오타는 꺼짐).
LIVE_ORDERS_ENABLED = _env_flag("NXT_LIVE_ORDERS_ENABLED", False)
ACCOUNT_NO = os.getenv("NH_ACCOUNT_NO", "").strip()

# =========================================================================
# 1. 시간 창 (KST, 평일만)
# =========================================================================

PREMARKET_ENTRY_START = dtime(8, 5)      # 프리마켓 신규 진입 시작(장 시작 5분 회피)
PREMARKET_ENTRY_END = dtime(8, 45)       # 프리마켓 신규 진입 마감(장 종료 5분 회피)
PREMARKET_FLATTEN_START = dtime(8, 45)   # 프리마켓 청산 전용 구간
PREMARKET_END = dtime(8, 50)             # 프리마켓 종료 — 이후 정규장 진입 차단
AFTERHOURS_ENTRY_START = dtime(15, 45)   # 애프터마켓 신규 진입 시작(정규장 마감 5분 회피)
AFTERHOURS_LAST_ENTRY = dtime(19, 40)    # 애프터마켓 신규 진입 마감(청산 여유 5분)
FLATTEN_START = dtime(19, 45)            # 미청산 포지션 정리 시작
AFTERHOURS_END = dtime(20, 0)            # 애프터마켓 실제 종료 — 청산 감시는 이때까지 유지(2026-12-02)

SESSION_PREMARKET = "premarket"
SESSION_AFTERHOURS = "afterhours"
SESSION_CLOSED = "closed"

PHASE_ENTRY = "entry"          # 신규 진입 가능
PHASE_NO_ENTRY = "no_entry"    # 진입만 금지(보유 유지·미체결 취소)
PHASE_FLATTEN = "flatten"      # 청산 전용
PHASE_CLOSED = "closed"        # 거래 불가

SESSION_LABEL = {
    SESSION_PREMARKET: "프리마켓",
    SESSION_AFTERHOURS: "애프터마켓",
    SESSION_CLOSED: "장외 아님",
}
_WEEKDAY_KR = ("월", "화", "수", "목", "금", "토", "일")


def to_kst(dt: datetime | None = None) -> datetime:
    """모든 시각 판단은 KST로 통일한다. naive 값은 KST로 간주한다."""
    if dt is None:
        return datetime.now(tz=KST)
    if not isinstance(dt, datetime):
        raise TypeError(f"datetime이 필요합니다: {type(dt).__name__}")
    if dt.tzinfo is None:
        return dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


@dataclass(frozen=True)
class SessionSpec:
    """세션별 정책(불변). 정규장·프리마켓·애프터마켓의 주문/취소/데이터 규칙을 명시한다.

    - `market_order_ok=False`면 지정가만 허용(장외).
    - `allow_new_orders`는 해당 세션에서 신규 주문이 가능한지(청산·마감 구간은 False 또는 phase로 제한).
    - `view_main_yn` 등 데이터 파라미터를 세션별로 분리해 두어 호출부가 잘못된 값을 섮지 않게 한다.
    """

    name: str
    label: str
    entry_start: dtime | None
    entry_end: dtime | None
    flatten_start: dtime | None
    end: dtime | None
    market_order_ok: bool
    allow_new_orders: bool
    allow_cancel: bool
    price_type_cd: str
    market_cd: str
    view_main_yn: str
    extra_params: tuple[tuple[str, str], ...] = ()

    def order_params(self) -> dict:
        """주문·시세 호출에 붙일 세션 파라미터(복사본)."""
        params = {"price_type_cd": self.price_type_cd, "market_cd": self.market_cd,
                  "view_main_yn": self.view_main_yn}
        params.update(dict(self.extra_params))
        return params


def get_session_spec(name: str) -> "SessionSpec | None":
    """세션 이름으로 불변 정책을 찾는다(없으면 None)."""
    return SESSION_SPECS.get(str(name))


@dataclass(frozen=True)
class SessionInfo:
    """현재 시각의 장외 세션 구분 결과."""

    session: str
    phase: str
    reason: str
    now: datetime
    trade_date: str
    spec: "SessionSpec | None" = None

    @property
    def entry_allowed(self) -> bool:
        if self.spec is not None and not self.spec.allow_new_orders:
            return False
        return self.phase == PHASE_ENTRY and self.session in (SESSION_PREMARKET, SESSION_AFTERHOURS)

    def as_dict(self) -> dict:
        return {"session": self.session, "phase": self.phase, "reason": self.reason,
                "now": self.now.isoformat(), "trade_date": self.trade_date,
                "market_order_ok": (self.spec.market_order_ok if self.spec else None)}


def classify_session(now: datetime | None = None) -> SessionInfo:
    """시각을 장외 세션/단계로 분류한다. 판단 불가는 모두 '차단'으로 떨어진다."""
    now = to_kst(now)
    date_str = now.date().isoformat()
    if now.weekday() >= 5:
        return SessionInfo(SESSION_CLOSED, PHASE_CLOSED,
                           f"주말({_WEEKDAY_KR[now.weekday()]}요일) — 장외 매매 없음", now, date_str,
                           spec=get_session_spec(SESSION_CLOSED))
    t = now.time()
    if t < PREMARKET_ENTRY_START:
        return SessionInfo(SESSION_CLOSED, PHASE_CLOSED, "프리마켓 시작 전(08:05 이전)", now, date_str,
                           spec=get_session_spec(SESSION_CLOSED))
    if t < PREMARKET_ENTRY_END:
        return SessionInfo(SESSION_PREMARKET, PHASE_ENTRY, "프리마켓 진입 구간(08:05~08:45)", now, date_str,
                           spec=get_session_spec(SESSION_PREMARKET))
    if t < PREMARKET_END:
        return SessionInfo(SESSION_PREMARKET, PHASE_FLATTEN, "프리마켓 청산 구간(08:45~08:50)", now, date_str,
                           spec=get_session_spec(SESSION_PREMARKET))
    if t < AFTERHOURS_ENTRY_START:
        return SessionInfo(SESSION_CLOSED, PHASE_CLOSED, "정규장 시간 — 장외 모듈 진입 금지", now, date_str,
                           spec=get_session_spec("regular"))
    if t < AFTERHOURS_LAST_ENTRY:
        return SessionInfo(SESSION_AFTERHOURS, PHASE_ENTRY, "애프터마켓 진입 구간(15:45~19:40)", now, date_str,
                           spec=get_session_spec(SESSION_AFTERHOURS))
    if t < FLATTEN_START:
        return SessionInfo(SESSION_AFTERHOURS, PHASE_NO_ENTRY, "애프터마켓 신규 진입 마감(19:40~19:45)",
                           now, date_str, spec=get_session_spec(SESSION_AFTERHOURS))
    if t < AFTERHOURS_END:
        return SessionInfo(SESSION_AFTERHOURS, PHASE_FLATTEN, "애프터마켓 종료 전 청산(19:45~20:00)",
                           now, date_str, spec=get_session_spec(SESSION_AFTERHOURS))
    return SessionInfo(SESSION_CLOSED, PHASE_CLOSED, "애프터마켓 종료(20:00 이후)", now, date_str,
                       spec=get_session_spec(SESSION_CLOSED))


# =========================================================================
# 2. 휴장일·조기폐장 훅
# =========================================================================

# 실거래 달력은 아직 연동 전이다(공휴일을 추측해 넣지 않는다).
# 운영 시 `NXT_MARKET_HOLIDAYS=2026-01-01,2026-03-01,...` 또는 아래 상수를 채운다.
MARKET_HOLIDAYS: frozenset[str] = frozenset(
    h.strip() for h in os.getenv("NXT_MARKET_HOLIDAYS", "").split(",") if h.strip()
)
# 달력 미연동 시 기본은 진입 차단(fail-closed). 드라이런·모의테스트에서도 '일부 날짜만 넣은' 달력은 통과시키지 않는다.
ALLOW_UNVERIFIED_CALENDAR = _env_flag("NXT_ALLOW_UNVERIFIED_CALENDAR", False)
# 조기폐장일: {"2026-12-31": "15:30"} (정규장 조기 마감 시각)
EARLY_CLOSE_DAYS: dict[str, str] = {}
EARLY_CLOSE_ENTRY_BUFFER_MIN = 10      # 조기폐장 10분 전부터 신규 진입 금지
HOLIDAY_CALENDAR_SOURCE = ""           # 예: "KRX 2026 거래일력" — 채워지기 전엔 미연동
# 완전성을 검증한 연도(메타데이터). 예: NXT_HOLIDAY_CALENDAR_YEARS=2026,2027
HOLIDAY_CALENDAR_YEARS: frozenset[int] = frozenset(
    int(y) for y in os.getenv("NXT_HOLIDAY_CALENDAR_YEARS", "").replace(";", ",").split(",")
    if y.strip().isdigit()
)
# 최소 요건: KRX 연간 휴장일은 10~15일 수준이다. 이보다 적으면 '부분 등록'으로 본다.
MIN_HOLIDAYS_PER_YEAR = 8


def validate_holiday_calendar(year, holidays=None, *, source=None, verified_years=None,
                              min_per_year=None) -> dict:
    """해당 연도의 휴장일 달력이 '완전·유효'한지 검사한다(2026-12-02 챗GPT 지적).

    종전에는 목록에 날짜가 1개라도 있으면 '달력 연동'으로 통과시켰다 → 1~2일만 넣은 반쪽 달력이
    정상처럼 보였고, 빠진 휴장일에 그대로 진입할 수 있었다. 이제는 다음 둘 중 하나만 통과한다.
      1) 메타데이터: 그 연도가 `HOLIDAY_CALENDAR_YEARS`(검증 완료 연도)에 있다.
      2) 최소 요건: 그 연도의 유효 휴장일이 `MIN_HOLIDAYS_PER_YEAR`개 이상이고 형식 오류가 0건이다.
    형식이 깨진 날짜(예: 2026-13-40)나 해당 연도 날짜가 하나도 없는 달력은 미충족으로 본다.

    반환: {"ok": bool, "kind": ""/"calendar_missing"/"calendar_partial"/"calendar_invalid",
           "year": int, "count": int, "invalid": list, "reason": str, "verified_by": str}
    """
    try:
        year_i = int(year)
    except (TypeError, ValueError):
        return {"ok": False, "kind": "calendar_invalid", "year": None, "count": 0,
                "invalid": [], "verified_by": "", "reason": f"연도 해석 불가: {year!r}"}
    hol = MARKET_HOLIDAYS if holidays is None else frozenset(str(h) for h in holidays)
    src = HOLIDAY_CALENDAR_SOURCE if source is None else str(source or "")
    vyears = HOLIDAY_CALENDAR_YEARS if verified_years is None else frozenset(verified_years)
    try:
        minv = int(MIN_HOLIDAYS_PER_YEAR if min_per_year is None else min_per_year)
    except (TypeError, ValueError):
        minv = MIN_HOLIDAYS_PER_YEAR
    if not hol:
        return {"ok": False, "kind": "calendar_missing", "year": year_i, "count": 0,
                "invalid": [], "verified_by": "",
                "reason": f"{year_i}년 휴장일 달력미연동 → 진입 금지(fail-closed)"}
    invalid: list[str] = []
    in_year: set[str] = set()
    for raw in sorted(hol):
        try:
            d = datetime.strptime(str(raw).strip(), "%Y-%m-%d").date()
        except (TypeError, ValueError):
            invalid.append(str(raw))
            continue
        if d.year == year_i:
            in_year.add(d.isoformat())
    count = len(in_year)
    if invalid:
        return {"ok": False, "kind": "calendar_invalid", "year": year_i, "count": count,
                "invalid": invalid, "verified_by": "",
                "reason": (f"{year_i}년 휴장일 달력에 형식 오류 {len(invalid)}건({invalid[:3]}) "
                           f"→ 진입 금지(fail-closed)")}
    if year_i in vyears:
        return {"ok": True, "kind": "", "year": year_i, "count": count, "invalid": [],
                "verified_by": "verified_year",
                "reason": f"{year_i}년 휴장일 달력 검증 완료(휴장 {count}일{', ' + src if src else ''})"}
    if count >= max(1, minv):
        return {"ok": True, "kind": "", "year": year_i, "count": count, "invalid": [],
                "verified_by": "min_requirements",
                "reason": (f"{year_i}년 휴장일 {count}일 ≥ 최소 {max(1, minv)}일·형식 오류 0건"
                           f"{', ' + src if src else ''}")}
    return {"ok": False, "kind": "calendar_partial", "year": year_i, "count": count,
            "invalid": [], "verified_by": "",
            "reason": (f"{year_i}년 휴장일 달력 부분 등록({count}일 < 최소 {max(1, minv)}일) "
                       f"→ 진입 금지(fail-closed). 연간 휴장일 전체 등록 또는 "
                       f"NXT_HOLIDAY_CALENDAR_YEARS={year_i} 검증 표시 필요")}


def is_holiday_or_early_close(now: datetime | None = None, *,
                              holidays=None, early_close=None,
                              allow_unverified: bool | None = None,
                              calendar_verified: bool | None = None,
                              min_holidays_per_year: int | None = None,
                              holiday_source: str | None = None) -> dict:
    """휴장일·조기폐장 여부를 판정한다.

    반환: {"blocked": bool, "kind": "holiday"/"early_close"/"calendar_missing"/"calendar_partial"/"calendar_invalid"/"",
           "reason": str, "calendar_loaded": bool, "calendar_year": int}
    달력이 비어 있으면(미연동) **진입을 차단(fail-closed)** 한다. 드라이런·모의테스트에서만
    `allow_unverified=True`(또는 `NXT_ALLOW_UNVERIFIED_CALENDAR=true`)로 '미연동'을 우회할 수 있다.
    단, '일부 날짜만 등록한 달력'·'형식 오류 달력'은 이 우회로도 통과하지 않는다(부분 등록 허점 차단).
    """
    now = to_kst(now)
    date_str = now.date().isoformat()
    year = now.date().year
    hol = MARKET_HOLIDAYS if holidays is None else frozenset(str(h) for h in holidays)
    early = EARLY_CLOSE_DAYS if early_close is None else dict(early_close)
    allow = ALLOW_UNVERIFIED_CALENDAR if allow_unverified is None else bool(allow_unverified)
    if calendar_verified is None:
        vyears = HOLIDAY_CALENDAR_YEARS
    elif calendar_verified:
        vyears = frozenset(HOLIDAY_CALENDAR_YEARS) | {year}
    else:
        vyears = frozenset()
    cal = validate_holiday_calendar(year, hol, source=holiday_source, verified_years=vyears,
                                    min_per_year=min_holidays_per_year)
    loaded = bool(cal["ok"])
    if not loaded:
        if cal["kind"] == "calendar_missing" and allow:
            return {"blocked": False, "kind": "", "reason": "휴장일 달력 미연동(명시 허용)",
                    "calendar_loaded": False, "calendar_year": year}
        return {"blocked": True, "kind": cal["kind"], "reason": cal["reason"],
                "calendar_loaded": False, "calendar_year": year}
    if date_str in hol:
        return {"blocked": True, "kind": "holiday", "reason": f"휴장일({date_str})",
                "calendar_loaded": loaded, "calendar_year": year}
    raw = early.get(date_str)
    if raw:
        try:
            hh, mm = str(raw).split(":")[:2]
            close_at = datetime.combine(now.date(), dtime(int(hh), int(mm)), tzinfo=KST)
        except Exception:
            # 조기폐장 시각을 해석할 수 없으면 fail-closed
            return {"blocked": True, "kind": "early_close",
                    "reason": f"조기폐장 시각 해석 불가({date_str}: {raw!r}) → 진입 금지",
                    "calendar_loaded": loaded}
        cut = close_at.timestamp() - EARLY_CLOSE_ENTRY_BUFFER_MIN * 60
        if now.timestamp() >= cut:
            return {"blocked": True, "kind": "early_close",
                    "reason": f"조기폐장({date_str} {raw} 마감, {EARLY_CLOSE_ENTRY_BUFFER_MIN}분 전 진입 마감)",
                    "calendar_loaded": loaded}
    return {"blocked": False, "kind": "", "reason": "", "calendar_loaded": loaded}


# =========================================================================
# 3. 수치·호가 단위 도우미
# =========================================================================


def _num(value) -> float | None:
    """'1,234'·정수·실수를 유한한 float로. 비었거나 NaN/Inf/문자면 None."""
    if value is None:
        return None
    try:
        v = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v


def is_valid_price(value) -> bool:
    """유한하고 0보다 큰 가격만 유효하다."""
    v = _num(value)
    return v is not None and v > 0


def krx_tick_size(price) -> int:
    """KRX 7단계 호가 단위(경계값은 상위 단계): 2천→5 / 5천→10 / 2만→50 / 5만→100 / 20만→500 / 50만→1,000."""
    v = _num(price)
    if v is None or v < 2_000:
        return 1
    if v < 5_000:
        return 5
    if v < 20_000:
        return 10
    if v < 50_000:
        return 50
    if v < 200_000:
        return 100
    if v < 500_000:
        return 500
    return 1_000


ROUND_FLOOR = "floor"
ROUND_NEAREST = "nearest"
ROUND_CEIL = "ceil"
_TICK_MODES = {ROUND_FLOOR: ROUND_DOWN, ROUND_NEAREST: ROUND_HALF_UP, ROUND_CEIL: ROUND_CEILING}


def round_to_krx_tick(price, mode: str = ROUND_FLOOR) -> int:
    """Decimal 기반 호가단위 정렬(부동소수점 오차 없음).

    mode: "floor"(기본·지정가) / "nearest" / "ceil". 만들 수 없는 값은 0.
    float 연산(예: 59_819.99999999999)이 아니라 Decimal(str(price))로 계산해
    1원 차이로 호가가 거부되는 일을 막는다.
    """
    v = _num(price)
    if v is None or v <= 0:
        return 0
    rounding = _TICK_MODES.get(str(mode))
    if rounding is None:
        raise ValueError(f"알 수 없는 반올림 모드: {mode!r} (floor/nearest/ceil)")
    try:
        tick = Decimal(int(krx_tick_size(v)))
        d = Decimal(str(v))
        return int((d / tick).to_integral_value(rounding=rounding) * tick)
    except Exception:
        return 0


def floor_to_krx_tick(price) -> int:
    """호가 단위로 내림(지정가용). 만들 수 없는 값은 0."""
    return round_to_krx_tick(price, ROUND_FLOOR)


# =========================================================================
# 4. 시세(호가 포함) 파싱 — 모두 fail-closed
# =========================================================================


@dataclass(frozen=True)
class Quote:
    """장외 판단에 필요한 시세 스냅샷. 확인할 수 없는 값은 None이다(호출부가 거부)."""

    code: str
    last: float
    high: float
    prev_close: float
    change_pct: float
    cum_value_krw: float | None                 # 누적 거래대금(원)
    bid1: float | None
    ask1: float | None
    bid_qty: tuple[float, ...]                  # 매수 1~5호가 잔량
    ask_qty: tuple[float, ...]                  # 매도 1~5호가 잔량
    session_value_krw: float | None = None      # 장외(세션) 거래대금(원)
    last_trade_ts: float | None = None          # 최근 체결(호가) 시각 epoch sec
    quote_ts: float | None = None               # 이 시세를 받은 시각 epoch sec
    recent_trade_count: int | None = None       # 최근 구간 체결 건수
    regular_close: float | None = None          # 직전 정규장 종가
    session_open: float | None = None           # 장외 세션 시작가(첫 체결가)
    is_etf_or_etn: bool | None = None           # ETF/ETN 여부(장외 거래 제한 → 진입 제외)
    name: str = ""                              # 종목명(ETF/ETN 판별 보조)
    vi_state: dict | None = None                # VI(정적·동적)·단일가매매 원본 필드(예: Output_2)


VI_FIELD_KEYS = ("vi_type_code", "vi_cls_code",
                 "vi_static_yn", "vi_static_cls_code",
                 "vi_dynamic_yn", "vi_dynamic_cls_code",
                 "single_price_yn", "seln_sltr_yn", "single_price_auction_yn")
# VI 상태를 확인할 수 없을 때의 기본 동작: 신규 진입 차단(fail-closed, 2026-12-02 챗GPT 지적).
#  켜 둔 상태에서 진입하려면 호출부가 Quote.vi_state(정상 상태 필드)를 반드시 넣어야 한다.
REQUIRE_VI_VERIFICATION = _env_flag("NXT_REQUIRE_VI_VERIFICATION", True)


def detect_vi_state(vi_state) -> dict:
    """VI(정적·동적 변동성완화장치)·단일가매매 상태를 판정한다(2026-12-02 챗GPT 지적).

    NH/KRX 응답에서 확인되는 필드만 본다.
      - `vi_type_code`/`vi_cls_code`: 1=VI발동(KRX), 2=VI발동(NXT)
      - `vi_static_yn`/`vi_static_cls_code`·`vi_dynamic_yn`/`vi_dynamic_cls_code`: 정적/동적 VI(Y·1·2)
      - `single_price_yn`/`seln_sltr_yn`/`single_price_auction_yn`: 단일가매매(Y·1)
    VI·단일가 구간에서는 접속매매 대신 단일가매매가 돌아 지정가가 호가에 대기하므로 신규 진입을 막는다.

    반환: {"active": bool, "unknown": bool, "static": bool, "dynamic": bool,
           "single_price": bool, "reason": str}
    """
    base = {"active": False, "unknown": False, "static": False, "dynamic": False,
            "single_price": False, "reason": ""}
    if not isinstance(vi_state, dict) or not vi_state:
        return {**base, "unknown": True, "reason": "VI·단일가 상태 미확인(필드 없음·fail-closed)"}

    def _val(*keys):
        for k in keys:
            if k in vi_state and vi_state[k] is not None and str(vi_state[k]).strip() != "":
                return str(vi_state[k]).strip().upper()
        return None

    vi_code = _val("vi_type_code", "vi_cls_code")
    static = _val("vi_static_yn", "vi_static_cls_code")
    dynamic = _val("vi_dynamic_yn", "vi_dynamic_cls_code")
    single = _val("single_price_yn", "seln_sltr_yn", "single_price_auction_yn")
    static_on = static in ("1", "2", "Y", "ON")
    dynamic_on = dynamic in ("1", "2", "Y", "ON")
    single_on = single in ("1", "Y", "ON")
    out = {**base, "static": static_on, "dynamic": dynamic_on, "single_price": single_on}
    if vi_code in ("1", "2"):
        kind = "KRX" if vi_code == "1" else "NXT"
        return {**out, "active": True, "reason": f"VI발동({kind}, vi_type_code={vi_code})"}
    if static_on or dynamic_on:
        tags = "/".join(k for k, on in (("정적VI", static_on), ("동적VI", dynamic_on)) if on)
        return {**out, "active": True, "reason": f"VI발동({tags})"}
    if single_on:
        return {**out, "active": True, "reason": "단일가매매 상태(접속매매 아님) → 신규 진입 금지"}
    if all(v is None for v in (vi_code, static, dynamic, single)):
        return {**out, "unknown": True, "reason": "VI·단일가 상태 미확인(인식 필드 없음·fail-closed)"}
    return {**out, "reason": "정상(VI·단일가 아님)"}


def classify_product_type(name=None, flag=None) -> bool | None:
    """ETF/ETN 여부. 장외(KRX 애프터마켓 등)에서는 ETF/ETN 거래가 제한되므로 진입에서 제외한다.

    - `flag`(True/False)가 있으면 그 값을 우선한다(브로커/시세 응답의 종목유형 필드).
    - 이름이 있으면 운용사·상품 키워드로 보수적으로 판별한다(오탐 시 진입만 막고 손해는 없다).
    - 둘 다 없으면 None(판단 불가) — `evaluate_entry`가 fail-closed로 거부한다.
    """
    probed = None
    if name:
        up = str(name).upper()
        probed = any(k in up for k in ETF_ETN_NAME_KEYWORDS)
    if flag is not None:
        return bool(flag) or bool(probed)
    return probed


# 공개 이름(파라미터 이름과의 혼동을 피하려고 내부 호출은 classify_product_type을 쓴다)
is_etf_or_etn = classify_product_type


def _parse_hhmmss_ts(raw, now: datetime) -> float | None:
    """'HH:MM:SS'(호가시간)를 같은 날짜의 epoch sec로. 해석 불가면 None."""
    try:
        hh, mm, ss = str(raw).strip().split(":")[:3]
        h, m, s = int(hh), int(mm), int(float(ss))
        if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60):
            return None
        return datetime.combine(now.date(), dtime(h, m, s), tzinfo=KST).timestamp()
    except Exception:
        return None


def parse_quote(code: str, o0: dict, *, session_value_krw: float | None = None,
                regular_close: float | None = None, session_open: float | None = None,
                recent_trade_count: int | None = None,
                is_etf_or_etn: bool | None = None, name: str = "",
                quote_ts: float | None = None,
                vi_state: dict | None = None,
                now: datetime | None = None) -> Quote | None:
    """NH 현재가 응답(Output_0)을 Quote로 변환한다.

    실응답 필드(2026-11-30 VM 프로브 확인):
      stck_prpr(현재가) · stck_hgpr(고가) · stck_prdy_clpr(전일종가) · prdy_ctrt(등락률%)
      acml_tr_pbmn(누적거래대금, **백만원**) · askp1~5/bidp1~5 · askp_rsqn1~5/bidp_rsqn1~5
      hoga_bsop_hour(호가시간) — 체결 시각 전용 필드는 아직 확인되지 않아 호가시간으로 대체한다.
    호가·등락률을 확인할 수 없으면 None을 돌려 거래를 보류한다(fail-closed).
    """
    if not isinstance(o0, dict):
        return None
    now = to_kst(now)
    last = _num(o0.get("stck_prpr"))
    if last is None or last <= 0:
        return None
    high = _num(o0.get("stck_hgpr"))
    if high is None or high <= 0:
        high = last
    prev_close = _num(o0.get("stck_prdy_clpr")) or 0.0
    change = _num(o0.get("prdy_ctrt"))
    if change is None and prev_close > 0:
        change = (last - prev_close) / prev_close * 100.0
    if change is None:
        return None
    cum_million = _num(o0.get("acml_tr_pbmn"))
    cum_krw = cum_million * 1_000_000.0 if cum_million is not None and cum_million > 0 else None

    def _prices(prefix: str):
        vals = [_num(o0.get(f"{prefix}{i}")) for i in range(1, 6)]
        if any(v is None or v < 0 for v in vals):
            return None
        return tuple(float(v) for v in vals)

    def _qtys(prefix: str):
        vals = [_num(o0.get(f"{prefix}{i}")) for i in range(1, 6)]
        if any(v is None or v < 0 for v in vals):
            return None
        return tuple(float(v) for v in vals)

    bid_prices = _prices("bidp")
    ask_prices = _prices("askp")
    bid_qty = _qtys("bidp_rsqn") or ()
    ask_qty = _qtys("askp_rsqn") or ()
    bid1 = bid_prices[0] if bid_prices and is_valid_price(bid_prices[0]) else None
    ask1 = ask_prices[0] if ask_prices and is_valid_price(ask_prices[0]) else None
    sv = _num(session_value_krw)
    lt_ts = _parse_hhmmss_ts(o0.get("hoga_bsop_hour"), now)
    rtc = recent_trade_count
    if rtc is not None:
        try:
            rtc = int(rtc)
        except (TypeError, ValueError):
            rtc = None
    rc = _num(regular_close)
    so = _num(session_open)
    # VI·단일가 상태: 호출부가 Output_2 등을 넘기면 그대로 쓰고, 없으면 Output_0의 인식 필드만 모은다.
    vi = vi_state if isinstance(vi_state, dict) else {
        k: o0.get(k) for k in VI_FIELD_KEYS if o0.get(k) is not None
    }
    return Quote(
        code=str(code),
        last=float(last),
        high=float(high),
        prev_close=float(prev_close),
        change_pct=float(change),
        cum_value_krw=cum_krw,
        bid1=bid1,
        ask1=ask1,
        bid_qty=bid_qty,
        ask_qty=ask_qty,
        session_value_krw=sv if (sv is not None and sv >= 0) else None,
        last_trade_ts=lt_ts,
        quote_ts=float(quote_ts) if quote_ts is not None else None,
        recent_trade_count=rtc,
        regular_close=rc if (rc is not None and rc > 0) else None,
        session_open=so if (so is not None and so > 0) else None,
        is_etf_or_etn=classify_product_type(name=name, flag=is_etf_or_etn),
        name=str(name or ""),
        vi_state=vi or None,
    )


def spread_pct(quote: Quote) -> float | None:
    """(매도1호가 - 매수1호가) / 매도1호가 × 100. 계산 불가·역전(교차)이면 None."""
    if quote is None or not is_valid_price(quote.bid1) or not is_valid_price(quote.ask1):
        return None
    if quote.ask1 < quote.bid1:
        return None
    return (quote.ask1 - quote.bid1) / quote.ask1 * 100.0


def pullback_from_high_pct(quote: Quote) -> float | None:
    """당일 고점 대비 현재가 위치(%). 0이면 고점, 음수면 눌림. 계산 불가면 None."""
    if quote is None or not is_valid_price(quote.last) or not is_valid_price(quote.high):
        return None
    return (quote.last - quote.high) / quote.high * 100.0


def bid_depth_1_3(quote: Quote) -> tuple[float, float] | None:
    """매수 1~3호가 잔량 합 (수량, 금액 원). 잔량·호가를 모르면 None.

    금액은 1호가 가격을 기준으로 한 **보수적 추정**이다(3호가 가격은 Quote에 남기지 않음).
    """
    if quote is None or len(quote.bid_qty) < 3 or not is_valid_price(quote.bid1):
        return None
    qty = float(sum(quote.bid_qty[:3]))
    return qty, qty * float(quote.bid1)


def ask_depth_1_3(quote: Quote) -> tuple[float, float] | None:
    """매도 1~3호가 잔량 합 (수량, 금액 원·매도1호가 기준 보수 추정). 모르면 None."""
    if quote is None or len(quote.ask_qty) < 3 or not is_valid_price(quote.ask1):
        return None
    qty = float(sum(quote.ask_qty[:3]))
    return qty, qty * float(quote.ask1)


def depth_sums_1_5(quote: Quote) -> tuple[float, float] | None:
    """매도·매수 1~5호가 잔량 합. 둘 다 0이면 '모름'으로 None."""
    if quote is None or len(quote.bid_qty) < 5 or len(quote.ask_qty) < 5:
        return None
    ask = float(sum(quote.ask_qty[:5]))
    bid = float(sum(quote.bid_qty[:5]))
    if ask <= 0 and bid <= 0:
        return None
    return ask, bid


def is_sell_wall(quote: Quote, ratio: float = None) -> bool | None:
    """거대 매도벽: 매도 1~5호가 잔량 > 매수 1~5호가 잔량 × ratio.

    True = 회피, False = 통과, None = 판단 불가(호출부는 거부). 매수 잔량 0이면 벽으로 본다.
    """
    ratio = SELL_WALL_RATIO if ratio is None else ratio
    sums = depth_sums_1_5(quote)
    if sums is None:
        return None
    ask, bid = sums
    if ask <= 0:
        return True          # 매도 호가가 비어 있음 = 비정상 응답
    if bid <= 0:
        return True
    return ask > bid * float(ratio)


# =========================================================================
# 5. 진입 필터 + 지정가 계산
# =========================================================================

MAX_BUDGET_PER_TRADE = 125_000            # 1회 매수 예산(정규장 25만 원의 절반)
MAX_CONCURRENT_POSITIONS = 2              # 동시 보유 최대 2종목
MAX_SESSION_ENTRIES = 2                   # 1일 신규 진입 최대 2회
MAX_SESSION_STOP_LOSSES = 1               # 손절 1회 → 당일 장외 매매 중단
MAX_SESSION_LOSS_KRW = -30_000            # 누적 실현손실 한도 → 중단
MAX_QUOTE_FAILURES = 3                    # 시세 연속 실패 시 신규 진입 중단

SPREAD_MAX_PCT = 0.20                     # 호가 스프레드 상한
MAX_PRICE_CHASE_PCT = 0.20                # 지정가 상한: 매수1호가 대비 +0.20%
MIN_PRICE_KRW = 3_000                     # 최소 주가
MIN_CHANGE_PCT = 1.0                      # 당일 최소 상승률
MAX_CHANGE_PCT = 8.0                      # 당일 최대 상승률(장외 과열 추격 금지)
PULLBACK_MIN_PCT = -3.0                   # 고점 대비 눌림 하한(너무 깊으면 제외)
PULLBACK_MAX_PCT = -0.5                   # 고점 대비 눌림 상한(고점 추격 금지)

MAX_TRADE_GAP_SEC = 120                   # 최근 체결 공백 허용(초)
MAX_QUOTE_AGE_SEC = 5.0                   # 시세 지연 허용(초)
MIN_RECENT_TRADES = 20                    # 최근 구간 최소 체결 건수
MIN_SESSION_TURNOVER_KRW = 1_000_000_000  # 장외(세션) 거래대금 하한 10억 원
MIN_SESSION_TRADING_VALUE_KRW = MIN_SESSION_TURNOVER_KRW   # 하위 호환 별칭
MIN_CUM_TRADING_VALUE_KRW = 30_000_000_000                 # 누적 거래대금 300억 원
REQUIRE_SESSION_TURNOVER = True           # 장외 거래대금 미확인 → 진입 거부(fail-closed)
REQUIRE_RECENT_TRADE_COUNT = True         # 체결 건수 미확인 → 진입 거부(fail-closed)
REQUIRE_PRODUCT_CLASSIFICATION = True     # ETF/ETN 여부 미확인 → 진입 거부(fail-closed)

# ETF/ETN 이름 키워드(운용사 브랜드·상품 유형). 장외에서는 ETF/ETN 거래가 제한된다.
ETF_ETN_NAME_KEYWORDS = (
    "KODEX", "TIGER", "KBSTAR", "ARIRANG", "HANARO", "RISE", "ACE", "PLUS",
    "SOL", "TIMEFOLIO", "WOORI", "마이다스", "ETN", "레버리지", "인버스", "합성",
)

MAX_ORDER_TO_DEPTH_RATIO = 0.25           # 주문 금액 / 매수 1~3호가 잔량 금액 상한
MAX_REGULAR_CLOSE_GAP_PCT = 5.0           # 정규장 종가 대비 |변동률| 상한
MAX_SESSION_RUNUP_PCT = 3.0               # 장외 세션 시작가 대비 |변동률| 상한

SELL_WALL_RATIO = 2.5
MIN_BID_DEPTH_QTY_1_3 = 30                # 매수 1~3호가 잔량 합 최소 수량
MIN_BID_DEPTH_VALUE_KRW_1_3 = 500_000     # 매수 1~3호가 잔량 합 최소 금액

STOP_LOSS_PCT = -1.5                      # 장외 손절
TAKE_PROFIT_PCT = 2.5                     # 장외 익절
STOP_LOSS_SLIPPAGE_PCT = 0.3              # 손절 공격적 지정가 허용 슬리피지
OVERNIGHT_MIN_NET_PCT = 0.5               # 오버나잇 허용 시 최소 수익률(정책 켠 경우만)

# 시세조종·시장질서 교란 리스크 방지(체크리스트 9번): 종목별 주문 제출·취소 반복 제한
CHURN_WINDOW_SEC = 600                    # 10분 창
MAX_CHURN_EVENTS_PER_STOCK = 5            # 10분 내 주문+취소 5회까지 허용, 초과 시 쿨다운
CHURN_COOLDOWN_SEC = 1_800                # 해당 종목 30분 진입 쿨다운

CANCEL_UNFILLED_SEC = 90                  # 미체결 자동 취소 판정(기본)
CANCEL_UNFILLED_MIN_SEC = 60
CANCEL_UNFILLED_MAX_SEC = 120
CANCEL_CONFIRM_GRACE_SEC = 15

OVERNIGHT_POLICY_FLATTEN = "flatten"
OVERNIGHT_POLICY_SWING = "swing"

REJECT_OK = "ok"
REJECT_SESSION = "session"
REJECT_HOLIDAY = "holiday"
REJECT_CALENDAR = "calendar_unverified"
REJECT_HALT = "daily_halt"
REJECT_EMERGENCY = "emergency_stop"
REJECT_MAX_POS = "max_positions"
REJECT_INVALID_QUOTE = "invalid_quote"
REJECT_STALE = "stale_quote"
REJECT_ONE_SIDED = "one_sided_book"
REJECT_PRICE = "price_too_low"
REJECT_OVERHEAT = "overheated"
REJECT_PULLBACK = "not_pulled_back"
REJECT_GAP = "regular_close_gap"
REJECT_SESSION_RUNUP = "session_runup"
REJECT_VALUE = "low_trading_value"
REJECT_SESSION_VALUE = "low_session_turnover"
REJECT_RECENT_TRADES = "few_recent_trades"
REJECT_SPREAD = "wide_spread"
REJECT_DEPTH = "thin_bid_depth"
REJECT_WALL = "sell_wall"
REJECT_ORDER_DEPTH = "order_to_depth"
REJECT_PRODUCT = "etf_etn_excluded"
REJECT_VI = "vi_active"
REJECT_CHURN = "order_churn"
REJECT_API_LIMIT = "api_rate_limited"
REJECT_BUDGET = "budget_too_small"

REJECT_LABEL = {
    REJECT_SESSION: "장외 진입 시간 아님",
    REJECT_HOLIDAY: "휴장일·조기폐장",
    REJECT_CALENDAR: "휴장일 달력 미연동·부분 등록(진입 차단)",
    REJECT_HALT: "당일 장외 매매 중단",
    REJECT_EMERGENCY: "비상정지",
    REJECT_MAX_POS: "동시 보유 한도",
    REJECT_INVALID_QUOTE: "시세·호가 불완전",
    REJECT_STALE: "시세 지연·체결 공백",
    REJECT_ONE_SIDED: "한쪽 호가만 존재",
    REJECT_PRICE: "저가주 제외",
    REJECT_OVERHEAT: "급등 과열",
    REJECT_PULLBACK: "눌림 조건 미충족",
    REJECT_GAP: "정규장 종가 대비 갭 과대",
    REJECT_SESSION_RUNUP: "세션 시작가 대비 변동 과대",
    REJECT_VALUE: "누적 거래대금 부족",
    REJECT_SESSION_VALUE: "장외 거래대금 부족",
    REJECT_RECENT_TRADES: "최근 체결 건수 부족",
    REJECT_SPREAD: "호가 스프레드 초과",
    REJECT_DEPTH: "매수 호가 잔량 부족",
    REJECT_WALL: "매도벽",
    REJECT_ORDER_DEPTH: "주문 대비 호가 잔량 부족",
    REJECT_PRODUCT: "ETF/ETN 장외 제외",
    REJECT_VI: "VI·단일가 상태(신규 진입 차단)",
    REJECT_CHURN: "단시간 주문·취소 반복(쿨다운)",
    REJECT_API_LIMIT: "API 호출 제한 쿨다운",
    REJECT_BUDGET: "예산 부족(1주 미만)",
}


@dataclass(frozen=True)
class EntryDecision:
    ok: bool
    code: str
    reason: str
    detail: str
    limit_price: int = 0
    qty: int = 0

    @property
    def notional_krw(self) -> int:
        return int(self.limit_price) * int(self.qty)

    @property
    def label(self) -> str:
        return "진입" if self.ok else REJECT_LABEL.get(self.reason, self.reason)


def compute_limit_price(quote: Quote, max_chase_pct: float = MAX_PRICE_CHASE_PCT) -> int:
    """지정가 상한 = min(매도1호가, 매수1호가 × (1+chase%)), 호가 단위 내림.

    반환 0 = 계산 불가(주문 금지). 시장가는 이 함수로 만들 수 없다.
    """
    if quote is None or not is_valid_price(quote.bid1) or not is_valid_price(quote.ask1):
        return 0
    chase = _num(max_chase_pct)
    if chase is None or chase < 0:
        return 0
    cap = float(quote.bid1) * (1.0 + chase / 100.0)
    aligned = floor_to_krx_tick(min(float(quote.ask1), cap))
    if aligned <= 0:
        return 0
    if aligned < quote.bid1:
        aligned = floor_to_krx_tick(quote.bid1)
    return int(aligned)


def compute_stop_loss_limit_price(quote: Quote,
                                  slippage_pct: float = STOP_LOSS_SLIPPAGE_PCT) -> int:
    """손절용 공격적 지정가: 매수1호가에서 허용 슬리피지만큼 아래, 호가 단위 내림.

    장외는 시장가를 쓰지 않으므로 체결 가능성을 높이되 하한을 둔 지정가를 쓴다.
    반환 0 = 계산 불가(수동 청산 필요).
    """
    if quote is None:
        return 0
    slip = _num(slippage_pct)
    if slip is None or slip < 0 or slip > 5.0:
        return 0
    ref = quote.bid1 if is_valid_price(quote.bid1) else quote.last
    if not is_valid_price(ref):
        return 0
    raw = float(ref) * (1.0 - slip / 100.0)
    price = floor_to_krx_tick(raw)
    return int(price) if price > 0 else 0


def compute_order_qty(limit_price: int, budget: int = MAX_BUDGET_PER_TRADE) -> int:
    """예산 안에서 살 수 있는 최대 수량(정수). 1주도 안 되면 0."""
    if not is_valid_price(limit_price) or not is_valid_price(budget):
        return 0
    return int(float(budget) // float(limit_price))


def evaluate_entry(quote: Quote | None, now: datetime | None = None, *,
                   state: "SessionRiskState | None" = None,
                   open_positions: int = 0,
                   budget: int = MAX_BUDGET_PER_TRADE,
                   session: SessionInfo | None = None,
                   churn_guard: "OrderChurnGuard | None" = None,
                   call_limiter: "CallLimiter | None" = None,
                   holidays=None, early_close=None,
                   allow_unverified_calendar: bool | None = None,
                   calendar_verified: bool | None = None,
                   min_holidays_per_year: int | None = None) -> EntryDecision:
    """장외 진입 한 건을 판정한다(검사 순서 고정·첫 실패 사유 반환).

    순서: 세션 → 휴장/조기폐장(달력 미연동·부분 등록이면 차단) → 당일 중단·비상정지 → 동시 보유 → 시세 유효
          → VI·단일가 → 시세 지연/체결 공백 → 한쪽 호가 → 최소가 → 과열 → 눌림
          → 정규장 종가 갭 → 세션 시작가 변동 → 누적 거래대금 → 장외 거래대금 → 체결 건수
          → 스프레드 → 매수잔량 → 매도벽 → 지정가/수량 → 주문 대비 잔량 → 예산
    """
    session = session or classify_session(now)
    code = getattr(quote, "code", "") or ""

    def reject(reason: str, detail: str) -> EntryDecision:
        return EntryDecision(False, code, reason, detail)

    if not session.entry_allowed:
        return reject(REJECT_SESSION, f"{session.reason} → 신규 진입 금지")

    hol = is_holiday_or_early_close(session.now, holidays=holidays, early_close=early_close,
                                     allow_unverified=allow_unverified_calendar,
                                     calendar_verified=calendar_verified,
                                     min_holidays_per_year=min_holidays_per_year)
    if hol.get("blocked"):
        reason = (REJECT_CALENDAR if hol.get("kind") in
                  ("calendar_missing", "calendar_partial", "calendar_invalid") else REJECT_HOLIDAY)
        return reject(reason, hol.get("reason") or "휴장일·조기폐장")

    if state is not None:
        state.roll_day(session.now)
        allowed, why = state.can_open(open_positions)
        if not allowed:
            if why == REJECT_EMERGENCY:
                detail = state.emergency_reason or "비상정지 상태"
            elif why == REJECT_MAX_POS:
                detail = f"보유 {open_positions}종목 ≥ 동시 한도 {MAX_CONCURRENT_POSITIONS}"
            elif state.quote_failures >= MAX_QUOTE_FAILURES:
                detail = f"시세 연속 {state.quote_failures}회 실패 — 신규 진입 중단"
            else:
                detail = state.halt_reason or "당일 장외 매매 중단 조건 충족"
            return reject(why, detail)
        if state.entries >= MAX_SESSION_ENTRIES:
            return reject(REJECT_HALT, f"1일 장외 신규 진입 {MAX_SESSION_ENTRIES}회 소진")
    if int(open_positions) >= MAX_CONCURRENT_POSITIONS:
        return reject(REJECT_MAX_POS, f"보유 {open_positions}종목 ≥ 동시 한도 {MAX_CONCURRENT_POSITIONS}")
    if churn_guard is not None and code:
        churn = churn_guard.check(code, session.now.timestamp())
        if churn.get("blocked"):
            return reject(REJECT_CHURN, churn.get("reason") or "단시간 주문·취소 반복 쿨다운")
    if call_limiter is not None:
        lim = call_limiter.check(session.now.timestamp())
        if lim.get("blocked"):
            return reject(REJECT_API_LIMIT,
                          f"{lim.get('reason')} (재시도 {lim.get('retry_after_sec')}초 후)")
    if quote is None:
        return reject(REJECT_INVALID_QUOTE, "시세 없음(fail-closed)")

    # VI(정적·동적)·단일가매매 상태면 신규 진입 금지(2026-12-02 챗GPT 지적).
    #  상태를 확인할 수 없으면 REQUIRE_VI_VERIFICATION(기본 True)에 따라 fail-closed로 막는다.
    vi = detect_vi_state(getattr(quote, "vi_state", None))
    if vi["active"]:
        return reject(REJECT_VI, vi["reason"])
    if vi["unknown"] and REQUIRE_VI_VERIFICATION:
        return reject(REJECT_VI, vi["reason"])

    # ETF/ETN은 장외(애프터마켓) 거래가 제한됨 → 진입 대상에서 제외
    product = quote.is_etf_or_etn
    if product is None:
        if REQUIRE_PRODUCT_CLASSIFICATION:
            return reject(REJECT_PRODUCT, "ETF/ETN 여부 미확인(fail-closed)")
    elif product:
        return reject(REJECT_PRODUCT,
                      f"ETF/ETN 종목({quote.name or code}) — 장외 거래 제한으로 제외")

    now_ts = session.now.timestamp()
    if quote.quote_ts is None:
        return reject(REJECT_STALE, "시세 수신 시각 미확인(fail-closed)")
    age = now_ts - float(quote.quote_ts)
    if age < -1.0 or age > MAX_QUOTE_AGE_SEC:
        return reject(REJECT_STALE, f"시세 지연 {age:.1f}초 (허용 {MAX_QUOTE_AGE_SEC:.1f}초)")
    if quote.last_trade_ts is None:
        return reject(REJECT_STALE, "최근 체결 시각 미확인(fail-closed)")
    gap = now_ts - float(quote.last_trade_ts)
    if gap < -1.0 or gap > MAX_TRADE_GAP_SEC:
        return reject(REJECT_STALE, f"체결 공백 {gap:.0f}초 (허용 {MAX_TRADE_GAP_SEC}초)")

    if not is_valid_price(quote.bid1) or not is_valid_price(quote.ask1):
        return reject(REJECT_INVALID_QUOTE, "매수1/매도1 호가 비정상(0·NaN·Inf·누락)")
    if len(quote.bid_qty) < 5 or len(quote.ask_qty) < 5:
        return reject(REJECT_INVALID_QUOTE, "매수·매도 1~5호가 잔량 미확인(fail-closed)")
    if quote.bid_qty[0] <= 0 or quote.ask_qty[0] <= 0:
        return reject(REJECT_ONE_SIDED,
                      f"한쪽 호가만 존재(매수1 잔량 {quote.bid_qty[0]:.0f}·매도1 잔량 {quote.ask_qty[0]:.0f})")

    if not is_valid_price(quote.last):
        return reject(REJECT_INVALID_QUOTE, f"현재가 비정상({quote.last!r})")
    if quote.last < MIN_PRICE_KRW:
        return reject(REJECT_PRICE, f"현재가 {quote.last:,.0f}원 < 최소 {MIN_PRICE_KRW:,}원")

    change = _num(quote.change_pct)
    if change is None:
        return reject(REJECT_INVALID_QUOTE, f"등락률 비정상({quote.change_pct!r})")
    if change > MAX_CHANGE_PCT:
        return reject(REJECT_OVERHEAT, f"당일 {change:+.2f}% > 상한 +{MAX_CHANGE_PCT:.1f}% (급등 추격 금지)")
    if change < MIN_CHANGE_PCT:
        return reject(REJECT_OVERHEAT, f"당일 {change:+.2f}% < 하한 +{MIN_CHANGE_PCT:.1f}% (상승 모멘텀 없음)")

    pull = pullback_from_high_pct(quote)
    if pull is None:
        return reject(REJECT_INVALID_QUOTE, "고가/현재가로 눌림을 계산할 수 없음")
    if pull > PULLBACK_MAX_PCT:
        return reject(REJECT_PULLBACK,
                      f"고점 대비 {pull:+.2f}% (≤ {PULLBACK_MAX_PCT:.1f}% 눌림 필요 — 고점 추격 금지)")
    if pull < PULLBACK_MIN_PCT:
        return reject(REJECT_PULLBACK, f"고점 대비 {pull:+.2f}% (< {PULLBACK_MIN_PCT:.1f}% — 과도한 이탈)")

    if quote.regular_close is None:
        return reject(REJECT_GAP, "정규장 종가 미확인(fail-closed)")
    gap_pct = (quote.last - quote.regular_close) / quote.regular_close * 100.0
    if abs(gap_pct) > MAX_REGULAR_CLOSE_GAP_PCT:
        return reject(REJECT_GAP, f"정규장 종가 대비 {gap_pct:+.2f}% (허용 ±{MAX_REGULAR_CLOSE_GAP_PCT:.1f}%)")

    if quote.session_open is None:
        return reject(REJECT_SESSION_RUNUP, "장외 세션 시작가 미확인(fail-closed)")
    runup = (quote.last - quote.session_open) / quote.session_open * 100.0
    if abs(runup) > MAX_SESSION_RUNUP_PCT:
        return reject(REJECT_SESSION_RUNUP,
                      f"세션 시작가 대비 {runup:+.2f}% (허용 ±{MAX_SESSION_RUNUP_PCT:.1f}%)")

    if quote.cum_value_krw is None:
        return reject(REJECT_VALUE, "누적 거래대금 필드 없음(fail-closed)")
    if quote.cum_value_krw < MIN_CUM_TRADING_VALUE_KRW:
        return reject(REJECT_VALUE,
                      f"누적 거래대금 {quote.cum_value_krw / 1e8:.0f}억 < 하한 {MIN_CUM_TRADING_VALUE_KRW / 1e8:.0f}억")
    if quote.session_value_krw is None:
        if REQUIRE_SESSION_TURNOVER:
            return reject(REJECT_SESSION_VALUE, "장외 거래대금 미확인(fail-closed)")
    elif quote.session_value_krw < MIN_SESSION_TURNOVER_KRW:
        return reject(REJECT_SESSION_VALUE,
                      f"장외 거래대금 {quote.session_value_krw / 1e8:.1f}억 < 하한 {MIN_SESSION_TURNOVER_KRW / 1e8:.0f}억")

    if quote.recent_trade_count is None:
        if REQUIRE_RECENT_TRADE_COUNT:
            return reject(REJECT_RECENT_TRADES, "최근 체결 건수 미확인(fail-closed)")
    elif quote.recent_trade_count < MIN_RECENT_TRADES:
        return reject(REJECT_RECENT_TRADES,
                      f"최근 체결 {quote.recent_trade_count}건 < 하한 {MIN_RECENT_TRADES}건 (단일 체결 오신호)")

    spread = spread_pct(quote)
    if spread is None:
        return reject(REJECT_INVALID_QUOTE, "매수1/매도1 호가 역전·비정상 → 스프레드 계산 불가")
    if spread > SPREAD_MAX_PCT:
        return reject(REJECT_SPREAD, f"스프레드 {spread:.3f}% > 상한 {SPREAD_MAX_PCT:.2f}%")

    depth = bid_depth_1_3(quote)
    if depth is None:
        return reject(REJECT_DEPTH, "매수 1~3호가 잔량 미확인")
    depth_qty, depth_value = depth
    if depth_qty < MIN_BID_DEPTH_QTY_1_3:
        return reject(REJECT_DEPTH, f"매수 1~3호가 {depth_qty:.0f}주 < 하한 {MIN_BID_DEPTH_QTY_1_3}주")
    if depth_value < MIN_BID_DEPTH_VALUE_KRW_1_3:
        return reject(REJECT_DEPTH, f"매수 1~3호가 {depth_value:,.0f}원 < 하한 {MIN_BID_DEPTH_VALUE_KRW_1_3:,}원")

    wall = is_sell_wall(quote)
    if wall is None:
        return reject(REJECT_WALL, "매도·매수 1~5호가 잔량 미확인 → 매도벽 판단 불가")
    if wall:
        sums = depth_sums_1_5(quote) or (0.0, 0.0)
        return reject(REJECT_WALL, f"매도 1~5호가 {sums[0]:.0f}주 > 매수 {sums[1]:.0f}주 × {SELL_WALL_RATIO}")

    limit_price = compute_limit_price(quote)
    if limit_price <= 0:
        return reject(REJECT_INVALID_QUOTE, "지정가 계산 실패(호가 단위 정렬 불가)")
    qty = compute_order_qty(limit_price, budget)
    if qty <= 0:
        return reject(REJECT_BUDGET, f"예산 {budget:,}원으로 {limit_price:,}원 1주 미만")

    notional = limit_price * qty
    ask_depth = ask_depth_1_3(quote)
    ask_value = ask_depth[1] if ask_depth else 0.0
    if notional > depth_value * MAX_ORDER_TO_DEPTH_RATIO:
        return reject(REJECT_ORDER_DEPTH,
                      f"주문 {notional:,}원 > 매수 1~3호가 잔량 {depth_value:,.0f}원 × {MAX_ORDER_TO_DEPTH_RATIO}")
    if ask_value <= 0:
        return reject(REJECT_ORDER_DEPTH, "매도 1~3호가 잔량 미확인(fail-closed)")
    if notional > ask_value * MAX_ORDER_TO_DEPTH_RATIO:
        return reject(REJECT_ORDER_DEPTH,
                      f"주문 {notional:,}원 > 매도 1~3호가 잔량 {ask_value:,.0f}원 × {MAX_ORDER_TO_DEPTH_RATIO}")

    return EntryDecision(True, code, REJECT_OK,
                         f"진입 가능: {limit_price:,}원 × {qty}주 ({notional:,}원)",
                         limit_price=limit_price, qty=qty)


# =========================================================================
# 6. 리스크 상태 (당일 중단·손절 집계·비상정지)
# =========================================================================


@dataclass
class SessionRiskState:
    """장외 세션 리스크 상태. 날짜가 바뀌면 일일 집계만 초기화된다(비상정지는 유지)."""

    trade_date: str = ""
    entries: int = 0
    stop_losses: int = 0
    realized_pnl_krw: float = 0.0
    quote_failures: int = 0
    halted: bool = False
    halt_reason: str = ""
    emergency_stop: bool = False
    emergency_reason: str = ""

    def roll_day(self, now: datetime | None = None) -> bool:
        """날짜가 바뀌었으면 일일 집계를 초기화하고 True. 비상정지는 해제하지 않는다."""
        today = to_kst(now).date().isoformat()
        if self.trade_date == today:
            return False
        self.trade_date = today
        self.entries = 0
        self.stop_losses = 0
        self.realized_pnl_krw = 0.0
        self.quote_failures = 0
        if not self.emergency_stop:
            self.halted = False
            self.halt_reason = ""
        return True

    def halt(self, reason: str) -> None:
        self.halted = True
        self.halt_reason = str(reason)

    def trigger_emergency_stop(self, reason: str) -> None:
        """비상정지: 신규 진입 즉시 차단 + 미체결 일괄 취소 대상."""
        self.emergency_stop = True
        self.emergency_reason = str(reason)
        self.halted = True
        self.halt_reason = f"비상정지: {reason}"

    def clear_emergency_stop(self) -> None:
        self.emergency_stop = False
        self.emergency_reason = ""
        self.halted = False
        self.halt_reason = ""

    def can_open(self, open_positions: int = 0) -> tuple[bool, str]:
        """신규 진입 가능 여부 (이유 코드는 REJECT_*)."""
        if self.emergency_stop:
            return False, REJECT_EMERGENCY
        if self.halted:
            return False, REJECT_HALT
        if self.quote_failures >= MAX_QUOTE_FAILURES:
            return False, REJECT_HALT
        if int(open_positions) >= MAX_CONCURRENT_POSITIONS:
            return False, REJECT_MAX_POS
        return True, REJECT_OK

    def register_quote_failure(self) -> int:
        """시세 실패 카운터. 한도 도달 시 can_open이 진입을 막고, 정상 시세가 오면 풀린다."""
        self.quote_failures += 1
        return self.quote_failures

    def register_quote_success(self) -> None:
        self.quote_failures = 0

    def register_entry(self) -> None:
        self.entries += 1

    def register_exit(self, pnl_pct: float, pnl_krw: float, now: datetime | None = None) -> dict:
        """청산 1건을 집계한다. 손절 1회 또는 누적 손실 한도에서 당일 중단."""
        self.roll_day(now)
        pnl_pct_v = _num(pnl_pct)
        pnl_krw_v = _num(pnl_krw) or 0.0
        self.realized_pnl_krw += float(pnl_krw_v)
        out = {"stop_loss": False, "halted": self.halted, "reason": self.halt_reason}
        if pnl_pct_v is not None and pnl_pct_v <= STOP_LOSS_PCT:
            self.stop_losses += 1
            out["stop_loss"] = True
            if self.stop_losses >= MAX_SESSION_STOP_LOSSES:
                self.halt(f"당일 손절 {self.stop_losses}회 — 장외 매매 중단")
        if self.realized_pnl_krw <= MAX_SESSION_LOSS_KRW and not self.halted:
            self.halt(f"당일 누적 손실 {self.realized_pnl_krw:,.0f}원 ≤ {MAX_SESSION_LOSS_KRW:,}원")
        out["halted"] = self.halted
        out["reason"] = self.halt_reason
        return out


def is_flatten_window(session: SessionInfo) -> bool:
    """장외 세션의 청산 전용 구간(프리마켓 08:45~08:50·애프터마켓 19:45~20:00)인지."""
    return (session.session in (SESSION_PREMARKET, SESSION_AFTERHOURS)
            and session.phase == PHASE_FLATTEN)


def flatten_overdue_reason(session: SessionInfo) -> str:
    """청산 구간을 놓친 뒤인지 판정한다(빈 문자열 = 아직 놓친 것이 아님).

    청산 창을 놓치고 마감 이후(20:00 이후·08:50 이후)나 주말·프리마켓 시작 전이 되었는데도
    보유 포지션이 남아 있는 상황을 '침묵'시키지 않기 위한 판정이다.
    """
    if is_flatten_window(session):
        return ""
    now = session.now
    if now.weekday() >= 5:
        return (f"주말({_WEEKDAY_KR[now.weekday()]}요일) — 장외 청산 불가, "
                f"다음 거래일 시작과 동시에 정리 필요")
    t = now.time()
    if t < PREMARKET_ENTRY_START:
        return (f"프리마켓 시작 전({PREMARKET_ENTRY_START.strftime('%H:%M')} 이전) — "
                f"미청산 포지션 보유 중, 프리마켓 시작과 동시에 정리 필요")
    if PREMARKET_END <= t < AFTERHOURS_ENTRY_START:
        return (f"프리마켓 종료({PREMARKET_END.strftime('%H:%M')}) 이후 — "
                f"정규장·애프터마켓에서 정리해야 하는 미청산 포지션")
    if t >= AFTERHOURS_END:
        return (f"애프터마켓 종료({AFTERHOURS_END.strftime('%H:%M')}) 이후 — 청산 창을 놓침, "
                f"다음 거래일 프리마켓({PREMARKET_ENTRY_START.strftime('%H:%M')}) 시작과 동시에 정리 필요")
    return ""


def evaluate_exit(pnl_pct: float, now: datetime | None = None,
                  session: SessionInfo | None = None) -> dict:
    """보유 포지션 청산 판정. 손절 → 세션 종료 정리 → 익절 순서.

    손익을 계산할 수 없더라도(시세·평단 불명) 세션 마감/청산 구간이면
    **마감 청산 판정을 건너뛰지 않는다**(hold로 침묵하지 않음).
    """
    session = session or classify_session(now)
    p = _num(pnl_pct)
    overdue = flatten_overdue_reason(session)
    closing = is_flatten_window(session) or bool(overdue)
    why = session.reason if is_flatten_window(session) else overdue
    if p is None:
        if closing:
            return {"action": "exit", "reason": "session_end", "pnl_unknown": True,
                    "overdue": bool(overdue),
                    "detail": f"{why} → 손익 계산 불가하지만 마감 청산(수동 확인 후 전량 정리)"}
        return {"action": "hold", "reason": "pnl_unknown", "detail": "손익 계산 불가 → 청산 판단 보류"}
    if p <= STOP_LOSS_PCT:
        return {"action": "exit", "reason": "stop_loss",
                "detail": f"{p:+.2f}% ≤ 손절 {STOP_LOSS_PCT:.1f}% → 전량 손절"}
    if closing:
        return {"action": "exit", "reason": "session_end", "overdue": bool(overdue),
                "detail": f"{why} → 미청산 포지션 전량 정리"}
    if p >= TAKE_PROFIT_PCT:
        return {"action": "exit", "reason": "take_profit",
                "detail": f"{p:+.2f}% ≥ 익절 {TAKE_PROFIT_PCT:.1f}% → 전량 익절"}
    return {"action": "hold", "reason": "hold", "detail": f"{p:+.2f}% 보유 유지"}


# =========================================================================
# 7. 주문 상태 머신 (5번) + 미체결 관리
# =========================================================================

ORDER_SUBMITTING = "SUBMITTING"
ORDER_PENDING = "PENDING"
ORDER_PARTIAL = "PARTIAL"
ORDER_FILLED = "FILLED"
ORDER_CANCELING = "CANCELING"
ORDER_CANCELED = "CANCELED"
ORDER_REJECTED = "REJECTED"

OPEN_ORDER_STATES = frozenset({ORDER_SUBMITTING, ORDER_PENDING, ORDER_PARTIAL, ORDER_CANCELING})
TERMINAL_ORDER_STATES = frozenset({ORDER_FILLED, ORDER_CANCELED, ORDER_REJECTED})

ORDER_ACCEPT = "ACCEPT"
ORDER_REJECT = "REJECT"
ORDER_FILL = "FILL"
ORDER_PARTIAL_FILL = "PARTIAL_FILL"
ORDER_CANCEL_REQUEST = "CANCEL_REQUEST"
ORDER_CANCEL_CONFIRM = "CANCEL_CONFIRM"
ORDER_CANCEL_REJECT = "CANCEL_REJECT"

# (상태, 이벤트) → 다음 상태. 정의되지 않은 조합은 잘못된 전이로 본다.
ORDER_TRANSITIONS = {
    (ORDER_SUBMITTING, ORDER_ACCEPT): ORDER_PENDING,
    (ORDER_SUBMITTING, ORDER_REJECT): ORDER_REJECTED,
    (ORDER_SUBMITTING, ORDER_FILL): ORDER_FILLED,
    (ORDER_SUBMITTING, ORDER_PARTIAL_FILL): ORDER_PARTIAL,
    (ORDER_SUBMITTING, ORDER_CANCEL_REQUEST): ORDER_CANCELING,
    (ORDER_PENDING, ORDER_PARTIAL_FILL): ORDER_PARTIAL,
    (ORDER_PENDING, ORDER_FILL): ORDER_FILLED,
    (ORDER_PENDING, ORDER_CANCEL_REQUEST): ORDER_CANCELING,
    (ORDER_PENDING, ORDER_REJECT): ORDER_REJECTED,
    (ORDER_PARTIAL, ORDER_PARTIAL_FILL): ORDER_PARTIAL,
    (ORDER_PARTIAL, ORDER_FILL): ORDER_FILLED,
    (ORDER_PARTIAL, ORDER_CANCEL_REQUEST): ORDER_CANCELING,
    (ORDER_CANCELING, ORDER_CANCEL_CONFIRM): ORDER_CANCELED,
    (ORDER_CANCELING, ORDER_PARTIAL_FILL): ORDER_CANCELING,
    (ORDER_CANCELING, ORDER_FILL): ORDER_FILLED,
}


def is_open_order(state) -> bool:
    return str(state) in OPEN_ORDER_STATES


def is_terminal_order(state) -> bool:
    return str(state) in TERMINAL_ORDER_STATES


def apply_order_event(state, event, *, filled_qty: int = 0) -> str:
    """주문 상태 전이. 정의되지 않은 전이(예: FILLED→CANCEL_REQUEST)는 ValueError."""
    key = (str(state), str(event))
    if key == (ORDER_CANCELING, ORDER_CANCEL_REJECT):
        # 취소 거절: 부분체결이 있으면 PARTIAL, 없으면 PENDING으로 돌아간다
        return ORDER_PARTIAL if int(filled_qty or 0) > 0 else ORDER_PENDING
    if key not in ORDER_TRANSITIONS:
        raise ValueError(f"허용되지 않는 주문 상태 전이: {state} + {event}")
    return ORDER_TRANSITIONS[key]


def is_duplicate_order(code, intent_id, orders) -> tuple[bool, str]:
    """동일 종목·동일 의도 중복 주문 재전송 차단.

    orders: {"code","intent_id","state"} dict(또는 같은 키를 가진 객체)의 목록.
    - 같은 종목에 미종결 주문(SUBMITTING/PENDING/PARTIAL/CANCELING)이 있으면 차단
    - 같은 종목·같은 intent_id가 종결 상태로 남아 있어도 재전송 차단
    """
    c = str(code or "")
    intent = str(intent_id or "")
    for o in orders or []:
        oc = str(_order_field(o, "code") or "")
        if oc != c:
            continue
        st = str(_order_field(o, "state") or "")
        oi = str(_order_field(o, "intent_id") or "")
        if st in OPEN_ORDER_STATES:
            return True, f"미종결 주문 존재({st}) — 재전송 금지"
        if intent and oi == intent:
            return True, f"동일 의도({intent})가 이미 {st} 상태 — 재전송 금지"
    return False, ""


@dataclass
class PendingOrder:
    """장외 미체결 주문 추적용(호출자가 보관). 시장가는 이 구조로 만들 수 없다."""

    code: str
    side: str
    qty: int
    limit_price: int
    created_ts: float
    filled_qty: int = 0
    order_no: str = ""
    state: str = ORDER_SUBMITTING
    intent_id: str = ""
    cancel_requested_ts: float | None = None


def _order_field(order, name, default=None):
    if isinstance(order, dict):
        return order.get(name, default)
    return getattr(order, name, default)


class OrderChurnGuard:
    """종목별 단시간 주문 제출·취소 반복 제한(시세조종·시장질서 교란 리스크 방지).

    - 최근 `window_sec`(기본 10분) 안의 주문·취소 이벤트가 `max_events`(기본 5)를 **초과**하면
      해당 종목을 `cooldown_sec`(기본 30분) 동안 신규 진입에서 제외한다.
    - 이벤트 기록 시각은 호출자가 넘긴다(테스트·재시작 대사에 유리).
    """

    def __init__(self, window_sec: float = CHURN_WINDOW_SEC,
                 max_events: int = MAX_CHURN_EVENTS_PER_STOCK,
                 cooldown_sec: float = CHURN_COOLDOWN_SEC):
        window = _num(window_sec)
        cooldown = _num(cooldown_sec)
        if window is None or window <= 0:
            raise ValueError(f"churn window는 0보다 커야 함: {window_sec!r}")
        if cooldown is None or cooldown < 0:
            raise ValueError(f"churn cooldown은 0 이상: {cooldown_sec!r}")
        if not isinstance(max_events, int) or isinstance(max_events, bool) or max_events <= 0:
            raise ValueError(f"churn max_events는 1 이상 정수: {max_events!r}")
        self.window_sec = float(window)
        self.max_events = int(max_events)
        self.cooldown_sec = float(cooldown)
        self.events: dict[str, list[float]] = {}
        self.cooldowns: dict[str, float] = {}

    def _prune(self, code: str, now_ts: float) -> None:
        cutoff = now_ts - self.window_sec
        self.events[code] = [t for t in self.events.get(code, []) if t > cutoff]

    def events_in_window(self, code, now_ts: float | None = None) -> int:
        now_ts = float(now_ts if now_ts is not None else datetime.now(tz=KST).timestamp())
        code = str(code)
        self._prune(code, now_ts)
        return len(self.events.get(code, []))

    def check(self, code, now_ts: float | None = None) -> dict:
        """현재 진입 가능 여부. 쿨다운 중이면 blocked=True."""
        now_ts = float(now_ts if now_ts is not None else datetime.now(tz=KST).timestamp())
        code = str(code)
        until = self.cooldowns.get(code)
        if until is not None:
            if now_ts < until:
                return {"blocked": True, "count": self.events_in_window(code, now_ts),
                        "retry_after_sec": round(until - now_ts, 1),
                        "reason": f"{code} 주문·취소 반복 쿨다운(남은 {until - now_ts:.0f}초)"}
            self.cooldowns.pop(code, None)
        return {"blocked": False, "count": self.events_in_window(code, now_ts),
                "retry_after_sec": 0.0, "reason": ""}

    def record(self, code, now_ts: float | None = None, kind: str = "order") -> dict:
        """주문 제출/취소 1건을 기록하고, 한도를 넘었으면 쿨다운을 건다."""
        now_ts = float(now_ts if now_ts is not None else datetime.now(tz=KST).timestamp())
        code = str(code)
        self._prune(code, now_ts)
        self.events[code].append(now_ts)
        count = len(self.events[code])
        if count > self.max_events:
            self.cooldowns[code] = now_ts + self.cooldown_sec
            return {"blocked": True, "count": count, "kind": str(kind),
                    "retry_after_sec": round(self.cooldown_sec, 1),
                    "reason": (f"{code} {self.window_sec / 60:.0f}분 내 주문·취소 {count}회 > "
                               f"{self.max_events}회 → {self.cooldown_sec / 60:.0f}분 쿨다운")}
        return {"blocked": False, "count": count, "kind": str(kind),
                "retry_after_sec": 0.0, "reason": ""}


def validate_cancel_timeout(sec: float) -> int:
    """취소 타임아웃은 60~120초만 허용한다(범위 밖은 설정 오류)."""
    v = _num(sec)
    if v is None or v < CANCEL_UNFILLED_MIN_SEC or v > CANCEL_UNFILLED_MAX_SEC:
        raise ValueError(
            f"미체결 취소 타임아웃은 {CANCEL_UNFILLED_MIN_SEC}~{CANCEL_UNFILLED_MAX_SEC}초만 허용: {sec!r}")
    return int(v)


def plan_unfilled_order(order, now_ts: float | None = None,
                        session: SessionInfo | None = None,
                        timeout_sec: int = CANCEL_UNFILLED_SEC,
                        cancel_available: bool = True) -> dict:
    """미체결 주문의 다음 행동을 정한다.

    action:
      done          잔량 0(체결 완료)
      wait          타임아웃 전
      cancel        취소 요청 시점(타임아웃 도달 또는 청산·마감 구간)
      await_cancel  취소 요청 후 확인 대기(유예 15초)
      escalate      취소 확인 실패·취소 경로 없음 → 계좌 미체결 대사/수동 확인
    """
    timeout = validate_cancel_timeout(timeout_sec)
    now_ts = float(now_ts if now_ts is not None else datetime.now(tz=KST).timestamp())
    qty = int(_order_field(order, "qty", 0) or 0)
    filled = int(_order_field(order, "filled_qty", 0) or 0)
    created = float(_order_field(order, "created_ts", now_ts) or now_ts)
    cancel_req = _order_field(order, "cancel_requested_ts", None)
    remaining = qty - filled
    if remaining <= 0:
        return {"action": "done", "remaining": 0, "elapsed": max(0.0, now_ts - created),
                "reason": "체결 완료"}
    elapsed = max(0.0, now_ts - created)
    session = session or classify_session()
    in_closing = session.phase in (PHASE_NO_ENTRY, PHASE_FLATTEN) or session.phase == PHASE_CLOSED

    if cancel_req is not None:
        waited = max(0.0, now_ts - float(cancel_req))
        if waited >= CANCEL_CONFIRM_GRACE_SEC:
            return {"action": "escalate", "remaining": remaining, "elapsed": elapsed,
                    "reason": f"취소 요청 후 {waited:.0f}초 확인 실패 → 계좌 미체결 대사 필요"}
        return {"action": "await_cancel", "remaining": remaining, "elapsed": elapsed,
                "reason": "취소 확인 대기"}
    if elapsed >= timeout or in_closing:
        if not cancel_available:
            return {"action": "escalate", "remaining": remaining, "elapsed": elapsed,
                    "reason": "취소 경로 미확인 → 계좌 미체결 조회로 확인하고 수동 정리"}
        why = "청산·마감 구간 진입" if in_closing else f"미체결 {elapsed:.0f}초 ≥ {timeout}초"
        return {"action": "cancel", "remaining": remaining, "elapsed": elapsed,
                "reason": f"{why} → 잔량 {remaining}주 취소"}
    return {"action": "wait", "remaining": remaining, "elapsed": elapsed,
            "reason": f"미체결 {elapsed:.0f}초 < {timeout}초"}


def plan_session_flatten(holdings: dict, now: datetime | None = None, *,
                         policy: str = OVERNIGHT_POLICY_FLATTEN,
                         pending_buy_codes: set | None = None) -> dict:
    """청산 구간에서 보유·미체결을 정리하는 계획을 만든다.

    청산 창(19:45~20:00 등)을 놓쳐 마감 이후가 되었더라도 **보유 포지션이 남아 있으면 침묵하지 않고**
    `force_exit`(다음 장 시작과 동시에 강제정리) 계획을 내놓는다.
    holdings: {code: {"qty": int, "avg_price": float, "last": float}}
    action type: cancel(매수 미체결 취소) / sell(전량 매도) / hold(오버나잇 유지) /
                 force_exit(청산 창 경과 — 강제정리 필요) / manual(시세 미확인)
    """
    session = classify_session(now)
    actions: list[dict] = []
    flatten = is_flatten_window(session)
    overdue = flatten_overdue_reason(session)
    if not flatten and not overdue:
        return {"session": session.as_dict(), "actions": actions, "overdue": False,
                "note": f"청산 구간 아님({session.reason})"}
    pending = set(pending_buy_codes or ())
    remaining_qty = 0
    for code, info in (holdings or {}).items():
        info = info if isinstance(info, dict) else {}
        qty = int(info.get("qty") or 0)
        if qty <= 0:
            continue
        base = {"code": code, "qty": qty}
        if overdue:
            base["overdue"] = True
        if code in pending:
            actions.append({**base, "type": "cancel", "reason": "매수 미체결 취소 후 청산"})
        avg = _num(info.get("avg_price"))
        last = _num(info.get("last"))
        if avg is None or avg <= 0 or last is None or last <= 0:
            reason = "시세·평단 미확인 → 지정가 계산 불가, 수동 정리 필요"
            if overdue:
                reason += f" / {overdue}"
            actions.append({**base, "type": "manual", "reason": reason})
            remaining_qty += qty
            continue
        pnl_pct = (last - avg) / avg * 100.0
        if policy == OVERNIGHT_POLICY_SWING and pnl_pct >= OVERNIGHT_MIN_NET_PCT:
            reason = f"오버나잇 정책: {pnl_pct:+.2f}% ≥ +{OVERNIGHT_MIN_NET_PCT:.1f}%"
            if overdue:
                reason += " (청산 창은 경과했으나 정책상 유지)"
            actions.append({**base, "type": "hold", "reason": reason})
            continue
        if overdue:
            actions.append({**base, "type": "force_exit",
                            "reason": f"청산 창 경과 — {overdue} / 평가 {pnl_pct:+.2f}%"})
        else:
            actions.append({**base, "type": "sell", "reason": f"당일 정리: {pnl_pct:+.2f}%"})
        remaining_qty += qty
    out = {"session": session.as_dict(), "actions": actions, "overdue": bool(overdue),
           "note": ""}
    if overdue and actions:
        out["note"] = f"{overdue} — 미청산 {remaining_qty}주, 다음 장 시작 즉시 정리 필요"
        out["escalate"] = True
        out["remaining_qty"] = remaining_qty
    return out


# =========================================================================
# 8. NH 오픈API 연동 (실전 접목 전 확인 항목 분리)
# =========================================================================

QUOTE_ENDPOINT = "/krstock/quote/v1/currentPrice"
ORDER_BUY_ENDPOINT = "/krstock/order/v1/cashBuy"
ORDER_SELL_ENDPOINT = "/krstock/order/v1/cashSell"

# --- 아래 값들은 **실응답으로 확인되지 않았다**. 추측해서 실전에 쓰지 말 것. ---
NXT_MARKET_CD = os.getenv("NXT_MARKET_CD", "NXT").strip().upper()   # rmt_mkt_cd 후보: "NXT"/"SOR"/"KRX"
NXT_SOR_MKT_SLI_YN = os.getenv("NXT_SOR_SLIPPAGE_YN", "N").strip().upper()
NXT_ORDER_PRICE_TYPE_LIMIT = "01"     # nmn_pr_tp_cd: 01 지정가(정규장 봇과 동일)
NXT_ORDER_CONDITION_CD = "00"         # orr_cnd_dit_cd
NXT_ORDER_DIVISION_CD = "00"          # ssl_nmn_pr_dit_cd
NXT_CANCEL_ENDPOINT = os.getenv("NXT_CANCEL_ENDPOINT", "").strip()   # 비어 있으면 취소 요청 불가

# 세션별 불변 정책(정규장/프리마켓/애프터마켓/휴장).
# 거래소 코드·가격유형은 위 NXT_* 상수(실응답 확인 전)를 그대로 쓴다.
SESSION_SPECS: dict[str, SessionSpec] = {
    "regular": SessionSpec(
        name="regular", label="정규장", entry_start=dtime(9, 0), entry_end=dtime(15, 30),
        flatten_start=None, end=dtime(15, 30),
        market_order_ok=True, allow_new_orders=True, allow_cancel=True,
        price_type_cd=NXT_ORDER_PRICE_TYPE_LIMIT, market_cd="KRX", view_main_yn="Y",
        extra_params=(("sor_mkt_sli_yn", "N"),),
    ),
    SESSION_PREMARKET: SessionSpec(
        name=SESSION_PREMARKET, label="프리마켓",
        entry_start=PREMARKET_ENTRY_START, entry_end=PREMARKET_ENTRY_END,
        flatten_start=PREMARKET_FLATTEN_START, end=PREMARKET_END,
        market_order_ok=False, allow_new_orders=True, allow_cancel=True,
        price_type_cd=NXT_ORDER_PRICE_TYPE_LIMIT, market_cd=NXT_MARKET_CD, view_main_yn="N",
        extra_params=(("sor_mkt_sli_yn", NXT_SOR_MKT_SLI_YN),),
    ),
    SESSION_AFTERHOURS: SessionSpec(
        name=SESSION_AFTERHOURS, label="애프터마켓",
        entry_start=AFTERHOURS_ENTRY_START, entry_end=AFTERHOURS_LAST_ENTRY,
        flatten_start=FLATTEN_START, end=AFTERHOURS_END,
        market_order_ok=False, allow_new_orders=True, allow_cancel=True,
        price_type_cd=NXT_ORDER_PRICE_TYPE_LIMIT, market_cd=NXT_MARKET_CD, view_main_yn="N",
        extra_params=(("sor_mkt_sli_yn", NXT_SOR_MKT_SLI_YN),),
    ),
    SESSION_CLOSED: SessionSpec(
        name=SESSION_CLOSED, label="장외 아님", entry_start=None, entry_end=None,
        flatten_start=None, end=None,
        market_order_ok=False, allow_new_orders=False, allow_cancel=True,
        price_type_cd=NXT_ORDER_PRICE_TYPE_LIMIT, market_cd=NXT_MARKET_CD, view_main_yn="N",
    ),
}

# NH Namuh PLUG 호출 속도 제한(초당 4회 → 안전 마진 85% 적용해 3회/초로 운용)
NH_MAX_CALLS_PER_SEC = 4
CALL_SAFETY_FACTOR = 0.85
API_ERROR_COOLDOWN_SEC = 60


class CallLimiter:
    """NH API 호출 속도 제한 + 오류(429 등) 시 신규 진입 차단(Fail-Safe).

    - 초당 `max_calls_per_sec × safety`(기본 3.4 → 3회)만 허용, 호출 간 최소 간격 유지
    - `note_response`/`note_exception`이 429·호출제한 응답을 보면 `cooldown_sec`(기본 60초) 동안 blocked
    - 실제 sleep은 `sleep_fn`을 주입했을 때만 한다(테스트·단일 스레드 운용 고려)
    """

    def __init__(self, max_calls_per_sec: float = NH_MAX_CALLS_PER_SEC,
                 safety: float = CALL_SAFETY_FACTOR,
                 cooldown_sec: float = API_ERROR_COOLDOWN_SEC,
                 clock=None, sleep_fn=None):
        maxv = _num(max_calls_per_sec)
        saf = _num(safety)
        cool = _num(cooldown_sec)
        if maxv is None or maxv <= 0:
            raise ValueError(f"max_calls_per_sec는 0보다 커야 함: {max_calls_per_sec!r}")
        if saf is None or not (0 < saf <= 1):
            raise ValueError(f"safety는 (0, 1] 범위: {safety!r}")
        if cool is None or cool < 0:
            raise ValueError(f"cooldown_sec는 0 이상: {cooldown_sec!r}")
        self.max_calls_per_sec = float(maxv)
        self.safety = float(saf)
        self.allowed_per_sec = max(1, int(maxv * saf))
        self.min_interval = 1.0 / (maxv * saf)
        self.cooldown_sec = float(cool)
        self.clock = clock or (lambda: time.time())
        self.sleep_fn = sleep_fn
        self.calls: list[float] = []
        self.tripped_until = 0.0
        self.trip_reason = ""

    def _now(self, now=None) -> float:
        return float(now if now is not None else self.clock())

    def _prune(self, now: float) -> None:
        self.calls = [t for t in self.calls if now - t < 1.0]

    def wait_time(self, now=None) -> float:
        """지금 호출하면 얼마나 기다려야 하는지(초). 0이면 바로 호출 가능."""
        now = self._now(now)
        self._prune(now)
        if len(self.calls) >= self.allowed_per_sec:
            return max(0.0, self.calls[0] + 1.0 - now)
        if self.calls:
            return max(0.0, self.calls[-1] + self.min_interval - now)
        return 0.0

    def acquire(self, now=None, sleep=None) -> float:
        """호출 슬롯을 얻는다. 대기가 필요하고 sleep이 꺼져 있으면 기다릴 초를 돌려준다(기록 안 함)."""
        now = self._now(now)
        wait = self.wait_time(now)
        do_sleep = (self.sleep_fn is not None) if sleep is None else bool(sleep)
        if wait > 0 and not do_sleep:
            return wait
        if wait > 0 and self.sleep_fn is not None:
            self.sleep_fn(wait)
            now += wait
            self._prune(now)
        self.calls.append(now)
        return 0.0

    def trip(self, reason: str, now=None) -> None:
        now = self._now(now)
        self.tripped_until = now + self.cooldown_sec
        self.trip_reason = str(reason)

    def check(self, now=None) -> dict:
        now = self._now(now)
        if now < self.tripped_until:
            return {"blocked": True, "retry_after_sec": round(self.tripped_until - now, 1),
                    "reason": self.trip_reason or "API 오류 쿨다운"}
        return {"blocked": False, "retry_after_sec": 0.0, "reason": ""}

    @staticmethod
    def _looks_like_rate_limit(code: str, msg: str) -> bool:
        c = str(code or "").strip().upper()
        m = str(msg or "").lower()
        return (c in ("429", "HTTP_429", "TOO_MANY_REQUESTS")
                or "429" in c
                or "rate limit" in m
                or "too many request" in m
                or ("호출" in str(msg or "") and "제한" in str(msg or "")))

    def note_response(self, res, now=None) -> bool:
        """API 응답이 429·호출제한이면 쿨다운을 건다(True = 차단됨)."""
        if not isinstance(res, dict):
            return False
        code = str(res.get("http_status") or res.get("status_code") or res.get("rsp_cd") or "")
        msg = str(res.get("rsp_msg") or res.get("message") or "")
        if self._looks_like_rate_limit(code, msg):
            self.trip(f"API 호출 제한({code or msg})", now)
            return True
        return False

    def note_exception(self, exc, now=None) -> bool:
        """예외(HTTPError 429 등)도 쿨다운 대상."""
        status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        text = f"{type(exc).__name__}: {exc}"
        if self._looks_like_rate_limit(str(status or ""), text):
            self.trip(f"API 오류({text})", now)
            return True
        return False


def guarded_call(api_call, endpoint, payload, limiter: CallLimiter | None = None, *,
                 now=None, raise_errors: bool = False) -> dict:
    """rate limit + 429 차단을 거쳐 NH API를 호출한다.

    차단 시 실제 요청을 보내지 않고 {"blocked": True, ...}를 돌려준다.
    """
    if limiter is not None:
        chk = limiter.check(now)
        if chk["blocked"]:
            return {"blocked": True, "error": "api_rate_limited",
                    "detail": chk["reason"], "retry_after_sec": chk["retry_after_sec"]}
        wait = limiter.acquire(now)
        if wait > 0:
            return {"blocked": True, "error": "rate_limited_wait", "wait_sec": round(wait, 3),
                    "detail": f"호출 속도 제한: {wait:.2f}초 대기 필요"}
    try:
        res = api_call(endpoint, payload)
    except Exception as e:
        if limiter is not None:
            limiter.note_exception(e, now)
        if raise_errors:
            raise
        return {"blocked": False, "error": f"{type(e).__name__}: {e}", "exception": True}
    if limiter is not None:
        limiter.note_response(res, now)
    return res if isinstance(res, dict) else {"raw": res}


_DEFAULT_CALL_LIMITER: "CallLimiter | None" = None


def default_call_limiter() -> "CallLimiter":
    """모듈 기본 호출 제한기(전역 싱글턴 — 모듈 전체가 공유).

    주문·취소 전송은 `limiter`를 생략해도 반드시 이 인스턴스를 거쳐 NH 초당 호출 한도(3회/초)를 지킨다.
    실제 전송 경로이므로 필요할 때는 `time.sleep`으로 자동 대기하고, 429·호출제한 응답이 오면 60초 쿨다운을 건다.
    주문은 달리면 곧바로 나가지 않고 제한될 수 있다는 뜻이므로, 재시도는 호출자가 한다.
    """
    global _DEFAULT_CALL_LIMITER
    if _DEFAULT_CALL_LIMITER is None:
        _DEFAULT_CALL_LIMITER = CallLimiter(sleep_fn=time.sleep)
    return _DEFAULT_CALL_LIMITER


def _send_via_limiter(api_call, endpoint, payload, *, limiter: "CallLimiter | None",
                     now=None) -> dict:
    """주문·취소 전송을 `guarded_call`(CallLimiter)로만 내보내는 공통 경로.

    반환: {"blocked": True} 이면 **아무 요청도 나가지 않음**(재시도 가능),
          {"exception": True} 이면 요청이 나갔을 수 있음(접수 불명 → 잠금 유지),
          그 밖은 브로커 응답 dict.
    """
    lim = limiter if limiter is not None else default_call_limiter()
    return guarded_call(api_call, endpoint, payload, limiter=lim, now=now)


LIVE_CHECKLIST: tuple[tuple[str, str, str], ...] = (
    ("시세 거래소 코드",
     "장외 시간에 /krstock/quote/v1/currentPrice의 market_cd를 'NXT'(또는 'UNT')로 조회했을 때 "
     "프리/애프터마켓 가격과 askp1~5·bidp1~5·잔량이 내려오는지",
     "장외 시간에 실제 계좌·실계좌 키로 1회 조회해 응답 필드를 로그로 남긴다(주문 없음)."),
    ("주문 거래소 구분",
     "cashBuy/cashSell payload의 rmt_mkt_cd에 'NXT'가 맞는지, SOR을 쓰려면 sor_mkt_sli_yn을 'Y'로 해야 하는지",
     "모의투자 서버에서 최소 수량 지정가 1건을 넣고 rsp_cd와 체결/미체결을 확인(모의 NXT 미지원 가능)."),
    ("주문 가격 유형",
     "장외 지정가가 nmn_pr_tp_cd='01' + orr_pr로 접수되는지, 장외 시장가(05)가 허용되는지",
     "장외 시간 모의/실계좌에서 지정가 1주 주문 후 응답과 호가창 대기 여부 확인."),
    ("취소 경로",
     "NH 오픈API에 주문취소 엔드포인트가 있는지(정규장 봇은 미체결을 계좌 미체결 조회로만 대사 중)",
     "SDK/문서에서 취소 경로를 확인하고, 있으면 NXT_CANCEL_ENDPOINT에 넣어 취소→잔량 0 확인까지 테스트."),
    ("체결 시각·건수 필드",
     "최근 체결 시각(last_trade_ts)·최근 체결 건수(recent_trade_count)를 주는 필드가 있는지"
     "(현재는 hoga_bsop_hour를 체결 시각 대용으로만 쓴다)",
     "장외 시세 응답/분봉(당일시간대별체결)으로 체결 건수·마지막 체결 시각을 계산해 Quote에 넘긴다."),
    ("장외 거래대금",
     "장외(세션) 거래대금 필드가 있는지(현재는 누적 acml_tr_pbmn만 확인됨, 단위 백만원)",
     "NXT 시세 응답에서 세션 거래대금 필드를 찾아 parse_quote(session_value_krw=...)로 넘긴다."),
    ("정규장 종가·세션 시작가",
     "정규장 종가와 장외 세션 시작가(첫 체결가)를 어느 필드에서 받을지",
     "프리마켓은 전일 종가, 애프터마켓은 당일 정규장 종가를 regular_close로, 세션 첫 체결가를 session_open으로 넣는다."),
    ("휴장일 달력",
     "달력 미연동이면 진입이 차단된다(fail-closed). NXT_MARKET_HOLIDAYS 기본값은 비어 있음",
     "한국거래소 거래일력으로 MARKET_HOLIDAYS·EARLY_CLOSE_DAYS를 채우고 is_holiday_or_early_close()의 "
     "calendar_loaded=True 확인. 드라이런에서만 NXT_ALLOW_UNVERIFIED_CALENDAR=true로 우회."),
    ("NXT 단일가 여부",
     "NXT 프리/애프터마켓이 접속매매(연속)인지 단일가인지 — 단일가면 호가·스프레드 필터 전제가 달라진다",
     "거래소 공지/NXT 안내로 확인하고, 단일가면 이 모듈의 호가 필터를 재설계."),
    ("호가 잔량 단위",
     "askp_rsqn/bidp_rsqn이 주 단위인지, 시간외(ovtm_*) 잔량 필드를 써야 하는지",
     "장외 시간 응답에서 두 필드를 함께 받아 실제 호가창과 대조."),
    ("종목 유형(ETF/ETN)",
     "ETF/ETN은 장외(애프터마켓) 거래가 제한된다. 현재는 종목명 키워드/is_etf_or_etn 플래그로만 판별한다"
     "(유형 미확인은 fail-closed로 진입 거부).",
     "시세·종목정보 응답의 종목유형 필드(또는 KRX 상품분류)를 확인해 parse_quote(is_etf_or_etn=...)로 넘긴다."),
    ("주문·취소 반복 제한",
     "시세조종·시장질서 교란 리스크: 종목별 10분 내 주문·취소 5회 초과 시 30분 쿨다운(OrderChurnGuard)",
     "봇이 주문을 제출/취소할 때마다 OrderChurnGuard.record(code, ts)를 호출하고, "
     "evaluate_entry(churn_guard=...)로 진입을 막는다. 취소 요청도 1건으로 센다."),
    ("API 호출 속도·오류",
     "NH Namuh PLUG 초당 호출 한도(4회)와 429/호출제한 응답 시 신규 진입 차단(60초 쿨다운)",
     "모든 NH 호출을 guarded_call(..., limiter=CallLimiter())로 감싸고, "
     "evaluate_entry(call_limiter=...)로 차단 상태를 반영한다. 실한도는 SDK 문서로 재확인."),
)


def print_live_checklist() -> None:
    """실전 접목 전 확인 목록을 출력한다."""
    print("=== 장외(NXT) 실전 접목 전 확인 항목 ===")
    for i, (title, why, how) in enumerate(LIVE_CHECKLIST, 1):
        print(f"{i}. [{title}] {why}\n   → 확인: {how}")
    print(f"현재 설정: DRY_RUN={DRY_RUN}, LIVE_ORDERS_ENABLED={LIVE_ORDERS_ENABLED}, "
          f"휴장일달력={'연동' if (MARKET_HOLIDAYS or EARLY_CLOSE_DAYS or HOLIDAY_CALENDAR_SOURCE) else '미연동(진입 차단)'}, "
          f"NXT_MARKET_CD={NXT_MARKET_CD!r}, "
          f"취소 엔드포인트={'설정됨' if NXT_CANCEL_ENDPOINT else '미확인(취소 불가)'}")


def _require_code(code) -> str:
    c = str(code or "").strip()
    if len(c) != 6 or not c.isdigit():
        raise ValueError(f"종목코드는 6자리 숫자: {code!r}")
    return c


def build_limit_order_payload(code, qty, price, side, *, account_no: str | None = None,
                              market_cd: str | None = None) -> dict:
    """장외 지정가 주문 payload. 시장가(price=0)는 만들 수 없다(ValueError).

    지정가는 KRX 호가 단위로 내림 정렬한다(호가에 없는 가격은 거래소가 거부).
    """
    c = _require_code(code)
    side_n = str(side or "").strip().lower()
    if side_n not in ("buy", "sell"):
        raise ValueError(f"side는 'buy'/'sell'만 허용: {side!r}")
    if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
        raise ValueError(f"수량은 1 이상의 정수: {qty!r}")
    p = _num(price)
    if p is None or p <= 0:
        raise ValueError(f"장외는 지정가만 허용(price>0): {price!r}")
    aligned = floor_to_krx_tick(p)
    if aligned <= 0:
        raise ValueError(f"호가 단위 정렬 실패: {price!r}")
    acct = (account_no if account_no is not None else ACCOUNT_NO) or ""
    return {
        "act_no": str(acct),
        "iem_cd": c,
        "orr_qty": int(qty),
        "nmn_pr_tp_cd": NXT_ORDER_PRICE_TYPE_LIMIT,   # 01 = 지정가
        "orr_cnd_dit_cd": NXT_ORDER_CONDITION_CD,
        "ssl_nmn_pr_dit_cd": NXT_ORDER_DIVISION_CD,
        "rmt_mkt_cd": (str(market_cd).strip().upper() if market_cd else NXT_MARKET_CD),
        "sor_mkt_sli_yn": NXT_SOR_MKT_SLI_YN,
        "orr_pr": int(aligned),
    }


# 주문 응답 판정용 상수 — 오류 코드/문구는 Output_0 유무와 관계없이 '거절'로 본다.
RSP_SUCCESS_CODES = ("00000", "0", "200", "00166")
RSP_ERROR_WORDS = ("오류", "실패", "거부", "불가", "부족", "에러")


def rsp_is_error_code(cd) -> bool:
    """rsp_cd가 성공 코드가 아니면 True(빈 문자열은 이 함수로 판정하지 않는다)."""
    c = str(cd or "").strip()
    return bool(c) and c not in RSP_SUCCESS_CODES


def rsp_is_error_message(msg) -> bool:
    """응답 문구에 명시적 실패 표현이 있으면 True."""
    m = str(msg or "")
    return any(w in m for w in RSP_ERROR_WORDS)


def parse_order_response(res) -> dict:
    """주문 응답 판정(fail-closed). 성공/거절이 확실하지 않으면 uncertain(재주문 금지).

    - 명시적 오류 코드·문구는 `Output_0`이 있어도 **거절**로 본다.
    - `Output_0`이 없거나 주문번호가 비어 있으면 **불명(uncertain)** → 잠금 유지.
    """
    out = {"accepted": False, "uncertain": False, "rejected": False,
           "order_no": "", "rsp_cd": "", "rsp_msg": ""}
    if not isinstance(res, dict):
        out["uncertain"] = True
        out["rsp_msg"] = "응답 형식 이상"
        return out
    cd = str(res.get("rsp_cd") or res.get("rsp_code") or "").strip()
    msg = str(res.get("rsp_msg") or res.get("rsp_message") or "").strip()
    o0 = res.get("Output_0")
    out.update(rsp_cd=cd, rsp_msg=msg)
    if rsp_is_error_code(cd) or rsp_is_error_message(msg):
        out["rejected"] = True
        return out           # 명시적 거절
    if not o0:
        out["uncertain"] = True
        out["rsp_msg"] = msg or "주문번호 없음 → 접수 여부 불명"
        return out
    o0 = o0 if isinstance(o0, dict) else {}
    order_no = str(o0.get("mkt_orr_no") or o0.get("itg_orr_no") or "").strip()
    if not order_no:
        # Output_0만 오고 주문번호가 비면 접수 확정이 아니다 → 재주문 금지(잠금 유지).
        out["uncertain"] = True
        out["rsp_msg"] = msg or "주문번호 빈 값 → 접수 여부 불명"
        return out
    out["accepted"] = True
    out["order_no"] = order_no
    return out


def submit_limit_order(side, code, qty, price, *, api_call=None, dry_run: bool | None = None,
                       live_enabled: bool | None = None,
                       account_no: str | None = None, market_cd: str | None = None,
                       endpoint: str | None = None,
                       limiter: "CallLimiter | None" = None,
                       now_ts: float | None = None) -> dict:
    """장외 지정가 주문 전송.

    - dry_run 기본값은 모듈 DRY_RUN(True) → 아무 요청도 보내지 않는다.
    - live_enabled 기본값은 모듈 LIVE_ORDERS_ENABLED(False) → 실주문 이중 잠금.
    - api_call이 없으면 요청하지 않는다(nhplug를 import하지 않는 독립 모듈).
    - 계좌번호가 없으면 실전 요청을 거부한다(fail-closed).
    - 실제 전송은 `api_call` 직접 호출이 아니라 **반드시 `guarded_call`(CallLimiter)** 을 거친다.
      호출 제한으로 막히면 `blocked=True`·`sent=False`(아무 요청도 나가지 않음, 재시도 가능).
      예외(타임아웃 등)면 `sent=True`·`uncertain=True`로 접수 불명 처리.
    """
    dry = DRY_RUN if dry_run is None else bool(dry_run)
    live_ok = LIVE_ORDERS_ENABLED if live_enabled is None else bool(live_enabled)
    payload = build_limit_order_payload(code, qty, price, side,
                                        account_no=account_no, market_cd=market_cd)
    if not payload.get("act_no"):
        return {"sent": False, "error": "no_account_no", "payload": payload}
    if dry:
        return {"sent": False, "dry_run": True, "result": "dry_run", "payload": payload}
    if not live_ok:
        return {"sent": False, "error": "live_orders_disabled", "payload": payload}
    if api_call is None:
        return {"sent": False, "error": "no_api_client", "payload": payload}
    ep = endpoint or (ORDER_BUY_ENDPOINT if str(side).lower() == "buy" else ORDER_SELL_ENDPOINT)
    res = _send_via_limiter(api_call, ep, payload, limiter=limiter, now=now_ts)
    if res.get("blocked"):
        return {"sent": False, "accepted": False, "uncertain": False,
                "blocked": True, "error": res.get("error") or "api_blocked",
                "detail": res.get("detail", ""), "endpoint": ep, "payload": payload}
    if res.get("exception"):      # 요청이 나갔을 수 있음 = 접수 불명
        return {"sent": True, "accepted": False, "uncertain": True, "order_no": "",
                "rsp_cd": "", "rsp_msg": "", "error": res.get("error", ""),
                "endpoint": ep, "payload": payload}
    parsed = parse_order_response(res)
    return {"sent": True, "endpoint": ep, "payload": payload, **parsed}


def cancel_unfilled_order(code, order_no, qty, *, api_call=None, dry_run: bool | None = None,
                          account_no: str | None = None, endpoint: str | None = None,
                          limiter: "CallLimiter | None" = None,
                          now_ts: float | None = None) -> dict:
    """미체결 지정가 취소 요청.

    취소 엔드포인트가 확인되지 않아 비어 있으면 요청하지 않고 `cancel_endpoint_unknown`을 돌려준다
    (정규장 봇은 계좌 미체결 조회로 대사). 실전 접목 전 LIVE_CHECKLIST 4번 확인 필요.
    전송은 주문과 같이 **반드시 `guarded_call`(CallLimiter)** 을 거친다.
    """
    dry = DRY_RUN if dry_run is None else bool(dry_run)
    c = _require_code(code)
    if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
        raise ValueError(f"취소 수량은 1 이상의 정수: {qty!r}")
    ep = (endpoint if endpoint is not None else NXT_CANCEL_ENDPOINT) or ""
    payload = {"act_no": str(account_no if account_no is not None else ACCOUNT_NO or ""),
               "iem_cd": c, "orr_qty": int(qty), "mkt_orr_no": str(order_no or "")}
    if not ep:
        return {"sent": False, "error": "cancel_endpoint_unknown", "payload": payload,
                "note": "NH 오픈API 취소 경로 미확인 → 계좌 미체결 조회로 확인하고 수동 정리"}
    if dry:
        return {"sent": False, "dry_run": True, "result": "dry_run", "payload": payload}
    if api_call is None:
        return {"sent": False, "error": "no_api_client", "payload": payload}
    res = _send_via_limiter(api_call, ep, payload, limiter=limiter, now=now_ts)
    if res.get("blocked"):
        return {"sent": False, "accepted": False, "uncertain": False,
                "blocked": True, "error": res.get("error") or "api_blocked",
                "detail": res.get("detail", ""), "endpoint": ep, "payload": payload}
    if res.get("exception"):
        return {"sent": True, "accepted": False, "uncertain": True, "order_no": "",
                "rsp_cd": "", "rsp_msg": "", "error": res.get("error", ""),
                "endpoint": ep, "payload": payload}
    parsed = parse_order_response(res)
    return {"sent": True, "endpoint": ep, "payload": payload, **parsed}


def cancel_all_open_orders(orders, *, api_call=None, dry_run: bool | None = None,
                           account_no: str | None = None, endpoint: str | None = None) -> dict:
    """미종결 주문(SUBMITTING/PENDING/PARTIAL/CANCELING)을 일괄 취소한다(비상정지용).

    반환: {"requested": n, "sent": n, "results": [...], "errors": [...]}
    """
    results = []
    for o in orders or []:
        st = str(_order_field(o, "state") or "")
        if st not in OPEN_ORDER_STATES:
            continue
        code = _order_field(o, "code")
        qty = int(_order_field(o, "qty", 0) or 0)
        filled = int(_order_field(o, "filled_qty", 0) or 0)
        remaining = qty - filled
        if remaining <= 0:
            continue
        r = cancel_unfilled_order(code, _order_field(o, "order_no", "") or "", remaining,
                                  api_call=api_call, dry_run=dry_run,
                                  account_no=account_no, endpoint=endpoint)
        results.append({"code": str(code or ""), "order_no": str(_order_field(o, "order_no", "") or ""),
                        "remaining": remaining, **r})
    return {
        "requested": len(results),
        "sent": sum(1 for r in results if r.get("sent")),
        "results": results,
        "errors": [r for r in results if r.get("error")],
    }


def fetch_quote(code, *, api_call=None, market_cd: str | None = None,
                session_value_krw: float | None = None, regular_close: float | None = None,
                session_open: float | None = None, recent_trade_count: int | None = None,
                is_etf_or_etn: bool | None = None, name: str = "",
                now: datetime | None = None) -> Quote | None:
    """장외 현재가+호가 조회. api_call 없으면 None(fail-closed)."""
    if api_call is None:
        return None
    c = _require_code(code)
    now = to_kst(now)
    try:
        res = api_call(QUOTE_ENDPOINT, {"iem_cd": c, "market_cd": str(market_cd or NXT_MARKET_CD)})
    except Exception:
        return None
    o0 = res.get("Output_0") if isinstance(res, dict) else None
    return parse_quote(c, o0, session_value_krw=session_value_krw, regular_close=regular_close,
                       session_open=session_open, recent_trade_count=recent_trade_count,
                       is_etf_or_etn=is_etf_or_etn, name=name,
                       quote_ts=now.timestamp(), now=now)


# =========================================================================
# 9. 구조화 로그 (8번)
# =========================================================================


def make_log_record(event: str, *, now: datetime | None = None, **fields) -> dict:
    """구조화 로그 1건. ts/epoch/event + 호출자가 넘긴 필드."""
    now = to_kst(now)
    rec = {"ts": now.isoformat(timespec="seconds"), "epoch": round(now.timestamp(), 3),
           "event": str(event)}
    rec.update(fields)
    return rec


def quote_snapshot(quote: Quote | None) -> dict:
    """거부·신호 로그에 남길 당시 호가 상태."""
    if quote is None:
        return {"quote": None}
    depth = bid_depth_1_3(quote)
    sums = depth_sums_1_5(quote)
    ask_depth = ask_depth_1_3(quote)
    return {
        "code": quote.code,
        "last": quote.last,
        "high": quote.high,
        "change_pct": round(float(quote.change_pct), 3),
        "bid1": quote.bid1,
        "ask1": quote.ask1,
        "spread_pct": (round(spread_pct(quote), 4) if spread_pct(quote) is not None else None),
        "pullback_pct": (round(pullback_from_high_pct(quote), 3)
                         if pullback_from_high_pct(quote) is not None else None),
        "cum_value_krw": quote.cum_value_krw,
        "session_value_krw": quote.session_value_krw,
        "recent_trade_count": quote.recent_trade_count,
        "bid_depth_1_3_qty": (depth[0] if depth else None),
        "bid_depth_1_3_value_krw": (depth[1] if depth else None),
        "ask_depth_1_3_qty": (ask_depth[0] if ask_depth else None),
        "ask_depth_1_3_value_krw": (ask_depth[1] if ask_depth else None),
        "ask_depth_1_5_qty": (sums[0] if sums else None),
        "bid_depth_1_5_qty": (sums[1] if sums else None),
    }


def signal_record(decision: EntryDecision, quote: Quote | None = None,
                  *, now: datetime | None = None, **extra) -> dict:
    """진입 신호/거부 기록. 사유·당시 호가·스프레드를 함께 남긴다."""
    payload = {
        "decision": "entry" if decision.ok else "reject",
        "reason": decision.reason,
        "label": decision.label,
        "detail": decision.detail,
        "limit_price": decision.limit_price,
        "qty": decision.qty,
        "notional_krw": decision.notional_krw,
        "quote": quote_snapshot(quote),
    }
    payload.update(extra)
    return make_log_record("signal", now=now, **payload)


def order_record(result: dict, *, side: str, code: str, qty: int, price: int,
                 now: datetime | None = None, **extra) -> dict:
    """주문/체결/취소 결과 기록."""
    payload = {
        "side": str(side).lower(),
        "code": str(code),
        "qty": int(qty),
        "price": int(price),
        "sent": bool(result.get("sent")),
        "accepted": bool(result.get("accepted")),
        "uncertain": bool(result.get("uncertain")),
        "dry_run": bool(result.get("dry_run")),
        "order_no": result.get("order_no", ""),
        "rsp_cd": result.get("rsp_cd", ""),
        "rsp_msg": result.get("rsp_msg", ""),
        "error": result.get("error", ""),
        "endpoint": result.get("endpoint", ""),
    }
    payload.update(extra)
    return make_log_record("order", now=now, **payload)


def append_jsonl(record: dict, path) -> str:
    """구조화 로그 1건을 JSONL 파일에 append(UTF-8). 경로를 돌려준다.

    무인 장기 가동 시 파일이 무한 누적되지 않도록 쓰기 전에 용량 로테이션을 건다(2026-12-02).
    """
    p = os.fspath(path)
    _rotate_log_if_needed(p)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return p


LOG_MAX_BYTES = int(os.getenv("BOT_LOG_MAX_BYTES", str(5 * 1024 * 1024)) or 5 * 1024 * 1024)
LOG_BACKUPS = int(os.getenv("BOT_LOG_BACKUPS", "3") or 3)


def _rotate_log_if_needed(path) -> None:
    """기록 파일이 LOG_MAX_BYTES를 넘으면 .1~.N 백업으로 돌린다(실패해도 기록은 계속)."""
    p = pathlib.Path(path)
    try:
        if not p.exists() or p.stat().st_size < int(LOG_MAX_BYTES):
            return
        for i in range(int(LOG_BACKUPS) - 1, 0, -1):
            src = p.with_name(f"{p.name}.{i}")
            dst = p.with_name(f"{p.name}.{i + 1}")
            if src.exists():
                os.replace(src, dst)
        os.replace(p, p.with_name(f"{p.name}.1"))
    except Exception as e:  # 로테이션 실패가 로그 기록을 막지 않게
        print(f"[로그로테이션경고] {p}: {type(e).__name__}: {e} (기록은 계속)")


class EventLogger:
    """신호·주문·취소를 메모리와(경로가 있으면) JSONL에 남기는 로거."""

    def __init__(self, path=None):
        self.path = path
        self.records: list[dict] = []

    def emit(self, event: str, *, now: datetime | None = None, **fields) -> dict:
        rec = make_log_record(event, now=now, **fields)
        self.records.append(rec)
        if self.path:
            append_jsonl(rec, self.path)
        return rec

    def log_signal(self, decision: EntryDecision, quote: Quote | None = None,
                   *, now: datetime | None = None, **extra) -> dict:
        rec = signal_record(decision, quote, now=now, **extra)
        self.records.append(rec)
        if self.path:
            append_jsonl(rec, self.path)
        return rec

    def log_order(self, result: dict, *, side: str, code: str, qty: int, price: int,
                  now: datetime | None = None, **extra) -> dict:
        rec = order_record(result, side=side, code=code, qty=qty, price=price, now=now, **extra)
        self.records.append(rec)
        if self.path:
            append_jsonl(rec, self.path)
        return rec


# =========================================================================
# 10. 실행 요약
# =========================================================================


def describe_status(now: datetime | None = None) -> str:
    s = classify_session(now)
    label = SESSION_LABEL.get(s.session, s.session)
    line = f"[{s.now.strftime('%Y-%m-%d %H:%M:%S')} KST] {label} / {s.phase} — {s.reason}"
    if s.entry_allowed:
        line += (f"\n  진입 예산 {MAX_BUDGET_PER_TRADE:,}원 · 동시 {MAX_CONCURRENT_POSITIONS}종목 · "
                 f"손절 {STOP_LOSS_PCT}% · 미체결 {CANCEL_UNFILLED_SEC}초 취소")
    return line


if __name__ == "__main__":
    print(describe_status())
    print()
    print_live_checklist()
