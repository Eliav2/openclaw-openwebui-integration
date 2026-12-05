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
        for meta in ({}, {"internal": False, "type": "message"}, {"internal": "true"}, {"type": "message"}, None):
            self.assertIsNone(f(meta), meta)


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

    async def test_an_unreadable_meta_sends_the_message_unmarked(self):
        """No message rows (Open WebUI before 0.13.5) or no user turn id: the message goes as before."""
        turn = await self._prepare(None)
        self.assertIsNone(turn.internal_type)


if __name__ == "__main__":
    unittest.main()
