# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built openclaw_pipe.py directly.
# Source of truth: src/openclaw_pipe_pkg/<module>.py + build.py
# ------------------------------------------------------------------


async def _emit_status(__event_emitter__, description, *, done=False):
    """Send an OWUI status event when the current pipe call supports events."""
    if not __event_emitter__:
        return
    await __event_emitter__(
        {"type": "status", "data": {"description": description, "done": done}}
    )


# Claude Code's sub-agent tool; a background one keeps the run open until its
# report is in (ELI-163).
_AGENT_TOOL_NAME = "Agent"
_AGENT_LAUNCHED_PREFIX = "Async agent launched"


def _is_agent_tool(name) -> bool:
    """Claude Code's `Agent`, in any case: the Gateway lowercases some tool names."""
    return (name or "").strip().lower() == _AGENT_TOOL_NAME.lower()


def _is_background_agent_launch(name, result_text, is_error=False) -> bool:
    return (not is_error and _is_agent_tool(name)
            and (result_text or "").strip().startswith(_AGENT_LAUNCHED_PREFIX))


def _background_agents_line(n: int, lang: str = UI_LANG_DEFAULT) -> str:
    """The status row of a reply a background agent holds open."""
    return ui_text("background_agents_one", lang) if n == 1 else ui_text("background_agents", lang, n=n)


# Live view ids go into the URL as they are.
_LIVE_VIEW_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


# Words before the real command: keywords, wrappers. `FOO=1 cmd` is skipped too.
_SHELL_LEAD_WORDS = frozenset({"do", "then", "else", "elif", "if", "while", "until", "!", "{", "(",
                               "time", "env", "nohup", "setsid", "sudo", "exec"})
_SHELL_WRAPPER_WITH_ARG = frozenset({"timeout"})   # `timeout 60 cmd`: one more word to skip
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z0-9_.-]+))")


def _command_position(segment: str) -> str:
    """`segment` from its command on: leading keywords, wrappers, their options
    and `VAR=value` assignments skipped. "" when nothing is left."""
    words = segment.split()
    i = 0
    while i < len(words):
        w = words[i]
        if w in _SHELL_LEAD_WORDS or _ENV_ASSIGNMENT.match(w):
            i += 1
        elif w in _SHELL_WRAPPER_WITH_ARG:
            i += 2
        elif i and words[i - 1] in _SHELL_LEAD_WORDS and w.startswith("-"):
            i += 1   # an option of a wrapper: `sudo -E`, `env -i`
        else:
            break
    return " ".join(words[i:])


def _command_segments(command: str) -> list[str]:
    """The commands a shell line runs, each from its command word on. Quoted
    text and heredoc bodies are dropped, so a browser word in a string is no command."""
    segments: list[str] = []
    cur: list[str] = []
    pending: list[tuple[str, bool]] = []   # heredocs whose bodies start after this line
    quote = ""
    i, n = 0, len(command)

    def cut():
        segment = _command_position("".join(cur))
        cur.clear()
        if segment:
            segments.append(segment)

    while i < n:
        ch = command[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 2
                continue
            if ch == quote:
                cur.append(quote * 2)
                quote = ""
            i += 1
            continue
        if ch == "\\":
            i += 2
            continue
        if ch in "'\"":
            quote = ch
            i += 1
            continue
        if ch == "<" and command.startswith("<<", i) and not command.startswith("<<<", i):
            m = _HEREDOC.match(command, i)
            if m:
                pending.append((m.group(2) or m.group(3) or m.group(4), m.group(1) == "-"))
                i = m.end()
                continue
        if ch == "\n":
            cut()
            i += 1
            while pending:
                delim, strip = pending.pop(0)
                while i < n:
                    end = command.find("\n", i)
                    line = command[i:n if end < 0 else end]
                    i = n if end < 0 else end + 1
                    if (line.lstrip("\t") if strip else line) == delim:
                        break
            continue
        if ch in ";|`" or command.startswith("$(", i) or ch in "()":
            cut()
            i += 2 if command.startswith(("||", "$("), i) else 1
            continue
        if ch == "&":
            redirect = (cur and cur[-1][-1:] in "<>") or command.startswith("&>", i)
            if not redirect:
                cut()
                i += 2 if command.startswith("&&", i) else 1
                continue
        cur.append(ch)
        i += 1
    cut()
    return segments


def _tool_command(args_str) -> str:
    """The `command` argument of a JSON tool call, else ""."""
    try:
        args = json.loads(args_str or "")
    except (TypeError, ValueError):
        return ""
    command = args.get("command") if isinstance(args, dict) else None
    return command if isinstance(command, str) else ""


# The fast browser path (projects/fastbrowse: `cc_fastbrowse.sh`, a `claude -p` that drives a tab of the managed
# browser) is a browser use whatever LIVE_VIEW_TOOLS says: a command running it, as the script or as `fastbrowse`.
_FASTBROWSE_COMMAND = re.compile(r"(?:^|[\s/])(?:cc_)?fastbrowse(?:\.sh)?(?=\s|$)", re.I)


def _live_view_url(valves, *, chat_id, message_id, user_id, email, tool_name, args_str):
    """The live view embed URL for a call that really drives a browser, or None.
    Only the tool name and the commands are matched, and only an http(s) URL is
    returned: Open WebUI renders any other embed string as HTML."""
    template = (getattr(valves, "LIVE_VIEW_URL", "") or "").strip()
    if not template or not re.match(r"^https?://", template, re.I):
        return None
    if not all(isinstance(v, str) and _LIVE_VIEW_ID.match(v) for v in (chat_id, message_id)):
        return None
    users = _parse_owner_users(getattr(valves, "LIVE_VIEW_USERS", "") or "")
    if users and not _is_owner_user(users, user_id, email):
        return None
    try:
        tools = re.compile(getattr(valves, "LIVE_VIEW_TOOLS", "") or r"(?!)", re.I)
    except re.error:
        return None
    command = _tool_command(args_str)
    segments = _command_segments(command) if command else []
    if not any(tools.search(c) for c in [tool_name or "", *segments]) \
            and not any(_FASTBROWSE_COMMAND.search(c) for c in segments):
        return None
    return template.replace("{chat_id}", chat_id).replace("{message_id}", message_id)


def _fmt_tokens(n) -> str:
    """Compact token count: 115212 -> '115k', 1000000 -> '1.0m'."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "?"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}m"
    if n >= 1_000:
        return f"{n // 1_000}k"
    return str(n)


def _format_goal_line(goal: dict) -> str:
    """Mirror the TUI footer's goal phrasing (see docs/tools/goal.md)."""
    status = goal.get("status")
    tokens_used = goal.get("tokensUsed")
    budget = goal.get("tokenBudget")
    used_fmt = _fmt_tokens(tokens_used) if tokens_used is not None else "?"
    if status == "active":
        if budget:
            return f"🎯 Pursuing goal ({used_fmt}/{_fmt_tokens(budget)})"
        objective = (goal.get("objective") or "").strip()
        if len(objective) > 40:
            objective = objective[:39] + "…"
        return f"🎯 Pursuing goal: {objective}" if objective else "🎯 Pursuing goal"
    if status == "paused":
        return "🎯 Goal paused (/goal resume)"
    if status == "blocked":
        return "🎯 Goal blocked (/goal resume)"
    if status == "usage_limited":
        return "🎯 Goal hit usage limits (/goal resume)"
    if status == "budget_limited":
        return f"🎯 Goal unmet ({used_fmt}/{_fmt_tokens(budget)})"
    if status == "complete":
        return f"🎯 Goal achieved ({used_fmt})"
    return ""


def _window_bit(w: dict) -> str | None:
    used = w.get("usedPercent")
    if used is None:
        return None
    return f"{w.get('label')} {round(100 - used)}% left"


def _relative_time(reset_at_ms) -> str | None:
    """Compact relative countdown: '22m', '4h07m', '3d07h'. None if unknown/past."""
    if not reset_at_ms:
        return None
    delta_s = int((reset_at_ms - time.time() * 1000) / 1000)
    if delta_s <= 0:
        return None
    days, rem = divmod(delta_s, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d{hours:02d}h"
    if hours:
        return f"{hours}h{minutes:02d}m"
    return f"{minutes}m"


def _window_reset_line(w: dict) -> str | None:
    """Detail line for one rate-limit window with a known reset time, e.g.
    '⏱ 5h 18% left (resets in 22m)'."""
    bit = _window_bit(w)
    rel = _relative_time(w.get("resetAt"))
    if not bit or not rel:
        return None
    return f"⏱ {bit} (resets in {rel})"


async def _build_usage_status_lines(conn, session_key, timeout: float = 5,
                                    run_usage: dict | None = None, with_context: bool = True) -> list[str]:
    """Best-effort final status lines: context fill with the primary window,
    a reset line per window, and the goal. One fact per line, since OWUI clamps
    each status row to one line; the thin line goes last since OWUI shows only
    the last one. Errors are swallowed so the reply is never affected.

    `run_usage`: the run's own usage gives the context fill, since OpenClaw
    2026.10 writes a first reply's totals to the row only after the run (ELI-177).
    `with_context` False: no context fill, for a reply the run goes on past (a message steered into
    it): the row's totals, which 2026.11.10 keeps current mid-run, are the run's end to show (ELI-537).

    The context and rate-limit lines are for owner users only (`_sender_is_owner`,
    the check that picks the restricted connection): to anyone else they are
    jargon about the owner's account (ELI-512). Their goal line stays.
    """
    if not await _sender_is_owner(conn, session_key):
        try:
            desc = await conn.send_request("sessions.describe", dict(key=session_key), timeout=timeout)
            goal = ((desc or {}).get("session") or {}).get("goal")
            goal_line = _format_goal_line(goal) if goal else None
        except Exception:
            goal_line = None
        return [goal_line] if goal_line else []
    describe_task = asyncio.ensure_future(
        conn.send_request("sessions.describe", dict(key=session_key), timeout=timeout)
    )
    usage_task = asyncio.ensure_future(conn.send_request("usage.status", {}, timeout=timeout))

    context_bit = None
    goal_line = None
    provider = None
    try:
        desc = await describe_task
        session_row = (desc or {}).get("session") or {}
        provider = session_row.get("modelProvider")
        context_tokens = session_row.get("contextTokens")
        total_tokens = _usage_prompt_tokens(run_usage) or session_row.get("totalTokens")
        if with_context and context_tokens and total_tokens is not None:
            pct = round(total_tokens / context_tokens * 100, 1)
            context_bit = f"🧠 {_fmt_tokens(total_tokens)}/{_fmt_tokens(context_tokens)} ({pct:g}%)"
        goal = session_row.get("goal")
        if goal:
            goal_line = _format_goal_line(goal) or None
    except Exception:
        pass

    primary_bit = None
    reset_lines = []
    try:
        usage = await usage_task
        if provider:
            for p in (usage or {}).get("providers", []):
                if p.get("provider") != provider:
                    continue
                windows = p.get("windows") or []
                bits = [b for b in (_window_bit(w) for w in windows) if b]
                if bits:
                    primary_bit = f"⏱ {bits[0]}"
                elif p.get("summary"):
                    primary_bit = f"⏱ {p['summary']}"
                # The primary window gets its reset line here too.
                reset_lines = [
                    line for line in (_window_reset_line(w) for w in windows) if line
                ]
                break
    except Exception:
        pass

    context_and_primary = " · ".join(bit for bit in (context_bit, primary_bit) if bit) or None

    return [line for line in (goal_line, *reset_lines, context_and_primary) if line]


async def _emit_message_snapshot(__event_emitter__, content):
    """Write `content` to the stored reply with a `replace` event. Open WebUI
    0.12 writes it even while `done: false`, and its end-of-reply save
    overwrites it (ELI-160 slice 8).
    """
    if not __event_emitter__ or not content:
        return
    await __event_emitter__(
        {"type": "replace", "data": {"content": content}}
    )


# What a reply shows: the keys a completion that is not done carries to a page.
COMPLETION_SHOWN_KEYS = ("content", "output")


async def _emit_completion(emit, data: dict) -> None:
    """Send `data`, a reply's `chat:completion`. Open WebUI 0.14.0 skips a done
    one for a message its page already shows done (Chat.svelte
    `applySequencedCompletionEvent`), as it shows a reply the Pipe finishes
    after the page's own end or corrects later: the reply's text goes first
    in one that is not done, which every version applies."""
    shown = {k: data[k] for k in COMPLETION_SHOWN_KEYS if k in data}
    if data.get("done") and shown:
        await emit({"type": "chat:completion", "data": shown})
    await emit({"type": "chat:completion", "data": data})


async def _live_output(request, chat_id: str | None, message_id: str | None) -> list | None:
    """Open WebUI's live copy of a streaming reply's `output`, or None.
    A chat read spanning the end-of-reply save gets neither copy nor output
    (ELI-267); at the end of the Pipe's stream the copy holds the whole reply."""
    if request is None or not chat_id or not message_id:
        return None
    try:
        streams = await _owui_runs_module_or_raise().get_response_streams_by_chat_id(
            getattr(request.app.state, "redis", None), chat_id)
    except Exception as ex:
        pipe_log(f"  live output of {message_id[:8]}...: {ex!r}")
        return None
    output = next((s.get("output") for s in streams if s.get("message_id") == message_id), None)
    return copy.deepcopy(output) if output else None
