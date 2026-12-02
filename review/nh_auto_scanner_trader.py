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
- 최종본 지시서(2026-12-01) 추가 반영:
  14) 타임존 통일: 일일 리셋·날짜 비교를 KST(ZoneInfo("Asia/Seoul")) 기준으로 명시(now_kst/today_kst_str).
  15) 프로세스 단일 실행 잠금(fcntl.flock): run_bot() 시작 시 locks/nh_bot.lock 획득, 중복 실행 즉시 종료.
  16) 공식 분봉 우선: NH Open API 당일시간대별체결(/krstock/quote/v1/currentExecution)을 1분봉으로 집계해
     먼저 쓰고, 미지원·실패·모의서버에서는 네이버 분봉으로 안전 폴백한다(조회 출처를 로그로 명시).
     반등 확인은 양봉(종가>시가) + 직전 1분봉 고가 회복 + 직전 1분봉 대비 거래량 1.2배를 모두 만족해야 한다.
  17) 세금·수수료 포함 실질손익: 증권거래세 0.20%(매도) + 왕복 수수료 0.02%(편도 0.01%×2)를 반영한 net_pnl_krw/net_pnl_pct를
     실현손익·일일 손실한도·logs/nh_slippage_log.jsonl 에 기록한다.
  18) 수동 매도 동기화: HTS/MTS에서 봇 관리 보유주를 직접 전량 매도해 잔고가 0이면 bot_managed_qty·trailing_state
     를 즉시 정리하고 [수동청산동기화] 로그를 남긴다(재매도 주문 없음).
  19) 리스크 기반 매수금액: 거래당 허용 손실(계좌 시드의 0.8%) ÷ (손절폭 2.5% + 비용 0.22%)로 산출한 한도와
     기존 종목당 한도 중 작은 값을 쓰고, 산출 예산으로 2주가 안 되는 고가주는 스킵한다(절반익절 불가 방지).
  20) 트레일링 청산 기준을 실제 원화 가격(trailing_stop_price)으로 저장 → KRX 호가 단위 내림 + max(이전,신규).
- 매정 트레이더 전략집(Trend Standard Pro) 반영(2026-12-01):
  21) ATR(14) 기반 동적 1차 익절(#1TP): 진입 시 일봉 ATR(14)로 atr_pct를 구해 tp1_pct = ATR%×2.5를
     2.0~5.0%로 클램프해 trailing_state[code]["tp1_pct"]에 고정 저장한다(계산 불가 시 3.0% 폴백).
  22) 1차 익절 후 본절 잠금(B안): half_sold=True가 되는 순간 트레일링 바닥을 최소 +0.3%(수수료·세금 포함
     본절 이상)로 고정하고, 이후 추적 중에도 0.3% 아래로 내려가지 않게 보장한다.
  23) Zero Lag MACD(12/26/12) + 확정봉([-2]) 모멘텀 필터: zerolag_ema(2·EMA−EMA(EMA)) 기반 MACD를
     직전 확정 일봉(hist[-2] vs hist[-3], macd[-2])으로 판정해 떨어지는 칼날 진입을 줄인다.
     데이터 부족은 기존 로직으로 안전 폴백, 일봉 조회 실패는 진입 보류(fail-closed).
- 단타+스윙 겸용(2026-12-01):
  24) 15:14~15:18 장 마감 정리에서 수익 중(pnl >= 0%) 종목은 오버나잇 스윙으로 유지하고,
     손실 종목(pnl < 0%)만 정리 매도한다. 스윙 보유 상태(trailing_state·bot_managed_qty·peak_pnl)는
     KST 00:00 일일 리셋에서 절대 초기화하지 않는다(다음 날 손절·본절 잠금·트레일링 그대로 적용).
- 일일정산(2026-12-01 지시):
  25) 이메일 발송을 중지하고 logs/daily_summary_nh_YYYY-MM-DD.md 파일로 정산 내역을 남긴다(UTF-8 명시).
     (발송 코드는 EMAIL_SENDING_ENABLED=True일 때만 동작하도록 보존)
- 안전 보완(셋톡 큐 #278·키링 #277·부이 #267):
  26) 잔고 변화 0만으로 주문 종료를 확정하지 않는다(fail-closed: pending 보존·uncertain/수동 대사).
  27) 잔고 대사 수량 상한(주문 qty)을 알 수 없으면 잔고 변화를 반영하지 않는다(fail-closed).
  28) 같은 종목에 활성 pending_orders가 있으면 신규 주문을 차단하고 기존 추적을 덮어쓰지 않는다.
  29) 추세·거래량·잔고·시세 조회 오류는 매수 보류/경고·실패 집계로 처리한다(fail-closed).
- 35만 원 × 최대 4종목 자금관리(2026-12-02 사용자 선택: 25만×4 → 35만×4 상향):
  30) 종목당 한도 `MAX_BUDGET_PER_STOCK=350,000` · 동시 보유 `MAX_HOLDINGS=4` · 거래당 허용손실 0.6%.
     리스크 산식은 (손절 2.5% + 비용 0.22% + 예상슬리피지 0.18%) = 2.90% → 166만×0.6%÷2.9% ≈ 343,448원.
     즉 35만 원 상한 × 4종목 ≈ 최대 137만 원으로, 실계좌 예수금 166만 원(2026-12-02 09:2x 확인 1,660,977원)과 정렬된다.
  31) 동시위험 한도: 보유 + 미체결 매수 예약의 총예상손실이 시드의 2.5%(41,500원)를 넘으면 신규 매수를 막는다(`[동시위험한도]`).
- 오버나이트 3중 선별·익일 갭 손절(2026-12-01 2순위):
  32) `select_swing_overnight_codes`는 세후 손실 종목을 무조건 정리하고(기존 규칙 유지), 수익 종목은
     4조건 중 3개 이상 충족해야 유지한다. ①세후 +0.5% 이상 ②당일 고점 대비 -1.0% 이내
     ③당일 등락률 +10% 이하 ④코스피·코스닥 모두 -0.8% 초과(약세장 아님). 데이터가 없는 조건은 미충족으로 본다.
  33) 익일 시초가 갭 하락 손절: 전일부터 보유한 종목이 09:00~09:15에 -2.5% 이하면 `[익일갭손절]`로 즉시 전량 매도하고,
     09:05~09:10에 -1.5~-2.5%이면서 당일 시초가 아래 음봉이 계속되면(반등 미확인) `[익일갭조기정리]`로 정리한다.
     보유 종목 물타기·추가매수는 여전히 금지(봇 관리 종목은 신규 매수 후보에서 제외).
- 트랙 A·B 성과 분리(2026-12-01 3순위):
  34) `recent_outcomes_a`(주도주 눌림) / `recent_outcomes_b`(하락 반등)로 승패를 따로 쌓고(전체 `recent_outcomes`는 호환 유지),
     `get_adaptive_scale(track)`이 트랙별 2연패·승률 40% 미만만 보고 50% 방어를 적용한다(A 연패가 B 비중을 깎지 않음).
  35) `trailing_state[code]["track"]`(A/B)·`entry_day`·`entered_at`·`name`을 기록하고, 전량 청산 시
     `[청산요약] {code} {name} [Track=A] 진입 … → 청산 … | 보유 …분 | 사유=… | 순손익 …원 (…%)` 1줄과
     logs/nh_exit_log.jsonl 1행을 남긴다.
- 수익성+안정성 최종 통합 패치(2026-12-01 사용자 확정: 45분 회전·20위 정예화·VWAP·매도벽·09:05 이후 진입·상한 10%):
  36) 2단계 시간 감쇠 기회비용 회전(Freqtrade minimal_roi): 30분(1,800초) 경과·1차 익절 전·현재 >= +1.5%면
     `🔄 [기회비용회전-30m]`, 45분(2,700초) 경과·1차 익절 전·현재 >= +0.5%면 `🔄 [기회비용회전-45m]`으로 전량 익절 회전해
     다음 주도주 슬롯을 비운다(15:14~15:18 스윙 유지 종목은 제외).
  37) 거래대금 상위 20위 정예화: `scan_leading_stocks`가 거래대금 순 정렬 후 상위 20종목만 후보로 돌려준다.
  38) 트랙 A VWAP 위 진입: 당일 1분봉 확정봉 VWAP을 구해 현재가 >= VWAP일 때만 트랙 A 진입을 허용한다.
     분봉 조회 실패·봉 부족이면 `[VWAP미확인]` 경고 후 기존 필터를 유지한다(차단 아님).
  39) 거대 매도벽 회피: 현재가 응답의 매도 1~5호가 잔량 > 매수 1~5호가 잔량 × 3.0 이면 `[매도벽회피]`로 진입 스킵.
     잔량을 모르면 1시간 1회 `[매도벽미확인]` 경고 후 기존 필터 유지(추가 API 호출 없음).
  40) 09:00~09:05 시초가 흔들림 회피: `[장초반대기] 09:05 이후 신규 진입`으로 신규 단타 매수를 건너뛰고,
     보유·오버나이트 종목의 갑 손절·감시는 그대로 수행한다(2026-12-02: 장 시간 자체를 09:00부터 열어
     익일갭손절이 실제로 돌게 수정 — 아래 54).
  41) 트랙 A 상한 축소: MAX_CHANGE_PCT 12% → **10%**(+10% 초과 과열주는 추격하지 않는다).
  42) 트랙 A 거래량 패턴: 1분봉 반등 확인에 '눌림 구간 거래량 수축 → 반등 봉에서 직전 봉 대비 재증가'를 추가로 요구한다.
- 레퍼런스 보완·리뷰 반영(2026-12-01: ChatGPT 단타 봇 레퍼런스 · 제미나이 실전 단타 봇 2건 · 셋톡 키링#352·부이#353):
  43) KRX 7단계 호가 단위를 경계값까지 재정렬하고(2,000→5 / 5,000→10 / 20,000→50 / 50,000→100 / 200,000→500 / 500,000→1,000),
     지정가 주문도 place_order에서 호가 단위로 내림 정렬해 호가에 없는 가격이 나가지 않게 한다.
  44) `RISK_PER_TRADE_PCT` 네임스페이스 분리: `NH_RISK_PER_TRADE_PCT` → `RISK_PER_TRADE_PCT`(공용·하위 호환) → 0.6 순서로 읽어
     같은 `.env`를 쓰는 업비트 봇(0.35%)과 값이 서로 덮지 않게 한다.
  45) VI·거래정지 제외: 현재가 응답(UNT)의 `vi_type_code`(1=VI발동 KRX·2=NXT)·`sltr_yn`(Y=정리매매)만 보고 `[VI발동제외]`로 신규 매수를 건너뛴다.
     필드가 없거나 조회 실패면 `[VI미확인차단]`(종목별 10분 1회 로그)로 **신규 매수를 건너뛴다(fail-closed, 2026-12-02)**.
     단일가매매·호가 대기 위험을 감수하지 않는다. 보유 종목의 손절·트레일링·매도 감시는 이 가드와 무관하게 계속 돈다.
  46) 트랙 A 반등 확인 우회 버그 수정: 가격이 올랐더라도(cur > prev) pullback_volume=True면 분봉 반등·눌림 거래량 패턴을 반드시 통과한다.
  47) 매도벽 빈 호가 방어: 매도·매수 1~5호가 잔량이 모두 0인 불완전 응답은 '벽 없음'으로 통과시키지 않고 `[매도벽미확인]` 경로로 보낸다.
  48) 잔고 연속조회 완결성: cts(연속조회 키)·has_next가 남아 있는데 페이지가 끊기거나(20페이지·cts 반복·2페이지 이후 실패),
     실패 응답(`[잔고불완전]`)으로 행이 비면 부분 목록으로 보유를 판단하지 않고 이번 순회를 보류한다(RuntimeError).
     부분 목록을 그대로 쓰면 페이지에 없는 동봇 보유주가 `장외 매도`로 오인돼 trailing_state·bot_managed_qty가 삭제될 수 있다.
  49) 미체결 조회 최상위 성공 확인: `Output_0`이 빈 배열이어도 rsp_msg/rsp_cd가 실패(예: 13642 ‘일자가 정합성에 맞지 않습니다’)면
     None(알 수 없음)을 돌려 '미체결 없음'으로 통과시키지 않는다. VM 실응답의 정상 0건은 rsp_cd 11512 ‘데이터가 존재하지 않습니다.’이다.
- 정적 검토 마무리(2026-12-01 셋톡 부이 #361·키링 #362):
  50) 빈 응답(`_ok_empty_response`) 판정을 **rsp_cd 화이트리스트(11512·00000·00166·00218)만** 정상으로 본다.
     ‘존재하지 않습니다’ 같은 메시지 문구만으로 통과시키지 않아, 오류 코드 + ‘계좌가 존재하지 않습니다’ 응답이
     ‘미체결 없음·보유 0건’으로 새는 것을 막는다(회귀 테스트 `test_empty_response_rejects_error_code_with_not_found_message`).
  51) 잔고 연속조회에서 `has_next=True`(또는 `cts_flag='Y'`)인데 `cts`가 비어 있으면 완료로 보지 않고
     `[잔고불완전]`으로 이번 순회를 보류한다(`RuntimeError`) — 1페이지 목록만 전체 잔고로 쓰지 않는다(셋톡 키링 #362-1).
  52) `RISK_PER_TRADE_PCT` 모듈 초기 대입은 `env_risk_per_trade_pct()`를 거친다. 공용 `RISK_PER_TRADE_PCT`가
     비숫자여도 import 단계에서 ValueError 없이 기본값(0.6)으로 폴백한다(키링 #362-2 회귀 테스트로 고정).
 53) 잔고 스냅샷 상세 검증 강화(셋톡 큐 #373·키링 #371): `get_holdings_and_cash()`가
     ① 요약(Output_0)의 예수금·주문가능현금 필드가 하나도 없거나 비숫자·NaN·Inf·음수면,
     ② 종목 행이 객체가 아니거나 종목코드가 6자리 숫자가 아니거나 보유수량 필드가 없거나 수량·평단이
        비숫자·NaN·Inf·음수이거나, ③ 같은 종목코드가 두 번 오면
     `[잔고불완전]`으로 이번 순회 매매를 보류한다(`RuntimeError`). 부분·모순 된 스냅샷으로 매도·추적삭제를 하지 않는다.
     실응답에는 종목명·코드가 빈 0수량 대응 행이 정상으로 섞여 오므로 그런 행은 건너뛰고(수량이 살아 있으면 보류),
     평단이 비었거나 0인 보유 행은 '평단 미제공'으로 보아 포지션을 버리지 않고 그 종목만 판단을 건너뛴다.
- 제미나이 진단 4건 보완(2026-12-02):
  54) `is_market_open()`을 09:00~15:30으로 연다(예전 09:05). 09:00~09:04에 `monitor_positions()`가 돌지 않아
     익일 시초가 갭 손절(`OPENING_GAP_WINDOW` 09:00~09:15, -2.5%)이 비어 있던 사각지대를 없앤다.
     **신규 매수만** `is_opening_quiet_window()`(09:00~09:05)·`is_buy_window()`(09:10~14:50)로 막는다.
  55) 시각 표기 `datetime.fromtimestamp(..., tz=KST)`: 손절체결품질 로그의 요청·확인시각과 미체결 대사 시각이
     UTC 서버에서 9시간 빠르게 남던 오차를 없앤다.
  56) USE_MOCK 시세 파싱을 실전과 일치: `_naver_mock_quote()`가 네이버 당일 `price` 행에서
     현재가·고가·저가·시가·거래량 5개를 모두 채운다. 예전에는 `basic` 응답에 고가가 없어 **고가=현재가**,
     시가·저가·거래량=0 으로 실전(NH currentPrice)과 값이 달라 스윙 판정이 모의에서만 틀렸다.
  57) 네이버 조회에 `naver_get()`(requests.Session 재사용 + 0.12초 간격)을 쓴다: 일봉·분봉·지수·등락률·
     모의시세 조회가 매번 연결을 새로 열지 않아 지연·차단 위험이 줄어든다(Session 없는 환경은 requests.get 폴백).
- 제미나이 5파일 검증 → 셋톡 부이 #426 보완(2026-12-02):
  58) 1차(절반) 익절 매도가 pending으로 남았다가 지연·부분 체결로 확정되면 `sync_half_tp_fill()`이
     `half_sold=True`·`trailing_active=True`·본절 잠금(+0.3%)을 동기화한다(`place_order(is_half_tp=)` →
     pending·상태 파일에 보존). 전에는 즉시 체결 경로만 걸어 남은 절반이 트레일링 없이 방치됐다.
  59) `adopt_open_order_for_uncertain()` 끝의 도달 불가 `return False` 정리(정적 결함 제거).
  60) `sync_manual_liquidations()`·잔고 목록 정리 모두 `BALANCE_ZERO_CONFIRM=2` 연속 빈 잔고 확인 후에만
     수동 청산으로 판정한다(`update_balance_zero_streaks`·`balance_zero_confirmed`). 브로커의 일시 빈 잔고
     응답 한 번으로 bot_managed_qty·trailing_state가 지워져 손절 감시가 끊기는 것을 막는다(불완전 응답은 카운트 리셋).
- 기본값: DRY_RUN = True, USE_MOCK = True (실전 서버는 환경변수 DRY_RUN=false, USE_MOCK=false 명시)
- 설치: pip install nhplug requests python-dotenv
"""

import json
import math
import os
import re
import time
import pathlib
import smtplib
from decimal import Decimal, ROUND_DOWN
from email.header import Header
from email.mime.text import MIMEText
from datetime import datetime
from zoneinfo import ZoneInfo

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

MAX_BUDGET_PER_STOCK = 350_000   # 종목당 매수 금액 (원) — '35만 원 × 최대 4종목 ≈ 총 137만 원'(2026-12-02 사용자 선택으로 25만→35만 상향)
# 리스크 기반 매수금액(최종본 지시서 3-4/4-1 → 2026-12-01 1순위 개정): 계좌 시드의 0.6%를 거래당 허용 손실로 두고,
# (손절폭 2.5% + 비용 0.22% + 예상슬리피지 0.18% = 2.90%)로 나눈 금액을 상한으로 쓴다.
# 166만 × 0.6% = 9,960원 → 9,960 ÷ 2.90% ≈ 343,448원 → 35만 원 상한과 4종목 ≈ 137만 원(예수금 166만)으로 정렬.
NH_SEED_KRW = int(os.getenv("NH_SEED_KRW", "1660000") or 1_660_000)   # 실계좌 운용 시드(원) — 2026-12-02 예수금 1,660,977원 기준
def env_risk_per_trade_pct(default: float, specific_key: str = "NH_RISK_PER_TRADE_PCT") -> float:
    """거래당 허용 손실(%)을 환경변수에서 읽는다 — 봇별 네임스페이스 우선(2026-12-01).

    NH·업비트 봇이 같은 `.env`를 쓰면 `RISK_PER_TRADE_PCT` 하나로는 0.6%(NH)과 0.35%(업비트)가
    서로 덮어쓴다. 그래서 `NH_RISK_PER_TRADE_PCT` → `RISK_PER_TRADE_PCT`(하위 호환) → 기본값 순으로
    먼저 읽는다. 값이 비었거나 숫자가 아니면 기본값으로 안전 폴백한다.
    """
    raw = os.getenv(specific_key) or os.getenv("RISK_PER_TRADE_PCT") or ""
    try:
        val = float(raw) if str(raw).strip() else float(default)
    except (TypeError, ValueError):
        return float(default)
    return val if (math.isfinite(val) and val > 0) else float(default)


# 거래당 허용 손실(% of 시드): NH_RISK_PER_TRADE_PCT 우선, 없으면 RISK_PER_TRADE_PCT(공용), 기본 0.6
RISK_PER_TRADE_PCT = env_risk_per_trade_pct(0.6)
EXPECTED_SLIPPAGE_PCT = 0.18      # 리스크 산식에 넣는 예상 슬리피지(%p) — 시장가 손절 체결 여유
MAX_TOTAL_RISK_PCT = 2.5          # 동시 포지션(보유+미체결 매수) 총예상손실 한도(% of 시드) = 41,500원(시드 166만)
MIN_SHARES_PER_TRADE = 2          # 산출 예산으로 2주 미만이면 절반 익절이 불가해 스킵
MAX_HOLDINGS = 4                 # 동시 최대 보유 종목 수 — '수동 장기 보유주(ignored_codes) 제외 순수 봇 단타 관리 종목' 기준(1순위: 5→4)
MAX_SWING_OVERNIGHT = 2          # 장 마감(15:14~15:18)에 오버나잇 스윙으로 유지하는 최대 종목 수(나머지는 정리)
# 오버나이트 3중 선별(2026-12-01 2순위): 아래 4개 조건 중 3개 이상 충족해야 오버나잇 유지(세후 손실 종목은 무조건 정리)
SWING_NET_MIN_PCT = 0.5          # 조건1: 세후 순수익률 +0.5% 이상
SWING_HIGH_GAP_MAX_PCT = -1.0    # 조건2: 현재가가 당일 고점 대비 이 값(%) 이내 — 고점 밀림 종목 제외
SWING_DAY_CHANGE_MAX_PCT = 10.0  # 조건3: 당일 등락률 +10% 이하 — 과열 급등주 익일 갭락 회피
SWING_INDEX_WEAK_PCT = -0.8      # 조건4: 코스피·코스닥 중 -0.8% 이하 약세가 없어야 함(시장 약세장 오버나이트 회피)
SWING_MIN_CONDITIONS = 3         # 위 4조건 중 최소 충족 개수
SWING_DAY_CHANGE_CACHE_SEC = 60  # 당일 등락률 캐시(초) — 15:14~15:18 매 순회 반복 조회 방지
SWING_INDEX_CACHE_SEC = 60       # 지수 등락률 캐시(초)
# 익일 시초가 갭 하락 전용 손절(2순위)
OPENING_GAP_WINDOW = (900, 915)      # 시초 갭 하락 손절 창(09:00~09:15) — 이 창에서 -2.5% 이하면 즉시 전량
OPENING_EARLY_WINDOW = (905, 910)    # 조기 정리 창(09:05~09:10) — -1.5~-2.5% & 시초가 아래 음봉 지속이면 정리
OPENING_EARLY_PNL_PCT = -1.5         # 조기 정리 하한(%) — 이보다 더 빠지면 위 -2.5% 손절 규칙이 처리
MAX_DAILY_BUYS = 20              # 하루 최대 신규 매수 횟수 (익절 후 회전 포함, 손절2회/-5만원 시 중단)
#  2026-12-02 원석님 요청: 10 → 20 상향. 아래 일일 손실 -5만원·손절 2회 중단·VI 미확인 차단은 그대로 유지한다.
MAX_DAILY_STOP_LOSSES = 2        # 하루 손절 2회 발생 시 당일 신규 매수 자동 중단
# 일일 손실 한도 검토(2026-12-01 지시서 3-3): -50,000원은 종목당 35만원·손절 -2.5%(약 8,750원) 기준
# 약 5~6회 손절에 해당해 과도한 중단 위험이 없어 **그대로 유지**한다(임의로 중단 폭을 줄이지 않음).
# 대신 기존 보유주 수동 이관 종목(214450 등)의 실현 손익은 daily_manual_realized_pnl_krw로 분리해
# 이 한도 판정에서 제외한다(봇 단타 손익만으로 서킷브레이커 판정).
MAX_DAILY_LOSS_KRW = -50_000     # 하루 누적 손절액 한도 (초과 시 당일 신규 매수 중단)
MIN_CASH_RESERVE_KRW = 10_000    # 최소 남겨둘 여유 예수금 (수수료/세금 대비)
CHECK_INTERVAL_SEC = 60          # 감시 주기 (초)
MAX_QUOTE_FAILURES = 3           # 시세 조회 연속 실패 이 값 이상이면 신규 매수 중단(보유 0개일 때도 동작)
ORDER_COOLDOWN_SEC = 180         # 동일 종목 중복 주문 방지 잠금 시간 (초)

# 익절 / 트레일링 / 손절 설정
FIRST_TAKE_PROFIT_PCT = 3.0      # 1차 절반 익절 기본값 (%) — ATR 계산 불가 시 폴백
FINAL_TAKE_PROFIT_PCT = 15.0     # 최종 목표 익절 기준 (%)
TRAILING_DROP_PCT = 1.5          # 트레일링 활성화 후 고점 대비 하락 시 매도 (% · +3~5% 구간)
TRAILING_DROP_WIDE_PCT = 2.5     # +6% 이상 강한 주도주 트레일링 여유폭 (%)
STOP_LOSS_PCT = -2.5             # 손절 기준 (%)
# 지시서 3-2: 실질 손익 = 평가손익 - 증권거래세(매도 0.20%) - 왕복 수수료(0.02% = 편도 0.01% × 2)
NH_FEE_RATE_PER_SIDE = 0.0001              # 편도 수수료 0.01% → 왕복 0.02%
KRX_SELL_TAX_RATE = 0.0020                 # 증권거래세 0.20% (매도 금액 기준)
SECURITIES_TRANSACTION_TAX_RATE = KRX_SELL_TAX_RATE   # (별칭·하위호환)
NH_ROUND_TRIP_FEE_RATE = NH_FEE_RATE_PER_SIDE * 2
# 매도세 0.20% + 왕복 수수료 0.02% = 0.22% (편도 0.01% × 2 + 0.20%)
NH_COST_PCT = (KRX_SELL_TAX_RATE + NH_ROUND_TRIP_FEE_RATE) * 100.0  # 0.22%

# 매정 트레이더 전략집(Trend Standard Pro) 파라미터 (2026-12-01)
ATR_PERIOD = 14                  # ATR 기간(일봉 14)
TP1_ATR_MULT = 2.5               # 1차 익절 = ATR(%) × 2.5
TP1_MIN_PCT = 2.0                # 1차 익절 하한(%)
TP1_MAX_PCT = 5.0                # 1차 익절 상한(%)
BEP_LOCK_PCT = 0.3               # 1차 익절 후 본절 잠금(수수료·세금 포함 최소 +0.3%)
ZL_MACD_FAST = 12                # Zero Lag MACD 단기
ZL_MACD_SLOW = 26                # Zero Lag MACD 장기
ZL_MACD_SIGNAL = 12              # Zero Lag MACD 시그널
ZL_MACD_MIN_BARS = 45            # 이보다 적으면 기존 로직으로 안전 폴백
DAILY_BAR_CACHE_SEC = 240        # 일봉(ATR·Zero Lag MACD) 조회 캐시(초)

# 스캐너 필터 (잡주/고점 추격 방지)
MIN_PRICE = 5_000                # 최소 주가 (5천원 미만 저가주 제외)
MIN_CHANGE_PCT = 2.0             # 당일 최소 상승률 (%)
MAX_CHANGE_PCT = 10.0            # 당일 최대 상승률 (+10%까지, 2026-12-01 상한 축소 12→10%: 과열 추격 회피)
MIN_TRADING_VALUE_MILLION = 30_000  # 최소 거래대금 300억원 (백만원 단위: 30,000)
PULLBACK_MIN_PCT = -3.5          # 당일 고점 대비 눌림 하한 (%)
PULLBACK_MAX_PCT = -1.0          # 당일 고점 대비 눌림 상한 (%)
MARKET_PANIC_PCT = -1.5          # 코스피/코스닥 중 하나라도 이 이하 급락 시 신규 매수 정지 (%)
MAX_DATA_DELAY_SEC = 5.0         # 시세 응답 지연이 이 초를 넘으면 해당 후보 신규 매수 스킵
# 수익성+안정성 최종 통합 패치(2026-12-01 사용자 확정)
SCAN_CANDIDATE_LIMIT = 20        # 거래대금 상위 20위까지만 후보로 쓴다(기존 50 → 20 정예화)
OPENING_QUIET_WINDOW = (900, 905)   # 09:00~09:05 시초가 흔들림 — 신규 단타 진입 금지(보유 감시는 정상)
TIME_ROTATION_SEC = 2700         # 2단계: 45분 경과 시 회전 청산 검토
ROTATION_MIN_PNL_PCT = 0.5       # 2단계 최소 수익률(>= 0.5%면 전량 익절 회전)
ROTATION_STAGE1_SEC = 1800       # 1단계: 30분 경과
ROTATION_STAGE1_MIN_PNL_PCT = 1.5  # 1단계 최소 수익률(>= 1.5%면 전량 익절 회전)
SELL_WALL_RATIO = 3.0            # 매도 1~5호가 잔량 > 매수 1~5호가 잔량 × 3.0 → 거대 매도벽 회피
SELL_WALL_DEPTH_MAX_AGE_SEC = 60 # 현재가 응답의 호가 잔량을 쓴 유효 시간(초)
VWAP_MIN_BARS = 5                # 당일 1분봉 VWAP 계산 최소 확정봉 수

# ── 신규 매수 상품 필터: ETF·ETN·스팩 제외 (2026-12-02 원석님 요구) ──────────────────
# 단타 신규 매수는 '변동성 있는 개별 주도주'만 한다. ETF·ETN·스팩은 거래대금 상위에 늘 올라오지만
#  지수·섹터를 따라 움직여 개별 주도주 눌림 전략의 대상이 아니다(12-02 봇이 KODEX 200·TIGER 200·
#  TIGER 반도체TOP10·KODEX AI전력핵심설비를 매수한 뒤 사용자 요청).
#  ※ 이미 보유 중인 ETF(069500·102110·396500 등)의 매도·트레일링·청산 감시는 이 필터와 무관하다!
#    이 필터는 '신규 매수 후보 스캔'과 '매수 직전'에서만 쓰고, monitor_positions·place_order(sell)에는 쓰지 않는다.
ETF_ETN_SPAC_HARD_KEYWORDS = ("ETF", "ETN", "스팩", "레버리지", "인버스", "합성", "선물", "채권")
ETF_ETN_BRAND_KEYWORDS = (
    "KODEX", "TIGER", "RISE", "ACE", "SOL", "PLUS", "HANARO", "KOSEF", "KIWOOM", "TIMEFOLIO",
    "ARIRANG", "KBSTAR", "WOORI", "BNK", "FOCUS", "TREX", "마이다스", "히어로즈", "파워",
)
# 브랜드 글자가 한글 단어와 겹치는 토큰: '파워'는 교보악사자산운용의 실제 ETF 브랜드('파워 200'·
#  '파워 고배당저변동성')이면서 '파워로직스'·'파워넷' 같은 개별주의 첫 글자이기도 하다.
#  실제 ETF는 브랜드 뒤를 띄어 쓰므로, 브랜드 바로 뒤에 한글이 이어지면 개별주 이름으로 보고 통과시킨다.
ETF_ETN_WORDLIKE_BRAND_KEYWORDS = ("파워",)
ETF_SKIP_LOG_INTERVAL_SEC = 1800  # 같은 종목 ETF 제외 로그는 30분에 1회만(60초 순회 로그 스팸 방지)

# 체결 확인 (주문 '접수'와 '체결'은 다르다) - 접수 직후 이만큼 기다렸다가 실제 체결을 조회
ORDER_FILL_WAIT_SEC = 2.0            # 주문 접수 후 첫 체결조회까지 대기 (초)
ORDER_FILL_RETRIES = 3               # 체결조회 재시도 횟수
ORDER_FILL_RETRY_INTERVAL_SEC = 1.5  # 재시도 간격 (초)
PENDING_STALE_SEC = 900              # 이 시간이 지나도 미체결이면 계좌 미체결 목록으로 정리 시도 (초)
RECONCILE_WARN_INTERVAL_SEC = 600    # 보존 매수 추적 '수동 대사 필요' 경고 최소 간격(초) — 매 순회 반복 방지
PARKED_UNCERTAIN_MAX_SEC = 7200      # uncertain 보존 매수 추적 자동 해제(슬롯 반환) 기준 — 2시간

# DRY_RUN 모의 계좌 (실제 계좌에 접근하지 않고 로직만 검증)
DRY_RUN_START_CASH = 1_000_000

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_state_nh.json")
BASE_DIR = pathlib.Path(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = BASE_DIR / "logs"          # 학습·손절 슬리피지 로그 디렉터리(테스트에서 임시 경로로 교체 가능)
# 무인 장기 가동 시 기록 파일이 디스크를 무한 누적하지 않게 .N 백업으로 돌린다(2026-12-02)
LOG_MAX_BYTES = int(os.getenv("BOT_LOG_MAX_BYTES", str(5 * 1024 * 1024)) or 5 * 1024 * 1024)
LOG_BACKUPS = int(os.getenv("BOT_LOG_BACKUPS", "3") or 3)
KST = ZoneInfo("Asia/Seoul")         # 지시서 1: 모든 날짜 경계를 KST로 명시
KST_TZ = KST
LOCK_DIR = BASE_DIR / "locks"        # 단일 인스턴스 잠금 디렉터리(테스트에서 임시 경로로 교체 가능)
LOCK_FILE = str(LOCK_DIR / "nh_bot.lock")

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
parked_buy_orders = {}   # {code: info} 매도(손절·청산)를 막지 않으려고 pending 자리에서 옮겨 보존한 '매수' 추적(부이 #310)
unresolved_side_orders = {}   # {code: info} side가 빈 값/미분류라 매수·매도를 단정할 수 없는 보존 추적(부이 #337-5)
#  — 자동으로 버리지 않고 슬롯 점유·동일 종목 재매수 차단을 유지하며 사람이 거래소 주문내역을 확인한다.
last_order_ts = {}       # {code: float} 중복 주문 쿨다운용 마지막 주문 시각
# 잔고 0 확정에 필요한 '연속 빈 잔고' 확인 횟수(부이 #426): 브로커의 일시 빈 잔고 응답 한 번으로
# bot_managed_qty·trailing_state를 지우면 손절 감시가 끊긴다 → 연속 2회 확인 후에만 수동 청산으로 판정.
BALANCE_ZERO_CONFIRM = 2
balance_zero_streak = {}   # {code: float} 잔고 목록에서 연속으로 빠진 횟수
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
recent_outcomes = []  # 최근 매매 결과 (+1: 익절, -1: 손절, 최대 10건) -> 자동 적응용(전체 기록·호환 유지)
recent_outcomes_a = []  # 트랙 A(주도주 눌림) 전용 승패 기록(3순위)
recent_outcomes_b = []  # 트랙 B(하락 반등) 전용 승패 기록(3순위)
TRACK_A = "A"           # 주도주 눌림(leader)
TRACK_B = "B"           # 하락 반등(rebound)
TRACK_LABEL = {TRACK_A: "주도주눌림", TRACK_B: "하락반등"}
ignored_codes = set()    # 기존 장기 보유 종목 보호 목록

NAVER_EMAIL = os.getenv("NAVER_EMAIL", "")
NAVER_APP_PW = os.getenv("NAVER_APP_PW", "")
REPORT_TO_EMAIL = os.getenv("REPORT_TO_EMAIL", NAVER_EMAIL)
# 일일정산 발송 방식(2026-12-01 사용자 지시): 이메일 발송을 중지하고 정산 파일로만 남긴다.
# (피클이 이 파일을 구글 드라이브로 올려 사용자가 직접 볼 수 있게 한다)
EMAIL_SENDING_ENABLED = os.getenv("SUMMARY_EMAIL_ENABLED", "false").strip().lower() in ("true", "1", "yes")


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
        "recent_outcomes_a": recent_outcomes_a[-10:],
        "recent_outcomes_b": recent_outcomes_b[-10:],
        "ignored_codes": sorted(ignored_codes),
        "bot_managed_qty": bot_managed_qty,
        "trailing_state": trailing_state,
        "daily_trades": daily_trades,
        "pending_orders": pending_orders,
        "parked_buy_orders": parked_buy_orders,
        "unresolved_side_orders": unresolved_side_orders,
        "last_order_ts": last_order_ts,
        "dry_run_positions": dry_run_positions,
        "dry_run_cash": dry_run_cash,
    }
    tmp_file = f"{STATE_FILE}.tmp"
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            # 원자적 교체 전에 디스크에 확실히 내려보낸다: 전원·프로세스 중단 시 빈 파일/꼬리 잘림 방지
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_file, STATE_FILE)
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
    """KST 기준 오늘 날짜(YYYY-MM-DD) — 일일 리셋·날짜 비교의 단일 기준."""
    return get_kst_now().strftime("%Y-%m-%d")


def today_str_now() -> str:
    """(하위호환) 예전 이름. 이제는 KST 기준으로 계산한다."""
    return today_kst_str()


def krx_tick_size(price) -> int:
    """KRX(한국 주식) 정규시장 7단계 호가 단위(2023 호가단위 개편 기준).

    경계값을 재정렬해 정확히 맞춘다(2026-12-01):
      2천 미만 1 · 5천 미만 5 · 2만 미만 10 · 5만 미만 50 · 20만 미만 100 · 50만 미만 500 · 50만 이상 1,000
    → 경계값 자체는 **상위 단계**에 속한다(2,000→5, 5,000→10, 20,000→50, 50,000→100, 200,000→500, 500,000→1,000).
    숫자가 아니거나 0 이하·NaN·inf면 1원(가장 촘촘한 단위)로 안전 처리한다.
    """
    try:
        p = float(price)
    except (TypeError, ValueError):
        return 1
    if not math.isfinite(p) or p < 2_000:
        return 1
    if p < 5_000:
        return 5
    if p < 20_000:
        return 10
    if p < 50_000:
        return 50
    if p < 200_000:
        return 100
    if p < 500_000:
        return 500
    return 1_000


def floor_to_krx_tick(price) -> int:
    """KRX 호가 단위로 내림(지시서 4-2). 반올림하면 호가에 없는 가격이 된다.

    숫자가 아니거나 0 이하·NaN·inf면 0을 돌린다(호가로 만들 수 없는 값 → 호출부가 거래를 보류).
    """
    try:
        val = float(price)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(val):
        return 0
    try:
        d = Decimal(str(val))
        t = Decimal(int(krx_tick_size(val)))
        return int((d / t).to_integral_value(rounding=ROUND_DOWN) * t)
    except Exception:
        return 0


def compute_net_pnl(avg_price, fill_price, qty) -> dict:
    """매도 실질 손익(지시서 3-2): 평가손익 - 증권거래세 - 왕복 수수료.

    반환: gross_krw·tax_krw·fee_krw·net_pnl_krw·net_pnl_pct(매수금액 대비)
    """
    out = {"gross_krw": 0.0, "tax_krw": 0.0, "fee_krw": 0.0, "buy_fee_krw": 0.0, "sell_fee_krw": 0.0,
           "net_pnl_krw": 0.0, "net_pnl_pct": 0.0, "fee_and_tax_pct": 0.0}
    try:
        avg = float(avg_price or 0)
        fill = float(fill_price or 0)
        q = float(qty or 0)
    except Exception as e:
        print(f"[손익계산경고] compute_net_pnl 입력 해석 실패({type(e).__name__}: {e}) → 손익 미집계(0)로 처리")
        return out
    if avg <= 0 or fill <= 0 or q <= 0:
        return out
    if not (math.isfinite(avg) and math.isfinite(fill) and math.isfinite(q)):
        return out   # NaN·inf면 손익을 만들지 않는다(0 반환 = 미집계)
    buy_amount = avg * q
    sell_amount = fill * q
    gross = sell_amount - buy_amount
    sell_tax = sell_amount * KRX_SELL_TAX_RATE
    buy_fee = buy_amount * NH_FEE_RATE_PER_SIDE
    sell_fee = sell_amount * NH_FEE_RATE_PER_SIDE
    tax, fee = sell_tax, buy_fee + sell_fee
    net = gross - buy_fee - sell_fee - sell_tax   # 지시서: 순손익 = gross - 매수수수료 - 매도수수료 - 매도세
    out.update(gross_krw=round(gross, 2), tax_krw=round(tax, 2), fee_krw=round(fee, 2),
               buy_fee_krw=round(buy_fee, 2), sell_fee_krw=round(sell_fee, 2),
               net_pnl_krw=round(net, 2),
               net_pnl_pct=round((net / buy_amount) * 100.0, 4) if buy_amount > 0 else 0.0,
               fee_and_tax_pct=round(((buy_fee + sell_fee + sell_tax) / buy_amount) * 100.0, 4)
               if buy_amount > 0 else 0.0)
    return out


# =========================================================================
# 매정 트레이더 전략집(Trend Standard Pro): ATR 1차 익절 / Zero Lag MACD 필터
# =========================================================================
def ema_series(values, length: int) -> list:
    """EMA(지수이동평균) 시리즈. 초기값은 첫 length개의 단순평균(SMA), alpha=2/(length+1).

    반환 길이는 입력과 같고, 계산이 불가한 앞부분은 None이다(길이보다 짧은 입력은 []).
    """
    if length <= 0:
        return []
    try:
        vals = [float(v) for v in values]
    except Exception:
        return []
    if len(vals) < length:
        return []
    if any(not is_finite_number(v) for v in vals):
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
    """첫 값을 시드로 하는 단순 지수평활 EMA(웜업이 짧은 두 번째 EMA에 사용).

    표준 EMA는 첫 length개의 단순평균을 시드로 하지만, 일봉 60개(네이버 최대)처럼 이력이 짧으면
    EMA(EMA)가 계산되지 않는다. 사용 가능한 첫 값에서 바로 지수평활을 시작해 Zero Lag 식(2·EMA−EMA(EMA))을
    보존하면서도 값이 정의되게 한다.
    """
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
    """Zero Lag EMA = 2×EMA(series) − EMA(EMA(series)).

    지연을 줄인 이동평균으로, 모멘텀 전환을 한 박자 빠르게 잡기 위한 매정 전략집 방식이다.
    첫 EMA는 단순평균 시드, 두 번째 EMA는 첫 값 시드(이력이 짧은 일봉에서도 계산되도록)를 쓴다.
    반환 길이는 입력과 같고, 계산이 불가한 앞부분은 None이다.
    """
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
    """Zero Lag MACD(12/26/12): macd = ZL_EMA12 − ZL_EMA26, signal = ZL_EMA(macd, 12), hist = macd − signal.

    반환: {"macd": [...], "signal": [...], "hist": [...]} (계산 불가 구간은 None).
    """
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
    """확정봉([-2]) 기준 모멘텀 필터: hist[-2] > hist[-3](상향 전환) 또는 macd[-2] < 0(과열 아님).

    - 진행 중인 봉([-1])은 쓰지 않는다(아직 확정되지 않은 값으로 진입하지 않기 위해).
    - 봉이 부족해 MACD를 만들 수 없으면 기존 로직으로 안전 폴백(True).
      (일봉 조회 자체가 실패한 경우는 호출부 진입 필터에서 fail-closed로 막는다)
    """
    try:
        vals = [float(c) for c in closes]
    except Exception:
        return True, "계산불가-기존로직폴백"
    if len(vals) < ZL_MACD_MIN_BARS:
        return True, f"데이터부족({len(vals)}봉<{ZL_MACD_MIN_BARS})-기존로직폴백"
    macd_state = compute_zerolag_macd(vals)
    hist = macd_state.get("hist") or []
    macd = macd_state.get("macd") or []
    if len(hist) < 3 or len(macd) < 3 or hist[-2] is None or hist[-3] is None or macd[-2] is None:
        return True, "확정봉부족-기존로직폴백"
    hist_up = hist[-2] > hist[-3]
    not_overheated = macd[-2] < 0.0
    reason = (f"hist[-2]={hist[-2]:+.4f} vs hist[-3]={hist[-3]:+.4f}"
              f"({'상향' if hist_up else '하향'}), macd[-2]={macd[-2]:+.4f}"
              f"({'과열아님' if not_overheated else '과열'})")
    return bool(hist_up or not_overheated), reason


def compute_atr14(bars, period: int = ATR_PERIOD):
    """Wilder ATR(14). bars=[{"high","low","close"}...] 오래된→최신. 계산 불가면 None."""
    if not isinstance(bars, list) or len(bars) < period + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        try:
            h = float(bars[i]["high"])
            l = float(bars[i]["low"])
            pc = float(bars[i - 1]["close"])
        except Exception as e:
            warn_throttled("atr14", f"[ATR계산경고] 봉 데이터 해석 실패({type(e).__name__}: {e}) "
                                     f"→ ATR 미사용(기존 익절 기준 유지)")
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
    """ATR(14) 기반 1차 익절(%): atr_pct = ATR/진입가×100 → ATR%×2.5를 2.0~5.0%로 클램프.

    계산 불가(봉 부족·가격 이상)면 None → 호출부는 기존 3.0% 폴백을 쓴다.
    """
    atr = compute_atr14(bars)
    if atr is None or not is_valid_price(entry_price):
        return None
    atr_pct = (atr / float(entry_price)) * 100.0
    if not is_finite_number(atr_pct) or atr_pct <= 0:
        return None
    return max(TP1_MIN_PCT, min(TP1_MAX_PCT, round(atr_pct * TP1_ATR_MULT, 2)))


_DAILY_BAR_CACHE: dict[str, tuple[float, list]] = {}

# ── 네이버 시세 조회: 세션 재사용 + 호출 간 최소 간격 (2026-12-02 제미나이 진단) ──────────
# 스캔 1회에 후보 수십 종목의 시세·일봉·분봉을 연속 조회한다. 단발 연결을 매번 새로 열면
# 지연이 누적되고 반복 호출이 차단당할 수 있어 지속 연결(keep-alive)을 재사용하고 0.12초 간격을 둔다.
NAVER_MIN_INTERVAL_SEC = 0.12
_NAVER_LAST_CALL = 0.0
_NAVER_SESSION = None
_NAVER_SESSION_UNAVAILABLE = False


def _naver_polite_wait() -> None:
    """네이버 호출 사이 최소 간격 대기(마지막 호출 시각 기준)."""
    global _NAVER_LAST_CALL
    now = time.monotonic()
    delay = float(NAVER_MIN_INTERVAL_SEC) - (now - float(_NAVER_LAST_CALL))
    if delay > 0:
        try:
            time.sleep(delay)
        except Exception:
            pass
    _NAVER_LAST_CALL = time.monotonic()


def naver_session():
    """네이버 조회용 requests.Session(연결 재사용). 쓸 수 없으면 None → requests.get 폴백.

    테스트의 requests 스텁처럼 Session이 없어도 동작해야 하므로 지연 생성하고, 한 번 실패하면 재시도하지 않는다.
    """
    global _NAVER_SESSION, _NAVER_SESSION_UNAVAILABLE
    if _NAVER_SESSION is not None:
        return _NAVER_SESSION
    if _NAVER_SESSION_UNAVAILABLE:
        return None
    factory = getattr(requests, "Session", None)
    if not isinstance(factory, type):
        _NAVER_SESSION_UNAVAILABLE = True
        return None
    try:
        _NAVER_SESSION = factory()
    except Exception:
        _NAVER_SESSION_UNAVAILABLE = True
        return None
    return _NAVER_SESSION


def naver_get(url: str, headers=None, timeout: float = 5):
    """네이버 시세 GET — 세션 재사용 + 호출 간 최소 간격. 세션이 없으면 requests.get 폴백."""
    _naver_polite_wait()
    kwargs = {"timeout": timeout}
    if headers is not None:
        kwargs["headers"] = headers
    session = naver_session()
    if session is not None:
        return session.get(url, **kwargs)
    getter = getattr(requests, "get", None)
    if getter is None:
        raise RuntimeError("requests.get 없음")
    return getter(url, **kwargs)


def fetch_daily_bars_naver(code: str, count: int = 60):
    """네이버 금융 일봉(시·고·저·종가), 오래된→최신 정렬. 조회 실패면 None(0건과 구분)."""
    now_ts = time.time()
    cached = _DAILY_BAR_CACHE.get(code)
    if cached and (now_ts - float(cached[0] or 0)) < DAILY_BAR_CACHE_SEC:
        return cached[1]
    try:
        r = naver_get(
            f"https://m.stock.naver.com/api/stock/{code}/price?pageSize={int(count)}&page=1",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=5,
        )
        if r.status_code != 200:
            print(f"[일봉조회오류] {code} HTTP {r.status_code}")
            return None
        rows = r.json()
        if not isinstance(rows, list) or len(rows) < 2:
            print(f"[일봉조회오류] {code} 응답 형식 이상")
            return None
        bars = []
        for row in reversed(rows):   # 네이버는 최신 → 과거 순이므로 뒤집는다
            if not isinstance(row, dict):
                continue
            try:
                o = float(str(row.get("openPrice") or "0").replace(",", ""))
                h = float(str(row.get("highPrice") or "0").replace(",", ""))
                l = float(str(row.get("lowPrice") or "0").replace(",", ""))
                c = float(str(row.get("closePrice") or "0").replace(",", ""))
            except Exception:
                continue
            if not (is_valid_price(c) and is_valid_price(h) and is_valid_price(l)):
                continue
            bars.append({"open": o, "high": h, "low": l, "close": c})
        if len(bars) < 2:
            print(f"[일봉조회오류] {code} 유효한 일봉이 없음")
            return None
        _DAILY_BAR_CACHE[code] = (now_ts, bars)
        return bars
    except Exception as e:
        print(f"[일봉조회오류] {code} {type(e).__name__}: {e}")
        return None


def entry_strategy_check_nh(code: str, entry_price) -> tuple[bool, float, str]:
    """매수 직전 매정 전략 필터: (진입 허용, 1차 익절 %, 사유).

    - 일봉 조회 실패 → (False, 3.0, "일봉조회실패") : fail-closed(이번 후보 매수 보류)
    - 봉 부족으로 MACD 계산 불가 → 기존 로직 폴백(진입 허용)
    - ATR 계산 불가 → 1차 익절 3.0% 폴백
    """
    fallback_tp1 = float(FIRST_TAKE_PROFIT_PCT)
    bars = fetch_daily_bars_naver(code)
    if bars is None:
        print(f"[진입보류-ZLMACD] {code} 일봉 조회 실패 → fail-closed(매수 보류)")
        return False, fallback_tp1, "일봉조회실패"
    ok, reason = zerolag_macd_entry_ok([b["close"] for b in bars])
    if not ok:
        print(f"[진입제외-ZLMACD] {code} 확정봉 모멘텀 미충족({reason}) → 떨어지는 칼날 회피로 매수 보류")
        return False, fallback_tp1, "ZLMACD미충족"
    tp1 = atr_take_profit_pct(bars, entry_price)
    if tp1 is None:
        print(f"[스윙/1차익절] {code} ATR 계산 불가 → 1차 익절 {fallback_tp1:.2f}% 폴백")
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
    print(f"[본절잠금] 트레일링 바닥 {floor:+.2f}% 고정(1차 익절 후 잔여 수량은 최소 본전 이상 청산)")
    return floor


def is_finite_number(x) -> bool:
    """NaN·inf·문자 오류를 걸러내는 숫자 검증."""
    try:
        return math.isfinite(float(x))
    except Exception:
        return False


_WARN_THROTTLE_TS = {}


def warn_throttled(key: str, msg: str, interval: float = 600.0) -> None:
    """같은 진단 경고를 interval 초에 1회만 출력한다(종목·순회 반복 호출에서 로그 스팸 방지)."""
    now = time.time()
    if now - float(_WARN_THROTTLE_TS.get(key, 0.0) or 0.0) < interval:
        return
    _WARN_THROTTLE_TS[key] = now
    print(msg)


def rotate_log_if_needed(path) -> None:
    """기록 파일이 LOG_MAX_BYTES를 넘으면 .1~.N 백업으로 돌리고 새 파일로 시작한다(2026-12-02).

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


def is_valid_price(x) -> bool:
    """'쓸 수 있는 시세'인지: 유한한 숫자이고 0보다 크다.

    NaN은 비교가 전부 False라 손절·트레일링·시간외매도 판단이 통째로 건너뛰어진다(fail-open)
    → 판단을 멈추고 시세 실패 카운터만 올린다(fail-closed).
    """
    return is_finite_number(x) and float(x) > 0


def to_amount(x, default: int = 0) -> int:
    """API 문자열/숫자를 안전하게 정수 금액·수량으로 바꾼다.

    int(float('NaN'))·int(float('inf'))는 예외가 나 시세 파싱 전체가 중단되므로 0으로 낙하시킨다
    (0은 호출부에서 '시세 실패'로 처리된다).
    """
    try:
        v = float(str(x).replace(",", "").strip() or 0)
    except Exception:
        return default
    if not math.isfinite(v):
        return default
    return int(v)


def risk_based_budget(price: float) -> int:
    """리스크 기반 매수금액(지시서 3-4/4-1 → 2026-12-01 1순위 개정).

    시드×허용손실%(0.6%) ÷ (손절 2.5% + 비용 0.22% + 예상슬리피지 0.18% = 2.90%).
    166만×0.6%=9,960원 ÷ 2.9% ≈ 343,448원으로, 종목당 한도 35만 원 × 4종목 ≈ 137만 원과 정렬된다.
    기존 종목당 한도와 비교해 작은 쪽을 쓴다(이중 축소 방지: 둘 중 하나만 적용).
    """
    loss_pct = abs(float(STOP_LOSS_PCT)) + NH_COST_PCT + float(EXPECTED_SLIPPAGE_PCT)   # 2.5 + 0.22 + 0.18 = 2.90%
    if loss_pct <= 0:
        return int(MAX_BUDGET_PER_STOCK)
    risk_amount = float(NH_SEED_KRW) * (RISK_PER_TRADE_PCT / 100.0)
    return int(risk_amount / (loss_pct / 100.0))


def risk_per_position_pct() -> float:
    """포지션 1개의 총예상손실률(%) = 손절 2.5% + 비용 0.22% + 예상슬리피지 0.18% = 2.90%."""
    return abs(float(STOP_LOSS_PCT)) + NH_COST_PCT + float(EXPECTED_SLIPPAGE_PCT)


def total_risk_limit_krw() -> float:
    """동시 포지션 총예상손실 한도(원) = 시드 × 2.5% = 41,500원(시드 166만)."""
    return float(NH_SEED_KRW) * (float(MAX_TOTAL_RISK_PCT) / 100.0)


def concurrent_risk_krw(managed_holdings: dict, include_pending: bool = True) -> float:
    """보유 + 미체결 매수 예약의 총예상손실(원)을 계산한다(1순위·동시위험한도).

    - 보유: 수량 × 평단가(평단 미상이면 0으로 보고 위험을 부풀리지 않는다)
    - 미체결 매수: 잔여수량(없으면 수량) × 주문 기준가(price_ref)
    위험률은 risk_per_position_pct()(2.90%)를 곱해 원화로 환산한다.
    """
    pct = risk_per_position_pct() / 100.0
    total = 0.0
    for _code, pos in (managed_holdings or {}).items():
        try:
            qty = int(pos.get("qty", 0) or 0)
            avg = float(pos.get("avg_price") or 0)
        except Exception:
            continue
        if qty <= 0 or not is_valid_price(avg):
            continue
        total += qty * avg * pct
    if include_pending:
        for _code, info in (pending_orders or {}).items():
            if not isinstance(info, dict) or normalize_order_side(info.get("side")) != "buy":
                continue
            try:
                rem = info.get("remaining_qty")
                qty = int(float(rem if rem is not None else info.get("qty", 0) or 0))
                ref = float(info.get("price_ref") or info.get("order_price") or 0)
            except Exception as e:
                warn_throttled("risk_sum", f"[동시위험경고] 미체결 매수 수량 해석 실패({type(e).__name__}: {e}) "
                                             f"→ 해당 주문 위험 제외(과소집계 주의)")
                continue
            if qty <= 0 or not is_valid_price(ref):
                continue
            total += qty * ref * pct
    return total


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
    if normalize_order_side(info.get("side")) != "sell":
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


def has_live_buy_pending(code: str) -> bool:
    """같은 종목에 '살아있는 매수' 미체결/잠금이 있는지.

    pending_orders는 종목 1개당 1개 항목이라, 매도 pending이 매수 pending 자리를 덮어쓰면
    나중에 체결된 매수가 미관리 포지션으로 남는다.
    """
    info = pending_orders.get(code)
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
    if remain > 0:
        return True
    return str(info.get("status") or "") in LOCKED_STATUSES


def park_buy_pending(code: str, info=None) -> bool:
    """매도로 pending 자리를 비워야 할 때 '살아있는 매수 추적'을 보존 목록으로 옮긴다(부이 #310).

    pending_orders는 종목당 1건이라 매도가 자리를 쓰면 매수 추적이 사라진다. 그렇다고 매도를
    보류하면 손절이 나가지 못해 손실이 무제한이 된다. 그래서 매수 추적은 parked_buy_orders로
    옮겨 계속 대사하고(reconcile_parked_buy_orders), 매도는 진행한다.
    """
    if info is None:
        info = pending_orders.get(code)
    if not isinstance(info, dict) or normalize_order_side(info.get("side")) != "buy":
        return False
    info = dict(info)
    info["side"] = "buy"   # bid 등으로 기록된 매수도 내부 표기(buy)로 통일(부이 #324)
    parked_buy_orders[code] = info
    pending_orders.pop(code, None)
    print(f"[매수추적보존] {code} 매도 진행을 위해 매수 추적을 보존 목록으로 이동"
          f"(order_no={info.get('order_no') or '미확인'}, 잔량={info.get('remaining_qty')}, "
          f"status={info.get('status')}) → 매도 후에도 체결 대사를 계속")
    return True


def guard_pending_overwrite(code: str, side: str, intent_id: str) -> bool:
    """같은 종목의 활성 pending_orders를 신규 주문으로 덮어쓰지 않게 가드한다(부이 #267·#310).

    pending_orders는 종목당 1건만 담을 수 있으므로, 다른 주문(order_no/intent_id)이 살아 있는데
    새 주문을 등록하면 앞 주문의 체결 추적이 사라진다. True=진행 가능, False=차단(기존 추적 보존).

    부이 #310: 매도(손절·익절·긴급청산)는 '살아있는 매도 추적'만 막는다.
    - 실제로 매수가 살아 있으면 매도 전 대사(reconcile_buy_before_sell)가 먼저 정리를 시도하고,
      확인되지 않은 매수는 park_buy_pending()으로 보존한 뒤 매도를 진행한다(손절 지연이 더 큰 위험).
    - 같은 종목에 active sell pending이 이미 살아 있으면 중복 매도이므로 반드시 막는다.
    """
    info = pending_orders.get(code)
    if not pending_is_active(info):
        return True
    prev_intent = str(info.get("intent_id") or "")
    if prev_intent and intent_id and prev_intent == intent_id:
        return True
    prev_side = normalize_order_side(info.get("side"))
    if side == "sell":
        if prev_side == "buy":
            # 살아있는 매수 추적은 보존 목록으로 옮겨 체결 대사를 잃지 않게 하고 매도는 진행한다.
            park_buy_pending(code, info)
            print(f"[매도진행] {code} 활성 매수 추적은 보존 → 매도 주문 계속")
            return True
        if prev_side == "sell":
            print(f"[매도중복차단] {code} 이미 살아있는 매도 추적이 있습니다"
                  f"(order_no={info.get('order_no') or '미확인'}, intent={prev_intent or '없음'}, "
                  f"status={info.get('status')}, 잔량={info.get('remaining_qty')}) → 중복 매도 주문을 보내지 않음")
            return False
        # 3순위·1순위: side가 bid/빈 값/알 수 없는 값이면 '매도'로 단정하지 않는다 → 매도 차단 대상 아님
        #  부이 #337-5: 단, 기존 추적을 그냥 덮어쓰면 그 주문의 체결 추적이 사라진다 → 방향 미분류 보존 목록으로 옮긴다.
        print(f"[매도진행-방향미분류] {code} 기존 주문의 side={info.get('side')!r}를 매도로 단정하지 않음 "
              f"(order_no={info.get('order_no') or '미확인'}, 잔량={info.get('remaining_qty')}) → 매도 진행·기존 추적은 보존")
        if not park_unresolved_side_pending(code, info):
            print(f"[방향미분류보존-실패] {code} 기존 추적을 옮기지 못했습니다 — 수동 대사 필요(추가 확인)")
        return True
    print(f"[주문차단-덮어쓰기방지] {code} 이미 활성 {info.get('side')} 주문 추적이 있습니다"
          f"(order_no={info.get('order_no') or '미확인'}, intent={prev_intent or '없음'}, "
          f"status={info.get('status')}, 잔량={info.get('remaining_qty')}) "
          f"→ 신규 {side} 주문을 보내지 않고 기존 추적을 보존")
    return False


def park_unresolved_side_pending(code: str, info=None) -> bool:
    """side가 빈 값/알 수 없는 값인 기존 추적을 버리지 않고 보존 목록으로 옮긴다(부이 #337-5).

    매도가 pending 자리를 차지하면서 미분류 추적을 덮어쓰면 그 주문의 체결 추적이 사라진다.
    매수·매도를 단정할 수 없으므로 parked_buy_orders(매수 전용)가 아닌 unresolved_side_orders에 넣고,
    슬롯 점유·동일 종목 재매수 차단만 유지한다(자동 체결 반영은 하지 않는다).
    """
    if info is None:
        info = pending_orders.get(code)
    if not isinstance(info, dict):
        return False
    rec = dict(info)
    rec["preserved_ts"] = time.time()
    rec["preserved_reason"] = "side 미분류(빈 값) — 매도로 인한 자리 이동"
    unresolved_side_orders[code] = rec
    pending_orders.pop(code, None)
    print(f"⚠️ [방향미분류보존] {code} side={info.get('side')!r} 추적을 버리지 않고 보존 목록으로 이동"
          f"(order_no={info.get('order_no') or '미확인'}, 잔량={info.get('remaining_qty')}, "
          f"status={info.get('status')}) → 슬롯 점유·재매수 차단 유지·거래소 주문내역 수동 확인 필요")
    return True


def parked_release_allowed(info: dict, rows, still_open, balance_ok: bool) -> tuple[bool, str]:
    """보존 매수 추적을 자동으로 해제해도 되는지 판정한다(부이 #337-1·키링 #336-2).

    자동 해제(추적 삭제)는 아래가 '모두' 확인될 때만 허용한다:
      ① 잔고 대사 성공(balance_ok) ② 주문번호 확인 ③ 거래소 미체결 목록에 없음(rows 조회 성공·still_open 아님)
    하나라도 확정되지 않으면 해제하지 않는다(fail-closed) — 2시간이 지났다는 이유만으로 지우지 않는다.
    """
    if rows is None:
        return False, "거래소 미체결 목록 조회 실패"
    if still_open:
        return False, "같은 종목의 활성 매수가 거래소 미체결 목록에 있음"
    if not balance_ok:
        return False, "바로 앞 잔고 대사 실패"
    if not str((info or {}).get("order_no") or "").strip():
        return False, "주문번호(order_no) 미확인"
    return True, "잔고 대사 성공·미체결 없음·주문번호 확인"


def reconcile_unresolved_side_orders() -> int:
    """side가 미분류인 보존 추적을 자동으로 버리지 않고 확인·경고한다(부이 #337-5).

    - 주문번호가 있으면 체결·취소 결과만 조회해 **체결 0주 + 거부/취소 완료**인 건만 정리한다(영향 없음이 확인된 경우)
    - 체결이 있었다면 매수·매도를 단정할 수 없으므로 슬롯 점유·재매수 차단을 유지하고 10분에 1회 경고
    반환: 이번에 정리한 건수
    """
    done = 0
    for code in list(unresolved_side_orders.keys()):
        info = unresolved_side_orders.get(code)
        if not isinstance(info, dict):
            unresolved_side_orders.pop(code, None)
            continue
        order_no = str(info.get("order_no") or "").strip()
        q = query_order_fill(code, order_no, to_amount(info.get("qty"))) if order_no else None
        if q is not None:
            filled = to_amount(q.get("filled_qty"))
            remain = q.get("remaining_qty")
            reject = str(q.get("rejected") or "").strip()
            remain_zero = remain is not None and is_finite_number(remain) and float(remain) <= 0
            if remain_zero and filled == 0:
                unresolved_side_orders.pop(code, None)
                done += 1
                save_state(today_str_now())
                print(f"[방향분류정리] {code} 주문이 체결 0주로 종료({reject or '취소/잔량0'}) → 보존 추적 정리(영향 없음)")
                continue
        age = time.time() - float(info.get("preserved_ts") or info.get("ts") or 0)
        last_warn = float(info.get("warned_uncertain_ts", 0) or 0)
        if time.time() - last_warn >= RECONCILE_WARN_INTERVAL_SEC:
            info["warned_uncertain_ts"] = time.time()
            print(f"⚠️ [수동대사필요-방향미분류] {code} side를 알 수 없는 보존 주문이 남아 있음"
                  f"(주문번호={order_no or '미확인'}, {int(age / 60)}분 경과) → 슬롯 점유·재매수 차단 유지, "
                  f"거래소 주문내역에서 매수/매도와 체결을 직접 확인해야 합니다")
    return done


def reconcile_parked_buy_orders() -> int:
    """매도 때문에 보존 목록으로 옮긴 매수 주문의 체결을 계속 대사한다(부이 #310).

    - 주문체결 조회로 잔량 0(체결·취소 완료) 또는 거부가 확인되면 체결분만 반영하고 보존 목록에서 제거(즉시 save_state)
    - 계좌 미체결에 남아 있거나 확인 불가면 보존 유지(체결량을 모르는 채 버리지 않는다)
    - 30분 넘게 확정할 수 없으면 [수동대사필요] 경고(10분 1회)
    - status=uncertain이 2시간 넘고 계좌 미체결에도 없으면 [보존만료해제]로 슬롯 반환(무한 점유 방지)
    반환: 이번에 종료 정리한 건수
    """
    done = 0
    for code in list(parked_buy_orders.keys()):
        info = parked_buy_orders.get(code)
        if not isinstance(info, dict):
            parked_buy_orders.pop(code, None)
            continue
        order_no = str(info.get("order_no") or "").strip()
        ordered_qty = to_amount(info.get("qty"))
        q = query_order_fill(code, order_no, ordered_qty) if order_no else None
        if q is not None:
            remain = q.get("remaining_qty")
            filled_total = to_amount(q.get("filled_qty"))
            reject = str(q.get("rejected") or "").strip()
            remain_zero = (remain is not None and is_finite_number(remain) and float(remain) <= 0)
            if remain_zero or (reject and filled_total == 0):
                already = int(float(info.get("filled_qty", 0) or 0))
                new_fill = max(0, filled_total - already)
                if new_fill > 0:
                    fill_px = q.get("fill_price") if is_valid_price(q.get("fill_price")) \
                        else float(info.get("price_ref", 0) or 0)
                    record_fill(code, "buy", new_fill, float(fill_px), source="보존 매수추적 대사")
                parked_buy_orders.pop(code, None)
                done += 1
                # 부이 #324: 체결을 반영(또는 추적을 정리)한 직후 바로 저장해
                # 재시작 시 같은 체결을 다시 반영(이중 집계)하지 않게 한다.
                save_state(today_str_now())
                how = f"거부·취소 확정({reject})" if (reject and filled_total == 0) else "잔량 0 확인"
                print(f"[보존매수대사] {code} 매수 주문 종료({how}, 추가 체결 {new_fill}주) → 보존 추적 정리")
                continue
            if remain is not None and is_finite_number(remain) and float(remain) > 0:
                print(f"[보존매수대사] {code} 매수 미체결 {float(remain):.0f}주가 아직 살아 있음 → 보존 유지(다음 순회 재확인)")
                continue
        rows = fetch_unfilled_rows()
        still_open = None
        balance_ok = False   # 바로 앞 잔고 대사 성공 여부(자동 해제 판정 입력·부이 #337-1)
        if rows is not None:
            still_open = any(
                str(r.get("iem_cd", "") or "").strip() == code
                and "매수" in str(r.get("sby_dit_cd_nm", "") or "")
                for r in rows if isinstance(r, dict)
            )
            if still_open:
                print(f"[보존매수대사] {code} 계좌 미체결에 매수 주문이 남아 있음 → 보존 유지(다음 순회 재확인)")
                continue
            ok, applied = reconcile_closed_order_with_balance(code, info)
            balance_ok = bool(ok)
            if ok:
                parked_buy_orders.pop(code, None)
                done += 1
                # 부이 #324: 잔고 대사로 체결을 확정한 경우도 즉시 저장(재시작 이중 반영 방지)
                save_state(today_str_now())
                print(f"[보존매수대사] {code} 계좌 미체결 없음 + 잔고 대사로 종료 확인(추가 체결 {applied}주) "
                      f"→ 보존 추적 정리")
                continue
        age = time.time() - float(info.get("ts", 0) or 0)
        # 부이 #337-1·키링 #336-2: 2시간이 지나도 자동으로 추적을 pop하지 않는다.
        #  잔고 대사 실패·주문번호 미확인·활성 미체결이 남은 경우에는 해제하면 손절 감시에서 빠진다.
        if (str(info.get("status") or "") == ORDER_STATUS_UNCERTAIN and age > PARKED_UNCERTAIN_MAX_SEC
                and rows is not None and still_open is False):
            allowed, why = parked_release_allowed(info, rows, still_open, balance_ok=balance_ok)
            if not allowed and not info.get("manual_reconcile_required"):
                info["manual_reconcile_required"] = True
                info["manual_reconcile_since"] = time.time()
                save_state(today_str_now())
                print(f"⚠️ [수동대사이관] {code} status=uncertain {age / 3600.0:.1f}시간 경과했지만 자동 해제하지 않음"
                      f"({why}) → 보존 추적 유지(슬롯 점유·동일 종목 재매수 차단) · 거래소 주문내역 수동 확인 필요"
                      f"(주문번호={order_no or '미확인'}, 잔량={info.get('remaining_qty')})")
            if allowed:
                parked_buy_orders.pop(code, None)
                done += 1
                save_state(today_str_now())
                print(f"[보존매수대사] {code} 2시간 경과·{why} → 보존 추적 정리(추가 체결 0주 확인)")
            else:
                # 10분에 1회만 반복 경고(매 순회 스팸 방지)
                last_warn = float(info.get("warned_uncertain_ts", 0) or 0)
                if time.time() - last_warn >= RECONCILE_WARN_INTERVAL_SEC:
                    info["warned_uncertain_ts"] = time.time()
                    print(f"⚠️ [수동대사필요] {code} 보존 매수 추적이 {age / 3600.0:.1f}시간째 미확정"
                          f"({why}) → 슬롯 점유·재매수 차단 유지 · 거래소 주문내역 확인 필요"
                          f"(주문번호={order_no or '미확인'})")
            continue
        if age > PENDING_STALE_SEC * 2:
            # 부이 #324: 30분 경과 경고가 순회마다 반복되지 않게 10분에 1회만 출력
            last_warn = float(info.get("warned_uncertain_ts", 0) or 0)
            if time.time() - last_warn >= RECONCILE_WARN_INTERVAL_SEC:
                info["warned_uncertain_ts"] = time.time()
                print(f"⚠️ [수동대사필요] {code} 보존한 매수 주문의 체결 여부를 확정할 수 없음"
                      f"(주문번호={order_no or '미확인'}, {int(age / 60)}분 경과) → 거래소 주문내역 확인 필요"
                      f"({int(RECONCILE_WARN_INTERVAL_SEC // 60)}분마다 1회 경고)")
            else:
                print(f"[보존매수대사] {code} 수동 대사 대기 중(체결 미확정·{int(age / 60)}분 경과) → 보존 유지")
        else:
            print(f"[보존매수대사] {code} 체결 여부 확인 불가 → 보존 유지(다음 순회 재대사)")
    return done



def reconcile_buy_before_sell(code: str) -> bool:
    """매도 주문 전에 같은 종목의 살아있는 매수 미체결을 대사한다(매도 pending 덮어쓰기 방지).

    NH Open API에는 주문취소 경로가 없으므로 '계좌 미체결 조회'로 확인한다.
    - 계좌에 매수 미체결이 없다 → 체결·취소·거절 확정: 체결분만 반영하고 pending을 정리한 뒤 True
    - 아직 남아 있거나 확인 불가 → False. 호출부는 매도를 보류하고 매수 추적을 보존한다
    - 주문번호 없는 uncertain 잠금은 자동 해소하지 않는다(수동 대사) → 보류
    """
    if not has_live_buy_pending(code):
        return True
    info = pending_orders.get(code) or {}
    order_no = str(info.get("order_no") or "").strip()
    rows = fetch_unfilled_rows()
    if rows is None:
        print(f"[매도보류] {code} 계좌 미체결을 조회할 수 없어 매수 미체결 여부 확인 불가 → 매도 보류(추적 보존)")
        return False
    still_open = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        if str(r.get("iem_cd", "") or "").strip() != code:
            continue
        if "매수" not in str(r.get("sby_dit_cd_nm", "") or ""):
            continue
        if to_amount(r.get("ny_cns_qty")) > 0:
            still_open += 1
    if still_open:
        print(f"[매도보류] {code} 매수 미체결 {still_open}건이 계좌에 남아 있음 "
              f"→ 매도 pending으로 덮어쓰지 않고 다음 순회에서 재확인")
        return False
    if not order_no:
        print(f"[매도보류] {code} 매수 주문번호 미확인(status={info.get('status')}) "
              f"→ 자동 대사 불가(수동 확인 필요), 매도 보류")
        return False
    q = query_order_fill(code, order_no, to_amount(info.get("qty")))
    if q is not None:
        remain = q.get("remaining_qty")
        reject = str(q.get("rejected") or "").strip()
        filled_total = to_amount(q.get("filled_qty"))
        if reject and filled_total == 0:
            # 거래소가 거부·취소로 종료한 주문 = 취소 확정 근거가 있으므로 추적을 정리하고 매도를 진행한다
            print(f"[매수대사] {code} 매수 주문이 거래소에서 거부·취소로 종료({reject}, 체결 0주) "
                  f"→ 추적 정리, 매도 진행")
            pending_orders.pop(code, None)
            save_state(today_str_now())
            return True
        if remain is not None and is_finite_number(remain) and float(remain) > 0:
            print(f"[매도보류] {code} 매수 주문 잔량 {float(remain):.0f}주가 남아 있음 → 매도 보류(추적 보존)")
            return False
        filled_now = max(0.0, float(q.get("filled_qty", 0) or 0) - float(info.get("filled_qty", 0) or 0))
        if filled_now > 0:
            fill_px = q.get("fill_price") if is_valid_price(q.get("fill_price")) else float(info.get("price_ref", 0) or 0)
            record_fill(code, "buy", int(filled_now), float(fill_px), source="매도전 매수미체결 대사")
    else:
        # 미체결 목록에서 사라졌어도 주문체결 조회가 실패하면 체결량을 모른다.
        # 잔고 변화로 종료를 확정할 때만 추적을 정리하고, 모르면 보류해 재시도한다(큐 지적 1).
        ok, applied_bal = reconcile_closed_order_with_balance(code, info)
        if not ok:
            print(f"[매도보류] {code} 매수 미체결이 목록에 없지만 체결량 확인 불가 "
                  f"(주문체결 조회 실패·잔고 기준 없음) → 추적 보존, 다음 순회 재대사")
            return False
        print(f"[매수대사] {code} 계좌 미체결 없음 + 주문체결 조회 실패 → 잔고 대사로 종료 확인(추가 체결 {applied_bal}주)")
    pending_orders.pop(code, None)
    save_state(today_str_now())
    print(f"[매수대사] {code} 계좌에 매수 미체결 없음 확인 → 체결분 반영 후 추적 정리, 매도 진행")
    return True


def count_open_positions(managed_holdings: dict) -> int:
    """현재 보유(봇 관리) 종목 + 미체결 매수 예약 종목 수 = 한도 계산에 쓰는 실제 점유 칸.

    기준은 '수동 장기 보유주(ignored_codes) 제외 순수 봇 단타 관리 종목'이다(MAX_HOLDINGS=4).
    키링 #336-1·부이 #337-2: side를 normalize_order_side로 정규화해 'bid'·소문자 등으로 기록된
    매수 미체결도 빠지지 않게 한다(빈 값 미분류는 unresolved_side_orders로 따로 점유).
    """
    codes = set(managed_holdings.keys())
    codes |= {c for c, q in bot_managed_qty.items() if int(q) > 0}
    codes |= set(parked_buy_orders.keys())   # 보존한 매수 추적도 칸을 점유한 것으로 본다(부이 #310)
    codes |= set(unresolved_side_orders.keys())   # 방향 미분류 보존 추적도 칸을 점유(부이 #337-5)
    codes |= {
        c for c, o in pending_orders.items()
        if normalize_order_side(o.get("side")) == "buy" and (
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
            "is_stop_loss": bool(info.get("is_stop_loss", False))
                            or (info.get("side") == "sell" and "손절" in str(info.get("reason", ""))),
            "is_half_tp": bool(info.get("is_half_tp", False)),
            "stop_loss_counted": bool(info.get("stop_loss_counted", False)),
        }
        restored += 1
        if status in LOCKED_STATUSES:
            print(f"[재시작] {code} {info.get('side', 'buy')} 주문이 status={status}로 남아 있습니다 "
                  f"→ 재주문 금지·한도 슬롯 유지(거래소 대사로 접수 여부 확인 필요)")
    if restored:
        print(f"[재시작] 저장된 미체결 주문 {restored}건을 보유 한도 계산에 반영합니다.")


OK_EMPTY_RSP_CODES = frozenset(("11512", "00000", "00166", "00218"))


def _ok_empty_response(rsp_cd, rsp_msg) -> bool:
    """'조회 결과 0건'을 뜻하는 정상 응답인지 판단한다(2026-12-01 VM 실응답 근거).

    실응답으로 확인한 정상 빈 응답:
      - `rsp_cd 11512` / `rsp_msg '데이터가 존재하지 않습니다.'` … 미체결 조회 0건
      - `rsp_cd 00000` / `00166` / `00218` … ‘조회가 완료되었습니다’·‘계속 조회…’
    판정은 **rsp_cd 화이트리스트만** 본다(셋톡 부이 #361-1). 이전에는 메시지에 ‘존재하지 않습니다’ 같은 문구가
    있으면 무조건 정상 0건으로 통과시켜, `rsp_cd`가 오류 코드인데 문구가 ‘계좌가 존재하지 않습니다’인 응답도
    ‘미체결 없음·잔고 0건’으로 새어 나갈 수 있었다. 메시지는 로그용으로만 쓰고 판단 근거로 쓰지 않는다.
    판단이 서지 않는 코드는 False(모름)로 돌리도록 호출부가 처리한다.
    """
    code = str(rsp_cd or "").strip()
    if code in OK_EMPTY_RSP_CODES:
        return True
    if code:
        print(f"[빈응답판정] 허용되지 않은 응답 코드([{code}] {str(rsp_msg or '').strip()}) → 정상 0건으로 보지 않음")
    return False


def fetch_unfilled_rows():
    """계좌의 미체결 주문 목록(Output_0 배열). 조회 실패/불가면 None(=알 수 없음)

    `Output_0`이 빈 배열이어도 **최상위 응답(rsp_cd·rsp_msg)이 실패면 None**을 돌린다
    (실패 응답을 '미체결 없음'으로 통과시키면 중복 주문·한도 초과가 생긴다 — 2026-12-01 보완).
    """
    if not account_access_allowed():
        print("[DRY_RUN] 계좌 미체결 주문 조회 생략")
        return None
    try:
        res = call("/krstock/inquiry/v1/dailyOrderExecution", {
            "orr_dt": now_kst().strftime("%Y%m%d"),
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
    rsp_cd = res.get("rsp_cd")
    rsp_msg = str(res.get("rsp_msg", "") or "")
    if isinstance(rows, list) and rows:
        return rows
    # 여기서부턴 '행이 없음' — 성공(0건)인지 실패인지 최상위 응답으로 가린다
    if any(w in rsp_msg for w in ("오류", "실패", "거부", "불가", "부족", "맞지 않습니다", "입력하세요")):
        print(f"[미체결조회] 조회 실패([{rsp_cd}] {rsp_msg}) → 미체결 '없음'으로 단정하지 않음")
        return None
    if rows is None:
        # 응답 블록 없음: 정상 빈 조회 문구·코드일 때만 '미체결 없음'으로 본다
        if _ok_empty_response(rsp_cd, rsp_msg):
            return []
        print(f"[미체결조회] 응답 블록 없음·판정불가([{rsp_cd}] {rsp_msg}) → 미체결 '없음'으로 단정하지 않음")
        return None
    if not _ok_empty_response(rsp_cd, rsp_msg):
        print(f"[미체결조회] 빈 목록이지만 정상 0건으로 볼 수 없음([{rsp_cd}] {rsp_msg}) → 판단 불가")
        return None
    return []


def sync_unfilled_orders_from_account() -> int:
    """재시작 직후 계좌 미체결 주문을 pending_orders에 반영 (한도 초과 방지)

    거래소에서 복원한 주문이라도 기존 상태 파일에 있던 메타데이터(is_stop_loss·reason·intent_id·
    before_qty·avg_price)는 덮어쓰지 않고 보존한다. 복원된 손절 주문이 손절 한도 집계에서
    빠지지 않게 하기 위함이다(큐 지적 2).
    """
    rows = fetch_unfilled_rows()
    if rows is None:
        return 0
    added = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("iem_cd", "") or "").strip()
        if not code:
            continue
        sby_nm = str(row.get("sby_dit_cd_nm", "") or "")
        if "매수" in sby_nm:
            side = "buy"
        elif "매도" in sby_nm:
            side = "sell"
        else:
            continue
        existing = pending_orders.get(code)
        if isinstance(existing, dict) and str(existing.get("side") or side) != side:
            print(f"[미체결동기화] {code} 기존 {existing.get('side')} 추적을 {side} 미체결로 덮어쓰지 않음")
            continue
        try:
            ord_qty = int(float(row.get("orr_qty") or 0))
            cns_qty = int(float(row.get("tot_cns_qty") or 0))
            remain = int(float(row.get("ny_cns_qty") or 0))
        except Exception as e:
            print(f"[미체결동기화경고] {code} 수량 해석 실패({type(e).__name__}: {e}) → 이 주문은 한도 계산에서 건너뜀")
            continue
        if remain <= 0:
            remain = max(0, ord_qty - cns_qty)
        if remain <= 0:
            continue
        prev = existing if isinstance(existing, dict) else {}
        reason = str(prev.get("reason") or "계좌 미체결 동기화")
        is_stop_loss = bool(prev.get("is_stop_loss")) or (side == "sell" and "손절" in reason)
        pending_orders[code] = {
            "side": side,
            "qty": ord_qty or remain,
            "remaining_qty": remain,
            "filled_qty": cns_qty,
            "ts": float(prev.get("ts") or time.time()),
            "order_no": str(row.get("itg_orr_no", "") or "").strip() or str(prev.get("order_no") or ""),
            "price_ref": float(prev.get("price_ref") or row.get("orr_pr") or 0),
            "avg_price": float(prev.get("avg_price") or 0),
            "before_qty": prev.get("before_qty"),
            "reason": reason,
            "status": ORDER_STATUS_ACCEPTED,
            "intent_id": str(prev.get("intent_id") or ""),
            "is_stop_loss": is_stop_loss,
            "is_half_tp": bool(prev.get("is_half_tp", False)),
            "stop_loss_counted": bool(prev.get("stop_loss_counted", False)),
        }
        added += 1
        extra = " · 손절메타 보존" if is_stop_loss else ""
        print(f"[미체결동기화] {code} {side} {remain}주 미체결 주문 → 보유 한도 계산에 반영{extra}")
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
            "orr_dt": now_kst().strftime("%Y%m%d"),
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
        except Exception as e:
            warn_throttled("fill_row", f"[체결조회경고] 주문 행 해석 실패({type(e).__name__}: {e}) → 다음 행으로")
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


# 잔고 대사 체결량을 주문 남은 수량과 비교할 때 허용하는 오차(주식은 정수 단위)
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


def cap_balance_fill(code: str, info: dict, side: str, filled_qty, tag: str = "잔고대사") -> tuple:
    """잔고 변화로 추정한 체결량이 주문 남은 수량을 유의미하게 넘으면 상한까지만 인정한다.

    같은 종목 수동 매매·다른 주문 체결이 겹치면 잔고 변화가 내 주문 수량보다 클 수 있다.
    그 초과분까지 봇 관리 수량·실현손익에 귀속하면 보유가 부풀고 손절·한도 판정이 어긋난다(큐 #247).
    상한이 있으면 남은 수량까지만 반영하고 경고를 남긴 뒤 대사를 끝낸다(손절 매도가 영원히 보류되지 않게).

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
        print(f"[잔고대사-상한미상] {code} {side} {tag} 주문 수량 상한을 알 수 없음(qty={raw_qty!r}) "
              f"→ 잔고 변화를 체결로 귀속하지 않음(fail-closed: pending 유지·수동 대사 필요)")
        return False, 0
    if qty <= 0:
        print(f"[잔고대사-보류] {code} {side} {tag} 잔고 변화 {qty:.0f}주 이하 → 체결로 보지 않고 pending 보존")
        return False, 0
    excess = qty - cap
    if excess <= BALANCE_FILL_OVERFLOW_TOL:
        return qty, 0.0
    print(f"[잔고대사-수량초과경고] {code} {side} {tag} 체결 추정 {qty:.0f}주 > 주문 남은 수량 {cap:.0f}주 "
          f"(초과 {excess:.0f}주) → 수동 매매·다른 주문 혼입 가능. 초과분은 이 주문에 귀속하지 않고 "
          f"최대 {cap:.0f}주만 반영")
    daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [수량초과경고] {code} {side.upper()} "
                        f"잔고 대사 {qty:.0f}주 > 주문 {cap:.0f}주 → {cap:.0f}주만 반영(수동 대사 확인)")
    return cap, excess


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


def exchange_holding_qty(code: str):
    """거래소 잔고의 해당 종목 수량(당일 미결제 포함 rsdl_qty). 조회 불가면 None(0과 구분)."""
    if not account_access_allowed():
        return None
    try:
        h = get_holdings()
    except Exception as e:
        print(f"[잔고대조오류] {code}: {type(e).__name__}: {e}")
        return None
    if not isinstance(h, dict):
        return None
    if code in h:
        try:
            return float(h[code].get("qty", 0))
        except Exception:
            return None
    return 0.0


def reconcile_closed_order_with_balance(code: str, info: dict) -> tuple:
    """주문체결 조회가 실패할 때 '잔고 변화'로 체결 여부를 확정한다.

    반환: (확정 여부, 이번에 새로 반영한 체결량). 확정 여부가 False면 호출부는 pending을 지우지 않는다.
    이미 반영한 체결량(info["filled_qty"])을 빼고 '새로 확인된 체결'만 반영해 부분체결에서도
    중복 집계하지 않는다(큐 지적 1: 체결량 확인 없이 pending 삭제 금지).

    fail-closed(키링 #242): 잔고 변화가 주문 방향과 반대(new_fill < 0)면 그 변화를 내 주문의
    체결로 볼 수 없다(수동 거래·다른 주문 혼입 등). 이때는 종료를 확정하지 않고 (False, 0)을
    돌려 pending을 잠금·수동 대사로 남기고 매도도 보류시킨다.
    fail-closed(부이 #267): 잔고 변화가 0이라고 해서 취소·종료로 단정하지 않는다 — 주문 ID별
    체결/취소 증거가 없으면 (False, 0)을 돌려 pending을 보존하고 uncertain/수동 대사로 보낸다.
    """
    if not isinstance(info, dict):
        return False, 0
    before = info.get("before_qty")
    if before is None:
        return False, 0
    now_q = exchange_holding_qty(code)
    if now_q is None:
        return False, 0
    try:
        delta = now_q - float(before)
    except Exception:
        return False, 0
    if not is_finite_number(delta):
        return False, 0
    side = str(info.get("side") or "buy")
    filled_total = delta if side == "buy" else -delta
    try:
        already = int(float(info.get("filled_qty", 0) or 0))
    except Exception:
        already = 0
    new_fill = int(filled_total) - already
    if new_fill <= 0:
        if new_fill < 0:
            # 잔고가 기대와 반대 방향으로 움직임(수동 매매 충돌·다른 주문 혼입 등) → 체결 확정 불가.
            # 여기서 (True, 0)을 돌려주면 호출부가 주문 종료로 보고 pending을 지우고 매도까지 진행한다(키링 #242).
            # fail-closed: pending 유지 + 호출부 매도 보류 + 재대사(오래되면 uncertain 승격·수동 대사)
            print(f"[잔고대사-방향불일치] {code} {side} 잔고 기준 체결 {int(filled_total)}주 < 이미 반영 {already}주 "
                  f"→ 종료 확정 금지(fail-closed: pending 유지·매도 보류·수동 대사 필요)")
            return False, 0
        # 잔고 변화 0 = 취소·미체결 종료일 수도 있지만, 주문 ID별 체결/취소 증거 없이는 단정할 수 없다.
        # 여기서 (True, 0)을 돌려주면 호출부가 pending을 지우고 매도까지 진행한다(부이 #267).
        print(f"[잔고대사-종료미확정] {code} {side} 잔고 변화 0주 — 주문 체결/취소 확정 증거 없이 "
              f"종료를 확정하지 않음(fail-closed: pending 유지·uncertain/수동 대사 경로)")
        return False, 0
    # 주문 남은 수량 상한(큐 #247): 잔고 변화가 주문 수량을 넘는 초과분은 이 주문 체결로 귀속하지 않는다.
    # 상한을 걸어도 종료는 확정한다 — 계좌 미체결 목록에서 사라진 주문은 이미 끝났으므로,
    # 여기서 False를 돌려주면 매도 전 매수 대사가 영원히 보류돼 손절 매도까지 막힌다.
    # 단 주문 수량 상한을 모르면(부이 #267) 체결 귀속 자체가 불가하므로 fail-closed로 보류한다.
    new_fill, _excess = cap_balance_fill(code, info, side, new_fill)
    if new_fill is False:
        print(f"[잔고대사-보류] {code} {side} 주문 수량 상한 미상 → 체결 확정 보류(pending 유지)")
        return False, 0
    new_fill = int(new_fill)
    fill_px = float(info.get("price_ref", 0) or 0)
    applied = record_fill(code, side, new_fill, fill_px,
                          avg_price=float(info.get("avg_price", 0) or 0), source="잔고대사") if new_fill > 0 else 0
    if applied > 0:
        info["filled_qty"] = already + applied
        # 손절 매도가 잔고 대사로 확정돼도 오늘 손절 횟수 집계가 누락되지 않게 1회 반영(큐 #247)
        count_stop_loss_once(code, info, applied)
        # 1차 절반 익절 매도가 잔고 대사로 확정된 경우도 트레일링·본절 잠금 동기화(부이 #426)
        sync_half_tp_fill(code, info, applied)
        print(f"[잔고대사] {code} {side} 주문체결 조회 불가 → 잔고 변화로 체결 {applied}주 확인·반영")
    return True, applied


def count_stop_loss_once(code: str, info: dict, applied_qty=0) -> bool:
    """손절 매도 주문의 '첫 확인 체결'에서만 daily_stop_losses를 1회 집계한다.

    즉시 체결(place_order→confirm)·지연 체결(confirm_pending_order)·잔고 대사
    (reconcile_closed_order_with_balance) 어느 경로로 확정돼도 stop_loss_counted 플래그로
    중복 집계를 막는다(재시작 후에도 상태 파일에서 복원).
    """
    global daily_stop_losses
    if not isinstance(info, dict) or info.get("side") != "sell" or not info.get("is_stop_loss"):
        return False
    if info.get("stop_loss_counted"):
        print(f"[손절카운트-중복방지] {code} 이미 집계된 손절 주문 → 오늘 손절 {daily_stop_losses}회 유지")
        return False
    info["stop_loss_counted"] = True
    daily_stop_losses += 1
    daily_stop_loss_codes.add(code)
    record_learning_outcome(code, -1, str(info.get("reason", "손절")), track=track_of_code(code))
    print(f"[손절카운트] {code} 손절 체결 {int(applied_qty)}주 확인 → 오늘 손절 {daily_stop_losses}회 "
          f"(당일 한도 {MAX_DAILY_STOP_LOSSES}회)")
    if daily_stop_losses >= MAX_DAILY_STOP_LOSSES:
        print(f"[서킷브레이커] 오늘 손절 {daily_stop_losses}회 도달 → 당일 신규 매수 중단")
    return True


def normalize_track(track) -> str:
    """트랙 표기를 'A'(주도주 눌림)/'B'(하락 반등)/''(미상)로 정규화한다(3순위)."""
    t = str(track or "").strip().lower()
    if t in ("a", "leader", "주도", "주도주", "눌림"):
        return TRACK_A
    if t in ("b", "rebound", "반등", "하락반등"):
        return TRACK_B
    return ""


def track_of_code(code: str, track=None) -> str:
    """종목의 트랙을 돌려준다 — 명시 인자 우선, 없으면 trailing_state[code]["track"]."""
    t = normalize_track(track)
    if t:
        return t
    st = trailing_state.get(code)
    if isinstance(st, dict):
        return normalize_track(st.get("track"))
    return ""


def _track_outcomes(track: str) -> list:
    """트랙별 승패 목록(모르는 트랙이면 전체 기록 = 하위호환)."""
    t = normalize_track(track)
    if t == TRACK_A:
        return recent_outcomes_a
    if t == TRACK_B:
        return recent_outcomes_b
    return recent_outcomes


def _restore_outcome_list(saved) -> list:
    """저장된 승패 목록을 +1/-1 정수 리스트(최대 10건)로 복원한다."""
    out = []
    for x in list(saved or [])[-10:]:
        try:
            out.append(1 if int(x) > 0 else -1)
        except Exception:
            continue
    return out


def record_learning_outcome(code: str, outcome: int, reason: str = "", track=None) -> None:
    """최근 매매 승패(+1/-1)를 전체·트랙별로 누적하고 학습 로그(logs/nh_learning_log.jsonl)에 기록한다.

    3순위: 트랙 A·B 기록을 따로 쌓아 A의 연패가 B의 진입 비중을 깎지 않게 한다
    (전체 recent_outcomes는 하위호환·통계용으로 계속 유지).
    """
    val = 1 if outcome > 0 else -1
    resolved = track_of_code(code, track)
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
            "code": code,
            "track": resolved or "?",
            "outcome": val,
            "reason": reason,
            "recent_outcomes": recent_outcomes[-10:],
            "recent_outcomes_a": recent_outcomes_a[-10:],
            "recent_outcomes_b": recent_outcomes_b[-10:],
        }
        rotate_log_if_needed(log_dir / "nh_learning_log.jsonl")
        with open(log_dir / "nh_learning_log.jsonl", "a", encoding="utf-8") as lf:
            lf.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[학습로그경고] {code} 학습 기록 저장 실패({type(e).__name__}: {e}) — 매매 판단에는 영향 없음")


def get_adaptive_scale(track=None) -> tuple[float, str]:
    """최근 성적 기반 자동 적응 비중(2연패 또는 최근 5건 승률 40% 미만 시 50% 방어).

    track을 주면 그 트랙 기록만 본다(3순위) — A의 2연패가 B의 진입 비중을 깎지 않는다.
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


def _write_exit_log(entry: dict) -> None:
    """청산 요약을 logs/nh_exit_log.jsonl 에 1줄 추가(부이·키링 분석용). 실패는 거래를 막지 않는다."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        rotate_log_if_needed(LOG_DIR / "nh_exit_log.jsonl")
        with open(LOG_DIR / "nh_exit_log.jsonl", "a", encoding="utf-8") as lf:
            lf.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[청산로그경고] nh_exit_log.jsonl 기록 실패({type(e).__name__}: {e}) — 거래는 계속")


def log_exit_summary(code: str, reason: str, exit_price, qty, avg_price) -> str:
    """전량 청산 1줄 상세 로그([청산요약])를 만들고 출력·일일기록·jsonl에 남긴다(3순위).

    형식: [청산요약] 005930 삼성전자 [Track=A] 진입 10,000 → 청산 10,300 | 보유 42분 |
          사유=1차익절 +3.00% | 순손익 +1,470원 (+2.90%)
    순손익은 증권거래세(0.20%)·왕복 수수료(0.02%)를 반영한 compute_net_pnl 값이다.
    """
    st = trailing_state.get(code) if isinstance(trailing_state.get(code), dict) else {}
    track = track_of_code(code)
    track_tag = track or "?"
    name = str(st.get("name") or "").strip()
    try:
        entry_px = float(avg_price or 0)
    except Exception:
        entry_px = 0.0
    try:
        exit_px = float(exit_price or 0)
    except Exception:
        exit_px = 0.0
    try:
        sold = int(qty or 0)
    except Exception:
        sold = 0
    try:
        entered_at = float(st.get("entered_at") or 0)
    except Exception:
        entered_at = 0.0
    hold_min = max(0.0, (time.time() - entered_at) / 60.0) if entered_at > 0 else 0.0
    net_krw = 0.0
    net_pct = 0.0
    if entry_px > 0 and exit_px > 0 and sold > 0:
        info = compute_net_pnl(entry_px, exit_px, sold)
        net_krw = float(info.get("net_pnl_krw") or 0.0)
        net_pct = float(info.get("net_pnl_pct") or 0.0)
        if not is_finite_number(net_krw):
            net_krw = 0.0
        if not is_finite_number(net_pct):
            net_pct = 0.0
    note = " (평단미상)" if entry_px <= 0 else ""
    label = f"{code} {name}" if name else code
    line = (f"[청산요약] {label} [Track={track_tag}] 진입 {entry_px:,.0f} → 청산 {exit_px:,.0f} | "
            f"보유 {hold_min:.0f}분 | 사유={reason or '미상'} | "
            f"순손익 {net_krw:+,.0f}원 ({net_pct:+.2f}%){note}")
    print(line)
    try:
        daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} {line}")
    except Exception:
        pass
    _write_exit_log({
        "ts": now_kst().strftime("%Y-%m-%d %H:%M:%S"),
        "code": code,
        "name": name,
        "track": track_tag,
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


def record_fill(code: str, side: str, filled_qty, fill_price, avg_price: float = 0.0, source: str = "",
                reason: str = "") -> int:
    """'실제 체결'된 수량만 보유 수량·실현손익에 반영한다. 체결 0주면 아무것도 바꾸지 않는다."""
    global daily_realized_pnl_krw, daily_manual_realized_pnl_krw, dry_run_cash
    try:
        filled_qty = int(filled_qty)
    except Exception:
        return 0
    if filled_qty <= 0:
        return 0
    try:
        fill_price = float(fill_price or 0)
    except Exception:
        fill_price = 0.0
    try:
        avg_price = float(avg_price or 0)
    except Exception:
        avg_price = 0.0
    if not math.isfinite(fill_price):
        print(f"[체결반영-거부] {code} {side}: 체결가가 NaN/inf({fill_price!r}) → 보유·손익 미반영(거래소 대사 필요)")
        return 0
    if not math.isfinite(avg_price):
        avg_price = 0.0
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
            # 지시서 3-2: 증권거래세(0.20%) + 왕복 수수료(0.02%)를 반영한 실질 손익으로 집계
            pnl_info = compute_net_pnl(avg_price, fill_price, filled_qty)
            realized = float(pnl_info["net_pnl_krw"])
            print(f"[실질손익] {code} {filled_qty}주 | gross {pnl_info['gross_krw']:+,.0f}원 "
                  f"- 매수수수료 {pnl_info['buy_fee_krw']:,.0f}원 - 매도수수료 {pnl_info['sell_fee_krw']:,.0f}원 "
                  f"- 매도세 {pnl_info['tax_krw']:,.0f}원 = 순 {realized:+,.0f}원 "
                  f"({pnl_info['net_pnl_pct']:+.2f}%, 비용 {pnl_info['fee_and_tax_pct']:.2f}%)")
            if code in manual_carry_codes:
                # 지시서 3-3: 수동 이관 종목(봇이 사지 않은 기존 보유주)의 손익은 별도 집계해
                # 일일 단타 손실 한도(MAX_DAILY_LOSS_KRW) 판정에서 제외한다.
                daily_manual_realized_pnl_krw += realized
                print(f"[이관손익] {code} 수동 이관 종목 실질 손익 {realized:+,.0f}원 "
                      f"→ 누적 {daily_manual_realized_pnl_krw:+,.0f}원 (봇 손실한도 {MAX_DAILY_LOSS_KRW:,}원 판정 제외)")
                daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [이관손익] {code} {side.upper()} "
                                    f"{filled_qty}주 {realized:+,.0f}원 (봇 손실한도 제외·세금수수료 반영)")
            else:
                daily_realized_pnl_krw += realized
                daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [순손익] {code} {side.upper()} "
                                    f"{filled_qty}주 {realized:+,.0f}원 (거래세·수수료 차감)")
        if DRY_RUN:
            pos = dry_run_positions.get(code)
            if pos:
                pos["qty"] = max(0, int(pos["qty"]) - filled_qty)
                if pos["qty"] <= 0:
                    dry_run_positions.pop(code, None)
                dry_run_cash = float(dry_run_cash) + fill_price * filled_qty
    print(f"[체결반영] {code} {side.upper()} {filled_qty}주 @{fill_price:,.0f}원 (근거={source or '확인'}) "
          f"→ 봇관리 {bot_managed_qty.get(code, 0)}주")
    if side == "sell" and prev > 0 and int(bot_managed_qty.get(code, 0) or 0) <= 0:
        # 전량 청산 확정: 트랙·진입/청산가·보유분·순손익을 1줄로 남긴다(3순위·부이/키링 분석용)
        resolved_reason = reason
        if not resolved_reason:
            info = pending_orders.get(code)
            if isinstance(info, dict):
                resolved_reason = str(info.get("reason") or "")
        try:
            log_exit_summary(code, resolved_reason, fill_price, filled_qty, avg_price)
        except Exception as e:   # 요약 작성 실패가 청산 기록을 막지 않는다
            print(f"[청산요약-오류] {code}: {type(e).__name__}: {e}")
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
        # 지시서 3-2: 증권거래세·왕복 수수료를 반영한 실질 손익도 함께 남긴다
        pnl_info = compute_net_pnl(info.get("avg_price", 0), fill_price, filled_qty)
        entry = {
            "logged_at": now_kst().strftime("%Y-%m-%d %H:%M:%S"),
            "code": code,
            "side": info.get("side", "sell"),
            "qty": int(filled_qty),
            "request_ts": datetime.fromtimestamp(req_ts, tz=KST).strftime("%Y-%m-%d %H:%M:%S") if req_ts > 0 else "",
            "request_ref_price": round(ref_price, 2),
            "fill_checked_at": datetime.fromtimestamp(now_ts, tz=KST).strftime("%Y-%m-%d %H:%M:%S"),
            "fill_price": round(fill_price, 2),
            "latency_to_confirm_sec": round(latency, 2),
            "slippage_pct": round(slip_pct, 4),
            "avg_price": round(float(info.get("avg_price", 0) or 0), 2),
            "filled_qty": int(filled_qty),
            "gross_pnl_krw": pnl_info["gross_krw"],
            "buy_fee_krw": pnl_info["buy_fee_krw"],
            "sell_fee_krw": pnl_info["sell_fee_krw"],
            "tax_krw": pnl_info["tax_krw"],
            "fee_krw": pnl_info["fee_krw"],
            "fee_and_tax_pct": pnl_info["fee_and_tax_pct"],
            "net_pnl_krw": pnl_info["net_pnl_krw"],
            "net_pnl_pct": pnl_info["net_pnl_pct"],
            "exceeds_stop_limit": bool(pnl_info["net_pnl_pct"] < float(STOP_LOSS_PCT)),
            "reason": info.get("reason", ""),
            "order_no": info.get("order_no", ""),
        }
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        rotate_log_if_needed(LOG_DIR / "nh_slippage_log.jsonl")
        with open(LOG_DIR / "nh_slippage_log.jsonl", "a", encoding="utf-8") as lf:
            lf.write(json.dumps(entry, ensure_ascii=False) + "\n")
        print(f"[손절체결품질] {code} 요청→체결확인 {latency:.1f}초 | 기준 {ref_price:,.0f}원 → 체결 {fill_price:,.0f}원 "
              f"(슬리피지 {slip_pct:+.2f}%) | 실질 손익 {pnl_info['net_pnl_krw']:+,.0f}원"
              f"(세금 {pnl_info['tax_krw']:,.0f}·수수료 {pnl_info['fee_krw']:,.0f}) → logs/nh_slippage_log.jsonl")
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
                now_d = datetime.fromtimestamp(sub_ts, tz=KST)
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


def sync_half_tp_fill(code: str, info: dict, applied) -> bool:
    """1차 절반 익절 매도가 '지연·부분 체결'로 뒤늦게 확정되면 트레일링·본절 잠금을 동기화한다(부이 #426).

    즉시 체결 경로(monitor_positions)는 res["filled_qty"] > 0에서 half_sold·본절 잠금을 걸지만,
    주문이 pending으로 남았다가 이후 순회에서 체결 확정되는 경로는 그 코드를 지나지 않아
    half_sold가 False로 남는다. 그대로면 남은 절반이 트레일링·본절 잠금 없이 방치되고,
    같은 1차 익절 매도가 매 순회 다시 나가려 한다.
    반환: 이번에 상태를 새로 동기화했으면 True.
    """
    if not isinstance(info, dict) or str(info.get("side") or "") != "sell":
        return False
    if not info.get("is_half_tp"):
        return False
    try:
        if int(applied) <= 0:
            return False
    except Exception:
        return False
    st = trailing_state.setdefault(
        code, {"half_sold": False, "trailing_active": False, "peak_pnl": -999.0}
    )
    if info.get("half_tp_synced") and st.get("half_sold") and st.get("trailing_active"):
        return False
    newly = not st.get("half_sold")
    st["half_sold"] = True
    lock_breakeven_floor(st)          # 본절 잠금(최소 +0.3%)
    st["trailing_active"] = True      # 남은 절반은 트레일링 감시
    info["half_tp_synced"] = True
    if newly:
        record_learning_outcome(code, 1, "1차익절확정", track=track_of_code(code))
        print(f"[1차익절확정] {code} 절반 매도 지연 체결 확인 → 트레일링 추적 시작"
              f"(본절 잠금 +{BEP_LOCK_PCT}%)")
    return True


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
                # 미체결 목록에서 사라졌어도 체결량을 모른 채 추적을 지우지 않는다.
                # 잔고 변화로 종료를 확정할 때만 정리하고, 모르면 재대사 유지/불확실 잠금(큐 지적 1).
                ok, applied_bal = reconcile_closed_order_with_balance(code, info)
                if ok:
                    pending_orders.pop(code, None)
                    print(f"[미체결정리] {code} {info.get('side')} {ordered_qty}주: 체결 미확인 + 계좌 미체결 목록에도 없음 "
                          f"→ 잔고 대사로 종료 확인(추가 체결 {applied_bal}주)")
                    out["filled_qty"] = applied_bal
                    out["fill_price"] = float(info.get("price_ref", 0) or 0)
                    out["pending_qty"] = 0
                    save_state(today_str_now())
                    return out
                age = time.time() - float(info.get("ts", 0) or 0)
                if age > PENDING_STALE_SEC * 2:
                    info["status"] = ORDER_STATUS_UNCERTAIN
                    info["error"] = "체결량 확인 불가(주문체결 조회 실패·잔고 대사 기준 없음)"
                    info["uncertain_ts"] = time.time()
                    save_state(today_str_now())
                    print(f"⚠️ [수동대사필요] {code} {info.get('side')} {ordered_qty}주: 오래 반복해도 체결량을 확정할 수 없음 "
                          f"→ 추적을 지우지 않고 불확실 잠금 유지(거래소 주문내역 대사 필요)")
                else:
                    print(f"[미체결보류] {code} {info.get('side')} {ordered_qty}주: 계좌 목록에는 없지만 체결량 미확인 "
                          f"→ 추적을 지우지 않고 다음 순회에서 재대사")
                    out["pending_qty"] = int(float(info.get("remaining_qty", 0) or 0))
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
    # 잔고 변화로 추정한 체결량은 수동 매매·다른 주문 혼입으로 주문 수량을 넘을 수 있다 → 상한(큐 #247)
    # 주문 수량 상한을 모르면(부이 #267) 잔고 변화를 내 주문 체결로 귀속할 수 없다 → fail-closed(pending 보존)
    if "잔고" in str(q.get("source", "")):
        capped = cap_balance_fill(code, info, info.get("side", "buy"), filled_now, tag="잔고대조")
        if capped[0] is False:
            print(f"[잔고대조-보류] {code} {info.get('side')} 주문 수량 상한 미상 → 잔고 변화를 체결로 "
                  f"확정하지 않고 pending 유지(수동 대사 필요)")
            out["pending_qty"] = int(float(info.get("remaining_qty", 0) or 0))
            return out
        filled_now = int(capped[0])
    fill_price = float(q.get("fill_price") or 0) or float(info.get("price_ref", 0) or 0)
    applied = record_fill(
        code, info.get("side", "buy"), filled_now, fill_price,
        avg_price=float(info.get("avg_price", 0) or 0), source=str(q.get("source", "")),
    )
    if applied > 0:
        count_stop_loss_once(code, info, applied)
        # 1차 절반 익절 매도가 미체결로 남았다가 지금 체결된 경우 → half_sold·트레일링·본절 잠금 동기화(부이 #426)
        sync_half_tp_fill(code, info, applied)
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
            f"{now_kst().strftime('%H:%M:%S')} [체결] {info.get('side','').upper()} {code} "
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
def daily_summary_path(today_str: str) -> pathlib.Path:
    """일일정산 파일 경로: logs/daily_summary_nh_YYYY-MM-DD.md"""
    return pathlib.Path(LOG_DIR) / f"daily_summary_nh_{today_str}.md"


def send_daily_summary(holdings: dict):
    """오후 15:35 이후 하루 1회 정산 내역을 파일로 저장한다(이메일 발송은 기본 중지).

    - 기본 동작: 메일을 보내지 않고 logs/daily_summary_nh_YYYY-MM-DD.md 에 UTF-8로 기록
      (사용자는 구글 드라이브 동기화로 이 파일을 직접 확인)
    - EMAIL_SENDING_ENABLED=True로 명시한 경우에만 기존 SMTP 발송을 수행한다(UTF-8 명시 유지)
    """
    today_str = now_kst().strftime("%Y-%m-%d")
    lines = [
        f"# NH 자동매매 일일정산 {today_str}",
        f"(DRY_RUN={DRY_RUN}, MOCK={USE_MOCK}, 모드={current_mode_tag()})",
        "",
        "## 1. 오늘 체결/로그 내역",
    ]
    if daily_trades:
        lines.extend(f"- {t}" for t in daily_trades)
    else:
        lines.append("- 오늘 신규 매수/매도 없음")
    lines.append("")
    lines.append("## 2. 장 마감 기준 봇 관리 보유 종목")
    if holdings:
        for code, pos in holdings.items():
            lines.append(f"- {code}: {pos['qty']}주 (평단 {pos['avg_price']:,.0f}원)")
    else:
        lines.append("- 보유 종목 없음")

    lines.append("")
    lines.append("## 3. 수동 이관 종목 손익(봇 일일 손실한도 제외)")
    if daily_manual_realized_pnl_krw:
        lines.append(f"- {daily_manual_realized_pnl_krw:+,.0f}원 (봇 단타 손익 {daily_realized_pnl_krw:+,.0f}원 / 한도 {MAX_DAILY_LOSS_KRW:,}원)")
    else:
        lines.append("- 없음")
    lines.append("")
    lines.append("## 4. 오늘 집계")
    lines.append(f"- 매수 {daily_buys}회 / 손절 {daily_stop_losses}회 / 실현 순손익 {daily_realized_pnl_krw:+,.0f}원")
    lines.append(f"- 오버나잇 스윙 유지 최대 {MAX_SWING_OVERNIGHT}종목(수익 중 상위) · 1차 익절은 ATR 기반 동적 기준")

    # UnicodeEncodeError 방지: 파일은 항상 UTF-8로 명시 기록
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
    """평일 09:00~15:30 KST = 봇이 돌아야 하는 시간(보유 감시 포함).

    2026-12-02 수정: 예전에는 09:05부터 열려 09:00~09:04 구간에 `monitor_positions()`가 돌지 않았다.
    그 구간이 바로 익일 시초가 갭 손절(`OPENING_GAP_WINDOW` 09:00~09:15, -2.5%) 창이라
    갭 하락 손절이 5분간 비어 있었다. 이제 장 시간은 09:00부터 열고,
    **신규 매수만** `is_opening_quiet_window()`(09:00~09:05)·`is_buy_window()`(09:10~14:50)로 막는다.
    """
    now = now_kst()
    if now.weekday() >= 5:
        return False
    hhmm = now.hour * 100 + now.minute
    return 900 <= hhmm <= 1530


def is_buy_window() -> bool:
    now = now_kst()
    if now.weekday() >= 5:
        return False
    hhmm = now.hour * 100 + now.minute
    return 910 <= hhmm <= 1450


def is_eod_close_window() -> bool:
    """장 마감 전(15:14~15:18) 당일 단타 종목 일괄 정리 시간"""
    now = now_kst()
    if now.weekday() >= 5:
        return False
    hhmm = now.hour * 100 + now.minute
    return 1514 <= hhmm <= 1518


def _is_hhmm_between(window: tuple) -> bool:
    """현재 KST 시각이 (시작HHMM, 끝HHMM] 창 안인지(평일 장중)."""
    now = now_kst()
    if now.weekday() >= 5:
        return False
    hhmm = now.hour * 100 + now.minute
    return int(window[0]) <= hhmm <= int(window[1])


def is_opening_gap_window() -> bool:
    """익일 시초가 갭 하락 손절 창(09:00~09:15)."""
    return _is_hhmm_between(OPENING_GAP_WINDOW)


def is_opening_early_window() -> bool:
    """익일 갭 조기 정리 창(09:05~09:10)."""
    return _is_hhmm_between(OPENING_EARLY_WINDOW)


def is_opening_quiet_window() -> bool:
    """09:00~09:05 시초가 흔들림 구간(신규 단타 진입 금지·보유 감시만).

    `is_buy_window()`(09:10~14:50)가 이미 이 구간을 막지만, 나중에 매수창을 넓히더라도
    시초가 변동성에 휩쓸리지 않도록 별도 가드로 명시해 둔다."""
    return _is_hhmm_between(OPENING_QUIET_WINDOW)


def is_overnight_held(st) -> bool:
    """전일(또는 그 이전)부터 보유 중인 종목인지 — trailing_state[code]["entry_day"] 기준.

    entry_day 기록이 없으면 판단할 수 없으므로 False(조기 정리 대상 아님·안전).
    """
    if not isinstance(st, dict):
        return False
    entry_day = str(st.get("entry_day") or "").strip()
    if not entry_day:
        return False
    return entry_day != today_str_now()


def opening_gap_early_exit(code: str, cur: int, open_p: int) -> tuple[bool, str]:
    """09:05~09:10 조기 정리 판단: 당일 시초가 아래 음봉이 계속되고 반등 확인이 없으면 True.

    - 시초가를 모르면 즉시 정리는 하지 않는다(모르는 채로 팔지 않음·안전)
    - 반등이 확인되면(1분봉 상승) 팔지 않고 정상 손절·트레일링 감시로 넘긴다
    """
    if not is_valid_price(open_p) or open_p <= 0:
        return False, "시초가 미확인"
    if not is_valid_price(cur):
        return False, "현재가 미확인"
    if cur >= open_p:
        return False, "시초가 위(음봉 아님)"
    try:
        if is_bounce_confirmed(code, cur):
            return False, "반등 확인"
    except Exception as e:
        return False, f"분봉 확인 불가({type(e).__name__})"
    return True, f"음봉 지속(시초 {open_p:,} > 현재 {cur:,})·반등 미확인"


def is_market_panic() -> tuple[bool, str]:
    """코스피/코스닥 중 하나라도 MARKET_PANIC_PCT 이하로 급락 중이면 신규 매수 중단"""
    headers = {"User-Agent": "Mozilla/5.0"}
    failures = 0
    for idx in ("KOSPI", "KOSDAQ"):
        try:
            r = naver_get(f"https://m.stock.naver.com/api/index/{idx}/basic", headers=headers, timeout=5)
            d = r.json()
            ratio = float(str(d.get("fluctuationsRatio") or "0").replace(",", ""))
            if ratio <= MARKET_PANIC_PCT:
                return True, f"{idx} {ratio:+.2f}%"
        except Exception as e:
            failures += 1
            warn_throttled(f"index_panic_{idx}", f"[지수경고] {idx} 지수 조회 실패({type(e).__name__}: {e}) "
                                                 f"→ 직권 급락 판단에서 제외")
            continue
    if failures >= 2:
        warn_throttled("index_panic_all", "[지수경고] 코스피·코스닥 등락률 모두 조회 실패 → 시장 급락 차단 미적용")
    return False, ""


def is_hangul_syllable(ch: str) -> bool:
    """한글 음절(가~힣)인지. 브랜드 뒤에 한글이 바로 붙는지 판정할 때 쓴다('파워로직스' vs '파워 200')."""
    return bool(ch) and "가" <= ch <= "힣"


def new_buy_exclusion_reason(name, end_type=None) -> str:
    """ETF·ETN·스팩 등 '개별 주도주가 아닌 상품'이면 제외 사유 문자열, 개별주면 ''.

    판단 순서(2026-12-02):
      1) 네이버 `stockEndType` — 개별주는 'stock', ETF/ETN은 'etf'/'etn'. 가장 확실한 신호.
      2) 이름의 상품 유형 키워드(ETF·ETN·스팩·레버리지·인버스·합성·선물·채권) — 유형 필드가 없어도 차단.
      3) 이름의 운용사 브랜드(KODEX·TIGER·RISE·ACE·SOL …) — 유형 필드가 없을 때만 적용하고,
         **이름의 접두어**일 때만 브랜드로 본다(부분일치 금지: '…SOL…'·'…ACE…'가 들어간 개별주 오탐 방지).
         유형이 'stock'으로 확인된 실제 개별주는 브랜드 글자가 우연히 들어가도 통과시킨다(예: 'BNK금융지주').
         한글 단어와 겹치는 브랜드('파워')는 뒤에 한글이 바로 이어지면 개별주로 본다('파워로직스' ↔ ETF '파워 200').
    오탐이 나면 신규 매수 후보를 놓칠 뿐이며, 보유 매도·청산은 이 함수를 타지 않는다.
    """
    et = str(end_type or "").strip().lower()
    if et and et != "stock":
        return f"종목유형={et}"
    up = str(name or "").upper()
    if not up:
        return ""
    for kw in ETF_ETN_SPAC_HARD_KEYWORDS:
        if kw in up:
            return f"이름 키워드({kw})"
    if et == "stock":
        return ""      # 유형이 개별주로 확인됨 → 브랜드 글자 우연 일치로 막지 않는다
    for kw in ETF_ETN_BRAND_KEYWORDS:
        brand = kw.upper()
        if not up.startswith(brand):
            continue        # 접두어 판정: 이름 중간에 브랜드 글자가 우연히 들어간 개별주는 통과
        rest = up[len(brand):]
        if kw in ETF_ETN_WORDLIKE_BRAND_KEYWORDS and rest and is_hangul_syllable(rest[0]):
            continue        # '파워로직스'·'파워넷' 같은 개별주(ETF는 '파워 200'처럼 띄어 쓴다)
        return f"운용사 브랜드({kw})"
    return ""


def log_new_buy_product_skip(code: str, name: str, reason: str) -> None:
    """ETF·ETN·스팩 신규 매수 제외 로그(종목당 ETF_SKIP_LOG_INTERVAL_SEC에 1회)."""
    warn_throttled(f"etf_skip_{code}",
                   f"[ETF제외] {name or code}({code}) {reason} → 신규 매수 스킵"
                   f"(보유 중이면 매도·트레일링·청산 감시는 정상)",
                   ETF_SKIP_LOG_INTERVAL_SEC)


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
            r = naver_get(url, headers=headers, timeout=5)
            data = r.json()
            for s in data.get("stocks", []):
                code = str(s.get("itemCode") or "").strip()
                name = str(s.get("stockName") or "").strip()
                if not code or not code.isdigit() or len(code) != 6 or code in seen_codes:
                    continue
                # ETF·ETN·스팩 제외(2026-12-02): 개별 주도주만 신규 매수 대상.
                #  네이버 stockEndType(etf/etn)과 이름 키워드를 함께 본다. 보유 ETF 매도 감시는 별도 경로라 영향 없음.
                end_type = str(s.get("stockEndType") or "").strip().lower()
                skip_reason = new_buy_exclusion_reason(name, end_type)
                if skip_reason:
                    log_new_buy_product_skip(code, name, skip_reason)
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
                candidates.append({"code": code, "name": name, "price": price, "chg": chg, "tval": tval,
                                   "track": track, "end_type": end_type})
        except Exception:
            continue
    # 거래대금이 많이 실린 주도주 순으로 1차 정렬
    candidates.sort(key=lambda x: x.get("tval", 0), reverse=True)
    # 정예화(2026-12-01): 거래대금 상위 20위 밖은 보지 않는다(호가가 두껍고 수급이 몰리는 대장주 집중).
    if len(candidates) > SCAN_CANDIDATE_LIMIT:
        print(f"[후보정예화] 거래대금 상위 {SCAN_CANDIDATE_LIMIT}위만 감시(수집 {len(candidates)}종목 중 상위 {SCAN_CANDIDATE_LIMIT}선별)")
        candidates = candidates[:SCAN_CANDIDATE_LIMIT]
    return candidates


def check_5d_trend_and_surge(code: str, cur_price: int, today_vol: int = 0) -> tuple[bool, float]:
    """네이버 금융 최근 6일 일봉으로 5일선 위 상승추세 여부와 전일 대비 거래량 급증비율 확인.

    fail-closed(부이 #267): 추세·거래량을 확인할 수 없는데 True로 통과시키면 검증 없이 매수하게 된다.
    조회 실패(예외·HTTP 오류·데이터 부족)는 False(매수 보류)를 돌려준다.
    """
    try:
        r = naver_get(
            f"https://m.stock.naver.com/api/stock/{code}/price?pageSize=6&page=1",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=5,
        )
        status = getattr(r, "status_code", 200)
        if status is not None and int(status) != 200:
            print(f"[추세조회오류] {code} HTTP {status} → fail-closed(매수 보류)")
            return False, 0.0
        rows = r.json()
        if not isinstance(rows, list) or len(rows) < 5:
            print(f"[추세조회오류] {code} 일봉 데이터 부족({len(rows) if isinstance(rows, list) else '형식이상'}) "
                  f"→ fail-closed(매수 보류)")
            return False, 0.0
        closes = [int(str(x.get("closePrice") or "0").replace(",", "") or 0) for x in rows[:5]]
        closes = [c for c in closes if c > 0]
        if len(closes) < 5:
            print(f"[추세조회오류] {code} 종가가 유효한 일봉이 5개 미만 → fail-closed(매수 보류)")
            return False, 0.0
        ma5 = sum(closes) / 5.0
        if cur_price < ma5 * 0.995:
            return False, 0.0
        prev_vols = [int(str(x.get("accumulatedTradingVolume") or "0").replace(",", "") or 0) for x in rows[1:6]]
        prev_vols = [v for v in prev_vols if v > 0]
        avg_vol = (sum(prev_vols) / len(prev_vols)) if prev_vols else 0
        surge = (today_vol / avg_vol) if (today_vol > 0 and avg_vol > 0) else 1.0
        return True, surge
    except Exception as e:
        print(f"[추세조회오류] {code} 5일선·거래량 조회 실패({type(e).__name__}: {e}) → fail-closed(매수 보류)")
        return False, 0.0


_LAST_QUOTE_DEPTH: dict[str, tuple[float, float, float]] = {}   # code -> (ts, 매도1~5 잔량, 매수1~5 잔량)
_VWAP_CACHE: dict[str, tuple[float, float | None]] = {}          # code -> (ts, 당일 VWAP)
_SELL_WALL_WARN_TS = {"ts": 0.0}                                # 호가 잔량 미확인 경고 쓰로틈(1시간 1회)
_OPENING_QUIET_LOGGED = {"logged": False}                        # [장초반대기] 로그 중복 방지
_VI_WARN_TS = {"ts": 0.0}                                        # VI 미확인 차단 로그 전역 쓰로틀(상태 보고·호환)
_VI_WARN_BY_CODE: dict[str, float] = {}                            # 종목별 [VI미확인차단] 로그 쓰로틀
VI_UNKNOWN_LOG_INTERVAL_SEC = 600                                  # 같은 종목 차단 로그는 10분 1회
VI_UNKNOWN_LOG_MAX_CODES = 300                                     # 종목별 쓰로틀 기억 상한(메모리 보호)


def _record_quote_depth(code: str, o0: dict) -> None:
    """현재가 응답(Output_0)에 실려 오는 매도/매수 1~5호가 잔량 합을 저장한다.

    NH 현재가 API는 askp_rsqn1~10·bidp_rsqn1~10·total_askp_rsqn·total_bidp_rsqn을 함께 돌려주므로
    호가 전용 엔드포인트 없이도 매도벽(불군형)을 판단할 수 있다(2026-12-01 VM 실생 응답으로 확인).
    조회 실패나 잔량 부재면 저장하지 않는다 → 호출부는 '모름'으로 보고 안전 폴백한다.
    매수·매도 잔량이 모두 0인 불완전 응답(빈 문자열·필드 누락 등)도 '벽 없음'이 아니라 '모름'으로 본다(2026-12-01).
    """
    try:
        ask = 0.0
        bid = 0.0
        for i in range(1, 6):
            a = o0.get(f"askp_rsqn{i}")
            b = o0.get(f"bidp_rsqn{i}")
            if a is None or b is None:
                return
            av = float(str(a).replace(",", "") or 0)
            bv = float(str(b).replace(",", "") or 0)
            if not (is_finite_number(av) and is_finite_number(bv)) or av < 0 or bv < 0:
                return
            ask += av
            bid += bv
        if ask <= 0 and bid <= 0:
            # 호가가 통째로 비어 있는 응답 → [매도벽미확인] 경로로 보낸다(거짓 '벽 없음' 통과 방지)
            return
        _LAST_QUOTE_DEPTH[str(code)] = (time.time(), ask, bid)
    except Exception:
        return


def get_nh_depth(code: str, max_age_sec: float = SELL_WALL_DEPTH_MAX_AGE_SEC):
    """최근 현재가 응답으로 저장한 (매도1~5 잔량, 매수1~5 잔량). 없거나 오래되면 None."""
    rec = _LAST_QUOTE_DEPTH.get(str(code))
    if not rec:
        return None
    ts, ask, bid = rec
    if (time.time() - float(ts)) > float(max_age_sec):
        return None
    return float(ask), float(bid)


def is_sell_wall_nh(code: str, ratio: float = SELL_WALL_RATIO) -> bool | None:
    """거대 매도벽 여부: 매도 1~5호가 잔량 > 매수 1~5호가 잔량 × ratio.

    True = 진입 스킵, False = 진입 허용, None = 호가 잔량을 몰라 판단 불가(호출부가 경고 후 기존 필터 유지).
    매수 잔량이 0이면 비교가 불가능하므로 장벽으로 본다. 매도·매수 모두 0인 불완전 응답은 '모름'(None).
    """
    depth = get_nh_depth(code)
    if depth is None:
        return None
    ask, bid = depth
    if ask <= 0 and bid <= 0:
        return None
    if ask <= 0:
        return False
    if bid <= 0:
        return True
    return ask > bid * float(ratio)


def get_intraday_vwap_nh(code: str, max_age_sec: float = 55.0):
    """당일 1분봉(확정봉) 기준 VWAP = sum(typical_price × volume) / sum(volume).

    typical_price = (고가 + 저가 + 종가) / 3. 실패·봉 부족이면 None → 호출부는 경고 후 기존 필터 유지.
    """
    now_ts = time.time()
    cached = _VWAP_CACHE.get(str(code))
    if cached and (now_ts - cached[0]) < float(max_age_sec):
        return cached[1]
    vwap = None
    try:
        bars, _source = get_minute_bars(code)
        closed = list(bars or [])[:-1]   # 마지막 봉은 형성 중 → 확정봉만
        if len(closed) >= VWAP_MIN_BARS:
            pv = 0.0
            vv = 0.0
            for b in closed:
                h = float(b.get("high") or 0)
                l = float(b.get("low") or 0)
                c = float(b.get("close") or 0)
                v = float(b.get("vol") or 0)
                if not (is_finite_number(h) and is_finite_number(l) and is_finite_number(c)
                        and is_finite_number(v)):
                    continue
                if h <= 0 or l <= 0 or c <= 0 or v <= 0:
                    continue
                pv += ((h + l + c) / 3.0) * v
                vv += v
            if vv > 0:
                val = pv / vv
                vwap = val if is_finite_number(val) and val > 0 else None
    except Exception as e:
        print(f"[VWAP조회오류] {code} 당일 분봉 VWAP 계산 실패({type(e).__name__}: {e}) → 기존 필터 유지")
        vwap = None
    _VWAP_CACHE[str(code)] = (now_ts, vwap)
    return vwap


def evaluate_time_rotation(st: dict, pnl: float, elapsed_sec: float, skip: bool = False) -> dict:
    """2단계 시간 감쇠 기회비용 회전 판정(Freqtrade minimal_roi 방식, 2026-12-01 사용자 확정).

    - 1단계: 30분(ROTATION_STAGE1_SEC=1,800초) 경과 + 1차 익절 전 + 현재 >= +1.5% → `🔄 [기회비용회전-30m]`
    - 2단계: 45분(TIME_ROTATION_SEC=2,700초) 경과 + 1차 익절 전 + 현재 >= +0.5% → `🔄 [기회비용회전-45m]`
    15:14~15:18 스윙 유지 대상(keep_for_swing)은 skip=True로 제외한다.
    """
    hold = {"action": "hold", "log": "", "reason": "", "stage": 0}
    if skip or bool(st.get("half_sold")) or bool(st.get("trailing_active")):
        return hold
    if not is_finite_number(pnl) or not is_finite_number(elapsed_sec):
        return hold
    if elapsed_sec >= TIME_ROTATION_SEC and float(pnl) >= ROTATION_MIN_PNL_PCT:
        return {
            "action": "exit", "stage": 45,
            "reason": f"기회비용회전-45m {pnl:+.2f}%",
            "log": (f"🔄 [기회비용회전-45m] {TIME_ROTATION_SEC // 60}분 경과·1차익절 미달·현재 {pnl:+.2f}% "
                    f"(>= +{ROTATION_MIN_PNL_PCT:.1f}%) → 전량 익절 회전"),
        }
    if elapsed_sec >= ROTATION_STAGE1_SEC and float(pnl) >= ROTATION_STAGE1_MIN_PNL_PCT:
        return {
            "action": "exit", "stage": 30,
            "reason": f"기회비용회전-30m {pnl:+.2f}%",
            "log": (f"🔄 [기회비용회전-30m] {ROTATION_STAGE1_SEC // 60}분 경과·1차익절 미달·현재 {pnl:+.2f}% "
                    f"(>= +{ROTATION_STAGE1_MIN_PNL_PCT:.1f}%) → 전량 익절 회전"),
        }
    return hold


def _naver_mock_quote(code: str) -> dict:
    """모의(USE_MOCK) 시세 — 네이버 당일 시세 1회로 현재가·고가·저가·시가·거래량을 모두 채운다.

    예전 모의 경로는 `basic` 엔드포인트의 `closePrice`만 받았다. 그 응답에는 `highPrice`가 없어
    고가가 **항상 현재가로 대체**됐고 시가·저가·거래량은 0이었다. 그러면 실전(NH currentPrice)과
    같은 함수가 종목에 따라 다른 값을 돌려줘 스윙 판정(당일 고점 대비 이탈)·오버나이트 조건이
    모의에서만 다르게 계산된다(2026-12-02 제미나이 진단).
    `price` 엔드포인트의 당일 행은 다섯 값이 모두 있어 실전 경로와 같은 의미로 채울 수 있다.
    조회·파싱 실패는 0으로 두고 호출부가 '시세 실패'로 fail-closed 처리하게 둔다.
    """
    out = {"cur": 0, "high": 0, "low": 0, "open": 0, "vol": 0}
    try:
        r = naver_get(
            f"https://m.stock.naver.com/api/stock/{code}/price?pageSize=1&page=1",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        r.raise_for_status()
        raw = r.json()
        row = raw[0] if isinstance(raw, list) and raw else (raw if isinstance(raw, dict) else {})
        if not isinstance(row, dict):
            return out
        cur = to_amount(row.get("closePrice") or 0)
        high = to_amount(row.get("highPrice") or 0)
        low = to_amount(row.get("lowPrice") or 0)
        open_p = to_amount(row.get("openPrice") or 0)
        vol = to_amount(row.get("accumulatedTradingVolume") or 0)
        out.update(cur=cur, high=high or cur, low=low, open=open_p, vol=vol)
    except Exception as e:
        print(f"[모의시세오류] {code} 네이버 당일 시세 조회 실패({type(e).__name__}: {e}) → 0으로 두고 fail-closed")
    return out


def get_nh_quote_full(code: str) -> tuple[int, int, int, int, int]:
    """NH API로 현재가, 고가, 저가, 시가, 누적거래량 조회. 모의서버는 네이버 당일 시세로 동일하게 채운다."""
    if USE_MOCK:
        q = _naver_mock_quote(code)
        return q["cur"], q["high"], q["low"], q["open"], q["vol"]
    res = call("/krstock/quote/v1/currentPrice", {"iem_cd": code, "market_cd": "KRX"})
    o0 = res.get("Output_0") if isinstance(res, dict) else None
    if not isinstance(o0, dict):
        return 0, 0, 0, 0, 0
    _record_quote_depth(code, o0)   # 같은 응답에 실린 1~5호가 잔량을 매도벽 판단용으로 남긴다(추가 호출 없음)
    cur = to_amount(o0.get("stck_prpr") or o0.get("main_cls_prpr") or o0.get("cur_prc") or 0)
    high = to_amount(o0.get("stck_hgpr") or o0.get("hgpr") or cur)
    low = to_amount(o0.get("stck_lwpr") or o0.get("lwpr") or 0)
    open_p = to_amount(o0.get("stck_oprc") or o0.get("oprc") or 0)
    vol = to_amount(o0.get("acml_vol") or o0.get("acc_trdvol") or 0)
    return cur, high, low, open_p, vol


def get_nh_quote(code: str) -> tuple[int, int]:
    """NH API로 현재가, 당일 고가 조회 (모의서버 USE_MOCK=True 시 네이버 당일 시세 폴백)"""
    if USE_MOCK:
        q = _naver_mock_quote(code)
        return q["cur"], q["high"]
    res = call("/krstock/quote/v1/currentPrice", {"iem_cd": code, "market_cd": "KRX"})
    o0 = res.get("Output_0") if isinstance(res, dict) else None
    if not isinstance(o0, dict):
        return 0, 0
    cur = to_amount(o0.get("stck_prpr") or o0.get("main_cls_prpr") or o0.get("cur_prc") or 0)
    high = to_amount(o0.get("stck_hgpr") or o0.get("hgpr") or cur)
    return cur, high


def get_nh_quote_with_open(code: str) -> tuple[int, int, int]:
    """NH API로 현재가, 당일 고가, 당일 시가 조회 (모의서버는 네이버 당일 시세로 동일하게 채운다)"""
    if USE_MOCK:
        q = _naver_mock_quote(code)
        return q["cur"], q["high"], q["open"]
    res = call("/krstock/quote/v1/currentPrice", {"iem_cd": code, "market_cd": "KRX"})
    o0 = res.get("Output_0") if isinstance(res, dict) else None
    if not isinstance(o0, dict):
        return 0, 0, 0
    cur = to_amount(o0.get("stck_prpr") or o0.get("main_cls_prpr") or o0.get("cur_prc") or 0)
    high = to_amount(o0.get("stck_hgpr") or o0.get("hgpr") or cur)
    open_p = to_amount(o0.get("stck_oprc") or o0.get("oprc") or 0)
    return cur, high, open_p


def check_vi_halt_nh(code: str) -> dict:
    """VI(변동성완화장치) 발동·정리매매 종목을 신규 매수에서 제외할지 판정한다(2026-12-01).

    실제 VM 응답으로 확인한 필드만 쓴다:
      - `Output_2.vi_type_code` : VI거래중지여부 (0.정상 / 1.VI발동(KRX) / 2.VI발동(NXT), UNT 조회 시에만 내려온다)
      - `Output_0.sltr_yn`       : 정리매매여부 (Y.정리매매종목)
    VI 발동 중에는 접속매매 대신 단일가매매가 돌아 지정가 주문이 호가에서 대기하므로,
    미체결이 쌓여 중복 주문·슬리피지 위험이 커진다 → 신규 매수만 제외한다(매도는 정상).

    반환: {"halted": 진입제외, "unknown": 판단불가(필드 없음·조회 실패), "note": 로그용 사유}
    모의서버·조회 실패·필드 부재는 `unknown=True`로 돌리고, 호출부(scan_and_buy)는 **신규 매수를 차단한다(fail-closed)**.
    2026-12-02 챗GPT 지적: VI 여부를 모르는 종목을 '기존 필터 통과'로 사면, VI 발동 순간 단일가매매에
    지정가가 호가에 남아 미체결·중복주문이 쌓일 수 있다. 모르면 사지 않는다(매도·손절 감시는 정상).
    """
    if USE_MOCK:
        return {"halted": False, "unknown": True, "note": "모의서버(VI 필드 미확인)"}
    try:
        res = call("/krstock/quote/v1/currentPrice", {"iem_cd": code, "market_cd": "UNT"})
    except Exception as e:
        return {"halted": False, "unknown": True, "note": f"VI 조회 실패({type(e).__name__}: {e})"}
    if not isinstance(res, dict):
        return {"halted": False, "unknown": True, "note": "VI 응답 형식 이상"}
    o0 = res.get("Output_0")
    o2 = res.get("Output_2")
    o0 = o0 if isinstance(o0, dict) else {}
    o2 = o2 if isinstance(o2, dict) else {}
    vi_raw = o2.get("vi_type_code")
    vi = str(vi_raw).strip() if vi_raw is not None else ""
    sltr = str(o0.get("sltr_yn") or "").strip().upper()
    if vi in ("1", "2"):
        kind = "KRX" if vi == "1" else "NXT"
        return {"halted": True, "unknown": False, "note": f"VI발동({kind}, vi_type_code={vi})"}
    if sltr == "Y":
        return {"halted": True, "unknown": False, "note": "정리매매종목(sltr_yn=Y)"}
    if vi_raw is None:
        return {"halted": False, "unknown": True, "note": "vi_type_code 필드 없음"}
    return {"halted": False, "unknown": False, "note": f"정상(vi_type_code={vi or '0'})"}


NH_HOLDING_CODE_RE = re.compile(r"^\d{6}$")          # 보유 종목코드: KRX 6자리 숫자
NH_CASH_FIELDS = ("orr_pbl_amt2", "orr_pbl_amt1", "drn_pbl_amt", "ord_psbl_cash", "dca", "dnca_tot_amt")
NH_QTY_FIELDS = ("rsdl_qty", "itg_bnc_qty", "hldg_qty", "bnc_qty")
_ghost_zero_noted = set()   # D+2 결제 전 전량매도(유령 잔고) 정정 로그를 코드당 1회만 남긴다
NH_AVG_PRICE_FIELDS = ("phs_pr", "pchs_avg_pric", "avg_pchs_pr")


def _parse_nh_number(raw):
    """NH 응답 문자열·숫자 → float. 값이 쓸 수 없으면 None.

    쉼표·앞뒤 공백은 허용하고, 빈 값·bool·비숫자·NaN·Inf는 None으로 돌린다(셋톡 큐 #373).
    음수 여부는 호출부가 필드 성격에 맞춰 판단한다.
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
    return v if math.isfinite(v) else None


def _first_present_value(row, fields):
    """row에서 먼저 나오는 '값이 있는' 필드 (이름, 값). 없으면 (None, None)."""
    if not isinstance(row, dict):
        return None, None
    for f in fields:
        if f in row and row.get(f) is not None and str(row.get(f)).strip() != "":
            return f, row.get(f)
    return None, None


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
    prev_cts = None
    pages_done = 0
    complete = False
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
        if not ok or (not res.get("Output_1") and not _ok_empty_response(res.get("rsp_cd"), res.get("rsp_msg"))):
            # 2페이지 이후 응답이 실패하면 앞 페이지 목록만으로 보유를 판단해선 안 된다
            #  (부분 목록에 없는 봇 보유주가 '장외 매도'로 오인돼 추적이 삭제되는 것을 막는다)
            # 실패 응답은 Output_1도 비어 오므로(실응답: 13642 ‘일자 정합성’) 완료·계속·0건 문구일 때만 통과시킨다.
            print(f"[잔고불완전] {_page + 1}페이지 조회 실패({msg}) → 부분 목록으로 판단하지 않고 이번 순회 보류")
            raise RuntimeError(f"잔고 연속조회 {_page + 1}페이지 실패: {msg}")
        if _page == 0:
            o0 = res.get("Output_0") or {}
            if isinstance(o0, list):
                o0 = o0[0] if o0 else {}
        page_items = res.get("Output_1") or []
        if isinstance(page_items, dict):
            page_items = [page_items]
        all_items.extend(page_items)
        pages_done += 1
        cts = getattr(meta, "cts", None) if meta is not None else None
        cts_flag = getattr(meta, "cts_flag", None) if meta is not None else None
        has_next = bool(getattr(meta, "has_next", False)) if meta is not None else False
        more = (str(cts_flag) == "Y") or has_next
        if not more:
            complete = True
            break
        if not cts:
            # 다음 페이지가 있다고 응답했는데 연속조회 키가 없으면, 남은 페이지를 받을 방법이 없다.
            # 여기서 complete=True로 끝내면 1페이지 목록만 '전체 잔고'로 취급돼 페이지에 없는 동봇 보유주가
            # 장외 매도로 오인 삭제된다 → 정상 완료로 보지 않고 이번 순회를 보류한다(셋톡 키링 #362-1).
            print(f"[잔고불완전] {_page + 1}페이지가 다음 페이지 있음(cts_flag={cts_flag!r}, has_next={has_next})인데 "
                  f"연속조회 키(cts)가 비어 있음 → 부분 목록으로 판단하지 않고 이번 순회 보류")
            break
        if prev_cts is not None and str(cts) == str(prev_cts):
            print(f"[잔고불완전] 연속조회 키(cts)가 {_page + 1}페이지에서 반복됨 → 무한루프 방지 중단·부분 목록 무시")
            break
        prev_cts = cts
    if not complete:
        print(f"[잔고불완전] 연속조회가 {pages_done}페이지에서 끝나지 않았습니다(cts 남아 있음) → "
              f"누락 종목이 포지션 추적에서 빠지지 않게 이번 순회 보류")
        raise RuntimeError(f"잔고 연속조회 미완료({pages_done}페이지 조회 후 cts 남음)")
    # ---------- 요약(예수금) 무결성 (셋톡 큐 #373·키링 #371) ----------
    #  예수금을 0으로 뭉개면 '예수금 없음=매수 스킵'으로 조용히 실패하고, 비정상 값을 그대로 쓰면 주문 금액이 깨진다.
    #  둘 다 이번 순회를 보류하는 쪽이 맞다(fail-closed).
    cash_field, cash_raw = _first_present_value(o0, NH_CASH_FIELDS)
    if cash_field is None:
        print(f"[잔고불완전] 요약(Output_0)에 예수금·주문가능현금 필드({', '.join(NH_CASH_FIELDS)})가 하나도 없음 "
              f"→ 예수금을 알 수 없어 이번 순회 보류")
        raise RuntimeError("잔고 요약(예수금) 필드 없음")
    cash_val = _parse_nh_number(cash_raw)
    if cash_val is None or cash_val < 0:
        print(f"[잔고불완전] 예수금 {cash_field}={cash_raw!r} → 유한한 0 이상 수치가 아님 → 이번 순회 보류")
        raise RuntimeError(f"잔고 요약 예수금 비정상({cash_field}={cash_raw!r})")
    cash = int(cash_val)
    holdings = {}
    seen_codes = set()
    for idx, item in enumerate(all_items):
        if not isinstance(item, dict):
            print(f"[잔고불완전] 보유 목록 {idx + 1}번째 행이 객체가 아님({type(item).__name__}) → 이번 순회 보류")
            raise RuntimeError(f"잔고 행 형식 오류({idx + 1}번째)")
        code = str(item.get("iem_cd") or item.get("pdno") or "").strip()
        if not code:
            # VM 실응답(2026-12-02)에는 종목명·코드가 빈 0수량 대응 행이 정상적으로 섞여 온다.
            #  수량 필드가 '실제로 존재하고 유효한 0'인 그런 행만 건너뛴다.
            #  수량 필드가 비숫자·NaN·Inf·음수(_parse_nh_number → None·음수)이거나 값이 살아 있으면
            #  0수량으로 단정할 수 없어(숨은 보유를 놓칠 수 있어) 종목을 식별할 수 없는 행으로 보고 보류한다(셋톡 키링 #375).
            present_qty_fields = [f for f in NH_QTY_FIELDS
                                  if f in item and item.get(f) is not None and str(item.get(f)).strip() != ""]
            if not present_qty_fields:
                print(f"[잔고불완전] 종목코드가 비어 있는 행에 수량 필드({', '.join(NH_QTY_FIELDS)})가 하나도 없음 "
                      f"→ 0수량을 확인할 수 없어 이번 순회 보류")
                raise RuntimeError("잔고 행 종목코드 누락·수량 필드 없음")
            for f in present_qty_fields:
                v = _parse_nh_number(item.get(f))
                if v is None or v < 0:
                    print(f"[잔고불완전] 종목코드가 비어 있는 행의 보유수량 {f}={item.get(f)!r} "
                          f"→ 유한한 0 이상 수치가 아님 → 이번 순회 보류")
                    raise RuntimeError(f"잔고 행 종목코드 누락·수량 비정상({f}={item.get(f)!r})")
                if v > 0:
                    print(f"[잔고불완전] 종목코드가 비어 있는 행에 보유수량({f}={item.get(f)!r})이 있음 "
                          f"→ 종목을 식별할 수 없어 이번 순회 보류")
                    raise RuntimeError(f"잔고 행 종목코드 누락(수량 {f}={item.get(f)!r})")
            continue
        if not NH_HOLDING_CODE_RE.match(code):
            print(f"[잔고불완전] 보유 행 종목코드가 유효한 6자리 숫자가 아님({code!r}) "
                  f"→ 종목을 식별할 수 없어 이번 순회 보류")
            raise RuntimeError(f"잔고 행 종목코드 형식 오류({code!r})")
        if code in seen_codes:
            print(f"[잔고불완전] 보유 목록에 같은 종목코드({code})가 두 번 나옴 → 수량·평단이 모순된 스냅샷으로 보고 이번 순회 보류")
            raise RuntimeError(f"잔고 행 종목코드 중복({code})")
        seen_codes.add(code)
        qty_values = {}
        for f in NH_QTY_FIELDS:
            if f not in item or item.get(f) is None or str(item.get(f)).strip() == "":
                continue
            parsed = _parse_nh_number(item.get(f))
            if parsed is None or parsed < 0:
                print(f"[잔고불완전] {code} 보유수량 {f}={item.get(f)!r} → 유한한 0 이상 수치가 아님 → 이번 순회 보류")
                raise RuntimeError(f"잔고 행 수량 비정상({code}: {f}={item.get(f)!r})")
            qty_values[f] = parsed
        if not qty_values:
            print(f"[잔고불완전] {code} 보유수량 필드({', '.join(NH_QTY_FIELDS)})가 없음 → 이번 순회 보류")
            raise RuntimeError(f"잔고 행 수량 필드 없음({code})")
        # D+2 결제 전 '전량 매도 미결제' 행은 보유 0주다(2026-12-02 유령 잔고 버그 수정).
        #  NH 잔고는 11-30 매수·12-01 전량 매도한 종목도 itg_bnc_qty=2, ny_stl_qty=-2, rsdl_qty=0으로
        #  계속 내려준다(VM 실응답: 281820 케이씨텍 2주·214450 파마리서치 1주). 종전 폴백은 여기서
        #  itg_bnc_qty(통합잔고수량)를 골라 실제 0주를 보유로 착각했고, 그 유령 종목이 시작 시
        #  '수동 이관'으로 ignored_codes에 다시 등록돼 스캔에서 계속 빠졌다.
        #  rsdl_qty(잔량)가 0인데 ny_stl_qty(미결제)가 음수면 '팔았고 결제만 남았다'는 뜻이므로 0주로 본다.
        #  ny_stl_qty가 비정상 값이면 0주로 단정하지 않고(숨은 보유를 놓칠 수 있음) 이번 순회를 보류한다.
        rsdl_val = qty_values.get("rsdl_qty")
        ny_stl_raw = item.get("ny_stl_qty")
        ny_stl_present = ny_stl_raw is not None and str(ny_stl_raw).strip() != ""
        ny_stl_val = None
        if ny_stl_present:
            ny_stl_val = _parse_nh_number(ny_stl_raw)
            if ny_stl_val is None:
                print(f"[잔고불완전] {code} 미결제수량 ny_stl_qty={ny_stl_raw!r} → 유한한 수치가 아님 → 이번 순회 보류")
                raise RuntimeError(f"잔고 행 미결제수량 비정상({code}: ny_stl_qty={ny_stl_raw!r})")
        qty_val = 0.0
        if rsdl_val == 0 and ny_stl_val is not None and ny_stl_val < 0:
            if code not in _ghost_zero_noted:
                _ghost_zero_noted.add(code)
                print(f"[잔고정정] {code} 잔량 0·미결제 매도 {ny_stl_val:g}주(D+2 결제 전) → 보유 0주로 처리"
                      f"(itg_bnc_qty={item.get('itg_bnc_qty')!r} 폴백 안 함)")
        else:
            # 종전과 동일한 선택 순서: 값이 있는 첫 수량(0인 필드는 건너뛰고 다음 필드)
            for f in NH_QTY_FIELDS:
                v = qty_values.get(f)
                if v and v > 0:
                    qty_val = v
                    break
        avg_values_dbg = {f: item.get(f) for f in NH_AVG_PRICE_FIELDS if f in item}
        avg_val = 0.0
        for f in NH_AVG_PRICE_FIELDS:
            if f not in item or item.get(f) is None or str(item.get(f)).strip() == "":
                continue
            parsed = _parse_nh_number(item.get(f))
            if parsed is None or parsed < 0:
                print(f"[잔고불완전] {code} 평균단가 {f}={item.get(f)!r} → 유한한 0 이상 수치가 아님 → 이번 순회 보류")
                raise RuntimeError(f"잔고 행 평단 비정상({code}: {f}={item.get(f)!r})")
            if parsed > 0:
                avg_val = parsed
                break
        qty = int(qty_val)
        if qty > 0 and avg_val <= 0:
            # 평단이 아예 없거나 0인 행: 값이 없을 뿐 '오염된 수치'는 아니므로 포지션을 버리지 않는다.
            #  monitor_positions가 avg<=0을 이미 걸러 손익·손절 판단을 건너뛰고 [시세경고]를 남긴다.
            #  한 종목의 판단 보류로 전체 순회(다른 종목 손절)를 멈추지 않는 쪽이 손실 방지에 맞다.
            print(f"[잔고경고] {code} 보유 {qty}주인데 평균단가 없음/0({avg_values_dbg!r}) → "
                  f"그 종목만 손익·손절·트레일링 판단을 건너뜁니다(포지션·추적 보존)")
        if qty > 0:
            holdings[code] = {"qty": qty, "avg_price": float(avg_val)}
    return holdings, cash


def get_holdings() -> dict:
    holdings, _ = get_holdings_and_cash()
    return holdings


def place_order(side: str, code: str, qty: int, price: int = 0, reason: str = "",
                ref_price: float = 0, avg_price: float = 0.0, before_qty=None,
                is_half_tp: bool = False) -> dict:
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
    # 긴급 매도(손절·장마감)는 180초 중복주문 쿨다운을 '의도적으로' 건너뛴다.
    # 손실 확대를 막는 것이 같은 종목 재주문 방지보다 우선하는 설계이므로, 쿨다운은
    # 매도 미체결/잠금(is_sell_order_pending)만 보고 판단한다.
    if (is_sell_order_pending(code) if is_urgent_sell else is_order_pending(code)):
        print(f"[중복방지] {code} 주문 진행/쿨다운 중({ORDER_COOLDOWN_SEC}초)")
        out["blocked"] = True
        return out

    tag = "[DRY_RUN]" if DRY_RUN else ("[모의]" if USE_MOCK else "[실주문]")
    now_str = now_kst().strftime("%H:%M:%S")
    price_str = "시장가" if price == 0 else f"{price:,}원"

    if DRY_RUN:
        fill_price = float(price or ref_price or 0)
        print(f"[DRY_RUN] {side.upper()} {code} | {qty}주 | {price_str} | 가상체결 {fill_price:,.0f}원 "
              f"(실제 주문·계좌접근 없음)")
        applied = record_fill(code, side, qty, fill_price, avg_price=avg_price, source="DRY_RUN 가상체결")
        # 1차 절반 익절(DRY_RUN 가상체결)도 실전과 같은 트레일링·본절 잠금으로 동기화한다(제미나이 최종 리뷰).
        #  가상 체결은 pending을 만들지 않아 sync_half_tp_fill의 pending 경로를 타지 않으므로 여기서 직접 호출한다.
        if side == "sell" and is_half_tp and applied > 0:
            sync_half_tp_fill(code, {"side": "sell", "is_half_tp": True}, applied)
        out.update(accepted=True, filled_qty=applied, fill_price=fill_price, pending_qty=0,
                   order_no=f"DRY-{int(time.time())}")
        daily_trades.append(f"{now_str} {tag} {side.upper()} {code} {qty}주 ({price_str}) {reason}".strip())
        last_order_ts[code] = time.time()
        return out

    endpoint = "/krstock/order/v1/cashBuy" if side == "buy" else "/krstock/order/v1/cashSell"
    is_market = (price == 0)
    if not is_market:
        # 지정가도 KRX 7단계 호가 단위로 내림 정렬한다(호가에 없는 가격이면 거래소가 거부한다)
        aligned = floor_to_krx_tick(price)
        if aligned <= 0:
            print(f"[주문거부] {code} 지정가 {price!r} → 호가 단위 정렬 실패(0원) → 주문 취소")
            out["blocked"] = True
            out["error"] = "invalid_price"
            return out
        if int(aligned) != int(float(price)):
            print(f"[호가정렬] {code} {side.upper()} 주문가 {int(float(price)):,}원 → "
                  f"KRX 호가단위 {aligned:,}원(내림)")
        price = int(aligned)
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
    if side == "buy" and before_qty is None:
        before_qty = exchange_holding_qty(code)   # 체결량 대사 기준 잔고(조회 불가면 None)
    if side == "sell" and has_live_buy_pending(code):
        # 매도가 매수 pending 자리를 덮어쓰면 나중에 체결된 매수가 손절·트레일링 없이 방치된다
        # → 계좌 미체결 조회로 매수 주문 종료를 확인한 뒤에만 진행한다.
        if not reconcile_buy_before_sell(code):
            # 부이 #310: 종료가 확인되지 않아도 매도를 보류하면 손절·긴급청산이 나가지 못해 손실이 커진다.
            # 매수 추적은 parked_buy_orders로 옮겨 계속 대사하고, 매도는 진행한다(추적 손실 없음).
            park_buy_pending(code, pending_orders.get(code) or {})
            print(f"[매도진행] {code} 매수 종료 미확인 → 매수 추적만 보존하고 매도 진행(손절·청산 지연 방지)")
            save_state(today_str_now())
    intent_id = f"SUB-{side.upper()}-{code}-{int(time.time() * 1000)}"
    # 같은 종목에 다른 활성 주문(미체결·접수 미확인)이 살아 있으면 pending을 덮어쓰지 않는다(부이 #267).
    # (매도 전 매수 대사는 위에서 이미 끝났으므로, 여기서 걸리는 것은 '진짜 살아있는' 다른 주문이다)
    if not guard_pending_overwrite(code, side, intent_id):
        out["blocked"] = True
        return out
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
        "is_half_tp": bool(is_half_tp and side == "sell"),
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


def note_quote_failure(code: str, why: str = "") -> int:
    """시세 조회 연속 실패 카운터 증가.

    보유 종목 0개인 날에도 스캔 루프에서 호출되어 MAX_QUOTE_FAILURES 도달 시 신규 매수를 막는다
    (기존에는 보유 종목 감시 루프 안에서만 올라가 보유 0개이면 영원히 0이었다).
    """
    global consecutive_price_failures
    consecutive_price_failures += 1
    if consecutive_price_failures >= MAX_QUOTE_FAILURES:
        print(f"[시세경고] {code} 시세 조회 연속 {consecutive_price_failures}회 실패"
              f"{f'({why})' if why else ''} → 신규 매수 중단")
    return consecutive_price_failures


def note_quote_success() -> None:
    """정상 시세를 받으면 연속 실패 카운터를 초기화한다."""
    global consecutive_price_failures
    consecutive_price_failures = 0


def quote_failure_should_stop(code: str, why: str = "") -> bool:
    """시세 실패를 기록하고, 연속 실패가 한도에 닿았으면 True(남은 후보 순회 즉시 중단).

    실패 한도에 닿았는데도 다음 후보로 계속 넘어가면 쓸 수 없는 시세로 후보를 계속 훑기만 한다.
    네트워크·API 장애 상황에서는 스캔 자체를 멈추는 편이 안전하다(큐 지적 3).
    """
    if note_quote_failure(code, why) >= MAX_QUOTE_FAILURES:
        print(f"[매수중단] 시세 조회 연속 {consecutive_price_failures}회 실패 → 남은 후보 순회 즉시 중단")
        return True
    return False


def _resolve_trail_floor(st: dict) -> float:
    """트레일링 청산 바닥을 계산하고 trailing_state[code]["trail_floor"]에 영구 저장한다.

    - +6% 이상 고점이면 -2.5% 여유를 쓰되 바닥이 +4.5% 아래로 내려가지 않는다.
    - 저장된 바닥보다 낮아지지 않게 max()로 누적해, 재시작(상태 파일 복원) 후에도
      청산 기준이 뒤로 후퇴하지 않게 보장한다.
    - 고점이 +6% 미만이면 -999(비활성) 센티넬을 쓰고, 유효한 바닥이 이미 저장돼 있으면 그 값을 유지한다.
    - 1차 익절(half_sold) 이후에는 본절 잠금 +0.3%가 최소 하한이다(매정 전략집 B안).
    """
    peak = float(st.get("peak_pnl", 0.0) or 0.0)
    if not math.isfinite(peak):
        peak = 0.0   # NaN 고점이면 트레일링 바닥 계산이 무력화된다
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
    # 1차 익절 후 본절 잠금(B안): half_sold 이후에는 바닥이 +0.3% 아래로 내려가지 않는다.
    # (남은 절반은 수수료·세금 포함 최소 본전 이상에서만 청산)
    if st.get("half_sold"):
        if trail_floor <= -900.0 or not is_finite_number(trail_floor):
            trail_floor = float(BEP_LOCK_PCT)
        trail_floor = max(trail_floor, float(BEP_LOCK_PCT))
        st["trail_floor"] = trail_floor
    return trail_floor


def update_balance_zero_streaks(holdings: dict) -> None:
    """잔고 목록에 없던 종목의 '연속 누락 횟수'를 이번 순회 기준으로 갱신한다(부이 #426).

    수동 전량매도를 인정하는 근거는 ① 목록에 그 종목이 실제로 있었는데 수량 0
    ② 목록에서 '연속 BALANCE_ZERO_CONFIRM회' 빠짐 — 둘 중 하나다. 한 번의 빈 잔고(브로커 일시 오류)로
    bot_managed_qty·trailing_state를 지우면 손절·트레일링 감시가 끊긴다.
    """
    if not isinstance(holdings, dict):
        return
    watched = set(bot_managed_qty.keys()) | set(trailing_state.keys())
    for code in list(balance_zero_streak.keys()):
        if code in holdings or code not in watched:
            balance_zero_streak.pop(code, None)
    for code in watched:
        if code in holdings:
            continue
        balance_zero_streak[code] = int(balance_zero_streak.get(code, 0) or 0) + 1


def balance_zero_confirmed(code: str) -> bool:
    """이번 순회 잔고가 '0으로 확정'됐는지(수동청산·포지션 정리 허용 여부)."""
    return int(balance_zero_streak.get(code, 0) or 0) >= int(BALANCE_ZERO_CONFIRM)


def _reset_balance_zero_streaks(reason: str = "") -> None:
    """빈·불완전 잔고 응답에서는 '누락 연속'을 끊는다 — 누락 → 실패 → 누락을 2회로 합산하지 않는다."""
    if balance_zero_streak:
        balance_zero_streak.clear()
        print(f"[잔고연속누락리셋] {reason or '응답 불완전'} → 누락 연속 카운트 초기화"
              f"(수동청산은 연속 {BALANCE_ZERO_CONFIRM}회 확인 필요)")


def sync_manual_liquidations(holdings: dict) -> int:
    """HTS/MTS에서 봇 관리 보유주를 직접 전량 매도한 경우 내부 포지션을 정리한다(지시서 3-3).

    조건: 계좌 잔고 0 확인(보유 목록에 없음) + 미체결/불확실 주문 없음 → 재매도 없이
    bot_managed_qty·trailing_state 만 정리하고 [수동청산동기화] 로그를 남긴다.
    부이 #426: 목록에서 '빠진' 경우는 연속 BALANCE_ZERO_CONFIRM(2)회 확인 후에만 정리한다.
    """
    cleared = 0
    for code in list(bot_managed_qty.keys()):
        held = holdings.get(code) or {}
        try:
            qty = int(held.get("qty", 0) or 0)
        except Exception:
            qty = 0
        if qty > 0:
            balance_zero_streak.pop(code, None)
            continue
        if is_order_pending(code) or is_sell_order_pending(code):
            continue
        if code not in holdings and not balance_zero_confirmed(code):
            # 잔고 응답에서 종목이 통째로 빠진 것을 '수동 전량매도'로 단정하지 않는다(브로커 일시 빈 잔고).
            print(f"[수동청산보류] {code} 잔고 목록에서 빠짐(연속 {int(balance_zero_streak.get(code, 0) or 0)}"
                  f"/{BALANCE_ZERO_CONFIRM}회) → 수동청산으로 단정하지 않고 포지션·트레일링 상태 보존")
            continue
        had_qty = int(bot_managed_qty.pop(code, 0) or 0)
        had_state = trailing_state.pop(code, None) is not None
        balance_zero_streak.pop(code, None)
        if had_qty <= 0 and not had_state:
            continue
        print(f"[수동청산동기화] {code} 계좌 잔고 0 확인(미체결 없음) → 재매도 없이 내부 포지션 정리 "
              f"(봇관리 {had_qty}주·트레일링 {'해제' if had_state else '없음'})")
        daily_trades.append(f"{now_kst().strftime('%H:%M:%S')} [수동청산동기화] {code} 잔고 0 "
                            f"→ 내부 포지션 정리 {had_qty}주")
        cleared += 1
    return cleared


def _resolve_trailing_stop_price(st: dict, avg_price: float) -> int:
    """트레일링 청산 기준을 '실제 원화 가격'으로 계산·저장한다(지시서 4-2).

    - 후보가 = 평단 × (1 + trail_floor%) 를 KRX 호가 단위로 **내림(floor)**
    - 저장된 값과 비교해 max()로 강제 → 재시작 후에도 청산 기준이 낮아지지 않는다
    - 비활성(바닥 -999) 또는 평단 미상이면 기존 저장값(0원이면 미설정)
    """
    floor_pct = _resolve_trail_floor(st)
    try:
        avg = float(avg_price or 0)
    except Exception:
        avg = 0.0
    if not math.isfinite(avg):
        avg = 0.0
    if not math.isfinite(floor_pct):
        floor_pct = -999.0
    prev = 0
    try:
        prev = int(float(st.get("trailing_stop_price") or 0))
    except Exception:
        prev = 0
    if avg <= 0 or floor_pct <= -900.0:
        return prev
    cand = floor_to_krx_tick(round(avg * (1.0 + floor_pct / 100.0), 6))
    stop = max(prev, cand) if prev > 0 else cand
    st["trailing_stop_price"] = int(stop)
    return int(stop)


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


def fetch_index_change_pct() -> dict:
    """코스피·코스닥 지수 등락률(%)을 돌려준다(2순위 조건4). 조회 실패한 지수는 결과에서 뺀다.

    네이버 지수 시세(fluctuationsRatio)를 쓰며 60초 캐시로 15:14~15:18 반복 호출을 줄인다.
    """
    now_ts = time.time()
    cached = _INDEX_CHANGE_CACHE.get("data")
    if cached is not None and (now_ts - float(_INDEX_CHANGE_CACHE.get("ts") or 0)) < SWING_INDEX_CACHE_SEC:
        return dict(cached)
    out = {}
    headers = {"User-Agent": "Mozilla/5.0"}
    for idx in ("KOSPI", "KOSDAQ"):
        try:
            r = naver_get(f"https://m.stock.naver.com/api/index/{idx}/basic", headers=headers, timeout=5)
            d = r.json()
            ratio = float(str(d.get("fluctuationsRatio") or "").replace(",", ""))
            if is_finite_number(ratio):
                out[idx] = ratio
        except Exception as e:
            warn_throttled(f"index_chg_{idx}", f"[지수경고] {idx} 등락률 조회 실패({type(e).__name__}: {e}) "
                                                 f"→ 조건4(지수) 판단에서 제외")
            continue
    if not out:
        warn_throttled("index_chg_all", "[지수경고] 코스피·코스닥 등락률 모두 조회 실패 → 스윙 조건4 판단 불가")
    if out:
        _INDEX_CHANGE_CACHE["ts"] = now_ts
        _INDEX_CHANGE_CACHE["data"] = dict(out)
    return out


def fetch_day_change_pct(code: str):
    """당일 등락률(%)— 네이버 종목 기본 시세의 fluctuationsRatio(60초 캐시). 모르는 값이면 None."""
    now_ts = time.time()
    cached = _DAY_CHANGE_CACHE.get(code)
    if cached is not None and (now_ts - float(cached[0] or 0)) < SWING_DAY_CHANGE_CACHE_SEC:
        return cached[1]
    val = None
    try:
        r = naver_get(
            f"https://m.stock.naver.com/api/stock/{code}/basic",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=5,
        )
        d = r.json()
        ratio = float(str(d.get("fluctuationsRatio") or "").replace(",", ""))
        if is_finite_number(ratio):
            val = ratio
    except Exception:
        val = None
    _DAY_CHANGE_CACHE[code] = (now_ts, val)
    return val


def _swing_overnight_conditions(code: str, net_pnl: float, cur: int, high: int,
                               day_chg, index_chg: dict) -> tuple[int, list, list]:
    """오버나이트 유지 4조건 충족 개수·충족/미충족 내역을 계산한다(2순위·3중 선별).

    1) 세후 순수익률 +0.5% 이상
    2) 현재가가 당일 고점 대비 -1.0% 이내(고점 데이터 없으면 미충족·안전 판정)
    3) 당일 등락률 +10% 이하(모르는 값이면 미충족)
    4) 코스피·코스닥 둘 다 -0.8% 초과(모르는 지수가 있으면 미충족)
    """
    ok, fail = [], []
    if is_finite_number(net_pnl) and net_pnl >= SWING_NET_MIN_PCT:
        ok.append(f"조건①세후{net_pnl:+.2f}%≥{SWING_NET_MIN_PCT}%")
    else:
        fail.append(f"조건①세후{net_pnl:+.2f}%<{SWING_NET_MIN_PCT}%" if is_finite_number(net_pnl) else "조건①세후불명")
    if is_valid_price(high) and is_valid_price(cur) and high > 0:
        from_high = ((float(cur) - float(high)) / float(high)) * 100.0
        if from_high >= SWING_HIGH_GAP_MAX_PCT:
            ok.append(f"조건②고점대부{from_high:+.2f}%")
        else:
            fail.append(f"조건②고점밀림{from_high:+.2f}%")
    else:
        fail.append("조건②고점미확인")
    if day_chg is not None and is_finite_number(day_chg) and day_chg <= SWING_DAY_CHANGE_MAX_PCT:
        ok.append(f"조건③당일{day_chg:+.2f}%≤{SWING_DAY_CHANGE_MAX_PCT}%")
    elif day_chg is None:
        fail.append("조건③등략미확인")
    else:
        fail.append(f"조건③과력급등{day_chg:+.2f}%")
    idx_ok = isinstance(index_chg, dict) and all(k in index_chg for k in ("KOSPI", "KOSDAQ"))
    if idx_ok and all(float(index_chg[k]) > SWING_INDEX_WEAK_PCT for k in ("KOSPI", "KOSDAQ")):
        ok.append(f"조건④지수양호(KOSPI{float(index_chg['KOSPI']):+.2f}/KOSDAQ{float(index_chg['KOSDAQ']):+.2f})")
    elif idx_ok:
        fail.append(f"조건④지수약세(KOSPI{float(index_chg['KOSPI']):+.2f}/KOSDAQ{float(index_chg['KOSDAQ']):+.2f})")
    else:
        fail.append("조건④지수미확인")
    return len(ok), ok, fail


def select_swing_overnight_codes(managed_holdings: dict, max_swing: int = None) -> dict:
    """장 마감(15:14~15:18)에 오버나잇 스윙으로 남길 종목을 고른다(2순위·오버나이트 3중 선별).

    - 세후 손실(net < 0%) 종목은 조건과 무관하게 정리한다(기존 안전규칙 유지).
    - 살아있는 수익 종목은 아래 4조건 중 3개 이상을 충족해야 오버나잇 유지:
      ①세후 +0.5% 이상 ②당일 고점 대비 -1.0% 이내 ③당일 등락률 +10% 이하
      ④코스피·코스닥 모두 -0.8% 초과(약세장 아님)
      → 과열 급등·고점 밀림·약세장 오버나이트를 걸러낸 뒤 세후 순수익률 상위 최대 2종목만 남긴다.
    - 로그에 종목별 충족 조건 수·미충족 사유를 남긴다.
    - 시세를 확인할 수 없는 종목은 후보에서 제외한다(모르는 채로 고르지 않음).

    반환: {code: net_pnl_pct} — 오버나잇으로 유지할 종목
    """
    limit = MAX_SWING_OVERNIGHT if max_swing is None else int(max_swing)
    limit = max(0, limit)
    scored = []
    index_chg = fetch_index_change_pct() if (managed_holdings or {}) else {}
    if not index_chg:
        print("[스윙선별] 지수 등락 미확인 → 조건④(시장 약세장 여부)는 미충족으로 본다")
    for code, pos in (managed_holdings or {}).items():
        try:
            avg = float(pos.get("avg_price") or 0)
        except Exception:
            avg = 0.0
        if not is_valid_price(avg):
            print(f"[스윙선별] {code} 평단가 비정상({pos.get('avg_price')!r}) → 오버나잇 후보 제외")
            continue
        try:
            cur, high = get_nh_quote(code)
        except Exception as e:
            print(f"[스윙선별] {code} 시세 조회 실패({type(e).__name__}: {e}) → 오버나잇 후보 제외")
            continue
        if not is_valid_price(cur):
            print(f"[스윙선별] {code} 현재가 비정상({cur!r}) → 오버나잇 후보 제외")
            continue
        pnl = ((cur - avg) / avg) * 100.0
        if not is_finite_number(pnl):
            continue
        # 세금(0.20%)·왕복 수수료(0.02%) 차감 후 순수익률로 판정한다(NH_COST_PCT = 0.22%).
        net_info = compute_net_pnl(avg, cur, 1)
        net_pnl = net_info.get("net_pnl_pct")
        if not is_finite_number(net_pnl):
            net_pnl = pnl - NH_COST_PCT
        print(f"[스윙선별] {code} 평가 {pnl:+.2f}% · 세후 {net_pnl:+.2f}% (세금·수수료 -{NH_COST_PCT:.2f}%p)")
        if net_pnl < 0.0:
            print(f"[스윙선별] {code} 세후 손실 {net_pnl:+.2f}% → 조건과 무관하게 정리(오버나이트 비보유)")
            continue
        day_chg = fetch_day_change_pct(code)
        n_ok, ok_list, fail_list = _swing_overnight_conditions(code, net_pnl, cur, high, day_chg, index_chg)
        if n_ok >= SWING_MIN_CONDITIONS:
            print(f"[스윙선별] {code} 조건 {n_ok}/4 충족 → 후보 등록 | {' · '.join(ok_list)}"
                  f"{' | 미충족: ' + ' · '.join(fail_list) if fail_list else ''}")
            scored.append((net_pnl, pnl, code))
        else:
            print(f"[스윙선별] {code} 조건 {n_ok}/4 충족(기준 {SWING_MIN_CONDITIONS}개) → 탈락 | "
                  f"미충족: {' · '.join(fail_list)}")
    scored.sort(key=lambda x: (-x[0], x[2]))
    keep = {code: net_pnl for net_pnl, _gross, code in scored[:limit]}
    total = len(managed_holdings or {})
    print(f"[스윙선별] 조건 통과 후보 {len(scored)}종목 → 순수익률 상위 {len(keep)}종목만 오버나잇 유지"
          f"(최대 {limit}종목), 나머지 {max(0, total - len(keep))}종목은 장 마감 정리 → 다음 날 단타 자리 확보")
    return keep


def monitor_positions(managed_holdings: dict):
    """봇이 실제로 산 수량만 분할 익절 / 트레일링 스탑 / 손절 감시"""
    global daily_stop_losses
    eod_window = is_eod_close_window()
    gap_window = is_opening_gap_window()
    early_window = is_opening_early_window()
    swing_keep = select_swing_overnight_codes(managed_holdings) if eod_window else {}
    for code, pos in list(managed_holdings.items()):
        if is_sell_order_pending(code):
            continue
        try:
            cur, _ = get_nh_quote(code)
        except Exception as e:
            # 시세 예외를 조용히 넘기면 손절·트레일링 판단이 통째로 사라진다 → 경고 + 실패 집계 유지
            note_quote_failure(code, f"시세 예외 {type(e).__name__}")
            print(f"[시세경고] {code} 시세 조회 예외({type(e).__name__}: {e}) → 손절·트레일링 판단 건너뜀"
                  f"(보유 유지·실패 {consecutive_price_failures}/{MAX_QUOTE_FAILURES})")
            continue
        if not is_valid_price(cur):
            # NaN·0 시세는 비교가 전부 False라 손절이 사라진다 → 판단 건너뛰고 실패 카운터만 올린다
            note_quote_failure(code, f"현재가 {cur!r}")
            print(f"[시세경고] {code} 현재가 비정상({cur!r}) → 손절·트레일링 판단 건너뜀"
                  f"(보유 유지·실패 {consecutive_price_failures}/{MAX_QUOTE_FAILURES})")
            continue
        note_quote_success()
        qty = int(pos["qty"])
        if qty <= 0:
            continue
        avg = float(pos["avg_price"] or 0)
        if not is_valid_price(avg):
            print(f"[시세경고] {code} 평단가 비정상({pos['avg_price']!r}) → 손절·트레일링 판단 건너뜀(수동 확인 필요)")
            note_quote_failure(code, "평단가 비정상")
            continue
        pnl = ((cur - avg) / avg) * 100 if avg > 0 else 0.0
        if not is_finite_number(pnl):
            note_quote_failure(code, "손익률 계산 불가")
            continue
        st = trailing_state.setdefault(code, {"half_sold": False, "trailing_active": False, "peak_pnl": pnl})
        if "entered_at" not in st:
            # 진입 시각을 모르는(과거 상태·수동 이관) 종목은 지금부터 시간을 센다 → 즉시 회전 청산 방지
            st["entered_at"] = time.time()
        if not is_finite_number(st.get("peak_pnl")):
            st["peak_pnl"] = pnl
        if pnl > st["peak_pnl"]:
            st["peak_pnl"] = pnl

        print(f"[보유] {code} {qty}주 | 평단 {avg:,.0f} | 현재 {cur:,} "
              f"({pnl:+.2f}%, 고점 {st['peak_pnl']:+.2f}%)")

        def _sell(sell_qty: int, why: str, half_tp: bool = False) -> dict:
            return place_order("sell", code, sell_qty, price=0, reason=why,
                               ref_price=cur, avg_price=avg, before_qty=pos["qty"],
                               is_half_tp=half_tp)

        # 장 마감 전(15:14~15:18) 당일 단타 정리 — 단타+스윙 겸용(2026-12-01)
        #  수익 중 상위 최대 2종목은 오버나잇 스윙으로 유지하고, 나머지(손실·하위 수익)는 정리해
        #  다음 날 단타 자리(최소 3칸)를 비운다.
        #  부이 #310: 유지 종목도 '장마감정리'만 건너뛰고 손절·본절잠금·트레일링·최종익절 감시는
        #  반드시 이어서 타도록 continue로 루프를 건너뛰지 않는다(15:14~15:18 감시 공백 제거).
        keep_for_swing = False
        if eod_window:
            if code in swing_keep:
                keep_for_swing = True
                net_pct = swing_keep.get(code)
                print(f"[스윙유지] {code} 평가 {pnl:+.2f}%·세후 {net_pct:+.2f}% → 오버나잇 보유"
                      f"(수익 상위 최대 {MAX_SWING_OVERNIGHT}종목 · 다음 날 손절 {STOP_LOSS_PCT}%·"
                      f"본절잠금 +{BEP_LOCK_PCT}%·트레일링 그대로 · 오늘 손절·최종익절 감시는 계속)")
            else:
                print(f"🔔 [장마감정리] {code} {pnl:+.2f}% → 장 마감 전 정리 매도(다음 날 단타 자리 확보)")
                _sell(qty, f"장마감정리 {pnl:+.2f}%")
                continue

        # 익일 시초가 갭 하락 전용 손절(2순위): 전일부터 보유한 종목이 09:00~09:15에 -2.5% 이하면 즉시 전량
        #  (같은 -2.5% 손절이지만 사유·로그를 [익일갭손절]로 구분해 원인 분석이 가능하게 한다)
        if gap_window and is_overnight_held(st) and pnl <= STOP_LOSS_PCT:
            print(f"🛑 [익일갭손절] {code} 시초 갭 하락 {pnl:+.2f}% (전일 보유·09:00~09:15) → {qty}주 즉시 전량 매도"
                  f"(물타기·추가매수 없음)")
            _sell(qty, f"익일갭손절 {pnl:+.2f}%")
            continue

        # 익일 갭 조기 정리(2순위): 09:05~09:10에 -1.5~-2.5%이면서 당일 시초가 아래 음봉 지속·반등 미확인이면 정리
        if early_window and is_overnight_held(st) and STOP_LOSS_PCT < pnl <= OPENING_EARLY_PNL_PCT:
            try:
                _cur2, _h2, open_p = get_nh_quote_with_open(code)
            except Exception as e:
                _cur2, _h2, open_p = 0, 0, 0
                print(f"[익일갭조기정리-보류] {code} 시초가 조회 실패({type(e).__name__}) → 손절 감시만 유지")
            if is_valid_price(open_p) and open_p > 0:
                trigger, why = opening_gap_early_exit(code, cur, int(open_p))
                if trigger:
                    print(f"⚠️ [익일갭조기정리] {code} {pnl:+.2f}% (시초 {int(open_p):,}원) · {why} → {qty}주 전량 정리")
                    _sell(qty, f"익일갭조기정리 {pnl:+.2f}%")
                    continue
                print(f"[익일갭조기정리-보류] {code} {pnl:+.2f}% · {why} → 정상 손절·트레일링 감시 유지")

        # 손절
        if pnl <= STOP_LOSS_PCT:
            print(f"🛑 {code} 손절({STOP_LOSS_PCT}%) 이탈 -> {qty}주 전량 매도")
            _sell(qty, f"손절 {pnl:+.2f}%")
            continue

        # 최종 목표 익절 (+15%)
        if pnl >= FINAL_TAKE_PROFIT_PCT:
            print(f"🚀 {code} 최종 목표({FINAL_TAKE_PROFIT_PCT}%) 도달 -> {qty}주 전량 매도")
            _sell(qty, f"목표익절 {pnl:+.2f}%")
            continue

        # 1차 익절(ATR(14) 기반 동적 기준 — 진입 시점에 tp1_pct로 고정)
        #  오버나잇 유지 종목은 장 마감 창에서 분할매도를 하지 않는다(남길 종목을 미리 덜어내지 않음).
        tp1_pct = _tp1_pct_of(st)
        if keep_for_swing and not st["trailing_active"] and pnl >= tp1_pct:
            print(f"〰️ [스윙유지] {code} 1차 익절 기준 {tp1_pct:.2f}% 도달했지만 오버나잇 유지를 위해 "
                  f"분할매도는 생략(전량 손절·최종익절·트레일링 감시는 유지)")
        elif not st["trailing_active"] and pnl >= tp1_pct:
            if qty >= 2:
                sell_qty = max(1, qty // 2)
                print(f"🎯 {code} 1차 익절({tp1_pct:.2f}%, ATR 기반) -> {sell_qty}주 절반 매도")
                res = _sell(sell_qty, f"1차익절 {pnl:+.2f}%", half_tp=True)
                if res["filled_qty"] > 0:
                    st["half_sold"] = True
                    lock_breakeven_floor(st)      # 본절 잠금(최소 +0.3%)
                    record_learning_outcome(code, 1, "1차익절확정", track=track_of_code(code))
                    st["trailing_active"] = True
            else:
                print(f"🎯 {code} 1차 익절 기준 {tp1_pct:.2f}% 도달 (1주 보유라 절반매도 생략, 트레일링 추적 시작)")
                st["trailing_active"] = True
            continue

        # 2단계 시간 감쇠 회전(2026-12-01): 30분 +1.5% / 45분 +0.5% 이상이면 전량 익절 회전.
        #  15:14~15:18 스윙 유지 대상(keep_for_swing)은 제외 — 남길 종목을 회전으로 팔지 않는다.
        elapsed = time.time() - float(st.get("entered_at") or time.time())
        rot = evaluate_time_rotation(st, pnl, elapsed, skip=keep_for_swing)
        if rot["action"] == "exit":
            print(f"{code} {rot['log']}")
            _sell(qty, rot["reason"])
            continue

        # 동적 트레일링 스탑 (+6% 이상 시 최소 +4.5% 수익 바닥 보장)
        trail_floor = _resolve_trail_floor(st)
        stop_price = _resolve_trailing_stop_price(st, pos["avg_price"])
        hit = (cur <= stop_price) if stop_price > 0 else (pnl <= trail_floor)
        if st["trailing_active"] and hit:
            print(f"📉 {code} 트레일링 스탑 발동 (고점 {st['peak_pnl']:+.2f}% → {pnl:+.2f}%, "
                  f"기준 {stop_price:,}원 · {trail_floor:+.2f}% · 현재 {cur:,}원) -> {qty}주 전량 매도")
            _sell(qty, f"트레일링 {pnl:+.2f}%")


_prev_scan_prices: dict[str, tuple[int, float]] = {}
BOUNCE_MAX_AGE_SEC = 180
_MINUTE_BAR_CACHE: dict[str, tuple[float, bool]] = {}
_INDEX_CHANGE_CACHE: dict = {"ts": 0.0, "data": None}   # 코스피·코스닥 등락률 캐시(2순위)
_DAY_CHANGE_CACHE: dict = {}                              # 종목별 당일 등락률 캐시(2순위)
MINUTE_BAR_CACHE_SEC = 55   # 1분봉 조회 캐시(종목당) — 스캔 순회에서 반복 호출 비용 제한
MINUTE_VOLUME_RATIO = 1.2   # 직전 1분봉 대비 거래량 배수 조건(지시서 3-1)
_MINUTE_BAR_SOURCE: dict[str, str] = {}   # 종목별 최근 분봉 조회 출처(NH 공식 / 네이버 폴백) — 로그 명시용
_NH_MINUTE_INSUFFICIENT: set[str] = set()  # NH 공식 시간대별체결로 1분봉 5개를 못 만든 종목(재시도 생략)


def fetch_minute_bars_nh(code: str, array_cnt: int = 300):
    """NH Open API '당일시간대별체결'(/krstock/quote/v1/currentExecution)을 1분봉으로 집계한다.

    - 분봉 전용 엔드포인트는 없지만 시간대별 체결가(bsop_hour = "HH:MM:SS")·변동거래량(cntg_vol)이 오므로
      1분 단위 OHLCV를 만들 수 있다.
    - 다만 서버가 최근 체결 300건까지만 내려주므로(활발한 종목은 ≈1분 분량) 1분봉 5개를 못 만드는 경우가 많다.
      그때는 종목을 기억해 두고 네이버 분봉으로 안전 폴백한다(출처는 로그에 남긴다).
    - 모의서버(USE_MOCK)에서는 시세 API가 막혀 있으므로 호출하지 않는다.
    """
    if USE_MOCK or code in _NH_MINUTE_INSUFFICIENT:
        return None
    res = call("/krstock/quote/v1/currentExecution",
               {"market_cd": "KRX", "iem_cd": code, "array_cnt": str(max(int(array_cnt), 40)),
                "view_main_yn": "Y"})
    rows = res.get("Output_0") if isinstance(res, dict) else None
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list) or not rows:
        return None
    buckets: dict[str, dict] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        t = str(r.get("bsop_hour") or "").strip()
        digits = "".join(ch for ch in t if ch.isdigit())   # "12:08:57" / "120857" 둘 다 지원
        if len(digits) < 4:
            continue
        key = digits[:4]   # HHMM 단위로 묶어 1분봉으로 만든다
        try:
            price = float(r.get("stck_prpr") or 0)
            vol = float(r.get("cntg_vol") or 0)
        except Exception:
            continue
        if not (is_finite_number(price) and is_finite_number(vol)):
            continue   # NaN·inf 체결은 봉 집계에서 제외
        if price <= 0 or vol < 0:
            continue
        b = buckets.get(key)
        if b is None:
            buckets[key] = {"t": key, "open": price, "high": price, "low": price, "close": price, "vol": vol}
        else:
            b["high"] = max(b["high"], price)
            b["low"] = min(b["low"], price)
            b["close"] = price
            b["vol"] += vol
    bars = [buckets[k] for k in sorted(buckets.keys())]
    if len(bars) < 5:
        _NH_MINUTE_INSUFFICIENT.add(code)
        print(f"[분봉출처] {code} NH 공식 당일시간대별체결은 최근 체결 {len(rows)}건뿐이라 1분봉 5개를 만들 수 없음 "
              f"→ 네이버 분봉 사용(이후 이 종목은 공식 조회 생략)")
        return None
    return bars


def _normalize_naver_volumes(bars: list) -> list:
    """네이버 분봉 거래량 필드가 '누적'인지 '봉별'인지 판별해 봉당 거래량으로 맞춘다(부이 지적 5).

    실측(2026-12-01 12:21 KST, 005930 1분봉): `accumulatedTradingVolume`은 이름과 달리
    **분당(봉별) 거래량**이다 — 09:00 786,535 → 09:01 151,299 → 09:02 89,240 …처럼 증감을 반복한다.
    그래서 지금도 1.2배 비교는 성립하지만, 필드 이름이 누적을 뜻하므로 응답이 바뀔 경우를 대비해
    '거의 모든 단계에서 증가하는' 명백한 누적 시퀀스만 직전 봉 차분으로 바꾼다.
    (봉별 데이터는 증가/감소가 섞여 있어 이 조건에 걸리지 않는다 → 정상값은 그대로 둔다)
    """
    if not isinstance(bars, list) or len(bars) < 3:
        return bars
    try:
        vols = [float(b.get("vol") or 0) for b in bars]
    except Exception:
        return bars
    if any(not math.isfinite(v) or v < 0 for v in vols):
        return bars
    diffs = [vols[i + 1] - vols[i] for i in range(len(vols) - 1)]
    rises = sum(1 for d in diffs if d > 0)
    if diffs and rises >= 0.9 * len(diffs) and rises >= 2:
        # 누적거래량으로 보임 → 직전 봉과의 차분으로 1분봉 거래량 계산(첫 봉은 그대로)
        out = []
        prev = 0.0
        for i, b in enumerate(bars):
            cur = vols[i]
            nb = dict(b)
            nb["vol"] = cur if i == 0 else max(0.0, cur - prev)
            out.append(nb)
            prev = cur
        print(f"[분봉거래량] 네이버 응답이 누적거래량으로 판단되어 차분으로 변환({len(bars)}봉, "
              f"첫봉 {vols[0]:.0f} → 마지막 {vols[-1]:.0f})")
        return out
    return bars


def _bars_from_naver(code: str):
    """네이버 분봉(안전 폴백). 마지막 항목은 형성 중인 봉이므로 완성봉 판단은 호출부에서 한다."""
    r = naver_get(f"https://api.stock.naver.com/chart/domestic/item/{code}/minute",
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
    # 시세 NaN·0 봉은 버리고, 거래량 필드가 누적형이면 봉별로 차분한다(부이 지적 5)
    bars = [b for b in bars if is_valid_price(b.get("close")) and is_valid_price(b.get("open"))]
    return _normalize_naver_volumes(bars)


def get_minute_bars(code: str):
    """1분봉 조회(NH 공식 우선 → 네이버 폴백). 출처를 _MINUTE_BAR_SOURCE에 남기고 (bars, source) 반환."""
    try:
        bars = fetch_minute_bars_nh(code)
        if bars:
            _MINUTE_BAR_SOURCE[code] = "NH공식(당일시간대별체결)"
            return bars, _MINUTE_BAR_SOURCE[code]
    except Exception as e:
        print(f"[분봉출처] {code} NH 공식 조회 실패({type(e).__name__}: {e}) → 네이버 분봉 폴백")
    bars = _bars_from_naver(code)
    _MINUTE_BAR_SOURCE[code] = "네이버폴백"
    return bars, _MINUTE_BAR_SOURCE[code]


def _pullback_volume_pattern(closed: list) -> tuple[bool, str]:
    """트랙 A 눌림 거래량 패턴(2026-12-01): 눌림 봉(들) 거래량이 고점 부근보다 줄었다가
    반등 양봉에서 직전 봉 대비 거래량이 다시 늘어나는 흐름인지 확인한다.

    - 고점 봉 인덱스는 최근 10봉 중 고가 최대
    - 눌림 봉이 있으면: 눌림 봉 평균 거래량 < 고점 봉 거래량(수축), 그리고 반등봉 > 직전봉(재증가)
    - 눌림 봉이 없으면(고점이 반등 직전): 직전봉 거래량 < 구간 최대 거래량(수축) + 반등봉 > 직전봉
    반환: (통과 여부, 로그용 근거 문자열)
    """
    if not isinstance(closed, list) or len(closed) < 4:
        return False, "분봉부족"
    window = closed[-10:]
    try:
        highs = [float(b.get("high") or 0) for b in window]
        vols = [float(b.get("vol") or 0) for b in window]
    except Exception:
        return False, "거래량파싱실패"
    if any((not is_finite_number(v) or v < 0) for v in vols):
        return False, "거래량비정상"
    hi_idx = max(range(len(window)), key=lambda i: highs[i])
    rebound_vol = vols[-1]
    prev_vol = vols[-2]
    pull = vols[hi_idx + 1:-1]
    if len(pull) >= 1:
        pull_avg = sum(pull) / len(pull)
        contracted = pull_avg < vols[hi_idx]
        note = (f"눌림{len(pull)}봉 평균 {pull_avg:.0f} < 고점봉 {vols[hi_idx]:.0f}")
    else:
        peak_before = max(vols[:-1]) if len(vols) > 1 else 0.0
        contracted = prev_vol < peak_before
        note = f"눌림봉없음(고점=직전) 직전 {prev_vol:.0f} < 구간최대 {peak_before:.0f}"
    rebound_up = rebound_vol > prev_vol
    return bool(contracted and rebound_up), f"{note}, 반등 {rebound_vol:.0f} > 직전 {prev_vol:.0f}={rebound_up}"


def _minute_bar_bounce_confirmed(code: str, pullback_volume: bool = False) -> bool:
    """직전 1분봉 확인(지시서 3-1): 완성된 마지막 1분봉이
    ① 양봉(종가>시가) ② 직전 1분봉 고가 회복 ③ 직전 1분봉 대비 거래량 1.2배 이상을 모두 만족해야 True.

    - pullback_volume=True(트랙 A 주도주 눌림)면 ④ 눌림 구간 거래량 수축 → 반등 거래량 재증가까지 요구한다.
    - 직전 3개 1분봉 평균 거래량 비교는 보조 지표로 로그만 남긴다.
    - 조회 실패·데이터 부족은 False(보수적). '가격 유지'만으로는 절대 진입하지 않는다.
    - 분봉 출처(NH 공식/네이버 폴백)를 로그에 명시한다.
    """
    now_ts = time.time()
    cache_key = (code, bool(pullback_volume))
    cached = _MINUTE_BAR_CACHE.get(cache_key)
    if cached and (now_ts - cached[0]) < MINUTE_BAR_CACHE_SEC:
        return cached[1]
    result = False
    try:
        bars, source = get_minute_bars(code)
        closed = bars[:-1]   # 두 출처 모두 마지막 봉은 형성 중 → 완성봉만 사용(보수적)
        if len(closed) < 5:
            result = False
        else:
            last, prev = closed[-1], closed[-2]
            rise_1m = last["close"] > last["open"]                          # ① 양봉 전환
            high_hold = prev["high"] > 0 and last["close"] >= prev["high"]   # ② 직전 1분봉 고가 회복
            prev_vol = float(prev["vol"] or 0)
            vol_ok = last["vol"] > 0 and (prev_vol <= 0 or last["vol"] >= prev_vol * MINUTE_VOLUME_RATIO)
            vols3 = [float(b["vol"] or 0) for b in closed[-4:-1] if float(b["vol"] or 0) > 0]
            avg3 = sum(vols3) / len(vols3) if vols3 else 0.0
            vol_pattern_ok, vol_pattern_note = True, ""
            if pullback_volume:
                vol_pattern_ok, vol_pattern_note = _pullback_volume_pattern(closed)
            result = bool(rise_1m and high_hold and vol_ok and vol_pattern_ok)
            print(f"[반등확인-분봉] {code} 출처={source} | {'PASS' if result else '제외'} "
                  f"(양봉={rise_1m}, 직전고가회복={high_hold}, 거래량 {last['vol']:.0f}/직전 {prev_vol:.0f}"
                  f"={MINUTE_VOLUME_RATIO}배 {'OK' if vol_ok else '부족'}"
                  + (f", 눌림거래량수축·반등재증가={vol_pattern_ok}({vol_pattern_note})" if pullback_volume else "")
                  + f", 직전3봉평균 {avg3:.0f} 대비 {(last['vol'] / avg3 if avg3 > 0 else 0):.2f}배)")
    except Exception as e:
        print(f"[반등확인] {code} 1분봉 조회 실패({type(e).__name__}: {e}) → 가격 유지만으로는 진입 안 함")
        result = False
    _MINUTE_BAR_CACHE[cache_key] = (now_ts, result)
    return result


def is_bounce_confirmed(code: str, cur: int, pullback_volume: bool = False) -> bool:
    """직전 신선한 관측(180초 이내) 대비 '실제 가격 상승'이 확인됐는지 판단한다(지시서 3-1).

    - `cur > prev` (엄격한 상승) → 통과(트랙 B)
    - `cur == prev` (가격 유지) → 직전 1분봉 양봉 + 직전 봉 고가 회복 + 거래량 동반(+눌림 거래량 패턴)일 때만 통과
    - `cur < prev` (하락) → 불통과
    - 관측이 180초보다 오래됐거나 첫 관측이면 불통과(신선도 유지)
    - pullback_volume=True(트랙 A 주도주 눌림)면 **가격이 올랐더라도** 분봉 반등 + 어락 거래량 패턴을 반드시 통과해야 한다
      (기존에는 cur > prev이면 즉시 True를 돌려줘 트랙 A의 눌림 거래량 검사가 통째로 우회됐다 — 2026-12-01 수정).
    """
    now_ts = time.time()
    prev = _prev_scan_prices.get(code)
    _prev_scan_prices[code] = (cur, now_ts)
    if prev is None:
        return False
    prev_p, prev_ts = prev
    if (now_ts - prev_ts) > BOUNCE_MAX_AGE_SEC:
        return False
    if pullback_volume:
        # 트랙 A는 가격 상승만으로 통과하지 않는다 — 눌림 거래량 수축→반등 재증가 패턴을 반드시 본다.
        ok = _minute_bar_bounce_confirmed(code, pullback_volume=True)
        if not ok and cur > prev_p:
            print(f"[눌림거래량제외] {code} 가격 {prev_p:,}→{cur:,} 상승이지만 분봉·눌림거래량 패턴 미충족 → 트랙 A 진입 보류")
        return ok
    if cur > prev_p:
        return True
    if cur == prev_p:
        return _minute_bar_bounce_confirmed(code, pullback_volume=False)
    return False


def scan_and_buy(managed_holdings: dict, all_holdings: dict, available_cash: int, candidates=None) -> int:
    """신규 주도주 눌림목 스캔 및 매수.
    매수 주문을 넣은 직후마다 '보유 + 미체결 매수 예약'을 다시 계산해 MAX_HOLDINGS를 넘지 않는다.
    """
    global daily_buys
    if consecutive_price_failures >= MAX_QUOTE_FAILURES:
        print(f"[매수중단] 시세 조회 연속 {consecutive_price_failures}회 실패 상태 → 신규 매수 스킵")
        return 0
    # 09:00~09:05 시초가 흔들림 회피(2026-12-01): 신규 단타 진입은 09:05 이후부터.
    #  보유·오버나이트 종목의 갑 손절·감시는 monitor_positions가 그대로 수행한다.
    if is_opening_quiet_window():
        if not _OPENING_QUIET_LOGGED.get("logged"):
            print("[장초반대기] 09:00~09:05 KST 시초가 흔들림 구간 → 09:05 이후 신규 진입"
                  "(보유·익일갭 손절 감시는 정상)")
            _OPENING_QUIET_LOGGED["logged"] = True
        return 0
    _OPENING_QUIET_LOGGED["logged"] = False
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
            print(f"[한도] 최대 보유 {MAX_HOLDINGS}종목 도달(봇 단타 관리 기준·수동 장기 보유주 제외, 보유+미체결 예약) → 후보 순회 중단")
            break
        if daily_buys >= MAX_DAILY_BUYS:
            print(f"[한도] 하루 최대 매수 {MAX_DAILY_BUYS}회 도달 → 후보 순회 중단")
            break
        code = c["code"]
        # ETF·ETN·스팩은 신규 매수 대상이 아니다(2026-12-02). 후보를 다른 경로에서 넘겨받아도 매수 직전에 다시 막는다.
        #  보유 중 ETF의 매도·트레일링·청산은 monitor_positions가 이 필터 없이 그대로 감시한다.
        skip_reason = new_buy_exclusion_reason(c.get("name"), c.get("end_type"))
        if skip_reason:
            log_new_buy_product_skip(code, str(c.get("name") or code), skip_reason)
            continue
        if (code in all_holdings or code in ignored_codes or code in bot_managed_qty
                or code in daily_stop_loss_codes or is_order_pending(code) or code in parked_buy_orders
                or code in unresolved_side_orders):
            continue   # 보유·미체결·보존·방향미분류 추적 종목은 추가매수(물타기) 금지
        t0 = time.monotonic()
        cur, high, low_p, open_p, acml_vol = get_nh_quote_full(code)
        if time.monotonic() - t0 > MAX_DATA_DELAY_SEC:
            if quote_failure_should_stop(code, "시세 응답 지연"):
                break
            continue
        if not (is_valid_price(cur) and is_valid_price(high)) or cur > high:
            # 시세가 NaN·0이거나 고가가 현재가보다 낮은 비정상 응답으로는 진입 판단을 하지 않는다
            if quote_failure_should_stop(code, f"시세 비정상(cur={cur!r}, high={high!r})"):
                break
            continue
        note_quote_success()   # 보유 0개여도 스캔 루프에서 실패 카운터가 초기화/누적된다
        # 거대 매도벽 회피(2026-12-01): 매도 1~5호가 잔량 > 매수 1~5호가 잔량 × 3.0 이면 진입 스킵.
        #  바로 위 get_nh_quote_full의 현재가 응답에 실린 잔량을 쓰므로 추가 호출 없음.
        #  잔량을 모르면(응답에 필드 없음) 경고 1시간 1회 후 기존 필터로 진행(진입 차단 아님).
        wall = is_sell_wall_nh(code)
        if wall is None:
            if (time.time() - float(_SELL_WALL_WARN_TS.get("ts", 0) or 0)) >= 3600:
                print(f"[매도벽미확인] {code} 현재가 응답에 호가 잔량이 없어 매도벽 판단 불가 → 기존 필터 유지")
                _SELL_WALL_WARN_TS["ts"] = time.time()
        elif wall:
            _ask, _bid = get_nh_depth(code) or (0.0, 0.0)
            print(f"[매도벽회피] {code} 매도1~5호가 {_ask:,.0f}주 > 매수1~5호가 {_bid:,.0f}주 "
                  f"× {SELL_WALL_RATIO:.1f} → 신규 진입 스킵")
            continue
        track = c.get("track", "leader")
        track_id = TRACK_B if normalize_track(track) == TRACK_B else TRACK_A   # 3순위: A=주도눌림, B=하락반등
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
            # 트랙 A는 당일 평균 단가(VWAP) 위에서만 진입(2026-12-01). 계산 불가 시 경고 후 기존 필터 유지.
            vwap = get_intraday_vwap_nh(code)
            if vwap is None:
                print(f"[VWAP미확인] {code} 당일 분봉 VWAP 계산 불가 → 기존 필터로 진행(진입 차단 아님)")
            elif cur < vwap:
                print(f"[VWAP아래] {code} 현재 {cur:,} < VWAP {vwap:,.0f} ({((cur - vwap) / vwap) * 100:+.2f}%) → 트랙 A 진입 보류")
                _prev_scan_prices[code] = (cur, time.time())
                continue
            # 트랙 A는 거래량 '눌림 수축 → 반등 재증가'까지 확인한다(2026-12-01).
            if not is_bounce_confirmed(code, cur, pullback_volume=True):
                continue
            # 예수금(DRY_RUN에서는 모의 예수금)을 넘지 않게 매수 금액 계산
            budget = min(MAX_BUDGET_PER_STOCK, max(0, available_cash - MIN_CASH_RESERVE_KRW))
            tag_desc = f"고점대비 {from_high_pct:.2f}% 눌림"
            reason_tag = f"눌림 {from_high_pct:.2f}%"
        adaptive_scale, adaptive_label = get_adaptive_scale(track_id)
        # 지시서 5: base_cap(종목당 한도)과 risk_budget_cap(시드×허용손실÷손절폭+비용+슬리피지) 중 작은 값에
        # 적응 배수를 '한 번만' 곱한다(이중 축소 방지). 트랙별 기록만 본다(3순위).
        base_cap = int(budget)
        effective_cap = int(min(base_cap, int(risk_based_budget(cur))) * adaptive_scale)
        budget = effective_cap
        tag_desc = f"{tag_desc} · Track={track_id} {adaptive_label} (한도 {effective_cap:,}원)"
        # 1순위 동시위험 한도: 보유+미체결 매수 총예상손실이 시드의 2.5%(41,500원)를 넘으면 신규 매수 차단
        existing_risk = concurrent_risk_krw(managed_holdings)
        new_risk = effective_cap * (risk_per_position_pct() / 100.0)
        risk_cap = total_risk_limit_krw()
        if existing_risk + new_risk > risk_cap + 1e-6:
            print(f"[동시위험한도] 보유+미체결 총예상손실 {existing_risk:,.0f}원 + 신규 {new_risk:,.0f}원 > "
                  f"시드 {MAX_TOTAL_RISK_PCT:.1f}% 한도 {risk_cap:,.0f}원 → {code} 신규 매수 스킵")
            continue
        qty = int(budget // cur)
        if qty < MIN_SHARES_PER_TRADE:
            print(f"[최소수량] {c.get('name', code)}({code}) 예산 {budget:,}원 ÷ {cur:,}원 = {qty}주 "
                  f"< {MIN_SHARES_PER_TRADE}주 → 스킵(절반 익절 불가·고가주)")
            continue
        # 매정 트레이더 전략 필터: 확정봉 Zero Lag MACD 모멘텀 + ATR(14) 기반 1차 익절 기준 확정
        ok_entry, tp1_pct, macd_note = entry_strategy_check_nh(code, cur)
        if not ok_entry:
            continue
        # VI(변동성완화장치)·정리매매 종목은 신규 매수 제외(2026-12-01). 단일가매매 구간 진입은 미체결·중복주문 위험이 크다.
        #  실제 응답(UNT)의 vi_type_code·sltr_yn만 보고, 필드가 없거나 조회 실패면 신규 진입을 막는다([VI미확인차단], fail-closed).
        #  2026-12-02 원석님 승인(제미나이 검증): 모의투자(USE_MOCK=True)는 VI 조회가 막혀 늘 unknown이 나므로
        #   이 차단이 모든 매수를 막는다 → 모의는 통과(실전 USE_MOCK=False는 종전대로 fail-closed 차단).
        vi = check_vi_halt_nh(code)
        if vi["halted"]:
            print(f"[VI발동제외] {c.get('name', code)}({code}) {vi['note']} → 신규 매수 스킵(보유 감시·매도는 정상)")
            continue
        if USE_MOCK and vi["unknown"]:
            # 모의투자에서만 보이는 경고(실전은 아래 fail-closed 차단). 로그 폭주를 막기 위해 종목별 간격을 둔다.
            now_ts = time.time()
            if now_ts - float(_VI_WARN_BY_CODE.get(code, 0) or 0) >= VI_UNKNOWN_LOG_INTERVAL_SEC:
                print(f"[VI미확인-모의통과] {c.get('name', code)}({code}) {vi['note']} → "
                      f"모의투자(USE_MOCK)이므로 신규 매수 진행(실전은 fail-closed 차단)")
                _VI_WARN_BY_CODE[code] = now_ts
        if (not USE_MOCK) and vi["unknown"]:
            # 2026-12-02 챗GPT 지적: VI 상태를 확인하지 못하면 신규 진입을 막는다(fail-closed).
            #  매도·손절·트레일링은 monitor_positions가 별도로 돌므로 이 차단과 무관하게 계속된다.
            now_ts = time.time()
            _VI_WARN_TS["ts"] = now_ts
            if len(_VI_WARN_BY_CODE) >= VI_UNKNOWN_LOG_MAX_CODES:
                for k, ts in list(_VI_WARN_BY_CODE.items()):
                    if now_ts - float(ts or 0) >= VI_UNKNOWN_LOG_INTERVAL_SEC:
                        _VI_WARN_BY_CODE.pop(k, None)
                if len(_VI_WARN_BY_CODE) >= VI_UNKNOWN_LOG_MAX_CODES:
                    _VI_WARN_BY_CODE.clear()
            if now_ts - float(_VI_WARN_BY_CODE.get(code, 0) or 0) >= VI_UNKNOWN_LOG_INTERVAL_SEC:
                print(f"[VI미확인차단] {c.get('name', code)}({code}) {vi['note']} → 신규 매수 스킵"
                      f"(fail-closed·보유 감시·매도는 정상)")
                _VI_WARN_BY_CODE[code] = now_ts
            continue
        st = trailing_state.setdefault(code, {"half_sold": False, "trailing_active": False, "peak_pnl": -999.0})
        st["tp1_pct"] = float(tp1_pct)
        # 3순위·2순위: 트랙 기록·진입일(익일 갭 손절 판단)·진입시각(청산요약 보유시간)·종목명(청산요약)
        st["track"] = track_id
        st["entry_day"] = today_str_now()
        st["entered_at"] = time.time()
        st["name"] = str(c.get("name") or "")
        tag_desc = f"{tag_desc} · 1차익절 {tp1_pct:.2f}%(ATR)"
        print(f"⚡ [스캔포착] {c['name']}({code}) {tag_desc} [ZLMACD {macd_note}] -> {qty}주 매수")
        res = place_order("buy", code, qty, price=cur, reason=reason_tag, ref_price=cur,
                          before_qty=int((all_holdings.get(code) or {}).get("qty", 0) or 0))
        if res["accepted"] or res.get("uncertain"):
            daily_buys += 1
            bought += 1
            spent = res["filled_qty"] * (res["fill_price"] or cur)
            if spent <= 0:
                spent = qty * cur   # 미체결·불확실 예약분도 예수금에서 빼 둔다
            available_cash = max(0, available_cash - int(spent))
            if count_open_positions(managed_holdings) >= MAX_HOLDINGS:
                print(f"[한도] 매수 접수 후 보유+미체결 예약이 {MAX_HOLDINGS}종목 도달"
                      f"(봇 단타 관리 기준·수동 장기 보유주 제외) → 즉시 중단")
                break
    return bought


_instance_lock_fd = None
_lock_fd = None      # run_bot()이 잡은 잠금 파일 객체(참조 유지용)


def state_file_path() -> str:
    """상태 파일 경로(테스트·수동 지정 반영). 잠금 파일 이름도 이 경로에서 만든다."""
    return str(STATE_FILE)


def lock_file_path(lock_path: str = None) -> str:
    """단일 실행 잠금 파일 경로. 명시 경로 우선, 없으면 LOCK_FILE, 그것도 없으면 상태파일+'.lock'."""
    if lock_path:
        return str(lock_path)
    path = str(LOCK_FILE or "")
    if not path:
        path = f"{state_file_path()}.lock"
    return path


def acquire_single_instance_lock(lock_path: str = None):
    """동일 NH 봇 중복 실행을 막는 파일 잠금(fcntl.flock).

    성공하면 잠금 파일 객체(fd)를 돌려준다(호출부가 참조를 유지해야 GC로 닫히지 않는다).
    실패하면 None(→ run_bot 종료). fcntl 미지원 환경은 None 대신 True.
    """
    global _instance_lock_fd
    try:
        import fcntl
    except ImportError:
        print("[중복실행방지] fcntl 미지원 환경(Windows) → 파일 잠금 생략")
        return True
    path = lock_file_path(lock_path)
    parent = os.path.dirname(path)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except Exception as e:
            print(f"[중복실행방지] 잠금 디렉터리 생성 실패({e}) → 안전을 위해 종료합니다: {parent}")
            return None
    try:
        fd = open(path, "w", encoding="utf-8")
    except Exception as e:
        print(f"[중복실행방지] 잠금 파일 열기 실패({e}) → 안전을 위해 종료합니다: {path}")
        return None
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fd.close()
        print(f"[중복실행방지] 이미 다른 NH 봇 인스턴스가 실행 중입니다({path}) → 종료합니다.")
        return None
    fd.write(str(os.getpid()))
    fd.flush()
    _instance_lock_fd = fd
    return fd


def release_single_instance_lock():
    """단일 실행 잠금 해제."""
    global _instance_lock_fd
    fd = _instance_lock_fd
    _instance_lock_fd = None
    if fd is None:
        return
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
    # 지시서 2: run_bot() 최상단에서 단일 인스턴스 잠금을 잡고 참조를 유지한다(중복 실행 원천 차단)
    global _lock_fd
    _lock_fd = acquire_single_instance_lock(f"{state_file_path()}.lock")
    if not _lock_fd:
        return
    try:
        _run_bot_inner()
    finally:
        release_single_instance_lock()


def reset_daily_counters_for_new_day() -> None:
    """날짜(KST)가 바뀔 때 '일일 집계'만 초기화한다(단타+스윙 겸용).

    스윙 보유 상태(trailing_state: half_sold·peak_pnl·trail_floor·tp1_pct·trailing_stop_price)와
    bot_managed_qty는 절대 초기화하지 않는다 — 오버나잇 스윙 종목에 다음 날에도
    손절(-2.5%)·본절 잠금(+0.3%)·트레일링이 그대로 적용돼야 한다.
    """
    global daily_buys, daily_stop_losses, daily_realized_pnl_krw, daily_manual_realized_pnl_krw
    global summary_sent_today, daily_trades
    daily_buys = 0
    daily_stop_losses = 0
    daily_stop_loss_codes.clear()
    daily_realized_pnl_krw = 0.0
    daily_manual_realized_pnl_krw = 0.0
    daily_trades.clear()
    summary_sent_today = False
    print(f"[일일리셋] 일일 집계 초기화(매수·손절·실현손익) — 스윙 보유 상태·봇 관리 수량은 유지"
          f"(현재 스윙 감시 {len(trailing_state)}종목)")


def _run_bot_inner():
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

    today_str = now_kst().strftime("%Y-%m-%d")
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
        # 3순위: 트랙 A·B 승패 기록 복원
        recent_outcomes_a.clear()
        recent_outcomes_a.extend(_restore_outcome_list(saved.get("recent_outcomes_a")))
        recent_outcomes_b.clear()
        recent_outcomes_b.extend(_restore_outcome_list(saved.get("recent_outcomes_b")))
    else:
        daily_buys = 0
        daily_stop_losses = 0
        daily_stop_loss_codes = set()
        daily_realized_pnl_krw = 0.0
        daily_manual_realized_pnl_krw = 0.0
        summary_sent_today = False
        daily_trades = []
        recent_outcomes_a.clear()
        recent_outcomes_b.clear()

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
        parked_buy_orders.clear()
        for k, v in dict(saved.get("parked_buy_orders", {}) or {}).items():
            if isinstance(v, dict) and str(v.get("side") or "buy") == "buy":
                parked_buy_orders[k] = dict(v)
        if parked_buy_orders:
            print(f"[보존매수복원] 재시작 전 보존한 매수 추적 {len(parked_buy_orders)}건 복원: "
                  f"{', '.join(sorted(parked_buy_orders))}")
        unresolved_side_orders.clear()
        for k, v in dict(saved.get("unresolved_side_orders", {}) or {}).items():
            if isinstance(v, dict):
                unresolved_side_orders[k] = dict(v)
        if unresolved_side_orders:
            print(f"[방향미분류복원] 재시작 전 보존한 방향 미분류 추적 {len(unresolved_side_orders)}건 복원"
                  f"(슬롯 점유·재매수 차단 유지): {', '.join(sorted(unresolved_side_orders))}")
    else:
        bot_managed_qty = {}
        trailing_state = {}
        pending_orders.clear()
        unresolved_side_orders.clear()
        last_order_ts.clear()
    if DRY_RUN:
        dry_run_positions = {
            k: {"qty": int(float(v.get("qty", 0))), "avg_price": float(v.get("avg_price", 0))}
            for k, v in dict(saved.get("dry_run_positions", {})).items()
            if isinstance(v, dict) and float(v.get("qty", 0)) > 0
        } if mode_matches else {}
        dry_run_cash = float(saved.get("dry_run_cash", DRY_RUN_START_CASH)) if mode_matches else float(DRY_RUN_START_CASH)
    last_day = now_kst().date()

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
            update_balance_zero_streaks(initial)
            sync_manual_liquidations(initial)   # 지시서 3-3: HTS/MTS 수동 전량매도 → 내부 포지션 정리(누락은 연속 2회 확인)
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
            now = now_kst()
            today = now.date()
            today_str = today.strftime("%Y-%m-%d")
            if today != last_day:
                # 일일 집계만 초기화 — 스윙 보유 상태(trailing_state)·봇 관리 수량은 유지한다
                reset_daily_counters_for_new_day()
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
            update_balance_zero_streaks(holdings)   # 부이 #426: 잔고 목록 누락 연속 횟수 갱신(수동청산은 2회 확인)
            reconcile_pending_orders(holdings)
            reconcile_parked_buy_orders()   # 부이 #310: 매도 때문에 보존한 매수 추적도 계속 대사
            reconcile_unresolved_side_orders()   # 부이 #337-5: side 미분류 보존 추적은 사람이 확인(10분 1회 경고)
            sync_manual_liquidations(holdings)   # 지시서 3-3: 계좌 잔고 0 확인된 봇 보유주 내부 정리

            managed_holdings = {}
            for c, p in holdings.items():
                if c in bot_managed_qty and c not in ignored_codes:
                    # 봇이 산 수량과 실제 계좌 잔고 중 작은 값만 관리 (수동 추가매수 수량 보호)
                    safe_qty = min(p["qty"], bot_managed_qty[c])
                    if safe_qty > 0:
                        managed_holdings[c] = {"qty": safe_qty, "avg_price": p["avg_price"]}

            for c in list(trailing_state.keys()):
                if c in managed_holdings:
                    continue
                if c in pending_orders:
                    # 진입 직후 미체결·매도 미체결 상태 → tp1_pct·peak 등 상태를 지우지 않는다
                    continue
                if c not in holdings and not balance_zero_confirmed(c):
                    # 잔고 응답 누락 1회로 트레일링 상태를 지우지 않는다(부이 #426)
                    continue
                del trailing_state[c]
            for c in list(bot_managed_qty.keys()):
                if c not in holdings and not is_order_pending(c) and balance_zero_confirmed(c):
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
            _reset_balance_zero_streaks(f"NH API 오류: {e}")
            print(f"[NH API 오류 ({consecutive_errors}회)] {e}")
        except Exception as e:
            consecutive_errors += 1
            _reset_balance_zero_streaks(f"잔고·조회 오류: {e}")
            print(f"[오류 ({consecutive_errors}회)] {e}")

        if consecutive_errors >= 10:
            print("[안전대기] 연속 오류 10회 초과로 5분간 대기합니다.")
            time.sleep(300)
            consecutive_errors = 0
        else:
            time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    run_bot()
