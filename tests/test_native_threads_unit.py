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
