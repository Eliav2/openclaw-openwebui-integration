"""A message sent from a page that had not loaded a delivery yet goes after it, not beside it (ELI-604).

Another session's message (an inter-session row, an Open WebUI `send_message` row) or a reply the agent
started (a cron wake, a sub-agent result) is written under the chat's leaf while the user's page still shows
the old leaf. The page then sends the user's message with that old leaf as its parent, and Open WebUI stores
it there (`insert_chat_turn` keeps the page's parentId): two branches, "2/2". The Pipe moves the message to
the end of the newer branch when its turn starts, and tells the page to reload."""
import copy
import sys
import unittest
from unittest import mock

import test_pipe_unit  # noqa: F401  (installs the module stubs openclaw_pipe needs)
from test_owui_rows_history_unit import CHAT, OLD_TS, RowsOwui

import openclaw_pipe

DELIVERY_META = {"internal": True, "type": "message"}


def _rows_with_stale_send(delivery_done=True, delivery_meta=DELIVERY_META, delivery_ts=OLD_TS + 10):
    """u1 -> a1, then a delivery d1 -> ad under a1, then the user's u2 -> a2 also under a1."""
    return {
        "u1": {"id": "u1", "role": "user", "parentId": None, "content": "hello", "timestamp": OLD_TS},
        "a1": {"id": "a1", "role": "assistant", "parentId": "u1", "content": "hi", "done": True,
               "model": "openclaw_gateway.m", "timestamp": OLD_TS + 1},
        "d1": {"id": "d1", "role": "user", "parentId": "a1", "content": "<message>from the manager</message>",
               "meta": dict(delivery_meta) if delivery_meta is not None else None, "timestamp": delivery_ts},
        "ad": {"id": "ad", "role": "assistant", "parentId": "d1", "content": "noted", "done": delivery_done,
               "model": "openclaw_gateway.m", "timestamp": delivery_ts},
        "u2": {"id": "u2", "role": "user", "parentId": "a1", "content": "my own message",
               "timestamp": OLD_TS + 18},
        "a2": {"id": "a2", "role": "assistant", "parentId": "u2", "content": "", "done": False,
               "model": "openclaw_gateway.m", "timestamp": OLD_TS + 18},
    }


def _children(rows, parent):
    return [mid for mid, row in rows.items() if row.get("parentId") == parent]


class ChainRowsTests(unittest.IsolatedAsyncioTestCase):
    """Open WebUI 0.13.5: the messages are rows."""

    def setUp(self):
        self.owui = RowsOwui(self)
        self.owui.rows = _rows_with_stale_send()
        self.owui.chat.current_message_id = "a2"

    async def chain(self):
        return await openclaw_pipe._chain_stale_send_now(CHAT, "u2", "a2")

    async def test_the_message_goes_after_the_delivery_reply_not_beside_the_delivery(self):
        self.assertEqual(await self.chain(), "ad")
        rows = self.owui.rows
        self.assertEqual(rows["u2"]["parentId"], "ad")
        self.assertEqual(_children(rows, "a1"), ["d1"], "one branch: no 2/2 under the old leaf")
        self.assertEqual(rows["ad"]["childrenIds"], ["u2"])
        self.assertEqual(rows["a1"]["childrenIds"], ["d1"])
        self.assertEqual(rows["u2"]["content"], "my own message", "the message is moved whole")
        self.assertEqual(rows["a2"]["parentId"], "u2", "its reply moves with it")
        self.assertEqual(self.owui.chat.current_message_id, "a2")
        self.owui.assert_no_stray_history(self)

    async def test_a_delivery_whose_reply_still_runs_is_followed_too(self):
        self.owui.rows = _rows_with_stale_send(delivery_done=False)
        self.assertEqual(await self.chain(), "ad")
        self.assertEqual(self.owui.rows["u2"]["parentId"], "ad")

    async def test_a_reply_the_agent_started_under_the_old_leaf_is_followed(self):
        rows = _rows_with_stale_send()
        del rows["d1"]
        rows["ad"]["parentId"] = "a1"     # a cron wake's reply: no user turn of its own
        self.owui.rows = rows
        self.assertEqual(await self.chain(), "ad")
        self.assertEqual(self.owui.rows["u2"]["parentId"], "ad")

    async def test_an_edit_of_a_typed_message_stays_a_branch(self):
        self.owui.rows = _rows_with_stale_send(delivery_meta=None)
        self.assertIsNone(await self.chain())
        self.assertEqual(self.owui.rows["u2"]["parentId"], "a1")

    async def test_a_delivery_written_after_the_message_is_not_followed(self):
        self.owui.rows = _rows_with_stale_send(delivery_ts=OLD_TS + 30)
        self.assertIsNone(await self.chain())
        self.assertEqual(self.owui.rows["u2"]["parentId"], "a1")

    async def test_a_message_that_was_already_answered_stays(self):
        rows = _rows_with_stale_send()
        rows["a2"].update(done=True, content="an earlier answer")
        rows["a3"] = {"id": "a3", "role": "assistant", "parentId": "u2", "content": "", "done": False,
                      "timestamp": OLD_TS + 40}
        self.owui.rows = rows
        self.assertIsNone(await openclaw_pipe._chain_stale_send_now(CHAT, "u2", "a3"),
                          "a regenerate never moves an old message and its replies")
        self.assertEqual(self.owui.rows["u2"]["parentId"], "a1")

    async def test_a_message_alone_under_its_parent_is_left_as_it_is(self):
        rows = _rows_with_stale_send()
        del rows["d1"], rows["ad"]
        self.owui.rows = rows
        self.assertIsNone(await self.chain())
        self.assertEqual(self.owui.rows["u2"]["parentId"], "a1")


class ChainBlobTests(unittest.IsolatedAsyncioTestCase):
    """Open WebUI 0.13.4 and older: the history is the chat's blob."""

    def setUp(self):
        self.owui = RowsOwui(self)
        del sys.modules["open_webui.models.chats"].Chats._without_history
        msgs = copy.deepcopy(_rows_with_stale_send())
        for mid, m in msgs.items():
            m["childrenIds"] = _children(msgs, mid)
        self.owui.chat.chat["history"] = {"currentId": "a2", "messages": msgs}
        self.owui.rows = copy.deepcopy(msgs)

    async def test_the_blob_gets_one_branch(self):
        self.assertEqual(await openclaw_pipe._chain_stale_send_now(CHAT, "u2", "a2"), "ad")
        msgs = self.owui.chat.chat["history"]["messages"]
        self.assertEqual(msgs["u2"]["parentId"], "ad")
        self.assertEqual(msgs["a1"]["childrenIds"], ["d1"])
        self.assertEqual(msgs["ad"]["childrenIds"], ["u2"])
        self.assertEqual(self.owui.chat.chat["history"]["currentId"], "a2")

    async def test_the_message_rows_kept_beside_the_blob_move_too(self):
        """Open WebUI 0.13.2 to 0.13.4 also keep message rows, and read a parent from them first."""
        await openclaw_pipe._chain_stale_send_now(CHAT, "u2", "a2")
        self.assertEqual(self.owui.rows["u2"]["parentId"], "ad")
        self.assertEqual(self.owui.rows["ad"]["childrenIds"], ["u2"])
        self.assertEqual(self.owui.rows["a1"]["childrenIds"], ["d1"])


class ChainTurnTests(unittest.IsolatedAsyncioTestCase):
    """The turn's side: the page reloads, and the agent is not told of a branch switch."""

    def setUp(self):
        self.owui = RowsOwui(self)
        self.owui.rows = _rows_with_stale_send()
        self.owui.chat.current_message_id = "a2"
        self.events = []

    async def emit(self, event):
        self.events.append(event)

    def metadata(self):
        return {"chat_id": CHAT, "user_message_id": "u2", "message_id": "a2",
                "user_message": {"id": "u2", "parentId": "a1", "content": "my own message"}}

    async def test_the_page_reloads_and_the_turn_sees_the_new_parent(self):
        metadata = self.metadata()
        await openclaw_pipe._chain_stale_send(metadata, self.emit)
        self.assertEqual(metadata["user_message"]["parentId"], "ad")
        self.assertEqual(self.events, [{"type": "chat:reload"}])

    async def test_a_cancel_during_the_move_still_reloads_the_page(self):
        """Stop or Send now while the message moves: the move ends, and the page still learns of it."""
        import asyncio
        moved = asyncio.Event()
        real = openclaw_pipe._chain_stale_send_now

        async def slow_move(*args):
            parent = await real(*args)
            moved.set()
            await asyncio.sleep(0.05)
            return parent
        metadata = self.metadata()
        with mock.patch("openclaw_pipe._chain_stale_send_now", slow_move):
            task = asyncio.ensure_future(openclaw_pipe._chain_stale_send(metadata, self.emit))
            await moved.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.owui.rows["u2"]["parentId"], "ad")
        self.assertEqual(metadata["user_message"]["parentId"], "ad")
        self.assertEqual(self.events, [{"type": "chat:reload"}])

    async def test_nothing_moved_means_no_reload(self):
        self.owui.rows = _rows_with_stale_send(delivery_meta=None)
        metadata = self.metadata()
        await openclaw_pipe._chain_stale_send(metadata, self.emit)
        self.assertEqual(metadata["user_message"]["parentId"], "a1")
        self.assertEqual(self.events, [])

    async def test_a_temporary_chat_or_a_turn_without_a_user_message_is_skipped(self):
        for metadata in ({"chat_id": "local:abc", "user_message_id": "u2", "message_id": "a2"},
                         {"chat_id": CHAT, "message_id": "a2"}, {}):
            await openclaw_pipe._chain_stale_send(metadata, self.emit)
        self.assertEqual(self.events, [])
        self.assertEqual(self.owui.rows["u2"]["parentId"], "a1")

    async def test_a_failed_move_never_stops_the_turn(self):
        def broken(*args, **kwargs):
            raise RuntimeError("db down")
        sys.modules["open_webui.models.chats"].Chats._chat_transaction = staticmethod(broken)
        metadata = self.metadata()
        await openclaw_pipe._chain_stale_send(metadata, self.emit)
        self.assertEqual(metadata["user_message"]["parentId"], "a1")
        self.assertEqual(self.events, [])


class TurnChecksItsMessageTests(unittest.IsolatedAsyncioTestCase):
    """A user's request checks its message before anything is sent; a carried send (a retry, an adopted
    run's continuation) is no new message and does not."""

    async def _prepare(self, send_texts=None):
        calls = []

        async def emitter(event):
            pass

        async def get_conn(valves_getter):
            raise openclaw_pipe.GatewayError("stop at the connection")

        async def chain(metadata, emit):
            calls.append((metadata.get("user_message_id"), emit))

        metadata = {"chat_id": CHAT, "user_id": "u1", "user_message_id": "u2", "message_id": "a2"}
        turn = openclaw_pipe._PipeTurn(
            openclaw_pipe.Pipe(), {"model": "openclaw_gateway.main",
                                   "messages": [{"role": "user", "content": "hi"}]}, emitter, None, None,
            metadata, None, None, None, "", send_texts, None)
        with mock.patch("openclaw_pipe._chain_stale_send", chain), \
                mock.patch("openclaw_pipe._user_turn_meta", mock.AsyncMock(return_value={})), \
                mock.patch("openclaw_pipe._get_gateway_connection", get_conn), \
                mock.patch("openclaw_pipe._start_file_server", lambda: None), \
                mock.patch("openclaw_pipe._ensure_orphan_reconcile", lambda *a: None):
            [_ async for _ in turn.prepare()]
        return calls, emitter

    async def test_a_users_request_checks_its_message(self):
        calls, emitter = await self._prepare()
        self.assertEqual(calls, [("u2", emitter)])

    async def test_a_carried_send_does_not(self):
        calls, _ = await self._prepare(send_texts=["again"])
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
