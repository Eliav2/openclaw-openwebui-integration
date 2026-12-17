"""ELI-504 follow-up: the wait of test_a_message_sent_while_the_gateway_is_down_waits_in_its_bubble_and_is_answered_there
ends only when the "Sent at" note is in the bubble.

The sequence is what the bubble showed in three passing runs (every distinct text, in order).
The old wait, `done` and the answer, is already true at its fifth text, before the note exists, so the
assertion after it failed whenever the poll landed there: four times in CI.
"""

import importlib.util
import json
import os
import shutil
import subprocess

import pytest

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "e2e", "waits.py")
_spec = importlib.util.spec_from_file_location("e2e_waits", _PATH)
waits = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(waits)

NOTE = "(Sent at 21:17, while the gateway was down. Delivered now.)"
SEEN = [
    "Thinking...",
    "Waiting for the gateway…",
    "Thinking...",
    "🧠 10/200k (0%)",
    "🧠 10/200k (0%)\n\nBROWSER_KEPT",
    "BROWSER_KEPT",
    f"{NOTE}\n\nBROWSER_KEPT",
]

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node not installed")


def _first_true(condition: str) -> int:
    """Index of the first shown text for which the predicate holds (the bubble is done from the waiting text on)."""
    script = ("const c = new Function('r', 'return ' + process.argv[1]);"
              "const seen = JSON.parse(process.argv[2]);"
              "console.log(seen.findIndex((text, i) => c({done: i >= 1, text})));")
    out = subprocess.run(["node", "-e", script, condition, json.dumps(SEEN)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return int(out.stdout)


def test_the_old_wait_is_satisfied_before_the_note_is_in_the_bubble():
    assert _first_true(waits.KEPT_ANSWER_ALONE) == 4
    assert "Sent at" not in SEEN[4]


def test_the_wait_ends_only_at_the_text_with_the_note():
    assert _first_true(waits.KEPT_ANSWER_WITH_NOTE) == len(SEEN) - 1
