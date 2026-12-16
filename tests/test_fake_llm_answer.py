"""The scripted model's echo of an ask-user answer does not depend on where the Gateway puts its runtime-context message (compat watch #487).

Up to OpenClaw 2026.12.11 the per-turn `OpenClaw runtime context ...` carrier is a user message AFTER the person's; from 2026.12.12 it comes BEFORE it. The echo
(`E2E_ANSWERED <answer> E2E_ANSWER_END`) used to take the first user message of the turn and so echoed the context block.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "e2e"))
import fake_llm  # noqa: E402

CTX = {"role": "user", "content": 'OpenClaw runtime context:\nFor this turn only, reapply the nearest preceding full "This turn only:" through "End turn instructions." block.\nEnd OpenClaw runtime context.'}
ME = {"role": "user", "content": '[Wed 2026-12-16 00:35 UTC] Conversation info: ⟦openclaw:ctx⟧\n```json\n{"sender":{"id":"gateway-owner"}}\n```\n\nGreen'}
ASKED = {"role": "assistant", "content": "OpenClaw needs input:\n\nColor\nWhich color?\n1. Red\n2. Green\n3. Blue"}
FIRST = {"role": "user", "content": "E2E_WAKE_ASK"}


def echo(*turn):
    return fake_llm.plan_reply({"messages": [{"role": "system", "content": "s"}, FIRST, ASKED, *turn]})["text"]


def test_the_answer_is_echoed_with_the_context_message_after_the_users_up_to_12_11():
    assert echo(ME, CTX) == "E2E_ANSWERED Green E2E_ANSWER_END"


def test_the_answer_is_echoed_with_the_context_message_before_the_users_from_12_12():
    assert echo(CTX, ME) == "E2E_ANSWERED Green E2E_ANSWER_END"


def test_the_answer_is_echoed_without_any_context_message():
    assert echo(ME) == "E2E_ANSWERED Green E2E_ANSWER_END"


def test_the_context_message_is_recognised_and_a_person_who_mentions_it_is_not():
    assert fake_llm.is_runtime_context_message(CTX["content"])
    assert not fake_llm.is_runtime_context_message(ME["content"])
    assert not fake_llm.is_runtime_context_message("my OpenClaw runtime context is fine")


def test_a_person_whose_words_start_like_the_context_message_is_still_answered():
    """The carrier is the block that starts with the header AND ends with its footer; a person's text with only the header is an answer."""
    typed = {"role": "user", "content": "OpenClaw runtime context: Green"}
    assert not fake_llm.is_runtime_context_message(typed["content"])
    assert echo(CTX, typed) == "E2E_ANSWERED OpenClaw runtime context: Green E2E_ANSWER_END"
    assert fake_llm.is_runtime_context_message(CTX["content"] + "\n")
