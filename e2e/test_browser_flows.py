"""User flows driven through a real browser, asserting on what the user sees.

One test per flow, on the same stack as test_e2e.py (e2e/start_stack.sh: Open
WebUI + the integration + the Gateway + the scripted model in fake_llm.py).
Waits are on DOM state, never on time. A PR that adds a user flow adds its
test here (AGENTS.md). Runs on GitHub runners only, in the E2E job.

The browser helpers are the screenshot capture's (scripts/screenshots/
capture.py), so the docs images and these tests drive Open WebUI one way.
"""
from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import sys
import time
import uuid

import pytest

# Before the browser imports: the unit job collects e2e/ without Playwright.
if os.environ.get("E2E_STACK") != "1":
    pytest.skip("end-to-end stack not running (set E2E_STACK=1; see e2e/start_stack.sh)",
                allow_module_level=True)

from playwright.sync_api import sync_playwright  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "screenshots"))
import capture  # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
import card_marks  # noqa: E402
import drawer_waits  # noqa: E402
import fake_llm  # noqa: E402
import record_texts  # noqa: E402
import gateway_ctl  # noqa: E402
import waits  # noqa: E402

TURN_MS = 120_000


def _openclaw_version() -> tuple:
    """(year, month, patch) of the Gateway the stack installed, from `openclaw --version`."""
    out = subprocess.run(["openclaw", "--version"], capture_output=True, text=True, timeout=60)
    m = re.search(r"(\d{4})\.(\d{1,2})\.(\d+)", out.stdout)
    assert m, f"no version in {out.stdout!r} {out.stderr[-300:]!r}"
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


@functools.lru_cache(maxsize=1)
def _hides_cron_run_output() -> bool:
    """2026.11.5+ runs a cron job into a chat's session as a hidden automation
    run: its text never streams (embedded-agent-subscribe-EcG91LL0.mjs:816),
    only its tool events; the reply arrives whole as its `automation-result`
    message (conversation-result-CfQov6Jy.mjs)."""
    return _openclaw_version() >= (2026, 11, 5)


@pytest.fixture(scope="module")
def token():
    return capture.signin()


@pytest.fixture(scope="module")
def shared_page(token):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        pg = capture.signed_in_page(browser, token, capture.DESKTOP)
        loads = capture.SessionLoads(pg.context)
        # Before any page script, on every load (a reload too): every text
        # each reply shows, from every DOM change, so a state the user saw
        # cannot fall between two polls.
        pg.context.add_init_script(record_texts.record_texts(_owui_version()))
        pg.reload()
        pg.wait_for_selector("#chat-input", timeout=60_000)
        yield pg, loads
        browser.close()


@pytest.fixture
def page(shared_page, token):
    """The module's page, on a session that has page loads left for this test (ELI-728)."""
    pg, loads = shared_page
    loads.renew(pg, token)
    return pg


def _last_assistant_js(body: str) -> str:
    """A predicate on the last assistant message's visible text `t`."""
    return (f"() => {{ const a = {capture.LAST_ASSISTANT}; if (!a) return false; "
            f"const t = a.innerText; return {body}; }}")


# Every distinct text each assistant message shows, by message id, in order;
# each message's tool cards ({rows, running, text}) the same way; and every
# text of the Status dialog and the sub-agent drawer.


# The assistant messages on screen, oldest first: {id, text, done}. A reply is
# done for the user when Open WebUI draws its Copy button.
REPLIES = """() => [...document.querySelectorAll('.chat-assistant')].map(a => {
  const m = a.closest('[id^="message-"]');
  return {id: m ? m.id : null, text: a.innerText.trim(),
          done: !!(m && m.querySelector('button[aria-label="Copy"]'))};
})"""
STOP_GONE = """() => !document.querySelector('button[aria-label="Stop"]')"""


def _seen(page, message_id: str | None = None) -> list:
    """The texts one reply showed (default: the last one on screen)."""
    return page.evaluate("""(id) => {
      const all = window.__seenBy || {};
      if (!id) { const a = [...document.querySelectorAll('.chat-assistant')].pop();
                 const m = a && a.closest('[id^="message-"]'); id = m && m.id; }
      return (id && all[id]) || [];
    }""", message_id)


def _replies(page) -> list:
    return page.evaluate(REPLIES)


def _reply_js(index: int, body: str) -> str:
    """A predicate on reply `index` (-1: the last): `r` is {id, text, done},
    `all` every reply."""
    return (f"() => {{ const all = ({REPLIES})(); const r = all.at({index}); "
            f"if (!r) return false; return {body}; }}")


def _tails(texts: list) -> list:
    """For a failure message: the end of each text."""
    return [t[-60:] for t in texts]


def test_send_streams_the_reply_and_keeps_it(page):
    """Send/stream: the reply shows word by word while the run goes, ends as
    the full reply with the composer ready again, and is still there after a
    reload. The scripted model sends one word a second."""
    words = " ".join(f"slow-{i}" for i in range(1, 11))
    full = f"BROWSER_STREAM {words}"
    capture.new_chat(page)
    chat_id = capture.send(page, "E2E_SLOW BROWSER_STREAM")

    try:
        capture.wait_js(page, _last_assistant_js(f"t.includes({json.dumps(full)})"),
                        "the full reply", TURN_MS)
        # The turn is over for the user: Open WebUI shows Stop while the last
        # message is not done (MessageInput.svelte `isActive`), and hides it after.
        capture.wait_js(page, STOP_GONE, "the Stop button gone (the reply is done)", TURN_MS)
    except TimeoutError as ex:
        raise AssertionError(f"{ex}; texts the reply showed: {_tails(_seen(page))}") from None
    seen = _seen(page)
    partial = [t for t in seen if "BROWSER_STREAM" in t and "slow-2" in t and "slow-10" not in t]
    assert partial, f"the reply never showed part way through; texts it showed: {_tails(seen)}"

    page.reload()
    page.wait_for_selector("#chat-input", timeout=60_000)
    assert chat_id in page.url
    capture.wait_js(page, _last_assistant_js(f"t.includes({json.dumps(full)})"),
                    "the reply after a reload", 60_000)


def _answer_question(page, marker: str, question: str, answer) -> str:
    """Ask the scripted question, wait for the card above the composer,
    answer it with `answer(page)`, and return the reply text the agent's
    answer run wrote."""
    capture.new_chat(page)
    capture.send(page, marker)
    capture.wait_js(page, f"() => document.body.innerText.includes({json.dumps(question)}) "
                          "&& !!document.querySelector('input[placeholder=\"Type your answer\"]')",
                    "the question card", TURN_MS)
    answer(page)
    capture.wait_js(page, "() => !document.querySelector('input[placeholder=\"Type your answer\"]')",
                    "the card gone after the answer", 30_000)
    capture.wait_js(page, _last_reply_done("E2E_ANSWER_END"), "the whole reply to the answer", TURN_MS)
    return page.evaluate(f"() => {capture.LAST_ASSISTANT}.innerText")


def test_a_single_select_question_is_answered_with_a_click(page):
    """The card shows the options as rows; a click answers at once and the
    agent gets the option."""
    def click_green(pg):
        pg.locator("section button", has=pg.locator("span", has_text="Green")).first.click()
    reply = _answer_question(page, "E2E_ASK_SINGLE", "Which color?", click_green)
    assert "E2E_ANSWERED" in reply and "Green" in reply.split("E2E_ANSWERED", 1)[1], reply[-200:]


def test_a_question_from_the_ask_user_tool_is_answered_in_the_card(page):
    """ELI-216: OpenClaw's ask_user tool asks through the Gateway, not the
    reply text. Its question shows as the card, and the clicked option is
    the tool's answer to the agent."""
    capture.new_chat(page)
    capture.send(page, "E2E_ASK_TOOL")
    capture.wait_js(page, "() => document.body.innerText.includes('Which database?') "
                          "&& !!document.querySelector('input[placeholder=\"Type your answer\"]')",
                    "the ask_user card", TURN_MS)
    page.locator("section button", has=page.locator("span", has_text="SQLite")).first.click()
    capture.wait_js(page, _last_reply_done("E2E_ASK_TOOL_RESULT answered Database: SQLite"),
                    "the reply with the tool's answer", TURN_MS)


def test_a_plugin_approval_is_allowed_from_the_card_and_the_tool_runs(page):
    """A plugin holds a tool call for approval: the chat shows the card with
    the plugin's title and its decisions, and "Allow once" runs the tool."""
    capture.new_chat(page)
    capture.send(page, "E2E_APPROVAL")
    capture.wait_js(page, "() => document.body.innerText.includes('E2E guarded action') "
                          "&& document.body.innerText.includes('Allow the e2e_guarded tool to run?') "
                          "&& document.body.innerText.includes('Always allow')",
                    "the approval card", TURN_MS)
    page.locator("section button", has=page.locator("span", has_text="Allow once")).first.click()
    capture.wait_js(page, _last_reply_done("E2E_APPROVAL_RESULT ran"), "the reply after the tool ran", TURN_MS)


def test_a_reload_while_a_question_waits_shows_one_card_and_the_answer_still_arrives(page):
    """Open WebUI 0.12.4 ("questions survive reconnects"): the page is
    reloaded while the ask_user question is open. The card comes back once
    (no duplicate), and the click still reaches the run."""
    capture.new_chat(page)
    chat_id = capture.send(page, "E2E_ASK_TOOL")
    card = "() => document.body.innerText.includes('Which database?') " \
           "&& !!document.querySelector('input[placeholder=\"Type your answer\"]')"
    capture.wait_js(page, card, "the ask_user card", TURN_MS)
    _reload(page)
    assert chat_id in page.url
    capture.wait_js(page, card, "the ask_user card after the reload", TURN_MS)
    page.wait_for_timeout(3_000)
    cards = page.evaluate("() => document.querySelectorAll('input[placeholder=\"Type your answer\"]').length")
    assert cards == 1, f"{cards} question cards after the reload"
    page.locator("section button", has=page.locator("span", has_text="SQLite")).first.click()
    capture.wait_js(page, _last_reply_done("E2E_ASK_TOOL_RESULT answered Database: SQLite"),
                    "the reply with the tool's answer", TURN_MS)


def _pending_ask_user(chat_id: str):
    """The chat's pending Gateway question, from `question.list`."""
    out = subprocess.run(["openclaw", "gateway", "call", "question.list", "--json", "--params", "{}"],
                         capture_output=True, text=True, timeout=90)
    assert out.returncode == 0, out.stderr[-1500:]
    listed = json.loads(out.stdout[out.stdout.find("{"):])
    return next((q for q in listed.get("questions") or []
                 if chat_id in (q.get("sessionKey") or "") and q.get("status") == "pending"), None)


def test_an_ask_user_question_asked_with_no_tab_open_shows_when_the_chat_is_opened(page):
    """ELI-216: the question comes after the tab is closed (or the phone
    sleeps). It stays pending, the card shows when the chat is opened again,
    and the answer reaches the agent."""
    capture.new_chat(page)
    chat_id = capture.send(page, "E2E_ASK_TOOL_LATER")
    capture.wait_js(page, "() => document.body.innerText.includes('E2E_ASK_SOON')",
                    "the reply before the question", TURN_MS)
    page.goto("about:blank")         # the tab is closed: no socket shows the chat
    deadline = time.time() + 60
    while not _pending_ask_user(chat_id):
        assert time.time() < deadline, \
            "the ask_user question was never pending with no tab open (ended at once, or never asked)"
        time.sleep(1)
    # Still pending a while later: nothing gave up on it with no tab open.
    page.wait_for_timeout(5_000)
    assert _pending_ask_user(chat_id), "the question was ended while no tab was open"
    page.goto(f"{capture.BASE}/c/{chat_id}")
    capture.wait_js(page, "() => document.body.innerText.includes('Which database?') "
                          "&& !!document.querySelector('input[placeholder=\"Type your answer\"]')",
                    "the ask_user card on the reopened chat", TURN_MS)
    page.locator("section button", has=page.locator("span", has_text="SQLite")).first.click()
    capture.wait_js(page, _last_reply_done("E2E_ASK_TOOL_RESULT answered Database: SQLite"),
                    "the reply with the tool's answer", TURN_MS)


def test_a_question_left_for_a_new_message_ends_its_reply(page):
    """ELI-200: with the question card open, a new message is sent instead
    of an answer. The card goes, the question stays in its reply as text,
    and that reply is finished: no "Thinking..." left on it, also after a
    reload; the new message gets its own answer."""
    capture.new_chat(page)
    capture.send(page, "E2E_ASK_SINGLE")
    capture.wait_js(page, "() => document.body.innerText.includes('Which color?') "
                          "&& !!document.querySelector('input[placeholder=\"Type your answer\"]')",
                    "the question card", TURN_MS)
    _type_and_send(page, "E2E_ECHO: BROWSER_INSTEAD_OF_ANSWER")
    _wait(page, _reply_js(-1, "all.length === 2 && all[0].done && r.done"
                              " && r.text.includes('BROWSER_INSTEAD_OF_ANSWER')"),
          "the new message's answer")
    for when in ("", " after a reload"):
        shown = page.evaluate(f"() => {_message_text_js(0)}")
        assert "Which color?" in shown, f"the question is gone from its reply{when}: {shown[-200:]!r}"
        assert "Thinking..." not in shown, f"the question's reply still says Thinking...{when}: {shown[-200:]!r}"
        if not when:
            _reload(page)
            _wait(page, _reply_js(-1, "all.length === 2 && r.done"), "both replies after a reload", 60_000)


def _secret_dialog_open(page) -> None:
    # Open WebUI masks the field with a `password` class (CSS text-security), not type=password.
    capture.wait_js(page, "() => document.body.innerText.includes('Paste the test API token') "
                          "&& !!document.querySelector('input.password')",
                    "the masked dialog", TURN_MS)


def test_cancel_on_the_secret_dialog_tells_the_agent_and_the_card_says_cancelled(page):
    """A question asking for a secret opens Open WebUI's masked dialog; its
    Cancel reaches the agent as a cancel, and the reply's Ask User card says
    cancelled (ELI-189: the agent got "no" and the card said a secret was
    entered)."""
    capture.new_chat(page)
    capture.send(page, "E2E_ASK_SECRET")
    _secret_dialog_open(page)
    page.get_by_role("button", name="Cancel", exact=True).click()
    capture.wait_js(page, "() => !document.querySelector('input.password')",
                    "the dialog gone after Cancel", 30_000)
    _wait(page, _last_reply_done("E2E_ANSWER_END"), "the reply to the cancel")
    reply = page.evaluate(f"() => {capture.LAST_ASSISTANT}.innerText")
    told = reply.split("E2E_ANSWERED", 1)[1].split("E2E_ANSWER_END", 1)[0].strip()
    assert "cancel" in told.lower() and told.lower() != "no", f"the agent was told {told!r}"
    card = _open_card(page, -1, "Ask User")
    assert "Cancelled" in card and "secret entered" not in card, card[-300:]


def test_status_opened_in_another_tab_leaves_the_secret_dialog_its_answer(page):
    """Open WebUI's input dialog and its `execute` event share one callback in
    the tab: an `execute` arriving while the dialog is open took the dialog's
    answer, so Confirm reached nobody (ELI-195). Status opened from a second
    tab of the chat sends one to every tab of the user (ELI-600: the dialog
    opens only on the tab that asked, so the tab with the secret dialog gets
    the event, answers it as before, and shows no Status dialog)."""
    capture.new_chat(page)
    capture.send(page, "E2E_ASK_SECRET")
    _secret_dialog_open(page)
    other = page.context.new_page()
    try:
        other.goto(page.url)
        other.wait_for_selector("#chat-input", timeout=60_000)
        _open_status(other)
        page.locator("input.password").fill("e2e-secret-value")
        page.get_by_role("button", name="Confirm", exact=True).click()
        # Done and Stop gone: Open WebUI's request is over. Leaving while it
        # still saves the reply can lock its database for good (ELI-195 CI).
        _wait(page, _last_reply_done("E2E_ANSWER_END"), "the reply to the secret")
        reply = page.evaluate(f"() => {capture.LAST_ASSISTANT}.innerText")
        # The scripted model echoes what reached it.
        assert "E2E_ANSWERED e2e-secret-value" in reply, reply[-200:]
        # The event reached this tab and was ignored: the dialog is the other tab's (ELI-600).
        assert not page.query_selector("[data-testid=openclaw-status-modal-root]"), "Status opened in the tab that did not ask"
        assert other.query_selector("[data-testid=openclaw-status-modal-root]"), "Status closed in the tab that asked"
    finally:
        other.close()
def test_a_choice_that_mentions_a_password_keeps_its_options(page):
    """A question with options that mentions a password is a choice, not a
    secret: the card with its options, never the masked dialog (ELI-196)."""
    def click_no(pg):
        assert not pg.query_selector("input.password"), "the masked dialog opened"
        pg.locator("section button", has=pg.locator("span", has_text="No")).first.click()
    reply = _answer_question(page, "E2E_ASK_MENTIONS_SECRET", "use the password?", click_no)
    # Yes / No options answer as "yes" / "no", as a yes/no question does.
    assert "E2E_ANSWERED no E2E_ANSWER_END" in reply, reply[-200:]


def test_a_secret_ask_with_numbered_steps_keeps_the_masked_dialog(page):
    """Asking for an API key with the steps as a numbered list is still a
    secret: the masked dialog, never a card whose Other field would put the
    key in the chat (ELI-196)."""
    capture.new_chat(page)
    capture.send(page, "E2E_ASK_SECRET_STEPS")
    _wait(page, "() => document.body.innerText.includes('Paste your API key') "
                "&& (!!document.querySelector('input.password') "
                "|| !!document.querySelector('input[placeholder=\"Type your answer\"]'))",
          "the question", TURN_MS)
    assert page.query_selector("input.password"), "a card instead of the masked dialog"
    page.get_by_role("button", name="Cancel", exact=True).click()
    _wait(page, _last_reply_done("E2E_ANSWER_END"), "the reply after the dialog")


def test_a_hebrew_yes_no_question_gets_yes_and_no(page):
    """A Hebrew "(כן/לא)" question is a yes/no question: the card offers Yes
    and No, with no typed answer (ELI-193: it got a typed answer only)."""
    capture.new_chat(page)
    capture.send(page, "E2E_ASK_YES_NO_HE")
    yes = page.locator("section button", has=page.locator("span", has_text="Yes")).first
    yes.wait_for(timeout=TURN_MS)
    assert page.evaluate("() => document.body.innerText.includes('למחוק את הקובץ')")
    yes.click()
    _wait(page, _last_assistant_js("t.includes('E2E_ANSWER_END')"), "the reply to the answer")
    reply = page.evaluate(f"() => {capture.LAST_ASSISTANT}.innerText")
    assert "E2E_ANSWERED yes E2E_ANSWER_END" in reply, reply[-200:]


def test_a_multi_select_question_takes_typed_numbers(page):
    """The card lists the options by number; "1, 3" typed and submitted
    reaches the agent as the two options."""
    seen = {}

    def type_numbers(pg):
        seen["card"] = pg.evaluate("() => document.body.innerText")
        box = pg.locator('input[placeholder="Type your answer"]')
        box.click()
        box.fill("1, 3")
        pg.get_by_role("button", name="Submit answers").click()
    reply = _answer_question(page, "E2E_ASK_MULTI", "Which toppings?", type_numbers)
    for line in ("1. Cheese", "2. Olives", "3. Mushrooms"):
        assert line in seen["card"], f"the card lists {line!r}"
    assert "multiselect" not in seen["card"].lower()
    got = reply.split("E2E_ANSWERED", 1)[1]
    assert "Cheese, Mushrooms" in got, reply[-200:]


def _slow(token: str, n: int) -> str:
    """What the scripted model replies to `E2E_SLOW:<n> <token>`, one word a second."""
    return token + " " + " ".join(f"slow-{i}" for i in range(1, n + 1))


def _type_and_send(page, text: str) -> None:
    """Type in the composer of the open chat and press its send button."""
    capture.type_in_composer(page, text)
    page.locator("#send-message-button").click()


def _user_message_js(text: str) -> str:
    return (f"[...document.querySelectorAll('.user-message')]"
            f".some(m => m.innerText.includes({json.dumps(text)}))")


def _wait(page, js: str, what: str, timeout_ms: int = TURN_MS) -> None:
    """wait_js that says what the user saw when it times out."""
    try:
        capture.wait_js(page, js, what, timeout_ms)
    except TimeoutError as ex:
        shown = [(r["text"][-80:], r["done"]) for r in _replies(page)]
        raise AssertionError(f"{ex}; replies on screen: {shown}") from None


def _reload(page) -> None:
    page.reload()
    page.wait_for_selector("#chat-input", timeout=60_000)


def test_continue_on_a_reply_adds_nothing_and_says_why(page):
    """Continue Response (ELI-184): OpenClaw cannot continue a finished reply.
    The reply stays as it was, also after a reload: nothing is glued onto it,
    the agent is never sent its own reply as a message, and a toast says why."""
    full = _slow("BROWSER_CONTINUE", 3)
    capture.new_chat(page)
    capture.send(page, "E2E_SLOW:3 BROWSER_CONTINUE")
    _wait(page, _reply_js(-1, f"r.done && r.text.includes({json.dumps(full)})"), "the reply, done")
    before = _replies(page)[-1]["text"]
    asked = len(_fake_llm_requests())

    page.locator(".chat-assistant").last.hover()
    page.locator('button[aria-label="Continue Response"]').last.click()
    _wait(page, """() => [...document.querySelectorAll('[data-sonner-toast]')]
                  .some(t => t.innerText.includes("Continue isn't supported"))""",
          "a toast saying Continue isn't supported", 30_000)
    _wait(page, _reply_js(-1, "r.done"), "the reply done again after Continue")
    page.wait_for_timeout(3_000)
    assert _replies(page)[-1]["text"] == before, _tails(_seen(page))
    sent = [r for r in _fake_llm_requests()[asked:] if "BROWSER_CONTINUE slow-1" in json.dumps(r["request"])]
    assert sent == [], "the agent was sent its own reply"

    _reload(page)
    _wait(page, _reply_js(-1, "r.done"), "the reply after a reload", 60_000)
    assert _replies(page)[-1]["text"] == before


def test_stop_ends_the_reply_where_it_was(page, token):
    """Stop: the reply keeps the words shown so far and never grows after it
    (the run is stopped, its rest is not written into the message later), the
    composer works, the next message gets its own answer with nothing of the
    stopped run in it, and a reload shows the same."""
    full = _slow("BROWSER_STOP", 10)
    capture.new_chat(page)
    capture.send(page, "E2E_SLOW BROWSER_STOP")
    _wait(page, _reply_js(0, "r.text.includes('BROWSER_STOP slow-1 slow-2')"), "the reply part way through")
    page.locator('button[aria-label="Stop"]').click()
    _wait(page, f"() => ({STOP_GONE})() && ({_reply_js(0, 'r.done')})()", "the stopped reply, done")
    # A real Stop ends on "Stopped", shown and saved, as the reply's last status line (ELI-512
    # P2-1, P1-6). It comes once the page answered which button it was: the baseline after it.
    rid = _replies(page)[0]["id"]
    _wait(page, f"() => {_message_text_js(0)}.includes('Stopped')", "the stopped reply's Stopped line")
    _wait_saved_status(page, token, rid, lambda lines: lines[-1:] == ["Stopped"],
                       "the stopped reply's saved Stopped line")
    stopped = _replies(page)[0]
    shown_at_stop = len(_seen(page, stopped["id"]))
    assert "BROWSER_STOP slow-1" in stopped["text"] and full not in stopped["text"], stopped["text"]

    _type_and_send(page, "E2E_ECHO: BROWSER_AFTER_STOP")
    _wait(page, _reply_js(-1, "all.length === 2 && r.done && r.text.includes('BROWSER_AFTER_STOP')"),
          "the next message's answer")
    first, second = _replies(page)
    seen = _seen(page, stopped["id"])
    assert len(seen) == shown_at_stop and first["text"] == stopped["text"], (
        f"the stopped reply changed after Stop: {_tails(seen[shown_at_stop - 1:])}")
    assert "slow-" not in second["text"] and "BROWSER_STOP" not in second["text"], second["text"]

    _reload(page)
    _wait(page, _reply_js(-1, "all.length === 2 && r.done"), "both replies after a reload", 60_000)
    assert [r["text"] for r in _replies(page)] == [stopped["text"], second["text"]]


# The Pipe's status lines (texts.py UI_TEXT): Hebrew for a Hebrew UI, and none of the English ones.
HEBREW_THINKING = "חושב…"
ENGLISH_PIPE_STATUSES = ("Thinking...", "Waiting --", "Queued:", "Sent while the agent works", "Stopped")
# Every distinct text each message (its status line included) shows, from every DOM change.
RECORD_MESSAGE_TEXTS = """(() => {
  window.__messageTexts = [];
  const push = () => {
    for (const m of document.querySelectorAll('[id^="message-"]')) {
      const t = m.innerText.trim();
      if (t && !window.__messageTexts.includes(t)) window.__messageTexts.push(t);
    }
  };
  new MutationObserver(push).observe(document, {subtree: true, childList: true, characterData: true});
})();"""


def test_a_hebrew_ui_shows_the_pipes_status_lines_in_hebrew(page, token):
    """A user whose Open WebUI speaks Hebrew (ELI-512): the Pipe's status line while the reply works is
    Hebrew, on a phone, and no English status of the Pipe shows at any point of the turn."""
    ctx = capture.new_session_context(page.context.browser, token, [{"name": "locale", "value": "he-IL"}],
                                      **capture.PHONE, locale="he-IL")
    try:
        he = ctx.new_page()
        he.add_init_script(RECORD_MESSAGE_TEXTS)
        capture.new_chat(he)
        capture.send(he, "E2E_SLOW:4 BROWSER_HEBREW")
        _wait(he, f"() => window.__messageTexts.some(t => t.includes({json.dumps(HEBREW_THINKING)}))",
              "the Hebrew Thinking line")
        _wait(he, _reply_js(0, f"r.text.includes({json.dumps(_slow('BROWSER_HEBREW', 4))})"), "the whole reply")
        seen = he.evaluate("() => window.__messageTexts")
        english = [line for line in ENGLISH_PIPE_STATUSES for t in seen if line in t]
        assert not english, f"English status lines in a Hebrew UI: {english}"
    finally:
        ctx.close()


# Open WebUI's Stop button in Hebrew.
HEBREW_STOP = "עצור"
# A reply's body (Open WebUI's ResponseMessage), apart from its status rows.
REPLY_BODY = "#response-content-container"


def _body_text_js(index: int, needle: str) -> str:
    """Reply `index`'s body (not its status rows) shows `needle`."""
    return (f"() => {{ const a = [...document.querySelectorAll('.chat-assistant')].at({index}); "
            f"const b = a && a.querySelector({json.dumps(REPLY_BODY)}); "
            f"return !!b && b.innerText.includes({json.dumps(needle)}); }}")


def _saved_assistant(page, token: str) -> dict:
    """The chat's last assistant message as saved."""
    saved = capture.api("GET", f"/api/v1/chats/{_chat_id(page)}", token=token)["chat"]["history"]["messages"]
    return max((m for m in saved.values() if m.get("role") == "assistant"), key=lambda m: m.get("timestamp") or 0)


def test_a_reply_stopped_before_any_text_says_stopped(page, token):
    """ELI-512: Stop while the reply's command runs and before it said anything. The reply ends
    "Stopped." in its text, not as an empty bubble, live and after a reload (the saved content).
    It says it once: no "Stopped" status line under that text (ELI-512 polish)."""
    hold_token = f"quietstop{os.getpid()}_{len(_fake_llm_requests())}"
    # e2e/fake_llm.py: E2E_HOLD_QUIET runs `exec` with no text before it, until this file exists.
    gate = os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"hold-{hold_token}")
    capture.new_chat(page)
    try:
        capture.send(page, f"E2E_HOLD_QUIET {hold_token}")
        _wait(page, _reply_js(0, RUNNING_HOLD), "the reply running its command")
        page.locator('button[aria-label="Stop"]').click()
        _wait(page, f"() => ({STOP_GONE})() && ({_reply_js(0, 'r.done')})()", "the stopped reply, done")
        # In the reply's body, not only its "Stopped" status row.
        _wait(page, _body_text_js(0, "Stopped."), "Stopped. in the reply's body")
        # The open tab says it once too, not only a reload (its status lines are replaced).
        _wait(page, f"() => {_message_text_js(0)}.split('Stopped').length === 2",
              "the open tab's one Stopped")
    finally:
        open(gate, "w").close()
    saved = _saved_assistant(page, token)
    assert "**Stopped.**" in (saved.get("content") or ""), saved.get("content")
    assert "Stopped" not in _saved_status_lines(page, token, saved["id"]), saved.get("statusHistory")
    _reload(page)
    _wait(page, _body_text_js(0, "Stopped."), "Stopped. after a reload", 60_000)
    shown = page.evaluate(_message_text_js(0))
    assert shown.count("Stopped") == 1, shown[-200:]


def test_a_models_one_line_details_block_renders_collapsed(page, token):
    """ELI-512: a model's `<details><summary>...</summary>` on one line showed as plain text. The
    Pipe puts it in the lines Open WebUI renders (its marked extension), so it is a collapsible."""
    capture.new_chat(page)
    capture.send(page, "E2E_ECHO: <details><summary>BROWSER_SOURCES</summary>BROWSER_SOURCE_LIST</details>")
    # The whole reply first: the summary can show before the block's body arrives.
    _wait(page, _reply_js(0, "r.done"), "the whole reply")
    _wait(page, _body_text_js(0, "BROWSER_SOURCES"), "the details block's summary")
    saved = _saved_assistant(page, token)
    assert "BROWSER_SOURCE_LIST" in (saved.get("content") or ""), saved.get("content")
    body = page.evaluate(f"() => document.querySelector('.chat-assistant {REPLY_BODY}').innerText")
    assert "<details" not in body and "<summary" not in body, body
    assert "BROWSER_SOURCE_LIST" not in body, f"the block is not collapsed: {body}"


def test_a_hebrew_stopped_card_keeps_its_hebrew_label(page, token):
    """ELI-512: Open WebUI's cancel save marks a running card `incomplete`, and a card or group
    shows no label for one, only the tool's name ("exec"). The Pipe closes it after that save,
    so a stopped card reads as a finished one does, in Hebrew, after a reload too."""
    hold_token = f"hestop{os.getpid()}_{len(_fake_llm_requests())}"
    gate = os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"hold-{hold_token}")
    ctx = capture.new_session_context(page.context.browser, token, [{"name": "locale", "value": "he-IL"}],
                                      **capture.PHONE, locale="he-IL")
    try:
        he = ctx.new_page()
        capture.new_chat(he)
        capture.send(he, f"E2E_HOLD_QUIET {hold_token}")
        # From AGENT_VIEWS the card is Open WebUI's command view, headed by its own Hebrew words.
        running, ran = ("מריץ את", "הורץ") if _agent_views() else ("מריץ פקודה", "הריץ פקודה")
        _wait(he, _reply_js(0, f"!r.done && r.text.includes({json.dumps(running)})"), "the running card in Hebrew")
        he.locator(f'button[aria-label="{HEBREW_STOP}"]').click()
        _wait(he, _body_text_js(0, "נעצר."), "נעצר. in the reply's body")
        _wait(he, _reply_js(0, f"r.text.includes({json.dumps(ran)})"), "the stopped card's Hebrew label")
        _reload(he)
        _wait(he, _reply_js(0, f"r.text.includes({json.dumps(ran)})"), "the Hebrew label after a reload", 60_000)
    finally:
        open(gate, "w").close()
        ctx.close()


# The usage line's context part (emit.py `_build_usage_status_lines`).
CONTEXT_METER = "🧠"
RATE_LIMIT_METER = "⏱"


@pytest.fixture
def owner_is_the_admin(token):
    """OWNER_USERS set to the stack's admin, then put back: anyone else is not an owner."""
    fid = capture.MODEL.split(".", 1)[0]
    before = capture.api("GET", f"/api/v1/functions/id/{fid}/valves", token=token) or {}
    me = capture.api("GET", "/api/v1/auths/", token=token)
    capture.api("POST", f"/api/v1/functions/id/{fid}/valves/update", {**before, "OWNER_USERS": me["email"]}, token)
    yield
    capture.api("POST", f"/api/v1/functions/id/{fid}/valves/update", before, token)


def _new_user_token(token: str) -> str:
    """A second Open WebUI account (an admin there, so model access is not in the way)."""
    email, password = f"guest-{uuid.uuid4().hex[:8]}@e2e.invalid", uuid.uuid4().hex
    capture.api("POST", "/api/v1/auths/add", {"name": "E2E Guest", "email": email, "password": password,
                                              "role": "admin"}, token)
    return capture.sign_in(email, password)


THINKING_DONE = "Thought for"   # Open WebUI's header of a finished reasoning block
THINKING_RUNNING = "Thinking..."


def test_every_users_chat_shows_the_models_thinking_as_a_collapsed_block_until_the_valve_turns_it_off(
        page, token, owner_is_the_admin):
    """ELI-588: the Gateway's thinking text (Claude Code `--thinking-display summarized`) is Open
    WebUI's own reasoning block in every user's chat while SHOW_THINKING is on: "Thinking..." while
    the model thinks, "Thought for N seconds" collapsed when it answers, the text one click away,
    saved as a reasoning item and never in the reply's text. A user not in OWNER_USERS gets it too
    (the owner check is gone); with SHOW_THINKING off nobody does. A shared channel thread never
    shows it: unit-tested (`test_a_channel_thread_never`), the browser flow here has no channel."""
    hold_token = f"think{os.getpid()}_{len(_fake_llm_requests())}"
    hold_dir = os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"])
    gate = os.path.join(hold_dir, f"hold-{hold_token}")
    answer = f"E2E_THOUGHT_ANSWER {hold_token}"
    capture.new_chat(page, capture.CLI_MODEL)
    try:
        capture.send(page, f"E2E_CLI_THINK {hold_token}")
        # The fake model has thought and waits: the block is the reply's body, the answer not yet.
        _wait(page, _body_text_js(-1, THINKING_RUNNING), "the reasoning block while the model thinks")
        assert not page.evaluate(_body_text_js(-1, "E2E_THOUGHT_ANSWER")), "the answer came before the hold ended"
    finally:
        open(gate, "w").close()
    _wait(page, _body_text_js(-1, answer), "the answer")
    _wait(page, _body_text_js(-1, THINKING_DONE), "the finished block's header")
    body = page.evaluate(f"() => [...document.querySelectorAll('.chat-assistant')].at(-1).querySelector({json.dumps(REPLY_BODY)}).innerText")
    assert "E2E_THOUGHT_PART" not in body, f"the block is not collapsed: {body!r}"
    page.get_by_text(THINKING_DONE).last.click()
    _wait(page, _body_text_js(-1, "E2E_THOUGHT_PART_2"), "the thinking text after opening the block", 30_000)
    saved = _saved_assistant(page, token)
    assert saved.get("content") == answer, f"the thinking is in the reply's text: {saved.get('content')!r}"
    reasoning = [item for item in saved.get("output") or [] if item.get("type") == "reasoning"]
    assert len(reasoning) == 1 and reasoning[0].get("status") == "completed", saved.get("output")
    assert "E2E_THOUGHT_PART_2" in json.dumps(reasoning[0]), reasoning
    _reload(page)
    _wait(page, _body_text_js(-1, THINKING_DONE), "the block after a reload", 60_000)

    guest_token = _new_user_token(token)
    guest = capture.signed_in_page(page.context.browser, guest_token, capture.PHONE)
    try:
        open(gate, "w").close()
        capture.new_chat(guest, capture.CLI_MODEL)
        capture.send(guest, f"E2E_CLI_THINK {hold_token}")
        _wait(guest, _body_text_js(-1, answer), "the guest's answer")
        # Not an owner, and the block is there all the same: the thinking is every user's.
        _wait(guest, _body_text_js(-1, THINKING_DONE), "the guest's finished block header")
        guest_saved = _saved_assistant(guest, guest_token)
        assert guest_saved.get("content") == answer, f"the thinking is in the guest's reply text: {guest_saved.get('content')!r}"
        assert sum(item.get("type") == "reasoning" for item in guest_saved.get("output") or []) == 1, guest_saved.get("output")
    finally:
        guest.context.close()

    # SHOW_THINKING off: nobody gets a block, the owner included.
    fid = capture.MODEL.split(".", 1)[0]
    before = capture.api("GET", f"/api/v1/functions/id/{fid}/valves", token=token) or {}
    capture.api("POST", f"/api/v1/functions/id/{fid}/valves/update", {**before, "SHOW_THINKING": False}, token)
    try:
        now = capture.api("GET", f"/api/v1/functions/id/{fid}/valves", token=token) or {}
        assert now.get("SHOW_THINKING") is False, f"the valve did not take: {now!r}"
        capture.new_chat(page, capture.CLI_MODEL)
        capture.send(page, f"E2E_CLI_THINK {hold_token}")
        # Done, not just the answer's text: Open WebUI's own status line is "Thinking..." (the same words as the
        # reasoning block's running header) until the turn ends, so the label proves nothing mid-turn.
        _wait(page, _reply_js(-1, f"r.done && r.text.includes({json.dumps(answer)})"),
              "the finished answer with SHOW_THINKING off")
        shown = page.evaluate(f"() => {_message_text_js(-1)}")
        assert THINKING_DONE not in shown and "E2E_THOUGHT_PART" not in shown, \
            f"the block shows with SHOW_THINKING off: {shown!r}"
        off_saved = _saved_assistant(page, token)
        assert off_saved.get("done") is True, off_saved
        assert off_saved.get("content") == answer, f"the saved reply is not just the answer: {off_saved.get('content')!r}"
        assert "E2E_THOUGHT_PART" not in json.dumps(off_saved), "the saved message holds the thinking with SHOW_THINKING off"
        assert not any(item.get("type") == "reasoning" for item in off_saved.get("output") or []), off_saved.get("output")
    finally:
        capture.api("POST", f"/api/v1/functions/id/{fid}/valves/update", before, token)


def test_only_an_owner_user_sees_the_context_line(page, token, owner_is_the_admin):
    """ELI-512: the context and rate-limit line under a reply is the owner's. A user not in
    OWNER_USERS (Robin, a guest) gets the reply without it, on a phone, live and after a reload."""
    capture.new_chat(page)
    capture.send(page, "E2E_ECHO: BROWSER_OWNER_METER")
    _wait(page, _reply_js(0, f"r.done && r.text.includes('BROWSER_OWNER_METER') "
                             f"&& r.text.includes({json.dumps(CONTEXT_METER)})"), "the owner's context line")

    guest_token = _new_user_token(token)
    guest = capture.signed_in_page(page.context.browser, guest_token, capture.PHONE)
    try:
        capture.new_chat(guest)
        capture.send(guest, "E2E_ECHO: BROWSER_GUEST_METER")
        _wait(guest, _reply_js(0, "r.done && r.text.includes('BROWSER_GUEST_METER')"), "the guest's reply")
        live = _replies(guest)[0]["text"]
        assert CONTEXT_METER not in live and RATE_LIMIT_METER not in live, live
        # Every status row, the ones Open WebUI folds away too.
        history = json.dumps(_saved_assistant(guest, guest_token).get("statusHistory") or [], ensure_ascii=False)
        assert CONTEXT_METER not in history and RATE_LIMIT_METER not in history, history
        _reload(guest)
        _wait(guest, _reply_js(0, "r.done && r.text.includes('BROWSER_GUEST_METER')"), "the guest's reply, reloaded",
              60_000)
        text = _replies(guest)[0]["text"]
        assert CONTEXT_METER not in text and RATE_LIMIT_METER not in text, text
    finally:
        guest.context.close()


def _saved_replies(page, token: str) -> list:
    """The chat's assistant messages as saved, in no set order."""
    saved = capture.api("GET", f"/api/v1/chats/{_chat_id(page)}", token=token)["chat"]["history"]["messages"]
    return [m for m in saved.values() if m.get("role") == "assistant"]


def _saved_whole(page, token: str, run: str, whole=None) -> None:
    """Wait for the running reply (holding `run`) to be saved whole and done,
    before a reload.

    The new message goes once the run is over at the Gateway, while the
    Pipe's writer still reads the run's transcript to save the running
    reply, so its answer can be done, on the page, before that save. Until
    then a load gets the saved reply (cut, as saved at the takeover) with the
    writer's mid-turn copy laid over it, but Open WebUI's chat GET reads the
    two one after the other: one that reads the reply before the save and
    the copies after it (the writer drops its copy once saved) gets it cut,
    and the page, with no task left on the chat, shows it cut and finished
    (ELI-274's window, for the reply's text). A mid-turn copy is never done."""
    whole = whole or (lambda m: run in (m.get("content") or ""))
    deadline = time.time() + TURN_MS / 1000
    while True:
        replies = _saved_replies(page, token)
        if any(m.get("done") and whole(m) for m in replies):
            return
        assert time.time() < deadline, (
            f"the running reply was never saved whole: {[((m.get('content') or '')[-80:], m.get('done')) for m in replies]}")
        time.sleep(0.5)


def _both_answered(page, token: str, run: str, answer: str) -> None:
    """The running reply went on to its end in its own message, nothing cut,
    and the new message got its own answer, with none of the run in it; the
    same after a reload. Open WebUI draws the running reply finished as soon
    as the new message goes in, while it is still being written, so it is
    judged once the new message's answer, which waits for the run, is done.
    The reload waits for the reply's save (`_saved_whole`). The answer's own
    text says it is there: Open WebUI 0.13.5 loads the chat again when the
    held message goes in (#35027), and that load draws the placeholder done."""
    _wait(page, _reply_js(-1, f"all.length === 2 && all[0].done && r.done && r.text.includes({json.dumps(answer)})"),
          "both replies done")
    first, second = _replies(page)
    assert first["text"].count(run) == 1, f"the running reply was cut or doubled: {first['text'][-120:]!r}"
    assert answer in second["text"] and "slow-" not in second["text"], second["text"]
    _saved_whole(page, token, run)
    _reload(page)
    _wait(page, _reply_js(-1, "all.length === 2 && all[0].done && r.done"), "both replies after a reload", 60_000)
    again = _replies(page)
    assert run in again[0]["text"] and answer in again[1]["text"], [r["text"][-80:] for r in again]


def _ends_like_the_answer(page, token: str, run: str) -> None:
    """The running reply (holding `run`), finished by the Pipe's writer after
    a takeover, ends as the answer to the new message (an inline reply) does
    (ELI-210): with no "Stopped" from the cancel, and with the usage line
    whenever the answer has it. On 2026.10 the running reply is its session's
    first run, whose row has no totals yet: the line comes from the run's own
    usage (ELI-177). In the saved status lines, and in the status line shown
    on the reply by a page loaded after that save.

    Open WebUI saves the running reply done as soon as the new message goes
    in, so "both replies done" can hold before the writer's last write (the
    status lines). A page loaded in between never shows them: their event
    lands while loadChat still assigns what it fetched, ELI-230's window
    (ELI-274). So the saved lines are waited for, then the page reloaded."""
    usage = lambda ls: any(str(line).startswith("\U0001f9e0") for line in ls)  # noqa: E731
    deadline = time.time() + TURN_MS / 1000
    while True:
        replies = _saved_replies(page, token)
        held = [m for m in replies if run in (m.get("content") or "")]
        assert len(held) == 1 and len(replies) == 2, [m.get("content", "")[-80:] for m in replies]
        answer = next(m for m in replies if m is not held[0])
        lines, ref = ([h.get("description") for h in m.get("statusHistory") or [] if isinstance(h, dict)]
                      for m in (held[0], answer))
        if ("Stopped" not in lines and not usage(lines)) \
                or time.time() > deadline:
            break
        time.sleep(1)
    assert "Stopped" not in lines, f"a Stopped line: {lines}"
    # Steered, the run goes on under the new message and ends there: its
    # usage line is the answer's alone.
    assert not usage(lines), f"the running reply: {lines}; the answer: {ref}"
    _reload(page)
    _wait(page, _reply_js(-1, "all.length === 2 && all[0].done && r.done"), "both replies after a reload", 60_000)
    shown = page.evaluate(f"() => {_message_text_js(0)}")
    assert "Stopped" not in shown, shown[-200:]
    assert "\U0001f9e0" not in shown, shown[-200:]


@pytest.fixture
def saved_queue(token):
    old = capture.pipe_valves(token, AUTO_SEND_WHILE_RUNNING=False)
    try:
        yield
    finally:
        capture.pipe_valves(token, **old)


def _direct_text(page, text):
    with page.expect_response(lambda r: r.request.method == "POST"
                              and "/api/chat/completions" in r.url) as sent:
        _type_and_send(page, text)
    assert sent.value.ok and not sent.value.json().get("queued")
    _wait(page, f"() => [...document.querySelectorAll('.user-message')].some(m => m.innerText.includes({json.dumps(text)}))",
          "the direct user message")
    assert not page.locator('button[aria-label="Send now"]').count()


def _queue_text(page, text):
    """Wait for native commit, never for a client-injected marker."""
    with page.expect_response(lambda r: r.request.method == "POST"
                              and "/api/chat/completions" in r.url) as saved:
        _type_and_send(page, text)
    assert saved.value.ok and saved.value.json().get("queued"), "OWUI did not queue this input"


@pytest.mark.usefixtures("saved_queue")
def test_a_message_sent_while_a_reply_runs_is_in_the_chat_at_once(page, token):
    """Queueing does not interrupt the running reply; its continuation is saved."""
    run = _slow("BROWSER_BUSY", 20)
    capture.new_chat(page)
    capture.send(page, "E2E_SLOW:20 BROWSER_BUSY")
    _wait(page, _reply_js(0, "r.text.includes('BROWSER_BUSY slow-1 slow-2')"), "the reply part way through")
    _queue_text(page, "E2E_ECHO: BROWSER_BUSY_ANSWER")
    assert "Stopped" not in _replies(page)[0]["text"]
    _both_answered(page, token, run, "BROWSER_BUSY_ANSWER")


@pytest.mark.usefixtures("saved_queue")
def test_a_message_queued_behind_a_run_waits_out_a_socket_drop(page, token):
    """ELI-199: a message waits behind a run the Pipe keeps going in its own
    reply, and the Pipe's Gateway socket drops (1006, the Gateway itself
    stays up). The message must wait for the reconnect and then for the run,
    and get its own answer: not be sent into the dropped socket and lost
    ("Error sending message: gateway connection not ready")."""
    import socket_drop
    run = _slow("BROWSER_DROP", 20)
    capture.new_chat(page)
    capture.send(page, "E2E_SLOW:20 BROWSER_DROP")
    _wait(page, _reply_js(0, "r.text.includes('BROWSER_DROP slow-1 slow-2')"), "the reply part way through")
    _queue_text(page, "E2E_ECHO: BROWSER_DROP_ANSWER")
    dropped = [d for d in socket_drop.drop() if "fd" in d]
    assert dropped, "no Gateway connection of Open WebUI was dropped"
    _wait(page, _reply_js(-1, "all.length === 2 && r.done"), "the queued message's reply done")
    assert "Error sending message" not in _replies(page)[1]["text"], _replies(page)[1]["text"]
    # A word in flight during the drop can be missing from the running reply
    # until its end, which the Pipe writes from the run's transcript.
    _wait(page, _reply_js(0, f"r.text.includes({json.dumps(run)})"), "the running reply whole", 30_000)
    _both_answered(page, token, run, "BROWSER_DROP_ANSWER")


@pytest.mark.skipif(not gateway_ctl.available(), reason="needs the e2e stack's own Gateway (E2E_GATEWAY_PID_FILE)")
def test_a_message_sent_while_the_gateway_is_down_waits_in_its_bubble_and_is_answered_there(page):
    """ELI-504: with the Gateway stopped, the message is in the chat and its reply says it waits
    for the gateway, with no error. Once the Gateway is back, the answer arrives in that same
    bubble with no reload, and says when the message was sent."""
    try:
        gateway_ctl.stop()  # inside the recovery: a stop that times out still ends with a Gateway
        capture.new_chat(page)
        capture.send(page, "E2E_ECHO: BROWSER_KEPT")
        # The Pipe waits out its reconnect window (2 minutes) before it keeps the message.
        _wait(page, _reply_js(0, "r.text.includes('Waiting for the gateway')"),
              "the reply saying it waits for the gateway", 240_000)
        assert "Gateway connection error" not in _replies(page)[0]["text"], _replies(page)[0]["text"]
        assert page.evaluate(f"() => {_user_message_js('BROWSER_KEPT')}"), "the message is in the chat"
    finally:
        gateway_ctl.start()
    # The answer reaches the waiting bubble, itself already done, in writes before the final one that
    # carries the "Sent at" note: wait for the note, not for the answer alone.
    _wait(page, _reply_js(0, waits.KEPT_ANSWER_WITH_NOTE), "the answer and the note in the waiting bubble",
          240_000)
    replies = _replies(page)
    assert len(replies) == 1, [r["text"][-80:] for r in replies]
    assert "Waiting for the gateway" not in replies[0]["text"], replies[0]["text"]
    assert "Sent at" in replies[0]["text"], replies[0]["text"]
    _reload(page)
    _wait(page, _reply_js(0, "r.done && r.text.includes('BROWSER_KEPT')"), "the answer after a reload", 60_000)


def test_phone_queue_steers_without_an_action_or_cancel(page, token):
    """The native phone composer is the only input. No click or Action is involved."""
    original_size = page.viewport_size
    page.set_viewport_size({"width": 390, "height": 844})
    unexpected = []

    def observe(request):
        if request.url.endswith("/runs/cancel") or (
                "/api/chat/actions/" in request.url and "steer-" in (request.post_data or "")):
            unexpected.append(request.url)

    page.on("request", observe)
    try:
        capture.new_chat(page)
        capture.send(page, "E2E_SLOW:20 BROWSER_SENDNOW")
        _wait(page, _reply_js(0, "r.text.includes('BROWSER_SENDNOW slow-1 slow-2')"), "the reply part way through")
        _direct_text(page, "E2E_ECHO: BROWSER_SENDNOW_ANSWER")
        _both_answered(page, token, _slow("BROWSER_SENDNOW", 20), "BROWSER_SENDNOW_ANSWER")
        assert not unexpected
        assert sum("BROWSER_SENDNOW_ANSWER" in t for t in _user_texts(page)) == 1
    finally:
        page.set_viewport_size(original_size)
        page.remove_listener("request", observe)


def test_a_message_sent_from_a_second_tab_keeps_the_running_reply(page, token):
    """A plain send from another tab (or the phone) on the same chat while
    tab A streams (ELI-210): the running reply goes on to its end, ends with
    the usage line like any reply, and the message gets its own answer."""
    run = _slow("BROWSER_TAB2", 20)
    capture.new_chat(page)
    capture.send(page, "E2E_SLOW:20 BROWSER_TAB2")
    _wait(page, _reply_js(0, "r.text.includes('BROWSER_TAB2 slow-1 slow-2')"), "the reply part way through")
    other = page.context.new_page()
    try:
        other.goto(page.url)
        other.wait_for_selector("#chat-input", timeout=60_000)
        _type_and_send(other, "E2E_ECHO: BROWSER_TAB2_ANSWER")
        _wait(other, _reply_js(-1, "all.length === 2 && all[0].done && r.done"
                                   " && r.text.includes('BROWSER_TAB2_ANSWER')"), "the answer in the second tab")
    finally:
        other.close()
    _saved_whole(page, token, run)
    _reload(page)
    _both_answered(page, token, run, "BROWSER_TAB2_ANSWER")
    _ends_like_the_answer(page, token, run)


@pytest.mark.usefixtures("saved_queue")
def test_a_tab_that_loads_the_chat_across_the_running_replys_save_shows_it_whole(page, token):
    """A tab that loads the chat while the Pipe's writer saves the running
    reply (ELI-340): its chat GET read the reply before the save and found no
    mid-turn copy after it. Here the reloaded tab's GETs that read the chat
    before the save are held, and answered with it only once the reply is
    saved whole. The tab shows the whole reply, done, without another reload.

    The run waits on a file (E2E_HOLD_WRITE) until the tab's GETs are held, so they
    are answered from before the save by construction, not by a timing window
    that a fast run could close (review on #244). The tab makes two: its load,
    and the refresh it makes once Open WebUI has put it in the chat's room.
    The second is also what proves the room is joined, so the writer's push
    reaches the tab; a join that came after the push would leave a tab that
    no event reaches. A GET the tab makes after the save reads the saved
    reply, as it would on a real server, and is answered from it: replaying a
    stale response to it made the test fail whenever the join came late."""
    hold_token = f"across{os.getpid()}_{len(_fake_llm_requests())}"
    # e2e/fake_llm.py hold_file
    gate = os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"hold-{hold_token}")
    # Held while the model writes: from OpenClaw 2026.12.7 the new message would cut
    # a running tool short, ending the reply before the GETs are held. Steered, it
    # ends the running reply where its writing ends (its end is in only once saved whole).
    run = shown_whole = "E2E_HOLD_END"
    capture.new_chat(page)
    capture.send(page, f"E2E_HOLD_WRITE {hold_token}")
    _wait(page, _reply_js(0, "r.text.includes('E2E_HOLD_START') && !r.done"), "the reply being written")
    other = page.context.new_page()
    chat_get = f"**/api/v1/chats/{_chat_id(page)}"
    held, holding = [], [True]

    def hold(route):
        if holding[0]:
            held.append((route, route.fetch()))
        else:
            route.continue_()
    try:
        other.goto(page.url)
        other.wait_for_selector("#chat-input", timeout=60_000)
        _queue_text(other, "E2E_ECHO: BROWSER_ACROSS_ANSWER")
        page.route(chat_get, hold)
        page.reload()
        # From 0.13.5 the tab joins the room, and refreshes, only once its load is
        # answered: that refresh comes after the save and is answered from it below.
        loads = 1 if _owui_version() >= SINGLE_GET_CHAT_LOAD else 2
        deadline = time.time() + 30
        while len(held) < loads:
            assert time.time() < deadline, (
                f"the reloaded tab made {len(held)} chat GET(s), not its load"
                + ("" if loads == 1 else " and the refresh it makes on joining the chat's room"))
            page.wait_for_timeout(50)
        # The precondition: both read the reply while it still ran.
        assert all(run not in response.text() for _, response in held), \
            "a held chat GET already had the whole reply"
        open(gate, "w").close()
        _saved_whole(page, token, run)
        holding[0] = False
        # A GET that came in after the gate opened may have read the saved
        # reply: it is held back until the tab shows the whole reply without it.
        stale = [(r, resp) for r, resp in held if run not in resp.text()]
        saved = [(r, resp) for r, resp in held if run in resp.text()]
        for route, response in stale:
            route.fulfill(response=response)
        page.wait_for_selector("#chat-input", timeout=60_000)
        _wait(page, _reply_js(0, f"r.done && r.text.includes({json.dumps(shown_whole)})"),
              "the running reply whole and done in the tab that loaded across its save", 30_000)
        for route, response in saved:
            route.fulfill(response=response)
    finally:
        open(gate, "w").close()
        other.close()
        page.unroute(chat_get, hold)
    os.remove(gate)


def _message_text_js(index: int) -> str:
    """Reply `index`'s whole message as shown: its status line too."""
    return (f"(() => {{ const a = [...document.querySelectorAll('.chat-assistant')].at({index}); "
            f"const m = a && a.closest('[id^=\"message-\"]'); return m ? m.innerText : ''; }})()")


def _reload_claim(messages, chat, prompt):
    """Only a real, still childless pipe claim is a valid stale GET."""
    row, = [m for m in messages.values() if m["role"] == "user" and m["content"] == prompt]
    meta = row.get("meta") or {}
    if meta.get("status") == "pending" and not row.get("childrenIds"):
        return None
    assert not row.get("childrenIds") and meta == {
        "status": "openclaw_unconfirmed", "request": f"owui-steer:{chat}:{row['id']}"
    }, f"{prompt} went out before the test observed its queue claim"
    return row


@pytest.mark.usefixtures("saved_queue")
def test_reload_across_queue_commit(page, token):
    """Replay a GET captured before commit into a page that missed the settlement event."""
    capture.new_chat(page)
    hold = f"reload{os.getpid()}_{len(_fake_llm_requests())}"
    directory = os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"])
    gate = os.path.join(directory, f"hold-{hold}")
    first_gate = gate + "first"
    chat = capture.send(page, f"E2E_HOLD_WRITE {hold}")
    path = "/api/v1/chats/" + chat

    def queue_and_claim(prompt):
        _queue_text(page, prompt)

        def claim():
            messages = capture.api("GET", path, token=token)["chat"]["history"]["messages"]
            return _reload_claim(messages, chat, prompt)

        return capture.poll(claim, bool, f"pipe claim for {prompt}", timeout_s=TURN_MS / 1000)

    try:
        _wait(page, _reply_js(0, "r.text.includes('E2E_HOLD_START') && !r.done"), "host held")
        first = queue_and_claim(f"E2E_HOLD_WRITE {hold}first")
        open(gate, "w").close()
        # Hold A itself. Otherwise OWUI may drain B as an ordinary turn
        # after the host ends, leaving no visibility receipt for B.
        _wait(page, _reply_js(1, "r.text.includes('E2E_HOLD_START') && !r.done"), "first reply held")
        pending = queue_and_claim("E2E_ECHO: RELOAD_SECOND")
    finally:
        for release in (gate, first_gate):
            open(release, "w").close()
    _wait(page, _reply_js(-1, "all.length === 3 && r.done && r.text.includes('RELOAD_SECOND')"),
          "both queued replies committed")
    final = capture.api("GET", path, token=token)["chat"]["history"]
    branch = []
    mid = final["currentId"]
    for role in ("assistant", "user", "assistant", "user"):
        row = final["messages"][mid]
        assert row["role"] == role
        branch.append(mid)
        mid = row["parentId"]
    for answer, claim in ((branch[2], first), (branch[0], pending)):
        assert final["messages"][answer]["meta"]["openclaw_run"] == claim["meta"]["request"]
    # Reconstruct the intervening GET from real ids, as on pinned OWUI:
    # pair A complete, input B claimed but not yet replaced by pair B.
    stale = capture.api("GET", path, token=token)
    history = stale["chat"]["history"]
    rows = history["messages"]
    for old in branch[:2]:
        del rows[old]
    rows[branch[2]]["childrenIds"] = [pending["id"]]
    assert pending["parentId"] == branch[2] and pending["id"] not in final["messages"], (
        "RELOAD_SECOND went out as a normal turn instead of a pipe queue claim")
    rows[pending["id"]] = pending
    stale["current_message_id"] = history["currentId"] = pending["id"]
    capture.type_in_composer(page, "UNSENT_VISIBILITY_DRAFT")
    _wait(page, "() => sessionStorage.getItem('chat-input-' + location.pathname.split('/').pop())"
          "?.includes('UNSENT_VISIBILITY_DRAFT')", "draft saved")
    before = len(_fake_llm_requests())
    print("settled queue IDs", branch)
    page.route("**" + path, lambda route: route.fulfill(json=stale), times=1)
    _reload(page)
    _wait(page, "() => " + json.dumps(branch) + ".every(id => document.querySelectorAll('#message-' + id).length === 1)",
          "both queued pairs on the new page", timeout_ms=15000)
    _wait(page, "() => document.querySelector('#chat-input')?.innerText.includes('UNSENT_VISIBILITY_DRAFT')",
          "the draft survived the queue catch-up", timeout_ms=15000)
    assert len(_fake_llm_requests()) == before


@pytest.mark.usefixtures("saved_queue")
def test_identical_queued_messages_are_not_deduplicated_by_text(page):
    capture.new_chat(page)
    capture.send(page, "E2E_SLOW:15 BROWSER_TWICE")
    _wait(page, _reply_js(0, "r.text.includes('BROWSER_TWICE slow-1 slow-2')"), "the reply part way through")
    for _ in range(2):
        _queue_text(page, "E2E_ECHO: BROWSER_TWICE_A")
    _wait(page, _reply_js(-1, "all.length >= 2 && all.every(a => a.done) && r.text.includes('BROWSER_TWICE_A')"),
          "the queued answers")
    _reload(page)
    _wait(page, """() => [...document.querySelectorAll('.user-message')].map(x => x.innerText)
        .join(' ').split('BROWSER_TWICE_A').length === 3""", "both submitted IDs survived")


def _user_texts(page) -> list:
    return page.evaluate("() => [...document.querySelectorAll('.user-message')].map(m => m.innerText.trim())")


@pytest.mark.usefixtures("saved_queue")
def test_messages_sent_from_other_tabs_while_a_reply_runs_are_answered_together(page, token):
    """Three messages sent from three other tabs while a reply runs wait
    behind its run. Once it ends they go to the agent as one turn, in the
    order sent: three user messages in the chat, the first two replies
    saying their message went with the next, the last one answering; the
    same after a reload. Where the Gateway steers them (2026.10.10+), they
    go into the run in order, at the boundaries the Gateway picks."""
    words = [f"BROWSER_JOIN_{w}_{os.getpid()}" for w in ("A", "B", "C")]
    asked = len(_fake_llm_requests())
    hold_token = f"join{os.getpid()}_{asked}"
    # e2e/fake_llm.py hold_file: the run goes on until the test lets it end. It is held
    # while the model writes: from OpenClaw 2026.12.7 the first message would cut a
    # running tool short and be answered alone.
    gate = os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"hold-{hold_token}")
    capture.new_chat(page)
    capture.send(page, f"E2E_HOLD_WRITE {hold_token}")
    _wait(page, _reply_js(0, "r.text.includes('E2E_HOLD_START') && !r.done"), "the reply being written")
    tabs = []
    try:
        for word in words:
            other = page.context.new_page()
            tabs.append(other)
            other.goto(page.url)
            other.wait_for_selector("#chat-input", timeout=60_000)
            _queue_text(other, f"E2E_ECHO: {word}")
        open(gate, "w").close()
        # Steered (separate messages, or merged into one from 2026.11.6), the fake model answers the newest: its last echo marker.
        answer = words[2]
        _wait(page, _reply_js(-1, f"all.length >= 2 && all.every(a => a.done) && r.text.includes({json.dumps(answer)})"),
              "the last message's reply answering all three")
    finally:
        open(gate, "w").close()
        for other in tabs:
            other.close()
    requests = [json.dumps(r["request"]["messages"]) for r in _fake_llm_requests()[asked:]]
    # Steered, each message goes in at the run's first boundary after the
    # Gateway admits it, and admission takes the Gateway a while
    # (chat-send stage=steer), so messages sent seconds apart can go in at
    # different boundaries. In order either way, and each reply has its
    # message's answer or says it went in with the next one.
    reached = [next(n for n, text in enumerate(requests) if w in text) for w in words]
    assert reached == sorted(reached), f"the messages reached the agent out of order: {reached}"
    saved = capture.api("GET", f"/api/v1/chats/{_chat_id(page)}", token=token)["chat"]["history"]["messages"]
    submitted = "\n".join(m.get("content", "") for m in saved.values() if m["role"] == "user")
    for word in words:
        assert submitted.count(word) == 1
    assert all("Queued: waiting" not in r["text"] for r in _replies(page))
    # Wait for the transcript split, not just the first all-done frame. A
    # duplicate answer persisting in the open tab is a failure before reload.
    _wait(page, _reply_js(-1, f"all.every(a => a.done) && !all[0].text.includes({json.dumps(words[0])})"
                              f" && r.text.includes({json.dumps(answer)})"
                              " && !all.some(a => a.text.includes('unconfirmed'))"),
          "the live branch shows the settled split without a duplicate or stale delivery warning", 60_000)
    shown = (_user_texts(page), [r["text"] for r in _replies(page)])
    _saved_whole(page, token, "E2E_HOLD_END")
    _reload(page)
    _wait(page, _reply_js(-1, "all.length >= 2 && all.every(a => a.done)"), "the four replies after a reload", 60_000)
    assert (_user_texts(page), [r["text"] for r in _replies(page)]) == shown, "the chat changed on a reload"
    os.remove(gate)


@pytest.mark.usefixtures("saved_queue")
def test_stop_after_send_now_stops_the_run(page, token):
    """Native Stop interrupts the active task even with a queued item."""
    hold_token = f"sn{os.getpid()}_{len(_fake_llm_requests())}"
    # e2e/fake_llm.py hold_file
    hold = os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"hold-{hold_token}")
    capture.new_chat(page)
    try:
        capture.send(page, f"E2E_HOLD_WRITE {hold_token}")
        _wait(page, _reply_js(0, "r.text.includes('E2E_HOLD_START') && !r.done"), "the reply being written")
        _queue_text(page, "E2E_ECHO: BROWSER_STOP_AFTER_SEND_NOW")
        stop = page.locator('button[aria-label="Stop"]')
        stop.wait_for(timeout=30_000)
        stop.click()
        me = capture.api("GET", "/api/v1/auths/", token=token)
        key = f"agent:main:openwebui-{me['id']}-{_chat_id(page)}"
        deadline, active = time.monotonic() + 60, True
        while active and time.monotonic() < deadline:
            rows = capture.gateway_call("sessions.list", {"search": _chat_id(page), "limit": 5}).get("sessions") or []
            active = any(r.get("key") == key and r.get("hasActiveRun") for r in rows)
    finally:
        open(hold, "w").close()
    assert not active, "the run went on after Stop: the session still had a running run"
    # OWUI can drain a still-pending message after Stop. It must not revive the old run.
    _wait(page, _reply_js(0, "r.done"), "the stopped reply", 60_000)
    history = capture.gateway_call("chat.history", {"sessionKey": key, "limit": 50}).get("messages") or []
    answers = [str(m.get("content")) for m in history if m.get("role") == "assistant"]
    assert not any("E2E_HOLD_END" in a for a in answers)
    assert sum("BROWSER_STOP_AFTER_SEND_NOW" in a for a in answers) <= 1
    os.remove(hold)


def _saved_status_lines(page, token: str, message_id: str) -> list:
    saved = capture.api("GET", f"/api/v1/chats/{_chat_id(page)}", token=token)["chat"]["history"]["messages"]
    message = saved[message_id.removeprefix("message-")]   # `_replies` ids are the DOM's
    return [h.get("description") for h in message.get("statusHistory") or [] if isinstance(h, dict)]


def _wait_saved_status(page, token: str, message_id: str, ok, what: str) -> list:
    deadline = time.time() + TURN_MS / 1000
    while not ok(lines := _saved_status_lines(page, token, message_id)):
        assert time.time() < deadline, f"{what}: {lines}"
        time.sleep(0.5)
    return lines


def _held_exec_event(chat, since, *events):
    """Wait for this chat's server event, even if it raced the browser."""
    def event():
        log = subprocess.run(["docker", "logs", "--since", since, "owui"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30, check=True)
        return next((line for line in log.stdout.splitlines()
                     if f"chat_id={chat}" in line and any(marker in line for marker in events)), None)

    return capture.poll(event, bool, f"{events} for {chat}")



def test_a_message_sent_while_a_tool_runs_leaves_the_first_reply_unstopped(page, token):
    """Release the tool on a pending Steer, not on a user bubble that never appears."""
    hold_token = f"p16{os.getpid()}_{len(_fake_llm_requests())}"
    hold = os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"hold-{hold_token}")
    cancels = []

    def observe(request):
        if request.url.endswith("/runs/cancel"):
            cancels.append(request.url)

    page.on("request", observe)
    try:
        try:
            capture.new_chat(page)
            since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            chat = capture.send(page, f"E2E_HOLD {hold_token}")
            _held_exec_event(chat, since, "Tool start: exec")
            _wait(page, _reply_js(0, RUNNING_HOLD), "the reply running its command")
            original = _replies(page)[0]["id"]
            _direct_text(page, "E2E_ECHO: BROWSER_CORRECTION")
            if _openclaw_version() >= (2026, 12, 16):
                # Do not release on the HTTP response: pickup runs asynchronously.
                deferred = "Direct steer: waiting for exec result"
                decision = _held_exec_event(chat, since, deferred, "Tool result: exec")
                assert deferred in decision, decision
            _wait(page, _reply_js(0, "!r.done"), "writer keeps original reply open")
            assert not cancels
        finally:
            open(hold, "w").close()

        def complete(message):
            return (message.get("id") == original.removeprefix("message-")
                    and any(item.get("type") == "function_call_output" and "e2e-hold-released" in str(item)
                            for item in message.get("output") or []))

        _saved_whole(page, token, "original reply with completed tool", whole=complete)
        assert not cancels
        assert "Stopped" not in _saved_status_lines(page, token, original)
        assert "Stopped" not in page.evaluate(f"() => {_message_text_js(0)}")
        _reload(page)
        _wait(page, _reply_js(0, "r.done"), "the original reply after reload", 60_000)
        assert _replies(page)[0]["id"] == original
        assert "Stopped" not in page.evaluate(f"() => {_message_text_js(0)}")
        _wait(page, _reply_js(-1, "all.length === 2 && r.done && r.text.includes('BROWSER_CORRECTION')"),
              "continued answer after the tool")
        assert sum("BROWSER_CORRECTION" in t for t in _user_texts(page)) == 1
    finally:
        page.remove_listener("request", observe)
        if os.path.exists(hold):
            os.remove(hold)


def _from(texts: list, word: str) -> list:
    """The reply's words in each text, from `word` on (Open WebUI's status
    line, "Thinking...", can sit above them); texts with none are left out."""
    return [t[t.index(word):] for t in texts if word in t]


def _reload_mid(page, reply: int, word: str, full: str) -> tuple:
    """Reload while reply `reply` is being written: (its words just before the
    reload, every text of its words after it, up to its end)."""
    rid = _replies(page)[reply]["id"]
    before = _from(_seen(page, rid), word)[-1]
    _reload(page)
    _wait(page, _reply_js(reply, f"r.text.includes({json.dumps(full)})"), "the reply's end after the reload")
    after = _from(_seen(page, rid), word)
    assert after and all(full.startswith(t) for t in after), (
        f"after the reload the reply showed words out of order or with a gap: {_tails(after)}")
    assert any(t != full for t in after), f"the reply did not show part way through after the reload: {_tails(after)}"
    return before, after


@pytest.mark.usefixtures("saved_queue")
def test_a_reload_mid_reply_shows_the_answer_so_far_and_keeps_going(page, token):
    """Reload mid-reply: after the reload the reply shows the answer so far,
    from its first word, and keeps growing to its end, in one message. Twice:
    a plain reply (Open WebUI keeps its mid-turn copy itself), then a reply the
    Pipe writes itself, a run kept going by a message sent while it ran: there
    nothing the reply already showed is gone after the reload."""
    full = _slow("BROWSER_RELOAD", 30)
    capture.new_chat(page)
    chat_id = capture.send(page, "E2E_SLOW:30 BROWSER_RELOAD")
    _wait(page, _reply_js(0, "r.text.includes('BROWSER_RELOAD slow-1 slow-2 slow-3')"), "the reply part way through")
    rid = _replies(page)[0]["id"]
    _reload(page)
    assert chat_id in page.url
    _wait(page, _reply_js(0, "r.text.includes('slow-6')"), "the reply growing after the reload")
    after = _from(_seen(page, rid), "BROWSER_RELOAD")
    assert all(full.startswith(t) for t in after), (
        f"after the reload the reply showed words out of order or with a gap: {_tails(after)}")

    _queue_text(page, "E2E_ECHO: BROWSER_RELOAD_ANSWER")
    shown = max(int(n) for n in re.findall(r"slow-(\d+)", _from(_seen(page, rid), "BROWSER_RELOAD")[-1]))
    _wait(page, _reply_js(0, f"r.text.includes('slow-{shown + 2} ')"), "the kept reply two words further")
    before, after = _reload_mid(page, 0, "BROWSER_RELOAD", full)
    assert len(after[0]) >= len(before), (
        f"the reload lost words the reply had shown: before {before[-60:]!r}, after {after[0][-60:]!r}")
    _both_answered(page, token, full, "BROWSER_RELOAD_ANSWER")


def _turn_over(needle: str) -> str:
    """The chat's only reply is done, shows `needle`, and Stop is gone."""
    done = _reply_js(0, f"r.done && r.text.includes({json.dumps(needle)})")
    return f"() => ({STOP_GONE})() && ({done})()"


def _cards(page, message_id: str) -> list:
    """Every state of one reply's tool cards: {rows, running, text}."""
    return [json.loads(c) for c in page.evaluate("(id) => (window.__cardsBy || {})[id] || []", message_id)]


def _open_card(page, reply: int, row: str, opened: str = "output") -> str:
    """Open the reply's card whose row reads `row`; its text once open, which shows `opened`
    (Open WebUI's "Output" heading, which an agent view has none of)."""
    card = page.locator(".chat-assistant").nth(reply).locator("[role=button]", has_text=row).first
    card.click()
    _wait(page, f"""() => [...document.querySelectorAll('.chat-assistant')].at({reply})
                     .innerText.toLowerCase().includes({json.dumps(opened.lower())})""",
          f"the {row!r} card open", 10_000)
    return page.evaluate(f"() => [...document.querySelectorAll('.chat-assistant')].at({reply}).innerText")


# E2E_CARDS's two cards as their rows read once done: by the tool's name, or from AGENT_VIEWS by
# what they did (e2e/fake_llm.py CARDS_MISSING_FILE, CARDS_SLOW_COMMAND).
CARDS_ROWS = ["View Result from read ❌", "View Result from exec"]
CARDS_VIEW_ROWS = ["Read e2e-cards-missing.txt", "Ran sleep 6; echo e2e-cards-slept"]
# An opened command view: the `$ command` line and the output under it, in one block that scrolls
# (ToolCallDisplay's `max-h-80 overflow-y-auto` <pre>).
OPEN_COMMAND_VIEW_JS = """() => {
  const pre = [...[...document.querySelectorAll('.chat-assistant')][0].querySelectorAll('pre')]
    .find(p => p.innerText.startsWith('$ sleep 6'));
  if (!pre) return null;
  const css = getComputedStyle(pre);
  return {text: pre.innerText, overflowY: css.overflowY, maxHeight: css.maxHeight};
}"""


def _assert_card_icons(page) -> None:
    """The failed card has its failed mark and the other its done mark, as this Open WebUI draws them (card_marks)."""
    got = page.evaluate(card_marks.card_icons_js(_owui_version()))
    assert got == card_marks.expected_icons(_owui_version()), got


def test_tool_cards_show_running_failed_and_done(page):
    """Tool cards: a failed call shows ❌ (and the red X) as soon as it fails; a long call
    shows running, below the text the reply wrote before it, then done; each
    opens to its input and output; the same after a reload. The scripted
    model reads a file that is not there, then runs `sleep 6`. From AGENT_VIEWS the exec
    card is Open WebUI's command view: "Running sleep 6..." then "Ran sleep 6...", opened to
    `$ sleep 6...` and its output in one scrollable block (ELI-609)."""
    views = _agent_views()
    exec_word, done_rows = ("sleep 6", CARDS_VIEW_ROWS) if views else ("exec", CARDS_ROWS)
    capture.new_chat(page)
    capture.send(page, "E2E_CARDS")
    _wait(page, _turn_over("E2E_CARDS_END"), "the reply's end")
    reply = _replies(page)[0]
    states = _cards(page, reply["id"])
    shown = [(s["rows"], s["running"]) for s in states]
    running_row = "Running sleep 6" if views else "Preparing exec"
    running = [s for s in states if s["running"] and any(r.startswith(running_row) for r in s["rows"])]
    assert running, f"the exec card never showed running: {shown}"
    for s in states:
        t = s["text"]
        if "E2E_CARDS_MID" in t and exec_word in t:
            assert t.index("E2E_CARDS_MID") < t.index(exec_word), (
                f"a card showed above the text written before it: {t[-160:]!r}")
    failed_live = [s for s in states if "E2E_CARDS_END" not in s["text"] and s["failed"]
                   and (views or any("read ❌" in r for r in s["rows"]))]
    assert failed_live, f"the failed read never showed failed while the reply ran: {shown}"
    final = states[-1]
    assert final["rows"] == done_rows and not final["running"], shown[-1]
    # The failed card has the red X, the other the green check (ELI-278); from 0.14.1 the failed card's X, the other nothing.
    _assert_card_icons(page)

    if views:
        assert "e2e-cards-slept" in _open_card(page, 0, done_rows[1], opened="$ sleep 6")
        block = page.evaluate(OPEN_COMMAND_VIEW_JS)
        assert block and "e2e-cards-slept" in block["text"], block
        assert block["overflowY"] == "auto" and block["maxHeight"] != "none", block
        assert "tool call failed" in _open_card(page, 0, done_rows[0], opened="tool call failed")
    else:
        assert "e2e-cards-slept" in _open_card(page, 0, done_rows[1])
        assert "tool call failed" in _open_card(page, 0, "View Result from read")

    _reload(page)
    _wait(page, _reply_js(0, "r.done && r.text.includes('E2E_CARDS_END')"), "the reply after a reload", 60_000)
    rows = page.evaluate("() => [...document.querySelectorAll('.chat-assistant')][0]"
                         ".querySelectorAll('[role=button]').length")
    text = _replies(page)[0]["text"]
    assert rows == 2 and all(r in text for r in done_rows), text[-200:]
    _assert_card_icons(page)


def _open_status(page) -> None:
    page.locator('button[aria-label="OpenClaw status"]').click()
    page.wait_for_selector("[data-testid=openclaw-status-modal-root]", timeout=30_000)


# The Pipe's channel judge (`sessions.companion.ask`) asks this. From OpenClaw 2026.12.6 a stack with no
# utility model has the session's model answer it, so its request carries the thread's new messages too.
CHANNEL_JUDGE_ASK = "Reply exactly YES or NO"


def _turn_requests(marker: str) -> list:
    """The model requests of the runs whose messages carry `marker`, not the channel judge's."""
    return [r for r in _fake_llm_requests()
            if marker in json.dumps(r["request"]) and CHANNEL_JUDGE_ASK not in json.dumps(r["request"])]


def _fake_llm_requests() -> list:
    """The scripted model's request log (the stack's E2E_FAKE_LLM_LOG)."""
    # The fake model may be writing its next line right now: a last line without its newline is
    # not finished yet and is left for the next read.
    with open(os.environ["E2E_FAKE_LLM_LOG"], encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.endswith("\n") and line.strip()]


def test_the_status_dialog_compacts_the_chat(page):
    """Status dialog + Compact: the composer's Status button opens the dialog
    with this chat's context numbers; Compact shows "Compacting…", the
    session is compacted (its summary request reaches the model), and the
    dialog comes back with the numbers. On OpenClaw 2026.10.10 a new
    session's row has no totals after its first run: the numbers come from
    the run's own usage (ELI-223)."""
    nonce = f"BROWSER_COMPACT_{os.getpid()}_{len(_fake_llm_requests())}"
    capture.new_chat(page)
    capture.send(page, f"E2E_ECHO: {nonce}")
    _wait(page, _turn_over(nonce), "the reply")
    _open_status(page)
    context = "#openclaw-status-section-context"
    numbers = f"""() => {{ const s = document.querySelector('{context}');
      return !!s && /\\d+ \\/ 200k tokens/.test(s.innerText) && [...s.closest('.claw-window').querySelectorAll('header button.compact')]
        .some(b => b.textContent.trim() === 'Compact'); }}"""
    _wait(page, numbers, "the context numbers and the Compact button", 60_000)
    page.locator(f"{capture.STATUS_ROOT} button.compact").click()
    _wait(page, f"""() => (window.__dialog || []).some(t => t.includes('Compacting'))
                     && ({numbers})()""", "Compacting…, then the numbers again")
    summaries = [r for r in _fake_llm_requests()
                 if fake_llm.is_summary_request(r["request"].get("messages"))
                 and nonce in json.dumps(r["request"])]
    assert summaries, "no summary request for this chat reached the model: the session was not compacted"
    page.keyboard.press("Escape")


def test_a_compaction_the_gateway_refuses_shows_its_error(page):
    """Status dialog + Compact, refused (ELI-209): the model refuses the
    summary, so the Gateway's compaction fails and its reply says so. The
    dialog showed "Compacting…" and then the same numbers, as if it had
    worked. It says the compaction failed, with the Gateway's reason, and
    keeps the numbers."""
    nonce = f"BROWSER_COMPACT_FAIL_{os.getpid()}_{len(_fake_llm_requests())}"
    capture.new_chat(page)
    capture.send(page, f"E2E_ECHO: E2E_COMPACT_FAIL {nonce}")
    _wait(page, _turn_over(nonce), "the reply")
    _open_status(page)
    context = "#openclaw-status-section-context"
    numbers = f"""() => {{ const s = document.querySelector('{context}');
      return !!s && /\\d+ \\/ 200k tokens/.test(s.innerText); }}"""
    _wait(page, f"() => ({numbers})() && !!document.querySelector('{capture.STATUS_ROOT} button.compact')",
          "the context numbers and the Compact button", 60_000)
    page.locator(f"{capture.STATUS_ROOT} button.compact").click()
    _wait(page, f"""() => (window.__dialog || []).some(t => t.includes('Compacting'))
                     && !document.body.innerText.includes('Compacting…') && ({numbers})()""",
          "Compacting…, then the dialog back")
    refused = [r for r in _fake_llm_requests()
               if r["reply"].get("http_error") and nonce in json.dumps(r["request"])]
    assert refused, "precondition: the model never refused this chat's summary request"
    shown = page.locator(context).inner_text()
    assert "Compaction failed" in shown, f"the dialog shows no failure after a refused compaction: {shown!r}"
    page.keyboard.press("Escape")


def test_a_compaction_mid_reply_shows_in_the_reply(page):
    """The run reports a context compaction in the middle of the reply
    (ELI-283; the stack's e2e_compact tool makes it, as Claude Code's
    compaction does on claude-cli): the reply shows a collapsed "Context
    compacted" block where it happened, between the text before and after
    it, and keeps it after a reload."""
    nonce = f"BROWSER_COMPACT_{os.getpid()}_{len(_fake_llm_requests())}"
    capture.new_chat(page)
    capture.send(page, f"E2E_COMPACT_MARK {nonce}")
    _wait(page, _turn_over(f"E2E_COMPACT_AFTER {nonce}"), "the reply")
    block = f"""() => {{
      const replies = document.querySelectorAll('.chat-assistant');
      const last = replies[replies.length - 1];
      if (!last) return false;
      // Open WebUI draws <details> as its own collapsible, not a native
      // <summary>: closed, it shows the title and hides the body.
      const t = last.innerText, at = t.indexOf('Context compacted');
      return at >= 0 && !t.includes('Older messages in this conversation were summarized')
        && t.indexOf('E2E_COMPACT_BEFORE {nonce}') >= 0
        && t.indexOf('E2E_COMPACT_BEFORE {nonce}') < at && at < t.indexOf('E2E_COMPACT_AFTER {nonce}');
    }}"""
    _wait(page, block, "a collapsed 'Context compacted' block between the reply's text")
    page.reload()
    _wait(page, block, "the block again after a reload")


TAKEOVER_LINK = "https://takeover.e2e.invalid/control/E2eTakeoverSession0001"   # e2e/fake_llm.py


@pytest.fixture
def control_link_pattern(token):
    """CONTROL_LINK_PATTERN set to match e2e/fake_llm.py's takeover link, then put back."""
    fid = capture.MODEL.split(".", 1)[0]
    before = capture.api("GET", f"/api/v1/functions/id/{fid}/valves", token=token) or {}
    capture.api("POST", f"/api/v1/functions/id/{fid}/valves/update",
                {**before, "CONTROL_LINK_PATTERN": r"https://takeover\.e2e\.invalid/control/\w+"}, token)
    yield
    capture.api("POST", f"/api/v1/functions/id/{fid}/valves/update", before, token)


def test_a_takeover_link_shows_in_the_reply_while_its_run_waits(page, control_link_pattern):
    """ELI-318: the agent hands its browser to the user with a link printed
    by a command and waits. The link shows in the reply as "Take control" while
    the run waits, in the page itself (not in a sandboxed embed, where the
    takeover page and an expired sign-in's login page refuse to load), opens
    in a new tab, and stays after the run ends and a reload."""
    token = f"t{os.getpid()}_{len(_fake_llm_requests())}"
    hold = os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"hold-{token}")   # fake_llm hold_file
    link = f"a[href={json.dumps(TAKEOVER_LINK)}]"
    capture.new_chat(page)
    try:
        capture.send(page, f"E2E_TAKEOVER {token}")
        _wait(page, f"() => !!document.querySelector('{link}')", "the Take control link while the run waits")
        assert not _replies(page)[0]["done"], "the reply ended before the link showed"
        anchor = page.locator(link)
        assert anchor.count() == 1, anchor.count()
        assert "Take control" in anchor.inner_text(), anchor.inner_text()
        assert anchor.get_attribute("target") == "_blank", anchor.evaluate("a => a.outerHTML")
    finally:
        open(hold, "w").close()
    _wait(page, _turn_over("E2E_TAKEOVER_END"), "the reply's end")
    _reload(page)
    _wait(page, f"() => document.querySelectorAll('{link}').length === 1", "the link after a reload")
    os.remove(hold)


def test_the_subagent_drawer_follows_a_running_child_to_its_end(page):
    """Sub-agent drawer: the Status dialog lists the running sub-agent;
    its row opens the drawer, which shows it running and then, with nothing
    clicked, done with the child's whole reply."""
    child = "E2E_CHILDTASK " + " ".join(f"slow-{i}" for i in range(1, 21))
    capture.new_chat(page)
    capture.send(page, "E2E_SPAWN one helper")
    _wait(page, _turn_over("E2E_SPAWNED"), "the parent's reply")
    _open_status(page)
    section = "#openclaw-status-section-subagents"
    _wait(page, f"""() => {{ const s = document.querySelector('{section}');
                     return !!s && s.innerText.includes('E2E_CHILDTASK') && s.innerText.includes('Running'); }}""",
          "the running sub-agent in the Status dialog", 60_000)
    page.locator(f"{section} button", has_text="E2E_CHILDTASK").first.click()
    page.wait_for_selector("[data-testid=openclaw-drawer-root]", timeout=30_000)
    _wait(page, f"""() => {{ const c = document.getElementById('openclaw-drawer-chip');
                     const s = document.getElementById('openclaw-drawer-stream');
                     return !!c && c.textContent.trim() === 'Done' && s.innerText.includes({json.dumps(child)}); }}""",
          "the drawer showing the child done, with its whole reply")
    drawer = [json.loads(d) for d in page.evaluate("() => window.__drawer || []")]
    assert drawer[0]["chip"] == "Running", f"the drawer did not open on the running child: {drawer[:3]}"
    assert "E2E_CHILDTASK" in page.locator("[data-testid=openclaw-drawer-root]").inner_text()


def test_subagents_whose_sessions_were_deleted_stay_listed_with_their_errors(page, token):
    """ELI-276, ELI-277: sub-agents spawned with cleanup "delete" lose their
    sessions seconds after they end, and the Status dialog listed none of
    them. A failed one's error read the Gateway's canned copy for its class
    ("needs a short break" for a 402 billing error). Both stay listed after
    the delete, the failed one with what its run reported, and its drawer
    opens and says why its run is not there."""
    capture.new_chat(page)
    capture.send(page, "E2E_SPAWN_CLEANUP")
    _wait(page, _turn_over("E2E_CLEANUP_SPAWNED"), "the parent's reply")
    me = capture.api("GET", "/api/v1/auths/", token=token)
    key = f"agent:main:openwebui-{me['id']}-{_chat_id(page)}"

    def ran(task):
        return any(task in json.dumps(r["request"]) and "[Subagent Task]" in json.dumps(r["request"])
                   for r in _fake_llm_requests())
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and not (ran("E2E_CLEAN_OK") and ran("E2E_CLEAN_FAIL") and not (
            capture.gateway_call("sessions.list", {"spawnedBy": key, "limit": 10}).get("sessions"))):
        time.sleep(1)
    assert ran("E2E_CLEAN_OK") and ran("E2E_CLEAN_FAIL"), "precondition: a child never reached the model"
    assert not capture.gateway_call("sessions.list", {"spawnedBy": key, "limit": 10}).get("sessions"), \
        "precondition: the Gateway kept a child's session"

    _open_status(page)
    # Nothing runs, so the section opens folded, its count in its title.
    _wait(page, f"""() => {{ const f = document.querySelector('{capture.STATUS_ROOT} [data-openclaw-fold=subagents]');
                     return !!f && /subagents\\s*2\\b/i.test(f.innerText); }}""",
          "both deleted sub-agents counted in the Status dialog", 60_000)
    capture.open_fold(page, "subagents")
    section = "#openclaw-status-section-subagents"
    _wait(page, f"""() => {{ const s = document.querySelector('{section}');
                     return !!s && s.innerText.includes('clean ok') && s.innerText.includes('clean fail'); }}""",
          "both deleted sub-agents listed", 60_000)
    shown = page.locator(section).inner_text()
    # The run's own error (the Gateway's text for the provider's 402), then
    # the canned summary it picked for the row.
    assert "returned a billing error" in shown and "| 402 (Gateway: " in shown, shown
    page.locator(f"{section} button", has_text="clean fail").first.click()
    page.wait_for_selector("[data-testid=openclaw-drawer-root]", timeout=30_000)
    _wait(page, """() => { const c = document.getElementById('openclaw-drawer-chip');
                     const r = document.querySelector('[data-testid=openclaw-drawer-root]');
                     return !!c && c.textContent.trim() === 'Failed' && r.innerText.includes('removed when it ended'); }""",
          "the deleted child's drawer, failed, saying why its run is gone", 30_000)
    assert "returned a billing error" in page.locator("[data-testid=openclaw-drawer-root]").inner_text()


BG_AGENT_TITLE = "E2E background agent"   # e2e/fake_llm.py BG_AGENT_TITLE


def test_the_status_dialog_lists_a_background_agent_while_its_reply_runs(page):
    """Status dialog mid-reply (ELI-186): a reply that started an Agent in
    the background and is still running. Background and In-process agents
    list that agent while the reply runs, not only once it has ended. The
    scripted model calls the stack's Agent tool (e2e/agent-tool), then runs a
    command that waits for a file this test writes."""
    token = f"t{os.getpid()}_{len(_fake_llm_requests())}"
    # e2e/fake_llm.py bg_agent_gate
    gate = os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"bg-agent-gate-{token}")
    capture.new_chat(page)
    try:
        capture.send(page, f"E2E_BG_AGENT {token}")
        _wait(page, _reply_js(0, "r.text.includes('E2E_BG_AGENT_MID') && !r.done"), "the reply running past its Agent call")
        _open_status(page)
        # Background lists it running; In-process agents counts it (its fold
        # opens by itself only for an agent the reply runs in the foreground).
        for section, shown in (("background", BG_AGENT_TITLE), ("agents", "In-process agents 1")):
            _wait(page, f"""() => {{ const s = document.querySelector('#openclaw-status-section-{section}');
                             return !!s && s.innerText.replace(/\\s+/g,' ').includes({json.dumps(shown)}); }}""",
                  f"the background agent in the Status dialog's {section} section", 60_000)
        # The reply cannot end before the gate exists: this was mid-reply.
        assert not _replies(page)[0]["done"], "the reply ended before the dialog listed its agent"
        background = page.locator("#openclaw-status-section-background").inner_text()
        assert "Running" in background, background
        page.keyboard.press("Escape")
    finally:
        open(gate, "w").close()
    _wait(page, _turn_over("E2E_BG_AGENT_END"), "the reply's end")
    os.remove(gate)


BG_EXEC_TITLE, BG_EXEC_COMMAND = "E2E background sleep", "sleep 25; echo e2e-bg-done"   # e2e/fake_llm.py


def test_a_background_command_reads_by_its_title_and_a_tap_shows_the_command(page):
    """ELI-232: a command left running in the background is listed by the
    title its exec call gave it, its first real command under it, and the
    whole command on hover and on a tap, not the raw command as its title."""
    capture.new_chat(page)
    capture.send(page, "E2E_BG_EXEC")
    _wait(page, _turn_over("E2E_BG_STARTED"), "the reply that leaves the command running")
    _open_status(page)
    section = "#openclaw-status-section-background"
    _wait(page, f"""() => {{ const s = document.querySelector('{section}');
                     return !!s && s.innerText.includes({json.dumps(BG_EXEC_TITLE)}); }}""",
          "the command in the Background section, by its title", 60_000)
    row = page.locator(f"{section} [data-openclaw-bg-row]", has_text=BG_EXEC_TITLE).first
    assert "Command · sleep 25" in row.inner_text(), row.inner_text()
    trigger = row.locator("button.claw-row")
    assert trigger.get_attribute("title") == BG_EXEC_COMMAND
    assert row.locator("[data-openclaw-command]:visible").count() == 0
    trigger.click()
    assert row.locator("[data-openclaw-command]").inner_text() == BG_EXEC_COMMAND
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=capture.BASE)
    try:
        row.get_by_role("button", name="Copy code", exact=True).click()
        row.get_by_role("button", name="Copied", exact=True).wait_for()
        assert page.evaluate("navigator.clipboard.readText()") == BG_EXEC_COMMAND
    finally:
        page.context.clear_permissions()
    trigger.click()
    row.locator("[data-openclaw-command]").wait_for(state="detached")   # once it has closed
    page.keyboard.press("Escape")


def test_a_background_command_that_ends_shows_done_in_the_open_dialog(page):
    """ELI-256: with the Status dialog left open, a background command that
    ended kept its row "Running", its timer counting up, until the dialog was
    closed and opened again. The Gateway pushes nothing when it ends, so the
    open dialog has to read the section again while a row runs."""
    capture.new_chat(page)
    capture.send(page, "E2E_BG_EXEC")
    _wait(page, _turn_over("E2E_BG_STARTED"), "the reply that leaves the command running")
    _open_status(page)
    row = "#openclaw-status-section-background [data-openclaw-bg-row]"
    has = f"""(want) => {{ const r = [...document.querySelectorAll('{row}')]
                  .find(e => e.innerText.includes({json.dumps(BG_EXEC_TITLE)}));
                  return !!r && r.innerText.includes(want); }}"""
    page.wait_for_function(has, arg="Running", timeout=60_000)
    # sleep 25: the same dialog, never closed, shows it done.
    page.wait_for_function(has, arg="Done", timeout=90_000)
    assert page.locator("[data-testid=openclaw-status-modal-root]").count() == 1
    page.keyboard.press("Escape")


def _gateway_call(method: str, params: dict) -> dict:
    out = subprocess.run(["openclaw", "gateway", "call", method, "--json", "--params", json.dumps(params)],
                         capture_output=True, text=True, timeout=90)
    assert out.returncode == 0, f"{method} failed: {out.stderr[-1500:]}"
    return json.loads(out.stdout[out.stdout.find("{"):])


def _chat_session_key(page) -> str:
    """This page's chat's session key: its user (OWUI's /auths with the page's
    own token) and the chat id in the address."""
    chat_id = re.search(r"/c/([0-9a-f-]{36})", page.url).group(1)
    me = page.evaluate("""async () => {
        const token = localStorage.getItem('token');
        const headers = token ? {Authorization: 'Bearer ' + token} : {};
        const response = await fetch('/api/v1/auths/', {headers});
        if (!response.ok) throw new Error('Session lookup: HTTP ' + response.status);
        return response.json();
    }""")
    return f"agent:main:openwebui-{me['id']}-{chat_id}"


SESSIONS_PAGE = 50   # rows per sessions.list call


def _listed_sessions(search: str) -> list:
    """Every session sessions.list finds for `search`, page by page."""
    out = []
    while True:
        page = _gateway_call("sessions.list", {"search": search, "limit": SESSIONS_PAGE,
                                                "offset": len(out)}).get("sessions") or []
        out += page
        if len(page) < SESSIONS_PAGE:
            return out


# The Open WebUI release that saves side chats as chats of their own.
SAVED_SIDE_CHATS = (0, 13, 1)
# The Open WebUI release whose chat, opened from the sidebar, no longer focuses its input.
UNFOCUSED_CHAT_LOAD = (0, 13, 1)
# The Open WebUI release whose chat load is one GET, with no tags request after
# it, and whose tab joins the chat's room (and refreshes) only once it is answered.
SINGLE_GET_CHAT_LOAD = (0, 13, 5)
# The Open WebUI release that draws a card the Pipe gives `provider_data` as its agent view
# (ELI-609): an exec card's row reads "Running <command>" / "Ran <command>", not the tool's name,
# and opens to the command and its output in a scrollable block.
AGENT_VIEWS = (0, 13, 4)
# How every E2E_HOLD command starts (e2e/fake_llm.py), so its card's row shows it from AGENT_VIEWS.
# From this Open WebUI the chat row's menu button is aria-label="More" (Sidebar/ChatItem.svelte), before it "Chat Menu".
CHAT_MENU_MORE = (0, 14, 1)
HOLD_COMMAND_HEAD = "for i in $(seq 450)"
# A `_reply_js` predicate: the reply runs its E2E_HOLD command, its card named by the tool or the command.
RUNNING_HOLD = f"(r.text.includes('exec') || r.text.includes({json.dumps(HOLD_COMMAND_HEAD)})) && !r.done"


@functools.cache
def _owui_version() -> tuple:
    """Open WebUI's version, as (major, minor, patch)."""
    return tuple(int(n) for n in re.findall(r"\d+", capture.api("GET", "/api/version")["version"])[:3])


def _agent_views() -> bool:
    """Whether this Open WebUI draws exec and read cards as its agent views (AGENT_VIEWS)."""
    return _owui_version() >= AGENT_VIEWS


def _session_user_texts(key: str) -> list:
    """The text of each user message in a session, oldest first."""
    out = []
    for m in _gateway_call("chat.history", {"sessionKey": key, "limit": 50}).get("messages") or []:
        if m.get("role") == "user":
            c = m.get("content")
            out.append(c if isinstance(c, str) else "\n".join(
                p.get("text", "") for p in c or [] if isinstance(p, dict)))
    return out


# The side chat's panels, as elements whose text is the side chat's. Up to 0.13.3 a side
# chat is ChatTabs/SideChat.svelte, whose messages sit in `side-chat-input-<uuid>-messages`.
# From 0.13.4 it is a chat tab (Tabs/ChatTab.svelte, a whole embedded Chat) in its own
# `chat-panel-<uuid>-view` tabpanel; the main chat is `chat-panel-main-chat-view` and a
# channel or note opened beside it is `chat-panel-page%3A<id>-view`.
SIDE_PANELS = ("[...document.querySelectorAll('[id^=\"side-chat-input-\"][id$=\"-messages\"], "
               "[role=tabpanel][id^=\"chat-panel-\"][id$=\"-view\"]')]"
               ".filter(e => e.id !== 'chat-panel-main-chat-view' && !e.id.startsWith('chat-panel-page'))")


def test_a_side_chat_answers_from_the_chat_it_was_opened_from(page):
    """`/btw` (Open WebUI 0.13): the side chat runs in its own session (a temporary
    one up to 0.13.0, its own saved chat's from 0.13.1), whose first message brings
    the chat's messages, so it answers from them; the chat's own session gets
    nothing. The scripted model echoes the first `E2E_ECHO:` line it sees, and
    only the chat's message has one."""
    tag = f"BROWSER_SIDE_{time.time_ns() % 10**8}"
    capture.new_chat(page)
    capture.send(page, f"E2E_ECHO: {tag}")
    _wait(page, _turn_over(tag), "the reply")
    key = _chat_session_key(page)
    before = _gateway_call("chat.history", {"sessionKey": key, "limit": 50}).get("messages")

    box = page.locator("#chat-input")
    box.click()
    page.keyboard.type("/btw what did I ask you to say?", delay=5)
    page.locator("#send-message-button").click()
    side = SIDE_PANELS
    _wait(page, f"() => {side}.some(e => e.innerText.includes({json.dumps(tag)}))",
          "the side chat's reply from the chat's message")

    after = _gateway_call("chat.history", {"sessionKey": key, "limit": 50}).get("messages")
    assert after == before, "the chat's own session changed"
    # Up to 0.13.0 a side chat is temporary ("-temporary:<id>"). From 0.13.1 it
    # is a saved chat with its own id, so its session is an ordinary chat's.
    user = key.rsplit("-", 5)[0].lower() + "-"
    temporary = user + "temporary:"
    sides = [s["key"] for s in _listed_sessions(user) if s["key"].startswith(user) and s["key"] != key]
    sides = [k for k in sides if k.startswith(temporary) == (_owui_version() < SAVED_SIDE_CHATS)]
    first = [(k, t) for k in sides for t in _session_user_texts(k)[:1] if "what did I ask you to say?" in t]
    assert any(f"E2E_ECHO: {tag}" in t for _, t in first), f"side sessions {sides}: {first}"


def test_the_claw_button_opens_the_chats_status_with_a_side_chat_open(page):
    """A side chat's panel renders its own messages after the chat's (0.13.2
    copies the chat's message ids and adds its own): the Claw button still
    names the chat's latest message, so the dialog opens."""
    capture.new_chat(page)
    capture.send(page, "E2E_ECHO: claw with a side chat")
    _wait(page, _turn_over("claw with a side chat"), "the chat's reply")
    page.locator("#chat-input").click()
    page.keyboard.type("/btw E2E_ECHO: side note", delay=5)
    page.locator("#send-message-button").click()
    side = SIDE_PANELS
    _wait(page, f"() => {side}.some(e => e.innerText.includes('side note'))", "the side chat's reply")
    _open_status(page)


def test_an_ask_user_question_in_a_side_chat_is_answered_in_its_panel(page):
    """The side panel never joins its own chat, so no tab is on record for it:
    the card goes to the tab that asked, and shows in the panel above its
    message box. The clicked option is the tool's answer, in the side chat."""
    capture.new_chat(page)
    capture.send(page, "E2E_ECHO: side question parent")
    _wait(page, _turn_over("side question parent"), "the chat's reply")
    box = page.locator("#chat-input")
    box.click()
    page.keyboard.type("/btw E2E_ASK_TOOL", delay=5)
    page.locator("#send-message-button").click()
    _wait(page, "() => document.body.innerText.includes('Which database?') "
                "&& !!document.querySelector('input[placeholder=\"Type your answer\"]')",
          "the ask_user card in the side panel")
    page.locator("section button", has=page.locator("span", has_text="SQLite")).first.click()
    side = SIDE_PANELS
    _wait(page, f"() => {side}.some(e => e.innerText.includes('E2E_ASK_TOOL_RESULT answered Database: SQLite'))",
          "the side chat's reply with the tool's answer")


def test_the_open_status_dialog_follows_this_chats_schedule(page):
    """Scheduled section: a job added for this chat while the dialog is open
    shows in it, counting down to its next run, and goes when it is removed,
    with the dialog never opened again: the Gateway's `cron` event refills
    it, no timer. A job for another session never shows."""
    capture.new_chat(page)
    capture.send(page, "E2E_ECHO: schedule")
    _wait(page, _turn_over("schedule"), "the reply")
    key = _chat_session_key(page)
    _open_status(page)
    section = "#openclaw-status-section-scheduled"
    shows = f"""(want) => {{ const s = document.querySelector('{section}');
                  return !!s && s.innerText.includes(want); }}"""
    # Folded at the open (nothing runs); a tap opens it and it stays open.
    from playwright.sync_api import expect
    count = page.locator(f"{section} button.fold small")
    expect(count).to_have_text("0", timeout=60_000)
    page.locator('[data-openclaw-fold-head="scheduled"]').click()
    page.wait_for_function(shows, arg="Nothing scheduled for this chat.", timeout=10_000)
    add = {"schedule": {"kind": "every", "everyMs": 2 * 3_600_000}, "agentId": "main",
           "payload": {"kind": "agentTurn", "message": "E2E check the build\nsecond line"},
           "delivery": {"mode": "none"}}
    mine = other = None
    try:
        mine = _gateway_call("cron.add", {"name": "e2e-sched-mine", "sessionTarget": f"session:{key}", **add})
        other = _gateway_call("cron.add", {"name": "e2e-sched-other", "sessionTarget": "isolated", **add})
        page.wait_for_function(shows, arg="e2e-sched-mine", timeout=30_000)
        text = page.locator(section).inner_text()
        expect(count).to_have_text("1")
        assert "Every 2 h" in text and "E2E check the build" in text and "second line" not in text, text
        assert re.search(r"in 1h5\dm|in 2h00m|in 1h59m", text), text
        assert "e2e-sched-other" not in text, text
        if os.environ.get("E2E_SHOTS"):
            page.locator("[data-testid=openclaw-status-modal-root]").screenshot(
                path=os.path.join(os.environ["E2E_SHOTS"], "scheduled.png"))
        _gateway_call("cron.remove", {"id": mine["id"]})
        mine = None
        page.wait_for_function(shows, arg="Nothing scheduled for this chat.", timeout=30_000)
        assert page.locator("[data-testid=openclaw-status-modal-root]").count() == 1
    finally:
        for job in (mine, other):
            if job:
                _gateway_call("cron.remove", {"id": job["id"]})
    page.keyboard.press("Escape")


# The drawer's close control (Back on both layouts) is on
# screen and is what a tap at its centre reaches; and the task shown whole
# scrolls inside its own box, which ends on screen.
DRAWER_CLOSABLE = """() => {
  const root = document.querySelector('[data-testid=openclaw-drawer-root]');
  const close = root && [...root.querySelectorAll('button')].find(b => /^Back$/.test(b.textContent.trim()));
  const body = root && root.querySelector('#openclaw-drawer-task [data-openclaw-block-text]');
  if (!close || !body) return 'no close control or task text';
  const r = close.getBoundingClientRect();
  const W = innerWidth, H = innerHeight;
  if (r.top < 0 || r.left < 0 || r.bottom > H || r.right > W) return 'close off screen: ' + JSON.stringify(r);
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  if (!hit || !close.contains(hit)) return 'close covered by ' + (hit ? hit.outerHTML.slice(0, 80) : null);
  const b = body.getBoundingClientRect();
  if (b.bottom > H) return 'task text runs off screen: bottom ' + b.bottom + ' > ' + H;
  if (body.scrollHeight <= body.clientHeight) return 'task text does not scroll: ' + body.scrollHeight + ' vs ' + body.clientHeight + ', ' + body.textContent.length + ' characters';
  return 'ok';
}"""


@pytest.mark.parametrize("screen", ["desktop", "phone"])
def test_a_long_task_shown_whole_keeps_the_drawer_closable(page, token, screen):
    """Sub-agent drawer, "Show all" on a long task (ELI-201): the task grew
    with no cap, past the bottom of the screen, and the user could not close the
    drawer. Shown whole, it scrolls in its own box and the close control
    stays in reach."""
    view = page if screen == "desktop" else capture.signed_in_page(page.context.browser, token, capture.SMALL_PHONE)
    try:
        capture.new_chat(view)
        capture.send(view, "E2E_SPAWN_LONG one helper")
        _wait(view, _turn_over("E2E_SPAWNED"), "the parent's reply")
        _open_status(view)
        section = "#openclaw-status-section-subagents"
        _wait(view, f"""() => {{ const s = document.querySelector('{section}');
                         return !!s && s.innerText.includes('E2E_CHILDTASK'); }}""",
              "the sub-agent in the Status dialog", 60_000)
        view.locator(f"{section} button", has_text="E2E_CHILDTASK").first.click()
        view.wait_for_selector('[data-testid=openclaw-drawer-root] [data-openclaw-more="task"]', timeout=30_000)
        view.locator('[data-testid=openclaw-drawer-root] [data-openclaw-more="task"]').click()
        _wait(view, """() => (document.querySelector('[data-openclaw-more="task"]') || {}).textContent.trim() === 'Show less'""",
              "the task shown whole", 10_000)
        # The box first holds the spawn card's preview (300 characters), which does not scroll; the task replaces it.
        _wait(view, drawer_waits.task_whole_js(fake_llm.LONG_SPAWN_TASK.splitlines()[-1]),
              "the whole task in the drawer's box", 30_000)
        verdict = view.evaluate(DRAWER_CLOSABLE)
        assert verdict == "ok", verdict
        view.locator("[data-testid=openclaw-drawer-root] button", has_text=re.compile(r"^Back$")).click()
        _wait(view, "() => !document.querySelector('[data-testid=openclaw-drawer-root]')", "the drawer closed", 10_000)
    finally:
        if view is not page:
            view.close()


# The task text's first line is what its box shows: the box is scrolled to the
# top and the first characters lie inside it, on screen.
TASK_SHOWS_FIRST_LINE = """() => {
  const body = document.querySelector('#openclaw-drawer-task [data-openclaw-block-text]');
  if (!body) return 'no task text';
  if (body.scrollTop !== 0) return 'task box scrolled to ' + body.scrollTop;
  // The task can start with a wrapper or a Svelte marker. Measure actual text.
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  let node = walker.nextNode();
  while (node && !node.data.trim()) node = walker.nextNode();
  if (!node) return 'no task characters';
  const range = document.createRange();
  range.setStart(node, 0);
  range.setEnd(node, Math.min(10, node.length));
  const r = range.getBoundingClientRect(), b = body.getBoundingClientRect();
  if (!r.width || !r.height) return 'empty text bounds';
  if (r.top < b.top - 1 || r.bottom > b.bottom + 1) return 'first line outside the box: ' + r.top + '..' + r.bottom + ' vs ' + b.top + '..' + b.bottom;
  if (b.top < 0 || b.bottom > innerHeight) return 'task box off screen: ' + b.top + '..' + b.bottom;
  return 'ok';
}"""


def test_show_less_puts_a_long_task_back_at_its_first_lines(page, token):
    """Sub-agent drawer (ELI-236): "Show all" on a long task, the task's box
    scrolled down, then "Show less". The two-line preview must show the
    task's first lines again, not two lines from wherever the box was
    scrolled to."""
    capture.new_chat(page)
    capture.send(page, "E2E_SPAWN_LONG one helper")
    _wait(page, _turn_over("E2E_SPAWNED"), "the parent's reply")
    _open_status(page)
    section = "#openclaw-status-section-subagents"
    _wait(page, f"""() => {{ const s = document.querySelector('{section}');
                     return !!s && s.innerText.includes('E2E_CHILDTASK'); }}""",
          "the sub-agent in the Status dialog", 60_000)
    page.locator(f"{section} button", has_text="E2E_CHILDTASK").first.click()
    more = page.locator('[data-testid=openclaw-drawer-root] [data-openclaw-more="task"]')
    more.wait_for(timeout=30_000)
    more.click()
    _wait(page, """() => (document.querySelector('[data-openclaw-more="task"]') || {}).textContent.trim() === 'Show less'""",
          "the task shown whole", 10_000)
    # "Show less" can show before the box has grown to the whole task: scroll it once it
    # overflows, or the scroll is a no-op and the test proves nothing.
    _wait(page, """() => {
      const body = document.querySelector('#openclaw-drawer-task [data-openclaw-block-text]');
      if (!body || body.scrollHeight <= body.clientHeight) return false;
      body.scrollTop = body.scrollHeight;
      return body.scrollTop > 0; }""", "the whole task's box, scrolled down", 10_000)
    more.click()
    _wait(page, """() => (document.querySelector('[data-openclaw-more="task"]') || {}).textContent.trim() === 'Show more'""",
          "the task clamped again", 10_000)
    verdict = page.evaluate(TASK_SHOWS_FIRST_LINE)
    assert verdict == "ok", verdict


def _prompts(token: str) -> dict:
    """Open WebUI's Workspace Prompts, by command."""
    return {p["command"]: p for p in capture.api("GET", "/api/v1/prompts/", token=token) or []}


def _wait_prompts(token: str, ok, what: str, timeout_s: float = 120) -> dict:
    return capture.poll(lambda: _prompts(token), ok, what, timeout_s)


def _slash_menu_js(command: str) -> str:
    return (f"() => [...document.querySelectorAll('#suggestions-container button span:first-child')]"
            f".some(s => s.innerText.trim() === {json.dumps(command)})")


def test_slash_commands_show_in_the_slash_menu_and_go_when_turned_off(page, token):
    """SYNC_SLASH_COMMANDS: the Gateway's commands show in the composer's /
    menu as prompts, excluded ones left out and a prompt someone made with
    the same command left as it was. Picking one puts the command in the
    composer and sending it runs it. Turned off, the synced prompts go and
    the hand-made one stays."""
    # The hand-made prompt takes a command the Gateway has, so the sync has one to skip.
    gateway = capture.gateway_call("commands.list", {"agentId": "main", "scope": "text"})["commands"]
    assert "whoami" in {c.get("name") for c in gateway}, "precondition: the Gateway has no /whoami"
    mine = capture.api("POST", "/api/v1/prompts/create",
                       {"command": "whoami", "name": "Mine", "content": "my own text"}, token)
    old = capture.pipe_valves(token, SYNC_SLASH_COMMANDS=True)
    try:
        _reload(page)  # a page load lists the models, which starts a sync
        prompts = _wait_prompts(token, lambda p: "help" in p, "the synced /help prompt")
        # Open WebUI runs a lone /status or /compact itself: excluded by default.
        for left_out in ("stop", "new", "status", "compact"):
            assert left_out not in prompts, sorted(prompts)
        assert prompts["whoami"]["content"] == "my own text", prompts["whoami"]
        # Skipped, not taken over: not the sync's (it marks its own), and the same row.
        assert prompts["whoami"]["id"] == mine["id"], prompts["whoami"]
        assert not (prompts["whoami"].get("meta") or {}).get("openclaw"), prompts["whoami"]
        assert prompts["help"]["meta"]["openclaw"]["command"] == "help", prompts["help"]
        assert prompts["help"]["content"].strip() == "/help", prompts["help"]
        capture.new_chat(page)
        page.locator("#chat-input").click()
        page.keyboard.type("/hel", delay=20)
        _wait(page, _slash_menu_js("help"), "/help in the / menu", 30_000)
        page.locator("#suggestions-container button", has=page.locator("span", has_text=re.compile(r"^help$"))).first.click()
        _wait(page, "() => document.querySelector('#chat-input').innerText.trim() === '/help'",
              "the command in the composer", 30_000)
        page.locator("#send-message-button").click()
        _wait(page, _last_assistant_js("t.includes('/commands for full list')"), "the /help reply")
    finally:
        capture.pipe_valves(token, **old)
        try:
            _reload(page)
            prompts = _wait_prompts(token, lambda p: "help" not in p, "the synced prompts removed")
            assert prompts.get("whoami", {}).get("content") == "my own text", sorted(prompts)
        finally:
            capture.api("DELETE", f"/api/v1/prompts/id/{mine['id']}/delete", token=token)


def _chat_id(page) -> str:
    m = re.search(r"/c/([0-9a-f-]{36})", page.url)
    assert m, f"no chat id in {page.url}"
    return m.group(1)


def test_a_reply_the_agent_starts_streams_into_the_open_tab_and_asks_there(page, token):
    """A reply the agent starts (a cron wake into the chat's session) shows
    in the tab open on the chat with no reload: a new message that streams
    word by word, then the question it ends with as a card in that tab.
    Answering the card reaches the agent. 2026.11.5 streams no text of it: the
    message comes whole, with the card."""
    capture.new_chat(page)
    capture.send(page, "E2E_ECHO: BROWSER_WAKE_CHAT")
    _wait(page, _turn_over("BROWSER_WAKE_CHAT"), "the first reply")
    me = capture.api("GET", "/api/v1/auths/", token=token)
    key = f"agent:main:openwebui-{me['id']}-{_chat_id(page)}"
    capture.schedule_wake(key, "E2E_WAKE_ASK", 2)
    _wait(page, _reply_js(1, "r.text.includes('E2E_WAKE_ASK_START') && r.text.includes('Which color?')"),
          "the agent's own reply in the open tab, with no reload")
    if not _hides_cron_run_output():
        texts = _seen(page, _replies(page)[1]["id"])
        assert any("slow-1" in t and "slow-6" not in t for t in texts), \
            f"the reply did not stream in the tab: {_tails(texts)}"
    capture.wait_js(page, "() => !!document.querySelector('input[placeholder=\"Type your answer\"]')",
                    "the question card in the open tab", TURN_MS)
    page.locator("section button", has=page.locator("span", has_text="Green")).first.click()
    capture.wait_js(page, "() => !document.querySelector('input[placeholder=\"Type your answer\"]')",
                    "the card gone after the answer", 30_000)
    _wait(page, _reply_js(-1, "r.text.includes('E2E_ANSWER_END')"), "the reply to the answer")
    reply = _replies(page)[-1]["text"]
    assert "Green" in reply.split("E2E_ANSWERED", 1)[1], reply[-200:]
    # One question, one answer: the reply keeps a single answered card, and a
    # reload neither asks again nor shows the question twice.
    saved = capture.api("GET", f"/api/v1/chats/{_chat_id(page)}", token=token)["chat"]["history"]["messages"]
    asks = [m for m in saved.values() if 'name="Ask User"' in (m.get("content") or "")]
    assert len(asks) == 1 and asks[0]["content"].count('name="Ask User"') == 1, [a["content"] for a in asks]
    page.reload()
    page.wait_for_selector("#chat-input", timeout=60_000)
    _wait(page, _reply_js(-1, "r.done && r.text.includes('E2E_ANSWER_END')"), "the answered reply after a reload")
    assert len(_replies(page)) == 2, [r["text"][-80:] for r in _replies(page)]
    assert not page.query_selector('input[placeholder="Type your answer"]'), "asked again after a reload"
    assert _replies(page)[-1]["text"].count("Which color?") <= 1, _replies(page)[-1]["text"]


def test_a_message_sent_from_a_page_that_missed_a_delivery_goes_after_it(page, token):
    """Another session's message lands in the chat while the open page still
    shows the old end (it missed the write, as a phone in the background
    does). The user's next message goes after that message's reply, not
    beside it: one branch, no 2/2, and the page shows the delivery above the
    new message with no reload."""
    capture.new_chat(page)
    capture.send(page, "E2E_ECHO: BROWSER_FORK_FIRST")
    _wait(page, _turn_over("BROWSER_FORK_FIRST"), "the first reply")
    chat_id = _chat_id(page)
    chat = capture.api("GET", f"/api/v1/chats/{chat_id}", token=token)["chat"]
    messages = chat["history"]["messages"]
    leaf = chat["history"]["currentId"]
    delivery, noted = str(uuid.uuid4()), str(uuid.uuid4())
    now = int(time.time())
    messages[delivery] = {"id": delivery, "parentId": leaf, "childrenIds": [noted], "role": "user",
                          "content": "BROWSER_FORK_DELIVERY", "timestamp": now,
                          "meta": {"internal": True, "type": "message"}, "models": chat.get("models")}
    messages[noted] = {"id": noted, "parentId": delivery, "childrenIds": [], "role": "assistant",
                       "content": "BROWSER_FORK_NOTED", "done": True, "timestamp": now,
                       "model": messages[leaf].get("model")}
    messages[leaf]["childrenIds"] = [*messages[leaf].get("childrenIds", []), delivery]
    chat["history"]["currentId"] = noted
    # Written the way another session's sender writes it, with no event: the page does not know.
    capture.api("POST", f"/api/v1/chats/{chat_id}", {"chat": chat}, token=token)
    noted_shown = "() => document.body.innerText.includes('BROWSER_FORK_NOTED')"
    assert not page.evaluate(noted_shown), "the page loaded the delivery: nothing stale to send from"

    _type_and_send(page, "E2E_ECHO: BROWSER_FORK_SECOND")
    second_done = _reply_js(-1, "r.done && r.text.includes('BROWSER_FORK_SECOND')")
    _wait(page, f"() => ({STOP_GONE})() && ({second_done})()", "the reply to the message sent from the stale page")
    _wait(page, noted_shown, "the delivery's reply above the new message, with no reload", 30_000)

    saved = capture.api("GET", f"/api/v1/chats/{chat_id}", token=token)["chat"]["history"]["messages"]
    mine = [m for m in saved.values() if m.get("role") == "user" and "BROWSER_FORK_SECOND" in (m.get("content") or "")]
    assert len(mine) == 1 and mine[0]["parentId"] == noted, \
        f"the message is not after the delivery: {[(m['id'], m.get('parentId')) for m in mine]}"
    beside = [mid for mid, m in saved.items() if m.get("parentId") == leaf]
    assert beside == [delivery], f"two branches under the old end: {beside}"
    _reload(page)
    _wait(page, f"() => ({noted_shown})() && {_user_message_js('BROWSER_FORK_SECOND')}",
          "the delivery and the new message on one branch after a reload", 60_000)


def test_stop_on_a_reply_the_agent_starts_stops_its_run(page, token):
    """Stop on a reply the agent started (a cron wake, ELI-192) in the open
    tab: the message ends, and so does the run. Before, the run went on to
    its end, its text shown nowhere. The run is aborted by its id. The
    scripted wake runs a command that waits for a file this
    test writes only once the run is over."""
    hold_token = f"stop{os.getpid()}_{len(_fake_llm_requests())}"
    # e2e/fake_llm.py hold_file
    hold = os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"hold-{hold_token}")
    capture.new_chat(page)
    capture.send(page, "E2E_ECHO: BROWSER_WAKE_STOP")
    _wait(page, _turn_over("BROWSER_WAKE_STOP"), "the first reply")
    me = capture.api("GET", "/api/v1/auths/", token=token)
    key = f"agent:main:openwebui-{me['id']}-{_chat_id(page)}"
    job = capture.schedule_wake(key, f"E2E_HOLD {hold_token}", 2)
    try:
        # 2026.11.5 holds the run's text back: it runs showing its command's card.
        running = "!r.done" if _hides_cron_run_output() else "r.text.includes('E2E_HOLD_START') && !r.done"
        _wait(page, _reply_js(1, running), "the agent's reply running in the open tab")
        page.locator('button[aria-label="Stop"]').click()
        _wait(page, _reply_js(1, "r.done"), "the reply ended by Stop", 30_000)
        deadline, runs = time.monotonic() + 60, []
        while not runs and time.monotonic() < deadline:
            runs = [e for e in capture.gateway_call("cron.runs", {"id": job}).get("entries") or []
                    if e.get("action") == "finished"]
    finally:
        open(hold, "w").close()
    assert runs, "the wake's run went on after Stop: its job never finished while the command held it"
    assert runs[0].get("status") != "ok", f"the wake's run ran to its end: {runs[0]}"
    history = capture.gateway_call("chat.history", {"sessionKey": key, "limit": 50})
    assert "E2E_HOLD_END" not in json.dumps(history.get("messages")), "the stopped run still answered"
    os.remove(hold)


def test_a_tab_that_loads_the_chat_as_the_agent_starts_a_reply_shows_it(page, token):
    """ELI-230: before 0.12.4 (open-webui#32761), loadChat
    fetched the chat, awaited its tags, then assigned the history it fetched
    first. A reply the agent starts in that window was introduced, merged,
    then overwritten: the tab never showed it
    until a reload. The second tab's tags are held until the reply's message
    is in the DB, which puts its introduction in that window every time. The
    tab shows the reply while it runs; the tab open all along shows it once,
    never blanked, also through the end's second send of it. From 0.13.5 the
    load fetches no tags: its chat GET, read before the reply exists, is held
    instead, so the tab draws a history without it and must still show it."""
    word = f"LOADRACE{os.getpid()}"
    capture.new_chat(page)
    capture.send(page, "E2E_ECHO: BROWSER_LOAD_RACE")
    _wait(page, _turn_over("BROWSER_LOAD_RACE"), "the first reply")
    chat_id = _chat_id(page)
    me = capture.api("GET", "/api/v1/auths/", token=token)
    key = f"agent:main:openwebui-{me['id']}-{chat_id}"

    def messages():
        return capture.api("GET", f"/api/v1/chats/{chat_id}", token=token)["chat"]["history"]["messages"]
    before = set(messages())
    late = page.context.new_page()
    held = []
    # From 0.13.5 the load is the chat GET alone: it is read now, before the reply
    # exists, and answered once the reply is in the DB, the same window.
    single_get = _owui_version() >= SINGLE_GET_CHAT_LOAD
    path = f"/api/v1/chats/{chat_id}" + ("" if single_get else "/tags")

    def hold(route):
        if single_get and held:
            route.continue_()
        else:
            held.append([route, None])
    late.route(f"**{path}", hold)
    try:
        with late.expect_request(lambda r: r.url.endswith(path), timeout=60_000):
            late.goto(page.url)
        # The request is held from here on, but Playwright runs the route handler (which
        # records it in `held`) as a task on its own loop, and a sync test turns that loop
        # only inside a Playwright call. The driver sent the route before it answers the
        # next call, so after one round trip the handler has run: `held` no longer depends
        # on the poll below turning the loop (it does not when the reply's message is
        # already in the DB at the first check).
        late.context.cookies()
        assert held, f"the late tab's {path} request was not held"
        if single_get:
            held[0][1] = held[0][0].fetch()  # read now, before the reply exists
        capture.gateway_call("chat.send", {"sessionKey": key, "message": f"E2E_SLOW:15 {word}",
                                           "idempotencyKey": f"race-{word}", "deliver": False})
        deadline = time.monotonic() + 60
        while not any(m.get("role") == "assistant" for i, m in messages().items() if i not in before):
            assert time.monotonic() < deadline, "the agent's reply never got its message"
            late.wait_for_timeout(200)  # polls the DB
        for route, response in held:
            if response:
                route.fulfill(response=response)
            else:
                route.continue_()
        _wait(late, _reply_js(1, f"r.text.includes({json.dumps(word)}) && !r.done"),
              "the agent's reply in the tab that loaded the chat as it began, while it runs")
        for tab in (late, page):
            _wait(tab, _reply_js(1, f"r.done && r.text.includes({json.dumps(_slow(word, 15))})"), "the finished reply")
            shown = [r["text"] for r in _replies(tab) if word in r["text"]]
            assert len(shown) == 1 and shown[0].count(word) == 1, shown
        texts = _seen(page, _replies(page)[1]["id"])
        first = next(n for n, t in enumerate(texts) if word in t)
        assert all(word in t for t in texts[first:]), f"the open tab's reply blanked: {_tails(texts)}"
    finally:
        late.close()


def test_an_attached_image_reaches_the_agent(page):
    """An image attached in the composer shows in the sent message, and the
    agent gets it as an image (the scripted model says how many images it
    received and their types)."""
    path = os.path.join(os.environ.get("E2E_LOG_DIR", "/tmp"), f"browser-attach-{os.getpid()}.png")
    with open(path, "wb") as fh:
        fh.write(capture.forecast_chart_png())
    capture.new_chat(page)
    page.locator('input[type="file"]:not(#camera-input)').set_input_files(path)
    capture.wait_js(page, "() => [...document.querySelectorAll('form img')]"
                          ".some(i => i.src.includes('/api/v1/files/'))",
                    "the image in the composer", 30_000)
    capture.send(page, "E2E_IMAGE_IN what is in this picture")
    _wait(page, _turn_over("E2E_IMAGE_SEEN"), "the reply about the image")
    assert page.evaluate("() => [...document.querySelectorAll('.user-message img')]"
                         ".some(i => i.src.includes('/api/v1/files/'))"), "the sent message shows no image"
    reply = _replies(page)[0]["text"]
    assert "E2E_IMAGE_SEEN 1 image/png" in reply, f"the agent did not get the image: {reply[-200:]}"
    assert "couldn't be relayed" not in reply, reply[-200:]


# Each element of `sel`'s box is inside the screen and inside every ancestor
# that clips it: what is cut off there is not on screen for the user.
FITS = """(sel) => {
  const el = document.querySelector(sel);
  if (!el) return 'missing';
  const r = el.getBoundingClientRect();
  if (r.width === 0 || r.height === 0) return 'not shown';
  const bad = [];
  if (r.left < 0 || r.top < 0 || r.right > innerWidth + 0.5 || r.bottom > innerHeight + 0.5)
    bad.push('screen ' + JSON.stringify([r.left, r.top, r.right, r.bottom]));
  for (let a = el.parentElement; a; a = a.parentElement) {
    const s = getComputedStyle(a);
    if (s.overflowX === 'visible' && s.overflowY === 'visible') continue;
    const p = a.getBoundingClientRect();
    if (r.left < p.left - 0.5 || r.right > p.right + 0.5 || r.top < p.top - 0.5 || r.bottom > p.bottom + 0.5)
      bad.push('clipped by ' + a.tagName + '.' + (a.className || '').toString().slice(0, 40));
  }
  if (el.scrollWidth > el.clientWidth + 1) bad.push('its own content overflows');
  return bad.length ? bad.join('; ') : 'ok';
}"""

# FITS once the page has settled. The composer moves the Status button out of a chip
# row that got narrower from its ResizeObserver (composer.py checkFits), and the
# browser delivers those at its next rendering update, after the frame's rAF
# callbacks. A plain evaluate can measure between the change and the move ("clipped
# by DIV.flex flex-1 ... min-w-0"). Fonts first (a font that loads resizes the row),
# then the rAF of the following frame, which runs after that frame's observers.
FITS_SETTLED = "async (sel) => {\n  await document.fonts.ready;\n" \
    "  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));\n" \
    "  return (" + FITS + ")(sel);\n}"


def test_at_phone_width_the_status_button_fits_and_opens_the_dialog(page, token):
    """On a small phone (375 x 667) the composer's Status button is fully on
    screen, not cut off by the chip row, and a tap opens the Status dialog
    inside the screen: its close button and its footer are in view."""
    phone = capture.signed_in_page(page.context.browser, token, capture.SMALL_PHONE)
    try:
        capture.new_chat(phone)
        capture.send(phone, "E2E_ECHO: BROWSER_PHONE")
        _wait(phone, _turn_over("BROWSER_PHONE"), "the reply")
        button = 'button[aria-label="OpenClaw status"]'
        phone.wait_for_selector(button, timeout=30_000)
        fits = phone.evaluate(FITS_SETTLED, button)
        assert fits == "ok", f"the Status button: {fits}"
        phone.locator(button).tap()
        phone.wait_for_selector("[data-testid=openclaw-status-modal-root]", timeout=30_000)
        capture.wait_js(phone, "() => /via pipe/.test(document.querySelector('[data-testid=openclaw-status-modal-root]').innerText)",
                        "the dialog filled", 30_000)
        # Data can arrive before the sheet has finished sliding into the viewport.
        phone.locator("[data-testid=openclaw-status-modal-root]").evaluate(
            "sheet => Promise.all(sheet.getAnimations().map(animation => animation.finished))"
        )
        for what, sel in (("the dialog", "[data-testid=openclaw-status-modal-root] .claw-sheet-region"),
                          ("its close button", "[data-testid=openclaw-status-modal-root] button.close"),
                          ("its footer", "[data-testid=openclaw-status-modal-root] footer")):
            fits = phone.evaluate(FITS_SETTLED, sel)
            assert fits == "ok", f"{what}: {fits}"

        from stock_baseline import ROOT, assert_snap, swipe_at, swipe_handle

        modal = phone.locator(ROOT)
        cdp = phone.context.new_cdp_session(phone)
        mid, expanded, travel = 0.68, 0.96, 180
        for selector in ("header strong", ".claw-body"):
            swipe_handle(cdp, modal, -travel)
            assert_snap(modal, expanded)
            surface = modal.locator(selector)
            # Use the list padding, not whichever control the account shows first.
            x, y = surface.evaluate("""el => {
                el.scrollTop = 0;
                const r = el.getBoundingClientRect();
                return [r.left + 10, r.top + 12];
            }""")
            assert surface.evaluate("(el, [x,y]) => el.contains(document.elementFromPoint(x,y))", [x, y])
            swipe_at(cdp, x, y, travel)
            assert_snap(modal, mid)
    finally:
        phone.context.close()


# ELI-628: what a long chat costs the script's own requests. The page's fetches are logged (url, bytes sent, bytes of the
# answer the page gets), so a test can see what the click or the navigation asked of the network.
MAX_REQUEST_BYTES = 50 * 1024
BIG_CHAT_BYTES = 4 * 1024 * 1024
OWUI_OWN_CHAT_READS = 2
NET_LOG_JS = """() => { if (window.ocE2eNet) return; const log = [], f = window.fetch;
    window.ocE2eNet = {log, pending: 0};
    window.fetch = function (input, init) {
        const url = new URL(typeof input === 'string' ? input : input.url, location.href);
        let mode = null;   // the Action's mode (the body's), so a request is told from another of the same path
        try { mode = JSON.parse(init.body).mode || null; } catch (_) {}
        const e = {path: url.pathname + url.search, method: (init && init.method) || 'GET', mode: mode,
                   sent: init && typeof init.body === 'string' ? init.body.length : 0, bytes: null};
        log.push(e); window.ocE2eNet.pending++;
        const p = f.apply(this, arguments);
        p.then(async (r) => {
            try { const rd = r.clone().body?.getReader(); let n = 0;
                  while (rd) { const {done, value} = await rd.read(); if (done) break; n += value.length; } e.bytes = n; }
            catch (_) {} finally { window.ocE2eNet.pending--; } }, () => { window.ocE2eNet.pending--; });
        return p; };
}"""


def _big_openclaw_chat(token: str, size: int = BIG_CHAT_BYTES, per: int = 40_000) -> str:
    """A saved OpenClaw chat of `size` bytes in many messages: a chat that has gone on for months (one huge message would
    stall the page's rendering, which is not what a long chat is)."""
    text = ("The forecast service keeps a rolling window of readings. " * (per // 55 + 1))[:per]
    msgs, prev, last = {}, None, None
    for _ in range(max(1, size // (2 * per))):
        user, reply = str(uuid.uuid4()), str(uuid.uuid4())
        msgs[user] = {"id": user, "role": "user", "content": "hi " + text[:per // 10], "parentId": prev, "childrenIds": [reply]}
        msgs[reply] = {"id": reply, "role": "assistant", "content": text, "parentId": user, "childrenIds": [],
                       "model": capture.MODEL, "done": True}
        if prev:
            msgs[prev]["childrenIds"] = [user]
        prev = last = reply
    return capture.api("POST", "/api/v1/chats/new", {"chat": {
        "title": "Long chat", "models": [capture.MODEL], "history": {"messages": msgs, "currentId": last},
        "messages": list(msgs.values())}}, token)["id"]


def test_a_long_chat_is_not_read_again_for_the_script_when_it_opens_or_its_status_is_asked(page, token):
    """ELI-628: the composer script looked at every chat it was not delivered for by reading the whole chat (megabytes
    for a long one, on every move to a chat in the page), and fell back to the whole chat for the dialog's request.
    It asks the Action for the few bytes it needs: Open WebUI's own read of the chat is the only one, and the click
    sends and receives a few hundred bytes."""
    small = _big_openclaw_chat(token, size=2_000)
    big = _big_openclaw_chat(token)
    phone = capture.signed_in_page(page.context.browser, token, capture.SMALL_PHONE)
    try:
        phone.goto(f"{capture.BASE}/c/{small}")
        phone.wait_for_selector(STATUS_BUTTON, timeout=60_000)   # the script is on the page, delivered for this chat
        phone.evaluate(NET_LOG_JS)
        # Another chat, in the page (as the sidebar does): the script has not been delivered for it.
        phone.evaluate("""(id) => { const a = document.createElement('a'); a.href = '/c/' + id; a.id = 'e2e-go';
            document.body.appendChild(a); a.click(); }""", big)
        phone.wait_for_function(f"() => location.pathname === '/c/{big}'", timeout=60_000)
        phone.wait_for_selector(STATUS_BUTTON, timeout=60_000)
        phone.wait_for_function("() => window.ocE2eNet.pending === 0", timeout=120_000)
        reads = [e for e in phone.evaluate("() => window.ocE2eNet.log")
                 if e["method"] == "GET" and e["path"].split("?")[0] == f"/api/v1/chats/{big}"]
        # Open WebUI's own two: opening the chat, and its refresh once it joined the chat's room.
        assert len(reads) <= OWUI_OWN_CHAT_READS, f"the script read the chat as well: {reads}"
        phone.evaluate("() => { window.ocE2eNet.log.length = 0; }")
        phone.locator(STATUS_BUTTON).tap()
        phone.wait_for_selector("[data-testid=openclaw-status-modal-root]", timeout=60_000)
        # The dialog's initial Status request (no `mode`) is answered. Its Scheduled long-poll stays pending, so "nothing
        # pending" never comes, and another section's answer (a `mode`) is not it.
        phone.wait_for_function("""() => window.ocE2eNet.log.some(
            (e) => e.path.startsWith('/api/chat/actions/') && e.method === 'POST' && !e.mode && e.bytes !== null)""",
            timeout=120_000)
        log = phone.evaluate("() => window.ocE2eNet.log")
        # Paths and what was sent: every request, pending ones too. What came back: the answered ones.
        assert not [e for e in log if e["path"].split("?")[0] == f"/api/v1/chats/{big}"], log
        assert [e for e in log if e["sent"] > MAX_REQUEST_BYTES] == [], log
        assert [e for e in log if (e["bytes"] or 0) > MAX_REQUEST_BYTES] == [], log
    finally:
        phone.context.close()
        for chat in (small, big):
            capture.api("DELETE", f"/api/v1/chats/{chat}", token=token)


FOLDER_TABS_SINCE = (0, 13, 5)   # the release with the folder view API this test sets its tabs up with
STATUS_BUTTON = 'button[aria-label="OpenClaw status"]'


def _chat_in_folder(token: str, title: str, folder_id: str) -> tuple:
    """A saved OpenClaw chat (one exchange) in the folder: (chat id, its user message's id)."""
    user, reply = str(uuid.uuid4()), str(uuid.uuid4())
    msgs = {user: {"id": user, "role": "user", "content": "hi", "parentId": None, "childrenIds": [reply]},
            reply: {"id": reply, "role": "assistant", "content": "hello", "parentId": user, "childrenIds": [],
                    "model": capture.MODEL, "done": True}}
    chat = capture.api("POST", "/api/v1/chats/new", {"chat": {
        "title": title, "models": [capture.MODEL], "history": {"messages": msgs, "currentId": reply},
        "messages": list(msgs.values())}}, token)["id"]
    capture.api("POST", f"/api/v1/chats/{chat}/folder", {"folder_id": folder_id}, token)
    return chat, user


def _status_button_shown_for(chat_id) -> str:
    """The Status button is on screen, once, in the composer of `chat_id`'s pane (None: nowhere on screen)."""
    return f"""() => {{
  const shown = [...document.querySelectorAll({json.dumps(STATUS_BUTTON)})].filter((b) => b.checkVisibility());
  const want = {json.dumps(chat_id)};
  if (want === null) return shown.length === 0;
  return shown.length === 1 && (shown[0].closest('[data-chat-id]') || {{ dataset: {{}} }}).dataset.chatId === want;
}}"""


FOLDER_DOM_JS = """() => {
  const vis = (el) => (typeof el.checkVisibility === 'function' ? el.checkVisibility() : null);
  const snippet = window.__openclawComposerBtn;
  return {
    url: location.pathname,
    snippet: snippet ? snippet.debug() : null,
    buttons: [...document.querySelectorAll('button[aria-label="OpenClaw status"]')].map((b) => ({
      visible: vis(b), pane: (b.closest('[data-chat-id]') || { dataset: {} }).dataset.chatId || null})),
    panes: [...document.querySelectorAll('[data-chat-id]')].map((p) => ({
      chat: p.dataset.chatId, visible: vis(p), cls: String(p.className).slice(0, 80),
      composers: p.querySelectorAll('[id="input-menu-button"]').length})),
    tabs: [...document.querySelectorAll('[data-panel-tab] [role=tab]')].map((t) => ({
      id: t.id, selected: t.getAttribute('aria-selected')})),
  };
}"""


def _folder_wait(page, js: str, what: str) -> None:
    """_wait for the folder tabs test; on a timeout it says what the page held (snippet state,
    every Status button, every pane and tab), so a failure shows where the button went."""
    try:
        capture.wait_js(page, js, what, 60_000)
    except TimeoutError as ex:
        raise AssertionError(f"{ex}; page: {json.dumps(page.evaluate(FOLDER_DOM_JS))}") from None


def test_a_folder_tab_chat_shows_the_status_button_in_its_own_composer(page, token):
    """ELI-576: Open WebUI's folder tabs view (0.13.4 and later) opens a folder's chats as tabs, every pane with its own composer
    under the same ids, the folder's own chat pane first in the page and hidden. The Status button
    went into that hidden composer (one button in the DOM, none on screen). It is on screen, in the
    open tab's composer, for each tab, and not at all on the folder's own chat tab."""
    if _owui_version() < FOLDER_TABS_SINCE:
        pytest.skip("this Open WebUI has no folder chat tabs (0.13.5+)")
    folder = capture.api("POST", "/api/v1/folders/", {"name": f"E2E tabs {uuid.uuid4().hex[:6]}"}, token)["id"]
    chats = []
    try:
        made = [_chat_in_folder(token, name, folder) for name in ("Tab one", "Tab two")]
        chats, users = [c for c, _u in made], [u for _c, u in made]
        tabs = [{"id": "main-chat", "kind": "chat", "label": "Folder"}] + [
            {"id": f"chat:{uuid.uuid4()}", "kind": "chat", "label": name, "href": f"/c/{chat}", "chatId": chat}
            for name, chat in zip(("Tab one", "Tab two"), chats)]
        capture.api("POST", f"/api/v1/folders/{folder}/view", {"revision": 0, "state": {
            "schemaVersion": 1, "selectedMachineId": None, "panels": {
                "tabs": tabs, "activeId": tabs[1]["id"], "history": ["main-chat"],
                "groups": [{"id": "default", "tabIds": [t["id"] for t in tabs], "activeId": tabs[1]["id"]}],
                "activeGroupId": "default", "layout": {"type": "group", "groupId": "default"}}}}, token)
        page.goto(f"{capture.BASE}/folders/{folder}")
        _wait(page, _status_button_shown_for(chats[0]), "the Status button in the first tab's composer", 60_000)
        # Tab one -> two -> one -> two: going back to a pane that is still mounted changes only its
        # class and the URL (no popstate, nothing added to the page).
        for tab, chat in ((tabs[1], chats[0]), (tabs[2], chats[1]), (tabs[1], chats[0]), (tabs[2], chats[1])):
            page.locator(f'[data-panel-tab="{tab["id"]}"] [role=tab]').click()
            _folder_wait(page, _status_button_shown_for(chat), f"the Status button in the composer of tab {tab['label']}")
        page.locator('[role=tab][id="chat-panel-main-chat"]').click()
        _wait(page, _status_button_shown_for(None), "no Status button on the folder's own chat tab", 60_000)
        # Status in a tab reads that tab's pane: its chat and its latest message, not another mounted pane's.
        page.locator(f'[data-panel-tab="{tabs[1]["id"]}"] [role=tab]').click()
        _wait(page, _status_button_shown_for(chats[0]), "the Status button back in the first tab", 60_000)
        with page.expect_request(lambda r: "/api/chat/actions/" in r.url, timeout=30_000) as sent:
            page.locator(STATUS_BUTTON).click()
        body = sent.value.post_data_json
        assert (body["chat_id"], body["id"]) == (chats[0], users[0]), body
    finally:
        for chat in chats:
            capture.api("DELETE", f"/api/v1/chats/{chat}", token=token)
        capture.api("DELETE", f"/api/v1/folders/{folder}", token=token)


E2E_TITLE = "🧪 E2E chat title"   # e2e/fake_llm.py TITLE


def _two_exchanges(page, first: str, second: str) -> str:
    """A new chat with two finished exchanges; returns its id."""
    capture.new_chat(page)
    chat_id = capture.send(page, f"E2E_ECHO: {first}")
    _wait(page, _turn_over(first), "the first reply")
    _type_and_send(page, f"E2E_ECHO: {second}")
    _wait(page, f"() => ({STOP_GONE})() && ({_reply_js(-1, f'all.length === 2 && r.done && r.text.includes({json.dumps(second)})')})()",
          "the second reply")
    return chat_id


def _titles_js(chat_id: str, title: str) -> str:
    """The open tab shows `title`: the sidebar's entry of the chat and the browser tab."""
    return (f"() => document.title.includes({json.dumps(title)}) && [...document.querySelectorAll("
            f"'a[href=\"/c/{chat_id}\"]')].some(a => a.innerText.includes({json.dumps(title)}))")


def _sidebar_js(chat_id: str, title: str) -> str:
    """The sidebar's entry of the chat shows `title` (Open WebUI's own rename
    leaves the browser tab's title as it was)."""
    return (f"() => [...document.querySelectorAll('a[href=\"/c/{chat_id}\"]')]"
            f".some(a => a.innerText.includes({json.dumps(title)}))")


def _shown_titles(page, chat_id: str) -> str:
    return page.evaluate(f"""() => JSON.stringify({{tab: document.title, sidebar: [...document.querySelectorAll(
        'a[href="/c/{chat_id}"]')].map(a => a.innerText.trim())}})""")


@pytest.fixture
def title_events(page):
    """The `chat:title` events the open tab's socket receives, as
    (seconds since the test began, chat id, title), for a failure message: a
    title that never shows is either an event that never came or one the tab
    did not act on, and only this tells the two apart. The tab's sockets
    opening and closing are in the list too, as (seconds, "socket", "opened
    #n" or "closed #n"): Open WebUI sends the title once, to the sockets in
    the user's room, so a socket that was down when it went out never gets
    it (ELI-345: a title that never came, once in about 320 runs)."""
    seen, began = [], time.time()
    opened = [0]

    def on_frame(payload):
        text = payload if isinstance(payload, str) else payload.decode("utf-8", "replace")
        if '"chat:title"' not in text:
            return
        chat = re.search(r'"chat_id":"([^"]*)"', text)
        title = re.search(r'"type":"chat:title","data":"((?:[^"\\]|\\.)*)"', text)
        seen.append((round(time.time() - began, 2), chat and chat.group(1), title and title.group(1)))

    def on_socket(ws):
        opened[0] += 1
        number = opened[0]
        seen.append((round(time.time() - began, 2), "socket", f"opened #{number}"))
        ws.on("framereceived", on_frame)
        ws.on("close", lambda _ws: seen.append((round(time.time() - began, 2), "socket", f"closed #{number}")))

    page.on("websocket", on_socket)
    yield seen
    page.remove_listener("websocket", on_socket)


def _wait_for_title(page, token, chat_id: str, title: str, what: str, timeout_ms: int, events: list) -> None:
    """Wait until the open tab shows `title`; on a timeout, fail with what the
    tab shows, what is saved, and the `chat:title` events the socket received."""
    try:
        capture.wait_js(page, _titles_js(chat_id, title), what, timeout_ms)
    except TimeoutError as ex:
        raise AssertionError(f"{ex}; the tab shows {_shown_titles(page, chat_id)}, "
                             f"the chat's saved title is {capture.chat_title(token, chat_id)!r}, "
                             f"chat:title events received: {events}") from None


def _wait_for_title_event(page, token, chat_id: str, title: str, what: str, timeout_ms: int, events: list) -> tuple:
    """Wait for the `chat:title` event that names `title` for the chat, the
    signal Open WebUI sends when it titles a chat, then for the tab to act on
    it. Returns the event, so a test can show the path it relies on ran: a
    title that was already there when the wait began would pass a plain look
    at the tab without Open WebUI having sent one."""
    def seen():
        return next((e for e in events if e[1] == chat_id and e[2] and title in e[2]), None)

    deadline = time.time() + timeout_ms / 1000
    while not seen() and time.time() < deadline:
        page.wait_for_timeout(100)
    if not seen():
        raise AssertionError(f"no chat:title event naming {title!r} for chat {chat_id} within {timeout_ms} ms ({what}); "
                             f"the tab shows {_shown_titles(page, chat_id)}, "
                             f"the chat's saved title is {capture.chat_title(token, chat_id)!r}, "
                             f"chat:title events received: {events}")
    event = seen()
    try:
        capture.wait_js(page, _titles_js(chat_id, title), f"the tab to show {what}", 10_000)
    except TimeoutError as ex:
        raise AssertionError(f"{ex}; the chat:title event came at {event[0]} s but the tab shows "
                             f"{_shown_titles(page, chat_id)}") from None
    return event


def _auto_title_decision(chat_id: str, since: str) -> str:
    """The Pipe's auto-title decision for the chat, from its log: read as the
    lines come (Open WebUI's stdout), until the decision line."""
    pattern = re.compile(rf"Auto-title: (?:chat {re.escape(chat_id)}: |set to )")
    proc = subprocess.Popen(["timeout", str(TURN_MS // 1000), "docker", "logs", "-f", "--since", since, "owui"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for line in proc.stdout:
            if pattern.search(line):
                return line.strip()
        raise AssertionError(f"no auto-title decision for chat {chat_id} in the Pipe's log")
    finally:
        proc.kill()
        proc.wait()


def test_the_generated_title_shows_in_the_open_tab(page, token, title_events):
    """After the first reply the Pipe titles the chat (ELI-577: a chat with one exchange was never
    titled), and the open tab shows the new title at once, in the sidebar and the browser tab, with
    no reload (ELI-182: it showed only after a reload)."""
    capture.new_chat(page)
    chat_id = capture.send(page, "E2E_ECHO: BROWSER_TITLE_ONE")
    _wait(page, _turn_over("BROWSER_TITLE_ONE"), "the first reply")
    _wait_for_title(page, token, chat_id, E2E_TITLE, "the generated title in the open tab", TURN_MS, title_events)


SIDEBAR_OPEN_JS = """() => { const s = document.getElementById('sidebar');
  return !!s && s.clientWidth > 0 && s.scrollWidth <= s.clientWidth && s.scrollLeft === 0; }"""


def _open_sidebar(page) -> None:
    """Open the sidebar and wait until it has stopped widening.

    It opens with a 250 ms width transition over content of its full width,
    clipped until the end. A click on a chat's menu button in that time
    focuses the clipped button, which scrolls the sidebar sideways; the
    sidebar then keeps widening and scrolls back, so the release lands on the
    chat's title and the menu never opens (ELI-228). The end of the opening is
    the sidebar showing all of its content, unscrolled."""
    page.locator('button[aria-label="Open Sidebar"]').first.click()
    capture.wait_js(page, SIDEBAR_OPEN_JS, "the sidebar to finish opening", 10_000)


def _rename_in_sidebar(page, chat_id: str, title: str) -> None:
    """Rename the chat by a double click on its sidebar entry, as a user does.

    The first click of a double click on the entry of a chat started from the
    new-chat page navigates to it: the chat page loads it and ends by focusing
    the message input. Open WebUI moves the focus back to the rename box
    after a tick, and an Enter in between went to the message input, so the
    rename stayed unsaved (ELI-220). So the chat is opened first, the load's
    last step (the message input taking the focus) is awaited, and the
    double click, a click on the open chat, starts no load."""
    link = page.locator(f'a[href="/c/{chat_id}"]')
    with page.expect_response(lambda r: r.request.method == "GET"
                              and r.url.endswith(f"/api/v1/chats/{chat_id}")):
        link.click()
    if _owui_version() < UNFOCUSED_CHAT_LOAD:
        capture.wait_js(page, "() => !!document.activeElement?.closest('#chat-input')",
                        "the opened chat to focus its message input", 30_000)
    else:
        # From 0.13.1 opening a chat from the sidebar leaves the focus alone: its
        # last step is drawing the messages.
        capture.wait_js(page, "() => !!document.querySelector('.chat-user') && !!document.querySelector('#chat-input')",
                        "the opened chat to draw its messages", 30_000)
    link.dblclick()
    box_id = f"chat-title-input-{chat_id}"
    capture.wait_js(page, f"() => document.activeElement?.id === {json.dumps(box_id)}",
                    "the rename box to take the focus", 10_000)
    box = page.locator(f"#{box_id}")
    box.fill(title)
    with page.expect_request(lambda r: r.method == "POST"
                             and r.url.endswith(f"/api/v1/chats/{chat_id}")) as saved:
        box.press("Enter")
    assert title in (saved.value.post_data or ""), saved.value.post_data
    capture.wait_js(page, _sidebar_js(chat_id, title), "the chosen title in the sidebar", 30_000)


def test_a_title_the_user_chose_stays(page, token):
    """A chat renamed in the sidebar keeps its name: the Pipe titles only a chat Open WebUI named by
    itself (ELI-182: the rename was replaced by the generated title). The rename is made while the
    first reply is still being written, so the Pipe's title attempt at that reply's end (ELI-577: it
    now comes with the first reply) finds the chosen title; the next reply leaves it too."""
    chosen = "BROWSER my own title"
    capture.new_chat(page)
    chat_id = capture.send(page, "E2E_SLOW BROWSER_RENAME_ONE")
    _wait(page, _reply_js(0, "r.text.includes('BROWSER_RENAME_ONE slow-1')"), "the first reply part way through")
    # The sidebar is where a user renames a chat; open it if it is closed.
    was_closed = page.locator('button[aria-label="Open Sidebar"]').first.is_visible()
    if was_closed:
        _open_sidebar(page)
    try:
        _rename_in_sidebar(page, chat_id, chosen)
    finally:
        if was_closed:
            page.locator('button[aria-label="Close Sidebar"]').first.click()
    assert capture.chat_title(token, chat_id) == chosen

    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _wait(page, f"() => ({STOP_GONE})() && ({_reply_js(0, 'r.done')})()", "the first reply, done")
    decision = _auto_title_decision(chat_id, since)
    saved = capture.chat_title(token, chat_id)
    assert saved == chosen, f"the chosen title was replaced by {saved!r} (Pipe: {decision})"

    _type_and_send(page, "E2E_ECHO: BROWSER_RENAME_TWO")
    _wait(page, f"() => ({STOP_GONE})() && ({_reply_js(-1, 'all.length === 2 && r.done')})()", "the second reply")
    saved = capture.chat_title(token, chat_id)
    assert saved == chosen, f"the chosen title was replaced by {saved!r}"
    assert page.evaluate(_sidebar_js(chat_id, chosen)), f"the tab shows {_shown_titles(page, chat_id)}"


# Edit, Regenerate, a branch switch, Fork and Clone (ELI-183): the agent's
# session is one line of messages, so each of these reaches the agent as a
# short note before the message (or, for a copy, the copied messages once).
# What reached the agent is read from the scripted model's request log; the
# earlier messages are plain text, so a quote of them in the note carries no
# marker the scripted model would act on.

def _turn_text(messages: list) -> str:
    """The user's side of a model request's newest turn: the user messages
    after the last assistant message, without the Gateway's internal context
    blocks."""
    tail = []
    for m in reversed(messages):
        if m.get("role") == "assistant":
            break
        if m.get("role") == "user":
            content = m.get("content")
            parts = [content] if isinstance(content, str) else [
                p.get("text", "") for p in content or [] if isinstance(p, dict)]
            tail[:0] = [t for t in parts if not t.startswith("<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>")]
    return "\n".join(tail)


def _to_model(needle: str) -> list:
    """The newest turn's user text of each model request whose newest turn
    contains `needle`, oldest first."""
    found = []
    for r in _fake_llm_requests():
        text = _turn_text(r["request"].get("messages") or [])
        if needle in text:
            found.append(text)
    return found


def _last_reply_done(needle: str) -> str:
    done = _reply_js(-1, f"r.done && r.text.includes({json.dumps(needle)})")
    return f"() => ({STOP_GONE})() && ({done})()"


def _say(page, text: str, needle: str = "E2E fake model reply.") -> None:
    """Send in the open chat (a new chat on the first message) and wait for the reply."""
    if "/c/" in page.url:
        _type_and_send(page, text)
    else:
        capture.send(page, text)
    _wait(page, _last_reply_done(needle), f"the reply to {text!r}")


def _edit_user_message(page, index: int, text: str) -> None:
    """Edit user message `index` and press Send: Open WebUI sends the edit as a
    new sibling of that message."""
    msg = page.locator(".user-message").nth(index)
    msg.hover()
    msg.locator('button[aria-label="Edit"]').click()
    box = page.locator('textarea[id^="message-edit-"]')
    box.fill(text)
    page.locator("#confirm-edit-message-button").click()


def test_an_edited_message_reaches_the_agent_as_an_edit(page):
    """Edit: the agent gets the edited message with a note naming the message
    it replaces, so it answers the chat as shown."""
    n = os.getpid()
    capture.new_chat(page)
    _say(page, f"first plain message {n}")
    _say(page, f"second plain message {n}")
    _edit_user_message(page, 1, f"E2E_ECHO: EDITED_{n}")
    _wait(page, _last_reply_done(f"EDITED_{n}"), "the reply to the edit")
    sent = _to_model(f"EDITED_{n}")
    assert sent and f'the user edited their message "second plain message {n}"' in sent[-1], sent[-1:]
    assert "[Open WebUI:" not in _to_model(f"second plain message {n}")[0], "a normal send carried a note"


def test_a_regenerated_reply_reaches_the_agent_as_a_regenerate(page):
    """Regenerate: the agent gets the same message again with a note that its
    earlier answer is no longer in the chat."""
    n = os.getpid()
    capture.new_chat(page)
    _say(page, f"E2E_ECHO: REGEN_{n}", f"REGEN_{n}")
    page.locator(".chat-assistant").last.hover()
    page.locator('button[aria-label="Regenerate"]').last.click()
    page.get_by_text("Try Again", exact=True).click()
    _wait(page, f"() => ({STOP_GONE})() && /\\b2\\s*\\/\\s*2\\b/.test(document.body.innerText)",
          "the second answer (2/2)")
    _wait(page, _last_reply_done(f"REGEN_{n}"), "the regenerated reply")
    sent = _to_model(f"REGEN_{n}")
    assert len(sent) >= 2, sent
    assert "[Open WebUI:" not in sent[0], sent[0]
    assert "the user asked for a new answer to the message below" in sent[-1], sent[-1]


def test_switching_branches_reaches_the_agent_as_a_branch_switch(page):
    """Branch switch: after an edit, the arrows go back to the original
    message; the next message reaches the agent with a note naming what is no
    longer shown and what is."""
    n = os.getpid()
    capture.new_chat(page)
    _say(page, f"first plain message {n}")
    _say(page, f"original branch {n}")
    _edit_user_message(page, 1, f"edited branch {n}")
    _wait(page, f"() => ({STOP_GONE})() && /\\b2\\s*\\/\\s*2\\b/.test(document.body.innerText)",
          "the edit as branch 2/2")
    _wait(page, _last_reply_done("E2E fake model reply."), "the reply to the edit")
    msg = page.locator(".user-message").nth(1)
    msg.hover()
    page.locator('button[aria-label="Previous message"]').first.click()
    _wait(page, _user_message_js(f"original branch {n}"), "the original branch shown again", 30_000)
    _type_and_send(page, f"E2E_ECHO: AFTER_SWITCH_{n}")
    _wait(page, _last_reply_done(f"AFTER_SWITCH_{n}"), "the reply on the original branch")
    sent = _to_model(f"AFTER_SWITCH_{n}")
    assert sent and "the user switched to another branch" in sent[-1], sent[-1:]
    assert f'2 messages from "edited branch {n}" on are no longer shown' in sent[-1], sent[-1]
    assert f'2 messages from "original branch {n}" on' in sent[-1], sent[-1]


def _first_send_of_copy(page, n: int, word: str) -> str:
    _type_and_send(page, f"E2E_ECHO: {word}_{n}")
    _wait(page, _last_reply_done(f"{word}_{n}"), f"the reply in the {word.lower()}")
    sent = _to_model(f"{word}_{n}")
    assert len(sent) == 1, sent
    return sent[0]


def test_a_forked_chat_starts_with_the_copied_messages(page):
    """Fork (a reply's Fork chat button): the new chat's first message
    reaches the agent with the copied messages once; its second does not."""
    n = os.getpid()
    capture.new_chat(page)
    source = capture.send(page, f"fork source question {n}")
    _wait(page, _last_reply_done("E2E fake model reply."), "the source chat's reply")
    page.locator(".chat-assistant").last.hover()
    page.locator('button[aria-label="Fork chat"]').last.click()
    _wait(page, f"() => /^\\/c\\//.test(location.pathname) && !location.pathname.includes({json.dumps(source)})",
          "the forked chat open", 30_000)
    page.wait_for_selector("#chat-input", timeout=60_000)
    first = _first_send_of_copy(page, n, "FORKED")
    assert "this chat is a copy of another chat" in first, first[:300]
    assert f"User: fork source question {n}" in first and "Assistant: E2E fake model reply." in first, first[:600]
    _say(page, f"E2E_ECHO: FORK_AGAIN_{n}", f"FORK_AGAIN_{n}")
    assert "copy of another chat" not in _to_model(f"FORK_AGAIN_{n}")[-1]


def test_a_cloned_chat_starts_with_the_copied_messages(page):
    """Clone (the chat menu's Clone): the same as a fork, for the whole chat."""
    n = os.getpid()
    capture.new_chat(page)
    source = capture.send(page, f"clone source question {n}")
    _wait(page, _last_reply_done("E2E fake model reply."), "the source chat's reply")
    # Clone is in the sidebar's menu for the chat.
    _open_sidebar(page)
    # The chat row's menu button: "Chat Menu" before 0.14.1, "More" from it (Sidebar/ChatItem.svelte).
    menu_button = ('button[aria-label="More"][aria-haspopup="true"]' if _owui_version() >= CHAT_MENU_MORE
                   else 'button[aria-label="Chat Menu"]')
    menus = page.locator(menu_button)
    # The nearest ancestor of the chat's link that holds a menu button: its own row's, not another chat's.
    mine = page.evaluate("""([href, sel]) => { const a = document.querySelector(`a[href="${href}"]`);
      for (let el = a && a.parentElement, i = 0; el && i < 6; el = el.parentElement, i++) {
        const b = el.querySelector(sel); if (b) return [...document.querySelectorAll(sel)].indexOf(b); }
      return -1; }""", [f"/c/{source}", menu_button])
    assert mine >= 0, "no sidebar menu for the chat"
    menus.nth(mine).click()
    page.locator("[role=menu]").get_by_text("Clone", exact=True).click()
    _wait(page, f"() => /^\\/c\\//.test(location.pathname) && !location.pathname.includes({json.dumps(source)})",
          "the clone open", 30_000)
    page.wait_for_selector("#chat-input", timeout=60_000)
    first = _first_send_of_copy(page, n, "CLONED")
    assert "this chat is a copy of another chat" in first, first[:300]
    assert f"User: clone source question {n}" in first, first[:600]


# A function that asks for input and, a second later, sends an `execute` to
# the user's tabs while the dialog is open: open-webui#32742's probe.
ELI195_PROBE = '''"""
title: ELI-195 probe
"""
import asyncio


class Pipe:
    async def pipe(self, body: dict, __event_emitter__=None, __event_call__=None):
        # A new chat's tab learns the chat id only when the request returns,
        # and drops a dialog for a chat it does not show yet: ask in the
        # chat's second turn, never its first.
        if sum(m.get("role") == "user" for m in body.get("messages", [])) < 2:
            return "ready"

        async def poke():
            await asyncio.sleep(1)
            await __event_emitter__({"type": "execute", "data": {"code": "window.__eli195Poked = true"}})
            await __event_emitter__({"type": "status", "data": {"description": "execute sent", "done": False}})

        poked = asyncio.create_task(poke())
        try:
            value = await asyncio.wait_for(__event_call__({"type": "input", "data": {
                "title": "Probe", "message": "Type anything", "placeholder": "here"}}), 30)
        except asyncio.TimeoutError:
            value = "NO ANSWER"
        await poked
        return f"got {value!r}"
'''


def test_an_execute_while_the_input_dialog_is_open_leaves_the_dialog_its_answer(page, token):
    """ELI-195: a function's `execute` that reaches a tab while that tab
    shows an input dialog. Before Open WebUI 0.12.4 (open-webui#32742) it
    took the dialog's answer, so the Pipe held executes while a dialog was
    open; from 0.12.4, the minimum, the page runs the `execute` under the
    dialog and the answer still reaches the function. The probe asks, then
    sends an `execute` a second later."""
    fid = "eli195_probe"
    capture.api("DELETE", f"/api/v1/functions/id/{fid}/delete", token=token) if any(
        f.get("id") == fid for f in capture.api("GET", "/api/v1/functions/", token=token)) else None
    capture.api("POST", "/api/v1/functions/create", {"id": fid, "name": fid, "meta": {"description": fid},
                                                     "content": ELI195_PROBE}, token=token)
    capture.api("POST", f"/api/v1/functions/id/{fid}/toggle", token=token)
    try:
        page.goto(f"{capture.BASE}/?models={fid}")
        page.wait_for_selector("#chat-input", timeout=60_000)
        capture.dismiss_popups(page)
        page.evaluate("() => { window.__eli195Poked = false; }")
        capture.send(page, "hi")
        _wait(page, _reply_js(-1, "r.done && r.text.includes('ready')"), "the probe's first reply", 60_000)
        capture.send(page, "ask")
        page.get_by_text("Type anything").wait_for(timeout=60_000)
        # The precondition: the page ran the `execute` while the dialog is open.
        page.get_by_text("execute sent").wait_for(timeout=30_000)
        assert page.get_by_text("Type anything").is_visible(), "the dialog closed before the execute"
        _wait(page, "() => window.__eli195Poked === true", "the execute while the dialog is open", 30_000)
        page.locator("input[placeholder=here], textarea[placeholder=here]").first.fill("hello")
        page.get_by_role("button", name="Confirm", exact=True).click()
        # The probe always replies `got <answer>`, `got 'NO ANSWER'` after 30 s.
        _wait(page, _last_assistant_js("t.includes('got ')"), "the probe's reply", 60_000)
        reply = page.evaluate(f"() => {capture.LAST_ASSISTANT}.innerText")
        assert "got 'hello'" in reply, f"the execute took the dialog's answer: {reply[-200:]}"
    finally:
        capture.api("DELETE", f"/api/v1/functions/id/{fid}/delete", token=token)


def test_an_owners_gateway_command_in_a_followed_thread_goes_as_typed_and_another_users_goes_to_the_agent(
        page, token, owner_is_the_admin):
    """#435 / #443: in a followed thread the newest message, when it is a Gateway command (`/help`) and its
    author (by the message's own user id, which the server sets) is in OWNER_USERS, goes to the Gateway as
    typed: no judge, no "Thread messages since your last turn" block, and the Gateway's own answer is posted
    in the thread. The same command from a user not in OWNER_USERS is an ordinary thread message: the agent
    gets it inside the thread block, as a message it may answer or skip."""
    n = os.getpid()
    old = capture.pipe_valves(token, CHANNEL_THREAD_DEBOUNCE_S=0)
    try:
        cid = capture.api("POST", "/api/v1/channels/create", {"name": f"e2e-cmd-{n}"}, token)["id"]

        def post(text, parent=None, as_token=token):
            body = {"content": text, **({"parent_id": parent} if parent else {})}
            return capture.api("POST", f"/api/v1/channels/{cid}/messages/post", body, as_token)["id"]

        root = post(f"<@M:{capture.MODEL}|OpenClaw> E2E_ECHO: CMD_{n}")
        capture.poll(lambda: _thread_bot_texts(token, cid, root), bool, "the thread reply to the mention")
        before = len(_fake_llm_requests())

        # The owner's command: the Gateway answers it itself, in the thread.
        # `/help`, not `/think high`: it changes nothing in the thread's session. The stack's default model takes no
        # thinking level (the Gateway answers "not supported") and the next turn in that thread then ended with no
        # model call (CI run 47405926691, reproduced against openclaw 2026.10.10).
        post("/help", root)
        capture.poll(lambda: len(_thread_bot_texts(token, cid, root)) >= 2, bool,
                     "the Gateway's answer to the owner's /help in the thread")
        answer = _thread_bot_texts(token, cid, root)[-1]
        assert answer.strip() and "[skip]" not in answer and "E2E fake model reply" not in answer, answer
        # The Gateway's own /help text (its failure notice would pass the checks above): the command list and a pointer on.
        assert "no reply from the Gateway" not in answer and "/stop" in answer and "/commands" in answer, answer
        # What the people in the channel see: the Gateway's answer, in the thread.
        page.goto(f"{capture.BASE}/channels/{cid}")
        page.wait_for_selector(f"#chat-input:visible, #channel-input-{cid}-main:visible", timeout=60_000)
        capture.dismiss_popups(page)
        replies = page.locator("button", has_text="Replies")
        replies.first.wait_for(timeout=TURN_MS)
        replies.first.click()
        _wait(page, "() => document.body.innerText.includes('/commands for full list')",
              "the Gateway's /help answer, visible in the thread")
        # Nothing about it went to the model: no thread block with the command, no judge question.
        asked = [_turn_text(r["request"].get("messages") or []) for r in _fake_llm_requests()[before:]]
        assert not [t for t in asked if "/help" in t], f"the owner's command reached the model: {asked}"

        # A user not in OWNER_USERS typing the same command: an ordinary thread message, in the thread block.
        guest_token = _new_user_token(token)
        post(f"/help SECOND_{n}", root, guest_token)
        capture.poll(lambda: [t for t in _to_model(f"SECOND_{n}") if "You follow this channel thread" in t],
                     bool, "the turn that carries the other user's command inside the thread block")
        turn = [t for t in _to_model(f"SECOND_{n}") if "You follow this channel thread" in t][0]
        assert "Thread messages since your last turn" in turn and f"/help SECOND_{n}" in turn, turn

        # The owner's /status is not on the list (its reply would put quota, credentials and plugin health in front
        # of the whole thread): an ordinary message, in the thread block.
        post(f"/status OWNER_{n}", root)
        capture.poll(lambda: [t for t in _to_model(f"OWNER_{n}") if "You follow this channel thread" in t],
                     bool, "the turn that carries the owner's /status inside the thread block")
    finally:
        capture.pipe_valves(token, **old)


def test_an_owners_stop_in_a_followed_thread_aborts_the_threads_own_running_turn(page, token, owner_is_the_admin):
    """#443: the agent's follow-up in a thread is held (fake model's E2E_HOLD: a command that runs until the test
    lets it end) while the owner posts a bare `/stop` in that thread. The watcher sends it past its own running
    turn: the run ends aborted, the thread shows the stop's reply and never the answer the run would have
    given, and the model is not asked again once the hold is released (a run that kept going would be)."""
    n = os.getpid()
    hold_token = f"stop{n}_{len(_fake_llm_requests())}"
    hold = os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"hold-{hold_token}")   # fake_llm hold_file
    old = capture.pipe_valves(token, CHANNEL_THREAD_DEBOUNCE_S=0)
    try:
        cid = capture.api("POST", "/api/v1/channels/create", {"name": f"e2e-stop-{n}"}, token)["id"]

        def post(text, parent=None):
            body = {"content": text, **({"parent_id": parent} if parent else {})}
            return capture.api("POST", f"/api/v1/channels/{cid}/messages/post", body, token)["id"]

        root = post(f"<@M:{capture.MODEL}|OpenClaw> E2E_ECHO: STOPROOT_{n}")
        capture.poll(lambda: _thread_bot_texts(token, cid, root), bool, "the thread reply to the mention")
        before = len(_thread_bot_texts(token, cid, root))

        # The held follow-up: the model has the thread block, was offered a command and the thread's run is going.
        thread_key = f"agent:main:openwebui:channel:{cid}:thread:{root}"
        post(f"E2E_HOLD {hold_token}", root)

        def held_requests():
            return _turn_requests(hold_token)
        capture.poll(held_requests, bool, "the model's request for the held follow-up")
        assert held_requests()[0]["reply"].get("tool") == "exec", held_requests()[0]["reply"]
        assert [t for t in _to_model(hold_token) if "You follow this channel thread" in t]
        capture.poll(lambda: (capture.session_row(thread_key) or {}).get("hasActiveRun"), bool,
                     "the thread's run to be going (its command holding)")
        asked = len(held_requests())

        post("/stop", root)
        known = "stopped the turn running in this thread"
        capture.poll(lambda: [t for t in _thread_bot_texts(token, cid, root)[before:] if known in t],
                     bool, "the stop's acknowledgement in the thread", timeout_s=60)
        # The original run is over (the state, not a pause): its command was still holding, so it did not finish.
        capture.poll(lambda: not (capture.session_row(thread_key) or {}).get("hasActiveRun"), bool,
                     "the thread's run to have ended after the stop", timeout_s=60)

        # What the people in the channel see: the stop's reply, in the thread.
        page.goto(f"{capture.BASE}/channels/{cid}")
        page.wait_for_selector(f"#chat-input:visible, #channel-input-{cid}-main:visible", timeout=60_000)
        capture.dismiss_popups(page)
        replies = page.locator("button", has_text="Replies")
        replies.first.wait_for(timeout=TURN_MS)
        replies.first.click()
        # Without the backticks: Open WebUI renders `/stop` as code, and innerText has no markdown.
        _wait(page, f"() => document.body.innerText.includes({json.dumps(known)})",
              "the stop's reply, visible in the thread")

        # The run was aborted, not finished: letting its command end gives no second model request and no answer.
        with open(hold, "w") as fh:
            fh.write("go")
        assert len(held_requests()) == asked, f"the run went on after /stop: {asked} -> {len(held_requests())} model requests"
        texts = _thread_bot_texts(token, cid, root)
        assert not [t for t in texts if "E2E_HOLD_END" in t], texts
    finally:
        with open(hold, "w") as fh:
            fh.write("go")
        capture.pipe_valves(token, **old)


def test_one_message_to_two_models_is_answered_by_each_without_a_note(page, token):
    """Several models side by side (ELI-329): the message goes to each model in
    its own session. Neither gets a Regenerate note, and Try Again on one reply
    reaches the agent as a Regenerate for that model only."""
    n = os.getpid()
    models = capture.api("GET", "/api/models", token=token)["data"]
    echo = next(m["id"] for m in models
                if m["id"].startswith("openclaw_gateway.") and m["id"].endswith("/e2e-echo"))
    page.goto(f"{capture.BASE}/?models={capture.MODEL},{echo}")
    page.wait_for_selector("#chat-input", timeout=60_000)
    capture.dismiss_popups(page)
    capture.send(page, f"E2E_ECHO: MULTI_{n}")
    both = (f"() => ({STOP_GONE})() && (() => {{ const all = ({REPLIES})(); return all.length === 2 && "
            f"all.every(r => r.done && r.text.includes('MULTI_{n}')); }})()")
    _wait(page, both, "both models' replies")
    sent = _to_model(f"MULTI_{n}")
    assert len(sent) == 2, sent
    assert all("[Open WebUI:" not in t for t in sent), sent
    # Try Again on the second reply.
    page.locator(".chat-assistant").last.hover()
    page.locator('button[aria-label="Regenerate"]').last.click()
    page.get_by_text("Try Again", exact=True).click()
    _wait(page, f"() => ({STOP_GONE})() && /\\b2\\s*\\/\\s*2\\b/.test(document.body.innerText)",
          "the second answer (2/2)")
    _wait(page, _last_reply_done(f"MULTI_{n}"), "the regenerated reply")
    sent = _to_model(f"MULTI_{n}")
    assert len(sent) == 3 and "the user asked for a new answer" in sent[-1], sent
    assert "[Open WebUI:" not in sent[0] + sent[1], sent


def _thread_bot_texts(token, cid, root) -> list:
    msgs = capture.api("GET", f"/api/v1/channels/{cid}/messages/{root}/thread?limit=100", token=token) or []
    return [m["content"] for m in sorted(msgs, key=lambda m: m["created_at"])
            if (m.get("meta") or {}).get("model_id") and m.get("id") != root]


def test_a_channel_mention_opens_a_thread_the_agent_follows(page, token):
    """In a channel: a mention gets its answer in a thread, and the agent then
    follows that thread. A message there meant for it gets an answer with no
    mention; one the people say to each other gets none (the judge says NO,
    or with no judge the turn answers `[skip]`) and reaches the agent; an
    answer of `[skip]` posts nothing."""
    n = os.getpid()
    old = capture.pipe_valves(token, CHANNEL_THREAD_DEBOUNCE_S=0)
    try:
        me = capture.api("GET", "/api/v1/auths/", token=token)
        cid = capture.api("POST", "/api/v1/channels/create", {"name": f"e2e-{n}"}, token)["id"]

        def post(text, parent=None):
            body = {"content": text, **({"parent_id": parent} if parent else {})}
            return capture.api("POST", f"/api/v1/channels/{cid}/messages/post", body, token)["id"]

        capture.api("POST", f"/api/v1/channels/{cid}/messages/post",
                    {"content": f"CONTEXT_{n} anyone around?"}, token)
        root = post(f"<@M:{capture.MODEL}|OpenClaw> E2E_ECHO: CHAN_{n}")
        page.goto(f"{capture.BASE}/channels/{cid}")
        # From 0.13.4 a channel opens as a tab beside the (hidden) main chat, whose
        # #chat-input stays in the page: wait for the channel's own message box.
        page.wait_for_selector(f"#chat-input:visible, #channel-input-{cid}-main:visible", timeout=60_000)
        capture.dismiss_popups(page)
        replies = page.locator("button", has_text="Replies")
        replies.first.wait_for(timeout=TURN_MS)
        replies.first.click()
        # The echo repeats the user's token: its answer is the second message
        # in the thread that shows it. One message can render as two elements
        # with the same id, so messages are counted by id.
        in_thread = (lambda needle: "() => new Set([...document.querySelectorAll("
                     f"'[id^=\"message-{root}-\"]')].filter(el => el.innerText.includes({json.dumps(needle)}))"
                     ".map(el => el.id)).size >= 2")
        _wait(page, in_thread(f"CHAN_{n}"), "the thread reply to the mention")
        sent = _to_model(f"CHAN_{n}")[-1]
        assert f"CONTEXT_{n}" in sent and f"({me['id']})" in sent, sent

        post(f"E2E_ECHO: FOLLOW_{n}", root)
        _wait(page, in_thread(f"FOLLOW_{n}"), "the answer to a thread message with no mention")

        post(f"ASIDE_{n} E2E_ASIDE see you at lunch", root)
        capture.poll(lambda: [r for r in _fake_llm_requests() if f"ASIDE_{n}" in json.dumps(r["request"])],
                     bool, "the judge's question or the turn about the aside")
        post(f"SKIPMARK_{n}\nE2E_ECHO: [skip]", root)
        capture.poll(lambda: _to_model(f"SKIPMARK_{n}"), bool, "the turn that answers [skip]")
        post(f"E2E_ECHO: AFTER_{n}", root)
        _wait(page, in_thread(f"AFTER_{n}"), "the next answer")

        # The aside reached the agent in a turn (its own, answered [skip], or
        # the next one), and nothing was posted for it.
        turns = [t for t in _to_model(f"ASIDE_{n}") if "You follow this channel thread" in t]
        assert turns, "the aside never reached the agent"
        assert _thread_bot_texts(token, cid, root) == [f"CHAN_{n}", f"FOLLOW_{n}", f"AFTER_{n}"]
    finally:
        capture.pipe_valves(token, **old)


# The in-chat map (e2e/agent-tool's `map`, a fixed three-stop map of Kyoto). Phone width, as the
# map is used on the road; a second browser without WebGL shows the drawing that stays instead.
MAP_STOPS = 3
MAP_PHONE_WIDTH_PX = 390
MAP_PAGE = ".chat-assistant iframe"
NO_WEBGL_ARGS = ["--disable-gpu", "--disable-3d-apis"]


def _map_in_a_phone_chat(page, token, launch_args=()):
    """A phone browser (`launch_args` to it) asks for the map; returns its page, the chat id and the
    closer of the browser. It launches from the module's own Playwright (`page`'s browser): a second
    `sync_playwright()` cannot start inside the one the `page` fixture holds."""
    browser = page.context.browser.browser_type.launch(args=list(launch_args))
    pg = capture.signed_in_page(browser, token, capture.PHONE)
    capture.new_chat(pg)
    chat_id = capture.send(pg, "E2E_MAP")
    capture.wait_js(pg, _last_reply_done("E2E_MAP_DONE"), "the reply after the map call", TURN_MS)
    return pg, chat_id, browser.close


def _map_stops(page):
    return page.frame_locator(MAP_PAGE).last.locator("li.stop")


def _shot(page, name: str) -> None:
    out = os.environ.get("E2E_LOG_DIR")
    if out:
        page.screenshot(path=os.path.join(out, f"{name}.png"))


def test_a_map_shows_on_a_phone_with_its_stops_and_survives_a_reload(page, token):
    pg, chat_id, close = _map_in_a_phone_chat(page, token)
    try:
        assert pg.viewport_size["width"] == MAP_PHONE_WIDTH_PX
        _map_stops(pg).first.wait_for(timeout=60_000)
        assert _map_stops(pg).count() == MAP_STOPS
        frame = pg.frame_locator(MAP_PAGE).last
        assert "5.9 km" in frame.locator(".summary").inner_text()
        assert frame.locator("button.copy").first.get_attribute("data-coords") == "34.9671,135.7727"
        # Nothing in the page opens a window.
        assert frame.locator("a").count() == 0
        _shot(pg, "map-phone")

        # The map is in the saved message, not only on the screen the socket drew.
        saved = capture.api("GET", f"/api/v1/chats/{chat_id}", token=token)["chat"]["history"]["messages"]
        embeds = [m.get("embeds") for m in saved.values() if m.get("role") == "assistant"]
        assert any(e and 'class="stop"' in e[0] for e in embeds), embeds

        pg.reload()
        pg.wait_for_selector("#chat-input", timeout=60_000)
        _map_stops(pg).first.wait_for(timeout=60_000)
        assert _map_stops(pg).count() == MAP_STOPS
        _shot(pg, "map-phone-after-reload")
    finally:
        close()


def test_a_map_without_webgl_keeps_the_drawing_of_its_stops_and_route(page, token):
    pg, _chat_id, close = _map_in_a_phone_chat(page, token, NO_WEBGL_ARGS)
    try:
        _map_stops(pg).first.wait_for(timeout=60_000)
        frame = pg.frame_locator(MAP_PAGE).last
        assert frame.locator("#fallback").is_visible()
        assert frame.locator("#fallback circle").count() == MAP_STOPS
        assert frame.locator("#fallback polyline").count() == 1
        assert frame.locator("#mapview").count() == 0
        _shot(pg, "map-phone-no-webgl")
    finally:
        close()


def test_cli_final_stream_steer(page, token, owner_is_the_admin):
    """Steer before the final block closes; the next CLI segment resets its delta cursor."""
    capture.new_chat(page, capture.CLI_MODEL)
    directory = os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"])
    gate = os.path.join(directory, "walk-ready")
    takeover = os.path.join(directory, "walk-takeover")
    for marker in (takeover, gate):
        if os.path.exists(marker):
            os.unlink(marker)
    since = str(int(time.time()))
    chat = capture.send(page, "Plan a morning walk by the river.")
    _wait(page, _reply_js(0, "r.text.includes('Start at the orchard') && !r.done"), "open final block")
    try:
        _type_and_send(page, "Where should we stop for lunch?")

        _held_exec_event(chat, since, "handed run")
        open(takeover, "w").close()

        def switched():
            log = subprocess.run(["docker", "logs", "--since", since, "owui"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30, check=True)
            return any(f"run msg-{chat[:12]}" in line and "steered into" in line for line in log.stdout.splitlines())
        capture.poll(switched, bool, "the CLI steer handoff")
    finally:
        for marker in (takeover, gate):
            open(marker, "w").close()
    first_answer = "Start at the orchard and follow the river."
    samples = []
    for view in ("live", "reload"):
        if view == "reload":
            _saved_whole(page, token, first_answer, lambda m: (m.get("content") or "").strip() == first_answer)
            _reload(page)
        _wait(page, _reply_js(-1, "all.length === 2 && r.done && r.text.includes('picnic')"), view, 30_000)
        samples.append([body.inner_text().strip() for body in page.locator(f".chat-assistant {REPLY_BODY}").all()])
        page.screenshot(path=os.path.join(os.path.dirname(os.environ["E2E_FAKE_LLM_LOG"]), f"walk-{view}.png"))
    assert samples == [[first_answer, "Enjoy a picnic by the bridge."]] * 2
