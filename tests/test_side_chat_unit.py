"""A side chat (Open WebUI 0.13 /side, /btw) or a temporary chat: its own session,
seeded once with the messages it starts from, and that session is deleted once Open
WebUI has forgotten the chat."""
import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock

import conftest  # noqa: F401  (imports real pydantic before the stubs can shadow it)

from _test_stubs import install_stubs  # noqa: E402

install_stubs()

import openclaw_pipe as ocp  # noqa: E402

from test_multi_model_unit import CHAT, HAIKU, USER, MultiModelBase, _key  # noqa: E402

# A side chat's id: its socket's id, then its own uuid (SideChat.svelte createTemporaryChatId).
SIDE = "temporary:jicrHYe0t7QTfdKOAAAB:a25e0788-e7f6-49a0-8373-b26cb2c5f307"
PARENT = [{"role": "system", "content": "This is a separate side conversation."},
          {"role": "user", "content": "PARENT_CTX the secret word is PAPAYA"},
          {"role": "assistant", "content": "noted"}]


class SideChatTurnTests(MultiModelBase):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.started = []

        async def started(*args, **kw):
            self.started.append(args)
        patcher = mock.patch.object(ocp, "_temporary_sessions_tend", started)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_the_first_side_message_brings_the_chat_it_was_opened_from(self):
        send = await self.call(HAIKU, [HAIKU], "s1", "sa1", "SIDE_Q what is the word?", chat=SIDE,
                               earlier=PARENT)
        self.assertTrue(send["message"].startswith("[Open WebUI: this is a temporary chat"))
        self.assertIn("User: PARENT_CTX the secret word is PAPAYA", send["message"])
        self.assertIn("Assistant: noted", send["message"])
        self.assertTrue(send["message"].endswith("The user's new message follows.]\n\nSIDE_Q what is the word?"))

    async def test_open_webui_s_side_chat_instruction_comes_as_the_system_prompt(self):
        """The side chat's system message (Open WebUI's "separate side conversation"
        line) reaches the agent once, in the system prompt note before the seed."""
        send = await self.call(HAIKU, [HAIKU], "s1", "sa1", "SIDE_Q", chat=SIDE, earlier=PARENT,
                               extra_meta={"chat_context": {"messages": PARENT}})
        side_line = PARENT[0]["content"]
        self.assertTrue(send["message"].startswith("[Open WebUI system prompt for this chat"))
        self.assertEqual(send["message"].count(side_line), 1)
        self.assertLess(send["message"].index(side_line),
                        send["message"].index("[Open WebUI: this is a temporary chat"))

    async def test_it_runs_in_its_own_session_never_the_parent_s(self):
        send = await self.call(HAIKU, [HAIKU], "s1", "sa1", "SIDE_Q", chat=SIDE, earlier=PARENT)
        self.assertEqual(send["session"], ocp._owui_session_key("main", USER, SIDE))
        self.assertNotEqual(send["session"], _key())

    async def test_the_next_side_message_brings_nothing_more(self):
        await self.call(HAIKU, [HAIKU], "s1", "sa1", "SIDE_Q one", chat=SIDE, earlier=PARENT)
        later = PARENT + [{"role": "user", "content": "SIDE_Q one"}, {"role": "assistant", "content": "ok from sa1"}]
        send = await self.call(HAIKU, [HAIKU], "s2", "sa2", "SIDE_Q two", parent="sa1", chat=SIDE,
                               earlier=later)
        self.assertEqual(send["message"], "SIDE_Q two")

    async def test_a_temporary_chat_s_first_message_alone_is_sent_as_it_is(self):
        send = await self.call(HAIKU, [HAIKU], "s1", "sa1", "hi", chat=SIDE)
        self.assertEqual(send["message"], "hi")

    async def test_a_saved_chat_is_not_seeded(self):
        self.message("u1", "user", None, "hi")
        send = await self.call(HAIKU, [HAIKU], "u1", "a1", "hi", earlier=PARENT[1:])
        self.assertEqual(send["message"], "hi")

    async def test_every_turn_tends_the_user_s_temporary_sessions(self):
        """A saved chat's turn too: a side chat's session goes even if the user
        never opens another side chat."""
        await self.call(HAIKU, [HAIKU], "s1", "sa1", "SIDE_Q", chat=SIDE, earlier=PARENT)
        self.message("u1", "user", None, "hi")
        await self.call(HAIKU, [HAIKU], "u1", "a1", "hi")
        for _ in range(100):
            if len(self.started) == 2:
                break
            await asyncio.sleep(0.005)
        self.assertEqual([(a[3], a[4], a[5]) for a in self.started],
                         [(ocp._owui_session_key("main", USER, SIDE), SIDE, USER), (_key(), CHAT, USER)])

    async def test_a_failed_session_lookup_does_not_seed(self):
        """The session may exist: seeding it again would repeat the chat. Unknown
        is not missing."""
        answer = self.conn.send_request

        async def lookup_fails(method, params, timeout=10):
            if method == "sessions.list":
                raise RuntimeError("sessions.list timed out")
            return await answer(method, params, timeout)
        self.conn.send_request = lookup_fails
        send = await self.call(HAIKU, [HAIKU], "s1", "sa1", "SIDE_Q", chat=SIDE, earlier=PARENT)
        self.assertEqual(send["message"], "SIDE_Q")


class TemporaryChatIdTests(unittest.TestCase):

    def test_open_webui_s_prefixes(self):
        for chat_id in (SIDE, "temporary:abc", "local:abc"):
            self.assertTrue(ocp._is_temporary_chat(chat_id), chat_id)
        for chat_id in (CHAT, None, "", "channel:abc", "a-temporary:b"):
            self.assertFalse(ocp._is_temporary_chat(chat_id), chat_id)

    def test_the_session_key_is_in_the_gateway_s_case(self):
        """The Gateway stores keys in lower case and names them so in its events;
        a side chat's id carries its socket's id, in mixed case."""
        key = ocp._owui_session_key("main", USER, SIDE)
        self.assertEqual(key, key.lower())
        self.assertTrue(key.endswith(SIDE.lower()))

    def test_a_key_is_parsed_back_whatever_the_agent_id_s_case(self):
        """Keys are built lower case; an AGENT_ID with upper case still names its chat."""
        uid, cid = "2d206eab-acac-4945-bd2f-7e8b6365de8c", "66ee29bc-808d-4cbc-b0d0-e6b847b3f778"
        conn = ocp._GatewayConnection(lambda: mock.Mock(AGENT_ID="Main"))
        self.assertEqual(conn.parse_owui_session_key(ocp._owui_session_key("Main", uid, cid)), (uid, cid))

    def test_a_side_chat_s_key_is_parsed_back_to_its_whole_id(self):
        """A side chat's id is longer than a UUID: the key names all of it
        (in the key's case), also for a column."""
        uid = "2d206eab-acac-4945-bd2f-7e8b6365de8c"
        conn = ocp._GatewayConnection(lambda: mock.Mock(AGENT_ID="main"))
        for chat in (SIDE, "local:jicrHYe0t7QTfdKOAAAB:a25e0788-e7f6-49a0-8373-b26cb2c5f307",
                     "temporary:jicrHYe0t7QTfdKOAAAB", "local:jicrHYe0t7QTfdKOAAAB"):
            for column in (0, 1):
                self.assertEqual(conn.parse_owui_session_key(ocp._owui_session_key("main", uid, chat, column)),
                                 (uid, chat.lower()), (chat, column))

    def test_a_saved_chat_s_key_is_unchanged(self):
        self.assertEqual(ocp._owui_session_key("main", USER, CHAT), f"agent:main:openwebui-{USER}-{CHAT}")

    def test_a_listed_session_is_found(self):
        key = ocp._owui_session_key("main", USER, SIDE)
        self.assertTrue(ocp._lists_session({"sessions": [{"key": key}]}, key))
        self.assertFalse(ocp._lists_session({"sessions": [{"key": key + "-m1"}]}, key))
        self.assertFalse(ocp._lists_session({}, key))


class FakeGateway:
    """sessions.list / patch / delete on a set of keys, stored lower case."""

    def __init__(self, keys, fail=()):
        self.keys = {k.lower() for k in keys}
        self.calls = []
        self.fail = set(fail)

    async def send_request(self, method, params, timeout=10):
        self.calls.append((method, params))
        if method in self.fail:
            raise RuntimeError(f"{method} failed")
        if method == "sessions.list":
            return {"sessions": [{"key": k} for k in self.keys if params["search"].lower() in k]}
        if method == "sessions.delete":
            assert params["archivedOnly"] is True
            self.keys.discard(params["key"].lower())
        return {}


class LifecycleGateway(FakeGateway):
    """OpenClaw 2026.10.10: a lifecycle patch (archive) and a delete name the session by the `sessionId`
    sessions.list returned, so a stale key cannot hit a replacement (ELI-577b: title runs were never deleted)."""

    async def send_request(self, method, params, timeout=10):
        if method == "sessions.list":
            self.calls.append((method, params))
            return {"sessions": [{"key": k, "sessionId": f"id-of-{k}"} for k in self.keys if params["search"].lower() in k]}
        if method in ("sessions.patch", "sessions.delete") and params.get("expectedSessionId") != f"id-of-{params['key'].lower()}":
            self.calls.append((method, params))
            raise RuntimeError(f"expectedSessionId required for session lifecycle patch: {params['key']}")
        return await super().send_request(method, params, timeout)


class DeleteSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_session_is_archived_and_deleted_with_the_session_id_the_list_gave(self):
        async def run_request(conn, method, params, **kw):
            return await conn.send_request(method, params)
        key = "agent:title-gen:title-gen-ab12cd34ef56"
        gw = LifecycleGateway([key])
        with mock.patch.object(ocp, "_run_request", run_request):
            self.assertTrue(await ocp._delete_session(gw, key))
        self.assertEqual(gw.keys, set())

    async def test_a_row_without_a_session_id_is_archived_and_deleted_with_the_old_params(self):
        """An OpenClaw whose list rows carry no sessionId: the calls name no expectedSessionId."""
        key = "agent:title-gen:title-gen-ab12cd34ef56"
        gw = FakeGateway([key])
        async def run_request(conn, method, params, **kw):
            return await conn.send_request(method, params)
        with mock.patch.object(ocp, "_run_request", run_request):
            self.assertTrue(await ocp._delete_session(gw, key))
        lifecycle = [p for m, p in gw.calls if m in ("sessions.patch", "sessions.delete")]
        self.assertEqual(len(lifecycle), 2)
        self.assertTrue(all("expectedSessionId" not in p for p in lifecycle), lifecycle)

    async def test_a_session_that_changed_before_the_patch_is_listed_again_and_retried_at_once(self):
        """OpenClaw 2026.10.10 answers 'Session ... changed before patch. Retry.' while a run's last writes
        land (6 of 26 first deletes in CI); the retry is the point, not a 30 s wait."""
        key = "agent:title-gen:title-gen-ab12cd34ef56"

        class Racing(LifecycleGateway):
            lists = 0

            async def send_request(self, method, params, timeout=10):
                if method == "sessions.list":
                    Racing.lists += 1
                if method == "sessions.patch" and Racing.lists < 3:   # the first two reads are stale
                    self.calls.append((method, params))
                    raise RuntimeError(f"Session {params['key']} changed before patch. Retry.")
                return await super().send_request(method, params, timeout)
        async def run_request(conn, method, params, **kw):
            return await conn.send_request(method, params)
        gw = Racing([key])
        with mock.patch.object(ocp, "_run_request", run_request), mock.patch.object(ocp, "_SESSION_CHANGED_WAIT_S", 0):
            self.assertTrue(await ocp._delete_session(gw, key))
        self.assertEqual((gw.keys, Racing.lists), (set(), 3))

    async def test_a_session_that_keeps_changing_is_given_up_after_a_few_tries(self):
        key = "agent:title-gen:title-gen-ab12cd34ef56"

        class Busy(LifecycleGateway):
            async def send_request(self, method, params, timeout=10):
                if method == "sessions.patch":
                    self.calls.append((method, params))
                    raise RuntimeError("Session x changed before patch. Retry.")
                return await super().send_request(method, params, timeout)
        async def run_request(conn, method, params, **kw):
            return await conn.send_request(method, params)
        gw = Busy([key])
        with mock.patch.object(ocp, "_run_request", run_request), mock.patch.object(ocp, "_SESSION_CHANGED_WAIT_S", 0):
            self.assertFalse(await ocp._delete_session(gw, key))
        self.assertEqual(len([1 for m, _ in gw.calls if m == "sessions.patch"]), ocp._SESSION_CHANGED_TRIES)

    async def test_a_session_the_list_does_not_have_is_already_gone(self):
        gw = LifecycleGateway([])
        self.assertTrue(await ocp._delete_session(gw, "agent:title-gen:title-gen-000000000000"))
        self.assertEqual([m for m, _ in gw.calls], ["sessions.list"])


def _side(n):
    return f"temporary:SockEt{n}:00000000-0000-4000-8000-00000000000{n}"


class TemporarySessionCleanupTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.state = tempfile.mkdtemp()
        self.alive = set()

        async def alive(request, chat_id):
            return chat_id in self.alive
        async def run_request(conn, method, params, **kw):
            return await conn.send_request(method, params)
        # The router picks the owner's or the restricted connection; one fake here.
        for patcher in (mock.patch.object(ocp, "_temporary_chat_alive", alive),
                        mock.patch.object(ocp, "_run_request", run_request)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def key(self, n, user=USER):
        return ocp._owui_session_key("main", user, _side(n))

    async def start(self, gw, n, user=USER):
        await ocp._temporary_sessions_tend(gw, None, self.state, self.key(n, user), _side(n), user)

    def records(self):
        with open(os.path.join(self.state, ocp.TEMPORARY_SESSIONS_FILE)) as fh:
            return json.load(fh)

    async def test_a_session_open_webui_forgot_is_archived_then_deleted_when_the_next_one_starts(self):
        gw = FakeGateway([self.key(1), self.key(2)])
        await self.start(gw, 1)
        await self.start(gw, 2)
        self.assertEqual(gw.keys, {self.key(2).lower()})
        methods = [m for m, p in gw.calls if p.get("key") == self.key(1)]
        self.assertEqual(methods, ["sessions.patch", "sessions.delete"])
        self.assertEqual(list(self.records()), [self.key(2)])

    async def test_a_pending_approval_holds_the_cleanup_and_leaves_the_session_and_its_record(self):
        """The same hazard as the title sessions: a session change cancels a pending approval. The cleanup
        runs inside a turn, so only an approval holds it; at the cap it skips and the record stays."""
        pending = [{"id": "ap1"}]

        class Gw(FakeGateway):
            gateway_methods = ("plugin.approval.list", "exec.approval.list")

            async def send_request(self, method, params, timeout=10):
                if method == "plugin.approval.list":
                    return list(pending)
                if method == "exec.approval.list":
                    return []
                return await super().send_request(method, params, timeout)
        gw = Gw([self.key(1), self.key(2)])
        with mock.patch.object(ocp, "_QUIET_POLL_S", 0.01), mock.patch.object(ocp, "_QUIET_MAX_WAIT_S", 0.05):
            await self.start(gw, 1)
            await self.start(gw, 2)               # forgets 1: held, then skipped at the cap
        self.assertIn(self.key(1).lower(), gw.keys, "the session was deleted with an approval pending")
        self.assertEqual([m for m, p in gw.calls if m in ("sessions.patch", "sessions.delete")], [])
        self.assertIn(self.key(1), self.records())
        pending.clear()                           # answered: the next turn's cleanup deletes it
        with mock.patch.object(ocp, "_QUIET_POLL_S", 0.01):
            await self.start(gw, 2)
        self.assertNotIn(self.key(1).lower(), gw.keys)
        self.assertNotIn(self.key(1), self.records())

    async def test_another_open_turn_holds_the_cleanup_but_its_own_turn_does_not(self):
        """The cleanup starts inside a turn of its own, which must not hold it; a different turn that is
        open (it may ask a plugin approval) does, as it holds a title session's delete."""
        gw = FakeGateway([self.key(1), self.key(2)])
        await self.start(gw, 1)
        own, other = object(), object()
        with mock.patch.object(ocp, "_OPEN_TURNS", {own}), mock.patch.object(ocp, "_TURNS_IN_FLIGHT", 1), \
                mock.patch.object(ocp, "_QUIET_POLL_S", 0.01):
            # only its own turn is open: not held
            await ocp._temporary_sessions_tend(gw, None, self.state, self.key(2), _side(2), USER,
                                               turns_open=lambda: ocp._other_turns_open(own))
        self.assertNotIn(self.key(1).lower(), gw.keys)
        gw = FakeGateway([self.key(1), self.key(2)])
        await self.start(gw, 1)                   # forgotten again: its record is there once more
        gw.calls.clear()
        with mock.patch.object(ocp, "_OPEN_TURNS", {own, other}), mock.patch.object(ocp, "_TURNS_IN_FLIGHT", 2), \
                mock.patch.object(ocp, "_QUIET_POLL_S", 0.01):
            task = asyncio.ensure_future(ocp._temporary_sessions_tend(
                gw, None, self.state, self.key(2), _side(2), USER, turns_open=lambda: ocp._other_turns_open(own)))
            await asyncio.sleep(0.1)
            self.assertFalse(task.done(), "the cleanup went ahead with another turn open")
            self.assertEqual([m for m, p in gw.calls if m in ("sessions.patch", "sessions.delete")], [])
            with mock.patch.object(ocp, "_OPEN_TURNS", {own}), mock.patch.object(ocp, "_TURNS_IN_FLIGHT", 1):
                await asyncio.wait_for(task, 2)
        self.assertNotIn(self.key(1).lower(), gw.keys)

    async def test_a_saved_chat_s_turn_deletes_them_and_records_nothing(self):
        gw = FakeGateway([self.key(1)])
        await self.start(gw, 1)
        await ocp._temporary_sessions_tend(gw, None, self.state, _key(), CHAT, USER)
        self.assertEqual(gw.keys, set())
        self.assertEqual(self.records(), {})

    async def test_a_saved_chat_s_turn_with_no_record_writes_nothing(self):
        gw = FakeGateway([])
        await ocp._temporary_sessions_tend(gw, None, self.state, _key(), CHAT, USER)
        self.assertEqual(gw.calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.state, ocp.TEMPORARY_SESSIONS_FILE)))

    async def test_a_chat_open_webui_still_keeps_is_left(self):
        self.alive.add(_side(1))
        gw = FakeGateway([self.key(1), self.key(2)])
        await self.start(gw, 1)
        await self.start(gw, 2)
        self.assertEqual(gw.keys, {self.key(1).lower(), self.key(2).lower()})
        self.assertEqual(sorted(self.records()), sorted([self.key(1), self.key(2)]))

    async def test_another_user_s_sessions_are_left(self):
        gw = FakeGateway([self.key(1, "other"), self.key(2)])
        await self.start(gw, 1, "other")
        await self.start(gw, 2)
        self.assertIn(self.key(1, "other").lower(), gw.keys)

    async def test_the_chat_that_just_started_is_never_deleted(self):
        gw = FakeGateway([self.key(1)])
        await self.start(gw, 1)
        self.assertEqual(gw.keys, {self.key(1).lower()})

    async def test_a_session_already_gone_is_dropped_without_a_delete(self):
        gw = FakeGateway([self.key(2)])
        await self.start(gw, 1)
        await self.start(gw, 2)
        self.assertNotIn("sessions.delete", [m for m, _ in gw.calls])
        self.assertEqual(list(self.records()), [self.key(2)])

    async def test_a_failed_delete_keeps_the_record_for_the_next_start(self):
        gw = FakeGateway([self.key(1), self.key(2), self.key(3)], fail={"sessions.delete"})
        await self.start(gw, 1)
        await self.start(gw, 2)
        self.assertIn(self.key(1), self.records())
        gw.fail.clear()
        await self.start(gw, 3)
        self.assertEqual(gw.keys, {self.key(3).lower()})

    async def test_a_failed_lookup_keeps_the_record(self):
        gw = FakeGateway([self.key(1), self.key(2)], fail={"sessions.list"})
        await self.start(gw, 1)
        await self.start(gw, 2)
        self.assertIn(self.key(1), self.records())


class TemporaryChatAliveTests(unittest.IsolatedAsyncioTestCase):

    async def test_when_open_webui_can_t_tell_the_chat_is_kept(self):
        # The stubs have no open_webui.utils.chat.
        self.assertTrue(await ocp._temporary_chat_alive(None, _side(1)))

    async def alive(self, workers, redis):
        """`_temporary_chat_alive` on a stand-in Open WebUI that has forgotten the chat."""
        import sys
        import types
        mods = {n: types.ModuleType(n) for n in ("open_webui", "open_webui.env", "open_webui.utils",
                                                  "open_webui.utils.chat")}
        mods["open_webui.env"].UVICORN_WORKERS = workers

        async def get_temporary_chat(redis, chat_id):
            return None
        mods["open_webui.utils.chat"].get_temporary_chat = get_temporary_chat
        request = types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(redis=redis)))
        with mock.patch.dict(sys.modules, mods):
            return await ocp._temporary_chat_alive(request, _side(1))

    async def test_a_forgotten_chat_is_gone_with_one_worker_or_with_redis(self):
        self.assertFalse(await self.alive(1, None))
        self.assertFalse(await self.alive(4, object()))

    async def test_several_workers_without_redis_can_t_tell_so_the_chat_is_kept(self):
        """Each worker keeps its own temporary chats: another's may be alive."""
        self.assertTrue(await self.alive(4, None))


if __name__ == "__main__":
    unittest.main()
