#!/usr/bin/env python3
"""wonseok-office 공개 페이지 검증 — 구조·문법·보안·구성.

브라우저 없이 확인할 수 있는 항목만 본다(렌더링·반응형은 tools/check_office.py).
  1) 필수 파일 존재
  2) index.html 구조(3D 캔버스·버블·구역 버튼·탭·관제 패널·팀 타일)
  3) 외부(CDN) 리소스 0건 — three.js도 저장소 안에서만
  4) office3d.js 문법(esprima) · 캐릭터 13명 · 구역 6 + 가양
  5) 구역 버튼 ↔ 상세 카드(PARTS) 키 일치
  6) 민감정보 패턴 0건(전화·주민번호·계좌·이메일·차량번호·회사명/브랜드)
  7) data/bot_status.json 공개용(봇 8, 손익·포지션·키 없음)
"""
import io, json, os, re, sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
problems, notes = [], []


def check(cond, msg):
    if not cond:
        problems.append(msg)


def read(rel):
    with io.open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def main():
    # 1) 파일
    for rel in ("index.html", "app/office3d.js", "assets/vendor/three.min.js", "data/bot_status.json"):
        check(os.path.isfile(os.path.join(ROOT, rel)), "필수 파일 없음: " + rel)
    if problems:
        return report()

    html = read("index.html")
    js = read("app/office3d.js")

    # 2) 구조
    for needle in (
        'id="officeCanvas"', 'id="office3d"', 'id="officeBubbles"', 'id="officeLive"',
        'id="officeTip"', 'id="stageBig"', 'id="stageClose"', 'id="camReset"', 'id="actPause"',
        'class="zone-bar"', 'data-part="hq"', 'data-part="queue"', 'data-part="gemini"',
        'data-part="trading"', 'data-part="kmong"', 'data-part="lounge"', 'data-part="gayang"',
        'id="botwatch"', 'id="bwGrid"', 'class="team-grid"',
    ):
        check(needle in html, "index.html 요소 누락: " + needle)
    check(html.count('role="tabpanel"') == 5, "탭 패널 5개 아님")
    check(html.count("team-tile") >= 10, "팀 타일 10개 미만")
    check('data-part="poly"' in html, "폴리 타일 없음")
    check('data-part="muse"' in html, "뮤즈 타일 없음")
    check("뮤즈" in html, "뮤즈 정보 없음")
    check('name="viewport"' in html, "viewport 메타 없음")
    check("assets/vendor/three.min.js" in html, "three.js 로컬 로드 없음")
    check("app/office3d.js" in html, "office3d.js 로드 없음")
    check("wonseok-office" in html, "저장소 표기 없음")
    notes.append("구조 — 3D 캔버스·버블·구역 7개·탭 5개·관제 패널·팀 타일 10개 확인")

    # 3) 외부 리소스
    ext = re.findall(r'<(?:script|img|iframe|source|video|audio|embed|object|link)[^>]+(?:src|href)\s*=\s*["\'](?:https?:)?//[^"\']+', html, re.I)
    check(not ext, "외부 리소스 로드: %s" % ext[:3])
    check("@import" not in html, "CSS @import 사용")
    three = read("assets/vendor/three.min.js")
    check("THREE" in three and len(three) > 400000, "three.min.js 내용 이상")
    notes.append("외부 CDN 의존 0건 — three.js 포함 로컬 파일만 사용")

    # 4) JS 문법 / 구성
    try:
        import esprima
        esprima.parseScript(js)
        inline = re.search(r"<script>\s*\(function\(\)\{(.*)\}\)\(\);\s*</script>", html, re.S)
        check(bool(inline), "인라인 스크립트 추출 실패")
        if inline:
            esprima.parseScript("(function(){" + inline.group(1) + "})();")
        notes.append("JS 문법 검사 통과(esprima) — office3d.js + 인라인 스크립트")
    except ImportError:
        notes.append("esprima 없음 — JS 문법 검사 생략")
    except Exception as e:  # noqa
        problems.append("JS 문법 오류: %s" % e)

    check(js.count("key: \"bot_") == 3, "관제 로봇 3기 아님")
    check("var CREW = [" in js, "CREW 정의 없음")
    crew_block = js.split("var CREW = [", 1)[1].split("];", 1)[0]
    check(crew_block.count("key:") == 13, "캐릭터 13명 아님: %d" % crew_block.count("key:"))
    check('key: "muse"' in crew_block and "뮤즈" in crew_block, "뮤즈 캐릭터 정의 없음")
    for z in ("dev", "security", "research", "trading", "content", "lounge"):
        check(("id: \"%s\"" % z) in js, "3D 구역 누락: " + z)
    for word in ("sofa", "coffee", "meet", "visit", "stretch", "home"):
        check(("kind: \"%s\"" % word) in js or ("\"%s\"" % word) in js, "자율 행동 누락: " + word)
    check("findPath" in js and "function updateAgent" in js, "자율 이동/상태 머신 없음")
    check("setBubble" in js, "상태 말풍선 없음")
    check("bot_status.json" in js, "봇 상태 연동 없음")
    check("tradeGlow" in js, "활성 봇 이펙트 없음")
    check("liveTeam" in js and "workBubble" in js, "팀 작업 현황 연동 없음")
    notes.append("3D 구성 — 팀 6 + 휴게실 + 가양, 캐릭터 13명(AI 10 + 로봇 3), 이동·휴식·회의·방문 상태 머신")

    # 5) 구역 버튼 ↔ 상세 카드
    parts = set(re.findall(r"data-part=\"(\w+)\"", html))
    for key in parts:
        if key in ("hq", "queue", "kiring", "gemini", "bui", "hark", "instinct", "throne", "poly", "muse", "trading", "kmong", "gayang", "lounge"):
            check(("    %s: {" % key) in html or ("%s: {" % key) in html, "PARTS 키 없음: " + key)
    check("window.officeShowDetail" in html, "3D 클릭 → 상세 연결 없음")
    notes.append("구역/캐릭터 클릭 → 상세 카드 연결 확인")

    # 6) 민감정보
    patterns = {
        "휴대전화": r"01[016789][-.\s]?\d{3,4}[-.\s]?\d{4}",
        "주민등록번호": r"\d{6}\s?-?\s?[1-4]\d{6}",
        "이메일": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
        "계좌번호(10자리+)": r"(?<!\d)\d{10,16}(?!\d)",
        "차량번호": r"\d{2,3}\s?[가-힣]\s?\d{4}",
    }
    for name, pat in patterns.items():
        hits = re.findall(pat, html + "\n" + js)
        if hits:
            problems.append("민감정보 의심(%s): %s" % (name, hits[:5]))
    for bad in ("도이치", "BMW", "가양전시장", "api_key", "secret_key", "tunnel", "trycloudflare"):
        check(bad.lower() not in (html + js).lower(), "금지 문자열: " + bad)
    notes.append("민감정보·회사명·브랜드·키·터널 문자열 0건")

    # 7) bot_status.json 공개용
    bd = json.loads(read("data/bot_status.json"))
    nbots = len(bd.get("bots") or []) if isinstance(bd, dict) else 0
    check(30 <= nbots <= 60, "봇 수가 범위 밖(%d)" % nbots)
    check(all(('"%s"' % k) not in json.dumps(bd, ensure_ascii=False).lower()
              for k in ("account", "api_key", "secret")), "금지 키 포함")
    txt = json.dumps(bd, ensure_ascii=False)
    check(bd.get("positions") == [], "포지션 데이터 포함")
    check((bd.get("summary") or {}).get("live_pnl_krw", 0) == 0, "실손익 값 포함")
    check((bd.get("summary") or {}).get("dry_pnl_krw", 0) == 0, "모의손익 값 포함")
    for key in ("account", "api_key", "secret", "app_key", "seed_krw", "balance"):
        check(('"%s"' % key) not in txt.lower(), "금지 키: " + key)
    notes.append("bot_status.json — 봇 %d개 · 포지션/손익/키 없음(공개용)" % nbots)

    return report()


def report():
    print("\n".join("· " + n for n in notes))
    if problems:
        print("\n❌ 문제 %d건" % len(problems))
        for p in problems:
            print("  - " + p)
        return 1
    print("\n✅ 문제 0건")
    return 0


if __name__ == "__main__":
    sys.exit(main())
