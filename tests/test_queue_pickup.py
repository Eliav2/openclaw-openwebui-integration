import inspect
import os
import unittest

import openclaw_pipe as oc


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

        @asynccontextmanager
        async def txn(chat):
            yield None, self.row

        async def save(mid, chat, user, msg, db):
            self.rows[mid] = msg

        async def queue_user_message(request, chat_id, user, user_message, parent_id):
            return bool(user_message.get("id"))

        async def get_queued_messages(chat_id, user_id, reply_id):
            return [m for m in self.rows.values() if m.get("parentId") == reply_id
                    and m.get("meta") == {"status": "pending"}]

        self.insert = AsyncMock(return_value={"assistant_message": {"id": "new"}, "user_message": {"id": "input"}})

        async def insert_queued_turn(chat_id, user, reply_id, queued, assistant_meta):
            return await self.insert(chat_id, user, reply_id, queued, assistant_meta)

        self.mod = NS(queue_user_message=queue_user_message, get_queued_messages=get_queued_messages,
                      insert_queued_turn=insert_queued_turn, _parent_locks={}, has_pending_tool_approval=bool)
        self.user = NS(id="u")
        db = NS(get_messages_map_by_chat_id=AsyncMock(return_value=self.rows),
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
        t.conn = NS(send_request=self.send, register_run_target=Mock(), send_section=lambda sk: nullcontext(),
                    live_runs=lambda sk: {"run"})
        t.session_key, t._our_run_id = "sk", "run"
        t.ended = t.aborted = t.done = t.show_thinking = False
        t.renderer, t.queue, t.assistant_stream_text = oc._TurnRenderer(), oc._RunQueue(), ""
        t.steer_task, t.steer_closed = NS(cancelling=lambda: False), asyncio.Event()
        t.gateway_active_run_ids = []
        t._session_run_active = AsyncMock(return_value=True)
        t._listen_queue()
        self.addCleanup(t._close_steering)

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
        self.insert.assert_not_awaited()
        idem = t.queue_claim[0]
        for target in ("wrong", "run", "run"):
            oc._GatewayConnection._on_user_message_committed(t.conn, "sk", {
                "role": "user", "__openclaw": {"idempotencyKey": idem + ":user", "steerTargetRunId": target}})
            msg = t.queue.get_nowait()
            await t._queue_boundary(msg)
            if target == "wrong":
                self.insert.assert_not_awaited()
            else:
                await t._queue_boundary(msg)
                break
        self.insert.assert_awaited_once()
        self.assertEqual([m["id"] for m in self.insert.await_args.args[3]], ["a", "b"])
        self.assertEqual(t.owui_message_id, "new")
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
        self.insert.assert_not_awaited()
        self.assertNotEqual(self.rows["a"]["meta"]["status"], "pending")

    async def test_actual_pipe_consumes_commit_and_continues_without_a_second_request(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        import test_pipe_unit as support
        harness = support._TurnCase()
        await harness.asyncSetUp()
        self.addAsyncCleanup(harness.asyncTearDown)
        self.row.user_id = self.user.id = "u1"
        for mid in ("a", "b"):
            self.rows[mid]["user_id"] = "u1"
        self.t._close_steering()
        continuation = AsyncMock()
        terminal = AsyncMock()
        async def read():
            out = []
            async for item in harness._reply("question", "r", user_settings={"lang": "en"}):
                out.append(item)
            return out

        async def until(predicate):
            for _ in range(500):
                if predicate():
                    return
                await asyncio.sleep(0)
            self.fail(f"expected state not reached: {harness.sent}, {harness.rpc[-4:]}")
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
                q.put_nowait(harness._delta("run-1", "before\n"))
                await until(lambda: len(harness.sent) == 2 or task.done())
                if task.done():
                    task.result()
                self.insert.assert_not_awaited()
                harness.conn._on_user_message_committed(harness.SK, {"role": "user", "__openclaw": {
                    "idempotencyKey": harness.keys[-1]+":user", "steerTargetRunId": "run-1"}})
                q.put_nowait(harness._delta("run-1", "after\n"))
                q.put_nowait(harness._final("run-1"))
                harness.active = False
                chunks = await asyncio.wait_for(task, 3)
                self.insert.assert_awaited_once()
                self.assertIn("before", str(chunks))
                self.assertNotIn("after", str(chunks))
                self.assertEqual(len(harness.sent), 2)
                self.assertNotIn("abort", harness.rpc)
                self.assertEqual(terminal.await_args.args[:2], ("chat-1", "new"))
                self.assertIn("after", terminal.await_args.args[2]["content"])
                self.assertNotIn("before", terminal.await_args.args[2]["content"])
            finally:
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
