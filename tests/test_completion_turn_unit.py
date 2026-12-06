"""ELI-605: a background task's completion turn (image_generate) is saved whole.

The Gateway starts a run named `<tool>:tool:<id>:ok` when a generated image is ready. Its transcript:
the host's delivery-mirror message with the image, the agent's text before a tool call ("Check
quickly."), the tool call, then the closing `cli-assistant:` message holding the final text, which
claude-cli did not also import as a message of its own. Rebuilt from that transcript, the reply
kept the first text only: the closer was dropped because the run "carried text", and the image was
not found because the mirror message's key is not `<run>:assistant-media`
(chat 1c04a4d9, message 31257e50, 2026-12-05)."""
import types
import unittest
from unittest import mock

import test_pipe_unit  # noqa: F401  (installs the module stubs openclaw_pipe needs)
from test_pipe_unit import _delta, _TurnWriterCase

import openclaw_pipe
from openclaw_pipe import _history_image_blocks_for_run, _history_renderer, _history_run_messages

RUN = "image_generate:tool:image_generate:6c7b4fb5-2fd4-4314-b947-f927de255588:ok"
PREVIOUS = "msg-1c04a4d9-f663-4fbb-a5d5-ff46346faf9f-bfc020e8-956b-45ce-bad3-227220d8b462-1796472664.6365867"
IMAGE = {"type": "image", "artifactId": "artifact_managed_image_ba30e50c",
         "url": "/api/chat/media/outgoing/agent%3Amain%3Aopenwebui-u1-c1/ba30e50c/full",
         "alt": "bride-groom.png", "mimeType": "image/png", "width": 1254, "height": 1254}
FINAL = "התמונה למעלה: אורטל בתור כלה עם הינומה וזר, ואתה בתור חתן."
IMPORTED = {"importedFrom": "claude-cli"}


def completion_history():
    """The shape the Gateway stored for that run (chat.history of the real session, shortened)."""
    return {"messages": [
        {"role": "assistant", "content": [{"type": "text", "text": "The picture is being prepared."}],
         "idempotencyKey": f"cli-assistant:{PREVIOUS}", "__openclaw": {"runId": PREVIOUS}},
        {"role": "assistant", "content": [IMAGE], "provider": "openclaw", "model": "delivery-mirror",
         "idempotencyKey": f"{RUN}:agent-loop:generated-media-host-transcript"},
        {"role": "assistant", "content": [{"type": "text", "text": "Check quickly."}],
         "stopReason": "tool_use", "__openclaw": IMPORTED},
        {"role": "assistant", "stopReason": "tool_use", "__openclaw": IMPORTED, "content": [
            {"type": "toolcall", "id": "toolu_1", "name": "view_image", "arguments": {"path": "/x.png"}},
            {"type": "tool_result", "tool_use_id": "toolu_1", "name": "view_image",
             "content": [{"type": "text", "text": "Loaded 1 image"}]}]},
        {"role": "assistant", "stopReason": "end_turn", "__openclaw": IMPORTED,
         "content": [{"type": "thinking", "thinking": "The frame has rounded corners."}]},
        {"role": "assistant", "content": [{"type": "text", "text": FINAL}], "stopReason": "stop",
         "idempotencyKey": f"cli-assistant:{RUN}", "__openclaw": {"runId": RUN}},
    ]}


class CompletionTranscriptTests(unittest.TestCase):

    def test_the_closers_text_that_no_message_of_the_run_said_is_kept(self):
        r = _history_renderer(_history_run_messages(completion_history(), RUN))
        self.assertEqual(r.text, f"Check quickly.\n\n{FINAL}")
        self.assertEqual([i["type"] for i in r.output],
                         ["message", "function_call", "function_call_output", "message"])

    def test_a_closer_that_repeats_the_runs_text_is_still_not_shown_twice(self):
        for closer in ("Check quickly.\n\nUSER-DONE", "USER-DONE"):
            with self.subTest(closer=closer):
                messages = [
                    {"role": "assistant", "__openclaw": IMPORTED, "content": [{"type": "text", "text": "Check quickly."}]},
                    {"role": "assistant", "__openclaw": IMPORTED, "content": [
                        {"type": "toolcall", "id": "t1", "name": "Bash", "arguments": {"command": "x"}},
                        {"type": "tool_result", "tool_use_id": "t1", "name": "Bash",
                         "content": [{"type": "text", "text": "ok"}]}]},
                    {"role": "assistant", "__openclaw": IMPORTED, "content": [{"type": "text", "text": "USER-DONE"}]},
                    {"role": "assistant", "idempotencyKey": "cli-assistant:r1", "content": [{"type": "text", "text": closer}]}]
                self.assertEqual(_history_renderer(messages).text, "Check quickly.\n\nUSER-DONE")

    def test_adjacent_text_messages_are_not_repeated_by_a_closer_that_joins_them_with_a_newline(self):
        # CodeRabbit on #463: the parser joins two adjacent messages with no separator ("First.Second."), the
        # Gateway's closer with the boundary newlines; they must count as the same text.
        messages = [
            {"role": "assistant", "__openclaw": IMPORTED, "content": [{"type": "text", "text": "First."}]},
            {"role": "assistant", "__openclaw": IMPORTED, "content": [{"type": "text", "text": "Second."}]},
            {"role": "assistant", "idempotencyKey": "cli-assistant:r1",
             "content": [{"type": "text", "text": "First.\n\nSecond."}]}]
        text = _history_renderer(messages).text
        self.assertEqual(text.count("First."), 1, text)
        self.assertEqual(text.count("Second."), 1, text)

    def test_a_steered_runs_closer_is_compared_with_its_own_runs_text_not_an_earlier_runs(self):
        # CodeRabbit on #463: a recovered earlier run's text is in the reply too; the closer of the steered run
        # ("Steered reply." + its answer) repeats only the steered run's text, so it must not be shown again.
        messages = [
            {"role": "assistant", "idempotencyKey": "cli-assistant:r0", "__openclaw": {"runId": "r0"},
             "content": [{"type": "text", "text": "Earlier answer."}]},
            {"role": "assistant", "__openclaw": IMPORTED, "content": [{"type": "text", "text": "Steered reply."}]},
            {"role": "assistant", "__openclaw": IMPORTED, "content": [{"type": "text", "text": "Answer to the steer."}]},
            {"role": "assistant", "idempotencyKey": "cli-assistant:r1", "__openclaw": {"runId": "r1"},
             "content": [{"type": "text", "text": "Steered reply.\n\nAnswer to the steer."}]}]
        text = _history_renderer(messages).text
        self.assertEqual(text.count("Steered reply."), 1, text)
        self.assertEqual(text.count("Answer to the steer."), 1, text)
        self.assertEqual(text.count("Earlier answer."), 1, text)

    def test_the_host_delivered_image_is_the_runs(self):
        self.assertEqual(_history_image_blocks_for_run(completion_history(), RUN), [IMAGE])

    def test_another_runs_mirror_message_is_not(self):
        other = RUN.replace("6c7b4fb5", "00000000")
        self.assertEqual(_history_image_blocks_for_run(completion_history(), other), [])


class CompletionWriterTests(_TurnWriterCase):
    """The writer that ends the turn saves the text, the card and the image in the chat."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.conn.session_history = mock.AsyncMock(return_value=completion_history())
        self.shown = []

        async def images_text(blocks, **kwargs):
            self.shown.append((list(blocks), kwargs.get("chat_id")))
            return "![bride-groom.png](/api/v1/files/f1/content)" if blocks else ""
        p = mock.patch.object(openclaw_pipe, "_gateway_images_text", images_text)
        p.start()
        self.addCleanup(p.stop)

    async def test_the_saved_reply_has_every_segment_and_the_image(self):
        w = self.writer(run=RUN)
        await w.open()
        await w.feed(_delta("Check quickly."))
        await w.finalize()
        saved = self.owui.msgs()["m1"]
        self.assertIn("Check quickly.", saved["content"])
        self.assertIn(FINAL, saved["content"])
        self.assertIn("/api/v1/files/f1/content", saved["content"])
        self.assertEqual(self.shown, [([IMAGE], self.CHAT)], "uploaded into the chat the reply is saved in")
        self.assertEqual(sum(i.get("type") == "function_call" for i in saved["output"]), 1)
