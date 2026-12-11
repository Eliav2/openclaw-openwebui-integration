"""The E2E fake model's scenes when a message is steered into a running scene
(OpenClaw 2026.10.10: in the same request as the tool's result)."""

import importlib.util
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("fake_llm", ROOT / "e2e" / "fake_llm.py")
fake_llm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fake_llm)

SCENES = [
    {"match": "SCENE_A", "steps": [{"say": "a1", "tool": "exec"}, {"say": "a done"}]},
    {"match": "SCENE_B", "steps": [{"say": "b1", "tool": "exec"}, {"say": "b done"}]},
    {"match": "SCENE_C", "steps": [{"say": "c done"}]},
]
TOOLS = [{"function": {"name": "exec"}}]


def user(text):
    return {"role": "user", "content": text}


def call():
    return {"role": "assistant", "content": "", "tool_calls": [{"id": "x"}]}


def result():
    return {"role": "tool", "content": "ok"}


class SteeredScenes(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, fake_llm, "SCENES", fake_llm.SCENES)
        fake_llm.SCENES = SCENES

    def plan(self, *messages):
        return fake_llm.plan_reply({"messages": list(messages), "tools": TOOLS})

    def test_a_steered_scene_without_a_tool_is_answered_with_the_running_one(self):
        self.assertEqual(self.plan(user("SCENE_A"), call(), result(), user("SCENE_C"))["text"],
                         "a done\n\nc done")

    def test_a_steered_scene_s_first_tool_call_is_made(self):
        plan = self.plan(user("SCENE_A"), call(), result(), user("SCENE_B"))
        self.assertEqual((plan["text"], plan.get("tool")), ("a done\n\nb1", "exec"))

    def test_the_steered_scene_counts_only_its_own_results(self):
        plan = self.plan(user("SCENE_A"), call(), result(), user("SCENE_B"), call(), result())
        self.assertEqual((plan["text"], plan.get("tool")), ("b done", None))


class TitleRuns(unittest.TestCase):
    def test_the_pipes_title_run_is_marked_so_it_is_not_logged_as_a_chat_request(self):
        """ELI-577: it comes after every first reply; tests count what reached the model for the chat."""
        plan = fake_llm.plan_reply({"messages": [user("Create a concise title (3-5 words) with a relevant emoji "
                                                      "for this conversation.\n\nUser message: hi")], "tools": []})
        self.assertEqual((plan["text"], plan["kind"]), (fake_llm.TITLE, "title"))


class EchoOfSteeredMessages(unittest.TestCase):
    """Messages sent while a run works reach the model in one call: as separate user messages
    (OpenClaw 2026.10.10, 2026.11.5) or merged into one user message that holds each message
    after the other (2026.11.6). The scripted model answers the newest message either way."""

    def echo(self, *messages):
        return fake_llm.plan_reply({"messages": list(messages), "tools": TOOLS})["text"]

    def test_separate_user_messages_are_answered_with_the_newest_echo(self):
        self.assertEqual(self.echo(user("E2E_ECHO: A"), user("E2E_ECHO: B"), user("E2E_ECHO: C")), "C")

    def test_one_merged_user_message_is_answered_with_its_last_echo(self):
        merged = "[t] Conversation info\n\nE2E_ECHO: A [t] Conversation info\n\nE2E_ECHO: B [t] Conversation info\n\nE2E_ECHO: C"
        self.assertEqual(self.echo(user(merged)), "C")

    def test_markers_on_one_line_are_answered_one_by_one(self):
        # A merged message with no newline between the parts: each payload ends at the next marker.
        self.assertEqual(self.echo(user("E2E_ECHO: A E2E_ECHO: B")), "B")
        self.assertEqual(self.echo(user("E2E_ECHO: A E2E_ECHO: B E2E_ECHO: C")), "C")

    def test_one_echo_is_still_echoed_whole(self):
        self.assertEqual(self.echo(user("E2E_ECHO: שלום 🙂 <b>x</b>")), "שלום 🙂 <b>x</b>")


class HoldWhileWriting(unittest.TestCase):
    """E2E_HOLD_WRITE holds the run in the model's reply, not in a tool: from OpenClaw 2026.12.7
    a steered message cuts a running tool short, so only a held reply lets messages pile up."""

    def test_the_reply_holds_on_its_file_and_calls_no_tool(self):
        plan = fake_llm.plan_reply({"messages": [user("E2E_HOLD_WRITE tok123")], "tools": TOOLS})
        self.assertEqual(plan["text"], "E2E_HOLD_START E2E_HOLD_END")
        self.assertEqual(plan["hold"], fake_llm.hold_file("tok123"))
        self.assertNotIn("tool", plan)

    def test_the_messages_steered_in_after_it_are_answered_with_the_newest_echo(self):
        plan = fake_llm.plan_reply({"messages": [user("E2E_HOLD_WRITE tok123"),
                                                 {"role": "assistant", "content": "E2E_HOLD_START E2E_HOLD_END"},
                                                 user("E2E_ECHO: A"), user("E2E_ECHO: B")], "tools": TOOLS})
        self.assertEqual(plan["text"], "B")


    def test_it_waits_for_its_file_with_a_log_path_given_as_dot_slash(self):
        """e2e/start_stack.sh can pass E2E_LOG_DIR as `./e2e-logs` (#477 review)."""
        self.addCleanup(setattr, fake_llm, "LOG_PATH", fake_llm.LOG_PATH)
        fake_llm.LOG_PATH = "./e2e-logs/fake-llm.jsonl"
        polls = []
        with unittest.mock.patch.object(fake_llm.os.path, "exists", side_effect=[False, True]), \
                unittest.mock.patch.object(fake_llm.time, "sleep"):
            fake_llm._wait_for_file(fake_llm.hold_file("tok123"), lambda: polls.append(1))
        self.assertEqual(polls, [1])

    def test_it_waits_for_no_file_outside_its_log_directory(self):
        polls = []
        fake_llm._wait_for_file("/etc/../tmp/x", lambda: polls.append(1))
        self.assertEqual(polls, [])

    def test_the_notice_that_a_held_command_ended_is_answered_with_silence(self):
        notice = ("[OpenClaw exec completion]\nExec completed (fresh-tr, code 0, 1m1s):\ne2e-hold-released\n\n"
                  "If no user-facing update is needed, reply NO_REPLY only.")
        plan = fake_llm.plan_reply({"messages": [user("E2E_ECHO: A"), {"role": "assistant", "content": "A"},
                                                 user(notice)], "tools": TOOLS})
        self.assertEqual(plan["text"], "NO_REPLY")


if __name__ == "__main__":
    unittest.main()
