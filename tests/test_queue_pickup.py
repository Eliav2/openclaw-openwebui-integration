import copy
import inspect
import os
import unittest

from _test_stubs import install_stubs

install_stubs()

import openclaw_pipe as oc  # noqa: E402


class QueueContract(unittest.TestCase):
    def test_no_steer_script(self):
        for name in ("_STEER_HOOK_JS", "_AUTO_SEND_HOOK_JS", "_INTENT_HOOK_JS", "_page_cancel_intent"):
            self.assertFalse(hasattr(oc, name), name)

    def test_stock_queue_signature(self):
        path = os.environ.get("OWUI_SUBAGENTS_SOURCE")
        if not path:
            self.skipTest("Also exercised by the stock OWUI compatibility job")
        from check_queue_contract import check_queue_contract
        check_queue_contract(path)

    def test_incompatible_wrapper_rejected(self):
        self.assertFalse(oc._queue_compatible(inspect))


class Pickup(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import asyncio
        import sys
        from contextlib import ExitStack, asynccontextmanager, nullcontext
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock, Mock, patch
        self.rows = {"r": dict(role="assistant", model="oc", done=False, childrenIds=["a", "b"]),
                     **{k: dict(id=k, role="user", parentId="r", model="oc", user_id="u",
                                content="same", meta={"status": "pending"}) for k in ("a", "b")}}
        self.row = NS(user_id="u", current_message_id="r", chat={"history": {"messages": self.rows}})

        self.fail_snapshot = self.rollbacks = 0
        self.on_lock = None

        @asynccontextmanager
        async def txn(chat):
            if self.on_lock:
                hook, self.on_lock = self.on_lock, None
                hook()
            before, head = copy.deepcopy(self.rows), self.row.current_message_id
            try:
                yield None, self.row
            except BaseException:
                self.rollbacks += 1
                self.rows.clear()
                self.rows.update(before)
                self.row.current_message_id = head
                raise

        async def delete(chat, mids, db):
            for mid in mids:
                del self.rows[mid]
            return True

        async def save(mid, chat, user, msg, db):
            if self.fail_snapshot and msg.get("role") == "assistant" and msg.get("done"):
                self.fail_snapshot -= 1
                raise RuntimeError("snapshot write interrupted")
            self.rows[mid] = msg

        async def queue_user_message(request, chat_id, user, user_message, parent_id):
            return bool(user_message.get("id"))

        async def get_queued_messages(chat_id, user_id, reply_id):
            return [m for m in self.rows.values() if m.get("parentId") == reply_id
                    and m.get("meta") == {"status": "pending"}]

        self.consume = AsyncMock(side_effect=delete)

        async def insert_queued_turn(chat_id, user, reply_id, queued, assistant_meta):
            raise AssertionError("Stock insert overwrites the selected branch")

        self.mod = NS(queue_user_message=queue_user_message, get_queued_messages=get_queued_messages,
                      insert_queued_turn=insert_queued_turn, _parent_locks={}, has_pending_tool_approval=bool)
        self.user = NS(id="u", name="QA")
        db = NS(delete_message_ids_by_chat_id=self.consume,
                get_messages_map_by_chat_id=AsyncMock(return_value=self.rows),
                get_messages_map_by_message_ids=AsyncMock(return_value=self.rows), upsert_message=save)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(sys.modules, {
            "open_webui.models.chat_messages": NS(ChatMessages=db),
            "open_webui.models.users": NS(Users=NS(get_user_by_id=AsyncMock(return_value=self.user))),
            "open_webui.models.chats": NS(Chats=NS(_chat_transaction=txn,
                get_chat_by_id=AsyncMock(return_value=self.row), upsert_message_to_chat_by_id_and_message_id=AsyncMock())),
            "open_webui.utils.subagents": self.mod}))
        stack.enter_context(patch.object(oc, "_sender_is_owner", AsyncMock(return_value=True)))
        stack.enter_context(patch.object(oc, "_pending_emitter", AsyncMock(return_value=AsyncMock())))
        stack.enter_context(patch.object(oc, "_live_replies", return_value={}))
        self.send = AsyncMock(return_value={"runId": "steer"})
        self.t = t = oc._PipeTurn(None, {}, AsyncMock(), None, {"id": "u"}, {"run_id": "ow"},
                                  None, None, None, "", None, oc._TurnState())
        t.owui_origin_user_id, t.owui_origin_chat_id, t.owui_message_id = "u", "chat", "r"
        t.channel_id = t.internal_type = t.resolved_thinking = None
        t.conn = NS(send_request=self.send, register_run_target=Mock(), mark_delivered_live=Mock(),
                    send_section=lambda sk: nullcontext(),
                    live_runs=lambda sk: {"run"})
        t.session_key, t._our_run_id = "sk", "run"
        t.ended = t.aborted = t.done = t.show_thinking = False
        t.renderer, t.queue, t.assistant_stream_text = oc._TurnRenderer(), oc._RunQueue(), ""
        t.steer_task, t.steer_closed = NS(cancelling=lambda: False), asyncio.Event()
        t.gateway_active_run_ids = []
        t._session_run_active = AsyncMock(return_value=True)
        t._listen_queue()
        self.addCleanup(t._close_steering)
        self.addCleanup(t._clear_claim)

    async def test_direct_listener_idle_until_saved_queue_enabled(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        t = self.t
        t._unlisten_queue()
        t.pipe = SimpleNamespace(valves=SimpleNamespace(AUTO_SEND_WHILE_RUNNING=True))
        t.queue = Mock()
        t._listen_queue()
        t.queue.put_control.assert_not_called()
        listeners, key = t.queue_listener
        t.pipe.valves.AUTO_SEND_WHILE_RUNNING = False
        listeners[key]()
        t.queue.put_control.assert_called_once_with({"type": oc._QUEUE_NOTICE, "reply": "r"})

    async def test_explicit_pi_overrides_claude_model_prefix(self):
        t = self.t
        t.session_runtime = "pi"
        t.model_override = "anthropic/claude-opus-5-5"
        await t._pickup_queue()
        self.send.assert_awaited_once()
        self.assertFalse(t.queue_deferred)

    async def test_session_only_event_resumes_deferred_codex_pickup(self):
        t = self.t
        t.session_runtime = "codex"
        gateway = oc._GatewayConnection(lambda: None)
        events = gateway.register_consumer("sk", "run")
        t.conn.live_runs = gateway.live_runs
        await t._pickup_queue()
        self.assertTrue(t.queue_deferred)
        self.send.assert_not_awaited()
        await gateway._dispatch_run_event({"event": "agent", "payload": {
            "sessionKey": "sk", "stream": "assistant", "data": {"delta": "hello"}}})
        payload = events.get_nowait()["payload"]
        self.assertEqual(gateway.live_runs("sk"), {"run"})
        t._observe_queue_progress(payload.get("runId", ""), payload["stream"])
        self.assertIsNotNone(t.pickup_job)
        await t.pickup_job
        self.send.assert_awaited_once()
        self.assertIsNone(t.queue_ready_run)
        self.assertFalse(t.queue_deferred)

    async def test_claude_startup_waits_for_own_output_without_claim(self):
        t = self.t
        t.session_runtime = "claude-cli"
        await t._pickup_queue()
        self.send.assert_not_awaited()
        self.assertTrue(t.queue_deferred)
        self.assertEqual(self.rows["a"]["meta"], {"status": "pending"})
        for rid, stream in [("run", "lifecycle"), ("other", "tool"), ("", "assistant")]:
            t._observe_queue_progress(rid, stream)
        self.assertIsNone(t.pickup_job)
        t._observe_queue_progress("run", "tool")
        await t.pickup_job
        t._observe_queue_progress("run", "assistant")
        self.send.assert_awaited_once()
        self.assertEqual(self.send.await_args.args[1]["message"], "same\n\nsame")

    async def test_default_claude_discovered_by_probe_waits_before_claim(self):
        t = self.t

        async def describe(**kwargs):
            t.session_model_key = "anthropic/claude-opus-5-5"
            return True

        t._session_run_active.side_effect = describe
        await t._pickup_queue()
        self.send.assert_not_awaited()
        self.assertIsNone(t.queue_claim)
        t._observe_queue_progress("run", "thinking")
        await t.pickup_job
        self.send.assert_awaited_once()

    async def test_embedded_exec_keeps_result_before_pickup(self):
        from types import SimpleNamespace as NS
        t = self.t
        t.session_runtime = "openclaw"
        t.renderer = NS(_active_tool_names={"call": "exec"})
        await t._pickup_queue()
        self.send.assert_not_awaited()
        self.assertTrue(t.queue_deferred)
        t.renderer._active_tool_names.clear()
        t._observe_queue_progress("run", "tool")
        await t.pickup_job
        self.send.assert_awaited_once()

    async def test_wrapped_exec_defers(self):
        t = self.t
        t.session_runtime = "openclaw"
        t.renderer = oc._TurnRenderer("en")
        t.renderer._active_tool_names["call"] = "dispatch_action"
        t.renderer._active_tool_args["call"] = '{"id":"openclaw:exec"}'
        await t._pickup_queue()
        self.send.assert_not_awaited()
        self.assertTrue(t.queue_deferred)

    async def test_exec_started_during_claim_restores_pending(self):
        t = self.t
        t.session_runtime = "openclaw"
        t.renderer = oc._TurnRenderer("en")
        claim = t._claim_queue

        async def race(*args, **kwargs):
            ok = await claim(*args, **kwargs)
            t.renderer._active_tool_names["call"] = "exec"
            return ok

        t._claim_queue = race
        await t._pickup_queue()
        self.send.assert_not_awaited()
        self.assertEqual(self.rows["a"]["meta"], {"status": "pending"})
        self.assertTrue(t.queue_deferred)
        t._claim_queue = claim
        t.renderer._active_tool_names.clear()
        t._observe_queue_progress("run", "tool")
        await t.pickup_job
        self.send.assert_awaited_once()

    async def _fail_exec_restore(self, failures):
        from unittest.mock import AsyncMock
        t = self.t
        t.session_runtime = "openclaw"
        t.renderer = oc._TurnRenderer("en")
        claim = t._claim_queue
        attempts = []

        async def race(*args, **kwargs):
            if kwargs.get("restore"):
                attempts.append((args, kwargs))
                if len(attempts) <= failures:
                    raise RuntimeError("db")
            ok = await claim(*args, **kwargs)
            t.renderer._active_tool_names["call"] = "exec"
            return ok

        t._claim_queue = race
        t._warn_unconfirmed = AsyncMock()
        await t._pickup_queue()
        self.send.assert_not_awaited()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(*attempts)

    async def test_exec_restore_retries_only_local_transaction(self):
        await self._fail_exec_restore(1)
        self.assertEqual(self.rows["a"]["meta"], {"status": "pending"})
        self.t._warn_unconfirmed.assert_not_awaited()

    async def test_exec_restore_failure_warns_without_dispatch(self):
        await self._fail_exec_restore(2)
        self.t._warn_unconfirmed.assert_awaited_once()
        self.assertFalse(self.t.queue_deferred)

    async def test_cli_exec_still_steers_in_run(self):
        from types import SimpleNamespace as NS
        t = self.t
        t.session_runtime = "claude-cli"
        t.queue_ready_run = "run"
        t.renderer = NS(_active_tool_names={"call": "exec"})
        await t._pickup_queue()
        self.send.assert_awaited_once()

    async def test_codex_still_admits_before_output(self):
        self.t.session_runtime = "codex"
        self.t.model_override = "openai/gpt-6.3-astra"
        await self.t._pickup_queue()
        self.send.assert_awaited_once()

    async def test_stop_before_first_claude_output_leaves_native_queue(self):
        t = self.t
        t.model_override = "anthropic/claude-sonnet-5-5"
        await t._pickup_queue()
        t.steer_closed.set()
        t._observe_queue_progress("run", "tool")
        self.assertIsNone(t.pickup_job)
        self.send.assert_not_awaited()
        self.assertEqual(self.rows["b"]["meta"], {"status": "pending"})

    async def test_saved_signal_is_scoped_and_coalesced(self):
        from types import SimpleNamespace as NS
        t = self.t
        self.assertEqual(t.queue.get_nowait()["reply"], "r")
        t.queue_dirty = False
        for user, msg in [(NS(id="other"), {"id": "a"}), (self.user, {}),
                          (self.user, {"id": "b", "parentId": "other"})]:
            await self.mod.queue_user_message(None, "chat", user, msg, "r")
        self.assertTrue(t.queue.empty())
        for mid in ["a", "b"]:
            await self.mod.queue_user_message(None, "chat", self.user, {"id": mid}, "r")
        self.assertEqual(t.queue.qsize(), 1)

    async def test_same_text_two_ids_one_ordered_batch_only_after_exact_ack(self):
        t = self.t
        t.queue.get_nowait()
        await t._pickup_queue()
        await t._pickup_queue()
        self.send.assert_awaited_once()
        self.assertEqual(self.send.await_args.args[1]["queueMode"], "steer")
        self.assertEqual(self.send.await_args.args[1]["message"], "same\n\nsame")
        self.consume.assert_not_awaited()
        idem = t.queue_claim[0]
        t.conn.mark_delivered_live.assert_called_once_with("sk", idem)
        for target in ("wrong", "run", "run"):
            oc._GatewayConnection._on_user_message_committed(t.conn, "sk", {
                "role": "user", "__openclaw": {"idempotencyKey": idem + ":user", "steerTargetRunId": target}})
            if target == "wrong":
                self.assertTrue(t.queue.empty())
                self.consume.assert_not_awaited()
            else:
                msg = t.queue.get_nowait()
                await t._queue_boundary(msg)
                await t._queue_boundary(msg)
                break
        self.consume.assert_awaited_once()
        self.assertEqual(self.consume.await_args.args[1], {"a", "b"})
        self.assertEqual(t.owui_message_id, self.row.current_message_id)
        self.assertNotEqual(t.owui_message_id, "r")
        self.assertEqual(self.rows[t.owui_message_id]["meta"]["openclaw_run"], idem)
        self.assertEqual(t.our_run_id, "run")
        self.assertFalse(t.conn._queue_commits)

    async def test_owner_branch_approval_and_attachments(self):
        for obj, key, value in [(self.rows["r"], "output", ["approval"]), (self.rows["a"], "user_id", "foreign"),
                                (self.rows["a"], "files", ["file"]), (self.rows["b"], "content", "/stop")]:
            saved = obj.copy()
            obj[key] = value
            await self.t._pickup_queue()
            obj.clear()
            obj.update(saved)
        self.row.current_message_id = "another"
        await self.t._pickup_queue()
        self.row.current_message_id, self.row.user_id = "r", "foreign"
        await self.t._pickup_queue()
        self.send.assert_not_awaited()

    async def test_stop_while_probing_and_wrong_run(self):
        t = self.t
        for ids in [["another"], ["run", "another"]]:
            t.gateway_active_run_ids = ids
            await t._pickup_queue()
        t.gateway_active_run_ids = []

        async def stop(**kw):
            t._close_steering()
            return True
        t._session_run_active = stop
        await t._pickup_queue()
        self.send.assert_not_awaited()
        self.assertEqual(self.rows["a"]["meta"], {"status": "pending"})

    async def test_ambiguous_no_retry(self):
        self.send.side_effect = TimeoutError()
        await self.t._pickup_queue()
        await self.t._pickup_queue()
        self.send.assert_awaited_once()
        self.consume.assert_not_awaited()
        self.assertNotEqual(self.rows["a"]["meta"]["status"], "pending")

    async def test_actual_pipe_consumes_commit_and_continues_without_a_second_request(self):
        await self._stream_commit()

    async def test_two_early_items_saved_before_settlement(self):
        import asyncio
        self.t.steer_task = asyncio.current_task()
        from unittest.mock import AsyncMock
        t = self.t
        self.mod.has_pending_tool_approval = lambda output: False  # normal text, no approval
        second = self.rows.pop("b")
        t._persist_queue_reply = AsyncMock()
        history = [{"role": "user", "__openclaw": {"idempotencyKey": "run:user"}}]
        t.conn.session_history = AsyncMock(return_value={"messages": history})
        t.visible_message_text = ""

        def write(item, text):
            for chunk in t._feed_queue_frame({"runId": "run", "stream": "assistant",
                                             "data": {"itemId": item, "delta": text}}):
                t.record_visible_chunk(chunk)
                if t.queue_output is not None:
                    t.queue_text += chunk
                    oc._pending_fold(t.queue_output, chunk)

        write("one", "Host")
        for index, (old, item, fresh) in enumerate([("Host", "two", "A"), ("A", "three", "B")]):
            await t._pickup_queue()
            idem = t.queue_claim[0]
            previous = t.owui_message_id
            write(item, fresh)
            self.assertIn(fresh, t.visible_message_text)
            history.extend([{"role": "assistant", "content": old},
                            {"role": "user", "__openclaw": {"idempotencyKey": idem + ":user",
                                                             "steerTargetRunId": "run"}}])
            if not index:
                self.rows["b"] = second
            await t._queue_boundary({"idem": idem, "into": "run"})
            saved = copy.deepcopy(self.rows)
            self.assertEqual(saved[previous]["content"], old)
            self.assertEqual(saved[t.owui_message_id]["content"], fresh)
            self.assertEqual(t.renderer.text, fresh)
            self.assertEqual(t.queue_text, fresh)
            self.assertEqual(saved[t.owui_message_id]["output"][0]["content"][0]["text"], fresh)

    async def test_post_tool_item_stays_live_without_proven_boundary(self):
        from unittest.mock import AsyncMock
        t = self.t
        await t._pickup_queue()
        idem = t.queue_claim[0]
        for stream, data in [
                ("assistant", {"itemId": "one", "delta": "First"}),
                ("tool", {"phase": "start", "name": "read", "toolCallId": "x", "args": {}}),
                ("tool", {"phase": "result", "name": "read", "toolCallId": "x", "result": "ok"}),
                ("assistant", {"itemId": "two", "delta": "Still host"})]:
            visible = t._feed_queue_frame({"runId": "run", "stream": stream, "data": data})
        self.assertIn("Still host", str(visible))
        t.visible_message_text = t.renderer.text
        t.conn.session_history = AsyncMock(return_value={"messages": [
            {"role": "user", "__openclaw": {"idempotencyKey": "run:user"}},
            {"role": "assistant", "content": "Other"},
            {"role": "user", "__openclaw": {"idempotencyKey": idem + ":user", "steerTargetRunId": "run"}}]})
        self.assertIsNone(await t._early_queue_split("run", idem))
        self.assertIn("Still host", t.renderer.text)
        self.consume.assert_not_awaited()

    async def test_embedded_item_before_commit_belongs_only_to_continuation(self):
        await self._stream_commit(early="embedded")

    async def test_stop_survives_unsplit_save_failure(self):
        import asyncio
        from unittest.mock import AsyncMock
        t = self.t
        await t._pickup_queue()
        reading = asyncio.Event()

        async def hold(*args):
            reading.set()
            await asyncio.Event().wait()

        t._early_queue_split = hold
        t._write_queue_boundary = AsyncMock(side_effect=RuntimeError("save failed"))
        task = asyncio.create_task(t._queue_boundary({"idem": t.queue_claim[0], "into": "run"}))
        await reading.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        t._write_queue_boundary.assert_awaited_once()

    async def test_post_tool_repair_corrects_extra_newline_only_on_stale_output(self):
        def item(text):
            return {"type": "message", "content": [{"type": "output_text", "text": text}]}

        self.rows["p"] = {"parentId": "r"}
        self.rows["n"] = {"parentId": "p"}
        self.rows["r"].update(childrenIds=["p"], content="first\n\n\nlast\n\nmoved",
                              output=[item("first"), {"type": "function_call"}, item("last\n\nmoved")])
        correction = {"content": "first\n\nlast", "output": [item("first"), {"type": "function_call"}, item("last")]}
        await oc._repair_queue_buffer("chat", "u", "r", "p", "n", "first\n\nlast\n\nmoved", correction)
        self.assertEqual(self.rows["r"]["output"], correction["output"])
        self.assertEqual(self.rows["r"]["content"], correction["content"])

    async def test_slow_history_cannot_stall_commit(self):
        await self._stream_commit("slow")

    async def test_stop_interrupts_history(self):
        await self._stream_commit("stop-read")

    async def test_stop_after_split_repairs_last_middleware_save(self):
        await self._stream_commit("stop-commit")

    async def test_old_save_failure_still_corrects_stream(self):
        await self._stream_commit("save-error")

    async def _stream_commit(self, early=None):
        import asyncio
        from unittest.mock import AsyncMock, patch
        import test_pipe_unit as support
        harness = support._TurnCase()
        await harness.asyncSetUp()
        harness.pipe.valves.AUTO_SEND_WHILE_RUNNING = False
        self.addAsyncCleanup(harness.asyncTearDown)
        self.row.user_id = self.user.id = "u1"
        for mid in ("a", "b"):
            self.rows[mid]["user_id"] = "u1"
        self.t._close_steering()
        continuation = AsyncMock()
        terminal = AsyncMock()
        out = []
        reading, release, saved = asyncio.Event(), asyncio.Event(), asyncio.Event()
        request = asyncio.get_running_loop().create_future()

        interrupted = asyncio.Event()

        async def block(*args, **kwargs):
            reading.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                interrupted.set()
                raise

        async def persist(chat, mid, fields):
            if mid == "r":
                saved.set()
                if early == "stop-commit":
                    await release.wait()
                if early == "save-error":
                    raise RuntimeError("old save failed")
            return True

        terminal.side_effect = persist

        async def read():
            async for item in harness._reply("question", "r", user_settings={"lang": "en"}):
                out.append(item)
            return out

        async def until(predicate):
            for _ in range(500):
                if predicate():
                    return
                await asyncio.sleep(0)
            self.fail(f"expected state not reached: {harness.sent}, {harness.rpc[-4:]}")
        if early == "stop-commit":
            lookup = patch.object(oc, "_owui_request_task", return_value=request)
            lookup.start()
            self.addCleanup(lookup.stop)
        with patch.object(oc, "_pending_emitter", AsyncMock(return_value=continuation)), \
                patch.object(oc, "_owui_upsert_message", terminal), \
                patch.object(oc, "_settle_steered_replies", AsyncMock()):
            task = asyncio.create_task(read())
            try:
                await until(lambda: f"{harness.SK}:run-1" in harness.conn._consumers or task.done())
                if task.done():
                    task.result()
                harness.active = True
                c = harness.conn._consumers[f"{harness.SK}:run-1"]
                c.started = True
                q = harness._queue("run-1")
                def frame(text, item):
                    event = harness._delta("run-1", text)
                    event["payload"]["data"]["itemId"] = item
                    return event
                q.put_nowait(frame("before\n", "stream:1"))
                await until(lambda: len(harness.sent) == 2 or task.done())
                if task.done():
                    task.result()
                self.consume.assert_not_awaited()
                if early:
                    q.put_nowait(frame("host tail", "stream:1"))
                    q.put_nowait(frame("new opening", "stream:2"))
                    await until(q.empty)
                    harness.conn.session_history = AsyncMock(return_value={"messages": [
                        {"role": "user", "__openclaw": {"idempotencyKey": "run-1:user"}},
                        {"role": "assistant", "content": "before\nhost tail"},
                        {"role": "user", "__openclaw": {"idempotencyKey": harness.keys[-1]+":user",
                                                         "steerTargetRunId": "run-1"}},
                    ]})
                    if early in ("slow", "stop-read"):
                        harness.conn.session_history.side_effect = block
                harness.conn._on_user_message_committed(harness.SK, {"role": "user", "__openclaw": {
                    "idempotencyKey": harness.keys[-1]+":user", "steerTargetRunId": "run-1"}})
                if early in ("slow", "stop-read"):
                    await until(reading.is_set)
                    if early == "stop-read":
                        task.cancel()
                        await until(interrupted.is_set)
                        await until(lambda: self.row.current_message_id != "r")
                        self.assertFalse(release.is_set())
                        return
                    await asyncio.wait_for(saved.wait(), 0.8)
                    self.assertEqual(harness.conn.session_history.await_count, 1)
                    q.put_nowait(frame("still writing", "stream:2"))
                    await until(lambda: "still writing" in str(continuation.await_args_list))
                    return
                if early == "stop-commit":
                    await until(saved.is_set)
                    task.cancel()
                    release.set()
                    await asyncio.gather(task, return_exceptions=True)
                    stale = "before\nhost tail\n\nnew opening"
                    self.rows["r"].update(content=stale, output=[{"type": "message",
                        "content": [{"type": "output_text", "text": stale}]}])
                    request.set_result(None)
                    await until(lambda: self.rows["r"]["content"] == "before\nhost tail")
                    self.assertEqual(oc._output_reply_text(self.rows["r"]["output"]), "before\nhost tail")
                    self.assertEqual(self.rows[self.row.current_message_id]["content"], "new opening")
                    return
                if early:
                    await until(lambda: self.row.current_message_id != "r")
                    self.assertEqual(self.rows["r"].get("content"), "before\nhost tail")
                    self.assertEqual(self.rows[self.row.current_message_id]["content"], "new opening")
                q.put_nowait(harness._delta("run-1", "after\n"))
                q.put_nowait(harness._final("run-1"))
                harness.active = False
                chunks = await asyncio.wait_for(task, 3)
                self.consume.assert_awaited_once()
                self.assertIn("before", str(chunks))
                self.assertNotIn("after", str(chunks))
                if early:
                    self.assertIn("host tail", str(chunks))
                    self.assertIn("new opening", str(chunks))
                    fixes = [x for x in chunks if isinstance(x, dict) and x.get("type") == "response.output_item.done"]
                    self.assertEqual([x["item"]["content"][0]["text"] for x in fixes], ["before\nhost tail"])
                    self.assertEqual(terminal.await_args.args[2]["content"].count("new opening"), 1)
                    self.assertNotIn("host tail", terminal.await_args.args[2]["content"])
                self.assertEqual(len(harness.sent), 2)
                self.assertNotIn("abort", harness.rpc)
                self.assertEqual(terminal.await_args.args[:2], ("chat-1", self.row.current_message_id))
                self.assertIn("after", terminal.await_args.args[2]["content"])
                self.assertNotIn("before", terminal.await_args.args[2]["content"])
            finally:
                release.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_followup_saved_while_confirmation_in_flight_moves_once(self):
        t = self.t
        second = self.rows.pop("b")
        await t._pickup_queue()
        self.rows["b"] = second
        self.rows["new"] = dict(id="new", role="assistant", childrenIds=[], done=False)
        self.row.current_message_id = "new"
        await t._move_pending("chat", "u", "r", "new")
        await t._move_pending("chat", "u", "r", "new")
        self.assertEqual(self.rows["b"]["parentId"], "new")
        self.assertEqual(self.rows["new"]["childrenIds"], ["b"])
        self.assertNotIn("b", self.rows["r"]["childrenIds"])
        self.assertEqual(self.rows["b"]["meta"], {"status": "pending"})

    async def test_non_owner_uses_restricted_socket_and_own_chat_only(self):
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock, patch
        restricted = NS(send_request=AsyncMock(return_value={"runId": "restricted"}))
        self.t.conn._valves = lambda: None
        with patch.object(oc, "_sender_is_owner", AsyncMock(return_value=False)), \
                patch.object(oc, "_get_restricted_connection", AsyncMock(return_value=restricted)):
            await self.t._pickup_queue()
        self.send.assert_not_awaited()
        restricted.send_request.assert_awaited_once()
        req = restricted.send_request.await_args.args[1]
        self.assertEqual(req["queueMode"], "steer")
        self.assertFalse(set(req).intersection(oc.ADMIN_ONLY_SEND_FIELDS))
        self.assertIn("same\n\nsame", req["message"])

    async def test_blocked_send_lock_cannot_block_reader_or_revive_after_stop(self):
        import asyncio
        lock = asyncio.Lock()
        await lock.acquire()
        self.t.conn.send_section = lambda sk: lock
        self.t._schedule_pickup()
        await asyncio.sleep(0)
        self.assertFalse(self.t.pickup_job.done())
        self.t._close_steering()
        lock.release()
        await asyncio.gather(self.t.pickup_job, return_exceptions=True)
        self.send.assert_not_awaited()

    async def test_known_disconnected_before_rpc_releases_pending(self):
        self.send.side_effect = oc.GatewayError("not connected", error={"code": oc.GATEWAY_NOT_READY_CODE})
        await self.t._pickup_queue()
        self.assertIsNone(self.t.queue_claim)
        self.assertEqual(self.rows["a"]["meta"], {"status": "pending"})

    async def test_steer_finishes_status_on_original_bubble(self):
        from unittest.mock import AsyncMock, patch
        t = self.t
        original = t.__event_emitter__
        await t._pickup_queue()
        with patch.object(oc, "_owui_upsert_message", AsyncMock(return_value=True)):
            await t._queue_boundary({"idem": t.queue_claim[0], "into": "run"})
        original.assert_any_await({"type": "status", "data": {"description": "", "done": True}})

    async def test_migration_error_does_not_lose_the_confirmed_target(self):
        from unittest.mock import AsyncMock, patch
        t = self.t
        await t._pickup_queue()
        t._move_pending = AsyncMock(side_effect=[RuntimeError("db"), None])
        with patch.object(oc, "_owui_upsert_message", AsyncMock(return_value=True)):
            await t._queue_boundary({"idem": t.queue_claim[0], "into": "run"})
        self.assertEqual(t.owui_message_id, self.row.current_message_id)
        self.assertNotEqual(t.owui_message_id, "r")
        self.assertEqual(t.steered_replies_before()[0]["message_id"], "r")
        self.consume.assert_awaited_once()
        self.send.assert_awaited_once()

    async def test_failed_save_does_not_emit_done(self):
        from unittest.mock import AsyncMock, patch
        t = self.t
        t.queue_output, t.queue_text = [], "kept"
        with patch.object(oc, "_owui_upsert_message", AsyncMock(return_value=None)):
            with self.assertRaises(RuntimeError):
                await t._save_queue_output()
        t.__event_emitter__.assert_not_awaited()

    async def test_matching_commit_after_host_end_settles_both_without_resend(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        t = self.t
        await t._pickup_queue()
        idem = t.queue_claim[0]
        with patch.object(oc, "_settle_steered_replies", AsyncMock()) as settle, \
                patch.object(oc, "_owui_upsert_message", AsyncMock(return_value=True)):
            t._close_steering()
            oc._GatewayConnection._on_user_message_committed(t.conn, "sk", {"role": "user",
                "__openclaw": {"idempotencyKey": idem + ":user", "steerTargetRunId": "run"}})
            for _ in range(50):
                if settle.await_count:
                    break
                await asyncio.sleep(0)
            settle.assert_awaited_once()
            refs = settle.await_args.args[2]
            self.assertEqual([r["span_run"] for r in refs], ["run", idem])
            self.consume.assert_awaited_once()
            self.send.assert_awaited_once()
            self.assertFalse(t.conn._queue_commits)

    async def test_deferred_queue_failure_never_ends_stream(self):
        from unittest.mock import AsyncMock
        self.mod.get_queued_messages = AsyncMock(side_effect=RuntimeError("db"))
        self.t._schedule_pickup()
        await self.t.pickup_job
        self.assertFalse(self.t.ended)
        self.send.assert_not_awaited()

    async def _cancel_after_dispatch(self, exc, *, acknowledged=False):
        import asyncio
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock, Mock

        t = self.t
        t.pipe = NS(valves=NS(SEND_STOP_ON_CANCEL=True))
        t.adopted_run_id = None
        t.maybe_emit_snapshot = AsyncMock()
        t.conn.park_cancelled_turn = Mock()
        t.conn.abort, t.conn.send_stop = AsyncMock(), AsyncMock()
        t.conn.reconnecting = False
        sent, release = asyncio.Event(), asyncio.Event()

        async def dispatch(*args, **kw):
            sent.set()
            await release.wait()
            return {"runId": idem}

        self.send.side_effect = dispatch
        t._schedule_pickup()
        await asyncio.wait_for(sent.wait(), 1)
        idem = t.queue_claim[0]
        if acknowledged:
            release.set()
            await asyncio.wait_for(t.pickup_job, 1)
            self.assertFalse(t.queue_proof.done())
            self.assertEqual(self.rows["a"]["meta"]["status"], "openclaw_unconfirmed")

        async def history(*args, **kwargs):
            if not t.conn.abort.await_count or t.conn.send_stop.await_count or t.pickup_job.cancelled():
                return {"messages": []}
            return {"messages": [
                {"role": "user", "idempotencyKey": idem + ":user", "content": "same"},
                {"role": "assistant", "__openclaw": {"runId": idem}, "stopReason": "stop",
                 "content": [{"type": "text", "text": "queued answer"}]}]}

        t.conn.session_history = history
        t._close_steering()
        await t.park(exc)
        entry = t.conn.park_cancelled_turn.call_args
        await oc._GatewayConnection._abort_cancelled_run(t.conn, *entry.args[:2], entry.kwargs["send_stop"])
        release.set()
        await asyncio.gather(t.pickup_job, return_exceptions=True)
        await asyncio.wait_for(t.settle_pickup, 1)
        t.conn.abort.assert_awaited_once_with("sk", "run")
        t.conn.send_stop.assert_not_awaited()
        self.assertFalse(t.pickup_job.cancelled())
        self.assertEqual(self.rows[self.row.current_message_id]["content"], "queued answer")
        self.consume.assert_awaited_once()
        self.send.assert_awaited_once()

    async def test_send_now_after_dispatch_preserves_pickup(self):
        await self._cancel_after_dispatch(GeneratorExit())

    async def test_native_cancel_after_gateway_ack_before_steer_commit(self):
        # Same event order as both the 21 ms and 542 ms incidents. No sleep:
        # the RPC has returned but there is still no transcript receipt.
        import asyncio
        await self._cancel_after_dispatch(asyncio.CancelledError(), acknowledged=True)

    async def test_stop_after_dispatch_preserves_pickup(self):
        import asyncio
        await self._cancel_after_dispatch(asyncio.CancelledError())

    async def test_cancel_then_explicit_refusal_restores_once(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        t = self.t
        t._warn_unconfirmed = AsyncMock()
        sent, release = asyncio.Event(), asyncio.Event()

        async def refuse(*args, **kw):
            sent.set()
            await release.wait()
            raise oc.GatewayError("not admitted", error={"retryable": True})

        self.send.side_effect = refuse
        with patch.object(oc, "_answer_held_messages") as drain:
            t._schedule_pickup()
            await asyncio.wait_for(sent.wait(), 1)
            t._close_steering()
            release.set()
            await asyncio.wait_for(t.settle_pickup, 1)
            drain.assert_called_once_with("chat", "r")
        self.send.assert_awaited_once()
        self.assertIsNone(t.queue_claim)
        self.assertFalse(t.turn.pickup_in_flight)
        t._warn_unconfirmed.assert_not_awaited()
        for mid in ("a", "b"):
            self.assertEqual(self.rows[mid]["meta"], {"status": "pending"})

    async def test_stop_without_pickup_keeps_configured_fallback(self):
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock, Mock
        t = self.t
        t.pipe = NS(valves=NS(SEND_STOP_ON_CANCEL=True))
        t.adopted_run_id = None
        t.maybe_emit_snapshot = AsyncMock()
        t.conn.park_cancelled_turn = Mock()
        t._close_steering()
        await t.park(GeneratorExit())
        self.assertTrue(t.conn.park_cancelled_turn.call_args.kwargs["send_stop"])

    async def test_independently_finished_input_is_recovered_not_resent(self):
        from unittest.mock import AsyncMock, patch
        t = self.t
        await t._pickup_queue()
        idem = t.queue_claim[0]
        t.conn.reconnecting = False
        t.conn.session_history = AsyncMock(return_value={"messages": [
            {"role": "user", "idempotencyKey": idem + ":user", "content": "same"},
            {"role": "assistant", "__openclaw": {"runId": idem}, "stopReason": "stop",
             "content": [{"type": "text", "text": "answer from independent run"}]}]})
        with patch.object(oc, "_owui_upsert_message", AsyncMock(return_value=True)) as saved:
            t._close_steering()
            await __import__("asyncio").wait_for(t.settle_pickup, 1)
            saved.assert_not_awaited()
            self.assertEqual(self.rows[self.row.current_message_id]["content"], "answer from independent run")
            self.consume.assert_awaited_once()
            self.send.assert_awaited_once()

    async def test_warn_only_when_settlement_expires(self):
        from unittest.mock import AsyncMock
        t = self.t
        await t._pickup_queue()
        t._read_saved_proof = AsyncMock(side_effect=__import__("asyncio").TimeoutError())
        t._warn_unconfirmed = AsyncMock()
        await t._late_queue_commit()
        t._warn_unconfirmed.assert_awaited_once()

    async def test_question_modal_is_released_by_the_saved_event_not_the_blocked_reader(self):
        import asyncio
        from unittest.mock import AsyncMock
        t = self.t
        t.question_in_modal = True
        t.leave_question = AsyncMock()
        await self.mod.queue_user_message(None, "chat", self.user, {"id": "a"}, "r")
        await asyncio.sleep(0)
        t.leave_question.assert_awaited_once()
        self.send.assert_not_awaited()

    async def test_proof_after_disconnect_waits_for_transcript_content(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        t = self.t
        await t._pickup_queue()
        added = asyncio.Event()
        t.conn.session_message_event = lambda _: added
        t.conn.session_history = AsyncMock(return_value={"messages": []})
        t.conn.reconnecting = False
        t.queue_proof.set_result("run")
        t._queue_boundary = AsyncMock()
        handler = asyncio.create_task(t._late_queue_commit())
        try:
            await asyncio.sleep(0)
            t._queue_boundary.assert_not_awaited()
            with patch.object(oc, "_history_span_messages", return_value=[{"role": "assistant", "content": "ok"}]):
                added.set()
                await asyncio.wait_for(handler, 1)
            self.assertEqual(t._queue_boundary.await_args.kwargs["span"][0]["content"], "ok")
        finally:
            handler.cancel()
            await asyncio.gather(handler, return_exceptions=True)

    async def test_idle_event_alone_recovers_confirmed_tail_without_a_closing_copy(self):
        import asyncio
        from unittest.mock import AsyncMock
        t = self.t
        await t._pickup_queue()
        idem = t.queue_claim[0]
        appended, settled = asyncio.Event(), asyncio.Event()
        t.conn.session_message_event = lambda _: appended
        t.conn.session_change_event = lambda _: settled
        t.conn.session_history = AsyncMock(return_value={"messages": []})
        t.conn.reconnecting = False
        t.queue_proof.set_result("run")
        t._queue_boundary = AsyncMock()
        async def idle(*args):
            return not settled.is_set()
        from unittest.mock import patch
        with patch.object(oc, "_session_list_active", idle):
            handler = asyncio.create_task(t._late_queue_commit())
            try:
                await asyncio.sleep(0)
                t._queue_boundary.assert_not_awaited()
                t.conn.session_history.return_value = {"messages": [
                    {"role": "user", "__openclaw": {"idempotencyKey": idem + ":user",
                                                     "steerTargetRunId": "run"}},
                    {"role": "assistant", "content": "answer after reconnect"}]}
                settled.set()
                await asyncio.wait_for(handler, 1)
                self.assertEqual(t._queue_boundary.await_args.kwargs["span"][0]["content"], "answer after reconnect")
            finally:
                handler.cancel()
                await asyncio.gather(handler, return_exceptions=True)

    async def test_failing_listener_preserves_native_ack(self):
        def failed():
            raise RuntimeError("consumer closed")
        self.t.queue_listener[0]["chat", "u", "r"] = failed
        self.assertTrue(await self.mod.queue_user_message(None, "chat", self.user, {"id": "a"}, "r"))

    async def test_retiring_connection_keeps_exact_waiter(self):
        from types import SimpleNamespace as NS
        conn = NS(_consumers={}, _open_send_sections=0, _queue_commits={("sk", "input"): object()})
        self.assertTrue(oc._GatewayConnection._serving(conn))
        conn._queue_commits.clear()
        self.assertFalse(oc._GatewayConnection._serving(conn))

    async def test_terminal_notice_before_modal_is_not_lost(self):
        from unittest.mock import AsyncMock
        self.t.maybe_answer_user_input = AsyncMock()
        self.t.pending_prompt_text = "question"
        await self.mod.queue_user_message(None, "chat", self.user, {"id": "a"}, "r")
        result = await self.t.ask_held_prompt()
        self.assertFalse(result.handled)
        self.t.maybe_answer_user_input.assert_not_awaited()

    async def test_empty_confirmed_span_counts_as_delivery(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        t = self.t
        await t._pickup_queue()
        t.conn.session_history = AsyncMock(return_value={"messages": []})
        t.conn.session_message_event = lambda _: asyncio.Event()
        t.queue_proof.set_result("run")
        t._queue_boundary = AsyncMock()
        with patch.object(oc, "_history_span_messages", return_value=[]):
            await asyncio.wait_for(t._late_queue_commit(), 0.5)
        self.assertEqual(t._queue_boundary.await_args.kwargs["span"], [])

    async def test_cancel_during_claim_after_branch_switch_restores_original_only(self):
        import asyncio
        from unittest.mock import patch
        t = self.t
        original = t._claim_queue

        async def move(*args, **kw):
            result = await original(*args, **kw)
            if not kw.get("restore"):
                self.row.current_message_id = "newer"
                self.rows["r"]["done"] = True
                raise asyncio.CancelledError()
            return result
        t._claim_queue = move
        with patch.object(oc, "_answer_held_messages") as drain:
            with self.assertRaises(asyncio.CancelledError):
                await t._pickup_queue()
            self.assertEqual(self.rows["a"]["meta"], {"status": "pending"})
            self.assertEqual(self.row.current_message_id, "newer")
            drain.assert_called_once_with("chat", "r")
            self.send.assert_not_awaited()

    async def test_confirmed_late_answer_preserves_newer_branch(self):
        from unittest.mock import AsyncMock, patch
        t = self.t
        await t._pickup_queue()
        self.row.current_message_id = "newer"
        self.rows["r"]["childrenIds"].append("sibling")
        self.rows["sibling"] = {"id": "sibling", "parentId": "r", "childrenIds": ["newer"]}
        self.rows["newer"] = {"id": "newer", "parentId": "sibling", "content": "stay"}
        proof = {"idem": t.queue_claim[0], "into": "run"}
        span = [{"role": "assistant", "content": "late answer"}]
        with patch.object(oc, "_settle_steered_replies", AsyncMock()):
            await t._queue_boundary(proof, late=True, span=span)
            await t._queue_boundary(proof, late=True, span=span)
        self.assertEqual(self.row.current_message_id, "newer")
        self.assertEqual(self.rows["newer"]["content"], "stay")
        self.assertEqual(len(self.rows["r"]["childrenIds"]), 2)
        self.assertIn("sibling", self.rows["r"]["childrenIds"])
        self.assertNotIn("a", self.rows)
        self.assertEqual(sum(m.get("content") == "late answer" for m in self.rows.values()), 1)
        self.send.assert_awaited_once()

    async def test_late_snapshot_failure_rolls_back_before_retry(self):
        from unittest.mock import AsyncMock, patch
        t = self.t
        await t._pickup_queue()
        self.fail_snapshot = 1
        with patch.object(oc, "_owui_upsert_message", AsyncMock(return_value=None)) as separate, \
                patch.object(oc, "_settle_steered_replies", AsyncMock()):
            await t._queue_boundary({"idem": t.queue_claim[0], "into": "run"}, late=True,
                                    span=[{"role": "assistant", "content": "recovered"}])
            separate.assert_not_awaited()
        self.assertEqual(self.rollbacks, 1)
        self.assertEqual(len(self.rows), 3)
        answer = self.rows[self.row.current_message_id]
        self.assertTrue(answer["done"])
        self.assertEqual(answer["content"], "recovered")
        self.assertTrue(answer["output"])
        self.send.assert_awaited_once()

    async def test_deleted_leaf_at_transaction_entry_never_recreated(self):
        t = self.t
        await t._pickup_queue()
        self.on_lock = lambda: self.rows.pop("b")
        await t._queue_boundary({"idem": t.queue_claim[0], "into": "run"})
        self.assertEqual(self.row.current_message_id, "r")
        self.assertNotIn("b", self.rows)
        self.assertIn("a", self.rows)
        self.assertEqual(t.owui_message_id, "r")

    async def test_failed_late_save_keeps_claim_without_empty_stub_or_false_delivery_warning(self):
        from unittest.mock import AsyncMock
        t = self.t
        await t._pickup_queue()
        idem = t.queue_claim[0]
        self.fail_snapshot = 2
        t._read_saved_proof = AsyncMock(return_value=(
            {"idem": idem, "into": "run"}, {"late": True, "span": [{"role": "assistant", "content": "late"}]}))
        t._warn_unconfirmed = AsyncMock()
        t._warn_queue_save = AsyncMock()
        await t._late_queue_commit()
        self.assertEqual(self.rollbacks, 2)
        self.assertEqual(set(self.rows), {"r", "a", "b"})
        self.assertEqual(self.row.current_message_id, "r")
        for mid in ("a", "b"):
            self.assertEqual(self.rows[mid]["meta"]["request"], idem)
        t._warn_queue_save.assert_awaited_once()
        t._warn_unconfirmed.assert_not_awaited()
        self.send.assert_awaited_once()

    async def test_branch_switch_inside_live_close_keeps_selected_head(self):
        from unittest.mock import AsyncMock, patch
        t = self.t
        await t._pickup_queue()
        self.on_lock = lambda: setattr(self.row, "current_message_id", "other")
        with patch.object(oc, "_owui_upsert_message", AsyncMock(return_value=True)):
            await t._queue_boundary({"idem": t.queue_claim[0], "into": "run"})
        self.assertEqual(self.row.current_message_id, "other")
        self.assertNotEqual(t.owui_message_id, "r")
        self.assertIn(t.owui_message_id, self.rows)
        self.assertEqual(self.rows[t.owui_message_id]["done"], False)
        self.send.assert_awaited_once()


class QueueVisibility(unittest.IsolatedAsyncioTestCase):
    async def test_read_during_room_join_reconciles_after_join(self):
        import asyncio
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        pool = {"new": {"id": "u", "rooms": []}}
        entered, release = asyncio.Event(), asyncio.Event()

        async def native(sid, data):
            if data["data"]["type"] == "join":
                entered.set()
                await release.wait()
                pool[sid]["rooms"] = ["chat:c"]
            return True

        sio = NS(handlers={"/": {"events:chat": native}}, emit=AsyncMock())
        watch = oc._queue_visibility(NS(sio=sio, SESSION_POOL=pool),
                                     AsyncMock(return_value=NS(user_id="u", current_message_id="b")))
        hook = sio.handlers["/"]["events:chat"]
        watch.begin("u", "c", "claim", set())
        watch.committed("u", "c", "claim", "b")
        job = asyncio.create_task(hook("new", {"chat_id": "c", "data": {"type": "join"}}))
        await asyncio.wait_for(entered.wait(), 2)
        await hook("new", {"chat_id": "c", "data": {"type": "last_read_at"}})
        sio.emit.assert_not_awaited()
        release.set()
        await job
        sio.emit.assert_awaited_once_with("events", {"chat_id": "c", "message_id": "b",
                                          "data": {"type": "chat:reload"}}, to="new")

    async def test_failed_or_abandoned_join_never_refreshes(self):
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        for abandoned in (True, False):
            async def native(sid, data):
                if data["data"]["type"] == "join":
                    await hook(sid, {"chat_id": "c", "data": {"type": "last_read_at"}})
                    if abandoned:
                        await hook(sid, {"chat_id": "c", "data": {"type": "leave"}})
                    return abandoned
                return True
            sio = NS(handlers={"/": {"events:chat": native}}, emit=AsyncMock())
            room = NS(sio=sio, SESSION_POOL={"sid": {"id": "u", "rooms": ["chat:c"]}})
            watch = oc._queue_visibility(room, AsyncMock(return_value=NS(user_id="u", current_message_id="a")))
            hook = sio.handlers["/"]["events:chat"]
            watch.begin("u", "c", "claim", set())
            watch.committed("u", "c", "claim", "a")
            await hook("sid", {"chat_id": "c", "data": {"type": "join"}})
            sio.emit.assert_not_awaited()

    async def test_rejoin_after_missed_commit_is_private_and_one_shot(self):
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        pool = {"old": {"id": "owner", "chat_ids": ["c"]}}
        native = AsyncMock(return_value=True)
        sio = NS(handlers={"/": {"events:chat": native}}, emit=AsyncMock())
        room = NS(sio=sio, SESSION_POOL=pool)
        read = AsyncMock(return_value=NS(user_id="owner", current_message_id="answer"))
        watch = oc._queue_visibility(room, read)
        watch.begin("owner", "c", "claim", {"old"})
        hook = sio.handlers["/"]["events:chat"]
        event = {"chat_id": "c", "data": {"type": "last_read_at"}}
        pool.update(new={"id": "owner", "rooms": ["chat:c"]},
                    guest={"id": "guest", "chat_ids": ["c"]},
                    away={"id": "owner", "chat_ids": ["other"]})
        watch.committed("owner", "c", "claim", "answer")
        for sid in ("old", "guest", "away"):
            self.assertTrue(await hook(sid, event))
        sio.emit.assert_not_awaited()
        await hook("new", event)
        await hook("new", event)
        sio.emit.assert_awaited_once_with("events", {"chat_id": "c", "message_id": "answer",
                                             "data": {"type": "chat:reload"}}, to="new")
        watch.begin("owner", "c", "another", set(pool))
        pool["next"] = {"id": "owner", "rooms": ["chat:c"]}
        watch.committed("owner", "c", "another", "new-answer")
        await hook("next", event)
        self.assertEqual(sio.emit.await_count, 1)

    async def test_recheck_viewer_and_latest_commit_across_await(self):
        import asyncio
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        pool = {}
        sio = NS(handlers={"/": {"events:chat": AsyncMock(return_value=True)}}, emit=AsyncMock())
        room = NS(sio=sio, SESSION_POOL=pool)
        row = NS(user_id="u", current_message_id="answer")
        read = AsyncMock(return_value=row)
        watch = oc._queue_visibility(room, read)
        self.assertIs(oc._queue_visibility(room, read), watch)
        watch.begin("u", "c", "q", set())
        watch.committed("u", "c", "q", "answer")
        hook = sio.handlers["/"]["events:chat"]
        event = {"chat_id": "c", "data": {"type": "last_read_at"}}
        pool["sid"] = {"id": "u", "chat_ids": ["c"]}

        async def leave(chat):
            pool["sid"]["chat_ids"] = []
            return row

        read.side_effect = leave
        await hook("sid", event)
        sio.emit.assert_not_awaited()
        pool["sid"]["chat_ids"] = ["c"]
        read.side_effect = None
        await asyncio.gather(hook("sid", event), hook("sid", event))
        sio.emit.assert_awaited_once()

    async def test_room_batch_and_individual_redis_reads_off_loop(self):
        import threading
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        loop_thread = threading.get_ident()
        reads = []

        class Pool:
            def keys(self):
                raise AssertionError("must not enumerate Redis keys")

            def get(self, sid):
                reads.append(threading.get_ident())
                return {"id": "u", "rooms": ["chat:c"]}

        async def batches(room):
            self.assertEqual(room, "chat:c")
            yield [("old", {"id": "u", "chat_ids": ["c"]})]

        sio = NS(emit=AsyncMock())
        room = NS(sio=sio, SESSION_POOL=Pool(), get_session_pool_batches=batches)
        watch = oc._QueueVisibility(room, AsyncMock(return_value=NS(user_id="u", current_message_id="a")))
        watch.begin("u", "c", "q", await watch.viewers("u", "c"))
        watch.committed("u", "c", "q", "a")
        await watch.loaded("old", "c")
        sio.emit.assert_not_awaited()
        await watch.loaded("new", "c")
        sio.emit.assert_awaited_once()
        self.assertGreaterEqual(len(reads), 2)
        self.assertNotIn(loop_thread, reads)

    async def test_newer_claim_survives_each_socket_lookup(self):
        import asyncio
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock, patch
        for replace_at in (1, 2):
            with self.subTest(replace_at=replace_at):
                room = NS(sio=NS(emit=AsyncMock()), SESSION_POOL={"s": {"id": "u", "rooms": ["chat:c"]}})
                watch = oc._QueueVisibility(room, AsyncMock(return_value=NS(user_id="u", current_message_id="a")))
                watch.begin("u", "c", "old", set())
                watch.committed("u", "c", "old", "a")
                calls = 0

                async def lookup(fn, sid):
                    nonlocal calls
                    calls += 1
                    if calls == replace_at:
                        watch.begin("u", "c", "new", set())
                        watch.committed("u", "c", "new", "b")
                    return fn(sid)

                with patch.object(asyncio, "to_thread", lookup):
                    await watch.loaded("s", "c")
                room.sio.emit.assert_not_awaited()
                self.assertEqual(watch.entries["u", "c"][2], "b")
