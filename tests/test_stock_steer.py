import asyncio
import sys
import unittest
from contextlib import ExitStack, asynccontextmanager, nullcontext
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import openclaw_pipe as pipe


class StockSteer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.messages = {
            "r": dict(role="assistant", model="oc", done=False, childrenIds=["a", "b"]),
            **{k: dict(id=k, role="user", parentId="r", model="oc", user_id="u",
                       content=k, meta={"status": "pending"}) for k in ("a", "b")}}
        self.row = NS(user_id="u", current_message_id="r")

        @asynccontextmanager
        async def txn(chat):
            yield None, self.row

        self.sio = NS(emit=AsyncMock())
        async def remove(chat, ids, db):
            for key in ids:
                del self.messages[key]

        db = NS(delete_message_ids_by_chat_id=remove,
                get_messages_map_by_chat_id=AsyncMock(return_value=self.messages),
                get_messages_map_by_message_ids=AsyncMock(return_value=self.messages),
                upsert_message=AsyncMock())
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(sys.modules, {
            "open_webui.models.chat_messages": NS(ChatMessages=db),
            "open_webui.models.chats": NS(Chats=NS(_chat_transaction=txn)),
            "open_webui.utils.subagents": NS(_parent_locks={}, has_pending_tool_approval=bool),
            "open_webui.socket.main": NS(sio=self.sio)}))
        stack.enter_context(patch.object(pipe, "_sender_is_owner", AsyncMock(return_value=True)))
        self.send = AsyncMock(return_value={"runId":"steer"})
        self.t = t = object.__new__(pipe._PipeTurn)
        t.owui_origin_user_id, t.owui_origin_chat_id, t.owui_message_id = "u", "chat", "r"
        t.channel_id = t.internal_type = t.resolved_thinking = None
        t.conn = NS(send_request=self.send, _run_renderers={}, send_section=lambda sk: nullcontext(), live_runs=lambda sk: {"run"})
        t.session_key, t._our_run_id = "sk", "run"
        t.ended = t.aborted = False
        t.renderer = NS(_active_tool_names={})
        t.steer_task, t.steer_changed = NS(done=lambda: False, cancelling=lambda: False), asyncio.Event()
        t.steer_closed = asyncio.Event()
        t.gateway_active_run_ids = []
        t._session_run_active = AsyncMock(return_value=True)
        stack.enter_context(patch.object(pipe, "_live_replies", return_value={("chat", "r"): t.renderer}))

    async def _check_gateway_target(self, ids, *, allowed):
        # Keep local live_runs at {"run"} and exercise the real sessions.describe
        # parser. The Gateway may already have moved to a different run.
        del self.t._session_run_active
        self.t.session_runtime = None
        row = {"hasActiveRun": True}
        if ids is not None:
            row["activeRunIds"] = ids
        rpc = self.t.conn.send_request = AsyncMock(
            side_effect=[{"session": row}, {"runId": "steer"}])
        result = await self.t.steer_text("u", "a", "a", "click-a")
        expected = ["sessions.describe"] + (["chat.send"] if allowed else [])
        self.assertEqual([call.args[0] for call in rpc.await_args_list], expected)
        self.assertEqual(result["status"], "ok" if allowed else "error")
        receipt = self.messages["r"]["meta"]["openclaw_steers"]["a"]
        self.assertEqual(receipt["status"], "steered" if allowed else "not_sent")
        self.assertEqual(self.messages["r"]["childrenIds"], ["b"])
        self.assertEqual(self.messages["b"]["meta"], {"status": "pending"})

    async def test_gateway_names_another_run(self):
        await self._check_gateway_target(["other-run"], allowed=False)

    async def test_gateway_names_multiple_runs_including_target(self):
        await self._check_gateway_target(["run", "other-run"], allowed=False)

    async def test_gateway_names_only_captured_run(self):
        await self._check_gateway_target(["run"], allowed=True)

    async def test_gateway_omits_ids_but_local_target_is_unique(self):
        await self._check_gateway_target(None, allowed=True)

    async def test_double_click_and_other_item(self):
        results = await asyncio.gather(*(self.t.steer_text("u", "a", "a", "click-a") for _ in range(2)))
        self.assertEqual(sum(r["status"] == "ok" for r in results), 1)
        self.send.assert_awaited_once()
        self.assertEqual(self.messages["r"]["childrenIds"], ["b"])
        self.assertNotIn("a", self.messages)
        self.assertEqual(self.messages["r"]["meta"]["openclaw_steers"]["a"]["text"], "a")
        method, params = self.send.await_args.args
        self.assertEqual((method, params["queueMode"], params["message"]), ("chat.send", "steer", "a"))
        self.assertEqual(self.messages["b"]["meta"]["status"], "pending")

    async def test_stop_while_busy(self):
        self.t.renderer._active_tool_names = {"1": "exec"}
        job = asyncio.create_task(self.t.steer_text("u", "a", "a", "click-a"))
        await asyncio.sleep(0)
        self.assertFalse(job.done())
        self.t.aborted = True
        self.t.steer_changed.set()
        await asyncio.wait_for(job, 1)
        self.send.assert_not_awaited()
        self.assertEqual(self.messages["r"]["meta"]["openclaw_steers"]["a"]["status"], "not_sent")

    async def test_waits_for_both_tools(self):
        tools = self.t.renderer._active_tool_names = {"1":"exec", "2":"exec"}
        job = asyncio.create_task(self.t.steer_text("u", "a", "a", "click-a"))
        await asyncio.sleep(0)
        tools.pop("1")
        self.t.steer_changed.set()
        await asyncio.sleep(0)
        self.send.assert_not_awaited()
        tools.clear()
        self.t.steer_changed.set()
        await asyncio.wait_for(job, 1)
        self.send.assert_awaited_once()

    async def test_no_retry_ambiguous(self):
        self.send.side_effect = TimeoutError()
        await self.t.steer_text("u", "a", "a", "click-a")
        await self.t.steer_text("u", "a", "a", "click-a")
        self.send.assert_awaited_once()
        self.assertEqual(self.messages["r"]["meta"]["openclaw_steers"]["a"]["status"], "unconfirmed")

    async def test_rejected(self):
        await self.t.steer_text("other", "a", "a", "click-a")
        await self.t.steer_text("u", "/stop", "a", "click-a")
        self.messages["r"]["output"] = ["approval"]
        await self.t.steer_text("u", "a", "a", "click-a")
        self.messages["r"]["output"] = []
        self.messages["b"]["content"] = "a"
        await self.t.steer_text("u", "a", "missing", "click-a")
        self.send.assert_not_awaited()
        self.assertEqual(self.messages["a"]["meta"]["status"], "pending")

    async def test_action_dispatch_and_reload_failure(self):
        import openclaw_status_action as action
        self.t.renderer.steer_text = self.t.steer_text
        self.sio.emit.side_effect = ValueError("socket closed")
        with patch.object(action, "_live_replies", return_value={("chat", "r"): self.t.renderer}):
            body = dict(mode="steer-text", chat_id="chat", id="r", queuedText="a", pendingId="a", requestId="click-a")
            obj = object.__new__(action.Action)
            result = await obj.action(body, {"id": "u"})
            self.assertEqual(result["status"], "ok")
            await obj.action(body, {"id": "u"})
            self.send.assert_awaited_once()

    async def test_disappeared_during_describe(self):
        async def describe(**kwargs):
            self.t.ended = True
            return True
        self.t._session_run_active = describe
        await self.t.steer_text("u", "a", "a", "click-a")
        self.send.assert_not_awaited()
        self.assertEqual(self.messages["r"]["meta"]["openclaw_steers"]["a"]["status"], "not_sent")

    async def test_replay_cannot_claim_another_id_even_with_same_text(self):
        import openclaw_status_action as action
        self.t.renderer.steer_text = self.t.steer_text
        with patch.object(action, "_live_replies", return_value={("chat", "r"): self.t.renderer}):
            body = dict(mode="steer-text", chat_id="chat", id="r", queuedText="a",
                        pendingId="a", requestId="unique-a")
            obj = object.__new__(action.Action)
            await obj.action(body, {"id":"u"})
            self.messages["b"]["content"] = "a"
            await obj.action(body, {"id":"u"})
            self.send.assert_awaited_once()
            self.assertIn("b", self.messages)

    async def test_branch_switch_while_tool_busy(self):
        self.t.renderer._active_tool_names = {"1":"exec"}
        job = asyncio.create_task(self.t.steer_text("u", "a", "a", "click-a"))
        await asyncio.sleep(0)
        self.row.current_message_id = "other"
        self.t.renderer._active_tool_names.clear()
        self.t.steer_changed.set()
        await asyncio.wait_for(job, 1)
        self.send.assert_not_awaited()

    async def test_retryable_refusal_and_stop_never_retry(self):
        async def refuse(*args, **kw):
            self.t.aborted = True
            raise pipe.GatewayError("preparing", {"retryable":True, "retryAfterMs":1})
        self.send.side_effect = refuse
        await self.t.steer_text("u", "a", "a", "click-a")
        self.send.assert_awaited_once()
        self.assertEqual(self.messages["r"]["meta"]["openclaw_steers"]["a"]["status"], "not_sent")

    async def test_reordered_exact_id_and_request_replay(self):
        self.messages["b"]["content"] = "a"
        self.messages["r"]["childrenIds"].reverse()
        await self.t.steer_text("u", "a", "b", "same-click")
        await self.t.steer_text("u", "a", "a", "same-click")
        self.send.assert_awaited_once()
        self.assertIn("a", self.messages)
        self.assertNotIn("b", self.messages)

    async def test_approval_while_busy(self):
        self.t.renderer._active_tool_names = {"1":"exec"}
        job = asyncio.create_task(self.t.steer_text("u", "a", "a", "click-a"))
        await asyncio.sleep(0)
        self.messages["r"]["output"] = ["approval"]
        self.t.renderer._active_tool_names.clear()
        self.t.steer_changed.set()
        await asyncio.wait_for(job, 1)
        self.send.assert_not_awaited()

    async def test_owner_change_while_busy(self):
        self.t.renderer._active_tool_names = {"1":"exec"}
        job = asyncio.create_task(self.t.steer_text("u", "a", "a", "click-a"))
        await asyncio.sleep(0)
        self.row.user_id = "other"
        self.t.renderer._active_tool_names.clear()
        self.t.steer_changed.set()
        await asyncio.wait_for(job, 1)
        self.send.assert_not_awaited()

    async def test_reload_uncertain_while_waiting_and_after_stop(self):
        import openclaw_status_action as action
        self.t.renderer._active_tool_names = {"1":"exec"}
        job = asyncio.create_task(self.t.steer_text("u", "a", "a", "click-a"))
        await asyncio.sleep(0)
        state = await action._steer_state("chat", "r", "u")
        self.assertEqual(state["receipts"], [{"text":"a","status":"unconfirmed"}])
        self.assertEqual(state["pending"], [{"id":"b","text":"b"}])
        self.t.aborted = True
        self.t.steer_changed.set()
        await asyncio.wait_for(job, 1)
        state = await action._steer_state("chat", "r", "u")
        self.assertEqual(state["receipts"][0]["status"], "not_sent")

    async def test_real_reply_task_on_supported_python(self):
        self.t.steer_task = asyncio.current_task()
        result = await self.t.steer_text("u", "a", "a", "click")
        self.assertEqual(result["status"], "ok")
        self.send.assert_awaited_once()

    async def test_stop_before_task_done(self):
        held = asyncio.Event()
        async def reply():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.t._close_steering()
                await held.wait()
        task = self.t.steer_task = asyncio.create_task(reply())
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        try:
            self.assertFalse(task.done())
            await self.t.steer_text("u", "a", "a", "click")
            self.send.assert_not_awaited()
        finally:
            held.set()
            await task

    async def test_stop_during_blocked_probe_settles_receipt(self):
        started = asyncio.Event()
        async def probe(**kwargs):
            started.set()
            await asyncio.Event().wait()
        self.t._session_run_active = probe
        job = asyncio.create_task(self.t.steer_text("u", "a", "a", "click"))
        await asyncio.wait_for(started.wait(), 1)
        self.t._close_steering()
        await asyncio.wait_for(job, 1)
        self.send.assert_not_awaited()
        self.assertEqual(self.messages["r"]["meta"]["openclaw_steers"]["a"]["status"], "not_sent")

    async def test_no_reconnect_on_steer(self):
        del self.t._session_run_active
        self.t.session_runtime = None
        self.t.conn.reconnecting = True
        self.t.conn.ensure_connected = AsyncMock(side_effect=RuntimeError("must not reconnect"))
        self.send.side_effect = pipe.GatewayError("offline")
        with patch.object(pipe, "_session_list_active", AsyncMock(return_value=None)):
            await self.t.steer_text("u", "a", "a", "click")
        self.t.conn.ensure_connected.assert_not_awaited()
        self.assertEqual(self.messages["r"]["meta"]["openclaw_steers"]["a"]["status"], "not_sent")

    async def test_tool_start_during_probe_waits_and_revalidates(self):
        started = asyncio.Event()
        async def probe(**kwargs):
            if not started.is_set():
                self.t.renderer._active_tool_names["new"] = "exec"
                started.set()
            return True
        waiting = asyncio.Event()
        event = self.t.steer_changed
        async def tool_wait():
            waiting.set()
            await event.wait()
        self.t.steer_changed = NS(wait=tool_wait, set=event.set, clear=event.clear)
        self.t._session_run_active = AsyncMock(side_effect=probe)
        job = asyncio.create_task(self.t.steer_text("u", "a", "a", "click"))
        await asyncio.wait_for(waiting.wait(), 1)
        self.send.assert_not_awaited()
        self.t.renderer._active_tool_names.clear()
        self.t.steer_changed.set()
        await asyncio.wait_for(job, 1)
        self.assertEqual(self.t._session_run_active.await_count, 2)
        self.send.assert_awaited_once()

    async def test_history_receipts_not_admission(self):
        import openclaw_status_action as action
        await self.t.steer_text("u", "a", "a", "click")
        self.row.current_message_id = "new"
        self.messages["new"] = dict(role="assistant", done=False, childrenIds=[])
        state = await action._steer_state("chat", "new", "u", ["r"])
        self.assertEqual(state["history"]["r"], [{"text":"a", "status":"steered"}])
        self.assertEqual(state["pending"], [])

    def test_browser_only_queues_never_install_steer(self):
        with patch.object(pipe, "_owui_sends_mid_run", return_value=False):
            self.assertEqual(pipe._steer_hook("chat", "r", "model", "sid"), "")

    async def test_missing_or_inactive_action_leaves_native_queue(self):
        get = AsyncMock(side_effect=[None, NS(is_active=False), NS(is_active=True, content="old")])
        with patch.dict(sys.modules, {"open_webui.models.functions": NS(Functions=NS(get_function_by_id=get))}), \
                patch.object(pipe, "_owui_sends_mid_run", return_value=True):
            for _ in range(3):
                self.assertEqual(await pipe._paired_steer_hook("chat", "r", "model", "sid"), "")

    async def test_tool_starts_while_resolving_permission(self):
        waiting = asyncio.Event()
        event = self.t.steer_changed

        async def tool_wait():
            waiting.set()
            await event.wait()

        async def resolve(*args):
            if not waiting.is_set():
                self.t.renderer._active_tool_names["during-route"] = "exec"
            return True

        self.t.steer_changed = NS(wait=tool_wait, set=event.set, clear=event.clear)
        with patch.object(pipe, "_sender_is_owner", side_effect=resolve) as owner:
            job = asyncio.create_task(self.t.steer_text("u", "a", "a", "click"))
            await asyncio.wait_for(waiting.wait(), 1)
            self.send.assert_not_awaited()
            self.t.renderer._active_tool_names.clear()
            event.set()
            await asyncio.wait_for(job, 1)
            self.assertEqual(owner.await_count, 2)
        self.send.assert_awaited_once()
