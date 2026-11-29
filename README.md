# 🏢 Wonseok Office — 원석님 전용 오피스 대시보드

`Stella Office` 예시를 참고해 만든 **단일 파일 인터랙티브 오피스 대시보드**입니다.
`index.html` 하나만 열면 그대로 동작합니다(인터넷·CDN·서버 필요 없음).

```
wonseok_office/
├─ index.html                 ← 이 파일 하나로 완결 (열어서 사용)
├─ assets/
│  ├─ office_scene.svg        ← 아이소메트릭 오피스 일러스트(생성물, 참고용 원본)
│  └─ office_preview.png      ← 그림만 뽑은 미리보기 이미지(1740×1400)
└─ tools/                     ← 다시 만들 때 쓰는 스크립트
   ├─ gen_office_svg.py       · SVG 생성기 (좌표·색·가구 배치)
   ├─ build_page.py           · 템플릿 + SVG + 핀 좌표 → index.html
   ├─ index.template.html     · 화면 템플릿(HTML/CSS/JS 원본)
   ├─ pin_positions.json      · 5개 파트 핀 좌표(%)
   ├─ preview_pins.py         · 핀 라벨 겹침 확인용 미리보기
   └─ verify_page.py          · 로컬 검증(구조·문법·참조·민감정보)
```

## 쓰는 법

1. `index.html`을 브라우저로 연다(PC·폰 모두 가능).
2. 위 탭 **오피스 / 회의실 / 작업실 / 현황 / 메모** 로 화면이 바뀐다.
3. 오피스 맵의 핀(지휘실·가양 퀵샵실·코끼리시트실·트레이딩 룸·라운지)을 누르면
   오른쪽(모바일은 아래) 카드에 **지금 상황 / 다음 할 일**이 열린다.
4. `모션 ON/OFF` 칩으로 펄스·전환 애니메이션을 끌 수 있다.
5. `메모` 탭은 **피클 공유 메모(GitHub Issues)**와 **개인 메모(localStorage)** 두 칸으로 나뉜다.
   공유 메모는 `brnrw56c5y-jpg/wonseok-office`의 열린 이슈를 불러오고, 제목·내용을 적고
   `피클에게 메모 남기기`를 누르면 GitHub 작성 화면이 열린다(Create 한 번이면 등록).
   개인 메모는 기존처럼 이 브라우저에만 저장된다(체크·삭제·완료 정리 가능).

## 오피스 그림을 사진(PNG)으로 바꾸고 싶을 때

`assets/office_bg.png` 파일을 넣으면 페이지가 자동으로 그 그림을 씁니다.
(파일이 없으면 내장 SVG 일러스트가 그대로 보입니다. `index.html`은 고칠 필요 없음)

- 권장 비율: **870 : 700** (가로:세로). 다른 비율이어도 잘리지 않고 맞춰 들어갑니다.
- 핀 위치는 `tools/pin_positions.json` 값(그림 기준 %)으로 잡혀 있어서,
  새 그림의 가구 위치가 많이 다르면 이 값만 조정하면 됩니다.

## 수정 후 다시 빌드

```bash
python3 wonseok_office/tools/gen_office_svg.py   # 그림 다시 그리기(선택)
python3 wonseok_office/tools/build_page.py       # index.html 재생성
python3 wonseok_office/tools/verify_page.py      # 로컬 검증
```

## 3중 검수 결과 (2026-11-29)

| 구분 | 확인 내용 | 결과 |
|---|---|---|
| ① 보안·개인정보 | 전화번호·주민번호·이메일·계좌·차량번호 패턴 자동 스캔, 회사명/브랜드/전시장 표기 0건 | 0건 ✅ |
| ② 동작·구조 | HTML 파싱, 인라인 SVG XML 파싱, JS 문법(esprima), JS가 찾는 id 19개 존재, 핀 5개 ↔ 파트 데이터 일치, 탭 5개 | 오류 0 ✅ |
| ③ 화면·반응형 | 390px에서 탭 282px(여유 358px), 칩 1줄, 핀 라벨 겹침 0건, 데스크톱 2단(맵+상세) | 통과 ✅ |

검증 스크립트 출력: `python3 wonseok_office/tools/verify_page.py` → `✅ 문제 0건`

## 참고

- 이 페이지는 **정적 화면**입니다. 숫자는 2026-11-29 12:00에 피클이 확인한 값이고,
  자동으로 실시간 갱신되지 않습니다(매매·결제·출금은 대표님 손으로만).
- 민감정보(차량번호·동료 실명·계좌·연락처 등)는 넣지 않았습니다.
- 공유 메모는 **공개 저장소**의 이슈로 올라가므로 비밀번호·계좌·고객정보는 적지 않습니다.
- 3D 오피스 사진은 `images` 생성이 `rate_limited`로 막혀 **1회 시도 후 SVG로 직접 제작**했습니다.
