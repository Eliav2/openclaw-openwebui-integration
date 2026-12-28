# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built openclaw_status_action.py directly.
# Source of truth: src/openclaw_pipe_pkg/action.py + build.py
# ------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Gateway connection for the Status Action.
#   1. Reuse the Pipe's `_GatewayConnection`, stashed on `open_webui.socket.main`
#      (see `_STALE_CONN_ATTR` in gateway.py). Only ever READ that slot: writing
#      it would let the Pipe's `_reap_stale_gateway_connection()` tear down a
#      connection it does not own.
#   2. Else open our own, owned by this module only. It reuses the Pipe's
#      persisted device identity, so no second `openclaw devices approve`.
# gateway.py is reused verbatim, without the turn writer.

_action_fallback_connection: "_GatewayConnection | None" = None
_action_fallback_lock = asyncio.Lock()


def _pipe_conn_reusable(pipe_conn) -> bool:
    """The Pipe's connection serves the Action unless it moved endpoint or is
    older than this Action (no cron revision to follow: the Pipe deploys on
    its own, so the two can differ)."""
    return pipe_conn is not None and _cron_token(pipe_conn) is not None and not pipe_conn.endpoint_moved()


def _known_action_connection():
    """The connection `_get_action_connection` would use, up or down, without
    connecting: something to wait on while the Gateway is unreachable."""
    try:
        import open_webui.socket.main as _owui_socket_main
        pipe_conn = getattr(_owui_socket_main, _STALE_CONN_ATTR, None)
        if _pipe_conn_reusable(pipe_conn):
            return pipe_conn
    except Exception:
        pass
    return _action_fallback_connection


async def _get_action_connection(valves_getter):
    """Return (connection, source) where source is "pipe" or "action-own"."""
    try:
        import open_webui.socket.main as _owui_socket_main
        pipe_conn = getattr(_owui_socket_main, _STALE_CONN_ATTR, None)
        # A connection opened for an earlier GATEWAY_URL is not reused.
        if _pipe_conn_reusable(pipe_conn):
            await pipe_conn.ensure_connected()
            return pipe_conn, "pipe"
    except Exception as ex:
        pipe_log(f"[status-action] could not reuse Pipe connection: {ex}")

    global _action_fallback_connection
    conn = _action_fallback_connection
    if conn is not None and not conn.endpoint_moved():
        await conn.ensure_connected()
        return conn, "action-own"
    async with _action_fallback_lock:
        conn = _action_fallback_connection
        if conn is None:
            conn = _GatewayConnection(valves_getter)
            await conn.ensure_connected()
        elif conn.endpoint_moved():
            conn = await _replace_moved_connection(conn, lambda: _GatewayConnection(valves_getter))
        else:
            await conn.ensure_connected()
        _action_fallback_connection = conn
        return conn, "action-own"


# ---------------------------------------------------------------------------
# The Action serves the pinned library once per page. Subsequent execute
# events only dispatch data into the current session.
_STATUS_BUNDLE = "__STATUS_BUNDLE__"
_MODAL_OPEN_JS_TEMPLATE = '(() => {\n      const id = __OPENCLAW_IDENTITY__;\n      if (id.pageId && id.pageId !== window.__openclawPageId) return;\n      const build = window.__clawPreviewBuild;\n      const digest = "__STATUS_SHA256__";\n      if (build?.protocol === 1 && build.digest === digest) {\n        build.ready.then(ui => ui.open(id, digest));\n        return;\n      }\n      const pending = window.__openclawComposerBtn?.opening?.();\n      if (id.openId && (!pending?.valid() || pending.id !== id.openId)) return;\n      pending?.close();\n      const note = document.createElement("div");\n      note.setAttribute("role", "alert");\n      let lang = document.documentElement.lang; try { lang = localStorage.getItem("locale") || lang; } catch {} note.textContent = __STATUS_CHANGED__[/^he(?:-|$)/i.test(lang) ? "he" : "en"];\n      note.style.cssText = "position:fixed;top:1rem;left:1rem;padding:1rem;background:Canvas;color:CanvasText;z-index:2147483647";\n      document.body.append(note);\n      setTimeout(() => note.remove(), 6000);\n    })()'
_RESET_SECTIONS_JS = 'window.__openclawStatus?.session?.reset(__OPENCLAW_DIALOG_ID__);'
_MODAL_COMPACTING_JS = 'if(window.__openclawStatus)window.__openclawStatus.session.busy=true;'
_SECTIONS_ERROR_JS_TEMPLATE = 'if(window.__openclawStatus){window.__openclawStatus.session.fatal=true;}window.__openclawStatus?.session?.fail(__OPENCLAW_ERROR_MESSAGE__);'
_CONTEXT_FILL_JS_TEMPLATE = "window.__openclawStatus?.session?.fill('context',__OPENCLAW_STATUS_DATA__);"
_LIMITS_FILL_JS_TEMPLATE = "window.__openclawStatus?.session?.fill('limits',__OPENCLAW_STATUS_DATA__);"
_SUBAGENTS_FILL_JS_TEMPLATE = "window.__openclawStatus?.session?.fill('subagents',__OPENCLAW_STATUS_DATA__);"
_AGENTS_FILL_JS_TEMPLATE = "window.__openclawStatus?.session?.fill('agents',__OPENCLAW_STATUS_DATA__);"
_THINKING_FILL_JS_TEMPLATE = "window.__openclawStatus?.session?.fill('thinking',__OPENCLAW_STATUS_DATA__);"
_BACKGROUND_FILL_JS_TEMPLATE = "window.__openclawStatus?.session?.fill('background',__OPENCLAW_STATUS_DATA__);"
_SCHEDULED_FILL_JS_TEMPLATE = "window.__openclawStatus?.session?.fill('scheduled',__OPENCLAW_STATUS_DATA__);"
_SECTION_ERROR_JS_TEMPLATE = 'window.__openclawStatus?.session?.fill(__OPENCLAW_SECTION__,{error:__OPENCLAW_ERROR_MESSAGE__});'
_DRAWER_OPEN_JS_TEMPLATE = 'window.__openclawStatus?.session?.show(__OPENCLAW_TASK__);'
_DRAWER_ERROR_JS_TEMPLATE = 'window.__openclawStatus?.session?.drawerError(__OPENCLAW_TASK_KEY__,__OPENCLAW_ERROR_MESSAGE__,requestId);'
_DRAWER_FILL_JS_TEMPLATE = 'window.__openclawStatus?.session?.receive(__OPENCLAW_STATUS_DATA__,requestId);'


def _json_for_js(data) -> str:
    """JSON for JS source: the one safe substitution point. "<" is escaped to
    \\u003c so a "</script>" value cannot end an enclosing tag."""
    return json.dumps(data).replace("<", "\\u003c")


def _render_modal_open_js(identity: dict) -> str:
    if not identity.get("openId"):
        # The native message action can be the first interaction on a page.
        # Mount synchronously before the first section execute event arrives.
        return ("(()=>{const id=" + _json_for_js(identity) + ";"
                "if(id.pageId&&id.pageId!==window.__openclawPageId)return;\n"
                + _STATUS_BUNDLE + "\nClawPreview.open(id);})();")
    return (_MODAL_OPEN_JS_TEMPLATE.replace("__STATUS_CHANGED__", _json_for_js(UI_TEXT["status_changed"]))
            .replace("__OPENCLAW_IDENTITY__", _json_for_js(identity)))


def _render_compact_error_js(message: str) -> str:
    """Compact is a mutation, not a failed initial read. Keep the current sections."""
    return "window.__openclawStatus?.session?.fail(" + _json_for_js(message) + ");"


def _render_sections_error_js(message: str) -> str:
    return _SECTIONS_ERROR_JS_TEMPLATE.replace("__OPENCLAW_ERROR_MESSAGE__", _json_for_js(message))


def _render_context_fill_js(data: dict) -> str:
    return _CONTEXT_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


def _render_limits_fill_js(data: dict) -> str:
    return _LIMITS_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


def _limits_windows_for(usage, provider) -> list:
    """The active provider's rate-limit windows with a known usedPercent."""
    windows_data = []
    for p in (usage or {}).get("providers", []):
        if p.get("provider") != provider:
            continue
        for w in p.get("windows") or []:
            used = w.get("usedPercent")
            if used is None:
                continue
            windows_data.append({
                "label": w.get("label"),
                "usedPercent": used,
                "resetIn": _relative_time(w.get("resetAt")),
                # Raw ms: rendered client-side in the browser's timezone.
                "resetAtMs": w.get("resetAt"),
            })
        break
    return windows_data


_BILLING_LABELS = {"balance": "Balance", "spend": "Spend", "budget": "Budget"}


def _billing_number(value, unit) -> str:
    if unit == "USD":
        return f"${value:,.2f}"
    return f"{value:g} {unit}" if unit else f"{value:g}"


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _billing_value(row) -> str:
    """A `usage.status` billing row's figure: "$0.00" for a balance or spend,
    "$3.50 of $10.00" for a budget. Empty when the row carries no number."""
    unit = row.get("unit")
    if row.get("type") == "budget":
        used, limit = row.get("used"), row.get("limit")
        if _is_number(used) and _is_number(limit):
            return f"{_billing_number(used, unit)} of {_billing_number(limit, unit)}"
        return ""
    amount = row.get("amount")
    return _billing_number(amount, unit) if _is_number(amount) else ""


def _limits_entry_for(usage, provider):
    """The provider's entry when it has no usable windows (xAI SuperGrok sends
    only plan, summary and billing), or None."""
    for p in (usage or {}).get("providers", []):
        if p.get("provider") != provider:
            continue
        billing = []
        for b in p.get("billing") or []:
            value = _billing_value(b)
            label = b.get("label") or _BILLING_LABELS.get(b.get("type"))
            if label and value:
                billing.append({"label": label, "value": value})
        plan, summary = p.get("plan") or None, p.get("summary") or None
        if not (plan or summary or billing):
            return None
        return {"name": p.get("displayName") or plan or provider, "plan": plan,
                "summary": summary, "billing": billing}
    return None


async def _claude_cli_usage_windows(conn) -> list:
    """Fallback for Claude-CLI-only setups: since OpenClaw 2026.9.1
    (openclaw#129052) `usage.status` never resolves the claude-cli login. The
    gateway-plugins/claude-cli-usage plugin serves `claudeCliUsage.status`."""
    try:
        snapshot = await conn.send_request("claudeCliUsage.status", {}, timeout=10)
    except Exception as ex:
        pipe_log(f"[status-action] claudeCliUsage.status unavailable: {ex}")
        return []
    if (snapshot or {}).get("error"):
        pipe_log(f"[status-action] claudeCliUsage.status: {snapshot['error']}")
    return _limits_windows_for({"providers": [snapshot or {}]}, "anthropic")


# Child run status in the words the section and drawer use.
_SUBAGENT_STATUS_WORDS = {"done": "completed", "killed": "cancelled", "timeout": "timed_out"}
_RUNTIME_CONTEXT_MARKER_RE = re.compile(r"^<<<(?:BEGIN|END)_OPENCLAW_INTERNAL_CONTEXT>>>$", re.M)
_SUBAGENT_TASK_HEADER_RE = re.compile(r"^\[Subagent Task\][ \t]*$", re.M)


def _subagent_status(status):
    return _SUBAGENT_STATUS_WORDS.get(status, status)


def _subagent_task_text(text):
    """The task out of a spawn's first message ("[Subagent Context] ...
    [Subagent Task] <task> Begin. ..."), or None."""
    parts = _SUBAGENT_TASK_HEADER_RE.split(text) if isinstance(text, str) else []
    if len(parts) < 2:
        return None
    task = _RUNTIME_CONTEXT_MARKER_RE.sub("", parts[-1])
    task = _without_task_suffix(task).strip()
    return task or None


# The instruction the Gateway adds after a spawn's task.
_TASK_SUFFIX = "Begin. Execute the assigned task to completion."
_TASK_SUFFIX_WORDS = "Begin. Execute the assigned task"
_TASK_SUFFIX_MIN = len("Begin.")
# What a cut preview ends in: the Gateway's "..." or "…".
_CUT_MARK_RE = re.compile(r"(?:\.\.\.|…)\s*$")


def _without_task_suffix(text: str) -> str:
    """`text` up to the closing instruction, which a preview may cut off anywhere (2026.11.5's longer
    spawn preamble pushes it past sessions.preview's maxChars): any start of it at the end of a line
    goes, and a task that merely ends in the word does not (the instruction follows a blank line)."""
    whole = text.split(_TASK_SUFFIX_WORDS, 1)[0]
    if whole != text:
        return whole
    bare = _CUT_MARK_RE.sub("", text)
    for n in range(len(_TASK_SUFFIX), _TASK_SUFFIX_MIN - 1, -1):
        head = bare[:-n] if bare.endswith(_TASK_SUFFIX[:n]) else None
        if head is not None and head.endswith("\n\n"):
            return head
    return text


# A spawn message in any whitespace form: lastMessagePreview flattens it.
_SUBAGENT_SPAWN_RE = re.compile(
    r"^\s*(?:<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>\s*)?\[Subagent Context\].*\[Subagent Task\]", re.S)


def _is_spawn_message(text):
    return isinstance(text, str) and bool(_SUBAGENT_SPAWN_RE.match(text))


def _subagent_task_texts(previews_resp):
    """{child key: task text} from sessions.preview; a long child's first
    message may be gone from it."""
    out = {}
    for p in (previews_resp or {}).get("previews") or []:
        for item in p.get("items") or []:
            text = _subagent_task_text(item.get("text")) if item.get("role") == "user" else None
            if text and p.get("key"):
                out[p["key"]] = text
                break
    return out


def _run_error_text(error):
    """A run's error, readable: a provider's JSON body becomes "<status>: <message>"."""
    text = str(error or "").strip()
    try:
        body = json.loads(text) if text.startswith("{") else None
    except ValueError:
        body = None
    if isinstance(body, dict):
        inner = body.get("error")
        message = inner.get("message") if isinstance(inner, dict) else inner
        if isinstance(message, str) and message.strip():
            status = body.get("status") or (inner.get("code") if isinstance(inner, dict) else None)
            text = f"{status}: {message.strip()}" if status else message.strip()
    return text[:500] or None


def _subagent_error(run_error, summary):
    """A failed child's error: its run's own first, then `lastRunError`, whose
    canned copy can name the wrong cause (ELI-277)."""
    if run_error and summary and run_error not in summary:
        return f"{run_error} (Gateway: {summary})"
    return run_error or summary


def _subagent_row(row, task_text=None, latest=None):
    """One Subagents row from a child session row (ELI-155). An ended child's
    result is `latest` only: the list's copy is flattened and lags, so it would
    read differently after a reopen (ELI-264)."""
    status = _subagent_status(row.get("status"))
    if status is None and (row.get("endedAt") or row.get("gone")):
        # A visible spawn has no run status; a gone child ended unread.
        status = "ended"
    run_error = _run_error_text(row.get("runError"))
    live = status in _LIVE_SUBAGENT_STATUSES
    preview = (row.get("lastMessagePreview") or latest) if live else latest
    if preview and (_is_spawn_message(preview) or _SUBAGENT_SPAWN_HEAD_RE.match(preview)):
        # Just spawned: the newest message is still the task (ELI-119).
        preview = None
    return {
        "id": row["key"],
        "title": (row.get("label") or "").strip() or (_short_title(task_text) if task_text else row["key"]),
        "task": task_text,
        "status": status,
        "progressSummary": preview if live else None,
        "terminalSummary": preview if not live else None,
        "error": _subagent_error(run_error, row.get("lastRunError")),
        "childSessionKey": row["key"],
        "startedAt": row.get("startedAt"),
        # Live: none, though the row can carry its run's end before its status says so. No end
        # time kept: stop at the last update.
        "endedAt": None if live else (row.get("endedAt") or row.get("updatedAt")),
    }


_LIVE_SUBAGENT_STATUSES = ("running", "queued")
# How many sub-agents of each kind the section lists, newest first (ELI-152).
_SUBAGENT_LIST_CAP = 20


async def _status_thread_coverage(conn, user_id, chat_id, children_seen, new):
    pipe = vars(conn).get("_thread_pipe")
    if not children_seen or pipe is None:
        return False
    try:
        # The first list update can precede the spawn event. After that
        # only an actual in-flight creation keeps an unbound child pending.
        creating = set(vars(conn).get("_thread_creating", ()))
        creating.update(key for (key, _), queue in vars(conn).get("_thread_queues", {}).items()
                        if not getattr(queue, "mirror_chat", None))
        active = {key for key in new | creating if key in children_seen
                   and _subagent_status(children_seen[key].get("status")) in _LIVE_SUBAGENT_STATUSES}
        return await pipe._status_all_threaded(user_id, chat_id, tuple(children_seen),
                                               active & creating, active & new) is True
    except Exception:
        return False


def _is_child_of(row, parent_key):
    """A session the parent spawned. `spawnedBy` keeps ended children only 30
    minutes, so the whole list is read (ELI-152)."""
    return row.get("key") not in (None, parent_key) and parent_key in (
        row.get("spawnedBy"), row.get("parentSessionKey"))


def _subagent_final(row):
    """A child row that will not change: its run ended."""
    if not row:
        return False
    status = _subagent_status(row.get("status"))
    return status not in _LIVE_SUBAGENT_STATUSES and bool(status or row.get("endedAt") or row.get("gone"))


# `agent.wait` statuses, as a session row's (ELI-276).
_RUN_WAIT_STATUSES = {"ok": "done", "error": "failed", "aborted": "killed"}


async def _ended_child_row(conn, parent, key, run):
    """A gone child's row (cleanup "delete"), from its run while the Gateway
    holds it, else a bare ended row."""
    row = {"key": key, "spawnedBy": parent, "gone": True,
           **({"label": run["label"]} if run.get("label") else {})}
    if run.get("runId"):
        try:
            ended = await conn.send_request("agent.wait", dict(runId=run["runId"], timeoutMs=0), timeout=5)
        except Exception as ex:
            pipe_log(f"[status-action] agent.wait (child {key}) failed: {ex}")
            ended = None
        status = _RUN_WAIT_STATUSES.get((ended or {}).get("status"))
        if status:
            row.update(status=status, startedAt=ended.get("startedAt"), endedAt=ended.get("endedAt"))
            if ended.get("error"):
                row["runError"] = ended["error"]
    return row


async def _lookup_child(conn, key):
    """One child session's row, by its key."""
    try:
        resp = await conn.send_request("sessions.list", dict(search=key.rsplit(":", 1)[-1], limit=10), timeout=5)
    except Exception as ex:
        pipe_log(f"[status-action] sessions.list (child {key}) failed: {ex}")
        return None
    return next((r for r in (resp or {}).get("sessions") or [] if r.get("key") == key), None)


def _running_row(desc_task):
    """The described session has a run: `hasActiveRun` stays set through a
    `sessions_yield` gap, unlike its status."""
    if desc_task.cancelled() or desc_task.exception() is not None:
        return False
    return bool(((desc_task.result() or {}).get("session") or {}).get("hasActiveRun"))


async def _resolved(value):
    return value


def _subagent_started(row):
    return row.get("startedAt") or row.get("createdAt") or row.get("updatedAt") or 0


# How much of an Agent call's task and result its detail shows.
_AGENT_TEXT_MAX = 4000


def _owui_branch(chat):
    """The messages of a stored chat's current branch, oldest first."""
    history = (chat or {}).get("history") or {}
    messages = history.get("messages") or {}
    branch, seen, mid = [], set(), history.get("currentId")
    while mid and mid not in seen and mid in messages:
        seen.add(mid)
        branch.append(messages[mid])
        mid = messages[mid].get("parentId")
    return branch[::-1]


def _card_text(item):
    out = (item or {}).get("output")
    if isinstance(out, list):
        return "".join(str(p.get("text") or "") for p in out if isinstance(p, dict))
    return out if isinstance(out, str) else ""


def _agent_call_rows(chat):
    """The chat's in-process Agent calls, newest first, from its tool cards
    (ELI-152): the Gateway never lists them. "launched" is a background agent."""
    rows = []
    for msg in _owui_branch(chat):
        output = msg.get("output") or []
        results = {o.get("call_id"): o for o in output if o.get("type") == "function_call_output"}
        for item in output:
            name = item.get("name") or ""
            if item.get("type") != "function_call" or not _is_agent_tool(name.replace(TOOL_ERROR_MARK, "")):
                continue
            try:
                args = json.loads(item.get("arguments") or "{}")
            except ValueError:
                args = {}
            args = args if isinstance(args, dict) else {}
            result = results.get(item.get("call_id") or item.get("id"))
            text = _card_text(result).strip()
            if TOOL_ERROR_MARK in name:
                state = "failed"
            elif result is None:
                state = "cut off" if msg.get("done") else "running"
            elif text.startswith(TOOL_NO_RESULT_NOTE):
                state = "cut off"
            elif text.startswith(_AGENT_LAUNCHED_PREFIX):
                state = "launched"
            else:
                state = "returned"
            ts = msg.get("timestamp")
            prompt = args.get("prompt")
            rows.append({
                "id": item.get("call_id") or item.get("id"),
                "title": str(args.get("description") or args.get("subagent_type") or _AGENT_TOOL_NAME),
                "subagentType": args.get("subagent_type"),
                "state": state,
                "startedAt": int(ts * 1000) if isinstance(ts, (int, float)) else None,
                # Shown in its detail (ELI-155), capped.
                "task": prompt[:_AGENT_TEXT_MAX] if isinstance(prompt, str) and prompt.strip() else None,
                "result": text[:_AGENT_TEXT_MAX] if result is not None and text else None,
                "replyDone": bool(msg.get("done")),
            })
    return rows[::-1]


# The newest messages In-process agents and Background read, so time does not grow with the chat.
_RECENT_MESSAGES = 40


async def _recent_branch(current_id, links, read_rows, read_blob_message, limit=_RECENT_MESSAGES,
                         chat_id=None):
    """The last `limit` messages of a chat's branch, chat-shaped. A reply this
    process's Pipe is streaming lists what it shows so far."""
    order, blob, seen, mid = [], {}, set(), current_id
    while mid and mid not in seen and len(order) < limit:
        seen.add(mid)
        if mid in links:
            parent = links[mid]
        else:
            msg = await read_blob_message(mid)
            if not isinstance(msg, dict):
                break
            blob[mid] = msg
            parent = msg.get("parentId")
        order.append(mid)
        mid = parent
    with_rows = [m for m in order if m not in blob]
    rows = await read_rows(with_rows) if with_rows else {}
    # Open WebUI saves a reply's calls only when it ends (ELI-186).
    for m in order:
        msg = blob.get(m) or rows.get(m)
        if isinstance(msg, dict) and msg.get("role") == "assistant" and not msg.get("done"):
            live = _live_reply_output(chat_id, m)
            if live is not None:
                blob[m] = {**msg, "output": live}
    messages = {m: {**(blob.get(m) or rows.get(m)), "id": m} for m in order if blob.get(m) or rows.get(m)}
    return {"history": {"currentId": current_id, "messages": messages},
            "truncated": bool(mid) and mid not in seen}


async def _recent_of_chat(chat, limit=_RECENT_MESSAGES, chat_id=None):
    """`_recent_branch` of a chat already read whole."""
    if not isinstance(chat, dict):
        return chat
    history = chat.get("history") or {}
    msgs = history.get("messages") or {}

    async def read_rows(ids):
        return {i: msgs[i] for i in ids if isinstance(msgs.get(i), dict)}

    async def no_blob(_mid):
        return None
    links = {k: v.get("parentId") for k, v in msgs.items() if isinstance(v, dict)}
    return {**chat, **await _recent_branch(history.get("currentId"), links, read_rows, no_blob, limit, chat_id)}


async def _load_owui_recent(chat_id, user_id, limit=_RECENT_MESSAGES):
    """The chat's last `limit` messages from Open WebUI's message rows, when
    it is this user's. Building the whole chat costs about 14x its JSON
    (ELI-115). None on failure."""
    try:
        from sqlalchemy import select
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat
        from open_webui.models.chat_messages import ChatMessage
    except Exception:
        return await _recent_of_chat(await _load_owui_chat(chat_id, user_id), limit, chat_id)
    prefix = f"{chat_id}-"
    try:
        async with get_async_db_context() as db:
            head = (await db.execute(select(Chat.user_id, Chat.current_message_id)
                                     .where(Chat.id == chat_id))).first()
            if head is None or head[0] != user_id:
                return None
            current = head[1] or (await db.execute(
                select(Chat.chat[("history", "currentId")]).where(Chat.id == chat_id))).scalar()
            links = {rid[len(prefix):]: parent for rid, parent in (await db.execute(
                select(ChatMessage.id, ChatMessage.parent_id).where(ChatMessage.chat_id == chat_id))).all()
                if isinstance(rid, str) and rid.startswith(prefix)}

            async def read_rows(ids):
                result = await db.execute(
                    select(ChatMessage.id, ChatMessage.parent_id, ChatMessage.role, ChatMessage.output,
                           ChatMessage.done, ChatMessage.created_at)
                    .where(ChatMessage.id.in_([prefix + i for i in ids])))
                return {rid[len(prefix):]: {"parentId": parent, "role": role, "output": output or [],
                                            "done": done, "timestamp": created}
                        for rid, parent, role, output, done, created in result.all()}

            async def read_blob_message(mid):
                return (await db.execute(select(Chat.chat[("history", "messages", mid)])
                                         .where(Chat.id == chat_id))).scalar()
            return await _recent_branch(current, links, read_rows, read_blob_message, limit, chat_id)
    except Exception as ex:
        pipe_log(f"[status-action] could not read the chat's recent messages: {ex}")
        return None


async def _owui_chat_title(chat_id, user_id):
    """The chat's title when it is this user's: one row, two columns."""
    try:
        from sqlalchemy import select
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat
    except Exception:
        chat = await _load_owui_chat(chat_id, user_id)
        return chat.get("title") if isinstance(chat, dict) else None
    try:
        async with get_async_db_context() as db:
            row = (await db.execute(select(Chat.title, Chat.user_id).where(Chat.id == chat_id))).first()
    except Exception as ex:
        pipe_log(f"[status-action] could not read the chat's title: {ex}")
        return None
    return row[0] if row is not None and row[1] == user_id else None


async def _load_owui_chat(chat_id, user_id):
    """The chat as Open WebUI stores it when it is this user's, else None."""
    try:
        from open_webui.models.chats import Chats
        row = Chats.get_chat_by_id(chat_id)
        if asyncio.iscoroutine(row):
            row = await row
    except Exception as ex:
        pipe_log(f"[status-action] could not read the chat for its Agent calls: {ex}")
        return None
    if row is None or getattr(row, "user_id", None) != user_id:
        return None
    return getattr(row, "chat", None)


def _render_subagents_fill_js(data: dict) -> str:
    return _SUBAGENTS_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


def _render_background_fill_js(data: dict) -> str:
    return _BACKGROUND_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


def _render_scheduled_fill_js(data: dict) -> str:
    return _SCHEDULED_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


# The Scheduled rows are kept but may be old: the Gateway is unreachable.
_SCHEDULED_STALE_TEXT = "Out of date: the Gateway is unreachable. This updates when it is back."
_SCHEDULED_STALE_JS = 'if(window.__openclawStatus)window.__openclawStatus.session.stale=__OPENCLAW_TEXT__;'


def _render_scheduled_stale_js() -> str:
    return _SCHEDULED_STALE_JS.replace("__OPENCLAW_TEXT__", _json_for_js(_SCHEDULED_STALE_TEXT))


async def _changed_or_ended(changed: asyncio.Event, dialog: dict, superseded: asyncio.Event) -> bool:
    """Wait for `changed` (a `cron` event, a reconnect, a close of the
    connection), the dialog's end, or a newer ask for the same dialog
    (`superseded`); True only for a change to an open dialog this ask still follows."""
    waits = [asyncio.ensure_future(changed.wait()), asyncio.ensure_future(dialog["closed"].wait()),
             asyncio.ensure_future(superseded.wait())]
    try:
        await asyncio.wait(waits, timeout=max(dialog["expires"] - time.time(), 0),
                           return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waits:
            w.cancel()
    return changed.is_set() and not dialog["closed"].is_set() and not superseded.is_set()


def _shared_describe_future() -> asyncio.Future:
    """The open's sessions.describe, for the Thinking section. A chat on its own model never awaits it, so a
    failure is marked seen as soon as it settles (no "exception was never retrieved")."""
    future = asyncio.get_running_loop().create_future()
    future.add_done_callback(lambda f: f.cancelled() or f.exception())
    return future


def _relay_outcome(source: asyncio.Future, target: asyncio.Future) -> None:
    """Copy a finished future's outcome (result, exception or cancel) to another, unless it is already set."""
    if target.done():
        return
    if source.cancelled():
        target.cancel()
    elif source.exception() is not None:
        target.set_exception(source.exception())
    else:
        target.set_result(source.result())


def _render_thinking_fill_js(data: dict) -> str:
    return _THINKING_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js({"unset": UNSET, **data}))


def _render_agents_fill_js(data: dict) -> str:
    return _AGENTS_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


def _render_section_error_js(section: str, message: str) -> str:
    """One section's error in its place; the others keep what they show."""
    return (_SECTION_ERROR_JS_TEMPLATE.replace("__OPENCLAW_SECTION__", _json_for_js(section))
            .replace("__OPENCLAW_ERROR_MESSAGE__", _json_for_js(message)))


# The dialog's sections in order: id suffix and title.
_DIALOG_SECTIONS = (
    ("context", "Context"),
    ("thinking", "Thinking level"),
    ("limits", "Rate limits"),
    ("background", "Background"),
    ("scheduled", "Scheduled"),
    ("subagents", "Subagents"),
    ("agents", "In-process agents"),
)
# The sections the Gateway fills.
_GATEWAY_SECTIONS = ("context", "limits", "background", "scheduled", "subagents")


# ---------------------------------------------------------------------------
# Open Status dialogs (ELI-163) by id, in this process only. The page sets
# `closed` on dismiss so nothing is read for a dialog nobody looks at.

_open_dialogs: dict = {}


def _dialog_open(user_id: str, session_key: str) -> tuple:
    now = time.time()
    for k in [k for k, d in _open_dialogs.items() if d["expires"] < now]:
        _open_dialogs.pop(k, None)
    dialog_id = uuid.uuid4().hex
    dialog = {"user": user_id, "session": session_key, "closed": asyncio.Event(),
              "expires": now + _DIALOG_FOLLOW_MAX_S, "rows": [], "total": 0,
              "pending": False, "tapped": False, "subagents_sent": None, "sched_stop": None}
    _open_dialogs[dialog_id] = dialog
    return dialog_id, dialog


# A dialog's own polls (background rows every 5 s, the sub-agent drawer every
# 2.5 s) would write a log line each for as long as it is open. They are logged
# once per mode and dialog per window, with the count of the others in it, so a
# flood is still countable by mode (ELI-600) without a line per poll.
_POLL_MODES = frozenset({"background-rows", "subagent-detail", "scheduled-rows"})
_POLL_LOG_WINDOW_S = 60
_poll_log: dict = {}


def _log_request(mode: str, dialog_id) -> None:
    tag = f"[status-action] request mode={mode} dialog={str(dialog_id or '-')[:8]}"
    if mode not in _POLL_MODES:
        pipe_log(tag)
        return
    now = time.time()
    key = (mode, dialog_id)
    for k in [k for k, v in _poll_log.items() if now - v["at"] > _POLL_LOG_WINDOW_S]:
        skipped = _poll_log.pop(k)["skipped"]
        if skipped:
            pipe_log(f"[status-action] request mode={k[0]} dialog={str(k[1] or '-')[:8]} (+{skipped} more in the last minute)")
    seen = _poll_log.get(key)
    if seen is None:
        _poll_log[key] = {"at": now, "skipped": 0}
        pipe_log(tag)
    else:
        seen["skipped"] += 1


def _for_dialog(code: str, dialog_id) -> str:
    """`code` as one that runs only on the page showing dialog `dialog_id`.
    Open WebUI emits to every page of the user, so each fill names its dialog:
    a page with no dialog, or another one, ignores it (ELI-600)."""
    return ("(function(){const S=window.__openclawStatus;"
            f"if(!S||!S.identity||(S.current&&!S.current())||S.identity.dialogId!=={_json_for_js(dialog_id)})return;"
            f"{code}\n}})();")


def _dialog_emitter(__event_emitter__, dialog_id):
    async def emit(code):
        await __event_emitter__({"type": "execute", "data": {"code": _for_dialog(code, dialog_id)}})
    return emit


def _dialog_of(body: dict, user_id: str):
    """The caller's own open dialog the request names, else None."""
    dialog = _open_dialogs.get(body.get("dialogId") or "")
    return dialog if dialog and dialog["user"] == user_id else None


def _subagent_previews(previews_resp) -> tuple:
    """({key: task}, {key: newest message}) from sessions.preview."""
    latest = {}
    for p in (previews_resp or {}).get("previews") or []:
        texts = [i.get("text") for i in p.get("items") or [] if isinstance(i.get("text"), str) and i["text"].strip()]
        if p.get("key") and texts and not _subagent_task_text(texts[-1]) and not _SUBAGENT_SPAWN_HEAD_RE.match(texts[-1]):
            latest[p["key"]] = texts[-1].strip()
    return _subagent_task_texts(previews_resp), latest


# A spawn message starts with its context lines; a preview that was cut keeps that start and loses the task.
_SUBAGENT_SPAWN_HEAD_RE = re.compile(r"^\s*(?:<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>\s*)?\[Subagent Context\]")
# What the history read for a cut preview may cost: a child's whole history, oldest first, up to this many bytes.
_CUT_PREVIEW_HISTORY_BYTES = 512 * 1024
_USER_ROLE = "user"


def _cut_spawn_keys(previews_resp, texts) -> list:
    """Children whose preview starts with their spawn message but holds no task: sessions.preview returns at most
    800 characters per item, and 2026.12.15's longer spawn preamble puts the task past them (ELI-441)."""
    keys = []
    for p in (previews_resp or {}).get("previews") or []:
        key = p.get("key")
        first = next((i.get("text") for i in p.get("items") or []
                      if i.get("role") == _USER_ROLE and isinstance(i.get("text"), str)), None)
        if key and key not in texts and first and _SUBAGENT_SPAWN_HEAD_RE.match(first):
            keys.append(key)
    return keys[:_SUBAGENT_LIST_CAP]


def _first_user_task(messages) -> str | None:
    """A child's first user message when the history shows it bare: 2026.12.15 `chat.history` of a CLI child keeps the
    task alone, with no wrapped prompt in its projection. A message that is itself spawn context is not a task."""
    for m in messages or []:
        if m.get("role") != _USER_ROLE:
            continue
        text = "\n".join(_message_text_blocks(m)).strip()
        return None if not text or _SUBAGENT_SPAWN_HEAD_RE.match(text) else text
    return None


async def _cut_spawn_tasks(conn, previews_resp, texts) -> dict:
    """{child key: task} for the children `_cut_spawn_keys` finds, from the child's own history (which shows the bare
    task and keeps the wrapped prompt in its projection, as the drawer reads it). A child whose history is empty or
    unreadable is left out; its title falls back to the parent's recorded spawn."""
    keys = _cut_spawn_keys(previews_resp, texts)
    if not keys:
        return {}

    async def one(key):
        try:
            messages, whole = await _read_child_history(conn, key, _CUT_PREVIEW_HISTORY_BYTES, all_pages=True)
        except Exception as ex:  # noqa: BLE001
            pipe_log(f"[status-action] child history (cut preview) failed: {ex}")
            return key, None
        # A read that did not reach the history's start has no first message: its oldest is a later turn.
        return key, _spawn_task_of(messages) or (_first_user_task(messages) if whole else None)

    return {k: t for k, t in await asyncio.gather(*(one(k) for k in keys)) if t}


# ---------------------------------------------------------------------------
# The Scheduled section: the automations bound to this chat, read-only.
#
# `cron.list` takes `sessionKey` from OpenClaw 2026.10.5: the Gateway then
# lists the jobs its own binding rule ties to that session
# (resolveCronJobBoundSessionKeys): sessionTarget "session:<key>"; the job's
# `sessionKey` (the session a "current" job was made in, or one given at
# creation, any target); and the session of the conversation it came from
# (`sourceConversation`, not in the public job). "main" binds to the agent's
# main session and "isolated"/"current" to `cron:<jobId>`, never a chat.
#
# One read per session, shared by every dialog of that chat, kept until the
# Gateway's `cron` event (a job added, changed, removed, started or
# finished) or a socket gap moves the connection's `cron_revision`.

# The page's ask for the section's next fill (`_run_scheduled_rows`).
_SCHEDULED_ROWS_MODE = "scheduled-rows"
# The Thinking level section's save (`_save_thinking_default`).
THINKING_DEFAULT_MODE = "thinking-default"
# The Thinking section's Gateway reads (ELI-652): how long each may take, and the models.list view that keeps
# the current model's row with its metadata.
_THINKING_READ_TIMEOUT_S = 5
_THINKING_CATALOG_VIEW = "configured"
# Where the Thinking section's levels came from (`_gateway_thinking`).
THINKING_ADVERTISED = "advertised"
THINKING_EMPTY = "empty"
THINKING_UNLISTED = "unknown"
THINKING_UNAVAILABLE = "unavailable"
# A page of `cron.list`: the Gateway's largest `limit`.
_CRON_PAGE_LIMIT = 200
# A job's message as its row shows it: the first line, at most this long.
_SCHEDULED_MESSAGE_MAX = 200

# session key -> (connection, cron_revision, jobs)
_scheduled_cache: dict = {}
# Chats whose jobs are kept at once.
_SCHEDULED_CACHE_MAX = 256


def _cron_token(conn):
    """The revision a page holds: the connection's own id and its count, or
    None for a connection without them (a Pipe older than this Action)."""
    epoch, revision = getattr(conn, "cron_epoch", None), getattr(conn, "cron_revision", None)
    return f"{epoch}:{revision}" if isinstance(epoch, str) and isinstance(revision, int) else None


async def _cron_pages(conn, params: dict) -> list:
    jobs, offset = [], 0
    while True:
        page = (await conn.send_request("cron.list", dict(
            params, limit=_CRON_PAGE_LIMIT, offset=offset, includeDeliveryPreviews=False), timeout=5)) or {}
        batch = page.get("jobs") or []
        jobs += batch
        nxt = page.get("nextOffset")
        if not page.get("hasMore") or not isinstance(nxt, int) or nxt <= offset or not batch:
            return jobs
        offset = nxt


async def _read_scheduled(conn, session_key: str) -> "list | None":
    """The enabled automations bound to the session, or None when this
    Gateway has no `cron.list`."""
    token = _cron_token(conn)
    cached = _scheduled_cache.get(session_key)
    if cached and cached[0] is conn and cached[1] == token:
        return cached[2]
    try:
        jobs = await _cron_pages(conn, dict(sessionKey=session_key))
    except Exception as ex:
        if _is_unknown_method(ex):
            return None
        raise
    jobs = [j for j in jobs if j.get("enabled", True)]
    # Only the current connection's reads at the current revision are kept,
    # and at most _SCHEDULED_CACHE_MAX of them (the oldest go first).
    for k in [k for k, v in _scheduled_cache.items() if v[0] is not conn or v[1] != token]:
        _scheduled_cache.pop(k, None)
    _scheduled_cache.pop(session_key, None)
    while len(_scheduled_cache) >= _SCHEDULED_CACHE_MAX:
        _scheduled_cache.pop(next(iter(_scheduled_cache)))
    _scheduled_cache[session_key] = (conn, token, jobs)
    return jobs


# One, several, and its length in seconds.
_DURATION_UNITS = (("day", "days", 86_400), ("h", "h", 3_600), ("min", "min", 60), ("s", "s", 1))


def _duration_text(ms) -> str:
    """"30 min", "2 h", "1 h 30 min", "3 days"; seconds only under a minute."""
    rest, parts = int(ms // 1000), []
    for one, several, size in _DURATION_UNITS:
        n, rest = divmod(rest, size)
        if n and (size > 1 or not parts):
            parts.append(f"{n} {several if n > 1 else one}")
    return " ".join(parts) or "0 s"


# OpenClaw's schedule kinds and the payload kind that carries a message.
_SCHEDULE_ONCE, _SCHEDULE_EVERY, _SCHEDULE_CRON = "at", "every", "cron"
_SCHEDULE_STREAM, _SCHEDULE_EVENT = "stream", "event"
_PAYLOAD_AGENT_TURN = "agentTurn"


def _cadence(schedule: dict) -> tuple:
    """(recurring, how) for a job's schedule: once, every N, a cron line, or events."""
    kind = schedule.get("kind")
    if kind == _SCHEDULE_ONCE:
        return False, "Once"
    every = schedule.get("everyMs")
    if kind == _SCHEDULE_EVERY and isinstance(every, (int, float)) and every > 0:
        return True, f"Every {_duration_text(every)}"
    if kind == _SCHEDULE_CRON and schedule.get("expr"):
        tz = f" ({schedule['tz']})" if schedule.get("tz") else ""
        return True, f"Cron {schedule['expr']}{tz}"
    if kind == _SCHEDULE_STREAM:
        return True, "On a command's output"
    if kind == _SCHEDULE_EVENT:
        return True, f"On {schedule['source']} events" if schedule.get("source") else "On events"
    return True, "Recurring"


def _job_message(payload: dict) -> str | None:
    """The first line of what the job sends: an agent turn's message, a
    system event's text; a script has none to show."""
    text = payload.get("message") if payload.get("kind") == _PAYLOAD_AGENT_TURN else payload.get("text")
    if not isinstance(text, str):
        return None
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return first[:_SCHEDULED_MESSAGE_MAX] or None


# "agent:<agent id>:<rest>", and the rest of an agent's main session key.
_AGENT_SESSION_KEY_RE = re.compile(r"^agent:([^:]+):(.+)$")
_MAIN_SESSION_NAME = "main"


def _job_creator(job: dict, session_key: str, user_id: str) -> str | None:
    """Who made the job, from its owner session, said without another
    person's ids: this chat, another chat of the same user, the agent's main
    session, or another session."""
    owner = (job.get("owner") or {}).get("sessionKey")
    if not isinstance(owner, str) or not owner:
        return None
    if owner == session_key:
        return "this chat"
    m = _AGENT_SESSION_KEY_RE.match(owner)
    if m:
        agent, rest = m.groups()
        if rest.startswith(f"openwebui-{user_id}-"):
            return "another chat of yours"
        if rest == _MAIN_SESSION_NAME:
            return f"the {agent} agent's main session"
    return "another session"


def _scheduled_row(job: dict, session_key: str, user_id: str) -> dict:
    state = job.get("state") or {}
    recurring, how = _cadence(job.get("schedule") or {})
    status = _job_status(job)
    return {
        "id": job.get("id"),
        "title": (job.get("displayName") or job.get("name") or "").strip() or "Automation",
        "status": status,
        "nextRunAtMs": job.get("nextRunAtMs") or state.get("nextRunAtMs"),
        "startedAt": state.get("runningAtMs") if status == "running" else None,
        "recurring": recurring,
        "cadence": how,
        "message": _job_message(job.get("payload") or {}),
        "createdBy": _job_creator(job, session_key, user_id),
        "error": state.get("lastError") if status == "failed" else None,
        "failedInARow": state.get("consecutiveErrors") or 0,
    }


def _scheduled_rows(jobs, session_key: str, user_id: str) -> dict:
    """None `jobs`: not readable, which the section says (never "0")."""
    if jobs is None:
        return {"available": False, "rows": [], "total": 0}
    rows = sorted((_scheduled_row(j, session_key, user_id) for j in jobs),
                  key=lambda r: (r["status"] not in _LIVE_TASK_STATUSES, r["nextRunAtMs"] or float("inf")))
    return {"available": True, "rows": rows, "total": len(rows)}


async def _scheduled_data(conn, jobs_task, session_key: str, user_id: str, source: str) -> dict:
    """The Scheduled section's fill, with the revision its follow waits past."""
    token = _cron_token(conn)
    try:
        jobs = await jobs_task
        error = None
    except Exception as ex:
        pipe_log(f"[status-action] cron.list (scheduled) failed: {ex}")
        jobs, error = None, f"Could not read this chat's automations: {ex}"
    return {**_scheduled_rows(jobs, session_key, user_id), "error": error, "source": source,
            "revision": token,
            "fetchedAt": int(time.time() * 1000)}


async def _background_data(tasks_task, chat_task, session_key: str, source: str) -> dict:
    """The Background section's fill; a failed Gateway read says so and the rest
    shows. The chat's automations are the Scheduled section's; their runs are
    listed here."""
    errors = []
    try:
        tasks = await tasks_task
    except Exception as ex:
        pipe_log(f"[status-action] sessions.processes.list failed: {ex}")
        tasks = []
        errors.append(f"Could not read background tasks: {ex}")
    chat = await chat_task
    data = _background_rows(tasks, _agent_call_rows(chat), session_key, commands=_exec_commands(chat))
    return {**data, "errors": errors, "source": source, "fetchedAt": int(time.time() * 1000), "error": None}


# ---------------------------------------------------------------------------
# The Background section (ELI-163). Read at open; the page polls while a row runs.

# Task kinds the section lists, as row labels. Sub-agents and upkeep go elsewhere.
_BACKGROUND_KINDS = {
    "exec": "Command",
    "image_generation": "Image",
    "music_generation": "Music",
    "video_generation": "Video",
    "automation_run": "Automation",
}
# Finished items kept, newest first; running ones always show.
_BACKGROUND_FINISHED_CAP = 5
_LIVE_TASK_STATUSES = ("running", "queued")
# "Command still running (session good-lagoon, pid 2816)": the session is the task's sourceId.
_EXEC_SESSION_RE = re.compile(r"\(session ([\w.-]+)")


def _is_unknown_method(ex: Exception) -> bool:
    return "unknown method" in str(ex).lower()


async def _read_background_tasks(conn, session_key: str) -> "list | None":
    """This session's background commands as task rows, from
    `sessions.processes.list`. None when the Gateway has none."""
    try:
        resp = await conn.send_request("sessions.processes.list", dict(key=session_key), timeout=5)
    except Exception as ex:
        if _is_unknown_method(ex):
            return None
        raise
    return [_process_task(p, session_key) for p in (resp or {}).get("processes") or []]


# 2026.11.5 names a process `<exec session>:<hash>`; the exec card (`(session good-lagoon, pid N)`) has the session only.
_PROCESS_ID_SEPARATOR = ":"


def _exec_session_of(process_id):
    """The exec session a process id names: the id itself up to 2026.10, its part before the colon from 2026.11.5."""
    return process_id.split(_PROCESS_ID_SEPARATOR, 1)[0] if isinstance(process_id, str) else process_id


# A 2026.10 process's status as a task's.
_PROCESS_STATUSES = {"running": "running", "completed": "completed", "failed": "failed", "killed": "cancelled"}


def _process_task(process: dict, session_key: str) -> dict:
    """One `sessions.processes.list` row as a task row (`_task_row`)."""
    lines = [ln for ln in (_clean_line(ln) for ln in (process.get("tail") or "").splitlines()) if ln]
    status = _PROCESS_STATUSES.get(process.get("status"), process.get("status"))
    if status == "completed" and process.get("exitCode") not in (None, 0):
        status = "failed"    # 2026.10.5 says "completed" for any exit code (ELI-232)
    return {
        "id": process.get("processId"), "kind": "exec", "sourceId": _exec_session_of(process.get("processId")),
        "sessionKey": session_key, "title": process.get("name") or "",
        "status": status,
        "startedAt": process.get("startedAt"), "endedAt": process.get("endedAt"),
        "terminalSummary": lines[-1] if lines else None,
        "exitCode": process.get("exitCode"), "exitSignal": process.get("exitSignal"),
    }


# A terminal's color and cursor codes, and other control characters.
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|[\x00-\x08\x0b-\x1f\x7f]")
_LINE_MAX = 120


def _clean_line(text: str) -> str:
    """One line of output as plain text: no terminal codes, one space
    between words, cut at _LINE_MAX."""
    line = " ".join(_ANSI_RE.sub("", str(text or "")).split())
    return line if len(line) <= _LINE_MAX else line[:_LINE_MAX - 1].rstrip() + "…"


# ELI-232: how a command without a title reads: setup steps and wrappers skipped.
_SETUP_WORDS = {"cd", "pushd", "popd", "export", "set", "unset", "source", ".", "umask", "trap", "shopt",
                "true", ":", "ulimit", "alias"}
_WRAPPER_WORDS = {"setsid", "nohup", "exec", "env", "time", "nice", "stdbuf"}
_SCRIPT_FLAGS = {"-c", "-e", "--eval"}
_INTERPRETER_RE = re.compile(r"(python[\d.]*|node|bun|deno|perl|ruby|php|bash|sh|zsh|dash)$")
_COMPOUND_WORDS = {"for", "while", "until", "if", "case", "select"}
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_SHORT_COMMAND_MAX = 80


def _short_command(command: str) -> str:
    """The first working command in a few words: `cd /x && python3 -c "..."`
    reads "python3 -c …". Empty when it only sets up the shell."""
    lex = shlex.shlex(command or "", posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    words: list = []
    cut = False
    try:
        for tok in lex:
            if tok and set(tok) <= set("();<>|&\n"):
                if words and words[0] not in _SETUP_WORDS:
                    if tok.startswith("<<"):
                        cut = True
                    elif tok.startswith((">", "<")) and words[-1].isdigit() and words[-1] + tok in command:
                        words.pop()    # 2>/dev/null: the 2 is the redirect's
                    break
                words = []
                if tok.startswith(("<", ">")):
                    break
                continue
            if not words and (_ASSIGNMENT_RE.match(tok) or tok in _WRAPPER_WORDS):
                continue
            if not words and tok == "timeout":
                words.append(tok)
                continue
            if words == ["timeout"]:
                words = []    # its duration
                continue
            words.append(tok)
            if tok in _SCRIPT_FLAGS and len(words) > 1 and _INTERPRETER_RE.match(words[0].rsplit("/", 1)[-1]):
                cut = True
                break
    except ValueError:
        # An unclosed quote: its first line as written.
        return _cut((command or "").strip().splitlines()[0] if (command or "").strip() else "", _SHORT_COMMAND_MAX)
    if not words or words[0] in _SETUP_WORDS:
        return ""
    if words[0] in _COMPOUND_WORDS:
        cut = True
    if words[0].startswith("/"):
        words[0] = words[0].rsplit("/", 1)[-1]
    text = " ".join(shlex.quote(w) if w != shlex.quote(w) and " " in w else w for w in words)
    return _cut(text + (" …" if cut else ""), _SHORT_COMMAND_MAX)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _exec_commands(chat) -> dict:
    """{exec session id: {"command", "title"}} from the chat's exec tool cards:
    only the card has the call's title (ELI-232)."""
    out = {}
    for msg in _owui_branch(chat):
        output = msg.get("output") or []
        calls = {o.get("id"): o for o in output if o.get("type") == "function_call"}
        for o in output:
            if o.get("type") != "function_call_output":
                continue
            call = calls.get(o.get("call_id")) or {}
            if (call.get("name") or "").replace(TOOL_ERROR_MARK, "").strip() != "exec":
                continue
            m = _EXEC_SESSION_RE.search(_card_text(o))
            try:
                args = json.loads(call.get("arguments") or "{}")
            except ValueError:
                args = {}
            if not isinstance(args, dict):
                args = {}
            command, title = args.get("command"), args.get("title")
            if m and isinstance(command, str) and command.strip():
                out[m.group(1)] = {"command": command.strip(),
                                   "title": title.strip() if isinstance(title, str) else ""}
    return out


def _belongs_to(task: dict, session_key: str) -> bool:
    """A task this chat started (its requester), or one run in it (an
    automation run's target session)."""
    return session_key in (task.get("sessionKey"), task.get("childSessionKey"), task.get("ownerKey"))


def _task_row(task: dict, commands: dict) -> dict:
    kind = task.get("kind") or ""
    title = (task.get("title") or "").strip()
    status = task.get("status")
    live = status in _LIVE_TASK_STATUSES
    if kind == "exec":
        return _command_row(task, commands.get(task.get("sourceId") or "") or {}, live)
    return {
        "id": task.get("id") or task.get("taskId"),
        "kind": _BACKGROUND_KINDS.get(kind, "Task"),
        "title": title or _BACKGROUND_KINDS.get(kind, "Task"),
        "status": status,
        "startedAt": task.get("startedAt") or task.get("createdAt"),
        "endedAt": None if live else (task.get("endedAt") or task.get("updatedAt")),
        # A running command's progress is always "Command running".
        "preview": (None if live and kind == "exec" else task.get("progressSummary") if live
                    else (task.get("error") or task.get("terminalSummary"))),
    }


def _signal_label(value) -> "str | None":
    """How a command's `exitSignal` reads: a name as the Gateway sent it (`SIGTERM`), a number (15) as its name,
    else "signal N". None when there is none (a number is what 2026-12-04's Background section choked on)."""
    if value in (None, "", 0):
        return None
    if isinstance(value, str):
        return value
    try:
        return signal.Signals(value).name
    except (ValueError, TypeError):
        return f"signal {value}"


def _command_row(task: dict, card: dict, live: bool) -> dict:
    """A background command row (ELI-232), titled by the agent's title, else
    its first real command."""
    command = card.get("command") or ""
    short = _short_command(command or (task.get("title") or "").strip())
    title = card.get("title") or short or "Shell command"
    if live:
        preview = short if card.get("title") and short != title else None
    else:
        code = task.get("exitCode")
        ended = _signal_label(task.get("exitSignal")) or (f"exit {code}" if code not in (None, 0) else None)
        said = _clean_line(task.get("error") or task.get("terminalSummary") or "")
        preview = " · ".join(p for p in (ended, said) if p) or None
    return {
        "id": task.get("id") or task.get("taskId"),
        "kind": _BACKGROUND_KINDS["exec"],
        "title": title,
        "status": task.get("status"),
        "startedAt": task.get("startedAt") or task.get("createdAt"),
        "endedAt": None if live else (task.get("endedAt") or task.get("updatedAt")),
        "preview": preview,
        "command": command or None,
    }


def _job_status(job: dict) -> str:
    state = job.get("state") or {}
    if state.get("runningAtMs"):
        return "running"
    last = state.get("lastRunStatus") or state.get("lastStatus")
    return {"ok": "completed", "error": "failed", "skipped": "skipped"}.get(last, "scheduled")


def _background_rows(tasks, agents, session_key: str, *, commands: dict) -> dict:
    """The Background section's data: only what belongs to this chat, whoever
    asks (ELI-175). None `tasks`: not readable. Automation runs are listed
    here; the automations themselves under Scheduled."""
    rows = []
    for t in tasks or []:
        if not _belongs_to(t, session_key) or (t.get("kind") or t.get("runtime")) not in _BACKGROUND_KINDS:
            continue
        rows.append(_task_row(t, commands))
    for a in agents or []:
        if a.get("state") != "launched":
            continue
        rows.append({
            "id": a["id"], "kind": "Agent", "title": a["title"],
            "status": "completed" if a.get("replyDone") else "running",
            "startedAt": a.get("startedAt"), "endedAt": None, "preview": None,
            "agent": a,
        })
    live = [r for r in rows if r["status"] in _LIVE_TASK_STATUSES]
    rest = sorted((r for r in rows if r["status"] not in _LIVE_TASK_STATUSES),
                  key=lambda r: r.get("startedAt") or 0, reverse=True)
    live.sort(key=lambda r: r.get("startedAt") or 0, reverse=True)
    return {
        "rows": live + rest[:_BACKGROUND_FINISHED_CAP],
        "total": len(rows),
        "tasksAvailable": tasks is not None,
    }


_TRAILING_UUID_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", re.IGNORECASE)


def _control_ui_session_url(base: str, session_key: str) -> str | None:
    """The session's Control UI page (ELI-141): `<base>/chat/<agentId>/<hex>`
    of the key's trailing UUID (OpenClaw docs/web/urls.md). Else None."""
    base = (base or "").strip().rstrip("/")
    parts = (session_key or "").split(":", 2)
    if not base.lower().startswith(("http://", "https://")) or len(parts) != 3 or parts[0] != "agent":
        return None
    m = _TRAILING_UUID_RE.search(parts[2])
    if not m or not parts[1]:
        return None
    return f"{base}/chat/{parts[1]}/{m.group(1).lower().replace('-', '')}"


def _render_drawer_open_js(task: dict) -> str:
    return _DRAWER_OPEN_JS_TEMPLATE.replace("__OPENCLAW_TASK__", _json_for_js(task))


def _render_drawer_error_js(message: str, task_key: str | None = None) -> str:
    """`task_key`: only the drawer showing that sub-agent takes it."""
    return (_DRAWER_ERROR_JS_TEMPLATE.replace("__OPENCLAW_ERROR_MESSAGE__", _json_for_js(message))
            .replace("__OPENCLAW_TASK_KEY__", _json_for_js(task_key)))


def _render_drawer_fill_js(data: dict) -> str:
    return _DRAWER_FILL_JS_TEMPLATE.replace("__OPENCLAW_STATUS_DATA__", _json_for_js(data))


# Bound on following sub-agent pushes, so a forgotten dialog cannot pin it.
_DIALOG_FOLLOW_MAX_S = 900
# Drawer refresh period. The page polls, so it stops with the drawer (ELI-155).
_SUBAGENT_POLL_INTERVAL_S = 2.5
# Background refresh period while a row runs: the Gateway pushes nothing when
# a background task ends (ELI-256).
_BACKGROUND_POLL_INTERVAL_S = 5


def _message_text_blocks(message: dict) -> list:
    content = message.get("content")
    if isinstance(content, str):
        return [content.strip()] if content.strip() else []
    return [b["text"].strip() for b in content or []
            if isinstance(b, dict) and b.get("type") == "text" and (b.get("text") or "").strip()]


def _spawn_message_text(message: dict) -> str | None:
    """A spawn message as the wrapped prompt, or None. From 2026.10.10
    `chat.history` shows the bare task and keeps the prompt in
    `__openclaw.modelPromptProjection.text` (ELI-164)."""
    if message.get("role") != "user":
        return None
    text = "\n".join(_message_text_blocks(message))
    if _is_spawn_message(text):
        return text
    meta = message.get("__openclaw") if isinstance(message.get("__openclaw"), dict) else {}
    projection = meta.get("modelPromptProjection") if isinstance(meta.get("modelPromptProjection"), dict) else {}
    prompt = projection.get("text")
    return prompt if _is_spawn_message(prompt) else None


def _spawn_task_of(messages: list) -> str | None:
    """The task from the child's spawn message, if the history still holds it."""
    for m in messages or []:
        wrapped = _spawn_message_text(m)
        if wrapped:
            return _subagent_task_text(wrapped)
    return None


# Wait for a /compact run: poll every _COMPACT_POLL_S seconds, give up after _COMPACT_DEADLINE_S
# (`openclaw sessions compact`'s own default RPC timeout).
_COMPACT_POLL_S = 1.5
# A compaction run is over at any of these row statuses: 2026.11.5 ends a stopped,
# timed-out or restart-cut run `killed`, `timeout` or `interrupted`; `cancelled`
# is an older Gateway's stop (ELI-512).
_COMPACT_ENDED_STATUSES = ("done", "failed", "cancelled", "killed", "timeout", "interrupted")
# A session row whose run is live, starting (`queued`) included.
_SESSION_LIVE_STATUSES = ("running", "queued")


def _session_row_live(row: dict) -> bool:
    """Whether a session row has a live run: 2026.11.5 reads `queued` while it starts one."""
    return row.get("hasActiveRun") is True or row.get("status") in _SESSION_LIVE_STATUSES
_COMPACT_DEADLINE_S = 180
_COMPACT_HISTORY_ROWS = 10
# The row can say "done" before the run's reply is in the history (2026.11.5 commits it after the run ends):
# wait this long for the reply before taking the run as compacted.
_COMPACT_REPLY_WAIT_S = 10


async def _compact_reply_in_history(conn, session_key: str, idempotency_key: str) -> str | None:
    """The compact run's own reply when it is in the session's history yet, else None
    (also when the read fails, so the caller polls again)."""
    try:
        history = await conn.send_request("chat.history", dict(sessionKey=session_key, limit=_COMPACT_HISTORY_ROWS),
                                          timeout=8)
    except Exception as ex:
        pipe_log(f"[status-action] compact reply read failed: {ex}")
        return None
    return _compact_reply((history or {}).get("messages"), idempotency_key)


# A /compact run always ends "done"; only its reply says whether it compacted.
_COMPACT_REFUSALS = ("Compaction failed", "Compaction unavailable")


def _compact_reply(messages: list, idempotency_key: str) -> str | None:
    """The compact run's own reply: the message with its idempotency key, else
    the first after the `/compact` turn."""
    def key_of(m):
        meta = m.get("__openclaw") if isinstance(m.get("__openclaw"), dict) else {}
        return m.get("idempotencyKey") or meta.get("idempotencyKey")

    after_ours = None
    for m in messages or []:
        if key_of(m) == f"{idempotency_key}:user":
            after_ours = True
        elif m.get("role") == "assistant" and (key_of(m) == idempotency_key or after_ours):
            return "\n".join(_message_text_blocks(m))
    return None


def _compact_refusal(reply: str | None) -> str | None:
    """The Gateway's reason when its reply says it did not compact, without
    the leading gear and the trailing context figures."""
    text = (reply or "").strip().removeprefix("⚙️").strip()
    head = text.split(" • ")[0].strip().rstrip(".")
    return head if head.startswith(_COMPACT_REFUSALS) else None


# The Gateway's largest history page (CHAT_HISTORY_MAX_ENTRIES), and byte
# budgets: the newest steps that fit, the rest behind "Show earlier steps".
_DRAWER_HISTORY_PAGE = 1000
_DRAWER_TEXT_MAX_CHARS = 50000
_DRAWER_RUN_BYTES = 512 * 1024
_DRAWER_RUN_BYTES_EARLIER = 4 * 1024 * 1024


async def _read_child_history(conn, child_key: str, budget: int, *, all_pages: bool) -> tuple[list, bool]:
    """The child's transcript, oldest first, and whether it is whole."""
    messages: list = []
    offset, size = 0, 0
    while True:
        params = dict(sessionKey=child_key, limit=_DRAWER_HISTORY_PAGE, maxChars=_DRAWER_TEXT_MAX_CHARS)
        if offset:
            params["offset"] = offset
        resp = await conn.send_request("chat.history", params, timeout=8) or {}
        page = resp.get("messages") or []
        messages = page + messages
        size += len(json.dumps(page))
        more = bool(resp.get("hasMore"))
        nxt = resp.get("nextOffset")
        if not (all_pages and more and page and size < budget and isinstance(nxt, int) and nxt > offset):
            return messages, not more
        offset = nxt


def _drawer_run_items(messages: list) -> list:
    """The child's run as the drawer's read-only chat, drawn as the chat's own
    rebuild draws it (`_history_renderer`)."""
    items: list = []
    stretch: list = []

    def flush():
        if not stretch:
            return
        renderer = _history_renderer(stretch)
        out = renderer.output
        results = {o.get("call_id"): _card_text(o) for o in out if o.get("type") == "function_call_output"}
        for o in out:
            if o.get("type") == "message":
                text = "".join(str(c.get("text") or "") for c in o.get("content") or [] if isinstance(c, dict)).strip()
                if text:
                    items.append({"kind": "text", "text": text})
            elif o.get("type") == "function_call":
                # A call item's own id is its call id; only its output carries `call_id`.
                items.append({"kind": "tool", "id": o.get("id"), "name": o.get("name") or "tool",
                              "args": o.get("arguments") or "", "result": results.get(o.get("id"))})
                if o.get("id") in renderer.truncated_results:
                    items[-1]["truncated"] = True
        stretch.clear()

    for m in messages or []:
        text = "\n".join(_message_text_blocks(m)) if m.get("role") == "user" else ""
        if not text:
            stretch.append(m)
            continue
        flush()
        if not _spawn_message_text(m):      # the task itself is the header's
            items.append({"kind": "user", "text": text})
    flush()
    return items


_RUN_TOOL_KIND = "tool"


def _cap_run_items(items: list, budget: int) -> tuple[list, int]:
    """The newest items that fit `budget` bytes, and how many did not. The
    last item always stays, cut to its end."""
    sizes = [len(json.dumps(i)) for i in items]
    total, dropped = sum(sizes), 0
    while total > budget and dropped < len(items) - 1:
        total -= sizes[dropped]
        dropped += 1
    kept = items[dropped:]
    if total > budget and kept:
        last = dict(kept[-1])
        field = "result" if last.get("kind") == _RUN_TOOL_KIND else "text"
        text = last.get(field) or ""
        room = max(0, len(text) - (total - budget) - 64)
        last[field] = "…" + text[len(text) - room:] if room else "…"
        if last.get("kind") == _RUN_TOOL_KIND:
            last["truncated"] = True
        kept = kept[:-1] + [last]
    return kept, dropped


_OWUI_SESSION_KEY_RE = re.compile(
    r"^agent:[^:]+:openwebui-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})-"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", re.IGNORECASE)


# An Open WebUI session's key on any agent: where a sub-agent's line of parents ends, a chat or a channel thread.
_OWUI_ROOT_KEY_RE = re.compile(r"agent:[^:]+:openwebui[-:]", re.IGNORECASE)
# The same, whole, for a chat: the user, then a saved chat or a temporary one, then the column's `-m<n>` if any.
_OWUI_CHAT_ROOT_KEY_RE = re.compile(
    rf"agent:[^:]+:openwebui-({_UUID_RE})-(?:{_UUID_RE}|(?:temporary|local):[^:]+(?::{_UUID_RE})?)(?:-m\d+)?",
    re.IGNORECASE)


async def _described_session(conn, key: str) -> dict:
    """The session's row, {} when the Gateway has none."""
    return ((await conn.send_request("sessions.describe", dict(key=key), timeout=8)) or {}).get("session") or {}


async def _own_session_row(conn, key: str, user_id) -> dict | None:
    """The session's row ({} when it is gone) when it is a chat of this user or descends from one, else None.
    The parents are the Gateway's own, or the child index's for a session it removed. Only the last one is judged
    by its key, which names the user the Pipe built it for. A failed read is None too."""
    if not isinstance(user_id, str) or not user_id:
        return None
    first, seen, at = None, set(), key
    try:
        while isinstance(at, str) and at and at.lower() not in seen:
            seen.add(at.lower())
            root = _OWUI_ROOT_KEY_RE.match(at)
            if root:
                chat = _OWUI_CHAT_ROOT_KEY_RE.fullmatch(at)
                if chat is None or chat.group(1).lower() != user_id.lower():
                    return None
                return first if first is not None else await _described_session(conn, at)
            row = await _described_session(conn, at)
            first = row if first is None else first
            at = (row.get("spawnedBy") or row.get("parentSessionKey") if row
                  else (_subagent_record(at) or {}).get("parent"))
    except Exception as ex:
        pipe_log(f"[status-action] subagent-detail: its parents could not be read: {ex}")
    return None


async def _drawer_parent(conn, session_row: dict, user_id) -> dict | None:
    """The header's "from" link: the Open WebUI chat or the parent sub-agent."""
    key = session_row.get("spawnedBy") or session_row.get("parentSessionKey")
    if not isinstance(key, str) or not key:
        return None
    m = _OWUI_SESSION_KEY_RE.match(key)
    if m:
        title = await _owui_chat_title(m.group(2), user_id) if user_id else None
        return {"title": title or "its chat", "chatId": m.group(2)}
    try:
        desc = await conn.send_request("sessions.describe", dict(key=key), timeout=5)
    except Exception as ex:
        pipe_log(f"[status-action] parent describe failed: {ex}")
        return None
    row = (desc or {}).get("session") or {}
    return {"title": (row.get("label") or row.get("displayName") or "").strip() or key, "childKey": key}


async def _previewed_task(conn, child_key: str, messages=None, whole=False) -> str | None:
    """The child's task from `sessions.preview`: 2026.10.5's `chat.history`
    shows the bare task with no spawn envelope to find it by. When the preview
    is the spawn preamble cut before its task (2026.12.15, ELI-441), the task is
    the first user message of a history read from its start."""
    try:
        resp = await conn.send_request("sessions.preview", dict(keys=[child_key], limit=20, maxChars=2000),
                                       timeout=5)
    except Exception as ex:
        pipe_log(f"[status-action] sessions.preview (drawer task) failed: {ex}")
        return None
    task = _subagent_task_texts(resp).get(child_key)
    if task is None and whole and child_key in _cut_spawn_keys(resp, {}):
        return _first_user_task(messages)
    return task


def _without_bare_task(items: list, task: str | None) -> list:
    """The items without a first user turn that repeats the header's task."""
    if task and items and items[0].get("kind") == "user" and items[0].get("text", "").strip() == task.strip():
        return items[1:]
    return items


async def _latest_preview(conn, child_key: str) -> str | None:
    """A running child's newest message as the list previews it: a claude-cli
    child's transcript is empty until it ends."""
    try:
        resp = await conn.send_request(
            "sessions.list", dict(search=child_key.rsplit(":", 1)[-1], limit=10, includeLastMessage=True), timeout=5)
    except Exception as ex:
        pipe_log(f"[status-action] latest preview failed: {ex}")
        return None
    row = next((r for r in (resp or {}).get("sessions") or [] if r.get("key") == child_key), {})
    preview = row.get("lastMessagePreview")
    return preview if isinstance(preview, str) and preview.strip() and not _is_spawn_message(preview) \
        and not _SUBAGENT_SPAWN_HEAD_RE.match(preview) else None


# The crab claw icon (ELI-231). A fixed gray stroke: Open WebUI draws it as an
# <img>, so currentColor never resolves, and inverts it 80% in dark mode.
ICON_URL = (
    "data:image/svg+xml;charset=utf-8,"
    "%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20viewBox='0%200%2024%2024'%20fill='none'%20"
    "stroke='%236b7280'%20stroke-width='1.6'%20stroke-linecap='round'%20stroke-linejoin='round'"
    "%3E%3Cpath%20d='M6.3%2014.6C4.6%2011.7%205.7%207.1%208.7%204.6C10.8%202.8%2013.4%202.3%2"
    "015.6%203.1C14.3%203.7%2013.4%204.4%2013%205.3L13.9%206.5L12%206.9C11.6%207.5%2011.3%208"
    ".1%2011.2%208.7C11.1%2011%2012.7%2012.9%2015.1%2012.7C16.4%2012.5%2017.3%2011.9%2017.8%2"
    "011.1L17.1%2010L18.6%209.7C18.6%209.2%2018.6%208.7%2018.5%208.2C20.5%2010.2%2020.6%2013."
    "4%2018.9%2015.8C17.1%2018.3%2014.2%2018.8%2011.6%2017.8C9.5%2017%207.5%2016.1%206.3%2014"
    ".6ZM7.8%2016L5.4%2019.6L9.1%2021.1L11%2017.6'/%3E%3C/svg%3E"
)


_STATUS_OPEN_MODE = "status"
_STATUS_BUNDLE_MODE = "preview-ui"
_STATUS_EXECUTE_EVENT = "execute"


class Action:
    class Valves(BaseModel):
        GATEWAY_URL: str = Field(
            default="localhost:18789",
            description="Copy this exactly from the Pipe's valves. Gateway as "
                        "host:port, e.g. 192.168.1.10:18789, or with a wss:// "
                        "prefix for a Gateway behind a TLS proxy. Used only "
                        "when this Action has to open its own connection "
                        "instead of reusing the Pipe's."
        )
        GATEWAY_TOKEN: str = Field(
            default="",
            description="Copy this exactly from the Pipe's valves. The value of "
                        "`gateway.auth.token` in your OpenClaw config. Used only "
                        "for the fallback connection."
        )
        DEVICE_IDENTITY: str = Field(
            default="",
            description="Copy this exactly from the Pipe's valves -- do not leave "
                        "it empty if the Pipe has one. It is what lets a fallback "
                        "connection be recognised as the same already-approved "
                        "device instead of raising a second pairing request."
        )
        STATE_DIR: str = Field(
            default="/data/openclaw-bridge",
            description="Copy this exactly from the Pipe's valves. It is how a "
                        "fallback connection finds the Pipe's persisted device "
                        "token on disk without re-pairing."
        )
        AGENT_ID: str = Field(
            default="main",
            description="Copy this exactly from the Pipe's valves -- the same "
                        "OpenClaw agent the Pipe routes chats to."
        )
        CONTROL_UI_URL: str = Field(
            default="",
            description="The address you open the OpenClaw Control UI at, e.g. "
                        "https://openclaw.example.com. When set, the Status "
                        "dialog and the sub-agent drawer link to the session in "
                        "it. Empty: no link."
        )

    def __init__(self):
        self.valves = self.Valves()
        self.icon_url = ICON_URL

    async def action(self, body: dict, __user__=None, __event_emitter__=None):
        """Dispatches on body["mode"]: absent or "status" (the toolbar click)
        opens the dialog; the other modes come from the dialog's own buttons.
        A mode-less click carrying `<!-- openclaw:taskId=... -->` (pre-ELI-100
        sub-agent messages) opens the sub-agent drawer instead."""
        mode = body.get("mode")
        if mode == _STATUS_BUNDLE_MODE:
            return {"code": _STATUS_BUNDLE, "digest": "__STATUS_SHA256__"}
        if mode == CHAT_INFO_MODE:   # one per chat opened: no log line, no dialog
            return await self._chat_info(body, __user__)
        # Native child tabs are not separate root sessions. The ordinary
        # Status controls (especially Compact) must not create one here.
        if _thread_chat(body.get("chat_id")):
            note = ui_text("thread_controls", ui_lang_of((__user__ or {}).get("id")))
            if __event_emitter__:
                if body.get("open_id"):
                    code = ("(()=>{const p=window.__openclawComposerBtn?.opening?.();"
                            f"if(p?.valid()&&p.id==={_json_for_js(body['open_id'])})p.close();"
                            "})();")
                    await __event_emitter__({"type": "execute", "data": {"code": code}})
                await __event_emitter__({"type": "notification", "data": {"type": "info", "content": note}})
            return {"status": "error", "detail": note}
        _log_request(mode or "status", body.get("dialogId"))
        if mode == "compact":
            return await self._run_compact(body, __user__, __event_emitter__)
        if mode == "subagent-detail":
            token = body.get("detailRequest")
            if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f-]{36}", token):
                token = None

            async def tagged(event):
                if event.get("type") == _STATUS_EXECUTE_EVENT:
                    data = event["data"]
                    data["code"] = "(()=>{const requestId=" + json.dumps(token) + ";" + data["code"] + "})();"
                return await __event_emitter__(event)

            return await self._run_subagent_detail(body, __user__, tagged)
        if mode == "status-closed":
            # The page's dialog was dismissed: its open request stops following.
            dialog = _dialog_of(body, (__user__ or {}).get("id") or "unknown")
            if dialog:
                _open_dialogs.pop(body["dialogId"], None)
                dialog["closed"].set()
            return {"status": "ok"}
        if mode == THINKING_DEFAULT_MODE:
            return await self._save_thinking_default(body, __user__)
        if mode == "subagent-rows":
            return await self._run_subagent_rows(body, __user__, __event_emitter__)
        if mode == "background-rows":
            return await self._run_background_rows(body, __user__, __event_emitter__)
        if mode == _SCHEDULED_ROWS_MODE:
            return await self._run_scheduled_rows(body, __user__, __event_emitter__)
        if mode and mode != _STATUS_OPEN_MODE:
            return {"status": "error", "detail": "Unknown action. Reload the tab."}
        if mode is None:
            marker = _SUBAGENT_TASK_ID_MARKER_RE.search(body.get("content") or "")
            if marker:
                async def marker_event(event):
                    # No dialog exists yet for a refused marker. Do not route
                    # its error to an unrelated drawer on the same page.
                    if event.get("type") == _STATUS_EXECUTE_EVENT and event["data"]["code"].startswith(
                            "window.__openclawStatus?.session?.drawerError("):
                        event = {"type": "notification", "data": {
                            "type": "error", "content": ui_text("status_task_error", ui_lang_of((__user__ or {}).get("id"))),
                        }}
                    return await __event_emitter__(event)

                return await self._run_subagent_detail(
                    {**body, "taskId": marker.group(1)}, __user__, marker_event,
                )
        try:
            return await self._run_status(body, __user__, __event_emitter__)
        finally:
            # Every status run redelivers the composer Status button, last so
            # it never delays the dialog. The Action is global, so only for
            # chats on the Pipe's model.
            model = body.get("model")
            ours = isinstance(model, str) and model.startswith(_COMPOSER_DEFAULT_MODEL_PREFIX)
            await _emit_composer_button(
                __event_emitter__,
                session_id=body.get("session_id"),
                chat_id=body.get("chat_id") if ours else None,
                chat_model=model if ours else None,
            )

    async def _chat_info(self, body: dict, __user__):
        """The composer script's lookup (ELI-628): the chat's model ids and the message the dialog targets, read here
        where the chat is, instead of the page downloading it whole. Only the user's own chat."""
        user_id = (__user__ or {}).get("id")
        chat_id = body.get("chat_id")
        chat = await _load_owui_chat(chat_id, user_id) if user_id and isinstance(chat_id, str) and chat_id else None
        if chat is None:
            return {"status": "error", "detail": "no such chat"}
        return _composer_chat_info(chat)

    async def _gateway_thinking(self, body: dict, __user__, describe=None) -> dict:
        """The chat's effective model and the thinking levels the Gateway advertises for it (ELI-652):
        `{"model", "levels", "state"}`. The model is the chat's own Pipe model, else the session's current one
        (sessions.describe); its levels are that model's `models.list` `thinkingLevels` ids, in the Gateway's
        order. `state`: THINKING_ADVERTISED, THINKING_EMPTY (the model offers none), THINKING_UNLISTED (the
        row has no such field, or the model is not known) or THINKING_UNAVAILABLE (the Gateway did not answer).
        `describe`: an awaitable of the dialog's own sessions.describe, so an open asks for it once.
        Read only: nothing is written."""
        user_id = (__user__ or {}).get("id")
        chat_id = body.get("chat_id")
        model_key = preset_model_key(await resolve_base_model(body.get("model")))
        try:
            conn, _source = await _get_action_connection(lambda: self.valves)
            session_key = (_owui_session_key(self.valves.AGENT_ID, user_id, chat_id)
                           if user_id and isinstance(chat_id, str) and chat_id else None)
            if model_key is None and session_key:
                try:
                    desc = await (describe if describe is not None else conn.send_request(
                        "sessions.describe", {"key": session_key}, timeout=_THINKING_READ_TIMEOUT_S))
                    model_key = _session_model_key((desc or {}).get("session"))
                except Exception as ex:
                    pipe_log(f"[status-action] thinking: no session model: {ex}")
            params = {"view": _THINKING_CATALOG_VIEW}
            if session_key:
                params = {"sessionKey": session_key, **params}
            catalog = await conn.send_request("models.list", params, timeout=_THINKING_READ_TIMEOUT_S)
        except Exception as ex:
            pipe_log(f"[status-action] thinking: could not read the Gateway's levels: {ex}")
            return {"model": model_key, "levels": [], "state": THINKING_UNAVAILABLE}
        row = _catalog_row((catalog or {}).get("models"), model_key) if model_key else None
        levels = _thinking_level_ids(row)
        if levels is None:
            return {"model": model_key, "levels": [], "state": THINKING_UNLISTED}
        return {"model": model_key, "levels": levels, "state": THINKING_ADVERTISED if levels else THINKING_EMPTY}

    async def _save_thinking_default(self, body: dict, __user__):
        """The dialog's Thinking level, saved in the user's own settings (thinking.py): UNSET (inherit), or a
        level the Gateway advertises for the chat's model right now, read again for this save."""
        level = body.get("level")
        if not isinstance(level, str) or not level:
            return {"status": "error", "detail": "not a thinking level"}
        user_id = (__user__ or {}).get("id")
        if not user_id:
            return {"status": "error", "detail": "no user"}
        if level != UNSET:
            offered = await self._gateway_thinking(body, __user__)
            if offered["state"] == THINKING_UNAVAILABLE:
                return {"status": "error",
                        "detail": "could not read this model's thinking levels from the Gateway, try again"}
            if level not in offered["levels"]:
                return {"status": "error", "detail": f"{offered['model'] or 'this model'} does not offer "
                                                     f"thinking level {level!r}"}
        try:
            await write_prefs(user_id, await resolve_function_id(body.get("model")), {THINKING_PREF: level})
        except Exception as ex:
            pipe_log(f"[status-action] could not save the thinking level: {ex}")
            return {"status": "error", "detail": "could not save it, try again"}
        return {"status": "ok", "level": level}

    async def _fill_thinking(self, body: dict, __user__, emit, describe=None) -> None:
        """The Thinking level section: inherit, then the levels the Gateway advertises for the chat's model,
        and the user's saved one, marked when the model does not offer it (it is kept, never converted)."""
        try:
            fid = await resolve_function_id(body.get("model"))
            current = await thinking_default_of(__user__ or {}, fid)
            offered = await self._gateway_thinking(body, __user__, describe)
            levels = [UNSET] + offered["levels"]
            await emit(_render_thinking_fill_js({
                **offered, "levels": levels, "current": current, "unsupported": current not in levels}))
        except Exception as ex:
            pipe_log(f"[status-action] thinking level failed: {ex}")
            await emit(_render_section_error_js("thinking", f"Could not read your thinking level: {ex}"))

    async def _run_status(self, body: dict, __user__, __event_emitter__, *, show_loading=True, notice=None, initial_task=None):
        """Open the dialog with every section's title, then fill each section
        when its own data is in (ELI-163). All sources are requested at once;
        sub-agent transcripts wait for the section to open."""
        chat_id = body.get("chat_id")
        user_id = (__user__ or {}).get("id") or "unknown"

        if not chat_id:
            await __event_emitter__({
                "type": "notification",
                "data": {"type": "error", "content": "OpenClaw status: no chat_id on this message"},
            })
            return {"status": "error", "detail": "missing chat_id"}

        session_key = _owui_session_key(self.valves.AGENT_ID, user_id, chat_id)
        # A refresh after a compact replaces the open's reads.
        previous = _dialog_of(body, user_id)
        if previous:
            _open_dialogs.pop(body["dialogId"], None)
            previous["closed"].set()
        dialog_id, dialog = _dialog_open(user_id, session_key)

        emit = _dialog_emitter(__event_emitter__, dialog_id)

        async def emit_raw(code):
            await __event_emitter__({"type": "execute", "data": {"code": code}})

        if show_loading:
            identity = {
                "chatId": chat_id,
                "messageId": body.get("id"),
                "sessionId": body.get("session_id"),
                "owuiModel": body.get("model"),
                "dialogId": dialog_id,
                "pageId": body.get("page_id"),
                "openId": body.get("open_id"),
                "controlUiUrl": _control_ui_session_url(self.valves.CONTROL_UI_URL, session_key),
                "subagentPollMs": int(_SUBAGENT_POLL_INTERVAL_S * 1000),
                "backgroundPollMs": int(_BACKGROUND_POLL_INTERVAL_S * 1000),
            }
            if initial_task:
                identity["initialTask"] = {
                    "id": initial_task, "childSessionKey": initial_task,
                    "controlUiUrl": _control_ui_session_url(self.valves.CONTROL_UI_URL, initial_task),
                }
            await emit_raw(_render_modal_open_js(identity))
        else:
            # Post-compact refresh: put the sections back first (named by the
            # dialog it replaces: the page still shows that one).
            await emit_raw(_for_dialog(
                _RESET_SECTIONS_JS.replace("__OPENCLAW_DIALOG_ID__", _json_for_js(dialog_id)),
                body.get("dialogId")))

        # The Thinking section names the session's model from this open's own describe, once it is asked for.
        describe_shared = _shared_describe_future()
        thinking_ready = asyncio.ensure_future(self._fill_thinking(body, __user__, emit, describe_shared))

        # Open WebUI only, so this section fills even with no Gateway.
        chat_task = asyncio.ensure_future(_load_owui_recent(chat_id, user_id))

        async def fill_agents():
            chat = await chat_task
            agents = _agent_call_rows(chat)
            await emit(_render_agents_fill_js({
                "agents": agents[:_SUBAGENT_LIST_CAP], "total": len(agents),
                "recent": _RECENT_MESSAGES if (chat or {}).get("truncated") else None,
                "fetchedAt": int(time.time() * 1000), "error": None,
            }))

        agents_ready = asyncio.ensure_future(fill_agents())

        try:
            conn, source = await _get_action_connection(lambda: self.valves)
        except asyncio.CancelledError:
            # The open was cancelled before its describe was asked for: the Thinking section must not wait on it.
            describe_shared.cancel()
            raise
        except Exception as ex:
            pipe_log(f"[status-action] connect failed: {ex}")
            describe_shared.set_exception(ex)
            for section in _GATEWAY_SECTIONS:
                await emit(_render_section_error_js(section, f"Could not connect: {ex}"))
            await asyncio.gather(agents_ready, thinking_ready, return_exceptions=True)
            return {"status": "error", "detail": str(ex)}

        # Followed while the chat runs (ELI-260); taken before the reads they guard.
        def chat_events():
            return [conn.session_change_event(session_key), conn.session_child_event(session_key)]
        watched = chat_events()

        # Every source at once; each section awaits only its own.
        desc_task = asyncio.ensure_future(
            conn.send_request("sessions.describe", dict(key=session_key), timeout=5))
        desc_task.add_done_callback(lambda task: _relay_outcome(task, describe_shared))
        usage_task = asyncio.ensure_future(conn.send_request("usage.status", {}, timeout=5))
        # `spawnedBy` gives current children (ELI-152), the child index the
        # rest. With each child's last message, as refills read it: the
        # transcript read differs, so the row would change in place (ELI-264).
        current_task = asyncio.ensure_future(conn.send_request(
            "sessions.list", dict(spawnedBy=session_key, limit=50, includeLastMessage=True), timeout=5))
        seed_task = None if _subagent_index_seeded() else asyncio.ensure_future(
            _list_all_sessions(conn))
        tasks_task = asyncio.ensure_future(_read_background_tasks(conn, session_key))
        jobs_task = asyncio.ensure_future(_read_scheduled(conn, session_key))

        def list_children():
            return conn.send_request(
                "sessions.list", dict(spawnedBy=session_key, limit=50, includeLastMessage=True), timeout=5,
            )

        async def fill_context(described=None):
            """Also returns provider/session_row for fill_limits."""
            try:
                desc = await (described or desc_task)
            except Exception as ex:
                pipe_log(f"[status-action] sessions.describe failed: {ex}")
                await emit(_render_context_fill_js({"error": f"Could not fetch context: {ex}"}))
                return None, {}

            session_row = (desc or {}).get("session") or {}
            provider = session_row.get("modelProvider") or "?"

            context_tokens = session_row.get("contextTokens")
            total_tokens = session_row.get("totalTokens")
            if context_tokens and total_tokens is None:
                # OpenClaw 2026.10.10 writes no totals after a session's first
                # run (ELI-223): use the newest call's own usage.
                try:
                    history = await conn.send_request(
                        "chat.history", dict(sessionKey=session_key, limit=20), timeout=5)
                    total_tokens = _history_latest_prompt_tokens(history)
                except Exception as ex:
                    pipe_log(f"[status-action] chat.history for the context failed: {ex}")
            context_data = None
            if context_tokens and total_tokens is not None:
                context_data = {
                    "usedTokens": _fmt_tokens(total_tokens),
                    "totalTokens": _fmt_tokens(context_tokens),
                    "pct": round(total_tokens / context_tokens * 100, 1),
                }

            goal_data = None
            goal = session_row.get("goal")
            if goal:
                goal_line = _format_goal_line(goal)
                if goal_line:
                    tokens_used = goal.get("tokensUsed")
                    budget = goal.get("tokenBudget")
                    goal_pct = (
                        round(tokens_used / budget * 100, 1)
                        if (tokens_used is not None and budget) else None
                    )
                    goal_data = {"line": goal_line, "pct": goal_pct}

            await emit(_render_context_fill_js({
                "provider": provider,
                "model": session_row.get("model") or "",
                "context": context_data,
                "goal": goal_data,
                "notice": notice,
                "source": source,
                "fetchedAt": int(time.time() * 1000),
                "error": None,
            }))
            return provider, session_row

        # The limits fill last shown: its "in progress" note follows the run (ELI-512).
        limits_shown: dict = {}

        async def fill_limits():
            provider, session_row = await context_ready
            if provider is None:
                await emit(_render_limits_fill_js(
                    {"error": "Could not tell which provider this chat uses (its context did not load)."}))
                return
            try:
                usage = await usage_task
            except Exception as ex:
                pipe_log(f"[status-action] usage.status failed: {ex}")
                await emit(_render_limits_fill_js({"error": f"Could not fetch rate limits: {ex}"}))
                return

            windows_data = _limits_windows_for(usage, provider)
            if not windows_data and provider == "anthropic":
                windows_data = await _claude_cli_usage_windows(conn)

            limits_shown.update({
                "provider": provider,
                "windows": windows_data,
                "entry": None if windows_data else _limits_entry_for(usage, provider),
                # A live run is when usage.status can report zero windows.
                "sessionActive": _session_row_live(session_row),
                "source": source,
                "fetchedAt": int(time.time() * 1000),
                "error": None,
            })
            await emit(_render_limits_fill_js(limits_shown))

        async def refill_limits_activity(session_row):
            """The limits note again once the run started or ended."""
            live = _session_row_live(session_row)
            if limits_shown and limits_shown["sessionActive"] != live:
                limits_shown["sessionActive"] = live
                await emit(_render_limits_fill_js(limits_shown))

        async def fill_background():
            await emit(_render_background_fill_js(
                await _background_data(tasks_task, chat_task, session_key, source)))

        async def fill_scheduled():
            await emit(_render_scheduled_fill_js(
                await _scheduled_data(conn, jobs_task, session_key, user_id, source)))

        children_seen, task_texts, latest = {}, {}, {}
        untitled: list = []
        # A claude-cli child's messages reach its transcript after its run
        # settles (ELI-262), so track who still owes them.
        ran, landed, finishing = set(), set(), []

        async def read_transcripts(keys, again=(), fresh=()):
            """Task and newest message of each child not read yet, or to read again."""
            unread = [k for k in keys if k not in task_texts or k in fresh
                      or (k in again and task_texts[k] is None)]
            if not unread:
                return
            try:
                previews = await conn.send_request(
                    "sessions.preview", dict(keys=unread, limit=20, maxChars=2000), timeout=5,
                )
            except Exception as ex:
                # Titles fall back to the spawn label; the rows still render.
                pipe_log(f"[status-action] sessions.preview (children) failed: {ex}")
                return
            texts, newest = _subagent_previews(previews)
            texts.update(await _cut_spawn_tasks(conn, previews, texts))
            task_texts.update({k: None for k in unread})
            task_texts.update(texts)
            latest.update({k: newest.get(k) for k in unread})

        async def read_children():
            """The current children plus each indexed child they lack. A failed
            list still shows the indexed ones."""
            known = _subagent_children(session_key)
            error = None
            try:
                current = [r for r in ((await current_task) or {}).get("sessions") or []
                           if _is_child_of(r, session_key)]
            except Exception as ex:
                error, current = ex, []
            rows = {r["key"]: r for r in current}
            stale = [k for k, snap in known.items() if k not in rows and not _subagent_final(snap)][:_SUBAGENT_LIST_CAP]
            looked = await asyncio.gather(*(_lookup_child(conn, k) for k in stale))
            found = [r for r in looked if r]
            # A recorded child no lookup finds is gone: its row comes from its
            # run (ELI-276). Not when the list itself failed.
            runs = _subagent_runs(session_key)
            gone = [] if error is not None else await asyncio.gather(*(
                _ended_child_row(conn, session_key, k, runs.get(k) or {})
                for k, r in zip(stale, looked) if not r))
            rows.update({r["key"]: r for r in [*found, *gone]})
            rows.update({k: snap for k, snap in known.items() if k not in rows and snap})
            if current or found or gone:
                _subagent_remember(session_key, rows=current + found + gone,
                                   runs={r["key"]: {"error": r["runError"]} for r in gone if r.get("runError")})
            if error is not None and not rows:
                raise error
            return {"sessions": list(rows.values())}

        async def seeded_children():
            """The seed's children of this chat the section lacks."""
            everything = (await seed_task) or {}
            _subagent_index_mark_seeded(everything.get("sessions") or [])
            return {"sessions": [snap for k, snap in _subagent_children(session_key).items()
                                 if snap and k not in children_seen]}

        def subagent_rows(shown):
            # Until the spawn message is in the transcript, the spawn call's
            # task titles it (ELI-178).
            spawned = _subagent_tasks(session_key)
            return [{**_subagent_row(r, task_texts.get(r["key"]) or spawned.get(r["key"]),
                                     latest.get(r["key"])),
                     "controlUiUrl": _control_ui_session_url(self.valves.CONTROL_UI_URL, r["key"])}
                    for r in shown]

        async def fill_subagents(children, *, at_open=False):
            """Fill the Subagents section with every child (ELI-152), newest
            first, capped. A row carries what the drawer needs to paint its
            header at once. Returns the keys still running."""
            try:
                children_resp = await children
            except Exception as ex:
                pipe_log(f"[status-action] sessions.list (children) failed: {ex}")
                await emit(_render_subagents_fill_js({"error": f"Could not fetch subagents: {ex}"}))
                return []
            previous_keys = set(children_seen)
            runs = _subagent_runs(session_key)
            for r in (children_resp or {}).get("sessions") or []:
                if _is_child_of(r, session_key):
                    run_error = (runs.get(r["key"]) or {}).get("error")
                    children_seen[r["key"]] = {**r, "runError": run_error} if run_error else r
            shown = sorted(children_seen.values(), key=_subagent_started, reverse=True)[:_SUBAGENT_LIST_CAP]
            running = [r["key"] for r in shown if _subagent_status(r.get("status")) in _LIVE_SUBAGENT_STATUSES]
            # Folded at the open, the section reads no transcripts until the
            # reader taps it (ELI-260/262, ELI-266).
            pending = ((at_open or dialog["pending"]) and not dialog["tapped"]
                       and not running and bool(shown))
            dialog["pending"] = pending
            # Read a running child's transcript again until its spawn message
            # titles it.
            spawned = _subagent_tasks(session_key)
            want = [r["key"] for r in shown if r["key"] in running and not (r.get("label") or "").strip()
                    and not spawned.get(r["key"])]
            waiting = [r["key"] for r in shown if r["key"] in ran and r["key"] not in landed
                       and _subagent_status(r.get("status")) == "completed"]
            if not pending:
                await read_transcripts([r["key"] for r in shown], again=want, fresh=waiting)
            untitled[:] = [k for k in want if not task_texts.get(k)]
            tasks = subagent_rows(shown)
            landed.update(t["id"] for t in tasks if t["id"] in waiting and t["terminalSummary"])
            finishing[:] = [k for k in waiting if k not in landed]
            ran.update(running)
            dialog["rows"], dialog["total"] = shown, len(children_seen)
            # Skip a refill that matches what the page has: it would undo a
            # failed tap's Retry or the tap's rows (ELI-268).
            sent = {"tasks": tasks, "total": len(children_seen), "pending": pending}
            new = set() if at_open else children_seen.keys() - previous_keys
            if await _status_thread_coverage(conn, user_id, chat_id, children_seen, new):
                sent["allThreaded"] = True
            if sent == dialog["subagents_sent"]:
                return running
            dialog["subagents_sent"] = sent
            await emit(_render_subagents_fill_js({
                **sent, "source": source, "fetchedAt": int(time.time() * 1000), "error": None,
            }))
            return running

        context_ready = asyncio.ensure_future(fill_context())
        limits_ready = asyncio.ensure_future(fill_limits())
        background_ready = asyncio.ensure_future(fill_background())
        subagents_ready = asyncio.ensure_future(fill_subagents(read_children(), at_open=True))
        scheduled_ready = asyncio.ensure_future(fill_scheduled())

        results = await asyncio.gather(context_ready, limits_ready, background_ready, subagents_ready,
                                       agents_ready, scheduled_ready, thinking_ready,
                                       return_exceptions=True)
        for name, result in zip(("context", "limits", "background", "subagents", "agents", "scheduled"), results):
            if isinstance(result, BaseException):
                pipe_log(f"[status-action] {name} section failed: {result!r}")
                await emit(_render_section_error_js(name, f"Could not load this section: {result}"))
        listed = results[3] if isinstance(results[3], list) else []

        pipe_log(f"[status-action] status dialog filled ({source})")

        if seed_task is not None:
            try:
                before = len(children_seen)
                more = await seeded_children()
                if more["sessions"] and not dialog["closed"].is_set():
                    seen_running = await fill_subagents(_resolved(more))
                    listed = seen_running if len(children_seen) > before else listed
            except Exception as ex:
                pipe_log(f"[status-action] child index seed failed: {ex}")

        # Hold the request open and refill on each pushed change to a listed
        # child (ELI-127), a title arriving (ELI-253) or a new child (ELI-260),
        # until none runs, the dialog closes or the bound passes. Each event is
        # taken before the read it guards.
        deadline = time.time() + _DIALOG_FOLLOW_MAX_S
        closed = dialog["closed"]
        subscribed = set()
        # Or the Pipe streams a reply whose chat.send has not started a run yet (ELI-260).
        running = _running_row(desc_task) or conn.has_reply(session_key)
        refill = bool(listed)   # their events are taken only below
        while not closed.is_set():
            appending = untitled + finishing
            for k in [k for k in appending if k not in subscribed]:
                subscribed.add(k)
                await conn.ensure_message_subscription(k)
            changes = watched + [conn.session_change_event(k) for k in listed]
            changes += [conn.session_message_event(k) for k in appending]
            if refill:
                following = listed
                listed = await fill_subagents(list_children())
                if set(listed) - set(following) or set(finishing) - set(appending):
                    continue    # a new child, or one to finish: take its event first
            if not listed and not running and not finishing:
                break
            waits = [asyncio.ensure_future(ev.wait()) for ev in changes]
            waits.append(asyncio.ensure_future(closed.wait()))
            try:
                done, _pending = await asyncio.wait(
                    waits, timeout=max(deadline - time.time(), 0), return_when=asyncio.FIRST_COMPLETED)
            finally:
                for w in waits:
                    w.cancel()
            if not done or closed.is_set():
                break
            # Read the chat again: a dialog opened right after a send had no
            # context yet (ELI-262).
            watched = chat_events()
            described = asyncio.ensure_future(
                conn.send_request("sessions.describe", dict(key=session_key), timeout=5))
            await asyncio.wait([described])
            if described.exception() is None:
                _provider, session_row = await fill_context(described)
                await refill_limits_activity(session_row)
            else:
                pipe_log(f"[status-action] sessions.describe (follow) failed: {described.exception()}")
            running = _running_row(described) or conn.has_reply(session_key)
            refill = True
        return {"status": "ok"}

    async def _run_subagent_rows(self, body: dict, __user__, __event_emitter__):
        """A folded Subagents section opened (ELI-163): read the open's listed
        children's transcripts and refill."""
        user_id = (__user__ or {}).get("id") or "unknown"
        dialog = _dialog_of(body, user_id)

        emit = _dialog_emitter(__event_emitter__, body.get("dialogId"))

        if dialog is None:
            await emit(_render_subagents_fill_js({"error": "This dialog is out of date: open it again."}))
            return {"status": "error", "detail": "unknown dialog"}
        dialog["tapped"] = True
        rows = dialog["rows"]
        try:
            conn, source = await _get_action_connection(lambda: self.valves)
            previews = await conn.send_request(
                "sessions.preview", dict(keys=[r["key"] for r in rows], limit=20, maxChars=2000), timeout=5)
        except Exception as ex:
            pipe_log(f"[status-action] sessions.preview (fold) failed: {ex}")
            previews, source = None, "action-own"
        texts, newest = _subagent_previews(previews)
        if previews is not None:
            texts.update(await _cut_spawn_tasks(conn, previews, texts))
        spawned = _subagent_tasks(dialog["session"])
        sent = {"tasks": [{**_subagent_row(r, texts.get(r["key"]) or spawned.get(r["key"]), newest.get(r["key"])),
                           "controlUiUrl": _control_ui_session_url(self.valves.CONTROL_UI_URL, r["key"])}
                          for r in rows],
                "total": dialog["total"], "pending": False}
        dialog["subagents_sent"] = sent
        await emit(_render_subagents_fill_js({
            **sent, "source": source, "fetchedAt": int(time.time() * 1000), "error": None,
        }))
        return {"status": "ok"}

    async def _run_background_rows(self, body: dict, __user__, __event_emitter__):
        """The Background section again (ELI-256): the page polls while a row
        runs, since the Gateway pushes nothing when a task ends."""
        chat_id = body.get("chat_id")
        user_id = (__user__ or {}).get("id") or "unknown"

        emit = _dialog_emitter(__event_emitter__, body.get("dialogId"))

        if not chat_id:
            return {"status": "error", "detail": "missing chat_id"}
        session_key = _owui_session_key(self.valves.AGENT_ID, user_id, chat_id)
        chat_task = asyncio.ensure_future(_load_owui_recent(chat_id, user_id))
        try:
            conn, source = await _get_action_connection(lambda: self.valves)
        except Exception as ex:
            # The page keeps its rows and asks again (ELI-261).
            pipe_log(f"[status-action] background-rows connect failed: {ex}")
            chat_task.cancel()
            return {"status": "error", "detail": str(ex)}
        data = await _background_data(
            asyncio.ensure_future(_read_background_tasks(conn, session_key)), chat_task, session_key, source)
        # A failed refill keeps the rows shown (ELI-261).
        await emit(_render_background_fill_js({**data, "refill": True}))
        return {"status": "ok"}

    async def _run_scheduled_rows(self, body: dict, __user__, __event_emitter__):
        """The Scheduled section's follow: the page asks once per fill; this
        waits for the Gateway's `cron` event past the revision the page shows
        (or a socket gap), then reads and fills again. No timer: nothing is
        read until something changed. It ends without a fill when the dialog
        closes or its follow bound passes, and the page then stops asking."""
        user_id = (__user__ or {}).get("id") or "unknown"
        dialog = _dialog_of(body, user_id)

        emit = _dialog_emitter(__event_emitter__, body.get("dialogId"))

        if dialog is None:
            # Another worker's dialog, or one this worker forgot: say so.
            await emit(_render_section_error_js("scheduled", "This dialog is out of date: open it again."))
            return {"status": "error", "detail": "unknown dialog"}
        session_key = dialog["session"]
        # One follow per dialog: a newer ask (a second page showing the same
        # dialog, a retry) ends this one without a fill, so parked asks never
        # pile up, and fills cannot multiply with the pages (ELI-600).
        if dialog["sched_stop"] is not None:
            dialog["sched_stop"].set()
        superseded = dialog["sched_stop"] = asyncio.Event()

        def ended() -> bool:
            return dialog["closed"].is_set() or superseded.is_set() or time.time() >= dialog["expires"]

        # Every wait here is on an event: a `cron` event, the connection's
        # reconnect (hello) or close, the dialog's close, or its follow bound.
        waited = False
        stale = False
        while True:
            if ended():
                return {"status": "ok"}
            known = _known_action_connection()
            back = known.cron_event() if known is not None else None
            try:
                conn, source = await _get_action_connection(lambda: self.valves)
            except Exception as ex:
                pipe_log(f"[status-action] scheduled-rows connect failed: {ex}")
                if back is None:
                    return {"status": "error", "detail": str(ex)}
                if not stale:
                    stale = True
                    await emit(_render_scheduled_stale_js())
                if not await _changed_or_ended(back, dialog, superseded):
                    return {"status": "ok"}
                continue
            # Compared and taken with no await between: a change after it sets the event.
            if not waited and not stale and body.get("revision") == _cron_token(conn):
                waited = True
                if not await _changed_or_ended(conn.cron_event(), dialog, superseded):
                    return {"status": "ok"}
                continue        # read through a live connection: this one may have closed
            break
        data = await _scheduled_data(conn, asyncio.ensure_future(_read_scheduled(conn, session_key)),
                                     session_key, user_id, source)
        if ended():
            return {"status": "ok"}
        await emit(_render_scheduled_fill_js(data))
        return {"status": "ok"}

    async def _run_compact(self, body: dict, __user__, __event_emitter__):
        """Send /compact and poll until done, then refresh the dialog.

        chat.send, not sessions.compact: that RPC rejects webchat-classified
        connections (rejectWebchatSessionMutation), as the Pipe's is. The
        "/compact" text so becomes a turn in the stored transcript, accepted.
        """
        chat_id = body.get("chat_id")
        user_id = (__user__ or {}).get("id") or "unknown"

        emit = _dialog_emitter(__event_emitter__, body.get("dialogId"))
        if not chat_id:
            await emit(_render_compact_error_js("Missing chat_id"))
            return {"status": "error", "detail": "missing chat_id"}

        session_key = _owui_session_key(self.valves.AGENT_ID, user_id, chat_id)

        try:
            conn, source = await _get_action_connection(lambda: self.valves)
        except Exception as ex:
            await emit(_render_compact_error_js(f"Could not connect: {ex}"))
            return {"status": "error", "detail": str(ex)}

        if conn.active_run_id_for_session(session_key):
            await emit(_render_compact_error_js(
                "A response is currently in progress -- wait for it to "
                "finish before compacting."
            ))
            return {"status": "error", "detail": "session busy"}

        # Only the page showing the dialog Compact was pressed in: another
        # page's dialog of the same chat is not reset, so it must not be cleared.
        await emit(_MODAL_COMPACTING_JS)

        idempotency_key = f"{ACTION_RUN_PREFIX}compact-{chat_id}-{time.time()}"
        try:
            compact_params = _owui_chat_send_params(
                session_key=session_key,
                message="/compact",
                # ACTION_RUN_PREFIX: the turn path never gives this run a message.
                idempotency_key=idempotency_key,
                owui_chat_id=chat_id,
                owui_user_id=user_id,
            )
            # Never deliver this run to other channels (as send_stop does).
            compact_params["deliver"] = False
            send_resp = await _run_request(conn, RUN_SEND, compact_params, timeout=30)
        except Exception as ex:
            pipe_log(f"[status-action] compact chat.send failed: {ex}")
            await emit(_render_compact_error_js(f"Could not start compact: {ex}"))
            return {"status": "error", "detail": str(ex)}

        pipe_log(f"[status-action] compact started, runId={send_resp.get('runId')}")

        deadline = time.time() + _COMPACT_DEADLINE_S
        status = None
        observed_reply = None
        while time.time() < deadline:
            await asyncio.sleep(_COMPACT_POLL_S)
            try:
                desc = await conn.send_request("sessions.describe", dict(key=session_key), timeout=8)
            except Exception as ex:
                pipe_log(f"[status-action] compact poll failed: {ex}")
                continue
            row = (desc or {}).get("session") or {}
            status = row.get("status")
            if status in _COMPACT_ENDED_STATUSES:
                break
            # From 2026.11.5 a compaction clears the row's run fields, so its status never says "done":
            # the run is over when its own reply is in the history and no run is active.
            if not status and row.get("hasActiveRun") is False:
                observed_reply = await _compact_reply_in_history(conn, session_key, idempotency_key)
                if observed_reply is not None:
                    status = "done"
                    break

        if status not in _COMPACT_ENDED_STATUSES:
            await emit(_render_compact_error_js(
                "Compact timed out -- it may still finish in the background."
            ))
            return {"status": "error", "detail": "timeout"}

        if status != "done":
            await emit(_render_compact_error_js(f"Compact {status}."))
            return {"status": "error", "detail": status}

        # The run is done either way; its reply says whether it compacted (ELI-209).
        # The reply that ended the poll is the one classified: a second read could fail and drop the notice.
        reply = observed_reply
        reply_deadline = time.time() + _COMPACT_REPLY_WAIT_S
        while reply is None:
            reply = await _compact_reply_in_history(conn, session_key, idempotency_key)
            if reply is None and time.time() < reply_deadline:
                await asyncio.sleep(_COMPACT_POLL_S)
            elif reply is None:
                break
        refusal = _compact_refusal(reply)
        if refusal:
            pipe_log(f"[status-action] compact refused: {refusal}")
            await self._run_status(body, __user__, __event_emitter__, show_loading=False, notice=refusal)
            return {"status": "error", "detail": refusal}

        pipe_log("[status-action] compact done, refreshing status")
        return await self._run_status(body, __user__, __event_emitter__, show_loading=False)

    async def _run_subagent_detail(self, body: dict, __user__, __event_emitter__):
        """Fill the sub-agent drawer once. The page polls every
        _SUBAGENT_POLL_INTERVAL_S while it runs, so nothing outlives a closed
        drawer (ELI-155). Without `opened`, the drawer is opened from here."""
        task_id = body.get("taskId")
        if not task_id or not isinstance(task_id, str):
            await __event_emitter__({"type": "execute", "data": {
                "code": _render_drawer_error_js("Missing taskId")
            }})
            return {"status": "error", "detail": "missing taskId"}

        if body.get("mode") and not body.get("opened"):
            await __event_emitter__({"type": "execute", "data": {"code": _render_drawer_open_js({
                "id": task_id, "childSessionKey": task_id, "title": body.get("taskTitle"),
                "status": body.get("taskStatus"),
                "controlUiUrl": _control_ui_session_url(self.valves.CONTROL_UI_URL, task_id),
            })}})

        if not task_id.startswith("agent:"):
            # A pre-ELI-100 Tasks API id; only the removed tasks.get resolved it.
            await __event_emitter__({"type": "execute", "data": {
                "code": _render_drawer_error_js("This sub-agent's details are no longer available.")
            }})
            return {"status": "error", "detail": "legacy task id"}

        try:
            conn, source = await _get_action_connection(lambda: self.valves)
        except Exception as ex:
            pipe_log(f"[status-action] subagent-detail connect failed: {ex}")
            await __event_emitter__({"type": "execute", "data": {
                "code": _render_drawer_error_js(f"Could not connect: {ex}", task_id)
            }})
            return {"status": "error", "detail": str(ex)}

        user_id = (__user__ or {}).get("id") if isinstance(__user__, dict) else None
        session_row = await _own_session_row(conn, task_id, user_id)
        if session_row is None:
            return await self._subagent_not_found(task_id, __event_emitter__)
        if body.get("mode") is None:
            # A message marker has no host dialog. Its mounted detail layer
            # issues the same request-scoped read as a tap on a child row.
            return await self._run_status(body, __user__, __event_emitter__, initial_task=task_id)

        return await self._fill_subagent_detail(
            conn, source, task_id, session_row, __event_emitter__,
            # The header's "from" link is read once, with the drawer's first fill.
            parent_for=user_id if (body.get("first") or not body.get("opened")) else False,
            earlier=bool(body.get("earlier")),
        )

    async def _subagent_not_found(self, child_key, __event_emitter__):
        """The one answer for a session that does not exist and for one that is not under the caller's chats."""
        await __event_emitter__({"type": "execute", "data": {
            "code": _render_drawer_error_js("Sub-agent not found.", child_key)
        }})
        return {"status": "error", "detail": "sub-agent not found"}

    async def _fill_subagent_detail(self, conn, source, child_key, session_row, __event_emitter__, *,
                                    parent_for=False, earlier=False):
        """Push one read of the child session's run to the drawer.
        `session_row`: its row as `_own_session_row` read it, {} when it is gone.
        `parent_for`: the user to read the parent chat as, or False to skip.
        `earlier`: include the steps a normal read leaves out."""
        budget = _DRAWER_RUN_BYTES_EARLIER if earlier else _DRAWER_RUN_BYTES
        try:
            messages, whole = await _read_child_history(conn, child_key, budget, all_pages=earlier)
        except Exception as ex:
            pipe_log(f"[status-action] subagent detail fetch failed: {ex}")
            await __event_emitter__({"type": "execute", "data": {
                "code": _render_drawer_error_js(f"Could not fetch sub-agent: {ex}", child_key)
            }})
            return {"status": "error", "detail": str(ex)}

        record = _subagent_record(child_key)
        gone = not session_row and record is not None
        if gone:
            # Removed when it ended (cleanup "delete"): the child index is all
            # there is (ELI-276).
            session_row = {"spawnedBy": record["parent"], "gone": True, **(record["row"] or {})}
        if not session_row:
            return await self._subagent_not_found(child_key, __event_emitter__)
        if record and record["run"].get("error"):
            session_row = {**session_row, "runError": record["run"]["error"]}

        parent = session_row.get("spawnedBy") or session_row.get("parentSessionKey")
        task_text = _spawn_task_of(messages) or _subagent_tasks(parent).get(child_key)
        if task_text is None:
            task_text = await _previewed_task(conn, child_key, messages, whole)
        task = _subagent_row({"key": child_key, **session_row}, task_text)
        items, dropped = _cap_run_items(_without_bare_task(_drawer_run_items(messages), task_text), budget)
        claude_cli = (session_row.get("agentRuntime") or {}).get("id") == "claude-cli"
        note = latest = None
        if claude_cli and task["status"] in _LIVE_SUBAGENT_STATUSES:
            # A claude-cli run reaches its transcript only when it ends
            # (Gateway 2026.9.3); until then the list preview is its newest line.
            note, latest = "cli-running", await _latest_preview(conn, child_key)
        elif claude_cli and task["status"] == "cancelled":
            note = "cli-stopped"   # stopped before it ended: nothing of it was saved
        note_text = None
        if gone:
            note, note_text = "gone", ("Its session was removed when it ended (spawned with cleanup"
                                       " \"delete\"), so its run is no longer kept.")
        parent = await _drawer_parent(conn, session_row, parent_for) if parent_for is not False else None

        await __event_emitter__({"type": "execute", "data": {"code": _render_drawer_fill_js({
            "childSessionKey": child_key,
            "task": {**{k: task[k] for k in ("title", "status", "startedAt", "endedAt", "task", "error")},
                     "model": session_row.get("model")},
            "parent": parent,
            "items": items,
            "earlier": {"count": dropped, "more": not whole} if dropped or not whole else None,
            "note": note, "noteText": note_text, "latest": latest,
            "source": source, "fetchedAt": int(time.time() * 1000), "error": None,
        })}})
        return {"status": "ok"}
