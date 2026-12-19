"""The route probe reads the model actually reported by session_status."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "e2e"))
import fake_llm  # noqa: E402

LINE = "🧠 Model: fake/e2e-default"
MISSING = "E2E_NO_MODEL_LINE"


def route(*results, name="session_status", target="session_status", result_id="call_1", duplicate=False):
    args = {} if name == "session_status" else {"id": target, "args": {}}
    call = {"id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
    return fake_llm.plan_reply({"messages": [
        {"role": "user", "content": "Use session_status and answer with only the exact model line."},
        {"role": "assistant", "tool_calls": [call, call] if duplicate else [call]},
        *({"role": "tool", "tool_call_id": result_id, "content": text} for text in results),
    ]})["text"]


def wrapped(line, name="session_status"):
    return json.dumps({"tool": {"id": "openclaw:core:" + name, "name": name, "source": "openclaw"},
                       "result": {"content": [{"type": "text", "text": "Version\n" + line + "\nContext"}]}})


def test_model_field_not_the_whole_status_or_deferred_tool_envelope():
    line = LINE + " · 🔑 Auth: synthetic"
    assert route(line) == "Model: fake/e2e-default"
    for name in ("tool_call", "dispatch_action"):
        assert route(wrapped(line), name=name) == "Model: fake/e2e-default"


def test_unrelated_read_is_not_status():
    assert route(LINE, name="read") == MISSING


def test_same_line_conflict_is_not_the_first_model():
    assert route(LINE + " · Model: wrong/model") == MISSING
    assert route(wrapped(LINE + " · Model: wrong/model"), name="dispatch_action") == MISSING


def test_require_matching_call_and_wrapper():
    assert route(LINE, result_id="orphan") == MISSING
    assert route(LINE, duplicate=True) == MISSING
    assert route(wrapped(LINE), name="tool_call", target="read") == MISSING
    assert route(wrapped(LINE, "read"), name="dispatch_action") == MISSING
    assert route(LINE, name="dispatch_action") == MISSING
    assert route(wrapped(LINE), name="read") == MISSING


def test_wrong_missing_and_ambiguous_model_never_echo_expected_route():
    assert route("Model: other/model · config primary fake/e2e-default") == "Model: other/model"
    assert route("Missing: fake/e2e-default") == MISSING
    assert route(LINE, "Model: other/model") == MISSING
    assert route(LINE + "\nModel: other/model") == MISSING
    assert route(LINE + " other/model") == MISSING
