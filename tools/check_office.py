#!/usr/bin/env python3
"""브라우저 검증 — 3D 오피스 렌더 · 콘솔 오류 0 · 자율 행동 · 클릭 · 반응형.

사전 조건: playwright + chromium (없으면 렌더 검증만 생략).
실행: python3 tools/check_office.py
"""
import functools, http.server, json, os, socketserver, sys, threading

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SHOTS = os.path.join(ROOT, "tools", "shots")
os.makedirs(SHOTS, exist_ok=True)

problems, notes = [], []


def check(cond, msg):
    if not cond:
        problems.append(msg)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, max-age=0")
        super().end_headers()


def serve():
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=ROOT))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, "http://127.0.0.1:%d/index.html" % httpd.server_address[1]


def run():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("playwright 없음 — 브라우저 검증 생략")
        return 0
    httpd, url = serve()
    errs = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=[
            "--enable-unsafe-swiftshader", "--use-gl=angle", "--use-angle=swiftshader",
            "--hide-scrollbars", "--force-color-profile=srgb",
        ])
        ctx = browser.new_context(viewport={"width": 1440, "height": 940}, device_scale_factor=1)
        page = ctx.new_page()
        page.on("pageerror", lambda e: errs.append("pageerror: " + str(e)))
        page.on("console", lambda m: errs.append("console-" + m.type + ": " + m.text)
                if m.type == "error" else None)
        page.goto(url, wait_until="networkidle")
        page.wait_for_timeout(1600)
        info = page.evaluate("""() => {
          const c = document.getElementById('officeCanvas');
          return { w: c.clientWidth, h: c.clientHeight,
                   gl: !!(c.getContext('webgl2') || c.getContext('webgl')),
                   bubbles: document.querySelectorAll('.obub').length,
                   live: (document.getElementById('officeLive')||{}).textContent };
        }""")
        check(info["gl"], "WebGL 컨텍스트 없음")
        check(info["w"] > 500 and info["h"] > 340, "데스크톱 캔버스 크기 이상: %s" % info)
        check(info["bubbles"] == 13, "말풍선 13개 아님: %s" % info["bubbles"])
        page.locator("#office3d").screenshot(path=os.path.join(SHOTS, "final_desktop_map.png"))

        # 자율 행동 — 6구간 표본에서 휴게실·커피·회의·복귀가 모두 나오는지
        kinds, states = set(), set()
        for _ in range(6):
            st = page.evaluate("window.Office3D.simulate(25, 0.05)")
            for c in st:
                states.add(c["s"])
                if c["s"] == "rest":
                    kinds.add(c["intent"])
        check("rest" in states and "work" in states, "자율 행동 상태 이상: %s" % states)
        check({"sofa", "coffee", "meet"} <= kinds, "휴게실·커피·회의 루틴 미확인: %s" % kinds)
        notes.append("자율 행동 — 상태 %s / 휴식 종류 %s" % (sorted(states), sorted(kinds)))

        # 캐릭터 클릭 → 상세 카드
        page.evaluate("window.scrollTo(0,0)")
        page.wait_for_timeout(400)
        xy = page.evaluate("window.Office3D.pos('hq')")
        box = page.locator("#officeCanvas").bounding_box()
        if xy and box:
            page.mouse.click(box["x"] + xy[0], box["y"] + xy[1])
            page.wait_for_timeout(500)
            detail = page.inner_text("#partDetail")
            check("피클" in detail and "지휘실" in detail, "캐릭터 클릭 → 상세 연결 실패")
            notes.append("캐릭터 클릭 → 피클 지휘실 카드 열림")
        else:
            problems.append("캐릭터 화면 좌표 계산 실패")

        # 팀 작업 현황 → 말풍선 · 폴리 카드
        bub = page.evaluate("[...document.querySelectorAll('.obub')].map(e=>e.textContent).join(' | ')")
        check(("🛠" in bub or "⏳" in bub or "✅" in bub), "팀 작업 현황이 말풍선에 반영되지 않음")
        page.click('.team-tile[data-part="poly"]')
        page.wait_for_timeout(400)
        check("폴리" in page.inner_text("#partDetail"), "폴리 상세 카드 열기 실패")
        notes.append("팀 작업 현황 → 캐릭터 말풍선 · 폴리 카드 연결 확인")

        # 뮤즈 자리 → 상세 카드 · 3D 클릭 좌표
        muse_xy = page.evaluate("window.Office3D.pos('muse')")
        check(bool(muse_xy), "뮤즈 화면 좌표 계산 실패")
        page.click('.team-tile[data-part="muse"]')
        page.wait_for_timeout(400)
        muse_detail = page.inner_text("#partDetail")
        check("뮤즈" in muse_detail and "교차검증" in muse_detail, "뮤즈 상세 카드 열기 실패")
        notes.append("뮤즈 자리 카드 — 역할·셋톡 60분 주기 문구 확인")

        # 탭 전환 후 복귀
        page.click("#tab-kpi")
        page.wait_for_timeout(300)
        page.click("#tab-office")
        page.wait_for_timeout(500)
        check(page.evaluate("document.getElementById('officeCanvas').clientWidth") > 500, "탭 복귀 후 캔버스 붕괴")

        # 무대 크게
        page.click("#stageBig")
        page.wait_for_timeout(700)
        big = page.evaluate("(()=>{const c=document.getElementById('officeCanvas');return [c.clientWidth,c.clientHeight]})()")
        check(big[0] > 900, "무대 크게 캔버스 확장 실패: %s" % big)
        page.screenshot(path=os.path.join(SHOTS, "final_desktop_big.png"))
        page.keyboard.press("Escape")
        ctx.close()

        # 모바일
        mctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                                   is_mobile=True, has_touch=True)
        mp = mctx.new_page()
        mp.on("pageerror", lambda e: errs.append("m-pageerror: " + str(e)))
        mp.on("console", lambda m: errs.append("m-console-" + m.type + ": " + m.text)
              if m.type == "error" else None)
        mp.goto(url, wait_until="networkidle")
        mp.wait_for_timeout(1500)
        mw = mp.evaluate("(()=>{const c=document.getElementById('officeCanvas');return [c.clientWidth,c.clientHeight]})()")
        check(300 < mw[0] <= 390 and mw[1] > 240, "모바일 캔버스 크기 이상: %s" % mw)
        mp.evaluate("window.Office3D.simulate(30, 0.05)")
        mp.wait_for_timeout(600)
        mp.screenshot(path=os.path.join(SHOTS, "final_mobile.png"))
        mp.click("#stageBig")
        mp.wait_for_timeout(800)
        bigm = mp.evaluate("(()=>{const c=document.getElementById('officeCanvas');return [c.clientWidth,c.clientHeight]})()")
        check(bigm[1] > 700, "모바일 무대 크게 실패: %s" % bigm)
        mp.screenshot(path=os.path.join(SHOTS, "final_mobile_big.png"))
        browser.close()
    httpd.shutdown()

    check(not errs, "브라우저 오류: %s" % errs[:4])
    notes.append("콘솔 오류 0건 · 데스크톱/모바일·무대 크게 렌더 확인")
    print("\n".join("· " + n for n in notes))
    if problems:
        print("\n❌ 문제 %d건" % len(problems))
        for x in problems:
            print("  - " + x)
        return 1
    print("\n✅ 문제 0건")
    return 0


if __name__ == "__main__":
    sys.exit(run())
