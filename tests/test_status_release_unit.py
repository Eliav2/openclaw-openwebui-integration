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

    def test_safe_prose_and_tool_results(self):
        result = render("""
await run(input.drawer);
await run('const requestId=null;'+input.fill);
await new Promise(r=>later(r,40));
const node=document.querySelector('[data-run]');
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
