"""Synthetic stock child chats. Only the server-side receipt chooses a target."""
import tempfile
import unittest
from dataclasses import replace
from types import SimpleNamespace

from _test_stubs import install_stubs

install_stubs()

import openclaw_pipe as pipe  # noqa: E402


class NativeThreads(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = pipe._ThreadStore(tmp.name)
        self.root = pipe._owui_session_key("main", "u", "chat")
        self.a = pipe._ThreadLink("u", "chat", "a", self.root, self.root, "agent:main:subagent:a", "run-a")
        self.b = replace(self.a, chat="b", parent=self.a.key, key="agent:main:subagent:b", run="run-b")
        self.parents = {self.a.key: self.root, self.b.key: self.a.key}
        self.chats = {"chat": SimpleNamespace(user_id="u", meta={})}
        for link in (self.a, self.b):
            self.chats[link.chat] = SimpleNamespace(
                user_id="u", meta=dict(internal=True, openclaw_thread="v1", type="subagent", parent_chat_id="chat"))
            self.assertTrue(self.store.reserve(link))

    async def read(self, chat):
        return self.chats.get(chat)

    async def describe(self, method, params, timeout):
        self.assertEqual(method, "sessions.describe")
        key = params["key"]
        return {"session": {"key": key, "spawnedBy": self.parents.get(key)}}

    async def check(self, link, user="u"):
        return await self.store.verify(link, user, "main", self.read, self.describe)

    def test_writer_matches_main_with_missing_rows_or_no_current_id(self):
        for current, rows, parent in [
            ("absent", {}, "absent"),
            ("a", {"a": {"childrenIds": ["absent"]}}, "absent"),
            ("a", {"a": {"parentId": "gone", "childrenIds": []}}, "a"),
            (None, {}, None),
        ]:
            with self.subTest(current=current, parent=parent):
                h = dict(messages=rows, currentId=current)
                leaf = pipe._deepest_leaf_id(rows, current)
                changed = pipe._append_turn_assistant(h, leaf, "reply", "u", "m", "model", {})
                self.assertEqual(h["currentId"], "reply")
                self.assertEqual(changed["reply"]["parentId"], parent)
                self.assertFalse(changed["reply"]["done"])
                if parent:
                    self.assertEqual(changed[parent]["childrenIds"], ["reply"])

    async def test_allowlist_fail_closed_and_star_only(self):
        v = SimpleNamespace(NATIVE_THREADS=True)
        for value in (None, "", " ", " , ", "u,", "u;bad", "*,u", "u,not a user", "u,*"):
            v.NATIVE_THREAD_USERS = value
            self.assertFalse(await pipe._thread_enabled(v, "u"), value)
        v.NATIVE_THREAD_USERS = " * "
        self.assertTrue(await pipe._thread_enabled(v, "u"))

    async def test_autonomous_spawn_requires_verified_owner_and_exact_root(self):
        import sys
        from unittest.mock import AsyncMock, patch
        from _test_helpers import owui_modules
        valves = SimpleNamespace(NATIVE_THREADS=True, NATIVE_THREAD_USERS="*", AGENT_ID="main",
                                 STATE_DIR=self.store.directory)
        instance = SimpleNamespace(valves=valves)
        conn = SimpleNamespace(parse_owui_session_key=lambda key: ("u", "chat"), _thread_parents={})
        chat = SimpleNamespace(id="chat", user_id="other", current_message_id="a", meta={}, chat={"models":["m"]})
        modules = owui_modules()
        modules["open_webui.main"] = SimpleNamespace(app=object())
        modules["open_webui.models.chats"] = SimpleNamespace(Chats=SimpleNamespace(
            get_chat_metadata_by_id=AsyncMock(return_value=chat)))
        with patch.dict(sys.modules, modules), patch.object(pipe, "_thread_create", AsyncMock()) as create, \
             patch.object(pipe, "_thread_compatible", return_value=True):
            await pipe._thread_recover(instance, conn)
            for key in (self.root, self.root+"-m1", self.root):
                await pipe._thread_autonomous(conn, key, self.a.key, "work", {"runId": self.a.run})
                if key == self.root and chat.user_id == "other":
                    create.assert_not_awaited()
                    chat.user_id = "u"
            create.assert_awaited_once()

    async def test_named_users_by_id_or_stored_email(self):
        from unittest.mock import AsyncMock, patch
        v = SimpleNamespace(NATIVE_THREADS=True, NATIVE_THREAD_USERS="u, second@example.invalid")
        with patch.object(pipe, "_user_email", AsyncMock(return_value="other@example.invalid")) as email:
            self.assertTrue(await pipe._thread_enabled(v, "u"))
            self.assertFalse(await pipe._thread_enabled(v, "other"))
            email.return_value = "SECOND@example.invalid"
            self.assertTrue(await pipe._thread_enabled(v, "two"))
            v.NATIVE_THREADS = False
            self.assertFalse(await pipe._thread_enabled(v, "u"))

    def test_history_seeds_omit_passive_lines_only(self):
        messages = [{"role": "assistant", "content": "answer"},
                    {"role": "assistant", "content": "private line", "meta": {"openclaw_finish": ["key"]}}]
        for kind in (pipe.SEED_COPY, pipe.SEED_TEMPORARY, pipe.SEED_COLUMN):
            seed = pipe._history_seed(messages, kind=kind)
            self.assertNotIn("private line", seed)
            self.assertIn("answer", seed)

    def test_seed_and_title_filter_when_metadata_is_stripped(self):
        line = "**Ferry**: Done. [Open thread](/c/oc-thread-" + "a"*32 + ")"
        msg = {"role": "assistant", "content": line}
        self.assertEqual(pipe._history_seed([msg]), "")
        self.assertTrue(pipe._thread_is_finish(msg))
        self.assertFalse(pipe._thread_is_finish(dict(msg, role="user")))
        self.assertFalse(pipe._thread_is_finish(dict(msg, content="Example: " + line)))

    def test_long_name_ends_cleanly(self):
        title = pipe._thread_label("Travel  " * 500, "en")
        self.assertLessEqual(len(title), 80)
        self.assertTrue(title.endswith("Travel…"))
        self.assertEqual(pipe._thread_label("A   trip", "en"), "A trip")

    def test_default_off(self):
        self.assertFalse(pipe.Pipe.Valves().NATIVE_THREADS)

    def test_durable_unique_beyond_twenty(self):
        self.assertEqual(pipe._ThreadStore(self.store.directory).find("b"), self.b)
        self.assertFalse(self.store.reserve(replace(self.a, chat="dup")))
        for i in range(2, 26):
            item = replace(self.a, chat=str(i), key="key"+str(i), run="run"+str(i))
            self.assertTrue(self.store.reserve(item))

    async def test_flat_display_does_not_shorten_real_chain(self):
        self.assertEqual(await self.check(self.b), self.b.key)
        self.parents[self.a.key] = "other"
        with self.assertRaises(PermissionError):
            await self.check(self.b)

    async def test_wrong_caller_missing_ancestor_and_wrong_run(self):
        for link, user in [(self.b, "v"), (replace(self.b, run="run-a"), "u"),
                           (replace(self.b, key=self.a.key), "u"), (replace(self.b, chat="clone"), "u")]:
            with self.assertRaises(PermissionError):
                await self.check(link, user)
        self.chats["chat"].user_id = "v"
        with self.assertRaises(PermissionError):
            await self.check(self.b)
        self.chats.pop("chat")
        with self.assertRaises(PermissionError):
            await self.check(self.b)

    async def test_missing_or_reparented_session(self):
        for parent in (None, self.root, self.b.key):
            self.parents[self.b.key] = parent
            with self.assertRaises(PermissionError):
                await self.check(self.b)

    async def test_disabled_or_unbound_child_is_never_a_root(self):
        valves = pipe.Pipe.Valves()
        with self.assertRaises(PermissionError):
            await pipe._thread_target(valves, "oc-thread-a", "u", "u", self.describe)
        self.assertIsNone(await pipe._thread_target(valves, "ordinary", "u", "u", self.describe))
        self.chats["a"].meta.pop("openclaw_thread")
        with self.assertRaises(PermissionError):
            await self.check(self.a)

    async def test_conflicting_parents(self):
        async def conflicting(method, params, timeout):
            return {"session": {"spawnedBy": self.root, "parentSessionKey": "other"}}
        with self.assertRaises(PermissionError):
            await self.store.verify(self.a, "u", "main", self.read, conflicting)

    def test_exact_pair_only(self):
        import asyncio
        queue = asyncio.Queue()
        conn = SimpleNamespace(_thread_parents={self.root: True}, _thread_queues={(self.a.key, self.a.run): queue})
        for item in (self.b, replace(self.a, run=self.b.run), self.a):
            pipe._thread_event(conn, {"sessionKey": item.key, "runId": item.run}, None)
        self.assertEqual(queue.qsize(), 1)
        self.assertEqual(queue.get_nowait()["runId"], self.a.run)

    def test_terminal_reasons_keep_partial_text(self):
        for status, reason in [("timeout", "timed out"), ("killed", "stopped"), ("failed", "failed")]:
            for partial in ("", "First findings"):
                result = pipe._thread_output(SimpleNamespace(text=partial, output=[]), True,
                                             pipe._THREAD_REASON[status], "en")
                self.assertIn(reason, result["error"]["content"])
                self.assertIn(reason, result["content"])
                self.assertTrue(result["content"].startswith(partial))

    async def test_child_cannot_run_root_controls(self):
        from unittest.mock import AsyncMock
        import openclaw_status_action as status
        action = status.Action()
        action._run_status = AsyncMock(return_value={"status": "ok"})
        action._run_compact = AsyncMock(return_value={"status": "ok"})
        for mode in ("status", "compact"):
            with self.subTest(mode=mode):
                result = await action.action({"chat_id": "oc-thread-a", "mode": mode},
                                             __user__={"id": "u"}, __event_emitter__=AsyncMock())
                self.assertEqual(result["status"], "error")
        action._run_status.assert_not_awaited()
        action._run_compact.assert_not_awaited()

    async def test_stop_waits_for_exact_child_and_preserves_restricted_route(self):
        from unittest.mock import AsyncMock, patch
        conn = SimpleNamespace()
        ack = {"aborted": True, "runIds": [self.b.run]}
        with patch.object(pipe, "_run_request", AsyncMock(return_value=ack)) as route:
            result = await pipe._GatewayConnection.abort(conn, self.b.key, self.b.run, wait=True, owner=False)
        self.assertEqual(result, ack)
        route.assert_awaited_once_with(conn, pipe.RUN_ABORT, {"sessionKey": self.b.key, "runId": self.b.run},
                                       wait=True, owner=False)


class MirrorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import asyncio
        import sys
        from unittest.mock import AsyncMock, patch
        from _test_helpers import owui_modules

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.link = pipe._ThreadLink("u", "chat", "a", "root", "root", "child", "run")
        valves = SimpleNamespace(STATE_DIR=tmp.name, NATIVE_THREADS=True, NATIVE_THREAD_USERS="u", AGENT_ID="main")
        self.instance = SimpleNamespace(valves=valves)
        chats = SimpleNamespace(get_chat_metadata_by_id=AsyncMock(return_value=SimpleNamespace(id="chat", user_id="u", meta={})),
                                is_chat_owner=AsyncMock(return_value=True), insert_new_chat=AsyncMock(return_value=None))
        self.insert = chats.insert_new_chat
        modules = owui_modules(sio=AsyncMock(), get_event_emitter=AsyncMock(return_value=AsyncMock()))
        modules["open_webui.models.chats"] = SimpleNamespace(Chats=chats, ChatForm=SimpleNamespace)
        modules["open_webui.runs"] = SimpleNamespace(create_run=AsyncMock(), list_run_ids_by_item_id=AsyncMock(return_value=[]))
        modules["open_webui.main"] = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
        self.write = AsyncMock()
        self.shutdown = False
        for item in (patch.dict(sys.modules, modules), patch.object(pipe, "_owui_upsert_message", self.write),
                     patch.object(pipe, "_thread_compatible", return_value=True),
                     patch.object(pipe, "_sender_is_owner", AsyncMock(return_value=False)),
                     patch.object(pipe, "owui_shutting_down", lambda: self.shutdown)):
            item.start()
            self.addCleanup(item.stop)
        self.queue = asyncio.Queue()
        self.fail_describe = self.fail_history = 0
        self.describe_count = self.history_count = 0
        self.messages = [{"role": "assistant", "content": "Complete."}]
        self.conn = SimpleNamespace(send_request=self.rpc, abort=AsyncMock(return_value={"aborted": True, "runIds": ["run"]}),
                                    ensure_message_subscription=AsyncMock(), _thread_queues={})
        self.conn.session_history = pipe._GatewayConnection.session_history.__get__(self.conn)
        turn = SimpleNamespace(pipe=self.instance, column=0, __request__=SimpleNamespace(app=object()),
                               owui_origin_chat_id="chat", owui_origin_user_id="u", __user__={"id": "u"},
                               __metadata__={"message_id": "m"}, body={"model": "test"}, session_key="root", conn=self.conn)
        turn.lang = "en"
        await pipe._thread_register(turn)
        self.root = self.conn._thread_parents["root"]
        self.root.store.verify = AsyncMock(return_value="child")

    async def rpc(self, method, params, timeout):
        if method == "sessions.describe":
            self.describe_count += 1
            if self.describe_count <= self.fail_describe:
                raise TimeoutError()
            return {"session": {"spawnedBy": "root", "lastRunId": self.link.run, "status": getattr(self, "status", "done")}}
        if method == "sessions.list":
            active = getattr(self, "active", False)
            if active is None:
                raise TimeoutError()
            return {"sessions": [{"key": self.link.key, "hasActiveRun": active,
                                  "activeRunIds": ["announce:requester-settle:wake"] if active else []}]}
        self.history_count += 1
        if self.history_count <= self.fail_history:
            raise TimeoutError()
        self.max_chars = params.get("maxChars", 8000)
        return {"messages": [{**m, "content": m["content"][:self.max_chars]} for m in self.messages]}

    async def finish(self, text=""):
        if text:
            self.queue.put_nowait({"stream": "assistant", "data": {"text": text, "delta": text}})
        self.queue.put_nowait({"stream": "lifecycle", "data": {"phase": "end"}})
        await pipe._thread_mirror(self.root, self.link, "reply", self.conn, self.queue)
        return self.write.await_args.args[2]

    async def test_child_stream_is_internal_to_avoid_a_second_chat_toast(self):
        import sys
        emitter = sys.modules["open_webui.socket.main"].get_event_emitter
        await self.finish()
        self.assertTrue(emitter.await_args.args[0].get("internal"))
        self.assertEqual(emitter.await_args.args[0]["chat_id"], self.link.chat)
        self.assertTrue(emitter.return_value.await_args.args[0]["data"]["done"])

    async def test_terminal_mirror_writes_finish_without_announce(self):
        from unittest.mock import AsyncMock, patch
        with patch.object(pipe, "_thread_finish", AsyncMock()) as finish:
            await self.finish()
            finish.assert_awaited_once_with(self.root, self.link, self.conn, "done")

    async def test_shutdown_waits_for_inflight_receipt_read(self):
        import asyncio
        import threading
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        closed = threading.Event()
        children = self.root.store.children

        def held_read(link):
            loop.call_soon_threadsafe(entered.set)
            try:
                if not release.wait(3):
                    raise TimeoutError("receipt read not released")
                return children(link)
            finally:
                closed.set()

        self.root.store.children = held_read
        task = asyncio.create_task(pipe._thread_mirror(self.root, self.link, "reply", self.conn, self.queue))
        await asyncio.wait_for(entered.wait(), 2)
        self.shutdown = True
        task.cancel()
        try:
            finished, _ = await asyncio.wait({task}, timeout=0.05)
        finally:
            release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(await asyncio.to_thread(closed.wait, 2))
        self.assertFalse(finished, "mirror exited before its receipt read closed")
        self.conn.abort.assert_not_awaited()
        self.write.assert_not_awaited()

    async def test_shutdown_is_not_stop(self):
        import asyncio
        self.shutdown = True
        task = asyncio.create_task(pipe._thread_mirror(self.root, self.link, "reply", self.conn, self.queue))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.conn.abort.assert_not_awaited()
        self.write.assert_not_awaited()

    async def test_long_child_survives_reload(self):
        import json
        text = "x" * 11984 + " Final sentence."
        self.messages[0]["content"] = text
        final = await self.finish(text)
        self.assertEqual(len(final["content"]), len(text))
        self.assertEqual(self.max_chars, pipe.RECOVERY_HISTORY_MAX_CHARS)
        self.assertTrue(json.loads(json.dumps(final))["content"].endswith("Final sentence."))

    async def test_cut_history_keeps_stream(self):
        self.messages[0].update(content="cut" * 10, __openclaw={"truncated": True})
        self.assertEqual((await self.finish("Full stream."))["content"], "Full stream.")

    async def test_describe_recovers(self):
        self.fail_describe = 1
        self.assertEqual((await self.finish())["content"], "Complete.")

    async def test_unread_history_is_not_empty(self):
        self.fail_history = 100
        result = await self.finish()
        self.assertIn("could not be read", result["content"])
        self.assertGreater(self.history_count, 1)
        self.assertLess(self.history_count, self.fail_history)

    async def test_switch_off_after_registration(self):
        self.instance.valves = SimpleNamespace(NATIVE_THREADS=False)
        await pipe._thread_create(self.conn, self.root, "root", "child", "Task", {"runId": "run"})
        self.insert.assert_not_awaited()

    async def test_short_history_keeps_stream(self):
        self.messages[0]["content"] = "Short"
        self.assertEqual((await self.finish("Full stream."))["content"], "Full stream.")

    async def test_retry_history(self):
        self.fail_history = 1
        self.assertEqual((await self.finish())["content"], "Complete.")

    async def test_verification_refusal_is_final(self):
        self.root.store.verify.side_effect = PermissionError()
        result = await self.finish()
        self.assertIn("unavailable", result["content"])
        self.root.store.verify.assert_awaited_once()
        self.assertEqual(self.history_count, 0)

    async def test_describe_exhaustion_is_not_end(self):
        self.fail_describe = 100
        await pipe._thread_mirror(self.root, self.link, "reply", self.conn, self.queue)
        self.assertGreater(self.describe_count, 1)
        self.assertLess(self.describe_count, self.fail_describe)
        self.assertFalse(self.write.await_args.args[2]["done"])

    def test_missing_last_run_needs_history_only_after_a_personal_send(self):
        for row in ({"status": "done"}, {"status": "failed", "lastRunId": None}):
            verdict = pipe._thread_decide(row, chat=self.link.chat, session=self.link.key, spawn="run")
            self.assertNotEqual(verdict.need, pipe._THREAD_NEED_OWNER)
            verdict = pipe._thread_decide(row, chat=self.link.chat, session=self.link.key, people={"question": None})
            self.assertEqual(verdict.need, pipe._THREAD_NEED_OWNER)

    async def test_interrupted_stop_notices_never_settle_the_receipt(self):
        import asyncio
        from unittest.mock import patch
        store = self.root.store
        store.reserve(self.link, anchor="a", reply="reply", label="Task")
        store.task_state(self.link, pipe._THREAD_INTERIM)
        saved = asyncio.get_running_loop().create_future()
        saved.set_result(True)
        with patch.object(pipe, "_thread_enqueue", return_value=saved) as enqueue:
            for notice in (pipe._THREAD_STOPPING, pipe._THREAD_UNCONFIRMED):
                await pipe._thread_finish(self.root, self.link, self.conn, notice)
                self.assertEqual(enqueue.call_args.args[3], notice)
                self.assertIsNone(store.outcome(self.link))
                self.assertTrue(store.outstanding())

    async def test_stop_during_interruption_agrees_in_both_chats(self):
        from unittest.mock import AsyncMock, patch
        self.root.store.reserve(self.link, anchor="a", reply="reply", label="Task")
        self.queue.interim = True
        self.status = "interrupted"
        self.conn.abort.return_value = {"aborted": False}
        with patch.object(pipe, "_thread_finish", AsyncMock()) as finish, patch.object(pipe, "_thread_retry"):
            final = await self.cancel_mirror()
            self.assertEqual(finish.await_args.args[-1], pipe._THREAD_UNCONFIRMED)
            self.assertEqual(final["content"], pipe.ui_text(finish.await_args.args[-1], "en"))

    async def cancel_mirror(self, *, reading=False):
        import asyncio
        started = asyncio.Event()
        original = self.conn.session_history
        async def history(*args, **kwargs):
            if not started.is_set():
                started.set()
                await asyncio.Future()
            return await original(*args, **kwargs)
        if reading:
            self.conn.session_history = history
            self.queue.put_nowait({"stream": "lifecycle", "data": {"phase": "end"}})
        else:
            async def waiting():
                started.set()
                await asyncio.Future()
            self.queue.get = waiting
        task = asyncio.create_task(pipe._thread_mirror(self.root, self.link, "reply", self.conn, self.queue))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        return self.write.await_args.args[2]

    async def test_finish_transaction_replay_and_ownership_change(self):
        import contextlib
        import sys
        from unittest.mock import AsyncMock, patch

        chat = SimpleNamespace(id="chat", user_id="u", current_message_id="anchor")
        history = dict(currentId="anchor", messages={"anchor": dict(id="anchor", role="assistant", childrenIds=[])})
        @contextlib.asynccontextmanager
        async def transaction(cid):
            self.assertEqual(cid, "chat")
            yield object(), chat

        chats = sys.modules["open_webui.models.chats"].Chats
        chats._chat_transaction = transaction
        chats._without_history = True
        messages = SimpleNamespace(get_messages_map_by_chat_id=AsyncMock(return_value=history["messages"]),
                                   upsert_message=AsyncMock())
        with patch.dict(sys.modules, {"open_webui.models.chat_messages": SimpleNamespace(ChatMessages=messages)}), \
             patch.object(sys.modules["open_webui.socket.main"].sio, "emit", AsyncMock()) as show:
            self.root.store.reserve(self.link, anchor="anchor", reply="reply", label="Rail")
            chat.user_id = "different"
            await pipe._thread_finish(self.root, self.link, self.conn, "done")
            messages.upsert_message.assert_not_called()
            chat.user_id = "u"
            for _ in range(2):
                self.assertTrue(await pipe._thread_finish(self.root, self.link, self.conn, "killed"))
            self.assertEqual(messages.upsert_message.await_count, 2)
            show.assert_awaited_once()
            self.assertEqual(show.await_args.args[1]["data"]["type"], "chat:reload")
            self.assertEqual(show.await_args.kwargs["room"], "user:u")
            self.assertIn("stopped", history["messages"][chat.current_message_id]["content"])

    async def test_stop_raced_completion(self):
        self.conn.abort.return_value = {"aborted": False}
        final = await self.cancel_mirror()
        self.assertEqual(final["content"], "Complete.")
        self.assertTrue(final["done"])

    async def test_stop_during_history_reads_result_again(self):
        self.conn.abort.return_value = {"aborted": False}
        final = await self.cancel_mirror(reading=True)
        self.assertEqual(final["content"], "Complete.")

    async def test_stop_transport_failure_after_completion(self):
        self.conn.abort.side_effect = pipe.GatewayError("offline")
        self.assertEqual((await self.cancel_mirror())["content"], "Complete.")

    async def test_stop_unknown_is_not_completion(self):
        self.active = None
        self.conn.abort.return_value = None
        final = await self.cancel_mirror()
        self.assertIn("may still be running", final["content"])
        self.assertFalse(final["done"])

    async def test_stop_refused_while_active(self):
        self.active = True
        self.conn.abort.return_value = {"aborted": False}
        final = await self.cancel_mirror()
        self.assertIn("could not be stopped", final["content"])
        self.assertFalse(final["done"])

    async def test_yield_gap_waits_for_wake(self):
        self.active = True
        self.messages[0]["content"] = "Waiting."
        self.queue.put_nowait({"stream": "lifecycle", "data": {"phase": "end"}})
        async def wake():
            self.assertEqual(self.history_count, 0)
            self.active = False
            self.messages[0]["content"] = "After wake."
            return {"stream": "lifecycle", "data": {"phase": "end"}}
        original = self.queue.get
        async def next_event():
            return await original() if not self.queue.empty() else await wake()
        self.queue.get = next_event
        await pipe._thread_mirror(self.root, self.link, "reply", self.conn, self.queue)
        self.assertEqual(self.write.await_args.args[2]["content"], "After wake.")

    async def test_refused_stop_reattaches_and_can_stop_again(self):
        import asyncio
        import sys
        tasks = []
        async def register(redis, coroutine, id=None, run_id=None):
            self.assertEqual(id, self.link.chat)
            self.assertTrue(run_id)
            tasks.append(asyncio.create_task(coroutine))
        sys.modules["open_webui.runs"].create_run = register
        object.__setattr__(self.root, "app", SimpleNamespace(state=SimpleNamespace(redis=None)))
        self.active = True
        self.conn.abort.return_value = {"aborted": False}
        await self.cancel_mirror()
        self.assertEqual(len(tasks), 1)
        await asyncio.sleep(0)
        async def stop(key, run, **kwargs):
            self.active = False
            self.status = "killed"
            return {"aborted": True, "runIds": [run]}
        self.conn.abort.side_effect = stop
        tasks[0].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await tasks[0]
        self.assertEqual(self.conn.abort.await_args.args, ("child", "announce:requester-settle:wake"))
        self.assertIn("stopped", self.write.await_args.args[2]["content"])

    async def test_idle_list_but_last_tool_yielded(self):
        self.messages = [{"role": "toolResult", "toolName": "sessions_yield",
                          "content": '{"status":"yielded"}'}]
        self.queue.put_nowait({"stream": "lifecycle", "data": {"phase": "end"}})
        original = self.queue.get
        async def next_event():
            if not self.queue.empty():
                return await original()
            self.messages = [{"role": "assistant", "content": "Woke up."}]
            return {"stream": "lifecycle", "data": {"phase": "end"}}
        self.queue.get = next_event
        await pipe._thread_mirror(self.root, self.link, "reply", self.conn, self.queue)
        self.assertEqual(self.write.await_args.args[2]["content"], "Woke up.")

    async def test_wait_for_every_direct_child(self):
        import asyncio
        first = replace(self.link, parent="child", key="one", chat="c1", run="first")
        last = replace(self.link, parent="child", key="two", chat="c2", run="last")
        for edge in (first, last):
            self.root.store.reserve(edge)
        self.conn._thread_queues[("two", "last")] = asyncio.Queue()
        self.messages[0]["content"] = "Too soon"
        async def next_event():
            if self.describe_count:
                self.conn._thread_queues.clear()
                self.messages[0]["content"] = "All finished"
            return {"stream": "lifecycle", "data": {"phase": "end"}}
        self.queue.get = next_event
        await pipe._thread_mirror(self.root, self.link, "reply", self.conn, self.queue)
        self.assertEqual(self.write.await_args.args[2]["content"], "All finished")

    async def test_no_receipt_yield_expiry_never_claims_done(self):
        from unittest.mock import patch
        self.messages = [{"role": "toolResult", "toolName": "sessions_yield", "content": '{"status":"yielded"}'}]
        async def end():
            if self.history_count > 2:
                raise RuntimeError("unbounded wait")
            return {"stream": "lifecycle", "data": {"phase": "end"}}
        self.queue.get = end
        with patch.object(pipe, "_thread_clock", side_effect=[0, 10]):
            await pipe._thread_mirror(self.root, self.link, "reply", self.conn, self.queue)
        final = self.write.await_args.args[2]
        self.assertFalse(final["done"])
        self.assertIn("result unknown", final["content"])
        self.assertEqual(self.history_count, 2)

    async def test_waiting_stop_explains_both_steps(self):
        self.messages = [{"role": "toolResult", "toolName": "sessions_yield", "content": '{"status":"yielded"}'}]
        self.conn.abort.return_value = {"aborted": False}
        final = await self.cancel_mirror()
        self.assertIn("Stop not confirmed", final["content"])
        self.assertIn("Stop the other task first", final["content"])
        self.assertFalse(final["done"])

    async def test_old_receipt_cannot_confirm_wake_stop(self):
        self.active = True
        self.queue.wake_run = "announce:requester-settle:one"
        self.conn.abort.return_value = {"aborted": True, "runIds": ["run"]}
        final = await self.cancel_mirror()
        self.assertEqual(self.conn.abort.await_args.args, ("child", self.queue.wake_run))
        self.assertFalse(final["done"])

    async def test_review_helper_can_report_behind_only_its_parent_mirror(self):
        from unittest.mock import AsyncMock, patch
        self.queue.mirror_chat = "rail"
        self.queue.mirror_id = "mirror"
        self.conn._thread_queues[("child","run")] = self.queue
        with patch.object(pipe, "_owui_redis", return_value=None), patch.object(
            pipe, "_owui_run_ids_by_chat", AsyncMock(side_effect=[["mirror"], ["mirror","person"]])
        ):
            self.assertFalse(await pipe._thread_busy(self.conn, "rail"))
            self.assertTrue(await pipe._thread_busy(self.conn, "rail"))

    async def test_review_sweep_does_not_fan_out(self):
        import asyncio
        from unittest.mock import patch
        queues = {(str(i), "r"): asyncio.Queue() for i in range(60)}
        self.conn._thread_queues = queues
        with patch.object(pipe, "_thread_schedule") as schedule:
            pipe._thread_sweep(self.conn)
            self.conn._thread_timer.cancel()
            schedule.assert_called_once()
            self.assertTrue(all(q.empty() for q in queues.values()))

    async def test_spawn_history_stops_at_person_not_wake(self):
        def user(run, kind="external_user"):
            return dict(role="user", content="question", idempotencyKey=run+":user", provenance={"kind":kind})
        def answer(text):
            return dict(role="assistant", content=text)
        spawn = user("run", "inter_session")
        person = user("msg-a-question-1")
        later = dict(role="user", content="question", __openclaw={"idempotencyKey":"msg-a-second-2:user"})
        wake = user("announce:requester-settle:child", "inter_session")
        build = user("exec-event:command", "internal")
        long = "long result " * 1000
        for case, messages, expected in [
            ("during", [spawn,answer("First."),person,answer("Second.")], ["First."]),
            ("after wake", [spawn,answer("First."),wake,answer("Woke."),person,answer("Second.")], ["First.","Woke."]),
            ("twice", [spawn,answer("First."),person,later,answer("Second."),answer("Third.")], ["First."]),
            ("long", [spawn,answer(long),build,answer("Woke.")], [long,"Woke."]),
        ]:
            with self.subTest(case=case):
                self.messages = messages
                result = await self.finish()
                for part in expected:
                    self.assertEqual(result["content"].count(part), 1)
                self.assertNotIn("Second.",result["content"])
                self.assertNotIn("Third.",result["content"])

    async def test_delayed_spawn_answer_and_late_person_answer_follow_stored_ids(self):
        self.messages = [
            dict(role="user", content="prompt", idempotencyKey="run:user"),
            dict(role="user", content="prompt", idempotencyKey="msg-a-first:user"),
            dict(role="assistant", idempotencyKey="cli-assistant:run", content="Task answer."),
            dict(role="user", content="prompt", idempotencyKey="announce:requester-settle:child:user"),
            dict(role="assistant", idempotencyKey="msg-a-first", content="Person answer."),
            dict(role="assistant", content="Wake answer."),
        ]
        result = await self.finish()
        self.assertIn("Task answer.", result["content"])
        self.assertIn("Wake answer.", result["content"])
        self.assertNotIn("Person answer.", result["content"])

    async def test_restore_committed_spawn_after_later_person_question(self):
        import sys
        from unittest.mock import AsyncMock, patch
        self.root.store.reserve(self.link, anchor="a", reply="reply", label="Task", spawn="run")
        self.root.store.record(self.link, "done")
        chats = sys.modules["open_webui.models.chats"].Chats
        rows = {"reply": dict(model="m", done=False, childrenIds=["question"]),
                "question": dict(role="user", content="Question")}
        chats.get_message_by_id_and_message_id = AsyncMock(side_effect=lambda _, mid: rows[mid])
        self.messages = [dict(role="assistant", content="Task answer."),
                         dict(role="user", idempotencyKey="msg-a-first:user", content="Question"),
                         dict(role="assistant", content="Person answer.")]
        with patch.object(pipe._ThreadStore, "verify", AsyncMock(return_value="child")), \
             patch.object(pipe, "_thread_finish", AsyncMock(return_value=True)):
            await pipe._thread_recover(self.instance, self.conn)
        self.write.assert_awaited_once()
        self.assertEqual(self.write.await_args.args[:2], ("a", "reply"))
        self.assertEqual(self.write.await_args.args[2]["content"], "Task answer.")

    async def test_gateway_wait_reasons_outlive_any_deadline(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        for flag in [{"subagentRunState":"paused"}, *[{"yieldWaitReasons":[r]} for r in
                     ("children","background-command","message")]]:
            with self.subTest(flag=flag):
                self.queue = asyncio.Queue()
                self.messages = [dict(role="toolResult", toolName="sessions_yield",content='{"status":"yielded"}')]
                calls = []
                async def read(method, params, timeout):
                    result = await self.rpc(method, params, timeout)
                    if method == "sessions.list" and len(calls) <= 3:
                        result["sessions"][0].update(flag)
                    return result
                async def tick():
                    calls.append(1)
                    if len(calls)==4:
                        self.messages = [dict(role="assistant", content="Build completed")]
                    return pipe._THREAD_TICK
                self.conn.send_request = read
                self.queue.get = tick
                with patch.object(pipe, "_THREAD_WAKE_GRACE", 0), patch.object(pipe, "_thread_finish", AsyncMock()) as post:
                    result = await self.finish()
                    self.assertEqual(result["content"], "Build completed")
                    self.assertEqual(len(calls), 4)
                    self.assertEqual(post.await_args.args[-1], "done")

    async def test_busy_and_posted_lost_reopen_on_reconnect(self):
        from unittest.mock import AsyncMock, patch
        store = self.root.store
        store.reserve(self.link, anchor="a", reply="reply", label="Rail")
        self.conn.send_request = AsyncMock(return_value={"sessions":[dict(key="child",status="done",
                                          spawnedBy="root",lastRunId="exec-wake",endedAt=123)]})
        for delivered in (False, True):
            store.record(self.link, "lost")
            if delivered:
                store.delivered(self.link)
            with patch.object(pipe, "_thread_recover", AsyncMock()) as recover:
                await pipe._thread_compare(self.conn)
                recover.assert_awaited_once()
                self.assertIsNone(store.outcome(self.link))
                self.assertEqual(len(store.outstanding()), 1)

    async def test_gateway_outage_resets_absence_evidence(self):
        from unittest.mock import patch
        with patch.object(pipe, "_thread_clock", return_value=1):
            self.assertFalse(pipe._thread_absence(self.queue, True))
        with patch.object(pipe, "_thread_clock", return_value=95):
            self.assertFalse(pipe._thread_absence(self.queue, False))
            self.assertFalse(pipe._thread_absence(self.queue, True))
        with patch.object(pipe, "_thread_clock", return_value=105):
            self.assertTrue(pipe._thread_absence(self.queue, True))

    async def test_review_lost_wake_posts_unknown(self):
        from unittest.mock import patch, AsyncMock
        self.messages = [dict(role="toolResult", toolName="sessions_yield", content='{"status":"yielded"}')]
        self.queue.put_nowait(pipe._THREAD_TICK)
        self.queue.put_nowait(pipe._THREAD_TICK)
        with patch.object(pipe, "_thread_clock", side_effect=[1, 8, 11]), patch.object(pipe, "_thread_finish", AsyncMock()) as post:
            await self.finish()
            self.assertEqual(self.history_count, 3)
            post.assert_awaited_once_with(self.root, self.link, self.conn, "lost")

    async def test_review_passive_line_is_not_a_user_turn_on_restart(self):
        import sys
        from unittest.mock import AsyncMock, patch
        self.root.store.reserve(self.link, anchor="a", reply="reply", label="Task")
        chats = sys.modules["open_webui.models.chats"].Chats
        records = {"reply": dict(model="m", childrenIds=["line"], done=False),
                   "line": dict(role="assistant", meta={"openclaw_finish":["A"]}, childrenIds=[])}
        chats.get_message_by_id_and_message_id = AsyncMock(side_effect=lambda _, mid: records[mid])
        async def install(redis, coro, **kwargs):
            coro.close()
        with patch.object(pipe._ThreadStore, "verify", AsyncMock(return_value="child")), \
             patch.object(pipe, "_thread_finish", AsyncMock()) as post, \
             patch.object(sys.modules["open_webui.runs"], "create_run", AsyncMock(side_effect=install)) as run:
            await pipe._thread_recover(self.instance, self.conn)
            post.assert_not_awaited()
            run.assert_awaited_once()
            self.assertEqual(len(self.root.store.outstanding()), 1)

    async def test_review_off_never_opens_store(self):
        from unittest.mock import patch, AsyncMock
        instance = pipe.Pipe()
        instance.valves.NATIVE_THREADS = False
        with patch.object(pipe, "_ThreadStore", side_effect=PermissionError()), \
             patch.object(pipe, "_discover_models_with_source", AsyncMock(side_effect=StopAsyncIteration)), \
             patch.object(pipe, "_ensure_composer_watcher"), patch.object(pipe, "_ensure_orphan_reconcile"), \
             patch.object(pipe, "_ensure_pending_delivery"), patch.object(pipe, "_ensure_channel_watcher"), \
             patch.object(pipe, "_ensure_slash_prompts"), patch.object(pipe, "_ensure_no_owui_hold"):
            with self.assertRaises(StopAsyncIteration):
                await instance.pipes()

    async def test_review_newly_enabled_account_skips_old_tasks(self):
        from unittest.mock import AsyncMock, patch
        store = self.root.store
        store.activation({"other"}, 100)
        self.instance.valves.NATIVE_THREAD_USERS = "other,u"
        self.conn.parse_owui_session_key = lambda k: ("u","chat")
        rows = [dict(key="agent:main:subagent:"+str(t), createdAt=t, spawnedBy="root") for t in (120, 220)]
        self.conn.send_request = AsyncMock(return_value={"sessions":rows})
        with patch.object(pipe.time, "time", return_value=.2), patch.object(pipe, "_thread_create", AsyncMock()) as create:
            await pipe._thread_compare(self.conn)
            create.assert_awaited_once()
            self.assertEqual(create.await_args.args[3], "agent:main:subagent:220")

    async def test_review_multi_model_first_column_not_registered(self):
        import sys
        chats = sys.modules["open_webui.models.chats"].Chats
        chats.get_chat_metadata_by_id.return_value.chat = {"models":["one","two"]}
        self.conn._thread_parents.clear()
        turn = SimpleNamespace(pipe=self.instance, column=0, __request__=SimpleNamespace(app=object()),
                               owui_origin_chat_id="chat", owui_origin_user_id="u", __user__={"id":"u"},
                               __metadata__={"message_id":"m"}, body={"model":"one"}, session_key="root",
                               conn=self.conn, lang="en")
        await pipe._thread_register(turn)
        self.assertFalse(self.conn._thread_parents)

    async def test_review_foreign_agent_owned_child(self):
        from unittest.mock import AsyncMock, patch
        self.conn.parse_owui_session_key = lambda key: ("u","chat") if key == "root" else None
        self.conn.send_request = AsyncMock(return_value={"sessions":[dict(key="agent:other:subagent:task",
            createdAt=9999999999999, spawnedBy="root", status="done")]})
        with patch.object(pipe, "_thread_create", AsyncMock()) as create:
            await pipe._thread_compare(self.conn)
            create.assert_awaited_once()

    async def test_review_compare_event_during_reserve(self):
        import asyncio
        from unittest.mock import patch
        entered, release = asyncio.Event(), asyncio.Event()
        async def owner(*args):
            entered.set()
            await release.wait()
            return True
        import sys
        chats = sys.modules["open_webui.models.chats"].Chats
        with patch.object(chats, "is_chat_owner", owner), patch.object(pipe, "_thread_retry"):
            args = (self.conn, self.root, "root", "child", "Task")
            task = asyncio.create_task(pipe._thread_create(*args, {"createdAt":123,"label":"Task"}))
            await asyncio.wait_for(entered.wait(), 2)
            await pipe._thread_create(*args, {"createdAt":123,"runId":"real"})
            release.set()
            await task
        self.assertEqual(self.root.store.spawn_id(self.root.store.by_key("child")), "real")

    def test_review_unrelated_session_does_not_scan(self):
        from unittest.mock import patch
        with patch.object(pipe, "_thread_schedule") as schedule:
            pipe._thread_changed(self.conn, "elsewhere")
            schedule.assert_not_called()

    async def test_restart_resumes_only_pending_receipts_once(self):
        import sys
        from unittest.mock import AsyncMock, patch
        store = self.root.store
        store.reserve(self.link, anchor="anchor", reply="reply", label="Rail", lang="he")
        chats = sys.modules["open_webui.models.chats"].Chats
        chats.get_message_by_id_and_message_id = AsyncMock(return_value={"model": "test", "done": False})
        async def register(redis, coroutine, **kwargs):
            coroutine.close()
        run = AsyncMock(side_effect=register)
        with patch.object(pipe._ThreadStore, "verify", AsyncMock(return_value="child")), \
             patch.object(pipe, "_owui_run_ids_by_chat", AsyncMock(return_value=[])), \
             patch.object(sys.modules["open_webui.runs"], "create_run", run):
            for _ in range(2):
                await pipe._thread_recover(self.instance, self.conn)
            run.assert_awaited_once()
            self.assertEqual(run.await_args.kwargs["id"], self.link.chat)
            self.assertEqual(self.conn._thread_parents["child"].lang, "he")
            self.conn._thread_queues.clear()
            store.delivered(self.link)
            await pipe._thread_recover(self.instance, self.conn)
            run.assert_awaited_once()

    async def test_restart_checks_ownership_before_reading_reply(self):
        import sys
        from unittest.mock import AsyncMock, patch
        self.root.store.reserve(self.link, anchor="anchor", reply="reply", label="Rail")
        chats = sys.modules["open_webui.models.chats"].Chats
        chats.get_message_by_id_and_message_id = AsyncMock()
        with patch.object(pipe._ThreadStore, "verify", AsyncMock(side_effect=PermissionError())) as verify:
            await pipe._thread_recover(self.instance, self.conn)
            verify.assert_awaited_once()
            chats.get_message_by_id_and_message_id.assert_not_called()
            self.conn.ensure_message_subscription.assert_not_called()

    async def test_delayed_writer_repeat_cannot_undo_a_finish_splice(self):
        from unittest.mock import AsyncMock, patch
        writer = SimpleNamespace(chat_id="chat", user_id="u", message_id="wake", newer_run=False,
                                 conn=SimpleNamespace(_turn_writers={}, _valves=lambda: self.instance.valves), _map_pages=lambda _: [],
                                 _emitter=AsyncMock(return_value=AsyncMock()),
                                 _claim={"messages": {"wake": {"id": "wake", "parentId": "old",
                                                               "childrenIds": []}}})
        with patch.object(pipe, "FINAL_RESEND_DELAY_S", 0), \
             patch.object(pipe, "_owui_chat_has_task", AsyncMock(return_value=False)), \
             patch.object(pipe, "_introduce_turn_message", AsyncMock()) as show:
            for enabled, users in [(False, ""), (True, "other")]:
                self.instance.valves.NATIVE_THREADS = enabled
                self.instance.valves.NATIVE_THREAD_USERS = users
                await pipe._TurnWriter._resend_final(writer, "answer", [], [])
                self.assertEqual(show.await_args.args[2]["wake"]["parentId"], "old")
            self.instance.valves.NATIVE_THREAD_USERS = "u"
            await pipe._TurnWriter._resend_final(writer, "answer", [], [])
        patch_row = show.await_args.args[2]["wake"]
        self.assertEqual(patch_row["content"], "answer")
        self.assertNotIn("parentId", patch_row)
        self.assertNotIn("childrenIds", patch_row)

    def test_stopping_is_visible_with_tools_and_not_restored_as_agent_text(self):
        renderer = pipe._TurnRenderer("en")
        tool = {"type": "function_call", "id": "task"}
        renderer.output.append(tool)
        row = pipe._thread_output(renderer, False, "thread_stopping", "en")
        self.assertEqual(len(row["output"]), 2)
        self.assertEqual(row["output"][-1]["content"][0]["text"], "Stopping…")
        self.assertEqual(renderer.output, [tool])
        self.assertEqual(pipe._thread_saved_output(row), [tool])
        self.assertEqual(pipe._thread_saved_output({"output": row["output"]}), row["output"])

    def test_recovery_omits_only_the_pipe_disconnect_notice(self):
        renderer = pipe._TurnRenderer("en")
        renderer.text = "Partial answer."
        row = pipe._thread_output(renderer, False, "thread_disconnected", "en")
        self.assertIn("may still be running", row["content"])
        self.assertEqual(pipe._thread_saved_text(row), renderer.text)
        self.assertEqual(pipe._thread_saved_text({"content": row["content"]}), row["content"])

    def test_first_delivery_upgrades_existing_preview_receipts(self):
        import sqlite3
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = pipe._ThreadStore(tmp.name)
        with sqlite3.connect(store.path) as db:
            db.execute("""CREATE TABLE anchors(chat TEXT PRIMARY KEY, anchor TEXT NOT NULL,
                        reply TEXT NOT NULL, label TEXT NOT NULL)""")
            db.execute("INSERT INTO anchors VALUES(?,?,?,?)", (self.link.chat, "anchor", "reply", "Rail"))
        self.assertTrue(store.reserve(self.link))
        store.delivered(self.link)
        self.assertEqual(store.outstanding(), [])
        self.assertEqual(store.destination(self.link), ("chat", "anchor", "Rail"))

    def test_restart_keeps_the_nested_destination(self):
        store = self.root.store
        store.reserve(self.link, anchor="anchor", reply="reply", label="Rail")
        nested = replace(self.link, chat="b", key="nested", parent="child", run="second")
        store.reserve(nested, anchor="reply", reply="next", label="Fares")
        store.delivered(self.link)
        reopened = pipe._ThreadStore(store.directory)
        self.assertEqual(reopened.outstanding(), [(nested, "reply", "next", "en")])
        self.assertEqual(reopened.destination(nested), ("a", "reply", "Fares"))

    async def test_late_stop_posts_actual_finish(self):
        from unittest.mock import AsyncMock, patch
        with patch.object(pipe, "_thread_finish", AsyncMock()) as finish:
            final = await self.cancel_mirror(reading=True)
            self.assertEqual(final["content"], "Complete.")
            finish.assert_awaited_once_with(self.root, self.link, self.conn, "done")

    async def test_matching_receipt_still_active_is_not_a_finish(self):
        from unittest.mock import AsyncMock, patch
        self.active = True
        self.conn.abort.return_value = {"aborted": True, "runIds": ["announce:requester-settle:wake"]}
        with patch.object(pipe, "_thread_finish", AsyncMock()) as finish:
            final = await self.cancel_mirror()
            self.assertFalse(final["done"])
            self.assertIn("may still be running", final["content"])
            finish.assert_not_called()

    async def test_stale_abort_receipt_cannot_claim_a_terminal_wake(self):
        from unittest.mock import AsyncMock, patch
        self.active = True
        async def stop(key, run, **kwargs):
            self.active = False
            self.status = "killed"
            return {"aborted": True, "runIds": [self.link.run]}
        self.conn.abort.side_effect = stop
        with patch.object(pipe, "_thread_finish", AsyncMock()) as finish:
            final = await self.cancel_mirror()
            self.assertFalse(final["done"])
            self.assertIn("may still be running", final["content"])
            finish.assert_not_called()

    async def test_delays_are_independent_per_chat(self):
        import asyncio
        self.instance._thread_delays = {"other": 30}
        pipe._thread_retry(self.instance, self.conn, "other")
        pipe._thread_retry(self.instance, self.conn, "chat")
        self.assertEqual(set(self.instance._thread_retries), {"other", "chat"})
        for t in self.instance._thread_retries.values():
            t.cancel()
        await asyncio.gather(*self.instance._thread_retries.values(), return_exceptions=True)

    async def test_compare_and_event_share_one_birth(self):
        for n, first in enumerate((None, "original")):
            key = f"child{n}"
            store = self.root.store
            link = replace(self.link, key=key, chat=f"chat{n}", run=pipe._thread_birth(key, 101))
            self.assertTrue(store.reserve(link, anchor="a", reply="b", label="Task", spawn=first))
            for run in ("announce:other", "original", "later"):
                store.bind_spawn(link, run)
            self.assertEqual(store.spawn_id(link), "original")
            self.assertEqual(store.by_key(key), link)
            self.assertFalse(store.reserve(replace(link, chat="other")))
            self.assertEqual(store.destination(link), ("chat", "a", "Task"))

    async def test_adopted_stop_uses_only_exact_parent_result(self):
        from unittest.mock import AsyncMock
        import json
        link = replace(self.link, run=pipe._thread_birth("child", 21))
        self.root.store.reserve(link, anchor="a", reply="r", label="Task")
        def result(key, run):
            return dict(role="toolResult", toolName="sessions_spawn", content=json.dumps(
                dict(status="accepted", childSessionKey=key, runId=run)))
        self.conn.session_history = AsyncMock(return_value={"messages":[result("other", "bad"), result("child","right")]})
        self.assertEqual(await pipe._thread_stop_id(self.root, link, self.conn), "right")
        self.conn.session_history.assert_awaited_once_with("root", limit=pipe._THREAD_HISTORY)
        self.assertEqual(self.root.store.spawn_id(link), "right")

    async def test_adopted_stop_no_result_never_guesses(self):
        from unittest.mock import AsyncMock
        link = replace(self.link, run=pipe._thread_birth("child", 21))
        self.root.store.reserve(link, anchor="a", reply="r", label="Task")
        for response in (TimeoutError(), {"messages": []}):
            self.conn.session_history = AsyncMock(side_effect=[response])
            self.assertIsNone(await pipe._thread_stop_id(self.root, link, self.conn))
            self.conn.abort.assert_not_awaited()

    async def test_adopted_terminal_has_no_history_or_later_turn_text(self):
        from unittest.mock import AsyncMock, patch
        self.link = replace(self.link, run=pipe._thread_birth("child", 21))
        self.root.store.reserve(self.link, anchor="a", reply="r", label="Task")
        self.conn.session_history = AsyncMock(return_value={"messages": [{"role":"assistant","content":"Later answer"}]})
        self.queue.listed = {"status": "done", "createdAt": 21, "lastRunId": "announce:other"}
        with patch.object(pipe, "_thread_finish", AsyncMock()) as finish:
            final = await self.finish()
            self.assertNotIn("Later answer", final["content"])
            self.conn.session_history.assert_not_called()
            finish.assert_awaited_once_with(self.root, self.link, self.conn, "done")

    async def test_shared_compare_adopts_only_new_children_without_history(self):
        from unittest.mock import AsyncMock, patch
        parent = pipe._owui_session_key("main", "u", "chat")
        self.conn.parse_owui_session_key = lambda key: ("u", "chat") if key == parent else None
        self.conn._thread_parents[parent] = replace(self.root, key=parent)
        cutoff = self.root.store.activation({"u"}, 100)["u"]
        rows = [dict(key="agent:main:subagent:" + k, createdAt=t, spawnedBy=parent,
                     status="done", lastRunId="announce:wrong") for k,t in (("old", cutoff - 1), ("new", cutoff + 1))]
        self.conn.send_request = AsyncMock(return_value={"sessions": rows})
        self.conn.session_history = AsyncMock()
        with patch.object(pipe, "_thread_create", AsyncMock()) as create:
            await pipe._thread_compare(self.conn)
            create.assert_awaited_once()
            self.assertEqual(create.await_args.args[3], "agent:main:subagent:new")
            self.assertIsNone(create.await_args.args[-1].get("runId"))
        self.conn.send_request.assert_awaited_once()
        self.conn.session_history.assert_not_awaited()

    def test_reconcile_cutoff_persists_and_never_backfills_disabled_period(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = pipe._ThreadStore(tmp.name)
        self.assertEqual(store.activation({"u"}, 100), {"u": 100})
        fresh = pipe._ThreadStore(store.directory)
        self.assertEqual(fresh.activation({"u", "v"}, 150), {"u": 100, "v": 150})
        self.assertEqual(fresh.activation(set(), 200), {})
        self.assertEqual(store.activation({"u"}, 300), {"u": 300})

    async def test_fast_grandchild_waits_for_parent_insert(self):
        import asyncio
        from unittest.mock import patch
        entered, release = asyncio.Event(), asyncio.Event()
        created = []
        async def create(conn, root, parent, key, task, receipt):
            if parent == "root":
                entered.set()
                await release.wait()
            created.append(key)
            conn._thread_parents[key] = root
        self.conn.parse_owui_session_key = lambda key: None
        with patch.object(pipe, "_thread_create", create):
            pipe._thread_event(self.conn, {}, ("root", "rail", "Rail", {"runId":"one"}))
            await entered.wait()
            pipe._thread_event(self.conn, {}, ("rail", "fares", "Fares", {"runId":"two"}))
            await asyncio.sleep(0)
            self.assertFalse(created)
            release.set()
            for _ in range(10):
                await asyncio.sleep(0)
        self.assertEqual(created, ["rail", "fares"])

    async def test_creation_failure_preserves_unlinked_delivery(self):
        from unittest.mock import patch
        self.insert.side_effect = RuntimeError("database is locked")
        with patch.object(pipe, "_thread_retry") as retry:
            await pipe._thread_create(self.conn, self.root, "root", "child", "Task", {"runId":"run"})
            retry.assert_called_once()
        link = self.root.store.by_key("child")
        self.assertFalse(self.root.store.created(link))
        self.assertEqual(len(self.root.store.outstanding()), 1)

    async def silent_setup(self):
        from unittest.mock import AsyncMock
        self.link = replace(self.link, chat="oc-thread-a")
        self.root.store.reserve(self.link, anchor="a", reply="r", label="Task")
        self.root.store.stop_intent(self.link, "start")
        self.conn.connection_epoch = 2
        self.conn.abort = pipe._GatewayConnection.abort.__get__(self.conn)
        self.queue.recovering_stop = self.queue.durable_stop = self.queue.stopping = True
        self.conn.send_request = AsyncMock(return_value={"sessions":[{"key":"child","hasActiveRun":True}]})
        self.conn.session_history = AsyncMock(return_value={"hasActiveRun":True})

    async def silent_abort(self):
        return await pipe._thread_recover_silent(self.root,self.link,self.conn,self.queue)

    async def test_mirror_recovers_silent_wake_then_reads_back_kill(self):
        from unittest.mock import AsyncMock, patch
        await self.silent_setup()
        self.conn.send_request = self.rpc
        async def active(*args, snapshot, **kwargs):
            snapshot["hasActiveRun"] = self.describe_count == 1
            return snapshot["hasActiveRun"]
        async def recover(*args):
            self.status = "killed"
            pipe._thread_signal(self.queue)
            return True
        with patch.object(pipe, "_session_list_active", active), \
             patch.object(pipe, "_thread_recover_silent", AsyncMock(side_effect=recover)) as abort, \
             patch.object(pipe, "_thread_finish", AsyncMock(return_value=True)) as finish:
            await self.finish()
            abort.assert_awaited_once()
            self.assertEqual(finish.await_args.args[-1], "killed")

    async def test_silent_restart_abort_once_per_connection(self):
        from unittest.mock import AsyncMock, patch
        await self.silent_setup()
        with patch.object(pipe,"_run_request",AsyncMock(return_value={"aborted":True})) as abort:
            await self.silent_abort()
            await self.silent_abort()
            abort.assert_awaited_once()
            self.assertEqual(abort.await_args.args, (self.conn,pipe.RUN_ABORT,{"sessionKey":"child"}))
            self.assertFalse(abort.await_args.kwargs["owner"])
            self.conn.connection_epoch += 1
            await self.silent_abort()
            self.assertEqual(abort.await_count,2)

    async def test_silent_end_before_abort_and_no_recovery(self):
        from unittest.mock import AsyncMock, patch
        await self.silent_setup()
        with patch.object(pipe,"_run_request",AsyncMock()) as abort:
            self.queue.recovering_stop = False
            await self.silent_abort()
            self.queue.recovering_stop = True
            self.conn.send_request.return_value["sessions"][0]["hasActiveRun"] = False
            await self.silent_abort()
            abort.assert_not_called()

    async def test_silent_visible_id_forbids_session_abort(self):
        from unittest.mock import AsyncMock, patch
        await self.silent_setup()
        self.conn.session_history.return_value["activeRunIds"] = ["person"]
        with patch.object(pipe,"_run_request",AsyncMock()) as abort:
            await self.silent_abort()
            abort.assert_not_called()

    async def test_silent_recovery_and_send_both_orders(self):
        import asyncio
        from unittest.mock import patch
        await self.silent_setup()
        entered,release = asyncio.Event(),asyncio.Event()
        order = []
        async def abort(*args,**kwargs):
            entered.set()
            await release.wait()
            order.append("abort")
            return {"aborted":True}
        async def send():
            async with pipe._thread_send_guard(self.instance.valves,self.link.chat):
                self.assertIsNone(self.root.store.stop_intent(self.link))
                order.append("send")
        with patch.object(pipe,"_run_request",abort):
            first=asyncio.create_task(self.silent_abort())
            await asyncio.wait_for(entered.wait(),2)
            second=asyncio.create_task(send())
            await asyncio.sleep(0)
            self.assertFalse(second.done())
            release.set()
            await asyncio.gather(first,second)
            self.assertEqual(order,["abort","send"])
            self.conn.connection_epoch += 1
            self.root.store.stop_intent(self.link,"start")
            await send()
            await self.silent_abort()
            self.assertEqual(order,["abort","send","send"])

    async def test_personal_send_preserves_prior_task_failure_before_dispatch(self):
        link = replace(self.link, chat="oc-thread-a")
        store = self.root.store
        store.reserve(link, anchor="a", reply="reply", label="Task")
        self.status = "failed"
        async with pipe._thread_send_guard(self.instance.valves, link.chat, "question", self.conn):
            reopened = pipe._ThreadStore(store.directory)
            self.assertEqual(reopened.people(link), {"question": "failed"})

    async def test_stop_intent_restart_and_clear_before_send(self):
        from unittest.mock import AsyncMock, patch
        store = self.root.store
        link = replace(self.link, chat="oc-thread-a")
        store.reserve(link, anchor="a", reply="reply", label="Task")
        store.stop_intent(link, "start")
        fresh = pipe._ThreadStore(store.directory)
        self.assertEqual(fresh.stop_intent(link), [])
        with patch.object(pipe._ThreadStore, "verify", AsyncMock(return_value="child")):
            await pipe._thread_target(self.instance.valves, link.chat, "u", "u", self.rpc)
        self.assertIsNone(store.stop_intent(link))
        self.assertIsNone(fresh.stop_intent(link, "claim", "run"))

    async def test_new_send_during_recovery_cancels_pending_abort(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        link = replace(self.link, chat="oc-thread-a")
        store = self.root.store
        store.reserve(link, anchor="a", reply="reply", label="Task")
        store.reserve(replace(link, parent="child", key="helper", chat="b", run="second"))
        store.stop_intent(link, "start")
        self.queue.stopping = self.queue.durable_stop = True
        started, release = asyncio.Event(), asyncio.Event()
        async def verifying(*args):
            started.set()
            await release.wait()
        store.verify.side_effect = verifying
        task = asyncio.create_task(pipe._thread_abort_wake(
            self.root, link, self.conn, self.queue, "announce:requester-settle:main:child:second:yield-1"))
        await asyncio.wait_for(started.wait(), 2)
        with patch.object(pipe._ThreadStore, "verify", AsyncMock(return_value="child")):
            await pipe._thread_target(self.instance.valves, link.chat, "u", "u", self.rpc)
        release.set()
        await task
        self.conn.abort.assert_not_called()

    async def test_stop_save_failure_still_aborts_without_confirmation(self):
        from unittest.mock import patch
        self.active = True
        with patch.object(self.root.store, "stop_intent", side_effect=OSError()):
            final = await self.cancel_mirror()
        self.conn.abort.assert_awaited_once()
        self.assertIn("Stop not confirmed", final["content"])
        self.assertFalse(final["done"])

    async def test_switch_off_finishes_only_outstanding_stop(self):
        from unittest.mock import patch
        store = self.root.store
        store.reserve(self.link, anchor="a", reply="reply", label="Task")
        store.stop_intent(self.link, "start")
        self.queue.durable_stop = self.queue.stopping = True
        self.instance.valves.NATIVE_THREADS = False
        self.status = "killed"
        with patch.object(pipe, "_thread_retry"):
            final = await self.finish()
        self.assertTrue(final["done"])
        self.assertIsNone(store.stop_intent(self.link))
        self.assertEqual(store.outcome(self.link), "killed")

    async def test_stop_recovery_only_matches_bound_wake(self):
        store = self.root.store
        store.reserve(self.link, anchor="a", reply="reply", label="Task")
        store.reserve(replace(self.link, parent="child", key="helper", chat="b", run="second"))
        store.stop_intent(self.link, "start")
        self.queue.stopping = True
        self.queue.durable_stop = True
        for suffix in ("other:second", "child:wrong", "child:second"):
            await pipe._thread_abort_wake(self.root, self.link, self.conn, self.queue,
                                          "announce:requester-settle:main:" + suffix + ":yield-1")
        self.conn.abort.assert_awaited_once_with("child", "announce:requester-settle:main:child:second:yield-1",
                                                wait=True, owner=False)
        store.delivered(self.link)
        self.assertIsNone(store.stop_intent(self.link))

    async def test_wake_abort_timeout_is_not_a_stop(self):
        self.queue.stopping = True
        self.conn.abort.side_effect = TimeoutError()
        await pipe._thread_abort_wake(self.root, self.link, self.conn, self.queue,
                                      "announce:requester-settle:wake")
        self.assertTrue(self.queue.stop_uncertain)
        self.assertFalse(self.queue.stopping)

    async def test_stop_guard_read_failure_retries_without_finish(self):
        from unittest.mock import patch, AsyncMock
        self.queue.stopping = True
        self.active = None
        with patch.object(pipe, "_thread_retry") as retry, patch.object(pipe, "_thread_finish", AsyncMock()) as finish:
            final = await self.finish()
            self.assertIn("Stop not confirmed", final["content"])
            self.assertFalse(final["done"])
            finish.assert_not_awaited()
            retry.assert_called_once_with(self.instance, self.conn, self.link.root)

    async def test_stop_limits_only_verified_wakes_to_three(self):
        from unittest.mock import AsyncMock
        self.queue.stopping = True
        self.conn.abort = AsyncMock(side_effect=lambda key, run, **kw: {"aborted":True, "runIds":[run]})
        for run in ["ordinary", "announce:requester-settle:a", "announce:requester-settle:a",
                    "announce:requester-settle:b", "announce:requester-settle:c", "announce:requester-settle:d"]:
            await pipe._thread_abort_wake(self.root, self.link, self.conn, self.queue, run)
        self.assertEqual([call.args for call in self.conn.abort.await_args_list],
                         [("child", "announce:requester-settle:" + x) for x in "abc"])
        self.assertFalse(self.queue.stopping)
        self.assertTrue(self.queue.stop_uncertain)

    def test_late_wake_reopens_only_the_stopped_receipt(self):
        store = self.root.store
        store.reserve(self.link, anchor="a", reply="reply", label="Task")
        store.record(self.link, "done")
        store.delivered(self.link)
        self.assertFalse(store.reopen_stop(self.link))
        second = replace(self.link, chat="b", key="next", run="other")
        store.reserve(second, anchor="a", reply="reply2", label="Other")
        store.record(second, "killed")
        store.delivered(second)
        self.assertTrue(store.reopen_stop(second))
        self.assertFalse(store.reopen_stop(second))
        self.assertEqual([row[0] for row in store.outstanding()], [second])

    async def test_killed_guard_begins_only_when_helper_ended(self):
        from unittest.mock import patch, AsyncMock
        with patch.object(pipe, "_thread_descendants_idle", AsyncMock(side_effect=[False, True, True, True])):
            for now, ready in ((1,False), (91,False), (91.8,False), (152,True)):
                with patch.object(pipe, "_thread_clock", return_value=now):
                    self.assertEqual(await pipe._thread_stop_ready(self.root, self.link, self.conn, self.queue), ready)

    async def test_locked_final_child_save_schedules_recovery(self):
        import sqlite3
        from unittest.mock import AsyncMock, patch
        self.write.side_effect = sqlite3.OperationalError("database is locked")
        with patch.object(pipe, "_thread_finish", AsyncMock(return_value=True)), \
             patch.object(pipe, "_thread_retry") as retry:
            await self.finish()
            retry.assert_called_once_with(self.instance, self.conn, "chat")

    async def test_pending_stop_rechecks_descendants_before_replay(self):
        import sys
        from unittest.mock import AsyncMock, patch
        self.root.store.reserve(self.link, anchor="a", reply="reply", label="Task")
        self.root.store.record(self.link, "killed")
        chats = sys.modules["open_webui.models.chats"].Chats
        chats.get_message_by_id_and_message_id = AsyncMock(return_value={"model": "m", "done": True})
        with patch.object(pipe._ThreadStore, "verify", AsyncMock(return_value="child")), \
             patch.object(pipe, "_thread_descendants_idle", AsyncMock(return_value=False)), \
             patch.object(pipe, "_thread_finish", AsyncMock()) as post, \
             patch.object(pipe, "_thread_retry") as retry:
            await pipe._thread_recover(self.instance, self.conn)
            post.assert_not_awaited()
            retry.assert_called_once()
        self.assertEqual(len(self.root.store.outstanding()), 1)

    async def test_lock_retries_saved_outcome_without_overwriting_later_reply(self):
        import asyncio
        import sqlite3
        import sys
        from unittest.mock import AsyncMock, patch
        store = self.root.store
        store.reserve(self.link, anchor="a", reply="reply", label="Task")
        store.record(self.link, "failed")
        chats = sys.modules["open_webui.models.chats"].Chats
        chats.get_message_by_id_and_message_id = AsyncMock(return_value={"model": "m", "childrenIds": ["new"]})
        self.instance._thread_delays = {"chat": 0.01}
        hits = []
        async def batch(chat, items, conn):
            hits.append(items[0][2])
            if len(hits) == 1:
                raise sqlite3.OperationalError("database is locked")
            return {self.link.run}
        with patch.object(pipe._ThreadStore, "verify", AsyncMock(return_value="child")), \
             patch.object(pipe, "_THREAD_BATCH_SECONDS", 0), patch.object(pipe, "_thread_batch", batch):
            await pipe._thread_recover(self.instance, self.conn)
            await asyncio.wait_for(self.instance._thread_retries["chat"], 2)
        self.assertEqual(hits, ["failed", "failed"])
        self.assertEqual(store.outstanding(), [])
        self.write.assert_not_awaited()
        self.conn.ensure_message_subscription.assert_not_awaited()

    async def test_deleted_chat_retires_receipt_after_locked_read(self):
        import contextlib
        import sys
        from unittest.mock import AsyncMock, patch
        store = self.root.store
        store.reserve(self.link, anchor="a", reply="reply", label="Task")
        @contextlib.asynccontextmanager
        async def transaction(cid):
            yield object(), None if cid == self.link.chat else self.root
        chats = sys.modules["open_webui.models.chats"].Chats
        chats._chat_transaction = transaction
        with patch.object(pipe._ThreadStore, "verify", AsyncMock(side_effect=PermissionError())):
            await pipe._thread_recover(self.instance, self.conn)
        self.assertEqual(store.outstanding(), [])
        self.write.assert_not_awaited()

    async def test_missing_child_is_unknown_not_success(self):
        from unittest.mock import AsyncMock, patch
        self.root.store.verify.side_effect = pipe._ThreadGone()
        self.queue.put_nowait(pipe._THREAD_TICK)
        with patch.object(pipe, "_thread_clock", side_effect=[1, 11]), patch.object(pipe, "_thread_finish", AsyncMock()) as finish:
            data = await self.finish()
        self.assertIn("result unknown", data["content"])
        self.assertNotIn("Done.", data["content"])
        finish.assert_awaited_once_with(self.root, self.link, self.conn, pipe._THREAD_LOST)
        self.assertEqual(self.history_count, 0)

    def test_stale_unfinished_assistant_does_not_block_a_line(self):
        h = dict(currentId="dead", messages={"dead": dict(id="dead", role="assistant", done=False)})
        pipe._thread_insert_finish(h, "dead", "u", "child", "run", "Task", "done", "en")
        self.assertNotEqual(h["currentId"], "dead")
        self.assertFalse(h["messages"]["dead"]["done"])

    async def test_killed_with_live_helper_is_not_stopped(self):
        from unittest.mock import AsyncMock, patch
        import asyncio
        self.active = True
        helper = replace(self.link, parent="child", key="helper", chat="b", run="second")
        self.root.store.reserve(helper)
        self.conn._thread_queues[("helper", "second")] = asyncio.Queue()
        async def stop(key, run, **kwargs):
            self.active = False
            self.status = "killed"
            return {"aborted": True, "runIds": [run]}
        self.conn.abort.side_effect = stop
        with patch.object(pipe, "_thread_finish", AsyncMock()) as finish:
            final = await self.cancel_mirror()
            self.assertFalse(final["done"])
            self.assertIn("Stopping…", final["content"])
            self.assertNotIn("was stopped", final["content"])
            finish.assert_not_called()

    def test_recorded_end_survives_before_any_chat_write(self):
        store = self.root.store
        store.reserve(self.link, anchor="a", reply="m", label="Task")
        store.record(self.link, "failed")
        reopened = pipe._ThreadStore(store.directory)
        self.assertEqual(reopened.outcome(self.link), "failed")
        self.assertEqual(len(reopened.outstanding()), 1)

    async def test_stream_burst_is_coalesced_before_terminal_flush(self):
        for i in range(30):
            self.queue.put_nowait({"stream": "assistant", "data": {"text": "x" * (i+1), "delta": "x"}})
        final = await self.finish()
        self.assertLess(self.write.await_count, 5)
        self.assertIn("x" * 30, final["content"])

    async def test_stop_targets_active_sessions_send_not_spawn(self):
        self.active = True
        async def rpc(method, params, timeout):
            result = await self.rpc(method, params, timeout)
            if method == "sessions.list":
                result["sessions"][0].pop("activeRunIds")
            return result
        self.conn.send_request = rpc
        self.conn._thread_parents = {"root": self.root}
        self.conn._thread_queues[(self.link.key, self.link.run)] = self.queue
        for phase in ("start", "model"):
            pipe._thread_event(self.conn, dict(sessionKey=self.link.key, runId="continuation",
                               stream="lifecycle", data={"phase": phase}), None)
        async def stop(key, run, **kwargs):
            self.active = False
            self.status = "killed"
            return {"aborted": True, "runIds": [run]}
        self.conn.abort.side_effect = stop
        await self.cancel_mirror()
        self.assertEqual(self.conn.abort.await_args.args[1], "continuation")

    async def test_confirmed_stop_posts_one_finish(self):
        from unittest.mock import AsyncMock, patch
        self.active = True
        async def stop(key, run, **kwargs):
            self.active = False
            self.status = "killed"
            return {"aborted": True, "runIds": [run]}
        self.conn.abort.side_effect = stop
        with patch.object(pipe, "_thread_finish", AsyncMock()) as finish:
            final = await self.cancel_mirror()
            self.assertIn("stopped", final["content"])
            finish.assert_awaited_once_with(self.root, self.link, self.conn, "killed")


class FinishRows(unittest.TestCase):
    def setUp(self):
        self.messages = {"anchor": dict(id="anchor", role="assistant", childrenIds=[])}
        self.history = dict(messages=self.messages, currentId="anchor")

    def insert(self, run="run", status="done"):
        return pipe._thread_insert_finish(self.history, "anchor", "user", "oc-thread-"+run,
                                          run, "Research", status, "en")

    def test_one_line_after_replay_and_multiple_finishes(self):
        self.insert()
        self.insert()
        self.insert("two", "failed")
        self.insert("two", "failed")
        self.assertEqual(len(self.messages), 2)
        first, = self.messages["anchor"]["childrenIds"]
        self.assertEqual(self.history["currentId"], first)
        m = self.messages[first]
        self.assertEqual(m["role"], "assistant")
        self.assertTrue(m["done"])
        self.assertNotIn("internal", m["meta"])
        self.assertNotIn("openclaw_run", m["meta"])
        self.assertEqual(len(m["meta"]["openclaw_finish"]), 2)
        self.assertEqual(len(m["content"].splitlines()), 2)
        for end, chat in [("done", "oc-thread-run"), ("failed", "oc-thread-two")]:
            self.assertIn(end, m["content"].lower())
            self.assertEqual(m["content"].count("(/c/"+chat+")"), 1)

    def test_later_question_is_not_reparented_and_busy_reply_not_modified(self):
        self.messages["anchor"]["childrenIds"] = ["question"]
        self.messages["question"] = dict(id="question", parentId="anchor", childrenIds=["busy"], role="user")
        self.messages["busy"] = dict(id="busy", parentId="question", childrenIds=[], role="assistant", done=False)
        self.history["currentId"] = "busy"
        self.insert(status="timeout")
        self.assertEqual(self.messages["question"]["parentId"], "anchor")
        self.assertFalse(self.messages["busy"]["done"])
        line = self.messages[self.history["currentId"]]
        self.assertEqual(line["parentId"], "busy")
        self.assertIn("timed out", line["content"].lower())
        self.assertEqual(self.messages["busy"]["childrenIds"], [line["id"]])

    def test_review_lost_line_corrected_in_place(self):
        self.insert(status="lost")
        mid = self.history["currentId"]
        self.assertIn("Lost contact", self.messages[mid]["content"])
        self.insert(status="done")
        self.assertEqual(self.history["currentId"], mid)
        self.assertNotIn("Lost contact", self.messages[mid]["content"])
        self.assertIn("Done", self.messages[mid]["content"])

    def test_review_dangling_child_stops_at_last_real_message(self):
        self.messages["anchor"]["childrenIds"] = ["missing"]
        self.assertEqual(pipe._deepest_leaf_id(self.messages, "anchor", existing_only=True), "anchor")
        self.insert()
        self.assertEqual(len(self.messages), 2)

    def test_deleted_anchor_uses_current_leaf(self):
        self.messages["new"] = dict(id="new", role="assistant", childrenIds=[])
        self.history["currentId"] = "new"
        del self.messages["anchor"]
        self.insert()
        self.assertEqual(self.messages[self.history["currentId"]]["parentId"], "new")

    def test_two_pending_users_keep_their_original_queue_parent(self):
        self.messages["anchor"]["childrenIds"] = ["q1", "q2"]
        for mid in ("q1", "q2"):
            self.messages[mid] = dict(id=mid, parentId="anchor", role="user", childrenIds=[],
                                      meta={"status":"pending"})
        self.insert()
        self.assertIn("Done.", self.messages[self.history["currentId"]]["content"])
        for mid in ("q1", "q2"):
            self.assertEqual(self.messages[mid]["parentId"], "anchor")

    def test_correct_late_wake_in_same_group_without_duplicate(self):
        self.insert("one", "killed")
        self.insert("two")
        mid = self.history["currentId"]
        self.insert("one", "done")
        self.assertEqual(self.history["currentId"], mid)
        self.assertNotIn("stopped", self.messages[mid]["content"])
        self.assertEqual(self.messages[mid]["content"].count("Done."), 2)
        self.assertEqual(self.messages[mid]["content"].count("/c/oc-thread-one"), 1)

    def test_branch_switch_does_not_move_the_reader_or_the_finish(self):
        self.messages["other"] = dict(id="other", childrenIds=[], role="assistant")
        self.history["currentId"] = "other"
        self.insert()
        self.assertEqual(self.history["currentId"], "other")
        self.assertFalse(self.messages["other"]["childrenIds"])
        self.assertEqual(len(self.messages["anchor"]["childrenIds"]), 1)

    def test_only_matching_announce_follows_the_finish(self):
        self.messages["anchor"]["childrenIds"] = ["wake"]
        self.messages["wake"] = dict(id="wake", role="assistant", parentId="anchor", childrenIds=[],
                                     meta={"openclaw_run": "announce:v1:agent:main:subagent:child:run:retry-2"})
        self.history["currentId"] = "wake"
        pipe._thread_insert_finish(self.history, "anchor", "user", "real", "run",
                                   "Rail", "done", "en", key="agent:main:subagent:child")
        mid, = self.messages["anchor"]["childrenIds"]
        self.assertEqual(self.messages["wake"]["parentId"], mid)
        self.assertEqual(self.messages[mid]["childrenIds"], ["wake"])
        self.assertEqual(self.history["currentId"], "wake")

    def test_label_cannot_forge_a_link_and_status_is_localized(self):
        pipe._thread_insert_finish(self.history, "anchor", "user", "real", "run",
                                   "Rail\\n[link](bad)<img>", "killed", "he")
        text = self.messages[self.history["currentId"]]["content"]
        self.assertNotIn("[link](bad)", text)
        self.assertNotIn("<img>", text)
        self.assertIn("(/c/real)", text)
        self.assertIn("המשימה הופסקה.", text)
        self.assertEqual(len(text.splitlines()), 1)

    def test_idle_user_tail_keeps_question_last(self):
        self.messages["anchor"]["childrenIds"] = ["queued"]
        self.messages["queued"] = dict(role="user", id="queued", parentId="anchor", childrenIds=[])
        self.history["currentId"] = "queued"
        self.insert()
        self.assertEqual(self.history["currentId"], "queued")
        self.assertIn("Done.", self.messages[self.messages["queued"]["parentId"]]["content"])

    def test_no_line_for_unknown_or_missing_anchor(self):
        self.insert(status="running")
        self.assertEqual(set(self.messages), {"anchor"})
        self.messages.clear()
        self.insert()
        self.assertFalse(self.messages)

    def test_grandchild_anchor_survives_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            store = pipe._ThreadStore(d)
            parent = pipe._ThreadLink("u","main","research","root","root","child","r")
            child = pipe._ThreadLink("u","main","prices","root","child","grandchild","g")
            self.assertTrue(store.reserve(parent, anchor="original", reply="research-reply", label="Research"))
            self.assertTrue(store.reserve(child, anchor="research-reply", reply="prices-reply", label="Prices"))
            self.assertEqual(pipe._ThreadStore(d).destination(child), ("research","research-reply","Prices"))


class ThreadDecisionRecovery(unittest.TestCase):
    def test_adopted_interruption_is_not_an_end(self):
        for state in ("interrupted", "future-state"):
            with self.subTest(state=state):
                row = dict(status=state, endedAt=123, hasActiveRun=False)
                result = pipe._thread_decide(row, listed=row, adopted=True)
                self.assertFalse(result.settle)
                self.assertIsNone(result.reason)
                self.assertTrue(result.need)

    def test_steered_question_then_unrecognized_turn(self):
        turns = []
        for run, text in [("spawn", "Start"), ("msg-c-person", "Person"),
                          ("owui-steer:c:next", "Steered"), ("new-type:xyz", "Keep"),
                          ("announce:requester-settle:wake", "Result")]:
            turns += [dict(role="user", idempotencyKey=run + ":user", content="prompt"),
                      dict(role="assistant", content=text)]
        selected = pipe._thread_reply_history(turns, "c", "spawn")
        self.assertEqual([m["content"] for m in selected if m["role"] == "assistant"],
                         ["Start", "Keep", "Result"])

    def test_restart_kill_is_not_a_user_stop(self):
        row=dict(status="killed", subagentRunState="historical", hasActiveRun=False, hasActiveSubagentRun=False)
        for adopted in (True, False):
            decision=pipe._thread_decide(row,listed=row,adopted=adopted)
            self.assertFalse(decision.settle)
            self.assertIsNone(decision.reason)
        self.assertTrue(pipe._thread_decide(row,stopping=True).stopped)

    def test_unknown_line_accepts_one_real_correction(self):
        visible=dict(currentId="a",messages={"a":dict(id="a",role="assistant",childrenIds=[])})
        for status in ("missing","done","done"):
            pipe._thread_insert_finish(visible,"a","u","child","r","Task",status,"en")
        lines=[m["content"] for m in visible["messages"].values() if m.get("meta")]
        self.assertEqual(len(lines),1)
        self.assertIn("Done.",lines[0])

    def test_projected_wake_without_prompt_after_person(self):
        history = [
            dict(role="user", idempotencyKey="spawn:user", content="Start"),
            dict(role="toolResult", toolName="sessions_yield", content='{"status":"yielded"}'),
            dict(role="user", idempotencyKey="msg-c-q:user", content="Question"),
            {"role":"assistant","content":"Person reply","__openclaw":{"runId":"msg-c-q"}},
            {"role":"assistant","content":"Task result","__openclaw":{"runId":"announce:requester-settle:child"}},
        ]
        decision = pipe._thread_decide({"status":"done"},chat="c",spawn="spawn",history=history)
        self.assertEqual(decision.outcome,"done")
        self.assertEqual([m["content"] for m in decision.messages if m["role"]=="assistant"],["Task result"])

    def test_unresolved_state_cannot_format_as_done(self):
        visible=dict(currentId="a",messages={"a":dict(id="a",role="assistant",childrenIds=[])})
        self.assertFalse(pipe._thread_insert_finish(visible,"a","u","child","r","Task","interrupted","en"))

    def test_interim_stopping_and_later_answer_share_one_line(self):
        for lang,expected in [("en","Interrupted; it may continue."), ("he","המשימה נקטעה; ייתכן שתמשיך.")]:
            visible=dict(currentId="a",messages={"a":dict(id="a",role="assistant",childrenIds=[])})
            for status, label in [(pipe._THREAD_INTERIM,expected),(pipe._THREAD_STOPPING,pipe.ui_text("thread_stopping",lang)),
                                   ("killed",pipe.ui_text("thread_stopped",lang)),("done",pipe.ui_text("thread_done",lang))]:
                pipe._thread_insert_finish(visible,"a","u","child","r","Task",status,lang)
                lines=[m["content"] for m in visible["messages"].values() if m.get("meta")]
                self.assertEqual(len(lines),1)
                self.assertIn(label,lines[0])

    def test_end_excludes_only_personal_submissions_and_pending_ambiguity(self):
        for run in (None, "msg-c-first", "owui-steer:c:first", "other-agent", "saved-id"):
            for status in ("done", "failed", "timeout", "killed"):
                with self.subTest(run=run, status=status):
                    decision = pipe._thread_decide(dict(status=status, lastRunId=run), chat="c",
                        spawn="spawn", people={"saved-id": None}, history=[dict(role="assistant", content="First")])
                    self.assertEqual(decision.settle, run == "other-agent" and status != "killed")

    def test_resume_does_not_require_its_initial_prompt_in_the_last_page(self):
        for target in ("resumed", "other", None):
            with self.subTest(target=target):
                history = [
                    {"role":"user", "idempotencyKey":"msg-c-question:user",
                     "__openclaw":{"steerTargetRunId":target}},
                    {"role":"assistant","content":"Combined answer","__openclaw":{"runId":"resumed"}},
                ]
                decision=pipe._thread_decide(dict(status="done",lastRunId="resumed"),chat="c",spawn="spawn",history=history)
                self.assertTrue(decision.settle)
                self.assertIn(history[-1], decision.messages)

    def test_restart_steer_splits_by_explicit_target(self):
        for first in ([], [{"role":"assistant","content":"Resumed","__openclaw":{"runId":"host"}}]):
            history=[{"role":"assistant","content":"Partial","__openclaw":{"runId":"spawn"}}, *first,
                     {"role":"user","content":"Question","idempotencyKey":"msg-c-q:user","__openclaw":{"steerTargetRunId":"host"}},
                     {"role":"assistant","content":"Answer","__openclaw":{"runId":"host"}}]
            selected=pipe._thread_reply_history(history,"c","spawn")
            self.assertEqual(selected,history[:1+len(first)] + [history[-1]])
            self.assertEqual(pipe._thread_steered_text(history,"msg-c-q","en"),"Answer")
            self.assertFalse(pipe._thread_steered_text(history,"msg-c-other","en"))
