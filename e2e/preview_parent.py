"""Deterministic phone handoff to a delayed same-document chat router."""
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from preview_back import DRAWER, SETUP


def check(browser, gesture, shot):
    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page.set_default_timeout(4000)
    held = []
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("http://localhost/**", lambda r: r.fulfill(content_type="text/html", body=(
        '<!doctype html><meta name="viewport" content="width=device-width">'
        '<style>*{box-sizing:border-box}body{font-family:system-ui}</style>')))
    page.route("**/api/v1/chats/parent", lambda r: held.append(r))
    page.goto("http://localhost/start")
    page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "ui/dist/claw.js"))
    page.evaluate(SETUP)
    page.evaluate("""() => {
      const s = window.__openclawStatus.session;
      s.fill('subagents',{rows:[{id:'job',title:'Review',childSessionKey:'job',
        status:'running',startedAt:Date.now()-11000}]});
      window.backs = 0;
      const back = history.back.bind(history);
      history.back = () => { window.backs++; back(); };
      document.addEventListener('click', async e => {
        if (!e.target.closest('a[data-openclaw-parent]')) return;
        e.preventDefault();
        if (e.ctrlKey || e.metaKey || e.button) return;
        await fetch('/api/v1/chats/parent');
        history.pushState({}, '', '/c/parent');
      });
    }""")
    row = page.locator("#openclaw-status-section-subagents button.claw-row")
    checks = {"spacing": bool(re.search(r"running · \d+s", row.text_content()))}
    if shot:
        row.screenshot(path=shot + "-row.png")
    row.tap()
    page.evaluate("""() => {
      const s = window.__openclawStatus.session;
      s.receive({childSessionKey:'job',parent:{chatId:'parent',title:'Project review'},
        task:{title:'Review',task:'Check **the release**.',status:'done'},
        items:[{kind:'text',text:'**Ready** for review. Use `**literal**`.'}]},calls[0].args.detailRequest);
      calls[0].resolve({status:'ok'});
    }""")
    drawer = page.locator(DRAWER)
    link = drawer.locator("a[data-openclaw-parent]")
    link.wait_for()
    page.evaluate("() => new Promise(r => requestAnimationFrame(()=>requestAnimationFrame(r)))")
    checks["short"] = not drawer.locator("[data-openclaw-more]").count()
    checks["bold"] = drawer.locator("strong").all_text_contents()[-2:] == ["the release", "Ready"]
    checks["literal"] = "**literal**" in drawer.inner_text()
    if shot:
        drawer.screenshot(path=shot + "-detail.png")
    page.evaluate("""() => {
      const d=window.__openclawStatus.session.detail;
      d.items=[{kind:'text',text:'**<img src=x onerror=alert(1)>**'}];
      d.task.task='Long task. '.repeat(150);
    }""")
    drawer.locator("[data-openclaw-more]").wait_for()
    drawer.locator("[data-openclaw-more]").tap()
    checks["long"] = drawer.get_by_text("Show less", exact=True).is_visible()
    checks["safe"] = not drawer.locator("img").count() and "<img src=" in drawer.inner_text()
    if gesture == "tap":
        with page.expect_request("**/api/v1/chats/parent"):
            link.tap()
        page.evaluate("document.querySelector('[data-testid=openclaw-status-modal-root] button.close').click()")
        drawer.wait_for(state="hidden")
        checks["no rewind during load"] = page.evaluate("backs === 0 && location.pathname === '/chat'")
        held[0].fulfill(json={})
        page.wait_for_url("**/c/parent")
        page.go_back()
        checks["previous chat"] = page.evaluate("location.pathname === '/chat'")
        page.go_back()
        duplicate = page.evaluate("location.pathname === '/chat'")
        print("duplicate Back entries:", int(duplicate))
        if duplicate:
            page.go_back()
        checks["bounded back"] = page.evaluate("location.pathname === '/start'")
    else:
        if gesture == "ctrl":
            link.click(modifiers=["Control"])
        else:
            link.click(button="middle")
        drawer.get_by_role("button", name="Back", exact=True).tap()
        page.wait_for_function("!history.state?.clawDetail")
        checks["entry kept"] = page.evaluate("backs === 1 && location.pathname === '/chat'")
    checks["no errors"] = not errors
    print(gesture, checks, flush=True)
    page.close()
    return all(checks.values())


if __name__ == "__main__":
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        results = [check(b, mode, sys.argv[1] if mode == "tap" and len(sys.argv) > 1 else None)
                   for mode in ("tap", "ctrl", "middle")]
        b.close()
        assert all(results)
