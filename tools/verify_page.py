#!/usr/bin/env python3
"""index.html 로컬 검증 — 브라우저 없이 구조·문법·참조를 점검한다.

검사 항목 (3중 검수: ① 보안/개인정보 ② 동작·구조 ③ 화면·반응형)
 1) HTML 파싱(태그 균형) 및 중복 id
 2) 3D 클레이 배경 이미지 참조 · 파일 존재 · 지도 비율 일치
 3) <script> 자바스크립트 문법(esprima)
 4) JS 가 참조하는 id/element 가 HTML 에 실제로 있는지
 원칙: 정적 3D 클레이 오피스 — 움직이는 캐릭터 SVG·애니메이션·회의실 모이기·모션 토글이 없어야 한다.
 5) 핀 13개(자리 9 + 구역 4) ↔ PARTS 키 일치, 좌표 범위, 라벨
 6) 캐릭터 SVG·키프레임·회의실·모션 장치가 남아 있지 않은지
 7) AI 비서실 팀 자리 타일 8개 ↔ 자리 핀 일치
 8) 역할 최종본(큐=서버랙·코드 검증 / 키링=자료실·문서) 반영 여부
 9) 무대 크게 보기·모바일 풀폭 등 유지해야 할 장치
10) 현황 숫자 최신 기준(KDP·유페어퍼·크몽·스톡) 일치
11) 민감정보 패턴(전화번호·주민번호·계좌·차량번호·이메일) 0건
12) 외부 리소스(CDN) 의존 0건
13) 📡 실시간 봇 관제 패널(토글·8봇·보유·이유 노트·1분 자동 갱신)
14) data/bot_status.json — 봇 8개 · 계좌/키/원금 0건
"""

import io
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

from lxml import html as LH

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
PATH = os.path.join(ROOT, "index.html")
BG_REL = "assets/office_bg_engineering.png"

MATE_KEYS = {"hq", "queue", "kiring", "gemini", "bui", "hark", "instinct", "throne", "poly"}
ROOM_KEYS = {"gayang", "kmong", "trading", "lounge"}

problems = []
notes = []


def check(cond, msg):
    if not cond:
        problems.append(msg)


def main():
    src = open(PATH, encoding="utf-8").read()

    # 1) HTML 파싱
    try:
        doc = LH.parse(io.StringIO(src))
        root = doc.getroot()
    except Exception as e:  # noqa
        problems.append("HTML 파싱 실패: %s" % e)
        return report()

    ids = [el.get("id") for el in root.iter() if el.get("id")]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    check(not dup, "중복 id: %s" % dup)
    notes.append("요소 id %d개" % len(ids))

    # 2) 배경 이미지
    imgs = [el for el in root.iter("img")]
    check(len(imgs) == 1, "배경 이미지(img)가 1개가 아님: %d" % len(imgs))
    if imgs:
        im = imgs[0]
        src_rel = im.get("src") or ""
        check(src_rel == BG_REL, "배경 이미지 경로가 %s 가 아님: %s" % (BG_REL, src_rel))
        check(not src_rel.startswith(("http://", "https://", "//")), "배경 이미지가 외부 URL")
        check(im.get("alt"), "배경 이미지 alt 없음")
        bg_path = os.path.join(ROOT, src_rel)
        check(os.path.isfile(bg_path), "배경 이미지 파일 없음: %s" % bg_path)
        if os.path.isfile(bg_path):
            try:
                from PIL import Image
                w, h = Image.open(bg_path).size
                m = re.search(r"\.map::after\{[^}]*padding-top:([\d.]+)%", src)
                check(bool(m), ".map 비율(padding-top) 규칙 없음")
                if m:
                    css_ratio = float(m.group(1))
                    img_ratio = h / w * 100
                    check(abs(css_ratio - img_ratio) < 0.6,
                          "지도 비율(%.2f%%)과 이미지 비율(%.2f%%) 불일치" % (css_ratio, img_ratio))
                    notes.append("배경 %dx%d · 지도 비율 %.1f%%" % (w, h, css_ratio))
            except ImportError:
                notes.append("PIL 없음 → 이미지 크기 검사 건너뜀")

    # 3) JS 문법
    scripts = [el for el in root.iter("script") if el.text and el.text.strip()]
    check(len(scripts) == 1, "script 블록이 1개가 아님")
    js = scripts[0].text if scripts else ""
    try:
        import esprima
        esprima.parseScript(js)
        notes.append("JS 문법 정상 (%d bytes)" % len(js))
    except ImportError:
        notes.append("esprima 없음 → JS 문법 검사 건너뜀")
    except Exception as e:  # noqa
        problems.append("JS 문법 오류: %s" % e)

    # 4) JS → DOM 참조
    used = set(re.findall(r'\$\("#([A-Za-z0-9_\-]+)"\)', js))
    used |= set(re.findall(r'getElementById\("([A-Za-z0-9_\-]+)"\)', js))
    missing = sorted(u for u in used if u not in ids)
    check(not missing, "JS 가 찾는 id 가 HTML 에 없음: %s" % missing)
    notes.append("JS 참조 id %d개 확인" % len(used))

    # 5) 핀 13개 (자리 9 + 구역 4)
    pins = root.xpath('//button[contains(@class,"pin")]')
    keys = [p.get("data-part") for p in pins]
    check(len(pins) == 13, "핀 13개가 아님: %d" % len(pins))
    check(len(set(keys)) == len(keys), "핀 data-part 중복: %s" % keys)
    mates = [p for p in pins if "pin--mate" in (p.get("class") or "")]
    rooms = [p for p in pins if "pin--mate" not in (p.get("class") or "")]
    check(len(mates) == 9, "자리 핀(pin--mate) 9개가 아님: %d" % len(mates))
    check(len(rooms) == 4, "구역 핀 4개가 아님: %d" % len(rooms))
    check({p.get("data-part") for p in mates} == MATE_KEYS,
          "자리 핀 키 불일치: %s" % sorted({p.get("data-part") for p in mates} ^ MATE_KEYS))
    check({p.get("data-part") for p in rooms} == ROOM_KEYS,
          "공간 핀 키 불일치: %s" % sorted({p.get("data-part") for p in rooms} ^ ROOM_KEYS))
    part_keys = set(re.findall(r'^\s{4}([a-z]+): \{', js, re.M))
    check(set(keys) <= part_keys, "핀 키가 PARTS 에 없음: %s" % sorted(set(keys) - part_keys))
    for p in pins:
        key = p.get("data-part")
        st = p.get("style") or ""
        m = re.match(r"left:([\d.]+)%;top:([\d.]+)%", st)
        if not m:
            problems.append("핀 좌표 형식 이상(%s): %s" % (key, st))
            continue
        l, t = float(m.group(1)), float(m.group(2))
        check(0 < l < 100 and 0 < t < 100, "핀 좌표 범위 밖(%s): %s" % (key, st))
        label = p.xpath('.//span[contains(@class,"pin-name")]')
        check(bool(label) and "".join(label[0].itertext()).strip() != "", "핀 라벨 비어 있음(%s)" % key)
        check(bool(p.get("aria-label")), "핀 aria-label 없음(%s)" % key)
        if "pin--mate" in (p.get("class") or ""):
            check(bool(p.xpath('.//span[contains(@class,"mate-ava")]')), "자리 핀 얼굴(mate-ava) 없음(%s)" % key)
    notes.append("핀 13개 — 자리 9(피클·큐·키링·제미나이·부이·하크·인스팅트·쓰론·폴리) + 구역 4(코끼리시트실·가양 퀵샵실·트레이딩 룸·휴게 라운지)")

    # 6) 캐릭터·애니메이션·회의실·모션 장치 제거 확인
    check(not root.xpath('//*[contains(@class,"char")]'), "캐릭터 요소(class=char…)가 남아 있음")
    check(not root.xpath("//svg"), "인라인 SVG 가 남아 있음")
    for kf in ("charBreath", "charBlink", "charJump", "charTwinkle", "char-spark"):
        check(kf not in src, "캐릭터 애니메이션 흔적(%s)이 남아 있음" % kf)
    for gone in ("data-meet=", "data-seat=", "is-meeting", "meet-glow", "meet-flag",
                 "meetToggle", "motionChip", "no-motion", "char-tag", "char-bubble", "is-jump"):
        check(gone not in src, "제거해야 할 장치가 남아 있음: %s" % gone)
    notes.append("움직이는 캐릭터·애니메이션·회의실 모이기·모션 토글 없음 (정적)")

    # 7) AI 비서실 팀 타일 ↔ 자리 핀
    tiles = root.xpath('//button[contains(@class,"team-tile")]')
    check(len(tiles) == 9, "팀 자리 타일 9개가 아님: %d" % len(tiles))
    tile_keys = [t.get("data-part") for t in tiles]
    check(len(set(tile_keys)) == len(tile_keys), "팀 자리 타일 data-part 중복: %s" % tile_keys)
    check(set(tile_keys) == MATE_KEYS, "팀 타일 키 불일치: %s" % sorted(set(tile_keys) ^ MATE_KEYS))
    notes.append("팀 자리 타일 9개 · 자리 핀 9개 일치")

    # 8) 역할 최종본 (큐 ↔ 키링 교체 반영)
    def part(block, field):
        m = re.search(r"\n    %s: \{(.*?)\n    \}," % block, js, re.S)
        if not m:
            return ""
        f = re.search(r'%s: "([^"]*)"' % field, m.group(1))
        return f.group(1) if f else ""

    q_role = part("queue", "role")
    k_role = part("kiring", "role")
    check("서버" in q_role and "코드" in q_role, "큐 역할이 '코드·서버 검증'이 아님: %s" % q_role)
    check("문서" in k_role, "키링 역할이 '스킬·문서 정리'가 아님: %s" % k_role)
    q_tile = "".join(tiles[tile_keys.index("queue")].itertext()) if "queue" in tile_keys else ""
    k_tile = "".join(tiles[tile_keys.index("kiring")].itertext()) if "kiring" in tile_keys else ""
    check("서버랙" in q_tile, "큐 팀 타일에 'A2 서버랙' 없음: %s" % q_tile[:60])
    check("자료실" in k_tile, "키링 팀 타일에 'A3 자료실' 없음: %s" % k_tile[:60])
    check("서버랙" in js[js.find("    queue: {"):js.find("    gemini: {")], "큐 PARTS 에 서버랙 표기 없음")
    check("자료실" in js[js.find("    kiring: {"):js.find("    gemini: {")], "키링 PARTS 에 자료실 표기 없음")
    # 신규 3명 역할 — 외부 검증 파트너
    h_role = part("hark", "role")
    i_role = part("instinct", "role")
    t_role = part("throne", "role")
    check("퀀트" in h_role and "백테스트" in h_role, "하크 역할이 '퀀트 감사·OOS 백테스트'가 아님: %s" % h_role)
    check("아키텍트" in i_role, "인스팅트 역할이 '시스템 아키텍트'가 아님: %s" % i_role)
    check("애널리스트" in t_role, "쓰론 역할이 '투자 애널리스트'가 아님: %s" % t_role)
    for key in ("hark", "instinct", "throne"):
        tile_txt = "".join(tiles[tile_keys.index(key)].itertext()) if key in tile_keys else ""
        check("자리 A" in tile_txt, "%s 팀 타일에 자리 표기 없음: %s" % (key, tile_txt[:60]))
    notes.append("역할 최종본 확인 — 큐=코드·서버·보안 검증(A2 서버랙) / 키링=스킬·문서·체크리스트(A3 자료실)")
    notes.append("신규 3명 확인 — 하크(퀀트 감사·OOS 백테스트) · 인스팅트(시스템 아키텍트) · 쓰론(투자 애널리스트)")
    # 9명 전원 카드에 '강점' 표기
    for key in sorted(MATE_KEYS):
        check(bool(part(key, "power")), "%s 카드에 강점(power) 없음" % key)
    check("맥락" in part("bui", "power"), "부이 강점에 '맥락 기억' 없음: %s" % part("bui", "power"))
    check("공시" in part("throne", "power"), "쓰론 강점에 '공시·재무' 없음: %s" % part("throne", "power"))
    check("과최적화" in part("hark", "role"), "하크 역할에 '과최적화 차단' 없음: %s" % part("hark", "role"))
    notes.append("9명 강점(power) 표기 확인 · 부이=맥락 기억 · 쓰론=공시/재무 · 폴리=이슈 요약·팩트체크")

    # 9) 유지해야 할 장치
    check(root.xpath('//button[@id="stageBig"]'), "무대 크게 버튼 없음")
    check(root.xpath('//button[@id="stageClose"]'), "무대 닫기 버튼 없음")
    check(".map-card.is-big" in src, "무대 크게 보기 규칙 없음")
    check("position:fixed" in src and "is-stagebig" in src, "전체화면 무대 스타일 없음")
    check("max-width:520px" in src and "margin-left:-16px" in src, "모바일 풀폭 규칙 없음")
    check(".pin--mate" in src, "자리 핀 스타일 없음")
    notes.append("무대 크게 보기 · 모바일 풀폭 유지")

    # 10) 현황 숫자 최신 기준
    must = [
        ("KDP 총 8권", "<b>8</b><i>권 · Live 7 / In review 1</i>"),
        ("KDP 공룡 12/06 예약", "공룡 색칠책 · 12/06 등록 예약"),
        ("유페이퍼 4권 3/1", "권 · 승인·판매 3 · 검수 대기 1"),
        ("크몽 24건 12/12", "건 · 판매중 12 · 승인 전 12"),
        ("미리캔버스 15종 심사", "15종 심사 대기"),
        ("어도비 15종 업로드", "15종 업로드 완료"),
        ("어도비 정산 대기", "정산 수단 연결 대기"),
        ("트레이딩 8종 실전 2 모의 6", "봇 · 실전 2 / 모의 6"),
    ]
    for name, needle in must:
        check(needle in src, "현황 숫자 누락/불일치: %s → '%s'" % (name, needle))
    # 실전/모의 봇 이름도 VM 기준(실전=NH 아침픽·업비트 4시간 스윙)
    check("<b>NH 아침픽·업비트 4시간 스윙은 실전</b>" in src,
          "실전 봇 표기가 VM 기준(NH 아침픽·업비트 4시간 스윙)이 아님")
    check("<b>NH 스윙·아침픽 모의·ETF 단타·리드-래그 스캘퍼·미장 RSI2·안전자산 로테이션 6종은 모의</b>" in src,
          "모의 6종 표기가 VM 기준이 아님")
    check("NH 스윙은 실전" not in src and "4시간봉은 모의" not in src,
          "옛 표기(NH 스윙=실전 / 업비트 4시간=모의)가 남아 있음")
    for old in ("Live 4", "승인 대기 17", "판매중 6 · ", "판매중 11 · 승인 전 9", "권 · 승인·판매개시 2", "3전 3승", "파마리서치 1주"):
        check(old not in src, "옛 표기(%s)가 남아 있음" % old)
    notes.append("현황 숫자 최신 기준 반영 — KDP 8(7/1) · 유페이퍼 4(3/1) · 크몽 24(12/12) · 스톡 15×2 · 봇 8(실전 2/모의 6)")
    notes.append("봇 실전/모의 표기 VM 기준 — 실전: NH 아침픽·업비트 4시간 스윙 / 모의: NH 스윙·아침픽 모의·ETF 단타·리드-래그·미장 RSI2·안전자산")

    # 11) 민감정보 패턴
    patterns = {
        "휴대전화": r"01[016789][-.\s]?\d{3,4}[-.\s]?\d{4}",
        "주민등록번호": r"\d{6}\s?-?\s?[1-4]\d{6}",
        "이메일": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
        "계좌번호(10자리+)": r"(?<!\d)\d{10,16}(?!\d)",
        "차량번호": r"\d{2,3}\s?[가-힣]\s?\d{4}",
    }
    for name, pat in patterns.items():
        hits = re.findall(pat, src)
        if hits:
            problems.append("민감정보 의심(%s): %s" % (name, hits[:5]))
    check("도이치" not in src, "회사명(도이치) 노출")
    check("BMW" not in src, "브랜드(BMW) 노출")
    check("가양전시장" not in src, "전시장 표기 노출")
    notes.append("민감정보 0건 · 회사명/브랜드/전시장 표기 0건")

    # 12) 외부 리소스 로드 0건 / 링크(a)는 의도된 GitHub 링크만
    loads = []
    for el in root.iter():
        tag = el.tag if isinstance(el.tag, str) else ""
        if tag in ("img", "script", "iframe", "source", "video", "audio", "embed", "object"):
            for attr in ("src", "data"):
                v = (el.get(attr) or "").strip()
                if v.startswith(("http://", "https://", "//")):
                    loads.append((tag, v))
        elif tag == "link":
            rel = (el.get("rel") or "").lower()
            href = (el.get("href") or "").strip()
            if rel in ("stylesheet", "preload", "icon", "manifest", "modulepreload") and href.startswith(("http", "//")):
                loads.append((tag, href))
    check(not loads, "외부 리소스 로드: %s" % loads[:3])
    links = [el.get("href") for el in root.iter("a") if (el.get("href") or "").startswith(("http://", "https://"))]
    bad_links = [u for u in links if not u.startswith("https://github.com/brnrw56c5y-jpg/wonseok-office")]
    check(not bad_links, "예상 밖 외부 링크: %s" % bad_links[:3])
    check("@import" not in src, "CSS @import 사용")
    notes.append("외부 리소스 의존 없음 · GitHub 링크 %d개" % len(links))

    # 13) 반응형/접근성 기본
    check('name="viewport"' in src, "viewport 메타 없음")
    check("prefers-reduced-motion" in src, "reduced-motion 대응 없음")
    check(src.count('role="tabpanel"') == 5, "tabpanel 5개 아님")
    check(src.count('class="tab') >= 5, "탭 버튼 부족")
    check(src.count('aria-pressed=') >= 10, "aria-pressed 상태 표시 부족")

    # 14) 📡 실시간 봇 관제 패널
    check(bool(root.xpath('//section[@id="botwatch"]')), "실시간 봇 관제 패널 없음")
    check("data/bot_status.json" in src, "관제 데이터 경로(data/bot_status.json) 없음")
    check(bool(root.xpath('//button[@id="bwToggle"]')), "관제 패널 토글 버튼 없음")
    check(bool(root.xpath('//button[@id="bwJump"]')), "관제 바로가기 칩 없음")
    for bid in ("bwBody", "bwMeta", "bwStrip", "bwGrid", "bwHold", "bwEvents", "bwNotes", "bwFoot"):
        check(bool(root.xpath('//*[@id="%s"]' % bid)), "관제 패널 요소 없음: %s" % bid)
    check(not root.xpath('//*[@id="botwatch"]//svg'), "관제 패널에 인라인 SVG")
    check("setInterval(bwLoad" in src, "관제 자동 갱신(1분) 없음")
    notes.append("실시간 봇 관제 패널 — 8봇·보유 수익률·최근 매수/손절·이유 노트 + 1분 자동 갱신")

    # 14-2) AI 팀원 작업 현황 (공개해도 되는 문구)
    team_lines = root.xpath('//*[contains(@class,"team-now")]')
    check(len(team_lines) == 9, "팀 작업현황 줄(.team-now) 9개 아님: %d" % len(team_lines))
    check({el.get("data-team") for el in team_lines} == MATE_KEYS,
          "팀 작업현황 data-team 불일치: %s" % sorted({el.get("data-team") for el in team_lines} ^ MATE_KEYS))
    check("renderTeam(" in js, "팀 작업현황 렌더 함수 없음")
    check("d.team" in js, "bot_status.json 의 team 을 읽지 않음")
    check(bool(root.xpath('//*[@id="teamAsOf"]')), "팀 작업현황 기준시각 자리 없음")
    notes.append("AI 팀원 작업현황 9명 — 자리 핀·타일·상세 카드에 표시(손익·종목 0건)")

    # 15) data/bot_status.json 공개 배포 점검 (계좌·키·원금 금지)
    dpath = os.path.join(ROOT, "data", "bot_status.json")
    if os.path.isfile(dpath):
        try:
            with open(dpath, encoding="utf-8") as f:
                bd = json.load(f)
        except Exception as e:  # noqa
            problems.append("bot_status.json 파싱 실패: %s" % e)
            bd = None
        if isinstance(bd, dict):
            txt = json.dumps(bd, ensure_ascii=False)
            for name, pat in patterns.items():
                hits = re.findall(pat, txt)
                if hits:
                    problems.append("bot_status.json 민감정보 의심(%s): %s" % (name, hits[:3]))
            for key in ("account", "api_key", "secret", "app_key", "seed_krw"):
                check('"%s"' % key not in txt.lower(), "bot_status.json 금지 키: %s" % key)
            nb = len(bd.get("bots") or [])
            check(nb == 8, "bot_status.json 봇 8개 아님: %d" % nb)
            # 실전/모의 표기는 오라클 VM systemd 유닛의 DRY_RUN 환경값 기준(2026-12-06)과
            # 똑같아야 한다 — 예전에 스윙/4시간 표기가 뒤바뀌어 있던 것을 되돌리지 않게 고정.
            expect_modes = {
                "NH 아침픽": "LIVE", "업비트 4시간 스윙": "LIVE",
                "NH 스윙": "DRY", "아침픽 모의": "DRY", "ETF 단타": "DRY",
                "리드-래그 스캘퍼": "DRY", "미장 RSI2": "DRY", "안전자산 로테이션": "DRY",
            }
            got_modes = {b.get("label"): b.get("mode") for b in bd.get("bots") or []}
            diff = sorted(set(got_modes.items()) ^ set(expect_modes.items()))
            check(not diff, "봇 실전/모의 표기가 VM 기준과 다름: %s" % diff)
            check(sum(1 for v in got_modes.values() if v == "LIVE") == 2,
                  "실전 표기 봇이 2종이 아님: %s" % got_modes)
            team = bd.get("team") or {}
            members = team.get("members") or []
            check(len(members) == 9, "bot_status.json 팀 작업현황 9명 아님: %d" % len(members))
            check({m.get("id") for m in members} == MATE_KEYS,
                  "팀 작업현황 id 불일치: %s" % sorted({m.get("id") for m in members} ^ MATE_KEYS))
            for m in members:
                check(bool(str(m.get("task") or "").strip()),
                      "팀 작업현황 task 비어 있음: %s" % m.get("id"))
                check(m.get("state") in ("working", "done", "waiting"),
                      "팀 작업현황 state 이상(%s): %s" % (m.get("id"), m.get("state")))
            check(bool(str(team.get("as_of") or "").strip()), "팀 작업현황 기준시각(as_of) 없음")
            notes.append("bot_status.json — 봇 %d개 · 팀 작업현황 %d명 · 민감정보 0건" % (nb, len(members)))
    else:
        notes.append("bot_status.json 없음(동기화 전)")

    report()


def report():
    print("── 검사 노트 ──")
    for n in notes:
        print(" ·", n)
    if problems:
        print("\n── 문제 %d건 ──" % len(problems))
        for p in problems:
            print(" ✗", p)
        sys.exit(1)
    print("\n✅ 문제 0건")


if __name__ == "__main__":
    main()
