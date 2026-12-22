"""Phone interaction checks for the isolated bundle; no server needed."""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright
from preview_back import DRAWER, SETUP

ROOT = "[data-testid=openclaw-status-modal-root]"


def drag(page, node, distance):
    rect = node.bounding_box()
    cdp = page.context.new_cdp_session(page)
    for n in range(13):
        cdp.send("Input.dispatchTouchEvent", {
            "type": "touchStart" if not n else "touchMove",
            "touchPoints": [{"x": rect["x"] + rect["width"]/2, "y": rect["y"] + rect["height"]/2 + n*distance/12}],
        })
        page.wait_for_timeout(28)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()


def check(browser, rtl, evidence):
    size = {"width": 390, "height": 844}
    options = {"record_video_dir": str(evidence), "record_video_size": size} if evidence and not rtl else {}
    p = browser.new_page(viewport=size, has_touch=True, is_mobile=True,
                         reduced_motion="reduce" if rtl else "no-preference", **options)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.set_default_timeout(3000)
    p.route("http://localhost/**", lambda r: r.fulfill(content_type="text/html", body=(
        '<!doctype html><meta name="viewport" content="width=device-width">'
        '<style>*{box-sizing:border-box}body{font-family:system-ui}</style><button id="host">Chat</button>')))
    p.goto("http://localhost/start")
    if rtl:
        p.evaluate("document.documentElement.dir='rtl';document.documentElement.className='dark'")
    p.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "ui/dist/claw.js"))
    p.evaluate(SETUP)
    modal = p.locator(ROOT)
    modal.wait_for()
    p.wait_for_timeout(350)
    checks = {"focus": modal.evaluate("e=>document.activeElement===e")}
    if evidence:
        p.screenshot(path=evidence / f"open-{rtl}.png")
    modal.evaluate("""e=>{window.ys=[];function frame(){ys.push(e.getBoundingClientRect().top);
      if(!window.finished) requestAnimationFrame(frame)}frame()}""")
    drag(p, modal.locator("[data-part=grabber]"), 42)
    p.wait_for_timeout(600)
    points = p.evaluate("window.finished=true;ys")
    travel = max(points)-points[0]
    checks["short swipe"] = 15 < travel < 80 and abs(points[-1]-points[0]) < 2
    print("rtl", rtl, "peak travel, final delta", round(travel, 1), round(points[-1]-points[0], 1))
    p.get_by_role("button", name="done row").tap()
    drawer = p.locator(DRAWER)
    p.evaluate("""() => {
      const s=window.__openclawStatus.session;
      s.receive({childSessionKey:'done',parent:{chatId:'parent',title:'Project review'},
        task:{title:'Review',task:'Check the release.',result:'مرحبا 42',status:'done'},
        items:[{kind:'text',text:'مثال 123'}]},calls[0].args.detailRequest);
      calls[0].resolve({status:'ok'});
      document.addEventListener('click',e=>{if(e.target.closest('a'))e.preventDefault()});
    }""")
    drawer.locator('a[data-openclaw-parent]').wait_for()
    p.wait_for_timeout(300)
    checks["detail focus"] = drawer.evaluate("e=>document.activeElement===e")
    checks["direction"] = drawer.locator('p[dir=auto]').evaluate_all(
        "ps=>ps.length===2 && ps.every(e=>getComputedStyle(e).direction==='rtl')")
    if evidence:
        p.screenshot(path=evidence / f"detail-{rtl}.png")
    p.evaluate("window.__openclawStatus.session.detail.task.task='Long task. '.repeat(300)")
    drawer.locator("[data-openclaw-more]").tap()
    block = drawer.locator("[data-openclaw-block-text]")
    y = drawer.bounding_box()["y"]
    drag(p, block, -85)
    checks["inner scroll"] = block.evaluate("e=>e.scrollTop>0") and abs(drawer.bounding_box()["y"]-y)<2
    drawer.locator('a[data-openclaw-parent]').tap()
    p.go_back()
    p.wait_for_timeout(350)
    checks["cancelled link Back"] = not drawer.is_visible() and modal.is_visible()
    if drawer.is_visible():
        p.keyboard.press("Escape")
    modal.locator("button.close").tap()
    modal.wait_for(state="hidden")
    p.locator("#host").tap()
    for action in ("outside", "escape", "swipe"):
        p.evaluate(SETUP)
        modal.wait_for()
        p.wait_for_timeout(300)
        if action == "outside":
            p.touchscreen.tap(20, 40)
        elif action == "escape":
            p.keyboard.press("Escape")
        else:
            drag(p, modal.locator("[data-part=grabber]"), 320)
        modal.wait_for(state="hidden")
        p.locator("#host").tap()
        checks[action] = True
    checks["no errors"] = not errors
    print(checks, errors)
    p.close()
    return all(checks.values())


if __name__ == "__main__":
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        results = [check(b, rtl, Path(sys.argv[1]) if len(sys.argv)>1 else None) for rtl in (False, True)]
        b.close()
        assert all(results)
