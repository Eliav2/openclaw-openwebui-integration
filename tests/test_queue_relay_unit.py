"""Server-side queue wiring, cancellation help and the stream sent to an open tab."""

import copy
import functools
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from _test_stubs import install_stubs

install_stubs()

import openclaw_pipe as oc  # noqa: E402


class CancelHelpTests(unittest.TestCase):
    def test_generated_grace_help_describes_api_fallback_not_browser_interception(self):
        docs = (Path(__file__).resolve().parents[1] / "docs/configuration.md").read_text()
        section = docs.split("### INTERRUPT_GRACE_SECONDS\n", 1)[1].split("\n### ", 1)[0]
        self.assertIn("request ID", section)
        self.assertIn("event callback", section)
        self.assertIn("Stop", section)
        self.assertIn("Send now", section)
        self.assertNotIn("asks the page", section)
        self.assertNotIn("non-English", section)


class ListenerOwnershipTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def original(request, chat_id, user, user_message, parent_id):
            return True

        async def get_queued_messages(chat_id, user_id, reply_id):
            return []

        async def insert_queued_turn(chat_id, user, reply_id, queued, assistant_meta):
            return None

        self.orig = original
        self.mod = SimpleNamespace(queue_user_message=original, get_queued_messages=get_queued_messages,
                                   insert_queued_turn=insert_queued_turn)
        modules = patch.dict(sys.modules, {"open_webui.utils.subagents": self.mod})
        modules.start()
        self.addCleanup(modules.stop)

    async def test_direct_by_default_scoped_to_parent_function(self):
        self.assertTrue(oc.Pipe.Valves().AUTO_SEND_WHILE_RUNNING)
        lookup = AsyncMock()
        chats = SimpleNamespace(Chats=SimpleNamespace(get_message_by_id_and_message_id=lookup))
        with patch.dict(sys.modules, {"open_webui.models.chats": chats}):
            for fid, direct in (("one", True), ("two", False)):
                with patch.object(oc, "_composer_own_function_id", return_value=fid):
                    oc._ensure_no_owui_hold(lambda value=direct: value)
            for model, held in (("one.default", False), ("two.default", True), ("other", True)):
                lookup.return_value = {"model": model}
                self.assertIs(await self.mod.queue_user_message(None, "chat", SimpleNamespace(id="u"),
                                                                {"content": "hello"}, "r"), held)

    async def test_direct_workspace_model_uses_base(self):
        lookup = AsyncMock(return_value={"model": "custom"})
        chats = SimpleNamespace(Chats=SimpleNamespace(get_message_by_id_and_message_id=lookup))
        with patch.dict(sys.modules, {"open_webui.models.chats": chats}), patch.object(
                oc, "resolve_base_model", AsyncMock(return_value="openclaw_gateway.default")):
            oc._ensure_no_owui_hold(lambda: True)
            self.assertFalse(await self.mod.queue_user_message(None, "chat", SimpleNamespace(id="u"), {}, "r"))

    def test_exec_wait_only_on_interrupting_gateways(self):
        renderer = oc._TurnRenderer("en")
        renderer._active_tool_names["call"] = "exec"
        t = oc._PipeTurn.__new__(oc._PipeTurn)
        t.session_runtime, t.session_key = "openclaw", "s"
        t.conn = SimpleNamespace(_turn_pumps={}, _run_renderers={"s:run": renderer},
                                 live_runs=lambda key: {"run"}, gateway_version="2026.10.10")
        self.assertFalse(t._busy_direct_exec())
        t.conn.gateway_version = "2026.12.16"
        self.assertTrue(t._busy_direct_exec())

    async def test_direct_exec_rechecked_after_sender_resolution(self):
        import asyncio
        t = oc._PipeTurn.__new__(oc._PipeTurn)
        t.session_key, t.session_runtime, t.to_be_steered = "s", "openclaw", True
        renderer = oc._TurnRenderer("en")
        event, waiting = asyncio.Event(), asyncio.Event()
        def changed(key):
            waiting.set()
            return event
        t.conn = SimpleNamespace(_turn_pumps={}, _run_renderers={"s:run": renderer},
                                 live_runs=lambda key: {"run"}, session_change_event=changed,
                                 send_request=AsyncMock(return_value={"runId": "run"}))
        async def owner(*args):
            renderer._active_tool_names["x"] = "exec"
            return True
        with patch.object(oc, "_sender_is_owner", owner):
            task = asyncio.create_task(oc._run_request(t.conn, oc.RUN_SEND, {"sessionKey": "s"},
                                                      before_send=t._before_direct_send))
            await asyncio.wait_for(waiting.wait(), 2)
            t.conn.send_request.assert_not_awaited()
            renderer._active_tool_names.clear()
            event.set()
            await asyncio.wait_for(task, 2)
            t.conn.send_request.assert_awaited_once()

    def test_direct_exec_guard_tracks_handoff_and_result_by_run(self):
        renderer = oc._TurnRenderer("en")
        renderer._active_tool_names["call"] = "exec"
        conn = SimpleNamespace(_turn_pumps={}, _run_renderers={"session:run": renderer})
        self.assertTrue(oc._running_exec(conn, "session", "run"))
        pump = SimpleNamespace(writer=None, handover={"renderer": conn._run_renderers.pop("session:run")})
        conn._turn_pumps["session", "run"] = pump
        self.assertTrue(oc._running_exec(conn, "session", "run"))
        self.assertFalse(oc._running_exec(conn, "other", "run"))
        self.assertFalse(oc._running_exec(conn, "session", "other"))
        pump.writer = SimpleNamespace(renderer=renderer)
        self.assertTrue(oc._running_exec(conn, "session", "run"))
        renderer._active_tool_names.clear()
        self.assertFalse(oc._running_exec(conn, "session", "run"))

    def install_old_pipe(self):
        # #505's wrapper predates functools.wraps. Its closure has a direct
        # reference to the original, and its marker names the previous load.
        orig = self.orig

        async def queue_user_message(request, chat_id, user, user_message, parent_id, *args, **kwargs):
            if chat_id == "bypass":
                return False
            return await orig(request, chat_id, user, user_message, parent_id, *args, **kwargs)

        queue_user_message._openclaw_module = __name__
        self.mod._openclaw_queue_user_message = orig
        self.mod.queue_user_message = queue_user_message
        return queue_user_message

    async def test_legacy_wrapper_restored_when_read_api_missing(self):
        self.install_old_pipe()
        del self.mod.get_queued_messages
        self.assertIsNone(oc._install_queue_listener())
        self.assertIs(self.mod.queue_user_message, self.orig)
        self.assertTrue(await self.mod.queue_user_message(None, "bypass", None, {}, "r"))

    def test_current_wrapper_rechecked_if_insert_disappears(self):
        listeners = oc._install_queue_listener()
        self.assertIsNotNone(listeners)
        self.assertIs(oc._install_queue_listener(), listeners)
        del self.mod.insert_queued_turn
        self.assertIsNone(oc._install_queue_listener())
        self.assertIs(self.mod.queue_user_message, self.orig)

    def test_decorated_foreign_wrapper_not_uninstalled_even_if_markers_copied(self):
        previous = self.install_old_pipe()

        @functools.wraps(previous)
        async def third_party(*args, **kwargs):
            return await previous(*args, **kwargs)

        self.mod.queue_user_message = third_party
        del self.mod.insert_queued_turn
        self.assertIsNone(oc._install_queue_listener())
        self.assertIs(self.mod.queue_user_message, third_party)

    def test_foreign_wrapper_around_current_listener_survives_missing_api(self):
        oc._install_queue_listener()
        inner = self.mod.queue_user_message

        @functools.wraps(inner)
        async def third_party(*args, **kwargs):
            return await inner(*args, **kwargs)

        self.mod.queue_user_message = third_party
        del self.mod.get_queued_messages
        self.assertIsNone(oc._install_queue_listener())
        self.assertIs(self.mod.queue_user_message, third_party)

    def test_stale_original_does_not_replace_missing_function(self):
        self.install_old_pipe()
        del self.mod.queue_user_message
        self.assertIsNone(oc._install_queue_listener())
        self.assertFalse(hasattr(self.mod, "queue_user_message"))

    def test_upgrade_replaces_old_pipe_but_not_a_foreign_override(self):
        legacy = self.install_old_pipe()
        self.assertIsNotNone(oc._install_queue_listener())
        self.assertIsNot(self.mod.queue_user_message, legacy)
        self.assertIs(self.mod.queue_user_message.__wrapped__, self.orig)

        async def other(request, chat_id, user, user_message, parent_id):
            return False

        self.mod.queue_user_message = other
        oc._install_queue_listener()
        self.assertIs(self.mod.queue_user_message, other)


class QueueRelayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.t = object.__new__(oc._PipeTurn)
        self.t.queue_output = []
        self.t.queue_text = ""
        self.t.owui_origin_chat_id = "c"
        self.t.owui_message_id = "a"
        self.t.turn = SimpleNamespace(handed_over=False)
        self.events = []

        async def emit(event):
            self.events.append(event)
        self.t.__event_emitter__ = emit

    async def test_text_delta_does_not_copy_history_or_diff_prefixes(self):
        class OldCard(dict):
            def __deepcopy__(self, memo):
                raise AssertionError("text delta copied a previous tool card")

        await self.t._relay_queue_output("first")
        self.t.queue_output.insert(0, OldCard(type="function_call", id="tool"))
        with patch.object(oc, "_relay_output_events", side_effect=AssertionError("diffed old output")):
            await self.t._relay_queue_output(" עוד")
        self.assertEqual(self.events[-1]["data"], {
            "type": "response.output_text.delta", "item_id": self.t.queue_output[-1]["id"],
            "output_index": 1, "content_index": 0, "delta": " עוד"})

    async def test_mixed_stream_matches_original_relay_and_final_snapshot(self):
        call = {"type": "function_call", "id": "tool", "status": "in_progress", "arguments": "{}"}
        done = dict(call, status="completed")
        result = {"type": "function_call_output", "id": "out", "call_id": "tool", "output": "ok"}
        card = lambda item: {"type": "response.output_item.added", "item": item}  # noqa: E731
        items = ["", "hel", "lo", card(call), "α", "β", card(done), card(done),
                 card(result), {"type": "ignored"}, "היי", "!", ""]
        expected, stream = [], []
        for chunk in items:
            before = copy.deepcopy(expected)
            if oc._pending_fold(expected, chunk):
                stream.extend(oc._relay_output_events(before, expected))
        expected_text = "".join(c for c in items if isinstance(c, str))
        ids = [m["id"][len(oc.PENDING_TEXT_ITEM_PREFIX):] for m in expected if m["type"] == "message"]
        with patch.object(oc.uuid, "uuid4", side_effect=[SimpleNamespace(hex=mid) for mid in ids]):
            for chunk in items:
                await self.t._relay_queue_output(chunk)
        self.assertEqual(self.events, [{"type": "response:completion", "data": ev} for ev in stream])
        call["status"] = "mutated"
        result["output"] = "mutated"
        with patch.object(oc, "_owui_upsert_message", AsyncMock(return_value=True)) as save, \
                patch.object(oc, "_emit_completion", AsyncMock()) as finish:
            await self.t._save_queue_output()
        fields = {"content": expected_text, "output": expected, "done": True}
        save.assert_awaited_once_with("c", "a", fields)
        finish.assert_awaited_once_with(self.t.__event_emitter__, fields)
        self.assertEqual(self.events[0]["data"]["item"]["content"][0]["text"], "")
        self.assertEqual(self.events[-3]["data"]["item"]["content"][0]["text"], "")
