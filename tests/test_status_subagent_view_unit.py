#!/usr/bin/env python3
"""The sub-agent list and drawer on a phone (ELI-155): long tasks clamp (B1-B4, B7),
no repeated closer (B5), refresh until done (B6), in-process drawers (B10)."""

import asyncio
import json
import unittest
from unittest import mock

import test_status_action_unit  # noqa: F401  (installs the module stubs)
from _status_browser import render
from _test_helpers import action_gateway, RecordingEmitter
from test_status_action_unit import _drawer_conn, DRAWER_USER, _emitted_codes

import openclaw_status_action
from openclaw_status_action import (
    Action,
    _render_drawer_fill_js,
    _render_drawer_open_js,
    _render_modal_open_js,
    _render_subagents_fill_js,
    _subagent_row,
)

CHILD = "agent:main:subagent:aaaaaaaa-0000-0000-0000-000000000001"
OTHER = "agent:main:subagent:bbbbbbbb-0000-0000-0000-000000000002"
NOW = 1_783_790_100_000

# A real sub-agent, shortened: a 1,200-character prompt as its task.
LONG_TASK = ("Repo: private GitHub repo example/trade-bot (gh: GH_CONFIG_DIR=/home/user/.config/gh; the local clone "
             "is STALE with no commits: re-clone into your scratchpad). Workflow "
             ".github/workflows/bench.yml, code in experiments/bench/. ") + "Goal: a head-to-head, net of fees. " * 31
LONG_RESULT = "Now rewriting run.sh and the workflow into a two-phase matrix. Polling. " * 14
IDENTITY = {"chatId": "c", "messageId": "m", "sessionId": "s", "owuiModel": "x"}

def _rows():
    """A labelled child with a 1,200-character task and an unlabelled one."""
    labelled = _subagent_row({"key": CHILD, "label": "trade-bot: freqtrade head-to-head", "status": "done",
                              "startedAt": NOW - 65_000, "endedAt": NOW - 5_000}, LONG_TASK, LONG_RESULT[:240])
    unlabelled = _subagent_row({"key": OTHER, "status": "running", "startedAt": NOW - 30_000,
                                "lastMessagePreview": "Reading the noise table."}, LONG_TASK)
    return labelled, unlabelled


def _section(tasks, agents=()):
    return _render_subagents_fill_js({"tasks": list(tasks), "total": len(tasks), "agents": list(agents),
                                      "agentsTotal": len(agents), "source": "pipe", "fetchedAt": NOW,
                                      "error": None})


class TitleTests(unittest.TestCase):
    """B1: the title is the spawn label, else the task's first sentence."""

    def test_a_labelled_child_is_titled_with_its_label(self):
        labelled, _ = _rows()
        self.assertEqual(labelled["title"], "trade-bot: freqtrade head-to-head")
        self.assertEqual(labelled["task"], LONG_TASK)    # the drawer's Task section

    def test_an_unlabelled_child_gets_its_tasks_first_sentence_cut_to_60(self):
        _, unlabelled = _rows()
        self.assertLessEqual(len(unlabelled["title"]), 60)
        self.assertTrue(unlabelled["title"].startswith("Repo: private GitHub repo example/trade-bot"),
                        unlabelled["title"])
        self.assertTrue(unlabelled["title"].endswith("…"), unlabelled["title"])

    def test_a_short_first_sentence_is_the_title(self):
        row = _subagent_row({"key": CHILD, "status": "running"}, "Price out Fly.io. Then compare it with Render.")
        self.assertEqual(row["title"], "Price out Fly.io.")

    def test_no_task_and_no_label_is_the_key(self):
        self.assertEqual(_subagent_row({"key": CHILD, "status": "running"})["title"], CHILD)


class EndTimeTests(unittest.TestCase):
    """A live row has no end time, as a task row (`_task_row`): OpenClaw 2026.12.5 can list a
    child `running` with its run's `endedAt` already set (E2E run 48226753715), and the
    dialog then shows a running row with a stopped clock."""

    def test_a_running_child_whose_row_already_has_an_end_shows_none(self):
        row = _subagent_row({"key": CHILD, "status": "running", "startedAt": NOW - 21_645,
                             "endedAt": NOW})
        self.assertEqual(row["status"], "running")
        self.assertEqual(row["startedAt"], NOW - 21_645)
        self.assertIsNone(row["endedAt"])

    def test_an_ended_child_keeps_its_end(self):
        row = _subagent_row({"key": CHILD, "status": "done", "startedAt": NOW - 21_645, "endedAt": NOW})
        self.assertEqual(row["endedAt"], NOW)


class DialogRowTests(unittest.TestCase):
    """B2, B4, B7: one-line title, a status chip, the time, a 2-line preview."""

    def test_subagent_fold_follows_thread_coverage_until_tapped(self):
        def fill(rows, covered):
            return _render_subagents_fill_js({"tasks": rows, "total": len(rows), "allThreaded": covered})

        done, running = _rows()
        data = {"open": _render_modal_open_js(IDENTITY), "all": fill([running], True),
                "mixed": fill([running, done], False), "none": fill([running], False)}
        for width in (390, 1280):
            with self.subTest(width=width):
                states = render("""
const fold=()=>section('subagents').querySelector('button.fold');
const open=()=>fold().getAttribute('aria-expanded');
await run(input.all);
const states=[open(),text(fold())];
fold().click(); await drawn(); await run(input.all); states.push(open());
fold().click(); await drawn(); await run(input.mixed); states.push(open());
return states;
""", data, width=width)
                self.assertEqual(states[0], "false")
                self.assertIn("Running", states[1])
                self.assertIn("1", states[1])
                self.assertEqual(states[2:], ["true", "false"])
        for sequence, expected in [(["all", "mixed"], ["false", "true"]),
                                   (["none", "all"], ["true", "true"])]:
            self.assertEqual(render("""
const states=[];
for(const name of input.sequence){
 await run(input[name]);
 states.push(section('subagents').querySelector('button.fold').getAttribute('aria-expanded'));
}
return states;
""", {**data, "sequence": sequence}), expected)

    def test_rows_are_one_line_with_a_chip_and_a_clamped_preview(self):
        seen = render(r"""
await run(input.fill); await unfold('subagents');
return [...section('subagents').querySelectorAll('.claw-row')].map(row=>{
 const b=row.querySelector('b'), c=getComputedStyle(b);
 return {title:[text(b),{whiteSpace:c.whiteSpace,textOverflow:c.textOverflow}],
 chip:text(row.querySelector('.line small')),preview:getComputedStyle(row.querySelector(':scope > small')).webkitLineClamp};
});
""", {"open": _render_modal_open_js(IDENTITY), "fill": _section(_rows())})
        one_line = {"whiteSpace": "nowrap", "textOverflow": "ellipsis"}
        self.assertEqual(seen[0]["title"], ["trade-bot: freqtrade head-to-head", one_line])
        self.assertEqual(seen[0]["chip"], "Done")
        self.assertEqual(seen[0]["preview"], "2")
        self.assertLessEqual(len(seen[1]["title"][0]), 60)
        self.assertEqual(seen[1]["title"][1], one_line)
        self.assertEqual(seen[1]["chip"], "Running")


def _fill(key, task, items=(), **extra):
    return _render_drawer_fill_js({"childSessionKey": key, "task": task, "items": list(items), "parent": None,
                                   "earlier": None, "note": None, "latest": None, "source": "pipe",
                                   "fetchedAt": NOW, "error": None, **extra})


class DrawerHeaderTests(unittest.TestCase):
    """B2, B3, B4: a one-line title with status and time, a model and "from"
    line, a two-line task head with "Show all"; the run gets the rest."""

    def _open(self, width):
        labelled, _ = _rows()
        return _run_page(r"""
await fill(input.fill);
const panel=drawer(), body=panel.querySelector('.claw-body');
const title=panel.querySelector('header strong'),style=getComputedStyle(title);
return {
 header:[title,body.querySelector('#openclaw-drawer-meta'),body.querySelector('#openclaw-drawer-task')].map(text).join(' '),
 title:{whiteSpace:style.whiteSpace,textOverflow:style.textOverflow},
 chip:text(body.querySelector('[data-task-state]')),
 task:{lineClamp:getComputedStyle(body.querySelector('[data-openclaw-block-text]')).maxHeight},
 scroller:{minHeight:getComputedStyle(body).minHeight}, width:panel.offsetWidth,
 buttons:[...panel.querySelectorAll('header button')].map(text), tabs:panel.querySelectorAll('[data-tab]').length
};
""", {"width": width, "open": _render_modal_open_js(IDENTITY),
      "drawer": _render_drawer_open_js({**labelled, "kind": "child", "controlUiUrl": None}),
      "fill": _fill(CHILD, {**labelled, "model": "claude-opus-5-5"},
                    [{"kind": "text", "text": LONG_RESULT}],
                    parent={"title": "Investing upkeep", "chatId": "c"})})

    def test_the_header_holds_the_task_head_and_no_reply(self):
        seen = self._open(1280)
        self.assertIn("re-clone", seen["header"])                  # the task, clamped
        self.assertEqual(seen["task"]["lineClamp"], "40px")
        self.assertNotIn("two-phase matrix", seen["header"])       # the reply is the run's
        self.assertIn("trade-bot: freqtrade head-to-head", seen["header"])
        self.assertIn("claude-opus-5-5 · from Investing upkeep", seen["header"])
        self.assertEqual(seen["title"], {"whiteSpace": "nowrap", "textOverflow": "ellipsis"})
        self.assertEqual(seen["chip"], "Done")
        self.assertEqual(seen["scroller"], {"minHeight": "0px"})
        self.assertEqual(seen["tabs"], 0)

    def test_a_phone_gets_a_full_screen_sheet_with_a_back_button(self):
        phone = self._open(390)
        self.assertEqual(phone["width"], 390)
        self.assertIn("Back", phone["buttons"])
        self.assertNotIn("×", phone["buttons"])
        wide = self._open(1280)
        self.assertEqual(wide["width"], 568)
        self.assertIn("Back", wide["buttons"])

    def test_a_long_parent_name_never_clips_the_control_ui_link(self):
        # Only the model and parent shrink; the "Open in OpenClaw" link keeps its full width.
        labelled, _ = _rows()
        seen = _run_page(r"""
await fill(input.fill);
const meta=drawer().querySelector('#openclaw-drawer-meta'),info=meta.querySelector('[data-openclaw-meta-info]');
const link=meta.querySelector(':scope > a'),c=getComputedStyle(info);
return {meta:{display:getComputedStyle(meta).display,fits:meta.scrollWidth<=meta.clientWidth},
 info:{text:text(info),whiteSpace:c.whiteSpace,overflow:c.overflow,textOverflow:c.textOverflow,minWidth:c.minWidth},
 link:{inInfo:info.contains(link),flexShrink:getComputedStyle(link).flexShrink,visible:link.offsetWidth>=link.scrollWidth}};
""", {"width": 390, "open": _render_modal_open_js(IDENTITY),
      "drawer": _render_drawer_open_js({**labelled, "kind": "child",
                                         "controlUiUrl": "https://claw.example.com/chat/main/aa"}),
      "fill": _fill(CHILD, {**labelled, "model": "claude-opus-5-5"},
                    parent={"title": "Investment Bot Options Research and Long-Term Planning " * 3, "chatId": "c"})})
        self.assertEqual(seen["meta"], {"display": "flex", "fits": True})
        self.assertTrue(seen["info"]["text"].startswith("claude-opus-5-5 · from Investment Bot"))
        self.assertEqual({k: seen["info"][k] for k in ("whiteSpace", "overflow", "textOverflow", "minWidth")},
                         {"whiteSpace": "nowrap", "overflow": "hidden", "textOverflow": "ellipsis", "minWidth": "0px"})
        self.assertEqual(seen["link"], {"inInfo": False, "flexShrink": "0", "visible": True})

    def test_show_all_on_the_task_survives_a_refill(self):
        labelled, _ = _rows()
        seen = _run_page(r"""
await fill(input.fill);
const clamp=()=>getComputedStyle(drawer().querySelector('[data-openclaw-block-text]')).maxHeight;
const first=clamp();
drawer().querySelector('[data-openclaw-more]').click();
await fill(input.fill);
return {first,expanded:parseFloat(clamp())>parseFloat(first),
 scroll:getComputedStyle(drawer().querySelector('[data-openclaw-block-text]')).overflowY};
""", {"open": _render_modal_open_js(IDENTITY),
      "drawer": _render_drawer_open_js({**labelled, "kind": "child", "controlUiUrl": None}),
      "fill": _fill(CHILD, labelled)})
        self.assertEqual(seen, {"first": "40px", "expanded": True, "scroll": "auto"})


# What a filled drawer's run shows: each item's kind and text, and its notes.
_RUN_JS = """
const drawer = ()=>document.querySelector('[data-testid=openclaw-drawer-root]');
const stream = ()=>drawer().querySelector('[data-run]');
const shown=()=>Array.from(stream().children,e=>{
 const k=e.dataset.kind;
 if(k==='tool')return [k,text(e.querySelector('[data-openclaw-card-button]'))];
 if(k==='note')return [k,e.dataset.note,e.textContent.trim()];
 if(k==='user')return [k,text(e.querySelector('span'))];
 return [k,e.textContent.trim()];
});
if(input.drawer) await run(input.drawer);
const fill=async js=>{await run('const requestId=null;'+js);await new Promise(r=>later(r,30))};
"""


def _run_page(js, payload):
    return render(_RUN_JS + js, {"now": NOW, **payload}, width=payload.get("width", 390))


class RunTests(unittest.TestCase):
    """The run under the header: a read-only chat of the sub-agent's turns, cards and reply."""

    def _shown(self, fills, task=None, width=390):
        _, unlabelled = _rows()
        return _run_page(r"""
const out=[];
for(const f of input.history){await fill(f);out.push(shown())}
return out;
""", {"width": width, "open": _render_modal_open_js(IDENTITY),
      "drawer": _render_drawer_open_js({**(task or unlabelled), "kind": "child", "controlUiUrl": None}),
      "history": fills})

    def test_turns_cards_and_the_reply_in_order(self):
        _, unlabelled = _rows()
        seen = self._shown([_fill(OTHER, {**unlabelled, "status": "completed"}, [
            {"kind": "text", "text": "Reading the noise table."},
            {"kind": "tool", "id": "c1", "name": "read", "args": '{"path": "noise.csv"}', "result": "a,b"},
            {"kind": "user", "text": "Also check station 4."},
            {"kind": "text", "text": "Station 4 changed from 0.10 to 0.08."}])])
        self.assertEqual(seen[0], [["text", "Reading the noise table."], ["tool", "read"],
                                   ["user", "Also check station 4."],
                                   ["text", "Station 4 changed from 0.10 to 0.08."]])

    def test_a_running_child_says_which_step_it_is_on(self):
        _, unlabelled = _rows()
        call = {"kind": "tool", "id": "c1", "name": "read", "args": "{}", "result": "ok"}
        seen = self._shown([_fill(OTHER, unlabelled, [call]),
                            _fill(OTHER, {**unlabelled, "status": "completed", "endedAt": NOW}, [call])])
        self.assertEqual(seen[0][-1], ["note", "working", "Working… (step 2)"])
        self.assertEqual(seen[1], [["tool", "read"]])

    def test_a_running_claude_cli_child_says_its_calls_come_at_the_end(self):
        _, unlabelled = _rows()
        seen = self._shown([_fill(OTHER, unlabelled, [], note="cli-running", latest="Re-cloning the repo.")])
        self.assertEqual(seen[0], [["note", "working",
                                    "Working… tool calls appear when this run endsRe-cloning the repo."]])

    def test_a_stopped_claude_cli_child_says_its_calls_were_not_saved(self):
        _, unlabelled = _rows()
        seen = self._shown([_fill(OTHER, {**unlabelled, "status": "cancelled"},
                                  [{"kind": "text", "text": "Running the probes."}], note="cli-stopped")])
        self.assertEqual(seen[0][-1][:2], ["note", "stopped"])
        self.assertIn("its tool calls were not saved", seen[0][-1][2])

    def test_a_failed_childs_error_closes_the_run(self):
        labelled, _ = _rows()
        seen = self._shown([_fill(CHILD, {**labelled, "status": "failed", "error": "provider 529"})], labelled)
        self.assertEqual(seen[0], [["error", "provider 529"]])

    def test_failed_removed_child_keeps_both_error_and_history_explanation(self):
        labelled, _ = _rows()
        task = {**labelled, "status": "failed", "error": "provider 529"}
        note = 'Its session was removed when it ended (spawned with cleanup "delete"), so its run is no longer kept.'
        seen = self._shown([_fill(CHILD, task, note="gone", noteText=note)], labelled)
        self.assertEqual(seen[0], [["error", "provider 529"], ["note", "gone", note]])

    def test_text_is_never_html(self):
        _, unlabelled = _rows()
        seen = _run_page(r"""
await fill(input.fill);
const block=stream().querySelector('[data-kind=text]');
return {tags:[...block.querySelectorAll('*')].map(e=>e.tagName),
strong:[...block.querySelectorAll('strong')].map(text),
code:[...block.querySelectorAll('code')].map(text),
links:[...block.querySelectorAll('a')].map(e=>[text(e),e.href]), all:block.textContent};
""", {"open": _render_modal_open_js(IDENTITY),
      "drawer": _render_drawer_open_js({**unlabelled, "kind": "child", "controlUiUrl": None}),
      "fill": _fill(OTHER, {**unlabelled, "status": "completed"}, [{"kind": "text", "text":
          "Done: **config.toml is missing**, see `settings.py` and [the run](https://example.com/r/1).\n\n"
          "<img src=x onerror=alert(1)> [x](javascript:alert(1))\n\n- one\n- two"}])})
        self.assertNotIn("IMG", seen["tags"])
        self.assertEqual(seen["strong"], ["config.toml is missing"])
        self.assertEqual(seen["code"], ["settings.py"])
        self.assertEqual(seen["links"], [["the run", "https://example.com/r/1"]])
        self.assertIn("<img src=x onerror=alert(1)> [x](javascript:alert(1))", seen["all"])
        self.assertEqual(seen["tags"].count("LI"), 2)

    def test_the_reader_keeps_their_place(self):
        """At the bottom the run follows new steps; scrolled up it stays."""
        _, unlabelled = _rows()
        step = lambda n: [{"kind": "text", "text": f"Step {i}."} for i in range(n)]  # noqa: E731
        seen = _run_page(r"""
const scroller=drawer().querySelector('.claw-body');
const atEnd=()=>scroller.scrollHeight-scroller.clientHeight-scroller.scrollTop<3;
await fill(input.history[0]);
const opened=atEnd() && scroller.scrollTop>100;
scroller.scrollTop=100;
await fill(input.history[1]);
const up=scroller.scrollTop;
scroller.scrollTop=scroller.scrollHeight;
await fill(input.history[2]);
return {opened,up,bottom:atEnd()};
""", {"open": _render_modal_open_js(IDENTITY),
      "drawer": _render_drawer_open_js({**unlabelled, "kind": "child", "controlUiUrl": None}),
      "history": [_fill(OTHER, unlabelled, step(n)) for n in (55, 65, 75)]})
        self.assertEqual(seen, {"opened": True, "up": 100, "bottom": True})

    def test_earlier_steps_left_out_can_be_shown(self):
        _, unlabelled = _rows()
        seen = _run_page(r"""
await fill(input.fill);
const before=shown()[0],asked=fetches.length;
stream().querySelector('button').click();
return {before,request:fetches.slice(asked).map(r=>r.body)};
""", {"open": _render_modal_open_js(IDENTITY),
      "drawer": _render_drawer_open_js({**unlabelled, "kind": "child", "controlUiUrl": None, "server": True}),
      "fill": _fill(OTHER, {**unlabelled, "status": "completed"}, [{"kind": "text", "text": "Last."}],
                    earlier={"count": 39, "more": False})})
        self.assertEqual(seen["before"], ["earlier", "39 earlier steps not shownShow earlier steps"])
        self.assertEqual(len(seen["request"]), 1)
        self.assertEqual(seen["request"][0]["mode"], "subagent-detail")
        self.assertTrue(seen["request"][0]["earlier"])


class FinalReplyTests(unittest.IsolatedAsyncioTestCase):
    """B5: the run ends with the reply once, not the `cli-assistant:<run>` closer."""

    async def _items(self, messages):
        async def send_request(method, params, timeout=5):
            if method == "sessions.describe":
                return {"session": {"key": CHILD, "status": "done", "startedAt": 1, "endedAt": 2}}
            if method == "chat.history":
                return {"messages": messages}
            raise AssertionError(f"unexpected RPC: {method}")

        emitted = []
        emitter = RecordingEmitter(emitted)

        with action_gateway(_drawer_conn(send_request)):
            await Action()._run_subagent_detail({"mode": "subagent-detail", "taskId": CHILD}, {"id": DRAWER_USER}, emitter)
        code = [c for c in _emitted_codes(emitted) if "session?.receive(" in c][-1]
        return json.JSONDecoder().raw_decode(code.split("session?.receive(", 1)[1])[0]["items"]

    async def test_status_thread_creation_while_open(self):
        import tempfile
        from types import SimpleNamespace
        import openclaw_pipe as pipe

        with tempfile.TemporaryDirectory() as directory:
            owner = SimpleNamespace(valves=SimpleNamespace(STATE_DIR=directory, AGENT_ID="main",
                                    NATIVE_THREADS=True, NATIVE_THREAD_USERS="alice"))
            root = pipe._owui_session_key("main", "alice", "chat")
            link = pipe._ThreadLink("alice", "chat", "child", root, root, CHILD, "run")
            store = pipe._ThreadStore(directory)
            row = dict(id=CHILD, childSessionKey=CHILD, status="running", title="Walk")
            conn = SimpleNamespace(_thread_pipe=owner, _thread_creating={}, _thread_queues={})
            owner._status_all_threaded = pipe.Pipe._status_all_threaded.__get__(owner)

            async def fill(new=False):
                covered = await openclaw_status_action._status_thread_coverage(
                    conn, "alice", "chat", {CHILD: row}, {CHILD} if new else set())
                return _render_subagents_fill_js({"tasks": [row], "total": 1, "allThreaded": covered})

            start = await fill(new=True)
            conn._thread_creating[CHILD] = object()
            store.reserve(link, anchor="anchor", reply="reply", label="Walk", created=False)
            reserved = await fill()
            mixed = {CHILD: row, OTHER: {"status": "done"}}
            self.assertFalse(await openclaw_status_action._status_thread_coverage(
                conn, "alice", "chat", mixed, {OTHER}))
            self.assertFalse(await openclaw_status_action._status_thread_coverage(
                conn, "alice", "chat", {"agent:main:acp:x": row}, {"agent:main:acp:x"}))
            conn._thread_creating.clear()
            failed = await fill()
            self.assertEqual(await fill(new=True), failed)  # a failed reservation is not new
            store.mark_created(link)
            meta = dict(internal=True, openclaw_thread="v1", type="subagent", parent_chat_id="chat")
            with mock.patch.object(pipe, "_status_thread_rows", return_value={"child": meta}):
                created = await fill()
            for final, tap, expected in [(created, False, "false"), (failed, False, "true"),
                                         (created, True, "true"), (failed, True, "true"),
                                         (failed, 2, "false")]:
                states = render("""
const fold=()=>section('subagents').querySelector('button.fold');
const open=()=>fold().dataset.open;
await run(input.start); const states=[open()];
await run(input.reserved); states.push(open());
for(let i=0;i<input.tap;i++){fold().click();await drawn()}
await run(input.final); states.push(open());
await run(input.created); states.push(open());
return states;
""", {"open": _render_modal_open_js(IDENTITY), "fills": [_section([])], "start": start,
      "reserved": reserved, "final": final, "created": created, "tap": tap}, width=390)
                self.assertEqual(states, ["false", "false", expected, expected])

    async def test_a_claude_cli_run_ends_with_its_last_turn_not_the_closer(self):
        report = "The baseline won out-of-sample: +48.2%."
        items = await self._items([
            {"role": "assistant", "stopReason": "tool_use",
             "content": [{"type": "toolcall", "id": "t1", "name": "Bash", "arguments": {}}]},
            {"role": "assistant", "stopReason": "end_turn", "content": [{"type": "text", "text": report}]},
            {"role": "assistant", "stopReason": "stop", "idempotencyKey": "cli-assistant:run-1",
             "__openclaw": {"idempotencyKey": "cli-assistant:run-1"},
             "content": [{"type": "text", "text": "Now rewriting run.sh.\n\nPolling.\n\n" + report}]},
        ])
        self.assertEqual([(i["kind"], i.get("text") or i.get("name")) for i in items],
                         [("tool", "Bash"), ("text", report)])

    async def test_the_gateways_own_runtime_ends_with_its_last_text(self):
        items = await self._items([
            {"role": "assistant", "content": [
                {"type": "text", "text": "Reading the README."},
                {"type": "toolCall", "id": "c1", "name": "read", "arguments": {}},
                {"type": "text", "text": "Fly.io: about $3 a month."}]},
        ])
        self.assertEqual([i["kind"] for i in items], ["text", "tool", "text"])
        self.assertEqual(items[-1]["text"], "Fly.io: about $3 a month.")


class PollTests(unittest.IsolatedAsyncioTestCase):
    """B6, B10: refresh until the end; stop when closed; no stale fills."""

    async def test_one_request_fills_once_and_returns(self):
        """The page polls, so nothing keeps polling for a closed drawer."""
        describes = []

        async def send_request(method, params, timeout=5):
            if method == "sessions.describe":
                describes.append(params["key"])
                return {"session": {"key": CHILD, "status": "running", "startedAt": 1}}
            if method == "chat.history":
                return {"messages": []}
            raise AssertionError(f"unexpected RPC: {method}")

        async def emitter(_evt):
            return None

        with action_gateway(_drawer_conn(send_request)):
            result = await asyncio.wait_for(Action()._run_subagent_detail(
                {"mode": "subagent-detail", "taskId": CHILD}, {"id": DRAWER_USER}, emitter), 5)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(describes, [CHILD])

    def _poll_page(self, steps_js):
        _, unlabelled = _rows()
        return render(r"""
await run(input.fill);
const refreshes=()=>fetches.filter(r=>r.body.mode==='subagent-detail').length;
const advance=async seconds=>{
 for(let i=0;i<seconds;i+=2){
  now+=2000;
  const due=[...pending.values()];pending.clear();
  await Promise.all(due.map(fn=>fn()));
 }
};
section('subagents').querySelector('button.claw-row').click();
await new Promise(resolve=>later(resolve,30));
""" + steps_js, {"open": _render_modal_open_js({**IDENTITY, "subagentPollMs": 2000}), "fill": _section([unlabelled]),
                 "done": _fill(OTHER, {**unlabelled, "status": "completed", "endedAt": NOW})})

    def test_the_drawer_refreshes_past_15_minutes_until_the_child_ends(self):
        seen = self._poll_page(r"""
await advance(15 * 60);
const at15 = refreshes();
await advance(5 * 60);
const at20 = refreshes();
await run('const requestId=null;'+input.done);
await advance(60);
return {at15,at20,after:refreshes(),timers:pending.size};
""")
        self.assertGreater(seen["at15"], 300)
        self.assertGreater(seen["at20"], seen["at15"] + 100)
        self.assertLessEqual(seen["after"], seen["at20"] + 1)
        self.assertEqual(seen["timers"], 0)

    def test_closing_the_drawer_stops_its_refresh(self):
        seen = self._poll_page(r"""
await advance(10);
const before = refreshes();
document.querySelector('[data-testid=openclaw-drawer-root] header button').click();
await new Promise(resolve=>later(resolve,400));
await advance(60);
return {before,after:refreshes(),open:!!document.querySelector('[data-testid=openclaw-drawer-root]'),timers:pending.size};
""")
        self.assertGreater(seen["before"], 1)
        self.assertEqual(seen["after"], seen["before"])
        self.assertFalse(seen["open"])
        self.assertEqual(seen["timers"], 0)

    def test_a_fill_for_another_sub_agent_leaves_the_open_drawer_alone(self):
        labelled, unlabelled = _rows()
        seen = _run_page(r"""
await fill(input.stale);
return {run:text(stream()),chip:[text(drawer().querySelector('[data-task-state]'))]};
""", {"open": _render_modal_open_js({**IDENTITY, "subagentPollMs": 2000}),
      "drawer": _render_drawer_open_js({**unlabelled, "kind": "child", "controlUiUrl": None}),
      "stale": _fill(CHILD, labelled, [{"kind": "text", "text": LONG_RESULT}])})
        self.assertEqual(seen["chip"], ["Running"])
        self.assertNotIn("two-phase matrix", seen["run"])


async def _drawer_fill(send_request, body=None, user=None):
    """Run one drawer request on a fake Gateway; returns its DATA and RPCs."""
    emitted = []
    emitter = RecordingEmitter(emitted)

    conn = _drawer_conn(send_request)
    with action_gateway(conn):
        await Action()._run_subagent_detail({"mode": "subagent-detail", "taskId": CHILD, "opened": True,
                                             **(body or {})}, user or {"id": DRAWER_USER}, emitter)
    code = [c for c in _emitted_codes(emitted) if "session?.receive(" in c][-1]
    return (json.JSONDecoder().raw_decode(code.split("session?.receive(", 1)[1])[0],
            [(c.args[0], c.args[1]) for c in conn.send_request.call_args_list])


class RunReadTests(unittest.IsolatedAsyncioTestCase):
    """How much of the run one read carries, and what a claude-cli child shows."""

    async def test_a_run_over_the_byte_budget_keeps_its_newest_steps(self):
        big = "x" * 7000
        history = []
        for i in range(80):
            history.append({"role": "assistant", "content": [
                {"type": "text", "text": f"Step {i}."},
                {"type": "toolCall", "id": f"call_{i}", "name": "read", "arguments": {}}]})
            history.append({"role": "toolResult", "toolCallId": f"call_{i}", "toolName": "read",
                            "content": [{"type": "text", "text": big}]})
        history.append({"role": "assistant", "content": [{"type": "text", "text": "Step 80."}]})

        async def send_request(method, params, timeout=5):
            if method == "sessions.describe":
                return {"session": {"key": CHILD, "status": "done", "startedAt": 1, "endedAt": 2}}
            if method == "chat.history":
                return {"messages": history, "totalMessages": 80, "hasMore": False}
            raise AssertionError(method)

        data, _rpcs = await _drawer_fill(send_request)
        self.assertLess(len(json.dumps(data["items"])), openclaw_status_action._DRAWER_RUN_BYTES)
        self.assertEqual(data["items"][-1]["text"], "Step 80.")
        self.assertEqual(data["earlier"], {"count": 161 - len(data["items"]), "more": False})
        self.assertGreater(data["earlier"]["count"], 0)

    def test_one_step_over_the_budget_keeps_its_end(self):
        items, dropped = openclaw_status_action._cap_run_items(
            [{"kind": "text", "text": "a" * 10}, {"kind": "text", "text": "b" * 5000 + "END"}], 1000)
        self.assertEqual(dropped, 1)
        self.assertTrue(items[0]["text"].startswith("…"))
        self.assertTrue(items[0]["text"].endswith("END"))
        self.assertLess(len(json.dumps(items)), 1000)

    async def test_show_earlier_steps_reads_every_page(self):
        def step(text):
            return [{"role": "user", "content": "Go on."},
                    {"role": "assistant", "content": [{"type": "text", "text": text}]}]
        pages = {0: (step("Newest."), 1200), 1000: (step("Oldest."), None)}

        async def send_request(method, params, timeout=5):
            if method == "sessions.describe":
                return {"session": {"key": CHILD, "status": "done", "startedAt": 1, "endedAt": 2}}
            if method == "chat.history":
                msgs, nxt = pages[params.get("offset", 0)]
                return {"messages": msgs, "hasMore": nxt is not None, "nextOffset": 1000 if nxt else None}
            raise AssertionError(method)

        first, _ = await _drawer_fill(send_request)
        self.assertEqual([i["text"] for i in first["items"]], ["Go on.", "Newest."])
        self.assertEqual(first["earlier"], {"count": 0, "more": True})
        everything, rpcs = await _drawer_fill(send_request, {"earlier": True})
        self.assertEqual([i["text"] for i in everything["items"]], ["Go on.", "Oldest.", "Go on.", "Newest."])
        self.assertIsNone(everything["earlier"])
        self.assertEqual([p.get("offset") for m, p in rpcs if m == "chat.history"], [None, 1000])

    async def test_a_running_claude_cli_child_shows_its_latest_line(self):
        async def send_request(method, params, timeout=5):
            if method == "sessions.describe":
                return {"session": {"key": CHILD, "status": "running", "startedAt": 1,
                                    "agentRuntime": {"id": "claude-cli"}}}
            if method == "chat.history":
                return {"messages": [{"role": "user", "content": "[Subagent Context] x\n[Subagent Task]\nDo X."}]}
            if method == "sessions.list":
                return {"sessions": [{"key": CHILD, "lastMessagePreview": "Re-cloning the repo."}]}
            raise AssertionError(method)

        data, _ = await _drawer_fill(send_request)
        self.assertEqual((data["note"], data["latest"], data["items"]), ("cli-running", "Re-cloning the repo.", []))

    async def test_a_stopped_claude_cli_child_says_its_calls_were_lost(self):
        async def send_request(method, params, timeout=5):
            if method == "sessions.describe":
                return {"session": {"key": CHILD, "status": "killed", "startedAt": 1, "endedAt": 2,
                                    "agentRuntime": {"id": "claude-cli"}}}
            if method == "chat.history":
                return {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "Running."}]}]}
            raise AssertionError(method)

        data, _ = await _drawer_fill(send_request)
        self.assertEqual((data["task"]["status"], data["note"]), ("cancelled", "cli-stopped"))

    async def test_a_native_child_needs_no_note(self):
        async def send_request(method, params, timeout=5):
            if method == "sessions.describe":
                return {"session": {"key": CHILD, "status": "killed", "startedAt": 1, "endedAt": 2,
                                    "agentRuntime": {"id": "openclaw"}}}
            if method == "chat.history":
                return {"messages": []}
            raise AssertionError(method)

        data, _ = await _drawer_fill(send_request)
        self.assertIsNone(data["note"])

    async def test_a_bare_history_task_fills_the_drawer_when_the_preview_is_cut(self):
        """2026.12.15 (ELI-441): the preview ends before the task and chat.history shows the task bare."""
        cut = "<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>\n\n[Subagent Context] You are running as a subagent." + "x" * 800

        async def send_request(method, params, timeout=5):
            if method == "sessions.describe":
                return {"session": {"key": CHILD, "status": "running", "startedAt": 1,
                                    "agentRuntime": {"id": "openclaw"}}}
            if method == "chat.history":
                return {"messages": [{"role": "user", "content": "E2E_SLOW:20 E2E_CHILDTASK"}]}
            if method == "sessions.preview":
                return {"previews": [{"key": CHILD, "items": [{"role": "user", "text": cut[:800] + "..."}]}]}
            raise AssertionError(method)

        data, _ = await _drawer_fill(send_request)
        self.assertEqual(data["task"]["task"], "E2E_SLOW:20 E2E_CHILDTASK")
        self.assertNotIn("user", [i["kind"] for i in data["items"]])

    async def test_a_cut_spawn_preamble_is_not_a_cli_childs_latest_line(self):
        cut = "<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>\n\n[Subagent Context] You are running as a subagent." + "x" * 200

        async def send_request(method, params, timeout=5):
            if method == "sessions.list":
                return {"sessions": [{"key": CHILD, "lastMessagePreview": cut}]}
            raise AssertionError(method)

        conn = _drawer_conn(send_request)
        self.assertIsNone(await openclaw_status_action._latest_preview(conn, CHILD))

    async def test_the_first_fill_names_where_it_came_from(self):
        chat = "11111111-2222-3333-4444-555555555555"
        user = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        parent_child = "agent:main:subagent:cccccccc-0000-0000-0000-000000000003"

        def gateway(spawned_by):
            async def send_request(method, params, timeout=5):
                if method == "sessions.describe" and params["key"] == CHILD:
                    return {"session": {"key": CHILD, "status": "done", "startedAt": 1, "endedAt": 2,
                                        "spawnedBy": spawned_by}}
                if method == "sessions.describe":
                    return {"session": {"key": parent_child, "label": "Benchmark lead"}}
                if method == "chat.history":
                    return {"messages": []}
                raise AssertionError(method)
            return send_request

        with mock.patch("openclaw_status_action._load_owui_chat",
                        new=mock.AsyncMock(return_value={"title": "Forecast app upkeep"})) as load:
            data, _ = await _drawer_fill(gateway(f"agent:main:openwebui-{user}-{chat}"), {"first": True},
                                         {"id": user})
            later, rpcs = await _drawer_fill(gateway(f"agent:main:openwebui-{user}-{chat}"), {}, {"id": user})
        self.assertEqual(data["parent"], {"title": "Forecast app upkeep", "chatId": chat})
        load.assert_awaited_once_with(chat, user)
        self.assertIsNone(later["parent"])                       # read once, with the first fill
        nested, _ = await _drawer_fill(gateway(parent_child), {"first": True})
        self.assertEqual(nested["parent"], {"title": "Benchmark lead", "childKey": parent_child})


class InProcessAgentDetailTests(unittest.TestCase):
    """B10: an in-process agent opens the same sheet from its tool card."""

    def test_an_agent_row_opens_its_task_and_result(self):
        """Its task is the opening turn, its result the reply."""
        agent = {"id": "t2", "title": "Broker research", "state": "returned", "startedAt": NOW - 60_000,
                 "task": "Compare IBKR and Trading212 for a small account.", "result": "IBKR: lower fees."}
        seen = _run_page(r"""
await run(input.fill); await unfold('agents');
section('agents').querySelector('.claw-row').click();
await new Promise(r=>later(r,30));
return {title:[text(drawer().querySelector('header strong'))],chip:[text(drawer().querySelector('[data-task-state]'))],
 run:shown(),taskHead:drawer().querySelectorAll('#openclaw-drawer-task').length,fetches:fetches.length};
""", {"open": _render_modal_open_js(IDENTITY),
                     "fill": openclaw_status_action._render_agents_fill_js(
                         {"agents": [agent], "total": 1, "fetchedAt": NOW, "error": None})})
        self.assertEqual(seen["title"], ["Broker research"])
        self.assertEqual(seen["chip"], ["Returned"])
        self.assertEqual(seen["run"], [["user", "Compare IBKR and Trading212 for a small account."],
                                       ["text", "IBKR: lower fees."]])
        self.assertEqual(seen["taskHead"], 0)
        self.assertEqual(seen["fetches"], 0)

    def test_agent_result_preserves_paragraph_breaks(self):
        agent = {"id": "a", "title": "Research", "state": "returned", "result": "First.\n\nSecond."}
        seen = _run_page("""
await run(input.fill); await unfold('agents');
section('agents').querySelector('.claw-row').click();
await new Promise(r=>later(r,30));
return drawer().querySelector('[data-kind=text]').innerText;
""", {"open": _render_modal_open_js(IDENTITY),
      "fill": openclaw_status_action._render_agents_fill_js(
          {"agents": [agent], "total": 1, "fetchedAt": NOW, "error": None})})
        self.assertEqual(seen, agent["result"])

    def test_agent_rows_carry_the_cards_task_and_result(self):
        from test_status_subagents_unit import _agents_chat
        rows = {r["title"]: r for r in openclaw_status_action._agent_call_rows(_agents_chat())}
        self.assertEqual(rows["Broker research"]["result"], "[Subagent hand-back] Brokers: IBKR")
        self.assertIsNone(rows["Benchmark run"]["result"])


if __name__ == "__main__":
    unittest.main()


class SpawnMessageShapeTests(unittest.TestCase):
    """ELI-164: 2026.10.10 keeps the wrapped spawn prompt in
    `__openclaw.modelPromptProjection.text`; the task is read from there."""

    WRAPPED = ("<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>\n\n[Subagent Context] You are running as a subagent "
               "(depth 1/5). Complete the current [Subagent Task]; inherited conversation is background "
               "context, not your assignment.\n\n[Subagent Task]\n\n<<<END_OPENCLAW_INTERNAL_CONTEXT>>>\n\n"
               "Price out Fly.io.\n\n<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>\n\nBegin. Execute the assigned "
               "task to completion.\n\n<<<END_OPENCLAW_INTERNAL_CONTEXT>>>")

    def messages(self):
        return [
            {"role": "user", "content": "Price out Fly.io.", "idempotencyKey": "r1:user",
             "__openclaw": {"senderIsOwner": False,
                            "modelPromptProjection": {"version": 1, "text": self.WRAPPED}}},
            {"role": "assistant", "content": [{"type": "text", "text": "Fly.io: $5 a month."}]},
            {"role": "user", "content": "Also Render."},
            {"role": "assistant", "content": [{"type": "text", "text": "Render: $7."}]},
        ]

    def test_the_task_comes_from_the_projected_prompt(self):
        self.assertEqual(openclaw_status_action._spawn_task_of(self.messages()), "Price out Fly.io.")

    def test_the_spawn_message_is_not_a_turn_of_the_run(self):
        items = openclaw_status_action._drawer_run_items(self.messages())
        self.assertEqual([(i["kind"], i.get("text")) for i in items],
                         [("text", "Fly.io: $5 a month."), ("user", "Also Render."), ("text", "Render: $7.")])

    def test_the_9x_shape_still_reads(self):
        old = [{"role": "user", "content": self.WRAPPED}] + self.messages()[1:]
        self.assertEqual(openclaw_status_action._spawn_task_of(old), "Price out Fly.io.")
        self.assertEqual(openclaw_status_action._drawer_run_items(old)[0]["kind"], "text")
