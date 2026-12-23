"""Phone drawer navigation and failed detail reads, with no Gateway."""
from pathlib import Path

from playwright.sync_api import sync_playwright

DRAWER = "[data-testid=openclaw-drawer-root]"
SETUP = """() => {
  history.pushState({host:true}, '', '/chat');
  ClawPreview.open({dialogId:'test',subagentPollMs:350});
  const s = window.__openclawStatus.session;
  window.calls = [];
  s.ask = (mode,args) => mode !== 'subagent-detail' ? Promise.resolve({status:'ok'})
    : new Promise((resolve,reject) => calls.push({args,resolve,reject}));
  window.load = () => {
    const {args,resolve} = calls.at(-1);
    s.receive({childSessionKey:args.taskId, task:{title:'Detail',task:'Loaded',status:'done'},
      parent:{title:'Parent',childKey:'parent'}},args.detailRequest);
    resolve({status:'ok'});
  };
  s.fill('subagents',{rows:['done','running'].map(status=>({
    id:status,childSessionKey:status,title:status+' row',status,task:'Known task'
  }))});
}"""


def check(browser, target, state, action):
    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(3000)
    try:
        page.route("http://localhost/**", lambda r: r.fulfill(content_type="text/html", body=(
            '<!doctype html><meta name="viewport" content="width=device-width">')))
        page.goto("http://localhost/start")
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "ui/dist/claw.js"))
        page.evaluate(SETUP)
        row = page.get_by_role("button", name=("running" if target == "running" else "done") + " row")
        drawer = page.locator(DRAWER)
        row.tap()
        if target == "parent":
            page.evaluate("load()")
            drawer.locator("[data-openclaw-parent]").tap()
        if state == "loaded":
            page.evaluate("load()")
        if state == "failed":
            page.evaluate("calls.at(-1).reject(Error('503'))")
            drawer.get_by_role("button", name="Retry").wait_for()
        if action == "text":
            def retained():
                return "Known task" in drawer.inner_text() and drawer.get_by_text("Retry").is_visible()
            assert retained()
            if target == "running":
                page.wait_for_function("calls.length === 2")
                assert retained()
                page.evaluate("calls[1].reject(Error('503'))")
                assert retained()
        else:
            if action == "tap":
                drawer.get_by_role("button", name="Back", exact=True).tap()
            else:
                page.go_back()
            drawer.wait_for(state="hidden", timeout=900)
            page.wait_for_function("document.activeElement?.textContent.includes('done row')", timeout=900)
            assert page.evaluate("location.pathname === '/chat' && history.state?.host")
            assert page.locator("[data-testid=openclaw-status-modal-root]").is_visible()
        assert not errors
        return True
    except Exception as exc:
        print(action, target, state, errors or type(exc).__name__)
        return False
    finally:
        page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        cases = [(t, s, a) for a in ("tap", "history") for t in ("row", "parent")
                 for s in ("loading", "loaded", "failed")]
        cases.extend((t, "failed", "text") for t in ("row", "running"))
        results = [check(b, *case) for case in cases]
        b.close()
        print(sum(results), "/", len(results))
        assert all(results)
