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
  8) 주문 의도 선기록(write-ahead): 주문 API 호출 '직전'에 pending_orders에 status="submitting"을
     기록하고 즉시 save_state() 한다. 타임아웃·네트워크 오류·응답 유실이면 지우지 않고
     status="uncertain"으로 바꿔 저장한 뒤, 거래소 미체결/체결/잔고 대사로 접수 여부가 확인될
     때까지 해당 코인 재주문과 MAX_HOLDINGS 슬롯 해제를 하지 않는다(명시적 거절일 때만 해제).
  9) save_state() fail-closed: 주문 의도 기록 직후·주문 응답 직후·체결 반영 직후마다 저장하며,
     저장이 실패하면 경고 후 계속하지 않고 StateSaveError를 상위로 전파해 봇을 안전 정지시킨다.
 10) 손절 집계는 '주문 1건당 1회': 손절 매도는 pending_orders에 is_stop_loss / stop_loss_counted를 남기고,
     즉시 체결이든 reconcile의 지연·부분 체결이든 '첫 확인 체결(filled_qty > 0)'에서만
     daily_stop_losses를 1회 증가시킨다(지연 체결로 서킷브레이커가 빠지는 일 방지·중복 집계 방지).
 11) 불확실 주문은 추측 채택 금지: identifier(고유 intent_id) 일치를 최우선으로 쓰고, 폴백은
     주문 의도 시각(info["ts"]) 이후 생성된 후보가 '정확히 1건'일 때만 채택한다.
     후보 0건·2건 이상·생성시각 미상이면 채택하지 않고 uncertain 잠금을 유지한다(수동 주문과 혼동 방지).
 12) 주문번호 없는 uncertain 영구 잠금 경로: identifier·완료/취소 주문 이력까지 한 번 더 확인하고,
     PENDING_STALE_SEC이 지나도 확인되지 않으면 매 순회마다 [수동대사필요] 경고를 남긴다.
     잠금은 임의로 풀지 않는다(중복 주문 방지 우선). 해소는 사람이 주문내역을 대조해 처리한다.
 13) identifier 실제 전송: 주문 1건마다 고유 intent_id(≤36자)를 만들어 POST /v1/orders에 identifier로
     반드시 싣는다. pyupbit의 buy/sell_market_order는 identifier 인자를 지원하지 않으므로 JWT 서명으로
     직접 호출한다(pyupbit 서명 헬퍼가 있으면 같은 방식 사용). 불확실 주문 대사는
     GET /v1/order?identifier=... 조회를 최우선으로 쓴다.
 14) 상태 파일 LIVE/DRY_RUN 분리: 실전은 bot_state_upbit.json, 테스트는 bot_state_upbit_dry.json.
     모드별 파일만 읽고 쓰므로 DRY_RUN을 바꿔 실행해도 실전 미결 잠금을 덮어쓰거나 초기화하지 않는다.
 15) 상태 파일 손상 시 fail-closed: 파일이 있는데 읽기·JSON 파싱에 실패하면 빈 상태로 시작하지 않고
     StateLoadError로 정지한다(파일이 아예 없을 때만 초기 상태). 다른 모드의 파일은 저장도 거부한다.
 16) 지연 체결 일관 갱신: 매수가 지연 체결로 확정되면 daily_buys를 주문 1건당 정확히 1회 올리고,
     절반 익절 매도가 지연 체결로 확정되면 half_sold=True로 바꿔 트레일링 추적으로 넘긴다.
 17) 손절 코인 24시간 재진입 금지(STOP_LOSS_COOLDOWN_SEC=86400): 같은 코인 반복 손절 차단.
 18) 일일 실현 손익은 업비트 왕복 수수료(매수 0.05% + 매도 0.05%)를 차감한 순손익으로 집계.
 19) (2026-12-02 폐지 — 아래 80 참조) 시간청산(60분)은 '고점 미달(+1.0% 미만)'과 '동력 소실(고점 +1.0% 이상 → 현재 +0.5% 미만)'을
     구분해 사유를 로그·주문 사유에 남긴다.
 20) 트레일링 바닥(trail_floor)을 상태 파일(trailing_state[ticker])에 영구 저장 → 재시작 후에도
     청산 기준이 후퇴하지 않는다.
 참고) 아래 21~27은 「자동매매 봇 코드 수정 지시서 (최종본, 2026-12-01)」 반영분.
 21) 타임존 통일: 모든 일일 리셋·날짜 비교를 KST(ZoneInfo("Asia/Seoul")) 기준으로 명시한다
     (now_kst() / today_kst_str()). 서버 TZ(UTC)와 무관하게 같은 날짜 경계를 쓴다.
 22) 프로세스 단일 실행 잠금(fcntl.flock): run_bot() 시작 시 locks/upbit_bot.lock 을 획득하고,
     이미 실행 중이면 즉시 종료한다(서버 내 동일 봇 중복 실행 원천 차단).
 23) 손절 전송 중 레이스 컨디션 차단: side=sell & is_stop_loss 주문이 submitting/accepted(미체결)/uncertain
     상태로 살아 있으면 일일 손절 카운트를 잠정 +1로 보고 신규 매수를 잠정 차단한다(체결 대사 후 확정/해제).
 24) 먼지 잔고 제외: 평가금액 DUST_MIN_KRW(5,500원) 미만 잔고는 동시 보유 한도(3개)와 보호목록(ignored_tickers)
     계산에서 제외한다. 사용자가 앱에서 봇 보유 코인을 직접 전량 매도해 거래소 잔고가 0이면(미체결 없음)
     재매도 없이 내부 포지션(bot_managed_qty·trailing_state)을 정리하고 [수동청산동기화] 로그를 남긴다.
 25) (2026-12-02 폐지 — 아래 80 참조) 시간청산 기본 조건 명확화: 60분 경과 & 고점 < +1.0% & 현재 < +0.5% 일 때만 청산한다.
     고점 +1.0% 이상 달성 후 동력이 죽은 경우는 '동력소실 관찰' 로그만 남기고 유지한다
     (기존 +1.0% 예외 원칙 보존, TIME_EXIT_MOMENTUM_LOSS_EXIT=False).
 26) 트레일링 청산 기준을 '실제 원화 가격'(trailing_stop_price)으로 저장: 업비트 원화 호가 단위로 내림(floor)
     하고 max(이전, 신규)로 강제해 재시작 후에도 청산 기준 가격이 절대 낮아지지 않는다.
 27) 절반 익절 하한: 총 평가 12,000원 미만이거나 절반 매도 후 잔여가 6,000원 미만이면 극소액 주문을 스킵한다.
- 매정 트레이더 전략집(Trend Standard Pro) 반영(2026-12-01):
 28) ATR(14) 기반 동적 1차 익절(#1TP): 진입 시 15분봉 ATR(14)로 tp1_pct = ATR%×2.5(2.0~5.0% 클램프)를
     계산해 trailing_state[ticker]["tp1_pct"]에 고정 저장한다(계산 불가 시 3.0% 폴백).
 29) 1차 익절 후 본절 잠금(B안): half_sold=True가 되는 순간 트레일링 바닥을 최소 +0.3%로 고정하고,
     이후 추적 중에도 0.3% 아래로 내려가지 않게 보장한다.
 30) Zero Lag MACD(12/26/12) + 확정봉([-2]) 모멘텀 필터: hist[-2] > hist[-3](모멘텀 상향) 또는
     macd[-2] < 0(과열 아님)일 때만 진입하다. 데이터 부족은 기존 로직으로 안전 폴백한다.
- 일일정산(2026-12-01 사용자 지시):
 31) 이메일 발송을 중지하고 logs/daily_summary_upbit_YYYY-MM-DD.md 파일로 정산 내역을 남긴다(UTF-8).
- 안전 보완(셋톡 큐 #278·키링 #277·부이 #267):
 32) 잔고 변화 0만으로 주문 종료를 확정하지 않는다(fail-closed: pending 보존·uncertain/수동 대사).
 33) 잔고 대사 수량 상한(주문 qty)을 알 수 없으면 잔고 변화를 반영하지 않는다(fail-closed).
 34) 같은 코인에 활성 pending_orders가 있으면 신규 주문을 차단하고 기존 추적을 덮어쓰지 않는다.
 35) 잔고 파싱에 실패한 코인의 포지션·trailing_state를 지우지 않고 경고 로그를 남긴다(기존 상태 보존).
     시세 조회 실패 시에도 손절·트레일링 판단을 조용히 건너뛰지 않고 경고·실패 집계를 남긴다.
- 개선 우선순위 1~3순위 반영(2026-12-01 사용자 확정):
 36) 트랙 A(주도눌림)·B(하락반등) 성과 분리: recent_outcomes_a/recent_outcomes_b로 승패를 따로 쌓고
     연패·승률 기반 비중 축소(50%)도 트랙별로 독립 계산한다(한 트랙의 2연패가 다른 트랙 진입을 줄이지 않음).
     trailing_state[ticker]["track"]에 A/B를 기록하고, 전량 청산 시 [청산요약] 1줄(진입·청산·보유분·사유·순손익)을 남긴다.
 37) 100만 원 시드 정렬: UPBIT_SEED_KRW 기본 1,000,000원. 거래당 허용손실 0.35%(3,500원),
     총 위험률 2.8%(손절 2.5% + 왕복수수료 0.1% + 슬리피지 0.2%) → 1회 진입 상한 round(시드×0.0035/0.028)=125,000원.
 38) 동시위험 B안: 보유+미체결 매수 2개 이상에서 3번째 신규 진입은 50% 할인(62,500원),
     보유+미체결 포지션의 총 예상손실이 계좌의 0.875%(8,750원)를 채우면 추가 신규 매수를 차단한다.
 39) BTC 15분봉 -1.5% 이하 급락 확인 시 20분 쿨다운(btc_cooldown_until, 상태 파일 저장) 동안 알트 신규 매수 차단.
     보유 포지션의 손절·익절·시간청산 매도는 쿨다운과 무관하게 정상 동작한다.
 40) 진입 지표 확정봉 통일(B안): 15분봉 RSI·2시간 고점·눌림률·반등 양봉·직전봉 고가 회복·거래량·ATR·15분 급등은
     진행 중인 봉(iloc[-1])이 아니라 직전 확정봉(iloc[-2]) 기준으로 계산한다(현재가·호가·예수금·미체결만 실시간).
- 리뷰 반영(셋톡 부이 #324·큐 #327·키링 #331):
 41) 잔고 파싱이 성공한 행만 BALANCE_SEEN_TICKERS에 넣는다(파싱 실패를 '잔고 0 확정'으로 오인 금지).
     빈 응답·통화 누락·파싱 실패 행이 섞이면 BALANCE_SNAPSHOT_OK=False + 누락 연속 카운트를 초기화해
     '누락 → 빈 응답 → 누락'을 연속 2회로 합산하지 않는다.
 42) 보존 매수(parked_buy_orders) 대사에서 체결 반영·정리 직후 save_state()로 즉시 저장한다(재시작 이중 반영 방지).
     status=uncertain 보존 추적이 2시간(PARKED_UNCERTAIN_MAX_SEC) 경과 + 계좌 미체결 없음이면
     ⚠️ [보존만료해제]로그 후 슬롯을 자동 반환하며, 30분 초과 수동대사 경고는 10분에 1회만 출력한다.
 43) 매도 중복 차단은 side가 sell/ask일 때만(normalize_order_side). bid·빈 값은 매도로 오인하지 않는다.
 44) 보존 매수 추적에 warned_uncertain_ts를 남겨 경고 스팸을 줄인다(10분 간격).
- 리뷰 반영(셋톡 키링 #336·부이 #337):
 45) 보존 매수(parked_buy_orders)는 2시간이 지나도 자동 pop하지 않는다. 자동 해제는 잔고 대사 성공·주문번호 확인·
     거래소 미체결 없음이 모두 확인된 경우만 허용하며(parked_release_allowed), 미확정이면 보존 추적을 유지해
     슬롯 점유·동일 종목 재매수 차단을 계속하고 [수동대사이관] 후 10분 1회 경고한다(손절 감시 이탈 방지).
 46) 보유 슬롯(count_open_positions)·동시위험(open_risk_snapshot) 계산은 side를 normalize_order_side로 정규화해
     bid·대문자 등으로 기록된 매수 미체결도 빠짐없이 포함한다.
 47) 잔고 응답에 dict가 아닌 행이 섞이면 완전 스냅샷으로 보지 않는다(BALANCE_SNAPSHOT_OK=False·누락 연속 초기화).
 48) 3번째 진입 50% 할인은 보유+미체결 매수(count_open_positions) 기준으로 판정하고, 동시위험 초과는
     이 후보만 건너뛰게 continue 처리한다(다른 후보 기회 보존).
- 수익성+안정성 최종 통합 패치(2026-12-01 사용자 확정: 45분 회전·20위 정예화·VWAP·매도벽/호가깊이·야간반비중):
 49) (2026-12-02 폐지 — 아래 80 참조) 2단계 시간 감쇠 기회비용 회전(Freqtrade minimal_roi 방식): 30분(1,800초) 경과·1차 익절 전·현재 >= +1.5%면
     `🔄 [기회비용회전-30m]`, 45분(2,700초) 경과·1차 익절 전·현재 >= +0.5%면 `🔄 [기회비용회전-45m]`으로 전량 익절 회전해
     다음 주도 코인 슬롯을 비운다(60분 시간청산은 손실/미약 방어 담당).
 50) 거래대금 상위 20위 정예화: TOP_N_VOLUME 25 → 20(호가가 두껍고 수급이 몰리는 대장 코인만 감시).
 51) 트랙 A VWAP 위 진입: 최근 24시간 15분봉 확정봉(96봉 요청·진행봉 제외 최대 95봉) VWAP = sum(typical×volume)/sum(volume)을
     구해 현재가 >= VWAP일 때만 트랙 A 진입을 허용한다(계산 불가 시 진입 보류 + [VWAP스킵] 로그 — 아래 63).
 52) 거대 매도벽 회피: 매도 1~5호가 잔량 > 매수 1~5호가 잔량 × 3.0 이면 [매도벽회피]로 신규 진입 스킵.
 53) 호가 깊이 3배 슬리피지 방어: 매도 1~3호가 원화 잔량 합 >= 주문 예정 금액 × 3.0 일 때만 진입([호가깊이부족]).
 54) 익절 30분 뒤 재눌림 허용: 1차/최종/트레일링 익절로 마감한 코인은 profit_exit_ts에 시각을 남기고
     30분(PROFIT_REENTRY_COOLDOWN_SEC) 뒤부터 트랙 A 눌림 조건이 다시 뜨면 재진입을 허용한다(손절 24시간 금지는 유지).
 55) KST 02:00~07:00 야간 반비중: 신규 진입 금액에 50% 방어 배수를 곱하고, 최소 진입금액 미달이면 스킵.
- 레퍼런스 보완·리뷰 반영(2026-12-01: ChatGPT 단타 봇 레퍼런스 · 제미나이 실전 단타 봇 2건 · 셋톡 키링#352·부이#353):
 56) 1시간봉 추세·변동성 판정을 **확정봉 기준**으로 계산한다(진행 중인 마지막 봉 `[-1]` 제외).
     장중에 흔들리는 형성봉이 20EMA·변동폭에 섞여 추세 판정이 뒤집히는 것을 막는다(봉 부족은 fail-closed).
 57) `RISK_PER_TRADE_PCT` 네임스페이스 분리: `UPBIT_RISK_PER_TRADE_PCT` → `RISK_PER_TRADE_PCT`(공용·하위 호환) → 0.35 순서로 읽어
     같은 `.env`를 쓰는 NH 봇(0.6%)과 값이 서로 덮지 않게 한다.
 58) 30/45분 기회비용 회전 청산 체결 시에도 `note_profit_exit()`을 기록해 30분 재진입 잠금을 동일하게 적용한다.
     회전 주문이 pending으로 남았다가 이후 순회의 주문/잔고 대사에서 (부분) 체결로 확정될 때도
     `note_rotation_exit_fill_once()`가 같은 잠금을 한 번 기록한다(셋톡 부이 #361-2).
 59) 호가 응답이 5호가 미만이면 불완전 응답으로 보고 `get_orderbook_metrics()`가 None(fail-closed)을 돌려준다.
 60) VWAP 비교 현재가가 NaN·0이면 모든 비교가 False로 통과되므로 트랙 A 진입을 보류한다(fail-closed).
 61) `RISK_PER_TRADE_PCT` 모듈 초기 대입은 `env_risk_per_trade_pct()`를 거친다. 공용 `RISK_PER_TRADE_PCT`가
     비숫자여도 import 단계에서 ValueError 없이 기본값(0.35)으로 폴백한다(셋톡 키링 #362-2 회귀 테스트로 고정).
 62) 잔고 스냅샷 행 무결성(셋톡 큐 #373·키링 #371): 비-dict 행·통화 누락/형식 오류·통화 중복, `balance`·`locked`
     누락/비숫자/NaN/Inf/음수는 불완전 응답으로 보아 `BALANCE_SNAPSHOT_OK=False`(수동청산 동기화·잔고 0 확정 금지)로
     처리하고, 해당 코인은 `BALANCE_PARSE_ERROR_TICKERS`에 넣어 포지션·트레일링 상태를 보존한다.
     완전한 스냅샷의 기준은 **유효한 `KRW` 행 존재**이다. 업비트는 전량 매도된 코인을 응답에서 아예 빼므로
     '추적 코인이 빠졌다'를 오류로 막으면 수동 청산 후 영원히 보유로 오인한다 → 정상 0개 정리는 종전 누락 연속 로직을 그대로 탄다.
     `exchange_holding_qty`도 필드가 비정상인 행은 0이 아니라 None(알 수 없음)으로 돌려 대사 확정을 막는다.
- 알짜 개선 4종(2026-12-02 사용자 선택: ChatGPT 분석·제미나이 레퍼런스·셋톡 큐#392·부이#389):
 63) VWAP 계산 불가(None)는 '기존 필터로 진행(안전 패스)'이 아니라 **트랙 A 진입 보류(fail-closed)**로 바꾼다.
     봉 부족·거래량 0처럼 평단을 모르는 상태에서 'VWAP 위'를 단정할 수 없기 때문이다([VWAP스킵] 로그).
     `compute_vwap_15m()`의 계산 범위를 독스트링에 명시한다(최근 24시간·확정봉만, 함수명은 호환 유지).
 64) 업비트 원화 10단계+ 정밀 호가단위 유틸 `get_krw_tick_size()`·`round_krw_price()` 추가(2025-07-31 개편 이후 현행 표).
     지정가 주문·가격 표시용 정밀 내림/올림/반올림을 Decimal로 계산한다(기존 트레일링의 보수적 `upbit_tick_size`는 유지 — 65 참고).
 65) `upbit_tick_size()`는 트레일링 청산가 계산에 쓰는 **보수적(굵은) 표**로 그대로 둔다: 굵은 단위로 내림해도 항상 유효한
     호가이고, 실주문은 전부 시장가라 호가 검증(invalid_price_*)에 걸리지 않는다. 정밀 표는 지정가·표시용으로 분리해
     기존 청산 트리거 동작을 바꾸지 않는다.
 66) 계정 API 호출 스로틀러(ApiThrottle): 서명 REST 호출과 pyupbit 계정 호출(잔고·주문조회·취소) 사이
     최소 간격(기본 0.12초 ≈ 8회/초)을 두고, 429를 받으면 Retry-After(또는 기본 쿨다운)만큼 전역 대기한다.
     조회(GET)·잔고·주문조회는 429·5xx·네트워크 오류·본문 파싱 실패를 짧은 백오프로 재시도(멱등)하고,
     주문(POST)/취소(DELETE)는 429(거래소가 거절한 응답)일 때만 재시도한다. 타임아웃·연결 끊김은
     접수 여부 불명이므로 재전송하지 않고 기존 uncertain 잠금 경로로 넘긴다(중복 주문 방지·fail-closed 유지).
     pyupbit은 429 응답을 JSON으로 파싱하다 JSONDecodeError를 올리며 예외 이름만 print해 로그에 섞이므로,
     `query_order_by_intent()`·`query_upbit_order()`는 백오프 재시도 후 identifier/uuid 단건 서명 조회로 넘어간다.
 67) `summarize_exit_log()`: `logs/upbit_exit_log.jsonl`을 종료 사유별(하드손절·트레일링·60분 시간청산·목표익절·1차익절·
     기회비용회전)로 건수·승률·총순손익·평균순손익을 집계한다(테스트 가짜 티커 제외). 일일정산 4장에도 같은 요약을 남긴다.
- 60분 시간청산 2갈래 개선(2026-12-02 원석님 확정 — 실거래 14건 근거):
 68) (2026-12-02 폐지 — 아래 80 참조) 60분 시간청산이 유일한 손실원(14건·승률 21.4%·-3,049원)이어서 두 갈래로 나눈다.
     ① 무탄력/약세 정리: 45분 경과 & 고점 < +1.0% & 현재 <= -0.3% & 5분·15분 EMA 아래이면서
        15분 거래대금이 직전 15분의 70% 미만(추세·거래량 모두 죽음)이면 60분을 기다리지 않고 정리한다
        (`시간청산-무탄력정리`). 질질 끌려 내려오는 소폭 손실 누적을 끊는 쪽이다.
     ② 추세 생존 유예: 60분이 지나도 고점 < +1.0%·현재 >= -0.3%(본절 부근)이고 5분/15분 EMA 위이거나
        거래량이 유지(직전 15분의 70% 이상)되면 청산을 1회만 유예해 최대 120분까지 슈팅을 기다린다
        (`시간청산-유예` → 120분 상한에서 `시간청산-유예만료`). 어제 TRUMP·ENSO처럼 1시간 횡보 뒤
        급등하는 경우를 버리지 않기 위한 장치다.
     추세·거래량 데이터를 못 읽으면 두 갈래를 모두 적용하지 않고 기존 60분 규칙 그대로 동작한다(fail-safe).
     특히 15분 거래대금 비교값을 못 구하면(vol_ratio None) '거래량 감소'를 확인하지 못한 것이므로
     5분/15분 EMA 아래이기만 해서는 ① 조기 정리를 발동하지 않는다(부이 #418).
     유예 중에도 하드 손절 -2.5%·45분 회전(+0.5%)·① 정리 규칙은 그대로 먼저 적용된다.
 69) 주문 POST 응답 JSON 파싱 실패는 `{}`로 삼키지 않고 예외로 올린다(부이 #414): `{}`는 호출부에서
     '빈 응답=주문 거부'로 오인돼 uncertain 잠금 없이 지나갈 수 있었다. 이제 접수 여부 불명으로 처리한다.
- 제미나이 진단 5건 보완(2026-12-02):
 70) 매수 미체결 추적이 끝나기 전 `trailing_state`를 지우지 않는다: `prune_stale_trailing_state()`가
     `pending_orders`·`parked_buy_orders`에 있는 코인은 보존한다. 지우면 진입 때 고정한 `tp1_pct`·`track`·
     `entry_krw`·`entered_at`이 사라져 ATR 기반 1차 익절·트랙 성과가 무너졌다.
 71) 공개 시세 조회도 `PUBLIC_QUOTE_THROTTLE`(0.12초)+`requests.Session` 재사용: `get_top_krw_tickers()`는
     `public_quote_get()`으로, `pyupbit.get_ohlcv/get_orderbook/get_current_price`는 `quote_ohlcv()`·
     `quote_orderbook()`·`quote_current_price()`로 모아 429를 예방한다. 429면 쿨다운 뒤 1회만 재시도(멱등 GET).
 72) `warn_manual_reconcile()` 의도시각을 `datetime.fromtimestamp(..., tz=KST)`로 표시(UTC 서버 9시간 오차 제거).
 73) `note_profit_exit()`는 실제 체결이 확인된 경우만: 최종 목표익절·트레일링 매도도 `filled_qty > 0`일 때만
     30분 재진입 잠금을 건다(주문 거절·미체결 상태에서 잠그면 팔지도 못한 코인을 30분간 다시 못 산다).
 74) `calc_wilder_rsi()` NaN·범위밖이면 `None`(fail-closed): 호출부는 `rsi is None`이면 진입을 건너뛴다.
     예전 50.0 폴백은 데이터 이상을 '중립 RSI'처럼 보이게 했다.
- 제미나이 5파일 검증 → 셋톡 부이 #426·큐 #432·키링 #435 보완(2026-12-02):
 75) `calc_wilder_rsi()`: 하락이 한 번도 없는 정상 강종목(avg_loss == 0)은 결측이 아니다 —
     avg_gain > 0 → 100.0, 둘 다 0(무변동) → 50.0, 전부 하락 → 0.0. 진짜 NaN/inf/봉 부족만 `None`.
     (#74의 None 처리로 전부 상승 종목이 A·B 트랙 진입에서 통째로 빠지던 것 방지)
 76) `public_quote_get()` 2차 429에서도 `PUBLIC_QUOTE_THROTTLE.note_rate_limited()`로 쿨다운을 누적한다.
 77) `note_profit_exit_fill_once()`: 목표익절·트레일링·1차익절·기회비용회전 매도가 pending으로 남았다가
     지연·부분 체결로 확정돼도 30분 재진입 잠금을 건다(`confirm_pending_order`·잔고 대사 경로).
 78) `fetch_time_exit_trend()`의 이중 대기 제거: 공개 봉 조회는 `quote_ohlcv()`의 `PUBLIC_QUOTE_THROTTLE`만 탄다.
 79) 매도 체결의 평단·체결가 미상(`avg_price <= 0` 또는 `fill_price <= 0`)이면 `[손익미반영]` 경고 후
     `pnl_unresolved_block_buys`를 세워 신규 매수를 보류한다(일일 손실 한도 우회 방지). 플래그는 상태 파일에
     보존되고, 당일 손익이 반영되거나 날짜가 바뀌면 해제된다.
- 기본값: DRY_RUN = True (테스트 로그만 출력)
- 청산 규칙 교체(2026-12-02 원석님 확정 — 백테스트 E2 채택, `tmp/backtest_20261202/strategy_search/REPORT2.md`):
 80) 청산을 **-1R 손절 / +2R 목표 / 최대 4시간 시간청산** 하나로 바꾸고, 30·45분 기회비용회전·60분 시간청산(무탄력정리·추세유예)·
     1차(절반) 익절·트레일링 스탑을 청산 경로에서 삭제했다. 같은 42일 50건 백테스트에서 45분 회전 청산은 -38,378원,
     이 구조는 +169,061원(승률 54.0%·PF 3.56·MDD 1.96%)이었다 — 손실의 주범은 진입이 아니라 '이익을 +0.5%에서 자르고
     손실을 -2.5%까지 열어 두는 역손익비 청산'이었다.
     - 손절폭 `r_pct` = 1.0×ATR(14, 1시간봉), 상하한 1.2~10.0%(백테스트 50건의 0.26~14.94% 중 49건 그대로 보존).
     - 손절폭은 진입 시 `trailing_state[ticker]["r_pct"]`에 고정 저장되고, ATR과 무관하게 재시작 후에도 바뀌지 않는다.
     - 기존 포지션·ATR 누락 시 자동 계산 마이그레이션(`ensure_exit_plan`): r_pct 없으면 1시간봉 ATR로 계산해 저장하고,
       이미 4시간을 넘겨 보유 중이던 이관 포지션은 이관 시점부터 4시간을 새로 준다(배포 직후 시장가 투매 방지).
       ATR을 끝내 못 구하면 기존 손절률 2.5%로 폴백한다.
     - 진입 로직(`is_uptrend_pullback_ready` 등)은 이번 작업에서 건드리지 않았다.
- 제미나이 냉정 검증 급소 수정(2026-12-02 원석님 승인):
 81) 손절폭 하한 `R_PCT_MIN` 0.5% → 1.2%: 왕복 비용(수수료 0.10% + 슬리피지 0.20% = 0.30%)이
     손절 1회 손실의 60%를 먹던 좁은 손절을 넓혀 실질 손익비 역전을 막는다(상한 10.0% 유지).
 82) 매수금액을 ATR 손절폭에 연동(`risk_budget_cap_for_r`): 진입 전 해당 코인의 1h ATR 손절폭 r_pct를 먼저 구해
     `실질 손실률 = r_pct + 0.30%`로 1회 허용 손실(시드×0.35%)을 나눈 금액을 쓴다. 칸당 상한(BUDGET_PER_COIN)과
     최소 진입금액은 그대로이고, ATR 실패는 2.5% 폴백 → 종전 risk_budget_cap(125,000원)과 동일하다.
     동시위험 판정의 신규 포지션 예상손실도 같은 r_pct 기준(`position_risk_with_r`)으로 잰다.
 83) `시간청산-4h`가 순손실(가격 손익 − 왕복 수수료 < 0)로 끝나면 `stop_loss_cooldown`에 등록해 24시간
     재진입을 막는다(일일 손절 횟수는 올리지 않음). 지연·부분 체결은 `note_time_exit_loss_fill_once()`가 첫 체결에서 1회 건다.
- 설치: pip install pyupbit pandas python-dotenv requests
"""

import hashlib
import inspect
import json
import math
import os
import pathlib
import re
import time
import smtplib
import threading
import uuid
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, ROUND_HALF_UP
from email.header import Header
from email.mime.text import MIMEText
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlencode
from zoneinfo import ZoneInfo

import requests
import pyupbit
from dotenv import load_dotenv

load_dotenv()

# ========================
# 1. 안전장치 및 기본 설정
# ========================
DRY_RUN = os.getenv("DRY_RUN", "true").strip().lower() not in ("false", "0", "no")   # 'false' 등 명시 시만 실거래(기본 True: 안전모드)
DRY_RUN_ALLOW_ACCOUNT_READ = False  # DRY_RUN 중에도 실계좌 조회를 허용할지 (기본 False = 계좌 접근 차단)
ACCESS_KEY = os.getenv("UPBIT_ACCESS_KEY", "").strip()
SECRET_KEY = os.getenv("UPBIT_SECRET_KEY", "").strip()

BUDGET_PER_COIN = 200_000   # 코인당 매수 금액 (원)
MAX_HOLDINGS = 3            # 동시 최대 보유 코인 수
MAX_DAILY_BUYS = 50         # 하루 최대 신규 매수 횟수(2026-12-02 원석님 요청: 20 → 50, 손절·손실 한도는 유지)
MAX_DAILY_STOP_LOSSES = 2   # 하루 손절 2회 시 당일 신규 매수 자동 중단
FIRST_TAKE_PROFIT_PCT = 3.0 # 1차 절반 익절 (%)
FINAL_TAKE_PROFIT_PCT = 15.0# 최종 목표 익절 (%)
TRAILING_DROP_PCT = 1.5     # 1차 익절 후 고점 대비 하락 매도 (% · +3~5% 구간)
TRAILING_DROP_WIDE_PCT = 2.5# +6% 이상 급등 코인 트레일링 여유폭 (%)
STOP_LOSS_PCT = -2.5        # 손절률 (%)
# 매정 트레이더 전략집(Trend Standard Pro) 반영 (2026-12-01)
ATR_PERIOD = 14             # ATR 기간(15분봉 14)
TP1_ATR_MULT = 2.5          # 1차 익절 = ATR(%) × 2.5
TP1_MIN_PCT = 2.0           # 1차 익절 하한(%)
TP1_MAX_PCT = 5.0           # 1차 익절 상한(%)
BEP_LOCK_PCT = 0.3          # 1차 익절 후 본절 잠금(수수료 포함 최소 +0.3%)
ZL_MACD_FAST = 12           # Zero Lag MACD 단기
ZL_MACD_SLOW = 26           # Zero Lag MACD 장기
ZL_MACD_SIGNAL = 12         # Zero Lag MACD 시그널
ZL_MACD_MIN_BARS = 45       # 이보다 적으면 기존 로직으로 안전 폴백
MIN_24H_CHANGE_PCT = 1.0    # 24시간 등락률 하한 (%) — 상승 중인 주도 코인만
MAX_24H_CHANGE_PCT = 12.0   # 24시간 등락률 상한 (%) — 과열 급등 추격 금지
RSI_PULLBACK_MAX = 65.0     # 눌림 진입 시 15분봉 RSI 상한 (과열 구간 제외)
PULLBACK_MIN_PCT = -3.5     # 15분봉 최근 2시간 고점 대비 최소 눌림 (%)
PULLBACK_MAX_PCT = -0.5     # 15분봉 최근 2시간 고점 대비 최대 눌림 (%)
RSI_BUY_THRESHOLD = 42.0    # (레거시 참조용 유지)
TOP_N_VOLUME = 20           # 2026-12-01 정예화: 거래대금 상위 20개만 감시(25 → 20, 호가 두껍고 수급 몰리는 대장 코인 집중)
MIN_24H_TRADING_VALUE_KRW = 5_000_000_000  # 24시간 최소 거래대금 50억원 이상
STABLECOINS = {"KRW-USDT", "KRW-USDC"}  # 단타 제외 스테이블코인
CHECK_INTERVAL_SEC = 30
MAX_QUOTE_FAILURES = 3      # 시세 조회 연속 실패 이 값 이상이면 신규 매수 중단(보유 0개일 때도 동작)
ORDER_COOLDOWN_SEC = 180    # 동일 코인 중복 주문 방지 (초)
MIN_UPBIT_ORDER_KRW = 5_500 # 업비트 최소 주문 금액(5,000원) 안전 여유치
MAX_DAILY_LOSS_KRW = -10_000# 하루 누적 손절액 한도 (초과 시 당일 신규 매수 중단)
DUST_MIN_KRW = 5_500        # 이 평가금액(원) 미만 잔고는 '먼지'로 보고 보유 한도·보호목록에서 제외
MIN_HALF_TP_TOTAL_KRW = 12_000      # 절반 익절 주문 최소 총평가액 (그 미만이면 분할익절 스킵)
MIN_HALF_TP_REMAINDER_KRW = 6_000   # 절반 익절 후 잔여 최소 평가액 (그 미만이면 분할익절 스킵)
# 업비트 원화마켓 거래 수수료: 편도 0.05%(매수 0.05% + 매도 0.05% = 왕복 약 0.10%)
# → 일일 실현 손익(daily_realized_pnl_krw)에 왕복 수수료를 차감해 실제 손익으로 집계한다.
UPBIT_FEE_RATE_PER_SIDE = 0.0005
UPBIT_ROUND_TRIP_FEE_RATE = UPBIT_FEE_RATE_PER_SIDE * 2
MAX_SPREAD_PCT = 0.20       # 호가 스프레드 상한 (%) 초과 시 제외
MAX_RECENT_15M_SURGE_PCT = 3.0  # 최근 15분 +3% 초과 급등 시 추격 매수 금지
BTC_PANIC_1H_PCT = -1.5     # BTC 1시간봉 급락 시 알트코인 신규 진입 제한 (%)
BTC_PANIC_15M_PCT = -0.7    # BTC 15분봉 급락 시 알트코인 신규 진입 제한 (%)
# =========================================================================
# 청산 규칙 (2026-12-02 원석님 확정 — 백테스트 E2 채택, tmp/backtest_20261202/strategy_search/REPORT2.md)
#   손절  : 진입 시 고정한 1.0 × ATR(14, 1시간봉) 손절폭 = -1R
#   목표  : +2R (진입가 + 2 × 손절폭)
#   시간  : 최대 4시간(240분) 보유 후 청산
#   폐지  : 30/45분 기회비용회전 · 60분 시간청산(무탄력정리/추세유예) · 1차(절반) 익절 · 트레일링 스탑
#           → 같은 진입에 45분 회전을 붙이면 -38,378원, 이 구조를 붙이면 +169,061원(42일 백테스트)
# =========================================================================
ATR_1H_PERIOD = 14          # 손절폭 계산용 1시간봉 ATR 기간(E2와 동일)
ATR_STOP_MULT = 1.0         # 손절폭 = ATR × 1.0 (E2)
TARGET_R_MULT = 2.0         # 목표 = 손절폭 × 2.0 (E2)
# ATR 손절폭(%) 상하한: ATR이 0에 가깝거나(호가·수수료에 묻힘) 폭발적으로 커지는 코인을 방어한다.
#  백테스트 50건의 손절폭은 0.26~14.94%(평균 3.35·중앙 2.21)였고 0.5~10.0% 밖은 1건뿐이라,
#  이 범위는 E2 결과를 사실상 그대로 보존하면서 단일 손실이 계좌를 흔드는 극단만 자른다.
#  2026-12-02 원석님 승인(제미나이 냉정 검증): 하한 0.5% → 1.2%.
#   왕복 비용은 수수료 0.10% + 슬리피지 0.20% = 0.30%다. 손절폭이 0.5%면 손실 1회에 비용이 60%를 먹어
#   실질 손익비(2R 기대)가 비용에 역전된다. 0.5% 이하 손절폭 코인은 1.2%로 넓혀 비용 비중을 25% 아래로 낮춘다.
R_PCT_MIN = 1.2             # 손절폭 하한(%) — 왕복 비용 0.30% 대비 실질 손익비 역전 방지
R_PCT_MAX = 10.0            # 손절폭 상한(%)
R_PCT_FALLBACK = abs(float(STOP_LOSS_PCT))   # ATR을 못 구하면 기존 손절률(2.5%)로 폴백(1R 기준으로만 사용)
BREAK_EVEN_LOCK_PCT = 0.5   # +1R 도달 시 손절선을 본절(+0.5%, 왕복 비용 0.30% 커버)로 잠금
MAX_HOLD_SEC = 4 * 3600     # 최대 보유 4시간 → 시간청산(E2)
TIME_EXIT_SEC = MAX_HOLD_SEC   # 하위 호환 별칭(예전 '시간청산 기준' 자리) = 4시간
# 호가 방어(2026-12-01)
SELL_WALL_RATIO = 4.5                # 매도 1~5호가 잔량 > 매수 1~5호가 잔량 × 4.5 → 거대 매도벽 회피(신규 진입 스킵)
#  2026-12-02 원석님 요청: 3.0 → 4.5 완화. 4.5배 미만의 보통 매도 물량은 통과하고, 5배 이상 극단적 매도벽만 회피한다.
DEPTH_COVER_MULT = 3.0               # 매도 1~3호가 원화 잔량 합 >= 주문 예정 금액 × 3.0 (슬리피지 3배 방어)
PROFIT_REENTRY_COOLDOWN_SEC = 1800   # 익절로 마감한 주도 코인 재눌림 공략 허용까지 30분 대기
NIGHT_DEFENSE_WINDOW = (2, 7)        # KST 02:00~07:00 저유동성 야간
NIGHT_DEFENSE_MULT = 0.5             # 야간 신규 진입 금액 50% 반비중
VWAP_MIN_BARS = 8                    # 당일 VWAP 계산에 필요한 최소 확정 15분봉 수
OHLCV_15M_COUNT = 96                 # 15분봉 96개 = 24시간 → VWAP을 '최근 24시간' 기준으로 계산(기존 60봉=15시간)
MAX_DATA_DELAY_SEC = 5.0    # 시세 응답 지연 5초 초과 시 신규 주문 중단
US_OPEN_BTC_PANIC_1H_PCT = -1.0          # 미장 개장 전후(23:00~00:30) BTC 1시간봉 방어 기준 (%)

# 체결 확인 (주문 '접수'와 '체결'은 다르다)
ORDER_FILL_WAIT_SEC = 1.0            # 주문 접수 후 첫 체결조회까지 대기 (초)
ORDER_FILL_RETRIES = 5               # 체결조회 재시도 횟수
ORDER_FILL_RETRY_INTERVAL_SEC = 1.5  # 재시도 간격 (초)
PENDING_STALE_SEC = 900              # 이 시간이 지나도 미체결이면 계좌 미체결 목록으로 정리 시도 (초)
RECONCILE_WARN_INTERVAL_SEC = 600    # 보존 매수 추적 '수동 대사 필요' 경고 최소 간격(초) — 매 순회 반복 방지
PARKED_UNCERTAIN_MAX_SEC = 7200      # uncertain 보존 매수 추적 자동 해제(슬롯 반환) 기준 — 2시간
ORDER_MATCH_TS_SLACK_SEC = 5         # 불확실 주문 후보 매칭 시 생성시각 허용 오차 (초, 거래소 초 단위 표기 대비)
KST = ZoneInfo("Asia/Seoul")   # 지시서 1: 모든 날짜 경계를 KST로 명시(서버 TZ와 무관)
KST_TZ = KST
# 매수금액 산정 (최종본 지시서 4-1)
UPBIT_SEED_KRW = int(os.getenv("UPBIT_SEED_KRW", "1000000") or 1_000_000)   # 실계좌 운용 시드(원)
def env_risk_per_trade_pct(default: float, specific_key: str = "UPBIT_RISK_PER_TRADE_PCT") -> float:
    """거래당 허용 손실(%)을 환경변수에서 읽는다 — 봇별 네임스페이스 우선(2026-12-01).

    NH·업비트 봇이 같은 `.env`를 쓰면 `RISK_PER_TRADE_PCT` 하나로는 0.6%(NH)과 0.35%(업비트)가
    서로 덮어쓴다. 그래서 `UPBIT_RISK_PER_TRADE_PCT` → `RISK_PER_TRADE_PCT`(하위 호환) → 기본값 순으로
    먼저 읽는다. 값이 비었거나 숫자가 아니면 기본값으로 안전 폴백한다.
    """
    raw = os.getenv(specific_key) or os.getenv("RISK_PER_TRADE_PCT") or ""
    try:
        val = float(raw) if str(raw).strip() else float(default)
    except (TypeError, ValueError):
        return float(default)
    return val if (math.isfinite(val) and val > 0) else float(default)


# 거래당 허용 손실(% of 시드): UPBIT_RISK_PER_TRADE_PCT 우선, 없으면 RISK_PER_TRADE_PCT(공용), 기본 0.35
RISK_PER_TRADE_PCT = env_risk_per_trade_pct(0.35)
MIN_ENTRY_BUDGET_KRW = 12_000   # 절반 익절 후 잔량 6,000원 이상을 보장하는 최소 진입 금액
# 총 위험률(포지션 금액 대비 예상손실) = 손절 2.5% + 왕복 수수료 0.1% + 예상 슬리피지 0.2% = 2.8%
SLIPPAGE_ASSUMED_PCT = 0.2
TOTAL_RISK_PCT = abs(float(STOP_LOSS_PCT)) + UPBIT_ROUND_TRIP_FEE_RATE * 100.0 + SLIPPAGE_ASSUMED_PCT
# 손절 외에 반드시 드는 비용(왕복 수수료 0.10% + 예상 슬리피지 0.20% = 0.30%).
#  ATR 손절폭(r_pct)으로 매수금액을 정할 때 '실질 손실률 = r_pct + 이 값'으로 계산한다(2026-12-02).
R_COST_PCT = UPBIT_ROUND_TRIP_FEE_RATE * 100.0 + SLIPPAGE_ASSUMED_PCT
# 동시위험 B안: 3코인 최대(125,000+125,000+62,500=312,500원) × 2.8% = 8,750원 = 계좌의 0.875%
CONCURRENT_RISK_PCT = 0.875
CONCURRENT_POSITION_THRESHOLD = 2      # 보유+미체결 매수가 이 수 이상이면 다음 진입은 50% 할인
CONCURRENT_POSITION_DISCOUNT = 0.5
# BTC 급락 후 쿨다운(3순위): 15분봉 -1.5% 이하 급락 확인 → 20분간 알트 신규 매수 차단
BTC_CRASH_COOLDOWN_PCT = -1.5
BTC_COOLDOWN_SEC = 1200

# DRY_RUN 모의 계좌 (실계좌 접근 없이 로직만 검증)
DRY_RUN_START_KRW = 300_000.0

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# 로그 디렉터리(학습·손절 로그). BASE_DIR는 문자열이므로 Path로 감싸서 쓴다(문자열 / 문자열 TypeError 방지).
LOG_DIR = pathlib.Path(BASE_DIR) / "logs"
EXIT_LOG_NAME = "upbit_exit_log.jsonl"   # 전량 청산 1줄 요약 로그(사유별 성과 집계 원본)
# 무인 장기 가동 시 로그·기록 파일이 디스크를 무한 누적하지 않게 .N 백업으로 돌린다(2026-12-02)
LOG_MAX_BYTES = int(os.getenv("BOT_LOG_MAX_BYTES", str(5 * 1024 * 1024)) or 5 * 1024 * 1024)
LOG_BACKUPS = int(os.getenv("BOT_LOG_BACKUPS", "3") or 3)
# 테스트·모의 실행이 남긴 가짜 티커(원화 마켓에 없는 코드). 사유별 집계에서 제외한다.
#  - 길이 2자 이상이지만 사람이 지어낸 코드(KRW-RT·KRW-X2·KRW-D1 등)만 명시한다. 실제 2자 마켓(KRW-LA)은 살린다.
FAKE_EXIT_TICKERS = frozenset({
    "KRW-BAD", "KRW-BB", "KRW-BID", "KRW-C00", "KRW-C1", "KRW-C20", "KRW-D1", "KRW-DUP",
    "KRW-EB", "KRW-K1", "KRW-K3", "KRW-K4", "KRW-K5", "KRW-MISS", "KRW-MJ", "KRW-N2",
    "KRW-NAN", "KRW-NEG", "KRW-OB", "KRW-OK", "KRW-OV", "KRW-P1", "KRW-P2", "KRW-R2",
    "KRW-R3", "KRW-RD", "KRW-RT", "KRW-S1", "KRW-S2", "KRW-SL", "KRW-TA1", "KRW-TA2",
    "KRW-TF", "KRW-TS", "KRW-TXT", "KRW-U1", "KRW-U2", "KRW-U3", "KRW-X1", "KRW-X2", "KRW-XX",
})
# 청산 사유 대분류(위에서부터 먼저 맞는 라벨을 쓴다 — '1차익절'이 '손절'보다 먼저, '트레일링'이 일반 익절보다 먼저).
# 2026-12-02 청산 규칙 교체 후 새 청산은 '하드손절(-1R)'·'목표익절(+2R)'·'시간청산(4h)' 세 가지뿐이다.
# 나머지 라벨은 규칙 교체 전에 기록된 과거 로그 행을 사유별로 묶기 위해 남겨 둔다.
EXIT_REASON_GROUPS = (
    ("트레일링(구)", ("트레일링",)),
    ("무탄력 조기정리(구)", ("무탄력정리",)),
    ("시간청산 유예만료(구)", ("유예만료",)),
    ("시간청산", ("시간청산",)),
    ("기회비용회전(구)", ("기회비용회전",)),
    ("1차익절(구)", ("1차익절",)),
    ("목표익절", ("목표익절",)),
    ("하드손절", ("손절",)),
)
# LIVE/DRY_RUN 상태 파일 분리: 모드를 바꿔 실행해도 다른 모드의 미결 주문 잠금을 건드리지 않는다.
STATE_FILE_LIVE = os.path.join(BASE_DIR, "bot_state_upbit.json")
STATE_FILE_DRY = os.path.join(BASE_DIR, "bot_state_upbit_dry.json")
STATE_FILE = ""   # 명시 경로(테스트·수동 지정). 비우면 DRY_RUN 여부에 따라 LIVE/DRY 파일을 자동 선택

# 단일 인스턴스 잠금(fcntl.flock) — 서버 내 동일 봇 중복 실행 차단 (지시서 1)
LOCK_DIR = os.path.join(BASE_DIR, "locks")
LOCK_FILE = os.path.join(LOCK_DIR, "upbit_bot.lock")

# 업비트 REST 직접 서명 호출 (identifier 전송·조회 경로)
UPBIT_API_BASE = "https://api.upbit.com"
API_REQUEST_TIMEOUT = 10
API_CALL_TRANSPORT = None   # 테스트 주입용: fn(method, path, params) -> dict/list
# 계정 API 스로틀·재시도(429 예방·일시 응답 파싱 실패 보강)
API_MIN_INTERVAL_SEC = float(os.getenv("UPBIT_API_MIN_INTERVAL_SEC", "0.12") or 0.12)  # 호출 간 최소 간격(≈8회/초)
API_MAX_RETRIES = 2                      # 일시 오류 재시도 횟수(총 시도 3회)
API_BACKOFF_BASE_SEC = 0.4               # 재시도 백오프(0.4초 → 1.2초)
API_RETRY_MAX_SLEEP_SEC = 5.0            # 한 번에 쉬는 최대 시간
API_RATE_LIMIT_COOLDOWN_SEC = 1.0        # 429 수신 시 전역 쿨다운(Retry-After가 더 길면 그 값)
ORDER_QUERY_RETRIES = 2                  # identifier 단건 조회 일시 오류 재시도 횟수
API_SLEEP_FN = time.sleep               # 테스트에서 실제 대기를 생략하도록 주입 가능

# DRY_RUN에서는 실계좌 클라이언트를 아예 만들지 않는다(계좌 접근 차단)
if DRY_RUN:
    upbit = None
    if ACCESS_KEY and SECRET_KEY:
        print("[DRY_RUN] 업비트 실계좌 클라이언트 생성 생략 - 잔고 조회·주문 접근 차단")
else:
    upbit = pyupbit.Upbit(ACCESS_KEY, SECRET_KEY) if (ACCESS_KEY and SECRET_KEY) else None

# 주문 상태값 (pending_orders[*]["status"])
ORDER_STATUS_SUBMITTING = "submitting"   # 주문 요청 전 의도 기록(응답 미수신)
ORDER_STATUS_UNCERTAIN = "uncertain"     # 타임아웃·네트워크 오류·응답 유실 → 접수 여부 미확인
ORDER_STATUS_ACCEPTED = "accepted"       # 거래소 접수 확인(체결 추적 중)
LOCKED_STATUSES = (ORDER_STATUS_SUBMITTING, ORDER_STATUS_UNCERTAIN)


trailing_state = {}
bot_managed_qty = {}     # {ticker: float} 봇이 실제 체결로 보유한 수량만 관리
pending_orders = {}      # {ticker: {"side","qty","remaining_qty","filled_qty","ts","order_no","price_ref","avg_price","before_qty","reason"}}
last_order_ts = {}       # {ticker: float} 중복 주문 쿨다운용
stop_loss_cooldown = {}  # {ticker: float} 손절 코인 재매수 금지용
profit_exit_ts = {}      # {ticker: float} 익절(1차/최종/트레일링) 마감 시각 — 30분 뒤 재눌림 공략 허용
# 지시서 2-1: 손절 코인은 24시간 재진입 금지(원상 복구). 짧은 쿨다운으로 같은 코인을
# 반복 손절하는 자금 사고를 막는다.
STOP_LOSS_COOLDOWN_SEC = 86400
recent_outcomes = []     # 최근 매매 결과 전체(+1: 익절, -1: 손절, 최대 10건) -> 참고/하위호환용
# 트랙별 성과 분리(1순위): A(주도눌림)·B(하락반등)의 연패·승률을 각자 계산해 서로의 비중에 영향을 주지 않는다
recent_outcomes_a = []
recent_outcomes_b = []
btc_cooldown_until = 0.0  # BTC 급락 쿨다운 만료 시각(epoch sec, 상태 파일 저장)
dry_run_positions = {}   # {ticker: {"qty": float, "avg_price": float}} DRY_RUN 모의 보유
dry_run_cash = float(DRY_RUN_START_KRW)  # DRY_RUN 모의 원화 잔고
daily_trades = []
daily_buys = 0
daily_stop_losses = 0
daily_realized_pnl_krw = 0.0
# 매도 체결의 평단·체결가를 몰라 순손익(일일 손실 한도)을 계산할 수 없는 상태(부이 #433·큐 #432·키링 #435).
# 이 경우 오늘 손실이 한도를 넘었는지 알 수 없으므로 계산이 확정될 때까지 신규 매수를 보류한다(fail-closed).
pnl_unresolved_block_buys = False
pnl_unresolved_tickers = set()   # 손익 미반영이 발생한 코인(경고·수동확인 대상)
pnl_unresolved_details = {}      # {ticker: {"qty": float, "avg_price": float, "fill_price": float, "ts": float}}
_last_unresolved_reconcile_ts = 0.0
summary_sent_date = None
ignored_tickers = set()
dust_tickers = set()      # 평가금액 DUST_MIN_KRW 미만 '먼지' 잔고 (보유 한도·보호목록 계산에서 제외)
# 잔고 응답에서 한 행이라도 파싱에 실패한 코인 — 이 코인의 포지션·trailing_state는 지우지 않는다(부이 #267)
BALANCE_PARSE_ERROR_TICKERS = set()
# 잔고 응답 방어(부이 #310): 응답이 비었거나 특정 코인이 통째로 빠지면 '잔고 0'이 아니라 '모름'이다.
BALANCE_SNAPSHOT_OK = False        # 이번 순회 잔고 응답이 유효한 목록이었는지
BALANCE_SEEN_TICKERS = set()       # 이번 응답에 실제로 들어 있던 코인(수량 0 포함)
BALANCE_MISSING_STREAK = {}         # 응답에서 빠진 횟수(연속 2회 잔고 0 확인 시에만 수동청산 동기화)
BALANCE_ZERO_CONFIRM = 2           # 수동청산 동기화에 필요한 연속 잔고 0 확인 횟수
parked_buy_orders = {}             # {ticker: info} 매도가 막히지 않게 pending 자리에서 옮긴 '매수' 추적(부이 #310)

NAVER_EMAIL = os.getenv("NAVER_EMAIL", "")
NAVER_APP_PW = os.getenv("NAVER_APP_PW", "")
REPORT_TO_EMAIL = os.getenv("REPORT_TO_EMAIL", NAVER_EMAIL)
# 일일정산 발송 방식(2026-12-01 사용자 지시): 이메일 발송 중지, logs/daily_summary_upbit_YYYY-MM-DD.md 저장
EMAIL_SENDING_ENABLED = os.getenv("SUMMARY_EMAIL_ENABLED", "false").strip().lower() in ("true", "1", "yes")


def current_mode_tag() -> str:
    return "DRY_RUN" if DRY_RUN else "LIVE"


def account_access_allowed() -> bool:
    """계좌/외부 계정 접근 허용 여부. DRY_RUN에서는 기본 차단(공개 시세만 허용)."""
    return (not DRY_RUN) or DRY_RUN_ALLOW_ACCOUNT_READ


def get_upbit():
    """실계좌 업비트 클라이언트(전역 upbit). DRY_RUN·계좌 차단 시 None.

    ※ 이 함수가 없던 동안 손절 전 '매수 미체결 취소'는 NameError로 조용히 실패했다
      (except Exception이 삼켜 '취소 실패 → 손절 계속 진행'으로 보였다). 취소 요청을 실제로 보내기 위해 추가.
    """
    if not account_access_allowed():
        return None
    return upbit


def state_file_path() -> str:
    """현재 모드가 쓰는 상태 파일 경로 (DRY_RUN/실전 분리)."""
    if STATE_FILE:
        return STATE_FILE
    return STATE_FILE_DRY if DRY_RUN else STATE_FILE_LIVE


class StateSaveError(RuntimeError):
    """상태 파일 저장 실패 = fail-closed(자동매매 안전 정지) 신호"""


class StateLoadError(RuntimeError):
    """상태 파일 손상/모드 불일치 = fail-closed(자동매매 안전 정지) 신호"""


def _file_mode_tag(path: str) -> str:
    """상태 파일의 mode_tag(읽기 불가·파싱 불가면 빈 문자열)."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return str(data.get("mode_tag") or "") if isinstance(data, dict) else ""
    except Exception:
        return ""


def load_state() -> dict:
    """상태 파일 로드. 파일이 없을 때만 초기({}) 상태이고, 손상·모드 불일치는 정지(fail-closed)."""
    path = state_file_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"[상태로드실패-FAIL CLOSED] {path} 읽기/JSON 파싱 실패: {type(e).__name__}: {e}")
        print("[상태로드실패-FAIL CLOSED] 빈 상태로 시작하면 미결 주문 잠금이 사라져 중복 주문 위험이 "
              "있습니다 → 파일을 덮어쓰지 않고 봇을 정지합니다.")
        raise StateLoadError(f"상태 파일 손상: {path}: {e}") from e
    if not isinstance(data, dict):
        print(f"[상태로드실패-FAIL CLOSED] {path} 최상위 구조가 객체(dict)가 아닙니다 → 봇을 정지합니다.")
        raise StateLoadError(f"상태 파일 형식 오류(최상위 객체 아님): {path}")
    saved_mode = str(data.get("mode_tag") or "")
    if not saved_mode or saved_mode != current_mode_tag():
        print(f"[상태로드실패-FAIL CLOSED] {path}의 mode_tag={saved_mode or '(없음)'} ≠ 현재 모드 {current_mode_tag()} "
              f"→ 구형/다른 모드 파일의 미결 잠금을 보호하기 위해 이 파일을 쓰지 않고 봇을 정지합니다.")
        raise StateLoadError(f"상태 파일 모드 누락/불일치: {path} ({saved_mode or 'none'} ≠ {current_mode_tag()})")
    return data


def save_state(last_day_str: str):
    path = state_file_path()
    existing_mode = _file_mode_tag(path)
    if existing_mode and existing_mode != current_mode_tag():
        print(f"[상태저장거부-FAIL CLOSED] {path}는 {existing_mode} 모드 파일입니다 "
              f"→ {current_mode_tag()} 모드에서 덮어쓰지 않습니다(다른 모드의 미결 주문 잠금 보호).")
        raise StateSaveError(f"상태 파일 모드 불일치로 저장 거부: {path} ({existing_mode})")
    data = {
        "last_day": last_day_str,
        "mode_tag": current_mode_tag(),
        "daily_buys": daily_buys,
        "daily_stop_losses": daily_stop_losses,
        "daily_realized_pnl_krw": daily_realized_pnl_krw,
        "pnl_unresolved_block_buys": bool(pnl_unresolved_block_buys),
        "pnl_unresolved_tickers": sorted(pnl_unresolved_tickers),
        "summary_sent_date": summary_sent_date,
        "ignored_tickers": sorted(ignored_tickers),
        "bot_managed_qty": bot_managed_qty,
        "trailing_state": trailing_state,
        "daily_trades": daily_trades,
        "pending_orders": pending_orders,
        "parked_buy_orders": parked_buy_orders,
        "last_order_ts": last_order_ts,
        "stop_loss_cooldown": stop_loss_cooldown,
        "profit_exit_ts": profit_exit_ts,
        "recent_outcomes": recent_outcomes[-10:],
        "recent_outcomes_a": recent_outcomes_a[-10:],
        "recent_outcomes_b": recent_outcomes_b[-10:],
        "btc_cooldown_until": float(btc_cooldown_until or 0.0),
        "dry_run_positions": dry_run_positions,
        "dry_run_cash": dry_run_cash,
    }
    tmp_file = f"{path}.tmp"
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            # 원자적 교체 전에 디스크에 확실히 내려보낸다: 전원·프로세스 중단 시 빈 파일/꼬리 잘림 방지
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_file, path)
    except Exception as e:
        # fail-closed: 저장 실패를 삼키고 계속 주문하면 재시작 시 주문 의도가 사라진다 → 상위로 전파해 정지
        print(f"[상태저장실패-FAIL CLOSED] {e} → 자동매매를 중단합니다(주문 의도/체결 기록 보존 불가)")
        raise StateSaveError(f"상태 파일 저장 실패: {e}") from e


def get_kst_now() -> datetime:
    """KST 기준 현재 시각(지시서 1). 날짜 비교·일일 리셋·장 시간 체크가 모두 이 함수를 쓴다."""
    return datetime.now(KST_TZ)


def now_kst() -> datetime:
    """(하위호환 별칭) KST 기준 현재 시각 — get_kst_now()로 라우팅한다."""
    return get_kst_now()


def today_kst_str() -> str:
    """KST 기준 오늘 날짜 문자열(YYYY-MM-DD) — 일일 리셋·날짜 비교의 단일 기준."""
    return get_kst_now().strftime("%Y-%m-%d")


def today_str_now() -> str:
    """(하위호환) 예전 이름. 이제는 KST 기준으로 계산한다."""
    return today_kst_str()


def floor_to_tick(value: float, tick: float) -> float:
    """호가 단위로 내림(지시서 4-2). 반올림하면 호가에 없는 가격이 된다."""
    try:
        d = Decimal(str(float(value)))
        t = Decimal(str(float(tick)))
        if t <= 0:
            return float(value)
        return float((d / t).to_integral_value(rounding=ROUND_DOWN) * t)
    except Exception as e:
        print(f"[호가정렬경고] floor_to_tick({value!r}, {tick!r}) 실패({type(e).__name__}: {e}) → 원값 사용")
        return float(value)


def upbit_tick_size(price: float) -> float:
    """업비트 원화 마켓 호가 단위."""
    p = float(price or 0)
    if p < 10:
        return 0.01
    if p < 100:
        return 0.1
    if p < 500:
        return 1
    if p < 1_000:
        return 5
    if p < 5_000:
        return 10
    if p < 10_000:
        return 50
    if p < 50_000:
        return 100
    if p < 100_000:
        return 500
    if p < 500_000:
        return 1_000
    if p < 1_000_000:
        return 2_000
    return 5_000


def floor_to_upbit_tick(price: float) -> float:
    """업비트 호가 단위 내림(트레일링 청산가 계산용)."""
    return floor_to_tick(price, upbit_tick_size(price))


# =========================================================================
# 원화(KRW) 마켓 정밀 호가 단위 (2025-07-31 개편 이후 현행 정책)
#   근거: https://docs.upbit.com/kr/docs/krw-market-info (2026-12-02 확인)
#   가격 구간별 호가 단위가 정해져 있고, 그 단위의 배수가 아닌 지정가는
#   invalid_price_bid / invalid_price_ask 로 거절된다.
# =========================================================================
KRW_TICK_TABLE = (
    # (가격 하한, 호가 단위) — 위에서부터 내려쓰는 순서(내림차순)
    (2_000_000.0, Decimal("1000")),
    (1_000_000.0, Decimal("1000")),
    (500_000.0, Decimal("500")),
    (100_000.0, Decimal("100")),
    (50_000.0, Decimal("50")),
    (10_000.0, Decimal("10")),
    (5_000.0, Decimal("5")),
    (1_000.0, Decimal("1")),
    (100.0, Decimal("1")),
    (10.0, Decimal("0.1")),
    (1.0, Decimal("0.01")),
    (0.1, Decimal("0.001")),
    (0.01, Decimal("0.0001")),
    (0.001, Decimal("0.00001")),
    (0.0001, Decimal("0.000001")),
    (0.00001, Decimal("0.0000001")),
)
KRW_TICK_FLOOR = Decimal("0.00000001")   # 0.00001원 미만 구간의 호가 단위


def get_krw_tick_size(price: float) -> float:
    """원화 마켓 호가 단위(원)를 가격 구간으로 정확히 판정한다.

    예) 15원 → 0.1 / 550원 → 1 / 1,055원 → 1 / 1,234,567원 → 1,000
    비정상 값(NaN·inf·0 이하)은 가장 촘촘한 단위(0.00000001원)을 돌려준다(fail-safe: 더 촘촘해도 유효한 호가).
    """
    try:
        p = Decimal(str(float(price)))
    except Exception:
        return float(KRW_TICK_FLOOR)
    if not p.is_finite() or p <= 0:
        return float(KRW_TICK_FLOOR)
    for lower, tick in KRW_TICK_TABLE:
        if p >= Decimal(str(lower)):
            return float(tick)
    return float(KRW_TICK_FLOOR)


def round_krw_price(price: float, up: bool = False) -> float:
    """가격을 원화 호가 단위의 배수로 맞춘다(Decimal 계산으로 부동소수 오차 방지).

    up=False: 가장 가까운 호가 단위로 반올림(지정가 후보·가격 표시용)
    up=True : 호가 단위로 올림(매수 상한가·손절 라인 보수적 계산용)
    지정가로 그대로 보내도 invalid_price_* 오류가 나지 않는 값이 된다.
    0·NaN·inf는 0.0(주문 불가)을 돌려준다.
    """
    try:
        p = Decimal(str(float(price)))
    except Exception:
        return 0.0
    if not p.is_finite() or p <= 0:
        return 0.0
    tick = Decimal(str(get_krw_tick_size(float(p))))
    if tick <= 0:
        return float(p)
    steps = p / tick
    steps = steps.to_integral_value(rounding=ROUND_CEILING if up else ROUND_HALF_UP)
    try:
        return float(steps * tick)
    except Exception:
        return 0.0


# =========================================================================
# 미체결(pending) 추적
# =========================================================================
def normalize_order_side(side) -> str:
    """주문 방향을 'buy'/'sell'/''(분류 불가)로 정규화한다(부이 #324).

    pending·parked 기록에 'bid'/'ask'가 섞여 있어도 매수/매도를 헷갈리지 않게 한다.
    """
    s = str(side or "").strip().lower()
    if s in ("buy", "bid"):
        return "buy"
    if s in ("sell", "ask"):
        return "sell"
    return ""


def has_active_pending_order(ticker: str, side: str = None) -> bool:
    """실제 미체결/잠금 주문 존재 여부 (side='sell' 지정 시 매도 잠금만 확인해 매수 미체결이 손절을 막지 않도록 함)."""
    info = pending_orders.get(ticker)
    if not info:
        return False
    if side and normalize_order_side(info.get("side")) != normalize_order_side(side):
        return False
    if float(info.get("remaining_qty", 0) or 0) > 0:
        return True
    if str(info.get("status") or "") in LOCKED_STATUSES:
        return True
    return False


def prune_stale_trailing_state(managed_positions: dict) -> None:
    """보유에서 빠지고 미체결 주문도 없는 코인의 trailing_state를 정리한다.

    매수 미체결(pending_orders)과 매도 때문에 보존한 매수 추적(parked_buy_orders)은
    **아직 체결 전**이므로 상태를 지우면 안 된다. 여기서 지우면 진입 시 고정한
    tp1_pct·track·entry_krw·entered_at이 사라져 ATR 기반 1차 익절·트랙 통계가 무너진다
    (2026-12-02 제미나이 진단).
    """
    for t in list(trailing_state.keys()):
        if t in BALANCE_PARSE_ERROR_TICKERS:
            continue   # 잔고 파싱 실패 = 상태 보존
        if t in pending_orders or t in parked_buy_orders:
            continue   # 매수 미체결 대기 = 체결 전 → 보존
        if t not in managed_positions and t not in bot_managed_qty:
            del trailing_state[t]


def prune_missing_bot_managed_qty(positions: dict) -> None:
    """계좌에 없고 미체결 주문도 없는 코인의 bot_managed_qty를 정리한다(파싱 실패 코인은 보존)."""
    for t in list(bot_managed_qty.keys()):
        if t in BALANCE_PARSE_ERROR_TICKERS:
            continue   # 잔고 파싱 실패 = 봇 관리 수량 보존
        if t not in positions and not is_order_pending(t) and balance_zero_confirmed(t):
            del bot_managed_qty[t]


def is_order_pending(ticker: str) -> bool:
    if has_active_pending_order(ticker):
        return True
    return is_order_cooldown(ticker)


def is_order_cooldown(ticker: str) -> bool:
    """방금 주문을 낸 직후의 중복 주문 방지 대기 시간(180초) 안인지."""
    ts = float(last_order_ts.get(ticker, 0) or 0)
    return bool(ts and (time.time() - ts) < ORDER_COOLDOWN_SEC)


def pending_stop_loss_reserve() -> int:
    """손절 매도가 아직 '전송 중/미체결/불확실'인 건수를 새어 돌려준다(지시서 2-1).

    손절 주문을 보낸 직후·체결 대사 전에 같은 틱에서 신규 매수가 나가면 손절 2회 한도를 피해가는
    레이스 컨디션이 생긴다. 그 구간에서는 미집계 손절 주문을 모두 합산해 잠정 차단하고,
    체결로 확정되면 daily_stop_losses가 실제로 오르면서 잠정치가 자연스럽게 해제된다.
    (기존에는 최대 1건만 세어 동시에 2건이 떠 있으면 한도보다 적게 보였다)
    """
    reserve = 0
    for _t, o in pending_orders.items():
        if not isinstance(o, dict):
            continue
        if o.get("side") not in ("sell", "ask"):   # 내부 표기는 sell, 일부 경로는 ask
            continue
        if not o.get("is_stop_loss"):
            continue
        if o.get("stop_loss_counted"):
            continue   # 이미 확정 집계된 주문은 이중으로 세지 않는다
        status = str(o.get("status") or "")
        remaining = float(o.get("remaining_qty", 0) or 0)
        if remaining > 0 or status in LOCKED_STATUSES or status in ("open", "wait"):
            reserve += 1
    return reserve


def get_effective_daily_stop_losses() -> int:
    """실효 일일 손절 횟수 = 확정 집계 + 전송 중/미체결 손절 주문 건수(복수 합산).

    scan_and_buy()는 이 값을 한도(MAX_DAILY_STOP_LOSSES)와 비교한다(지시서 2-1).
    """
    return int(daily_stop_losses) + pending_stop_loss_reserve()


def risk_budget_cap(seed: int = None, risk_pct: float = None) -> int:
    """리스크 기반 매수 금액 상한: 시드×허용손실% ÷ 총위험률%.

    100만 × 0.35% = 3,500원 ÷ 2.8%(손절 2.5 + 수수료 0.1 + 슬리피지 0.2) ≒ 125,000원.
    실제 진입은 min(BUDGET_PER_COIN, 이 값)이며, 여기에 변동성·트랙·적응 배수가 다시 붙는다.
    """
    s_ = float(UPBIT_SEED_KRW if seed is None else seed)
    r = float(RISK_PER_TRADE_PCT if risk_pct is None else risk_pct)
    loss_pct = float(TOTAL_RISK_PCT)
    if loss_pct <= 0:
        return int(BUDGET_PER_COIN)
    return int(round(s_ * (r / 100.0) / (loss_pct / 100.0)))


def seed_krw() -> float:
    """현재 설정된 운용 시드(원)."""
    try:
        return float(UPBIT_SEED_KRW)
    except Exception:
        return 1_000_000.0


def risk_budget_cap_for_r(r_pct, seed: int = None, risk_pct: float = None) -> int:
    """ATR 손절폭(r_pct)에 맞춘 리스크 기반 매수 금액 상한(2026-12-02).

    고정 2.8%(손절 2.5% 가정)만 쓰면 ATR 손절폭이 넓은 코인은 실제 손실이 허용 한도를 넘고,
    좁은 코인은 한도를 다 못 쓴다. 그래서 진입 전 코인의 1시간봉 ATR 손절폭을 먼저 구해
    '실질 손실률 = r_pct + 왕복 비용 0.30%'로 1회 허용 손실(시드 × RISK_PER_TRADE_PCT%)을 나눈다.

    예) 시드 100만원 · 거래당 0.35%(3,500원) 기준
        r_pct 1.20% → 3,500 / 1.50% ≒ 233,333원 → 코인당 상한(BUDGET_PER_COIN 200,000원)이 적용
        r_pct 2.50% → 3,500 / 2.80% = 125,000원(종전과 동일)
        r_pct 5.00% → 3,500 / 5.30% ≒ 66,038원
    ATR을 못 구해 폴백(r_pct=2.5%)이면 risk_budget_cap()과 같은 값이 되어 기존 동작이 유지된다.
    """
    try:
        r = float(r_pct)
    except (TypeError, ValueError):
        return risk_budget_cap(seed, risk_pct)
    if not is_finite_number(r) or r <= 0:
        return risk_budget_cap(seed, risk_pct)
    s_ = float(UPBIT_SEED_KRW if seed is None else seed)
    allow = float(RISK_PER_TRADE_PCT if risk_pct is None else risk_pct)
    loss_pct = r + float(R_COST_PCT)
    if not is_finite_number(loss_pct) or loss_pct <= 0:
        return risk_budget_cap(seed, risk_pct)
    return int(round(s_ * (allow / 100.0) / (loss_pct / 100.0)))


def position_risk_with_r(amount_krw, r_pct) -> float:
    """포지션 금액의 예상 최대손실(원) = 금액 × (ATR 손절폭 r_pct + 왕복 비용 0.30%).

    ATR 손절폭을 아는 신규 진입은 고정 TOTAL_RISK_PCT(2.8%) 대신 실제 손절폭으로 위험을 잰다.
    r_pct를 모르면 position_risk_krw()로 폴백한다.
    """
    try:
        amt = float(amount_krw)
    except (TypeError, ValueError):
        return 0.0
    if not is_finite_number(amt) or amt <= 0:
        return 0.0
    try:
        r = float(r_pct)
    except (TypeError, ValueError):
        return position_risk_krw(amt)
    if not is_finite_number(r) or r <= 0:
        return position_risk_krw(amt)
    return amt * (r + float(R_COST_PCT)) / 100.0


def risk_entry_floor_krw() -> int:
    """신규 진입을 시도할 수 있는 최소 예수금 = min(코인당 한도, 리스크 상한)."""
    return int(min(float(BUDGET_PER_COIN), float(risk_budget_cap())))


def position_risk_krw(amount_krw) -> float:
    """포지션 금액의 예상 최대손실(원) = 금액 × 총위험률(2.8%)."""
    try:
        amt = float(amount_krw)
    except Exception:
        return 0.0
    if not is_finite_number(amt) or amt <= 0:
        return 0.0
    return amt * float(TOTAL_RISK_PCT) / 100.0


def concurrent_risk_cap_krw(seed: float = None) -> float:
    """동시위험 상한(원) = 시드 × 0.875% (100만원 → 8,750원)."""
    s_ = seed_krw() if seed is None else float(seed)
    return s_ * CONCURRENT_RISK_PCT / 100.0


def open_risk_snapshot(managed_positions: dict) -> dict:
    """보유+미체결 매수 포지션의 금액·예상손실 합계(동시위험 B안 판정용).

    금액은 진입 시 고정한 entry_krw → 평단×수량 → (모르면) 진입 하한 순으로 보수적으로 잡는다.
    매도 pending은 위험을 새로 늘리지 않으므로 세지 않는다.
    """
    managed_positions = dict(managed_positions or {})

    def _amount_of(ticker: str, qty=None) -> float:
        st = trailing_state.get(ticker) if isinstance(trailing_state.get(ticker), dict) else {}
        try:
            entry_krw = float(st.get("entry_krw") or 0)
        except Exception:
            entry_krw = 0.0
        if entry_krw > 0:
            return entry_krw
        pos = managed_positions.get(ticker) if isinstance(managed_positions.get(ticker), dict) else {}
        try:
            amount = float(pos.get("qty", 0) or 0) * float(pos.get("avg_price", 0) or 0)
        except Exception:
            amount = 0.0
        if amount > 0:
            return amount
        try:
            return float(qty or 0) * float(pos.get("avg_price", 0) or 0)
        except Exception:
            return 0.0

    amounts = {}
    r_pcts = {}
    for t, q in dict(bot_managed_qty).items():
        if t in dust_tickers:
            continue
        try:
            qty = float(q or 0)
        except Exception:
            qty = 0.0
        if qty <= 0:
            continue
        amount = _amount_of(t, qty)
        amounts[t] = amount if amount > 0 else float(risk_entry_floor_krw())
        st = trailing_state.get(t) if isinstance(trailing_state.get(t), dict) else {}
        if st.get("r_pct") is not None:
            r_pcts[t] = st.get("r_pct")
    for t, p in managed_positions.items():
        if t in amounts or t in dust_tickers or not isinstance(p, dict):
            continue
        amount = _amount_of(t)
        if amount > 0:
            amounts[t] = amount
            st = trailing_state.get(t) if isinstance(trailing_state.get(t), dict) else {}
            if st.get("r_pct") is not None:
                r_pcts[t] = st.get("r_pct")
    for store in (pending_orders, parked_buy_orders):
        for t, o in dict(store).items():
            if t in amounts or not isinstance(o, dict):
                continue
            # 키링 #336-1·부이 #337-2: side를 정규화해 bid·대문자 매수도 위험 합계에 포함한다.
            if normalize_order_side(o.get("side")) != "buy":
                continue
            remaining = 0.0
            try:
                remaining = float(o.get("remaining_qty", 0) or 0)
            except Exception:
                remaining = 0.0
            if remaining <= 0 and str(o.get("status") or "") not in LOCKED_STATUSES:
                continue
            try:
                entry_krw = float(o.get("entry_krw") or 0)
            except Exception:
                entry_krw = 0.0
            if entry_krw <= 0:
                try:
                    entry_krw = float(o.get("price_ref", 0) or 0) * remaining
                except Exception:
                    entry_krw = 0.0
            if entry_krw <= 0:
                entry_krw = float(risk_entry_floor_krw())
            amounts[t] = entry_krw
            if o.get("r_pct") is not None:
                r_pcts[t] = o.get("r_pct")
    total_risk = sum(position_risk_with_r(a, r_pcts.get(t)) for t, a in amounts.items())
    return {"count": len(amounts), "amount_krw": float(sum(amounts.values())),
            "risk_krw": float(total_risk), "cap_krw": float(concurrent_risk_cap_krw())}


def sync_manual_liquidations(positions: dict) -> int:
    """사용자가 거래소 앱에서 직접 매도한 코인을 내부 포지션에서도 정리·동기화한다(지시서 2-2 확장).

    - 잔고 0 확인(또는 보유 목록에 없음) + 미체결/불확실 주문 없음
      → 재매도 주문 없이 bot_managed_qty·trailing_state 정리 `[수동청산동기화]`
    - 잔고가 봇 관리 수량보다 줄었음(부분 수동 매도) → bot_managed_qty를 실제 잔고로 동기화
      `[수동부분청산동기화]`. 단 평가금액이 먼지 기준(DUST_MIN_KRW) 미만이면 잔량 추적 가치가 없어 포지션 정리.
    - 봇 주문(전송 중·미체결·쿨다운)이 살아 있으면 우리 체결과 구분할 수 없어 판단을 미룬다.
    """
    cleared = 0
    for ticker in list(bot_managed_qty.keys()):
        if ticker in BALANCE_PARSE_ERROR_TICKERS:
            # 잔고 파싱에 실패한 코인은 '잔고 0'이 아니라 '모름' → 포지션·트레일링 상태를 지우지 않는다(부이 #267)
            print(f"[수동청산보류] {ticker} 잔고 파싱 실패로 실제 잔고를 알 수 없음 "
                  f"→ 포지션 정리 없이 기존 상태 보존(수동 확인 필요)")
            continue
        pos = positions.get(ticker) or {}
        try:
            exch_qty = float(pos.get("qty", 0) or 0)
        except Exception:
            exch_qty = 0.0
        if is_order_pending(ticker) or has_active_pending_order(ticker):
            continue   # 봇 주문이 살아 있으면(전송 중·미체결·쿨다운) 판단을 미룬다
        managed = float(bot_managed_qty.get(ticker, 0) or 0)
        if exch_qty > 0:
            # 부분 수동 청산: 거래소 실제 잔고 < 봇 관리 수량 (미체결 매도 없음이 위에서 확인됨)
            if not (managed > 0 and exch_qty < managed - max(1e-9, managed * 1e-6)):
                continue
            dust = pos.get("dust")
            if dust is None and "eval_krw" in pos:
                try:
                    dust = float(pos.get("eval_krw", 0) or 0) < DUST_MIN_KRW
                except Exception:
                    dust = False
            if dust:
                bot_managed_qty.pop(ticker, None)
                trailing_state.pop(ticker, None)
                print(f"[수동부분청산동기화] {ticker} 거래소 잔고 {exch_qty:.8f} < 봇관리 {managed:.8f} "
                      f"+ 먼지 기준 {DUST_MIN_KRW:,}원 미만 → 포지션 정리(재매도 없음)")
                daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [수동부분청산동기화] {ticker} "
                                    f"잔고 {exch_qty:.8f}(먼지) → 포지션 정리")
                cleared += 1
                continue
            bot_managed_qty[ticker] = exch_qty
            print(f"[수동부분청산동기화] {ticker} 거래소 잔고 {exch_qty:.8f} < 봇관리 {managed:.8f} "
                  f"(미체결 없음) → 봇 관리 수량을 실제 잔고로 동기화(수동 부분매도 반영)")
            daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [수동부분청산동기화] {ticker} "
                                f"봇관리 {managed:.8f} → {exch_qty:.8f}")
            cleared += 1
            continue
        if managed <= 1e-9:
            continue
        if not balance_zero_confirmed(ticker):
            # 부이 #310: 응답에서 코인이 통째로 빠진 것을 '수동 전량매도'로 단정하지 않는다.
            print(f"[수동청산보류] {ticker} 잔고 응답에서 누락(연속 {int(BALANCE_MISSING_STREAK.get(ticker, 0))}"
                  f"/{BALANCE_ZERO_CONFIRM}회) → 수동청산으로 단정하지 않고 포지션·트레일링 상태 보존")
            continue
        had_qty = float(bot_managed_qty.pop(ticker, 0) or 0)
        had_state = trailing_state.pop(ticker, None) is not None
        if had_qty <= 0 and not had_state:
            continue
        print(f"[수동청산동기화] {ticker} 거래소 잔고 0 확인(미체결 없음) → 재매도 없이 내부 포지션 정리 "
              f"(봇관리 {had_qty:.8f}주·트레일링 {'해제' if had_state else '없음'})")
        daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [수동청산동기화] {ticker} 잔고 0 "
                            f"→ 내부 포지션 정리 {had_qty:.8f}주")
        cleared += 1
    return cleared


def count_open_positions(managed_positions: dict) -> int:
    """현재 보유 코인 + 미체결 매수 예약 = 한도 계산에 쓰는 실제 점유 칸

    지시서 2-2: 평가금액 DUST_MIN_KRW 미만 먼지 잔고는 한도 칸을 차지하지 않는다.
    부이 #310: 매도 때문에 보존 목록으로 옮긴 매수 추적도 칸을 점유한 것으로 본다.
    """
    tickers = {t for t in managed_positions.keys() if t not in dust_tickers}
    tickers |= {t for t, q in bot_managed_qty.items() if float(q) > 0 and t not in dust_tickers}
    tickers |= set(parked_buy_orders.keys())
    tickers |= {
        t for t, o in pending_orders.items()
        if normalize_order_side(o.get("side")) == "buy" and (
            float(o.get("remaining_qty", 0) or 0) > 0
            or str(o.get("status") or "") in LOCKED_STATUSES
        )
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
        status = str(info.get("status") or ORDER_STATUS_ACCEPTED)
        # 단 submitting/uncertain은 '접수 여부 미확인' 잠금이므로 오래되어도 절대 버리지 않는다.
        if status not in LOCKED_STATUSES and now - float(info.get("ts", 0) or 0) > PENDING_STALE_SEC * 4:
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
            "status": status,
            "intent_id": str(info.get("intent_id", "") or ""),
            "error": info.get("error", ""),
            # 손절 집계 상태(구버전 상태 파일은 reason·identifier로 손절 여부를 추론)
            "is_stop_loss": bool(info.get("is_stop_loss", False)) or is_stop_loss_reason(info.get("reason", ""))
                            or identifier_marks_stop_loss(info.get("intent_id", "")),
            "stop_loss_counted": bool(info.get("stop_loss_counted", False)),
            "history_checked_ts": float(info.get("history_checked_ts", 0) or 0),
            "manual_reconcile_warned": bool(info.get("manual_reconcile_warned", False)),
            # 지연 체결 일관 갱신용 플래그(1차 익절 절반 매도 / 매수 1회 집계)
            "is_half_tp": bool(info.get("is_half_tp", False)),
            "daily_buy_counted": bool(info.get("daily_buy_counted", False)),
            "entry_krw": float(info.get("entry_krw", 0) or 0),
        }
        restored += 1
        if status in LOCKED_STATUSES:
            print(f"[재시작] {ticker} {info.get('side', 'buy')} 주문이 status={status}로 남아 있습니다 "
                  f"→ 재주문 금지·한도 슬롯 유지(거래소 대사로 접수 여부 확인 필요)")
    if restored:
        print(f"[재시작] 저장된 미체결 주문 {restored}건을 보유 한도 계산에 반영합니다.")


def _normalize_order_rows(res):
    """주문 응답(dict 1건 / list / 없음)을 list[dict]로 정규화. 오류·해석 불가면 None."""
    if isinstance(res, dict):
        if "error" in res:
            return None
        return [res] if res.get("uuid") else []
    if isinstance(res, list):
        return [r for r in res if isinstance(r, dict)]
    return None


_CLIENT_OPEN_ORDER_WARNED = False   # 클라이언트 목록 조회 실패 경고는 프로세스당 1회만(로그 스팸 방지)


def _client_open_orders():
    """클라이언트에서 계좌 전체 미체결 목록을 받아본다(지원하는 클라이언트만).

    pyupbit 0.2.x의 `Upbit.get_order()`는 `ticker_or_uuid`(시장 또는 주문번호)가 필수라
    `state`만 넘기면 매 순회 `TypeError: Upbit.get_order() missing 1 required positional
    argument: 'ticker_or_uuid'`로 실패했다(2026-12-02 VM 로그). 전체 미체결 목록을 한 번에
    돌려주는 메서드(`get_orders`)가 있을 때만 쓰고, 없으면 None을 돌려 서명 조회로 넘긴다.
    """
    global _CLIENT_OPEN_ORDER_WARNED
    fn = getattr(upbit, "get_orders", None)
    if not callable(fn):
        return None
    try:
        return _normalize_order_rows(fn(state="wait"))
    except Exception as e:
        if not _CLIENT_OPEN_ORDER_WARNED:
            _CLIENT_OPEN_ORDER_WARNED = True
            print(f"[미체결조회] 클라이언트 목록 조회 실패({type(e).__name__}: {e}) → 서명 조회 사용(이후 경고 생략)")
        return None


def fetch_open_orders():
    """계좌의 미체결 주문 목록(가능하면). 조회 불가면 None

    경로: ① 클라이언트가 전체 미체결 목록 조회를 지원하면 그 결과(모의·구버전 클라이언트)
          ② 서명 GET `/v1/orders/open` — 운영 표준 경로(한 번의 호출로 전 시장 미체결).
    단일 주문 조회(주문번호·identifier)는 `query_upbit_order`/`query_order_by_intent`가 맡는다.
    """
    if not account_access_allowed() or not upbit:
        print("[DRY_RUN] 계좌 미체결 주문 조회 생략")
        return None
    rows = _client_open_orders()
    if rows is None:
        try:
            rows = _normalize_order_rows(upbit_api_call("get", "/v1/orders/open", {"state": "wait"}))
        except Exception as e:
            print(f"[미체결조회오류] 업비트 미체결 주문 조회 실패(무시하고 저장된 기록으로 진행): {e}")
            return None
        if rows is None:
            print("[미체결조회오류] 업비트 미체결 주문 응답을 해석할 수 없음(무시하고 저장된 기록으로 진행)")
            return None
    return rows


def sync_open_orders_from_account() -> int:
    """재시작 직후 계좌 미체결 주문을 pending_orders에 반영 (한도 초과 방지)

    거래소에서 복원한 주문이라도 봇이 낸 매도 주문(identifier의 `-SL-` 등 손절 표식)과 기존 상태
    파일의 메타데이터(is_stop_loss·intent_id·reason·before_qty)는 그대로 보존한다. 복원된 손절
    주문이 손절 집계·한도 계산·매도 전 대사에서 빠지지 않게 하기 위함이다(큐 지적 2).
    """
    rows = fetch_open_orders()
    if rows is None:
        return 0
    added = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("market", "") or "").strip()
        if not ticker:
            continue
        identifier = str(row.get("identifier", "") or "").strip()
        if not identifier.startswith("SUB-"):
            continue
        side = str(row.get("side", "") or "").strip().lower()
        if side not in ("bid", "ask"):
            continue
        side = "buy" if side == "bid" else "sell"
        existing = pending_orders.get(ticker)
        if isinstance(existing, dict) and str(existing.get("side") or side) != side:
            print(f"[미체결동기화] {ticker} 기존 {existing.get('side')} 추적을 {side} 미체결로 덮어쓰지 않음")
            continue
        try:
            remain = float(row.get("remaining_volume") or 0)
            ord_qty = float(row.get("volume") or 0)
            filled = float(row.get("executed_volume") or 0)
        except Exception as e:
            print(f"[미체결동기화경고] {ticker} 수량 해석 실패({type(e).__name__}: {e}) → 이 주문은 한도 계산에서 건너뜀"
                  f"(주문번호 {str(row.get('uuid') or '?')[:8]})")
            continue
        if remain <= 0:
            remain = max(0.0, ord_qty - filled)
        if remain <= 0:
            continue
        prev = existing if isinstance(existing, dict) else {}
        reason = str(prev.get("reason") or "계좌 미체결 동기화")
        is_stop_loss = bool(prev.get("is_stop_loss")) or identifier_marks_stop_loss(identifier)
        if side == "sell" and not is_stop_loss and is_stop_loss_reason(reason):
            is_stop_loss = True
        pending_orders[ticker] = {
            "side": side,
            "qty": ord_qty or remain,
            "remaining_qty": remain,
            "filled_qty": filled,
            "ts": float(prev.get("ts") or time.time()),
            "order_no": str(row.get("uuid", "") or "") or str(prev.get("order_no") or ""),
            "price_ref": float(prev.get("price_ref") or 0),
            "avg_price": float(prev.get("avg_price") or 0),
            "before_qty": prev.get("before_qty"),
            "reason": reason,
            "status": ORDER_STATUS_ACCEPTED,
            "intent_id": str(prev.get("intent_id") or identifier),
            "is_stop_loss": is_stop_loss,
            "stop_loss_counted": bool(prev.get("stop_loss_counted", False)),
        }
        added += 1
        extra = " · 손절표식 보존" if is_stop_loss else ""
        print(f"[미체결동기화] {ticker} {side} {remain:.8f} 미체결 주문 → 보유 한도 계산에 반영{extra}")
    return added


def exchange_holding_qty(ticker: str):
    """거래소 잔고의 해당 코인 총수량(balance+locked). 조회 불가면 None(0과 구분).

    주문 전 잔고(before_qty)와 비교하려면 미체결 매도로 잠긴 수량(locked)까지 더해야 한다.
    """
    if not account_access_allowed() or not upbit:
        return None
    cur = str(ticker).split("-", 1)[-1]
    try:
        rows = pyupbit_account_call(f"잔고대조 {ticker}", upbit.get_balances)
    except Exception as e:
        print(f"[잔고대조오류] {ticker}: {type(e).__name__}: {e}")
        return None
    if not isinstance(rows, list):
        return None
    for b in rows:
        if not isinstance(b, dict) or str(b.get("currency") or "").strip() != cur:
            continue
        bal = _parse_balance_qty(b.get("balance"))
        lck = _parse_balance_qty(b.get("locked"))
        if bal is None or lck is None:
            # 필드 누락·비숫자·NaN·Inf·음수 = 잔고를 알 수 없다(0과 구분). 셋톡 큐 #373.
            print(f"[잔고대조오류] {ticker} 잔고 행 필드 누락·비정상"
                  f"(balance={b.get('balance')!r}, locked={b.get('locked')!r}) → 잔고 비교 불가")
            return None
        total = bal + lck
        return total if is_finite_number(total) else None
    return 0.0


def balance_qty_delta(ticker: str, before_qty):
    """주문 전 잔고(before_qty) 대비 현재 거래소 총잔고 변화량. 기준·조회 불가면 None."""
    if before_qty is None:
        return None
    now_q = exchange_holding_qty(ticker)
    if now_q is None:
        return None
    try:
        delta = now_q - float(before_qty)
    except Exception:
        return None
    return delta if is_finite_number(delta) else None


def reconcile_closed_order_with_balance(ticker: str, info: dict) -> tuple:
    """주문 상세·체결내역 조회가 불가할 때 '잔고 변화'로 체결 여부를 확정한다.

    반환: (확정 여부, 이번에 새로 반영한 체결량). 확정 여부가 False면 호출부는 추적을 지우지 않는다.
    이미 반영한 체결량(info["filled_qty"])을 빼고 '새로 확인된 체결'만 반영해 재시작·부분체결에서도
    중복 집계하지 않는다(큐 지적 1: 체결량 확인 전에는 pending 삭제 금지).

    fail-closed(키링 #242): 잔고 변화가 주문 방향과 반대(new_fill < 0)면 그 변화를 내 주문의
    체결로 볼 수 없다(수동 거래·다른 주문 혼입 등). 이때는 종료를 확정하지 않고 (False, 0)을
    돌려 pending을 잠금·수동 대사로 남기고 매도도 보류시킨다.
    """
    if not isinstance(info, dict):
        return False, 0.0
    delta = balance_qty_delta(ticker, info.get("before_qty"))
    if delta is None:
        return False, 0.0
    side = str(info.get("side") or "buy")
    filled_total = delta if side == "buy" else -delta
    try:
        already = float(info.get("filled_qty", 0) or 0)
    except Exception:
        already = 0.0
    new_fill = filled_total - already
    if not is_finite_number(new_fill):
        return False, 0.0
    if new_fill <= 1e-12:
        if new_fill < -1e-9:
            # 잔고가 기대와 반대 방향으로 움직임(수동 매매 충돌·다른 주문 혼입 등) → 체결 확정 불가.
            # 여기서 (True, 0)을 돌려주면 호출부가 주문 종료로 보고 pending을 지우고 매도까지 진행한다(키링 #242).
            # fail-closed: pending 유지 + 호출부 매도 보류 + 재대사(오래되면 uncertain 승격·수동 대사)
            print(f"[잔고대사-방향불일치] {ticker} {side} 잔고 기준 체결 {filled_total:.8f} < 이미 반영 {already:.8f} "
                  f"→ 종료 확정 금지(fail-closed: pending 유지·매도 보류·수동 대사 필요)")
            return False, 0.0
        # 잔고 변화 0 = 취소·미체결 종료일 수도 있지만, 주문 ID별 체결/취소 증거 없이는 단정할 수 없다
        # (부이 #267). (True, 0)을 돌려주면 호출부가 pending을 지우고 매도까지 진행한다.
        print(f"[잔고대사-종료미확정] {ticker} {side} 잔고 변화 0 — 주문 체결/취소 확정 증거 없이 "
              f"종료를 확정하지 않음(fail-closed: pending 유지·uncertain/수동 대사 경로)")
        return False, 0.0
    fill_px = float(info.get("price_ref", 0) or 0)
    # 주문 남은 수량 상한(큐 #247): 잔고 변화가 주문 수량을 넘는 초과분은 이 주문 체결로 귀속하지 않는다.
    # 단 주문 수량 상한을 모르면(부이 #267) 체결 귀속 자체가 불가하므로 fail-closed로 보류한다.
    new_fill, _excess = cap_balance_fill(ticker, info, side, new_fill)
    if new_fill is False:
        print(f"[잔고대사-보류] {ticker} {side} 주문 수량 상한 미상 → 체결 확정 보류(pending 유지)")
        return False, 0.0
    applied = record_fill(ticker, side, new_fill, fill_px,
                          avg_price=float(info.get("avg_price", 0) or 0), source="잔고대사",
                          reason=str(info.get("reason") or "")) if new_fill > 0 else 0.0
    if applied > 0:
        info["filled_qty"] = already + applied
        count_stop_loss_once(info, ticker, applied)
        if side == "buy":
            count_daily_buy_once(info, ticker, f"잔고대사 체결 {applied:.8f}")
        elif info.get("is_half_tp"):
            mark_half_sold(ticker, info)
        if side == "sell":
            # 주문조회가 안 돼 잔고 대사로 체결을 확정한 익절 청산도 30분 재진입 잠금 대상(부이 #361-2·#426)
            note_profit_exit_fill_once(ticker, info)
            # 손실 시간청산이 지연 체결로 확정되면 24시간 재진입 금지(2026-12-02)
            note_time_exit_loss_fill_once(ticker, info)
        print(f"[잔고대사] {ticker} {side} 주문조회 불가 → 잔고 변화로 체결 {applied:.8f} 확인·반영")
    return True, applied


def query_upbit_order(order_no: str, side: str, ordered_qty: float, est_price: float = 0.0):
    """주문조회로 실제 체결수량·체결가·남은 수량 확인. 확인 불가면 None"""
    if not account_access_allowed() or not upbit:
        return None
    if not order_no:
        # 주문번호가 없으면 엉뚱한 주문을 조회할 수 있다 → 잔고 대조로 넘긴다
        return None
    try:
        o = pyupbit_account_call(f"주문조회 {order_no}", upbit.get_order, order_no)
    except Exception as e:
        print(f"[체결조회오류] {order_no}: {type(e).__name__}: {e} → 서명 REST 단건 조회로 재확인")
        o = None
    if o is None:
        # pyupbit 조회가 예외(429·파싱 실패로 자주 발생)로 막혔을 때 서명 GET /v1/order?uuid= 로 한 번 더 확인한다(읽기 전용).
        # pyupbit이 정상적으로 빈 dict를 돌려준 경우('해당 주문 없음')는 종전처럼 None으로 둔다.
        if API_CALL_TRANSPORT is not None or (ACCESS_KEY and SECRET_KEY):
            try:
                row = upbit_api_call("get", "/v1/order", {"uuid": order_no})
            except Exception as e:
                print(f"[체결조회오류] {order_no} 서명 조회 실패: {type(e).__name__}: {e}")
                row = None
            if isinstance(row, dict) and str(row.get("uuid") or ""):
                o = row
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
    if state == "cancel":
        # 취소가 '완료'된 주문은 더 체결되지 않는다 → 남은 수량은 0으로 정리
        return {"filled_qty": filled, "fill_price": fill_price, "remaining_qty": 0.0,
                "state": state, "source": "주문조회(취소완료)"}
    if state == "cancel_wait":
        # cancel_wait은 '취소 요청이 접수된 진행중' 상태 — 아직 체결/취소가 확정되지 않았다.
        # 잔량 0으로 보면 취소 완료 전에 매도로 넘어가므로, 잔량은 실제 값을 유지한다(큐 지적 1).
        cancel_remain = remain if (is_finite_number(remain) and remain > 0) else max(0.0, ordered_qty - filled)
        return {"filled_qty": filled, "fill_price": fill_price, "remaining_qty": cancel_remain,
                "state": state, "cancel_pending": True, "source": "주문조회(취소진행중)"}
    return {"filled_qty": filled, "fill_price": fill_price, "remaining_qty": remain,
            "state": state, "source": "주문조회"}


# =========================================================================
# 손절 집계(주문 1건당 1회) / 불확실 주문 대사 도우미
# =========================================================================
def is_stop_loss_reason(reason: str) -> bool:
    """주문 사유로 손절 여부를 판단(사유 문자열에 '손절' 포함 여부)"""
    return "손절" in str(reason or "")


# identifier에 손절 표식을 남기는 토큰(봇이 낸 매도 미체결을 거래소 복원에서도 손절로 알아본다)
STOP_LOSS_IDENTIFIER_TOKENS = ("stop_loss", "stoploss", "stop-loss", "-sl-", "_sl_", "손절")


def identifier_marks_stop_loss(identifier: str) -> bool:
    """주문 identifier가 손절 주문 표식(make_intent_id의 'SL' 태그 등)을 담고 있는지 판단."""
    txt = str(identifier or "").lower()
    return any(tok in txt for tok in STOP_LOSS_IDENTIFIER_TOKENS)


TRACK_A = "A"   # 주도눌림(1시간 상승추세 + 15분 눌림 반등) — 100% 비중
TRACK_B = "B"   # 하락반등(RSI 35 이하 상승 전환) — 50% 비중
TRACK_LABELS = {TRACK_A: "주도눌림", TRACK_B: "하락반등"}


def normalize_track(track) -> str:
    """'A'/'B'만 트랙으로 인정(그 외는 빈 문자열 = 모름)."""
    t = str(track or "").strip().upper()
    return t if t in (TRACK_A, TRACK_B) else ""


def track_of_ticker(ticker: str, track=None) -> str:
    """포지션의 트랙(A/B). 명시값 → trailing_state[ticker]['track'] 순으로 찾고 모르면 ''."""
    t = normalize_track(track)
    if t:
        return t
    st = trailing_state.get(ticker)
    if isinstance(st, dict):
        return normalize_track(st.get("track"))
    return ""


def _track_outcomes(track: str) -> list:
    """트랙별 승패 리스트(모르는 트랙이면 전체 리스트 = 하위호환)."""
    t = normalize_track(track)
    if t == TRACK_A:
        return recent_outcomes_a
    if t == TRACK_B:
        return recent_outcomes_b
    return recent_outcomes


def _restore_outcome_list(saved) -> list:
    """저장된 승패 목록을 +1/-1 정수 리스트로 복원(최근 10건)."""
    out = []
    for x in list(saved or [])[-10:]:
        try:
            out.append(1 if int(x) > 0 else -1)
        except Exception:
            continue
    return out


def record_learning_outcome(ticker: str, outcome: int, reason: str = "", track=None) -> None:
    """최근 매매 승패(+1/-1)를 트랙별·전체에 누적하고 학습 로그(logs/upbit_learning_log.jsonl)에 기록한다."""
    val = 1 if outcome > 0 else -1
    resolved = track_of_ticker(ticker, track)
    recent_outcomes.append(val)
    if len(recent_outcomes) > 10:
        del recent_outcomes[:-10]
    if resolved in (TRACK_A, TRACK_B):
        seq = _track_outcomes(resolved)
        seq.append(val)
        if len(seq) > 10:
            del seq[:-10]
    try:
        log_dir = LOG_DIR
        log_dir.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": now_kst().strftime("%Y-%m-%d %H:%M:%S"),
            "ticker": ticker,
            "track": resolved or "?",
            "outcome": val,
            "reason": reason,
            "recent_outcomes": recent_outcomes[-10:],
            "recent_outcomes_a": recent_outcomes_a[-10:],
            "recent_outcomes_b": recent_outcomes_b[-10:],
        }
        rotate_log_if_needed(log_dir / "upbit_learning_log.jsonl")
        with open(log_dir / "upbit_learning_log.jsonl", "a", encoding="utf-8") as lf:
            lf.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[학습로그경고] {ticker} 학습 기록 저장 실패({type(e).__name__}: {e}) — 매매 판단에는 영향 없음")


def get_adaptive_scale(track: str = None) -> tuple[float, str]:
    """최근 성적 기반 자동 적응 비중(2연패 또는 최근 5건 승률 40% 미만 시 50% 방어).

    track을 주면 그 트랙의 기록만 본다 — A의 2연패가 B의 진입 비중을 낙추지 않는다(1순위).
    해당 트랙 기록이 아직 없으면 정상 100%로 시작한다(다른 트랙 기록을 빌려오지 않는다).
    """
    t = normalize_track(track)
    seq = _track_outcomes(t)
    prefix = f"{t}트랙 " if t else ""
    if not seq:
        return 1.0, f"{prefix}정상100%(기록없음)" if t else "정상100%"
    if len(seq) >= 2 and seq[-1] == -1 and seq[-2] == -1:
        return 0.5, f"{prefix}방어50%(2연속손절)"
    if len(seq) >= 5:
        win_rate = sum(1 for x in seq[-5:] if x > 0) / 5.0
        if win_rate < 0.40:
            return 0.5, f"{prefix}방어50%(승률{win_rate*100:.0f}%)"
    return 1.0, f"{prefix}정상100%"


def count_stop_loss_once(info: dict, ticker: str, applied_qty: float = 0.0) -> bool:
    """손절 주문의 '첫 확인 체결'에서만 daily_stop_losses를 1회 증가시킨다.

    즉시 체결(execute_sell→confirm)·reconcile 지연 체결·부분 체결 어느 경로든
    stop_loss_counted 플래그로 중복 집계를 막는다(재시작 후에도 상태 파일에서 복원).
    """
    global daily_stop_losses
    if not isinstance(info, dict) or not info.get("is_stop_loss"):
        return False
    if info.get("stop_loss_counted"):
        print(f"[손절카운트-중복방지] {ticker} 이미 집계된 손절 주문 → 오늘 손절 {daily_stop_losses}회 유지")
        return False
    info["stop_loss_counted"] = True
    daily_stop_losses += 1
    stop_loss_cooldown[ticker] = time.time() + STOP_LOSS_COOLDOWN_SEC
    record_learning_outcome(ticker, -1, str(info.get("reason", "손절")), track=track_of_ticker(ticker))
    daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [손절집계] {ticker} "
                       f"{float(applied_qty):.8f} 체결 → 오늘 손절 {daily_stop_losses}회")
    print(f"[손절카운트] {ticker} 손절 첫 체결 확인 → 오늘 손절 {daily_stop_losses}회 "
          f"(당일 한도 {MAX_DAILY_STOP_LOSSES}회)")
    if daily_stop_losses >= MAX_DAILY_STOP_LOSSES:
        print(f"[서킷브레이커] 오늘 손절 {daily_stop_losses}회 도달 → 당일 신규 매수 중단")
    return True


def count_daily_buy_once(info, ticker: str, note: str = "") -> bool:
    """신규 매수 1건을 daily_buys에 '정확히 1회' 반영한다(재시작 지연 체결 포함).

    info에 daily_buy_counted 플래그를 남겨 주문 접수 시 1회, 지연 체결 확인 시 중복 집계를 막는다.
    """
    global daily_buys
    if isinstance(info, dict):
        if info.get("daily_buy_counted"):
            print(f"[매수카운트-중복방지] {ticker} 이미 집계된 매수 주문 → 오늘 매수 {daily_buys}회 유지")
            return False
        info["daily_buy_counted"] = True
    daily_buys += 1
    print(f"[매수카운트] {ticker} 신규 매수 {daily_buys}회/{MAX_DAILY_BUYS}회"
          f"{' (' + note + ')' if note else ''}")
    return True


def mark_half_sold(ticker: str, info: dict = None) -> None:
    """1차(절반) 익절 매도가 실제 체결로 확정되면 half_sold=True로 바꾸고 본절 잠금을 걸어둔다.

    즉시 체결이든 reconcile의 지연·부분 체결이든 이 함수를 지나므로 상태가 어긋나지 않는다.
    """
    st = trailing_state.setdefault(ticker, {"half_sold": False, "peak_pnl": 0.0})
    if st.get("half_sold"):
        return
    st["half_sold"] = True
    lock_breakeven_floor(st)      # 본절 잠금(최소 +0.3%)
    record_learning_outcome(ticker, 1, "1차익절확정", track=track_of_ticker(ticker))
    print(f"[1차익절확정] {ticker} 절반 매도 체결 확인 → 트레일링 스탑 추적 시작(본절 잠금 +{BEP_LOCK_PCT}%)")
    daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [1차익절확정] {ticker} 절반 매도 체결 → 트레일링 추적")


def order_created_epoch(row: dict) -> float:
    """주문 응답의 생성시각(epoch sec). created_at(ISO8601, 표기 없으면 KST) 우선, 없으면 0(미상)

    Upbit 응답은 `created_at`(예: 2024-12-04T09:00:00+09:00), 구버전/모의 객체는 `ts`(ms)를 준다.
    """
    if not isinstance(row, dict):
        return 0.0
    val = row.get("created_at")
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=KST)
            return dt.timestamp()
        except Exception:
            pass
    try:
        ts = float(row.get("ts") or 0)
    except Exception:
        ts = 0.0
    if ts <= 0:
        return 0.0
    return ts / 1000.0 if ts > 1e11 else ts   # ms → sec


def order_row_side(row: dict) -> str:
    side = str(row.get("side", "") or "").strip().lower()
    return "buy" if side == "bid" else ("sell" if side == "ask" else "")


def order_row_volume(row: dict) -> tuple:
    """(주문수량, 잔량, 체결량). 해석 불가한 값은 0.0"""
    def _f(key):
        try:
            return float(row.get(key) or 0)
        except Exception:
            return 0.0
    return _f("volume"), _f("remaining_volume"), _f("executed_volume")


def _is_transient_query_error(e) -> bool:
    """주문조회 일시 오류(응답 파싱 실패·네트워크) 인지 — 재시도할 가치가 있는 오류인지 판단한다.

    pyupbit은 응답 본문이 잘린 경우 requests.JSONDecodeError(=ValueError)를 올리고,
    일시적 연결 끊김은 OSError(requests 예외 기반)로 온다. 이 둘은 다음 시도에서 성공할 수 있다.
    """
    if isinstance(e, REQUEST_EXCEPTIONS):
        return True
    if isinstance(e, ValueError):   # json.JSONDecodeError·requests.JSONDecodeError 포함
        return True
    name = type(e).__name__.lower()
    return any(k in name for k in ("jsondecode", "connection", "timeout", "incompleteread"))


def pyupbit_account_call(desc: str, fn, *args, retry: bool = True, **kwargs):
    """pyupbit 계정 API 호출(잔고·주문조회·취소)에 스로틀·일시 오류 재시도를 적용한다.

    pyupbit은 429 응답 본문이 JSON이 아니어도 resp.json()을 부르다 JSONDecodeError를 올리고,
    내부에서 예외 이름만 print()해 로그를 오염시킨다(429일 때 흔함). 여기서 호출 간격을 지키고
    짧은 백오프로 다시 시도해, 일시 429·파싱 실패로 잔고·주문조회가 통째로 비는 일을 줄인다.
    retry=False(취소 요청 등)여도 호출 간격은 지킨다.
    """
    attempts = (API_MAX_RETRIES + 1) if retry else 1
    for attempt in range(attempts):
        if attempt > 0:
            _api_sleep(min(API_RETRY_MAX_SLEEP_SEC, API_BACKOFF_BASE_SEC * (2 ** (attempt - 1))))
        API_THROTTLE.wait()
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            if retry and _is_transient_query_error(e) and attempt < attempts - 1:
                print(f"[API재시도] {desc} 일시 오류({type(e).__name__}) → 재시도 {attempt + 1}/{API_MAX_RETRIES}")
                continue
            raise


def query_order_by_intent(intent_id: str):
    """고유 intent_id(identifier)로 주문 1건 조회. 라이브러리가 identifier를 지원하지 않으면 None.

    Upbit 개별 주문 조회(GET /v1/order)는 uuid 또는 identifier 둘 다 받으므로,
    identifier를 실제로 보낸 주문이면 전체/미체결 어떤 상태든 식별자로 정확히 찾을 수 있다.
    일시적 응답 파싱 실패·네트워크 오류는 짧은 백오프로 다시 시도하고(ORDER_QUERY_RETRIES),
    그래도 실패하면 다음 경로(다른 메서드 → 서명 REST 단건 조회)로 넘어간다.
    """
    if not account_access_allowed() or not upbit or not intent_id:
        return None
    calls = []
    fn = getattr(upbit, "get_order", None)
    if fn is not None:
        try:
            params = inspect.signature(fn).parameters
        except Exception:
            params = {}
        if "identifier" in params:
            calls.append(lambda: fn(identifier=intent_id))
    orders_fn = getattr(upbit, "get_orders", None)
    if orders_fn is not None:
        calls.append(lambda: orders_fn(identifiers=[intent_id]))
    for call in calls:
        res = None
        skip_call = False
        for attempt in range(ORDER_QUERY_RETRIES + 1):
            if attempt > 0:
                _api_sleep(min(API_RETRY_MAX_SLEEP_SEC, API_BACKOFF_BASE_SEC * (2 ** (attempt - 1))))
            try:
                res = call()
                break
            except TypeError:
                skip_call = True   # 이 클라이언트는 해당 인자를 받지 않는다 → 다음 경로
                break
            except Exception as e:
                if _is_transient_query_error(e) and attempt < ORDER_QUERY_RETRIES:
                    print(f"[identifier조회] {intent_id} 일시 오류({type(e).__name__}: {e}) → "
                          f"재시도 {attempt + 1}/{ORDER_QUERY_RETRIES}")
                    continue
                print(f"[identifier조회] {intent_id} 조회 불가: {type(e).__name__}: {e}")
                res = None
                break
        if skip_call:
            continue
        if isinstance(res, dict) and str(res.get("uuid", "") or ""):
            if str(res.get("identifier") or "") == intent_id:
                return res
        elif isinstance(res, list):
            for r in res:
                if isinstance(r, dict) and str(r.get("uuid", "") or "") \
                        and str(r.get("identifier") or "") == intent_id:
                    return r
    # pyupbit은 identifier 조회를 지원하지 않는다 → GET /v1/order?identifier=... 직접 호출
    if API_CALL_TRANSPORT is not None or (ACCESS_KEY and SECRET_KEY):
        try:
            row = upbit_api_call("get", "/v1/order", {"identifier": intent_id})
        except Exception as e:
            print(f"[identifier조회] {intent_id} 직접 조회 실패: {type(e).__name__}: {e}")
            row = None
        if isinstance(row, dict) and str(row.get("uuid", "") or ""):
            if not row.get("identifier"):
                row["identifier"] = intent_id   # identifier로 조회한 응답이므로 일치로 간주
            return row
    return None


def fetch_orders_by_state(ticker: str, state: str, limit: int = 20):
    """완료(done)/취소(cancel) 주문 이력 조회. 조회 자체가 불가하면 None(빈 목록과 구분)."""
    if not account_access_allowed() or not upbit:
        return None
    calls = []
    orders_fn = getattr(upbit, "get_orders", None)
    if orders_fn is not None:
        calls.append(lambda: orders_fn(state=state, market=ticker, limit=limit))
        calls.append(lambda: orders_fn(state=state, market=ticker))
    fn = getattr(upbit, "get_order", None)
    if fn is not None:
        calls.append(lambda: fn(state=state, market=ticker))
    for call in calls:
        try:
            res = call()
        except TypeError:
            continue
        except Exception as e:
            print(f"[주문이력조회오류] {ticker} state={state}: {type(e).__name__}: {e}")
            continue
        rows = _normalize_order_rows(res)
        if rows is not None:
            return rows
    # pyupbit은 주문 이력 조회를 지원하지 않는다 → GET /v1/orders/closed 직접 호출
    if API_CALL_TRANSPORT is not None or (ACCESS_KEY and SECRET_KEY):
        try:
            rows = _normalize_order_rows(upbit_api_call(
                "get", "/v1/orders/closed",
                {"market": ticker, "state": state, "limit": limit, "order_by": "desc"}))
        except Exception as e:
            print(f"[주문이력조회오류] {ticker} state={state} 직접 조회 실패: {type(e).__name__}: {e}")
            return None
        return rows
    return None


def _matches_uncertain_candidate(row: dict, ticker: str, want_side: str,
                                 want_qty: float, since_ts: float):
    """불확실 주문 후보 판정 → (일치 여부, 불일치 사유)

    코인·방향 일치 + 주문 의도 시각 이후 생성 + 수량 허용오차(±5%) 안일 때만 후보로 인정한다.
    생성시각을 확인할 수 없는 후보는 '내 주문'이라고 단정할 수 없으므로 후보에서 제외한다(안전 우선).
    """
    if not isinstance(row, dict):
        return False, ""
    if str(row.get("market", "") or "").strip() != ticker:
        return False, ""
    if order_row_side(row) != want_side:
        return False, ""
    qty, _remain, _filled = order_row_volume(row)
    if want_qty > 0 and qty > 0 and abs(qty - want_qty) > max(want_qty * 0.05, 1e-12):
        return False, ""
    created = order_created_epoch(row)
    if created <= 0:
        return False, "created_at 미상"
    if since_ts > 0 and created < since_ts - ORDER_MATCH_TS_SLACK_SEC:
        return False, "의도 시각 이전 생성"
    return True, ""


def _apply_adopted_order(ticker: str, info: dict, row: dict, how: str) -> None:
    """불확실 주문에 확인된 주문정보(uuid/수량/잔량)를 채택해 accepted로 되돌린다."""
    qty, remain, filled = order_row_volume(row)
    info["order_no"] = str(row.get("uuid", "") or "")
    if qty > 0:
        info["qty"] = qty
    if remain > 0 or filled > 0:
        info["remaining_qty"] = remain
    info["status"] = ORDER_STATUS_ACCEPTED
    info.pop("error", None)
    print(f"[불확실주문-해소] {ticker} {info.get('side')} → {how}로 주문번호 {info['order_no']} 채택 "
          f"(주문수량 {qty:.8f}, 잔량 {float(info.get('remaining_qty', 0) or 0):.8f})")


def warn_manual_reconcile(ticker: str, info: dict, age_sec: float, history_checked: bool) -> None:
    """PENDING_STALE_SEC 넘게 확인되지 않은 uncertain 주문의 [수동대사필요] 경고(매 순회 출력).

    잠금은 임의로 풀지 않는다 — 중복 주문(자금 사고) 방지가 우선이고, 해소는 사람이 대조해 처리한다.
    """
    intent_id = str(info.get("intent_id", "") or "(없음)")
    side = str(info.get("side", "buy"))
    try:
        qty = float(info.get("qty", 0) or 0)
    except Exception:
        qty = 0.0
    try:
        created = datetime.fromtimestamp(float(info.get("ts", 0) or 0), tz=KST).strftime("%m-%d %H:%M:%S")
    except Exception:
        created = "(미상)"
    hist_txt = "완료/취소 이력까지 확인했지만" if history_checked else "완료/취소 이력 확인 없이"
    print(f"⚠️ [수동대사필요] {ticker} {side.upper()} {qty:.8f} 주문이 {age_sec / 60:.0f}분째 확인되지 않습니다 "
          f"(status=uncertain, intent={intent_id}, 의도시각 {created})\n"
          f"   - 계좌 미체결 목록·{hist_txt} 내 주문으로 특정되지 않았습니다.\n"
          f"   - 업비트 앱 > 주문내역(전체)에서 {ticker} {side.upper()} 주문(의도시각 전후)을 직접 대조하세요.\n"
          f"   - 확인 전까지 이 코인은 재주문 금지·보유 한도 슬롯 유지(중복 주문 방지).\n"
          f"   - 주문이 실제로 없으면 봇을 세우고 {os.path.basename(state_file_path())}의 "
          f"pending_orders['{ticker}']를 삭제한 뒤 재시작하세요. 있으면 그 uuid를 order_no에 넣고 재시작하세요.")
    if not info.get("manual_reconcile_warned"):
        info["manual_reconcile_warned"] = True
        daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [수동대사필요] {ticker} {side.upper()} "
                            f"{qty:.8f} ({age_sec / 60:.0f}분 미확인, intent={intent_id})")


def resolve_uncertain_without_order_no(ticker: str, info: dict) -> bool:
    """주문번호가 없는 uncertain 주문을 identifier·완료/취소 이력으로 한 번 더 확인한다.

    identifier로 정확히 찾으면 uuid를 채택(True). 이력에서 '후보 1건'만 보이면 uuid를 알려만 주고
    자동 채택하지 않는다(수동 주문과 혼동 시 자금 사고). 확인되지 않으면 False → 잠금 유지.
    """
    intent_id = str(info.get("intent_id", "") or "")
    want_side = str(info.get("side", "buy"))
    if intent_id:
        row = query_order_by_intent(intent_id)
        if row and str(row.get("uuid", "") or ""):
            row_side = order_row_side(row)
            if row_side and row_side != want_side:
                print(f"[불확실주문-식별자불일치] {ticker} intent={intent_id} 방향 불일치({row_side}) → 채택 안 함")
            else:
                _apply_adopted_order(ticker, info, row, f"identifier 이력(state={row.get('state')})")
                return True
    want_qty = float(info.get("qty", 0) or 0)
    since_ts = float(info.get("ts", 0) or 0)
    for state in ("done", "cancel"):
        rows = fetch_orders_by_state(ticker, state)
        if not rows:
            continue
        matches = [r for r in rows
                   if _matches_uncertain_candidate(r, ticker, want_side, want_qty, since_ts)[0]]
        if len(matches) == 1:
            m = matches[0]
            m_uuid = str(m.get("uuid", "") or "")
            m_qty = order_row_volume(m)[0]
            print(f"[불확실주문-이력후보] {ticker} {want_side}: {state} 이력 후보 1건 "
                  f"(uuid={m_uuid[:8]}, 수량 {m_qty:.8f}) → 식별자 불일치로 자동 채택하지 않음(수동 대사 필요)")
        elif len(matches) > 1:
            print(f"[불확실주문-이력후보] {ticker} {want_side}: {state} 이력 후보 {len(matches)}건 "
                  f"→ 자동 채택하지 않음(수동 대사 필요)")
    return False


def adopt_open_order_for_uncertain(ticker: str, info: dict) -> bool:
    """status=uncertain + 주문번호 없음 → 계좌 미체결 주문에서 '내 주문'만 채택한다.

    ① identifier(고유 intent_id) 일치 주문이 있으면 최우선 채택
    ② 폴백: 주문 의도 시각 이후 생성된 후보가 '정확히 1건'일 때만 채택
    ③ 0건·2건 이상·생성시각 미상이면 채택하지 않고 uncertain 잠금 유지(사용자 수동 주문 혼동 방지)
    """
    want_side = str(info.get("side", "buy"))
    try:
        want_qty = float(info.get("qty", 0) or 0)
    except Exception:
        want_qty = 0.0
    since_ts = float(info.get("ts", 0) or 0)
    intent_id = str(info.get("intent_id", "") or "")

    if intent_id:
        row = query_order_by_intent(intent_id)
        if row and str(row.get("uuid", "") or ""):
            row_side = order_row_side(row)
            if row_side and row_side != want_side:
                print(f"[불확실주문-식별자불일치] {ticker} intent={intent_id} 방향 불일치({row_side}) → 채택 안 함")
            else:
                _apply_adopted_order(ticker, info, row, "identifier 일치")
                return True

    rows = fetch_open_orders()
    if rows is None:
        return False
    matches = [r for r in rows
               if _matches_uncertain_candidate(r, ticker, want_side, want_qty, since_ts)[0]]
    if len(matches) == 1:
        _apply_adopted_order(ticker, info, matches[0], "미체결 후보 1건")
        return True
    if not matches:
        print(f"[불확실주문-대사] {ticker} {want_side}: 계좌 미체결 후보 0건 → 잠금 유지(재주문 금지)")
    else:
        uuids = ", ".join(str(r.get("uuid", "?") or "?")[:8] for r in matches)
        print(f"[불확실주문-오매칭방지] {ticker} {want_side}: 후보 {len(matches)}건({uuids}) → "
              f"어느 것이 내 주문인지 확정 불가 → 채택하지 않고 잠금 유지")
    return False


# 잔고 대사 체결량을 주문 남은 수량과 비교할 때 허용하는 오차(부동소수점)
BALANCE_FILL_OVERFLOW_TOL = 1e-6


def order_remaining_for_fill_cap(info: dict):
    """잔고 대사로 이 주문에 귀속할 수 있는 '남은 수량' 상한. 알 수 없으면 None(상한 없음).

    qty(주문수량) - filled_qty(이미 반영한 체결량)를 기본으로 하고, remaining_qty가 더 작으면 그 값을 쓴다.
    """
    if not isinstance(info, dict):
        return None
    try:
        qty = float(info.get("qty", 0) or 0)
    except Exception:
        return None
    if not is_finite_number(qty) or qty <= 0:
        return None
    try:
        already = float(info.get("filled_qty", 0) or 0)
    except Exception:
        already = 0.0
    if not is_finite_number(already):
        already = 0.0
    remain_by_qty = max(0.0, qty - already)
    rem_raw = info.get("remaining_qty")
    try:
        remain_by_rem = float(rem_raw) if rem_raw is not None else remain_by_qty
    except Exception:
        remain_by_rem = remain_by_qty
    if not is_finite_number(remain_by_rem) or remain_by_rem < 0:
        remain_by_rem = remain_by_qty
    return min(remain_by_qty, remain_by_rem)


def cap_balance_fill(ticker: str, info: dict, side: str, filled_qty, tag: str = "잔고대사") -> tuple:
    """잔고 변화로 추정한 체결량이 주문 남은 수량을 넘으면 상한까지만 인정한다(큐 #247).

    fail-closed(부이 #267): 주문 수량 상한 자체를 알 수 없으면(qty 누락·비정상) 잔고 변화를
    내 주문 체결로 귀속할 수 없으므로 (False, 0)을 돌려준다 — 호출부는 pending을 보존해야 한다.

    반환: (인정 수량, 초과분) 또는 (False, 0)(=상한 미상 fail-closed)
    """
    try:
        qty = float(filled_qty)
    except Exception:
        return False, 0
    if not is_finite_number(qty):
        return False, 0
    cap = order_remaining_for_fill_cap(info)
    if cap is None:
        try:
            raw_qty = info.get("qty") if isinstance(info, dict) else None
        except Exception:
            raw_qty = None
        print(f"[잔고대사-상한미상] {ticker} {side} {tag} 주문 수량 상한을 알 수 없음(qty={raw_qty!r}) "
              f"→ 잔고 변화를 체결로 귀속하지 않음(fail-closed: pending 유지·수동 대사 필요)")
        return False, 0
    if qty <= 1e-12:
        print(f"[잔고대사-보류] {ticker} {side} {tag} 잔고 변화 {qty:.8f} 이하 → 체결로 보지 않고 pending 보존")
        return False, 0
    excess = qty - cap
    if excess <= BALANCE_FILL_OVERFLOW_TOL:
        return qty, 0.0
    print(f"[잔고대사-수량초과경고] {ticker} {side} {tag} 체결 추정 {qty:.8f} > 주문 남은 수량 {cap:.8f} "
          f"(초과 {excess:.8f}) → 수동 매매·다른 주문 혼입 가능. 초과분은 이 주문에 귀속하지 않고 "
          f"최대 {cap:.8f}만 반영")
    daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [수량초과경고] {ticker} {side.upper()} "
                        f"잔고 대사 {qty:.8f} > 주문 {cap:.8f} → {cap:.8f}만 반영(수동 대사 확인)")
    return cap, excess


def balance_based_fill(ticker: str, side: str, before_qty):
    """주문조회가 안 될 때 잔고 변화로 체결수량 대조 (before_qty 없으면 오인 방지를 위해 생략)."""
    if before_qty is None:
        return None
    try:
        h = get_all_positions()
    except Exception as e:
        print(f"[잔고대조오류] {ticker}: {e}")
        return None
    now_qty = float(h.get(ticker, {}).get("qty", 0.0)) if ticker in h else 0.0
    base = float(before_qty)
    delta = now_qty - base
    if side == "buy" and delta > 0:
        return {"filled_qty": delta, "fill_price": 0.0, "remaining_qty": None, "source": "잔고대조"}
    if side == "sell" and delta < 0:
        return {"filled_qty": -delta, "fill_price": 0.0, "remaining_qty": None, "source": "잔고대조"}
    return None


def _write_exit_log(entry: dict) -> None:
    """청산 요약을 logs/upbit_exit_log.jsonl에 1줄 추가(부이·키링 분석용). 실패는 거래를 막지 않는다."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        rotate_log_if_needed(LOG_DIR / EXIT_LOG_NAME)
        with open(LOG_DIR / EXIT_LOG_NAME, "a", encoding="utf-8") as lf:
            lf.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[청산로그경고] {EXIT_LOG_NAME} 기록 실패({type(e).__name__}: {e}) — 거래는 계속")


def read_exit_log(path=None) -> list:
    """logs/upbit_exit_log.jsonl을 읽어 dict 행 목록으로 돌려준다(손상 줄은 건너뜀).

    파일이 없으면 빈 목록(첫 운용일), 읽기 권한·인코딩 오류는 경고만 남기고 빈 목록이다.
    """
    p = pathlib.Path(path) if path else (pathlib.Path(LOG_DIR) / EXIT_LOG_NAME)
    rows = []
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except FileNotFoundError:
        return []
    except Exception as e:
        print(f"[청산로그읽기오류] {p}: {type(e).__name__}: {e}")
        return []
    return rows


def is_fake_exit_ticker(ticker) -> bool:
    """테스트·모의 실행이 남긴 가짜 티커인지(사유별 집계에서 제외).

    실제 원화 마켓 코드는 'KRW-' + 2~15자 영숫자다. 테스트는 KRW-S·KRW-Z·KRW-X2·KRW-RT 처럼
    한 글자이거나 사람이 지어낸 짧은 코드를 쓰므로, 길이·형식·명시 목록으로 걸러낸다.
    """
    t = str(ticker or "").strip().upper()
    if not t.startswith("KRW-"):
        return True
    sym = t[4:]
    if len(sym) < 2 or not re.fullmatch(r"[A-Z0-9]{2,15}", sym):
        return True
    return t in FAKE_EXIT_TICKERS


def classify_exit_reason(reason) -> str:
    """청산 사유 문자열을 집계용 대분류로 정규화한다(손익률·수치가 붙은 사유를 하나로 묶는다)."""
    txt = str(reason or "")
    for label, keys in EXIT_REASON_GROUPS:
        if any(k in txt for k in keys):
            return label
    return "기타"


def summarize_exit_log(entries=None, since=None, include_fake=False, path=None) -> dict:
    """upbit_exit_log.jsonl을 종료 사유별로 집계한다(건수·승률·총손익·평균손익).

    entries: 직접 넘길 행 목록(테스트·분석용). 생략하면 path(기본 logs/upbit_exit_log.jsonl)를 읽는다.
    since: 'YYYY-MM-DD' 또는 'YYYY-MM-DD HH:MM:SS' — 이 시각 이후(문자열 비교, ts는 KST 표기)만 집계.
    include_fake: 테스트 가짜 티커도 포함할지(기본 False — 로그에 섞인 모의 실행 기록 제외).
    반환: {total, wins, win_rate, net_krw, avg_net_krw, avg_net_pct, by_reason[{...}], skipped_fake, skipped_invalid}
    """
    rows = read_exit_log(path) if entries is None else list(entries)
    stats = {"total": 0, "wins": 0, "win_rate": 0.0, "net_krw": 0.0, "avg_net_krw": 0.0,
             "avg_net_pct": 0.0, "by_reason": [], "skipped_fake": 0, "skipped_invalid": 0}
    groups = {}
    for row in rows:
        if not isinstance(row, dict):
            stats["skipped_invalid"] += 1
            continue
        ticker = str(row.get("ticker") or "")
        if not include_fake and is_fake_exit_ticker(ticker):
            stats["skipped_fake"] += 1
            continue
        if since and str(row.get("ts") or "") < str(since):
            continue
        try:
            net = float(row.get("net_krw"))
        except Exception:
            stats["skipped_invalid"] += 1
            continue
        if not math.isfinite(net):
            stats["skipped_invalid"] += 1
            continue
        try:
            pct = float(row.get("net_pct") if row.get("net_pct") is not None else 0.0)
        except Exception:
            pct = 0.0
        if not math.isfinite(pct):
            pct = 0.0
        key = classify_exit_reason(row.get("reason"))
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"reason": key, "count": 0, "wins": 0, "net_krw": 0.0, "net_pct_sum": 0.0}
        g["count"] += 1
        if net > 0:
            g["wins"] += 1
            stats["wins"] += 1
        g["net_krw"] += net
        g["net_pct_sum"] += pct
    stats["total"] = sum(g["count"] for g in groups.values())
    stats["net_krw"] = sum(g["net_krw"] for g in groups.values())
    if stats["total"] > 0:
        stats["win_rate"] = stats["wins"] / stats["total"] * 100.0
        stats["avg_net_krw"] = stats["net_krw"] / stats["total"]
        stats["avg_net_pct"] = sum(g["net_pct_sum"] for g in groups.values()) / stats["total"]
    for g in sorted(groups.values(), key=lambda x: (-x["count"], x["reason"])):
        n = g["count"]
        stats["by_reason"].append({
            "reason": g["reason"],
            "count": n,
            "wins": g["wins"],
            "win_rate": (g["wins"] / n * 100.0) if n else 0.0,
            "net_krw": g["net_krw"],
            "avg_net_krw": g["net_krw"] / n if n else 0.0,
            "avg_net_pct": g["net_pct_sum"] / n if n else 0.0,
        })
    return stats


def format_exit_reason_summary(stats: dict) -> list:
    """summarize_exit_log() 결과를 로그·일일정산에 붙일 줄 목록으로 만든다."""
    if not isinstance(stats, dict) or not stats.get("total"):
        return ["- 청산 기록 없음(오늘 전량 청산 0건)"]
    lines = [f"- 총 {stats['total']}건 · 승률 {stats['win_rate']:.1f}% · 순손익 {stats['net_krw']:+,.0f}원 "
             f"(평균 {stats['avg_net_krw']:+,.0f}원 / {stats['avg_net_pct']:+.2f}%)"]
    for g in stats.get("by_reason", []):
        lines.append(f"  · {g['reason']}: {g['count']}건 · 승률 {g['win_rate']:.1f}% · "
                     f"순 {g['net_krw']:+,.0f}원 (평균 {g['avg_net_krw']:+,.0f}원 / {g['avg_net_pct']:+.2f}%)")
    return lines


def log_exit_summary(ticker: str, reason: str, exit_price, qty, avg_price) -> str:
    """전량 청산 1줄 상세 로그([청산요약])를 만들고 출력·일일기록·jsonl에 남긴다(1순위).

    형식: [청산요약] KRW-X [Track=A] 진입 1,000.0 → 청산 1,030.0 | 보유 42분 |
          사유=트레일링 +3.00% | 순손익 +1,470원 (+2.90%)
    순손익은 이번 청산 체결분의 평가손익에서 왕복 수수료(0.10%)를 뺈다.
    """
    st = trailing_state.get(ticker) if isinstance(trailing_state.get(ticker), dict) else {}
    track = normalize_track(st.get("track")) or "?"
    try:
        entry_px = float(avg_price or 0)
    except Exception:
        entry_px = 0.0
    try:
        exit_px = float(exit_price or 0)
    except Exception:
        exit_px = 0.0
    try:
        sold = float(qty or 0)
    except Exception:
        sold = 0.0
    try:
        entered_at = float(st.get("entered_at") or 0)
    except Exception:
        entered_at = 0.0
    hold_min = max(0.0, (time.time() - entered_at) / 60.0) if entered_at > 0 else 0.0
    net_krw = 0.0
    net_pct = 0.0
    if entry_px > 0 and exit_px > 0 and sold > 0:
        gross = (exit_px - entry_px) * sold
        fees = sold * (entry_px + exit_px) * UPBIT_FEE_RATE_PER_SIDE
        net_krw = gross - fees
        base = entry_px * sold
        net_pct = (net_krw / base) * 100.0 if base > 0 else 0.0
        if not is_finite_number(net_krw):
            net_krw = 0.0
        if not is_finite_number(net_pct):
            net_pct = 0.0
    note = " (평단미상)" if entry_px <= 0 else ""
    line = (f"[청산요약] {ticker} [Track={track}] 진입 {entry_px:,.1f} → 청산 {exit_px:,.1f} | "
            f"보유 {hold_min:.0f}분 | 사유={reason or '미상'} | "
            f"순손익 {net_krw:+,.0f}원 ({net_pct:+.2f}%){note}")
    print(line)
    try:
        daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} {line}")
    except Exception:
        pass
    _write_exit_log({
        "ts": now_kst().strftime("%Y-%m-%d %H:%M:%S"),
        "ticker": ticker,
        "track": track,
        "entry": entry_px,
        "exit": exit_px,
        "qty": sold,
        "hold_min": round(hold_min, 1),
        "reason": reason or "",
        "net_krw": round(net_krw, 2),
        "net_pct": round(net_pct, 4),
        "half_sold": bool(st.get("half_sold")),
        "peak_pnl": st.get("peak_pnl"),
    })
    return line


def mark_pnl_unresolved(ticker: str, side: str, filled_qty, fill_price, avg_price) -> None:
    """매도 체결의 평단·체결가를 몰라 순손익을 계산할 수 없을 때 신규 매수를 보류한다(부이 #433).

    일일 손실 한도(MAX_DAILY_LOSS_KRW)는 daily_realized_pnl_krw로만 판정한다. 그 계산이 불가능한 채
    매도만 계속되면 실현 손익이 0으로 남아 손실을 내도 다음 매수가 계속 나간다(한도 우회).
    그래서 계산 불가 사실을 잃지 않고 플래그를 세워, 대사로 손익이 반영될 때까지 신규 매수를 막는다.
    """
    global pnl_unresolved_block_buys
    if str(side).lower() != "sell":
        return
    try:
        fp = float(fill_price or 0)
        ap = float(avg_price or 0)
    except Exception:
        fp, ap = 0.0, 0.0
    if ap > 0 and fp > 0 and math.isfinite(ap) and math.isfinite(fp):
        return
    pnl_unresolved_block_buys = True
    pnl_unresolved_tickers.add(ticker)
    try:
        fq = float(filled_qty or 0)
    except Exception:
        fq = 0.0
    pnl_unresolved_details[ticker] = {
        "qty": fq, "avg_price": ap, "fill_price": fp, "ts": time.time(),
    }
    print(f"⚠️ [손익미반영] {ticker} 매도 {float(filled_qty or 0):.8f}주: 평단 {ap:,.2f}원·체결가 {fp:,.2f}원 "
          f"→ 순손익(일일 손실 한도) 계산 불가 → 신규 매수 보류(fail-closed, 평단·체결가 확인 필요)")
    print(f"[손익미반영] 보류 코인: {', '.join(sorted(pnl_unresolved_tickers))} — 업비트 주문내역에서 "
          f"평단·체결가를 확인하면 다음 순회부터 한도 판정이 정상화됩니다")
    # 최상위 경보(2026-12-02): 개별 경고와 별도로 '오늘 신규 매수가 전면 차단됐다'를 한 줄로 남긴다.
    # 운영자가 로그만 보고 안전장치 발동 여부를 바로 알 수 있게 하고, 상태 파일에도 플래그가 저장된다.
    print(f"🛑 [안전장치발동] 신규 매수 전면 보류 — 순손익 미반영 코인 {len(pnl_unresolved_tickers)}건"
          f"(일일 손실 한도 판정 불가, fail-closed)")


def reconcile_unresolved_pnl(force: bool = False) -> bool:
    """일시적 체결가 누락으로 세워진 `pnl_unresolved_block_buys`를 당일 중 재조회로 해제한다(제미나이 P0).

    - 업비트 완료 주문(`state="done"`)에서 해당 티커의 최근 매도 체결가를 다시 받아오고,
      평단가(`avg_price`)와 체결가가 모두 확인된 경우에만 순손익을 보정 반영한 뒤 잠금을 푼다.
    - 평단가를 모르거나 주문 체결가를 찾지 못하면 안전을 위해 잠금을 유지(fail-closed)한다.
    """
    global pnl_unresolved_block_buys, daily_realized_pnl_krw, _last_unresolved_reconcile_ts
    if not pnl_unresolved_block_buys:
        return True
    if DRY_RUN or not pnl_unresolved_tickers:
        return False
    now_ts = time.time()
    if (not force) and (now_ts - float(_last_unresolved_reconcile_ts) < 60.0):
        return False
    _last_unresolved_reconcile_ts = now_ts
    client = get_upbit()
    resolved = []
    for t in sorted(list(pnl_unresolved_tickers)):
        det = pnl_unresolved_details.get(t) or {}
        ap = float(det.get("avg_price") or 0)
        fq = float(det.get("qty") or 0)
        if ap <= 0 or fq <= 0:
            continue
        try:
            orders = client.get_order(t, state="done")
        except Exception:
            orders = None
        if not isinstance(orders, list):
            continue
        for ord_item in orders:
            if not isinstance(ord_item, dict):
                continue
            if normalize_order_side(ord_item.get("side")) != "sell":
                continue
            try:
                executed_vol = float(ord_item.get("executed_volume") or 0)
            except Exception:
                executed_vol = 0.0
            if executed_vol <= 0:
                continue
            fp = 0.0
            trades = ord_item.get("trades")
            if isinstance(trades, list):
                v_sum, a_sum = 0.0, 0.0
                for tr in trades:
                    if not isinstance(tr, dict):
                        continue
                    try:
                        tv = float(tr.get("volume") or 0)
                        tp = float(tr.get("price") or 0)
                    except Exception:
                        continue
                    if tv > 0 and tp > 0:
                        v_sum += tv
                        a_sum += tv * tp
                if v_sum > 0 and a_sum > 0:
                    fp = a_sum / v_sum
            if fp <= 0:
                try:
                    fp = float(ord_item.get("avg_price") or 0)
                except Exception:
                    fp = 0.0
            if fp <= 0:
                try:
                    fp = float(ord_item.get("price") or 0)
                except Exception:
                    fp = 0.0
            if not is_finite_price(fp):
                continue
            gross = (fp - ap) * fq
            fees = fq * (ap + fp) * UPBIT_FEE_RATE_PER_SIDE
            daily_realized_pnl_krw += gross - fees
            print(f"[손익미반영-자동해제] {t} 매도 {fq:.8f}주 재조회 성공(@{fp:,.1f}원, 평단 {ap:,.1f}원) "
                  f"→ 순 {gross - fees:+,.0f}원 보정 반영")
            resolved.append(t)
            break
    for t in resolved:
        pnl_unresolved_tickers.discard(t)
        pnl_unresolved_details.pop(t, None)
    if pnl_unresolved_block_buys and not pnl_unresolved_tickers:
        pnl_unresolved_block_buys = False
        print("✅ [안전장치해제] 순손익 미반영 코인이 모두 재조회로 정산돼 신규 매수 잠금을 해제합니다")
        return True
    return False


def record_fill(ticker: str, side: str, filled_qty, fill_price, avg_price: float = 0.0, source: str = "",
                reason: str = "") -> float:
    """'실제 체결'된 수량만 보유 수량·실현손익에 반영한다. 체결 0이면 아무것도 바꾸지 않는다."""
    global daily_realized_pnl_krw, dry_run_cash
    try:
        filled_qty = float(filled_qty)
    except Exception:
        return 0.0
    if filled_qty <= 0:
        return 0.0
    try:
        fill_price = float(fill_price or 0)
    except Exception:
        fill_price = 0.0
    if not (math.isfinite(filled_qty) and math.isfinite(fill_price)):
        print(f"[체결반영-거부] {ticker} {side}: 수량·체결가가 NaN/inf(filled={filled_qty!r}, price={fill_price!r}) "
              f"→ 보유·손익을 반영하지 않음(거래소 대사 필요)")
        return 0.0
    prev = float(bot_managed_qty.get(ticker, 0.0))
    if not math.isfinite(prev):
        prev = 0.0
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
            # 실현 손익 = (매도가 - 매수평단) × 수량 - 왕복 수수료(매수 0.05% + 매도 0.05%)
            gross = (fill_price - avg_price) * filled_qty
            fees = filled_qty * (avg_price + fill_price) * UPBIT_FEE_RATE_PER_SIDE
            daily_realized_pnl_krw += gross - fees
            print(f"[손익반영] {ticker} 매도 {filled_qty:.8f} | 평가손익 {gross:+,.0f}원 - 수수료 {fees:,.0f}원"
                  f"(왕복 {UPBIT_ROUND_TRIP_FEE_RATE * 100:.2f}%) = 순 {gross - fees:+,.0f}원 → 오늘 누적 {daily_realized_pnl_krw:+,.0f}원")
        else:
            # 평단·체결가를 몰라 손익을 못 내면 일일 손실 한도가 우회된다 → 조용히 넘기지 않고 매수 보류(fail-closed)
            mark_pnl_unresolved(ticker, side, filled_qty, fill_price, avg_price)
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
    if side == "sell" and prev > 1e-9 and float(bot_managed_qty.get(ticker, 0.0)) <= 1e-9:
        # 전량 청산 확정: 트랙·진입/청산가·보유분·순손익을 1줄로 남긴다(부이/키링 분석용)
        if not reason:
            info = pending_orders.get(ticker)
            if isinstance(info, dict):
                reason = str(info.get("reason") or "")
        try:
            log_exit_summary(ticker, reason, fill_price, filled_qty, avg_price)
        except Exception as e:   # 요약 작성 실패가 청산 기록을 막지 않는다
            print(f"[청산요약-오류] {ticker}: {type(e).__name__}: {e}")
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
    status = str(info.get("status") or ORDER_STATUS_ACCEPTED)
    order_no = str(info.get("order_no", "") or "")
    # 응답을 받지 못한 주문(uncertain)은 주문번호가 없을 수 있다 → 계좌 미체결과 대사해 채택 시도
    if status in LOCKED_STATUSES and not order_no:
        adopted = adopt_open_order_for_uncertain(ticker, info)
        if not adopted:
            # 미체결 목록에서 특정 못 되면 identifier·완료/취소 이력까지 한 번 더 확인
            # (매 순회 호출을 막기 위해 PENDING_STALE_SEC 간격으로만 조회)
            age_now = time.time() - float(info.get("ts", 0) or 0)
            last_hist = float(info.get("history_checked_ts", 0) or 0)
            if age_now > PENDING_STALE_SEC and (time.time() - last_hist) > PENDING_STALE_SEC:
                info["history_checked_ts"] = time.time()
                adopted = resolve_uncertain_without_order_no(ticker, info)
        if adopted:
            status = str(info.get("status") or ORDER_STATUS_ACCEPTED)
            order_no = str(info.get("order_no", "") or "")
            save_state(today_str_now())
    ordered_qty = float(info.get("qty", 0) or 0)
    side = str(info.get("side", "buy"))

    time.sleep(ORDER_FILL_WAIT_SEC)
    q = None
    for _ in range(max(1, ORDER_FILL_RETRIES)):
        q = query_upbit_order(order_no, side, ordered_qty, float(info.get("price_ref", 0) or 0))
        if q and (float(q.get("filled_qty", 0)) > 0 or float(q.get("remaining_qty") or 0) <= 0):
            break
        time.sleep(ORDER_FILL_RETRY_INTERVAL_SEC)

    if q is None and not (status in LOCKED_STATUSES and not order_no):
        # 주문번호 없는 불확실 주문은 잔고 변화만으로 '내 체결'이라 단정하지 않는다
        # (사용자가 같은 코인을 수동 매수한 경우 오매칭 → 수동 대사 경고 경로로 보낸다)
        base_qty = info.get("before_qty") if info.get("before_qty") is not None else before_qty
        q = balance_based_fill(ticker, side, base_qty)
    elif q is None:
        print(f"[불확실주문-대사] {ticker} {side}: 주문번호 없음 → 잔고 변화 대조 생략(오매칭 방지), "
              f"identifier·주문 이력 확인·수동 대사로만 해소")

    if q is None:
        stale = (time.time() - float(info.get("ts", 0) or 0)) > PENDING_STALE_SEC
        # submitting/uncertain(접수 미확인)은 계좌에서 '없음'이 확인돼도 절대 해제하지 않는다
        if stale and status not in LOCKED_STATUSES:
            rows = fetch_open_orders()
            still_open = None
            if rows is not None:
                still_open = any(
                    str(r.get("uuid", "") or "").strip() == order_no
                    for r in rows if isinstance(r, dict)
                )
            if still_open is False:
                # 주문 상세 조회가 실패한 상태 → '미체결 목록에 없음'만으로 추적을 지우지 않는다.
                # 잔고 변화로 체결량을 확정했을 때만 정리하고, 아니면 재대사 유지/불확실 잠금으로 넘긴다(큐 지적 1).
                ok, applied_bal = reconcile_closed_order_with_balance(ticker, info)
                if ok:
                    pending_orders.pop(ticker, None)
                    print(f"[미체결정리] {ticker} {side} {ordered_qty:.8f}: 체결 미확인 + 계좌 미체결 목록에도 없음 "
                          f"→ 잔고 대사로 종료 확인(추가 체결 {applied_bal:.8f})")
                    out["filled_qty"] = applied_bal
                    out["fill_price"] = float(info.get("price_ref", 0) or 0)
                    out["pending_qty"] = 0.0
                    save_state(today_str_now())
                    return out
                age = time.time() - float(info.get("ts", 0) or 0)
                if age > PENDING_STALE_SEC * 2:
                    # 오래 반복해도 체결량을 확정할 수 없음 → 추적을 지우지 않고 불확실 잠금으로 승격(수동 대사)
                    info["status"] = ORDER_STATUS_UNCERTAIN
                    info["error"] = "체결량 확인 불가(주문조회 실패·잔고 대사 기준 없음)"
                    info["uncertain_ts"] = time.time()
                    save_state(today_str_now())
                    warn_manual_reconcile(ticker, info, age, history_checked=True)
                else:
                    print(f"[미체결보류] {ticker} {side} {ordered_qty:.8f}: 계좌 목록에는 없지만 체결량 미확인 "
                          f"→ 추적을 지우지 않고 다음 순회에서 재대사")
                    out["pending_qty"] = float(info.get("remaining_qty", 0) or 0)
                    return out
        if status in LOCKED_STATUSES:
            print(f"[불확실주문-잠금유지] {ticker} {side} {ordered_qty:.8f}: 접수 여부 미확인 "
                  f"(status={status}) → 재주문·한도 해제 금지, 계좌 대사로 확인될 때까지 유지")
            age = time.time() - float(info.get("ts", 0) or 0)
            if age > PENDING_STALE_SEC:
                # 일정 시간이 지나도록 확인 불가 → 매 순회 명확한 수동 대사 경고(사람이 풀어야 함)
                warn_manual_reconcile(ticker, info, age, history_checked=bool(info.get("history_checked_ts")))
            save_state(today_str_now())
        else:
            print(f"[미체결추적] {ticker} {side} {ordered_qty:.8f}: 체결 미확인 → pending 유지(보유·손익 갱신 안 함)")
        out["pending_qty"] = float(info.get("remaining_qty", 0) or 0)
        return out

    already = float(info.get("filled_qty", 0) or 0)
    cumulative = float(q.get("filled_qty", 0) or 0)
    filled_now = max(0.0, cumulative - already)
    # 잔고 변화로 추정한 체결량은 수동 매매·다른 주문 혼입으로 주문 수량을 넘을 수 있다 → 상한(큐 #247)
    # 주문 수량 상한을 모르면(부이 #267) 잔고 변화를 내 주문 체결로 귀속할 수 없다 → fail-closed(pending 보존)
    if "잔고" in str(q.get("source", "")):
        capped = cap_balance_fill(ticker, info, side, filled_now, tag="잔고대조")
        if capped[0] is False:
            print(f"[잔고대조-보류] {ticker} {side} 주문 수량 상한 미상 → 잔고 변화를 체결로 확정하지 않고 "
                  f"pending 유지(수동 대사 필요)")
            out["pending_qty"] = float(info.get("remaining_qty", 0) or 0)
            return out
        filled_now = float(capped[0])
    fill_price = float(q.get("fill_price") or 0) or float(info.get("price_ref", 0) or 0)
    applied = record_fill(ticker, side, filled_now, fill_price,
                          avg_price=float(info.get("avg_price", 0) or 0), source=str(q.get("source", "")),
                          reason=str(info.get("reason") or ""))
    # 손절 주문은 '첫 확인 체결'에서만 1회 집계(즉시·지연·부분 체결 모두 이 지점을 지난다)
    if applied > 0:
        count_stop_loss_once(info, ticker, applied)
        if side == "buy":
            # 매수가 지연(재시작 후) 체결로 확정돼도 daily_buys에서 누락되지 않게 1회만 반영
            count_daily_buy_once(info, ticker, f"지연 체결 {applied:.8f}")
        elif info.get("is_half_tp"):
            # 1차(절반) 익절이 지연 체결로 확정되면 half_sold=True로 올려 트레일링 추적
            mark_half_sold(ticker, info)
        if side == "sell":
            # 익절(목표익절·트레일링·1차익절·회전) 매도가 지연·부분 체결로 확정된 경우도 30분 재진입 잠금(부이 #361-2·#426)
            note_profit_exit_fill_once(ticker, info)
            # 손실 시간청산이 지연·부분 체결로 확정된 경우 24시간 재진입 금지(2026-12-02)
            note_time_exit_loss_fill_once(ticker, info)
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
        daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [체결] {side.upper()} {ticker} "
                            f"{applied:.8f} @{fill_price:,.1f}원")
    # 체결 반영 직후 즉시 저장(fail-closed)
    save_state(today_str_now())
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
def daily_summary_path(today_str: str) -> pathlib.Path:
    """일일정산 파일 경로: logs/daily_summary_upbit_YYYY-MM-DD.md"""
    return pathlib.Path(LOG_DIR) / f"daily_summary_upbit_{today_str}.md"


def send_daily_summary(positions: dict):
    """하루 1회 정산 내역을 파일로 저장한다(이메일 발송은 기본 중지 — 2026-12-01 사용자 지시).

    - 기본 동작: 메일을 보내지 않고 logs/daily_summary_upbit_YYYY-MM-DD.md 에 UTF-8로 기록
      (사용자는 구글 드라이브 동기화로 이 파일을 직접 확인)
    - EMAIL_SENDING_ENABLED=True로 명시한 경우에만 기존 SMTP 발송을 수행한다(UTF-8 명시 유지)
    """
    today_str = now_kst().strftime("%Y-%m-%d")
    lines = [
        f"# 업비트 자동매매 일일정산 {today_str}",
        f"(DRY_RUN={DRY_RUN}, 모드={current_mode_tag()})",
        "",
        "## 1. 오늘 체결/로그 내역",
    ]
    if daily_trades:
        lines.extend(f"- {t}" for t in daily_trades)
    else:
        lines.append("- 오늘 신규 매수/매도 없음")
    lines.append("")
    lines.append("## 2. 현재 봇 관리 보유 코인")
    if positions:
        for ticker, pos in positions.items():
            lines.append(f"- {ticker}: {pos['qty']:.4f} (평단 {pos['avg_price']:,.1f}원)")
    else:
        lines.append("- 보유 코인 없음")
    lines.append("")
    lines.append("## 3. 오늘 집계")
    lines.append(f"- 매수 {daily_buys}회 / 손절 {daily_stop_losses}회 / 실현 순손익 {daily_realized_pnl_krw:+,.0f}원")
    lines.append(f"- 청산 규칙: 손절 -1R(1시간봉 ATR×{ATR_STOP_MULT:.1f}) / 목표 +{TARGET_R_MULT:.0f}R / "
                 f"최대 {MAX_HOLD_SEC // 3600}시간 시간청산 (2026-12-02 교체 — 30/45분 회전·60분 시간청산·1차익절·트레일링 폐지)")
    lines.append("")
    lines.append("## 4. 청산 사유별 성과(오늘)")
    try:
        exit_stats = summarize_exit_log(since=today_str)
        lines.extend(format_exit_reason_summary(exit_stats))
    except Exception as e:
        lines.append(f"- 청산 사유 집계 실패: {type(e).__name__}: {e}")

    body = "\n".join(lines)
    path = daily_summary_path(today_str)
    try:
        pathlib.Path(LOG_DIR).mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body + "\n")
        print(f"[일일정산] 메일 발송 중지 → 파일 저장: {path}")
    except Exception as e:
        print(f"[일일정산 파일저장 오류] {type(e).__name__}: {e}")

    if not EMAIL_SENDING_ENABLED:
        return
    if DRY_RUN:
        print("[DRY_RUN] 일일정산 메일 발송 생략(SMTP 접속 안 함)")
        return
    if not (NAVER_EMAIL and NAVER_APP_PW and REPORT_TO_EMAIL):
        print("[일일정산-메일미설정] (SUMMARY_EMAIL_ENABLED=true 이지만 SMTP 설정 없음)")
        return
    try:
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = Header(f"[업비트 자동매매 일일정산] {today_str}", "utf-8")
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
    """전체 KRW 마켓(유의종목 제외)을 100개씩 나눠 조회해 거래대금 상위 N개 추출 (공개 시세)

    공개 시세 조회도 `PUBLIC_QUOTE_THROTTLE`(0.12초)과 재사용 세션을 거친다(2026-12-02).
    한 묶음이라도 비정상 응답이면 이번 스캔은 후보 없이 넘긴다(일부만으로 상위 N개를 만들면 순위가 틀어진다).
    """
    try:
        all_info = public_quote_get("https://api.upbit.com/v1/market/all?isDetails=true", timeout=5).json()
        safe_markets = [
            m["market"] for m in all_info
            if m["market"].startswith("KRW-")
            and m["market"] not in STABLECOINS
            and not m.get("market_event", {}).get("warning")
        ]
        all_tickers = []
        for i in range(0, len(safe_markets), 100):
            chunk = safe_markets[i:i + 100]
            r = public_quote_get("https://api.upbit.com/v1/ticker", params={"markets": ",".join(chunk)}, timeout=5)
            if _response_status(r) != 200:
                print(f"[거래대금 상위 조회 오류] HTTP {_response_status(r)} (ticker {i // 100 + 1}번째 묶음) "
                      f"→ 이번 스캔 보류")
                return []
            data = r.json()
            if isinstance(data, list):
                all_tickers.extend(data)
        all_tickers = [
            d for d in all_tickers
            if float(d.get("acc_trade_price_24h", 0) or 0) >= MIN_24H_TRADING_VALUE_KRW
            and -8.0 <= float(d.get("signed_change_rate", 0) or 0) * 100.0 <= MAX_24H_CHANGE_PCT
        ]
        all_tickers.sort(key=lambda x: x.get("acc_trade_price_24h", 0), reverse=True)
        return [d["market"] for d in all_tickers[:top_n]]
    except Exception as e:
        print(f"[거래대금 상위 조회 오류] {e}")
        return []


def calc_wilder_rsi(series, period: int = 14) -> float | None:
    """업비트 차트와 동일한 Wilder 지수이동평균(EMA) 기반 RSI.

    계산할 수 없으면(봉 부족·NaN·inf·0~100 범위 밖) **None**을 돌려준다(fail-closed, 2026-12-02 제미나이 진단).
    예전에는 50.0을 돌려줬는데, 데이터 이상을 '중립 RSI'로 둔갑시키면
    - 트랙 A(`is_uptrend_pullback_ready`)는 RSI 62 이하만 보므로 통과했고
    - 트랙 B(`is_downtrend_bounce_ready`)는 이전 RSI와 비교하므로 조용히 미달로 처리됐다.
    호출부는 None이면 신규 진입을 건너뛰고 로그만 남긴다.

    단 **하락이 한 번도 없는 정상 강종목(avg_loss == 0)** 은 결측이 아니다(부이 #426):
    - avg_loss == 0 & avg_gain > 0 → 100.0(모두 상승)
    - avg_gain == 0 & avg_loss > 0 → 0.0(모두 하락)
    - 둘 다 0(완전 무변동) → 50.0
    이때 None을 돌려주면 정상 상승 종목이 'RSI 계산 불가'로 A/B 트랙 진입에서 통째로 빠진다.
    """
    try:
        if series is None:
            return None
        # 마지막 봉이 결측(NaN)이면 ewm(adjust=False)이 직전 값을 이월해 '숫자'가 나온다 →
        # 현재 봉 결측을 정상 RSI처럼 보이게 하므로 먼저 막는다(제미나이 최종 리뷰, fail-closed).
        if bool(series.isna().iloc[-1]):
            return None
        delta = series.diff()
        gain = delta.clip(lower=0)
        loss = -delta.clip(upper=0)
        avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
        g = float(avg_gain.iloc[-1])
        l = float(avg_loss.iloc[-1])
    except Exception as e:
        warn_throttled("rsi_calc", f"[RSI계산경고] RSI 계산 예외({type(e).__name__}: {e}) → 진입 보류(fail-closed)")
        return None
    if not (math.isfinite(g) and math.isfinite(l)) or g < 0 or l < 0:
        return None
    if l <= 0:
        # 하락(분모)이 0 → RSI는 수학적으로 100(전부 상승) 또는 50(무변동)이다.
        return 100.0 if g > 0 else 50.0
    rsi = 100.0 - (100.0 / (1.0 + g / l))
    if not is_finite_number(rsi) or not (0.0 <= rsi <= 100.0):
        return None
    return float(rsi)


def _current_prices(tickers) -> dict:
    """여러 종목 현재가를 한 번에(실패 시 개별) 조회. 실패한 종목은 결과에 없다."""
    tickers = [t for t in tickers if t]
    if not tickers:
        return {}
    out = {}
    try:
        res = quote_current_price(list(tickers))
        if isinstance(res, dict):
            for k, v in res.items():
                if is_finite_price(v):
                    out[k] = float(v)
            if out:
                return out
        elif isinstance(res, (int, float)) and len(tickers) == 1:
            if is_finite_price(res):
                return {tickers[0]: float(res)}
    except Exception:
        pass
    for t in tickers:
        try:
            px = quote_current_price(t)
            if is_finite_price(px):
                out[t] = float(px)
        except Exception:
            continue
    return out


def _update_balance_zero_streaks() -> None:
    """잔고 응답에 없던 코인의 '연속 누락 횟수'를 갱신한다(부이 #310).

    수동 전량매도를 인정하는 근거는 ① 응답에 그 코인이 실제로 있었는데 수량 0
    ② 응답에서 '연속 BALANCE_ZERO_CONFIRM회' 떠짐 — 둘 중 하나다. 한 번의 누락(API 일시 누락)으로
    bot_managed_qty·trailing_state를 지우면 손절 감시가 끊긴다.
    """
    if not BALANCE_SNAPSHOT_OK:
        return
    for t in list(BALANCE_MISSING_STREAK.keys()):
        if t in BALANCE_SEEN_TICKERS or t not in bot_managed_qty:
            BALANCE_MISSING_STREAK.pop(t, None)
    for t in list(bot_managed_qty.keys()):
        if t in BALANCE_SEEN_TICKERS or t in BALANCE_PARSE_ERROR_TICKERS:
            continue
        BALANCE_MISSING_STREAK[t] = int(BALANCE_MISSING_STREAK.get(t, 0)) + 1


def balance_zero_confirmed(ticker: str) -> bool:
    """이번 순회 잔고가 '0으로 확정'됐는지(수동청산 동기화 허용 여부)."""
    if not BALANCE_SNAPSHOT_OK:
        return False
    if ticker in BALANCE_SEEN_TICKERS:
        return True
    return int(BALANCE_MISSING_STREAK.get(ticker, 0)) >= BALANCE_ZERO_CONFIRM


def _reset_balance_missing_streaks(reason: str = "") -> None:
    """빈·불완전 잔고 응답에서는 '누락 연속'이 끊긴 것으로 본다(부이 #327).

    누락 → 빈 응답 → 누락을 연속 2회로 합산하면 API 일시 장애만으로 수동청산(bot_managed_qty·
    trailing_state 정리)이 일어나 손절 감시가 끊긴다. 빈/불완전 응답을 만나면 카운트를 0으로 되돌린다.
    """
    if BALANCE_MISSING_STREAK:
        BALANCE_MISSING_STREAK.clear()
        print(f"[잔고연속누락리셋] {reason or '응답 불완전'} → 누락 연속 카운트 초기화"
              f"(수동청산은 연속 {BALANCE_ZERO_CONFIRM}회 확인 필요)")


def _parse_balance_qty(raw):
    """잔고 행의 수량·금액 문자열 → float. 값이 쓸 수 없으면 None.

    통화(KRW)·코인 잔고는 API가 문자열로 준다. 쉼표·앞뒤 공백은 허용하고,
    빈 값·비숫자·bool·NaN·Inf·음수는 '값을 알 수 없음(None)'으로 돌린다(셋톡 큐 #373).
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        s = str(raw).replace(",", "").strip()
    except Exception:
        return None
    if not s:
        return None
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v < 0:
        return None
    return v


BALANCE_CURRENCY_RE = re.compile(r"^[A-Z0-9]{1,10}$")   # 업비트 통화 코드(대문자·숫자,예: BTC·ETH·TRUMP)


def get_all_positions() -> dict:
    """보유 코인. DRY_RUN에서는 실계좌 조회(get_balances) 없이 모의 잔고를 돌려준다.

    지시서 2-2: 평가금액 DUST_MIN_KRW(5,500원) 미만 잔고는 'dust' 표시해 보유 한도·보호목록에서 뺀다.
    현재가를 못 구한 종목은 먼지로 단정하지 않고 그대로 둔다(한도 계산 보수적 유지).
    """
    if not account_access_allowed() or not upbit:
        dust_tickers.clear()
        BALANCE_PARSE_ERROR_TICKERS.clear()
        BALANCE_SEEN_TICKERS.clear()
        BALANCE_MISSING_STREAK.clear()
        return {t: {"qty": float(p["qty"]), "avg_price": float(p["avg_price"])}
                for t, p in dry_run_positions.items() if float(p["qty"]) > 0}
    global BALANCE_SNAPSHOT_OK
    positions = {}
    BALANCE_PARSE_ERROR_TICKERS.clear()
    balances = pyupbit_account_call("잔고조회", upbit.get_balances)
    if not isinstance(balances, list):
        print(f"[잔고경고] get_balances 응답 형식 이상({type(balances).__name__}) → 기존 상태 보존(포지션 정리 안 함)")
        raise RuntimeError("get_balances 응답 형식 이상(목록 아님)")
    # 잔고 응답 방어(부이 #310): 빈 응답·코인 누락은 '잔고 0'이 아니라 '모름'이다.
    # 그대로 수동청산으로 보면 bot_managed_qty·trailing_state가 사라져 손절 감시가 끊긴다.
    rows_valid = [b for b in balances if isinstance(b, dict)]
    mixed_rows = len(rows_valid) != len(balances)   # dict가 아닌 행이 섞인 응답(키링 #336-3)
    BALANCE_SEEN_TICKERS.clear()
    if not rows_valid:
        BALANCE_SNAPSHOT_OK = False
        _reset_balance_missing_streaks("빈 잔고 응답")
        print("[잔고경고] get_balances 빈 응답 → 이번 순회 수동청산 동기화·보유 정리를 건너됨(포지션·추적 보존)")
        return dict(positions)
    if mixed_rows:
        # 키링 #336-3: dict가 아닌 행이 섞인 응답은 '완전한 스냅샷'이 아니다
        #  → 잔고 0 확정·수동청산 금지 + 누락 연속 카운트 초기화(누락 2회로 오인 방지)
        BALANCE_SNAPSHOT_OK = False
        BALANCE_MISSING_STREAK.clear()
        print(f"[잔고경고] get_balances 응답에 dict가 아닌 행 {len(balances) - len(rows_valid)}개 섞임 "
              f"→ 완전 스냅샷 아님(잔고 0 확정·수동청산 동기화 생략, 누락 연속 카운트 초기화)")
    incomplete = bool(mixed_rows)   # 통화 누락·중복·파싱 실패 행이 섞인 응답(부이 #327)
    # 통화 중복 검사(셋톡 큐 #373·키링 #371): 같은 통화 행이 둘 이상이면 어느 값이 실제 잔고인지 알 수 없다.
    #  정상 응답은 통화당 1행이므로 중복은 잘린·섞인 응답의 신호다 → 완전 스냅샷으로 보지 않는다.
    currency_counts = {}
    for b in rows_valid:
        c = str(b.get("currency") or "").strip()
        if c:
            currency_counts[c] = currency_counts.get(c, 0) + 1
    duplicate_currencies = {c for c, n in currency_counts.items() if n > 1}
    if duplicate_currencies:
        incomplete = True
        BALANCE_MISSING_STREAK.clear()
        print(f"[잔고경고] 통화(currency) 중복 행 {sorted(duplicate_currencies)} → 값이 모순된 불완전 응답"
              f"(잔고 0 확정·수동청산 동기화 생략, 누락 연속 카운트 초기화)")
        for c in duplicate_currencies:
            if c != "KRW":
                BALANCE_PARSE_ERROR_TICKERS.add(f"KRW-{c}")
    krw_row_ok = False      # 유효한 KRW(원화) 행이 있는지 = 완전한 계좌 스냅샷의 기준
    parsed_currencies = set()
    for b in rows_valid:
        cur = str(b.get("currency") or "").strip()
        if not cur:
            print(f"[잔고경고] 통화(currency) 누락 잔고 행({b!r}) → 파싱 실패로 기록·기존 상태 보존")
            incomplete = True
            continue
        if cur in parsed_currencies:
            continue    # 중복 통화의 두 번째 행은 위에서 이미 보류 처리(같은 코인을 두 번 계산하지 않음)
        parsed_currencies.add(cur)
        if not BALANCE_CURRENCY_RE.match(cur):
            print(f"[잔고경고] 통화 코드 형식이 비정상({cur!r})인 잔고 행({b!r}) → 파싱 실패로 기록·기존 상태 보존")
            incomplete = True
            if cur != "KRW":
                BALANCE_PARSE_ERROR_TICKERS.add(f"KRW-{cur}")
            continue
        bal = _parse_balance_qty(b.get("balance"))
        lck = _parse_balance_qty(b.get("locked"))
        if cur == "KRW":
            # 예수금 행도 무결성 검사 대상(셋톡 큐 #373). KRW 행이 정상일 때만 완전한 스냅샷으로 본다.
            if bal is None or lck is None:
                print(f"[잔고경고] KRW 잔고 행의 balance·locked 값이 누락·비정상"
                      f"(balance={b.get('balance')!r}, locked={b.get('locked')!r}) → 불완전 스냅샷")
                incomplete = True
            else:
                krw_row_ok = True
            continue
        ticker = f"KRW-{cur}"
        if bal is None or lck is None:
            # balance·locked 누락/비숫자/NaN/Inf/음수 → 이 코인의 잔고를 알 수 없다.
            #  이 코인의 포지션/trailing_state를 지우지 않는다(부이 #267: 비정상 행으로 상태 삭제 금지)
            print(f"[잔고경고] {ticker} 잔고 필드 누락·비정상(balance={b.get('balance')!r}, "
                  f"locked={b.get('locked')!r}) → 이 코인은 보유 계산에서 건너뛰고 기존 포지션·트레일링 상태를 보존")
            BALANCE_PARSE_ERROR_TICKERS.add(ticker)
            incomplete = True
            continue
        qty = bal + lck
        try:
            avg = float(str(b.get("avg_buy_price")).replace(",", "").strip())
        except Exception as e:
            print(f"[잔고경고] {ticker} 평단 파싱 실패({type(e).__name__}: {e}) "
                  f"→ 이 코인은 보유 계산에서 건너뛰고 기존 포지션·트레일링 상태를 보존")
            BALANCE_PARSE_ERROR_TICKERS.add(ticker)
            incomplete = True
            continue
        if not (is_finite_number(qty) and is_finite_price(avg)):
            # NaN·inf 잔고·평단으로 손익/한도를 계산하지 않는다(fail-closed)
            print(f"[잔고경고] {ticker} 잔고·평단 비정상(balance={b.get('balance')!r}, "
                  f"avg={b.get('avg_buy_price')!r}) → 보유 계산에서 제외·기존 상태 보존")
            BALANCE_PARSE_ERROR_TICKERS.add(ticker)
            incomplete = True
            continue
        # 부이 #324: 파싱이 '성공한' 행만 응답에 실제로 있던 코인으로 기록한다.
        # 파싱 실패 코인을 여기에 넣으면 balance_zero_confirmed가 True가 돼 보유 0으로 오인된다(손절 감시 끊김).
        BALANCE_SEEN_TICKERS.add(ticker)
        if qty > 0 and avg > 0:
            positions[ticker] = {"qty": qty, "avg_price": avg}
    if not krw_row_ok:
        # 업비트 /v1/accounts는 전량 매도된 코인을 아예 빼고 준다(정상 0개 정리는 아래 누락 연속 로직이 처리).
        #  그런 '정상적으로 짧은' 응답과 '잘린' 응답을 구분하는 기준이 유효한 KRW 행이다(셋톡 큐 #373).
        #  KRW 행이 없으면 완전 스냅샷으로 보지 않아 수동청산 동기화·잔고 0 확정을 하지 않는다(fail-closed).
        incomplete = True
        print("[잔고경고] 잔고 응답에 유효한 KRW(원화) 행이 없음 → 완전한 계좌 스냅샷으로 보지 않음"
              "(잔고 0 확정·수동청산 동기화 생략)")
    # 부이 #327: 한 행이라도 비었거나 불완전하면 이번 응답으로 '잔고 0'을 확정하지 않는다.
    BALANCE_SNAPSHOT_OK = not incomplete
    if incomplete:
        _reset_balance_missing_streaks("불완전 잔고 응답")
        print("[잔고경고] 이번 응답에 파싱 실패 행이 섞임 → 수동청산 동기화 생략(기존 포지션·추적 보존)")
    prices = _current_prices(list(positions.keys()))
    dust = set()
    for tk, p in positions.items():
        px = prices.get(tk)
        if not px:
            continue
        try:
            value = float(px) * float(p["qty"])
        except Exception:
            continue
        p["eval_krw"] = round(value, 2)
        if value < DUST_MIN_KRW:
            p["dust"] = True
            dust.add(tk)
    dust_tickers.clear()
    dust_tickers.update(dust)
    _update_balance_zero_streaks()   # 응답에서 빠진 코인의 연속 누락 횟수 갱신(부이 #310)
    return positions


def get_krw_cash() -> float:
    """원화 예수금. DRY_RUN에서는 실계좌 조회(get_balance) 없이 모의 예수금을 쓴다.

    값이 비숫자·NaN·Inf·음수면 0으로 낙하시키지 않고 이번 순회를 보류한다(fail-closed).
    0으로 낙하시키면 '예수금 0'으로 오인해 매수만 멈추지만, 음수·NaN을 그대로 쓰면 주문 금액 계산이 깨진다.
    """
    if not account_access_allowed() or not upbit:
        return float(dry_run_cash)
    raw = pyupbit_account_call("예수금조회", upbit.get_balance, "KRW")
    if raw is None or str(raw).strip() == "":
        return 0.0
    cash = _parse_balance_qty(raw)
    if cash is None:
        print(f"[잔고경고] KRW 예수금 값이 비정상({raw!r}) → 주문 금액 계산 불가로 이번 순회 보류")
        raise RuntimeError(f"KRW 예수금 값 비정상({raw!r})")
    return float(cash)


DEFINITE_REJECTION_CODES = {
    "under_min_total_bid", "under_min_total_ask",
    "insufficient_funds_bid", "insufficient_funds_ask",
    "validation_error", "invalid_parameter",
    "invalid_volume_bid", "invalid_volume_ask",
    "invalid_price_bid", "invalid_price_ask",
    "market_does_not_exist",
    "jwt_verification", "expired_access_key", "no_authorization_i_p", "out_of_scope",
    "too_many_requests",   # 429 = 거래소가 요청을 거절해 주문이 생성되지 않음 → 잠금 대신 다음 순회 재시도
}


def is_definite_order_rejection(res) -> bool:
    """거래소가 접수 자체를 거절했음이 명확한 오류 코드일 때만 True. 5xx/일시 오류는 False(잠금 유지)."""
    if not isinstance(res, dict) or not res.get("error"):
        return False
    err = res.get("error")
    name = str(err.get("name") or "").strip().lower() if isinstance(err, dict) else ""
    return name in DEFINITE_REJECTION_CODES


def is_order_ok(res) -> bool:
    return isinstance(res, dict) and "uuid" in res and "error" not in res


# =========================================================================
# 업비트 REST 직접 호출 (identifier 실제 전송·조회)
# =========================================================================
def format_qty(qty) -> str:
    """주문 수량 문자열(소수 8자리). 보유량을 넘지 않도록 내림(truncate)한다."""
    try:
        d = Decimal(str(float(qty))).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
    except Exception:
        return "0"
    txt = format(d, "f")
    if "." in txt:
        txt = txt.rstrip("0").rstrip(".")
    return txt or "0"


def make_intent_id(side: str, ticker: str, tag: str = "") -> str:
    """업비트 identifier(계정 내 유일, 재사용 금지) 생성. 최대 36자로 자른다.

    tag: 손절 매도는 "SL" — 재시작 후 거래소 미체결 복원에서 봇 주문의 성격(손절 여부)을
    identifier만으로도 알아볼 수 있게 한다(큐 지적 2). 일반·절반익절 매도는 기존 `SUB-S-` 규칙 유지.
    """
    side_tag = "B" if side == "buy" else "S"
    if tag == "SL" and side != "buy":
        side_tag = "SL"                      # 손절 매도 → identifier에 `-SL-` 표식
    sym = str(ticker).split("-", 1)[-1]
    return f"SUB-{side_tag}-{sym}-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}"[:36]


def build_order_params(side: str, ticker: str, krw: float = None, qty: float = None,
                       identifier: str = "") -> dict:
    """POST /v1/orders 파라미터. 시장가 매수는 price(원), 매도는 volume(수량)."""
    if side == "buy":
        params = {"market": ticker, "side": "bid", "ord_type": "price",
                  "price": str(int(round(float(krw))))}
    else:
        params = {"market": ticker, "side": "ask", "ord_type": "market",
                  "volume": format_qty(qty)}
    if identifier:
        params["identifier"] = identifier
    return params


def _signed_headers(params: dict) -> dict:
    """JWT 서명 헤더. pyupbit의 서명 헬퍼가 있으면 그대로 써서 호환성을 유지하고, 없으면 직접 만든다."""
    fn = getattr(upbit, "_request_headers", None)
    if callable(fn):
        try:
            headers = fn(params)
            if isinstance(headers, dict) and headers.get("Authorization"):
                return dict(headers)
        except Exception as e:
            print(f"[서명헤더] pyupbit 서명 실패({type(e).__name__}: {e}) → 직접 서명으로 대체")
    try:
        import jwt as _jwt
    except Exception as e:  # PyJWT 미설치
        raise RuntimeError(f"PyJWT가 없어 JWT 서명을 만들 수 없습니다: {e}")
    payload = {"access_key": ACCESS_KEY, "nonce": uuid.uuid4().hex}
    if params:
        query_string = urlencode(params, doseq=True).replace("%5B%5D=", "[]=")
        payload["query_hash"] = hashlib.sha512(query_string.encode()).hexdigest()
        payload["query_hash_alg"] = "SHA512"
    token = _jwt.encode(payload, SECRET_KEY, algorithm="HS256")
    if isinstance(token, bytes):
        token = token.decode("utf-8")
    return {"Authorization": f"Bearer {token}"}


def _request_exceptions() -> tuple:
    """requests 예외 클래스들을 안전하게 모은다(테스트 스텁 requests에는 없을 수 있음)."""
    excs = [OSError]   # 요청 라이브러리 예외는 대개 IOError(OSError)를 상속한다
    for name in ("RequestException", "Timeout", "ConnectionError"):
        cls = getattr(requests, name, None)
        if isinstance(cls, type) and issubclass(cls, BaseException) and cls not in excs:
            excs.append(cls)
    return tuple(excs)


REQUEST_EXCEPTIONS = _request_exceptions()


def _api_sleep(seconds: float) -> None:
    """스로틀·백오프 대기. 테스트에서는 API_SLEEP_FN 교체로 실제 대기를 생략한다."""
    try:
        API_SLEEP_FN(max(0.0, float(seconds)))
    except Exception:
        pass


class ApiThrottle:
    """업비트 계정 API 호출 간격 제한 + 429 쿨다운(간단 스로틀러).

    업비트는 계정 API 호출을 초당 기준으로 제한하고 넘으면 429(too_many_requests)를 돌려준다.
    주문·조회가 한 순회에 몰려 나가므로 호출 사이 최소 간격(기본 0.12초 ≈ 8회/초)을 두고,
    429를 받으면 Retry-After(있으면) 또는 API_RATE_LIMIT_COOLDOWN_SEC 만큼 모든 호출을 쉰다.
    """

    def __init__(self, min_interval: float = None):
        self.min_interval = max(0.0, float(API_MIN_INTERVAL_SEC if min_interval is None else min_interval))
        self._last = 0.0
        self._cooldown_until = 0.0
        self._lock = threading.Lock()

    def wait(self) -> float:
        """다음 호출까지 필요한 시간을 기다리고, 기다린 시간을 돌려준다."""
        with self._lock:
            now = time.monotonic()
            target = max(self._last + self.min_interval, self._cooldown_until)
            delay = max(0.0, target - now)
            self._last = now + delay
        if delay > 0:
            _api_sleep(delay)
        return delay

    def note_rate_limited(self, retry_after=None) -> float:
        """429 응답 후 전역 쿨다운을 건다. 실제로 쉬게 될 시간(초)을 돌려준다."""
        delay = float(API_RATE_LIMIT_COOLDOWN_SEC)
        try:
            if retry_after not in (None, ""):
                delay = max(delay, min(float(API_RETRY_MAX_SLEEP_SEC), float(retry_after)))
        except Exception:
            pass
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, time.monotonic() + delay)
        return delay

    def reset(self) -> None:
        """테스트·수동 복구용 상태 초기화."""
        with self._lock:
            self._last = 0.0
            self._cooldown_until = 0.0


API_THROTTLE = ApiThrottle()


# ── 공개 시세(비계정) 조회: 스로틀 + 세션 재사용 (2026-12-02 제미나이 진단) ─────────────
# 업비트 공개 시세 API도 초당 호출 제한이 있다. 스캔 1회에 후보별 15분봉·1시간봉·호가 조회가
# 몰리면 429(too_many_requests)가 나고, 그때는 후보 판정이 비어 신규 진입이 멈춘다.
# 계정 API(API_THROTTLE)와 별도로 공개 시세 전용 간격·세션을 둔다.
PUBLIC_QUOTE_MIN_INTERVAL_SEC = 0.12   # 공개 시세 호출 최소 간격(≈8회/초)
PUBLIC_QUOTE_THROTTLE = ApiThrottle(PUBLIC_QUOTE_MIN_INTERVAL_SEC)
_QUOTE_SESSION = None
_QUOTE_SESSION_UNAVAILABLE = False


def quote_session():
    """공개 시세용 `requests.Session`(연결·DNS 재사용). 쓸 수 없으면 None → `requests.get` 폴백.

    테스트의 requests 스텁처럼 Session이 없는 환경에서도 동작해야 하므로 지연 생성하고,
    만들 수 없으면 다시 시도하지 않는다(경고 로그도 내지 않는다).
    """
    global _QUOTE_SESSION, _QUOTE_SESSION_UNAVAILABLE
    if _QUOTE_SESSION is not None:
        return _QUOTE_SESSION
    if _QUOTE_SESSION_UNAVAILABLE:
        return None
    factory = getattr(requests, "Session", None)
    if not isinstance(factory, type):
        _QUOTE_SESSION_UNAVAILABLE = True
        return None
    try:
        _QUOTE_SESSION = factory()
    except Exception:
        _QUOTE_SESSION_UNAVAILABLE = True
        return None
    return _QUOTE_SESSION


def public_quote_get(url: str, **kwargs):
    """공개 시세 GET — 호출 간 최소 간격을 지키고 세션을 재사용한다. 429면 1회만 재시도."""
    resp = None
    for attempt in (0, 1):
        PUBLIC_QUOTE_THROTTLE.wait()
        session = quote_session()
        resp = session.get(url, **kwargs) if session is not None else requests.get(url, **kwargs)
        if _response_status(resp) != 429:
            return resp
        # 429는 1차·2차 모두 쿨다운에 누적한다(부이 #426): 2차 429를 그냥 돌려주면
        # 같은 분 안의 다음 호출들이 다시 제한을 맞고, 재시도 직후에도 간격이 회복되지 않는다.
        cooldown = PUBLIC_QUOTE_THROTTLE.note_rate_limited(_retry_after_header(resp))
        if attempt:
            return resp
        print(f"[공개시세제한] 429 응답 → {cooldown:.1f}초 쿨다운 후 1회 재시도({url})")
    return resp


def quote_ohlcv(ticker: str, interval: str, count: int):
    """pyupbit.get_ohlcv 공개 시세 조회 — 호출 간 최소 간격 보장(429 예방)."""
    PUBLIC_QUOTE_THROTTLE.wait()
    return pyupbit.get_ohlcv(ticker, interval=interval, count=count)


def quote_orderbook(ticker: str):
    """pyupbit.get_orderbook 공개 시세 조회 — 호출 간 최소 간격 보장(429 예방)."""
    PUBLIC_QUOTE_THROTTLE.wait()
    return pyupbit.get_orderbook(ticker)


def quote_current_price(ticker_or_list):
    """pyupbit.get_current_price 공개 시세 조회 — 호출 간 최소 간격 보장(429 예방)."""
    PUBLIC_QUOTE_THROTTLE.wait()
    return pyupbit.get_current_price(ticker_or_list)


def _api_error_body(name: str, message: str) -> dict:
    """업비트 오류 응답과 같은 모양의 dict(호출부가 error.name으로 분기한다)."""
    return {"error": {"name": name, "message": message}}


def _response_status(resp) -> int:
    try:
        return int(getattr(resp, "status_code", 200) or 200)
    except Exception:
        return 200


def _retry_after_header(resp):
    headers = getattr(resp, "headers", None)
    try:
        return headers.get("Retry-After") if headers else None
    except Exception:
        return None


def upbit_api_call(method: str, path: str, params: dict = None):
    """업비트 REST를 JWT 서명으로 직접 호출 (identifier 전송·조회 경로).

    - 호출 전 API_THROTTLE로 최소 간격을 지켜 429를 예방한다.
    - 조회(GET)는 429·5xx·네트워크 오류·본문 파싱 실패를 짧은 백오프로 재시도한다(멱등).
    - 주문(POST)·취소(DELETE)는 429(거래소가 요청을 거절한 응답)일 때만 재시도한다.
      타임아웃·연결 끊김·2xx인데 본문을 해석할 수 없는 응답은 '접수 여부 불명'이므로 재전송하지 않고
      예외로 올려 uncertain 잠금을 타게 한다({}로 삼키면 호출부가 '주문 거부'로 오인한다 — 부이 #414).
    - pyupbit은 identifier를 주문에 실을 수 없고 내부에서 예외를 삼키므로 주문·식별자 조회는 이 경로를 쓴다.
    """
    params = {k: v for k, v in (params or {}).items() if v is not None}
    if API_CALL_TRANSPORT is not None:   # 테스트/모의 주입
        return API_CALL_TRANSPORT(str(method).lower(), path, dict(params))
    if not (ACCESS_KEY and SECRET_KEY):
        raise RuntimeError("업비트 API 키(UPBIT_ACCESS_KEY/UPBIT_SECRET_KEY)가 없어 직접 호출할 수 없습니다")
    method = str(method).lower()
    idempotent = method == "get"
    attempts = API_MAX_RETRIES + 1
    url = f"{UPBIT_API_BASE}{path}"
    for attempt in range(attempts):
        if attempt > 0:
            _api_sleep(min(API_RETRY_MAX_SLEEP_SEC, API_BACKOFF_BASE_SEC * (2 ** (attempt - 1))))
        API_THROTTLE.wait()
        headers = _signed_headers(params)   # 요청마다 새 nonce 서명
        headers.setdefault("Accept", "application/json")
        try:
            if method == "get":
                resp = requests.get(url, params=params, headers=headers, timeout=API_REQUEST_TIMEOUT)
            elif method == "delete":
                resp = requests.delete(url, params=params, headers=headers, timeout=API_REQUEST_TIMEOUT)
            else:
                headers.setdefault("Content-Type", "application/json")
                resp = requests.post(url, data=json.dumps(params), headers=headers, timeout=API_REQUEST_TIMEOUT)
        except REQUEST_EXCEPTIONS as e:
            if idempotent and attempt < attempts - 1:
                print(f"[API재시도] {method.upper()} {path} 네트워크 오류({type(e).__name__}: {e}) → "
                      f"재시도 {attempt + 1}/{API_MAX_RETRIES}")
                continue
            raise
        status = _response_status(resp)
        if status == 429:
            delay = API_THROTTLE.note_rate_limited(_retry_after_header(resp))
            if attempt < attempts - 1:
                print(f"[API제한] {method.upper()} {path} 429(호출 제한) → {delay:.2f}초 대기 후 재시도 "
                      f"{attempt + 1}/{API_MAX_RETRIES}")
                continue
            print(f"[API제한] {method.upper()} {path} 429 재시도 한도 초과 → 요청 거절로 처리(중복 전송 없음)")
            return _api_error_body("too_many_requests", "업비트 호출 제한(429) — 재시도 한도 초과")
        if status >= 500:
            if idempotent and attempt < attempts - 1:
                print(f"[API재시도] {method.upper()} {path} 서버오류 {status} → 재시도 {attempt + 1}/{API_MAX_RETRIES}")
                continue
            # 5xx는 주문이 살아 있을 수 있다(접수 여부 불명) → 예외로 올려 uncertain 잠금 경로로 보낸다
            raise RuntimeError(f"업비트 서버 오류 {status}: {path}")
        try:
            body = resp.json()
        except Exception as e:
            if idempotent and attempt < attempts - 1:
                print(f"[API재시도] {method.upper()} {path} 응답 파싱 실패({type(e).__name__}) → "
                      f"재시도 {attempt + 1}/{API_MAX_RETRIES}")
                continue
            print(f"[API파싱오류] {method.upper()} {path} 응답을 JSON으로 해석할 수 없음({type(e).__name__}: {e})")
            if idempotent:
                return {}
            # 주문(POST)·취소(DELETE)는 2xx여도 본문을 못 읽으면 접수 여부 불명이다.
            # {}를 돌려주면 호출부가 '빈 응답=주문 거부'로 오인해 uncertain 잠금 없이 지나간다 → 예외로 올린다(부이 #414).
            raise RuntimeError(f"업비트 {method.upper()} {path} 응답을 JSON으로 해석할 수 없음"
                               f"({type(e).__name__}) — 접수 여부 불명")
        if isinstance(body, dict) and body.get("error"):
            err = body.get("error")
            name = str(err.get("name") or "") if isinstance(err, dict) else str(err)
            print(f"[API오류] {method.upper()} {path} status={status} error={name}")
        return body
    return {}


def _client_accepts_kwarg(method_name: str, kwarg: str) -> bool:
    fn = getattr(upbit, method_name, None)
    if fn is None:
        return False
    try:
        return kwarg in inspect.signature(fn).parameters
    except Exception:
        return False


def _is_real_upbit_client() -> bool:
    """실제 pyupbit 클라이언트인지(테스트 모의 객체와 구분)."""
    try:
        return isinstance(upbit, pyupbit.Upbit)
    except Exception:
        return False


def place_market_order(side: str, ticker: str, krw: float = None, qty: float = None,
                       identifier: str = "") -> dict:
    """시장가 주문 전송. identifier를 실제 요청(POST /v1/orders)에 반드시 싣는다.

    - 클라이언트가 identifier 인자를 지원하면 그대로 넘긴다.
    - 실제 pyupbit 클라이언트는 identifier를 지원하지 않으므로 서명 POST를 직접 호출한다.
    - 테스트 모의 객체(실 클라이언트 아님)는 기존 메서드로 호출한다.
    """
    if upbit is None:
        raise RuntimeError("업비트 클라이언트가 없습니다")
    method_name = "buy_market_order" if side == "buy" else "sell_market_order"
    args = (ticker, float(krw)) if side == "buy" else (ticker, float(qty))
    if identifier and _client_accepts_kwarg(method_name, "identifier"):
        return getattr(upbit, method_name)(*args, identifier=identifier)
    if not _is_real_upbit_client():
        return getattr(upbit, method_name)(*args)
    res = upbit_api_call("post", "/v1/orders",
                         build_order_params(side, ticker, krw=krw, qty=qty, identifier=identifier))
    return res if isinstance(res, dict) else {}


# =========================================================================
# 주문 실행 (접수 → 실제 체결 확인)
# =========================================================================
def execute_buy(ticker: str, krw: float, reason: str = "", est_price: float = 0.0,
                before_qty=None) -> dict:
    """시장가 매수 주문 후 실제 체결을 확인해 반환. 접수만으로는 보유·손익을 갱신하지 않는다.

    before_qty: 주문 직전 보유 수량(체결량 대사 기준). 생략하면 주문 전에 거래소 잔고를 읽어 기록한다.
    주문 상세 조회가 실패해도 이 기준으로 잔고 변화를 대조해 체결 여부를 확정할 수 있다(큐 지적 1).
    """
    out = {"accepted": False, "filled_qty": 0.0, "fill_price": 0.0, "pending_qty": 0.0, "order_no": ""}
    if not is_finite_number(krw) or float(krw) <= 0:
        print(f"[주문거부] {ticker} 매수금액 비정상({krw!r}) → 주문하지 않음")
        return out
    if not is_finite_number(est_price) or float(est_price) <= 0:
        print(f"[주문거부] {ticker} 추정가 비정상({est_price!r}) → 주문하지 않음(NaN 주문 금지)")
        return out
    est_price = float(est_price)
    if is_order_pending(ticker):
        print(f"[중복방지] {ticker} 주문 진행/쿨다운 중({ORDER_COOLDOWN_SEC}초)")
        out["blocked"] = True
        return out
    if ticker in parked_buy_orders:
        # 매도로 자리를 비켜 둔 매수 추적이 살아 있는 코인은 다시 사지 않는다(부이 #310)
        print(f"[매수차단] {ticker} 보존 중인 매수 주문 추적이 있어 신규 매수를 보내지 않음")
        out["blocked"] = True
        return out
    now_str = now_kst().strftime("%H:%M:%S")
    est_qty = (krw / est_price) if est_price > 0 else 0.0

    if DRY_RUN:
        fill_price = float(est_price or 0)
        fill_qty = (krw / fill_price) if fill_price > 0 else 0.0
        print(f"[DRY_RUN] BUY {ticker} {krw:,.0f}원 @{fill_price:,.1f} 가상체결 {fill_qty:.8f} "
              f"(실제 주문·계좌조회 없음)")
        applied = record_fill(ticker, "buy", fill_qty, fill_price, source="DRY_RUN 가상체결")
        count_daily_buy_once({"daily_buy_counted": False}, ticker, "DRY_RUN 가상체결")
        out.update(accepted=True, filled_qty=applied, fill_price=fill_price, pending_qty=0.0,
                   order_no=f"DRY-{int(time.time())}")
        daily_trades.append(f"{now_str} [DRY_RUN] BUY {ticker} {krw:,.0f}원 ({reason})".strip())
        last_order_ts[ticker] = time.time()
        return out

    # ---------- ① 주문 의도 선기록 + 즉시 저장 (API 호출 직전) ----------
    # 저장이 실패하면 StateSaveError가 전파되어 주문은 전송되지 않는다(fail-closed).
    if before_qty is None:
        before_qty = exchange_holding_qty(ticker)   # 체결량 대사 기준 잔고(조회 불가면 None)
    intent_id = make_intent_id("buy", ticker)
    # 같은 코인에 다른 활성 주문(미체결·접수 미확인)이 살아 있으면 pending을 덮어쓰지 않는다(부이 #267).
    if not guard_pending_overwrite(ticker, "buy", intent_id):
        out["blocked"] = True
        return out
    pending_orders[ticker] = {
        "side": "buy", "qty": est_qty, "remaining_qty": est_qty, "filled_qty": 0.0,
        "ts": time.time(), "order_no": "", "price_ref": float(est_price or 0),
        "avg_price": 0.0, "before_qty": before_qty, "reason": reason,
        "status": ORDER_STATUS_SUBMITTING, "intent_id": intent_id,
        "is_stop_loss": False, "stop_loss_counted": False, "daily_buy_counted": False,
        "entry_krw": float(krw),   # 동시위험 B안 계산용 진입 금액 고정
    }
    last_order_ts[ticker] = time.time()
    save_state(today_str_now())
    print(f"[주문의도기록] {ticker} BUY status=submitting 저장 완료(intent={intent_id})")

    try:
        res = place_market_order("buy", ticker, krw=krw, identifier=intent_id)
    except Exception as e:  # 타임아웃·네트워크 오류·응답 유실
        info = pending_orders.setdefault(ticker, {
            "side": "buy", "qty": est_qty, "remaining_qty": est_qty, "filled_qty": 0.0,
            "ts": time.time(), "order_no": "", "price_ref": float(est_price or 0),
            "avg_price": 0.0, "before_qty": before_qty, "reason": reason, "intent_id": intent_id,
            "is_stop_loss": False, "stop_loss_counted": False,
        })
        info["status"] = ORDER_STATUS_UNCERTAIN
        info["error"] = f"{type(e).__name__}: {e}"
        info["uncertain_ts"] = time.time()
        print(f"[주문불확실] BUY {ticker} {krw:,.0f}원: 주문 응답 없음({type(e).__name__}: {e})")
        print(f"[주문불확실] {ticker} 잠금 유지(status=uncertain) - 거래소 미체결/체결/잔고 대사로 "
              f"접수 여부가 확인될 때까지 재주문·한도 슬롯 해제 금지")
        save_state(today_str_now())
        out.update(accepted=False, uncertain=True, pending_qty=est_qty, error=str(e))
        return out
    if is_definite_order_rejection(res):
        # 명시적 사전 거절(거래소 4xx 거절 코드)일 때만 잠금 해제
        print(f"[매수거절] {ticker} 주문 오류 -> {res} → 잠금 해제(pending 제거)")
        pending_orders.pop(ticker, None)
        save_state(today_str_now())
        return out
    if not is_order_ok(res):
        # 응답 본문을 해석할 수 없음 = 접수 여부 불명 → 잠금 유지
        info = pending_orders.get(ticker) or {
            "side": "buy", "qty": est_qty, "remaining_qty": est_qty, "filled_qty": 0.0,
            "ts": time.time(), "order_no": "", "price_ref": float(est_price or 0),
            "avg_price": 0.0, "before_qty": before_qty, "reason": reason, "intent_id": intent_id,
            "is_stop_loss": False, "stop_loss_counted": False,
        }
        info["status"] = ORDER_STATUS_UNCERTAIN
        info["error"] = f"응답 불명: {res}"
        info["uncertain_ts"] = time.time()
        pending_orders[ticker] = info
        print(f"[주문불확실] BUY {ticker}: 응답은 받았으나 uuid를 확인할 수 없음({res}) → 잠금 유지, 계좌 대사로 확인")
        save_state(today_str_now())
        out.update(accepted=False, uncertain=True, pending_qty=est_qty, error=str(res))
        return out
    order_no = str(res.get("uuid", "") or "")
    info = pending_orders.get(ticker) or {
        "side": "buy", "qty": est_qty, "remaining_qty": est_qty, "filled_qty": 0.0,
        "ts": time.time(), "price_ref": float(est_price or 0),
        "avg_price": 0.0, "before_qty": before_qty, "reason": reason, "intent_id": intent_id,
        "is_stop_loss": False, "stop_loss_counted": False,
    }
    info.update(status=ORDER_STATUS_ACCEPTED, order_no=order_no)
    info.pop("error", None)
    pending_orders[ticker] = info
    # 신규 매수는 주문 접수 시점에 1회 집계(지연 체결 확정 시 중복 집계 방지는 daily_buy_counted 플래그)
    count_daily_buy_once(info, ticker, "주문 접수")
    # ---------- ② 주문 응답 수신 직후 즉시 저장 ----------
    save_state(today_str_now())
    daily_trades.append(f"{now_str} BUY {ticker} {krw:,.0f}원 접수 ({reason})".strip())
    out.update(accepted=True, order_no=order_no, pending_qty=est_qty)
    # ---------- ③ 체결 반영 직후 저장은 confirm_pending_order 내부에서 수행 ----------
    return confirm_pending_order(ticker, out=out)


def execute_sell(ticker: str, qty: float, reason: str = "", avg_price: float = 0.0,
                 ref_price: float = 0.0, before_qty=None, is_stop_loss: bool = None,
                 is_half_tp: bool = False) -> dict:
    """시장가 매도 주문 후 실제 체결을 확인해 반환.

    is_stop_loss: 손절 매도면 True. 생략하면 reason에 '손절'이 있는지로 판단한다.
    is_half_tp: 1차(절반) 익절 매도면 True → 지연 체결로 확정돼도 half_sold=True로 넘긴다.
    판단 결과는 pending_orders에 저장되어 지연·부분 체결에서도 상태가 일관되게 갱신된다.
    """
    out = {"accepted": False, "filled_qty": 0.0, "fill_price": 0.0, "pending_qty": 0.0, "order_no": ""}
    try:
        qty = float(qty)
    except Exception:
        return out
    if qty <= 0:
        return out
    stop_loss_flag = bool(is_stop_loss) if is_stop_loss is not None else is_stop_loss_reason(reason)
    half_tp_flag = bool(is_half_tp)
    if not is_finite_number(ref_price):
        ref_price = 0.0
    if not is_finite_number(avg_price):
        avg_price = 0.0
    if has_active_pending_order(ticker, side="sell") or (not stop_loss_flag and is_order_cooldown(ticker)):
        # 부이 #310: 매수 미체결은 매도를 막지 않는다(매도는 '매도 중복'과 쿨다운만 본다).
        print(f"[중복방지] {ticker} 매도 진행/쿨다운 중({ORDER_COOLDOWN_SEC}초)")
        out["blocked"] = True
        return out
    if has_live_buy_pending(ticker):
        # 손절·일반 매도 모두: 같은 코인의 매수 미체결을 '취소 요청 → 종료 확인' 후에만 진행한다.
        # 확인되지 않으면 매수 추적을 보존 목록으로 옮기고 매도를 진행한다(부이 #310: 손절 지연 방지).
        if not cancel_live_buy_before_sell(ticker):
            print(f"[매도진행] {ticker} 매수 취소·종료가 확인되지 않음 → 매수 추적만 보존하고 매도 진행"
                  f"(손절·청산 지연 방지)")
            park_buy_pending(ticker, pending_orders.get(ticker) or {})
            save_state(today_str_now())
    now_str = now_kst().strftime("%H:%M:%S")

    if DRY_RUN:
        fill_price = float(ref_price or avg_price or 0)
        print(f"[DRY_RUN] SELL {ticker} {qty:.8f} @{fill_price:,.1f} 가상체결 (실제 주문·계좌조회 없음)")
        applied = record_fill(ticker, "sell", qty, fill_price, avg_price=avg_price, source="DRY_RUN 가상체결",
                              reason=reason)
        if applied > 0 and stop_loss_flag:
            count_stop_loss_once({"is_stop_loss": True, "stop_loss_counted": False, "reason": reason},
                                 ticker, applied)
        if applied > 0 and half_tp_flag:
            mark_half_sold(ticker)
        out.update(accepted=True, filled_qty=applied, fill_price=fill_price, pending_qty=0.0,
                   order_no=f"DRY-{int(time.time())}")
        daily_trades.append(f"{now_str} [DRY_RUN] SELL {ticker} {qty:.8f} ({reason})".strip())
        last_order_ts[ticker] = time.time()
        return out

    # ---------- ① 주문 의도 선기록 + 즉시 저장 (API 호출 직전) ----------
    intent_id = make_intent_id("sell", ticker, "SL" if stop_loss_flag else "")
    # 같은 코인에 다른 활성 주문이 살아 있으면 매도 pending으로 덮어쓰지 않는다(부이 #267).
    if not guard_pending_overwrite(ticker, "sell", intent_id):
        out["blocked"] = True
        return out
    pending_orders[ticker] = {
        "side": "sell", "qty": qty, "remaining_qty": qty, "filled_qty": 0.0,
        "ts": time.time(), "order_no": "", "price_ref": float(ref_price or 0),
        "avg_price": float(avg_price or 0), "before_qty": before_qty, "reason": reason,
        "status": ORDER_STATUS_SUBMITTING, "intent_id": intent_id,
        "is_stop_loss": stop_loss_flag, "stop_loss_counted": False,
        "is_half_tp": half_tp_flag,
    }
    last_order_ts[ticker] = time.time()
    save_state(today_str_now())
    print(f"[주문의도기록] {ticker} SELL {qty:.8f} status=submitting 저장 완료(intent={intent_id})")

    try:
        res = place_market_order("sell", ticker, qty=qty, identifier=intent_id)
    except Exception as e:  # 타임아웃·네트워크 오류·응답 유실
        info = pending_orders.setdefault(ticker, {
            "side": "sell", "qty": qty, "remaining_qty": qty, "filled_qty": 0.0,
            "ts": time.time(), "order_no": "", "price_ref": float(ref_price or 0),
            "avg_price": float(avg_price or 0), "before_qty": before_qty, "reason": reason,
            "intent_id": intent_id, "is_stop_loss": stop_loss_flag, "stop_loss_counted": False,
            "is_half_tp": half_tp_flag,
        })
        info["status"] = ORDER_STATUS_UNCERTAIN
        info["error"] = f"{type(e).__name__}: {e}"
        info["uncertain_ts"] = time.time()
        print(f"[주문불확실] SELL {ticker} {qty:.8f}: 주문 응답 없음({type(e).__name__}: {e})")
        print(f"[주문불확실] {ticker} 잠금 유지(status=uncertain) - 거래소 미체결/체결/잔고 대사로 "
              f"접수 여부가 확인될 때까지 재주문·한도 슬롯 해제 금지")
        save_state(today_str_now())
        out.update(accepted=False, uncertain=True, pending_qty=qty, error=str(e))
        return out
    if is_definite_order_rejection(res):
        # 명시적 사전 거절(거래소 4xx 거절 코드)일 때만 잠금 해제
        print(f"[매도거절] {ticker} 주문 오류 -> {res} → 잠금 해제(pending 제거)")
        pending_orders.pop(ticker, None)
        save_state(today_str_now())
        return out
    if not is_order_ok(res):
        # 응답 본문을 해석할 수 없음 = 접수 여부 불명 → 잠금 유지
        info = pending_orders.get(ticker) or {
            "side": "sell", "qty": qty, "remaining_qty": qty, "filled_qty": 0.0,
            "ts": time.time(), "order_no": "", "price_ref": float(ref_price or 0),
            "avg_price": float(avg_price or 0), "before_qty": before_qty, "reason": reason,
            "intent_id": intent_id, "is_stop_loss": stop_loss_flag, "stop_loss_counted": False,
            "is_half_tp": half_tp_flag,
        }
        info["status"] = ORDER_STATUS_UNCERTAIN
        info["error"] = f"응답 불명: {res}"
        info["uncertain_ts"] = time.time()
        pending_orders[ticker] = info
        print(f"[주문불확실] SELL {ticker}: 응답은 받았으나 uuid를 확인할 수 없음({res}) → 잠금 유지, 계좌 대사로 확인")
        save_state(today_str_now())
        out.update(accepted=False, uncertain=True, pending_qty=qty, error=str(res))
        return out
    order_no = str(res.get("uuid", "") or "")
    info = pending_orders.get(ticker) or {
        "side": "sell", "qty": qty, "remaining_qty": qty, "filled_qty": 0.0,
        "ts": time.time(), "price_ref": float(ref_price or 0),
        "avg_price": float(avg_price or 0), "before_qty": before_qty, "reason": reason,
        "intent_id": intent_id, "is_stop_loss": stop_loss_flag, "stop_loss_counted": False,
        "is_half_tp": half_tp_flag,
    }
    info.update(status=ORDER_STATUS_ACCEPTED, order_no=order_no)
    info.pop("error", None)
    pending_orders[ticker] = info
    # ---------- ② 주문 응답 수신 직후 즉시 저장 ----------
    save_state(today_str_now())
    daily_trades.append(f"{now_str} SELL {ticker} {qty:.8f} 접수 ({reason})".strip())
    out.update(accepted=True, order_no=order_no, pending_qty=qty)
    # ---------- ③ 체결 반영 직후 저장은 confirm_pending_order 내부에서 수행 ----------
    return confirm_pending_order(ticker, before_qty=before_qty, out=out)


# =========================================================================
# 매도 감시 / 신규 매수
# =========================================================================
consecutive_price_failures = 0


def _tp1_pct_of(st: dict) -> float:
    """trailing_state에 진입 시 고정된 1차 익절 기준(ATR 기반). 없거나 비정상이면 기본 3.0%."""
    raw = st.get("tp1_pct") if isinstance(st, dict) else None
    try:
        val = float(raw) if raw is not None else float(FIRST_TAKE_PROFIT_PCT)
    except Exception:
        val = float(FIRST_TAKE_PROFIT_PCT)
    if not is_finite_number(val) or val <= 0:
        val = float(FIRST_TAKE_PROFIT_PCT)
    return max(float(TP1_MIN_PCT), min(float(TP1_MAX_PCT), val))


def ema_series(values, length: int) -> list:
    """EMA 시리즈(초기값 = 첫 length개 단순평균). 앞부분은 None이며 길이는 입력과 같다."""
    if length <= 0:
        return []
    try:
        vals = [float(v) for v in values]
    except Exception:
        return []
    if len(vals) < length or any(not is_finite_number(v) for v in vals):
        return []
    out = [None] * len(vals)
    prev = sum(vals[:length]) / float(length)
    out[length - 1] = prev
    alpha = 2.0 / (length + 1.0)
    for i in range(length, len(vals)):
        prev = (vals[i] - prev) * alpha + prev
        out[i] = prev
    return out


def _ema_running(values, length: int) -> list:
    """첫 값을 시드로 하는 지수평활 EMA(이력이 짧은 두 번째 EMA용 — Zero Lag 식 보존)."""
    if length <= 0 or not values:
        return []
    try:
        vals = [float(v) for v in values]
    except Exception:
        return []
    if any(not is_finite_number(v) for v in vals):
        return []
    alpha = 2.0 / (length + 1.0)
    out = [vals[0]]
    prev = vals[0]
    for v in vals[1:]:
        prev = (v - prev) * alpha + prev
        out.append(prev)
    return out


def zerolag_ema(values, length: int) -> list:
    """Zero Lag EMA = 2×EMA(series) − EMA(EMA(series)) (매정 트레이더 전략집 방식)."""
    first = ema_series(values, length)
    if not first:
        return []
    valid = [v for v in first if v is not None]
    second = _ema_running(valid, length)
    if not second or len(second) != len(valid):
        return []
    offset = len(first) - len(valid)
    second_full = [None] * len(first)
    for i, v in enumerate(second):
        second_full[offset + i] = v
    return [None if (a is None or b is None) else (2.0 * a - b) for a, b in zip(first, second_full)]


def compute_zerolag_macd(closes) -> dict:
    """Zero Lag MACD(12/26/12): macd = ZL_EMA12 − ZL_EMA26, signal = ZL_EMA(macd,12), hist = macd − signal."""
    try:
        vals = [float(c) for c in closes]
    except Exception:
        return {}
    if any(not is_finite_number(v) for v in vals):
        return {}
    fast = zerolag_ema(vals, ZL_MACD_FAST)
    slow = zerolag_ema(vals, ZL_MACD_SLOW)
    if not fast or not slow:
        return {}
    macd = [None if (f is None or s is None) else (f - s) for f, s in zip(fast, slow)]
    macd_valid = [m for m in macd if m is not None]
    if len(macd_valid) < ZL_MACD_SIGNAL + 3:
        return {}
    sig_valid = zerolag_ema(macd_valid, ZL_MACD_SIGNAL)
    if not sig_valid or len(sig_valid) != len(macd_valid):
        return {}
    offset = len(macd) - len(macd_valid)
    signal = [None] * len(macd)
    for i, v in enumerate(sig_valid):
        signal[offset + i] = v
    hist = [None if (m is None or s is None) else (m - s) for m, s in zip(macd, signal)]
    return {"macd": macd, "signal": signal, "hist": hist}


def zerolag_macd_entry_ok(closes) -> tuple[bool, str]:
    """확정봉([-2]) 모멘텀 필터: hist[-2] > hist[-3](상향 전환) 또는 macd[-2] < 0(과열 아님)."""
    try:
        vals = [float(c) for c in closes]
    except Exception:
        return True, "계산불가-기존로직폴백"
    if len(vals) < ZL_MACD_MIN_BARS:
        return True, f"데이터부족({len(vals)}봉<{ZL_MACD_MIN_BARS})-기존로직폴백"
    state = compute_zerolag_macd(vals)
    hist = state.get("hist") or []
    macd = state.get("macd") or []
    if len(hist) < 3 or len(macd) < 3 or hist[-2] is None or hist[-3] is None or macd[-2] is None:
        return True, "확정봉부족-기존로직폴백"
    hist_up = hist[-2] > hist[-3]
    not_overheated = macd[-2] < 0.0
    reason = (f"hist[-2]={hist[-2]:+.6f} vs hist[-3]={hist[-3]:+.6f}"
              f"({'상향' if hist_up else '하향'}), macd[-2]={macd[-2]:+.6f}"
              f"({'과열아님' if not_overheated else '과열'})")
    return bool(hist_up or not_overheated), reason


def _ohlc_lists(df):
    """DataFrame 또는 테스트용 리스트 스텁에서 (high, low, close) 리스트를 꺼낸다."""
    highs = [float(v) for v in list(df["high"])]
    lows = [float(v) for v in list(df["low"])]
    closes = [float(v) for v in list(df["close"])]
    return highs, lows, closes


def compute_atr14(bars, period: int = ATR_PERIOD):
    """Wilder ATR(14). bars=[{"high","low","close"}...] 오래된→최신. 불가능하면 None."""
    if not isinstance(bars, list) or len(bars) < period + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        try:
            h = float(bars[i]["high"])
            l = float(bars[i]["low"])
            pc = float(bars[i - 1]["close"])
        except Exception as e:
            warn_throttled("atr14", f"[ATR계산경고] 봉 데이터 해석 실패({type(e).__name__}: {e}) → ATR 미사용(기존 기준 유지)")
            return None
        if not (is_finite_number(h) and is_finite_number(l) and is_finite_number(pc)):
            return None
        if h <= 0 or l <= 0 or h < l:
            return None
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < period:
        return None
    atr = sum(trs[:period]) / float(period)
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / float(period)
    return atr


def atr_take_profit_pct(bars, entry_price):
    """ATR(14) 기반 1차 익절(%): ATR/진입가×100 × 2.5를 2.0~5.0%로 클램프. 불가능하면 None."""
    atr = compute_atr14(bars)
    if atr is None or not is_finite_price(entry_price):
        return None
    atr_pct = (atr / float(entry_price)) * 100.0
    if not is_finite_number(atr_pct) or atr_pct <= 0:
        return None
    return max(TP1_MIN_PCT, min(TP1_MAX_PCT, round(atr_pct * TP1_ATR_MULT, 2)))


def upbit_entry_strategy_check(df, entry_price) -> tuple[bool, float, str]:
    """매정 전략 필터(업비트 15분봉): (진입 허용, 1차 익절 %, 사유).

    - 봉 부족·계산 불가 → 기존 로직으로 폴백(진입 허용) — df 조회 자체의 실패는 호출부에서 이미 fail-closed
    - ATR 계산 불가 → 1차 익절 3.0% 폴백
    - 확정봉 통일(B안): ATR(14)은 진행 중인 봉(iloc[-1])을 빼고 확정봉까지만으로 계산한다.
      Zero Lag MACD는 hist[-2]/macd[-2] = 확정봉 값을 쓴다(지표가 causal이라 -1봉에 영향받지 않음).
    """
    fallback_tp1 = float(FIRST_TAKE_PROFIT_PCT)
    try:
        highs, lows, closes = _ohlc_lists(df)
    except Exception as e:
        print(f"[진입보류-ZLMACD] OHLCV 파싱 실패({type(e).__name__}: {e}) → fail-closed(매수 보류)")
        return False, fallback_tp1, "OHLCV파싱실패"
    ok, reason = zerolag_macd_entry_ok(closes)
    if not ok:
        print(f"[진입제외-ZLMACD] 확정봉 모멘텀 미충족({reason}) → 떨어지는 칼날 회피로 매수 보류")
        return False, fallback_tp1, "ZLMACD미충족"
    bars = [{"high": h, "low": l, "close": c} for h, l, c in zip(highs[:-1], lows[:-1], closes[:-1])]
    tp1 = atr_take_profit_pct(bars, entry_price)
    if tp1 is None:
        tp1 = fallback_tp1
    return True, float(tp1), reason


def lock_breakeven_floor(st: dict) -> float:
    """1차 익절 확정 순간 트레일링 바닥을 최소 +0.3%(본절 이상)로 고정한다(본절 잠금·B안)."""
    try:
        prev = float(st.get("trail_floor"))
    except Exception:
        prev = None
    if prev is None or not is_finite_number(prev) or prev <= -900.0:
        prev = float(BEP_LOCK_PCT)
    floor = max(prev, float(BEP_LOCK_PCT))
    st["trail_floor"] = floor
    print(f"[본절잠금] {st.get('ticker', '')} 트레일링 바닥 {floor:+.2f}% 고정(잔여 수량은 최소 본전 이상 청산)")
    return floor


def is_finite_number(x) -> bool:
    """NaN·inf·문자 오류를 걸러내는 숫자 검증."""
    try:
        return math.isfinite(float(x))
    except Exception:
        return False


def is_finite_price(x) -> bool:
    """'쓸 수 있는 시세'인지: 유한한 숫자이고 0보다 크다.

    NaN은 모든 비교가 False라서 NaN 시세로 손절·트레일링·시간청산 판단이 통째로 건너뛰어진다(fail-open).
    시세가 이상하면 판단을 멈추고 실패 카운터만 올린다(fail-closed).
    """
    if not is_finite_number(x):
        return False
    return float(x) > 0


_WARN_THROTTLE_TS = {}


def warn_throttled(key: str, msg: str, interval: float = 600.0) -> None:
    """같은 진단 경고를 interval 초에 1회만 출력한다(종목·순회 반복 호출에서 로그 스팸 방지).

    조용히 삼키던 예외를 알리되, 30초 순회 × 20종목처럼 반복되는 자리에서도 로그를 불리지 않게 한다.
    """
    now = time.time()
    if now - float(_WARN_THROTTLE_TS.get(key, 0.0) or 0.0) < interval:
        return
    _WARN_THROTTLE_TS[key] = now
    print(msg)


def rotate_log_if_needed(path) -> None:
    """로그·기록 파일이 LOG_MAX_BYTES를 넘으면 .1~.N 백업으로 돌리고 새 파일로 시작한다.

    `open(..., "a")`로 무한 누적되던 jsonl 기록의 디스크 폭증을 막는다(2026-12-02).
    실패해도 기록을 막지 않는다(경고만 남기고 원래 파일에 계속 쓴다).
    """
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
        print(f"[로그로테이션] {p.name} 크기 {int(LOG_MAX_BYTES)}B 초과 → .1 백업(최대 {int(LOG_BACKUPS)}개 유지)")
    except Exception as e:
        print(f"[로그로테이션경고] {p}: {type(e).__name__}: {e} (기록은 계속)")


def note_quote_failure(ticker: str, why: str = "") -> int:
    """시세 조회 연속 실패 카운터 증가.

    보유 종목 0개인 날에도 스캔 루프에서 호출되어 MAX_QUOTE_FAILURES 도달 시 신규 매수를 막는다
    (기존에는 보유 종목 루프 안에서만 올라가 보유 0개이면 영원히 0이었다).
    """
    global consecutive_price_failures
    consecutive_price_failures += 1
    if consecutive_price_failures >= MAX_QUOTE_FAILURES:
        print(f"[시세경고] {ticker} 시세 조회 연속 {consecutive_price_failures}회 실패"
              f"{f'({why})' if why else ''} → 신규 매수 중단")
    return consecutive_price_failures


def note_quote_success() -> None:
    """정상 시세를 받으면 연속 실패 카운터를 초기화한다."""
    global consecutive_price_failures
    consecutive_price_failures = 0


def quote_failure_should_stop(ticker: str, why: str = "") -> bool:
    """시세 실패를 기록하고, 연속 실패가 한도에 닿았으면 True(남은 후보 순회 즉시 중단).

    실패 한도에 닿았는데도 다음 후보로 계속 넘어가면 쓸 수 없는 시세로 후보를 계속 훑기만 한다.
    네트워크·API 장애 상황에서는 스캔 자체를 멈추는 편이 안전하다(큐 지적 3).
    """
    if note_quote_failure(ticker, why) >= MAX_QUOTE_FAILURES:
        print(f"[매수중단] 시세 조회 연속 {consecutive_price_failures}회 실패 → 남은 후보 순회 즉시 중단")
        return True
    return False


def has_live_buy_pending(ticker: str) -> bool:
    """같은 코인에 '살아있는 매수' 미체결/잠금이 있는지.

    pending_orders는 코인 1개당 1개 항목이라, 매도 pending이 매수 pending 자리를 덮어쓰면
    나중에 체결된 매수가 미관리 포지션으로 남는다(부이 지적 1).
    """
    info = pending_orders.get(ticker)
    if not isinstance(info, dict) or normalize_order_side(info.get("side")) != "buy":
        return False
    if float(info.get("remaining_qty", 0) or 0) > 0:
        return True
    return str(info.get("status") or "") in LOCKED_STATUSES


def pending_is_active(info) -> bool:
    """pending 항목이 '살아있는 주문'(미체결 잔량 또는 접수 미확인 잠금)인지 판단한다."""
    if not isinstance(info, dict):
        return False
    try:
        remain = float(info.get("remaining_qty", 0) or 0)
    except Exception:
        remain = 0.0
    if not is_finite_number(remain):
        remain = 0.0
    if remain > 1e-12:
        return True
    return str(info.get("status") or "") in LOCKED_STATUSES


def park_buy_pending(ticker: str, info=None) -> bool:
    """매도로 pending 자리를 비워야 할 때 '살아있는 매수 추적'을 보존 목록으로 옮긴다(부이 #310).

    pending_orders는 코인당 1건이라 매도가 자리를 쓰면 매수 추적이 사라진다. 그렇다고 매도를
    보류하면 손절이 나가지 못해 손실이 무제한이 된다. 매수 추적은 parked_buy_orders로 옮겨
    계속 대사하고(reconcile_parked_buy_orders), 매도는 진행한다.
    """
    if info is None:
        info = pending_orders.get(ticker)
    if not isinstance(info, dict) or normalize_order_side(info.get("side")) != "buy":
        return False
    info = dict(info)
    info["side"] = "buy"   # bid 등으로 기록된 매수도 내부 표기(sell)로 통일(부이 #324)
    parked_buy_orders[ticker] = info
    pending_orders.pop(ticker, None)
    print(f"[매수추적보존] {ticker} 매도 진행을 위해 매수 추적을 보존 목록으로 이동"
          f"(uuid={info.get('order_no') or '미확인'}, 잔량={info.get('remaining_qty')}, "
          f"status={info.get('status')}) → 매도 후에도 체결 대사를 계속")
    return True


def guard_pending_overwrite(ticker: str, side: str, intent_id: str) -> bool:
    """같은 코인의 활성 pending_orders를 신규 주문으로 덮어쓰지 않게 가드한다(부이 #267·#310).

    pending_orders는 코인당 1건만 담을 수 있으므로, 다른 주문(uuid/intent_id)이 살아 있는데
    새 주문을 등록하면 앞 주문의 체결 추적이 사라진다. True=진행 가능, False=차단(기존 추적 보존).

    부이 #310: 매도(손절·익절·긴급청산)는 '살아있는 매도 추적'만 막는다.
    - 매수 추적이 살아 있으면 매도 전 대사(cancel_live_buy_before_sell)가 먼저 취소·종료를 확인하고,
      확인되지 않은 매수는 park_buy_pending()으로 보존한 뒤 매도를 진행한다(손절 지연이 더 큰 위험).
    - 같은 코인에 active sell pending이 이미 살아 있으면 중복 매도이므로 반드시 막는다.
    """
    info = pending_orders.get(ticker)
    if not pending_is_active(info):
        return True
    prev_intent = str(info.get("intent_id") or "")
    if prev_intent and intent_id and prev_intent == intent_id:
        return True
    prev_side = normalize_order_side(info.get("side"))
    if side == "sell":
        if prev_side == "buy":
            park_buy_pending(ticker, info)
            print(f"[매도진행] {ticker} 활성 매수 추적은 보존 → 매도 주문 계속")
            return True
        if prev_side == "sell":
            print(f"[매도중복차단] {ticker} 이미 살아있는 매도 추적이 있습니다"
                  f"(uuid={info.get('order_no') or '미확인'}, intent={prev_intent or '없음'}, "
                  f"status={info.get('status')}, 잔량={info.get('remaining_qty')}) → 중복 매도 주문을 보내지 않음")
            return False
        # 부이 #324: side가 bid/빈 값/알 수 없는 값이면 '매도'로 단정하지 않는다 → 매도 차단 대상 아님
        print(f"[매도진행-방향미분류] {ticker} 기존 주문의 side={info.get('side')!r}를 매도로 단정하지 않음 "
              f"(uuid={info.get('order_no') or '미확인'}, 잔량={info.get('remaining_qty')}) → 매도 진행·기존 추적은 수동 대사")
        return True
    print(f"[주문차단-덮어쓰기방지] {ticker} 이미 활성 {info.get('side')} 주문 추적이 있습니다"
          f"(uuid={info.get('order_no') or '미확인'}, intent={prev_intent or '없음'}, "
          f"status={info.get('status')}, 잔량={info.get('remaining_qty')}) "
          f"→ 신규 {side} 주문을 보내지 않고 기존 추적을 보존")
    return False


def parked_release_allowed(info: dict, rows, still_open, balance_ok: bool) -> tuple[bool, str]:
    """보존 매수 추적을 자동으로 해제해도 되는지 판정한다(부이 #337-1·키링 #336-2).

    자동 해제(추적 삭제)는 아래가 '모두' 확인될 때만 허용한다:
      ① 잔고 대사 성공(balance_ok) ② 주문번호 확인 ③ 거래소 미체결 목록에 없음(rows 조회 성공·still_open 아님)
    2시간이 지났다는 이유만으로는 절대 지우지 않는다(fail-closed) — 손절 감시에서 빼지는 일을 막는다.
    """
    if rows is None:
        return False, "거래소 미체결 목록 조회 실패"
    if still_open:
        return False, "같은 종목의 활성 매수가 거래소 미체결 목록에 있음"
    if not balance_ok:
        return False, "바로 앞 잔고 대사 실패"
    if not str((info or {}).get("order_no") or "").strip():
        return False, "주문번호(uuid) 미확인"
    return True, "잔고 대사 성공·미체결 없음·주문번호 확인"


def reconcile_parked_buy_orders() -> int:
    """매도 때문에 보존 목록으로 옮긴 매수 주문의 체결을 계속 대사한다(부이 #310).

    - 주문조회로 잔량 0(체결·취소 완료) 또는 거부가 확인되면 체결분만 반영하고 보존 목록에서 제거(즉시 save_state)
    - 미체결 목록에 남아 있거나 확인 불가면 보존 유지(체결량을 모르는 채 버리지 않는다)
    - 30분 넘게 확정할 수 없으면 [수동대사필요] 경고(10분 1회)
    - status=uncertain이 2시간 넘고 계좌 미체결에도 없으면 [보존만료해제]로 슬롯 반환(무한 점유 방지)
    반환: 이번에 종료 정리한 건수
    """
    done = 0
    for ticker in list(parked_buy_orders.keys()):
        info = parked_buy_orders.get(ticker)
        if not isinstance(info, dict):
            parked_buy_orders.pop(ticker, None)
            continue
        order_no = str(info.get("order_no") or "").strip()
        qty = float(info.get("qty", 0) or 0)
        q = query_upbit_order(order_no, "buy", qty, float(info.get("price_ref", 0) or 0)) if order_no else None
        if q is not None:
            remain = q.get("remaining_qty")
            filled_total = q.get("filled_qty")
            state = str(q.get("state") or "")
            remain_zero = (remain is not None and is_finite_number(remain) and float(remain) <= 0)
            if remain_zero or state in ("done", "cancel"):
                already = float(info.get("filled_qty", 0) or 0)
                new_fill = max(0.0, float(filled_total or 0) - already) if is_finite_number(filled_total) else 0.0
                if new_fill > 0:
                    fill_px = q.get("fill_price") if is_finite_price(q.get("fill_price")) \
                        else float(info.get("price_ref", 0) or 0)
                    record_fill(ticker, "buy", new_fill, float(fill_px), source="보존 매수추적 대사")
                parked_buy_orders.pop(ticker, None)
                done += 1
                # 부이 #324: 체결을 반영(또는 추적을 정리)한 직후 바로 저장해
                # 재시작 시 같은 체결을 다시 반영(이중 집계)하지 않게 한다.
                save_state(today_str_now())
                print(f"[보존매수대사] {ticker} 매수 주문 종료(state={state or '잔량 0'}, 추가 체결 {new_fill:.8f}) "
                      f"→ 보존 추적 정리")
                continue
            if q.get("cancel_pending") or (remain is not None and is_finite_number(remain) and float(remain) > 0):
                print(f"[보존매수대사] {ticker} 매수 미체결이 아직 살아 있음(state={state or 'wait'}, 잔량 {remain}) "
                      f"→ 보존 유지(다음 순회 재확인)")
                continue
        rows = fetch_open_orders()
        still_open = None
        balance_ok = False   # 바로 앞 잔고 대사 성공 여부(자동 해제 판정 입력·부이 #337-1)
        if rows is not None:
            still_open = any(str(r.get("uuid", "") or "").strip() == order_no
                             for r in rows if isinstance(r, dict))
            if still_open:
                print(f"[보존매수대사] {ticker} 계좌 미체결에 매수 주문({order_no})이 남아 있음 → 보존 유지(다음 순회 재확인)")
                continue
            ok, applied = reconcile_closed_order_with_balance(ticker, info)
            balance_ok = bool(ok)
            if ok:
                parked_buy_orders.pop(ticker, None)
                done += 1
                # 부이 #324: 잔고 대사로 체결을 확정한 경우도 즉시 저장(재시작 이중 반영 방지)
                save_state(today_str_now())
                print(f"[보존매수대사] {ticker} 계좌 미체결 없음 + 잔고 대사로 종료 확인(추가 체결 {applied:.8f}) "
                      f"→ 보존 추적 정리")
                continue
        age = time.time() - float(info.get("ts", 0) or 0)
        # 부이 #337-1·키링 #336-2: 2시간이 지나도 자동 pop하지 않는다(손절 감시 이탈 방지).
        if (str(info.get("status") or "") == ORDER_STATUS_UNCERTAIN and age > PARKED_UNCERTAIN_MAX_SEC
                and rows is not None and still_open is False):
            allowed, why = parked_release_allowed(info, rows, still_open, balance_ok=balance_ok)
            if allowed:
                parked_buy_orders.pop(ticker, None)
                done += 1
                save_state(today_str_now())
                print(f"[보존매수대사] {ticker} 2시간 경과·{why} → 보존 추적 정리(추가 체결 0 확인)")
                continue
            if not info.get("manual_reconcile_required"):
                info["manual_reconcile_required"] = True
                info["manual_reconcile_since"] = time.time()
                save_state(today_str_now())
                print(f"⚠️ [수동대사이관] {ticker} status=uncertain {age / 3600.0:.1f}시간 경과했지만 자동 해제하지 않음"
                      f"({why}) → 보존 추적 유지(슬롯 점유·동일 종목 재매수 차단) · 거래소 주문내역 수동 확인 필요"
                      f"(uuid={order_no or '미확인'}, 잔량={info.get('remaining_qty')})")
            else:
                # 10분에 1회만 반복 경고(매 순회 스팸 방지)
                last_warn = float(info.get("warned_uncertain_ts", 0) or 0)
                if time.time() - last_warn >= RECONCILE_WARN_INTERVAL_SEC:
                    info["warned_uncertain_ts"] = time.time()
                    print(f"⚠️ [수동대사필요] {ticker} 보존 매수 추적이 {age / 3600.0:.1f}시간째 미확정({why})"
                          f" → 슬롯 점유·재매수 차단 유지 · 거래소 주문내역 확인 필요(uuid={order_no or '미확인'})")
            continue
        if age > PENDING_STALE_SEC * 2:
            # 부이 #324: 30분 경과 경고가 30초 순회마다 반복되지 않게 10분에 1회만 출력
            last_warn = float(info.get("warned_uncertain_ts", 0) or 0)
            if time.time() - last_warn >= RECONCILE_WARN_INTERVAL_SEC:
                info["warned_uncertain_ts"] = time.time()
                print(f"⚠️ [수동대사필요] {ticker} 보존한 매수 주문의 체결 여부를 확정할 수 없음"
                      f"(uuid={order_no or '미확인'}, {int(age / 60)}분 경과) → 거래소 주문내역 확인 필요"
                      f"({int(RECONCILE_WARN_INTERVAL_SEC // 60)}분마다 1회 경고)")
            else:
                print(f"[보존매수대사] {ticker} 수동 대사 대기 중(체결 미확정·{int(age / 60)}분 경과) → 보존 유지")
        else:
            print(f"[보존매수대사] {ticker} 체결 여부 확인 불가 → 보존 유지(다음 순회 재대사)")
    return done



def cancel_live_buy_before_sell(ticker: str) -> bool:
    """손절·긴급 매도 전에 같은 코인의 매수 미체결을 취소하고 '종료'를 확인한다.

    - 취소 요청만 보내고 매도로 넘어가지 않는다. 주문조회 또는 계좌 미체결 목록으로
      잔량 0(취소·전량체결·거절)을 확인해야 True를 돌려준다.
    - 확인되지 않으면 False → 호출부는 매도를 보류하고 기존 매수 추적을 그대로 보존한다
      (추적을 잃으면 나중에 체결된 매수가 손절·트레일링 없이 방치된다).
    """
    if not has_live_buy_pending(ticker):
        return True
    info = pending_orders.get(ticker) or {}
    buy_uuid = str(info.get("order_no") or "").strip()
    if DRY_RUN:
        pending_orders.pop(ticker, None)
        print(f"[손절우선] {ticker} DRY_RUN 가상 매수 잠금 정리 후 매도 진행")
        return True
    if not buy_uuid:
        print(f"[손절보류] {ticker} 매수 주문번호 미확인(status={info.get('status')}) "
              f"→ 취소·종료 확인 불가, 매도 보류(추적 보존·수동 대사 필요)")
        return False
    u = get_upbit()
    if u is None:
        print(f"[손절보류] {ticker} 업비트 클라이언트 없음 → 매수 미체결 취소 확인 불가, 매도 보류")
        return False
    try:
        pyupbit_account_call("매수취소", u.cancel_order, buy_uuid, retry=False)
        print(f"[손절우선] {ticker} 기존 매수 미체결({buy_uuid}) 취소 요청")
    except Exception as ce:
        print(f"[손절우선] {ticker} 매수 미체결({buy_uuid}) 취소 요청 실패({type(ce).__name__}: {ce}) "
              f"→ 종료 여부를 계좌로 확인")
    q = query_upbit_order(buy_uuid, "buy", float(info.get("qty", 0) or 0), float(info.get("price_ref", 0) or 0))
    if q is None:
        # pyupbit 개별조회가 비면 identifier(서명 GET /v1/order)로 상태를 확인한다
        row = query_order_by_intent(str(info.get("intent_id") or ""))
        if isinstance(row, dict) and str(row.get("uuid", "") or ""):
            _qty_r, remain_r, filled_r = order_row_volume(row)
            state_r = str(row.get("state") or "")
            if state_r in ("wait", "watch", "cancel_wait"):
                # cancel_wait은 취소 요청만 접수된 진행중 상태 → 아직 종료가 아니다(큐 지적 1)
                print(f"[매도보류] {ticker} 매수 미체결({buy_uuid})이 아직 살아 있음(state={state_r}) → 매도 보류(추적 보존)")
                return False
            q = {"filled_qty": filled_r, "fill_price": 0.0,
                 "remaining_qty": 0.0 if state_r in ("done", "cancel") else remain_r,
                 "state": state_r, "source": f"identifier 조회({state_r})"}
    if q is None:
        rows = fetch_open_orders()
        if rows is None:
            print(f"[손절보류] {ticker} 매수 미체결({buy_uuid}) 상태 확인 불가(조회 실패) → 매도 보류(추적 보존)")
            return False
        still_open = any(str(r.get("uuid", "") or "").strip() == buy_uuid for r in rows if isinstance(r, dict))
        if still_open:
            print(f"[손절보류] {ticker} 매수 미체결({buy_uuid})이 계좌에 아직 남아 있음 → 매도 보류(추적 보존)")
            return False
        # 주문 상세 조회가 실패한 상태에서 '목록에 없음'만으로는 체결량을 알 수 없다.
        # 잔고 변화(주문 전 잔고 대비)로 종료를 확정할 때만 추적을 정리하고, 아니면 재대사 유지(큐 지적 1).
        ok, applied_bal = reconcile_closed_order_with_balance(ticker, info)
        if not ok:
            print(f"[매도보류] {ticker} 매수 미체결({buy_uuid})이 목록에 없지만 체결량 미확인 "
                  f"(주문조회 실패·잔고 대사 불가) → 추적 보존, 다음 순회에서 재대사")
            return False
        pending_orders.pop(ticker, None)
        save_state(today_str_now())
        print(f"[손절우선] {ticker} 매수 미체결 종료 확정(잔고 대사·추가 체결 {applied_bal:.8f}) → 추적 정리 후 매도 진행")
        return True
    remain = q.get("remaining_qty")
    if q.get("cancel_pending"):
        # cancel_wait: 취소가 끝나지 않았으므로 한 번 더 기다린다(잔량 0으로 보지 않음)
        print(f"[손절보류] {ticker} 매수 미체결({buy_uuid}) 취소 진행중(state=cancel_wait, 잔량 {remain}) "
              f"→ 매도 보류(추적 보존)")
        return False
    if remain is not None and is_finite_number(remain) and float(remain) > 0:
        print(f"[손절보류] {ticker} 매수 미체결 잔량 {float(remain):.8f}이 남아 있음 → 매도 보류(추적 보존)")
        return False
    # 종료 확인: 부분체결분만 반영하고 매수 추적을 정리한다(이후 매도 pending이 이 자리를 쓴다)
    filled_now = 0.0
    if is_finite_number(q.get("filled_qty")):
        filled_now = max(0.0, float(q.get("filled_qty")) - float(info.get("filled_qty", 0) or 0))
    if filled_now > 0:
        fill_px = q.get("fill_price") if is_finite_price(q.get("fill_price")) else float(info.get("price_ref", 0) or 0)
        record_fill(ticker, "buy", filled_now, float(fill_px), source="손절전 매수취소 대사")
    pending_orders.pop(ticker, None)
    save_state(today_str_now())
    print(f"[손절우선] {ticker} 매수 미체결 종료 확인(잔량 0) → 추적 정리 후 매도 진행")
    return True


def _resolve_trail_floor(st: dict) -> float:
    """트레일링 청산 바닥을 계산하고 상태(trailing_state[ticker]["trail_floor"])에 영구 저장한다.

    - +6% 이상 급등 코인은 고점 대비 -2.5%(넓은 여유)를 쓰되 바닥이 +4.5% 아래로 내려가지 않는다.
    - 저장된 바닥보다 낮아지지 않게 max()로 누적 → 재시작(상태 파일 복원) 후에도 청산 기준이 후퇴하지 않는다.
    - 고점이 +6% 미만이면 -999(비활성) 센티넬을 쓰고, 유효한 바닥이 이미 저장돼 있으면 그 값을 유지한다.
    """
    peak = float(st.get("peak_pnl", 0.0) or 0.0)
    if not math.isfinite(peak):
        peak = 0.0   # NaN 고점이면 트레일링 바닥 계산이 통째로 무력화된다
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
    # 1차 익절 후 본절 잠금(B안): half_sold 이후에는 바닥이 +0.3% 아래로 내려가지 않는다
    if st.get("half_sold"):
        if trail_floor <= -900.0 or not is_finite_number(trail_floor):
            trail_floor = float(BEP_LOCK_PCT)
        trail_floor = max(trail_floor, float(BEP_LOCK_PCT))
        st["trail_floor"] = trail_floor
    return trail_floor


def _resolve_trailing_stop_price(st: dict, avg_price: float) -> float:
    """트레일링 청산 기준을 '실제 원화 가격'으로 계산·저장한다(지시서 4-2).

    - 후보가 = 평단 × (1 + trail_floor%) 를 업비트 원화 호가 단위로 **내림(floor)**
    - 저장된 값과 비교해 max()로 강제 → 재시작(상태 파일 복원) 후에도 청산 기준이 낮아지지 않음
    - 비활성(바닥 -999) 또는 평단 미상이면 기존 저장값을 그대로 돌려준다(0원이면 미설정)
    - 1차 익절(half_sold) 이후에는 본절 잠금 +0.3%가 최소 하한이다(매정 전략집 B안).
    """
    floor_pct = _resolve_trail_floor(st)
    try:
        avg = float(avg_price or 0)
    except Exception:
        avg = 0.0
    if not math.isfinite(avg):
        avg = 0.0
    prev = 0.0
    try:
        prev = float(st.get("trailing_stop_price") or 0)
    except Exception:
        prev = 0.0
    if not math.isfinite(prev):
        prev = 0.0
    if not math.isfinite(floor_pct):
        floor_pct = -999.0
    if avg <= 0 or floor_pct <= -900.0:
        return prev
    cand = floor_to_upbit_tick(round(avg * (1.0 + floor_pct / 100.0), 8))
    stop = max(prev, cand) if prev > 0 else cand
    st["trailing_stop_price"] = round(float(stop), 4)
    return st["trailing_stop_price"]


# ---------------------------------------------------------------------------
# 청산 계획: 1시간봉 ATR(14) → -1R 손절 / +2R 목표 / 최대 4시간 (2026-12-02 교체)
# ---------------------------------------------------------------------------
# 기존 60분 시간청산 2갈래(무탄력정리·추세유예)·기회비용회전·1차 익절·트레일링 청산은 폐지했다.
# 폐지 근거: 같은 진입신호에 45분 회전 청산을 붙이면 -38,378원, ATR/2R/4시간 구조는 +169,061원
# (42일·50건·승률 54.0%·PF 3.56·MDD 1.96% — tmp/backtest_20261202/strategy_search/REPORT2.md).


def compute_atr_1h_pct(ticker: str, ref_price=None, df=None) -> float | None:
    """1시간봉 ATR(14)을 가격 대비 %로 돌려준다(확정봉만 사용). 못 구하면 None.

    백테스트 E2와 같은 정의: ATR(14, 1h) / 진입가 × 100.
    - 진행 중인 마지막 1시간봉은 빼고 '확정봉'만 쓴다(기존 진입 지표 확정봉 규칙과 같은 이유).
    - ref_price(진입가·평단)가 정상이 아니면 마지막 확정봉 종가를 기준으로 쓴다.
    - 봉 부족·파싱 실패·ATR 0 은 None → 호출부는 기존 손절률 폴백(R_PCT_FALLBACK)을 쓴다.
    """
    try:
        bars_df = df if df is not None else quote_ohlcv(ticker, "minute60", ATR_1H_PERIOD + 6)
    except Exception as e:
        warn_throttled(f"atr1h:{ticker}", f"[ATR1H경고] {ticker} 1시간봉 조회 실패({type(e).__name__}: {e}) "
                                          f"→ 이번에는 기존 손절률 폴백")
        return None
    try:
        highs = [float(v) for v in list(bars_df["high"])]
        lows = [float(v) for v in list(bars_df["low"])]
        closes = [float(v) for v in list(bars_df["close"])]
    except Exception as e:
        warn_throttled(f"atr1h-parse:{ticker}", f"[ATR1H경고] {ticker} 1시간봉 해석 실패({type(e).__name__}: {e}) "
                                                  f"→ 이번에는 기존 손절률 폴백")
        return None
    if len(closes) < ATR_1H_PERIOD + 2:
        return None
    bars = [{"high": h, "low": l, "close": c}
            for h, l, c in zip(highs[:-1], lows[:-1], closes[:-1])]
    atr = compute_atr14(bars, ATR_1H_PERIOD)
    if atr is None or not is_finite_number(atr) or atr <= 0:
        return None
    base = float(ref_price) if is_finite_price(ref_price) else float(closes[-2])
    if not is_finite_price(base):
        return None
    pct = (atr / base) * 100.0
    if not is_finite_number(pct) or pct <= 0:
        return None
    return pct


def clamp_r_pct(atr_pct) -> float:
    """ATR% → 손절폭 R%로 바꾸고 상하한(R_PCT_MIN~R_PCT_MAX)을 적용한다."""
    try:
        raw = float(atr_pct) * ATR_STOP_MULT
    except Exception:
        return float(R_PCT_FALLBACK)
    if not is_finite_number(raw) or raw <= 0:
        return float(R_PCT_FALLBACK)
    return round(max(float(R_PCT_MIN), min(float(R_PCT_MAX), raw)), 2)


def build_exit_plan(ticker: str, ref_price=None, df=None) -> dict | None:
    """진입 시점의 청산 계획(-1R/+2R)을 1시간봉 ATR로 만든다. ATR을 못 구하면 None."""
    atr_pct = compute_atr_1h_pct(ticker, ref_price, df=df)
    if atr_pct is None:
        return None
    r_pct = clamp_r_pct(atr_pct)
    return {"r_pct": r_pct, "atr_1h_pct": round(float(atr_pct), 2), "target_r": float(TARGET_R_MULT),
            "clamped": abs(r_pct - round(float(atr_pct) * ATR_STOP_MULT, 2)) > 1e-9}


def ensure_exit_plan(ticker: str, avg_price, st: dict = None, allow_fetch: bool = True) -> dict:
    """포지션의 청산 계획(r_pct·목표·보유 기준 시각)을 확정한다 — 신규 진입·기존 포지션 마이그레이션 공용.

    - st["r_pct"]가 유효하면 그대로 쓴다(진입 시 1h ATR로 고정한 값 — 재시작해도 후퇴·변경 없음).
    - 없으면(규칙 교체 전 기존 포지션, 상태 파일에 r_pct 없음) 1시간봉 ATR(14)을 조회해 계산·저장하고
      `[청산이관]` 로그를 1회 남긴다.
    - ATR을 끝내 못 구하면 기존 손절률(2.5%)로 폴백한다(1R 기준으로만 사용, 저장하지 않아 다음 순회에 재시도).
    - 보유 기준 시각(hold_base_ts): 규칙 교체로 이관된 포지션이 이미 4시간을 넘겼으면 이관 시점부터
      4시간을 다시 준다 — 배포 직후 기존 보유를 곧바로 시장가 청산하지 않기 위한 1회성 장치다.
    반환: {"r_pct", "target_pct", "source", "atr_pct", "hold_base_ts"}
    """
    st = st if isinstance(st, dict) else {}
    r_pct = None
    try:
        cur_r = float(st.get("r_pct"))
        if is_finite_number(cur_r) and float(R_PCT_MIN) <= cur_r <= float(R_PCT_MAX):
            r_pct = cur_r
    except Exception:
        r_pct = None
    # r_pct가 없던 포지션 = 규칙 교체 전 포지션(이관 대상). ATR 계산 성공·폴백과 무관하게
    # '이관'으로 보고, 이미 4시간을 넘겼으면 새 4시간을 준다(배포 직후 시장가 투매 방지).
    migrated = r_pct is None
    atr_pct = st.get("atr_1h_pct") if is_finite_number(st.get("atr_1h_pct")) else None
    if r_pct is None:
        plan = build_exit_plan(ticker, avg_price) if allow_fetch else None
        if plan is not None:
            r_pct = float(plan["r_pct"])
            atr_pct = plan["atr_1h_pct"]
            st["r_pct"] = r_pct
            st["atr_1h_pct"] = atr_pct
            st["exit_source"] = "atr"
            if not st.get("exit_plan_logged"):
                print(f"[청산이관] {ticker} 기존 포지션 → 1h ATR {atr_pct:.2f}% · 손절 -{r_pct:.2f}% / "
                      f"목표 +{r_pct * TARGET_R_MULT:.2f}%(+2R) / 최대 {MAX_HOLD_SEC // 3600}시간 시간청산")
                st["exit_plan_logged"] = True
        else:
            r_pct = float(R_PCT_FALLBACK)
            st["exit_source"] = "fallback"
            if not st.get("exit_fallback_logged"):
                print(f"[청산이관] {ticker} 1h ATR 계산 불가 → 기존 손절률 -{r_pct:.2f}%로 임시 적용"
                      f"(다음 순회에 ATR 재시도)")
                st["exit_fallback_logged"] = True

    now_ts = time.time()
    try:
        entered = float(st.get("entered_at"))
    except Exception:
        entered = 0.0
    if not is_finite_number(entered) or entered <= 0:
        entered = now_ts
        st["entered_at"] = now_ts
    try:
        hold_base = float(st.get("hold_base_ts"))
    except Exception:
        hold_base = 0.0
    if not is_finite_number(hold_base) or hold_base <= 0:
        hold_base = entered
        if migrated and (now_ts - hold_base) >= MAX_HOLD_SEC:
            hold_base = now_ts
            print(f"[청산이관] {ticker} 이미 {(now_ts - entered) / 60.0:.0f}분 보유(4시간 초과) → "
                  f"이관 시점부터 {MAX_HOLD_SEC // 3600}시간 시간청산을 새로 적용")
        st["hold_base_ts"] = hold_base
    return {"r_pct": float(r_pct), "target_pct": round(float(r_pct) * TARGET_R_MULT, 2),
            "target_r": float(TARGET_R_MULT), "source": st.get("exit_source") or "",
            "atr_pct": atr_pct, "hold_base_ts": float(hold_base)}


def monitor_positions(managed_positions: dict):
    now_str = now_kst().strftime("%H:%M:%S")
    for ticker, pos in list(managed_positions.items()):
        if has_active_pending_order(ticker, side="sell"):
            continue
        try:
            cur_raw = quote_current_price(ticker)
        except Exception as e:
            note_quote_failure(ticker, f"시세 예외 {type(e).__name__}")
            print(f"[시세경고] {ticker} 시세 조회 예외({type(e).__name__}: {e}) → 손절·청산 판단 건너뜀"
                  f"(보유 유지·실패 {consecutive_price_failures}/{MAX_QUOTE_FAILURES})")
            continue
        if not is_finite_price(cur_raw):
            # NaN·inf·0은 비교가 전부 False라 손절이 사라진다 → 판단 건너뛰고 실패 카운터만 올린다
            note_quote_failure(ticker, f"현재가 {cur_raw!r}")
            print(f"[시세경고] {ticker} 현재가 비정상({cur_raw!r}) → 손절·청산 판단 건너뜀"
                  f"(보유 유지·실패 {consecutive_price_failures}/{MAX_QUOTE_FAILURES})")
            continue
        note_quote_success()
        cur = float(cur_raw)
        qty = float(pos["qty"])
        if qty <= 0:
            continue
        avg = float(pos["avg_price"] or 0)
        if not is_finite_price(avg):
            print(f"[시세경고] {ticker} 평단가 비정상({pos['avg_price']!r}) → 손절·청산 판단 건너뜀(수동 확인 필요)")
            note_quote_failure(ticker, "평단가 비정상")
            continue
        pnl = ((cur - avg) / avg) * 100 if avg > 0 else 0.0
        if not is_finite_number(pnl):
            note_quote_failure(ticker, "손익률 계산 불가")
            continue
        st = trailing_state.setdefault(ticker, {"half_sold": False, "peak_pnl": pnl, "entered_at": time.time()})
        if "entered_at" not in st:
            st["entered_at"] = time.time()
        if not is_finite_number(st.get("peak_pnl")):
            st["peak_pnl"] = pnl
        if pnl > st["peak_pnl"]:
            st["peak_pnl"] = pnl

        plan = ensure_exit_plan(ticker, avg, st)
        r_pct = float(plan["r_pct"])
        target_pct = float(plan["target_pct"])
        elapsed = max(0.0, time.time() - float(plan["hold_base_ts"]))

        # +1R 이상 도달 시 본절(+0.5%) 잠금 활성화 — +5% 이상 수익권에서 마이너스로 손절되는 억울한 역전 방지
        if (not st.get("breakeven_locked")) and st["peak_pnl"] >= r_pct:
            st["breakeven_locked"] = True
            print(f"🔒 {ticker} +1R(+{r_pct:.2f}%) 도달(고점 {st['peak_pnl']:+.2f}%) → "
                  f"본절잠금(+{BREAK_EVEN_LOCK_PCT:.2f}%) 활성화")

        be_tag = f" [본절잠금+{BREAK_EVEN_LOCK_PCT:.1f}%]" if st.get("breakeven_locked") else ""
        print(f"[{now_str}] [보유] {ticker} | 평단 {avg:,.1f} | 현재 {cur:,.1f} "
              f"({pnl:+.2f}%, 고점 {st['peak_pnl']:+.2f}%){be_tag} | 손절 -{r_pct:.2f}%(1R) / "
              f"목표 +{target_pct:.2f}%(2R) | {elapsed / 60.0:.0f}분/{MAX_HOLD_SEC // 60}분")

        def _sell(sell_qty: float, why: str, half_tp: bool = False) -> dict:
            return execute_sell(ticker, sell_qty, reason=why, avg_price=avg,
                                ref_price=float(cur), before_qty=pos["qty"], is_half_tp=half_tp)

        # ① 손절(-1R): 진입 시 고정한 1시간봉 ATR 손절폭 이탈 → 전량 매도
        if pnl <= -r_pct:
            print(f"🛑 {ticker} 손절(-1R -{r_pct:.2f}%) 이탈({pnl:+.2f}%) -> 전량 매도")
            res = _sell(qty, f"손절 -1R {pnl:+.2f}%")
            # 손절 집계는 execute_sell/confirm_pending_order가 '첫 확인 체결'에서 1회만 한다
            if res["filled_qty"] <= 0 and res.get("accepted"):
                print(f"[손절지연] {ticker} 손절 주문 미체결 → 잔량 추적하며 첫 체결 시 1회 집계")
            continue

        # ①-b 본절잠금(+0.5%): +1R 달성 후 되돌림 시 최소 본절(+0.5%)에서 전량 방어 매도
        if st.get("breakeven_locked") and pnl <= BREAK_EVEN_LOCK_PCT:
            print(f"🔒 {ticker} 본절잠금(+{BREAK_EVEN_LOCK_PCT:.2f}%) 이탈({pnl:+.2f}%) -> 전량 매도")
            _sell(qty, f"본절잠금 +{BREAK_EVEN_LOCK_PCT:.2f}% ({pnl:+.2f}%)")
            continue

        # ② 목표(+2R): 진입가 + 2×손절폭 → 전량 매도
        if pnl >= target_pct:
            print(f"🎯 {ticker} 목표 +2R(+{target_pct:.2f}%) 도달({pnl:+.2f}%) -> 전량 매도")
            res = _sell(qty, f"목표익절 +2R {pnl:+.2f}%")
            # 체결이 확인된 경우에만 30분 재진입 잠금: 주문이 거절·미체결인데 잠그면
            # 팔지도 못한 코인을 30분간 다시 공략하지 못한다.
            if res.get("filled_qty", 0) > 0:
                note_profit_exit(ticker)
            elif res.get("accepted"):
                print(f"[목표익절지연] {ticker} 목표익절 주문 미체결 → 잔량 추적(체결 전에는 재진입 잠금 없음)")
            continue

        # ③ 시간청산: 최대 4시간 보유 후 청산(E2)
        if elapsed >= MAX_HOLD_SEC:
            print(f"⏱️ {ticker} 시간청산(4시간 경과 {elapsed / 60.0:.0f}분, {pnl:+.2f}%) -> 전량 매도")
            res = _sell(qty, f"시간청산-4h {pnl:+.2f}%")
            # 2026-12-02(원석님 승인): 시간청산이 '순손실'로 끝난 코인은 24시간 재진입 금지에 등록한다.
            #  손절(-1R)은 count_stop_loss_once가 쿨다운을 걸지만 시간청산은 그 경로를 지나지 않아
            #  180초 뒤 같은 코인을 다시 사는 연속 손실이 열려 있었다. 즉시 체결이면 지금 걸고,
            #  지연·부분 체결이면 pending에 표시해 첫 체결 확인 때 1회 걸린다.
            if time_exit_is_loss(pnl):
                if res.get("filled_qty", 0) > 0:
                    note_time_exit_loss_cooldown(ticker, pnl)
                elif res.get("accepted") or res.get("uncertain"):
                    info = pending_orders.get(ticker)
                    if isinstance(info, dict):
                        info["time_exit_loss"] = True
                        info["time_exit_loss_pct"] = float(pnl)
                        print(f"[시간청산손실지연] {ticker} 손실 시간청산 주문 미체결 → 잔량 추적, 첫 체결 확인 시 "
                              f"{int(STOP_LOSS_COOLDOWN_SEC // 3600)}시간 재진입 금지 적용")
            continue

        if not st.get("exit_wait_logged"):
            print(f"[청산대기] {ticker} -{r_pct:.2f}% 손절 / +{target_pct:.2f}% 목표 / "
                  f"{MAX_HOLD_SEC // 60}분 시간청산 (보유 {elapsed / 60.0:.0f}분)")
            st["exit_wait_logged"] = True


def is_us_open_volatility_window(now_kst: datetime | None = None) -> bool:
    """미장 개장 전후(23:00~00:30 KST) 비트코인 급변동 시간대 여부."""
    now = now_kst or get_kst_now()
    return now.hour == 23 or (now.hour == 0 and now.minute < 30)


def btc_cooldown_remaining(now_ts: float = None) -> float:
    """BTC 급락 쿨다운 남은 시간(초). 0이면 쿨다운 아님."""
    now_ts = time.time() if now_ts is None else float(now_ts)
    try:
        until = float(btc_cooldown_until or 0.0)
    except Exception:
        return 0.0
    if not is_finite_number(until):
        return 0.0
    return max(0.0, until - now_ts)


def btc_cooldown_active(now_ts: float = None) -> bool:
    """지금이 BTC 급락 쿨다운 구간인지(알트 신규 매수 차단)."""
    return btc_cooldown_remaining(now_ts) > 0


def _btc_15m_change_pct(df) -> float | None:
    """BTC 15분봉 변화율(%). 진행봉과 직전 확정봉 중 더 낙폭이 큰 값을 돌려준다(급락 방어 우선).

    데이터가 부족하거나 비정상이면 None(쿨다운 판단 보류 — 기존 is_btc_panic의 fail-closed 차단은 따로 동작).
    """
    try:
        if df is None or len(df) < 1:
            return None
        pcts = []
        for idx in (-1, -2):
            if len(df) < abs(idx):
                continue
            try:
                o = float(df["open"].iloc[idx])
                c = float(df["close"].iloc[idx])
            except Exception:
                continue
            if not (is_finite_price(o) and is_finite_price(c)):
                continue
            pcts.append(((c - o) / o) * 100.0)
        return min(pcts) if pcts else None
    except Exception as e:
        warn_throttled("btc15m", f"[BTC쿨다운경고] 15분봉 변동률 계산 예외({type(e).__name__}: {e}) → 쿨다운 판단 보류")
        return None


def check_btc_crash_cooldown(now_ts: float = None) -> float:
    """BTC 15분봉이 -1.5% 이하로 급락한 것이 확인되면 20분 쿨다운을 걸고 남은 시간(초)을 돌려준다(3순위).

    쿨다운 중에도 보유 포지션의 손절·익절·시간청산 매도는 monitor_positions 경로라 그대로 허용된다.
    """
    global btc_cooldown_until
    now_ts = time.time() if now_ts is None else float(now_ts)
    remaining = btc_cooldown_remaining(now_ts)
    if remaining > 0:
        return remaining
    try:
        df15 = quote_ohlcv("KRW-BTC", "minute15", 3)
    except Exception as e:
        print(f"[BTC쿨다운] BTC 15분봉 조회 실패({type(e).__name__}: {e}) → 쿨다운 판단 보류")
        return 0.0
    pct = _btc_15m_change_pct(df15)
    if pct is None:
        return 0.0
    if pct <= BTC_CRASH_COOLDOWN_PCT:
        btc_cooldown_until = now_ts + BTC_COOLDOWN_SEC
        print(f"[BTC쿨다운] BTC 15분봉 {pct:+.2f}% ≤ {BTC_CRASH_COOLDOWN_PCT:.1f}% 급락 확인 → "
              f"{BTC_COOLDOWN_SEC // 60}분간 알트 신규 매수 차단(보유 손절·익절 매도는 정상)")
        try:
            save_state(today_str_now())
        except StateSaveError:
            raise
        return float(BTC_COOLDOWN_SEC)
    return 0.0


def is_btc_panic(threshold_pct: float = BTC_PANIC_1H_PCT) -> tuple[bool, float]:
    """KRW-BTC 1시간봉 또는 15분봉이 급락 중이면 True 반환."""
    try:
        has_valid_btc_data = False
        df = quote_ohlcv("KRW-BTC", "minute60", 2)
        if df is not None and len(df) >= 1:
            o = float(df["open"].iloc[-1])
            c = float(df["close"].iloc[-1])
            if o > 0:
                has_valid_btc_data = True
                pct_1h = ((c - o) / o) * 100.0
                if pct_1h <= threshold_pct:
                    return True, pct_1h
        df15 = quote_ohlcv("KRW-BTC", "minute15", 2)
        if df15 is not None and len(df15) >= 1:
            o15 = float(df15["open"].iloc[-1])
            c15 = float(df15["close"].iloc[-1])
            if o15 > 0:
                has_valid_btc_data = True
                pct_15m = ((c15 - o15) / o15) * 100.0
                if pct_15m <= BTC_PANIC_15M_PCT:
                    return True, pct_15m
        if not has_valid_btc_data:
            print("[BTC방어] BTC 시세 데이터 없음 → fail-closed 신규 매수 보류")
            return True, 0.0
        return False, 0.0
    except Exception as e:
        warn_throttled("btc_panic", f"[BTC방어경고] BTC 급락 판단 예외({type(e).__name__}: {e}) → fail-closed 신규 매수 보류")
        return True, 0.0


def analyze_1h_regime(ticker: str) -> tuple[bool, float]:
    """1시간봉을 1회 조회해 (20EMA 위 상승추세 여부, 변동성 기반 주문비율 1.0/0.5/0.0) 반환.

    계산은 **확정된 1시간봉만**(마지막 진행 중인 봉 `[-1]` 제외, `[-2]`까지)으로 한다(2026-12-01 보완).
    진행 중인 봉은 분 단위로 20EMA·변동폭이 흔들려 장중 추세 판정이 뒤집히므로,
    20EMA·추세·변동성을 모두 확정봉 기준으로 계산한다.
    데이터가 부족하면 (False, 0.0) = fail-closed(신규 매수 보류)로 처리한다.
    """
    try:
        # 형성 중 봉 1개를 버리고도 확정봉 20개를 확보하기 위해 21봉 이상 조회한다
        df_1h = quote_ohlcv(ticker, "minute60", 31)
        if df_1h is None:
            return False, 0.0
        closes = df_1h["close"]
        if len(closes) < 21:
            return False, 0.0
        closed_close = closes.iloc[:-1]          # 진행 중인 마지막 봉 제외 → 확정봉만
        if len(closed_close) < 20:
            return False, 0.0
        ema20 = float(closed_close.ewm(span=20, adjust=False).mean().iloc[-1])
        last_confirmed = float(closed_close.iloc[-1])
        if not (is_finite_price(ema20) and is_finite_price(last_confirmed)):
            return False, 0.0
        uptrend = last_confirmed > ema20

        # 최근 확정 1시간 변동폭 vs 직전 24시간 평균 변동폭(모두 확정봉 기준)
        highs = df_1h["high"].iloc[:-1]
        lows = df_1h["low"].iloc[:-1]
        opens = df_1h["open"].iloc[:-1]
        ranges = (highs - lows) / opens.replace(0, float("nan"))
        cur_range = float(ranges.iloc[-1])
        avg_range = float(ranges.iloc[-25:-1].mean()) if len(ranges) >= 25 else float(ranges.iloc[:-1].mean())
        vol_scale = 1.0
        if avg_range > 0 and cur_range == cur_range:
            ratio = cur_range / avg_range
            if ratio > 3.0:
                vol_scale = 0.0
            elif ratio > 2.0:
                vol_scale = 0.5
        return uptrend, vol_scale
    except Exception as e:
        warn_throttled("trend_1h", f"[추세판단경고] {ticker} 1시간봉 추세 계산 예외"
                                   f"({type(e).__name__}: {e}) → 진입 보류(fail-closed)")
        return False, 0.0


def is_downtrend_bounce_ready(df_15m, rsi_now: float | None) -> bool:
    """하락장 보조 트랙(B): 확정봉 15분봉 RSI 35 이하→상승 전환 + 직전 확정봉 고가 회복 + 거래량 동반 시만 50% 소액 진입.

    rsi_now는 호출부에서 확정봉(iloc[-2])까지로 계산한 RSI다. 진행 중인 봉(iloc[-1])은 보지 않는다(3순위 B안).
    RSI를 계산할 수 없으면(None) 비교 자체가 성립하지 않으므로 진입하지 않는다(fail-closed).
    """
    if rsi_now is None:
        return False
    if len(df_15m) < 27:
        return False
    rsi_prev = calc_wilder_rsi(df_15m["close"].iloc[:-2], 14)   # 확정봉(-2) 바로 전 봉(-3)의 RSI
    if rsi_prev is None:
        return False
    if not (rsi_prev <= 35.0 and rsi_now > rsi_prev):
        return False
    prev_high = float(df_15m["high"].iloc[-2])      # 확정봉 고가
    cur_price = float(df_15m["close"].iloc[-2])     # 확정봉 종가(직전봉 고가 회복 확인)
    if prev_high <= 0 or cur_price < prev_high:
        return False
    vol_avg = float(df_15m["volume"].iloc[-7:-2].mean())   # 확정봉 이전 5봉 평균
    cur_vol = float(df_15m["volume"].iloc[-2])              # 확정봉 거래량
    prev_vol = float(df_15m["volume"].iloc[-3])
    return vol_avg <= 0 or max(cur_vol, prev_vol) >= vol_avg


def is_uptrend_pullback_ready(df_15m, rsi_now: float | None) -> tuple[bool, float]:
    """상승 주도 코인(A)의 건강한 눌림 반등 확인(확정봉 기준).

    직전 확정봉(iloc[-2]) 종가가 최근 2시간(확정봉 포함 8봉, iloc[-9:-1]) 고점 대비 -0.8%~-3.5% 눌림 +
    그 전 봉보다 하락 멈춤 + RSI 62 이하. 진행 중인 봉(iloc[-1])은 계산에서 뺀다(3순위 B안).
    RSI가 None(계산 불가·NaN)이면 진입하지 않는다(fail-closed).
    """
    if rsi_now is None:
        return False, 0.0
    if len(df_15m) < 10 or rsi_now > RSI_PULLBACK_MAX:
        return False, 0.0
    recent_high = float(df_15m["high"].iloc[-9:-1].max())
    cur_price = float(df_15m["close"].iloc[-2])
    prev_close = float(df_15m["close"].iloc[-3])
    if recent_high <= 0 or cur_price <= 0:
        return False, 0.0
    pullback_pct = ((cur_price - recent_high) / recent_high) * 100.0
    if not (PULLBACK_MIN_PCT <= pullback_pct <= PULLBACK_MAX_PCT):
        return False, pullback_pct
    if cur_price < prev_close:
        return False, pullback_pct
    return True, pullback_pct


def get_orderbook_metrics(ticker: str) -> dict | None:
    """호가창 지표를 한 번의 조회로 모은다(스프레드·1~5호가 잔량·1~3호가 매도 원화잔량).

    - spread_pct: 최우선 매도/매수 스프레드(%)
    - ask_qty_5 / bid_qty_5: 매도·매수 1~5호가 잔량 합(코인 수량) → 거대 매도벽(불균형) 판단
    - ask_krw_3: 매도 1~3호가 원화 잔량 합 → 주문 금액 대비 호가 깊이(3배 슬리피지 방어) 판단
    조회 실패·비정상 응답은 None(fail-closed: 호가를 모르면 신규 진입하지 않는다).
    """
    try:
        ob = quote_orderbook(ticker)
        if isinstance(ob, list) and ob:
            ob = ob[0]
        if not isinstance(ob, dict):
            return None
        units = ob.get("orderbook_units") or []
        if not isinstance(units, list) or len(units) < 5:
            # 5호가 미만(불완전 응답)으로는 1~5호가 잔량·3호가 깊이를 오판하므로 fail-closed
            return None
        ask = float(units[0].get("ask_price", 0) or 0)
        bid = float(units[0].get("bid_price", 0) or 0)
        if ask <= 0 or bid <= 0:
            return None
        ask_qty_5 = 0.0
        bid_qty_5 = 0.0
        ask_krw_3 = 0.0
        for i, u in enumerate(units[:5]):
            if not isinstance(u, dict):
                return None
            ap = float(u.get("ask_price", 0) or 0)
            asz = float(u.get("ask_size", 0) or 0)
            bsz = float(u.get("bid_size", 0) or 0)
            if not (is_finite_number(ap) and is_finite_number(asz) and is_finite_number(bsz)):
                return None
            if ap <= 0 or asz < 0 or bsz < 0:
                return None
            ask_qty_5 += asz
            bid_qty_5 += bsz
            if i < 3:
                ask_krw_3 += ap * asz
        return {
            "spread_pct": ((ask - bid) / bid) * 100.0,
            "ask_qty_5": ask_qty_5,
            "bid_qty_5": bid_qty_5,
            "ask_krw_3": ask_krw_3,
        }
    except Exception as e:
        warn_throttled("orderbook", f"[호가지표경고] {ticker} 호가 지표 계산 예외"
                                     f"({type(e).__name__}: {e}) → 신규 진입 보류(fail-closed)")
        return None


def get_orderbook_spread_pct(ticker: str) -> float | None:
    """최우선 매도/매수 호가 스프레드(%) 반환. 조회 실패 시 None (fail-closed)."""
    m = get_orderbook_metrics(ticker)
    return None if m is None else m["spread_pct"]


def is_sell_wall(metrics: dict | None, ratio: float = SELL_WALL_RATIO) -> bool:
    """매도 1~5호가 잔량이 매수 1~5호가 잔량의 ratio배를 넘는 '거대 매도벽' 여부.

    호가를 모르면(metrics None) 벽 판단을 하지 않는다(False) — 스프레드 조회 실패는 호출부에서 이미 차단한다.
    매수 잔량이 0이면 비교 자체가 불가능하므로 벽으로 본다.
    """
    if not isinstance(metrics, dict):
        return False
    ask = float(metrics.get("ask_qty_5") or 0.0)
    bid = float(metrics.get("bid_qty_5") or 0.0)
    if ask <= 0:
        return False
    if bid <= 0:
        return True
    return ask > bid * ratio


def has_depth_for_order(metrics: dict | None, order_krw: float,
                        mult: float = DEPTH_COVER_MULT) -> bool:
    """매도 1~3호가 원화 잔량이 주문 금액의 mult배 이상인지(호가 깊이 3배 슬리피지 방어).

    호가를 모를 때(metrics None)는 False(진입 보류) — 호출부는 조회 실패 후보를 이미 건너뛴다.
    """
    if not isinstance(metrics, dict) or not is_finite_number(order_krw) or order_krw <= 0:
        return False
    return float(metrics.get("ask_krw_3") or 0.0) >= float(order_krw) * mult


def compute_vwap_15m(df) -> float | None:
    """최근 24시간 15분봉의 '확정봉' 기준 VWAP(원) = sum(대표가 × 거래량) / sum(거래량).

    - 대표가(typical_price) = (고가 + 저가 + 종가) / 3, 거래량은 그 15분봉의 volume.
    - 계산 범위: OHLCV_15M_COUNT(96봉 = 24시간) 요청분 중 **마지막(형성 중) 봉을 뺀 확정봉**만 쓴다
      → 실제로는 최대 95봉(최대 23시간 45분) 구간이다. '당일' VWAP이 아니라 '최근 24시간' VWAP이다.
    - 함수명은 과거 '당일 VWAP' 이름을 그대로 둔다(기존 호출·테스트 호환). 실제 범위는 위와 같다.
    - 확정봉이 VWAP_MIN_BARS+1개 미만이거나 거래량 합이 0·비정상이면 None.
      호출부(트랙 A)는 None을 '진입 보류(fail-closed)'로 처리한다 — 평단을 모르면 'VWAP 위'를 단정하지 않는다.
    """
    try:
        highs = [float(v) for v in list(df["high"])]
        lows = [float(v) for v in list(df["low"])]
        closes = [float(v) for v in list(df["close"])]
        vols = [float(v) for v in list(df["volume"])]
    except Exception as e:
        warn_throttled("vwap", f"[VWAP계산경고] 봉 데이터 해석 실패({type(e).__name__}: {e}) → VWAP 미사용(트랙 A 진입 보류)")
        return None
    n = min(len(highs), len(lows), len(closes), len(vols))
    if n < VWAP_MIN_BARS + 1:
        return None
    pv = 0.0
    vv = 0.0
    for i in range(n - 1):   # 진행 중인 봉(-1) 제외, 확정봉만
        h, l, c, v = highs[i], lows[i], closes[i], vols[i]
        if not (is_finite_number(h) and is_finite_number(l) and is_finite_number(c)):
            continue
        if not is_finite_number(v) or v <= 0 or h <= 0 or l <= 0 or c <= 0:
            continue
        pv += ((h + l + c) / 3.0) * v
        vv += v
    if vv <= 0:
        return None
    vwap = pv / vv
    return vwap if is_finite_price(vwap) else None


# 명칭 명확화용 별칭(계산 범위는 '최근 24시간' — 함수 본문은 위와 동일)
compute_vwap_24h = compute_vwap_15m


def is_night_defense_window(now: datetime | None = None) -> bool:
    """KST 02:00~07:00 저유동성 야간 구간인지(신규 진입 50% 반비중)."""
    now = now or get_kst_now()
    start, end = NIGHT_DEFENSE_WINDOW
    return start <= now.hour < end


def note_profit_exit(ticker: str) -> None:
    """익절(1차/최종/트레일링)로 마감한 시각을 기록 → 30분 뒤 재눌림 공략을 허용한다."""
    profit_exit_ts[ticker] = time.time()


def time_exit_is_loss(pnl, fee_pct: float = None) -> bool:
    """시간청산 손익률이 '순손실'인지 판단한다(2026-12-02).

    가격 손익이 0보다 작으면 당연히 손실이고, 0%보다 조금 위여도 왕복 수수료(0.10%)를 빼면
    실제로는 손실인 경우가 있다. 이 봇은 그 둘을 모두 '손실 시간청산'으로 본다(같은 코인을 곧바로
    다시 사는 연속 손실을 막는 쪽으로 보수적으로 판단). 비정상 값은 False(쿨다운 안 검).
    """
    try:
        p = float(pnl)
    except (TypeError, ValueError):
        return False
    if not is_finite_number(p):
        return False
    fee = float(UPBIT_ROUND_TRIP_FEE_RATE * 100.0 if fee_pct is None else fee_pct)
    return (p - fee) < 0


def note_time_exit_loss_cooldown(ticker: str, pnl=None) -> None:
    """시간청산이 손실로 끝난 코인을 24시간 재진입 금지(stop_loss_cooldown)에 등록한다(2026-12-02).

    손절(-1R)과 달리 일일 손절 횟수(daily_stop_losses)는 올리지 않는다. 진입 자체를 막는
    stop_loss_cooldown만 공유해, 시간청산 직후 180초 뒤 같은 코인을 다시 사는 연속 손실을 막는다.
    """
    stop_loss_cooldown[ticker] = time.time() + STOP_LOSS_COOLDOWN_SEC
    try:
        label = f" {float(pnl):+.2f}%" if pnl is not None and is_finite_number(float(pnl)) else ""
    except (TypeError, ValueError):
        label = ""
    print(f"🔒 [시간청산손실쿨다운] {ticker} 시간청산{label} 순손실 청산 → "
          f"{int(STOP_LOSS_COOLDOWN_SEC // 3600)}시간 재진입 금지(같은 코인 연속 손실 방지)")


def note_time_exit_loss_fill_once(ticker: str, info: dict) -> bool:
    """손실 시간청산 매도가 '지연·부분 체결'로 뒤늦게 확정되면 24시간 재진입 금지를 1회 건한다.

    monitor_positions가 시간청산 주문을 냈는데 즉시 체결이 안 돼 pending으로 남은 경우,
    info["time_exit_loss"] 표시를 보고 첫 체결 확인 시점에 쿨다운을 걸게 한다.
    반환: 이번에 쿨다운을 걸었으면 True.
    """
    if not isinstance(info, dict):
        return False
    if str(info.get("side") or "") != "sell":
        return False
    if not info.get("time_exit_loss"):
        return False
    if info.get("time_exit_loss_counted"):
        return False
    info["time_exit_loss_counted"] = True
    note_time_exit_loss_cooldown(ticker, info.get("time_exit_loss_pct"))
    return True


# 익절로 마감한 매도 사유(지연 체결에서 재진입 잠금을 걸 대상)
PROFIT_EXIT_REASON_KEYS = ("목표익절", "트레일링", "1차익절", "기회비용회전")


def is_profit_exit_reason(reason) -> bool:
    """매도 사유가 익절 마감(목표익절·트레일링·1차익절·기회비용회전)인지."""
    text = str(reason or "")
    return any(key in text for key in PROFIT_EXIT_REASON_KEYS)


def note_profit_exit_fill_once(ticker: str, info: dict) -> bool:
    """익절(목표익절·트레일링·1차익절·회전)이 '지연·부분 체결'로 뒤늦게 확정되면 30분 재진입 잠금을 건다.

    매도가 즉시 체결되면 monitor_positions가 바로 note_profit_exit()을 부르지만, pending으로 남았다가
    이후 순회의 주문/잔고 대사에서 체결이 확정되는 경로는 그 호출을 지나치지 않는다. 그 경로에서도
    익절 마감과 같은 잠금이 걸리게 여기서 한 번만 기록한다(부분 체결이 반복돼도 잠금 시각을 미루지 않음).
    반환: 이번에 잠금을 기록했으면 True.
    """
    if not isinstance(info, dict):
        return False
    if str(info.get("side") or "") != "sell" or not is_profit_exit_reason(info.get("reason")):
        return False
    if info.get("profit_lock_noted") or info.get("rotation_lock_noted"):
        return False
    info["profit_lock_noted"] = True
    note_profit_exit(ticker)
    label = "회전잠금" if is_rotation_exit_reason(info.get("reason")) else "익절잠금"
    print(f"🔒 [{label}] {ticker} 익절({str(info.get('reason') or '').strip()}) 지연 체결 확인 "
          f"→ {int(PROFIT_REENTRY_COOLDOWN_SEC // 60)}분 재진입 잠금 적용")
    return True


def is_rotation_exit_reason(reason) -> bool:
    """매도 사유가 30/45분 기회비용 회전 청산인지(체결 지연 시 잠금 대상을 식별)."""
    return "기회비용회전" in str(reason or "")


def note_rotation_exit_fill_once(ticker: str, info: dict) -> bool:
    """(하위호환) 회전 청산 지연 체결 — 내부적으로 note_profit_exit_fill_once와 같은 잠금을 쓴다(셋톡 부이 #361-2)."""
    if not isinstance(info, dict) or not is_rotation_exit_reason(info.get("reason")):
        return False
    return note_profit_exit_fill_once(ticker, info)


def profit_reentry_blocked(ticker: str, now_ts: float = None) -> bool:
    """익절 직후 30분 이내인지(그 코인의 재진입을 잠시 막아 추격 재매수를 피한다)."""
    ts = profit_exit_ts.get(ticker)
    if ts is None:
        return False
    now_ts = time.time() if now_ts is None else float(now_ts)
    try:
        return (now_ts - float(ts)) < PROFIT_REENTRY_COOLDOWN_SEC
    except Exception:
        return False


def scan_and_buy(managed_positions: dict, all_positions: dict, krw_cash: float, tickers=None) -> int:
    """거래대금 상위 코인 RSI 눌림 매수. 매수 직후마다 보유+미체결 예약으로 한도를 다시 센다."""
    global daily_buys
    if consecutive_price_failures >= MAX_QUOTE_FAILURES:
        print(f"[매수중단] 시세 조회 연속 {consecutive_price_failures}회 실패 상태 → 신규 매수 스킵")
        return 0
    if pnl_unresolved_block_buys:
        # 매도 손익을 계산하지 못해 오늘 손실 한도 판정이 불가능한 상태 → 한도 우회를 막기 위해 신규 매수 보류(부이 #433)
        print(f"[매수중단] 순손익 미반영 매도 있음({', '.join(sorted(pnl_unresolved_tickers)) or '확인 필요'}) "
              f"→ 일일 손실 한도 계산 불가 → 신규 매수 보류(평단·체결가 대사 후 해제)")
        return 0
    # 지시서 2-1: 손절 매도가 전송 중/미체결/불확실이면 잠정 손절 +1로 보고 신규 매수를 잠정 차단
    eff_stop_losses = get_effective_daily_stop_losses()
    if eff_stop_losses > daily_stop_losses:
        print(f"[손절대기] 손절 매도 주문이 전송 중/미체결/불확실 → 실효 손절 {eff_stop_losses}회로 보고 "
              f"신규 매수 잠정 차단(체결 대사 후 확정·해제)")
    if not (
        daily_buys < MAX_DAILY_BUYS
        and eff_stop_losses < MAX_DAILY_STOP_LOSSES
        and daily_realized_pnl_krw > MAX_DAILY_LOSS_KRW
        and krw_cash >= risk_entry_floor_krw()
    ):
        return 0
    if count_open_positions(managed_positions) >= MAX_HOLDINGS:
        return 0
    # 3순위: BTC 15분봉 -1.5% 이하 급락 후 20분 쿨다운이면 알트 신규 매수 전면 차단
    cooldown_left = btc_cooldown_remaining()
    if cooldown_left <= 0:
        cooldown_left = check_btc_crash_cooldown()
    if cooldown_left > 0:
        print(f"[BTC쿨다운] 남은 {cooldown_left / 60.0:.1f}분 → 알트 신규 매수 차단(보유 손절·익절 매도는 정상)")
        return 0

    if tickers is None:
        tickers = get_top_krw_tickers(TOP_N_VOLUME)

    btc_threshold = US_OPEN_BTC_PANIC_1H_PCT if is_us_open_volatility_window() else BTC_PANIC_1H_PCT
    btc_panic, btc_pct = is_btc_panic(btc_threshold)
    spread_limit = MAX_SPREAD_PCT
    adaptive_cache = {}

    bought = 0
    for ticker in tickers:
        if count_open_positions(managed_positions) >= MAX_HOLDINGS:
            print(f"[한도] 최대 보유 {MAX_HOLDINGS}코인 도달(보유+미체결 예약) → 후보 순회 중단")
            break
        if daily_buys >= MAX_DAILY_BUYS:
            print(f"[한도] 하루 최대 매수 {MAX_DAILY_BUYS}회 도달 → 후보 순회 중단")
            break
        if ((ticker in all_positions and not (all_positions.get(ticker) or {}).get("dust"))
                or ticker in ignored_tickers or ticker in bot_managed_qty or is_order_pending(ticker)):
            continue
        if btc_panic:
            continue
        if time.time() < float(stop_loss_cooldown.get(ticker, 0)):
            continue
        if profit_reentry_blocked(ticker):
            continue   # 익절 직후 30분은 같은 코인 재눌림 공략을 잠시 쉰다(추격 재매수 방지)
        if krw_cash < risk_entry_floor_krw():
            break
        t0 = time.monotonic()
        df = quote_ohlcv(ticker, "minute15", OHLCV_15M_COUNT)
        if time.monotonic() - t0 > MAX_DATA_DELAY_SEC:
            if quote_failure_should_stop(ticker, "OHLCV 응답 지연"):
                break
            continue
        if df is None or len(df) < 25:
            if quote_failure_should_stop(ticker, "OHLCV 없음"):
                break
            continue
        # 최근 15분봉 +3% 초과 급등 추격 금지 (확정봉 [-2] 기준 — 진행 중인 봉은 쓰지 않는다)
        try:
            prev_open = float(df["open"].iloc[-2])
            prev_close = float(df["close"].iloc[-2])
        except Exception:
            if quote_failure_should_stop(ticker, "OHLCV 파싱 실패"):
                break
            continue
        if not (is_finite_number(prev_open) and is_finite_number(prev_close)):
            # NaN 봉으로 손익률·눌림 판단을 하는 것을 막는다(fail-closed)
            if quote_failure_should_stop(ticker, "OHLCV NaN/inf"):
                break
            continue
        note_quote_success()   # 보유 0개여도 스캔 루프에서 실패 카운터가 초기화/누적된다(부이 지적 4)
        if prev_open > 0 and ((prev_close - prev_open) / prev_open) * 100.0 > MAX_RECENT_15M_SURGE_PCT:
            continue
        # 호가 체크: 스프레드(좁아야) + 거대 매도벽 회피(매도 1~5호가 > 매수 1~5호가 × 4.5, 2026-12-02 완화·종전 3.0)
        #  한 번의 호가 조회로 스프레드·잔량 불균형·매도 1~3호가 깊이를 모두 판단한다(호출 절감).
        obm = get_orderbook_metrics(ticker)
        if obm is None or obm["spread_pct"] > spread_limit:
            continue
        if is_sell_wall(obm):
            print(f"[매도벽회피] {ticker} 매도1~5호가 {obm['ask_qty_5']:,.4f} > 매수1~5호가 "
                  f"{obm['bid_qty_5']:,.4f} × {SELL_WALL_RATIO:.1f} → 신규 진입 스킵")
            continue
        rsi = calc_wilder_rsi(df["close"].iloc[:-1], 14)   # 확정봉(-2)까지로 계산(진행봉 제외)
        if not (is_finite_number(rsi) and 0.0 <= float(rsi) <= 100.0):
            if quote_failure_should_stop(ticker, "RSI 비정상"):
                break
            continue
        uptrend_1h, vol_scale = analyze_1h_regime(ticker)
        if not is_finite_number(vol_scale) or vol_scale <= 0.0:
            continue
        pullback_ok, pullback_pct = (is_uptrend_pullback_ready(df, rsi) if uptrend_1h else (False, 0.0))
        if uptrend_1h and pullback_ok:
            track = TRACK_A
            track_scale = 1.0
            reason_tag = f"주도눌림 {pullback_pct:.2f}%"
            # 트랙 A는 '당일 평균 단가(VWAP)' 위에서만 진입한다(기관·세력 평단 위 매수 = 지지선 위 진입).
            #  VWAP을 계산할 수 없으면(봉 부족·거래량 0) 안전 패스로 두고 로그만 남긴다.
            vwap = compute_vwap_15m(df)
            cur_now = float(df["close"].iloc[-1]) if len(df) else 0.0
            if vwap is None:
                # 평단(VWAP)을 모르는 상태에서 'VWAP 위'를 단정할 수 없다 → 트랙 A 진입 보류(fail-closed)
                print(f"[VWAP스킵] {ticker} VWAP 계산 불가(확정봉 부족·거래량 0) → 트랙 A 진입 보류")
                continue
            elif not is_finite_price(cur_now):
                # NaN·0 현재가는 모든 비교가 False라 'VWAP 위'로 통과된다 → 트랙 A 진입 보류(fail-closed)
                print(f"[시세비정상] {ticker} 현재가 {cur_now!r} → VWAP 비교 불가로 트랙 A 진입 보류")
                if quote_failure_should_stop(ticker, "VWAP 비교 현재가 비정상"):
                    break
                continue
            elif cur_now < vwap:
                print(f"[VWAP아래] {ticker} 현재 {cur_now:,.4f} < VWAP {vwap:,.4f} "
                      f"({((cur_now - vwap) / vwap) * 100.0:+.2f}%) → 트랙 A 진입 보류")
                continue
            else:
                print(f"[VWAP위] {ticker} 현재 {cur_now:,.4f} ≥ VWAP {vwap:,.4f} → 트랙 A 진입 허용")
        elif is_downtrend_bounce_ready(df, rsi):
            track = TRACK_B
            track_scale = 0.5
            reason_tag = f"하락반등 RSI {rsi:.1f}"
        else:
            continue
        # 적응 비중은 트랙별로 따로(1순위): A의 2연패가 B의 진입 비중을 낙추지 않는다.
        if track not in adaptive_cache:
            adaptive_cache[track] = get_adaptive_scale(track)
        adaptive_scale, adaptive_label = adaptive_cache[track]
        track_label = f"{track}·{reason_tag} · {adaptive_label}"
        # 지시서 4-1: base/리스크 한도 중 작은 값에 (변동성·적응) 배수를 '한 번만' 적용해 이중 축소를 막는다.
        # 2026-12-02(원석님 승인): 매수금액을 고정 2.8%가 아니라 이 코인의 1h ATR 손절폭 기준으로 정한다.
        #  진입 전에 r_pct를 먼저 구해 'r_pct + 왕복비용 0.30%'로 1회 허용 손실(시드×0.35%)에 맞춘다.
        #  ATR 실패(build_exit_plan None)면 R_PCT_FALLBACK(2.5%) → risk_budget_cap()과 같은 125,000원으로 안전 폴백.
        est_price = float(df["close"].iloc[-1]) if len(df) else 0.0
        entry_exit_plan = build_exit_plan(ticker, est_price if is_finite_price(est_price) else None)
        plan_r_pct = float(entry_exit_plan["r_pct"]) if entry_exit_plan is not None else float(R_PCT_FALLBACK)
        base_budget = BUDGET_PER_COIN * track_scale
        risk_cap = risk_budget_cap_for_r(plan_r_pct)
        effective_budget = int(min(base_budget, risk_cap) * min(vol_scale, adaptive_scale))
        fixed_risk_cap = risk_budget_cap()
        if abs(risk_cap - fixed_risk_cap) > max(1, int(fixed_risk_cap * 0.01)):
            print(f"[사이징] {ticker} 1h ATR 손절 {plan_r_pct:.2f}% + 비용 {R_COST_PCT:.2f}% = 실질 "
                  f"{plan_r_pct + R_COST_PCT:.2f}% → 1회 허용손실 "
                  f"{seed_krw() * RISK_PER_TRADE_PCT / 100.0:,.0f}원 기준 상한 {risk_cap:,}원"
                  f"(고정 2.8% 기준 {fixed_risk_cap:,}원)")
        # 2순위 동시위험 B안: 보유+미체결 매수가 2개 이상이면 이번 진입은 50% 할인(125,000 → 62,500원)
        risk_snap = open_risk_snapshot(managed_positions)
        discount_note = ""
        if count_open_positions(managed_positions) >= CONCURRENT_POSITION_THRESHOLD:
            discounted = int(effective_budget * CONCURRENT_POSITION_DISCOUNT)
            discount_note = (f" · 동시보유 {count_open_positions(managed_positions)}개 → "
                             f"50% 할인 {discounted:,}원")
            effective_budget = discounted
        # 야간 반비중(프로 기법): KST 02:00~07:00 저유동성 시간대 신규 진입 금액은 50%만 싣는다.
        if is_night_defense_window():
            prev_budget = effective_budget
            effective_budget = int(effective_budget * NIGHT_DEFENSE_MULT)
            print(f"[야간반비중] {ticker} KST 02:00~07:00 저유동성 → 진입금액 "
                  f"{prev_budget:,}원 × {NIGHT_DEFENSE_MULT:.1f} = {effective_budget:,}원")
        if effective_budget < MIN_ENTRY_BUDGET_KRW:
            print(f"[최소진입] {ticker} 예산 {effective_budget:,}원 < {MIN_ENTRY_BUDGET_KRW:,}원 "
                  f"(절반 익절 후 잔량 {MIN_HALF_TP_REMAINDER_KRW:,}원 보장 불가) → 스킵")
            continue
        risk_add = position_risk_with_r(effective_budget, plan_r_pct)
        if risk_snap["risk_krw"] + risk_add > risk_snap["cap_krw"] + 1e-6:
            print(f"[동시위험한도] 보유+미체결 예상손실 {risk_snap['risk_krw']:,.0f}원 + 신규 {risk_add:,.0f}원 > "
                  f"계좌 {CONCURRENT_RISK_PCT:.3f}% 상한 {risk_snap['cap_krw']:,.0f}원 → {ticker} 신규 매수 스킵"
                  f"(다른 후보는 계속 검토)")
            # 부이 #337-3: 동시위험 초과는 이 후보만 건너뛰고 다음 후보 기회를 살린다(break 금지)
            continue
        order_budget = effective_budget
        if krw_cash < order_budget:
            continue
        # 호가 깊이 3배 슬리피지 방어: 매도 1~3호가 원화 잔량 합 >= 주문 금액 × 3.0 일 때만 진입
        if not has_depth_for_order(obm, order_budget):
            print(f"[호가깊이부족] {ticker} 매도1~3호가 원화잔량 {(obm or {}).get('ask_krw_3', 0):,.0f}원 "
                  f"< 주문 {order_budget:,}원 × {DEPTH_COVER_MULT:.1f} = {order_budget * DEPTH_COVER_MULT:,.0f}원 → 스킵")
            continue
        print(f"⚡ [{now_kst().strftime('%H:%M:%S')}] [{track_label}{discount_note}] {ticker} "
              f"(1h 20EMA{'↑' if uptrend_1h else '↓'}, 변동성x{vol_scale}, 손절 {plan_r_pct:.2f}%) -> {order_budget:,}원 매수")
        if not is_finite_price(est_price):
            if quote_failure_should_stop(ticker, "추정가 비정상"):
                break
            continue
        # 매정 전략 필터: 확정봉 Zero Lag MACD 모멘텀 + ATR(14) 기반 1차 익절 기준 확정
        ok_entry, tp1_pct, zl_note = upbit_entry_strategy_check(df, est_price)
        if not ok_entry:
            continue
        st = trailing_state.setdefault(ticker, {"half_sold": False, "peak_pnl": 0.0, "entered_at": time.time()})
        st["tp1_pct"] = float(tp1_pct)      # (구) 1차 익절 기준 — 청산 경로에서는 더 이상 쓰지 않음(기록만 유지)
        st["entered_at"] = time.time()
        st["track"] = track                 # A/B 트랙 기록(청산요약·성과 분리용)
        st["entry_krw"] = float(order_budget)   # 동시위험 계산용 실제 진입 금액
        # 새 포지션은 이전 포지션의 청산 상태를 물려받지 않는다(절반익절·유예·시간청산 로그 플래그 초기화)
        st["half_sold"] = False
        st["peak_pnl"] = 0.0
        st["hold_base_ts"] = st["entered_at"]
        for stale_key in ("time_exit_logged", "grace_used", "grace_logged", "exit_migrated",
                          "exit_plan_logged", "exit_fallback_logged", "exit_wait_logged"):
            st.pop(stale_key, None)
        # 청산 계획(-1R/+2R): 사이징 단계에서 이미 구한 계획을 그대로 쓴다(1시간봉 ATR 재조회 없음).
        exit_plan = entry_exit_plan
        if exit_plan is not None:
            st["r_pct"] = float(exit_plan["r_pct"])
            st["atr_1h_pct"] = float(exit_plan["atr_1h_pct"])
            st["exit_source"] = "atr"
            st["exit_plan_logged"] = True
            print(f"[ZLMACD] {ticker} 진입 통과({zl_note}) · 1h ATR {exit_plan['atr_1h_pct']:.2f}% → "
                  f"손절 -{exit_plan['r_pct']:.2f}% / 목표 +{exit_plan['r_pct'] * TARGET_R_MULT:.2f}%(+2R) / "
                  f"Track={track}")
        else:
            print(f"[ZLMACD] {ticker} 진입 통과({zl_note}) · 1h ATR 계산 불가 → "
                  f"손절 -{R_PCT_FALLBACK:.2f}% 폴백(다음 순회에 ATR 재시도) · Track={track}")
        res = execute_buy(ticker, order_budget, reason=reason_tag, est_price=est_price,
                          before_qty=float((all_positions.get(ticker) or {}).get("qty", 0) or 0))
        if res["accepted"]:
            # daily_buys는 execute_buy가 주문 접수 시 count_daily_buy_once로 정확히 1회 집계한다
            bought += 1
            spent = res["filled_qty"] * (res["fill_price"] or est_price)
            if spent <= 0:
                spent = float(order_budget)   # 미체결 예약분도 예수금에서 빼 둔다
            krw_cash = max(0.0, krw_cash - spent)
            if count_open_positions(managed_positions) >= MAX_HOLDINGS:
                print(f"[한도] 매수 접수 후 보유+미체결 예약이 {MAX_HOLDINGS}코인 도달 → 즉시 중단")
                break
    return bought


_instance_lock_fd = None


def lock_file_path() -> str:
    """단일 실행 잠금 파일 경로(지시서 1: locks/upbit_bot.lock). 테스트는 LOCK_FILE을 임시 경로로 바꾼다."""
    path = str(LOCK_FILE or "")
    if not path:
        path = os.path.join(LOCK_DIR, "upbit_bot.lock")
    return path


def acquire_single_instance_lock() -> bool:
    """동일 업비트 봇 중복 실행을 막는 파일 잠금(fcntl.flock). 실패하면 False(→ run_bot 종료)."""
    global _instance_lock_fd
    try:
        import fcntl
    except ImportError:
        print("[중복실행방지] fcntl 미지원 환경(Windows) → 파일 잠금 생략")
        return True
    path = lock_file_path()
    parent = os.path.dirname(path)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except Exception as e:
            print(f"[중복실행방지] 잠금 디렉터리 생성 실패({e}) → 안전을 위해 종료합니다: {parent}")
            return False
    try:
        fd = open(path, "w", encoding="utf-8")
    except Exception as e:
        print(f"[중복실행방지] 잠금 파일 열기 실패({e}) → 안전을 위해 종료합니다: {path}")
        return False
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fd.close()
        print(f"[중복실행방지] 이미 다른 업비트 봇 인스턴스가 실행 중입니다({path}) → 종료합니다.")
        return False
    fd.write(str(os.getpid()))
    fd.flush()
    _instance_lock_fd = fd
    return True


def release_single_instance_lock():
    """단일 실행 잠금 해제."""
    global _instance_lock_fd
    fd = _instance_lock_fd
    _instance_lock_fd = None
    if fd is not None:
        try:
            import fcntl
            fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            fd.close()
        except Exception:
            pass


def run_bot():
    if not acquire_single_instance_lock():   # 지시서 1: 서버 내 동일 봇 중복 실행 원천 차단
        return
    try:
        _run_bot_inner()
    finally:
        release_single_instance_lock()


def _run_bot_inner():
    global summary_sent_date, ignored_tickers, bot_managed_qty, trailing_state, daily_trades
    global daily_buys, daily_stop_losses, daily_realized_pnl_krw, dry_run_positions, dry_run_cash
    global recent_outcomes_a, recent_outcomes_b, btc_cooldown_until
    global pnl_unresolved_block_buys
    today_str = today_kst_str()   # 지시서 1: KST 기준 날짜
    print(f"[상태파일] 모드={current_mode_tag()} 파일={state_file_path()}")
    try:
        saved = load_state()
    except StateLoadError as e:
        print(f"[안전정지] 상태 파일을 읽을 수 없어 자동매매를 시작하지 않습니다: {e}")
        print("[안전정지] 손상 파일은 덮어쓰지 않았습니다. 파일을 백업·확인하고(미결 주문은 업비트 주문내역과 대사) "
              "다시 시작하세요.")
        return
    mode_matches = saved.get("mode_tag") == current_mode_tag()
    same_day = saved.get("last_day") == today_str and mode_matches
    if same_day:
        daily_buys = int(saved.get("daily_buys", 0))
        daily_stop_losses = int(saved.get("daily_stop_losses", 0))
        daily_realized_pnl_krw = float(saved.get("daily_realized_pnl_krw", saved.get("daily_realized_loss_krw", 0.0)))
        summary_sent_date = saved.get("summary_sent_date")
        daily_trades = list(saved.get("daily_trades", []))
        # 재시작으로 '순손익 미반영 → 매수 보류'가 풀리지 않게 같이 복원(부이 #433)
        pnl_unresolved_block_buys = bool(saved.get("pnl_unresolved_block_buys", False))
        pnl_unresolved_tickers.clear()
        pnl_unresolved_tickers.update(str(t) for t in (saved.get("pnl_unresolved_tickers") or []))
        if pnl_unresolved_block_buys:
            print(f"[손익미반영-복원] {', '.join(sorted(pnl_unresolved_tickers)) or '확인 필요'} → "
                  f"재시작 후에도 신규 매수 보류 유지(평단·체결가 대사 필요)")
    else:
        daily_buys = 0
        daily_stop_losses = 0
        daily_realized_pnl_krw = 0.0
        summary_sent_date = None
        daily_trades = []
        pnl_unresolved_block_buys = False
        pnl_unresolved_tickers.clear()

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
        stop_loss_cooldown.clear()
        recent_outcomes.clear()
        for x in list(saved.get("recent_outcomes", []))[-10:]:
            try:
                recent_outcomes.append(1 if int(x) > 0 else -1)
            except Exception:
                pass
        # 트랙별 성과(1순위) 복원 — 한 트랙의 연패가 다른 트랙 비중에 번지지 않게 각자 유지한다
        recent_outcomes_a = _restore_outcome_list(saved.get("recent_outcomes_a"))
        recent_outcomes_b = _restore_outcome_list(saved.get("recent_outcomes_b"))
        try:
            btc_cooldown_until = float(saved.get("btc_cooldown_until") or 0.0)
        except Exception:
            btc_cooldown_until = 0.0
        if btc_cooldown_active():
            print(f"[BTC쿨다운] 재시작: 남은 {btc_cooldown_remaining() / 60.0:.1f}분 동안 알트 신규 매수 차단 유지")
        for k, v in dict(saved.get("stop_loss_cooldown", {})).items():
            try:
                if float(v) > time.time():
                    stop_loss_cooldown[k] = float(v)
            except Exception:
                continue
        # 익절 30분 재진입 잠금도 재시작 후 유지한다(30분만 유효한 짧은 잠금).
        profit_exit_ts.clear()
        for k, v in dict(saved.get("profit_exit_ts", {}) or {}).items():
            try:
                if float(v) + PROFIT_REENTRY_COOLDOWN_SEC > time.time():
                    profit_exit_ts[k] = float(v)
            except Exception:
                continue
        restore_pending_orders(saved.get("pending_orders", {}))
        parked_buy_orders.clear()
        for k, v in dict(saved.get("parked_buy_orders", {}) or {}).items():
            if isinstance(v, dict) and str(v.get("side") or "buy") == "buy":
                parked_buy_orders[k] = dict(v)
        if parked_buy_orders:
            print(f"[보존매수복원] 재시작 전 보존한 매수 추적 {len(parked_buy_orders)}건 복원: "
                  f"{', '.join(sorted(parked_buy_orders))}")
    else:
        # 새 파일(또는 비어있는 상태) → 초기 상태로 시작. 다른 모드 파일이면 load_state가 StateLoadError로
        # 먼저 정지시키므로(모드 불일치), 여기서 실전 미결 잠금을 지우는 경우는 없다.
        bot_managed_qty = {}
        trailing_state = {}
        pending_orders.clear()
        last_order_ts.clear()
        recent_outcomes_a = []
        recent_outcomes_b = []
        btc_cooldown_until = 0.0
    if DRY_RUN:
        dry_run_positions = {
            k: {"qty": float(v.get("qty", 0)), "avg_price": float(v.get("avg_price", 0))}
            for k, v in dict(saved.get("dry_run_positions", {})).items()
            if isinstance(v, dict) and float(v.get("qty", 0)) > 0
        } if mode_matches else {}
        dry_run_cash = float(saved.get("dry_run_cash", DRY_RUN_START_KRW)) if mode_matches else float(DRY_RUN_START_KRW)
    last_day = now_kst().date()

    mode_warn = "테스트(주문·계좌접근 안 함)" if DRY_RUN else "⚠️ 실전 자동주문 활성 (업비트 모의투자 없음)"
    print(f"=== 업비트 자동 스캐너+트레일링 봇 시작 (상위 {TOP_N_VOLUME}개, {mode_warn}) ===")

    if not DRY_RUN:
        if not upbit:
            print("[중단] .env 파일에 UPBIT_ACCESS_KEY / UPBIT_SECRET_KEY가 없습니다.")
            return
        try:
            initial = get_all_positions()
            now_ts = time.time()
            newly_ignored = set()
            for tk, pos in initial.items():
                if pos.get("dust"):
                    # 지시서 2-2: 먼지 잔고는 보호목록(ignored_tickers) 대상이 아니다
                    ignored_tickers.discard(tk)
                    print(f"[먼지제외] {tk} 평가금액 {float(pos.get('eval_krw', 0)):,.0f}원 < {DUST_MIN_KRW:,}원 "
                          f"→ 보유 한도·보호목록에서 제외")
                    continue
                if tk in bot_managed_qty:
                    continue
                if tk in pending_orders or (now_ts - float(last_order_ts.get(tk, 0)) < 3600):
                    bot_managed_qty[tk] = float(pos["qty"])
                    trailing_state.setdefault(tk, {"half_sold": False, "peak_pnl": 0.0, "entered_at": now_ts})
                    print(f"[자동복구] 최근 봇 주문 코인 {tk} ({pos['qty']:.4f}) → 감시 목록으로 편입")
                else:
                    newly_ignored.add(tk)
            ignored_tickers.update(newly_ignored)
            if ignored_tickers:
                print(f"[보호] 기존 보유 코인은 매매 제외됨: {', '.join(sorted(ignored_tickers))}")
            sync_manual_liquidations(initial)   # 지시서 2-2: 사용자가 앱에서 판 코인 내부 정리
            synced = sync_open_orders_from_account()
            if synced:
                print(f"[재시작] 계좌 미체결 주문 {synced}건 반영 → 보유 한도 {MAX_HOLDINGS}코인 계산에 포함")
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
            now = now_kst()   # 지시서 1: 일일 리셋도 KST 기준
            today = now.date()
            today_str = today.strftime("%Y-%m-%d")
            if today != last_day:
                daily_buys = 0
                daily_stop_losses = 0
                daily_realized_pnl_krw = 0.0
                daily_trades.clear()
                if pnl_unresolved_block_buys:
                    # 새 날은 손실 한도도 새로 시작한다 — 당일 미반영 손익이 한도 판정을 막지 않지만,
                    # 확인이 필요하다는 사실은 로그로 남긴다(다음 날에도 평단 미상 매도가 반복되면 다시 잠근다).
                    print(f"[손익미반영-일일리셋] {', '.join(sorted(pnl_unresolved_tickers))} 어제 순손익 미반영 "
                          f"→ 새 날 손실 한도로 새로 판정(업비트 주문내역 확인 권장)")
                    pnl_unresolved_block_buys = False
                    pnl_unresolved_tickers.clear()
                summary_sent_date = None
                last_day = today
                save_state(today_str)

            now_str = now.strftime("%H:%M:%S")
            positions = get_all_positions()
            reconcile_pending_orders(positions)
            reconcile_parked_buy_orders()   # 부이 #310: 매도 때문에 보존한 매수 추적도 계속 대사
            reconcile_unresolved_pnl()      # 제미나이 P0: 일시적 평단/체결 누락 잠금 당일 재조회 해제
            sync_manual_liquidations(positions)   # 지시서 2-2: 거래소 잔고 0 확인된 코인 내부 정리

            managed_positions = {}
            for t, p in positions.items():
                if p.get("dust"):
                    continue   # 먼지 잔고는 감시·한도 대상이 아니다
                if t in bot_managed_qty and t not in ignored_tickers:
                    safe_qty = min(float(p["qty"]), float(bot_managed_qty[t]))
                    if safe_qty > 0:
                        managed_positions[t] = {"qty": safe_qty, "avg_price": p["avg_price"]}

            if summary_sent_date != today_str and (now.hour * 100 + now.minute) >= 1535:
                send_daily_summary(managed_positions)
                summary_sent_date = today_str
                save_state(today_str)

            # 매수 미체결 중인 코인의 tp1_pct·track·entry_krw·entered_at은 보존한다(2026-12-02 수정)
            prune_stale_trailing_state(managed_positions)
            prune_missing_bot_managed_qty(positions)

            # 1. 봇이 실제 체결로 보유한 수량만 분할 익절 / 트레일링 / 손절 감시
            monitor_positions(managed_positions)

            # 2. 거래대금 상위 코인 완성된 15분봉 Wilder RSI 눌림 스캔 (한도·예수금·서킷브레이커)
            krw_cash = get_krw_cash()
            scan_and_buy(managed_positions, positions, krw_cash)

            save_state(today_str)
            consecutive_errors = 0

        except StateSaveError as e:
            # fail-closed: 저장이 안 되면 이번 순회·이후 신규 매수를 즉시 중단하고 봇을 정지한다.
            print(f"[안전정지] 상태 저장 실패로 자동매매를 중단합니다: {e}")
            print("[안전정지] 디스크·권한·경로를 확인한 뒤 재시작하세요. 재시작 시 pending_orders로 계좌와 대사합니다.")
            return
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
