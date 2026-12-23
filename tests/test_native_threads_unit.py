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

    def test_default_off(self):
        self.assertFalse(pipe.Pipe.Valves().NATIVE_THREADS)

    def test_durable_unique_and_bounded(self):
        self.assertEqual(pipe._ThreadStore(self.store.directory).find("b"), self.b)
        self.assertFalse(self.store.reserve(replace(self.a, chat="dup")))
        for i in range(2, pipe._THREAD_LIMIT + 1):
            item = replace(self.a, chat=str(i), key="key"+str(i), run="run"+str(i))
            self.assertEqual(self.store.reserve(item), i < pipe._THREAD_LIMIT)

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
        valves = SimpleNamespace(STATE_DIR=tmp.name, NATIVE_THREADS=True, AGENT_ID="main")
        self.instance = SimpleNamespace(valves=valves)
        chats = SimpleNamespace(get_chat_by_id=AsyncMock(return_value=SimpleNamespace(id="chat", user_id="u", meta={})),
                                is_chat_owner=AsyncMock(return_value=True), insert_new_chat=AsyncMock(return_value=None))
        self.insert = chats.insert_new_chat
        modules = owui_modules(sio=AsyncMock(), get_event_emitter=AsyncMock(return_value=AsyncMock()))
        modules["open_webui.models.chats"] = SimpleNamespace(Chats=chats, ChatForm=SimpleNamespace)
        modules["open_webui.runs"] = SimpleNamespace(create_run=AsyncMock())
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
            return {"session": {"spawnedBy": "root", "status": "done"}}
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
