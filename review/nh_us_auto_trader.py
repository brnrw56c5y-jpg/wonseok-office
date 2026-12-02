"""NH투자증권 미국 주식(미장) 단타 — **독립 실험 모듈(실전 접목 금지)**.

이 파일은 실전 가동 중인 `nh_auto_scanner_trader.py`(국장 봇), `upbit_auto_scanner_trader.py`,
오라클 VM(158.101.74.230) 서비스와 **완전히 분리된 신규 모듈**이다.
- 기존 실전 파일을 import·수정·재시작하지 않는다.
- 주문은 기본이 `DRY_RUN=True`이고, 모듈 안전 스위치(`NH_US_LIVE_ORDERS_ENABLED`, 기본 false)까지
  켜지지 않으면 어떤 외부 요청도 보내지 않는다. 두 스위치 모두 **엄격 판정**이라 오타(`ture`·`flase`)는
  실주문도, 드라이런 해제도 일으키지 않는다.
- 상태 파일·로그·계좌를 건드리지 않는다(모든 상태는 호출자가 들고 있는 객체).
- 표준 라이브러리만 사용한다. NH 오픈API 호출은 호출자가 주입하는 `api_call`(예: `nhplug.call`)이
  담당하며, **토큰·세션 관리도 그 클라이언트 몫**이다. 이 모듈은 토큰을 저장하지 않는다.

설계 기준(2026-12-02 사용자 지시: "실제로 접목하진 말고 코드부터 만들자"):

1) 미국 시간대(`America/New_York`) & 서머타임 자동 대응
   - `USSessionSpec`(불변 dataclass)로 세션을 분리한다:
     프리마켓 04:00~09:30 ET(한국 겨울 18:00~23:30) · 정규장 09:30~16:00 ET(23:30~06:00)
     · 애프터마켓 정규 마감~+4시간(16:00~20:00 ET, 06:00~10:00). 서머타임에는 모두 1시간 앞당겨진다.
   - 확장시간(프리마켓·애프터마켓)은 `limit_only=True`로 지정가만 허용하고, 신규 진입은
     `NH_US_EXTENDED_ENTRY`(기본 false)를 켜야 열린다.
   - 정규장은 09:30~09:35 ET 신규 매수 대기, 마감 15분 전(15:45~15:55 ET) 정리 창,
     15:55~16:00은 청산 전용이다. 조기폐장일(13:00 ET)은 같은 규칙이 12:45~12:55로 이동한다.
   - 미국 증시 휴장일은 규칙(MLK·추수감사절·Good Friday 등)으로 계산하고, NYSE가 발표한
     2026~2028 달력과 대조했다. 예외는 `NH_US_EXTRA_HOLIDAYS`/`NH_US_EXTRA_HALF_DAYS`로 보완한다.

2) NH 오픈API 해외주식 연동 구조
   - `NHOverseasAdapter` 인터페이스 + `NHNamuhPlugAdapter` 구현으로 분리했다.
     한국투자증권(KIS) 예제의 `/uapi/overseas-stock/...`·`TTTS6036U` 스펙은 절대 섞지 않으며
     `assert_nh_endpoint`가 그런 경로를 거부한다.
   - **해외주식 엔드포인트·필드명은 실응답으로 확인되지 않았다.** 추측한 값을 실전에 쓰지 않도록
     `US_*_ENDPOINT`(환경변수로 교체 가능)와 `US_ORDER_FIELDS`(필드 매핑)로 모아 두고,
     `LIVE_CHECKLIST`에 "무엇을 어떻게 확인할지"를 적었다. 파서는 후보 필드명만 읽고,
     값이 없거나 비정상이면 조용히 통과시키지 않고 거래를 보류한다(fail-closed).
   - NH 해외주식 API 입출력은 **2026-12-06 변경 예정**이다(`NH_OVERSEAS_API_CHANGE_DATE`).
     변경 후에는 상수·필드 매핑을 실제 응답과 다시 대조해야 한다.
   - 호출 제한: `CallLimiter`가 초당 4회 이하를 강제하고, 대기 한도를 넘으면 요청을 포기한다.
   - 장애 대응: `ApiFailSafe`가 연속 실패 시 신규 진입을 차단하고, 재연결 후 주문·잔고 재조회
     복원 훅이 모두 성공해야만 차단을 해제한다(시세 1건 성공으로는 해제하지 않는다).
   - 통합증거금: 원화 예수금을 환율로 달러 환산해 1회 주문 예산을 계산한다. 환율이 없거나
     비정상이면 예산 0(주문 금지). 환율은 이 모듈이 조회하지 않고 호출자가 넘긴다.

3) 미장 특화 안전장치 (상하한가 ±30% 없음 대비)
   - 달러 호가: $1 이상은 $0.01, $1 미만은 $0.0001 단위로 내림 정렬. 0·음수·NaN·Inf는 거부.
   - `limit_from_market`이 Decimal 기반으로 매수는 내림·매도는 올림 지정가를 계산한다(시장가 대체).
     손절은 `stop_loss_limit_from_market`으로 따로 계산해 매수1호가 기준 하향(0.3%, 최대 1.0%)에 걸어
     급락장에서도 체결이 늦어지지 않게 한다(`exit_limit_from_market`이 사유별로 고른다).
   - 비용: 해외주식 왕복 수수료 0.18~0.50%(기본 0.25%)와 SEC Fee(매도)를 반영해
     순기대수익이 `MIN_NET_TARGET_PCT`(0.3%) 미만이면 진입을 거부한다.
   - 호가 스프레드 `(매도1호가-매수1호가)/중간가` ≤ 0.25%만 허용. 한쪽 호가가 없거나 역전되면 거부.
   - 시세 신선도: 조회 시각 기준 5초를 넘긴 시세·시각 미상 시세는 진입 거부.
   - 1회 주문 수량: 달러 예산 ÷ 지정가, 1주 미만이면 스킵(소수점 주식 미지원).
   - 지정가만 사용(시장가 금지). 미체결 타임아웃(기본 90초)에 취소 판정, 취소 경로 미확인이면
     '수동 대사'로 escalate. 주문 상태 머신
     `SUBMITTING → PENDING → PARTIAL → FILLED / CANCELING → CANCELED / REJECTED`와
     종목별 중복 주문 차단.
   - 손절 -2.0~-2.5%(기본 -2.2%, 설정값은 이 범위로 클램프), ATR(14) 기반 1차 익절,
     1차 익절 후 본절 잠금(+0.3% 이상)·트레일링, 최종 +15%.
   - 일일 손절 2회 또는 누적 손실 한도에서 당일 신규 진입 중단.
   - 지수(SPY·QQQ) 급락 킬스위치: 데이터가 없으면 '모름'으로 보고 신규 진입을 막는다.
   - 잔고 스냅샷 무결성: 예수금·수량·평단이 NaN/Inf/음수이거나 종목이 중복되면 `BalanceSnapshotError`로
     이번 순회를 보류한다. 빈 종목코드 행은 '유효한 0수량'일 때만 건너뛴다.
   - 수동 장기 보유주(`ignored_tickers`)는 절대 매도 수량에 넣지 않는다(봇 관리 수량과 교집합만 매도).
- 설치: 표준 라이브러리만 사용(외부 요청은 호출자가 주입).
"""

from __future__ import annotations

import math
import os
import re
import threading
import time as time_mod
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from zoneinfo import ZoneInfo

# =========================================================================
# 0. 안전 스위치
# =========================================================================


ENV_TRUE_VALUES = ("1", "true", "yes", "on")
ENV_FALSE_VALUES = ("0", "false", "no", "off")


def _env_flag(name: str, default: bool = False) -> bool:
    """환경변수 on/off 스위치를 **엄격하게** 읽는다(오타로 실주문이 열리지 않게).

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

    `NH_US_DRY_RUN=flase` 같은 오타·알 수 없는 값이 실주문으로 이어지지 않게 한다.
    """
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return bool(default)
    return str(raw).strip().lower() not in ENV_FALSE_VALUES


# 기본 안전모드: 이 값을 명시적으로(정확한 `false/0/no/off`) 끄지 않으면 주문이 나가지 않는다.
DRY_RUN = _env_dry_run("NH_US_DRY_RUN", True)
# 이중 잠금: DRY_RUN을 껐더라도 이 스위치가 켜지지 않으면 실주문을 보내지 않는다(오타는 꺼짐).
LIVE_ORDERS_ENABLED = _env_flag("NH_US_LIVE_ORDERS_ENABLED", False)
# 계좌번호는 호출자가 인자로 넘기는 것을 우선하고, 없으면 환경변수를 쓴다.
ACCOUNT_NO = os.getenv("NH_ACCOUNT_NO", "").strip()

ET = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")

# =========================================================================
# 1. 미국 장 시간 (ET 기준 · 서머타임 자동)
# =========================================================================

OPEN_ET = time(9, 30)
REGULAR_CLOSE_ET = time(16, 0)
EARLY_CLOSE_ET = time(13, 0)

# 확장시간(ET 기준). KST로는 겨울 프리마켓 18:00~23:30, 애프터마켓 06:00~10:00이며
# 서머타임에는 zoneinfo가 1시간 앞당겨 17:00~22:30 / 05:00~09:00으로 자동 전환한다.
PREMARKET_START_ET = time(4, 0)
PREMARKET_ENTRY_END_ET = time(9, 15)      # 개장 15분 전부터는 프리마켓 신규 진입 금지
AFTERHOURS_SPAN_HOURS = 4                 # 정규장 마감 후 4시간(정규 16:00~20:00 ET)
AFTERHOURS_ENTRY_DELAY_MIN = 5            # 마감 직후 5분은 관망
AFTERHOURS_ENTRY_END_MIN_BEFORE_CLOSE = 15  # 애프터마켓 종료 15분 전 진입 마감
# 확장시간 신규 진입은 기본 금지(호가 얇음). 켜더라도 지정가만 허용된다.
EXTENDED_ENTRY_ENABLED = _env_flag("NH_US_EXTENDED_ENTRY", False)

SESSION_PREMARKET = "premarket"
SESSION_REGULAR = "regular"
SESSION_AFTERHOURS = "afterhours"
SESSION_CLOSED = "closed"
SESSION_LABEL = {
    SESSION_PREMARKET: "프리마켓",
    SESSION_REGULAR: "정규장",
    SESSION_AFTERHOURS: "애프터마켓",
    SESSION_CLOSED: "휴장/시간 외",
}

OPENING_WAIT_MIN = 5              # 09:30~09:35 ET 신규 매수 대기
ENTRY_CUTOFF_MIN_BEFORE_CLOSE = 15  # 마감 15분 전부터 신규 매수 금지(16:00 → 15:45)
FLATTEN_END_MIN_BEFORE_CLOSE = 5    # 마감 5분 전까지 정리 창(16:00 → 15:45~15:55)
MAX_QUOTE_AGE_SEC = 5.0           # 시세 신선도 한도(초) — 넘으면 진입 거부

PHASE_PREOPEN = "preopen"             # 프리마켓(개장 전)
PHASE_OPENING_WAIT = "opening_wait"   # 09:30~09:35 흔들림 회피(진입 금지)
PHASE_ENTRY = "entry"                 # 신규 진입 가능
PHASE_FLATTEN = "flatten"             # 정리 창(진입 금지·보유 청산)
PHASE_CLOSE_ONLY = "close_only"       # 마감 직전(신규 진입 금지, 청산만)
PHASE_AFTERHOURS = "afterhours"       # 애프터마켓
PHASE_CLOSED = "closed"               # 휴장·시간 외

PHASE_LABEL = {
    PHASE_PREOPEN: "프리마켓 대기",
    PHASE_OPENING_WAIT: "장 초반 대기",
    PHASE_ENTRY: "진입 가능",
    PHASE_FLATTEN: "장 마감 정리",
    PHASE_CLOSE_ONLY: "마감 직전",
    PHASE_AFTERHOURS: "애프터마켓",
    PHASE_CLOSED: "휴장/시간 외",
}

_WEEKDAY_KR = ("월", "화", "수", "목", "금", "토", "일")


def _parse_date_set(raw: str | None) -> set[date]:
    """'2026-12-24,2027-01-09' 같은 환경변수를 date 집합으로. 잘못된 값은 무시."""
    out: set[date] = set()
    for part in str(raw or "").replace(";", ",").split(","):
        s = part.strip()
        if not s:
            continue
        try:
            out.add(date.fromisoformat(s))
        except ValueError:
            continue
    return out


# NYSE 달력에 없는 예외(임시휴장·국장)를 코드 수정 없이 보완하는 훅.
EXTRA_HOLIDAYS = _parse_date_set(os.getenv("NH_US_EXTRA_HOLIDAYS"))
EXTRA_HALF_DAYS = _parse_date_set(os.getenv("NH_US_EXTRA_HALF_DAYS"))


def to_et(dt: datetime | None = None) -> datetime:
    """모든 장 시간 판단은 ET로 통일한다. naive 값은 ET로 간주한다."""
    if dt is None:
        return datetime.now(tz=ET)
    if not isinstance(dt, datetime):
        raise TypeError(f"datetime이 필요합니다: {type(dt).__name__}")
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ET)
    return dt.astimezone(ET)


def to_kst(dt: datetime | None = None) -> datetime:
    """표시·로그용 KST 변환. naive 값은 KST로 간주한다."""
    if dt is None:
        return datetime.now(tz=KST)
    if not isinstance(dt, datetime):
        raise TypeError(f"datetime이 필요합니다: {type(dt).__name__}")
    if dt.tzinfo is None:
        return dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """해당 월의 n번째 특정 요일(weekday: 월=0)."""
    d = date(year, month, 1)
    shift = (weekday - d.weekday()) % 7
    return d + timedelta(days=shift + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """해당 월의 마지막 특정 요일."""
    if month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, month + 1, 1)
    d = nxt - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter_sunday(year: int) -> date:
    """서양 부활절 계산(Anonymous Gregorian algorithm). Good Friday 산출용."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed_fixed(d: date) -> date:
    """고정일 공휴일의 관측일: 토요일→금요일, 일요일→월요일."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def us_market_holidays(year: int) -> set[date]:
    """미국 주식시장(NYSE/Nasdaq) 휴장일 집합.

    규칙 기반 계산이며 NYSE가 발표한 2026~2028 달력과 대조했다:
      2026-01-01, 01-19, 02-16, 04-03(Good Friday), 05-25, 06-19,
      07-03(Independence Day observed), 09-07, 11-26, 12-25
    - 새해가 토요일이면 NYSE는 휴장일을 두지 않는다(2028-01-01 사례).
    - Juneteenth는 2022년부터 시장 휴장이다.
    """
    out: set[date] = set()
    jan1 = date(year, 1, 1)
    if jan1.weekday() == 5:
        pass                      # 토요일 새해 — NYSE는 observed 휴장 없음
    elif jan1.weekday() == 6:
        out.add(date(year, 1, 2))
    else:
        out.add(jan1)
    out.add(_nth_weekday(year, 1, 0, 3))    # MLK
    out.add(_nth_weekday(year, 2, 0, 3))    # Washington's Birthday
    out.add(_easter_sunday(year) - timedelta(days=2))   # Good Friday
    out.add(_last_weekday(year, 5, 0))      # Memorial Day
    if year >= 2022:
        out.add(_observed_fixed(date(year, 6, 19)))     # Juneteenth
    out.add(_observed_fixed(date(year, 7, 4)))          # Independence Day
    out.add(_nth_weekday(year, 9, 0, 1))    # Labor Day
    out.add(_nth_weekday(year, 11, 3, 4))   # Thanksgiving
    out.add(_observed_fixed(date(year, 12, 25)))        # Christmas
    return {d for d in out if d.year == year}


def us_early_close_dates(year: int) -> set[date]:
    """1:00 p.m. ET 조기폐장일.

    NYSE 규칙: 추수감사절 다음 날, 7월 3일(평일이고 휴장일이 아닐 때),
    12월 24일(평일이고 휴장일이 아닐 때). 2026년은 11-27·12-24 두 날이다.
    """
    holidays = us_market_holidays(year)
    out: set[date] = set()
    day_after_thanksgiving = _nth_weekday(year, 11, 3, 4) + timedelta(days=1)
    if day_after_thanksgiving not in holidays:
        out.add(day_after_thanksgiving)
    for month, day in ((7, 3), (12, 24)):
        d = date(year, month, day)
        if d.weekday() < 5 and d not in holidays:
            out.add(d)
    return out


def is_market_holiday(d: date, extra_holidays: set[date] | None = None) -> bool:
    """휴장일 여부. 환경변수·인자로 받은 예외 휴장일도 포함한다."""
    extra = set(EXTRA_HOLIDAYS if extra_holidays is None else extra_holidays)
    return d in us_market_holidays(d.year) or d in extra


def market_close_et(d: date, extra_half_days: set[date] | None = None) -> time:
    """해당 거래일의 마감 시각(ET). 조기폐장일이면 13:00."""
    extra = set(EXTRA_HALF_DAYS if extra_half_days is None else extra_half_days)
    if d in us_early_close_dates(d.year) or d in extra:
        return EARLY_CLOSE_ET
    return REGULAR_CLOSE_ET


@dataclass(frozen=True)
class USSessionSpec:
    """미국장 세션 명세(불변). 정규장·확장시간·휴장을 한 구조로 다룬다.

    `session`: premarket / regular / afterhours / closed
    `limit_only`: True면 그 세션에서는 지정가 주문만 허용(확장시간은 항상 True).
    `entry_allowed`: 신규 진입 가능 여부(확장시간은 `NH_US_EXTENDED_ENTRY`가 켜져야 True).
    """

    session: str
    phase: str
    reason: str
    now_et: datetime
    trade_date: str
    start_et: time
    end_et: time
    close_et: time
    is_half_day: bool = False
    entry_allowed: bool = False
    flatten_allowed: bool = False
    limit_only: bool = True

    @property
    def label(self) -> str:
        return PHASE_LABEL.get(self.phase, self.phase)

    @property
    def session_label(self) -> str:
        return SESSION_LABEL.get(self.session, self.session)

    @property
    def is_extended(self) -> bool:
        return self.session in (SESSION_PREMARKET, SESSION_AFTERHOURS)

    def kst_window(self) -> tuple[datetime, datetime] | None:
        """이 세션의 KST 시작·종료. 휴장/시간 외는 None."""
        if self.session == SESSION_CLOSED:
            return None
        d = date.fromisoformat(self.trade_date)
        start = datetime.combine(d, self.start_et, tzinfo=ET)
        end = datetime.combine(d, self.end_et, tzinfo=ET)
        if end <= start:
            end += timedelta(days=1)
        return start.astimezone(KST), end.astimezone(KST)

    def as_dict(self) -> dict:
        window = self.kst_window()
        return {
            "session": self.session,
            "phase": self.phase,
            "reason": self.reason,
            "now_et": self.now_et.isoformat(),
            "now_kst": to_kst(self.now_et).isoformat(),
            "trade_date": self.trade_date,
            "start_et": self.start_et.strftime("%H:%M"),
            "end_et": self.end_et.strftime("%H:%M"),
            "close_et": self.close_et.strftime("%H:%M"),
            "kst_window": ([x.strftime("%Y-%m-%d %H:%M") for x in window]
                           if window else None),
            "is_half_day": self.is_half_day,
            "limit_only": self.limit_only,
            "entry_allowed": self.entry_allowed,
            "flatten_allowed": self.flatten_allowed,
        }


# (하위 호환) 기존 이름
SessionInfo = USSessionSpec


def classify_session(now: datetime | None = None, *,
                     extra_holidays: set[date] | None = None,
                     extra_half_days: set[date] | None = None,
                     extended_entry: bool | None = None) -> USSessionSpec:
    """ET 기준으로 세션/단계를 분류한다. 판단 불가는 모두 '거래 불가'로 떨어진다.

    - 프리마켓 04:00~09:30 ET(진입은 09:15까지, 확장 진입을 켠 경우만) · 지정가 전용
    - 정규장 09:30~16:00 ET(09:30~09:35 대기, 15:45~15:55 정리, 15:55~16:00 청산만)
    - 애프터마켓 정규 마감~+4시간(16:00~20:00 ET, 조기폐장일은 13:00~17:00) · 지정가 전용
    - 그 밖은 휴장/시간 외
    """
    now_et = to_et(now)
    d = now_et.date()
    trade_date = d.isoformat()
    close_t = market_close_et(d, extra_half_days)
    half = close_t == EARLY_CLOSE_ET
    ext = EXTENDED_ENTRY_ENABLED if extended_entry is None else bool(extended_entry)

    def spec(session: str, phase: str, reason: str, start: time, end: time, *,
             entry: bool = False, flatten: bool = False, limit_only: bool = True) -> USSessionSpec:
        return USSessionSpec(session, phase, reason, now_et, trade_date, start, end,
                             close_t, half, entry, flatten, limit_only)

    if d.weekday() >= 5:
        return spec(SESSION_CLOSED, PHASE_CLOSED,
                    f"주말({_WEEKDAY_KR[d.weekday()]}요일) — 미국장 휴장",
                    time(0, 0), time(0, 0))
    if is_market_holiday(d, extra_holidays):
        return spec(SESSION_CLOSED, PHASE_CLOSED, f"미국 증시 휴장일({trade_date})",
                    time(0, 0), time(0, 0))

    open_dt = datetime.combine(d, OPEN_ET, tzinfo=ET)
    close_dt = datetime.combine(d, close_t, tzinfo=ET)
    pre_start = datetime.combine(d, PREMARKET_START_ET, tzinfo=ET)
    pre_entry_end = datetime.combine(d, PREMARKET_ENTRY_END_ET, tzinfo=ET)
    wait_end = open_dt + timedelta(minutes=OPENING_WAIT_MIN)
    entry_end = close_dt - timedelta(minutes=ENTRY_CUTOFF_MIN_BEFORE_CLOSE)
    flatten_end = close_dt - timedelta(minutes=FLATTEN_END_MIN_BEFORE_CLOSE)
    ah_start = close_dt
    ah_end = close_dt + timedelta(hours=AFTERHOURS_SPAN_HOURS)
    ah_entry_start = ah_start + timedelta(minutes=AFTERHOURS_ENTRY_DELAY_MIN)
    ah_entry_end = ah_end - timedelta(minutes=AFTERHOURS_ENTRY_END_MIN_BEFORE_CLOSE)

    if now_et < pre_start:
        return spec(SESSION_CLOSED, PHASE_CLOSED, "프리마켓 시작 전(04:00 ET 이전)",
                    time(0, 0), time(0, 0))
    if now_et < open_dt:
        entry_ok = ext and now_et < pre_entry_end
        reason = ("프리마켓 진입 구간(04:00~09:15 ET·지정가 전용)" if entry_ok else
                  "프리마켓 — 신규 진입 금지(확장 진입 미허용 또는 개장 15분 전)")
        return spec(SESSION_PREMARKET, PHASE_PREOPEN, reason,
                    PREMARKET_START_ET, OPEN_ET, entry=entry_ok, limit_only=True)
    if now_et < wait_end:
        return spec(SESSION_REGULAR, PHASE_OPENING_WAIT,
                    f"장 초반 흔들림 회피({OPEN_ET.strftime('%H:%M')}~{wait_end.strftime('%H:%M')} ET) — 신규 매수 대기",
                    OPEN_ET, close_t, limit_only=False)
    if now_et < entry_end:
        return spec(SESSION_REGULAR, PHASE_ENTRY,
                    f"정규장 진입 구간({wait_end.strftime('%H:%M')}~{entry_end.strftime('%H:%M')} ET)",
                    OPEN_ET, close_t, entry=True, limit_only=False)
    if now_et < flatten_end:
        return spec(SESSION_REGULAR, PHASE_FLATTEN,
                    f"장 마감 정리 창({entry_end.strftime('%H:%M')}~{flatten_end.strftime('%H:%M')} ET) — 신규 매수 금지·보유 청산",
                    OPEN_ET, close_t, flatten=True, limit_only=False)
    if now_et < close_dt:
        return spec(SESSION_REGULAR, PHASE_CLOSE_ONLY,
                    f"마감 직전({flatten_end.strftime('%H:%M')}~{close_t.strftime('%H:%M')} ET) — 청산만",
                    OPEN_ET, close_t, flatten=True, limit_only=False)
    if now_et < ah_end:
        entry_ok = ext and ah_entry_start <= now_et < ah_entry_end
        if entry_ok:
            reason = "애프터마켓 진입 구간(마감 후 5분~종료 15분 전·지정가 전용)"
        elif ext:
            reason = "애프터마켓 — 진입 가능 시간 아님(마감 직후 5분·종료 15분 전 이후)"
        else:
            reason = "애프터마켓 — 신규 진입 금지(확장 진입 미허용)"
        return spec(SESSION_AFTERHOURS, PHASE_AFTERHOURS, reason,
                    close_t, ah_end.time(), entry=entry_ok, limit_only=True)
    return spec(SESSION_CLOSED, PHASE_CLOSED, "애프터마켓 종료 이후", time(0, 0), time(0, 0))


def session_kst_window(name: str, d: date, extra_half_days: set[date] | None = None
                       ) -> tuple[datetime, datetime]:
    """세션 이름(premarket/regular/afterhours)의 KST 창을 계산한다.

    겨울 기준 프리마켓 18:00~23:30 · 정규장 23:30~06:00 · 애프터마켓 06:00~10:00,
    서머타임에는 1시간 앞당겨진다(zoneinfo 자동).
    """
    key = str(name or "").strip().lower()
    close_t = market_close_et(d, extra_half_days)
    if key == SESSION_PREMARKET:
        start_t, end_t = PREMARKET_START_ET, OPEN_ET
    elif key == SESSION_REGULAR:
        start_t, end_t = OPEN_ET, close_t
    elif key == SESSION_AFTERHOURS:
        start_t = close_t
        end_dt = datetime.combine(d, close_t, tzinfo=ET) + timedelta(hours=AFTERHOURS_SPAN_HOURS)
        end_t = end_dt.time()
    else:
        raise ValueError(f"세션 이름은 premarket/regular/afterhours: {name!r}")
    start = datetime.combine(d, start_t, tzinfo=ET)
    end = datetime.combine(d, end_t, tzinfo=ET)
    if end <= start:
        end += timedelta(days=1)
    return start.astimezone(KST), end.astimezone(KST)


def session_kst_bounds(d: date, extra_half_days: set[date] | None = None) -> tuple[datetime, datetime]:
    """정규장 개장·마감을 KST로 환산한다(겨울 23:30~06:00, 서머타임 22:30~05:00 자동)."""
    return session_kst_window(SESSION_REGULAR, d, extra_half_days)


def describe_session(now: datetime | None = None) -> str:
    """사람이 읽는 현재 장 상태(ET·KST 동시 표기)."""
    s = classify_session(now)
    kst = to_kst(s.now_et)
    line = (f"[{s.now_et.strftime('%Y-%m-%d %H:%M:%S')} ET / "
            f"{kst.strftime('%m-%d %H:%M:%S')} KST] {s.session_label}/{s.label} — {s.reason}")
    window = s.kst_window()
    if window:
        line += (f"\n  세션(KST): {window[0].strftime('%m-%d %H:%M')}~{window[1].strftime('%m-%d %H:%M')}"
                 f" · 주문={'지정가만' if s.limit_only else '지정가(시장가 금지)'}")
    if s.entry_allowed:
        line += (f"\n  1회 예산 최대 ${MAX_BUDGET_PER_TRADE_USD:,.2f} · 손절 {STOP_LOSS_PCT_DEFAULT:.1f}% · "
                 f"호가 스프레드 ≤ {SPREAD_MAX_PCT:.2f}%")
    return line


# =========================================================================
# 2. 수치·달러 호가 단위
# =========================================================================


def _num(value) -> float | None:
    """'1,234.5'·'$12.34'·정수·실수를 유한한 float로. 비었거나 NaN/Inf/문자면 None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            v = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
    else:
        try:
            s = str(value).replace(",", "").replace("$", "").strip()
        except Exception:
            return None
        if not s:
            return None
        try:
            v = float(s)
        except (TypeError, ValueError):
            return None
    return v if math.isfinite(v) else None


def is_valid_price(value) -> bool:
    """유한하고 0보다 큰 가격만 유효하다."""
    v = _num(value)
    return v is not None and v > 0


def us_tick_size(price) -> Decimal:
    """미국 주식 최소 호가 단위.

    SEC Rule 612: $1.00 이상은 $0.01, $1.00 미만은 $0.0001.
    숫자가 아니거나 비정상이면 가장 촘촘한 단위($0.01)를 돌려 호출부가 계산을 보류하게 한다.
    """
    v = _num(price)
    if v is None or v < 1.0:
        return Decimal("0.0001")
    return Decimal("0.01")


def align_price_down(price, tick: Decimal | None = None) -> Decimal | None:
    """호가 단위로 내림 정렬. 만들 수 없는 값(NaN·Inf·0 이하)은 None(→ 주문 보류)."""
    v = _num(price)
    if v is None or v <= 0:
        return None
    try:
        t = Decimal(str(tick)) if tick is not None else us_tick_size(v)
        if not t.is_finite() or t <= 0:
            return None
        d = Decimal(str(v))
        steps = (d / t).to_integral_value(rounding=ROUND_DOWN)
        return (steps * t).quantize(t)
    except (ArithmeticError, ValueError):
        return None


def align_price_up(price, tick: Decimal | None = None) -> Decimal | None:
    """호가 단위로 올림 정렬(매도 지정가). 만들 수 없는 값은 None."""
    v = _num(price)
    if v is None or v <= 0:
        return None
    try:
        t = Decimal(str(tick)) if tick is not None else us_tick_size(v)
        if not t.is_finite() or t <= 0:
            return None
        d = Decimal(str(v))
        steps = (d / t).to_integral_value(rounding=ROUND_UP)
        return (steps * t).quantize(t)
    except (ArithmeticError, ValueError):
        return None


def is_aligned_price(price) -> bool:
    """이미 호가 단위에 맞는 가격인지."""
    v = _num(price)
    if v is None or v <= 0:
        return False
    aligned = align_price_down(v)
    return aligned is not None and aligned == Decimal(str(v))


def spread_pct(bid, ask) -> float | None:
    """(매도1호가-매수1호가)/중간가 × 100. 계산 불가·역전(교차)이면 None."""
    b = _num(bid)
    a = _num(ask)
    if b is None or a is None or b <= 0 or a <= 0:
        return None
    if a < b:
        return None
    mid = (a + b) / 2.0
    if mid <= 0:
        return None
    return (a - b) / mid * 100.0


# =========================================================================
# 3. 시세 파싱 (필드명 미검증 — 후보만 읽고 fail-closed)
# =========================================================================

# 아래 필드명은 국장 봇에서 확인된 이름 + 해외주식 후보 이름이다.
# 해외주식 실응답으로 확인되기 전까지는 '후보'이며, 없는 필드는 거래 보류로 이어진다.
US_QUOTE_FIELDS: dict[str, tuple[str, ...]] = {
    "last": ("last", "stck_prpr", "cur_prc", "ovrs_now_pric1", "prpr"),
    "bid1": ("bidp1", "bid1", "ovrs_bidp1"),
    "ask1": ("askp1", "ask1", "ovrs_askp1"),
    "high": ("high", "stck_hgpr", "ovrs_hgpr", "hgpr"),
    "low": ("low", "stck_lwpr", "ovrs_lwpr", "lwpr"),
    "prev_close": ("prev_close", "stck_prdy_clpr", "ovrs_prdy_clpr", "prdy_clpr"),
    "change_pct": ("change_pct", "prdy_ctrt", "ovrs_ctrt", "ctrt"),
    "volume": ("volume", "acml_vol", "ovrs_acml_vol"),
    # 달러 거래대금 필드는 아직 확인되지 않았다. 명시적 USD 필드만 쓴다
    # (국장 acml_tr_pbmn은 '백만원' 단위라 그대로 쓰면 100만 배 오차가 난다).
    "dollar_volume": ("dollar_volume", "tr_pbmn_usd", "acml_tr_pbmn_usd"),
}


def _first_raw(row: dict, names: tuple[str, ...]):
    """row에서 처음 발견된 필드의 원시값. 없으면 None."""
    if not isinstance(row, dict):
        return None
    for name in names:
        if name in row and row.get(name) is not None and str(row.get(name)).strip() != "":
            return row.get(name)
    return None


@dataclass(frozen=True)
class Quote:
    """미장 진입 판단에 필요한 시세 스냅샷. 값이 비면 None(호출부가 거부)."""

    ticker: str
    last: float | None
    bid1: float | None
    ask1: float | None
    high: float | None
    low: float | None
    prev_close: float | None
    change_pct: float | None
    volume: float | None
    dollar_volume: float | None
    fetched_ts: float | None
    exchange: str | None = None

    def quote_age_sec(self, now_ts: float | None = None) -> float | None:
        """조회 후 경과 초. 조회 시각을 모르면 None(신선도 미확인)."""
        ts = _num(self.fetched_ts)
        if ts is None:
            return None
        now = _num(now_ts)
        if now is None:
            now = datetime.now(tz=timezone.utc).timestamp()
        return max(0.0, now - ts)

    def is_fresh(self, now_ts: float | None = None, max_age_sec: float = MAX_QUOTE_AGE_SEC) -> bool:
        age = self.quote_age_sec(now_ts)
        limit = _num(max_age_sec)
        if age is None or limit is None or limit <= 0:
            return False
        return age <= limit

    def spread_pct(self) -> float | None:
        return spread_pct(self.bid1, self.ask1)

    def pullback_from_high_pct(self) -> float | None:
        """당일 고점 대비 현재가 위치(%). 0이면 고점, 음수면 눌림. 계산 불가면 None."""
        if not is_valid_price(self.last) or not is_valid_price(self.high):
            return None
        return (float(self.last) - float(self.high)) / float(self.high) * 100.0

    def as_dict(self) -> dict:
        return {
            "ticker": self.ticker,
            "last": self.last,
            "bid1": self.bid1,
            "ask1": self.ask1,
            "high": self.high,
            "change_pct": self.change_pct,
            "spread_pct": self.spread_pct(),
            "fetched_ts": self.fetched_ts,
            "exchange": self.exchange,
        }


def parse_us_quote(o0, ticker: str, *, exchange: str | None = None,
                   fetched_ts: float | None = None) -> Quote | None:
    """NH 해외주식 현재가 응답(Output_0)을 Quote로 변환한다. 실패는 None(fail-closed).

    한쪽 호가가 0·NaN·Inf·누락이면 그 필드를 None으로 남기고, 진입 판정에서 거부된다.
    현재가가 비정상이거나 티커가 형식에 맞지 않으면 Quote 자체를 만들지 않는다.
    """
    t = normalize_ticker(ticker)
    if t is None or not isinstance(o0, dict):
        return None
    last = _num(_first_raw(o0, US_QUOTE_FIELDS["last"]))
    if last is None or last <= 0:
        return None
    high = _num(_first_raw(o0, US_QUOTE_FIELDS["high"]))
    low = _num(_first_raw(o0, US_QUOTE_FIELDS["low"]))
    prev_close = _num(_first_raw(o0, US_QUOTE_FIELDS["prev_close"]))
    change = _num(_first_raw(o0, US_QUOTE_FIELDS["change_pct"]))
    if change is None and prev_close is not None and prev_close > 0:
        change = (last - prev_close) / prev_close * 100.0
    volume = _num(_first_raw(o0, US_QUOTE_FIELDS["volume"]))
    dollar_volume = _num(_first_raw(o0, US_QUOTE_FIELDS["dollar_volume"]))
    bid = _num(_first_raw(o0, US_QUOTE_FIELDS["bid1"]))
    ask = _num(_first_raw(o0, US_QUOTE_FIELDS["ask1"]))
    ts = _num(fetched_ts)
    return Quote(
        ticker=t, last=last,
        bid1=bid if bid is not None and bid > 0 else None,
        ask1=ask if ask is not None and ask > 0 else None,
        high=high if high is not None and high > 0 else None,
        low=low if low is not None and low > 0 else None,
        prev_close=prev_close if prev_close is not None and prev_close > 0 else None,
        change_pct=change,
        volume=volume if volume is not None and volume >= 0 else None,
        dollar_volume=dollar_volume if dollar_volume is not None and dollar_volume >= 0 else None,
        fetched_ts=ts,
        exchange=normalize_exchange(exchange) if exchange else None,
    )


# =========================================================================
# 4. 티커·거래소 코드
# =========================================================================

US_TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")

EXCHANGE_NAS = "NAS"   # 나스닥
EXCHANGE_NYS = "NYS"   # 뉴욕증권거래소
EXCHANGE_AMS = "AMS"   # NYSE American(구 AMEX)
US_EXCHANGES = (EXCHANGE_NAS, EXCHANGE_NYS, EXCHANGE_AMS)
EXCHANGE_LABEL = {EXCHANGE_NAS: "나스닥", EXCHANGE_NYS: "뉴욕", EXCHANGE_AMS: "아메리칸"}

_EXCHANGE_ALIASES = {
    "NASDAQ": EXCHANGE_NAS, "NAS": EXCHANGE_NAS, "NASDQ": EXCHANGE_NAS,
    "NYSE": EXCHANGE_NYS, "NYS": EXCHANGE_NYS, "NYQ": EXCHANGE_NYS,
    "AMEX": EXCHANGE_AMS, "AMS": EXCHANGE_AMS, "NYSEAMERICAN": EXCHANGE_AMS,
}


def normalize_ticker(ticker) -> str | None:
    """티커를 대문자로 정규화하고 형식을 검증한다. 형식이 틀리면 None."""
    s = str(ticker or "").strip().upper()
    return s if US_TICKER_RE.match(s) else None


def normalize_exchange(code) -> str | None:
    """거래소 코드를 NAS/NYS/AMS로 정규화한다. 모르는 코드는 None(fail-closed)."""
    s = str(code or "").strip().upper().replace(" ", "").replace("_", "")
    return _EXCHANGE_ALIASES.get(s)


# =========================================================================
# 5. 진입 판정·주문 예산(통합증거금)
# =========================================================================

MAX_BUDGET_PER_TRADE_USD = _num(os.getenv("NH_US_BUDGET_USD", "")) or 70.0
if not math.isfinite(MAX_BUDGET_PER_TRADE_USD) or MAX_BUDGET_PER_TRADE_USD <= 0:
    MAX_BUDGET_PER_TRADE_USD = 70.0     # 비정상 환경변수는 기본값으로 안전 폴백
MAX_BUDGET_PER_TRADE_USD = float(MAX_BUDGET_PER_TRADE_USD)
MAX_HOLDINGS = 3                    # 동시 보유 최대 종목 수(미장 변동성 고려)
MAX_DAILY_BUYS = 8                  # 하루 신규 진입 최대 횟수
MAX_DAILY_STOP_LOSSES = 2           # 하루 손절 2회 → 당일 신규 진입 중단
MAX_DAILY_LOSS_USD = -30.0          # 하루 누적 실현손실 한도(달러)
MAX_QUOTE_FAILURES = 3              # 시세 연속 실패 시 신규 진입 중단

MIN_PRICE_USD = 3.0                 # 최소 주가(저가·동전주 제외, $0.01 호가 전제)
MIN_CHANGE_PCT = 1.0                # 당일 최소 상승률
MAX_CHANGE_PCT = 12.0               # 당일 최대 상승률(미장 급등 추격 금지)
PULLBACK_MIN_PCT = -4.0             # 고점 대비 눌림 하한
PULLBACK_MAX_PCT = -0.5             # 고점 대비 눌림 상한(고점 추격 금지)
SPREAD_MAX_PCT = 0.25               # 호가 스프레드 상한(%)
MAX_ORDER_CHASE_PCT = 0.15          # 지정가 상한: 매수1호가 +0.15% 이내
MIN_NET_TARGET_PCT = 0.30           # 비용 차감 후 최소 순기대수익(%)

DEFAULT_FX_KRW_PER_USD = None       # 환율은 임의 기본값을 두지 않는다(모르면 예산 0)
FX_MIN_KRW_PER_USD = 500.0          # 상식 범위 밖 환율은 거부
FX_MAX_KRW_PER_USD = 4_000.0
INTEGRATED_MARGIN_HAIRCUT_PCT = 5.0  # 통합증거금 환전·수수료 여유(5%)
MIN_CASH_BUFFER_USD = 5.0            # 주문 후 남겨 둘 최소 달러 여유

REJECT_OK = "ok"
REJECT_SESSION = "session"
REJECT_HALT = "daily_halt"
REJECT_MAX_POS = "max_positions"
REJECT_INVALID_QUOTE = "invalid_quote"
REJECT_STALE_QUOTE = "stale_quote"
REJECT_PRICE = "price_too_low"
REJECT_OVERHEAT = "overheated"
REJECT_PULLBACK = "not_pulled_back"
REJECT_VOLUME = "low_dollar_volume"
REJECT_SPREAD = "wide_spread"
REJECT_BUDGET = "budget_too_small"
REJECT_NET_RETURN = "net_return_too_low"
REJECT_API_HALT = "api_halt"

REJECT_LABEL = {
    REJECT_SESSION: "미장 진입 시간 아님",
    REJECT_HALT: "당일 매매 중단",
    REJECT_MAX_POS: "동시 보유 한도",
    REJECT_INVALID_QUOTE: "시세·호가 불완전",
    REJECT_STALE_QUOTE: "지연 시세",
    REJECT_PRICE: "저가주 제외",
    REJECT_OVERHEAT: "급등·모멘텀 조건 미충족",
    REJECT_PULLBACK: "눌림 조건 미충족",
    REJECT_VOLUME: "달러 거래대금 부족",
    REJECT_SPREAD: "호가 스프레드 초과",
    REJECT_BUDGET: "예산 부족(1주 미만)",
    REJECT_NET_RETURN: "비용 차감 후 순기대수익 부족",
    REJECT_API_HALT: "API 장애로 신규 진입 차단",
}


def compute_us_budget(krw_cash=0, usd_cash=0, fx_krw_per_usd=None, *,
                      haircut_pct: float = INTEGRATED_MARGIN_HAIRCUT_PCT,
                      cap: float | None = None) -> float:
    """통합증거금 기준 1회 주문 예산(USD).

    원화 예수금을 환율로 달러 환산하고(환전·수수료 여유 haircut), 달러 예수금을 더한 뒤
    최소 여유금과 1회 상한을 적용한다. 환율이 없거나 비정상이면 0(주문 금지).
    """
    k = _num(krw_cash)
    u = _num(usd_cash)
    if k is None or u is None or k < 0 or u < 0:
        return 0.0
    fx_raw = fx_krw_per_usd if fx_krw_per_usd is not None else os.getenv("NH_US_FX_KRW_PER_USD", "")
    fx = _num(fx_raw)
    if fx is None or fx < FX_MIN_KRW_PER_USD or fx > FX_MAX_KRW_PER_USD:
        return 0.0
    h = _num(haircut_pct)
    if h is None or h < 0 or h >= 100:
        return 0.0
    limit = _num(cap) if cap is not None else MAX_BUDGET_PER_TRADE_USD
    if limit is None or limit <= 0:
        return 0.0
    usable_krw = k * (1.0 - h / 100.0)
    total_usd = u + usable_krw / fx
    budget = min(limit, total_usd - MIN_CASH_BUFFER_USD)
    if budget <= 0:
        return 0.0
    return float(Decimal(str(budget)).quantize(Decimal("0.01"), rounding=ROUND_DOWN))


def compute_order_qty(limit_price_usd, budget_usd) -> int:
    """예산 안에서 살 수 있는 최대 주 수(정수). 1주 미만이면 0."""
    p = _num(limit_price_usd)
    b = _num(budget_usd)
    if p is None or p <= 0 or b is None or b < 0:
        return 0
    try:
        qty = int((Decimal(str(b)) / Decimal(str(p))).to_integral_value(rounding=ROUND_DOWN))
    except (ArithmeticError, ValueError):
        return 0
    return max(0, qty)


def compute_limit_price(bid1, ask1, chase_pct: float = MAX_ORDER_CHASE_PCT) -> Decimal | None:
    """지정가 상한 = min(매도1호가, 매수1호가×(1+chase%)), 호가 단위 내림.

    반환 None = 계산 불가(주문 금지). 시장가는 이 함수로 만들 수 없다.
    """
    b = _num(bid1)
    a = _num(ask1)
    c = _num(chase_pct)
    if b is None or a is None or b <= 0 or a <= 0 or c is None or c < 0:
        return None
    if a < b:
        return None
    cap = b * (1.0 + c / 100.0)
    price = align_price_down(min(a, cap))
    if price is None or price <= 0:
        return None
    if price < Decimal(str(b)):
        price = align_price_down(b)
    return price


MAX_LIMIT_SLIPPAGE_PCT = 0.50      # limit_from_market 허용 슬리피지 상한(%)
DEFAULT_LIMIT_SLIPPAGE_PCT = 0.10  # 기본 지정가 산정 여유(%)
# --- 손절 전용(부이#395 4번): 급락 시 매도1호가에 걸어 체결을 기다리지 않도록 따로 둔다 ---
STOP_LOSS_MAX_SLIPPAGE_PCT = 1.00      # 손절 전용 허용 하향 폭 상한(%)
DEFAULT_STOP_LOSS_SLIPPAGE_PCT = 0.30  # 손절 전용 기본 하향 폭(%)


def limit_from_market(side, bid1, ask1, slippage_pct: float = DEFAULT_LIMIT_SLIPPAGE_PCT
                      ) -> Decimal | None:
    """현재 호가에서 Decimal 기반 지정가를 계산한다(시장가 대체).

    - 매수: min(매도1호가, 매수1호가×(1+slip%)) → 호가 단위 **내림**(비싸게 사지 않음).
    - 매도: max(매수1호가, 매도1호가×(1-slip%)) → 호가 단위 **올림**(싸게 팔지 않음).
    호가가 비정상·교차·slippage 범위 밖이면 None(주문 금지).
    """
    b = _num(bid1)
    a = _num(ask1)
    s = _num(slippage_pct)
    side_n = str(side or "").strip().lower()
    if b is None or a is None or b <= 0 or a <= 0 or a < b:
        return None
    if s is None or s < 0 or s > MAX_LIMIT_SLIPPAGE_PCT:
        return None
    bd = Decimal(str(b))
    ad = Decimal(str(a))
    sd = Decimal(str(s))
    if side_n == "buy":
        return align_price_down(min(ad, bd * (Decimal(1) + sd / Decimal(100))))
    if side_n == "sell":
        return align_price_up(max(bd, ad * (Decimal(1) - sd / Decimal(100))))
    return None


def stop_loss_limit_from_market(bid1, ask1, slippage_pct: float = DEFAULT_STOP_LOSS_SLIPPAGE_PCT
                                ) -> Decimal | None:
    """손절 전용 **공격적** 매도 지정가: 매수1호가에서 `slip%`만큼 더 낮춰 호가 단위 내림.

    급락장에서 매도1호가(=`limit_from_market("sell")`의 가격)에 걸면 가격이 밀려 체결이 늦거나
    아예 걸리지 않는다. 손절은 '지금 팔린다'가 목적이므로 매수1호가 기준으로 내려 잡는다.
    매수1호가가 없거나 교차 호가(매도1호가 < 매수1호가)면 None(주문 금지 → 수동 청산 검토).
    매도1호가만 없는 경우는 매수1호가 기준으로 계산한다(급락장에서 매도 호가가 비는 경우).
    """
    b = _num(bid1)
    a = _num(ask1)
    s = _num(slippage_pct)
    if b is None or b <= 0:
        return None
    if a is not None and a > 0 and a < b:
        return None
    if s is None or s < 0 or s > STOP_LOSS_MAX_SLIPPAGE_PCT:
        return None
    bd = Decimal(str(b))
    sd = Decimal(str(s))
    price = align_price_down(bd * (Decimal(1) - sd / Decimal(100)))
    if price is None or price <= 0:
        return None
    return price


def exit_limit_from_market(reason, bid1, ask1, *, slippage_pct: float | None = None
                           ) -> Decimal | None:
    """청산 사유에 맞는 매도 지정가를 고른다.

    - 손절(`stop_loss`) → `stop_loss_limit_from_market`(매수1호가 기준 하향, 공격적).
    - 그 밖의 청산(익절·트레일링·마감정리) → `limit_from_market("sell", ...)`(매수1호가~매도1호가 사이).
    """
    r = str(reason or "").strip().lower()
    if r in ("stop_loss", "stop", "loss"):
        slip = DEFAULT_STOP_LOSS_SLIPPAGE_PCT if slippage_pct is None else slippage_pct
        return stop_loss_limit_from_market(bid1, ask1, slip)
    slip = DEFAULT_LIMIT_SLIPPAGE_PCT if slippage_pct is None else slippage_pct
    return limit_from_market("sell", bid1, ask1, slip)


def enforce_limit_only(spec: "USSessionSpec | None", order_type: str = "limit") -> bool:
    """미장은 모든 세션에서 시장가를 금지한다(확장시간은 특히 지정가만).

    지정가가 아닌 주문 유형이면 ValueError. 통과하면 True.
    """
    kind = str(order_type or "").strip().lower()
    if kind != "limit":
        where = "확장시간" if spec is not None and spec.limit_only else "미장"
        raise ValueError(f"{where}은 지정가만 허용됩니다: {order_type!r}")
    return True


@dataclass(frozen=True)
class EntryDecision:
    ok: bool
    ticker: str
    reason: str
    detail: str
    limit_price: Decimal | None = None
    qty: int = 0

    @property
    def notional_usd(self) -> float:
        if self.limit_price is None:
            return 0.0
        return float(self.limit_price) * int(self.qty)

    def as_dict(self) -> dict:
        return {
            "ok": self.ok, "ticker": self.ticker, "reason": self.reason,
            "detail": self.detail, "limit_price": float(self.limit_price) if self.limit_price else None,
            "qty": self.qty, "notional_usd": round(self.notional_usd, 2),
        }


def evaluate_entry(quote: Quote | None, now: datetime | None = None, *,
                   session: USSessionSpec | None = None,
                   state: "RiskState | None" = None,
                   api_guard: "ApiFailSafe | None" = None,
                   open_positions: int = 0,
                   budget_usd: float | None = None,
                   now_ts: float | None = None,
                   min_dollar_volume: float | None = None,
                   expected_gross_pct: float | None = None,
                   min_net_pct: float = MIN_NET_TARGET_PCT) -> EntryDecision:
    """미장 신규 진입 1건을 판정한다(검사 순서 고정·첫 실패 사유 반환).

    순서: 장 시간 → 당일 중단/진입 횟수 → API 차단 → 동시 보유 → 시세 존재 → 티커 → 최소가
          → 시세 신선도 → 등락률 → 눌림 → 달러 거래대금(옵션) → 스프레드
          → 순기대수익(옵션) → 지정가 → 수량
    """
    session = session or classify_session(now)
    ticker = getattr(quote, "ticker", "") or ""

    def reject(reason: str, detail: str) -> EntryDecision:
        return EntryDecision(False, ticker, reason, detail)

    if not session.entry_allowed:
        return reject(REJECT_SESSION, f"{session.reason} → 신규 매수 금지")
    if state is not None:
        # 새 ET 거래일이면 전날 halt·진입 횟수를 먼저 초기화한다(자정 이후에도 어제 중단이 남지 않게).
        state.roll_day(session.now_et)
        allowed, why = state.can_open(open_positions)
        if not allowed:
            return reject(why, state.halt_reason or "당일 매매 중단 조건 충족")
    if api_guard is not None and not api_guard.can_enter():
        return reject(REJECT_API_HALT,
                      f"API 장애 차단 중({api_guard.last_error or '연속 실패'}) — 재연결·잔고/주문 복원 후 재개")
    if int(open_positions) >= MAX_HOLDINGS:
        return reject(REJECT_MAX_POS, f"보유 {open_positions}종목 ≥ 동시 한도 {MAX_HOLDINGS}")
    if quote is None:
        return reject(REJECT_INVALID_QUOTE, "시세 없음(fail-closed)")
    if normalize_ticker(ticker) is None:
        return reject(REJECT_INVALID_QUOTE, f"티커 형식 오류({ticker!r})")
    if not is_valid_price(quote.last):
        return reject(REJECT_INVALID_QUOTE, f"현재가 비정상({quote.last!r})")
    if float(quote.last) < MIN_PRICE_USD:
        return reject(REJECT_PRICE, f"현재가 ${float(quote.last):,.2f} < 최소 ${MIN_PRICE_USD:,.2f}")

    if not quote.is_fresh(now_ts):
        age = quote.quote_age_sec(now_ts)
        return reject(REJECT_STALE_QUOTE,
                      "시세 조회 시각 미상" if age is None else
                      f"시세 경과 {age:.1f}초 > 허용 {MAX_QUOTE_AGE_SEC:.1f}초")

    change = _num(quote.change_pct)
    if change is None:
        return reject(REJECT_INVALID_QUOTE, f"등락률 비정상({quote.change_pct!r})")
    if change > MAX_CHANGE_PCT:
        return reject(REJECT_OVERHEAT, f"당일 {change:+.2f}% > 상한 +{MAX_CHANGE_PCT:.1f}% (급등 추격 금지)")
    if change < MIN_CHANGE_PCT:
        return reject(REJECT_OVERHEAT, f"당일 {change:+.2f}% < 하한 +{MIN_CHANGE_PCT:.1f}% (상승 모멘텀 없음)")

    pull = quote.pullback_from_high_pct()
    if pull is None:
        return reject(REJECT_INVALID_QUOTE, "고가/현재가로 눌림을 계산할 수 없음")
    if pull > PULLBACK_MAX_PCT:
        return reject(REJECT_PULLBACK, f"고점 대비 {pull:+.2f}% (≤ {PULLBACK_MAX_PCT:.1f}% 눌림 필요 — 고점 추격 금지)")
    if pull < PULLBACK_MIN_PCT:
        return reject(REJECT_PULLBACK, f"고점 대비 {pull:+.2f}% (< {PULLBACK_MIN_PCT:.1f}% — 과도한 이탈)")

    if min_dollar_volume is not None:
        need = _num(min_dollar_volume)
        have = _num(quote.dollar_volume)
        if need is None or need < 0 or have is None:
            return reject(REJECT_VOLUME, "달러 거래대금 미확인(fail-closed)")
        if have < need:
            return reject(REJECT_VOLUME, f"달러 거래대금 ${have:,.0f} < 하한 ${need:,.0f}")

    spread = quote.spread_pct()
    if spread is None:
        return reject(REJECT_INVALID_QUOTE, "매수1호가/매도1호가 비정상·역전 → 스프레드 계산 불가")
    if spread > SPREAD_MAX_PCT:
        return reject(REJECT_SPREAD, f"스프레드 {spread:.3f}% > 상한 {SPREAD_MAX_PCT:.2f}%")

    if expected_gross_pct is not None:
        net = net_expected_return_pct(expected_gross_pct)
        if net is None or not meets_net_target(expected_gross_pct, min_net_pct):
            return reject(REJECT_NET_RETURN,
                          f"총 기대 {_num(expected_gross_pct)}% − 왕복수수료 "
                          f"{US_ROUND_TRIP_FEE_PCT_DEFAULT:.2f}% − SEC Fee → "
                          f"순기대 {net if net is None else round(net, 3)}% < {_num(min_net_pct)}%")

    limit_price = compute_limit_price(quote.bid1, quote.ask1)
    if limit_price is None or limit_price <= 0:
        return reject(REJECT_INVALID_QUOTE, "지정가 계산 실패(호가 단위 정렬 불가)")
    budget = MAX_BUDGET_PER_TRADE_USD if budget_usd is None else budget_usd
    qty = compute_order_qty(limit_price, budget)
    if qty <= 0:
        return reject(REJECT_BUDGET,
                      f"예산 ${_num(budget) or 0:,.2f}로 ${float(limit_price):,.2f} 1주 미만")
    return EntryDecision(True, ticker, REJECT_OK,
                         f"진입 가능: ${float(limit_price):,.2f} × {qty}주 "
                         f"(${float(limit_price) * qty:,.2f})",
                         limit_price=limit_price, qty=qty)


# =========================================================================
# 6. 청산 규칙 (ATR 1차 익절·본절 잠금·트레일링·타이트 손절)
# =========================================================================

STOP_LOSS_PCT_MIN = -2.5            # 가장 넓은 손절
STOP_LOSS_PCT_MAX = -2.0            # 가장 타이트한 손절
STOP_LOSS_PCT_DEFAULT = -2.2        # 기본값(범위 안)
FIRST_TAKE_PROFIT_PCT = 3.0         # ATR 계산 불가 시 1차 익절 폴백
FINAL_TAKE_PROFIT_PCT = 15.0        # 최종 익절
TRAILING_DROP_PCT = 1.5             # 트레일링 여유폭(고점 대비 %)
TRAILING_DROP_WIDE_PCT = 2.5        # +6% 이상 강한 종목 여유폭
TRAILING_WIDE_AT_PEAK_PCT = 6.0     # 이 고점 이상이면 넓은 여유폭
BEP_LOCK_PCT = 0.3                  # 1차 익절 후 본절 잠금(비용 포함 최소 +0.3%)
TP1_ATR_MULT = 2.5                  # 1차 익절 = ATR(%) × 2.5
TP1_MIN_PCT = 2.0
TP1_MAX_PCT = 5.0
ATR_PERIOD = 14

INDEX_PANIC_PCT = -2.0              # SPY/QQQ 중 하나라도 이 이하 급락 시 당일 신규 진입 중단
INDEX_SYMBOLS = ("SPY", "QQQ")

# 해외주식 비용·순기대수익 필터(SEC Fee 포함)
US_ROUND_TRIP_FEE_PCT_DEFAULT = 0.25   # 왕복 수수료 기본 가정(0.18~0.50% 범위)
US_ROUND_TRIP_FEE_MIN_PCT = 0.18
US_ROUND_TRIP_FEE_MAX_PCT = 0.50
# SEC Section 31 수수료(매도 금액 기준). 2025년 기준 $27.80 / $1,000,000 = 0.0000278.
# 요율은 바뀔 수 있어 환경변수로 교체한다.
SEC_FEE_RATE = _num(os.getenv("NH_US_SEC_FEE_RATE", "")) or 0.0000278


def normalize_round_trip_fee_pct(value) -> float:
    """해외주식 왕복 수수료(%)를 0.18~0.50% 범위로 클램프. 비정상은 기본 0.25%."""
    v = _num(value)
    if v is None:
        return US_ROUND_TRIP_FEE_PCT_DEFAULT
    return float(min(US_ROUND_TRIP_FEE_MAX_PCT, max(US_ROUND_TRIP_FEE_MIN_PCT, v)))


def net_expected_return_pct(gross_pct, round_trip_fee_pct=None, sec_fee_rate=None
                            ) -> float | None:
    """총 기대수익률(%)에서 왕복 수수료와 SEC Fee를 뺀 순기대수익률(%)(추정).

    `sec_fee_rate`는 매도 금액 대비 비율(0.0000278 = 0.00278%). 계산 불가면 None.
    """
    g = _num(gross_pct)
    if g is None:
        return None
    fee = normalize_round_trip_fee_pct(round_trip_fee_pct)
    rate = SEC_FEE_RATE if sec_fee_rate is None else _num(sec_fee_rate)
    if rate is None or rate < 0 or rate > 0.01:
        return None
    return g - fee - rate * 100.0


def meets_net_target(gross_pct, min_net_pct: float = MIN_NET_TARGET_PCT, *,
                     round_trip_fee_pct=None, sec_fee_rate=None) -> bool:
    """수수료·SEC Fee 차감 후 순기대수익이 기준 이상인지(fail-closed: 계산 불가 False)."""
    target = _num(min_net_pct)
    net = net_expected_return_pct(gross_pct, round_trip_fee_pct, sec_fee_rate)
    if target is None or net is None:
        return False
    return net >= target


def estimate_round_trip_cost_usd(entry_notional_usd, exit_notional_usd=None, *,
                                 round_trip_fee_pct=None, sec_fee_rate=None) -> float | None:
    """왕복 비용(수수료+SEC Fee)을 달러로 추정한다. 계산 불가면 None."""
    entry = _num(entry_notional_usd)
    exit_ = _num(exit_notional_usd) if exit_notional_usd is not None else entry
    if entry is None or exit_ is None or entry < 0 or exit_ < 0:
        return None
    fee = normalize_round_trip_fee_pct(round_trip_fee_pct)
    rate = SEC_FEE_RATE if sec_fee_rate is None else _num(sec_fee_rate)
    if rate is None or rate < 0 or rate > 0.01:
        return None
    cost = (entry + exit_) * fee / 100.0 + exit_ * rate
    return float(Decimal(str(cost)).quantize(Decimal("0.0001"), rounding=ROUND_DOWN))


def normalize_stop_loss_pct(value) -> float:
    """손절선을 -2.5%~-2.0% 범위로 클램프한다. 비정상 값은 기본 -2.2%."""
    v = _num(value)
    if v is None:
        return STOP_LOSS_PCT_DEFAULT
    return float(min(STOP_LOSS_PCT_MAX, max(STOP_LOSS_PCT_MIN, v)))


def _bar_triplet(bar):
    """일봉(dict/tuple)에서 (고가, 저가, 종가)를 꺼낸다. 비정상이면 None."""
    if isinstance(bar, dict):
        h = _num(bar.get("high", bar.get("hgpr")))
        l = _num(bar.get("low", bar.get("lwpr")))
        c = _num(bar.get("close", bar.get("clpr")))
    elif isinstance(bar, (list, tuple)) and len(bar) >= 3:
        h, l, c = _num(bar[0]), _num(bar[1]), _num(bar[2])
    else:
        return None
    if h is None or l is None or c is None or h <= 0 or l <= 0 or c <= 0 or h < l:
        return None
    return h, l, c


def compute_atr14(bars, period: int = ATR_PERIOD) -> float | None:
    """일봉 ATR(14) — Wilder 평활. 데이터 부족·비정상 봉이면 None(fail-closed)."""
    try:
        p = int(period)
    except (TypeError, ValueError):
        return None
    if p <= 0 or not isinstance(bars, (list, tuple)) or len(bars) < p + 1:
        return None
    trs: list[float] = []
    prev_close = None
    for bar in bars:
        triplet = _bar_triplet(bar)
        if triplet is None:
            return None
        h, l, c = triplet
        if prev_close is None:
            trs.append(h - l)
        else:
            trs.append(max(h - l, abs(h - prev_close), abs(l - prev_close)))
        prev_close = c
    atr = sum(trs[1:p + 1]) / p
    for tr in trs[p + 1:]:
        atr = (atr * (p - 1) + tr) / p
    return atr if math.isfinite(atr) and atr > 0 else None


def atr_tp1_pct(atr_usd, entry_price_usd) -> float:
    """ATR 기반 1차 익절선(%). 계산 불가면 3.0%, 결과는 2.0~5.0%로 클램프."""
    atr = _num(atr_usd)
    price = _num(entry_price_usd)
    if atr is None or price is None or atr <= 0 or price <= 0:
        return FIRST_TAKE_PROFIT_PCT
    pct = atr / price * 100.0 * TP1_ATR_MULT
    if not math.isfinite(pct):
        return FIRST_TAKE_PROFIT_PCT
    return float(min(TP1_MAX_PCT, max(TP1_MIN_PCT, pct)))


def trailing_drop_pct(peak_pnl_pct) -> float:
    """고점 수익률에 따른 트레일링 여유폭(%): +6% 이상이면 2.5%, 아니면 1.5%."""
    peak = _num(peak_pnl_pct)
    if peak is None:
        return TRAILING_DROP_PCT
    return TRAILING_DROP_WIDE_PCT if peak >= TRAILING_WIDE_AT_PEAK_PCT else TRAILING_DROP_PCT


@dataclass
class Position:
    """봇이 관리하는 미장 포지션. 수동 보유분은 여기에 넣지 않는다."""

    ticker: str
    qty: int
    avg_price: float
    tp1_pct: float = FIRST_TAKE_PROFIT_PCT
    stop_loss_pct: float = STOP_LOSS_PCT_DEFAULT
    half_sold: bool = False
    trailing_active: bool = False
    peak_pnl_pct: float = 0.0
    entered_at: float | None = None

    def __post_init__(self):
        self.ticker = normalize_ticker(self.ticker) or str(self.ticker or "").strip().upper()
        try:
            self.qty = int(self.qty)
        except (TypeError, ValueError):
            self.qty = 0
        self.avg_price = _num(self.avg_price) or 0.0
        tp1 = _num(self.tp1_pct)
        self.tp1_pct = float(tp1) if tp1 is not None and 0.5 <= tp1 <= 20 else FIRST_TAKE_PROFIT_PCT
        self.stop_loss_pct = normalize_stop_loss_pct(self.stop_loss_pct)
        self.peak_pnl_pct = _num(self.peak_pnl_pct) or 0.0

    @property
    def remaining_qty(self) -> int:
        return max(0, int(self.qty))


def evaluate_position(pos: Position, last_price_usd) -> dict:
    """보유 포지션의 다음 행동을 판정한다.

    순서: 손절 → 최종 익절 → (1차 익절 전) 절반 익절/트레일링 시작 → 트레일링 이탈.
    `pos.peak_pnl_pct`는 이 함수가 갱신한다(고점 추적).
    반환된 절반 익절·트레일링 시작은 **체결 확인 후 호출자가** `half_sold`/`trailing_active`와
    수량을 반영해야 한다(주문 접수만으로 상태를 바꾸지 않는다).
    반환 action: exit_all / take_profit_half / start_trailing / hold / skip.
    손절(exit_all/stop_loss)에는 `price_basis="stop_loss_bid_down"`가 붙는다 — 호출자는 이 경우
    `stop_loss_limit_from_market`(또는 `exit_limit_from_market`)으로 매도가를 계산해야 한다.
    """
    last = _num(last_price_usd)
    avg = _num(pos.avg_price)
    if last is None or last <= 0 or avg is None or avg <= 0:
        return {"action": "skip", "reason": "invalid_price",
                "detail": f"현재가/평단 비정상(last={last_price_usd!r}, avg={pos.avg_price!r})"}
    if int(pos.qty) <= 0:
        return {"action": "skip", "reason": "no_position", "detail": "보유 수량 0"}

    pnl = (last - avg) / avg * 100.0
    pos.peak_pnl_pct = max(float(pos.peak_pnl_pct or 0.0), pnl)
    peak = pos.peak_pnl_pct

    if pnl <= pos.stop_loss_pct:
        return {"action": "exit_all", "reason": "stop_loss", "pnl_pct": pnl,
                "price_basis": "stop_loss_bid_down",
                "detail": f"{pnl:+.2f}% ≤ 손절 {pos.stop_loss_pct:.1f}% → 전량 손절"}
    if pnl >= FINAL_TAKE_PROFIT_PCT:
        return {"action": "exit_all", "reason": "final_take_profit", "pnl_pct": pnl,
                "detail": f"{pnl:+.2f}% ≥ 최종 익절 {FINAL_TAKE_PROFIT_PCT:.1f}% → 전량 익절"}

    if not pos.half_sold and not pos.trailing_active:
        if pnl >= pos.tp1_pct:
            floor = max(BEP_LOCK_PCT, peak - trailing_drop_pct(peak))
            if int(pos.qty) >= 2:
                half = int(pos.qty) // 2
                return {"action": "take_profit_half", "reason": "tp1", "pnl_pct": pnl,
                        "qty": half, "floor_pct": floor,
                        "detail": f"{pnl:+.2f}% ≥ 1차 익절 {pos.tp1_pct:.2f}% → {half}주 절반 익절"}
            return {"action": "start_trailing", "reason": "tp1", "pnl_pct": pnl,
                    "floor_pct": floor,
                    "detail": f"{pnl:+.2f}% ≥ 1차 익절 {pos.tp1_pct:.2f}% → 1주 트레일링 시작"}
        return {"action": "hold", "reason": "hold", "pnl_pct": pnl,
                "detail": f"{pnl:+.2f}% 보유 유지(1차 익절 {pos.tp1_pct:.2f}% 미달)"}

    floor = max(BEP_LOCK_PCT, peak - trailing_drop_pct(peak))
    if pnl <= floor:
        return {"action": "exit_all", "reason": "trailing_stop", "pnl_pct": pnl,
                "floor_pct": floor,
                "detail": f"{pnl:+.2f}% ≤ 트레일링 바닥 {floor:.2f}%(고점 {peak:+.2f}%) → 전량 익절"}
    return {"action": "hold", "reason": "trailing", "pnl_pct": pnl, "floor_pct": floor,
            "detail": f"{pnl:+.2f}% 보유 유지(트레일링 바닥 {floor:.2f}%)"}


# =========================================================================
# 7. 리스크 상태 (당일 중단·손절 집계·지수 킬스위치)
# =========================================================================


def trade_date_et(now: datetime | None = None) -> str:
    """미장 거래일(ET 기준 날짜). KST 자정이 지나도 같은 장이면 같은 날짜다."""
    return to_et(now).date().isoformat()


@dataclass
class RiskState:
    """미장 당일 리스크 상태. 날짜(ET)가 바뀌면 자동 초기화된다."""

    trade_date: str = ""
    entries: int = 0
    stop_losses: int = 0
    realized_pnl_usd: float = 0.0
    quote_failures: int = 0
    halted: bool = False
    halt_reason: str = ""

    def roll_day(self, now: datetime | None = None) -> bool:
        """ET 날짜가 바뀌었으면 초기화하고 True."""
        today = trade_date_et(now)
        if self.trade_date == today:
            return False
        self.trade_date = today
        self.entries = 0
        self.stop_losses = 0
        self.realized_pnl_usd = 0.0
        self.quote_failures = 0
        self.halted = False
        self.halt_reason = ""
        return True

    def halt(self, reason: str) -> None:
        self.halted = True
        self.halt_reason = str(reason)

    def can_open(self, open_positions: int = 0) -> tuple[bool, str]:
        """신규 진입 가능 여부 (이유 코드는 REJECT_*)."""
        if self.halted:
            return False, REJECT_HALT
        if self.quote_failures >= MAX_QUOTE_FAILURES:
            return False, REJECT_HALT
        if self.entries >= MAX_DAILY_BUYS:
            return False, REJECT_HALT
        if int(open_positions) >= MAX_HOLDINGS:
            return False, REJECT_MAX_POS
        return True, REJECT_OK

    def register_quote_failure(self) -> int:
        self.quote_failures += 1
        if self.quote_failures >= MAX_QUOTE_FAILURES and not self.halted:
            self.halt(f"시세 연속 {self.quote_failures}회 실패 — 신규 진입 중단")
        return self.quote_failures

    def register_quote_success(self) -> None:
        self.quote_failures = 0

    def register_entry(self) -> int:
        self.entries += 1
        return self.entries

    def register_exit(self, pnl_pct, pnl_usd, *, stop_loss_pct=None,
                      now: datetime | None = None) -> dict:
        """청산 1건을 집계한다. 손절 2회 또는 누적 손실 한도에서 당일 중단."""
        self.roll_day(now)
        pnl_pct_v = _num(pnl_pct)
        pnl_usd_v = _num(pnl_usd)
        if pnl_usd_v is None:
            pnl_usd_v = 0.0
        self.realized_pnl_usd += float(pnl_usd_v)
        threshold = normalize_stop_loss_pct(stop_loss_pct if stop_loss_pct is not None
                                            else STOP_LOSS_PCT_DEFAULT)
        out = {"stop_loss": False, "halted": self.halted, "reason": self.halt_reason}
        if pnl_pct_v is not None and pnl_pct_v <= threshold:
            self.stop_losses += 1
            out["stop_loss"] = True
            if self.stop_losses >= MAX_DAILY_STOP_LOSSES and not self.halted:
                self.halt(f"당일 손절 {self.stop_losses}회 — 미장 신규 진입 중단")
        if self.realized_pnl_usd <= MAX_DAILY_LOSS_USD and not self.halted:
            self.halt(f"당일 누적 손실 ${self.realized_pnl_usd:,.2f} ≤ ${MAX_DAILY_LOSS_USD:,.2f}")
        out["halted"] = self.halted
        out["reason"] = self.halt_reason
        return out


def evaluate_index_crash(changes: dict | None, threshold_pct: float = INDEX_PANIC_PCT) -> dict:
    """지수 급락 킬스위치. SPY·QQQ 중 하나라도 threshold 이하면 중단.

    지수 데이터가 없거나 비정상이면 '모름'으로 보고 신규 진입을 막는다(fail-closed).
    반환: {"halted": bool, "worst": float|None, "symbol": str|None, "reason": str}
    """
    th = _num(threshold_pct)
    if th is None or th >= 0:
        return {"halted": True, "worst": None, "symbol": None, "reason": "킬스위치 기준값 비정상"}
    if not isinstance(changes, dict) or not changes:
        return {"halted": True, "worst": None, "symbol": None,
                "reason": "지수 등락률 없음 → 판단 불가(신규 진입 중단)"}
    vals: dict[str, float] = {}
    for sym in INDEX_SYMBOLS:
        if sym in changes:
            v = _num(changes.get(sym))
            if v is not None:
                vals[sym] = v
    if not vals:
        return {"halted": True, "worst": None, "symbol": None,
                "reason": "지수 등락률이 모두 비정상 → 판단 불가(신규 진입 중단)"}
    sym, worst = min(vals.items(), key=lambda kv: kv[1])
    if worst <= th:
        return {"halted": True, "worst": worst, "symbol": sym,
                "reason": f"{sym} {worst:+.2f}% ≤ {th:.1f}% — 지수 급락 킬스위치"}
    return {"halted": False, "worst": worst, "symbol": sym,
            "reason": f"{sym} {worst:+.2f}% (기준 {th:.1f}% 미달)"}


# =========================================================================
# 8. 주문 상태 머신 (지정가·미체결 취소·중복 방지)
# =========================================================================

STATE_SUBMITTING = "SUBMITTING"   # 주문 요청 전/접수 미확인(잠금 유지)
STATE_PENDING = "PENDING"         # 거래소 접수, 체결 대기
STATE_PARTIAL = "PARTIAL"         # 부분 체결
STATE_FILLED = "FILLED"           # 전량 체결
STATE_CANCELING = "CANCELING"     # 취소 요청(확인 대기)
STATE_CANCELED = "CANCELED"       # 취소 확인
STATE_REJECTED = "REJECTED"       # 명시적 거절

ACTIVE_STATES = frozenset({STATE_SUBMITTING, STATE_PENDING, STATE_PARTIAL, STATE_CANCELING})
TERMINAL_STATES = frozenset({STATE_FILLED, STATE_CANCELED, STATE_REJECTED})

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    STATE_SUBMITTING: frozenset({STATE_PENDING, STATE_PARTIAL, STATE_FILLED, STATE_REJECTED}),
    STATE_PENDING: frozenset({STATE_PARTIAL, STATE_FILLED, STATE_CANCELING, STATE_CANCELED, STATE_REJECTED}),
    STATE_PARTIAL: frozenset({STATE_PARTIAL, STATE_FILLED, STATE_CANCELING, STATE_CANCELED}),
    STATE_CANCELING: frozenset({STATE_CANCELED, STATE_PENDING, STATE_PARTIAL, STATE_FILLED}),
    STATE_FILLED: frozenset(),
    STATE_CANCELED: frozenset(),
    STATE_REJECTED: frozenset(),
}

ORDER_UNFILLED_TIMEOUT_SEC = 90     # 기본 미체결 취소 판정 시간
ORDER_TIMEOUT_MIN_SEC = 30          # 허용 하한
ORDER_TIMEOUT_MAX_SEC = 180         # 허용 상한
CANCEL_CONFIRM_GRACE_SEC = 15       # 취소 요청 후 확인 유예(초)
ORDER_COOLDOWN_SEC = 180            # 같은 종목 재주문 쿨다운(초)


class InvalidTransition(ValueError):
    """허용되지 않은 주문 상태 전이."""


class DuplicateOrderError(RuntimeError):
    """같은 종목에 살아 있는 주문이 있는데 새 주문을 시도."""


def can_transition(current: str, new: str) -> bool:
    """주문 상태 전이가 가능한지."""
    return new in ALLOWED_TRANSITIONS.get(str(current), frozenset())


def transition(record: "OrderRecord", new_state: str, **updates) -> "OrderRecord":
    """상태를 전이하고 필드를 갱신한다. 허용되지 않으면 InvalidTransition."""
    new_state = str(new_state)
    if new_state not in ALLOWED_TRANSITIONS:
        raise InvalidTransition(f"알 수 없는 주문 상태: {new_state!r}")
    if not can_transition(record.state, new_state):
        raise InvalidTransition(f"{record.ticker} {record.order_id}: {record.state} → {new_state} 불가")
    for key, value in updates.items():
        if key in ("order_id", "ticker", "state"):
            raise ValueError(f"보호 필드는 변경할 수 없습니다: {key}")
        setattr(record, key, value)
    record.state = new_state
    return record


@dataclass
class OrderRecord:
    """미장 지정가 주문 1건의 추적 상태(호출자가 보관). 시장가는 이 구조로 만들 수 없다."""

    order_id: str
    ticker: str
    side: str
    qty: int
    limit_price: Decimal
    exchange: str
    created_ts: float
    state: str = STATE_SUBMITTING
    filled_qty: int = 0
    avg_fill_price: float = 0.0
    order_no: str = ""
    cancel_requested_ts: float | None = None
    reject_reason: str = ""

    @property
    def remaining_qty(self) -> int:
        return max(0, int(self.qty) - int(self.filled_qty))

    @property
    def is_active(self) -> bool:
        return self.state in ACTIVE_STATES


class OrderBook:
    """종목별 활성 주문을 들고 있는 메모리 장부(중복 주문 방지).

    파일에 저장하지 않는다 — 재시작 대사는 호출자(실전 봇)가 계좌 미체결 조회로 한다.
    """

    def __init__(self):
        self.records: dict[str, OrderRecord] = {}
        self._seq = 0

    def get(self, order_id: str) -> OrderRecord | None:
        return self.records.get(str(order_id))

    def active_for(self, ticker: str) -> OrderRecord | None:
        t = normalize_ticker(ticker) or str(ticker or "").strip().upper()
        for rec in self.records.values():
            if rec.ticker == t and rec.is_active:
                return rec
        return None

    def can_submit(self, ticker: str) -> bool:
        return self.active_for(ticker) is None

    def active_tickers(self) -> set[str]:
        return {rec.ticker for rec in self.records.values() if rec.is_active}

    def new_order(self, ticker, side, qty, limit_price, exchange, *,
                  now_ts: float | None = None) -> OrderRecord:
        """주문 의도 기록(전송 전). 같은 종목에 활성 주문이 있으면 DuplicateOrderError."""
        t = normalize_ticker(ticker)
        if t is None:
            raise ValueError(f"티커 형식 오류: {ticker!r}")
        s = str(side or "").strip().lower()
        if s not in ("buy", "sell"):
            raise ValueError(f"side는 'buy'/'sell'만 허용: {side!r}")
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            raise ValueError(f"수량은 1 이상의 정수: {qty!r}")
        price = align_price_down(limit_price)
        if price is None or price <= 0:
            raise ValueError(f"지정가는 0보다 큰 호가 단위 가격이어야 합니다: {limit_price!r}")
        ex = normalize_exchange(exchange)
        if ex is None:
            raise ValueError(f"거래소 코드는 {US_EXCHANGES} 중 하나: {exchange!r}")
        if not self.can_submit(t):
            active = self.active_for(t)
            raise DuplicateOrderError(f"{t}에 활성 주문이 있습니다({active.state}, {active.order_id})")
        ts = _num(now_ts)
        if ts is None:
            ts = datetime.now(tz=timezone.utc).timestamp()
        self._seq += 1
        oid = f"US-{t}-{int(ts * 1000)}-{self._seq}"
        rec = OrderRecord(order_id=oid, ticker=t, side=s, qty=int(qty), limit_price=price,
                          exchange=ex, created_ts=float(ts))
        self.records[oid] = rec
        return rec

    def mark_ack(self, order_id: str, order_no: str = "") -> OrderRecord:
        rec = self._require(order_id)
        return transition(rec, STATE_PENDING, order_no=str(order_no or rec.order_no or ""))

    def apply_fill(self, order_id: str, cumulative_filled, fill_price=None) -> OrderRecord:
        """누적 체결 수량·체결가를 반영한다(부분/전량). 수량은 줄어들 수 없다."""
        rec = self._require(order_id)
        try:
            new_filled = int(cumulative_filled)
        except (TypeError, ValueError):
            raise ValueError(f"누적 체결 수량이 정수가 아닙니다: {cumulative_filled!r}")
        if new_filled < int(rec.filled_qty):
            raise ValueError(f"체결 수량은 줄어들 수 없습니다: {rec.filled_qty} → {new_filled}")
        if new_filled > int(rec.qty):
            raise ValueError(f"체결 수량 {new_filled} > 주문 수량 {rec.qty}")
        price = _num(fill_price)
        prev_filled, prev_avg = int(rec.filled_qty), float(rec.avg_fill_price or 0.0)
        if new_filled > prev_filled:
            # 체결 수량이 늘었는데 체결가가 없으면 평단·손익이 오염된다 → 반영하지 않는다.
            if price is None or price <= 0:
                raise ValueError(f"체결가가 비정상입니다: {fill_price!r}")
            added = new_filled - prev_filled
            rec.avg_fill_price = (prev_avg * prev_filled + price * added) / new_filled
        rec.filled_qty = new_filled
        target = STATE_FILLED if new_filled >= int(rec.qty) else STATE_PARTIAL
        if target != rec.state:
            transition(rec, target)
        return rec

    def request_cancel(self, order_id: str, *, now_ts: float | None = None) -> OrderRecord:
        rec = self._require(order_id)
        ts = _num(now_ts)
        if ts is None:
            ts = datetime.now(tz=timezone.utc).timestamp()
        return transition(rec, STATE_CANCELING, cancel_requested_ts=float(ts))

    def confirm_cancel(self, order_id: str) -> OrderRecord:
        return transition(self._require(order_id), STATE_CANCELED)

    def reject(self, order_id: str, reason: str = "") -> OrderRecord:
        return transition(self._require(order_id), STATE_REJECTED, reject_reason=str(reason or ""))

    def _require(self, order_id: str) -> OrderRecord:
        rec = self.get(order_id)
        if rec is None:
            raise KeyError(f"주문을 찾을 수 없습니다: {order_id!r}")
        return rec


def validate_order_timeout(sec) -> int:
    """미체결 취소 타임아웃은 30~180초만 허용한다(범위 밖은 설정 오류)."""
    v = _num(sec)
    if v is None or v < ORDER_TIMEOUT_MIN_SEC or v > ORDER_TIMEOUT_MAX_SEC:
        raise ValueError(f"미체결 취소 타임아웃은 {ORDER_TIMEOUT_MIN_SEC}~{ORDER_TIMEOUT_MAX_SEC}초만 허용: {sec!r}")
    return int(v)


def plan_unfilled_order(record: OrderRecord, now_ts: float | None = None, *,
                        timeout_sec: float = ORDER_UNFILLED_TIMEOUT_SEC,
                        cancel_available: bool = True) -> dict:
    """미체결 주문의 다음 행동을 정한다.

    반환 action:
      done          잔량 0 또는 이미 종료(FILLED/CANCELED/REJECTED)
      wait          타임아웃 전
      cancel        취소 요청 시점(타임아웃 도달)
      await_cancel  취소 요청 후 확인 대기(유예 15초)
      escalate      취소 확인 실패·취소 경로 없음 → 수동 대사 필요
    """
    timeout = validate_order_timeout(timeout_sec)
    ts = _num(now_ts)
    if ts is None:
        ts = datetime.now(tz=timezone.utc).timestamp()
    ts = float(ts)
    remaining = int(record.remaining_qty)
    elapsed = max(0.0, ts - float(record.created_ts))
    if record.state in TERMINAL_STATES or remaining <= 0:
        return {"action": "done", "remaining": remaining, "elapsed": elapsed,
                "state": record.state, "reason": "종료된 주문"}
    if record.state == STATE_CANCELING:
        req_ts = _num(record.cancel_requested_ts)
        waited = max(0.0, ts - req_ts) if req_ts is not None else elapsed
        if waited >= CANCEL_CONFIRM_GRACE_SEC:
            return {"action": "escalate", "remaining": remaining, "elapsed": elapsed,
                    "state": record.state,
                    "reason": f"취소 요청 후 {waited:.0f}초 확인 실패 → 계좌 미체결 대사 필요"}
        return {"action": "await_cancel", "remaining": remaining, "elapsed": elapsed,
                "state": record.state, "reason": "취소 확인 대기"}
    if record.state == STATE_SUBMITTING:
        # 접수 여부가 확인되지 않은 주문은 취소 요청을 보내도 의미가 없다(주문번호 없음).
        # 타임아웃이 지나면 '수동 대사'로 넘겨 사람이 거래소 주문내역을 확인하게 한다.
        if elapsed >= timeout:
            return {"action": "escalate", "remaining": remaining, "elapsed": elapsed,
                    "state": record.state,
                    "reason": f"접수 미확인 상태로 {elapsed:.0f}초 경과 → 계좌 미체결/체결 대사 필요"}
        return {"action": "wait", "remaining": remaining, "elapsed": elapsed,
                "state": record.state, "reason": "접수 확인 대기"}
    if elapsed >= timeout:
        if not cancel_available:
            return {"action": "escalate", "remaining": remaining, "elapsed": elapsed,
                    "state": record.state,
                    "reason": "취소 경로 미확인 → 계좌 미체결 조회로 확인하고 수동 정리"}
        return {"action": "cancel", "remaining": remaining, "elapsed": elapsed,
                "state": record.state, "reason": f"미체결 {elapsed:.0f}초 ≥ {timeout}초 → 잔량 {remaining}주 취소"}
    return {"action": "wait", "remaining": remaining, "elapsed": elapsed,
            "state": record.state, "reason": f"미체결 {elapsed:.0f}초 < {timeout}초"}


# =========================================================================
# 8-2. NH API 호출 속도 제한 · 장애 차단 · 재연결 복원
# =========================================================================

NH_MAX_CALLS_PER_SEC = 4          # NH Namuh PLUG 권장 한도(초당 4회 이하)
RATE_LIMIT_MAX_WAIT_SEC = 2.0     # 이보다 오래 기다려야 하면 요청을 포기(fail-closed)


class RateLimitExceeded(RuntimeError):
    """호출 한도 때문에 대기 시간이 허용치를 넘은 경우."""


class ApiBlockedError(RuntimeError):
    """API 장애 차단 상태에서 요청을 시도한 경우."""


class CallLimiter:
    """슬라이딩 윈도우 호출 제한기(기본 초당 4회).

    시계·sleep을 주입할 수 있어 테스트에서 실제로 기다리지 않는다.
    한도를 넘으면 가장 오래된 호출이 윈도우를 벗어날 때까지 기다리고,
    대기 시간이 `max_wait_sec`를 넘으면 `RateLimitExceeded`로 요청을 포기한다.
    """

    def __init__(self, max_calls: int = NH_MAX_CALLS_PER_SEC,
                 period_sec: float = 1.0, *, max_wait_sec: float = RATE_LIMIT_MAX_WAIT_SEC,
                 clock=None, sleeper=None):
        try:
            mc = int(max_calls)
        except (TypeError, ValueError):
            mc = NH_MAX_CALLS_PER_SEC
        if mc <= 0:
            mc = NH_MAX_CALLS_PER_SEC
        self.max_calls = mc
        period = _num(period_sec)
        self.period_sec = period if period is not None and period > 0 else 1.0
        wait = _num(max_wait_sec)
        self.max_wait_sec = wait if wait is not None and wait >= 0 else RATE_LIMIT_MAX_WAIT_SEC
        self._clock = clock or time_mod.monotonic
        self._sleeper = sleeper or time_mod.sleep
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        horizon = now - self.period_sec
        while self._calls and self._calls[0] <= horizon:
            self._calls.popleft()

    def try_acquire(self, now: float | None = None) -> bool:
        """기다리지 않고 즉시 호출 권한을 얻는다(테스트·사전 확인용)."""
        with self._lock:
            t = _num(now)
            if t is None:
                t = float(self._clock())
            self._prune(t)
            if len(self._calls) >= self.max_calls:
                return False
            self._calls.append(t)
            return True

    def acquire(self) -> None:
        """호출 권한을 얻는다. 필요하면 기다리고, 너무 오래 걸리면 RateLimitExceeded."""
        with self._lock:
            while True:
                now = float(self._clock())
                self._prune(now)
                if len(self._calls) < self.max_calls:
                    self._calls.append(now)
                    return
                wait = self.period_sec - (now - self._calls[0])
                if wait <= 0:
                    continue
                if wait > self.max_wait_sec:
                    raise RateLimitExceeded(
                        f"NH API 호출 한도({self.max_calls}회/{self.period_sec:g}초) — "
                        f"대기 {wait:.2f}초 > 허용 {self.max_wait_sec:.2f}초")
                self._sleeper(wait)


class ApiFailSafe:
    """API 장애 시 신규 진입을 차단하고, 재연결 후 복원 훅이 성공해야만 해제한다.

    - 연속 실패 `max_failures`회 → blocked(신규 진입 차단).
    - `record_success()`는 실패 카운터만 초기화하며 **차단은 풀지 않는다**
      (시세 1건 성공으로 주문·잔고 불일치가 해소됐다고 볼 수 없다).
    - `recover()`는 등록된 복원 훅(주문·잔고 재조회)을 모두 통과해야 차단을 해제한다.
    """

    def __init__(self, max_failures: int = 3):
        try:
            mf = int(max_failures)
        except (TypeError, ValueError):
            mf = 3
        self.max_failures = mf if mf > 0 else 3
        self.failures = 0
        self.blocked = False
        self.last_error = ""
        self._hooks: list[tuple[str, object]] = []
        self._lock = threading.Lock()

    def record_failure(self, error=None) -> bool:
        """실패 1건 기록. 차단 여부를 돌려준다."""
        with self._lock:
            self.failures += 1
            if error is not None:
                self.last_error = f"{type(error).__name__}: {error}" if not isinstance(error, str) else error
            if self.failures >= self.max_failures and not self.blocked:
                self.blocked = True
                if not self.last_error:
                    self.last_error = f"연속 {self.failures}회 실패"
            return self.blocked

    def record_success(self) -> None:
        with self._lock:
            self.failures = 0

    def can_enter(self) -> bool:
        return not self.blocked

    def add_recovery_hook(self, name: str, hook) -> None:
        """재연결 후 실행할 복원 훅 등록(예: 주문·잔고 재조회)."""
        if not callable(hook):
            raise TypeError("복원 훅은 호출 가능해야 합니다")
        self._hooks.append((str(name), hook))

    def recover(self) -> dict:
        """등록된 복원 훅을 모두 실행하고 성공했을 때만 차단을 해제한다.

        훅이 어댑터의 잔고·미체결 재조회를 다시 호출할 수 있도록 복원 중에는
        차단 플래그를 잠시 내린다(실패하면 다시 차단한다).
        """
        if not self._hooks:
            return {"ok": False, "blocked": self.blocked,
                    "reason": "복원 훅 없음 — 주문·잔고 재조회 훅을 먼저 등록"}
        with self._lock:
            self.blocked = False      # 복원 훅의 재조회를 허용
        results = []
        try:
            for name, hook in self._hooks:
                res = hook()
                ok = res is True or (isinstance(res, dict) and bool(res.get("ok")))
                detail = res
                if isinstance(res, dict) and res.get("detail"):
                    detail = res.get("detail")
                results.append({"hook": name, "ok": ok,
                                "detail": detail if not ok else "ok",
                                "result": res if isinstance(res, dict) else None})
                if not ok:
                    with self._lock:
                        self.blocked = True
                    return {"ok": False, "blocked": True, "results": results,
                            "reason": f"복원 훅 실패: {name}"}
        except Exception as e:      # 복원 중 오류 = 여전히 불신 상태
            self.record_failure(e)
            with self._lock:
                self.blocked = True
            results.append({"hook": "exception", "ok": False, "detail": str(e)})
            return {"ok": False, "blocked": True, "results": results,
                    "reason": f"복원 훅 예외({type(e).__name__}: {e})"}
        with self._lock:
            self.failures = 0
            self.blocked = False
            self.last_error = ""
        return {"ok": True, "blocked": False, "results": results}


def guarded_call(api_call, path, params, *, limiter: CallLimiter | None = None,
                 failsafe: ApiFailSafe | None = None):
    """속도 제한·장애 차단을 적용한 NH 호출.

    - 차단 상태면 요청하지 않고 `ApiBlockedError`.
    - 실패(예외)는 failsafe에 기록하고 그대로 다시 던진다(호출부가 fail-closed 처리).
    - KIS(한국투자증권) 스펙 경로는 `assert_nh_endpoint`가 거부한다.
    """
    assert_nh_endpoint(path)
    if failsafe is not None and failsafe.blocked:
        raise ApiBlockedError(f"API 장애 차단 중: {failsafe.last_error or '연속 실패'}")
    if limiter is not None:
        limiter.acquire()
    if api_call is None:
        raise ValueError("api_call이 없습니다")
    try:
        res = api_call(path, params)
    except Exception as e:
        if failsafe is not None:
            failsafe.record_failure(e)
        raise
    if failsafe is not None:
        failsafe.record_success()
    return res


# =========================================================================
# 9. NH 해외주식 연동 (엔드포인트·필드명은 **미검증 후보**, 실전 전 확인)
# =========================================================================

# NH 해외주식 API는 2026-12-06 입출력 변경이 예정되어 있다. 변경 후에는
# `US_ORDER_FIELDS`·`US_QUOTE_FIELDS`·`US_*_ENDPOINT`를 실제 응답과 다시 대조해야 한다.
NH_OVERSEAS_API_CHANGE_DATE = "2026-12-06"

# 한국투자증권(KIS) 스펙 표식 — NH Namuh PLUG 어댑터에서 절대 쓰지 않는다.
# 예: `/uapi/overseas-stock/v1/trading/order-cash`, `TTTS6036U`(KIS 해외주식 잔고 tr_id).
KIS_SPEC_MARKERS = ("/uapi/overseas-stock", "TTTS6036U", "/uapi/overseas-price")


def assert_nh_endpoint(path) -> str:
    """NH 어댑터가 아닌 KIS 스펙 경로를 섞으면 즉시 거부한다."""
    p = str(path or "")
    upper = p.upper()
    for marker in KIS_SPEC_MARKERS:
        if marker.upper() in upper:
            raise ValueError(
                f"KIS(한국투자증권) 스펙은 NH Namuh PLUG 어댑터에서 사용할 수 없습니다: {p!r}")
    return p

# 국장에서 확인된 호출 형태(`api_call(path, params)`)를 그대로 쓴다.
# 아래 해외주식 경로는 문서/추정 기반 '후보'다 — 실응답으로 확인되기 전에는 실전에 쓰지 말 것.
US_QUOTE_ENDPOINT = os.getenv("NH_US_QUOTE_ENDPOINT", "/ovstock/quote/v1/currentPrice")
US_BALANCE_ENDPOINT = os.getenv("NH_US_BALANCE_ENDPOINT", "/ovstock/inquiry/v1/balance")
US_UNFILLED_ENDPOINT = os.getenv("NH_US_UNFILLED_ENDPOINT", "/ovstock/inquiry/v1/unfilled")
US_ORDER_BUY_ENDPOINT = os.getenv("NH_US_ORDER_BUY_ENDPOINT", "/ovstock/order/v1/cashBuy")
US_ORDER_SELL_ENDPOINT = os.getenv("NH_US_ORDER_SELL_ENDPOINT", "/ovstock/order/v1/cashSell")
US_CANCEL_ENDPOINT = os.getenv("NH_US_CANCEL_ENDPOINT", "")   # 비어 있으면 취소 요청 불가

# 주문 payload 필드명 매핑. 해외주식 전용 필드명이 확인되면 이 표만 고치면 된다.
US_ORDER_FIELDS = {
    "account": "act_no",
    "ticker": "iem_cd",
    "qty": "orr_qty",
    "price": "orr_pr",
    "price_type": "nmn_pr_tp_cd",
    "condition": "orr_cnd_dit_cd",
    "division": "ssl_nmn_pr_dit_cd",
    "exchange": "rmt_mkt_cd",
    "sor_slippage": "sor_mkt_sli_yn",
}
US_PRICE_TYPE_LIMIT = "01"       # 지정가(국장 봇과 동일 코드)
US_ORDER_CONDITION_CD = "00"
US_ORDER_DIVISION_CD = "00"
US_SOR_SLIPPAGE_YN = "N"

# 해외주식 잔고 응답 후보 필드명(미검증).
US_CASH_USD_FIELDS = ("usd_cash", "ovrs_dnca_amt", "frcr_dnca_amt", "usd_dnca", "dnca_usd")
US_CASH_KRW_FIELDS = ("krw_cash", "krw_dnca", "dnca", "dnca_tot_amt")
US_TICKER_FIELDS = ("ticker", "iem_cd", "ovrs_item_code", "sym", "pdno")
US_QTY_FIELDS = ("qty", "hldg_qty", "ovrs_rsdl_qty", "rsdl_qty", "bnc_qty")
US_AVG_FIELDS = ("avg_price", "pchs_avg_pric", "ovrs_avg_prc", "avg_pchs_prc", "phs_pr")
US_EXCHANGE_FIELDS = ("exchange", "excg_cd", "ovrs_excg_cd", "rmt_mkt_cd")

LIVE_CHECKLIST: tuple[tuple[str, str, str], ...] = (
    ("해외주식 API 지원 여부",
     "NH 오픈API(nhplug)에 해외주식 시세·잔고·주문 경로가 실제로 열려 있는지. "
     "경로 `/ovstock/...`는 문서·추정 기반 후보이며 실응답으로 확인된 값이 아니다.",
     "실계좌 키로 시세 1회 조회(주문 없음) 후 rsp_cd·Output_0 필드를 그대로 로그로 남긴다."),
    ("시세 필드·거래소 코드",
     "현재가·매수1호가·매도1호가·고가·전일종가·등락률이 어떤 필드명으로 오는지, "
     "거래소 코드가 NAS/NYS/AMS가 맞는지(티커만으로 조회 가능한지).",
     "NVDA(NAS)·JPM(NYS) 등 2~3종을 조회해 US_QUOTE_FIELDS 후보와 대조하고, "
     "맞는 이름만 남긴다."),
    ("주문 payload·지정가 소수점",
     "`/ovstock/order/v1/cashBuy|cashSell`의 거래소 키(rmt_mkt_cd vs excg_cd), "
     "지정가를 숫자로 보내는지 문자열('12.34')로 보내는지, 소수점 2자리를 받는지.",
     "모의투자에서 최소 1주 지정가 주문 1건을 넣고 rsp_cd와 미체결/체결을 확인한다."),
    ("취소 경로",
     "해외주식 주문취소 엔드포인트가 있는지. 현재 `NH_US_CANCEL_ENDPOINT`가 비어 있으면 "
     "미체결은 취소 대신 '수동 대사'로 escalate된다.",
     "취소 API를 확인하면 환경변수에 넣고, 취소 요청 → 미체결 0건 확인까지 테스트한다."),
    ("통합증거금 환율",
     "원화 예수금으로 달러 주문이 나갈 때 적용되는 환율·환전 수수료·증거금 비율. "
     "이 모듈은 호출자가 넘긴 환율만 쓰고 임의 기본값을 두지 않는다(모르면 예산 0).",
     "NH MTS의 통합증거금 화면에서 실제 적용 환율과 주문가능금액을 확인해 "
     "`NH_US_FX_KRW_PER_USD`와 haircut(기본 5%)을 맞춘다."),
    ("잔고 응답 구조",
     "해외주식 잔고의 예수금(USD/KRW)·보유 행 필드명과 연속조회(cts) 방식. "
     "국장과 구조가 다르면 `US_CASH_*`/`US_QTY_*` 후보를 실제 이름으로 교체한다.",
     "실계좌 잔고 1회 조회로 Output_0/Output_1을 저장해 파서에 넣고, "
     "보유 0종목·1종목·다종목 응답을 각각 검증한다."),
    ("휴장·조기폐장",
     "계산한 NYSE 달력(2026~2028)과 실제 휴장·13:00 조기폐장이 일치하는지. "
     "임시휴장(국장)은 `NH_US_EXTRA_HOLIDAYS`로 보완한다.",
     "매년 12월 NYSE 발표 달력과 `us_market_holidays`/`us_early_close_dates`를 대조한다."),
    ("달러 거래대금 필드",
     "미장 거래대금(달러) 필드가 있는지. 국장 `acml_tr_pbmn`은 백만원 단위라 그대로 쓰면 안 된다.",
     "해외 시세 응답에서 달러 거래대금 필드를 찾아 `US_QUOTE_FIELDS['dollar_volume']`에 넣는다."),
    ("NH 해외주식 API 변경(2026-12-06)",
     "NH 해외주식 오픈API 입출력이 2026-12-06 변경 예정이다. 변경 후 기존 경로·필드가 그대로인지 확인되지 않았다.",
     "변경일 이후 실계좌 시세·잔고·주문 응답을 다시 받아 `US_*_FIELDS`와 엔드포인트를 대조하고,"
     " 문서/공지를 확인해 필요하면 상수만 교체한다."),
    ("호출 한도·장애 복원",
     "NH API 초당 호출 한도(4회 이하)와 장애 시 동작. 이 모듈은 `CallLimiter`로 제한하고 "
     "연속 실패 시 신규 진입을 차단하며, 재연결 후 복원 훅이 성공해야 해제한다.",
     "실계좌에서 잔고·주문 재조회 훅을 `ApiFailSafe.add_recovery_hook`에 연결하고,"
     " 호출 제한에 걸렸을 때 주문이 나가지 않는지 확인한다."),
    ("KIS 스펙 혼용 금지",
     "한국투자증권(KIS) 예제의 `/uapi/overseas-stock/...`·`TTTS6036U`는 NH Namuh PLUG와 다른 스펙이다.",
     "`assert_nh_endpoint`가 KIS 경로를 거부하는지 테스트로 고정하고, NH 어댑터 경로만 쓴다."),
)


def print_live_checklist() -> None:
    """실전 접목 전 확인 목록을 출력한다."""
    print("=== 미장 봇 실전 접목 전 확인 항목 ===")
    for i, (title, why, how) in enumerate(LIVE_CHECKLIST, 1):
        print(f"{i}. [{title}] {why}\n   → 확인: {how}")
    print(f"현재 설정: DRY_RUN={DRY_RUN}, LIVE_ORDERS_ENABLED={LIVE_ORDERS_ENABLED}, "
          f"취소 엔드포인트={'설정됨' if US_CANCEL_ENDPOINT else '미확인(취소 불가)'}")


def build_limit_order_payload(ticker, qty, limit_price, side, exchange, *,
                              account_no: str | None = None,
                              session: "USSessionSpec | None" = None,
                              order_type: str = "limit") -> dict:
    """해외주식 지정가 주문 payload를 만든다. 시장가(가격 없음)는 만들 수 없다.

    필드명은 `US_ORDER_FIELDS` 매핑을 따른다(미검증 후보 — LIVE_CHECKLIST 3번).
    `order_type`이 'limit'이 아니면(확장시간 포함) `enforce_limit_only`가 거부한다.
    """
    enforce_limit_only(session, order_type)
    t = normalize_ticker(ticker)
    if t is None:
        raise ValueError(f"티커 형식 오류: {ticker!r}")
    s = str(side or "").strip().lower()
    if s not in ("buy", "sell"):
        raise ValueError(f"side는 'buy'/'sell'만 허용: {side!r}")
    if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
        raise ValueError(f"수량은 1 이상의 정수: {qty!r}")
    price = align_price_down(limit_price)
    if price is None or price <= 0:
        raise ValueError(f"지정가는 0보다 큰 호가 단위 가격이어야 합니다: {limit_price!r}")
    ex = normalize_exchange(exchange)
    if ex is None:
        raise ValueError(f"거래소 코드는 {US_EXCHANGES} 중 하나: {exchange!r}")
    acct = str(account_no if account_no is not None else ACCOUNT_NO) or ""
    f = US_ORDER_FIELDS
    return {
        f["account"]: acct,
        f["ticker"]: t,
        f["qty"]: int(qty),
        f["price"]: float(price),
        f["price_type"]: US_PRICE_TYPE_LIMIT,
        f["condition"]: US_ORDER_CONDITION_CD,
        f["division"]: US_ORDER_DIVISION_CD,
        f["exchange"]: ex,
        f["sor_slippage"]: US_SOR_SLIPPAGE_YN,
    }


# 주문 응답 판정용 상수 — 오류 코드/문구는 Output_0 유무와 관계없이 '거절'로 본다.
RSP_SUCCESS_CODES = ("00000", "0", "200", "00166")
RSP_ERROR_WORDS = ("오류", "실패", "거부", "불가", "부족", "에러")
ORDER_NO_FIELDS = ("mkt_orr_no", "itg_orr_no", "ovrs_orr_no", "odno", "ord_no", "order_no")


def rsp_is_error_code(cd) -> bool:
    """rsp_cd가 성공 코드가 아니면 True(빈 문자열은 이 함수로 판정하지 않는다)."""
    c = str(cd or "").strip()
    return bool(c) and c not in RSP_SUCCESS_CODES


def rsp_is_error_message(msg) -> bool:
    """응답 문구에 명시적 실패 표현이 있으면 True."""
    m = str(msg or "")
    return any(w in m for w in RSP_ERROR_WORDS)


def parse_order_response(res) -> dict:
    """주문 응답을 판정한다(fail-closed).

    - 명시적 오류 코드·문구는 `Output_0`이 있어도 **거절**로 본다(부분 접수로 착각해 재주문하지 않게).
    - `Output_0`이 없거나 주문번호가 비어 있으면 **불명(SUBMITTING)** → 재주문 금지·잠금 유지.
    - 성공 코드·주문번호가 모두 확인된 경우에만 accepted(PENDING).
    """
    out = {"accepted": False, "uncertain": False, "rejected": False,
           "order_no": "", "rsp_cd": "", "rsp_msg": "", "state": STATE_SUBMITTING}
    if not isinstance(res, dict):
        out.update(uncertain=True, rsp_msg="응답 형식 이상")
        return out
    cd = str(res.get("rsp_cd") or res.get("rsp_code") or "").strip()
    msg = str(res.get("rsp_msg") or res.get("rsp_message") or "").strip()
    o0 = res.get("Output_0")
    out.update(rsp_cd=cd, rsp_msg=msg)
    if rsp_is_error_code(cd) or rsp_is_error_message(msg):
        out.update(rejected=True, state=STATE_REJECTED)
        return out
    if not o0:
        out.update(uncertain=True, rsp_msg=msg or "주문번호 없음 → 접수 여부 불명")
        return out
    o0 = o0 if isinstance(o0, dict) else {}
    order_no = ""
    for field in ORDER_NO_FIELDS:
        order_no = str(o0.get(field) or "").strip()
        if order_no:
            break
    if not order_no:
        # Output_0가 있어도 주문번호가 없으면 접수 확정이 아니다 → 불명(잠금 유지).
        out.update(uncertain=True, rsp_msg=msg or "주문번호 빈 값 → 접수 여부 불명")
        return out
    out.update(accepted=True, state=STATE_PENDING, order_no=order_no)
    return out


def submit_limit_order(side, ticker, qty, limit_price, exchange, *, book: OrderBook | None = None,
                       api_call=None, dry_run: bool | None = None,
                       live_enabled: bool | None = None, account_no: str | None = None,
                       now_ts: float | None = None, endpoint: str | None = None,
                       session: "USSessionSpec | None" = None,
                       order_type: str = "limit") -> dict:
    """해외주식 지정가 주문을 보낸다(기본은 아무것도 보내지 않음).

    - `dry_run` 기본값은 모듈 DRY_RUN(True) → 아무 요청도 보내지 않는다.
    - `live_enabled` 기본값은 모듈 LIVE_ORDERS_ENABLED(False) → 실주문 이중 잠금.
    - `api_call`이 없으면 요청하지 않는다(독립 모듈: nhplug를 import하지 않음).
    - 계좌번호가 없으면 실전 요청을 거부한다(fail-closed).
    - `book`이 없는데 실거래(`dry_run=False`)면 **아무것도 보내지 않고 거부한다**(fail-closed, 2026-12-02).
      Write-Ahead(SUBMITTING 선기록)와 중복 주문 잠금을 건너뛰게 되기 때문이다.
    - 실제 전송 시에는 `book`에 SUBMITTING을 먼저 기록한 뒤 보낸다(write-ahead).
    """
    payload = build_limit_order_payload(ticker, qty, limit_price, side, exchange,
                                        account_no=account_no, session=session,
                                        order_type=order_type)
    t = payload[US_ORDER_FIELDS["ticker"]]
    dry = DRY_RUN if dry_run is None else bool(dry_run)
    live_ok = LIVE_ORDERS_ENABLED if live_enabled is None else bool(live_enabled)
    if not dry and book is None:
        # 챗GPT 지적(2026-12-02): 실거래에서 book=None이면 선기록·중복잠금이 통째로 사라진다.
        #  재전송·타임아웃 불명 주문을 막을 근거가 없으므로 실주문 자체를 거부한다.
        return {"sent": False, "error": "order_book_required", "payload": payload,
                "note": "실거래(dry_run=False)는 Write-Ahead·중복주문 잠금용 OrderBook이 필수입니다."}
    if book is not None and not book.can_submit(t):
        active = book.active_for(t)
        return {"sent": False, "error": "duplicate_order", "state": active.state,
                "order_id": active.order_id, "payload": payload}
    if dry:
        return {"sent": False, "dry_run": True, "result": "dry_run",
                "state": STATE_SUBMITTING, "payload": payload}
    if not payload.get(US_ORDER_FIELDS["account"]):
        return {"sent": False, "error": "no_account_no", "payload": payload}
    if not live_ok:
        return {"sent": False, "error": "live_orders_disabled", "payload": payload}
    if api_call is None:
        return {"sent": False, "error": "no_api_client", "payload": payload}

    rec = book.new_order(t, side, qty, limit_price, exchange, now_ts=now_ts) if book is not None else None
    ep = endpoint or (US_ORDER_BUY_ENDPOINT if str(side).strip().lower() == "buy" else US_ORDER_SELL_ENDPOINT)
    try:
        res = api_call(ep, payload)
    except Exception as e:      # 타임아웃·네트워크 오류 = 접수 여부 불명 → 잠금 유지
        return {"sent": True, "uncertain": True, "error": f"{type(e).__name__}: {e}",
                "state": STATE_SUBMITTING, "order_id": rec.order_id if rec else None,
                "endpoint": ep, "payload": payload}

    parsed = parse_order_response(res)
    if rec is not None:
        try:
            if parsed["accepted"]:
                book.mark_ack(rec.order_id, parsed.get("order_no", ""))
            elif parsed["rejected"]:
                book.reject(rec.order_id, parsed.get("rsp_msg", ""))
        except InvalidTransition:
            # 응답과 상태가 어긋나면 장부를 억지로 바꾸지 않고 '불명'으로 남긴다.
            parsed["uncertain"] = True
            parsed["state"] = rec.state
    return {"sent": True, "endpoint": ep, "payload": payload,
            "order_id": rec.order_id if rec else None, **parsed}


def cancel_unfilled_order(book: OrderBook, order_id: str, *, api_call=None,
                          dry_run: bool | None = None, live_enabled: bool | None = None,
                          account_no: str | None = None, now_ts: float | None = None,
                          endpoint: str | None = None) -> dict:
    """미체결 지정가 취소 요청.

    취소 엔드포인트가 확인되지 않았으면 요청하지 않고 `cancel_endpoint_unknown`을 돌려준다.
    접수 응답은 '취소 요청 접수'일 뿐이므로, 호출자가 계좌 미체결 0건을 확인한 뒤
    `OrderBook.confirm_cancel`로 CANCELED를 확정해야 한다.
    """
    rec = book.get(order_id)
    if rec is None:
        return {"sent": False, "error": "order_not_found"}
    if rec.remaining_qty <= 0 or rec.state in TERMINAL_STATES:
        return {"sent": False, "error": "nothing_to_cancel", "state": rec.state}
    ep = (endpoint if endpoint is not None else US_CANCEL_ENDPOINT) or ""
    payload = {"act_no": str(account_no if account_no is not None else ACCOUNT_NO or ""),
               "iem_cd": rec.ticker, "orr_qty": int(rec.remaining_qty),
               "mkt_orr_no": str(rec.order_no or "")}
    if not ep:
        return {"sent": False, "error": "cancel_endpoint_unknown", "payload": payload,
                "note": "NH 해외주식 취소 경로 미확인 → 계좌 미체결 조회로 확인하고 수동 정리"}
    dry = DRY_RUN if dry_run is None else bool(dry_run)
    if dry:
        return {"sent": False, "dry_run": True, "result": "dry_run", "payload": payload}
    if not payload["act_no"]:
        return {"sent": False, "error": "no_account_no", "payload": payload}
    live_ok = LIVE_ORDERS_ENABLED if live_enabled is None else bool(live_enabled)
    if not live_ok:
        return {"sent": False, "error": "live_orders_disabled", "payload": payload}
    if api_call is None:
        return {"sent": False, "error": "no_api_client", "payload": payload}
    try:
        book.request_cancel(order_id, now_ts=now_ts)
    except InvalidTransition as e:
        return {"sent": False, "error": "invalid_state", "detail": str(e), "state": rec.state}
    try:
        res = api_call(ep, payload)
    except Exception as e:
        return {"sent": True, "uncertain": True, "error": f"{type(e).__name__}: {e}",
                "state": rec.state, "endpoint": ep, "payload": payload}
    parsed = parse_order_response(res)
    if parsed["rejected"] and rec.state == STATE_CANCELING:
        # 취소가 명시적으로 거절되면 주문은 살아 있다 → PENDING으로 되돌려 추적을 계속한다.
        try:
            transition(rec, STATE_PENDING, cancel_requested_ts=None)
        except InvalidTransition:
            pass
        parsed["state"] = rec.state
    return {"sent": True, "endpoint": ep, "payload": payload, **parsed,
            "state": rec.state,
            "note": "접수 응답 — 계좌 미체결 0건 확인 후 confirm_cancel로 확정"}


def fetch_us_quote(ticker, exchange, *, api_call=None, now_ts: float | None = None,
                   limiter: CallLimiter | None = None,
                   failsafe: ApiFailSafe | None = None) -> Quote | None:
    """해외주식 현재가+호가를 조회해 Quote로 돌려준다. api_call 없으면 None(fail-closed)."""
    t = normalize_ticker(ticker)
    ex = normalize_exchange(exchange)
    if t is None or ex is None or api_call is None:
        return None
    try:
        res = guarded_call(api_call, US_QUOTE_ENDPOINT,
                           {"iem_cd": t, "excg_cd": ex, "rmt_mkt_cd": ex},
                           limiter=limiter, failsafe=failsafe)
    except Exception:
        return None
    o0 = res.get("Output_0") if isinstance(res, dict) else None
    return parse_us_quote(o0, t, exchange=ex, fetched_ts=now_ts)


class NHOverseasAdapter:
    """NH Namuh PLUG 해외주식 어댑터 인터페이스(추상).

    이 모듈의 나머지 코드는 이 인터페이스에만 의존한다. 한국투자증권(KIS) 스펙을
    직접 호출하지 않으며, 다른 증권사 어댑터를 붙이려면 이 인터페이스를 구현한다.
    """

    def quote(self, ticker, exchange, *, now_ts: float | None = None) -> Quote | None:
        raise NotImplementedError

    def balance(self) -> BalanceSnapshot:
        raise NotImplementedError

    def unfilled(self, params: dict | None = None) -> dict:
        raise NotImplementedError

    def submit_limit(self, side, ticker, qty, limit_price, exchange, *, book=None,
                     now_ts: float | None = None) -> dict:
        raise NotImplementedError

    def cancel(self, order_id, book, *, now_ts: float | None = None) -> dict:
        raise NotImplementedError


class NHNamuhPlugAdapter(NHOverseasAdapter):
    """NH Namuh PLUG(`api_call(path, params)`) 해외주식 어댑터.

    - 호출 제한(`CallLimiter`)과 장애 차단(`ApiFailSafe`)을 모든 경로에 적용한다.
    - 해외주식 경로·필드는 미검증 후보이며 2026-12-06 입출력 변경 예정이다.
    """

    def __init__(self, api_call, *, account_no: str | None = None,
                 limiter: CallLimiter | None = None, failsafe: ApiFailSafe | None = None):
        if api_call is None:
            raise ValueError("api_call이 필요합니다(예: nhplug.call)")
        self.api_call = api_call
        self.account_no = str(account_no if account_no is not None else ACCOUNT_NO) or ""
        self.limiter = limiter
        self.failsafe = failsafe

    def _call(self, path, params):
        return guarded_call(self.api_call, path, params,
                            limiter=self.limiter, failsafe=self.failsafe)

    def quote(self, ticker, exchange, *, now_ts: float | None = None) -> Quote | None:
        return fetch_us_quote(ticker, exchange, api_call=self.api_call, now_ts=now_ts,
                              limiter=self.limiter, failsafe=self.failsafe)

    def balance(self) -> BalanceSnapshot:
        params = {"act_no": self.account_no}
        res = self._call(US_BALANCE_ENDPOINT, params)
        return parse_balance_response(res)

    def unfilled(self, params: dict | None = None) -> dict:
        p = {"act_no": self.account_no}
        p.update(params or {})
        return self._call(US_UNFILLED_ENDPOINT, p)

    def submit_limit(self, side, ticker, qty, limit_price, exchange, *, book=None,
                     now_ts: float | None = None, dry_run=None, live_enabled=None) -> dict:
        return submit_limit_order(side, ticker, qty, limit_price, exchange, book=book,
                                  api_call=self._call, account_no=self.account_no,
                                  now_ts=now_ts, dry_run=dry_run, live_enabled=live_enabled)

    def cancel(self, order_id, book, *, now_ts: float | None = None,
               dry_run=None, live_enabled=None) -> dict:
        return cancel_unfilled_order(book, order_id, api_call=self._call,
                                     account_no=self.account_no, now_ts=now_ts,
                                     dry_run=dry_run, live_enabled=live_enabled)

    def recover(self) -> dict:
        """재연결 후 복원 훅 실행(등록된 훅이 모두 성공해야 차단 해제)."""
        if self.failsafe is None:
            return {"ok": False, "blocked": False, "reason": "ApiFailSafe 미설정"}
        return self.failsafe.recover()


# 미체결 조회 응답 필드 후보(해외주식 스펙 미검증 → 넓게 받아 읽히는 것만 쓴다).
UNFILLED_ORDER_NO_FIELDS = ("mkt_orr_no", "ovrs_orr_no", "itg_orr_no", "odno", "ord_no",
                            "order_no", "orr_no")
UNFILLED_TICKER_FIELDS = ("iem_cd", "ovrs_pdno", "pdno", "ticker", "symb", "symbol")
UNFILLED_REMAIN_FIELDS = ("nccs_qty", "rmn_qty", "remain_qty", "unfilled_qty", "nccs",
                          "ord_remn_qty")
UNFILLED_TOTAL_FIELDS = ("orr_qty", "ord_qty", "order_qty", "ft_ord_qty", "tot_ord_qty")
UNFILLED_FILLED_FIELDS = ("exec_qty", "ccld_qty", "tot_ccld_qty", "filled_qty",
                          "tot_exec_qty")
UNFILLED_SIDE_FIELDS = ("sll_buy_dvsn_cd", "side", "sell_buy_dvsn_cd", "sll_buy_dvsn")


def _qty_int(value) -> int | None:
    """수량 필드를 0 이상의 정수로. '1,000'·'3.0' 허용, 음수·NaN·문자는 None."""
    v = _num(value)
    if v is None or not math.isfinite(v) or v < 0 or v != int(v):
        return None
    return int(v)


def _unfilled_side(value) -> str:
    """매도·매수 구분 코드를 'buy'/'sell'/''로. 01=매도, 02=매수(NH 국장 규격)."""
    s = str(value or "").strip().lower()
    if s in ("02", "2", "buy", "b", "매수"):
        return "buy"
    if s in ("01", "1", "sell", "s", "매도"):
        return "sell"
    return ""


def parse_unfilled_order_row(row) -> dict:
    """브로커 미체결 응답 1행을 표준화한다. 주문번호·종목을 읽을 수 없으면 ValueError(fail-closed)."""
    if not isinstance(row, dict):
        raise ValueError("미체결 행이 객체가 아님")
    order_no = str(_first_raw(row, UNFILLED_ORDER_NO_FIELDS) or "").strip()
    if not order_no:
        raise ValueError("미체결 행에 주문번호가 없음")
    ticker = normalize_ticker(_first_raw(row, UNFILLED_TICKER_FIELDS))
    if ticker is None:
        raise ValueError(f"{order_no}: 종목 코드를 읽을 수 없음")
    remaining = _qty_int(_first_raw(row, UNFILLED_REMAIN_FIELDS))
    filled = _qty_int(_first_raw(row, UNFILLED_FILLED_FIELDS))
    total = _qty_int(_first_raw(row, UNFILLED_TOTAL_FIELDS))
    if remaining is None and total is not None:
        remaining = max(0, total - int(filled or 0))
    if filled is not None and total is not None and filled > total:
        raise ValueError(f"{order_no}: 체결 수량 {filled} > 주문 수량 {total}")
    return {"order_no": order_no, "ticker": ticker, "remaining": remaining,
            "filled": filled, "total": total,
            "side": _unfilled_side(_first_raw(row, UNFILLED_SIDE_FIELDS))}


def reconcile_order_book(book: "OrderBook | None", broker_rows) -> dict:
    """브로커 미체결과 `OrderBook`을 실제 대사한다.

    다음이 하나라도 남으면 `ok=False` — 복구 훅이 실패해 API 차단이 유지된다.
    - 행을 읽을 수 없음(주문번호·종목 없음, 수량 모순)
    - 브로커에는 있는데 장부에 없는 주문(불명 주문)
    - 장부에는 살아 있는데 브로커 미체결에 없는 주문(체결/취소 확인 필요)
    - 같은 주문번호의 종목·수량·매매구분 불일치, 주문번호 중복

    수량 필드가 응답에 아예 없으면 종목·주문번호만 대사하고 `qty_checked=False`로 남긴다.
    """
    if not isinstance(broker_rows, list):
        return {"ok": False, "reason": "미체결 응답이 배열이 아님", "unknown_orders": [],
                "unresolved_orders": []}
    parsed = []
    for row in broker_rows:
        try:
            parsed.append(parse_unfilled_order_row(row))
        except ValueError as e:
            return {"ok": False, "reason": f"미체결 행 판독 실패: {e}",
                    "unknown_orders": [], "unresolved_orders": []}
    local_active = ([rec for rec in book.records.values() if rec.is_active]
                    if book is not None else [])
    local_by_no = {str(rec.order_no).strip(): rec for rec in local_active if rec.order_no}
    problems = []
    unknown, unresolved = [], []

    counts: dict[str, int] = {}
    for o in parsed:
        counts[o["order_no"]] = counts.get(o["order_no"], 0) + 1
    for no, n in counts.items():
        if n > 1:
            problems.append(f"주문번호 중복({no}) {n}건")

    for o in parsed:
        rec = local_by_no.get(o["order_no"])
        if rec is None:
            unknown.append(o["order_no"])
            problems.append(f"불명 주문 {o['order_no']}({o['ticker']}) — 장부에 없음")
            continue
        if o["ticker"] != rec.ticker:
            problems.append(f"{o['order_no']}: 종목 불일치(브로커 {o['ticker']} / 장부 {rec.ticker})")
        if o["side"] and o["side"] != str(rec.side).lower():
            problems.append(f"{o['order_no']}: 매수·매도 불일치(브로커 {o['side']} / 장부 {rec.side})")
        if o["remaining"] is not None and int(o["remaining"]) != int(rec.remaining_qty):
            problems.append(f"{o['order_no']}: 미체결 수량 불일치"
                            f"(브로커 {o['remaining']} / 장부 {rec.remaining_qty})")

    for rec in local_active:
        no = str(rec.order_no).strip()
        if not no:
            unresolved.append(rec.order_id)
            problems.append(f"장부 {rec.order_id}({rec.ticker}): 주문번호 미확인(접수 여부 불명)")
            continue
        if no not in counts:
            unresolved.append(rec.order_id)
            problems.append(f"장부 {rec.order_id}({rec.ticker} {no}): 브로커 미체결에 없음"
                            " — 체결/취소 확인 필요")

    qty_checked = any(o["remaining"] is not None for o in parsed)
    return {"ok": not problems, "problems": problems,
            "unknown_orders": unknown, "unresolved_orders": unresolved,
            "broker_open": len(parsed), "local_open": len(local_active),
            "qty_checked": qty_checked,
            "detail": "불일치·불명 주문 없음" if not problems else "; ".join(problems)}


def reconcile_holdings(book: "OrderBook | None", snapshot: "BalanceSnapshot | None", *,
                       expected_holdings: dict | None = None) -> dict:
    """브로커 보유와 `OrderBook`·기대 보유를 대사한다.

    - `expected_holdings`(봇이 들고 있어야 하는 종목별 수량)가 주어지면 정확히 일치해야 한다.
    - 살아 있는 매수 주문 중 이미 체결된 수량은 보유에 반영돼 있어야 한다.
    - `expected_holdings`가 없으면 보유는 보고만 하고 `holdings_checked=False`로 남긴다
      (봇 보유의 기준값은 호출자만 알고 있으므로 임의 추정하지 않는다).
    """
    if snapshot is None:
        return {"ok": False, "reason": "잔고 스냅샷 없음", "holdings_checked": False}
    holdings = {str(k).upper(): int(v.get("qty") or 0) if isinstance(v, dict) else int(v or 0)
                for k, v in (snapshot.holdings or {}).items()}
    problems = []
    local_active = ([rec for rec in book.records.values() if rec.is_active]
                    if book is not None else [])
    for rec in local_active:
        if str(rec.side).lower() == "buy" and int(rec.filled_qty) > 0:
            if holdings.get(rec.ticker, 0) < int(rec.filled_qty):
                problems.append(f"{rec.ticker}: 부분체결 {rec.filled_qty}주가 보유에 없음")
    checked = expected_holdings is not None
    if checked:
        if not isinstance(expected_holdings, dict):
            return {"ok": False, "reason": "expected_holdings 형식 오류", "holdings_checked": False}
        for raw_ticker, raw_qty in expected_holdings.items():
            ticker = normalize_ticker(raw_ticker)
            want = _qty_int(raw_qty)
            if ticker is None or want is None:
                return {"ok": False, "reason": f"기대 보유 형식 오류({raw_ticker!r}: {raw_qty!r})",
                        "holdings_checked": False}
            have = int(holdings.get(ticker, 0))
            if have != want:
                problems.append(f"{ticker}: 보유 불일치(브로커 {have} / 기대 {want})")
        for ticker, have in holdings.items():
            if ticker not in {normalize_ticker(k) for k in expected_holdings} and int(have) > 0:
                problems.append(f"{ticker}: 기대에 없는 보유 {have}주")
    return {"ok": not problems, "problems": problems, "holdings_checked": checked,
            "holdings": holdings,
            "detail": "보유 불일치 없음" if not problems else "; ".join(problems)}


def register_recovery_hooks(failsafe: ApiFailSafe, adapter: NHOverseasAdapter, *,
                            book: OrderBook | None = None,
                            expected_holdings: dict | None = None) -> None:
    """재연결 후 REST 주문(미체결)·잔고 재조회 복구 훅을 등록한다.

    - 주문: 미체결 응답을 `OrderBook`과 **실제 대사**한다(`reconcile_order_book`).
      불명 주문·장부에만 있는 주문·수량/종목 불일치가 남으면 훅이 실패해 차단이 유지된다.
    - 잔고: 스냅샷 검증(`parse_balance_response`)을 통과해야 하고,
      `expected_holdings`가 주어지면 보유 수량까지 대사한다(`reconcile_holdings`).
    - 두 훅 중 하나라도 실패하면 `ApiFailSafe.recover()`는 차단을 풀지 않는다.
    """
    context: dict = {}

    def reconcile_orders():
        res = adapter.unfilled()
        rows = res.get("Output_0") if isinstance(res, dict) else None
        if not isinstance(rows, list):
            return {"ok": False, "detail": "미체결 응답이 배열이 아님"}
        if book is None and rows:
            return {"ok": False, "detail": f"OrderBook 없이 미체결 {len(rows)}건 — 대사 불가"}
        context["rows"] = rows
        out = reconcile_order_book(book, rows)
        return {"ok": bool(out.get("ok")), "detail": out.get("detail") or out.get("reason"),
                "unknown_orders": out.get("unknown_orders"),
                "unresolved_orders": out.get("unresolved_orders"),
                "broker_open": out.get("broker_open"), "local_open": out.get("local_open"),
                "qty_checked": out.get("qty_checked")}

    def reconcile_balance():
        snap = adapter.balance()
        out = reconcile_holdings(book, snap, expected_holdings=expected_holdings)
        return {"ok": bool(out.get("ok")), "detail": out.get("detail") or out.get("reason"),
                "usd_cash": snap.usd_cash, "krw_cash": snap.krw_cash,
                "holdings": len(snap.holdings),
                "holdings_checked": out.get("holdings_checked")}

    failsafe.add_recovery_hook("unfilled_orders", reconcile_orders)
    failsafe.add_recovery_hook("balance", reconcile_balance)


# =========================================================================
# 10. 잔고 스냅샷 무결성·수동 보유주 보호
# =========================================================================


class BalanceSnapshotError(RuntimeError):
    """잔고 스냅샷이 불완전·모순 → 이번 순회 매매를 보류(fail-closed)."""


@dataclass(frozen=True)
class BalanceSnapshot:
    """해외주식 잔고 스냅샷. holdings 평단이 None이면 '평단 미제공'이다."""

    usd_cash: float
    krw_cash: float
    holdings: dict
    fx_hint: float | None = None

    def total_holdings(self) -> int:
        return len(self.holdings)


def _pick_field(row: dict, fields: tuple[str, ...]):
    """(필드명, 원시값) — 값이 있는 첫 필드. 없으면 (None, None)."""
    if not isinstance(row, dict):
        return None, None
    for f in fields:
        if f in row and row.get(f) is not None and str(row.get(f)).strip() != "":
            return f, row.get(f)
    return None, None


def parse_balance_response(res) -> BalanceSnapshot:
    """NH 해외주식 잔고 응답을 검증·변환한다. 조금이라도 모순이면 BalanceSnapshotError.

    - 요약(Output_0)에 USD/KRW 예수금 필드가 하나도 없거나 NaN/Inf/음수면 보류.
    - 보유 행이 객체가 아니거나 티커가 형식에 맞지 않거나, 수량·평단이 NaN/Inf/음수면 보류.
    - 같은 티커가 두 번 오면 보류.
    - 종목코드가 빈 행은 '수량 필드가 존재하고 유효한 0'일 때만 건너뛴다.
    - 보유 수량 > 0인데 평단이 0/없음이면 포지션을 버리지 않고 avg_price=None으로 표시한다
      (호출부가 그 종목만 손익 판단을 건너뛴다).
    """
    if not isinstance(res, dict):
        raise BalanceSnapshotError(f"잔고 응답 형식 오류({type(res).__name__})")
    o0 = res.get("Output_0")
    if isinstance(o0, list):
        o0 = o0[0] if o0 else {}
    if not isinstance(o0, dict):
        raise BalanceSnapshotError("잔고 요약(Output_0)이 객체가 아닙니다")
    rows = res.get("Output_1") or []
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise BalanceSnapshotError("잔고 목록(Output_1)이 배열이 아닙니다")

    usd_field, usd_raw = _pick_field(o0, US_CASH_USD_FIELDS)
    krw_field, krw_raw = _pick_field(o0, US_CASH_KRW_FIELDS)
    if usd_field is None and krw_field is None:
        raise BalanceSnapshotError(
            f"잔고 요약에 예수금 필드({', '.join(US_CASH_USD_FIELDS + US_CASH_KRW_FIELDS)})가 하나도 없습니다")
    usd_cash = 0.0
    if usd_field is not None:
        v = _num(usd_raw)
        if v is None or v < 0:
            raise BalanceSnapshotError(f"달러 예수금 {usd_field}={usd_raw!r} → 유한한 0 이상 수치가 아님")
        usd_cash = float(v)
    krw_cash = 0.0
    if krw_field is not None:
        v = _num(krw_raw)
        if v is None or v < 0:
            raise BalanceSnapshotError(f"원화 예수금 {krw_field}={krw_raw!r} → 유한한 0 이상 수치가 아님")
        krw_cash = float(v)
    fx_field, fx_raw = _pick_field(o0, ("fx_rate", "fx_krw_per_usd", "bse_exrt"))
    fx_hint = None
    if fx_field is not None:
        fx_hint = _num(fx_raw)
        if fx_hint is None or fx_hint <= 0:
            raise BalanceSnapshotError(f"환율 {fx_field}={fx_raw!r} → 유한한 양수가 아님")
        if fx_hint < FX_MIN_KRW_PER_USD or fx_hint > FX_MAX_KRW_PER_USD:
            raise BalanceSnapshotError(f"환율 {fx_field}={fx_raw!r} → 상식 범위 밖")

    holdings: dict[str, dict] = {}
    seen: set[str] = set()
    for idx, item in enumerate(rows):
        if not isinstance(item, dict):
            raise BalanceSnapshotError(f"보유 행 {idx + 1}번째가 객체가 아닙니다({type(item).__name__})")
        ticker_field, ticker_raw = _pick_field(item, US_TICKER_FIELDS)
        ticker = normalize_ticker(ticker_raw) if ticker_field else None
        qty_fields_present = [f for f in US_QTY_FIELDS
                              if f in item and item.get(f) is not None and str(item.get(f)).strip() != ""]
        if ticker_field is None or str(ticker_raw or "").strip() == "":
            # 종목코드가 빈 행: 수량 필드가 '존재하고 유효한 0'일 때만 건너뛴다.
            if not qty_fields_present:
                raise BalanceSnapshotError(f"보유 행 {idx + 1}번째: 종목코드·수량 필드가 모두 없음")
            for f in qty_fields_present:
                v = _num(item.get(f))
                if v is None or v < 0:
                    raise BalanceSnapshotError(f"보유 행 {idx + 1}번째: 수량 {f}={item.get(f)!r} 비정상")
                if v > 0:
                    raise BalanceSnapshotError(f"보유 행 {idx + 1}번째: 종목코드를 모르는 보유 수량 {f}={v}")
            continue
        if ticker is None:
            raise BalanceSnapshotError(f"보유 행 {idx + 1}번째: 티커 형식 오류({ticker_raw!r})")
        if ticker in seen:
            raise BalanceSnapshotError(f"보유 목록에 같은 티커({ticker})가 두 번 나옴")
        seen.add(ticker)
        if not qty_fields_present:
            raise BalanceSnapshotError(f"{ticker}: 보유수량 필드({', '.join(US_QTY_FIELDS)})가 없음")
        qty = 0.0
        for f in qty_fields_present:
            v = _num(item.get(f))
            if v is None or v < 0:
                raise BalanceSnapshotError(f"{ticker}: 보유수량 {f}={item.get(f)!r} 비정상")
            if v > qty:
                qty = v
        ex_field, ex_raw = _pick_field(item, US_EXCHANGE_FIELDS)
        exchange = None
        if ex_field is not None:
            exchange = normalize_exchange(ex_raw)
            if exchange is None:
                raise BalanceSnapshotError(f"{ticker}: 거래소 코드 형식 오류({ex_raw!r})")
        avg_field, avg_raw = _pick_field(item, US_AVG_FIELDS)
        avg_price = None
        if avg_field is not None:
            v = _num(avg_raw)
            if v is None or v < 0:
                raise BalanceSnapshotError(f"{ticker}: 평균단가 {avg_field}={avg_raw!r} 비정상")
            if v > 0:
                avg_price = float(v)
        qty_int = int(qty)
        if qty_int <= 0:
            continue
        holdings[ticker] = {
            "qty": qty_int,
            "avg_price": avg_price,
            "avg_unknown": avg_price is None,
            "exchange": exchange,
        }
    return BalanceSnapshot(usd_cash=usd_cash, krw_cash=krw_cash, holdings=holdings, fx_hint=fx_hint)


def is_ignored(ticker, ignored_tickers=()) -> bool:
    """수동 장기 보유 보호 목록에 있는 티커인지(대소문자 무시)."""
    t = normalize_ticker(ticker) or str(ticker or "").strip().upper()
    return t in {str(x or "").strip().upper() for x in (ignored_tickers or ())}


def sellable_qty(ticker, holding_qty, bot_qty, ignored_tickers=()) -> int:
    """봇이 매도할 수 있는 수량 = 보유 수량과 봇 관리 수량의 교집합.

    `ignored_tickers`에 있으면 0. 수동 보유분·다른 계좌분은 절대 매도하지 않는다.
    """
    if is_ignored(ticker, ignored_tickers):
        return 0
    h = _num(holding_qty)
    b = _num(bot_qty)
    if h is None or b is None or h <= 0 or b <= 0:
        return 0
    return max(0, int(min(h, b)))


def filter_ignored(holdings: dict, ignored_tickers=()) -> dict:
    """보호 목록에 있는 티커를 제외한 사본. 봇 손익·한도 계산에만 쓴다."""
    return {k: v for k, v in (holdings or {}).items() if not is_ignored(k, ignored_tickers)}


# =========================================================================
# 11. 실행 요약
# =========================================================================


def describe_plan(now: datetime | None = None) -> str:
    """현재 시각 기준 요약(사람이 확인하는 용도)."""
    s = classify_session(now)
    open_kst, close_kst = session_kst_bounds(s.now_et.date())
    lines = [
        describe_session(now),
        f"  오늘 세션(KST): {open_kst.strftime('%m-%d %H:%M')} ~ {close_kst.strftime('%m-%d %H:%M')}"
        f"{' (조기폐장 13:00 ET)' if s.is_half_day else ''}",
        f"  동시 {MAX_HOLDINGS}종목 · 하루 {MAX_DAILY_BUYS}회 · 손절 {STOP_LOSS_PCT_DEFAULT:.1f}%(범위 "
        f"{STOP_LOSS_PCT_MIN:.1f}~{STOP_LOSS_PCT_MAX:.1f}%) · 확장 진입 "
        f"{'허용(지정가만)' if EXTENDED_ENTRY_ENABLED else '금지'}",
        f"  시세 신선도 {MAX_QUOTE_AGE_SEC:.0f}초 · 스프레드 ≤ {SPREAD_MAX_PCT:.2f}% · "
        f"미체결 {ORDER_UNFILLED_TIMEOUT_SEC}초 취소 · 시장가 금지",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    print(describe_plan())
    print()
    print_live_checklist()
