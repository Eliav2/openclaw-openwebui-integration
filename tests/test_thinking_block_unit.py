"""ELI-588: the model's thinking shows as Open WebUI's own collapsible "Thought for N seconds" block.

The Gateway sends `thinking` events ({text, delta, isReasoningSnapshot}) when the claude process is started with
`--thinking-display summarized`; without it they carry only `progressTokens`. The renderer turns the text into a
Responses `reasoning` item (Open WebUI draws it as a `<details type="reasoning">` block, open while it streams)
for the owner's chats only (`SHOW_THINKING` valve, `OWNER_USERS`). The thinking text is never part of the reply
text and never in the Pipe's logs."""
import asyncio
import unittest
from unittest import mock

import conftest  # noqa: F401  (imports real pydantic before the stubs can shadow it)

from _test_stubs import install_stubs  # noqa: E402

install_stubs()

import openclaw_pipe as ocp  # noqa: E402

SECRET = "the memory file says the vault code is 4711"
SESSION = "agent:main:openwebui-2d206eab-acac-4945-bd2f-7e8b6365de8c-chat-1"


def thinking(text, snapshot=True, delta=None):
    return {"runId": "run-1", "stream": "thinking",
            "data": {"text": text, "delta": delta if delta is not None else text, **({"isReasoningSnapshot": True} if snapshot else {})}}


def reasoning_items(r):
    return [i for i in r.output if i.get("type") == "reasoning"]


def shown(show=True):
    r = ocp._TurnRenderer()
    r.show_thinking = show
    return r


class ThinkingRendererTests(unittest.TestCase):

    def test_nothing_is_shown_unless_the_turn_may_show_thinking(self):
        r = shown(False)
        self.assertEqual([e for e in r.feed(thinking("Let me think")) if e], [])
        self.assertEqual(r.output, [])

    def test_the_default_renderer_shows_nothing(self):
        r = ocp._TurnRenderer()
        r.feed(thinking("Let me think"))
        self.assertEqual(r.output, [])

    def test_a_snapshot_becomes_one_open_reasoning_item_that_grows_in_place(self):
        r = shown()
        [first] = [e for e in r.feed(thinking("Let me")) if e]
        self.assertEqual(first["type"], "response.output_item.added")
        item = first["item"]
        self.assertEqual(item["type"], "reasoning")
        self.assertEqual(item["status"], "in_progress")
        self.assertEqual(item["summary"], [{"type": "summary_text", "text": "Let me"}])
        [second] = [e for e in r.feed(thinking("Let me think about it")) if e]
        self.assertEqual(second["item"]["id"], item["id"], "the same item, replaced by id")
        self.assertEqual(second["item"]["summary"][0]["text"], "Let me think about it")
        self.assertEqual(len(reasoning_items(r)), 1)

    def test_progress_only_events_show_nothing(self):
        r = shown()
        r.feed({"runId": "run-1", "stream": "thinking", "data": {"progressTokens": 120}})
        self.assertEqual(r.output, [])

    def test_the_thinking_is_before_the_answer_and_not_part_of_it(self):
        r = shown()
        r.feed(thinking("Let me think"))
        r.feed({"stream": "assistant", "data": {"delta": "42"}})
        self.assertEqual([i["type"] for i in r.output], ["reasoning", "message"])
        self.assertEqual(r.text, "42")
        self.assertEqual(r.visible_text, "42")

    def test_the_answer_closes_the_block_with_its_duration(self):
        r = shown()
        with mock.patch.object(ocp.time, "monotonic", side_effect=[100.0, 107.4, 107.4, 107.4]):
            r.feed(thinking("Let me think"))
            events = r.feed({"stream": "assistant", "data": {"delta": "42"}})
        closed = [e for e in events if isinstance(e, dict)]
        self.assertEqual(len(closed), 1, "the closing is a live event for the stream")
        item = closed[0]["item"]
        self.assertEqual((item["type"], item["status"], item["duration"]), ("reasoning", "completed", 7))
        self.assertEqual(reasoning_items(r)[0]["status"], "completed")

    def test_a_tool_call_closes_the_block_and_a_later_thinking_is_a_new_one(self):
        r = shown()
        r.feed(thinking("First I look at the file"))
        r.feed({"stream": "tool", "data": {"phase": "start", "name": "read", "toolCallId": "t1", "args": {}}})
        self.assertEqual(reasoning_items(r)[0]["status"], "completed")
        # A new assistant message after the tool: the thinking text starts over.
        r.feed(thinking("Now the answer"))
        items = reasoning_items(r)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1]["summary"][0]["text"], "Now the answer")
        self.assertNotEqual(items[0]["id"], items[1]["id"])

    def test_finished_output_closes_an_open_block(self):
        r = shown()
        r.feed(thinking("Let me think"))
        out = r.finished_output()
        [item] = [i for i in out if i["type"] == "reasoning"]
        self.assertEqual(item["status"], "completed")
        self.assertIsInstance(item["duration"], int)

    def test_a_delta_only_event_extends_the_text(self):
        r = shown()
        r.feed(thinking("Let me", snapshot=False))
        r.feed(thinking("", snapshot=False, delta=" think"))
        self.assertEqual(reasoning_items(r)[0]["summary"][0]["text"], "Let me think")

    def test_the_thinking_text_is_never_logged(self):
        r = shown()
        logged = []
        with mock.patch.object(ocp, "pipe_log", side_effect=lambda *a, **k: logged.append(" ".join(map(str, a)))):
            r.feed(thinking(SECRET))
            r.feed({"stream": "assistant", "data": {"delta": "ok"}})
            r.finished_output()
        self.assertFalse([l for l in logged if SECRET in l], logged)


class ThinkingVisibleTests(unittest.IsolatedAsyncioTestCase):
    """Who sees it: the SHOW_THINKING valve, and only the owners (OWNER_USERS), never everyone when that is empty."""

    def valves(self, show=True):
        return mock.Mock(SHOW_THINKING=show)

    async def visible(self, *, owners, valves=None, session=SESSION):
        async def setting(_conn):
            return owners
        with mock.patch.object(ocp, "_owner_users_setting", setting):
            return await ocp._thinking_visible(object(), session, valves or self.valves())

    async def test_the_owner_sees_it(self):
        self.assertTrue(await self.visible(owners="2d206eab-acac-4945-bd2f-7e8b6365de8c"))

    async def test_another_user_does_not(self):
        self.assertFalse(await self.visible(owners="someone-else"))

    async def test_no_owner_list_does_not_make_everyone_an_owner_here(self):
        self.assertFalse(await self.visible(owners=""))

    async def test_an_unreadable_list_is_off(self):
        self.assertFalse(await self.visible(owners=None))

    async def test_the_valve_turns_it_off_for_the_owner_too(self):
        self.assertFalse(await self.visible(owners="2d206eab-acac-4945-bd2f-7e8b6365de8c", valves=self.valves(False)))

    async def test_a_channel_thread_never(self):
        self.assertFalse(await self.visible(owners="2d206eab-acac-4945-bd2f-7e8b6365de8c",
                                            session="agent:main:openwebui:channel:abc:thread:t1"))

    async def test_the_owner_list_is_read_once_so_a_change_between_reads_cannot_show_it_to_everyone(self):
        reads = iter(["someone-else", ""])   # the second read of the old code saw an empty list: "everyone"

        async def setting(_conn):
            return next(reads, "")
        with mock.patch.object(ocp, "_owner_users_setting", setting):
            self.assertFalse(await ocp._thinking_visible(object(), SESSION, self.valves()))


class ThinkingSurvivesTheTranscriptRebuildTests(unittest.TestCase):
    """The turn writer's end rebuilds the reply from the Gateway's transcript where it covers the run. The
    transcript is not where the thinking block came from (and it must not be: the rebuild renderer never
    shows thinking), so the streamed block has to be carried into the rebuilt reply, in front of what the
    answer or tool call that followed it (CodeRabbit on #455)."""
    RUN = "run-1"

    def writer(self, streamed):
        return mock.Mock(steered_into=None, runs=[self.RUN], run_id=self.RUN, run_started={},
                         run_marks=[(self.RUN, 0, 0)], renderer=streamed, shown={}, message_id="msg-1",
                         lang="en")

    def span(self, *blocks):
        return [{"role": "assistant", "content": list(blocks)}]

    def rebuild(self, streamed, span):
        with mock.patch.object(ocp, "_history_span_messages", return_value=span):
            return ocp._TurnWriter._from_transcript(self.writer(streamed), {"messages": span})

    def streamed_thought_then_answer(self):
        r = shown()
        r.feed(thinking("weighing the options"))
        r.feed({"runId": self.RUN, "stream": "assistant", "data": {"delta": "Take the ferry.", "text": "Take the ferry."}})
        r.flush()
        return r

    def test_the_streamed_block_is_in_the_rebuilt_reply_before_the_answer(self):
        rebuilt = self.rebuild(self.streamed_thought_then_answer(),
                               self.span({"type": "text", "text": "Take the ferry."}))
        kinds = [i.get("type") for i in rebuilt.finished_output()]
        self.assertEqual(kinds, ["reasoning", "message"], kinds)
        self.assertEqual(rebuilt.visible_text.strip(), "Take the ferry.")

    def test_the_carried_block_is_closed_and_unchanged(self):
        streamed = self.streamed_thought_then_answer()
        original = [i for i in streamed.output if i.get("type") == "reasoning"][0]
        rebuilt = self.rebuild(streamed, self.span({"type": "text", "text": "Take the ferry."}))
        carried = reasoning_items(rebuilt) if rebuilt.output else []
        self.assertEqual(len(carried), 1)
        self.assertEqual(carried[0]["id"], original["id"])
        self.assertEqual(carried[0]["status"], "completed")

    def test_a_reply_that_streamed_no_thinking_gains_none(self):
        r = ocp._TurnRenderer()
        r.feed({"runId": self.RUN, "stream": "assistant", "data": {"delta": "Take the ferry.", "text": "Take the ferry."}})
        r.flush()
        rebuilt = self.rebuild(r, self.span({"type": "text", "text": "Take the ferry."}))
        self.assertEqual([i.get("type") for i in rebuilt.finished_output()], ["message"])

    def test_blocks_around_a_tool_call_keep_their_places(self):
        def r(i):
            return {"type": "reasoning", "id": f"rs_{i}", "status": "completed", "summary": []}
        call = {"type": "function_call", "id": "call_1"}
        answer = {"type": "message", "id": "m1"}
        merged = ocp._carry_reasoning([r(1), call, r(2), answer], [dict(call), dict(answer)])
        self.assertEqual([i["id"] for i in merged], ["rs_1", "call_1", "rs_2", "m1"])
        self.assertEqual([i["id"] for i in ocp._carry_reasoning([], [dict(call)])], ["call_1"])


class StopMidThinkingTests(unittest.TestCase):
    """Stop while the model thinks: Open WebUI's cancel save leaves the reasoning item `incomplete` (or
    `in_progress`), and the Pipe's own close must finish it, as it does a tool card, not leave it to the
    "Stopped." text that lands after."""

    def test_a_stopped_open_block_is_closed_with_the_cards(self):
        for status in ("incomplete", "in_progress"):
            output = [{"type": "reasoning", "id": "rs_1", "status": status, "duration": 2,
                       "summary": [{"type": "summary_text", "text": "weighing"}]}]
            self.assertTrue(ocp._close_stopped_cards(output, "en"), status)
            self.assertEqual(output[0]["status"], "completed", status)
            self.assertEqual(output[0]["duration"], 2)
            self.assertEqual(output[0]["summary"][0]["text"], "weighing")

    def test_a_finished_block_is_left_alone(self):
        output = [{"type": "reasoning", "id": "rs_1", "status": "completed", "duration": 2, "summary": []}]
        self.assertFalse(ocp._close_stopped_cards(output, "en"))


if __name__ == "__main__":
    unittest.main()
