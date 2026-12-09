"""ELI-593: a message Open WebUI marks internal (its `send_message` rows, sub-agent and timer reports) reaches
the agent with `internal: true` and its type in the Conversation info block, so a gate that reads the block
(claude-connectors' relay check) knows the user did not type it. A message the user typed carries neither."""
import json
import unittest
from unittest import mock

import test_pipe_unit  # noqa: F401  (installs the module stubs openclaw_pipe needs)

import openclaw_pipe

OWNER = "2d206eab-acac-4945-bd2f-7e8b6365de8c"


def block(params: dict) -> dict:
    receipt = params["systemProvenanceReceipt"]
    return json.loads(receipt.split("```json\n", 1)[1].split("\n```", 1)[0])


class SendParamsTests(unittest.TestCase):
    def test_an_internal_message_says_so_with_its_type(self):
        params = openclaw_pipe._owui_chat_send_params("k", "hi", "i1", "chat-1", OWNER, internal="message")
        self.assertEqual(block(params), {"chat_id": "chat-1", "source": "openwebui", "user_id": OWNER,
                                         "internal": True, "internal_type": "message"})

    def test_an_internal_message_without_a_type_still_says_internal(self):
        params = openclaw_pipe._owui_chat_send_params("k", "hi", "i1", "chat-1", OWNER, internal="")
        self.assertIs(block(params)["internal"], True)
        self.assertNotIn("internal_type", block(params))

    def test_a_typed_message_carries_neither(self):
        got = block(openclaw_pipe._owui_chat_send_params("k", "hi", "i1", "chat-1", OWNER))
        self.assertNotIn("internal", got)
        self.assertNotIn("internal_type", got)


class InternalTypeTests(unittest.TestCase):
    def test_only_a_true_internal_flag_counts(self):
        f = openclaw_pipe._internal_type
        self.assertEqual(f({"internal": True, "type": "message"}), "message")
        self.assertEqual(f({"internal": True, "type": "subagent"}), "subagent")
        self.assertEqual(f({"internal": True}), "")
        self.assertEqual(f({"internal": True, "type": {"x": 1}}), "", "a non-string type is dropped")
        for meta in ({}, {"internal": False, "type": "message"}, {"internal": "true"}, {"type": "message"}):
            self.assertIsNone(f(meta), meta)
        self.assertEqual(f(None), openclaw_pipe.INTERNAL_UNKNOWN, "an unread meta is never typed")


class TurnReadsTheUserTurnsMetaTests(unittest.IsolatedAsyncioTestCase):
    """The request's user turn is read once, before the send: an internal row marks the turn, and the
    turn's sends (the message and a resume of it) carry the mark."""

    async def _prepare(self, meta_of_user_turn):
        async def emitter(event):
            pass

        async def get_conn(valves_getter):
            raise openclaw_pipe.GatewayError("stop at the connection")

        class Rows:
            async def meta(self, message_id):
                return meta_of_user_turn if message_id == "u-1" else {}
        turn = openclaw_pipe._PipeTurn(
            openclaw_pipe.Pipe(), {"model": "openclaw_gateway.main",
                                   "messages": [{"role": "user", "content": "hi"}]}, emitter, None, None,
            {"chat_id": "chat-1", "user_id": OWNER, "user_message_id": "u-1", "message_id": "reply-1"},
            None, None, None, "", [], None)
        with mock.patch("openclaw_pipe._get_gateway_connection", get_conn), \
                mock.patch("openclaw_pipe._owui_history_rows", lambda chat_id: Rows()), \
                mock.patch("openclaw_pipe._start_file_server", lambda: None), \
                mock.patch("openclaw_pipe._ensure_orphan_reconcile", lambda *a: None):
            [_ async for _ in turn.prepare()]
        return turn

    async def test_open_webuis_send_message_row_marks_the_turn(self):
        turn = await self._prepare({"internal": True, "type": "message"})
        self.assertEqual(turn.internal_type, "message")
        turn.owui_origin_chat_id, turn.owui_origin_user_id, turn.session_key = "chat-1", OWNER, "k"
        got = block(turn._chat_send_params(message="hi", idempotency_key="i1"))
        self.assertEqual((got["internal"], got["internal_type"]), (True, "message"))

    async def test_a_typed_message_is_not_marked(self):
        turn = await self._prepare({})
        self.assertIsNone(turn.internal_type)
        turn.owui_origin_chat_id, turn.owui_origin_user_id, turn.session_key = "chat-1", OWNER, "k"
        self.assertNotIn("internal", block(turn._chat_send_params(message="hi", idempotency_key="i1")))

    async def test_no_message_rows_sends_the_message_unmarked(self):
        """Open WebUI before 0.13.5 keeps no message rows: the read gives no meta and the message goes as before."""
        turn = await self._prepare(None)
        self.assertIsNone(turn.internal_type)

    async def test_a_failed_read_is_never_claimed_as_typed(self):
        """CodeRabbit on #460: a database error must not look like "no meta". Read twice, then fail closed."""
        calls = []

        class Failing:
            async def meta(self, message_id):
                calls.append(message_id)
                raise openclaw_pipe.MetaReadError("database is locked")
        with mock.patch("openclaw_pipe._owui_history_rows", lambda chat_id: Failing()), \
                mock.patch.object(openclaw_pipe, "META_READ_RETRY_S", 0):
            got = await openclaw_pipe._user_turn_meta({"chat_id": "c", "user_message_id": "u"})
        self.assertIsNone(got)
        self.assertEqual(len(calls), 2, "one retry")
        self.assertEqual(openclaw_pipe._internal_type(got), openclaw_pipe.INTERNAL_UNKNOWN)
        params = openclaw_pipe._owui_chat_send_params("k", "hi", "i1", "chat-1", OWNER, internal=openclaw_pipe._internal_type(got))
        self.assertEqual((block(params)["internal"], block(params)["internal_type"]), (True, "unknown"))

    async def test_a_read_that_works_on_the_retry_is_used(self):
        n = []

        class Flaky:
            async def meta(self, message_id):
                n.append(1)
                if len(n) == 1:
                    raise openclaw_pipe.MetaReadError("busy")
                return {}
        with mock.patch("openclaw_pipe._owui_history_rows", lambda chat_id: Flaky()), \
                mock.patch.object(openclaw_pipe, "META_READ_RETRY_S", 0):
            self.assertEqual(await openclaw_pipe._user_turn_meta({"chat_id": "c", "user_message_id": "u"}), {})


class RowsMetaReadTests(unittest.IsolatedAsyncioTestCase):
    """_OwuiHistoryRows.meta: a failed read on an Open WebUI that keeps message rows raises; without rows it is {}."""

    async def _meta(self, rows_kept):
        rows = openclaw_pipe._OwuiHistoryRows("chat-1")

        async def broken(*a):
            raise RuntimeError("database is locked")
        with mock.patch.object(rows, "_row", broken), \
                mock.patch.object(openclaw_pipe, "_owui_history_in_rows", lambda: rows_kept):
            return await rows.meta("m1")

    async def test_rows_kept_a_failed_read_raises(self):
        with self.assertRaises(openclaw_pipe.MetaReadError):
            await self._meta(True)

    async def test_no_rows_a_failed_read_is_no_meta(self):
        self.assertEqual(await self._meta(False), {})

    async def test_internal_keeps_its_old_answer_on_a_failed_read(self):
        rows = openclaw_pipe._OwuiHistoryRows("chat-1")

        async def boom(mid):
            raise openclaw_pipe.MetaReadError("x")
        with mock.patch.object(rows, "meta", boom):
            self.assertFalse(await rows.internal("m1"))


class ProvenanceTravelsWithTheMessageTests(unittest.IsolatedAsyncioTestCase):
    """CodeRabbit on #460: a queued or carried message keeps its provenance when another reply sends it."""

    def test_merge(self):
        m = openclaw_pipe._merged_internal
        self.assertIsNone(m(None, None))
        self.assertEqual(m("message", None), "message", "typed + relayed is not typed")
        self.assertEqual(m(None, "subagent"), "subagent")
        self.assertEqual(m("message", "message"), "message")
        self.assertEqual(m("message", "timer"), "mixed")
        self.assertEqual(m("", None), "")

    def _waiter(self, conn, mid, internal):
        t = object.__new__(openclaw_pipe._PipeTurn)
        t.conn, t.session_key, t.text, t.requested_thinking = conn, "k", "hi " + mid, None
        t.internal_type = internal
        t.turn = openclaw_pipe._TurnState(reply={"message_id": mid}, unsent=["hi " + mid], internal=internal)
        conn.send_waiters("k").append(t)
        return t

    def test_a_relayed_message_is_not_handed_to_a_typed_reply(self):
        conn = openclaw_pipe._GatewayConnection(lambda: None)
        relayed = self._waiter(conn, "r1", "message")
        typed = self._waiter(conn, "r2", None)
        self.assertFalse(relayed.hand_on())
        self.assertEqual(typed.turn.unsent, ["hi r2"], "the typed reply sends only its own message")

    def test_same_provenance_still_batches(self):
        conn = openclaw_pipe._GatewayConnection(lambda: None)
        a = self._waiter(conn, "r1", None)
        b = self._waiter(conn, "r2", None)
        self.assertTrue(a.hand_on())
        self.assertEqual(b.turn.unsent, ["hi r1", "hi r2"])

    async def test_a_parked_relayed_message_is_claimed_with_its_provenance(self):
        conn = openclaw_pipe._GatewayConnection(lambda: None)

        async def noop(*a):
            pass
        conn.abort, conn.send_stop = noop, noop
        conn.park_cancelled_turn("k", None, None, ["relayed text"], 5, send_stop=False, internal="message")
        claimed = await conn.claim_cancelled_turn("k")
        self.assertEqual(claimed["internal"], "message")
        self.assertEqual(openclaw_pipe._merged_internal(claimed["internal"], None), "message",
                         "carried into a typed reply's send: that send is marked internal, never typed")


class WriterResumeCarriesTheMarkTests(unittest.IsolatedAsyncioTestCase):
    """The turn writer's own resume (after a restart or a usage limit) quotes the send M answers. It carries the
    mark that send carried, read from the Pipe's block in front of the stored user turn: one send can carry a
    typed and a relayed message (parked, carried), and the resume must not lose the relayed one (W8 on #460)."""

    RUN = "r1"

    async def _resume(self, stored_text, request=None):
        from test_pipe_unit import _TurnWriter
        conn = openclaw_pipe._GatewayConnection(lambda: None)

        async def session_history(key, limit=None):
            if stored_text is None:
                raise ConnectionError("closing")
            return {"messages": [{"role": "user", "idempotencyKey": f"{self.RUN}:user", "content": stored_text}]}
        conn.session_history = session_history
        w = _TurnWriter(conn, session_key="k", chat_id="chat-1", user_id=OWNER, run_id=self.RUN, message_id="m1")
        w.request = request
        sent = []

        async def run_request(conn, method, params, timeout=10):
            sent.append(params)
            return {"runId": params["idempotencyKey"]}
        with mock.patch.object(openclaw_pipe, "_run_request", run_request):
            await w._send_resume()
        return block(sent[0]), sent[0]["message"]

    @staticmethod
    def stored(*texts, internal=None):
        """A stored user turn as the Gateway keeps it: the Pipe's block, then the send's text."""
        receipt = openclaw_pipe._owui_chat_send_params("k", "x", "i", "chat-1", OWNER, internal=internal)
        return receipt["systemProvenanceReceipt"] + "\n\n" + "\n\n".join(texts)

    async def test_a_relayed_then_typed_send_is_resumed_marked(self):
        merged = openclaw_pipe._merged_internal("message", None)
        got, msg = await self._resume(self.stored("<message from=...>relayed</message>", "do it", internal=merged))
        self.assertEqual((got["internal"], got["internal_type"]), (True, "message"))
        self.assertIn("relayed", msg)

    async def test_a_typed_then_relayed_send_is_resumed_marked(self):
        merged = openclaw_pipe._merged_internal(None, "message")
        got, _ = await self._resume(self.stored("do it", "<message from=...>relayed</message>", internal=merged))
        self.assertEqual((got["internal"], got["internal_type"]), (True, "message"))

    async def test_mixed_types_stay_mixed(self):
        got, _ = await self._resume(self.stored("a", "b", internal=openclaw_pipe._merged_internal("subagent", "timer")))
        self.assertEqual(got["internal_type"], "mixed")

    async def test_a_typed_send_is_resumed_unmarked(self):
        got, _ = await self._resume(self.stored("please do it"))
        self.assertNotIn("internal", got)

    async def test_a_request_the_pipe_handed_over_still_reads_the_mark(self):
        got, _ = await self._resume(self.stored("relayed", internal="message"), request="relayed")
        self.assertEqual(got["internal_type"], "message")

    async def test_a_send_with_no_block_is_never_claimed_as_typed(self):
        got, _ = await self._resume("please do it")
        self.assertEqual((got["internal"], got["internal_type"]), (True, openclaw_pipe.INTERNAL_UNKNOWN))

    async def test_an_unreadable_history_is_never_claimed_as_typed(self):
        got, _ = await self._resume(None, request="please do it")
        self.assertEqual((got["internal"], got["internal_type"]), (True, openclaw_pipe.INTERNAL_UNKNOWN))


class MissingRowsAreUnknownTests(unittest.IsolatedAsyncioTestCase):
    """W8 on #460: on an Open WebUI that keeps message rows, a user turn with no row or no id is unknown, not
    typed. A temporary chat keeps no rows, and an Open WebUI before 0.13.5 neither: those stay typed."""

    async def _meta(self, metadata, row, rows_kept=True):
        rows = openclaw_pipe._OwuiHistoryRows("chat-1")

        async def one_row(*a):
            return row
        with mock.patch.object(rows, "_row", one_row), \
                mock.patch("openclaw_pipe._owui_history_rows", lambda chat_id: rows), \
                mock.patch.object(openclaw_pipe, "_owui_history_in_rows", lambda: rows_kept), \
                mock.patch.object(openclaw_pipe, "META_READ_RETRY_S", 0):
            return openclaw_pipe._internal_type(await openclaw_pipe._user_turn_meta(metadata))

    async def test_no_row_is_unknown(self):
        got = await self._meta({"chat_id": "chat-1", "user_message_id": "u"}, None)
        self.assertEqual(got, openclaw_pipe.INTERNAL_UNKNOWN)

    async def test_no_user_turn_id_is_unknown(self):
        self.assertEqual(await self._meta({"chat_id": "chat-1"}, None), openclaw_pipe.INTERNAL_UNKNOWN)

    async def test_a_row_without_meta_is_typed(self):
        self.assertIsNone(await self._meta({"chat_id": "chat-1", "user_message_id": "u"}, (None,)))

    async def test_a_temporary_chat_is_typed(self):
        self.assertIsNone(await self._meta({"chat_id": "local:abc", "user_message_id": "u"}, None))

    async def test_no_rows_kept_is_typed(self):
        self.assertIsNone(await self._meta({"chat_id": "chat-1", "user_message_id": "u"}, None, rows_kept=False))
        self.assertIsNone(await self._meta({"chat_id": "chat-1"}, None, rows_kept=False))

if __name__ == "__main__":
    unittest.main()
