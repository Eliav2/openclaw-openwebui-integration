#!/usr/bin/env python3
"""Deterministic OpenAI-compatible model server for the end-to-end suite.

The E2E job runs the real stack (Open WebUI -> this integration -> OpenClaw
Gateway -> agent) and only swaps the language model for this script, so every
assertion can be exact instead of "the model said something". The Gateway is
pointed at it as a custom `openai-completions` provider.

Behaviour, driven by markers in the latest user message (the agent wraps the
text Open WebUI sent in its own envelope, so markers are searched, not matched
whole):

* `exactly: TOKEN` / `exactly TOKEN`  -> replies with TOKEN alone. Covers the
  installer's smoke test ("reply with exactly OK_CONFIG_TEST").
* `E2E_COMPACT_FAIL` anywhere in a chat -> its compaction's summary request is
  refused (HTTP 400 `E2E_COMPACT_REFUSED`), so the compaction fails.* `Create a concise title`            -> `TITLE` below: the Pipe's own chat-title
  run (the `title-gen` agent), after a chat's first reply; logged to `<log>.titles`, not the model-request log.
* `E2E_SPAWN_SILENT`                   -> spawns a sub-agent (task `E2E_SILENT_CHILD`,
                                          label `silent helper`) that answers
                                          `E2E_SILENT_RESULT done`; the parent answers that
                                          completion `NO_REPLY` (ELI-217)
* `E2E_SPAWN_DELETE_SILENT`            -> spawns a sub-agent (task `E2E_SILENT_DEL_CHILD`,
                                          label `silent deleted helper`, cleanup "delete")
                                          that answers `E2E_SILENT_DEL_RESULT done`; the parent
                                          answers that completion `NO_REPLY`. The Gateway deletes
                                          the child's session once the announce is delivered, so
                                          the card must have its result from before that
* `E2E_EMPTY_REPLY`                    -> an empty answer: OpenClaw 2026.10 fails
                                          the run ("Agent couldn't generate a
                                          response") after its one retry (ELI-217)
* `E2E_SENTINEL_THEN_ANSWER`           -> says `NO_REPLY` with a harmless tool call,
                                          then, after its result, answers
                                          `E2E_LATE_ANSWER SUB-51`: a run that opened
                                          with a sentinel and answered after all (ELI-219)
* The channel judge's question (`Reply exactly YES or NO`) -> `NO` when its
  new messages carry `E2E_ASIDE`, else `YES`; a channel thread's turn whose
  newest message carries `E2E_ASIDE` -> `[skip]` (the stack has no utility
  model, so the judge may not be asked at all).
* `E2E_ECHO: any text`                 -> replies with the rest of that line,
  byte for byte (Hebrew, emoji, markup), so a round trip can be exact. With
  several markers in the newest part (messages merged into one user message by
  the Gateway), the last one is echoed.
* `E2E_MEDIA_PATH /abs/file.png`       -> replies `Here it is.` and, on a line
  of its own, `MEDIA:/abs/file.png`: a file named by path, which the Gateway
  takes out of the text and stores as an image block of the run's message.
* `E2E_TOOL_CALL`                      -> first answers with a call to the
  `session_status` tool (directly or via the deferred dispatcher), then,
  once the tool result is in the transcript, replies
  `E2E_TOOL_DONE`. Exercises tool cards end to end.
* `E2E_TOOL_SAID`                      -> says `E2E_TOOL_SAID_START` and calls a
  harmless tool, then replies `E2E_TOOL_SAID_END`: a short reply with text on
  both sides of its tool card.
* `E2E_COMPACT_MARK TOKEN`             -> says `E2E_COMPACT_BEFORE TOKEN` and calls
  `e2e_compact` (e2e/agent-tool), after which the run reports a context
  compaction, then replies `E2E_COMPACT_AFTER TOKEN`.
* `session_status` + `model line`      -> calls `session_status`, then replies
  with the `Model:` line of its result. Covers the installer's route smoke
  test, which checks that the reply names the model the Gateway actually
  routed to, so the answer has to come from the tool and not from here.

A tool the agent does not offer directly is called through `tool_call`
(OpenClaw 2026.10.1 to 10.4) or `dispatch_action` (from 2026.10.10) when that
is offered: from OpenClaw 2026.10 most tools are deferred behind `tool_search`
and only a core set is sent as real schemas.
* `E2E_BG_EXEC`                        -> starts `sleep 25` with `exec` in the
  background, then replies `E2E_BG_STARTED`. The Gateway's notice that the
  command ended (its output `e2e-bg-done`) gets `E2E_BG_NOTICED`.
* `E2E_BG_AGENT TOKEN`                  -> calls `Agent` (e2e/agent-tool) with
  run_in_background, which answers "Async agent launched", says
  `E2E_BG_AGENT_MID` and runs `exec` in the foreground until the file
  `bg-agent-gate-TOKEN` next to $FAKE_LLM_LOG exists (90 s at most), then
  replies `E2E_BG_AGENT_END`: the reply runs until the test lets it end.
* `E2E_HOLD TOKEN`                      -> says `E2E_HOLD_START`, runs `exec` in
  the foreground until the file `hold-TOKEN` next to $FAKE_LLM_LOG exists
  (90 s at most), then replies `E2E_HOLD_END`: a run that goes on until the
  test lets it end, or stops it.
  From OpenClaw 2026.12.7 a message steered in while the command runs moves it
  to the background; the Gateway's notice that it ended (`e2e-hold-released`)
  gets `NO_REPLY`.
* `E2E_TAKEOVER TOKEN`                  -> says `E2E_TAKEOVER_START` and runs
  `exec` printing TAKEOVER_LINK (a takeover page's link), then runs `exec` in
  the foreground until the file `hold-TOKEN` exists (90 s at most), then
  replies `E2E_TAKEOVER_END` (ELI-318).
* `E2E_HOLD_WRITE TOKEN`                -> says `E2E_HOLD_START`, then holds its
  reply (empty chunks) until the file `hold-TOKEN` exists (90 s at most), then
  ends it with `E2E_HOLD_END`: a run held while the model writes, with no tool
  a steered message could cut short (OpenClaw 2026.12.7 cuts one).
* `E2E_HOLD_QUIET TOKEN`                -> `E2E_HOLD TOKEN` with no text before the
  command: a reply stopped while it runs has no text (ELI-512).
* `E2E_HOLD_SPAWN TOKEN`                -> `E2E_HOLD TOKEN`, then, once the file
  exists, spawns the sub-agent `E2E_SPAWN` does and replies `E2E_SPAWNED`: a
  child that starts when the test says, while the chat's run goes on (ELI-260).
* `E2E_SPAWN_PAGED`                    -> child with text before and after a tool call.
* `E2E_SPAWN_LONG`                     -> `E2E_SPAWN` with a task 121 lines long.
* `E2E_SPAWN_TWINS`                    -> spawns two sub-agents, `E2E_TWIN_A` and
  `E2E_TWIN_B`, then replies `E2E_TWINS_SPAWNED`. A answers at once
  (`E2E_TWIN_A_RESULT`), B about a second later, and the parent answers each
  announce with
  `E2E_TWIN_A_HEARD heard-1 ... heard-6` at 0.4 s a word: the twins end
  together, so one announce lands while the other's reply streams (ELI-271).
* `E2E_SPAWN_CLEANUP`                  -> spawns two sub-agents with cleanup
  "delete": `E2E_CLEAN_OK` answers `E2E_CLEAN_OK_DONE`, `E2E_CLEAN_FAIL`'s
  model call fails with HTTP 402 `E2E_CLEAN_BILLING: balance too low`. Then
  replies `E2E_CLEANUP_SPAWNED`. The Gateway deletes both sessions seconds
  after each child ends (ELI-276, ELI-277).
* `E2E_SLOW TOKEN`                    -> replies `TOKEN slow-1 ... slow-10`, one
  word a second, so a turn can be queued behind a run that is still going.
  `E2E_SLOW:<n> TOKEN` sends n words instead of 10 (a run that outlasts an
  Open WebUI stop).
* `E2E_DEPLOY_SCENE`                   -> a long reply with two tool calls:
  `E2E_DEPLOY_START` and a call, then `E2E_DEPLOY_MID mid-1 ... mid-20` one
  word a second and a second call, then `E2E_DEPLOY_END end-1 ... end-10` one
  word a second. Long enough for the Pipe to be redeployed while it streams.
* `E2E_CARDS`                          -> three tool cards' states: says
  `E2E_CARDS_START` and calls `read` on a file that does not exist (a failed
  card), then says `E2E_CARDS_MID` and runs `sleep 6` with `exec` in the
  foreground (a card that runs for a while, then finishes), then replies
  `E2E_CARDS_END`.
* `E2E_WAKE_ASK`                       -> for a reply the agent starts (a cron
  wake): `E2E_WAKE_ASK_START slow-1 ... slow-6` one word a second, then the
  `ASK_SINGLE` question below, so the reply streams before it asks.
* `E2E_IMAGE_IN`                       -> `E2E_IMAGE_SEEN <n> <mime>...`: how many
  images this turn's user messages carry as `image_url` parts, and their
  types (`none` when there are none).
* `E2E_ASK_SINGLE` / `E2E_ASK_MULTI`   -> asks a question: `ASK_SINGLE` or
  `ASK_MULTI` below. The next message answers it: the reply is
  `E2E_ANSWERED <the answer> E2E_ANSWER_END`, so a test sees what reached
  the agent once the reply has ended.
* `E2E_ASK_SECRET`                     -> asks for a secret: `ASK_SECRET` below,
  which the Pipe asks in Open WebUI's masked dialog. The next message
  answers it, echoed as for `E2E_ASK_SINGLE`.
* `E2E_ASK_MENTIONS_SECRET`            -> asks `ASK_MENTIONS_SECRET` below: two
  options in a question that mentions a password, answered as for
  `E2E_ASK_SINGLE`.
* `E2E_ASK_SECRET_STEPS`               -> asks `ASK_SECRET_STEPS` below: a request
  for an API key with numbered steps, which the Pipe asks in the masked
  dialog; answered as for `E2E_ASK_SINGLE`.
* `E2E_ASK_YES_NO_HE`                  -> asks `ASK_YES_NO_HE` below, a Hebrew
  yes/no question, answered as for `E2E_ASK_SINGLE`.
* `E2E_SECRET_REQUEST NAME`            -> calls `secrets` with action=request for
  NAME (OpenClaw's masked credential entry), then, once the tool result is in,
  replies `E2E_SECRET_RESULT <status>` with the result's first "status".
* `E2E_ASK_TOOL`                       -> calls OpenClaw's `ask_user` tool with
  `ASK_TOOL_ARGS` below, then, once the tool result is in, replies
  `E2E_ASK_TOOL_RESULT <status> Database: <answer>` (the answer when there is one).
* `E2E_MAP`                            -> calls `map` (e2e/agent-tool: a fixed map of Kyoto),
  then, once the tool result is in, replies `E2E_MAP_DONE`.
* `E2E_APPROVAL`                       -> calls `e2e_guarded` (e2e/agent-tool), whose
  call needs a plugin approval (`E2E_APPROVAL_SHORT`: one that expires in 6 s), then replies `E2E_APPROVAL_RESULT ran` when the
  tool ran, else `E2E_APPROVAL_RESULT blocked: <the result's error>`.
* `E2E_ASK_TOOL_LATER`                 -> the same, after `E2E_ASK_SOON wait-1 ... wait-10`
  one word a second, so a test can close the tab before the question comes.
* a scene from $FAKE_LLM_SCENES (JSON files, joined with `:`) -> scripted multi-step replies for the
  README screenshots (scripts/screenshots/scenes.json) and the docs' demo GIFs
  (scripts/demos/demos.json, loaded first). A scene is picked by a
  phrase in the user's own message, so the request in a screenshot reads like
  a real one. Step n of a scene answers the request that carries n tool
  results; a step can say something and call a tool in the same message, or fail the
  request with `http_error` (its status; `say` is the error's message).
* anything else                        -> `E2E fake model reply.` (or
  $FAKE_LLM_DEFAULT)

A turn can hold more than one message: a stopped run leaves its message with
no reply, and a run the Gateway resumes after a restart gets its own
"continue" message. The newest part of the turn with a marker is answered.

Replies stream word by word so the streaming path sees several deltas.

Every request is appended to $FAKE_LLM_LOG (JSON lines) for the CI artifact,
with its completion `id`. When a streamed reply ends, `{"ts", "id"}` goes to
ENDS_LOG next to it: when each reply finished, for tests that need runs to
overlap (ELI-372).
Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL_ID = os.environ.get("FAKE_LLM_MODEL_ID", "e2e-echo")
LOG_PATH = os.environ.get("FAKE_LLM_LOG", "")
ENDS_LOG = os.path.join(os.path.dirname(LOG_PATH), "fake-llm-ends.jsonl") if LOG_PATH else ""
DEFAULT_REPLY = os.environ.get("FAKE_LLM_DEFAULT", "E2E fake model reply.")
PREFERRED_TOOLS = ("session_status", "sessions_list", "memory_search")
# The tool that calls a deferred one by id or name: `tool_call` on 2026.10.1 to
# 10.4, `dispatch_action` from 2026.10.10.
DEFERRED_CALL_TOOLS = ("dispatch_action", "tool_call")

_EXACTLY = re.compile(r"exactly:?\s+([A-Za-z0-9_]{3,})")
ECHO_MARKER = "E2E_ECHO: "


def _echo_payloads(text: str) -> list[str]:
    """One payload per marker: each ends at its line's end or at the next marker, so a merged
    message with no newline between its parts still gives one payload per part. A split, not a
    regex: linear on any input (CodeQL py/polynomial-redos)."""
    payloads = []
    for line in text.split("\n"):
        payloads += [part.rstrip() for part in line.split(ECHO_MARKER)[1:] if part.strip()]
    return payloads


_MEDIA_PATH = re.compile(r"E2E_MEDIA_PATH (/[^\s]+)")
# E2E_ASK_TOOL: one question with two options, as a model calls ask_user.
ASK_TOOL_ARGS = {"questions": [{"id": "db", "header": "Database", "question": "Which database?",
                                "options": [{"label": "Postgres", "description": "needs a server"},
                                            {"label": "SQLite"}]}],
                 "timeoutSeconds": 300}
# E2E_MAP: the arguments a model gives the map tool (a walking day plan). The stack's stand-in
# ignores them and shows its own fixed map; the real plugin (gateway-plugins/map in the
# openclaw-workspace repo) uses them.
MAP_ARGS = {"title": "Kyoto, day 1",
            "stops": [{"label": "Fushimi Inari", "query": "Fushimi Inari Taisha, Kyoto, Japan", "group": "Day 1"},
                      {"label": "Kiyomizu-dera", "query": "Kiyomizu-dera, Kyoto, Japan", "group": "Day 1"},
                      {"label": "Gion", "query": "Gion, Kyoto, Japan", "group": "Day 1"}],
            "route": {"mode": "walk"}}
_SECRET_REQUEST = re.compile(r"E2E_SECRET_REQUEST ([A-Z][A-Z0-9_]{2,})")
# The result's JSON sits inside the tool's text, so its quotes may be escaped.
_STATUS = re.compile(r'\\?"status\\?":\s*\\?"([a-z_]+)')
_BG_AGENT = re.compile(r"E2E_BG_AGENT ([A-Za-z0-9_]{3,})")
BG_AGENT_TITLE = "E2E background agent"   # E2E_BG_AGENT: the Agent call's description
# E2E_BG_EXEC's command and the title its exec call gives it (ELI-232).
BG_EXEC_COMMAND = "sleep 25; echo e2e-bg-done"
BG_EXEC_TITLE = "E2E background sleep"
_HOLD = re.compile(r"E2E_HOLD ([A-Za-z0-9_]{3,})")
_HOLD_QUIET = re.compile(r"E2E_HOLD_QUIET ([A-Za-z0-9_]{3,})")
_HOLD_WRITE = re.compile(r"E2E_HOLD_WRITE ([A-Za-z0-9_]{3,})")
# How often E2E_HOLD_WRITE looks for its file, and how long it waits at most.
HOLD_POLL_S = 0.2
HOLD_MAX_S = 90
_TAKEOVER = re.compile(r"E2E_TAKEOVER ([A-Za-z0-9_]{3,})")
# E2E_TAKEOVER's link: what the stack's CONTROL_LINK_PATTERN matches (ELI-318).
TAKEOVER_LINK = "https://takeover.e2e.invalid/control/E2eTakeoverSession0001"
_HOLD_SPAWN = re.compile(r"E2E_HOLD_SPAWN ([A-Za-z0-9_]{3,})")
_SLOW = re.compile(r"E2E_SLOW(?::(\d{1,3}))?\s+([A-Za-z0-9_]{3,})")
SLOW_WORDS = 10
SPAWN_TASK = "E2E_SLOW:20 E2E_CHILDTASK"   # the sub-agent's task for E2E_SPAWN
# E2E_SPAWN_LONG's task: far taller than any screen once shown whole.
LONG_SPAWN_TASK = SPAWN_TASK + "\n" + "\n".join(
    f"Step {i}: check the vendor's data plan, its history window and its support terms." for i in range(1, 121))
TITLE = "🧪 E2E chat title"
DEPLOY_MID = "E2E_DEPLOY_MID " + " ".join(f"mid-{i}" for i in range(1, 21))
DEPLOY_END = "E2E_DEPLOY_END " + " ".join(f"end-{i}" for i in range(1, 11))
CARDS_MISSING_FILE = "/nonexistent/e2e-cards-missing.txt"   # E2E_CARDS: a read that fails
CARDS_SLOW_COMMAND = "sleep 6; echo e2e-cards-slept"         # E2E_CARDS: an exec that runs a while
ANSWER_END = "E2E_ANSWER_END"   # the answer's echo is complete
ASK_SINGLE = "OpenClaw needs input:\n\nColor\nWhich color?\n1. Red\n2. Green\n3. Blue"
ASK_MULTI = ("OpenClaw needs input:\n\nToppings (multiselect)\nWhich toppings?\n"
             "1. Cheese\n2. Olives\n3. Mushrooms")
ASK_SECRET = "OpenClaw needs input:\n\nTest token\nPaste the test API token (password)"
ASK_SECRET_STEPS = "OpenClaw needs input:\n\nToken\nPaste your API key:\n1. Open Settings\n2. Copy the key"
ASK_MENTIONS_SECRET = ("OpenClaw needs input:\n\nRouter entry\nOK to add the router-debug entry "
                       "so the deploy can use the password?\n1. Yes\n2. No")
ASK_YES_NO_HE = "OpenClaw needs input:\n\nמחיקה\nלמחוק את הקובץ? (כן/לא)"
WAKE_ASK = "E2E_WAKE_ASK_START " + " ".join(f"slow-{i}" for i in range(1, 7)) + "\n\n" + ASK_SINGLE


def bg_agent_gate(token: str) -> str:
    """E2E_BG_AGENT's file, next to the request log (the test writes it)."""
    return os.path.join(os.path.dirname(LOG_PATH) or "/tmp", f"bg-agent-gate-{token}")
def hold_file(token: str) -> str:
    """E2E_HOLD's file, next to the request log (the test writes it)."""
    return os.path.join(os.path.dirname(LOG_PATH) or "/tmp", f"hold-{token}")


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part.get("text", "") for part in content
            if isinstance(part, dict) and part.get("type") in ("text", "input_text")
        )
    return ""


STATUS_TOOL = "session_status"
NO_MODEL_LINE = "E2E_NO_MODEL_LINE"


def _route_model_line(turn: list) -> str:
    """The smoke asks for one status call. Do not use unbound tool text."""
    try:
        # One function call followed by its one result in this user turn.
        assistant, result = turn[-2:]
        if (assistant.get("role") != "assistant" or result.get("role") != "tool"
                or any(m.get("role") in ("assistant", "tool") for m in turn[:-2])):
            return NO_MODEL_LINE
        call, = assistant["tool_calls"]
        if not call.get("id") or call["id"] != result.get("tool_call_id"):
            return NO_MODEL_LINE
        fn = call["function"]
        name = fn["name"]
        if result.get("name", name) != name:
            return NO_MODEL_LINE
        text = _text_of(result["content"])
        if name in DEFERRED_CALL_TOOLS:
            args = json.loads(fn["arguments"])
            wrapper = json.loads(text)
            tool = wrapper["tool"]
            if (args.get("id") != STATUS_TOOL or tool.get("name") != STATUS_TOOL
                    or tool.get("id") != "openclaw:core:session_status"
                    or tool.get("source") != "openclaw" or wrapper["result"].get("isError")):
                return NO_MODEL_LINE
            text = _text_of(wrapper["result"]["content"])
        elif name != STATUS_TOOL:
            return NO_MODEL_LINE
        # Count fields anywhere, including a second one after a middle dot.
        if len(re.findall(r"\bModel\s*:", text, re.I)) != 1:
            return NO_MODEL_LINE
        field = re.search(r"(?m)^[ \t]*(?:🧠[ \t]*)?Model:[ \t]*([^\s·]+)[ \t]*(?:·[^\n]+)?$", text)
        return f"Model: {field[1]}" if field else NO_MODEL_LINE
    except (ValueError, KeyError, TypeError, AttributeError):
        return NO_MODEL_LINE


def _call(name: str, offered: list) -> dict | None:
    """Plan a call to `name`, directly or through the deferred `tool_call`."""
    if name in offered:
        return {"tool": name}
    for wrapper in DEFERRED_CALL_TOOLS:
        if wrapper in offered:
            return {"tool": wrapper, "args": {"id": name, "args": {}}}
    return None


def _call_with(name: str, args: dict, offered: list) -> dict | None:
    """`_call`, with arguments for the tool."""
    call = _call(name, offered)
    if call and call["tool"] == name:
        call["args"] = args
    elif call:
        call["args"]["args"] = args
    return call


def _harmless_call(offered: list) -> dict | None:
    for name in PREFERRED_TOOLS:
        if name in offered:
            return {"tool": name}
    return _call(PREFERRED_TOOLS[0], offered)


def _load_scenes() -> list:
    """The scenes of every file in $FAKE_LLM_SCENES (paths joined with
    os.pathsep), in order: the first scene whose phrase matches wins."""
    scenes = []
    for path in filter(None, os.environ.get("FAKE_LLM_SCENES", "").split(os.pathsep)):
        with open(path, encoding="utf-8") as fh:
            scenes += json.load(fh)["scenes"]
    return scenes


SCENES = _load_scenes()


def _scene_step(user_text: str, n_results: int, offered: list) -> dict | None:
    """The scripted reply for this request, if the user's message names a scene.
    Returns {"text": str, "tool"?: name, "args"?: dict, "delay"?: s, "http_error"?: status}."""
    for scene in SCENES:
        if scene["match"] not in user_text:
            continue
        steps = scene["steps"]
        step = steps[min(n_results, len(steps) - 1)]
        out = {"text": step.get("say", ""), "delay": step.get("delay", 0.02)}
        if "http_error" in step:
            out["http_error"] = step["http_error"]
            return out
        if "tool" in step and n_results < len(steps) - 1:
            call = _call(step["tool"], offered)
            if call:
                if step["tool"] in offered:
                    call["args"] = step.get("args") or {}
                else:
                    call["args"]["args"] = step.get("args") or {}
                out.update(call)
        return out
    return None


def _steered_scene_reply(turn: list, tool_results: list, offered: list) -> dict | None:
    """A message steered into a scene's run while its tool ran: from OpenClaw
    2026.10.10 it comes in the same request as the tool's result, after it. A
    model answers both, so the scene's next step and the steered message's
    scene's first step are said together, with the latter's tool call if it
    has one. None when either is not a scene, or the running scene calls a tool."""
    last_tool = max((i for i, m in enumerate(turn) if m.get("role") == "tool"), default=-1)
    if not tool_results or last_tool < 0:
        return None
    before = [_text_of(m.get("content")) for m in turn[:last_tool] if m.get("role") == "user"]
    after = [_text_of(m.get("content")) for m in turn[last_tool:] if m.get("role") == "user"]
    if not before or not after:
        return None
    ran = next((p for start in range(len(before) - 1, -1, -1)
                if (p := _scene_step("\n".join(before[start:]), len(tool_results), offered))), None)
    asked = next((p for start in range(len(after) - 1, -1, -1)
                  if (p := _scene_step("\n".join(after[start:]), 0, offered))), None)
    if not ran or not asked or "tool" in ran:
        return None
    return {**asked, "text": f"{ran['text']}\n\n{asked['text']}", "delay": ran.get("delay", 0.02)}


def _results_after(turn: list, user_index: int) -> int:
    """The tool results after the turn's `user_index`-th user message: a scene's
    own, not those of a scene that ran before it was steered in."""
    at = [i for i, m in enumerate(turn) if m.get("role") == "user"][user_index]
    return sum(1 for m in turn[at:] if m.get("role") == "tool")


# A compaction's summary request, in the wording of each OpenClaw generation: up to 2026.12.8 the prompt carried "summarization"; from 2026.12.9
# (openclaw/openclaw#213437, `Write the context checkpoint for this session now.`) the Gateway asks for a checkpoint. Both are recognised, so the
# oldest supported release and `latest` run the same scenarios (compat watch #481).
SUMMARY_REQUEST_MARKERS = ("summarization", "Write the context checkpoint for this session now.")
CHECKPOINT_REQUEST_MARKER = SUMMARY_REQUEST_MARKERS[1]
# The new compaction rejects a summary that lacks one of these `## ` headings (checkpoint.ts CHECKPOINT_SECTIONS: summary_failed otherwise).
CHECKPOINT_SECTIONS = ("Goal", "Pending asks", "In progress", "Next", "Done", "Decisions", "Constraints", "Exact identifiers", "Unverified")


def is_summary_request(messages) -> bool:
    """True for a compaction's summary request (either wording)."""
    return any(marker in json.dumps(m.get("content")) for m in messages or [] for marker in SUMMARY_REQUEST_MARKERS)


def checkpoint_text() -> str:
    """A reply the checkpoint-style compaction accepts: every section heading, `(none)` under each."""
    return "\n\n".join(f"## {name}\n(none)" for name in CHECKPOINT_SECTIONS)


RUNTIME_CONTEXT_PREFIX = "OpenClaw runtime context"
RUNTIME_CONTEXT_FOOTER = "End OpenClaw runtime context."


def is_runtime_context_message(text: str) -> bool:
    """The Gateway's per-turn runtime-context carrier (a user message of its own, `OpenClaw runtime context ...`), not something a person wrote.
    It starts with the header and ends with the footer, so a person's text that only begins like it is not one."""
    t = text.strip()
    return t.startswith(RUNTIME_CONTEXT_PREFIX) and t.endswith(RUNTIME_CONTEXT_FOOTER)


def plan_reply(body: dict) -> dict:
    """Return {"text": str}, {"tool": name, "args"?: dict}, or both (text, then
    the call) for one request."""
    messages = body.get("messages") or []
    # The Pipe's channel judge (`sessions.companion.ask`): its new messages
    # come after "NEW message(s):".
    whole = json.dumps(messages)
    if "Reply exactly YES or NO" in whole:
        new = whole.rsplit("NEW message(s):", 1)[-1]
        return {"text": "NO" if "E2E_ASIDE" in new else "YES"}
    # A compaction's summary request for a chat that carries E2E_COMPACT_FAIL:
    # the model refuses it, so the Gateway's compaction fails (ELI-209).
    if is_summary_request(messages) and "E2E_COMPACT_FAIL" in json.dumps(messages):
        return {"http_error": 400, "text": "E2E_COMPACT_REFUSED"}
    # The checkpoint-style summary request (2026.12.9+) wants the checkpoint's headings back; anything else fails the compaction as summary_failed.
    if any(CHECKPOINT_REQUEST_MARKER in json.dumps(m.get("content")) for m in messages):
        return {"text": checkpoint_text()}
    # The current turn is the run of user messages after the last assistant
    # reply: the Gateway appends its own context block as a separate user
    # message after the real one, so the last user message alone is not it.
    last_assistant = max(
        (i for i, m in enumerate(messages) if m.get("role") == "assistant"
         and not m.get("tool_calls")),
        default=-1,
    )
    turn = messages[last_assistant + 1:]
    users = [_text_of(m.get("content")) for m in turn if m.get("role") == "user"]
    joined = "\n".join(users)
    if "You follow this channel thread" in joined:
        lines = [ln for ln in joined.splitlines() if ln.startswith("[")]
        if lines and "E2E_ASIDE" in lines[-1]:
            return {"text": "[skip]"}
    tool_results = [_text_of(m.get("content")) for m in turn if m.get("role") == "tool"]
    offered = [
        (t.get("function") or {}).get("name")
        for t in body.get("tools") or []
    ]
    # A stopped run leaves no reply in the transcript, so its message is still
    # in this turn, before the new one; a run the Gateway resumes after a
    # restart gets its own "[System] ... continue" message after the user's
    # (2026.10.10). So the newest part of the turn that has a scripted answer
    # is the one answered, else the whole turn. A scene comes first: the
    # Gateway's context block alone, the newest part, would otherwise take the
    # generic answer to a question before the scene for that answer is seen.
    steered = _steered_scene_reply(turn, tool_results, offered)
    if steered is not None:
        return steered
    for start in range(len(users) - 1, -1, -1):
        plan = _scene_step("\n".join(users[start:]), _results_after(turn, start), offered)
        if plan is not None:
            return plan
    for start in range(len(users) - 1, -1, -1):
        plan = _scripted("\n".join(users[start:]), messages, last_assistant, turn, tool_results, offered)
        if plan is not None:
            return plan
    return {"text": DEFAULT_REPLY}


def _scripted(user_text: str, messages: list, last_assistant: int, turn: list,
              tool_results: list, offered: list) -> dict | None:
    """The scripted reply for a turn whose user text is `user_text`, or None
    when nothing in it is scripted."""
    scripted = _scene_step(user_text, len(tool_results), offered)
    if scripted is not None:
        return scripted

    if "Create a concise title" in user_text and "Plan a train trip" in user_text:
        return {"text": TITLE, "kind": "title"}
    if "sourceTool=subagent_settle" in user_text and "Find a train fare" in str(messages):
        return {"text": "WAKE_STARTED " + "The lower fare includes a checked bag. " * 12 + "WAKE_FINISHED", "delay": 0.18}
    if "[Internal task completion event]" not in user_text:
        if "[Subagent Task]" in user_text and "Find a train fare" in user_text:
            return {"text": "Checking the rail timetable. " * 10 + "FARE_READY", "delay": 0.27}
        if "[Subagent Task]" in user_text and "Compare rail tickets" in user_text:
            if not tool_results:
                return _call_with("sessions_spawn", {"label": "Fares", "task": "Find a train fare."}, offered)
            if len(tool_results) == 1:
                return _call_with("sessions_yield", {"acknowledgment": "Waiting for fares."}, offered)
            return {"text": "Yield was not accepted."}
        if "Plan a train trip" in user_text:
            if not tool_results:
                return _call_with("sessions_spawn", {"label": "Rail", "task": "Compare rail tickets."}, offered)
            return {"text": "Rail is comparing tickets."}
    if "[Internal task completion event]" not in user_text:
        for kind in ["Failure", "Timeout", "Cancellation", "Long reply"]:
            if "Run the " + kind + " scenario" in user_text:
                if not tool_results:
                    return _call_with(
                        "sessions_spawn",
                        {
                            "label": kind,
                            "task": "Handle " + kind + " scenario.",
                            "runTimeoutSeconds": 4 if kind == "Timeout" else 60,
                        },
                        offered,
                    )
                return {"text": "I delegated this task."}
            if "Handle " + kind + " scenario" in user_text:
                if kind == "Long reply":
                    return {"text": "x" * 11984 + " Final sentence.", "delay": 0.05}
                if kind == "Failure":
                    return {
                        "http_error": 400,
                        "text": "Unable to complete the research request.",
                    }
                return {
                    "text": "I am looking up travel options and will compare prices across the different routes. "
                    * 5,
                    "delay": 1,
                }
        if "[Subagent Task]" in user_text and "Check prices for two" in user_text:
            return {
                "text": "I’m checking the fares for two adults, including cabin bags and the train from the airport. I’ll compare a Friday morning flight with a Thursday evening flight and include the extra night in the total. The lower fare can be misleading if it means paying for another night near the centre. I’ll list the options side by side so the difference is clear.",
                "delay": 0.8,
            }
        if "[Subagent Task]" in user_text and "Research a weekend" in user_text:
            if not tool_results:
                return {
                    "text": "I’ll check the dates and compare routes.",
                    **_call_with("get_goal", {}, offered),
                }
            if len(tool_results) == 1:
                return _call_with(
                    "sessions_spawn",
                    {
                        "label": "Check prices",
                        "task": "Check prices for two people flying to Lisbon in May.",
                    },
                    offered,
                )
            return {
                "text": "I’ve narrowed the search to two neighbourhoods near the river."
                if "briefly" in user_text
                else "I’m comparing central neighbourhoods with good transport and quiet streets. I’ve asked for a separate price check on flights for two. While that runs, I’ll look at the distance from each hotel to the river, nearby cafés and evening trains. The two strongest options are a smaller hotel near the old town and a riverside apartment close to the market. Both are within walking distance of the main sights.",
                "delay": 0.8,
            }
        if "Plan a weekend in Lisbon" in user_text:
            if not tool_results:
                return _call_with(
                    "sessions_spawn",
                    {
                        "label": "Research",
                        "task": "Research a weekend in Lisbon for two people in May"
                        + (" briefly." if "brief" in user_text else "."),
                    },
                    offered,
                )
            return {"text":"I’ll put together a relaxed itinerary for two, starting with the best travel dates. Research is checking neighbourhoods and travel costs while I plan a walking route for the first day. We can start near the river, take the tram uphill and leave time for dinner in the old town. On Sunday I’d keep the morning free for a market visit before heading back to the airport.", "delay":0.95}
    if "Create a concise title" in user_text:
        return {"text": TITLE, "kind": "title"}

    asked = messages[last_assistant] if last_assistant >= 0 else {}
    if "needs input:" in _text_of(asked.get("content")):
        # The answer is the user's own message's last paragraph: the agent
        # puts "[date] Conversation info (untrusted metadata): ```json ...```"
        # before it. Its runtime context is a separate user message: after the
        # user's up to 2026.12.11, BEFORE it from 2026.12.12 (compat watch #487),
        # so the context message is skipped rather than the first one taken.
        first = next((t for t in (_text_of(m.get("content")) for m in turn if m.get("role") == "user")
                      if not is_runtime_context_message(t)), "")
        answer = " ".join(first.strip().split("\n\n")[-1].split())
        return {"text": f"E2E_ANSWERED {answer} {ANSWER_END}"}
    if "E2E_WAKE_ASK" in user_text:
        return {"text": WAKE_ASK, "delay": 1.0}
    if "E2E_IMAGE_IN" in user_text:
        images = [p for m in turn if m.get("role") == "user" and isinstance(m.get("content"), list)
                  for p in m["content"] if isinstance(p, dict) and p.get("type") == "image_url"]
        mimes = [((p.get("image_url") or {}).get("url") or "").split(";", 1)[0].removeprefix("data:")
                 for p in images]
        return {"text": f"E2E_IMAGE_SEEN {len(images)} {' '.join(mimes) or 'none'}"}
    if "E2E_ASK_SINGLE" in user_text:
        return {"text": ASK_SINGLE}
    if "E2E_ASK_MULTI" in user_text:
        return {"text": ASK_MULTI}
    if "E2E_ASK_SECRET_STEPS" in user_text:
        return {"text": ASK_SECRET_STEPS}
    if "E2E_ASK_MENTIONS_SECRET" in user_text:
        return {"text": ASK_MENTIONS_SECRET}
    if "E2E_ASK_SECRET" in user_text:
        return {"text": ASK_SECRET}
    if "E2E_ASK_YES_NO_HE" in user_text:
        return {"text": ASK_YES_NO_HE}

    if "session_status" in user_text and "model line" in user_text:
        if tool_results:
            return {"text": _route_model_line(turn)}
        call = _call("session_status", offered)
        if call:
            return call
        return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    if "E2E_SENTINEL_THEN_ANSWER" in user_text:
        if tool_results:
            return {"text": "E2E_LATE_ANSWER SUB-51"}
        call = _harmless_call(offered)
        return ({"text": "NO_REPLY", **call} if call
                else {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"})

    if "E2E_TOOL_CALL" in user_text:
        if tool_results:
            return {"text": "E2E_TOOL_DONE"}
        # The card test asserts this exact tool. A directly offered
        # memory_search is not a substitute and requires a query.
        call = _call(STATUS_TOOL, offered)
        if call:
            return call
        return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    if "E2E_TOOL_SAID" in user_text:
        call = _harmless_call(offered)
        if not call:
            return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
        return {"text": "E2E_TOOL_SAID_END"} if tool_results else {"text": "E2E_TOOL_SAID_START", **call}

    m = re.search(r"E2E_COMPACT_MARK (\S+)", user_text)
    if m:
        # The run reports a compaction after the e2e_compact call
        # (e2e/agent-tool), as a claude-cli run does when Claude Code
        # compacts (ELI-283).
        if tool_results:
            return {"text": f"E2E_COMPACT_AFTER {m.group(1)}"}
        call = _call("e2e_compact", offered)
        if not call:
            return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
        return {"text": f"E2E_COMPACT_BEFORE {m.group(1)}", **call}

    if "E2E_DEPLOY_SCENE" in user_text:
        call = _harmless_call(offered)
        if not call:
            return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
        if not tool_results:
            return {"text": "E2E_DEPLOY_START", **call}
        if len(tool_results) == 1:
            return {"text": DEPLOY_MID, "delay": 1.0, **call}
        return {"text": DEPLOY_END, "delay": 1.0}

    if "E2E_CARDS" in user_text:
        steps = [("E2E_CARDS_START", "read", {"path": CARDS_MISSING_FILE}),
                 ("E2E_CARDS_MID", "exec", {"command": CARDS_SLOW_COMMAND})]
        if len(tool_results) < len(steps):
            say, name, args = steps[len(tool_results)]
            call = _call_with(name, args, offered)
            if not call:
                return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
            return {"text": say, **call}
        return {"text": "E2E_CARDS_END"}

    m = _BG_AGENT.search(user_text)
    if m:
        gate = bg_agent_gate(m.group(1))
        steps = [("E2E_BG_AGENT_START", "Agent", {"description": BG_AGENT_TITLE, "run_in_background": True,
                                                  "prompt": "E2E_SLOW:5 E2E_BG_AGENT_TASK"}),
                 ("E2E_BG_AGENT_MID", "exec", {"command": f"for i in $(seq 450); do [ -e '{gate}' ] && break; "
                                                          "sleep 0.2; done; echo e2e-bg-agent-gate",
                                              "yieldMs": 100_000})]
        if len(tool_results) < len(steps):
            say, name, args = steps[len(tool_results)]
            call = _call_with(name, args, offered)
            if not call:
                return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
            return {"text": say, **call}
        return {"text": "E2E_BG_AGENT_END"}
    m = _HOLD_SPAWN.search(user_text)
    if m:
        gate = hold_file(m.group(1))
        steps = [("E2E_HOLD_START", "exec", {"command": f"for i in $(seq 450); do [ -e '{gate}' ] && break; "
                                                       "sleep 0.2; done; echo e2e-hold-released",
                                            "yieldMs": 100_000}),
                 ("", "sessions_spawn", {"task": SPAWN_TASK})]
        if len(tool_results) < len(steps):
            say, name, args = steps[len(tool_results)]
            call = _call_with(name, args, offered)
            if not call:
                return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
            return {"text": say, **call} if say else call
        return {"text": "E2E_SPAWNED"}
    m = _TAKEOVER.search(user_text)
    if m:
        # A takeover (ELI-318): a command prints the page's link, then the run
        # waits for the person, like `takeover open` does.
        gate = hold_file(m.group(1))
        steps = [("E2E_TAKEOVER_START", {"command": f"echo {TAKEOVER_LINK}"}),
                 ("", {"command": f"for i in $(seq 450); do [ -e '{gate}' ] && break; "
                                  "sleep 0.2; done; echo e2e-takeover-ended", "yieldMs": 100_000})]
        if len(tool_results) < len(steps):
            say, args = steps[len(tool_results)]
            call = _call_with("exec", args, offered)
            if not call:
                return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
            return {"text": say, **call} if say else call
        return {"text": "E2E_TAKEOVER_END"}
    m = _HOLD_WRITE.search(user_text)
    if m:
        return {"text": "E2E_HOLD_START E2E_HOLD_END", "hold": hold_file(m.group(1))}
    m = _HOLD_QUIET.search(user_text)
    if m:
        # E2E_HOLD with no text before the command: a stop leaves a reply with
        # no text (ELI-512).
        if tool_results:
            return {"text": "E2E_HOLD_END"}
        call = _call_with("exec", {"command": f"for i in $(seq 450); do [ -e '{hold_file(m.group(1))}' ] && break; "
                                              "sleep 0.2; done; echo e2e-hold-released",
                                   "yieldMs": 100_000}, offered)
        return call or {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
    m = _HOLD.search(user_text)
    if m:
        if m.group(1).startswith("afterexec") and len(tool_results) == 1:
            # Yield a real second tool boundary if the first model call
            # started before the aside. Never synthesize the aside itself.
            _wait_for_file(hold_file(m.group(1)) + ".dispatch")
            call = _call("session_status", offered)
            if call:
                return {"text": "", **call}
            return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
        if tool_results:
            return {"text": "E2E_HOLD_END"}
        gate = hold_file(m.group(1))
        # yieldMs: exec backgrounds a command after 10 s by default, and
        # takes about 120 s at most.
        call = _call_with("exec", {"command": f"for i in $(seq 450); do [ -e '{gate}' ] && break; "
                                              "sleep 0.2; done; echo e2e-hold-released",
                                   "yieldMs": 100_000}, offered)
        if not call:
            return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
        return {"text": "E2E_HOLD_START", **call}

    if "e2e-hold-released" in user_text:
        # From OpenClaw 2026.12.7 a held command a steered message cut short ends in
        # the background, and the Gateway wakes the agent with its output: routine
        # output, which the notice asks the model to answer with NO_REPLY.
        return {"text": "NO_REPLY"}
    if "e2e-bg-done" in user_text:
        # The run the Gateway starts when E2E_BG_EXEC's command ends (ELI-215).
        return {"text": "E2E_BG_NOTICED"}
    if "E2E_BG_EXEC" in user_text:
        # One shell command left running in the background, for the Status
        # Action's Background section (ELI-163).
        if tool_results:
            return {"text": "E2E_BG_STARTED"}
        args = {"command": BG_EXEC_COMMAND, "title": BG_EXEC_TITLE, "background": True}
        if "exec" in offered:
            return {"tool": "exec", "args": args}
        for wrapper in DEFERRED_CALL_TOOLS:
            if wrapper in offered:
                return {"tool": wrapper, "args": {"id": "exec", "args": args}}
        return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    if "E2E_MAP" in user_text:
        if tool_results:
            return {"text": "E2E_MAP_DONE"}
        return _call_with("map", MAP_ARGS, offered) or {
            "text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    if "E2E_APPROVAL" in user_text:
        if tool_results:
            result = "\n".join(tool_results)
            if "E2E_GUARDED_RAN" in result:
                return {"text": "E2E_APPROVAL_RESULT ran"}
            # The tool's failure is JSON in the result's text: its "error".
            error = re.search(r'\\?"error\\?":\s*\\?"([^"\\]+)', result)
            return {"text": f"E2E_APPROVAL_RESULT blocked: {error.group(1) if error else result[:200]}"}
        args = {"label": "short"} if "E2E_APPROVAL_SHORT" in user_text else {}
        return _call_with("e2e_guarded", args, offered) or {
            "text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    if "E2E_ASK_TOOL" in user_text:
        later = "E2E_ASK_TOOL_LATER" in user_text
        if tool_results:
            result = "\n".join(tool_results)
            status, line = _STATUS.search(result), re.search(r"Database: [A-Za-z]+", result)
            return {"text": f"E2E_ASK_TOOL_RESULT {status.group(1) if status else 'none'} "
                            f"{line.group(0) if line else ''}".rstrip()}
        call = _call_with("ask_user", ASK_TOOL_ARGS, offered)
        if call and later:
            waits = " ".join(f"wait-{i}" for i in range(1, 11))
            return {"text": f"E2E_ASK_SOON {waits}", "delay": 1.0, **call}
        return call or {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    m = _SECRET_REQUEST.search(user_text)
    if m:
        # The value goes from the human to the store; the agent only ever
        # gets a status and a SecretRef back (ELI-96).
        if tool_results:
            status = _STATUS.search("\n".join(tool_results))
            return {"text": f"E2E_SECRET_RESULT {status.group(1) if status else 'none'}"}
        args = {"action": "request", "name": m.group(1), "reason": "E2E secret entry",
                "allowedHosts": ["example.invalid"], "timeoutSeconds": 60}
        if "secrets" in offered:
            return {"tool": "secrets", "args": args}
        for wrapper in DEFERRED_CALL_TOOLS:
            if wrapper in offered:
                return {"tool": wrapper, "args": {"id": "secrets", "args": args}}
        return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    if "E2E_EMPTY_REPLY" in user_text:
        return {"text": ""}
    if "E2E_SILENT_RESULT" in user_text and "[Internal task completion event]" in user_text:
        # The parent's turn for the child's completion (the announce): it
        # stays silent, so the child's result shows only as the Pipe's card.
        # Only that turn: 2026.10.10 also lists the child's result in the
        # context of the parent's next user turn ("Child results awaiting
        # delivery").
        return {"text": "NO_REPLY"}
    if "E2E_SILENT_CHILD" in user_text and "[Subagent Task]" in user_text:
        # The child's own turn only: on 2026.10.5 the parent's later turns
        # carry its task in a "Recently Completed Subagents" context too.
        return {"text": "E2E_SILENT_RESULT done"}
    if "E2E_SPAWN_SILENT" in user_text:
        if tool_results:
            return {"text": "E2E_SPAWNED"}
        return _call_with("sessions_spawn", {"task": "E2E_SILENT_CHILD", "label": "silent helper"}, offered) or {
            "text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    if "E2E_SILENT_DEL_RESULT" in user_text and "[Internal task completion event]" in user_text:
        return {"text": "NO_REPLY"}
    if "E2E_SILENT_DEL_CHILD" in user_text and "[Subagent Task]" in user_text:
        return {"text": "E2E_SILENT_DEL_RESULT done"}
    if "E2E_SPAWN_DELETE_SILENT" in user_text:
        if tool_results:
            return {"text": "E2E_SPAWNED"}
        return _call_with("sessions_spawn", {"task": "E2E_SILENT_DEL_CHILD", "label": "silent deleted helper",
                                             "cleanup": "delete"}, offered) or {
            "text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    if "E2E_TWIN" in user_text and "[Subagent Task]" in user_text:
        # A answers at once, B about a second later.
        if "E2E_TWIN_A" in user_text:
            return {"text": "E2E_TWIN_A_RESULT"}
        return {"text": "E2E_TWIN_B_RESULT b-1 b-2 b-3 b-4", "delay": 0.3}
    event = user_text.rfind("[Internal task completion event]")
    if event >= 0 and "E2E_TWIN_" in user_text[event:]:
        # The parent's turn for one twin's result: the one its completion
        # event carries (the context also lists every child's). Slow, so
        # the other twin's announce lands while it streams (ELI-271).
        twin = re.search(r"E2E_TWIN_([AB])_RESULT", user_text[event:]).group(1)
        return {"text": f"E2E_TWIN_{twin}_HEARD " + " ".join(f"heard-{i}" for i in range(1, 7)), "delay": 0.4}
    if "E2E_CLEAN_" in user_text and "[Subagent Task]" in user_text:
        if "E2E_CLEAN_FAIL" in user_text:
            return {"http_error": 402, "text": "E2E_CLEAN_BILLING: balance too low"}
        return {"text": "E2E_CLEAN_OK_DONE"}
    if "E2E_SPAWN_CLEANUP" in user_text:
        children = [("E2E_CLEAN_OK", "clean ok"), ("E2E_CLEAN_FAIL", "clean fail")]
        if len(tool_results) >= len(children):
            return {"text": "E2E_CLEANUP_SPAWNED"}
        task, label = children[len(tool_results)]
        return _call_with("sessions_spawn", {"task": task, "label": label, "cleanup": "delete"}, offered) or {
            "text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}
    if "E2E_SPAWN_TWINS" in user_text:
        twins = [("E2E_TWIN_A", "twin a"), ("E2E_TWIN_B", "twin b")]
        if len(tool_results) >= len(twins):
            return {"text": "E2E_TWINS_SPAWNED"}
        task, label = twins[len(tool_results)]
        return _call_with("sessions_spawn", {"task": task, "label": label}, offered) or {
            "text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    if "E2E_SPAWN" in user_text:
        # Spawn one sub-agent whose own run is slow, so it is still running
        # while the test reads the Status Action's Subagents section.
        if tool_results:
            return {"text": "E2E_SPAWNED"}
        args = {"task": LONG_SPAWN_TASK if "E2E_SPAWN_LONG" in user_text else SPAWN_TASK}
        if "E2E_SPAWN_PAGED" in user_text:
            args = {"task": "E2E_TOOL_SAID", "label": "paged child"}
        if "sessions_spawn" in offered:
            return {"tool": "sessions_spawn", "args": args}
        for wrapper in DEFERRED_CALL_TOOLS:
            if wrapper in offered:
                return {"tool": wrapper, "args": {"id": "sessions_spawn", "args": args}}
        return {"text": f"E2E_NO_TOOL_OFFERED: {sorted(n for n in offered if n)}"}

    m = _SLOW.search(user_text)
    if m:
        count = int(m.group(1) or SLOW_WORDS)
        words = " ".join(f"slow-{i}" for i in range(1, count + 1))
        return {"text": f"{m.group(2)} {words}", "delay": 1.0}
    m = _MEDIA_PATH.search(user_text)
    if m:
        return {"text": f"Here it is.\nMEDIA:{m.group(1)}"}
    echoes = _echo_payloads(user_text)
    if echoes:
        # The LAST marker: messages sent while a run works reach the model in one call, as separate
        # user messages (this joins the newest part) or, on OpenClaw 2026.11.6, merged into one user
        # message that holds each after the other. The newest message is the one answered.
        return {"text": echoes[-1]}
    m = _EXACTLY.search(user_text)
    if m:
        return {"text": m.group(1)}
    return None


def _usage(body: dict, plan: dict) -> dict:
    """Token counts for the reply. Fixed and tiny by default; with
    FAKE_LLM_USAGE=estimate, about one token per four characters of the
    request and the reply, so context numbers on screen look like a real
    session's (the README screenshots)."""
    if os.environ.get("FAKE_LLM_USAGE") != "estimate":
        return {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    prompt = len(json.dumps(body.get("messages") or [])) // 4 + len(json.dumps(body.get("tools") or [])) // 4
    completion = max(1, len(plan.get("text") or "") // 4 + len(json.dumps(plan.get("args") or {})) // 4)
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}


def _wait_for_file(path: str, tick=lambda: None) -> None:
    """Until `path` exists (HOLD_MAX_S at most), calling `tick` each poll. Only a
    file next to the request log is waited for: `path` comes from a request."""
    path = os.path.normpath(path)
    if not path.startswith(os.path.normpath(hold_file(""))):
        return
    deadline = time.time() + HOLD_MAX_S
    while not os.path.exists(path) and time.time() < deadline:
        tick()
        time.sleep(HOLD_POLL_S)


def _chunks(text: str) -> list[str]:
    words = text.split(" ")
    return [w if i == 0 else " " + w for i, w in enumerate(words)]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet; the JSONL log is the record
        sys.stderr.write("fake-llm: " + (fmt % args) + "\n")

    def _json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            self._json(200, {"object": "list", "data": [
                {"id": MODEL_ID, "object": "model", "owned_by": "e2e"}
            ]})
        elif self.path.rstrip("/") in ("", "/health"):
            self._json(200, {"ok": True})
        else:
            self._json(404, {"error": {"message": f"no route {self.path}"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"error": {"message": "invalid JSON"}})
            return
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._json(404, {"error": {"message": f"no route {self.path}"}})
            return

        plan = plan_reply(body)
        cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        if LOG_PATH:
            # The Pipe's own title runs (ELI-577: after a chat's first reply, so in nearly every test) are not
            # requests of the chat under test: they go to a log of their own, and tests that count what
            # reached the model are not counting them.
            path = LOG_PATH + ".titles" if plan.get("kind") == "title" else LOG_PATH
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": time.time(), "id": cid, "path": self.path,
                                     "request": body, "reply": plan}) + "\n")

        if plan.get("http_error"):
            self._json(plan["http_error"], {"error": {"message": plan["text"], "type": "invalid_request_error"}})
            return

        created = int(time.time())
        model = body.get("model") or MODEL_ID
        usage = _usage(body, plan)

        if "tool" in plan:
            call = {"id": f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                    "function": {"name": plan["tool"],
                                 "arguments": json.dumps(plan.get("args") or {})}}
            message = {"role": "assistant", "content": plan.get("text") or None,
                       "tool_calls": [call]}
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": plan["text"]}
            finish = "stop"

        if not body.get("stream"):
            if plan.get("hold"):
                _wait_for_file(plan["hold"])
            self._json(200, {"id": cid, "object": "chat.completion", "created": created,
                             "model": model, "usage": usage,
                             "choices": [{"index": 0, "message": message,
                                          "finish_reason": finish}]})
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(delta: dict, finish_reason=None, extra=None) -> None:
            chunk = {"id": cid, "object": "chat.completion.chunk", "created": created,
                     "model": model,
                     "choices": [{"index": 0, "delta": delta,
                                  "finish_reason": finish_reason}]}
            if extra:
                chunk.update(extra)
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()

        emit({"role": "assistant", "content": ""})
        for i, piece in enumerate(_chunks(plan["text"]) if plan.get("text") else []):
            emit({"content": piece})
            if i == 0 and plan.get("hold"):
                # E2E_HOLD_WRITE: the reply stays open after its first word.
                _wait_for_file(plan["hold"], lambda: emit({"content": ""}))
            time.sleep(plan.get("delay", 0.02))
        if "tool" in plan:
            call = message["tool_calls"][0]
            emit({"tool_calls": [{"index": 0, **call}]})
        emit({}, finish_reason=finish)
        if (body.get("stream_options") or {}).get("include_usage"):
            chunk = {"id": cid, "object": "chat.completion.chunk", "created": created,
                     "model": model, "choices": [], "usage": usage}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True
        if ENDS_LOG:
            with open(ENDS_LOG, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": time.time(), "id": cid}) + "\n")


def main() -> None:
    port = int(os.environ.get("FAKE_LLM_PORT", "18999"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"fake-llm listening on 127.0.0.1:{port} (model {MODEL_ID})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
