"""Exercise response ordering against the built preview, without a server."""
from pathlib import Path

from playwright.sync_api import sync_playwright


def check(page):
    page.route("http://localhost/parent-test", lambda route: route.fulfill(content_type="text/html", body="<!doctype html>"))
    page.goto("http://localhost/parent-test")
    page.set_content("<!doctype html><body><button id=outside>Outside</button></body>")
    page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "ui/dist/claw.js"))
    page.evaluate("""() => {
      ClawPreview.open({dialogId:'test', subagentPollMs:60000});
      const s = window.__openclawStatus.session;
      s.fill('thinking',{levels:['default','high'], current:'default', unset:'default'});
      s.fill('subagents',{rows:[{id:'a',title:'Child',status:'running'}]});
      window.rowRequests = 0;
      s.ask = async mode => {
        if (mode === "subagent-rows") window.rowRequests++;
        if (mode === 'thinking-default')
          s.fill('thinking',{levels:['default'],current:'default',unset:'default'});
        return {status:'ok'};
      };
    }""")
    page.locator("select").select_option("high")
    checks = {"unsupported after save": page.locator("option:checked:disabled").count() == 1}
    page.evaluate("""() => window.__openclawStatus.session.fill('thinking',
        {levels:['default','high'], current:'default', unset:'default'})""")
    checks["late thinking fill"] = (page.locator("select").input_value() == "high"
                                    and "Saved: high." in page.locator("#claw-thinking-note").inner_text())
    page.evaluate("() => window.__openclawStatus.session.fill('subagents',{pending:true})")
    toggle = page.locator("#openclaw-status-section-subagents button.fold")
    assert page.evaluate("window.rowRequests") == 1
    toggle.click()
    toggle.click()
    assert page.evaluate("window.rowRequests") == 2
    checks["lost rows fill"] = page.get_by_text("Retry", exact=True).count() == 1
    for order in ("fill-first", "save-first"):
        page.evaluate("""order => {
          const s = window.__openclawStatus.session;
          s.reset(order);
          window.refill = () => s.fill('thinking', {
            levels:['default','high'], current:'default', unset:'default'
          });
          window.refill();
          s.ask = () => new Promise(resolve => { window.finishSave = resolve; });
        }""", order)
        page.locator("select").select_option("high")
        assert page.locator("#claw-thinking-note").inner_text() == "Saving..."
        page.evaluate("""async order => {
          window.__openclawStatus.session.reset(order + '-compact');
          if (order === 'fill-first') window.refill();
          window.finishSave({status:'ok'});
          await new Promise(requestAnimationFrame);
          if (order === 'save-first') window.refill();
        }""", order)
        checks["compact " + order] = (page.locator("select").input_value() == "high"
                                       and page.locator("#claw-thinking-note").inner_text() == "Saved: high.")
    checks.update(page.evaluate("""() => {
      const s = window.__openclawStatus.session, childSessionKey = 'child';
      const task = {id:'a', title:'Child', status:'done', childSessionKey};
      s.show(task);
      const loading = s.children.state === 'loading';
      s.receive({task, childSessionKey, children:{rows:[]}});
      const empty = s.children.state === 'ready' && s.children.rows.length === 0;
      const data = {task, childSessionKey, children:{rows:[{id:'next',title:'Next'}]}, items:[{kind:'text',text:'kept'}], earlier:{count:1}};
      s.receive(data);
      const ready = s.children.state === 'ready' && s.children.rows[0]?.id === 'next';
      s.drawerError(childSessionKey,'failed');
      const failed = s.children.state === 'error' && s.children.rows[0]?.id === 'next';
      const retained = s.detail.items?.length === 1 && s.detail.earlier?.count === 1;
      s.detailRequest = 'new';
      s.receive(data, 'new');
      s.receive({...data, task:{...task,status:'running'}}, 'old');
      s.drawerError(childSessionKey,'late','old');
      return {'children lifecycle': loading && empty && ready && failed, 'detail retained': retained, 'late detail': s.detail.task.status === 'done' && !s.detail.error};
    }"""))
    page.evaluate("""() => {
      const s = window.__openclawStatus.session;
      s.receive({...s.detail, parent:{title:'Parent chat', chatId:'qa-chat'}});
    }""")
    checks['chat parent'] = page.locator('a[data-openclaw-parent][href="/c/qa-chat"]').count() == 1
    page.evaluate("""() => {
      const s = window.__openclawStatus.session;
      s.receive({...s.detail, parent:{title:'Parent agent', childKey:'qa-agent'}});
      window.parentReads = [];
      s.ask = async (mode, args) => {
        window.parentReads.push([mode, args.taskId, args.first]);
        if (window.parentReads.length === 1) throw Error('Action failed: 503');
        s.receive({childSessionKey:args.taskId, task:{...s.selected, status:'done', task:'Recovered'}},
                  args.detailRequest);
        return {status:'ok'};
      };
    }""")
    parent = page.get_by_role("button", name="Parent agent")
    if parent.count():
        parent.click()
    expected = ["subagent-detail", "qa-agent", True]
    checks["agent parent"] = page.evaluate("window.parentReads") == [expected]
    drawer = page.locator("[data-testid=openclaw-drawer-root]")
    retry = drawer.get_by_role("button", name="Retry", exact=True)
    checks["initial failure"] = retry.count() == 1 and "Loading…" not in drawer.inner_text()
    if retry.count():
        retry.click()
    checks["parent retry"] = (page.evaluate("window.parentReads") == [expected, expected]
                              and "Recovered" in drawer.inner_text() and not retry.count())
    print(checks)
    assert page.locator("#outside").evaluate("el=>!!el.closest('[inert],[aria-hidden=true]')")
    assert all(checks.values())


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        check(browser.new_page())
        browser.close()
