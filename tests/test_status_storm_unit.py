#!/usr/bin/env python3
"""ELI-600: the Status dialog must not turn into a request storm.

Open WebUI emits an Action's events to a room of every page the user has open,
so the dialog's script and its fills run on each of them, and each page asked
the Action again after each fill. Two pages made the asks double every round
(6, 8, 16, 32, 64, 127 a second in production), each holding a database session.

The pages here share one room in a node process (a vm context each, the fake DOM
of the other status suites); a small server model parks `scheduled-rows` asks and
broadcasts a fill per parked ask on each cron event, as the Action does."""

import json
import unittest

import test_status_action_unit  # noqa: F401  (installs the module stubs)
from _status_browser import render
from test_status_action_unit import _render_modal_open_js

import openclaw_status_action as action

NOW = 1_000_000
ROUNDS = 6
ASK_MAX = 30                      # the dialog's ask cap per 10 s (action.py ASK_MAX)
IDENTITY = {"chatId": "c", "messageId": "m", "sessionId": "s", "owuiModel": "x", "dialogId": "d1", "subagentPollMs": 12345}

_ROOM_JS = """
const perPage={},perRound=[];
let asks=0,parked=[];
const pages=input.pages.map(spec=>{
 const frame=document.createElement('iframe');
 document.body.append(frame);
 const w=frame.contentWindow;
 w.__openclawPageId=spec.pageId;
 w.Date.now=()=>input.now;
 perPage[spec.name]=0;
 w.fetch=async(_,init)=>{
  const body=JSON.parse(init.body);
  if(body.mode==='scheduled-rows'){
   asks++;perPage[spec.name]++;
   if(input.oneFollow)parked=parked.filter(id=>id!==body.dialogId);
   parked.push(body.dialogId);
  }
  return Response.json({});
 };
 return code=>w.Function(code)();
});
async function broadcast(code){
 for(const page of pages)page(code);
 await Promise.resolve();await Promise.resolve();
}
await broadcast(input.opening);
await broadcast(input.fill);
for(let i=0;i<input.rounds;i++){
 asks=0;
 if(input.hot){
  for(let guard=0;parked.length && guard<5000;guard++){parked.shift();await broadcast(input.fill)}
 } else {
  const due=parked;parked=[];
  for(const id of due)await broadcast(input.fill);
 }
 perRound.push(asks);
}
return {perRound,perPage};
"""


def _room(*, page_ids, one_follow=False, hot=False, rounds=ROUNDS):
    """Ask counts per cron round for two pages of one user showing one chat."""
    fill = action._render_scheduled_fill_js({
        "rows": [], "total": 0, "revision": "r1", "source": "pipe", "fetchedAt": NOW, "error": None})
    guard = getattr(action, "_for_dialog", lambda code, _dialog_id: code)
    identity = {**IDENTITY, **({"pageId": page_ids[0]} if page_ids[0] else {})}
    return render(_ROOM_JS, {
        "now": NOW, "rounds": rounds, "hot": hot, "oneFollow": one_follow,
        "pages": [{"name": "A", "pageId": page_ids[0]}, {"name": "B", "pageId": page_ids[1]}],
        "opening": _render_modal_open_js(identity),
        "fill": guard(fill, IDENTITY["dialogId"]),
    })


class StatusStormTests(unittest.TestCase):

    def test_two_pages_of_one_user_do_not_double_the_asks_every_round(self):
        """The production shape: the composer's click on page A; page B of the
        same user receives the same events. The asks stay at one per round, with no
        help from the server (each parked ask would otherwise double them)."""
        seen = _room(page_ids=("pa", "pb"))
        self.assertEqual(seen["perRound"], [1] * ROUNDS, seen)

    def test_the_native_button_shows_the_dialog_on_every_page_but_stays_linear(self):
        """No page id (the native action button): both pages show the dialog,
        yet one follow per dialog keeps the asks at one per page per round."""
        seen = _room(page_ids=(None, None), one_follow=True)
        self.assertEqual(seen["perRound"], [2] * ROUNDS, seen)

    def test_an_endless_answer_loop_is_halted_by_the_asks_cap(self):
        """Seatbelt: whatever makes a server answer every ask with a fill, a
        dialog stops asking after ASK_MAX in 10 s (the clock stands still here)."""
        seen = _room(page_ids=("pa", "pb"), hot=True, rounds=1)
        self.assertLessEqual(max(seen["perPage"].values()), ASK_MAX, seen)

    def test_the_ask_cap_counts_per_dialog_and_never_blocks_the_close(self):
        page = r"""
const s=window.__openclawStatus.session;
const results=await Promise.allSettled(Array.from({length:40},()=>s.ask('x')));
await s.ask('status-closed');
return {sent:fetches.filter(r=>r.body.mode==='x').length,
 closed:fetches.filter(r=>r.body.mode==='status-closed').length,
 halted:results.filter(r=>r.status==='rejected').length};
        """
        seen = render(page, {"now": NOW, "open": _render_modal_open_js(IDENTITY)})
        self.assertEqual(seen, {"sent": ASK_MAX, "closed": 1, "halted": 40 - ASK_MAX})

    def test_a_dialog_opens_only_on_the_page_that_asked(self):
        page = r"""
await run(input.opening);
return {open:!!document.querySelector('[data-testid=openclaw-status-modal-root]')};
        """
        for page_id, want in (("pa", True), ("pb", False)):
            with self.subTest(page=page_id):
                js = f"window.__openclawPageId = {json.dumps(page_id)};\n"
                seen = render(js + page, {
                    "now": NOW, "opening": _render_modal_open_js({**IDENTITY, "pageId": "pa"})})
                self.assertIs(seen["open"], want)

    def test_every_status_request_is_logged_with_its_mode(self):
        import asyncio
        from unittest import mock
        lines = []
        with mock.patch.object(action, "pipe_log", side_effect=lines.append):
            asyncio.run(action.Action().action(
                {"mode": "status-closed", "dialogId": "abcdef1234"}, __user__={"id": "u"},
                __event_emitter__=None))
        self.assertIn("[status-action] request mode=status-closed dialog=abcdef12", lines)

    def test_a_dialogs_polls_are_logged_once_a_minute_with_their_count(self):
        from unittest import mock
        lines, clock = [], [1000.0]
        action._poll_log.clear()
        with mock.patch.object(action, "pipe_log", side_effect=lines.append), \
                mock.patch.object(action.time, "time", side_effect=lambda: clock[0]):
            for _ in range(24):                       # two minutes of 5 s background polls
                action._log_request("background-rows", "abcdef1234")
                clock[0] += 5
            action._log_request("status", None)       # not a poll: always logged
            action._log_request("status", None)
        polls = [line for line in lines if "background-rows" in line]
        self.assertEqual(len(polls), 3, polls)         # the first, the count of the rest, the next window's first
        self.assertIn("(+12 more in the last minute)", polls[1])
        self.assertEqual(sum("mode=status dialog=-" in line for line in lines), 2)

    def test_rejected_open_closes_only_its_own_server_dialog(self):
        page = r"""
window.__openclawPageId='here';
await run(input.current.replace("ClawPreview.open(id);","window.savedUI=ClawPreview;ClawPreview.open(id);"));
const active=window.__openclawStatus;
window.__clawPreviewBuild={protocol:1,digest:input.digest,ready:Promise.resolve(window.savedUI)};
for (const js of [input.dismissed,input.replaced,input.duplicate,input.other]) await run(js);
return [fetches.map(r=>[r.body.mode,r.body.dialogId]),window.__openclawStatus.identity.dialogId];
        """
        def modal(dialog, opening=None, owner="here"):
            return _render_modal_open_js({**IDENTITY, "dialogId": dialog, "openId": opening, "pageId": owner})

        seen = render(page, {
            "now": NOW, "digest": __import__("hashlib").sha256(action._STATUS_BUNDLE.encode()).hexdigest(), "dismissed": modal("first", "one"), "current": modal("latest"),
            "replaced": modal("second", "two"), "duplicate": modal("latest", "three"),
            "other": modal("foreign", "four", "elsewhere")})
        self.assertEqual(seen, [[["status-closed", "first"], ["status-closed", "second"]], "latest"])

    def test_closing_status_tears_down_its_running_drawer_first(self):
        page = r"""
const s=window.__openclawStatus;
s.session.show({kind:'child',childSessionKey:'child',status:'running',title:'Work'});
await new Promise(resolve=>later(resolve,30));
const drawer=document.querySelector('[data-testid=openclaw-drawer-root]');
const before=drawer.isConnected && pending.size===1;
s.closeDialog();
await new Promise(resolve=>later(resolve,30));
return [before,drawer.isConnected,pending.size,!!window.__openclawStatus];
        """
        seen = render(page, {"now": NOW, "open": _render_modal_open_js(IDENTITY)})
        self.assertEqual(seen, [True, False, 0, False])

    def test_a_dialog_that_replaces_another_tells_the_action_the_old_one_closed(self):
        page = r"""
await run(input.first);await run(input.second);
await new Promise(resolve=>later(resolve,50));
return {sent:fetches.map(r=>[r.body.mode,r.body.dialogId]),open:document.querySelectorAll('[data-testid=openclaw-status-modal-root]').length};
        """
        seen = render(page, {
            "now": NOW, "first": _render_modal_open_js({**IDENTITY, "dialogId": "d-old"}),
            "second": _render_modal_open_js({**IDENTITY, "dialogId": "d-new"})})
        self.assertEqual(seen, {"sent": [["status-closed", "d-old"]], "open": 1})


if __name__ == "__main__":
    unittest.main()
