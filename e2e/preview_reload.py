"""Real browser reload above a host history entry. No Gateway needed."""

import json
from playwright.sync_api import sync_playwright
from preview_loading import bundle, template, root

cfg = dict(
    version="test",
    actionId="qa",
    modelPrefixes=["claw."],
    chatId="test",
    chatModel="claw.test",
)
script = template.replace("__OPENCLAW_COMPOSER_CONFIG__", json.dumps(cfg))


def setup(p):
    p.evaluate(
        """code=>{
      window.fetch=async (_,init)=>{
        const body=JSON.parse(init.body);
        if(body.mode==='preview-ui')return Response.json({code});
        if(!body.mode)window.request=body;
        return Response.json({});
      }
    }""",
        bundle,
    )
    p.add_script_tag(content=script)


def reload_case(browser, detail, replace=False, moved=False, blocked=False):
    p = browser.new_page(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )
    p.set_default_timeout(3500)
    p.route(
        "http://localhost/**",
        lambda r: r.fulfill(
            content_type="text/html",
            body='<!doctype html><meta name="viewport" content="width=device-width"><div id="message-m"><button aria-label="OpenClaw Status">Status</button></div>',
        ),
    )
    if blocked:
        p.add_init_script("Object.defineProperty(window, 'sessionStorage', {get(){throw new Error('disabled')}})")
    p.goto("http://localhost/c/test")
    p.evaluate("history.replaceState({host:1},'',location.href)")
    setup(p)
    p.locator("button").first.tap()
    p.wait_for_function("!!window.request && !!history.state?.clawRoot")
    if detail:
        p.evaluate("""async()=>{const ui=await window.__clawPreviewBuild.ready;
          ui.open({pageId:request.page_id,openId:request.open_id,chatId:'test',dialogId:'one'},window.__clawPreviewBuild.digest);
          window.__openclawStatus.session.fill('subagents',{rows:[{title:'Research',status:'running',id:'task',childSessionKey:'task'}]});
        }""")
        p.get_by_role("button", name="Research").tap()
        p.wait_for_function("!!history.state.clawDetail")
    p.reload()
    if replace:
        # Stock routing drops the layer markers before the composer starts.
        p.evaluate("history.replaceState({router:true}, '', location.href)")
    if moved:
        p.evaluate("history.pushState({different:true}, '', location.href)")
    setup(p)
    if moved:
        p.wait_for_function("!!window.__clawCheckedReload")
        p.evaluate("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
        assert p.evaluate("history.state?.different")
        p.close()
        return
    p.wait_for_function("history.state?.host===1 && !history.state.clawRoot")
    assert not p.locator(root).count()
    p.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        for detail in (True, False):
            reload_case(b, detail)
            reload_case(b, detail, blocked=True)
            reload_case(b, detail, replace=True)
            reload_case(b, detail, replace=True, moved=True)
        b.close()
