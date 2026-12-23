"""Hosted OpenClaw compatibility probes, replayed without starting a stack."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "e2e"), *sys.path]):
    import fake_llm
    import test_e2e as stack


class CompatibilityProbes(unittest.TestCase):
    def test_native_card_uses_the_requested_tool_even_with_direct_memory_search(self):
        plan = fake_llm.plan_reply({
            "messages": [{"role": "user", "content": "E2E_TOOL_CALL"}],
            "tools": [{"function": {"name": name}} for name in ("dispatch_action", "memory_search")],
        })
        self.assertEqual(plan, {"tool": "dispatch_action", "args": {"id": "session_status", "args": {}}})

    def window(self, line):
        with TemporaryDirectory() as directory:
            log = Path(directory) / "restart.log"
            log.write_text(line)
            return stack._met_the_preparation(stack._preparation_window(str(log), 0, 0))

    def test_startup_refusals(self):
        prefix = "[ws] ⇄ res ✗ chat.send 1ms errorCode=UNAVAILABLE errorMessage="
        self.assertEqual(self.window(prefix + "chat.send unavailable during gateway startup bytes=221"), "refused")
        self.assertEqual(self.window(prefix + "Agent main has not completed startup inspection"), "refused")

    def test_unrelated_logs_are_not_restart_coverage(self):
        line = "[ws] ⇄ res ✗ chat.send 1ms errorCode=UNAVAILABLE errorMessage=chat.send unavailable during gateway startup"
        for other in (line.replace("UNAVAILABLE", "INVALID_REQUEST"), line.replace("✗", "✓"),
                      line.replace("chat.send", "health"), line.replace("gateway startup", "maintenance")):
            self.assertIsNone(self.window(other))
