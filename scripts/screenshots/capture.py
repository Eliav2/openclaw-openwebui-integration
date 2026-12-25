#!/usr/bin/env python3
"""Take the README and docs screenshots from a running screenshot stack.

Run by .github/workflows/screenshots.yml after e2e/start_stack.sh has brought
up Open WebUI, the Gateway and the scripted model (scenes.json). Every shot is
a real page in a phone-sized Chromium: real Open WebUI, the installed Pipe and
Action, a real Gateway running real tools against a small sample project.

Each shot waits for its own DOM state, is taken in the
light theme, and fails if its visible text matches the deny-list (words that give
away a test stack, anything with "@", the host name, token-shaped strings).
A failed shot leaves a full-page screenshot and the page HTML under
<out>/debug/ and the run exits non-zero; the other shots still run.

    python3 scripts/screenshots/capture.py --out docs/img [--only hero-tool-cards,...]

Env: OWUI_URL, OWUI_EMAIL, OWUI_PASSWORD (as start_stack.sh exports them).
"""
from __future__ import annotations

import argparse
import datetime
import http
import json
import os
import re
import socket
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
import uuid

from playwright.sync_api import Page, sync_playwright

BASE = os.environ.get("OWUI_URL", "http://localhost:8080").rstrip("/")
MODEL = "openclaw_gateway.default"
# claude-cli on the stack's scripted `claude` (e2e/fake_claude.py), the model whose thinking text reaches the Pipe.
# The e2e stack routes Opus to it (e2e/start_stack.sh); the screenshots stack serves Opus from the scripted
# model like every other, and routes Sonnet to the scripted `claude` (stack-patch.json `agentRuntime`).
CLI_MODEL = "openclaw_gateway.anthropic/claude-opus-5-5"
SCREENSHOT_CLI_MODEL = "openclaw_gateway.anthropic/claude-sonnet-5-5"
PHONE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2,
         "is_mobile": True, "has_touch": True}
DESKTOP = {"viewport": {"width": 1280, "height": 800}, "device_scale_factor": 2}
# A small phone (iPhone SE): the Status dialog outgrows it and scrolls.
SMALL_PHONE = {**PHONE, "viewport": {"width": 375, "height": 667}}
TURN_TIMEOUT_MS = 150_000
TWO_REPLIES = 2   # the first answer and the follow-up's

DENY = [re.compile(p, re.I) for p in (
    r"\be2e(\b|_)", r"\btest(s|ing)?\b", r"\bfake\b", r"\bdemo\b", r"\blorem\b", r"@",
    r"\b[A-Za-z0-9_\-]{32,}\b",
)]


def deny_hits(text: str, extra: tuple = ()) -> list:
    """Every deny-list match in `text` (the page's visible text)."""
    hits = [m.group(0) for rx in DENY for m in rx.finditer(text)]
    hits += [w for w in extra if w and w.lower() in text.lower()]
    return hits


# ── Open WebUI REST ─────────────────────────────────────────────────

def _request(method: str, path: str, body, token: str | None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode() or "null")


def api(method: str, path: str, body=None, token: str | None = None):
    """One Open WebUI REST call. From 0.14.2 the token `signin` returns is a session's access token that lives 15 minutes (a
    browser renews it by its cookie), shorter than a run of the suite: a token of an account this run signed in itself is
    replaced by a fresh sign-in when Open WebUI answers 401, and the call repeated once."""
    try:
        return _request(method, path, body, FRESH.get(token, token))
    except urllib.error.HTTPError as exc:
        if exc.code == http.HTTPStatus.UNAUTHORIZED and token in LOGINS:
            FRESH[token] = _fresh_token(token)
            try:
                return _request(method, path, body, FRESH[token])
            except urllib.error.HTTPError as again:
                exc = again
        raise RuntimeError(f"{method} {path}: HTTP {exc.code} {exc.read().decode()[:500]}") from None


def _fresh_token(token: str) -> str:
    email, password = LOGINS[token]
    return _request("POST", "/api/v1/auths/signin", {"email": email, "password": password}, None)["token"]


# The accounts this run signed in through the API: token -> (email, password). Open WebUI 0.14.2 keeps a browser's session in an
# HTTP-only cookie and, on load, drops a token that was only written into localStorage; a browser for one of these tokens signs
# in through the form instead (`new_session_context`).
LOGINS: dict[str, tuple[str, str]] = {}
FRESH: dict[str, str] = {}   # token -> the token that replaced it after a 401 (`api`)
AUTH_EMAIL, AUTH_PASSWORD, AUTH_SUBMIT = "#email", "input[type=password]", "button[type=submit]"
AUTH_PATH = "/auth"   # Open WebUI's sign-in page


def remember_login(token: str, email: str, password: str) -> None:
    LOGINS[token] = (email, password)


def sign_in(email: str, password: str) -> str:
    """The API token of an account, remembered so a browser can sign in as it."""
    token = api("POST", "/api/v1/auths/signin", {"email": email, "password": password})["token"]
    remember_login(token, email, password)
    return token


def signin() -> str:
    return sign_in(os.environ["OWUI_EMAIL"], os.environ["OWUI_PASSWORD"])


# Where Open WebUI keeps its task models' config: 0.14.0 moved it from tasks to system_model
# (tasks is a to-do list there, and its /config path answers with the web page).
TASK_CONFIG_BASES = ("/api/v1/system_model", "/api/v1/tasks")


def _json_or_none(token: str, path: str):
    """`api` GET, or None when the path answers with no JSON (a route this release lacks)."""
    try:
        return api("GET", path, token=token)
    except (RuntimeError, json.JSONDecodeError):
        return None


def quiet_background_tasks(token: str) -> None:
    """Open WebUI's own title, tag and follow-up generation would send their
    prompts through the Pipe to the scripted model; turn them off, and the
    Pipe's auto-title too. Chat titles are set by hand per scene."""
    base = next(b for b in TASK_CONFIG_BASES if isinstance(_json_or_none(token, f"{b}/config"), dict))
    cfg = api("GET", f"{base}/config", token=token)
    for key in ("ENABLE_TITLE_GENERATION", "ENABLE_TAGS_GENERATION",
                "ENABLE_FOLLOW_UP_GENERATION", "ENABLE_AUTOCOMPLETE_GENERATION",
                "ENABLE_SEARCH_QUERY_GENERATION", "ENABLE_RETRIEVAL_QUERY_GENERATION"):
        if key in cfg:
            cfg[key] = False
    api("POST", f"{base}/config/update", cfg, token)
    fid = "openclaw_gateway"
    valves = api("GET", f"/api/v1/functions/id/{fid}/valves", token=token) or {}
    valves["AUTO_TITLE"] = False
    api("POST", f"/api/v1/functions/id/{fid}/valves/update", valves, token)


def pipe_valves(token: str, **changes) -> dict:
    """Set some of the Pipe's valves; returns the values they replaced."""
    fid = "openclaw_gateway"
    valves = api("GET", f"/api/v1/functions/id/{fid}/valves", token=token) or {}
    old = {k: valves.get(k) for k in changes}
    valves.update(changes)
    for k in [k for k, v in valves.items() if v is None]:
        del valves[k]  # a valve that was never set goes back to its default
    api("POST", f"/api/v1/functions/id/{fid}/valves/update", valves, token)
    return old


def chat_title(token: str, chat_id: str) -> str:
    return (api("GET", f"/api/v1/chats/{chat_id}", token=token).get("title") or "")


def set_title(token: str, chat_id: str, title: str) -> None:
    api("POST", f"/api/v1/chats/{chat_id}", {"chat": {"title": title}}, token)


def wait_api(token: str, chat_id: str, needle: str, timeout_s: float = 180, *, tool_results: int = 0) -> None:
    """Until a finished reply saved in the chat has `needle`, and with
    `tool_results` its tool cards: a reply the page shows may still be
    streaming, and the chat is reloaded from what is saved."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        got = api("GET", f"/api/v1/chats/{chat_id}", token=token)
        for m in got["chat"]["history"]["messages"].values():
            if m.get("role") != "assistant" or m.get("done") is not True or needle not in (m.get("content") or ""):
                continue
            if sum(o.get("type") == "function_call_output" for o in m.get("output") or []) >= tool_results:
                return
        time.sleep(2)
    raise TimeoutError(f"{needle!r} not in a finished reply of {chat_id} after {timeout_s:.0f}s")


def poll(fetch, ok, what: str, timeout_s: float = 120, every_s: float = 1):
    """`fetch()` until `ok` holds for what it returned, which is returned."""
    deadline = time.time() + timeout_s
    while True:
        got = fetch()
        if ok(got):
            return got
        if time.time() > deadline:
            raise TimeoutError(f"{what}: still {got!r:.500} after {timeout_s:.0f}s")
        time.sleep(every_s)


def wait_children_answering(phrases: tuple, timeout_s: float = 120) -> None:
    """Until the scripted model has answered each sub-agent's request that
    carries its tool result (step 1 of its scene): read from the fake model's
    request log, the one place that sees the children's turns directly."""
    log = os.environ.get("E2E_FAKE_LLM_LOG", "")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        seen = set()
        try:
            with open(log, encoding="utf-8") as fh:
                for line in fh:
                    rec = json.loads(line)
                    msgs = rec["request"].get("messages") or []
                    # The child's own turn: its user message is the task. The
                    # parent's requests quote the task only inside a tool call.
                    users = json.dumps([m.get("content") for m in msgs if m.get("role") == "user"])
                    if any(m.get("role") == "tool" for m in msgs):
                        seen |= {p for p in phrases if p in users}
        except OSError:
            pass
        if seen == set(phrases):
            return
        time.sleep(1)
    raise TimeoutError(f"sub-agents not answering after {timeout_s:.0f}s: {phrases}")


def dump_children(session_key: str) -> None:
    """Print the timing fields of the parent's child rows as the Status
    Action reads them (sessions.list spawnedBy), for the run log."""
    out = subprocess.run(["openclaw", "gateway", "call", "sessions.list", "--json", "--params",
                          json.dumps({"spawnedBy": session_key, "limit": 50, "includeLastMessage": True})],
                         capture_output=True, text=True, timeout=90)
    try:
        rows = json.loads(out.stdout[out.stdout.find("{"):]).get("sessions") or []
    except ValueError:
        print(f"  sessions.list unreadable: {out.stderr[-500:]}")
        return
    now_ms = int(time.time() * 1000)
    for r in rows:
        fields = {k: r.get(k) for k in ("status", "startedAt", "endedAt", "updatedAt", "runtimeMs",
                                         "hasActiveRun", "subagentRunState")}
        print(f"  child row (now={now_ms}): {json.dumps(fields)}", flush=True)


def dump_child_history_shapes(session_key: str) -> None:
    """Print the shape of each child's chat.history (roles, block types and
    the tool-linking keys, no text), the input of the sub-agent drawer's run."""
    def call(method, params):
        out = subprocess.run(["openclaw", "gateway", "call", method, "--json", "--params", json.dumps(params)],
                             capture_output=True, text=True, timeout=90)
        try:
            return json.loads(out.stdout[out.stdout.find("{"):])
        except ValueError:
            print(f"  {method} unreadable: {out.stderr[-500:]}")
            return {}
    for row in call("sessions.list", {"spawnedBy": session_key, "limit": 50}).get("sessions") or []:
        shapes = []
        for m in call("chat.history", {"sessionKey": row["key"], "limit": 50}).get("messages") or []:
            c = m.get("content")
            blocks = "str" if isinstance(c, str) else [
                {k: (type(v).__name__ if k == "content" else v) for k, v in b.items()
                 if k in ("type", "id", "tool_use_id", "toolCallId", "content")}
                for b in c or [] if isinstance(b, dict)]
            shapes.append({"role": m.get("role"), "blocks": blocks,
                           **{k: m[k] for k in ("toolCallId", "toolName") if k in m}})
        print(f"  child history {row['key'][-12:]}: {json.dumps(shapes)}", flush=True)


_DIGITS = {  # 3x5 bitmap digits for the chart's labels
    "0": "111101101101111", "1": "010110010010111", "2": "111001111100111",
    "3": "111001111001111", "4": "101101111001001", "5": "111100111001111",
    "6": "111100111101111", "7": "111001010010010", "8": "111101111101111",
    "9": "111101111001111",
}


def forecast_chart_png(width: int = 600, height: int = 300) -> bytes:
    """A small bar chart of hourly temperatures as a PNG, standard library
    only: the image the media and image-input scenes show. Every third hour
    carries its hour (24 h) under the bar and its temperature above it, so a
    reply that quotes the chart can be checked against it."""
    import struct
    import zlib
    temps = [11, 11, 10, 10, 11, 12, 14, 16, 18, 19, 21, 22, 22, 21, 19, 17, 16, 15, 14, 13, 12, 12, 11, 11]
    rain = {15, 16, 17, 18}
    bg, bar, wet, axis, ink = (255, 255, 255), (59, 130, 246), (147, 197, 253), (209, 213, 219), (75, 85, 99)
    base = height - 40  # the axis line; hour labels sit below it
    slot = (width - 40) // len(temps)
    px = [[bg] * width for _ in range(height)]
    for x in range(20, width - 20):
        px[base][x] = axis
    for i, t in enumerate(temps):
        top = base - t * 9
        for x in range(20 + i * slot, 20 + i * slot + slot - 6):
            for y in range(top, base):
                px[y][x] = wet if i in rain else bar

    def text(label: str, cx: int, y0: int, scale: int = 3) -> None:
        w = (len(label) * 4 - 1) * scale
        x0 = cx - w // 2
        for k, ch in enumerate(label):
            bits = _DIGITS[ch]
            for r in range(5):
                for c in range(3):
                    if bits[r * 3 + c] == "1":
                        for dy in range(scale):
                            for dx in range(scale):
                                px[y0 + r * scale + dy][x0 + (k * 4 + c) * scale + dx] = ink
    for i in range(0, len(temps), 3):
        cx = 20 + i * slot + (slot - 6) // 2
        text(str(i), cx, base + 10)
        text(str(temps[i]), cx, base - temps[i] * 9 - 22)
    rows = [b"\x00" + b"".join(bytes(c) for c in row) for row in px]

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def upload_media(name: str, data: bytes) -> None:
    """Put a file where a MEDIA:<name> directive finds it: the Pipe's media
    file server (README, native media delivery)."""
    req = urllib.request.Request(f"http://127.0.0.1:18791/{name}", data=data, method="PUT")
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read().decode()
    if not body.startswith("ok:"):
        raise RuntimeError(f"media upload failed: {body}")


# The fake the stack-patch gives a key in provider config (see schedule_wake).
AUTOMATION_MODEL = "openai/gpt-5.5"


def schedule_wake(session_key: str, message: str, in_s: float, model: str = "") -> str:
    """Add a one-shot cron wake into the session; its job's id. The E2E suite
    calls it too, on a stack whose only model has a key: no model named."""
    at = (datetime.datetime.now(datetime.timezone.utc)
          + datetime.timedelta(seconds=in_s)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    # agentId: from OpenClaw 2026.10.10 a job needs its agent named when the
    # Gateway has more than one (main, title-gen). model: and it needs a
    # stored account or a key in provider config for the model it runs, which
    # the screenshots stack's anthropic fake has not (its other fakes do).
    params = {"name": "nightly-build-check", "agentId": "main", "schedule": {"kind": "at", "at": at},
              "sessionTarget": f"session:{session_key}",
              "payload": {"kind": "agentTurn", "message": message, **({"model": model} if model else {})},
              "delivery": {"mode": "none"}, "deleteAfterRun": True}
    job = gateway_call("cron.add", params)
    return (job.get("job") or job).get("id")


def gateway_call(method: str, params: dict) -> dict:
    out = subprocess.run(["openclaw", "gateway", "call", method, "--json", "--params", json.dumps(params)],
                         capture_output=True, text=True, timeout=90)
    if out.returncode:
        raise RuntimeError(f"{method} failed: {out.stderr[-1500:]}{out.stdout[-1500:]}")
    return json.loads(out.stdout[out.stdout.find("{"):])


def session_row(session_key: str) -> dict | None:
    """The session's row from the Gateway (sessions.list: its goal and hasActiveRun),
    None when it has none. Asked by key (`search`), because a stack that has run many
    scenes holds more sessions than one page of the plain list."""
    rows = gateway_call("sessions.list", {"search": session_key, "limit": 200}).get("sessions") or []
    return next((r for r in rows if r.get("key") == session_key), None)


def end_goal(session_key: str) -> None:
    """Clear the session's goal, if it has one, and wait until it is seen idle.

    From OpenClaw 2026.10.10 an active goal queues its own "Advance the active
    goal" turn after every clean turn, and each of those queues the next, until
    the goal is no longer active (the Gateway checks it before it starts a
    queued one). Nothing on the page ends that: a Stop button exists only while
    a reply streams, and a click that misses leaves the loop running through
    every scene after. The Gateway's own goal clear does, and `hasActiveRun`
    says when the last turn is over: the wait is for a row that is seen with no
    goal and no active run, never for a row that is missing."""
    goal = (session_row(session_key) or {}).get("goal")
    if goal:
        gateway_call("sessions.goal.clear", {"sessionKey": session_key, "goalId": goal["id"],
                                             "operationId": str(uuid.uuid4()), "issuedAtMs": int(time.time() * 1000)})
    poll(lambda: session_row(session_key),
         lambda row: row is not None and not row.get("goal") and not row.get("hasActiveRun"),
         f"the session {session_key} with no goal and no run", TURN_TIMEOUT_MS / 1000)


def gateway_release() -> tuple:
    """(year, month, patch) of the stack's OpenClaw: some shots need a newer one."""
    out = subprocess.run(["openclaw", "--version"], capture_output=True, text=True, timeout=60)
    m = re.search(r"(\d{4})\.(\d{1,2})\.(\d+)", out.stdout)
    return tuple(int(n) for n in m.groups()) if m else (0, 0, 0)


# Another chat of the same user, as the owner of an automation that runs in
# this one: its row says "by another chat of yours", the longest owner text.
OTHER_CHAT_ID = "00000000-0000-4000-8000-000000000001"


def add_chat_automation(session_key: str, *, name: str = "Morning forecast chart",
                        expr: str = "0 7 * * *", message: str = "Morning chart for the forecast app",
                        owner_key: str | None = None) -> str:
    """A daily automation that runs in this chat (ELI-163), made in this chat
    unless `owner_key` says another; its id, to remove it after the scene."""
    job = gateway_call("cron.add", {
        "name": name, "agentId": "main",
        "schedule": {"kind": "cron", "expr": expr, "tz": "UTC"},
        "sessionTarget": f"session:{session_key}",
        "owner": {"agentId": "main", "sessionKey": owner_key or session_key},
        "payload": {"kind": "agentTurn", "message": message, "model": AUTOMATION_MODEL},
        "delivery": {"mode": "none"}})
    return job.get("id") or job.get("job", {}).get("id")


# The sample plugin's claudeCliUsage.status waits this file's milliseconds
# (sample-usage/index.js): the one source a scene holds back.
USAGE_DELAY_FILE = "/tmp/openclaw-screenshot-usage-delay-ms"
STATUS_ROOT = "[data-testid=openclaw-status-modal-root]"
# Each Status dialog section: still loading (its skeleton) or filled.
SECTION_STATES = """() => Object.fromEntries(['context', 'thinking', 'limits', 'background', 'scheduled', 'subagents', 'agents'].map(n => {
  const s = document.getElementById('openclaw-status-section-' + n);
  if (!s) return [n, 'missing'];
  // A lazy fold has its count before the rows are requested on expansion.
  const folded = s.querySelector('button.fold[aria-expanded=false] small');
  const counted = folded && /^\\d+$/.test(folded.innerText.trim());
  return [n, !counted && s.querySelector(':scope > [data-openclaw-loading]') ? 'loading' : 'filled'];
}))"""
# The dialog's scroll box and where its title bar and footer sit.
DIALOG_LAYOUT = """() => {
  const body = document.getElementById('openclaw-status-sections');
  const panel = body.parentElement, head = panel.querySelector('header'), foot = panel.querySelector('footer');
  const r = el => { const b = el.getBoundingClientRect(); return [Math.round(b.top), Math.round(b.bottom)]; };
  return {viewport: [innerWidth, innerHeight], panel: r(panel), head: r(head), foot: r(foot),
          scrollHeight: body.scrollHeight, clientHeight: body.clientHeight, scrollTop: Math.round(body.scrollTop)};
}"""


def open_fold(page: Page, name: str) -> None:
    """Tap a folded Status dialog section open."""
    page.locator(f"{STATUS_ROOT} [data-openclaw-fold={name}][data-open=false] [data-openclaw-fold-head]").click()


# ── Page helpers ────────────────────────────────────────────────────

def sign_in_through_form(page: Page, token: str) -> None:
    """Sign the page in as the account behind `token` on the sign-in page, the way a person does."""
    email, password = LOGINS[token]
    page.goto(BASE + AUTH_PATH, timeout=180_000)
    page.locator(AUTH_EMAIL).fill(email)
    page.locator(AUTH_PASSWORD).first.fill(password)
    page.locator(AUTH_SUBMIT).first.click()
    page.wait_for_url(lambda url: AUTH_PATH not in url, timeout=60_000)


def new_session_context(browser, token: str, stored=(), **options):
    """A context signed in as the account behind `token`, in the light theme; `stored` are more localStorage entries
    (`{"name": ..., "value": ...}`). An account this run signed in itself goes through the form, so the context holds
    the session cookie; a bare token is written into the context's storage before any page loads (writing it from a
    loaded /auth page raced that page's own boot, which read the token, lost its session request to the next
    navigation and removed it)."""
    entries = [{"name": "theme", "value": "light"}, *stored]
    known = token in LOGINS
    if not known:
        entries.append({"name": "token", "value": token})
    ctx = browser.new_context(color_scheme="light", timezone_id="UTC",
                              storage_state={"cookies": [], "origins": [{"origin": BASE, "localStorage": entries}]},
                              **options)
    if known:
        door = ctx.new_page()
        sign_in_through_form(door, token)
        door.close()
    return ctx


# Every page load renews the browser's session, and Open WebUI 0.14.3 allows one session 30 renewals (routers/sessions.py,
# `limiter`), counted over the current clock minute and the whole one before. The next one is a 429 and the page lands on /auth.
SESSION_LOAD_LIMIT = 30
SESSION_REFRESH_PATH = "/api/v1/auths/sessions/refresh/browser"


class SessionLoads:
    """Counts what a context's pages use of their session's limit, and signs in again, as a new session, before it runs out."""

    def __init__(self, context):
        self.used = 0
        context.on("request", self._count)

    def _count(self, request) -> None:
        if SESSION_REFRESH_PATH in request.url:
            self.used += 1

    def renew(self, page: Page, token: str) -> None:
        """A new session for `page`'s context once half of the limit is used, so a test that starts now has the other half."""
        if self.used < SESSION_LOAD_LIMIT // 2:
            return
        page.context.clear_cookies()
        sign_in_through_form(page, token)
        page.wait_for_selector("#chat-input", timeout=60_000)
        self.used = 0


def signed_in_page(browser, token: str, device: dict, ui_locale: str | None = None) -> Page:
    """A page in a new context that starts signed in, in the light theme.
    `ui_locale` (`he-IL`) is Open WebUI's UI language, which it keeps in the browser."""
    stored = [{"name": "locale", "value": ui_locale}] if ui_locale else []
    ctx = new_session_context(browser, token, stored, **device, locale=ui_locale or "en-US")
    page = ctx.new_page()
    page.goto(BASE + "/")
    page.wait_for_selector("#chat-input", timeout=60_000)
    dismiss_popups(page)
    return page


def dismiss_popups(page: Page) -> None:
    """The first-login changelog and similar one-time dialogs."""
    for label in ("Okay, Let's Go!", "Okay", "Got it"):
        btn = page.get_by_role("button", name=label, exact=True)
        try:
            if btn.count() and btn.first.is_visible():
                btn.first.click(timeout=3000)
        except Exception:
            pass  # it closed on its own between the check and the click
    page.keyboard.press("Escape")


def new_chat(page: Page, model: str = MODEL) -> None:
    page.goto(f"{BASE}/?models={model}")
    page.wait_for_selector("#chat-input", timeout=60_000)
    dismiss_popups(page)


# Open WebUI 0.13.5 rewrites a new chat's composer once, a few hundred ms
# after the page loads (same element, no blur): a key typed in that moment is
# lost, as it is for a person (0.13.4 loses none). Nothing on the page says
# when it is done, so the text is checked and typed again.
COMPOSER_TYPE_ATTEMPTS = 3
# The composer's typography turns straight quotes curly as they are typed.
TYPOGRAPHIC_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


def type_in_composer(page: Page, text: str) -> None:
    """Type `text` in an empty composer like a person, until it reads `text`."""
    box = page.locator("#chat-input")
    got = None
    for _ in range(COMPOSER_TYPE_ATTEMPTS):
        box.click()
        # The composer keeps a draft across chats; start from an empty box.
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
        page.keyboard.type(text, delay=5)
        got = page.evaluate("() => document.querySelector('#chat-input').innerText.trim()")
        if got.translate(TYPOGRAPHIC_QUOTES) == text.strip():
            return
    raise AssertionError(f"the composer reads {got!r} after typing {text!r} {COMPOSER_TYPE_ATTEMPTS} times")


# A send the page took shows the message at once: its bubble, or the chat's URL.
SEND_TAKEN_MS = 10_000
SEND_TAKEN_JS = ("() => /^\\/c\\/[0-9a-f-]+/.test(location.pathname)"
                 " || !!document.querySelector('.user-message')")


def send(page: Page, text: str) -> str:
    """Type `text` in the composer like a person, send it, return the chat id.
    On a cold first load (a slow CI runner) Open WebUI 0.13.5's composer reset
    can come after the typing was checked, and the click then sends nothing:
    no request reaches the server. When the message shows nowhere, it is
    typed and sent once more; one that did go shows within SEND_TAKEN_MS, so
    nothing is sent twice."""
    for attempt in range(2):
        type_in_composer(page, text)
        # On a touch device Enter is a newline, so send the way a phone user does.
        page.locator("#send-message-button").click()
        try:
            page.wait_for_function(SEND_TAKEN_JS, timeout=SEND_TAKEN_MS, polling=250)
            break
        except Exception:
            held = page.evaluate("() => (document.querySelector('#chat-input') || {}).innerText || ''").strip()
            print(f"  send {attempt + 1}: the page took no message; the composer holds {held[:80]!r}", flush=True)
    # Open WebUI moves to /c/<id> with history.replaceState: no navigation event.
    wait_js(page, "() => /^\\/c\\/[0-9a-f-]+/.test(location.pathname)", "the new chat's URL", 60_000)
    return page.evaluate("() => location.pathname").split("/c/", 1)[1].strip("/")


def park_mouse(page: Page) -> None:
    """Move the pointer to empty chat space, so no tooltip covers the shot."""
    page.mouse.move(PHONE["viewport"]["width"] // 2, 700)
    page.wait_for_timeout(300)  # a tooltip fades out


def wait_js(page: Page, js: str, what: str, timeout_ms: int = TURN_TIMEOUT_MS) -> None:
    try:
        page.wait_for_function(js, timeout=timeout_ms, polling=250)
    except Exception as ex:
        raise TimeoutError(f"waiting for {what}: {ex}") from None


# The first Open WebUI with internal message rows (the inter-session-row scene).
MESSAGE_ROWS_FROM = (0, 13, 5)
# The first Open WebUI that draws an exec card as its command view (the command-view scenes, ELI-609).
AGENT_VIEWS_FROM = (0, 13, 4)
# The command-view scenes' exec (scenes.json): its output, under its command, once the card is open.
COMMAND_VIEW_OUTPUT = "src/forecast/cache.py"


def owui_version() -> tuple:
    """Open WebUI's version, as (major, minor, patch); () when it does not say."""
    version = str((api("GET", "/api/version") or {}).get("version") or "")
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])
NATIVE_THREADS_SCENE = "native-threads"
LAST_ASSISTANT = "[...document.querySelectorAll('.chat-assistant')].pop()"
# The last reply, between the top bar and the composer, as a shot's clip.
LAST_REPLY_CLIP = f"""() => {{
  const a = {LAST_ASSISTANT};
  a.scrollIntoView({{block: 'end'}});
  const nav = document.querySelector('nav');
  const top = Math.max(a.getBoundingClientRect().top - 36, nav ? nav.getBoundingClientRect().bottom : 0);
  const box = document.getElementById('message-input-container');
  const bottom = Math.min(a.getBoundingClientRect().bottom + 8, box ? box.getBoundingClientRect().top : innerHeight);
  return {{x: 0, y: top, width: innerWidth, height: bottom - top}};
}}"""
# The Send now arrow of a message Open WebUI queued above the composer.
SEND_NOW_ICON = "M4.5 10.5 12 3m0 0 7.5 7.5M12 3v18"
# The Status dialog's sub-agent elapsed cells (the only 10 px spans in it).
ELAPSED_CELLS = """() => [...document.querySelectorAll('#openclaw-status-section-subagents .claw-row .line')]
  .map(row => row.querySelectorAll('small')[1]?.textContent.trim()).filter(Boolean)"""
FIRST_ASSISTANT = "document.querySelector('.chat-assistant')"
REBUILD_SAYS = "Rebuilding the cache from the forecast API."
REBUILD_DONE = "The cache is rebuilt"
GOAL_ANSWER = "Goal set: the hourly view on staging"
# From OpenClaw 2026.10.10 the Gateway steers a message sent while a run works
# into that run: the run ends its reply at the next step and the scripted
# model answers the new message, so the rebuild's closing line is never said
# and the new message shows the Pipe's pending note, not "Queued". Before it,
# the message waits and the rebuild finishes first (writer.py
# UI_TEXT "steer_pending"; the E2E suite's _steers).
STEER_RELEASE = (2026, 10, 10)
STEER_PENDING = "it reads it at its next step"
QUEUED_NOTE = "Queued"
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
QUEUED_SUMMARY = "the summary is in the forecast channel"   # the last of the three queued messages is answered
TOOL_OUTPUT_ITEM = "function_call_output"   # the saved result of a tool call in a reply's output


def opened_card_clip(message_js: str) -> str:
    """Just the message's first card, opened, centred in the viewport and
    below the chat's sticky header (an element shot puts the header over
    its top). Opened, a card shows its Output, or from Open WebUI 0.13.4 an
    exec card its command view's block (a <pre>)."""
    return f"""() => {{
      const btn = {message_js}.querySelector('[role=button]');
      let card = btn;
      while (card.parentElement && !/output/i.test(card.innerText) && !card.querySelector('pre')) card = card.parentElement;
      card.scrollIntoView({{block: 'center'}});
      const r = card.getBoundingClientRect();
      const nav = document.querySelector('nav');
      const top = Math.max(r.top, nav ? nav.getBoundingClientRect().bottom : 0, 0);
      return {{x: 0, y: top, width: innerWidth, height: Math.min(r.bottom + 12, innerHeight) - top}};
    }}"""


CARDS_STATE = f"""() => {{
  const a = {LAST_ASSISTANT}; if (!a) return null;
  // a finished card has the green check, or the red X when its call failed (ELI-278)
  return {{done: a.querySelectorAll('[role=button] .text-emerald-500, [role=button] .text-red-500').length,
          active: a.querySelectorAll('[role=button] .shimmer').length}};
}}"""


def reply_with(text: str) -> str:
    """JS expression: the assistant reply that shows `text` (the first one, or null)."""
    return f"[...document.querySelectorAll('.chat-assistant')].find(a => a.innerText.includes({json.dumps(text)}))"


def reply_done_js(reply: str) -> str:
    """JS predicate: the reply (a `reply_with` expression) is finished: its Copy button is there."""
    return (f"() => {{ const a = {reply}; const m = a && a.closest('[id^=message-]'); "
            "return !!(m && m.querySelector('button[aria-label=\"Copy\"]')); }")


def reply_finished_js(copy: bool = True) -> str:
    """JS predicate: the last reply is over: no Stop button on the page, neither a "Thinking"
    status nor a running tool card left in it, and (`copy`) its message has the Copy button.
    A note (an error, a usage limit) has no Copy button: `copy=False`."""
    has_copy = "m.querySelector('button[aria-label=\"Copy\"]')" if copy else "true"
    return f"""() => {{
  const a = {LAST_ASSISTANT}; const m = a && a.closest('[id^=message-]');
  return !!(a && m && {has_copy}
    && !document.querySelector('button[aria-label="Stop"]')
    && !a.querySelector('.shimmer') && !/Thinking[.…]/.test(a.innerText));
}}"""


LAST_REPLY_FINISHED = reply_finished_js()


def wait_reply_finished(page: Page, what: str, timeout_ms: int = TURN_TIMEOUT_MS, copy: bool = True) -> None:
    """Until the last reply is over and its text has stopped changing for a second.
    A needle in the text is only a first token: a shot taken on it shows the reply
    mid-stream (a cursor, Thinking..., Stop). Every shot of a finished reply waits here."""
    finished = reply_finished_js(copy)
    wait_js(page, finished, what, timeout_ms)
    for _ in range(20):
        before = page.evaluate(f"() => ({LAST_ASSISTANT}).innerText")
        page.wait_for_timeout(1000)
        if page.evaluate(finished) and page.evaluate(f"() => ({LAST_ASSISTANT}).innerText") == before:
            return
    raise TimeoutError(f"waiting for {what}: the reply kept changing")


def last_text_has(*needles: str, lacks: str | None = None) -> str:
    """JS predicate: the last assistant message shows every needle (and not `lacks`)."""
    cond = " && ".join(f"t.includes({json.dumps(n)})" for n in needles)
    if lacks:
        cond += f" && !t.includes({json.dumps(lacks)})"
    return f"() => {{ const a = {LAST_ASSISTANT}; if (!a) return false; const t = a.innerText; return {cond}; }}"


def visible_text(page: Page, selector: str | None = None) -> str:
    """The text a reader can see, with the values of the fields on screen (an
    input's value is not part of innerText, and a token in a valve field is
    still on screen)."""
    root = page.locator(selector).first if selector else page.locator("body")
    return root.evaluate("""el => el.innerText + '\\n' +
        [...el.querySelectorAll('input, textarea')].filter(f => {
          const r = f.getBoundingClientRect();
          return r.bottom > 0 && r.top < innerHeight && r.width > 0;
        }).map(f => f.value).join('\\n')""")


# Where the sub-agent drawer's parts sit against the viewport (ELI-155).
DRAWER_LAYOUT = """() => {
  const root = document.querySelector('[data-testid=openclaw-drawer-root]'), panel = root && (root.querySelector('.claw-sheet-region') || root);
  const f = el => { if (!el) return null; const r = el.getBoundingClientRect();
    return {top: Math.round(r.top), height: Math.round(r.height)}; };
  const parts = panel ? [...panel.querySelectorAll(':scope > header,:scope > .claw-body,:scope > footer')] : [];
  const scroller = parts.find(el => /auto|scroll/.test(getComputedStyle(el).overflowY));
  return {viewport: [innerWidth, innerHeight], panel: f(panel), header: f(parts[0]),
          headerLines: parts[0] ? parts[0].innerText.split('\\n').length : null,
          scroller: f(scroller), scrollerIndex: parts.indexOf(scroller),
          scrolls: !!scroller && scroller.scrollHeight > scroller.clientHeight};
}"""


def back_to_dialog(page: Page) -> None:
    """Close the sub-agent drawer: its back button on a phone."""
    page.locator("[data-testid=openclaw-drawer-root] button", has_text="Back").first.click()
    page.wait_for_selector("[data-testid=openclaw-drawer-root]", state="detached", timeout=10_000)


# The in-chat map (scenes.json "two days in Lisbon on foot"; scripts/screenshots/sample-usage/lisbon-map.json).
MAP_ASK = "Plan two days in Lisbon on foot, with a map"
MAP_DONE = "send me its street"
MAP_FRAME = ".chat-assistant iframe"
MAP_STOPS = 8              # the stops the map plugin placed (a ninth was not found)
MAP_STOPS_SHOWN = 1        # the last stops in the map-stops shot, above the agent's words
MAP_TILES_HOST = "tiles.openfreemap.org"
MAP_WAIT_MS = 60_000       # the MapLibre script, the style and the tiles, loaded live
MAP_CLIP_MARGIN_PX = 8
MAP_COMPOSER_GAP_PX = 12   # between the map's bottom and the composer, once scrolled
MAP_DRAG_STEPS = 5
MAP_DRAG_STEP_PX = 6
MAP_HINT_IN_MS = 150       # MapLibre's two-finger hint fades in (50 ms) and holds a second before it fades
# The browser for the map scenes: WebGL in software on a runner with no GPU (Chromium no longer
# falls back to SwiftShader for WebGL on its own).
MAP_BROWSER_ARGS = ["--enable-unsafe-swiftshader"]
# Until the map's iframe has its full height (the page posts it) and is laid out.
MAP_FRAME_SIZED_JS = f"""() => {{
  const f = [...document.querySelectorAll({json.dumps(MAP_FRAME)})].pop();
  if (!f) return false;
  const h = f.getBoundingClientRect().height;
  const same = window.__mapH === h; window.__mapH = h;
  return same && h > innerHeight / 2;
}}"""


def wait_map_frame_sized(page: Page, frame) -> None:
    wait_js(page, MAP_FRAME_SIZED_JS, "the map's frame at its full height", MAP_WAIT_MS)


def wait_map(page: Page):
    """The last reply's map, drawn by MapLibre on its tiles with every pin: its frame locator."""
    frame = page.frame_locator(MAP_FRAME).last
    frame.locator("li.stop").first.wait_for(timeout=MAP_WAIT_MS)
    assert frame.locator("li.stop").count() == MAP_STOPS
    # The map is shown only once its tiles are in; until then the drawing is.
    frame.locator("#mapview").wait_for(state="visible", timeout=MAP_WAIT_MS)
    assert frame.locator(".pin").count() == MAP_STOPS
    assert not frame.locator("#fallback").is_visible()
    wait_map_frame_sized(page, frame)
    return frame


def scroll_chat(page: Page, dy: float | None) -> None:
    """Scroll the chat (the map frame's scrolling ancestor) down by `dy` px, or to its end (None)."""
    page.evaluate(f"""(dy) => {{
      let el = [...document.querySelectorAll({json.dumps(MAP_FRAME)})].pop();
      while (el && !(el.scrollHeight > el.clientHeight && /(auto|scroll)/.test(getComputedStyle(el).overflowY)))
        el = el.parentElement;
      el = el || document.scrollingElement;
      if (dy === null) el.scrollTop = el.scrollHeight; else el.scrollBy(0, dy);
    }}""", dy)
    page.wait_for_timeout(300)  # the scroll settles


def composer_top(page: Page) -> float:
    return page.evaluate("() => document.getElementById('message-input-container').getBoundingClientRect().top")


def scroll_map_above_composer(page: Page, frame) -> dict:
    """Scroll the chat until the map's bottom sits just above the composer; the map's box then."""
    box = frame.locator("#map").bounding_box()
    scroll_chat(page, box["y"] + box["height"] + MAP_COMPOSER_GAP_PX - composer_top(page))
    return frame.locator("#map").bounding_box()


def ask_to_map_clip(page: Page, frame) -> dict:
    """The question and the reply's map under it: the chat scrolled so the user's message sits under
    the top bar, clipped from there to under the map (the map's page comes before the reply's words).
    It has to fit above the composer."""
    ask = "() => [...document.querySelectorAll('.user-message')].pop().getBoundingClientRect().top"
    nav = page.evaluate("() => { const n = document.querySelector('nav'); return n ? n.getBoundingClientRect().bottom : 0; }")
    scroll_chat(page, page.evaluate(ask) - MAP_CLIP_MARGIN_PX - nav)
    top = page.evaluate(ask) - MAP_CLIP_MARGIN_PX
    box = frame.locator("#map").bounding_box()
    bottom = box["y"] + box["height"] + MAP_CLIP_MARGIN_PX
    assert bottom <= composer_top(page), f"the question and the map do not fit above the composer ({bottom:.0f} px)"
    return {"x": 0, "y": top, "width": page.viewport_size["width"], "height": bottom - top}



def system_model_config_path(token: str) -> str:
    """The task-model settings (title, follow-up, tags...): `/api/v1/system_model/config` from Open WebUI 0.14.0,
    which gave `/api/v1/tasks` to its new Tasks feature; `/api/v1/tasks/config` before."""
    try:
        if isinstance(api("GET", "/api/v1/system_model/config", token=token), dict):
            return "/api/v1/system_model/config"
    except (ValueError, RuntimeError):
        pass
    return "/api/v1/tasks/config"

class Shooter:
    def __init__(self, out: str, only: set | None):
        self.out, self.only = out, only
        self.failures: list = []
        self.written: list = []
        self.ran: set = set()   # scenes run, for a selection or as a prerequisite
        self.quiet = False   # running a scene only as another one's prerequisite
        self.host = socket.gethostname()
        os.makedirs(os.path.join(out, "debug"), exist_ok=True)

    def wanted(self, name: str) -> bool:
        return not self.only or name in self.only

    def fail_unrun_selection(self) -> None:
        """A selected scene that never ran (unknown, removed, or skipped
        because what it needs is missing) wrote nothing: that fails the run."""
        for name in sorted((self.only or set()) - self.ran):
            self.failures.append(f"{name}: selected with --only but never ran")

    def check_text(self, page: Page, name: str, selector: str | None, allow: tuple = ()) -> None:
        text = visible_text(page, selector)
        for ok in allow:  # text a scene shows on purpose, such as a channel's "@OpenClaw" mention
            text = text.replace(ok, "")
        hits = deny_hits(text, (self.host,))
        if hits:
            raise AssertionError(f"{name}: deny-listed text visible: {sorted(set(hits))[:10]}")

    def shot(self, page: Page, name: str, *, selector: str | None = None,
             clip_js: str | None = None, clip: dict | None = None, text_selector: str | None = None,
             allow: tuple = (), animations: str = "disabled") -> None:
        """The viewport, one element, or a clip (JS-computed or given), as <name>-light.png.
        `animations="allow"` keeps a hint that is fading out on screen ("disabled" ends its fade)."""
        # A toast from another chat's reply is never the subject of a shot.
        page.evaluate("""() => { if (document.getElementById('shot-no-toasts')) return;
          const s = document.createElement('style'); s.id = 'shot-no-toasts';
          s.textContent = '[data-sonner-toaster], section[aria-label^="Notifications"] { display: none !important; }';
          document.head.appendChild(s); }""")
        self.check_text(page, name, text_selector or selector, allow)
        if self.quiet:
            print(f"  skipped {name} (not selected)", flush=True)
            return
        path = os.path.join(self.out, f"{name}-light.png")
        if selector:
            page.locator(selector).first.screenshot(path=path, animations=animations)
        elif clip_js or clip:
            page.screenshot(path=path, clip=clip or page.evaluate(clip_js), animations=animations)
        else:
            page.screenshot(path=path, animations=animations)
        self.written.append(path)
        print(f"  wrote {path}", flush=True)

    def run(self, name: str, fn, *args, needed_by: tuple = ()) -> None:
        """Run scene `name`. A scene that others build on (`needed_by`) also
        runs when only they are selected (`--only`), without writing its own
        images: they are not what was asked for."""
        prerequisite = not self.wanted(name) and any(self.wanted(n) for n in needed_by)
        if not self.wanted(name) and not prerequisite:
            return
        print(f"[{name}]" + (" (for " + ", ".join(n for n in needed_by if self.wanted(n)) + ")"
                             if prerequisite else ""), flush=True)
        page = args[0]
        self.ran.add(name)
        self.quiet = prerequisite
        try:
            fn(*args)
        except Exception as ex:
            self.failures.append(f"{name}: {ex}")
            print(f"  FAILED: {ex}", flush=True)
            traceback.print_exc()
            base = os.path.join(self.out, "debug", name)
            try:
                page.screenshot(path=base + ".png", full_page=True)
                with open(base + ".html", "w", encoding="utf-8") as fh:
                    fh.write(page.content())
            except Exception as dex:
                print(f"  (debug capture failed: {dex})")
        finally:
            self.quiet = False


# ── Scenes ──────────────────────────────────────────────────────────

class Scenes:
    def __init__(self, token: str, shooter: Shooter):
        self.token, self.s = token, shooter
        self.hero_chat: str | None = None
        self.spawn_chat: str | None = None
        self.background_chat: str | None = None
        self.long_chat: str | None = None
        self.map_chat: str | None = None
        self.steers = gateway_release() >= STEER_RELEASE

    def hero(self, page: Page) -> None:
        """#1 hero-tool-cards mid-run, then #5 tool-card-expanded once done."""
        new_chat(page)
        self.hero_chat = send(page, "What changed in this repo this week?")
        wait_js(page, f"() => {{ const s = ({CARDS_STATE})(); return s && s.done >= 2 && s.active >= 1; }}",
                "two finished tool cards and one running")
        # Down to just below the running card: the empty chat and the composer
        # under it would take half the README's first screen on a phone.
        clip = f"""() => {{
          const cards = [...{LAST_ASSISTANT}.querySelectorAll('[role=button]')];
          const bottom = cards[cards.length - 1].getBoundingClientRect().bottom + 56;
          return {{x: 0, y: 0, width: innerWidth, height: Math.min(innerHeight, Math.ceil(bottom))}};
        }}"""
        self.s.shot(page, "hero-tool-cards", clip_js=clip)
        # Saved, cards included: the page shows the answer while the run still
        # streams it, and the next shot reloads this chat (ELI-266).
        wait_api(self.token, self.hero_chat, "The build is clean", tool_results=3)
        set_title(self.token, self.hero_chat, "Repo changes this week")

    def expanded(self, page: Page) -> None:
        page.goto(f"{BASE}/c/{self.hero_chat}")
        wait_js(page, f"() => {{ const s = ({CARDS_STATE})(); return s && s.done >= 3; }}", "three finished cards")
        wait_reply_finished(page, "the saved reply", copy=False)
        page.locator(".chat-assistant").last.locator("[role=button]").first.click()
        wait_js(page, f"() => {{ const a = {LAST_ASSISTANT}; return a && /output|\\$ cd/i.test(a.innerText) && a.innerText.includes('git log'); }}",
                "the opened card's input and output")
        self.s.shot(page, "tool-card-expanded", clip_js=opened_card_clip(LAST_ASSISTANT),
                    text_selector=".chat-assistant >> nth=-1")

    def composer_status(self, page: Page) -> None:
        page.goto(f"{BASE}/c/{self.hero_chat}")
        btn = page.locator('button[aria-label="OpenClaw status"]')
        btn.wait_for(timeout=60_000)
        wait_reply_finished(page, "the saved reply", copy=False)
        clip = """() => {
          const b = document.querySelector('button[aria-label="OpenClaw status"]');
          const f = b.closest('form') || b.parentElement.parentElement;
          const r = f.getBoundingClientRect();
          return {x: Math.max(0, r.x), y: Math.max(0, r.y - 8), width: Math.min(r.width, innerWidth), height: r.height + 16};
        }"""
        self.s.shot(page, "composer-status", clip_js=clip, text_selector="form")

    def question(self, page: Page) -> None:
        new_chat(page)
        chat = send(page, "Can you set up CI for the forecast app?")
        # Open WebUI 0.12 shows the card above the composer, not in the message.
        wait_js(page, "() => { const t = document.body.innerText; return t.includes('Where should the checks run?') && t.includes('Only on my machine') && /recommended/i.test(t); }",
                "the question card with its options")
        set_title(self.token, chat, "CI for the forecast app")
        self.s.shot(page, "question-card")

    def secret_request(self, page: Page) -> None:
        """The masked dialog for a secret the agent requests (OpenClaw 2026.10.10+)."""
        new_chat(page)
        chat = send(page, "Save my weather API key for the forecast app")
        # Open WebUI's SensitiveInput masks with its `password` class until
        # its eye button is pressed.
        wait_js(page, "() => !!document.querySelector('#event-confirm-input.password')",
                "the masked secret dialog")
        set_title(self.token, chat, "Weather API key")
        page.locator("#event-confirm-input").fill("wk-8c1f3a9d0b")
        self.s.shot(page, "secret-request")
        page.get_by_role("button", name="Cancel").click()

    def plugin_approval(self, page: Page) -> None:
        """The card for a tool call a plugin holds for approval."""
        new_chat(page)
        chat = send(page, "Ship forecast-app 1.4 to production")
        wait_js(page, "() => { const t = document.body.innerText; return t.includes('Deploy to production') "
                      "&& t.includes('Allow once') && t.includes('Always allow'); }",
                "the approval card")
        set_title(self.token, chat, "Ship forecast-app 1.4")
        self.s.shot(page, "plugin-approval")
        page.locator("section button", has=page.locator("span", has_text="Deny")).first.click()

    def native_threads(self, page: Page) -> None:
        """Same real spawns with and without the opt-in projection on stock 0.14.3."""
        old = pipe_valves(self.token, NATIVE_THREADS=False)
        try:
            for enabled, name in ((False, "native-threads-before"), (True, NATIVE_THREADS_SCENE)):
                pipe_valves(self.token, NATIVE_THREADS=enabled)
                new_chat(page)
                chat = send(page, "Compare hosting for the forecast app: Fly.io or Render?")
                wait_js(page, f"() => {LAST_ASSISTANT}?.innerText.includes('side by side')",
                        "the parent reply")
                set_title(self.token, chat, "Hosting for the forecast app")
                page.locator('button[aria-label="Status"]:visible').first.click()
                if enabled:
                    for label in ("Fly.io pricing", "Render pricing"):
                        page.locator("li:visible").filter(has_text=label).get_by_text("Stop", exact=True).wait_for()
                else:
                    assert not api("GET", f"/api/v1/chats/{chat}/children", token=self.token)
                # Stock shows a copyable UUID. Omit just that row in both
                # public shots; the normal full-page privacy check still runs.
                id_row = page.get_by_text("Chat ID", exact=True).locator("..")
                id_row.get_by_text(chat, exact=True).wait_for()
                id_row.evaluate("row => row.style.display = 'none'")
                self.s.shot(page, name)
                page.keyboard.press("Escape")
        finally:
            pipe_valves(self.token, **old)

    def status_and_drawer(self, page: Page) -> None:
        """#3 status-dialog with two running sub-agents, #4 subagent-drawer."""
        new_chat(page)
        chat = send(page, "Compare hosting for the forecast app: Fly.io or Render?")
        wait_js(page, f"() => {{ const a = {LAST_ASSISTANT}; return a && a.innerText.includes('side by side'); }}",
                "the parent's reply")
        set_title(self.token, chat, "Hosting for the forecast app")
        # Open the dialog once both sub-agents are mid-answer (each has had its
        # tool result back and is streaming prose), as the scripted model saw it.
        wait_children_answering(("Price out Fly.io", "Price out Render"))
        me = api("GET", "/api/v1/auths/", token=self.token)
        dump_children(f"agent:main:openwebui-{me['id']}-{chat}")
        page.locator('button[aria-label="OpenClaw status"]').click()
        root = "[data-testid=openclaw-status-modal-root]"
        wait_js(page, f"""() => {{
          const r = document.querySelector('{root}'); if (!r) return false;
          const t = r.innerText;  // section headers are uppercased by CSS
          return /subagents\\s*2\\b/i.test(t) && t.includes('Fly.io') && t.includes('Render')
            && /5h/.test(t) && /week/i.test(t);
        }}""", "the status dialog with two sub-agents and rate limits", 60_000)
        self.s.shot(page, "status-dialog", text_selector=root)
        opened_elapsed = page.evaluate(ELAPSED_CELLS)
        opened_at = time.monotonic()
        page.locator(f"{root} button", has_text="Fly.io").first.click()
        page.wait_for_selector("[data-testid=openclaw-drawer-root]", timeout=30_000)
        wait_js(page, """() => { const d = document.querySelector('[data-testid=openclaw-drawer-root]');
                 return d && d.innerText.includes('Fly.io') && /running/i.test(d.innerText); }""",
                "the drawer's header", 30_000)
        # As it opens, before anything else is clicked: where the drawer sits
        # relative to the Status dialog is what this shot is for.
        self.s.shot(page, "subagent-drawer-open")
        z = page.evaluate("""() => ({
          drawer: getComputedStyle(document.querySelector('[data-testid=openclaw-drawer-root]')).zIndex,
          dialog: getComputedStyle(document.querySelector('[data-testid=openclaw-status-modal-root]')).zIndex})""")
        print(f"  computed z-index: {z}", flush=True)
        if z["drawer"] == "auto" or (z["dialog"] != "auto" and int(z["drawer"]) <= int(z["dialog"])):
            raise AssertionError(f"the sub-agent drawer opens behind the status dialog (computed z-index {z})")
        # Its run as a read-only chat: the child's own words, its read call
        # with its result back, and the step it is on now.
        wait_js(page, """() => { const s = document.getElementById('openclaw-drawer-stream');
                 return s && s.querySelector('[data-openclaw-card]') && s.querySelector('[data-openclaw-note=working]')
                   && s.innerText.includes("start from the app's README"); }""",
                "the drawer's run so far", 60_000)
        dump_child_history_shapes(f"agent:main:openwebui-{me['id']}-{chat}")
        page.locator("#openclaw-drawer-stream [data-openclaw-card-button]").first.click()
        wait_js(page, """() => /output/i.test(document.getElementById('openclaw-drawer-stream').innerText)""",
                "the opened card's output", 10_000)
        print("  drawer layout: " + json.dumps(page.evaluate(DRAWER_LAYOUT)), flush=True)
        print("  drawer run: " + json.dumps(page.locator("#openclaw-drawer-stream").inner_text()[:600]), flush=True)
        self.s.shot(page, "subagent-drawer", text_selector="[data-testid=openclaw-drawer-root]")
        # Back to the dialog, a while after it opened: a running row's elapsed
        # time has moved on from what the dialog first showed (ELI-120).
        back_to_dialog(page)
        # Ten seconds after it opened, so the change reads at a glance.
        page.wait_for_timeout(max(0, 10_000 - (time.monotonic() - opened_at) * 1000))
        print(f"  elapsed at open {opened_elapsed}, now {page.evaluate(ELAPSED_CELLS)}", flush=True)
        self.s.shot(page, "status-dialog-later", text_selector=root)

    def subagents_long(self, page: Page) -> None:
        """Two finished sub-agents: one labelled with a 1,250-character task,
        one with no label (ELI-155)."""
        new_chat(page)
        chat = send(page, "Benchmark the forecasters against our baseline")
        wait_js(page, last_text_has("Two sub-agents are on it"), "the parent's reply")
        set_title(self.token, chat, "Forecaster benchmark")
        self.long_chat = chat
        # The parent's replies to each result: both sub-agents have ended.
        wait_api(self.token, chat, "The benchmark is back", 240)
        wait_api(self.token, chat, "only station 4 changed", 240)
        page.locator('button[aria-label="OpenClaw status"]').click()
        root = STATUS_ROOT
        # Nothing runs, so every section opens folded (ELI-163).
        wait_js(page, f"""() => {{ const st = ({SECTION_STATES})(); const r = document.querySelector('{root}');
          return Object.values(st).every(v => v === 'filled') && /subagents\\s*2\\b/i.test(r.innerText)
            && !r.querySelector('[data-openclaw-fold][data-open=true]'); }}""",
                "the status dialog, every section folded", 60_000)
        self.s.shot(page, "status-dialog-folded", text_selector=root)
        # The first tap's request is dropped, as a phone losing its connection
        # drops it: the section says so and offers Retry, which loads the rows.
        dropped = []

        def drop_once(route):
            if not dropped and "subagent-rows" in (route.request.post_data or ""):
                dropped.append(1)
                route.abort("internetdisconnected")
            else:
                route.continue_()
        page.route("**/api/chat/actions/**", drop_once)
        open_fold(page, "subagents")
        wait_js(page, """() => /could not load the sub-agents/i.test(
          (document.getElementById('openclaw-status-section-subagents') || {}).innerText || '')""",
                "the failed tap's message", 30_000)
        self.s.shot(page, "status-subagents-retry", selector="#openclaw-status-section-subagents")
        page.unroute("**/api/chat/actions/**")
        retry = page.locator("#openclaw-status-section-subagents button", has_text="Retry")
        if retry.count():
            retry.click()
        wait_js(page, f"""() => {{ const r = document.querySelector('{root}'); if (!r) return false;
          return /noise table/i.test(r.innerText) && /forecast/i.test(r.innerText); }}""",
                "the unfolded sub-agents with their tasks", 60_000)
        rows = f"{root} #openclaw-status-section-subagents [data-openclaw-row]"
        print("  dialog rows: " + json.dumps(page.evaluate(f"""() => [...document.querySelectorAll('{rows}')]
          .map(b => ({{h: Math.round(b.getBoundingClientRect().height), chars: b.innerText.length}}))""")), flush=True)
        self.s.shot(page, "subagents-long-dialog", text_selector=root)
        page.locator(rows).filter(has_text=re.compile("Forecaster benchmark|pre-registered baseline")).first.click()
        page.wait_for_selector("[data-testid=openclaw-drawer-root]", timeout=30_000)
        wait_js(page, "() => /PR #12/.test((document.querySelector('[data-testid=openclaw-drawer-root]') || {}).innerText || '')",
                "the drawer filled", 60_000)
        print("  drawer layout: " + json.dumps(page.evaluate(DRAWER_LAYOUT)), flush=True)
        self.s.shot(page, "subagents-long-drawer", text_selector="[data-testid=openclaw-drawer-root]")
        page.locator("[data-testid=openclaw-drawer-root] [data-openclaw-more=task]").click()
        self.s.shot(page, "subagents-long-task", text_selector="[data-testid=openclaw-drawer-root]")
        back_to_dialog(page)
        page.locator(rows).filter(has_text="noise table").first.click()
        page.wait_for_selector("[data-testid=openclaw-drawer-root]", timeout=30_000)
        wait_js(page, "() => /station 4/.test((document.querySelector('[data-testid=openclaw-drawer-root]') || {}).innerText || '')",
                "the unlabelled sub-agent's drawer", 60_000)
        print("  drawer layout: " + json.dumps(page.evaluate(DRAWER_LAYOUT)), flush=True)
        self.s.shot(page, "subagents-unlabelled-drawer", text_selector="[data-testid=openclaw-drawer-root]")
        back_to_dialog(page)
        page.keyboard.press("Escape")

    def drawer_long_parent(self, page: Page) -> None:
        """The labelled sub-agent's drawer, with the Control UI link on, under
        a parent chat whose title runs past 60 characters: the line holding
        the model, the parent and the link, on a phone. A shot for a PR's
        Before and After, not one the docs show."""
        fid = "openclaw_status_action"
        before = api("GET", f"/api/v1/functions/id/{fid}/valves", token=self.token) or {}
        api("POST", f"/api/v1/functions/id/{fid}/valves/update",
            {**before, "CONTROL_UI_URL": "https://openclaw.example.com"}, self.token)
        try:
            set_title(self.token, self.long_chat,
                      "Forecaster benchmark against the pre-registered baseline, all stations")
            page.locator('button[aria-label="OpenClaw status"]').click()
            root = STATUS_ROOT
            wait_js(page, f"""() => /subagents\\s*2\\b/i.test((document.querySelector('{root}') || {{}}).innerText || '')""",
                    "the status dialog", 60_000)
            open_fold(page, "subagents")
            rows = f"{root} #openclaw-status-section-subagents [data-openclaw-row]"
            wait_js(page, f"""() => [...document.querySelectorAll('{rows}')].some(r => /noise table/i.test(r.innerText))""",
                    "the unfolded sub-agents", 60_000)
            page.locator(rows).filter(has_text="Forecaster benchmark").first.click()
            page.wait_for_selector("[data-testid=openclaw-drawer-root]", timeout=30_000)
            wait_js(page, """() => { const m = document.getElementById('openclaw-drawer-meta');
                     return !!m && /all stations/.test(m.innerText) && !!m.querySelector('a[target=_blank]'); }""",
                    "the drawer's meta line with the parent and the link", 60_000)
            print("  meta line: " + json.dumps(page.evaluate("""() => {
              const m = document.getElementById('openclaw-drawer-meta'), a = m.querySelector('a[target=_blank]');
              const r = el => { const b = el.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.right)]; };
              return {row: r(m), link: r(a), viewport: innerWidth}; }""")), flush=True)
            self.s.shot(page, "drawer-long-parent", text_selector="[data-testid=openclaw-drawer-root]")
            back_to_dialog(page)
            page.keyboard.press("Escape")
        finally:
            api("POST", f"/api/v1/functions/id/{fid}/valves/update", before, self.token)

    def background(self, page: Page) -> None:
        """ELI-163: work left running in this chat. #1 the dialog with one
        source held back (the sample rate limits), every other section
        already filled; #2 Background unfolded with the four imports, the
        failed check before them (ELI-232: a command without a title), the
        other sections opened; #3 Scheduled with two automations, one made in
        another chat (the longest owner text, wrapped on a phone)."""
        new_chat(page)
        chat = send(page, "Import the station data for all four regions.")
        wait_js(page, last_text_has("All four imports are running"), "the reply")
        set_title(self.token, chat, "Station data import")
        me = api("GET", "/api/v1/auths/", token=self.token)
        key = f"agent:main:openwebui-{me['id']}-{chat}"
        jobs = [add_chat_automation(key),
                add_chat_automation(key, name="Weekly station summary", expr="0 8 * * 1",
                                    message="Summarise the week's station data",
                                    owner_key=f"agent:main:openwebui-{me['id']}-{OTHER_CHAT_ID}")]
        root = STATUS_ROOT
        try:
            with open(USAGE_DELAY_FILE, "w", encoding="utf-8") as fh:
                # Under the Action's 10 s timeout for this request.
                fh.write("6000")
            try:
                opened = time.monotonic()
                page.locator('button[aria-label="OpenClaw status"]').click()
                wait_js(page, f"""() => {{ const st = ({SECTION_STATES})();
                  return st.limits === 'loading' && ['context', 'background', 'scheduled', 'subagents', 'agents'].every(n => st[n] === 'filled')
                    && /import-stations/.test(document.querySelector('{root}').innerText); }}""",
                        "every section but Rate limits filled", 20_000)
                print(f"  {time.monotonic() - opened:.1f}s after the click: " + json.dumps(page.evaluate(SECTION_STATES)),
                      flush=True)
                self.s.shot(page, "status-dialog-loading", text_selector=root)
            finally:
                os.remove(USAGE_DELAY_FILE)
            wait_js(page, f"() => ({SECTION_STATES})().limits === 'filled' && /week/i.test(document.querySelector('{root}').innerText)",
                    "Rate limits, once its source answers", 40_000)
            print(f"  Rate limits filled {time.monotonic() - opened:.1f}s after the click", flush=True)
            open_fold(page, "scheduled")
            open_fold(page, "subagents")
            open_fold(page, "agents")
            wait_js(page, f"""() => {{ const t = document.querySelector('{root}').innerText;
              return /background\\s*5\\b/i.test(t) && /scheduled\\s*2\\b/i.test(t) && /Morning forecast chart/.test(t) && /by another chat of yours/.test(t)
                && /no sub-agents/i.test(t) && /no such region/.test(t); }}""",
                    "Background with the imports, Scheduled with both automations, every section open", 30_000)
            print("  background: " + json.dumps(page.locator("#openclaw-status-section-background").inner_text()[:600]),
                  flush=True)
            # Opening the last section scrolled the dialog down; back to Background.
            page.evaluate("() => document.getElementById('openclaw-status-section-background').scrollIntoView({block: 'start'})")
            page.wait_for_timeout(300)
            self.s.shot(page, "status-dialog-background", text_selector=root)
            page.evaluate("() => document.getElementById('openclaw-status-section-scheduled').scrollIntoView({block: 'start'})")
            page.wait_for_timeout(300)
            self.s.shot(page, "status-dialog-scheduled", selector="#openclaw-status-section-scheduled")
            page.keyboard.press("Escape")
        finally:
            for job in jobs:
                gateway_call("cron.remove", {"id": job})
        self.background_chat = chat

    def background_scrolled(self, page: Page) -> None:
        """#3 the same dialog, every section open, on a small phone: it is
        taller than the screen, so its sections scroll between its title bar
        and its footer."""
        page.goto(f"{BASE}/c/{self.background_chat}")
        page.wait_for_selector("#chat-input", timeout=60_000)
        page.locator('button[aria-label="OpenClaw status"]').click()
        root = STATUS_ROOT
        wait_js(page, f"() => Object.values(({SECTION_STATES})()).every(v => v === 'filled')", "every section filled", 60_000)
        open_fold(page, "subagents")
        open_fold(page, "agents")
        page.evaluate("() => { document.getElementById('openclaw-status-sections').scrollTop = 1e6; }")
        page.wait_for_timeout(300)
        layout = page.evaluate(DIALOG_LAYOUT)
        print("  dialog layout: " + json.dumps(layout), flush=True)
        if layout["scrollHeight"] <= layout["clientHeight"]:
            raise AssertionError(f"the dialog fits the screen, nothing scrolls: {layout}")
        if layout["head"][0] < 0 or layout["foot"][1] > layout["viewport"][1]:
            raise AssertionError(f"the title bar or the footer is off the screen: {layout}")
        self.s.shot(page, "status-dialog-scrolled", text_selector=root)
        page.keyboard.press("Escape")

    def background_agent(self, page: Page) -> None:
        """#4 a reply a background agent holds open says so in its status
        row (the sample Agent tool answers as Claude Code's does)."""
        new_chat(page)
        chat = send(page, "Look into the station vendors for me.")
        # A few words into the reply's text, the background agent still out.
        wait_js(page, f"""() => {{ const a = {LAST_ASSISTANT}; if (!a) return false; const t = a.innerText;
                  return t.includes('Waiting on 1 background agent') && t.includes('the same sensor'); }}""",
                "the waiting line", 90_000)
        set_title(self.token, chat, "Station vendors")
        print("  reply: " + json.dumps(page.evaluate(f"() => {LAST_ASSISTANT}.innerText")[:300]), flush=True)
        self.s.shot(page, "background-agent-waiting", clip_js=LAST_REPLY_CLIP, text_selector=".chat-assistant >> nth=-1")
        # The reply ends before the next scene starts.
        wait_js(page, last_text_has("when it is in"), "the reply's end", 90_000)

    def hebrew_status(self, page: Page) -> None:
        """ELI-512: in a Hebrew Open WebUI the reply's status row is Hebrew (texts.py), here the
        background agent line of the scene above."""
        new_chat(page)
        chat = send(page, "תבדוק לי את ספקי תחנות מזג האוויר.")
        wait_js(page, f"""() => {{ const a = {LAST_ASSISTANT}; if (!a) return false; const t = a.innerText;
                  return t.includes('מחכה לעוזר שעובד ברקע') && t.includes('אותו חיישן'); }}""",
                "the Hebrew waiting line", 90_000)
        set_title(self.token, chat, "ספקי תחנות")
        print("  reply: " + json.dumps(page.evaluate(f"() => {LAST_ASSISTANT}.innerText")[:300],
                                       ensure_ascii=False), flush=True)
        self.s.shot(page, "hebrew-status", clip_js=LAST_REPLY_CLIP, text_selector=".chat-assistant >> nth=-1")
        wait_js(page, last_text_has("כשהדוח יגיע"), "the reply's end", 90_000)

    def model_picker(self, page: Page) -> None:
        new_chat(page)
        # 0.14.0 also has a "Model controls" button in the composer: take the selector's own (id, or "Selected model")
        page.locator("button[id^=model-selector-][id$=-button], button[aria-label^='Selected model']").first.click()
        wait_js(page, "() => document.body.innerText.includes('Claude Sonnet 5.5')", "the open model list", 30_000)
        self.s.shot(page, "model-picker")
        page.keyboard.press("Escape")

    def claude_login_prompts(self, page: Page) -> None:
        """The optional claude-login extra's Open WebUI prompts, in the composer's / menu."""
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                            "gateway-plugins", "claude-login", "open-webui-prompts.json")
        with open(path, encoding="utf-8") as fh:
            prompts = json.load(fh)
        made = [api("POST", "/api/v1/prompts/create", p, token=self.token) for p in prompts]
        try:
            new_chat(page)
            box = page.locator("#chat-input")
            # The menu itself (a "Prompts" heading and its rows), not the Activity feed that also names the prompts.
            # A new chat's composer is rewritten once shortly after the page loads and takes an open menu with it
            # (as it takes a typed key, COMPOSER_TYPE_ATTEMPTS): type again until the menu stays.
            menu_open = ("() => [...document.querySelectorAll('div')].some((d) => d.innerText.startsWith('Prompts')"
                         " && d.innerText.includes('Claude login: status'))")
            for attempt in range(COMPOSER_TYPE_ATTEMPTS):
                box.click()
                page.keyboard.type("/claude", delay=40)
                try:
                    wait_js(page, menu_open, "the prompts in the / menu", 8_000)
                    break
                except TimeoutError:
                    if attempt == COMPOSER_TYPE_ATTEMPTS - 1:
                        raise
                    page.keyboard.press("Control+A")
                    page.keyboard.press("Backspace")
                    page.wait_for_timeout(1_000)
            # The menu and the composer under it, not the empty page around them.
            clip = """() => {
              const box = document.getElementById('message-input-container').getBoundingClientRect();
              const menu = [...document.querySelectorAll('div')].filter((d) => d.innerText.startsWith('Prompts')
                && d.innerText.includes('Claude login: status')).pop().getBoundingClientRect();
              return {x: 0, y: menu.top - 24, width: innerWidth, height: box.bottom + 24 - (menu.top - 24)};
            }"""
            self.s.shot(page, "claude-login-prompts", clip_js=clip)
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
        finally:
            for p in made:
                if p and p.get("id"):
                    api("DELETE", f"/api/v1/prompts/id/{p['id']}/delete", token=self.token)

    def slash_commands(self, page: Page) -> None:
        """SYNC_SLASH_COMMANDS: the Gateway's commands as prompts in the composer's / menu."""
        old = pipe_valves(self.token, SYNC_SLASH_COMMANDS=True)
        try:
            new_chat(page)  # a page load lists the models, which starts the sync
            poll(lambda: api("GET", "/api/v1/prompts/", token=self.token) or [],
                 lambda ps: any(p.get("command") == "help" for p in ps), "the synced /help prompt")
            new_chat(page)
            page.locator("#chat-input").click()
            page.keyboard.type("/s", delay=40)
            wait_js(page, """() => [...document.querySelectorAll('#suggestions-container button span:first-child')]
                     .some(s => s.innerText.trim() === 'session')""", "/session in the / menu", 30_000)
            clip = """() => {
              const box = document.getElementById('message-input-container').getBoundingClientRect();
              const menu = document.getElementById('suggestions-container').getBoundingClientRect();
              return {x: 0, y: menu.top - 24, width: innerWidth, height: box.bottom + 24 - (menu.top - 24)};
            }"""
            self.s.shot(page, "slash-commands", clip_js=clip)
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
        finally:
            pipe_valves(self.token, **old)

    def agent_turn(self, page: Page) -> None:
        new_chat(page)
        chat = send(page, "Can you keep an eye on the nightly build?")
        wait_js(page, f"() => {{ const a = {LAST_ASSISTANT}; return a && a.innerText.includes('only write when'); }}",
                "the first reply")
        set_title(self.token, chat, "Overnight build check")
        me = api("GET", "/api/v1/auths/", token=self.token)
        schedule_wake(f"agent:main:openwebui-{me['id']}-{chat}", "Nightly build check for the forecast app", 5, AUTOMATION_MODEL)
        # The tab stays open on the chat: the cron reply has to arrive in it
        # live, with no reload (agent turns, "open tabs update live").
        wait_js(page, f"() => {{ const a = {LAST_ASSISTANT}; return a && a.innerText.includes('nothing needs you today'); }}",
                "the cron reply arriving in the open tab")
        wait_reply_finished(page, "the cron reply finished")
        self.s.shot(page, "agent-turn")

    def inter_session_row(self, page: Page) -> None:
        """ELI-589: a message another of the owner's chats sent with sessions_send, as Open WebUI's
        message row above its reply, opened: the words it was sent and Open thread to that chat.
        Open WebUI has that row from 0.13.5: on an older image (the pinned one) the scene is skipped,
        so a default run passes; record it with the workflow's owui_image set to 0.13.5 or later."""
        version = str((api("GET", "/api/version") or {}).get("version") or "")
        if tuple(int(n) for n in re.findall(r"\d+", version)[:3]) < MESSAGE_ROWS_FROM:
            print(f"  skipped inter-session-row: Open WebUI {version or '?'} has no message rows "
                  f"(needs {'.'.join(map(str, MESSAGE_ROWS_FROM))})", flush=True)
            return
        me = api("GET", "/api/v1/auths/", token=self.token)
        old = pipe_valves(self.token, OWNER_USERS=me["email"])  # the link and the name are an owner's
        try:
            new_chat(page)
            source = send(page, "Can you draft the release notes for 2.4?")
            wait_js(page, f"() => {{ const a = {LAST_ASSISTANT}; return a && a.innerText.includes('first draft'); }}",
                    "the release chat's reply")
            set_title(self.token, source, "Release 2.4")
            new_chat(page)
            chat = send(page, "Can you watch the deploy queue for me today?")
            wait_js(page, f"() => {{ const a = {LAST_ASSISTANT}; return a && a.innerText.includes('watch the queue'); }}",
                    "the first reply")
            set_title(self.token, chat, "Deploy queue")
            gateway_call("agent", {
                "sessionKey": f"agent:main:openwebui-{me['id']}-{chat}",
                "message": "Release 2.4 is tagged. Please check the deploy queue and tell me when it has shipped.",
                "idempotencyKey": f"shot-row-{uuid.uuid4().hex[:8]}",
                "inputProvenance": {"kind": "inter_session", "sourceTool": "sessions_send",
                                    "sourceSessionKey": f"agent:main:openwebui-{me['id']}-{source}",
                                    "sourceChannel": "webchat"}})
            # Row and reply arrive in the open tab live, with no reload.
            wait_js(page, f"() => {{ const a = {LAST_ASSISTANT}; return a && a.innerText.includes('shipped to production'); }}",
                    "the reply to the forwarded message")
            wait_reply_finished(page, "the reply finished")
            row = page.locator("button:has-text('↪ Release 2.4') >> visible=true").first
            row.click()
            page.locator("text=Open thread >> visible=true").first.wait_for()
            self.s.shot(page, "inter-session-row")
        finally:
            pipe_valves(self.token, **old)

    def command_view(self, page: Page, name: str, ask: str, answer: str, copy: bool = True) -> None:
        """ELI-609: a reply's exec card opened as Open WebUI's command view: `$ command` and its
        output in one block that scrolls, the reply's text around it. Open WebUI draws it from
        0.13.4: on an older image (the pinned one) the scene is skipped, so a default run passes;
        record it with the workflow's owui_image set to 0.13.5 or later. The same scene on a
        branch without the Pipe's change is the Before: the card opens to its unbounded output.
        `copy=False` in a Hebrew Open WebUI, whose Copy button has a Hebrew name."""
        if owui_version() < AGENT_VIEWS_FROM:
            print(f"  skipped {name}: this Open WebUI has no agent views "
                  f"(needs {'.'.join(map(str, AGENT_VIEWS_FROM))})", flush=True)
            return
        new_chat(page)
        chat = send(page, ask)
        wait_js(page, last_text_has(answer), "the reply's answer")
        wait_reply_finished(page, "the reply finished", copy=copy)
        wait_api(self.token, chat, answer, tool_results=1)
        page.locator(".chat-assistant").last.locator("[role=button]").first.click()
        wait_js(page, last_text_has(COMMAND_VIEW_OUTPUT), "the opened card's output")
        park_mouse(page)
        self.s.shot(page, name, selector=".chat-assistant >> nth=-1")

    def media_turn(self, page: Page) -> None:
        """A cron reply with a MEDIA image followed by text. Replies the agent
        starts are finalized by the Pipe's turn writer, not the inline path."""
        new_chat(page)
        chat = send(page, "Can you send me the hourly forecast chart every morning?")
        wait_js(page, f"() => {{ const a = {LAST_ASSISTANT}; return a && a.innerText.includes('before you leave'); }}",
                "the first reply")
        set_title(self.token, chat, "Morning forecast chart")
        upload_media("hourly-forecast.png", forecast_chart_png())
        me = api("GET", "/api/v1/auths/", token=self.token)
        schedule_wake(f"agent:main:openwebui-{me['id']}-{chat}", "Morning chart for the forecast app", 5, AUTOMATION_MODEL)
        wait_api(self.token, chat, "bike out this morning")
        page.goto(f"{BASE}/c/{chat}")
        wait_js(page, f"""() => {{ const a = {LAST_ASSISTANT};
                 return a && a.innerText.includes('bike out this morning')
                   && [...a.querySelectorAll('img')].some(i => i.complete && i.naturalWidth > 0); }}""",
                "the cron reply with its chart loaded")
        wait_reply_finished(page, "the saved cron reply", copy=False)
        self.s.shot(page, "media-turn")
        # The saved markdown, as the message editor shows it: where the text
        # after the directive ended up is easier to see here than rendered.
        # The toolbar is a sibling of .chat-assistant, not inside it.
        page.locator('button[aria-label="Edit"]').last.click()
        wait_js(page, """() => [...document.querySelectorAll('textarea')].some(t => t.value.includes('bike out'))""",
                "the reply's markdown in the editor", 30_000)
        # The image links to its upload by Open WebUI's file id, which shows here on purpose.
        source = page.evaluate("() => [...document.querySelectorAll('textarea')].map(t => t.value).join('\\n')")
        self.s.shot(page, "media-turn-source", allow=tuple(re.findall(r"/api/v1/files/([0-9a-f-]+)/", source)))
        page.keyboard.press("Escape")

    def first_reply(self, page: Page) -> None:
        """The first hello after install, done: what the Quick start's last
        step should look like."""
        new_chat(page)
        chat = send(page, "Hello! Are you there?")
        wait_js(page, f"""() => {{ const a = {LAST_ASSISTANT};
                 return a && a.innerText.includes('What should we start with')
                   && document.querySelectorAll('button[aria-label="Copy"]').length > 0; }}""",
                "the finished first reply")
        wait_reply_finished(page, "the first reply over")
        set_title(self.token, chat, "Hello")
        # Down to the reply's toolbar: the empty chat under it says nothing.
        clip = """() => {
          const copy = [...document.querySelectorAll('button[aria-label="Copy"]')].pop();
          const bottom = copy.getBoundingClientRect().bottom + 24;
          return {x: 0, y: 0, width: innerWidth, height: Math.min(innerHeight, Math.ceil(bottom))};
        }"""
        self.s.shot(page, "first-reply", clip_js=clip)

    def failed_tool_live(self, page: Page) -> None:
        """A tool that failed, shown while the reply is still streaming: a
        `read` of a file that isn't there, then a long `exec` still running."""
        new_chat(page)
        chat = send(page, "Can you redeploy the forecast app to staging?")
        wait_js(page, f"() => {{ const s = ({CARDS_STATE})(); return s && s.done >= 1 && s.active >= 1; }}",
                "one finished card and one running")
        rows = page.evaluate(f"() => [...{LAST_ASSISTANT}.querySelectorAll('[role=button]')].map(b => b.innerText)")
        print(f"  card rows: {json.dumps(rows)}", flush=True)
        set_title(self.token, chat, "Deploy to staging")
        self.s.shot(page, "failed-tool-live")

    def streaming_and_reload(self, page: Page) -> None:
        """A long reply mid-stream, then the same reply after a page reload
        while it is still being written: the answer so far is still there."""
        new_chat(page)
        chat = send(page, "Draft the release notes for the hourly view.")
        set_title(self.token, chat, "Release notes draft")
        wait_js(page, last_text_has("Hourly forecast", "Tap an hour", lacks="Faster startup"),
                "the reply part-way through")
        self.s.shot(page, "streaming")
        page.reload()
        page.wait_for_selector("#chat-input", timeout=60_000)
        wait_js(page, last_text_has("Hourly forecast", "Faster startup", lacks="app store"),
                "the partial answer after the reload, still growing")
        self.s.shot(page, "reload-mid-reply")
        wait_js(page, last_text_has("app store"), "the finished reply")

    def usage_goal(self, page: Page) -> None:
        """The status rows under a reply: context, the rate-limit window, and
        the session's goal, which the agent set with its create_goal tool.

        From OpenClaw 2026.10.10 an active goal keeps the session going: after
        each clean turn the Gateway queues its own "Advance the active goal"
        turn, and each of those queues the next. The scene needs no second
        message: the reply that sets the goal already carries the goal row.
        The moment it is finished the scene clears the goal through the
        Gateway, so no turn of the loop runs under the shot or through the
        scenes after (a Stop click cannot do that: see `end_goal`)."""
        new_chat(page)
        chat = send(page, "Keep at it until the hourly view is on staging.")
        me = api("GET", "/api/v1/auths/", token=self.token)
        answer = reply_with(GOAL_ANSWER)
        key = f"agent:main:openwebui-{me['id']}-{chat}"
        try:
            wait_js(page, reply_done_js(answer), "the reply that sets the goal, finished")
        except BaseException:
            # The goal may exist already: without this it keeps the session going through the scenes after.
            try:
                end_goal(key)
            except Exception as e:
                print(f"  could not end the goal of {key}: {e}", flush=True)
            raise
        end_goal(key)
        set_title(self.token, chat, "Hourly view to staging")
        # Open the status history. From Open WebUI 0.13 a transparent "Toggle status history"
        # button lies over the status line and takes the click.
        mine = page.locator(".chat-assistant").filter(has_text=GOAL_ANSWER).last
        toggle = mine.locator('button[aria-label="Toggle status history"]')
        if toggle.count():
            toggle.first.click()
        else:
            mine.get_by_text(re.compile(r"\d+(\.\d+)?[km]/\d+(\.\d+)?[km]")).first.click()
        wait_js(page, f"() => {answer}.innerText.includes('\U0001F3AF')", "the goal row", 60_000)
        print("  status rows: " + json.dumps(page.evaluate(f"() => {answer}.innerText")[:400]), flush=True)
        clip = f"""() => {{
          // From the model's name over the first status row (the 🧠 line) to the end of the reply.
          const a = {answer};
          const w = document.createTreeWalker(a, NodeFilter.SHOW_TEXT);
          let row = null;
          while (w.nextNode()) {{ if (w.currentNode.textContent.includes('🧠')) {{ row = w.currentNode.parentElement; break; }} }}
          row.scrollIntoView({{block: 'center'}});
          const nav = document.querySelector('nav');
          const navBottom = nav ? nav.getBoundingClientRect().bottom : 0;
          const r = a.getBoundingClientRect();
          const top = Math.max(row.getBoundingClientRect().top - 36, navBottom);  // with the model's name
          return {{x: 0, y: top, width: innerWidth, height: Math.min(r.bottom + 8, innerHeight) - top}};
        }}"""
        self.s.shot(page, "usage-goal", clip_js=clip,
                    text_selector=f'.chat-assistant:has-text("{GOAL_ANSWER}") >> nth=-1')

    def compaction_note(self, page: Page) -> None:
        """A context compaction in the middle of a reply (the sample plugin
        reports one after the scene reads its build log): the read, the
        collapsed "Context compacted" block, then the answer."""
        new_chat(page)
        chat = send(page, "Go through this week's build logs and tell me how the builds went.")
        wait_js(page, last_text_has("Context compacted", "5m55s", "🧠"), "the finished reply after the compaction")
        wait_reply_finished(page, "the reply over")
        park_mouse(page)
        set_title(self.token, chat, "Build week review")
        self.s.shot(page, "compaction-note", selector=".chat-assistant >> nth=-1")

    def thinking_block(self, page: Page) -> None:
        """ELI-588: the model's thinking as Open WebUI's own collapsed "Thought for N seconds" block
        above the answer, opened on its text. Only an owner user gets it, so the scene lists the
        signed-in user in OWNER_USERS and puts the valve back."""
        me = api("GET", "/api/v1/auths/", token=self.token)
        before = pipe_valves(self.token, OWNER_USERS=me["email"])
        try:
            new_chat(page, SCREENSHOT_CLI_MODEL)
            chat = send(page, "Looking at the timetable, which route is faster to the island, the ferry or the bus?")
            wait_js(page, last_text_has("Thought for", "The ferry: 40 minutes"), "the reply with its thinking block")
            wait_reply_finished(page, "the reply over")
            page.get_by_text("Thought for").last.click()
            wait_js(page, last_text_has("The ferry is faster, and the bus is the fallback"), "the opened thinking")
            park_mouse(page)
            set_title(self.token, chat, "Getting to the island")
            self.s.shot(page, "thinking-block", selector=".chat-assistant >> nth=-1")
        finally:
            pipe_valves(self.token, **before)

    def compact(self, page: Page) -> None:
        """The Status dialog's context section with its Compact pill, on the
        hero chat (three tool calls of history). No "after" shot: right after
        a compact the Gateway's number counts the kept transcript only, so it
        reads far lower than what the next request really carries."""
        page.goto(f"{BASE}/c/{self.hero_chat}")
        page.locator('button[aria-label="OpenClaw status"]').click()
        sec = "#openclaw-status-section-context"
        wait_js(page, f"() => {{ const s = document.querySelector('{sec}'); return s && /\\d+(\\.\\d+)?[km]?\\s*\\/\\s*\\d+(\\.\\d+)?[km]\\b/i.test(s.innerText); }}",
                "the context numbers", 60_000)
        print("  context: " + json.dumps(page.locator(sec).inner_text()), flush=True)
        self.s.shot(page, "compact-before", selector=sec)
        page.keyboard.press("Escape")

    def subagent_result(self, page: Page) -> None:
        """A sub-agent finishes while its parent is idle: the parent's reply
        to the result lands in the chat as a normal reply."""
        new_chat(page)
        chat = send(page, "Can you find out when the forecast cache came in and how it works?")
        wait_js(page, last_text_has("in the background"), "the parent's first reply")
        set_title(self.token, chat, "Forecast cache history")
        wait_js(page, last_text_has("helper is back", "starts it cold"), "the parent's reply to the result")
        wait_reply_finished(page, "the parent's reply over")
        clip = """() => {
          const box = document.getElementById('message-input-container');
          const bottom = box ? box.getBoundingClientRect().top - 8 : innerHeight;
          return {x: 0, y: 0, width: innerWidth, height: Math.min(bottom, innerHeight)};
        }"""
        self.s.shot(page, "subagent-result", clip_js=clip)
        self.spawn_chat = chat

    def spawn_card(self, page: Page) -> None:
        """The parent's spawn card opened: named after the sub-agent, the
        head of its task as input, one line saying it started as output."""
        page.goto(f"{BASE}/c/{self.spawn_chat}")
        wait_js(page, f"() => {{ const a = {FIRST_ASSISTANT}; return a && a.querySelector('[role=button] .text-emerald-500'); }}",
                "the finished spawn card")
        wait_reply_finished(page, "the saved parent reply", copy=False)
        page.locator(".chat-assistant").first.locator("[role=button]").first.click()
        wait_js(page, f"() => {{ const a = {FIRST_ASSISTANT}; return a && /output/i.test(a.innerText) && a.innerText.includes('git log'); }}",
                "the opened card's input and output")
        self.s.shot(page, "spawn-card", clip_js=opened_card_clip(FIRST_ASSISTANT),
                    text_selector=".chat-assistant >> nth=0")

    def error_message(self, page: Page) -> None:
        """A failed send: AGENT_ID names an agent the Gateway lacks. The chat shows
        one plain sentence, the Gateway's own text collapsed under it."""
        old = pipe_valves(self.token, AGENT_ID="research")
        try:
            new_chat(page)
            chat = send(page, "Can you check the staging logs?")
            wait_js(page, last_text_has("couldn't be sent", "Technical details"), "the error reply")
            wait_reply_finished(page, "the error reply over", copy=False)
            set_title(self.token, chat, "Staging logs")
            self.s.shot(page, "error-message")
        finally:
            pipe_valves(self.token, **old)

    def limit_note(self, page: Page) -> None:
        """A reply cut by the model account's usage limit (ELI-556): one line saying until
        when, and that it goes on by itself then. The scene's model fails the request with
        Claude Code's limit text."""
        new_chat(page)
        chat = send(page, "Summarise this week's support tickets.")
        wait_js(page, last_text_has("continue on my own"), "the limit note")
        wait_reply_finished(page, "the limit note over", copy=False)
        set_title(self.token, chat, "Support tickets")
        self.s.shot(page, "limit-note")

    def chat_titles(self, page: Page) -> None:
        """Two messages in one chat; the Pipe's auto-title names it after the
        second, and the phone header shows the title."""
        old = pipe_valves(self.token, AUTO_TITLE=True)
        config_path = system_model_config_path(self.token)
        tasks = api("GET", config_path, token=self.token)
        api("POST", f"{config_path}/update", {**tasks, "ENABLE_FOLLOW_UP_GENERATION": True}, self.token)
        try:
            new_chat(page)
            chat = send(page, "Help me plan the hourly view release.")
            wait_js(page, last_text_has("What's left"), "the first reply")
            send(page, "What should go in the release notes?")
            wait_js(page, last_text_has("Lead with the hourly strip"), "the second reply")
            deadline = time.time() + 120
            while "Hourly view release plan" not in chat_title(self.token, chat):
                if time.time() > deadline:
                    raise TimeoutError(f"no auto title, still {chat_title(self.token, chat)!r}")
                time.sleep(2)
        finally:
            pipe_valves(self.token, **old)
            api("POST", f"{config_path}/update", tasks, self.token)
        page.goto(f"{BASE}/c/{chat}")
        wait_js(page, "() => document.body.innerText.includes('Hourly view release plan')", "the title on screen", 30_000)
        wait_reply_finished(page, "the saved reply", copy=False)
        self.s.shot(page, "chat-titles")

    def stop(self, page: Page) -> None:
        """Stop while a long tool is still running: the run ends and the
        running card is closed, not left spinning."""
        new_chat(page)
        chat = send(page, "Run all the checks for the forecast app.")
        wait_js(page, f"() => {{ const s = ({CARDS_STATE})(); return s && s.active >= 1; }}", "the running checks card")
        set_title(self.token, chat, "All checks")
        page.wait_for_timeout(3000)  # a few seconds into the run, as a person would
        page.locator('button[aria-label="Stop"]').click()
        wait_js(page, f"""() => {{ const a = {LAST_ASSISTANT}; const s = ({CARDS_STATE})();
                 const m = a && a.closest('[id^=message-]');
                 return s && s.active === 0 && m && m.querySelector('button[aria-label="Copy"]'); }}""",
                "the stopped reply", 60_000)
        rows = page.evaluate(f"() => [...{LAST_ASSISTANT}.querySelectorAll('[role=button]')].map(b => b.innerText)")
        print(f"  card rows after stop: {json.dumps(rows)}", flush=True)
        park_mouse(page)
        self.s.shot(page, "stop")

    def _send_while_busy(self, page: Page, title: str) -> str:
        new_chat(page)
        chat = send(page, "Rebuild the forecast cache.")
        wait_js(page, f"() => {{ const s = ({CARDS_STATE})(); return s && s.active >= 1; }}", "the running rebuild card")
        set_title(self.token, chat, title)
        # A phone composer sends with the button, not Enter.
        page.locator("#chat-input").click()
        page.keyboard.type("Which branch is this on?", delay=5)
        page.locator("#send-message-button").click()
        return chat

    def _rebuild_ends_with(self) -> str:
        """What the rebuild's own reply says once it is over: its closing line,
        or, when the Gateway steered the new message into the run, the line
        before its tool (the run goes on under the new message)."""
        return REBUILD_SAYS if self.steers else REBUILD_DONE

    def _both_answered(self, page: Page) -> None:
        """The rebuild ran to its end in its own reply (nothing aborted it,
        and it did not move to the next reply), then the new message got
        its own answer."""
        # Steered, the rebuild's reply ends at its tool: a closing line in it
        # means the Gateway ran the old queued way.
        no_closing = f"&& !a[0].innerText.includes({json.dumps(REBUILD_DONE)})" if self.steers else ""
        # Steered, the model gets the tool's result and the new message in one
        # request (2026.10.10) and answers both in the new message's reply.
        not_in_answer = "" if self.steers else \
            f"&& !a[a.length - 1].innerText.includes({json.dumps(REBUILD_DONE)})"
        wait_js(page, f"""() => {{ const a = [...document.querySelectorAll('.chat-assistant')];
                 return a.length >= 2 && a[0].innerText.includes({json.dumps(self._rebuild_ends_with())})
                   {no_closing}
                   && !a[0].querySelector('[role=button] .shimmer')
                   && a[a.length - 1].innerText.includes("It's on main")
                   {not_in_answer}; }}""",
                "the rebuild finished in its own reply, and the new message's own answer")
        wait_js(page, f"() => {{ const m = {LAST_ASSISTANT}.closest('[id^=message-]'); return m && m.querySelector('button[aria-label=\"Copy\"]'); }}",
                "the answer finished", 60_000)

    def _both_persisted(self, page: Page) -> None:
        """What the page shows is also what Open WebUI stored: the rebuild's
        reply and the new message's answer, each finished, in its own
        message (ELI-166: 0.12.3 changed the first turn's save and the
        response stream these replies are written through)."""
        chat_id = page.url.rstrip("/").rsplit("/c/", 1)[-1]
        deadline, last = time.time() + 60, None
        while time.time() < deadline:
            msgs = api("GET", f"/api/v1/chats/{chat_id}", token=self.token)["chat"]["history"]["messages"]
            replies = sorted((m for m in msgs.values() if m.get("role") == "assistant"),
                             key=lambda m: m.get("timestamp") or 0)
            last = [(m.get("done"), (m.get("content") or "")[-60:]) for m in replies]
            if (len(replies) >= TWO_REPLIES and all(m.get("done") is True for m in replies)
                    and self._rebuild_ends_with() in (replies[0].get("content") or "")
                    and (not self.steers or REBUILD_DONE not in (replies[0].get("content") or ""))
                    and (not self.steers or any(i.get("type") == TOOL_OUTPUT_ITEM
                                                for i in replies[0].get("output") or []))
                    and "It's on main" in (replies[-1].get("content") or "")
                    # Steered, the answer carries the rebuild's close too (`_both_answered`).
                    and (self.steers or REBUILD_DONE not in (replies[-1].get("content") or ""))):
                return
            time.sleep(1)
        raise RuntimeError(f"stored replies of {chat_id} do not match the page: {last}")

    def sent_mid_run(self, page: Page) -> None:
        """Show the optional saved queue."""
        old = pipe_valves(self.token, AUTO_SEND_WHILE_RUNNING=False)
        try:
            self._capture_sent_mid_run(page)
        finally:
            pipe_valves(self.token, **old)

    def _capture_sent_mid_run(self, page: Page) -> None:
        self._send_while_busy(page, "Cache rebuild")
        # The server owns the queued input. Until the Gateway confirms,
        # the original card continues and the queue is above the composer.
        page.locator('button[aria-label="Send now"]').first.wait_for(timeout=30_000)
        self.s.shot(page, "message-sent-mid-run")
        # The kept run's text shows once (ELI-158: the writer's takeover once
        # spliced in a second copy).
        said = page.evaluate(f"() => {FIRST_ASSISTANT}.innerText.split('{REBUILD_SAYS}').length - 1")
        if said != 1:
            raise RuntimeError(f"the rebuild's text shows {said} times in its reply")
        self._both_answered(page)
        self._both_persisted(page)

    QUEUED = ("Is staging on the same commit?", "How long did the last rebuild take?",
              "Post the summary in the forecast channel when done.")

    def _wait_saved(self, chat_id: str, done, what: str, seconds: int) -> None:
        """Poll the chat as Open WebUI stored it until `done((role, content) pairs)` holds."""
        deadline = time.time() + seconds
        while time.time() < deadline:
            msgs = api("GET", f"/api/v1/chats/{chat_id}", token=self.token)["chat"]["history"]["messages"]
            if done([(m.get("role"), m.get("content") or "") for m in msgs.values()]):
                return
            time.sleep(2)
        raise TimeoutError(f"waiting for {what}")

    def _queued_together(self, page: Page, name: str) -> None:
        """Three messages sent from other tabs while the rebuild runs: they
        wait behind it and go to the agent as one turn. The first two
        replies say their message went with the next; the last answers all
        three."""
        old = pipe_valves(self.token, AUTO_SEND_WHILE_RUNNING=False)
        try:
            self._capture_queued_together(page, name)
        finally:
            pipe_valves(self.token, **old)

    def _capture_queued_together(self, page: Page, name: str) -> None:
        new_chat(page)
        chat = send(page, "Rebuild the forecast cache.")
        wait_js(page, f"() => {{ const s = ({CARDS_STATE})(); return s && s.active >= 1; }}", "the running rebuild card")
        set_title(self.token, chat, "Cache rebuild, three questions")
        tabs = []
        try:
            for text in self.QUEUED:
                other = page.context.new_page()
                tabs.append(other)
                other.goto(page.url)
                other.wait_for_selector("#chat-input", timeout=60_000)
                other.locator("#chat-input").click()
                other.keyboard.type(text, delay=5)
                other.locator("#send-message-button").click()
                # This tab's own reply (the rebuild) is running, so (Open WebUI 0.13.4 and later, Chat.svelte
                # mergeChatMessages) it shows another tab's message only once that reply ends: wait on what is
                # stored instead, then load the page again below.
                self._wait_saved(chat, lambda saved: any(role == ROLE_USER and text in body for role, body in saved),
                                 f"{text!r} stored in the chat", 60)
            self._wait_saved(chat, lambda saved: any(role == ROLE_ASSISTANT and QUEUED_SUMMARY in body
                                                     for role, body in saved), "the answer to all three", 180)
        finally:
            for other in tabs:
                other.close()
        page.reload()
        page.wait_for_selector("#chat-input", timeout=60_000)
        wait_js(page, last_text_has("the summary is in the forecast channel"), "the answer after a reload", 60_000)
        wait_js(page, f"() => {{ const m = {LAST_ASSISTANT}.closest('[id^=message-]'); "
                      "return m && m.querySelector('button[aria-label=\"Copy\"]'); }",
                "the answer finished", 60_000)
        for text in self.QUEUED:
            wait_js(page, f"() => [...document.querySelectorAll('.user-message')].some(m => m.innerText.includes({json.dumps(text)}))",
                    "the queued input after reload", 60_000)
        # To the bottom, where Open WebUI hides its scroll-down arrow.
        page.evaluate("() => { const c = document.getElementById('messages-container'); "
                      "if (c) c.scrollTop = c.scrollHeight; }")
        wait_js(page, "() => { const c = document.getElementById('messages-container'); "
                      "return !c || c.scrollHeight - c.scrollTop - c.clientHeight < 4; }", "the chat at its bottom", 10_000)
        park_mouse(page)
        self.s.shot(page, name)

    def queued_together(self, page: Page) -> None:
        self._queued_together(page, "queued-together")

    def queued_together_desktop(self, page: Page) -> None:
        """The same, at desktop width, for a pull request's Before/After
        (not shown in the docs)."""
        self._queued_together(page, "queued-together-desktop")

    def send_now(self, page: Page) -> None:
        """Record the native arrow for an item waiting in WebUI's queue."""
        old = pipe_valves(self.token, AUTO_SEND_WHILE_RUNNING=False)
        try:
            self._send_while_busy(page, "Cache rebuild, send now")
            page.locator('button[aria-label="Send now"]').first.click(timeout=30_000)
            wait_js(page, f"() => {FIRST_ASSISTANT}.innerText.includes('Stopped')",
                    "the native cancel marked the original reply stopped", 30_000)
            self.s.shot(page, "send-now")
        finally:
            pipe_valves(self.token, **old)

    def map_phone(self, page: Page) -> None:
        """The in-chat map on a phone (the screenshot plugin's `map`, a two-day walk in Lisbon that
        the real map plugin made): the reply with the map on its tiles, MapLibre's hint after a
        one-finger drag, and the end of the stop list with a Copy that worked and the stop not placed."""
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
        new_chat(page)
        self.map_chat = send(page, MAP_ASK)
        wait_js(page, last_text_has(MAP_DONE), "the reply after the map call")
        wait_reply_finished(page, "the map reply over")
        wait_api(self.token, self.map_chat, MAP_DONE, tool_results=1)
        set_title(self.token, self.map_chat, "Lisbon in two days")
        frame = wait_map(page)

        self.s.shot(page, "map-reply", clip=ask_to_map_clip(page, frame))

        # One finger on the map scrolls the chat, not the map: MapLibre says to use two.
        map_box = frame.locator("#map").bounding_box()
        x, y = map_box["x"] + map_box["width"] / 2, map_box["y"] + map_box["height"] / 2
        cdp = page.context.new_cdp_session(page)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        for k in range(1, MAP_DRAG_STEPS + 1):
            cdp.send("Input.dispatchTouchEvent",
                     {"type": "touchMove", "touchPoints": [{"x": x + k * MAP_DRAG_STEP_PX, "y": y}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        # MapLibre shows the hint for a moment, then fades it out over a second or two.
        page.wait_for_timeout(MAP_HINT_IN_MS)
        hint = frame.locator(".maplibregl-cooperative-gesture-screen")
        opacity = hint.evaluate("e => Number(getComputedStyle(e).opacity)")
        assert opacity == 1, f"no two-finger hint after a one-finger drag (opacity {opacity})"
        top, bottom = frame.locator("h1").bounding_box(), frame.locator("#map").bounding_box()
        self.s.shot(page, "map-two-fingers", animations="allow", clip={
            "x": 0, "y": top["y"] - MAP_CLIP_MARGIN_PX, "width": PHONE["viewport"]["width"],
            "height": bottom["y"] + bottom["height"] - top["y"] + 2 * MAP_CLIP_MARGIN_PX})

        # The last stops, the stop the geocoder could not place, and under the map's page the agent's
        # words (Open WebUI shows a message's embeds before its text); the Copy of the last stop tapped.
        words = f"""() => {{
          const p = [...{LAST_ASSISTANT}.querySelectorAll('p')].find(e => e.textContent.includes({json.dumps(MAP_DONE)}));
          return p ? p.getBoundingClientRect().bottom : null;
        }}"""
        assert page.evaluate(words) is not None, "the agent's words are not under the map"
        # To the chat's end: anywhere above it Open WebUI floats a scroll-down button over the words.
        scroll_chat(page, None)
        stops = frame.locator("li.stop")
        last = stops.nth(stops.count() - 1)
        first = stops.nth(stops.count() - MAP_STOPS_SHOWN).bounding_box()
        top, bottom = first["y"] - MAP_CLIP_MARGIN_PX, page.evaluate(words) + MAP_CLIP_MARGIN_PX
        nav = page.evaluate("() => { const n = document.querySelector('nav'); return n ? n.getBoundingClientRect().bottom : 0; }")
        assert top >= nav, f"the last stops and the agent's words do not fit between the top bar and the composer ({top:.0f} < {nav:.0f})"
        last.locator("button.copy").tap()
        last.locator("button.copy", has_text="Copied").wait_for(timeout=5_000)
        coords = last.locator("button.copy").get_attribute("data-coords")
        self.s.shot(page, "map-stops", clip={"x": 0, "y": top, "width": PHONE["viewport"]["width"], "height": bottom - top})
        pasted = page.evaluate("() => navigator.clipboard.readText()")
        print(f"  clipboard after Copy: {pasted!r}", flush=True)
        assert pasted == coords, f"Copy put {pasted!r} on the clipboard, not {coords!r}"

    def map_drawing(self, page: Page) -> None:
        """The saved map chat reopened in a phone browser that cannot reach the map tiles: the
        drawing of the stops and the routes stays in place of the map."""
        page.context.route(f"https://{MAP_TILES_HOST}/**", lambda route: route.abort())
        page.goto(f"{BASE}/c/{self.map_chat}")
        page.wait_for_selector("#chat-input", timeout=60_000)
        frame = page.frame_locator(MAP_FRAME).last
        frame.locator("li.stop").first.wait_for(timeout=60_000)
        # MapLibre starts (its script is in) and, with no tiles, gives up after MAP_LOAD_TIMEOUT_MS
        # (mapembed.py) and removes itself: the drawing stays. Without the start, there would be no
        # give-up to see.
        frame.locator("#mapview").wait_for(state="attached", timeout=MAP_WAIT_MS)
        frame.locator("#mapview").wait_for(state="detached", timeout=MAP_WAIT_MS)
        assert frame.locator("#fallback").is_visible()
        assert frame.locator("#fallback circle").count() == MAP_STOPS
        wait_map_frame_sized(page, frame)
        map_box = scroll_map_above_composer(page, frame)
        top = frame.locator("h1").bounding_box()
        self.s.shot(page, "map-drawing", clip={
            "x": 0, "y": top["y"] - MAP_CLIP_MARGIN_PX, "width": PHONE["viewport"]["width"],
            "height": map_box["y"] + map_box["height"] - top["y"] + 2 * MAP_CLIP_MARGIN_PX})

    def image_input(self, page: Page) -> None:
        """An image attached in the composer reaches the agent."""
        path = os.path.join(self.s.out, "debug", "hourly-forecast.png")
        with open(path, "wb") as fh:
            fh.write(forecast_chart_png())
        new_chat(page)
        page.locator('input[type="file"][multiple]').set_input_files(path)
        page.locator('#message-input-container button[aria-label="Show image preview"] img').wait_for(timeout=30_000)
        page.locator("#chat-input").click()
        page.keyboard.type("What does this chart say about the afternoon?", delay=5)
        wait_js(page, "() => { const b = document.querySelector('#send-message-button'); return b && !b.disabled; }",
                "the upload to finish", 60_000)
        page.locator("#send-message-button").click()
        wait_js(page, "() => /^\\/c\\/[0-9a-f-]+/.test(location.pathname)", "the new chat's URL", 60_000)
        chat = page.evaluate("() => location.pathname").split("/c/", 1)[1].strip("/")
        wait_js(page, last_text_has("wet commute home"), "the reply about the chart")
        wait_reply_finished(page, "the reply about the chart over")
        set_title(self.token, chat, "Afternoon forecast")
        self.s.shot(page, "image-input")

    def channel_thread(self, page: Page) -> None:
        """A channel: a mention answered in its thread, then a message in that
        thread with no mention, from another user, answered too."""
        old = pipe_valves(self.token, CHANNEL_THREAD_DEBOUNCE_S=0)
        try:
            email, password = "dana@example.org", "e2e-dana-" + BASE[-4:]
            try:
                api("POST", "/api/v1/auths/add", {"name": "Dana", "email": email, "password": password,
                                                  "role": "user"}, self.token)
            except RuntimeError:
                pass  # there from an earlier run
            dana = sign_in(email, password)
            grants = [{"principal_type": "user", "principal_id": "*", "permission": p} for p in ("read", "write")]
            cid = api("POST", "/api/v1/channels/create", {"name": "weekend-trip", "access_grants": grants},
                      self.token)["id"]

            def post(token, text, parent=None):
                body = {"content": text, **({"parent_id": parent} if parent else {})}
                return api("POST", f"/api/v1/channels/{cid}/messages/post", body, token)["id"]

            def answers():
                msgs = api("GET", f"/api/v1/channels/{cid}/messages/{root}/thread?limit=50", token=self.token) or []
                return [m for m in msgs if (m.get("meta") or {}).get("model_id") and (m.get("meta") or {}).get("done")
                        and m.get("content")]

            post(dana, "Saturday or Sunday for the boat trip? I'm free both days after 10.")
            root = post(self.token, f"<@M:{MODEL}|OpenClaw> which of the two works for everyone, given Noa's train?")
            poll(answers, lambda a: len(a) >= 1, "the answer in the thread", TURN_TIMEOUT_MS / 1000)
            post(dana, "Perfect, Saturday it is. And what should we bring?", root)
            poll(answers, lambda a: len(a) >= TWO_REPLIES, "the answer to the follow-up", TURN_TIMEOUT_MS / 1000)
            page.goto(f"{BASE}/channels/{cid}")
            page.wait_for_selector("#chat-input", timeout=60_000)
            dismiss_popups(page)
            page.locator("button", has_text="Replies").first.click()
            wait_js(page, f"() => [...document.querySelectorAll('[id^=message-{root}-]')]"
                          ".some(el => el.innerText.includes('the kiosk on the pier'))", "the thread")
            park_mouse(page)
            self.s.shot(page, "channel-thread", allow=("@OpenClaw",))
        finally:
            pipe_valves(self.token, **old)

    def thinking_level(self, page: Page, name: str = "thinking-level") -> None:
        """The thinking level: the Status dialog's Thinking level section, the user's own default with its
        choices (ELI-442), the levels the Gateway offers for the chat's model (ELI-652). A <select>'s native
        popup is not in a headless screenshot, so the same element is drawn as a list (size = its option
        count). `thinking-level` is the phone shot the docs show; `thinking-level-desktop` the same at 1280
        px, for review only."""
        page.goto(f"{BASE}/c/{self.hero_chat}")
        page.wait_for_selector("#chat-input")
        page.locator('button[aria-label="OpenClaw status"]').last.click()
        wait_js(page, f"() => !!document.querySelector('{STATUS_ROOT} #openclaw-thinking-default')",
                "the Thinking level section", 60_000)
        sel = page.locator(f"{STATUS_ROOT} #openclaw-thinking-default")
        print("  levels: " + json.dumps(sel.evaluate("s => [...s.options].map(o => o.value)")), flush=True)
        sel.evaluate("s => { s.size = s.options.length; }")
        self.s.shot(page, name, selector="#openclaw-status-section-thinking")
        page.keyboard.press("Escape")

    def admin_valves(self, page: Page) -> None:
        """The Pipe's valves in the admin panel, from Owner Users down."""
        page.goto(f"{BASE}/admin/functions")
        # The function's row: up to 0.12.3 a div[role=button]; from 0.12.4 a div.group (role=presentation)
        # with the function's link and its Valves button.
        row = page.locator('div[role="button"], div[role="presentation"]').filter(
            has=page.locator('button[aria-label="Valves"]')).filter(has_text="OpenClaw Gateway").first
        row.locator('button[aria-label="Valves"]').click()
        dialog = page.locator('div[role="dialog"][aria-modal="true"]').last
        owner = dialog.get_by_text("Owner Users", exact=True).first
        owner.wait_for(timeout=30_000)
        # Owner Users at the top: the connection valves above it hold the
        # Gateway token and the device key.
        owner.evaluate("el => { el.scrollIntoView({block: 'start'}); el.closest('[role=dialog]').scrollBy(0, -16); }")
        page.wait_for_timeout(300)
        self.s.shot(page, "valves", text_selector='div[role="dialog"][aria-modal="true"] >> nth=-1')
        page.keyboard.press("Escape")

    def toolbar(self, page: Page) -> None:
        """#10: the Status button on the message toolbar, desktop width."""
        page.goto(f"{BASE}/c/{self.hero_chat}")
        last = page.locator(".chat-assistant").last
        last.wait_for(timeout=60_000)
        wait_reply_finished(page, "the saved reply", copy=False)
        last.hover()
        page.locator('button[aria-label="OpenClaw Status"]').last.wait_for(timeout=30_000)
        # The toolbar fades and slides in on hover: measure once the Status
        # button is laid out at its full size and nothing in its row moves.
        wait_js(page, """() => { const b = [...document.querySelectorAll('button[aria-label="OpenClaw Status"]')].pop();
                 if (!b || b.getBoundingClientRect().width < 16) return false;
                 // An action with an icon_url shows an image; wait for it if there is one.
                 if ([...b.querySelectorAll('img')].some(i => !i.complete || !i.naturalWidth)) return false;
                 let row = b.parentElement;
                 while (row && !row.querySelector('button[aria-label="Copy"]')) row = row.parentElement;
                 return !(row || b).getAnimations({subtree: true}).some(a => a.playState === 'running'); }""",
                "the Status button laid out", 30_000)
        # A 300 px strip of the message toolbar that ends at the Status button.
        clip = """() => {
          const b = [...document.querySelectorAll('button[aria-label="OpenClaw Status"]')].pop();
          let row = b.parentElement;
          while (row && !row.querySelector('button[aria-label="Copy"]')) row = row.parentElement;
          const r = (row || b).getBoundingClientRect(), q = b.getBoundingClientRect();
          const right = Math.min(innerWidth, q.right + 4);  // the reply's timestamp follows
          return {x: Math.max(0, right - 300), y: Math.max(0, r.top - 8), width: 300, height: r.height + 16};
        }"""
        print("  status button: " + json.dumps(page.evaluate("""() => {
          const b = [...document.querySelectorAll('button[aria-label="OpenClaw Status"]')].pop();
          const r = b.getBoundingClientRect(); return {left: r.left, right: r.right, width: r.width, vw: innerWidth}; }""")), flush=True)
        self.s.shot(page, "toolbar-button", clip_js=clip, text_selector=".chat-assistant >> nth=-1")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default="docs/img")
    ap.add_argument("--only", help="comma-separated scene (run) names")
    a = ap.parse_args(argv)
    only = set(a.only.split(",")) if a.only else None
    shooter = Shooter(a.out, only)
    token = signin()
    quiet_background_tasks(token)
    scenes = Scenes(token, shooter)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = signed_in_page(browser, token, PHONE)
            # The default workflow pin predates native Threads. Opt in on 0.14.3.
            if only and NATIVE_THREADS_SCENE in only:
                shooter.run(NATIVE_THREADS_SCENE, scenes.native_threads, page)
            shooter.run("hero-tool-cards", scenes.hero, page,
                        needed_by=("tool-card-expanded", "composer-status", "thinking-level",
                                   "thinking-level-desktop", "compact-before", "toolbar-button"))
            if scenes.hero_chat:
                shooter.run("tool-card-expanded", scenes.expanded, page)
                shooter.run("composer-status", scenes.composer_status, page)
            shooter.run("question-card", scenes.question, page)
            if scenes.steers:
                shooter.run("secret-request", scenes.secret_request, page)
            shooter.run("plugin-approval", scenes.plugin_approval, page)
            shooter.run("status-dialog", scenes.status_and_drawer, page)
            shooter.run("subagents-long", scenes.subagents_long, page, needed_by=("drawer-long-parent",))
            if scenes.long_chat:
                shooter.run("drawer-long-parent", scenes.drawer_long_parent, page)
            shooter.run("status-background", scenes.background, page, needed_by=("status-dialog-scrolled",))
            if scenes.background_chat:
                small = signed_in_page(browser, token, SMALL_PHONE)
                shooter.run("status-dialog-scrolled", scenes.background_scrolled, small)
                small.context.close()
            shooter.run("background-agent-waiting", scenes.background_agent, page)
            hpage = signed_in_page(browser, token, PHONE, ui_locale="he-IL")
            shooter.run("hebrew-status", scenes.hebrew_status, hpage)
            shooter.run("command-view-hebrew", scenes.command_view, hpage, "command-view-hebrew",
                        "אילו קבצים השתנו בכל קומיט?", "שבעה קומיטים", False)
            hpage.context.close()
            shooter.run("command-view", scenes.command_view, page, "command-view",
                        "Which files changed in each commit?", "Seven commits")
            cvpage = signed_in_page(browser, token, DESKTOP)
            shooter.run("command-view-desktop", scenes.command_view, cvpage, "command-view-desktop",
                        "Which files changed in each commit?", "Seven commits")
            cvpage.context.close()
            shooter.run("model-picker", scenes.model_picker, page)
            shooter.run("claude-login-prompts", scenes.claude_login_prompts, page)
            shooter.run("slash-commands", scenes.slash_commands, page)
            shooter.run("agent-turn", scenes.agent_turn, page)
            shooter.run("inter-session-row", scenes.inter_session_row, page)
            shooter.run("media-turn", scenes.media_turn, page)
            shooter.run("failed-tool-live", scenes.failed_tool_live, page)
            shooter.run("first-reply", scenes.first_reply, page)
            shooter.run("streaming", scenes.streaming_and_reload, page)
            shooter.run("usage-goal", scenes.usage_goal, page)
            shooter.run("compaction-note", scenes.compaction_note, page)
            shooter.run("thinking-block", scenes.thinking_block, page)
            shooter.run("subagent-result", scenes.subagent_result, page, needed_by=("spawn-card",))
            if scenes.spawn_chat:
                shooter.run("spawn-card", scenes.spawn_card, page)
            shooter.run("error-message", scenes.error_message, page)
            shooter.run("chat-titles", scenes.chat_titles, page)
            shooter.run("stop", scenes.stop, page)
            shooter.run("message-sent-mid-run", scenes.sent_mid_run, page)
            shooter.run("queued-together", scenes.queued_together, page)
            shooter.run("send-now", scenes.send_now, page)
            shooter.run("image-input", scenes.image_input, page)
            map_browser = pw.chromium.launch(args=MAP_BROWSER_ARGS)
            try:
                mpage = signed_in_page(map_browser, token, PHONE)
                shooter.run("map", scenes.map_phone, mpage, needed_by=("map-drawing",))
                if scenes.map_chat:
                    shooter.run("map-drawing", scenes.map_drawing, signed_in_page(map_browser, token, PHONE))
            finally:
                map_browser.close()
            shooter.run("valves", scenes.admin_valves, page)
            if scenes.hero_chat:
                shooter.run("thinking-level", scenes.thinking_level, page)
                shooter.run("compact-before", scenes.compact, page)
            if scenes.hero_chat:
                dpage = signed_in_page(browser, token, DESKTOP)
                shooter.run("toolbar-button", scenes.toolbar, dpage)
                shooter.run("thinking-level-desktop", scenes.thinking_level, signed_in_page(browser, token, DESKTOP),
                            "thinking-level-desktop")
            cpage = signed_in_page(browser, token, DESKTOP)
            shooter.run("channel-thread", scenes.channel_thread, cpage)
            qpage = signed_in_page(browser, token, DESKTOP)
            shooter.run("queued-together-desktop", scenes.queued_together_desktop, qpage)
            # Last: the failed request can put the model's route in a cooldown.
            shooter.run("limit-note", scenes.limit_note, page)
        finally:
            browser.close()
    shooter.fail_unrun_selection()
    print(f"\n{len(shooter.written)} images written")
    for f in shooter.failures:
        print(f"FAILED {f}")
    return 1 if shooter.failures else 0


if __name__ == "__main__":
    sys.exit(main())
