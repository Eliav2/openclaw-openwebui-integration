"""The route probe reads the model actually reported by session_status."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "e2e"))
import fake_llm  # noqa: E402


def route(*results):
    return fake_llm.plan_reply({"messages": [
        {"role": "user", "content": "Use session_status and answer with only the exact model line."},
        *({"role": "tool", "content": text} for text in results),
    ]})["text"]


def test_model_field_not_the_whole_status_or_deferred_tool_envelope():
    line = "🧠 Model: fake/e2e-default · 🔑 Auth: synthetic"
    assert route(line) == "Model: fake/e2e-default"
    wrapped = json.dumps({"result": {"content": [{"type": "text", "text": "Version\n" + line + "\nContext"}]}})
    assert route(wrapped) == "Model: fake/e2e-default"


def test_wrong_missing_and_ambiguous_model_never_echo_expected_route():
    assert route("Model: other/model · config primary fake/e2e-default") == "Model: other/model"
    assert route("Missing: fake/e2e-default") == "E2E_NO_MODEL_LINE"
    assert route("Model: fake/e2e-default", "Model: other/model") == "E2E_NO_MODEL_LINE"
