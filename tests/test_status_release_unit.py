"""Exercise the installed Action scripts, never the preview source transformer."""
import unittest

from _status_browser import render
from test_status_action_unit import FULL_IDENTITY
from test_status_subagent_view_unit import CHILD, _fill, _rows
import openclaw_status_action as action


class ReleaseTests(unittest.TestCase):
    def test_marker_entry_reads_once_and_rejects_stale_same_child_fills(self):
        task = _rows()[0]
        result = render("""
await run(input.start);
await new Promise(r=>later(r,50));
const reads=fetches.filter(f=>f.body.mode==='subagent-detail');
const request=reads[0].body.detailRequest;
for (const [id,js] of [[request,input.fresh],['old',input.stale],['old',input.err]])
  await run('const requestId='+JSON.stringify(id)+';'+js);
return [reads.length,reads[0].body.taskId,!!request,text(document.querySelector('[data-run]'))];
""", {"start": action._render_modal_open_js({**FULL_IDENTITY, "initialTask": task}),
      "fresh": _fill(CHILD, task, [{"kind": "text", "text": "fresh"}]),
      "stale": _fill(CHILD, task, [{"kind": "text", "text": "stale"}]),
      "err": action._render_drawer_error_js("late error", CHILD)}, width=390)
        self.assertEqual(result, [1, CHILD, True, "fresh"])

    def test_hebrew_frame_and_thinking_help(self):
        result = render("""
localStorage.setItem('locale','he-IL');
await run(input.start); await run(input.fill);
return [document.querySelector('.claw-window').dir,text(section('context')),text(el('claw-thinking-note'))];
""", {"start": action._render_modal_open_js(FULL_IDENTITY),
      "fill": action._render_thinking_fill_js({"current":"default","unset":"default","levels":["default"],
                                              "state":"empty","model":"sample"})})
        self.assertEqual(result[0], "rtl")
        self.assertIn("הקשר", result[1])
        self.assertIn("sample", result[2])
        self.assertNotIn("The Gateway", result[2])

    def test_localized_task_states(self):
        for locale, labels in [
            ("en", ["Cancelled", "Timed out", "Ended", "Skipped", "Cut off"]),
            ("he", ["בוטל", "תם הזמן", "הסתיים", "דולג", "נקטע"]),
        ]:
            with self.subTest(locale=locale):
                states = ["cancelled", "timed_out", "ended", "skipped", "cut off", "future_state"]
                result = render("""
localStorage.setItem('locale',input.locale);
await run(input.start);
const labels=[];
for(const js of input.drawers){
  await run(js);
  labels.push(text(document.querySelector('[data-task-state]')).split('·')[0].trim());
}
return labels;
""", {"locale": locale, "start": action._render_modal_open_js(FULL_IDENTITY),
      "drawers": [action._render_drawer_open_js({"status": state, "title": "Sample"}) for state in states]})
                self.assertEqual(result, [*labels, "future_state"])

    def test_detail_timestamp_separates_source(self):
        result = render("""
await run(input.drawer);
await run('const requestId=null;'+input.fill);
return text(document.body);
""", {"open": action._render_modal_open_js(FULL_IDENTITY),
      "drawer": action._render_drawer_open_js(_rows()[0]), "fill": _fill(CHILD, _rows()[0])})
        self.assertRegex(result, r"Updated [0-9:]+ via pipe")

    def test_tool_result_cut_before_drawer_budget(self):
        for size in (8000, 8001):
            with self.subTest(size=size):
                items = action._drawer_run_items([{"role": "assistant", "content": [
                    {"type": "toolcall", "id": "t1", "name": "read", "arguments": {}},
                    {"type": "tool_result", "tool_use_id": "t1", "content": "x" * size, "name": "read"},
                ]}])
                item = action._cap_run_items(items, 20000)[0][0]
                self.assertEqual(item["result"], "x" * 8000)
                self.assertEqual(bool(item.get("truncated")), size > 8000)

    def test_tool_result_cut_is_explicit(self):
        item = {"kind": "tool", "result": "…" + "x" * 500}
        self.assertNotIn("truncated", action._cap_run_items([item], 1000)[0][0])
        self.assertTrue(action._cap_run_items([item], 250)[0][0]["truncated"])

    def test_fenced_code_keeps_empty_lines(self):
        code = "  first\n\n  <script> & \x60x\x60"
        result = render("""
await run(input.drawer);
await run('const requestId=null;'+input.fill);
await new Promise(r=>later(r,40));
const node=document.querySelector('[data-run]');
return [node.querySelector('pre code')?.textContent,node.querySelectorAll('script').length];
""", {"open": action._render_modal_open_js(FULL_IDENTITY),
      "drawer": action._render_drawer_open_js(_rows()[0]),
      "fill": _fill(CHILD, _rows()[0], [
          {"kind": "text", "text": "Example\n\n\x60\x60\x60sh\n" + code + "\n\x60\x60\x60"}])})
        self.assertEqual(result, [code, 0])

    def test_safe_prose_and_tool_results(self):
        result = render("""
await run(input.drawer);
await run('const requestId=null;'+input.fill);
await new Promise(r=>later(r,40));
const node=document.querySelector('[data-run]');
node.querySelector('[data-openclaw-card-button]').click();
await new Promise(r=>later(r,40));
return [text(node.querySelector('strong')),text(node.querySelector('code')),node.querySelectorAll('li').length,
Array.from(node.querySelectorAll('a'),a=>a.href),node.querySelectorAll('img,script').length,
Array.from(node.querySelectorAll('pre'),p=>p.textContent.trim())];
""", {"open": action._render_modal_open_js(FULL_IDENTITY),
      "drawer": action._render_drawer_open_js(_rows()[0]),
      "fill": _fill(CHILD, _rows()[0], [
          {"kind":"text", "text":"**one** `two` [link](https://example.org/) [bad](javascript:x)\n\n- A\n- B"},
          {"kind":"tool", "id":"call", "name":"demo", "args":"{}", "result":"<img src=x>"}])})
        self.assertEqual(result, ["one","two",2,["https://example.org/"],0,["{}","<img src=x>"]])


class ReleaseCompatibility(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        import subprocess
        import sys
        import types

        revision = "0db26f2a32a8b1309d7c509f3d63839a397d11aa"
        source = subprocess.check_output(["git", "show", revision + ":openclaw_status_action.py"])
        previous = types.ModuleType("previous_status_action")
        sys.modules[previous.__name__] = previous
        cls.addClassCleanup(sys.modules.pop, previous.__name__)
        exec(compile(source, "previous_status_action.py", "exec"), previous.__dict__)
        cls.previous = previous

    async def check_pair(self, page, server, blocked=False):
        from _test_helpers import RecordingEmitter

        response = await server.Action().action({"mode":"preview-ui"}, __user__={"id":"sample"},
                                                __event_emitter__=RecordingEmitter())
        result = render("""
document.body.innerHTML='<textarea>unsent draft</textarea><div id="message-m"><button aria-label="OpenClaw Status">Status</button></div>';
window.fetch=async (_,init)=>{
 const body=JSON.parse(init.body);
 if(body.mode==='preview-ui') return Response.json(input.response);
 if(!body.mode) {
   const js=input.answer.replaceAll('OPEN_TOKEN',body.open_id).replaceAll('PAGE_TOKEN',body.page_id);
   await run(js);
 }
 return Response.json({status:'ok'});
};
await run(input.composer);
if(input.blocked) {
 URL.createObjectURL=()=>{throw new TypeError('module load blocked')};
 window.Function=function(){throw new EvalError('private policy detail')};
}
document.querySelector('button').click();
for(let i=0;i<100&&!document.querySelector('[role=alert],[role=status]');i++)
 await new Promise(r=>later(r,15));
return [document.querySelector('textarea').value,text(document.body),!!document.querySelector('.claw-window')];
""", {"composer":page._render_composer_button_js(chat_id="test",chat_model="openclaw_gateway.default"),
      "response":response,"blocked":blocked,
      "answer":server._render_modal_open_js({**FULL_IDENTITY,"chatId":"test","openId":"OPEN_TOKEN","pageId":"PAGE_TOKEN"})})
        self.assertEqual(result[0],"unsent draft")
        self.assertIn("Reload the page.",result[1])
        self.assertNotIn("EvalError",result[1])
        self.assertNotIn("private policy detail",result[1])
        self.assertFalse(result[2])

    async def test_upgrade(self):
        await self.check_pair(self.previous, action)

    async def test_rollback(self):
        await self.check_pair(action, self.previous)

    async def test_plain_error_when_execution_is_blocked(self):
        await self.check_pair(action, action, blocked=True)


class TriggerFocusTests(unittest.TestCase):
    def test_focus_returns_to_replaced_trigger_not_editor_active_at_mount(self):
        result = render("""
document.body.innerHTML='<div id="message-m"><button id="trigger" aria-label="OpenClaw Status">Status</button></div><textarea id="editor"></textarea>';
let release;
const held=new Promise(resolve=>{release=resolve});
window.fetch=async (_,init)=>{
 const body=JSON.parse(init.body);
 if(body.mode==='preview-ui'){await held;return Response.json({code:input.bundle})}
 return Response.json({status:'ok'});
};
await run(input.composer);
const trigger=el('trigger');
trigger.focus();
trigger.click();
el('editor').focus();
release();
for(let n=0;n<100&&!document.querySelector('.claw-window');n++)await new Promise(r=>later(r,10));
if(!document.querySelector('.claw-window'))throw Error('missing frame');
await new Promise(r=>later(r,80));
trigger.replaceWith(trigger.cloneNode(true));
document.querySelector('.claw-window button.close').click();
await new Promise(r=>later(r,180));
return document.activeElement.id;
""", {"composer": action._render_composer_button_js(chat_id="test", chat_model="openclaw_gateway.default"),
      "bundle": action._STATUS_BUNDLE})
        self.assertEqual(result, "trigger")


class PreloadTests(unittest.TestCase):
    def probe(self, mode):
        return render("""
document.body.innerHTML='<div id="message-m" class="chat-assistant"><button id="trigger" aria-label="OpenClaw Status">Status</button></div>';
let count=0, release, idle, opts;
window.requestIdleCallback=(fn,options)=>{idle=fn;opts=options;return 1};
window.fetch=async (_,init)=>{
 if(JSON.parse(init.body).mode!=='preview-ui')return Response.json({status:'ok'});
 count++;
 if(input.mode==='fail')return Response.json({}, {status:503});
 if(input.mode==='retry' && count===1)throw TypeError('offline');
 if(input.mode==='held')await new Promise(r=>release=r);
 return Response.json({code:input.bundle});
};
const until=async fn=>{
 for(let n=0;n<100&&!fn();n++)await new Promise(r=>later(r,10));
 if(!fn())throw Error('condition not reached')
};
await run(input.composer);
await until(()=>idle);
const before=count;
idle({didTimeout:false,timeRemaining:()=>30});
await until(()=>count);
if(input.mode!=='held')await until(()=>!window.__clawPreviewBuild);
const trigger=el('trigger');
trigger.click();
await until(()=>trigger.hasAttribute('aria-busy') || count===2);
const busy=trigger.getAttribute('aria-busy');
if(release)release();
await until(()=>!!document.querySelector('.claw-window,[role=status]'));
return {before,count,busy,timeout:!!opts?.timeout,frame:!!document.querySelector('.claw-window'),
  cleared:!trigger.hasAttribute('aria-busy'),message:text(document.querySelector('[role=status]'))};
""", {"composer": action._render_composer_button_js(chat_id="test", chat_model="openclaw_gateway.default"),
      "bundle": action._STATUS_BUNDLE, "mode": mode})

    def test_replaced_composer_cannot_preload(self):
        counts = render("""
const queue=[];
window.requestIdleCallback=fn=>queue.push(fn);
for(const version of ['previous','current']){
  await run(input.composer);
  window.__openclawComposerBtn.version=version;
  for(let n=0;n<100&&!queue.length;n++)await new Promise(r=>later(r,10));
  if(version==='previous')window.oldIdle=queue.shift();
}
const reads=()=>fetches.filter(f=>f.body.mode==='preview-ui').length;
oldIdle();
await new Promise(r=>later(r,20));
const before=reads();
queue.shift()();
await new Promise(r=>later(r,20));
return [before,reads()];
""", {"composer": action._render_composer_button_js(chat_id="test", chat_model="openclaw_gateway.default")})
        self.assertEqual(counts, [0, 1])

    def test_tap_joins_idle_download(self):
        result = self.probe("held")
        self.assertEqual((result["before"], result["count"], result["busy"]), (0, 1, "true"))
        self.assertTrue(result["frame"] and result["cleared"])
        self.assertFalse(result["timeout"])

    def test_tap_retries_failed_preload(self):
        result = self.probe("retry")
        self.assertEqual(result["count"], 2)
        self.assertTrue(result["frame"] and result["cleared"])

    def test_repeat_failure_reports_plain_message(self):
        result = self.probe("fail")
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["message"], "Could not load Status. Reload the page.")
        self.assertTrue(result["cleared"])


class _BrowserCase(unittest.TestCase):
    def setUp(self):
        import asyncio
        from playwright.sync_api import sync_playwright
        from _test_helpers import RecordingEmitter

        self.bundle = asyncio.run(action.Action().action(
            {"mode": "preview-ui"}, __user__={"id": "sample"}, __event_emitter__=RecordingEmitter()))
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        self.page.set_default_timeout(2500)
        self.page.route("**/*", lambda r: r.fulfill(content_type="text/html", body=(
            '<!doctype html><meta name="viewport" content="width=device-width">'
            '<div id="message-m"><button aria-label="OpenClaw Status">Status</button></div>')))


class PlainHttpTests(_BrowserCase):
    def setUp(self):
        super().setUp()
        self.page.goto("http://status.test/c/test")
        self.assertEqual(self.page.evaluate("[isSecureContext,!!crypto.subtle,!!crypto.randomUUID]"), [False]*3)

    def start(self, mode):
        self.page.evaluate("""({bundle,mode,answer})=>{
          window.loads=0;
          window.requestIdleCallback=()=>1;
          window.fetch=async(url,{body,signal})=>{
            const req=JSON.parse(body);
            if(req.mode==='preview-ui'){
              loads++;
              if(mode==='hang' && loads===1)return new Response(new ReadableStream({
                start(controller){signal?.addEventListener('abort',()=>controller.error(signal.reason))}
              }));
              if(mode==='wrong')bundle.digest='wrong';
              return Response.json(bundle);
            }
            if(!req.mode)new Function(answer.replaceAll('OPEN_TOKEN',req.open_id)
              .replaceAll('PAGE_TOKEN',req.page_id))();
            if(req.mode==='subagent-detail')window.detail=req.detailRequest;
            return Response.json({status:'ok'});
          };
        }""", {"mode": mode, "bundle": self.bundle,
                "answer": action._render_modal_open_js({**FULL_IDENTITY, "chatId": "test",
                                                        "openId": "OPEN_TOKEN", "pageId": "PAGE_TOKEN"})})
        self.page.add_script_tag(content=action._render_composer_button_js(
            chat_id="test", chat_model="openclaw_gateway.default"))
        self.page.locator("#message-m button").tap()

    def test_hebrew_limits(self):
        p = self.page
        p.evaluate("localStorage.setItem('locale','he-IL')")
        p.add_script_tag(content=action._render_modal_open_js(FULL_IDENTITY))
        p.add_script_tag(content=action._render_limits_fill_js({"provider": "demo", "windows": [
            {"label": "Week", "usedPercent": 40}, {"label": "5h", "usedPercent": 20}]}))
        labels = p.locator(".limit span").all_inner_texts()
        self.assertEqual(labels, ["שבוע", "5 שעות"])

    def test_open_detail_and_back(self):
        p = self.page
        self.start("normal")
        p.wait_for_function("!!history.state?.clawRoot && !window.__openclawStatus.session.loading")
        frame = p.locator(".claw-window")
        p.wait_for_function("document.activeElement===document.querySelector('.claw-window')")
        self.assertEqual(frame.evaluate("e=>getComputedStyle(e).outlineStyle"), "none")
        p.keyboard.press("Tab")
        self.assertTrue(p.evaluate("document.activeElement.matches(':focus-visible') && getComputedStyle(document.activeElement).outlineStyle !== 'none'"))
        p.evaluate("""window.__openclawStatus.session.fill('subagents',
            {rows:[{title:'Research',status:'running',id:'task',childSessionKey:'task'}]})""")
        p.get_by_role("button", name="Research").tap()
        p.wait_for_function("!!history.state?.clawDetail && !!window.detail")
        self.assertRegex(p.evaluate("detail"), r"^[0-9a-f-]{36}$")
        p.go_back()
        p.locator(".claw-detail").wait_for(state="detached")
        self.assertTrue(p.locator(".claw-window").is_visible())
        p.go_back()
        p.locator(".claw-window").wait_for(state="detached")

        p.locator("#message-m button").tap()
        p.locator(".claw-window").wait_for()
        self.assertEqual(p.evaluate("loads"), 1)

    def test_native_action_without_composer_opens_details_on_http(self):
        p = self.page
        p.evaluate("""() => {window.fetch=async (_,init)=>{
          window.detail=JSON.parse(init.body).detailRequest;
          return Response.json({status:'ok'});
        };}""")
        p.add_script_tag(content=action._render_modal_open_js(FULL_IDENTITY))
        p.add_script_tag(content=action._render_subagents_fill_js({
            "tasks": [{"id": "child", "childSessionKey": "child", "status": "running", "title": "Research"}],
            "total": 1}))
        p.get_by_role("button", name="Research").tap()
        p.wait_for_function("!!history.state?.clawDetail && !!window.detail")
        p.go_back()
        p.locator(".claw-detail").wait_for(state="detached")
        self.assertTrue(p.locator(".claw-window").is_visible())

    def test_wrong_named_version(self):
        self.start("wrong")
        self.page.get_by_text("Status changed. Reload the page.", exact=True).wait_for()
        self.assertEqual(self.page.locator(".claw-window").count(), 0)

    def test_hanging_body_allows_retry(self):
        self.start("hang")
        self.page.get_by_text("Could not load Status. Reload the page.", exact=True).wait_for(timeout=23000)
        button = self.page.locator("#message-m button")
        self.assertIsNone(button.get_attribute("aria-busy"))
        button.tap()
        self.page.locator(".claw-window").wait_for()
        self.assertEqual(self.page.evaluate("loads"), 2)


class ReleaseGuardTests(_BrowserCase):
    def setUp(self):
        super().setUp()
        self.page.goto("http://localhost/c/test")
        self.composer = action._render_composer_button_js(chat_id="test", chat_model="openclaw_gateway.default")
        self.button = self.page.locator("#message-m button")

    def install(self):
        self.page.evaluate("""bundle=>{
          window.opens=[];
          window.requestIdleCallback=()=>1;
          window.fetch=async (_,init)=>{
            const req=JSON.parse(init.body);
            if(req.mode==='preview-ui')return Response.json(bundle);
            if(!req.mode)opens.push(req);
            return Response.json({status:'ok'});
          };
        }""", self.bundle)
        self.page.add_script_tag(content=self.composer)

    def answer(self, index):
        req = self.page.evaluate("i=>opens[i]", index)
        self.page.add_script_tag(content=action._render_modal_open_js({
            **FULL_IDENTITY, "chatId": "test", "dialogId": f"dialog-{index}",
            "pageId": req["page_id"], "openId": req["open_id"]}))

    def test_secure_context_compares_actual_bundle_bytes(self):
        self.assertTrue(self.page.evaluate("isSecureContext && !!crypto.subtle"))
        # Preserve the advertised digest but change the bytes without changing behavior.
        self.bundle["code"] += "\n/* extra bytes */"
        self.install()
        self.button.tap()
        self.page.get_by_text("Status changed. Reload the page.", exact=True).wait_for()
        self.assertEqual(self.page.evaluate("opens.length"), 0)
        self.assertEqual(self.page.locator(".claw-window").count(), 0)

    def test_older_fill_cannot_replace_newer_context(self):
        self.page.add_script_tag(content=action._render_modal_open_js(FULL_IDENTITY))
        context = self.page.locator("#openclaw-status-section-context")
        for at, model, expected in [(10, "first", "first"), (30, "latest", "latest"), (20, "late", "latest")]:
            self.page.add_script_tag(content=action._render_context_fill_js({
                "fetchedAt": at, "model": model, "provider": "demo", "context": None}))
            self.assertEqual(context.locator(".line small").inner_text().split()[-1], expected)

    def test_late_open_does_not_consume_second_tap(self):
        p = self.page
        self.install()
        self.button.tap()
        p.wait_for_function("opens.length===1 && !!history.state?.clawRoot")
        p.go_back()
        p.locator(".claw-window").wait_for(state="detached")
        self.button.tap()
        p.wait_for_function("opens.length===2")
        self.answer(0)
        self.assertTrue(p.evaluate("window.__openclawStatus.session.loading"))
        self.answer(1)
        p.wait_for_function("window.__openclawStatus.identity.dialogId==='dialog-1'")
        self.assertFalse(p.evaluate("window.__openclawStatus.session.loading"))

    def test_reload_unwinds_both_layers_before_back(self):
        p = self.page
        p.evaluate("history.pushState({host:true}, '', '/c/test')")
        self.install()
        self.button.tap()
        p.wait_for_function("opens.length===1 && !!history.state?.clawRoot")
        self.answer(0)
        p.add_script_tag(content=action._render_subagents_fill_js({
            "tasks": [{"id": "child", "childSessionKey": "child", "status": "running", "title": "Research"}],
            "total": 1}))
        p.get_by_role("button", name="Research").tap()
        p.wait_for_function("!!history.state?.clawDetail")
        p.reload()
        p.evaluate("history.replaceState({router:true}, '', location.href)")
        self.install()
        p.wait_for_function("history.state?.host===true && !history.state?.clawRoot")
        p.go_back()
        self.assertFalse(p.evaluate("!!history.state?.host || !!history.state?.clawRoot"))
