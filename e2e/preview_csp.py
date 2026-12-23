"""The stock Action execution policy permits Function, not blob: modules."""

from playwright.sync_api import sync_playwright
from preview_reload import script, bundle, root


def check(browser, corrupt):
    p = browser.new_page()
    p.set_default_timeout(2500)
    p.route(
        "http://localhost/**",
        lambda r: r.fulfill(
            content_type="text/html",
            headers={"Content-Security-Policy": "script-src 'self' 'unsafe-eval'"},
            body='<!doctype html><div id="message-m"><button aria-label="OpenClaw Status">Status</button></div>',
        ),
    )
    p.goto("http://localhost/c/test")
    p.evaluate(
        """([js,code])=>{
        window.blocks=[];
        document.addEventListener('securitypolicyviolation',e=>blocks.push(e.blockedURI));
        window.fetch=async(_,init)=>{
          const body=JSON.parse(init.body);
          if(body.mode==='preview-ui')return Response.json({code});
          if (!body.mode) {
            const ui=await window.__clawPreviewBuild.ready;
            ui.open({pageId:body.page_id,openId:body.open_id,chatId:'test',dialogId:'verified'},window.__clawPreviewBuild.digest);
            window.__openclawStatus.session.fill('context',{model:'Ready'});
          }
          return Response.json({});
        };
        new Function(js)();
    }""",
        [script, bundle + ("\nwindow.bad=true;" if corrupt else "")],
    )
    p.locator("button").first.click()
    if corrupt:
        p.get_by_text("Reload the page.", exact=False).wait_for()
        assert not p.evaluate("!!window.bad") and not p.locator(root).count()
    else:
        p.locator(root).get_by_text("Ready", exact=False).wait_for()
        assert p.evaluate("blocks.some(x=>x.startsWith('blob'))")
    p.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        for corrupt in (False, True):
            check(b, corrupt)
        b.close()
