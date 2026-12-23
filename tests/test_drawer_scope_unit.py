#!/usr/bin/env python3
"""The sub-agent drawer shows the sub-agents of the caller's own chats, at any depth."""

import json
import unittest
from unittest import mock

import test_status_action_unit  # noqa: F401  (installs the module stubs)
from _test_helpers import action_gateway, fresh_child_index, RecordingEmitter
from test_status_action_unit import _emitted_codes

import openclaw_status_action
from openclaw_status_action import Action

ME = "11111111-aaaa-4aaa-8aaa-111111111111"
OTHER = "22222222-bbbb-4bbb-8bbb-222222222222"
CHAT = "33333333-cccc-4ccc-8ccc-333333333333"
MY_CHAT = f"agent:main:openwebui-{ME}-{CHAT}"
OTHER_CHAT = f"agent:main:openwebui-{OTHER}-{CHAT}"
CHILD = "agent:main:subagent:aaaaaaaa-0000-0000-0000-000000000001"
GRANDCHILD = "agent:main:subagent:bbbbbbbb-0000-0000-0000-000000000002"
DEEP = "agent:main:subagent:cccccccc-0000-0000-0000-000000000003"
UNKNOWN = "agent:main:subagent:dddddddd-0000-0000-0000-000000000004"
CHANNEL = f"agent:main:openwebui:channel:{CHAT}:thread:{CHAT}"
TEXT = "the run's text"


class DrawerScopeTests(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        fresh_child_index()

    async def ask(self, key, parents, user=ME, fail=(), body=None):
        """One drawer request on a Gateway whose sessions are `parents` ({key: its parent or a row});
        returns the result, the page codes and the RPCs."""
        calls = []

        async def send_request(method, params, timeout=5):
            calls.append((method, params.get("key") or params.get("sessionKey")))
            if method == "sessions.describe":
                if params["key"] in fail:
                    raise RuntimeError("gateway timeout")
                parent = parents.get(params["key"], False)
                if parent is False:
                    return {"session": None}
                row = parent if isinstance(parent, dict) else {"spawnedBy": parent} if parent else {}
                return {"session": {"key": params["key"], "status": "done", "startedAt": 1, "endedAt": 2, **row}}
            if method == "chat.history":
                return {"messages": [{"role": "assistant", "content": [{"type": "text", "text": TEXT}]}]}
            if method == "sessions.preview":
                return {"previews": []}
            raise AssertionError(f"unexpected RPC: {method}")

        conn = mock.Mock()
        conn.send_request = mock.AsyncMock(side_effect=send_request)
        emitted = []
        with action_gateway(conn, keep_index=True):
            result = await Action().action(
                {"mode": "subagent-detail", "taskId": key, "opened": True, "first": True, **(body or {})},
                __user__=user if user is None or isinstance(user, dict) else {"id": user},
                __event_emitter__=RecordingEmitter(emitted))
        return result, _emitted_codes(emitted), calls

    async def test_release_action_tags_success_and_error_for_the_same_detail_request(self):
        token = "12345678-1234-1234-1234-123456789012"
        for tree, status in (({CHILD: MY_CHAT}, "ok"), ({}, "error")):
            with self.subTest(status=status):
                fresh_child_index()
                result, codes, _ = await self.ask(CHILD, tree, body={"detailRequest": token})
                self.assertEqual(result["status"], status)
                self.assertTrue(codes)
                for code in codes:
                    self.assertIn("const requestId=" + json.dumps(token), code)
                    self.assertIn("requestId);", code)

    async def shown(self, *args, **kw):
        result, codes, _ = await self.ask(*args, **kw)
        self.assertEqual(result, {"status": "ok"})
        self.assertIn(TEXT, codes[-1])

    async def not_found(self, key, parents, **kw):
        """Word for word the answer for a session that does not exist, and nothing of it read."""
        got, codes, calls = await self.ask(key, parents, **kw)
        absent, absent_codes, _ = await self.ask(UNKNOWN, {})
        self.assertEqual(got, absent)
        self.assertEqual([c.replace(json.dumps(key), json.dumps(UNKNOWN)) for c in codes], absent_codes)
        self.assertEqual({m for m, _k in calls} - {"sessions.describe"}, set())

    async def test_a_sub_agent_of_my_chat(self):
        await self.shown(CHILD, {CHILD: MY_CHAT})

    async def test_a_sub_agent_named_by_its_parent_session_key(self):
        await self.shown(CHILD, {CHILD: {"parentSessionKey": MY_CHAT}})

    async def test_a_direct_sub_agent_costs_one_describe(self):
        _, _, calls = await self.ask(CHILD, {CHILD: MY_CHAT})
        self.assertEqual([k for m, k in calls if m == "sessions.describe"], [CHILD])

    async def test_a_sub_agent_of_my_sub_agent_at_any_depth(self):
        line = {CHILD: MY_CHAT, GRANDCHILD: CHILD, DEEP: GRANDCHILD}
        await self.shown(GRANDCHILD, line)
        await self.shown(DEEP, line)

    async def test_a_key_or_user_id_in_another_letter_case(self):
        await self.shown(CHILD, {CHILD: MY_CHAT.upper().replace("AGENT:MAIN:OPENWEBUI", "agent:main:openwebui")})
        await self.shown(CHILD, {CHILD: MY_CHAT}, user=ME.upper())

    async def test_every_kind_of_chat_of_mine(self):
        base = f"agent:main:openwebui-{ME}-"
        for chat in (f"{CHAT}-m2", "temporary:abc_def-1", f"temporary:abcdef:{CHAT}", f"temporary:abcdef:{CHAT}-m1",
                     "local:abcdef"):
            with self.subTest(chat=chat):
                await self.shown(CHILD, {CHILD: base + chat})
        await self.shown(CHILD, {CHILD: MY_CHAT.replace("agent:main", "agent:other")})

    async def test_the_from_link_to_my_own_chat_that_has_no_page(self):
        """A model column's or a temporary chat's sub-agent links back to that session in the drawer."""
        column = MY_CHAT + "-m1"
        await self.shown(column, {column: None})

    async def test_an_ended_sub_agent_the_gateway_removed(self):
        openclaw_status_action._subagent_remember(MY_CHAT, rows=[{"key": CHILD, "status": "done", "endedAt": 2}])
        result, codes, _ = await self.ask(CHILD, {})
        self.assertEqual(result, {"status": "ok"})
        self.assertIn("removed when it ended", codes[-1])

    async def test_below_a_sub_agent_the_gateway_removed(self):
        openclaw_status_action._subagent_remember(MY_CHAT, rows=[{"key": CHILD, "status": "done", "endedAt": 2}])
        await self.shown(GRANDCHILD, {GRANDCHILD: CHILD})

    async def test_an_ended_sub_agent_of_another_chat(self):
        openclaw_status_action._subagent_remember(OTHER_CHAT, rows=[{"key": CHILD, "status": "done", "endedAt": 2}])
        await self.not_found(CHILD, {})

    async def test_the_index_does_not_speak_for_a_session_the_gateway_has(self):
        openclaw_status_action._subagent_remember(MY_CHAT, keys=["agent:main:main", CHILD])
        await self.not_found("agent:main:main", {"agent:main:main": None})
        await self.not_found(CHILD, {CHILD: OTHER_CHAT})

    async def test_what_is_not_under_a_chat_of_mine(self):
        cron = "agent:main:cron:job-1"
        for name, key, parents in (
                ("under another chat", CHILD, {CHILD: OTHER_CHAT}),
                ("deeper under another chat", DEEP, {CHILD: OTHER_CHAT, GRANDCHILD: CHILD, DEEP: GRANDCHILD}),
                ("another chat", OTHER_CHAT, {OTHER_CHAT: None}),
                ("another chat opened from mine", OTHER_CHAT, {OTHER_CHAT: MY_CHAT}),
                ("the agent's main session", "agent:main:main", {"agent:main:main": None}),
                ("a direct session", "agent:main:direct:someone", {"agent:main:direct:someone": None}),
                ("a cron session", cron, {cron: None}),
                ("a cron session's sub-agent", CHILD, {CHILD: cron, cron: None}),
                ("a channel thread", CHANNEL, {CHANNEL: None}),
                ("a channel thread's sub-agent", CHILD, {CHILD: CHANNEL, CHANNEL: None}),
                ("an unknown key", CHILD, {}),
                ("a parent that is gone", CHILD, {CHILD: GRANDCHILD}),
                ("a loop", CHILD, {CHILD: GRANDCHILD, GRANDCHILD: CHILD}),
                ("its own parent", CHILD, {CHILD: CHILD}),
        ):
            with self.subTest(name):
                await self.not_found(key, parents)

    async def test_my_id_elsewhere_in_a_key_is_not_my_chat(self):
        for root in (f"agent:main:openwebui-{OTHER}-{ME}", f"agent:main:openwebui-{ME}",
                     f"agent:main:openwebui-{ME}-", f"agent:main:openwebui-{ME}-{CHAT}\n",
                     f"agent:main:openwebui-{ME}-{CHAT}:heartbeat", f"agent:main:x-openwebui-{ME}-{CHAT}",
                     f"x\nagent:main:openwebui-{ME}-{CHAT}"):
            with self.subTest(root=root):
                await self.not_found(CHILD, {CHILD: root})

    async def test_without_a_user(self):
        for user in (None, {}, {"id": None}, {"id": ""}):
            with self.subTest(user=user):
                await self.not_found(CHILD, {CHILD: MY_CHAT}, user=user)

    async def test_a_read_that_fails(self):
        await self.not_found(CHILD, {CHILD: MY_CHAT}, fail=(CHILD,))
        await self.not_found(GRANDCHILD, {GRANDCHILD: CHILD, CHILD: MY_CHAT}, fail=(CHILD,))

    async def test_an_id_that_is_not_text(self):
        for key in (5, ["agent:main:main"], {"a": 1}):
            with self.subTest(key=key):
                result, _, calls = await self.ask(key, {})
                self.assertEqual((result["status"], calls), ("error", []))

    async def test_an_old_message_s_marker_goes_the_same_way(self):
        body = {"content": f"<!-- openclaw:taskId={CHILD} -->", "chat_id": CHAT}
        seen = []

        async def send_request(method, params, timeout=5):
            seen.append(method)
            return {"session": {"key": CHILD, "spawnedBy": OTHER_CHAT}}

        conn = mock.Mock()
        conn.send_request = mock.AsyncMock(side_effect=send_request)
        with action_gateway(conn, keep_index=True):
            result = await Action().action(body, __user__={"id": ME}, __event_emitter__=RecordingEmitter([]))
        self.assertEqual(result, {"status": "error", "detail": "sub-agent not found"})
        self.assertEqual(seen, ["sessions.describe"])


if __name__ == "__main__":
    unittest.main()
