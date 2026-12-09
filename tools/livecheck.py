import json, time
from playwright.sync_api import sync_playwright
URL="https://brnrw56c5y-jpg.github.io/wonseok-office/?v=%d"%int(time.time())
OUT="/workspace/live_shots/"
with sync_playwright() as p:
    b=p.chromium.launch(args=["--enable-unsafe-swiftshader","--use-gl=angle","--use-angle=swiftshader"])
    ctx=b.new_context(viewport={"width":1440,"height":940}, device_scale_factor=1)
    pg=ctx.new_page(); errs=[]
    pg.on("pageerror", lambda e: errs.append("pageerror "+str(e)))
    pg.on("console", lambda m: errs.append("console-"+m.type+": "+m.text) if m.type=="error" else None)
    pg.goto(URL, wait_until="networkidle", timeout=90000)
    pg.wait_for_timeout(2500)
    info=pg.evaluate("""() => { const c=document.getElementById('officeCanvas');
      return {w:c.clientWidth,h:c.clientHeight,gl:!!(c.getContext('webgl2')||c.getContext('webgl')),
        bubbles:document.querySelectorAll('.obub').length, tiles:document.querySelectorAll('.team-tile').length,
        live:document.getElementById('officeLive').textContent,
        asOf:(document.getElementById('teamAsOf')||{}).textContent,
        poly:!!window.Office3D.pos('poly')}; }""")
    print("INFO", json.dumps(info, ensure_ascii=False))
    pg.evaluate("window.Office3D.simulate(40)")
    pg.wait_for_timeout(700)
    pg.locator("#office3d").screenshot(path=OUT+"office_map.png")
    pg.screenshot(path=OUT+"office_desktop.png")
    pg.click("#stageBig"); pg.wait_for_timeout(900)
    pg.screenshot(path=OUT+"office_fullscreen.png")
    pg.keyboard.press("Escape")
    # 모바일
    mctx=b.new_context(viewport={"width":390,"height":844}, device_scale_factor=2, is_mobile=True, has_touch=True)
    mp=mctx.new_page()
    mp.on("pageerror", lambda e: errs.append("m-pageerror "+str(e)))
    mp.on("console", lambda m: errs.append("m-console-"+m.type+": "+m.text) if m.type=="error" else None)
    mp.goto(URL, wait_until="networkidle", timeout=90000)
    mp.wait_for_timeout(1800)
    mp.evaluate("window.Office3D.simulate(35)")
    mp.wait_for_timeout(600)
    mp.screenshot(path=OUT+"office_mobile.png")
    mp.screenshot(path=OUT+"office_mobile_full.png", full_page=True)
    mp.click("#stageBig"); mp.wait_for_timeout(900)
    mp.screenshot(path=OUT+"office_mobile_big.png")
    print("ERRS", errs[:8])
    b.close()
