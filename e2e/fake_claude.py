#!/usr/bin/env python3
"""The stack's stand-in for the `claude` CLI behind the Gateway's claude-cli runtime.

Speaks the part of `--input-format stream-json --output-format stream-json` that steering
needs (OpenClaw 2026.10.10, extensions/anthropic cli.runtime): the init message advertises
`msg_lifecycle_v1`, each user input gets `command_lifecycle` events by its uuid, and the
prompt goes through the host's `UserPromptSubmit` hook, which is what lets the Gateway inject
a message into the running turn.

Replies:
* `E2E_CLI_HOLD TOKEN` -> says `E2E_CLI_HOLD_START`, then waits for the file
  `$E2E_FAKE_CLAUDE_DIR/hold-TOKEN` or for a message injected into the turn. An injected
  message is taken in (its `command_lifecycle` started) and answered as `E2E_CLI_STEERED:
  <its text>`; with none, the turn ends with `E2E_CLI_HOLD_END`.
* `E2E_CLI_TOOL_HOLD TOKEN` -> runs tool step 1, says `E2E_CLI_HOLD_START`, waits for the
  hold file, then runs tool step 2 and ends with `E2E_CLI_HOST_DONE`. A cron wake fired
  meanwhile runs after the turn; its prompt carries the time it fired, between the steps.
* `E2E_CLI_ABORT_TOOL TOKEN` -> calls the Gateway's MCP `exec` (the `--mcp-config` server,
  as Claude Code does) to touch `before-TOKEN`, says `E2E_CLI_HOLD_START`, then waits for the
  run's abort: its SIGTERM is taken and the same call is made for `after-TOKEN`, as a Claude
  Code the abort has not killed yet can (gate 280c: a call 0.8 s after Stop). The Gateway's
  answer goes to `abort-mcp-TOKEN.json`; the process then exits.
* `E2E_CLI_LATE_STEER TOKEN` -> says `E2E_LATE_PART_1` and, in its tool step 1, waits for a
  message injected into the turn. It does not take it in yet: it ends the step, says
  `E2E_LATE_PART_2` and runs tool step 2, as Claude Code goes on to its next tool boundary,
  then waits for the file `go-TOKEN`. There it takes the message in and answers it as
  `E2E_CLI_STEERED: <its text>`, then each one injected meanwhile the same way (Eliav's chat
  c9dc45f0, test 2). After each answer it takes the next message the Gateway injects (noted
  `injected TOKEN: <count>`), until the file `done-TOKEN` says none is coming. It answers a
  message it took in once the file `say-TOKEN` or `done-TOKEN` exists, as a model answers
  after the Gateway recorded the message.
* `E2E_CLI_SPAWN_YIELD TOKEN` -> calls the Gateway's MCP `sessions_spawn` (task `Respond with
  exactly: E2E_YIELD_CHILD TOKEN`) and `sessions_yield` (acknowledgment `E2E_YIELD_ACK TOKEN`), as
  Claude Code does; 2026.11.5 ends the turn there. The next input in the session (the
  Gateway's settle announce, in a `--resume` process) is recorded as live Claude Code records it:
  first its `<synthetic>` "No response requested." for the yielded turn, then the prompt as a
  meta message. It is answered `E2E_YIELD_ANSWER TOKEN`.
* `E2E_CLI_THINK TOKEN` -> a thinking block with its text (`--thinking-display summarized`, ELI-588),
  `E2E_THOUGHT_PART_1` then `E2E_THOUGHT_PART_2` as two `thinking_delta`s, then waits for the file
  `$E2E_FAKE_CLAUDE_DIR/hold-TOKEN` and answers `E2E_THOUGHT_ANSWER TOKEN`. A message with the
  phrase `which route is faster` thinks the same way without waiting and answers for the README
  screenshot (`ROUTE_THOUGHT`, `ROUTE_ANSWER`).
* the installer's route smoke ("... answer with only the exact model line") -> the model's
  ref, `anthropic/<--model>`, as session_status would give it.
* a message saying `No reply needed` -> a bare `NO_REPLY`, the agent's silence (ELI-336). The
  Gateway fails such a turn as `CLI backend returned an empty response.`.
* `E2E_CLI_LIMIT TOKEN` -> the first time for TOKEN, ends with the error result Claude Code gives
  when the account's usage limit is hit ("You've hit your session limit · resets 2:10pm (UTC)",
  the next whole minute at least 30 s ahead); after that, `E2E_CLI_LIMIT_ANSWER TOKEN` (ELI-556).
* anything else -> `E2E_CLI_REPLY`.
"""
import json
import os
import queue
import re
import shlex
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

if sys.argv[1:2] == ["auth"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                      "email": "sandbox@example.invalid", "subscriptionType": "max"}))
    sys.exit(0)
if "--version" in sys.argv:
    print("2.1.302 (Claude Code)")
    sys.exit(0)

HOLD = re.compile(r"E2E_CLI_HOLD\s+([A-Za-z0-9_]{3,})")
TOOL_HOLD = re.compile(r"E2E_CLI_TOOL_HOLD\s+([A-Za-z0-9_]{3,})")
ABORT_TOOL = re.compile(r"E2E_CLI_ABORT_TOOL\s+([A-Za-z0-9_]{3,})")
LATE_STEER = re.compile(r"E2E_CLI_LATE_STEER\s+([A-Za-z0-9_]{3,})")
SPAWN_YIELD = re.compile(r"E2E_CLI_SPAWN_YIELD\s+([A-Za-z0-9_]{3,})")
LIMIT = re.compile(r"E2E_CLI_LIMIT\s+([A-Za-z0-9_]{3,})")
THINK = re.compile(r"E2E_CLI_THINK\s+([A-Za-z0-9_]{3,})")
THOUGHT_PARTS = ("E2E_THOUGHT_PART_1 ", "E2E_THOUGHT_PART_2")
ROUTE_PHRASE = "which route is faster"
ROUTE_THOUGHT = ("The ferry leaves at 9:00 and takes 40 minutes, so it lands at 9:40. ",
                 "The bus is a direct line but stops 14 times, about 70 minutes. ",
                 "The ferry is faster, and the bus is the fallback if the sea is rough.")
ROUTE_THINK_S = 3   # the pause after the thinking, so the block reads "Thought for 3 seconds"
ROUTE_ANSWER = "The ferry: 40 minutes against about 70 by bus. Take the bus only if the sea is rough."
LIMIT_AHEAD_S = 30   # the reset the error names is the next whole minute at least this far ahead
# What Claude Code records for a turn it never answered (one a yield ended), at the next input.
SYNTHETIC_MODEL = "<synthetic>"
SYNTHETIC_NO_RESPONSE = "No response requested."
NON_USER_PREFIX = "[MESSAGE FROM NON-USER SOURCE - NOT USER INPUT]\n"
# A message the agent answers with silence, and that silence (OpenClaw's NO_REPLY sentinel).
SILENT_ASK = "No reply needed"
SILENT_REPLY = "NO_REPLY"
DIR = os.environ["E2E_FAKE_CLAUDE_DIR"]  # e2e/start_stack.sh: its log dir, where the hold files are
sid = next((sys.argv[i + 1] for i, a in enumerate(sys.argv[:-1]) if a in ("--session-id", "--resume")),
           str(uuid.uuid4()))
model = next((sys.argv[i + 1] for i, a in enumerate(sys.argv[:-1]) if a == "--model"), "claude-opus-5-5")
log = open(os.path.join(DIR, "fake-claude.log"), "a")
# Claude Code's own transcript of the session, which the Gateway imports into
# chat.history (cli-session-history.claude, claude-cli-project-dir).
project = os.path.join(os.environ["HOME"], ".claude", "projects", re.sub(r"[^a-zA-Z0-9]", "-", os.path.realpath(os.getcwd())))
os.makedirs(project, exist_ok=True)
transcript = open(os.path.join(project, f"{sid}.jsonl"), "a")
out_lock = threading.Lock()
inputs: "queue.Queue[dict]" = queue.Queue()   # user messages, in order
responses: dict = {}                          # request_id -> control_response
answered = threading.Condition()


def emit(obj):
    with out_lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def note(text):
    log.write(text + "\n")
    log.flush()


def read_stdin():
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        note("stdin: " + line.strip()[:300])
        if msg.get("type") == "control_request":
            emit({"type": "control_response", "response": {"subtype": "success",
                                                          "request_id": msg.get("request_id"), "response": {}}})
        elif msg.get("type") == "control_response":
            with answered:
                responses[(msg.get("response") or {}).get("request_id")] = msg
                answered.notify_all()
        elif msg.get("type") == "user":
            inputs.put(msg)
    inputs.put({"type": "eof"})


def text_of(msg):
    content = (msg.get("message") or {}).get("content")
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return str(content or "")


def record(role, content, meta=False, **message):
    transcript.write(json.dumps({"type": role, "uuid": str(uuid.uuid4()), "sessionId": sid,
                                 "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                                 **({"isMeta": True} if meta else {}),
                                 "message": {"role": role, "content": content, **message}}) + "\n")
    transcript.flush()


def lifecycle(state, command_uuid):
    emit({"type": "command_lifecycle", "state": state, "command_uuid": command_uuid, "session_id": sid})


def prompt_hook(prompt):
    """Ask the host's UserPromptSubmit hook, as Claude Code does for every prompt."""
    rid = "req_" + uuid.uuid4().hex[:12]
    emit({"type": "control_request", "request_id": rid, "request": {
        "subtype": "hook_callback", "callback_id": "UserPromptSubmit",
        "input": {"hook_event_name": "UserPromptSubmit", "prompt": prompt, "session_id": sid}}})
    with answered:
        answered.wait_for(lambda: rid in responses, timeout=60)


def say(text, stop="end_turn", pause_after=None):
    """One assistant message, streamed first as `--include-partial-messages`
    does (the Gateway shows a claude-cli reply from these deltas, and starts a
    new paragraph at each `message_start`)."""
    mid = "msg_" + uuid.uuid4().hex[:20]
    for event in ({"type": "message_start", "message": {"id": mid, "type": "message", "role": "assistant",
                                                         "model": model, "content": []}},
                  {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
                  {"type": "content_block_stop", "index": 0},
                  {"type": "message_stop"}):
        emit({"type": "stream_event", "event": event, "uuid": str(uuid.uuid4()), "session_id": sid,
              "parent_tool_use_id": None})
        if pause_after and event["type"] == "content_block_delta":
            tail = pause_after()
            stream_events([{"type": "content_block_delta", "index": 0,
                            "delta": {"type": "text_delta", "text": tail}}])
            text += tail
    message = {"id": mid, "type": "message", "role": "assistant", "model": model,
               "content": [{"type": "text", "text": text}], "stop_reason": stop, "stop_sequence": None,
               "usage": {"input_tokens": 10, "output_tokens": 2, "cache_creation_input_tokens": 0,
                         "cache_read_input_tokens": 0}}
    emit({"type": "assistant", "message": message, "session_id": sid, "parent_tool_use_id": None})
    record("assistant", message["content"], model=model, stop_reason=stop, usage=message["usage"])


def stream_events(events):
    for event in events:
        emit({"type": "stream_event", "event": event, "uuid": str(uuid.uuid4()), "session_id": sid,
              "parent_tool_use_id": None})


def think_say(thoughts, text, between=None):
    """One assistant message with a thinking block that carries text, as Claude Code does with
    `--thinking-display summarized`, then the answer. `between` runs after the thinking, before
    the answer (a test holds the turn there)."""
    mid = "msg_" + uuid.uuid4().hex[:20]
    stream_events([{"type": "message_start", "message": {"id": mid, "type": "message", "role": "assistant",
                                                         "model": model, "content": []}},
                   {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
                   *({"type": "content_block_delta", "index": 0,
                      "delta": {"type": "thinking_delta", "thinking": part}} for part in thoughts),
                   {"type": "content_block_delta", "index": 0,
                    "delta": {"type": "signature_delta", "signature": "e2e-signature"}},
                   {"type": "content_block_stop", "index": 0}])
    if between:
        between()
    stream_events([{"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
                   {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": text}},
                   {"type": "content_block_stop", "index": 1},
                   {"type": "message_stop"}])
    content = [{"type": "thinking", "thinking": "".join(thoughts), "signature": "e2e-signature"},
               {"type": "text", "text": text}]
    message = {"id": mid, "type": "message", "role": "assistant", "model": model, "content": content,
               "stop_reason": "end_turn", "stop_sequence": None,
               "usage": {"input_tokens": 10, "output_tokens": 2, "cache_creation_input_tokens": 0,
                         "cache_read_input_tokens": 0}}
    emit({"type": "assistant", "message": message, "session_id": sid, "parent_tool_use_id": None})
    record("assistant", content, model=model, stop_reason="end_turn", usage=message["usage"])


def result(text):
    emit({"type": "result", "subtype": "success", "is_error": False, "duration_ms": 5, "duration_api_ms": 5,
          "num_turns": 1, "result": text, "session_id": sid, "stop_reason": "end_turn",
          "usage": {"input_tokens": 10, "output_tokens": 2}})


def limit_reached():
    """The result Claude Code ends a turn with once the account's usage limit is hit."""
    at = datetime.now(timezone.utc) + timedelta(seconds=LIMIT_AHEAD_S)
    at = at.replace(second=0, microsecond=0) + timedelta(minutes=1)
    clock = at.strftime("%I:%M%p").lstrip("0").lower()
    text = f"You've hit your session limit · resets {clock} (UTC)"
    emit({"type": "result", "subtype": "success", "is_error": True, "duration_ms": 5, "duration_api_ms": 0,
          "num_turns": 1, "result": text, "session_id": sid, "stop_reason": "stop_sequence",
          "usage": {"input_tokens": 0, "output_tokens": 0}})


def tool_step(n, token):
    """One Bash call and its result, as Claude Code streams and records them."""
    call = {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:20], "name": "Bash",
            "input": {"command": f"echo e2e-step-{n}-{token}"}}
    message = {"id": "msg_" + uuid.uuid4().hex[:20], "type": "message", "role": "assistant", "model": model,
               "content": [call], "stop_reason": "tool_use", "stop_sequence": None,
               "usage": {"input_tokens": 10, "output_tokens": 2, "cache_creation_input_tokens": 0,
                         "cache_read_input_tokens": 0}}
    emit({"type": "assistant", "message": message, "session_id": sid, "parent_tool_use_id": None})
    record("assistant", message["content"], model=model, stop_reason="tool_use", usage=message["usage"])
    output = [{"type": "tool_result", "tool_use_id": call["id"], "content": f"e2e-step-{n}-{token}"}]
    emit({"type": "user", "message": {"role": "user", "content": output}, "session_id": sid,
          "parent_tool_use_id": None})
    record("user", output)


def mcp_server():
    """The Gateway's MCP server from `--mcp-config`: a file the Gateway writes for the run
    that starts the process and deletes after it, so it is read at startup, as Claude Code does."""
    config = next((sys.argv[i + 1] for i, a in enumerate(sys.argv[:-1]) if a == "--mcp-config"), "{}")
    if not config.lstrip().startswith("{"):
        with open(config) as f:
            config = f.read()
    servers = json.loads(config).get("mcpServers") or {}
    return servers.get("openclaw") or next(iter(servers.values()), None)


def mcp_call(server, name, arguments):
    """One `tools/call` over the server's HTTP transport: (HTTP status, JSON-RPC reply or body)."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}}).encode()
    req = urllib.request.Request(server["url"], data=body, method="POST", headers={
        **(server.get("headers") or {}), "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status, text = resp.status, resp.read().decode()
    except urllib.error.HTTPError as ex:
        status, text = ex.code, ex.read().decode()
    data = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
    try:
        return status, json.loads(data[-1] if data else text)
    except ValueError:
        return status, text


def abort_tool(token):
    """A turn that calls the MCP `exec` before and after its run's abort."""
    server = MCP
    before = mcp_call(server, "exec", {"command": f"touch {shlex.quote(os.path.join(DIR, f'before-{token}'))}"})
    note(f"mcp before {token}: {json.dumps(before)[:300]}")
    aborted = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: aborted.set())
    say("E2E_CLI_HOLD_START")
    note(f"holding {token}")
    while not aborted.wait(0.2):
        if os.path.exists(os.path.join(DIR, f"hold-{token}")):
            note(f"released {token} without an abort")
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            return
    after = mcp_call(server, "exec", {"command": f"touch {shlex.quote(os.path.join(DIR, f'after-{token}'))}"})
    note(f"mcp after abort {token}: {json.dumps(after)[:300]}")
    with open(os.path.join(DIR, f"abort-mcp-{token}.json"), "w") as f:
        json.dump({"status": after[0], "reply": after[1]}, f)
    sys.exit(143)


def mcp_step(name, arguments):
    """One call to the Gateway's MCP tool `name`, streamed and recorded as Claude Code does."""
    call = {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:20], "name": f"mcp__openclaw__{name}",
            "input": arguments}
    message = {"id": "msg_" + uuid.uuid4().hex[:20], "type": "message", "role": "assistant", "model": model,
               "content": [call], "stop_reason": "tool_use", "stop_sequence": None,
               "usage": {"input_tokens": 10, "output_tokens": 2, "cache_creation_input_tokens": 0,
                         "cache_read_input_tokens": 0}}
    emit({"type": "assistant", "message": message, "session_id": sid, "parent_tool_use_id": None})
    record("assistant", message["content"], model=model, stop_reason="tool_use", usage=message["usage"])
    status, reply = mcp_call(MCP, name, arguments)
    note(f"mcp {name}: {status} {json.dumps(reply)[:400]}")
    content = ((reply or {}).get("result") or {}).get("content") if isinstance(reply, dict) else None
    output = [{"type": "tool_result", "tool_use_id": call["id"], "content": content or json.dumps(reply)}]
    emit({"type": "user", "message": {"role": "user", "content": output}, "session_id": sid,
          "parent_tool_use_id": None})
    record("user", output)


def take_in(msg):
    """Start a user input: its lifecycle, its replay, its prompt hook. After a
    yield, Claude Code first records its placeholder for the turn the yield
    ended, and keeps OpenClaw's routed prompt as a meta message (live
    2026.11.5: the Gateway's import leaves both out of chat.history but the
    placeholder, ELI-512)."""
    lifecycle("started", msg.get("uuid"))
    emit(msg | {"session_id": sid, "isReplay": True})
    after_yield = os.path.exists(os.path.join(DIR, f"yielded-{sid}"))
    if after_yield:
        record("assistant", [{"type": "text", "text": SYNTHETIC_NO_RESPONSE}], model=SYNTHETIC_MODEL,
               stop_reason="stop_sequence", usage={"input_tokens": 0, "output_tokens": 0})
        record("user", NON_USER_PREFIX + text_of(msg), meta=True)
    else:
        record("user", (msg.get("message") or {}).get("content"))
    prompt_hook(text_of(msg))


note(f"start argv={sys.argv[1:]}")
MCP = mcp_server()


def init():
    """Claude Code's init record, which it sends for every turn; the Gateway takes the
    turn's MCP tool authority from it (2026.10.10 captureNativeTools)."""
    emit({"type": "system", "subtype": "init", "session_id": sid, "model": model, "tools": [], "mcp_servers": [],
          "cwd": os.getcwd(), "permissionMode": "default", "apiKeySource": "none",
          "capabilities": ["msg_lifecycle_v1"]})


init()
threading.Thread(target=read_stdin, daemon=True).start()
first = True
while True:
    msg = inputs.get()
    if msg.get("type") == "eof":
        break
    if not first:
        init()
    first = False
    take_in(msg)
    if "E2E_HOLD_WRITE reloadcli" in text_of(msg):
        gate = os.path.join(DIR, "hold-" + re.search(r"reloadcli[0-9_]+", text_of(msg)).group())
        say("E2E_HOLD_START_HOST")
        for expected, answer in (("first", "E2E_HOLD_START_ASIDE"), ("RELOAD_SECOND", "RELOAD_SECOND")):
            follow = inputs.get(timeout=120)
            assert expected in text_of(follow)
            while not os.path.exists(gate):
                time.sleep(0.1)
            gate += "first"
            take_in(follow)
            say(answer)
            lifecycle("completed", follow.get("uuid"))
        lifecycle("completed", msg.get("uuid"))
        result(answer)
        continue
    abort_hold = ABORT_TOOL.search(text_of(msg))
    if abort_hold:
        abort_tool(abort_hold.group(1))
        say("E2E_CLI_HOLD_END")
        lifecycle("completed", msg.get("uuid"))
        result("E2E_CLI_HOLD_END")
        continue
    yielded = os.path.join(DIR, f"yielded-{sid}")
    if os.path.exists(yielded):
        with open(yielded) as f:
            token = f.read().strip()
        os.remove(yielded)
        note(f"answering after the yield {token}: {text_of(msg)[:300]}")
        reply = f"E2E_YIELD_ANSWER {token}"
        say(reply)
        lifecycle("completed", msg.get("uuid"))
        result(reply)
        continue
    spawn_yield = SPAWN_YIELD.search(text_of(msg))
    if spawn_yield:
        token = spawn_yield.group(1)
        mcp_step("sessions_spawn", {"task": f"Respond with exactly: E2E_YIELD_CHILD {token}",
                                     "label": f"yield helper {token}"})
        with open(yielded, "w") as f:
            f.write(token)
        mcp_step("sessions_yield", {"acknowledgment": f"E2E_YIELD_ACK {token}"})
        note(f"yielded {token}")
        continue
    if "Plan a morning walk by the river." in text_of(msg):
        arriving = []
        first_answer = "Start at the orchard and follow the river."

        def wait_for_gate(name):
            deadline = time.monotonic() + 60
            while not os.path.exists(os.path.join(DIR, name)):
                if time.monotonic() > deadline:
                    raise TimeoutError(name)
                time.sleep(0.1)

        def pause():
            arriving.append(inputs.get(timeout=45))
            wait_for_gate("walk-takeover")
            return " and follow the river."

        say("Start at the orchard", pause_after=pause)
        lifecycle("completed", msg.get("uuid"))
        result(first_answer)
        follow = arriving.pop()
        assert "Where should we stop for lunch?" in text_of(follow)
        take_in(follow)
        wait_for_gate("walk-ready")
        lunch = "Enjoy a picnic by the bridge."
        say(lunch)
        lifecycle("completed", follow.get("uuid"))
        result(lunch)
        continue
    late = LATE_STEER.search(text_of(msg))
    if late:
        token = late.group(1)
        say("E2E_LATE_PART_1", stop="tool_use")
        note(f"holding {token}")
        go = os.path.join(DIR, f"go-{token}")
        injected = []
        while not (injected or os.path.exists(go)):  # sent during tool step 1, as "say tomato" in pause 1
            try:
                injected.append(inputs.get(timeout=0.2))
            except queue.Empty:
                continue
        note(f"steer waiting {token}" if injected else f"released {token} with no message")
        tool_step(1, token)
        say("E2E_LATE_PART_2", stop="tool_use")
        tool_step(2, token)
        note(f"boundary {token}")
        while not os.path.exists(go):
            time.sleep(0.2)
        while not inputs.empty():
            injected.append(inputs.get_nowait())
        done = os.path.join(DIR, f"done-{token}")
        answer, taken = "E2E_CLI_HOLD_END", 0
        while taken < len(injected) and injected[taken].get("type") != "eof":
            each = injected[taken]
            taken += 1
            take_in(each)
            # A model answers well after the Gateway recorded the message it
            # took in; the file `say-TOKEN` (or `done-TOKEN`) stands for that.
            while not (os.path.exists(os.path.join(DIR, f"say-{token}")) or os.path.exists(done)):
                time.sleep(0.2)
            answer = f"E2E_CLI_STEERED: {text_of(each)}"
            say(answer)
            lifecycle("completed", each.get("uuid"))
            # The Gateway hands Claude Code the next message once it took this one in.
            while taken == len(injected) and not os.path.exists(done):
                try:
                    injected.append(inputs.get(timeout=0.2))
                    note(f"injected {token}: {len(injected)}")
                except queue.Empty:
                    continue
        lifecycle("completed", msg.get("uuid"))
        result(answer)
        continue
    think = THINK.search(text_of(msg))
    if think or ROUTE_PHRASE in text_of(msg):
        if think:
            token = think.group(1)
            reply = f"E2E_THOUGHT_ANSWER {token}"

            def hold():
                note(f"thinking {token}")  # the test waits for this line, the block open
                while not os.path.exists(os.path.join(DIR, f"hold-{token}")):
                    time.sleep(0.2)
            think_say(THOUGHT_PARTS, reply, between=hold)
        else:
            reply = ROUTE_ANSWER
            think_say(ROUTE_THOUGHT, reply, between=lambda: time.sleep(ROUTE_THINK_S))
        lifecycle("completed", msg.get("uuid"))
        result(reply)
        continue
    limit = LIMIT.search(text_of(msg))
    if limit:
        mark = os.path.join(DIR, f"limit-{limit.group(1)}")
        if not os.path.exists(mark):
            open(mark, "w").close()
            note(f"limit {limit.group(1)}")
            limit_reached()
            continue
        reply = f"E2E_CLI_LIMIT_ANSWER {limit.group(1)}"
        say(reply)
        lifecycle("completed", msg.get("uuid"))
        result(reply)
        continue
    tool_hold = TOOL_HOLD.search(text_of(msg))
    if tool_hold:
        token = tool_hold.group(1)
        tool_step(1, token)
        say("E2E_CLI_HOLD_START")
        note(f"holding {token}")
        while not os.path.exists(os.path.join(DIR, f"hold-{token}")):
            time.sleep(0.2)
        tool_step(2, token)
        say("E2E_CLI_HOST_DONE")
        lifecycle("completed", msg.get("uuid"))
        result("E2E_CLI_HOST_DONE")
        continue
    hold = HOLD.search(text_of(msg))
    if not hold:
        if "exact model line" in text_of(msg):
            reply = f"anthropic/{model}"
        elif SILENT_ASK in text_of(msg):
            reply = SILENT_REPLY
        else:
            reply = "E2E_CLI_REPLY"
        say(reply)
        lifecycle("completed", msg.get("uuid"))
        result(reply)
        continue
    say("E2E_CLI_HOLD_START")
    note(f"holding {hold.group(1)}")  # the test waits for this line before it sends into the turn
    gate = os.path.join(DIR, f"hold-{hold.group(1)}")
    steered = []
    while not os.path.exists(gate):
        try:
            steered.append(inputs.get(timeout=0.2))
            break
        except queue.Empty:
            continue
    if steered and steered[0].get("type") != "eof":
        injected = steered[0]
        take_in(injected)
        answer = f"E2E_CLI_STEERED: {text_of(injected)}"
        say(answer)
        lifecycle("completed", injected.get("uuid"))
        lifecycle("completed", msg.get("uuid"))
        result(answer)
        continue
    say("E2E_CLI_HOLD_END")
    lifecycle("completed", msg.get("uuid"))
    result("E2E_CLI_HOLD_END")
    if steered:
        break
