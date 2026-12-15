"""The scripted model recognises a compaction's summary request in both OpenClaw wordings (compat watch #481).

Up to 2026.12.8 the Gateway's summary prompt carried "summarization"; from 2026.12.9 (openclaw/openclaw#213437) it asks `Write the context checkpoint for this session now.`
and rejects a summary that lacks one of the nine `## ` headings (summary_failed). The E2E compaction scenarios (e2e/test_browser_flows.py) depend on this.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "e2e"))
import fake_llm  # noqa: E402

OLD = [{"role": "user", "content": "Your task is a summarization of the conversation so far"}]
NEW = [{"role": "user", "content": [{"type": "text", "text": "Write the context checkpoint for this session now. It replaces the conversation above"}]}]
CHAT = [{"role": "user", "content": "hello"}]


def test_both_wordings_are_summary_requests_and_a_chat_turn_is_not():
    assert fake_llm.is_summary_request(OLD)
    assert fake_llm.is_summary_request(NEW)
    assert not fake_llm.is_summary_request(CHAT)
    assert not fake_llm.is_summary_request(None)


def test_a_marked_chat_has_its_summary_request_refused_in_both_wordings():
    for req in (OLD, NEW):
        marked = [{"role": "user", "content": "E2E_COMPACT_FAIL"}] + req
        assert fake_llm.plan_reply({"messages": marked}) == {"http_error": 400, "text": "E2E_COMPACT_REFUSED"}


def test_the_checkpoint_request_gets_every_heading_the_gateway_requires():
    text = fake_llm.plan_reply({"messages": NEW})["text"]
    headings = {line[3:] for line in text.splitlines() if line.startswith("## ")}
    assert headings == set(fake_llm.CHECKPOINT_SECTIONS)
    assert len(fake_llm.CHECKPOINT_SECTIONS) == 9


def test_an_old_wording_request_is_left_as_it_was():
    assert "## Goal" not in fake_llm.plan_reply({"messages": OLD + [{"role": "user", "content": "x"}]}).get("text", "")
