"""Open WebUI 0.14.0 renamed its tasks to runs, and made its socket pool reads async.

0.14.0 moved `open_webui/tasks.py` to `open_webui/runs.py` (`create_task` to
`create_run`, `list_task_ids_by_item_id` to `list_run_ids_by_item_id`,
`stop_task(redis, task_id)` to `stop_run(redis, run_id)`, the `tasks` dict to
`runs`), and a request's `__metadata__` and its message's `meta` carry
`run_id` instead of `task_id`. `socket/main.py`'s `get_session_pool_batches`
became an async generator and `get_user_id_from_session_pool` a coroutine.
The Pipe works on both: each test runs on a 0.14.0-shaped and a
0.13.5-shaped stub. Open WebUI is stubbed: only the calls the Pipe makes."""
import asyncio
import sys
import types
import unittest
from unittest import mock

import conftest  # noqa: F401  (imports real pydantic before the stubs can shadow it)

from _test_stubs import install_stubs  # noqa: E402

install_stubs()

import openclaw_pipe as ocp  # noqa: E402

CHAT = "00000000-0000-4000-8000-0000000000c1"
REPLY = "00000000-0000-4000-8000-0000000000a1"


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    return m


class _Registry:
    """Open WebUI's run registry, in 0.14.0's (`runs`) or 0.13.5's (`tasks`) shape."""

    def __init__(self, runs: bool):
        self.local: dict = {}
        self.by_chat: dict = {}
        self.streams: list = []
        self.saved: list = []
        self.cleared: list = []
        self.stopped: list = []
        registry = self

        async def list_ids(redis, item_id):
            return list(registry.by_chat.get(item_id, []))

        async def create(redis, coroutine, id=None, **_kw):
            task = asyncio.ensure_future(coroutine)
            run_id = f"run-{len(registry.local)}"
            registry.local[run_id] = task
            registry.by_chat.setdefault(id, []).append(run_id)
            return run_id, task

        async def save_response_stream(redis, run_id, chat_id, message_id, output, sequence=None):
            registry.saved.append((run_id, chat_id, message_id, output))
            return 1

        async def clear_response_stream(redis, run_id):
            registry.cleared.append(run_id)

        async def get_response_streams_by_chat_id(redis, chat_id):
            return list(registry.streams)

        if runs:
            async def stop_run(redis, run_id):
                registry.stopped.append(run_id)
            self.name = "open_webui.runs"
            self.module = _mod(self.name, runs=self.local, create_run=create, stop_run=stop_run,
                               list_run_ids_by_item_id=list_ids)
        else:
            async def stop_task(redis, task_id):
                registry.stopped.append(task_id)
            self.name = "open_webui.tasks"
            self.module = _mod(self.name, tasks=self.local, create_task=create, stop_task=stop_task,
                               list_task_ids_by_item_id=list_ids)
        self.module.__dict__.update(save_response_stream=save_response_stream,
                                    clear_response_stream=clear_response_stream,
                                    get_response_streams_by_chat_id=get_response_streams_by_chat_id)

    def install(self, case: unittest.TestCase):
        p = mock.patch.dict(sys.modules, {"open_webui": _mod("open_webui"), self.name: self.module})
        p.start()
        case.addCleanup(p.stop)
        for name in ("open_webui.runs", "open_webui.tasks"):
            if name != self.name:
                sys.modules.pop(name, None)


VERSIONS = (("0.14.0", True), ("0.13.5", False))


class RunRegistryTests(unittest.IsolatedAsyncioTestCase):
    """Each Open WebUI run call the Pipe makes, on both shapes."""

    def registry(self, runs):
        reg = _Registry(runs)
        reg.install(self)
        ocp._STOP_TASK.clear()
        return reg

    async def test_a_chat_with_a_run_has_a_task(self):
        for version, runs in VERSIONS:
            with self.subTest(version):
                reg = self.registry(runs)
                self.assertIs(await ocp._owui_chat_has_task(CHAT), False)
                reg.by_chat[CHAT] = ["run-1"]
                self.assertIs(await ocp._owui_chat_has_task(CHAT), True)
                self.assertIs(await ocp._owui_chat_has_live_task(CHAT), True)

    async def test_a_turn_writers_run_is_created_and_found(self):
        for version, runs in VERSIONS:
            with self.subTest(version):
                reg = self.registry(runs)
                # Empty, it is still the live registry: a run added later is found through it.
                self.assertIs(ocp._owui_local_runs(), reg.local)
                gate = asyncio.Event()
                run_id, task = await ocp._owui_create_run(None, gate.wait(), CHAT)
                self.assertEqual(reg.by_chat[CHAT], [run_id])
                self.assertIs(ocp._owui_request_task(run_id), task)
                gate.set()
                await task

    async def test_the_reply_message_carries_the_run_id_open_webui_reads(self):
        """0.14.0's page and `filter_run_ids_by_user_id` read `meta.run_id`; 0.13.5's `meta.task_id`."""
        for version, runs, key in (("0.14.0", True, "run_id"), ("0.13.5", False, "task_id")):
            with self.subTest(version):
                self.registry(runs)
                self.assertEqual(ocp._owui_run_meta_key(), key)

    async def test_a_requests_run_id_is_read_from_its_metadata(self):
        self.assertEqual(ocp._owui_request_run_id({"run_id": "r1"}), "r1")
        self.assertEqual(ocp._owui_request_run_id({"task_id": "t1"}), "t1")
        self.assertIsNone(ocp._owui_request_run_id(None))

    async def test_a_reply_is_stopped_with_open_webuis_own_stop(self):
        for version, runs in VERSIONS:
            with self.subTest(version):
                reg = self.registry(runs)
                stop = ocp._owui_stop_task()
                self.assertIsNotNone(stop)
                await stop(None, "run-1")
                self.assertEqual(reg.stopped, ["run-1"])

    async def test_the_live_copy_is_saved_read_and_cleared(self):
        for version, runs in VERSIONS:
            with self.subTest(version):
                reg = self.registry(runs)
                output = [{"type": "message", "content": [{"type": "output_text", "text": "hi"}]}]
                await ocp._save_response_stream("run-1", CHAT, REPLY, "hi", output)
                self.assertEqual(reg.saved, [("run-1", CHAT, REPLY, output)])
                reg.streams = [{"chat_id": CHAT, "message_id": REPLY, "output": output}]
                request = types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(redis=None)))
                with mock.patch.object(ocp, "pipe_log") as log:
                    self.assertEqual(await ocp._live_output(request, CHAT, REPLY), output)
                log.assert_not_called()
                await ocp._clear_response_stream("run-1")
                self.assertEqual(reg.cleared, ["run-1"])

    async def test_held_messages_wait_for_the_chats_running_request(self):
        """`_settle_waits` waits for a request still running in the chat, found through the registry."""
        for version, runs in VERSIONS:
            with self.subTest(version):
                self.registry(runs)
                gate = asyncio.Event()
                _, task = await ocp._owui_create_run(None, gate.wait(), CHAT)
                conn = types.SimpleNamespace(_turn_writers={})
                waiting = asyncio.ensure_future(ocp._settle_waits(conn, [{"chat_id": CHAT, "message_id": REPLY}]))
                await asyncio.sleep(0)
                self.assertFalse(waiting.done())
                gate.set()
                await asyncio.wait_for(waiting, 1)
                self.assertTrue(task.done())


class SessionPoolTests(unittest.IsolatedAsyncioTestCase):
    """0.14.0's socket pool reads are async: `get_session_pool_batches` an async
    generator, `get_user_id_from_session_pool` a coroutine."""

    POOL = {"sid-page": {"id": "user-1", "chat_ids": [CHAT]}}

    def socket_main(self, asynchronous: bool):
        pool = self.POOL
        if asynchronous:
            async def batches(room=None):
                yield list(pool.items())

            async def user_of(sid):
                return (pool.get(sid) or {}).get("id")
        else:
            def batches():
                return [list(pool.items())]

            def user_of(sid):
                return (pool.get(sid) or {}).get("id")
        main = _mod("open_webui.socket.main", SESSION_POOL=pool, get_session_pool_batches=batches,
                    get_user_id_from_session_pool=user_of)
        p = mock.patch.dict(sys.modules, {"open_webui": _mod("open_webui"),
                                          "open_webui.socket": _mod("open_webui.socket", main=main),
                                          "open_webui.socket.main": main})
        p.start()
        self.addCleanup(p.stop)

    async def test_the_composer_watcher_reads_the_pool(self):
        for version, asynchronous in VERSIONS:
            with self.subTest(version):
                self.socket_main(asynchronous)
                got = [batch async for batch in ocp._ComposerWatcher._session_pool_batches()]
                self.assertEqual(got, [list(self.POOL.items())])

    async def test_a_page_socket_is_a_page(self):
        for version, asynchronous in VERSIONS:
            with self.subTest(version):
                self.socket_main(asynchronous)
                self.assertIs(await ocp._sent_from_a_page({"session_id": "sid-page"}, "user-1"), True)
                self.assertIs(await ocp._sent_from_a_page({"session_id": "sid-page"}, "user-2"), False)


if __name__ == "__main__":
    unittest.main()
