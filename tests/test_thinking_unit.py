#!/usr/bin/env python3
"""Unit tests for the thinking level (ELI-85): the levels, the clamp, the
Gateway's rejection and the `thinking_default` dropdown, on the built Pipe."""

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT = ROOT / "openclaw_pipe.py"

# This suite needs the real pydantic (create_model, model_json_schema);
# conftest.py imports it first. On CI a miss must fail, not skip.
try:
    from pydantic import create_model as _require_real_pydantic  # noqa: F401
except ImportError as exc:  # pragma: no cover - environment guard
    _reason = f"this suite needs the real pydantic, got: {exc}"
    if os.environ.get("CI"):
        raise RuntimeError(f"CI installs pydantic, so this is a bug: {_reason}")
    import pytest
    pytest.skip(_reason, allow_module_level=True)


def load(state_dir):
    """Import the built Pipe fresh with OPENCLAW_BRIDGE_STATE_DIR set (the
    dropdown is baked in at import). Tests restore it (`_StateDirCase`)."""
    os.environ["OPENCLAW_BRIDGE_STATE_DIR"] = str(state_dir)
    spec = importlib.util.spec_from_file_location("owui_thinking_test", ARTIFACT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod




class _StateDirCase(unittest.TestCase):
    def setUp(self):
        before = os.environ.get("OPENCLAW_BRIDGE_STATE_DIR")

        def restore():
            if before is None:
                os.environ.pop("OPENCLAW_BRIDGE_STATE_DIR", None)
            else:
                os.environ["OPENCLAW_BRIDGE_STATE_DIR"] = before
        self.addCleanup(restore)
        self.mod = self._load()

    def _load(self, cache=None):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        if cache is not None:
            (Path(td.name) / "thinking-ladders.json").write_text(cache)
        return load(td.name)


class LadderCacheTests(_StateDirCase):
    """ELI-652: the cache holds each model's ladder as the Gateway listed it; no union over models."""

    def test_a_ladder_is_kept_per_model_in_the_gateways_order(self):
        self.assertTrue(self.mod._record_thinking_ladder(["low", "ultra", "medium"], model_key="x/y"))
        self.assertEqual(self.mod._read_model_thinking_ladder("x/y"), ["low", "ultra", "medium"])
        cache = json.loads((Path(os.environ["OPENCLAW_BRIDGE_STATE_DIR"]) / "thinking-ladders.json").read_text())
        self.assertNotIn("levels", cache)

    def test_a_cache_that_is_not_an_object_is_unknown_and_replaced_by_a_write(self):
        """CodeRabbit (#388): valid JSON of another shape must not break a read."""
        for text in ('["low", "high"]', '"low"', "7", "true"):
            mod = self._load(text)
            self.assertIsNone(mod._read_model_thinking_ladder("anthropic/claude-opus-5-5"), text)
            self.assertTrue(mod._record_thinking_ladder(["low"], model_key="anthropic/claude-opus-5-5"))
            self.assertEqual(mod._read_model_thinking_ladder("anthropic/claude-opus-5-5"), ["low"])

    def test_no_local_level_list_or_alias_is_left(self):
        for name in ("LEVEL_RANKS", "LEVEL_SENT_AS", "FALLBACK_LEVELS", "_thinking_default_levels",
                     "clamp_to_ladder"):
            self.assertFalse(hasattr(self.mod, name), name)


class NormalizeTests(_StateDirCase):
    """Advanced Params' Reasoning Effort is free text."""

    def test_case_and_spaces_are_ignored(self):
        self.assertEqual(self.mod.normalize_thinking_level(" XHigh "), "xhigh")

    def test_ultra_is_sent_as_ultra(self):
        self.assertEqual(self.mod.normalize_thinking_level("Ultra"), "ultra")

    def test_empty_and_default_mean_no_level(self):
        for value in (None, "", "  ", "default", "Default"):
            with self.subTest(value=value):
                self.assertIsNone(self.mod.normalize_thinking_level(value))


class FitTests(_StateDirCase):
    LADDER = ["off", "minimal", "low", "medium", "high"]

    def test_an_offered_level_passes_through(self):
        f = self.mod.fit_to_ladder
        self.assertEqual(f("medium", self.LADDER), ("medium", None))
        self.assertEqual(f("default", self.LADDER), (None, None))
        self.assertEqual(f("", self.LADDER), (None, None))
        self.assertEqual(f("ultra", ["low", "ultra"]), ("ultra", None))

    def test_a_level_not_offered_is_not_sent_or_replaced_and_says_so(self):
        for level, ladder in (("max", self.LADDER), ("xhigh", ["off"]), ("low", ["medium", "high"]),
                              ("nonsense", self.LADDER), ("high", [])):
            got, note = self.mod.fit_to_ladder(level, ladder)
            self.assertIsNone(got, level)
            self.assertIn(repr(level), note)

    def test_an_unknown_ladder_passes_the_request_through(self):
        self.assertEqual(self.mod.fit_to_ladder("high", None), ("high", None))


class RejectionTests(_StateDirCase):
    def test_the_real_wording_yields_level_model_and_ladder(self):
        self.assertEqual(
            self.mod.parse_thinking_rejection(
                'Thinking level "high" is not supported for claude-cli/claude-opus-5. Use one of: off.'),
            {"level": "high", "model": "claude-cli/claude-opus-5", "levels": ["off"]})

    def test_ladder_labels(self):
        p = self.mod.parse_thinking_rejection
        # The binary profile labels `low` as "on" (buildBinaryThinkingProfile).
        self.assertEqual(p('Thinking level "max" is not supported for anthropic/claude-sonnet-5.'
                           ' Use one of: off, on.')["levels"], ["off", "low"])
        self.assertEqual(p('Thinking level "ultra" is not supported for x/y.'
                           ' Use one of: high, off, medium.')["levels"], ["high", "off", "medium"])
        self.assertEqual(p('Thinking level "max" is not supported for x/y.'
                           ' Use one of: Off, High.')["levels"], ["off", "high"])
        self.assertEqual(p('Thinking level "max" is not supported for x/y. Use one of: off, low.'
                           ' Pick another level and try again.')["levels"], ["off", "low"])
        self.assertEqual(p('Thinking level "max" is not supported for x/y.'
                           ' Use one of: off, off.')["levels"], ["off"])

    def test_a_level_the_pipe_has_never_seen_is_kept_as_listed(self):
        # ELI-652: the Gateway's ids, not a local list.
        parsed = self.mod.parse_thinking_rejection(
            'Thinking level "max" is not supported for x/y. Use one of: turbo.')
        self.assertEqual(parsed["levels"], ["turbo"])

    def test_not_a_rejection(self):
        for text in (
            "Let me think about supported levels here.",
            "high is not supported in this context, unrelated to models.",
            # A model ref never contains a space.
            'Thinking level "high" is not supported for some models. Use one of: off.',
            'Thinking level "high" is not supported for x/y.',   # no ladder clause
            'is not supported for x/y. Use one of: off.',        # no head
            '',
            None,
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.mod.parse_thinking_rejection(text))


if __name__ == "__main__":
    unittest.main()
