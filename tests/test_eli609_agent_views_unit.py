"""ELI-609: exec and the other tools Open WebUI has an agent view for show as its own views.

Open WebUI (0.13.5 and 0.14.0, `agentViews.ts`) draws a `function_call` that carries
`provider_data` in the ACP shape (`kind` and `rawInput`) as what it did: a command as `$ command`
and its output in a scrollable code block, a read, a search, a web search or a fetch with its
output in one. Without it a card's result is unbounded text. Such a card's header is Open
WebUI's own ("Ran df -h", in the user's language); the Pipe's labels stay on it, for a group's
header and for Open WebUI before 0.13.4, which has no agent views."""
import json
import unittest

import test_pipe_unit  # noqa: F401  (installs the module stubs openclaw_pipe needs)

import openclaw_pipe as ocp


def _feed(lang, name, args, result="ok", failed=False):
    r = ocp._TurnRenderer(lang)
    events = []
    for data in ({"phase": "start", "name": name, "toolCallId": "t1", "args": args},
                 {"phase": "result", "name": name, "toolCallId": "t1", "args": args, "result": result,
                  "isError": failed}):
        events += [e for e in r.feed({"stream": "tool", "data": data}) if e]
    cards = [e["item"] for e in events if isinstance(e, dict) and (e.get("item") or {}).get("type") == "function_call"]
    saved = [i for i in r.output if i.get("type") == "function_call"]
    return cards, saved


class AgentViewDataTests(unittest.TestCase):
    def test_exec_is_a_command(self):
        self.assertEqual(ocp._agent_view_data("exec", json.dumps({"command": "df -h", "title": "Disk"})),
                         {"kind": "execute", "rawInput": {"command": "df -h"}})

    def test_claude_codes_bash_is_a_command(self):
        self.assertEqual(ocp._agent_view_data("Bash", json.dumps({"command": "ls"})),
                         {"kind": "execute", "rawInput": {"command": "ls"}})

    def test_a_read_names_its_file(self):
        self.assertEqual(ocp._agent_view_data("read", json.dumps({"path": "/a/b.py"})),
                         {"kind": "read", "rawInput": {"path": "/a/b.py"}})
        self.assertEqual(ocp._agent_view_data("Read", json.dumps({"file_path": "/a/c.py"})),
                         {"kind": "read", "rawInput": {"path": "/a/c.py"}})

    def test_a_search_names_its_pattern(self):
        self.assertEqual(ocp._agent_view_data("Grep", json.dumps({"pattern": "TODO"})),
                         {"kind": "search", "rawInput": {"pattern": "TODO"}})

    def test_web_search_and_fetch(self):
        self.assertEqual(ocp._agent_view_data("web_search", json.dumps({"query": "tel aviv weather"})),
                         {"kind": "fetch", "rawInput": {"query": "tel aviv weather"}})
        self.assertEqual(ocp._agent_view_data("web_fetch", json.dumps({"url": "https://example.com"})),
                         {"kind": "fetch", "rawInput": {"url": "https://example.com"}})

    def test_a_tool_with_no_view_or_no_argument_has_none(self):
        self.assertIsNone(ocp._agent_view_data("ToolSearch", "{}"))
        self.assertIsNone(ocp._agent_view_data("exec", "{}"))
        self.assertIsNone(ocp._agent_view_data("exec", json.dumps({"command": "  "})))
        self.assertIsNone(ocp._agent_view_data("exec", "not json"))


class AgentViewCardTests(unittest.TestCase):
    def test_an_exec_card_carries_its_view(self):
        cards, saved = _feed("en", "exec", {"command": "df -h", "title": "Disk"})
        want = {"kind": "execute", "rawInput": {"command": "df -h"}}
        self.assertEqual(cards[0]["provider_data"], want)
        self.assertEqual(saved[0]["provider_data"], want)
        self.assertEqual(cards[0]["name"], "exec")

    def test_a_hebrew_exec_card_keeps_its_labels(self):
        cards, _ = _feed("he", "exec", {"command": "df -h", "title": "Disk"})
        self.assertEqual(cards[0]["display_labels"]["completed"], "הריץ פקודה")

    def test_a_failed_exec_card_keeps_its_view(self):
        cards, _ = _feed("en", "exec", {"command": "false"}, result="boom", failed=True)
        failed = [c for c in cards if c.get("status") == "failed"]
        self.assertTrue(failed)
        self.assertEqual(failed[-1]["provider_data"]["rawInput"]["command"], "false")

    def test_a_card_with_no_view_stays_as_it_was(self):
        cards, _ = _feed("he", "ToolSearch", {})
        self.assertNotIn("provider_data", cards[0])
        self.assertEqual(cards[0]["display_labels"]["completed"], "מצא כלי")

    def test_a_long_command_is_shown_whole(self):
        command = "echo " + "x" * 5000
        cards, _ = _feed("en", "exec", {"command": command})
        self.assertEqual(cards[0]["provider_data"]["rawInput"]["command"], command)

    def test_a_rebuilt_reply_carries_the_view_too(self):
        msgs = [{"role": "assistant", "content": [
            {"type": "toolcall", "id": "t1", "name": "exec", "arguments": {"command": "uptime"}},
            {"type": "tool_result", "tool_use_id": "t1", "name": "exec", "content": [{"type": "text", "text": "up"}]}]}]
        cards = [i for i in ocp._history_renderer(msgs, "en").output if i.get("type") == "function_call"]
        self.assertEqual(cards[0]["provider_data"], {"kind": "execute", "rawInput": {"command": "uptime"}})


if __name__ == "__main__":
    unittest.main()
