"""A cached page and an Action can be upgraded in either order."""

import ast
import json
import subprocess
from playwright.sync_api import sync_playwright
from preview_loading import bundle, repo, stock_ui
from preview_reload import script, cfg, root


def constant(source, name):
    return next(
        ast.literal_eval(n.value)
        for n in ast.parse(source).body
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == name
    )


def check(b, old_page):
    p = b.new_page()
    p.set_default_timeout(2200)
    p.route(
        "http://localhost/**",
        lambda r: r.fulfill(
            content_type="text/html",
            body='<!doctype html><div id="message-m"><button aria-label="OpenClaw Status">Status</button></div>',
        ),
    )
    p.goto("http://localhost/c/test")
    p.evaluate(
        """code=>{window.fetch=async(_,init)=>{
      const body=JSON.parse(init.body);
      if(body.mode==='preview-ui')return Response.json({code});
      if(!body.mode)window.request=body;
      return Response.json({});
    }}""",
        bundle,
    )
    p.add_script_tag(content=old if old_page else script)
    p.locator("button").first.click()
    p.wait_for_function("!!window.request")
    msg = p.evaluate(
        "()=>({openId:request.open_id,pageId:request.page_id,chatId:'test',dialogId:'one'})"
    )
    js = current if old_page else legacy
    p.evaluate(
        "js=>new Function(js)()", js.replace("__OPENCLAW_IDENTITY__", json.dumps(msg))
    )
    p.get_by_text("Status changed. Reload the page.", exact=True).wait_for()
    assert not p.locator(root).count()
    p.close()


if __name__ == "__main__":
    current = constant(
        stock_ui.preview((repo / "openclaw_status_action.py").read_text(), bundle),
        "_MODAL_OPEN_JS_TEMPLATE",
    )
    legacy = (
        "window.__clawPreviewBuild.ready.then(ui => ui.open(__OPENCLAW_IDENTITY__));"
    )
    from preview_loading import template

    old = script
    if "--historical" in __import__("sys").argv:
        glue = subprocess.check_output(
            ["git", "show", "f6d9602:e2e/preview_composer.js"], cwd=repo, text=True
        )
        start = template.index("// Inside the isolated composer")
        end = template.index("  function openStatus(", start)
        import hashlib

        old = (
            template[:start]
            + glue.replace(
                "__PREVIEW_DIGEST__", hashlib.sha256(bundle.encode()).hexdigest()
            )
            + template[end:]
        ).replace("__OPENCLAW_COMPOSER_CONFIG__", json.dumps(cfg))
    else:
        old = script.replace("protocol: 1", "protocol: 0")
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        for old_page in (True, False):
            check(b, old_page)
        b.close()
