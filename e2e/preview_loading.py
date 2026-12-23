"""Exercise the real composer script against a deliberately held Action."""

import ast
import json
import sys
import gzip
from threading import Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from playwright.sync_api import sync_playwright
import stock_ui

repo = Path(__file__).resolve().parents[1]
bundle = (repo / "ui/dist/claw.js").read_text()
source = (repo / "openclaw_pipe.py").read_text()
source = stock_ui.preview_pipe(source, bundle)
template = next(
    ast.literal_eval(n.value)
    for n in ast.parse(source).body
    if isinstance(n, ast.Assign)
    and getattr(n.targets[0], "id", "") == "_COMPOSER_BUTTON_JS_TEMPLATE"
)
root = "[data-testid=openclaw-status-modal-root]"


def case(browser, width, dark, output):
    mobile = width == 390
    options = (
        {
            "record_video_dir": str(output),
            "record_video_size": {"width": 390, "height": 844},
        }
        if output and dark and mobile
        else {}
    )
    p = browser.new_page(
        viewport={"width": width, "height": 844},
        has_touch=mobile,
        is_mobile=mobile,
        **options,
    )
    p.set_default_timeout(3000)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    cdp = p.context.new_cdp_session(p)
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4 if mobile else 1})
    p.goto(f"http://127.0.0.1:{server.server_port}/c/test")
    p.on("pageerror", lambda e: print("page error", str(e)[:130]))
    p.evaluate(
        """dark=>{
      document.documentElement.classList.toggle('dark',dark);
      window.opens=[];
      const real=window.fetch;
      window.fetch=async (url,init)=>{
        const body=JSON.parse(init.body);
        if(body.mode==='preview-ui') {
          await new Promise(resolve=>window.releaseBundle=resolve);
          return real(url,init);
        }
        if(body.mode) return Response.json({status:'ok',models:['other']});
        return new Promise(resolve=>opens.push({body, resolve}));
      };
      document.querySelector('button').addEventListener('click',()=>window.passed=true);
    }""",
        dark,
    )
    cfg = dict(
        version="test",
        actionId="qa",
        modelPrefixes=["claw."],
        chatId="test",
        chatModel="claw.test",
    )
    p.add_script_tag(
        content=template.replace("__OPENCLAW_COMPOSER_CONFIG__", json.dumps(cfg))
    )
    p.wait_for_function("!!window.__clawPreviewBuild")
    p.wait_for_function("!!window.releaseBundle")
    p.evaluate("document.querySelector('button').click()")
    p.locator('button[aria-busy=true]').wait_for()
    assert not p.locator(root).count()
    p.evaluate("releaseBundle()")
    p.evaluate(
        "() => window.__clawPreviewBuild?.ready.then(ui=>{ window.ClawPreview=ui; })"
    )
    p.evaluate("""() => {window.begin=()=>{window.started=performance.now();document.querySelector('button').click();
      requestAnimationFrame(function measure(){
        const el=document.querySelector('.claw-window');
        if(!el || el.getBoundingClientRect().top>=innerHeight) return requestAnimationFrame(measure);
        window.firstColor=getComputedStyle(el).backgroundColor;
        requestAnimationFrame(()=>window.paint=performance.now()-started);
      })};
      window.identity={chatId:'test',messageId:'msg',sessionId:'socket',owuiModel:'claw.test',
        controlUiUrl:'https://example.invalid/session',subagentPollMs:30000,backgroundPollMs:30000};
      window.populate=()=>{
        const s=window.__openclawStatus.session;
        s.fill('context',{model:'QA Ready',provider:'Example'});
        s.fill('thinking',{model:'Example Model',state:'advertised',levels:['off','high'],current:'high'});
        s.fill('subagents',{rows:[{id:'run',childSessionKey:'run',title:'Research',status:'running'}]});
      };
      window.snapshot=el=>[el.innerText,...Array.from(el.querySelectorAll('button,a,select,option,input'),
        node=>[node.tagName,node.innerText,node.ariaLabel,node.disabled,node.value,node.href])];
      window.answer=i=>{const {body,resolve}=opens[i];
        ClawPreview.open({...identity,pageId:body.page_id,openId:body.open_id,dialogId:'answer'+i},window.__clawPreviewBuild.digest);
        if(window.__openclawStatus?.identity.dialogId==='answer'+i)
          populate();
        resolve(Response.json({}));};
    }""")
    p.wait_for_function("opens.length===1")
    p.locator(root).wait_for()
    assert not p.locator('button[aria-busy=true]').count()
    p.keyboard.press("Escape")
    p.locator(root).wait_for(state="hidden")
    p.wait_for_function("!history.state?.clawRoot")
    p.evaluate("answer(0);opens.length=0;begin()")
    p.wait_for_function("opens.length===1")
    p.wait_for_function("document.querySelector('.claw-window')")
    p.wait_for_function("window.paint>0")
    p.wait_for_timeout(350)
    if output:
        p.screenshot(path=output / f"{width}-{'dark' if dark else 'light'}.png")
    modal = p.locator(root)
    if not modal.count():
        print("FAIL no Ark frame before response", width, dark)
        p.close()
        return False
    print(
        width,
        dark,
        p.evaluate(
            """()=>[paint,performance.getEntriesByType('resource').map(x=>[x.name,x.transferSize])]"""
        ),
        flush=True,
    )
    assert not p.locator('button[aria-busy=true]').count()
    assert modal.locator(".claw-skeleton[role=status]").text_content().strip() == "Loading status"
    assert modal.evaluate(
        """(el,dark)=>{
      window.frame=el;window.box=el.getBoundingClientRect();window.focused=document.activeElement;
      return firstColor===getComputedStyle(el).backgroundColor && firstColor===(dark?'rgb(32, 32, 32)':'rgb(255, 255, 255)')
    }""",
        dark,
    )
    if output and dark and mobile:
        p.wait_for_timeout(1200)
    entry = p.evaluate("history.state?.clawRoot")
    assert bool(entry) == mobile
    p.evaluate("answer(0)")
    assert p.evaluate("history.state?.clawRoot") == entry
    modal.get_by_text("QA Ready", exact=False).wait_for()
    assert modal.evaluate("""el=>el===frame && document.activeElement===focused &&
      Math.abs(el.getBoundingClientRect().top-box.top)<2 &&
      Math.abs(el.getBoundingClientRect().height-box.height)<2""")
    if output and dark and mobile:
        p.wait_for_timeout(800)
    assert p.evaluate("""() => Object.entries(identity).every(([k,v])=>
        window.__openclawStatus.session.identity[k]===v)""")
    assert modal.locator("select").input_value() == "high"
    assert modal.get_by_role("button", name="Compact", exact=True).is_enabled()
    filled = modal.evaluate("el=>snapshot(el)")
    if mobile:
        modal.get_by_role("button", name="Research").tap()
        p.wait_for_function("history.state?.clawDetail")
    p.evaluate("window.__openclawStatus.closeDialog()")
    modal.wait_for(state="hidden")
    p.wait_for_function("!history.state?.clawRoot")
    p.evaluate("ClawPreview.open({...identity,dialogId:'direct'});populate()")
    modal.get_by_text("QA Ready", exact=False).wait_for()
    assert modal.get_by_role("link", name="Open in OpenClaw").count() == 1
    assert modal.evaluate("el=>snapshot(el)") == filled
    modal.locator("button.close").click()
    modal.wait_for(state="hidden")
    p.wait_for_function("!history.state?.clawRoot")
    actions = ["escape", "outside", "close"] + (["back", "swipe"] if mobile else [])
    for index, action in enumerate(actions, 1):
        p.evaluate("begin()")
        modal.wait_for()
        p.wait_for_timeout(250)
        if action == "escape":
            p.keyboard.press("Escape")
        elif action == "back":
            p.go_back()
        elif action == "outside":
            p.mouse.click(8, 8)
        elif action == "swipe":
            from preview_phone import drag

            drag(p, modal.locator("[data-part=grabber]"), 310)
        else:
            modal.locator("button.close").click()
        modal.wait_for(state="hidden")
        p.wait_for_function("!history.state?.clawRoot")
        p.evaluate("answer(" + str(index) + ")")
        assert not modal.count() and not p.evaluate("!!window.__openclawStatus")
    p.evaluate("begin()")
    modal.wait_for()
    p.evaluate(
        "opens.at(-1).resolve(Response.json({detail:'Unavailable'},{status:503}))"
    )
    modal.get_by_text("Unavailable").wait_for()
    modal.get_by_text("Retry").click()
    p.evaluate("answer(opens.length-1)")
    modal.get_by_text("QA Ready", exact=False).wait_for()
    modal.locator("button.close").click()
    p.wait_for_function("!history.state?.clawRoot")
    if mobile and dark:
        p.evaluate("begin()")
        modal.get_by_text("Retry").wait_for(timeout=12000)
        modal.get_by_text("Retry").click()
        p.evaluate("answer(opens.length-2)")
        assert modal.locator(".claw-skeleton").count() == 1
        p.evaluate("answer(opens.length-1)")
        modal.get_by_text("QA Ready", exact=False).wait_for()
        modal.locator("button.close").click()
        p.wait_for_function("!history.state?.clawRoot")
    if mobile:
        p.evaluate("begin()")
        modal.wait_for()
        p.evaluate("history.pushState({},'', '/c/next');document.body.append(document.createElement('div'))")
        modal.wait_for(state="hidden")
        assert p.url.endswith("/c/next")
        p.go_back()
        p.wait_for_function("location.pathname==='/c/test' && !history.state?.clawRoot")
        p.evaluate("answer(opens.length-1)")
        assert not modal.count()
    p.evaluate("""() => {
      history.pushState({},'', '/c/other');
      new MutationObserver(()=>{if(document.querySelector('.claw-window')) window.flashed=true})
        .observe(document.body,{childList:true,subtree:true});
    }""")
    p.evaluate("begin()")
    p.wait_for_function("window.passed")
    assert not p.evaluate("window.flashed")
    assert not modal.count()
    p.evaluate("history.pushState({},'', '/c/new')")
    for _ in range(2):
        p.add_script_tag(
            content=template.replace(
                "__OPENCLAW_COMPOSER_CONFIG__", json.dumps(dict(cfg, chatId="new"))
            )
        )
    assert (
        p.evaluate(
            "performance.getEntriesByType('resource').filter(x=>x.name.endsWith('/actions/qa')).length"
        )
        == 1
    )
    p.close()
    return not errors


class Local(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"""<!doctype html><meta name="viewport" content="width=device-width">
        <style>*{box-sizing:border-box}body{font:14px system-ui;background:#fff}.dark body{background:#171717;color:#fff}</style>
        <div id="message-m"><button aria-label="OpenClaw Status">Claw</button></div>""")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert all(k in body for k in ("chat_id", "session_id", "model", "id"))
        data = gzip.compress(
            json.dumps({"code": bundle}, ensure_ascii=False).encode(), compresslevel=6
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 0), Local)
    Thread(target=server.serve_forever, daemon=True).start()
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        results = [
            case(b, w, d, Path(sys.argv[1]) if len(sys.argv) > 1 else None)
            for w in (390, 1366)
            for d in (False, True)
        ]
        b.close()
        assert all(results)
