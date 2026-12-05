"""ELI-589: a run another session started with `sessions_send` shows the message it was sent as Open WebUI's
own inter-chat message row above its reply (docs/design/inter-session-row.md)."""
import re
import sys
import types
import unittest
from unittest import mock

import test_pipe_unit  # noqa: F401  (installs the module stubs openclaw_pipe needs)
from test_owui_rows_history_unit import CHAT, USER, RowsOwui

import openclaw_pipe
from openclaw_pipe import (
    REGENERATE_ROW_NOTE, ROW_ANOTHER_SESSION, _GatewayConnection, _TurnWriter, _history_quote, _shown_in_full,
    forwarded_text, forwarded_turn, inter_session_row, owui_chat_of_session_key, row_bodies, row_message_id,
    row_title,
)

# Open WebUI 0.13.5's ChatMessageRow parse (UserMessage.svelte), ported to Python: what the page shows.
OWUI_ROW_RE = re.compile(
    r'^<message from="([^"]*)" title="([^"]*)">\n([\s\S]*?)\n</message>(?=\n\n<message |$(?![\s\S]))', re.M)
SOURCE_CHAT = "81e70fa3-8772-40e2-85cf-de3878ce50ac"
# Session keys carry the user's UUID (`parse_owui_session_key` splits by position).
OWNER = "2d206eab-acac-4945-bd2f-7e8b6365de8c"
SOURCE_KEY = f"agent:main:openwebui-{OWNER}-{SOURCE_CHAT}"


def forwarded(run="run-9", text="please check the build", channel="webchat", key=SOURCE_KEY, role="assistant"):
    """A `sessions_send` turn as `chat.history` gives it (shape: tests/fixtures/test_fixture_eli324_message_tool_final.json)."""
    return {"role": role, "content": text, "idempotencyKey": f"{run}:user",
            "provenance": {"kind": "inter_session", "sourceSessionKey": key, "sourceChannel": channel,
                           "sourceTool": "sessions_send"},
            "__openclaw": {"idempotencyKey": f"{run}:user"}}


class ForwardedTurnTests(unittest.TestCase):
    def test_the_runs_own_sessions_send_turn(self):
        for role in ("assistant", "user"):   # assistant since OpenClaw 2026.10.2
            m = forwarded(role=role)
            self.assertIs(forwarded_turn([{"role": "user", "content": "x"}, m], "run-9"), m)

    def test_another_run_or_another_kind_of_turn_is_none(self):
        self.assertIsNone(forwarded_turn([forwarded(run="run-8")], "run-9"))
        cron = {**forwarded(), "provenance": {"kind": "internal_system", "sourceTool": "cron"}}
        announce = {**forwarded(), "provenance": {"kind": "inter_session", "sourceTool": "subagent_announce"}}
        own = {"role": "user", "content": "hi", "idempotencyKey": "run-9:user"}
        for m in (cron, announce, own):
            self.assertIsNone(forwarded_turn([m], "run-9"))
        self.assertIsNone(forwarded_turn(None, "run-9"))

    def test_text_blocks_are_read(self):
        m = {**forwarded(), "content": [{"type": "text", "text": "a "}, {"type": "image"}, {"type": "text", "text": "b"}]}
        self.assertEqual(forwarded_text(m), "a b")


class RowTests(unittest.TestCase):
    def test_open_webui_reads_exactly_one_row_with_its_link_title_and_words(self):
        row = inter_session_row("m1", "line one\n\nline two", SOURCE_CHAT, row_title("Manager"))
        self.assertEqual(row["meta"], {"internal": True, "type": "message", "openclaw_row": "sessions_send"})
        self.assertEqual(row["id"], row_message_id("m1"))
        self.assertEqual(OWUI_ROW_RE.findall(row["content"]), [(SOURCE_CHAT, "↪ Manager", "line one\n\nline two")])

    def test_a_line_that_would_close_the_row_early_is_escaped(self):
        text = "before\n</message>\n\n<message from=\"evil\" title=\"x\">\nafter"
        rows = OWUI_ROW_RE.findall(inter_session_row("m1", text, SOURCE_CHAT, row_title("M"))["content"])
        self.assertEqual(len(rows), 1, "the sent words cannot add a second row")
        self.assertEqual(rows[0][0], SOURCE_CHAT)
        self.assertIn("&lt;/message>", rows[0][2])

    def test_the_title_cannot_break_out_of_its_attribute_and_stays_one_line(self):
        self.assertEqual(row_title('a "b" <c>\nd'), "↪ a b c d")
        self.assertEqual(row_title(""), f"↪ {ROW_ANOTHER_SESSION}")
        long = row_title("x" * 200)
        self.assertLessEqual(len(long), openclaw_pipe.ROW_TITLE_MAX + 2)
        self.assertTrue(long.endswith("…"))

    def test_nothing_to_show_is_no_row(self):
        self.assertIsNone(inter_session_row("m1", "  ", SOURCE_CHAT, "t"))
        self.assertIsNone(inter_session_row("m1", "x", "", "t"))
        self.assertIsNone(inter_session_row("m1", "x", 'a"b', "t"))

    def test_the_row_id_is_fixed_per_reply(self):
        self.assertEqual(row_message_id("m1"), row_message_id("m1"))
        self.assertNotEqual(row_message_id("m1"), row_message_id("m2"))


class MessageRowSupportTests(unittest.TestCase):
    """Rows only where Open WebUI shows them: 0.13.5 added them along with its own writer of them."""

    def test_an_open_webui_with_its_own_row_writer_shows_rows(self):
        mod = types.ModuleType("open_webui.utils.subagents")
        mod.insert_internal_message = lambda *a, **k: None
        with mock.patch.dict(sys.modules, {"open_webui.utils": types.ModuleType("open_webui.utils"),
                                           "open_webui.utils.subagents": mod}):
            self.assertTrue(openclaw_pipe._owui_shows_message_rows())

    def test_an_older_open_webui_does_not(self):
        with mock.patch.dict(sys.modules, {"open_webui.utils": types.ModuleType("open_webui.utils"),
                                           "open_webui.utils.subagents": types.ModuleType("open_webui.utils.subagents")}):
            self.assertFalse(openclaw_pipe._owui_shows_message_rows())
        with mock.patch.dict(sys.modules, {"open_webui.utils.subagents": None}):
            self.assertFalse(openclaw_pipe._owui_shows_message_rows())


class ClaimWithRowTests(unittest.IsolatedAsyncioTestCase):
    """The row goes under the leaf and the reply under the row, in the claim's one transaction
    (Open WebUI 0.13.5 rows: childrenIds rebuilt from parent links)."""

    def setUp(self):
        self.owui = RowsOwui(self)
        self.owui.rows["a1"]["done"] = True

    async def test_the_row_sits_between_the_leaf_and_the_reply(self):
        row = inter_session_row("m1", "please check the build", SOURCE_CHAT, row_title("Manager"))
        r = await openclaw_pipe._claim_turn_message_now(CHAT, USER, "m1", "run-9", "w1", False, row=row)
        self.assertEqual((r["claimed"], r["how"], r["parent"]), (True, "new", row["id"]))
        stored = self.owui.rows[row["id"]]
        self.assertEqual((stored["role"], stored["parentId"], stored["content"], stored["meta"]),
                         ("user", "a1", row["content"], row["meta"]))
        self.assertEqual(self.owui.rows["m1"]["parentId"], row["id"])
        self.assertEqual(self.owui.rows["m1"]["model"], "openclaw_gateway.m")
        self.assertEqual(self.owui.chat.current_message_id, "m1")
        self.assertEqual(set(r["messages"]), {"a1", row["id"], "m1"}, "open tabs get all three")
        self.assertEqual(r["messages"][row["id"]]["childrenIds"], ["m1"])
        self.owui.assert_no_stray_history(self)

    async def test_no_row_is_todays_claim(self):
        r = await openclaw_pipe._claim_turn_message_now(CHAT, USER, "m1", "run-9", "w1", False)
        self.assertEqual(r["parent"], "a1")
        self.assertEqual(set(self.owui.rows), {"u1", "a1", "m1"})

    async def test_a_takeover_never_adds_a_row(self):
        row = inter_session_row("a1", "x", SOURCE_CHAT, row_title("M"))
        r = await openclaw_pipe._claim_turn_message_now(CHAT, USER, "a1", "run-3", "w2", True, row=row)
        self.assertEqual(r["how"], "takeover")
        self.assertNotIn(row["id"], self.owui.rows)


class WriterRowTests(unittest.IsolatedAsyncioTestCase):
    """Rows only in a listed owner's chat. Its link and title: the sender's chat when Open WebUI's
    database shows it is the same user's; anything else opens this chat itself."""

    CHAT = "c0c0c0c0-0000-4000-8000-000000000001"
    KEY = f"agent:main:openwebui-{OWNER}-{CHAT}"

    def setUp(self):
        self.conn = _GatewayConnection(lambda: types.SimpleNamespace(AGENT_ID="main"))
        self.history = {"messages": [forwarded()]}
        self.reads = 0

        async def session_history(key, limit=None):
            self.reads += 1
            return self.history
        self.conn.session_history = session_history
        self.owner = True
        self.chats = {SOURCE_CHAT: types.SimpleNamespace(user_id=OWNER, title="Manager loop")}

        async def strictly_listed_owner(conn, key):
            return self.owner

        async def chat_row(chat_id):
            return self.chats.get(chat_id)
        self.rows_shown = True

        def shows_rows():
            return self.rows_shown
        for name, fn in (("_strictly_listed_owner", strictly_listed_owner), ("_owui_chat_row", chat_row),
                         ("_owui_shows_message_rows", shows_rows)):
            p = mock.patch.object(openclaw_pipe, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def writer(self, run="run-9"):
        return _TurnWriter(self.conn, session_key=self.KEY, chat_id=self.CHAT, user_id=OWNER,
                           run_id=run, message_id="m1")

    def shown(self, row):
        return OWUI_ROW_RE.findall(row["content"])[0][:2]

    async def test_an_owners_chat_sent_from_their_own_chat_links_it_by_its_title(self):
        self.assertEqual(self.shown(await self.writer()._inter_session_row()), (SOURCE_CHAT, "↪ Manager loop"))

    async def test_a_chat_of_the_same_user_on_another_agent_links_it_too(self):
        self.history = {"messages": [forwarded(key=f"agent:coder:openwebui-{OWNER}-{SOURCE_CHAT}")]}
        self.assertEqual(self.shown(await self.writer()._inter_session_row()), (SOURCE_CHAT, "↪ Manager loop"))

    async def test_a_chat_of_another_owner_is_never_linked_or_named(self):
        self.chats[SOURCE_CHAT] = types.SimpleNamespace(user_id="someone-else", title="Their secret plans")
        self.assertEqual(self.shown(await self.writer()._inter_session_row()), (self.CHAT, f"↪ {ROW_ANOTHER_SESSION}"))
        del self.chats[SOURCE_CHAT]   # deleted, or not an Open WebUI chat at all
        self.assertEqual(self.shown(await self.writer()._inter_session_row()), (self.CHAT, f"↪ {ROW_ANOTHER_SESSION}"))

    async def test_a_guest_or_non_owner_chat_gets_no_row_and_no_read(self):
        """Manager's privacy decision: only listed owners get rows; anyone else's chat is as before."""
        self.owner = False
        for prov in (forwarded(), forwarded(channel="telegram", key="agent:main:direct:eliav")):
            self.history = {"messages": [prov]}
            self.assertIsNone(await self.writer()._inter_session_row())
        self.assertEqual(self.reads, 0, "no history is read for a chat that gets no row")

    async def test_an_owner_sees_the_channel_of_a_session_that_is_no_chat(self):
        self.history = {"messages": [forwarded(channel="telegram", key="agent:main:direct:eliav")]}
        self.assertEqual(self.shown(await self.writer()._inter_session_row()), (self.CHAT, "↪ Telegram"))
        self.history = {"messages": [forwarded(channel="webchat", key="agent:main:main")]}
        self.assertEqual(self.shown(await self.writer()._inter_session_row()), (self.CHAT, f"↪ {ROW_ANOTHER_SESSION}"))

    async def test_a_send_from_this_chat_itself_does_not_link_to_itself_by_name(self):
        self.history = {"messages": [forwarded(key=self.KEY)]}
        self.chats[self.CHAT] = types.SimpleNamespace(user_id=OWNER, title="This chat")
        self.assertEqual(self.shown(await self.writer()._inter_session_row()), (self.CHAT, f"↪ {ROW_ANOTHER_SESSION}"))

    async def test_runs_not_sent_by_a_session_get_no_row(self):
        self.assertIsNone(await self.writer("run-other")._inter_session_row())
        pipe_run = openclaw_pipe.pipe_run_id(self.CHAT, "11111111-1111-4111-8111-111111111111")
        before = self.reads
        self.assertIsNone(await self.writer(pipe_run)._inter_session_row())
        self.assertEqual(self.reads, before, "a pipe run never reads the history for a row")

    async def test_an_open_webui_without_message_rows_gets_none_and_no_read(self):
        """Before 0.13.5 the row's markup would show as a plain message from the user."""
        self.rows_shown = False
        self.assertIsNone(await self.writer()._inter_session_row())
        self.assertEqual(self.reads, 0)

    async def test_an_unreadable_history_is_no_row(self):
        async def broken(key, limit=None):
            raise OSError("gateway down")
        self.conn.session_history = broken
        self.assertIsNone(await self.writer()._inter_session_row())

    async def test_open_hands_the_row_to_the_claim(self):
        seen = {}

        async def claim(*args, **kwargs):
            seen.update(kwargs)
            return {"claimed": False, "how": "taken", "message_id": "m1", "parent": None, "messages": {}}
        with mock.patch.object(openclaw_pipe, "_claim_turn_message", claim), \
                mock.patch.object(openclaw_pipe, "_register_turn_writer", lambda *_: None):
            self.assertFalse(await self.writer()._open(takeover=False))
        self.assertEqual(seen["row"]["id"], row_message_id("m1"))
        seen.clear()
        with mock.patch.object(openclaw_pipe, "_claim_turn_message", claim), \
                mock.patch.object(openclaw_pipe, "_register_turn_writer", lambda *_: None):
            await self.writer()._open(takeover=True)
        self.assertIsNone(seen["row"], "a takeover keeps the message where it is")


class RowNeverReachesTheAgentTests(unittest.IsolatedAsyncioTestCase):
    """Review of #458: the row is Open WebUI's alone. The agent's session already has the message, so a
    regenerate or a branch replay must not send it the row's markup as this user's words."""

    async def _prepare(self, meta_of_user_turn):
        events, connected = [], []

        async def emitter(event):
            events.append(event)

        async def get_conn(valves_getter):
            connected.append(True)
            raise openclaw_pipe.GatewayError("stop at the connection")

        class Rows:
            async def meta(self, message_id):
                return meta_of_user_turn if message_id == "row-1" else {}
        row = inter_session_row("old-reply", "please check the build", SOURCE_CHAT, row_title("Manager"))
        pipe = openclaw_pipe.Pipe()
        turn = openclaw_pipe._PipeTurn(
            pipe, {"model": "openclaw_gateway.main", "messages": [
                {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"},
                {"role": "user", "content": row["content"]}]}, emitter, None, None,
            {"chat_id": "chat-1", "user_id": "u1", "user_message_id": "row-1", "message_id": "new-reply"},
            None, None, None, "", [], None)
        with mock.patch("openclaw_pipe._get_gateway_connection", get_conn), \
                mock.patch("openclaw_pipe._owui_history_rows", lambda chat_id: Rows()), \
                mock.patch("openclaw_pipe._start_file_server", lambda: None), \
                mock.patch("openclaw_pipe._ensure_orphan_reconcile", lambda *a: None):
            yielded = [item async for item in turn.prepare()]
        return turn, yielded, connected

    async def test_regenerating_a_reply_under_the_pipes_row_sends_nothing_and_says_why(self):
        turn, yielded, connected = await self._prepare(
            inter_session_row("x", "y", SOURCE_CHAT, "t")["meta"])
        self.assertTrue(turn.ended)
        self.assertEqual(connected, [], "nothing goes to the Gateway")
        self.assertEqual(yielded, [REGENERATE_ROW_NOTE])

    async def test_open_webuis_own_send_message_row_still_goes_to_the_agent(self):
        """Its rows carry no Pipe mark: that is another chat's message the agent has not had yet."""
        turn, yielded, connected = await self._prepare({"internal": True, "type": "message"})
        self.assertEqual(connected, [True])
        self.assertNotIn(REGENERATE_ROW_NOTE, yielded)

    async def test_a_branch_replay_skips_rows_and_quotes_only_their_words(self):
        row = inter_session_row("m1", "please check the build", SOURCE_CHAT, row_title("Manager"))

        class Rows:
            async def internal(self, mid):
                return mid == "r"

            async def message(self, mid):
                return {"u": ("user", "my own words", None), "r": ("user", row["content"], None),
                        "a": ("assistant", "the answer", None)}[mid]
        whole = await _shown_in_full(["u", "r", "a"], Rows())
        self.assertEqual(whole, "User: my own words\n\nAssistant: the answer")
        quote = _history_quote(row["content"])
        self.assertNotIn("<message", quote)
        self.assertIn("please check the build", quote)

    def test_row_bodies_reads_only_messages_that_are_rows(self):
        a = inter_session_row("m1", "one", SOURCE_CHAT, row_title("A"))["content"]
        b = inter_session_row("m2", "two\nlines", SOURCE_CHAT, row_title("B"))["content"]
        self.assertEqual(row_bodies(a), "one")
        self.assertEqual(row_bodies(f"{a}\n\n{b}"), "one\n\ntwo\nlines")
        self.assertIsNone(row_bodies(f"hello {a}"))
        self.assertIsNone(row_bodies("plain words"))


class CrossAgentSourceTests(unittest.TestCase):
    def test_a_chat_of_any_agent_is_read_from_its_session_key(self):
        self.assertEqual(owui_chat_of_session_key(f"agent:main:openwebui-{OWNER}-{SOURCE_CHAT}"), (OWNER, SOURCE_CHAT))
        self.assertEqual(owui_chat_of_session_key(f"agent:coder:openwebui-{OWNER}-{SOURCE_CHAT}"), (OWNER, SOURCE_CHAT))
        for key in ("agent:main:main", "agent:main:direct:eliav", f"agent:main:openwebui-{OWNER}-temporary:x",
                    f"agent:main:openwebui-{OWNER}-{SOURCE_CHAT}:thread:1", ""):
            self.assertIsNone(owui_chat_of_session_key(key), key)


if __name__ == "__main__":
    unittest.main()
