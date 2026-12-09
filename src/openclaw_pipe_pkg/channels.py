# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built openclaw_pipe.py directly.
# Source of truth: src/openclaw_pipe_pkg/<module>.py + build.py
# ------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Channels: one OpenClaw session per Open WebUI channel thread.
#
# Open WebUI calls a model in a channel only for an @mention or a reply to its
# message (routers/channels.py `model_response_handler`), answering in a thread.
# - Session: `agent:<AGENT_ID>:openwebui:channel:<channel id>:thread:<root id>`.
# - The opening mention sends the channel's messages since the agent last saw it.
# - The agent then follows the thread: a judge on the utility model
#   (`sessions.companion.ask`) picks messages meant for it; a full turn may
#   answer `[skip]`.
# - Every channel turn uses one Gateway connection whoever sent it: owner and
#   non-owner turns alternating would change the tool list, and claude-cli then
#   starts the session over.
# State is one JSON file under an flock, shared by Open WebUI workers. A
# follow-up turn is claimed by its `idempotencyKey` (`chanfollow-<message id>`).
# ---------------------------------------------------------------------------

_CHANNEL_CHAT_PREFIX = "channel:"
_CHANNEL_SKIP = "[skip]"
_CHANNEL_STATE_FILE = "channel-threads.json"
_CHANNEL_POLL_S = 2.0
_CHANNEL_JUDGE_TIMEOUT_S = 10.0
_CHANNEL_JUDGE_TAIL = 12
_CHANNEL_JUDGE_CONTEXT_CHARS = 15000
_CHANNEL_WATCH_ATTR = "_openclaw_channel_watcher_v1"
_CHANNEL_MENTION_RE = re.compile(r"<@([A-Z]):([^|>]+)(?:\|[^>]+)?>")

# The Gateway takes at most 400 characters here; the thread goes in `selectionContext`.
_CHANNEL_JUDGE_QUESTION = (
    "Classify, don't answer: should the assistant {name} reply to the NEW message(s) in the "
    "selection? YES if they ask or name it, or ask nobody in particular something it could answer "
    "(times, prices, routes, weather, facts). NO if addressed to another person by name, or people "
    "acknowledge, react or chat. If unsure, NO. Reply exactly YES or NO."
)
_CHANNEL_JUDGE_NAME_MAX = 30
_CHANNEL_FOLLOW_NOTE = (
    "You follow this channel thread. Answer the newest message(s) above only if they are meant "
    "for you: they ask you something, name you, or follow up on your last answer. If the people "
    "are talking to each other, acknowledging or reacting, reply with exactly [skip] and nothing "
    "else: nothing is posted then. When unsure, reply [skip]."
)
_CHANNEL_MENTION_NOTE = "You were mentioned in the last message above: answer it."
# `_channel_run` outcomes. Another turn had the message: nothing to post.
_CHANNEL_LOG_DETAIL_CHARS = 160
_CHANNEL_STOP_REPLY_S = 20
_CHANNEL_STOPS_KEPT = 50
_CHANNEL_ACTIVE_FIELD = "active"
_CHANNEL_STOP_COMMAND = "/stop"
_CHANNEL_RUN_STARTED = "started"
_CHANNEL_RUN_ABORTED = "aborted"   # a /stop the Gateway acked with a run aborted
_CHANNEL_RUN_NOTHING = "nothing"   # a /stop the Gateway acked with no run to abort
_CHANNEL_ABORT_ACK = "aborted"
_CHANNEL_STOP_LINES = {
    _CHANNEL_RUN_ABORTED: "`/stop`: stopped the turn running in this thread",
    _CHANNEL_RUN_NOTHING: "`/stop`: nothing was running in this thread",
}
_CHANNEL_RUN_NOT_MINE = frozenset({"taken", "covered"})
# How much of an owner command's first word goes into a log line or a failure line.
_CHANNEL_COMMAND_WORD_CHARS = 32
# The Gateway commands an owner may send as typed in a followed thread (no judge, no thread block). The reply is
# posted in the thread, which everyone in it reads, so a command may not print anything private to the owner: the
# list is /help, the thinking level, compaction, stop, and picking a model. Anything else from the owner goes to the
# judge and the agent as any message does. Left out on purpose: /status (quota, credential source, cost, plugin
# health), /context (workspace path, injected files, skills), /tools /commands /models /whoami (what the owner's
# setup holds), /model status and /model list (auth candidates, provider base URLs), /new /reset (replace the
# shared session), /elevated /exec /bash (execution rights), /config /mcp /plugins /debug /restart /update
# /allowlist /approve /login /send (the Gateway's own state), /export-session /export-trajectory (write files),
# /reasoning /verbose /trace (reveal internal reasoning and diagnostics), /steer /followup /loop /btw /skill /learn
# /goal /dashboard (start or steer agent work).
_CHANNEL_BYPASS_COMMANDS = frozenset({"help", "think", "thinking", "t", "compact", "stop", "model"})
# /model may name a model, say `default`, or stand alone, with `-s`/`--session` for this session only: `status` and
# `list` print auth candidates and provider URLs, -a/--agent and -g/--global write the configured defaults.
_CHANNEL_BARE_COMMANDS = frozenset({"help", "stop"})
_CHANNEL_MODEL_FLAGS = frozenset({"-s", "--session"})
_CHANNEL_MODEL_SUBCOMMANDS = frozenset({"status", "list"})
_CHANNEL_LINE_BREAKS = ("\n", "\r")
_CHANNEL_MODEL_COMMAND = "model"
_CHANNEL_COMMAND_RE = re.compile(r"^/([a-z]+)(?:\s|$)")
# /model may only name a model or switch this session: -a/--agent and -g/--global write the configured defaults.
_CHANNEL_MODEL_FLAGS = frozenset({"-s", "--session"})


def _channel_id_of(chat_id) -> "str | None":
    """The channel id of a channel mention call (`chat_id = "channel:<id>"`), else None."""
    if isinstance(chat_id, str) and chat_id.startswith(_CHANNEL_CHAT_PREFIX):
        return chat_id[len(_CHANNEL_CHAT_PREFIX):] or None
    return None


# The mark of a follow-up turn, which quotes a channel thread's messages (ELI-593).
INTERNAL_CHANNEL = "channel"


def _channel_session_key(agent_id: str, channel_id: str, root_id: str) -> str:
    return f"agent:{agent_id}:openwebui:channel:{channel_id}:thread:{root_id}"


def _channel_mentions_a_model(content) -> bool:
    return any(kind == "M" for kind, _id in _CHANNEL_MENTION_RE.findall(content or ""))


def _channel_trigger(msg: dict, *, followed, bot_message_ids=()) -> "str | None":
    """What a new channel message asks of the agent: None, "answer" (Open WebUI
    sends it to the model itself, so the watcher leaves it), "judge" (in a
    followed thread) or "context"."""
    if (msg.get("meta") or {}).get("model_id") or not (msg.get("content") or "").strip():
        return None
    if _channel_mentions_a_model(msg.get("content")) or (
            msg.get("reply_to_id") and msg.get("reply_to_id") in bot_message_ids):
        return "answer"
    if msg.get("parent_id") and msg.get("parent_id") in followed:
        return "judge"
    return "context"


def _channel_plain(content: str) -> str:
    """Mentions as their label (`@OpenClaw · Default`), as people read them."""
    return _CHANNEL_MENTION_RE.sub(
        lambda m: "@" + (m.group(0).split("|", 1)[1][:-1] if "|" in m.group(0) else m.group(2)),
        content or "")


def _channel_line(msg: dict, names: dict) -> str:
    when = time.strftime("%H:%M", time.localtime((msg.get("created_at") or 0) / 1e9))
    uid = msg.get("user_id") or "unknown"
    meta = msg.get("meta") or {}
    if meta.get("model_id"):
        who = f"{meta.get('model_name') or meta.get('model_id')} (you)"
    else:
        who = f"{names.get(uid) or 'Unknown'} ({uid})"
    return f"[{when}] {who}: {_channel_plain(msg.get('content') or '').strip()}"


def _channel_block(msgs: list, names: dict, limit: int, title: str) -> str:
    """At most `limit` messages as one block, oldest first, noting how many were left out."""
    shown = msgs[-limit:] if limit > 0 else []
    dropped = len(msgs) - len(shown)
    lines = [f"{title} ({len(shown)}):"]
    if dropped:
        lines.append(f"({dropped} earlier messages not shown)")
    lines += [_channel_line(m, names) for m in shown]
    return "\n".join(lines)


def _channel_reply_text(text) -> "str | None":
    """The text to post for a follow-up's final text, or None for `[skip]`."""
    t = (text or "").strip()
    if t.startswith(_CHANNEL_SKIP):
        t = t[len(_CHANNEL_SKIP):].strip()
    return t or None


# --- state -----------------------------------------------------------------

def _channel_state_path(state_dir) -> str:
    return os.path.join(state_dir, _CHANNEL_STATE_FILE)


@contextlib.contextmanager
def _channel_state(state_dir):
    """The channel state, read and written back under an flock."""
    path = _channel_state_path(state_dir)
    with open(path + ".lock", "a") as lock:
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        except ImportError:
            pass
        data = _read_json_file(path) or {}
        data.setdefault("channels", {})
        data.setdefault("threads", {})
        yield data
        _write_json_file(path, data)


def _channel_followed(state_dir, idle_hours: float, now_ns: "int | None" = None) -> dict:
    """The followed threads; drops those idle longer than `idle_hours`."""
    now_ns = now_ns or time.time_ns()
    cutoff = now_ns - int(idle_hours * 3600e9)
    with _channel_state(state_dir) as st:
        for root in [r for r, t in st["threads"].items() if (t.get("active") or 0) < cutoff]:
            st["threads"].pop(root, None)
            pipe_log(f"[channels] thread {root[:8]} idle for {idle_hours:g} h: no longer followed")
        return {r: dict(t) for r, t in st["threads"].items()}


# --- Open WebUI reads and writes ------------------------------------------------

async def _channel_rows(channel_id: str, *, parent_id=None, top_level=False,
                        after_ns: int = 0, upto_ns: "int | None" = None, parents=None) -> list:
    """Channel messages as dicts, oldest first, in one query through Open
    WebUI's own engine (SQLite or Postgres)."""
    from sqlalchemy import select
    from open_webui.internal.db import get_async_db_context
    from open_webui.models.messages import Message

    cols = (Message.id, Message.user_id, Message.parent_id, Message.reply_to_id,
            Message.content, Message.meta, Message.created_at)
    q = select(*cols).where(Message.channel_id == channel_id, Message.created_at > after_ns)
    if parents is not None:
        q = q.where(Message.parent_id.in_(list(parents)))
    elif top_level:
        q = q.where(Message.parent_id.is_(None))
    else:
        q = q.where(Message.parent_id == parent_id)
    if upto_ns is not None:
        q = q.where(Message.created_at <= upto_ns)
    async with get_async_db_context() as db:
        rows = (await db.execute(q.order_by(Message.created_at))).all()
    return [dict(id=r[0], user_id=r[1], parent_id=r[2], reply_to_id=r[3], content=r[4] or "",
                 meta=r[5] if isinstance(r[5], dict) else {}, created_at=r[6] or 0) for r in rows]


async def _channel_message(message_id: str) -> "dict | None":
    from sqlalchemy import select
    from open_webui.internal.db import get_async_db_context
    from open_webui.models.messages import Message
    async with get_async_db_context() as db:
        r = (await db.execute(select(Message.id, Message.parent_id, Message.created_at, Message.meta,
                                     Message.channel_id).where(Message.id == message_id))).first()
    return dict(id=r[0], parent_id=r[1], created_at=r[2] or 0,
                meta=r[3] if isinstance(r[3], dict) else {}, channel_id=r[4]) if r else None


async def _channel_names(user_ids) -> dict:
    ids = sorted({u for u in user_ids if u})
    if not ids:
        return {}
    from sqlalchemy import select
    from open_webui.internal.db import get_async_db_context
    from open_webui.models.users import User
    async with get_async_db_context() as db:
        rows = (await db.execute(select(User.id, User.name).where(User.id.in_(ids)))).all()
    return {r[0]: r[1] for r in rows}


async def _channel_post_reply(channel_id: str, root_id: str, user_id: str, model_id: str,
                              model_name: str, text: str) -> "str | None":
    """Post the reply through Open WebUI's own message path (live updates, membership checks)."""
    from open_webui.internal.db import get_async_db_context
    from open_webui.models.messages import MessageForm
    from open_webui.models.users import Users
    from open_webui.routers.channels import new_message_handler
    user = await _owui_call(Users.get_user_by_id, user_id)
    if user is None:
        pipe_log(f"[channels] reply in thread {root_id[:8]}: user {user_id[:8]} not found; not posted")
        return None
    form = MessageForm(content=text, parent_id=root_id, data={},
                       meta={"model_id": model_id, "model_name": model_name, "done": True})
    async with get_async_db_context() as db:
        message, _channel = await new_message_handler(None, channel_id, form, user, db)
    return getattr(message, "id", None)


# --- the mention turn -------------------------------------------------------------

async def _channel_mention_context(state_dir: str, channel_id: str, reply_message_id, model_id: str,
                                   limit: int) -> dict:
    """For a mention: the thread root, the turn's text, and `commit()` to run
    once the Gateway took the turn."""
    reply = await _channel_message(reply_message_id) if reply_message_id else None
    root = (reply or {}).get("parent_id") or reply_message_id
    upto = (reply or {}).get("created_at") or time.time_ns()
    model_name = ((reply or {}).get("meta") or {}).get("model_name") or model_id
    with _channel_state(state_dir) as st:
        thread = dict(st["threads"].get(root) or {})
        chan_cursor = (st["channels"].get(channel_id) or {}).get("cursor", 0)
    if reply_message_id and thread.get("reply_id") == reply_message_id and thread.get("text"):
        # Open WebUI called again for the same reply: follow the first call's run.
        return {"root": root, "text": thread["text"], "commit": lambda: None, "messages": 0}
    if thread:
        msgs = await _channel_rows(channel_id, parent_id=root, after_ns=thread.get("cursor", 0), upto_ns=upto)
        title = "Thread messages since your last turn"
    else:
        timeline = await _channel_rows(channel_id, top_level=True, after_ns=chan_cursor, upto_ns=upto)
        replies = await _channel_rows(channel_id, parent_id=root, upto_ns=upto)
        msgs = sorted(timeline + replies, key=lambda m: m["created_at"])
        title = "Channel messages since you last looked"
    msgs = [m for m in msgs if m["id"] != reply_message_id and (m["content"] or "").strip()
            and not (m.get("meta") or {}).get("model_id")]
    names = await _channel_names(m["user_id"] for m in msgs)
    text = _channel_block(msgs, names, limit, title) + "\n\n" + _CHANNEL_MENTION_NOTE

    def commit():
        with _channel_state(state_dir) as st:
            t = st["threads"].setdefault(root, {})
            t.update(channel=channel_id, model_id=model_id, model_name=model_name,
                     function=_composer_own_function_id(), reply_id=reply_message_id, text=text,
                     cursor=max(t.get("cursor", 0), upto), judged=max(t.get("judged", 0), upto),
                     active=time.time_ns())
            if not thread:
                c = st["channels"].setdefault(channel_id, {})
                c["cursor"] = max(c.get("cursor", 0), upto)
        pipe_log(f"[channels] following thread {root[:8]} in channel {channel_id[:8]}")

    return {"root": root, "text": text, "commit": commit, "messages": len(msgs)}


# --- the judge and the follow-up turn -----------------------------------------------

def _channel_judge_question(name) -> str:
    name = (name or "").strip()[:_CHANNEL_JUDGE_NAME_MAX]
    return _CHANNEL_JUDGE_QUESTION.format(name=name).replace("assistant  reply", "assistant reply")


async def _channel_judge(conn, session_key: str, tail: str, *, owner: bool,
                         name: str = "") -> "bool | None":
    """YES/NO from the utility model, or None when no judge is available. Never
    retried, so it never competes with the Side chat for its shared rate limit."""
    target = conn if owner else await _get_restricted_connection(conn._valves)
    try:
        r = await asyncio.wait_for(target.send_request(
            "sessions.companion.ask",
            {"sessionKey": session_key, "question": _channel_judge_question(name),
             "selectionContext": tail[-_CHANNEL_JUDGE_CONTEXT_CHARS:]},
            timeout=_CHANNEL_JUDGE_TIMEOUT_S), _CHANNEL_JUDGE_TIMEOUT_S + 1)
    except Exception as ex:
        pipe_log(f"[channels] judge unavailable ({str(ex)[:120]}); the full turn decides")
        return None
    answer = str((r or {}).get("answer") or "").strip().upper()
    if answer.startswith("YES"):
        return True
    if answer.startswith("NO"):
        return False
    pipe_log(f"[channels] judge gave no YES/NO ({answer[:40]!r}); the full turn decides")
    return None


async def _channel_run(conn, session_key: str, message: str, idempotency_key: str,
                       *, owner: bool, still_needed=None, immediate: bool = False,
                       receipt: str | None = None) -> "tuple[str, str | None]":
    """Run one follow-up turn: ("started", text), or ("taken" | "covered" |
    "failed", None). `immediate` (a `/stop`, which has to reach the run going on): no send lock, no wait
    for the thread to be idle, and the wait for the reply is bounded by `_CHANNEL_STOP_REPLY_S`.
    `receipt`: the Conversation info block the send carries (`_provenance_receipt`)."""
    # A send into a running turn is merged into it and never ends, so wait for
    # the session's run under the send lock first.
    async with (contextlib.nullcontext() if immediate else conn.send_section(session_key)):
        if not immediate:
            async def thread_active():
                return await _session_list_active(conn, session_key, missing=False)
            if await _wait_for_session_idle(conn, session_key, thread_active) is None:
                pipe_log("[channels] follow-up: the Gateway cannot say whether the thread is busy; not sent")
                return "failed", None
            if still_needed is not None and not still_needed():
                pipe_log("[channels] follow-up: a turn meanwhile already carried these messages")
                return "covered", None
        queue = conn.register_consumer(session_key, idempotency_key)
        run_id = idempotency_key
        try:
            params = dict(sessionKey=session_key, message=message, idempotencyKey=idempotency_key)
            if receipt:
                params["systemProvenanceReceipt"] = receipt
            resp = await _run_request(conn, RUN_SEND, params, timeout=30, owner=owner)
        except Exception as ex:
            conn.unregister_consumer(session_key, run_id, queue=queue)
            pipe_log(f"[channels] follow-up send failed: {ex}")
            return "failed", None
        # A /stop that finds a run to stop is answered with an abort ack ({"ok", "aborted", "runIds"}) and no run of its own.
        if immediate and isinstance(resp, dict) and _CHANNEL_ABORT_ACK in resp and resp.get("status") != _CHANNEL_RUN_STARTED:
            conn.unregister_consumer(session_key, run_id, queue=queue)
            return (_CHANNEL_RUN_ABORTED if resp[_CHANNEL_ABORT_ACK] else _CHANNEL_RUN_NOTHING), None
        # Only the first sender of a key gets "started".
        if (resp or {}).get("status") != "started":
            conn.unregister_consumer(session_key, run_id, queue=queue)
            pipe_log(f"[channels] follow-up {idempotency_key[:24]} is {(resp or {}).get('status')}: not mine")
            return "taken", None
        if resp.get("runId") and resp["runId"] != run_id:
            conn.unregister_consumer(session_key, run_id, queue=queue)
            run_id = resp["runId"]
            queue = conn.register_consumer(session_key, run_id)
    try:
        if not immediate:
            return await _channel_run_text(conn, session_key, run_id, queue)
        try:
            return await asyncio.wait_for(_channel_run_text(conn, session_key, run_id, queue), _CHANNEL_STOP_REPLY_S)
        except asyncio.TimeoutError:
            pipe_log(f"[channels] follow-up {run_id[:24]}: no reply within {_CHANNEL_STOP_REPLY_S} s; sent")
            return _CHANNEL_RUN_STARTED, None
    finally:
        conn.unregister_consumer(session_key, run_id)


def _channel_run_failed(run_id: str, why: str) -> "tuple[str, None]":
    """A follow-up turn that ended without a reply: the reason goes to the log (it was silent before)."""
    pipe_log(f"[channels] follow-up {run_id[:24]} failed: {why}")
    return "failed", None


async def _channel_run_text(conn, session_key: str, run_id: str, queue) -> "tuple[str, str | None]":
    """The run's final text from its events, as `_generate_title_text` reads
    a title run."""
    text = ""
    while True:
        msg = await queue.get()
        kind = msg.get("type")
        if kind == _RESTART_MARKER_TYPE:
            return _channel_run_failed(run_id, "the Gateway connection restarted")
        if kind == _ROW_MARKER_TYPE:
            row = msg.get("row") or {}
            if row.get("hasActiveRun") is False and (msg.get("resync") or row.get("lastRunId") == run_id):
                try:
                    hist = await conn.session_history(session_key, limit=10)
                except Exception as ex:
                    # A reconnect at the end: the streamed text is the reply.
                    pipe_log(f"[channels] follow-up {run_id[:24]}: transcript unreadable ({ex!r}); "
                             "using the streamed text")
                    return ("started", text) if text else _channel_run_failed(run_id, "no text and no readable transcript")
                found, whole = _history_text_for_run(hist, run_id)
                if found:
                    return "started", whole   # a silent closing message (None) suppresses a streamed draft
                if text:
                    return "started", text
                return _channel_run_failed(run_id, "the run ended with no text in the transcript")
            continue
        payload = msg.get("payload") or {}
        data = payload.get("data") or {}
        if payload.get("stream") == "assistant":
            text += data.get("delta") or ""
        if payload.get("stream") == "lifecycle" and data.get("phase") == "error":
            return _channel_run_failed(run_id, f"lifecycle error: {str(data.get('error') or data)[:_CHANNEL_LOG_DETAIL_CHARS]}")
        if payload.get("state") in ("error", "aborted"):
            return _channel_run_failed(
                run_id, f"{payload.get('state')}: {str(payload.get('errorMessage') or '')[:_CHANNEL_LOG_DETAIL_CHARS]}")
        if payload.get("state") == "final":
            final = _coerce_text(payload.get("message")) if payload.get("message") else ""
            return "started", final or text


def _channel_bypass_command(text: str) -> bool:
    """Whether `text` is one single-line command of `_CHANNEL_BYPASS_COMMANDS`, in the plain `/word args` form."""
    if any(b in text for b in _CHANNEL_LINE_BREAKS):
        return False
    m = _CHANNEL_COMMAND_RE.match(text.lower())
    if not m or m.group(1) not in _CHANNEL_BYPASS_COMMANDS:
        return False
    if m.group(1) in _CHANNEL_BARE_COMMANDS:
        # The Gateway matches these only with no arguments: `/help xyz` is a message for the agent.
        return len(text.split()) == 1
    if m.group(1) != _CHANNEL_MODEL_COMMAND:
        return True
    args = text.lower().split()[1:]
    refs = [w for w in args if not w.startswith("-")]
    return (all(w in _CHANNEL_MODEL_FLAGS for w in args if w.startswith("-"))
            and len(refs) <= 1 and not (set(refs) & _CHANNEL_MODEL_SUBCOMMANDS))


def _is_bare_stop(message) -> bool:
    return ((message or {}).get("content") or "").strip().lower() == _CHANNEL_STOP_COMMAND


async def _channel_owner_command(valves, message) -> "str | None":
    """The text of a thread message, exactly as typed, when it is an allowed Gateway command (`/status`,
    `/think high`; `_CHANNEL_BYPASS_COMMANDS`) from a user in OWNER_USERS; else None. With OWNER_USERS empty
    no one gets this: a thread is shared, and anyone there would otherwise skip the judge. The agent's own
    messages and a webhook's never count. Who wrote it is the row's own user id, never the text."""
    meta = (message or {}).get("meta") or {}
    if not message or meta.get("model_id") or meta.get("webhook"):
        return None
    text = (message.get("content") or "").strip()
    if not text or not _channel_bypass_command(text):
        return None
    owners = _parse_owner_users(getattr(valves, "OWNER_USERS", "") or "")
    user_id = message.get("user_id")
    if not owners or not user_id or not _is_owner_user(owners, user_id, await _user_email(user_id)):
        return None
    return text


async def _channel_owner_command_turn(conn, key: str, command: str, newest: dict, thread: dict, root: str,
                                      *, still_needed, mark, post) -> str:
    """Send an owner's command as typed, with no judge and no thread block, and
    post its reply in the thread, or one line saying it gave none. The cursor
    stays, so the next normal turn still shows the messages around it."""
    word = command.split()[0][:_CHANNEL_COMMAND_WORD_CHARS]
    pipe_log(f"[channels] thread {root[:8]}: owner command {word} sent as typed")
    # Always the thread's restricted connection (owner=False), whatever `_sender_is_owner` says of the thread's key.
    status, final = await _channel_run(conn, key, command, f"chanfollow-{newest['id']}", owner=False,
                                       still_needed=still_needed, immediate=command.lower() == _CHANNEL_STOP_COMMAND)
    if status == _CHANNEL_RUN_STARTED or status in _CHANNEL_STOP_LINES:
        mark(judged=newest["created_at"], active=newest["created_at"])
    else:
        mark(judged=newest["created_at"])
    if status in _CHANNEL_RUN_NOT_MINE:
        return status
    if status in _CHANNEL_STOP_LINES:
        await post(thread["channel"], root, newest["user_id"], thread.get("model_id") or "",
                   thread.get("model_name") or "", _CHANNEL_STOP_LINES[status])
        return "posted"
    reply = _channel_reply_text(final) if status == _CHANNEL_RUN_STARTED else None
    if not reply:
        pipe_log(f"[channels] thread {root[:8]}: owner command {word} {status}, no reply text")
    await post(thread["channel"], root, newest["user_id"], thread.get("model_id") or "",
               thread.get("model_name") or "",
               reply or f"`{word}`: {'sent' if status == _CHANNEL_RUN_STARTED else status}, no reply from the Gateway")
    return "posted" if reply else status


def _channel_mark(state_dir: str, root: str, **fields) -> None:
    """Raise fields of a followed thread's saved state (never lower one)."""
    with _channel_state(state_dir) as st:
        t = st["threads"].get(root)
        if t is not None:
            for k, v in fields.items():
                t[k] = max(t.get(k, 0), v)


def _channel_remember_stop(state_dir: str, root: str, message_ids: list, judged_at: int) -> None:
    """Save, in one write, that owner `/stop`s were taken (their ids, so a new watcher: an Open WebUI restart, the Pipe
    saved again, does not send one a second time while it is among the pending messages) and that the thread's
    messages up to the last of them are judged. All or nothing: a failed save leaves them all to the next poll."""
    with _channel_state(state_dir) as st:
        t = st["threads"].get(root)
        if t is not None:
            stops = [i for i in t.get("stops", []) if i not in message_ids] + list(message_ids)
            t["stops"] = stops[-_CHANNEL_STOPS_KEPT:]
            t["judged"] = max(t.get("judged", 0), judged_at)


async def _channel_follow_up(conn, valves, state_dir: str, root: str, thread: dict, pending: list,
                             *, use_judge: bool = True, post=None) -> str:
    """Judge, maybe run, maybe post. Returns "judged-no", "skip", "posted",
    "taken", "covered" or "failed". An owner's command as the newest message
    skips the judge and goes as typed (`_channel_owner_command_turn`)."""
    post = post or _channel_post_reply
    channel_id = thread["channel"]
    agent_id = getattr(valves, "AGENT_ID", "main") or "main"
    key = _channel_session_key(agent_id, channel_id, root)
    owner = await _sender_is_owner(conn, key)
    newest = pending[-1]
    since = await _channel_rows(channel_id, parent_id=root, after_ns=thread.get("cursor", 0),
                                upto_ns=newest["created_at"])
    since = [m for m in since if (m["content"] or "").strip() and not (m.get("meta") or {}).get("model_id")]
    names = await _channel_names(m["user_id"] for m in since)
    verdict = None
    command = await _channel_owner_command(valves, newest)
    if use_judge and command is None:
        recent = await _channel_rows(channel_id, parent_id=root, upto_ns=newest["created_at"])
        tail_msgs = [m for m in recent if (m["content"] or "").strip()][-_CHANNEL_JUDGE_TAIL:]
        names.update(await _channel_names(m["user_id"] for m in tail_msgs))
        new_ids = {m["id"] for m in pending}
        old = [_channel_line(m, names) for m in tail_msgs if m["id"] not in new_ids]
        new = [_channel_line(m, names) for m in pending]
        tail = "Thread so far:\n" + "\n".join(old) + "\n\nNEW message(s):\n" + "\n".join(new)
        verdict = await _channel_judge(conn, key, tail, owner=owner, name=thread.get("model_name") or "")

    def mark(**fields):
        _channel_mark(state_dir, root, **fields)

    if verdict is False:
        mark(judged=newest["created_at"], active=newest["created_at"])
        return "judged-no"
    def still_needed():
        with _channel_state(state_dir) as st:
            return (st["threads"].get(root) or {}).get("cursor", 0) < newest["created_at"]

    if command is not None:
        return await _channel_owner_command_turn(conn, key, command, newest, thread, root,
                                                 still_needed=still_needed, mark=mark, post=post)
    limit = int(getattr(valves, "CHANNEL_CONTEXT_LIMIT", 50) or 50)
    text = _channel_block(since, names, limit, "Thread messages since your last turn") + "\n\n" + _CHANNEL_FOLLOW_NOTE
    # The thread's messages are quoted, not one user's typed words: marked internal (ELI-593).
    receipt = _provenance_receipt({"channel_id": channel_id, "source": OWUI_SOURCE,
                                   "internal": True, "internal_type": INTERNAL_CHANNEL})
    status, final = await _channel_run(conn, key, text, f"chanfollow-{newest['id']}", owner=owner,
                                       still_needed=still_needed, receipt=receipt)
    if status in ("taken", "covered"):
        mark(judged=newest["created_at"])
        return status
    if status == "failed":
        mark(judged=newest["created_at"])
        return "failed"
    mark(cursor=newest["created_at"], judged=newest["created_at"], active=newest["created_at"])
    reply = _channel_reply_text(final)
    if reply is None:
        pipe_log(f"[channels] thread {root[:8]}: [skip], nothing posted")
        return "skip"
    await post(channel_id, root, newest["user_id"], thread.get("model_id") or "", thread.get("model_name") or "", reply)
    pipe_log(f"[channels] thread {root[:8]}: answered a follow-up")
    return "posted"


# --- the watcher ----------------------------------------------------------------

class _ChannelWatcher:
    """Polls followed threads every `_CHANNEL_POLL_S`; stops when none is followed."""

    def __init__(self, valves_getter, function_id=None, conn_getter=None, now=time.time_ns):
        self.valves_getter = valves_getter
        self.function_id = function_id
        self.conn_getter = conn_getter or (lambda: _get_gateway_connection(self.valves_getter))
        self.now = now
        self.busy = set()
        self.stopped = set()   # ids of the `/stop` messages sent by this watcher (the saved thread state has the rest)
        self.stopping = {}     # root -> how many `/stop`s are going out: no follow-up turn starts for it meanwhile

    function_state = _ComposerWatcher.function_state

    async def tick(self) -> "dict | None":
        """One pass. Returns the followed threads, or None when there are none."""
        valves = self.valves_getter()
        state_dir = _state_dir(getattr(valves, "STATE_DIR", ""))
        idle = float(getattr(valves, "CHANNEL_THREAD_IDLE_HOURS", 24) or 24)
        debounce_ns = int(float(getattr(valves, "CHANNEL_THREAD_DEBOUNCE_S", 15) or 0) * 1e9)
        # Another copy of the Pipe follows its own threads.
        followed = {r: t for r, t in _channel_followed(state_dir, idle, self.now()).items()
                    if t.get("function") == self.function_id}
        if not followed:
            return None
        by_channel = {}
        for root, t in followed.items():
            by_channel.setdefault(t.get("channel"), {})[root] = t
        for channel_id, threads in by_channel.items():
            if not channel_id:
                continue
            after = min(t.get("judged", 0) for t in threads.values())
            rows = await _channel_rows(channel_id, parents=threads.keys(), after_ns=after)
            # A reply to the agent's message is Open WebUI's own turn.
            bot_ids = {m["id"] for m in rows if (m.get("meta") or {}).get("model_id")}
            for ref in {m.get("reply_to_id") for m in rows} - bot_ids - {None, ""}:
                ref_row = await _channel_message(ref)
                if ref_row and (ref_row.get("meta") or {}).get("model_id"):
                    bot_ids.add(ref)
            for root, t in threads.items():
                pending = [m for m in rows if m["parent_id"] == root and m["created_at"] > t.get("judged", 0)
                           and _channel_trigger(m, followed=threads,
                                                bot_message_ids=bot_ids) == "judge"]
                # An owner's bare `/stop` is for the run going on, ours included: it does not wait for the thread's
                # turn (`busy`) or the debounce, goes on its own task, and is no longer a message to follow up.
                # Saved with the thread, so a new watcher does not send it again. A stop means stop: the messages
                # still waiting before it (and it) are judged for good and get no turn; those after it proceed.
                stop_at = 0
                taken = self.stopped | set(t.get("stops", ()))
                stops = [m for m in pending if m["id"] not in taken and _is_bare_stop(m)
                         and await _channel_owner_command(valves, m) is not None]
                if stops:
                    # One stop for the pass (the last), all of them taken; saved before it is sent, in one write.
                    stop_at = stops[-1]["created_at"]
                    _channel_remember_stop(state_dir, root, [m["id"] for m in stops], stop_at)
                    self.stopped.update(m["id"] for m in stops)
                    self.stopping[root] = self.stopping.get(root, 0) + 1
                    spawn_background(self._handle_stop(valves, state_dir, root, t, stops[-1]))
                done = self.stopped | set(t.get("stops", ()))
                pending = [m for m in pending if m["id"] not in done and m["created_at"] > stop_at]
                # A turn for the other messages starts after the stop has gone out, never beside it.
                if not pending or root in self.busy or root in self.stopping:
                    continue
                if self.now() - pending[-1]["created_at"] < debounce_ns:
                    continue  # more may come: one turn for the burst
                self.busy.add(root)
                spawn_background(self._handle(valves, state_dir, root, t, pending))
        return followed

    def _stop_done(self, root: str) -> None:
        """One `/stop` of `root` is over; the root is free for a follow-up turn when none remains."""
        left = self.stopping.get(root, 0) - 1
        if left > 0:
            self.stopping[root] = left
        else:
            self.stopping.pop(root, None)

    async def _handle_stop(self, valves, state_dir, root, thread, message):
        try:
            try:
                conn = await self.conn_getter()
            except Exception as ex:
                # Nothing was sent: say so (the stop is not replayed on its own: it is taken).
                pipe_log(f"[channels] /stop in thread {root[:8]}: no Gateway connection: {ex!r}")
                await _channel_post_reply(thread["channel"], root, message["user_id"], thread.get("model_id") or "",
                                          thread.get("model_name") or "",
                                          f"`{_CHANNEL_STOP_COMMAND}`: not sent, the Gateway could not be reached")
                return
            key = _channel_session_key(getattr(valves, "AGENT_ID", "main") or "main", thread["channel"], root)

            def mark(**fields):
                # Only that the thread is still in use: the judged mark was already raised past the stop.
                if _CHANNEL_ACTIVE_FIELD in fields:
                    _channel_mark(state_dir, root, **{_CHANNEL_ACTIVE_FIELD: fields[_CHANNEL_ACTIVE_FIELD]})
            await _channel_owner_command_turn(conn, key, _CHANNEL_STOP_COMMAND, message, thread, root,
                                              still_needed=lambda: True, mark=mark, post=_channel_post_reply)
        except Exception as ex:
            pipe_log(f"[channels] /stop in thread {root[:8]} failed: {ex!r}")
        finally:
            self._stop_done(root)

    async def _handle(self, valves, state_dir, root, thread, pending):
        try:
            conn = await self.conn_getter()
            await _channel_follow_up(conn, valves, state_dir, root, thread, pending)
        except Exception as ex:
            pipe_log(f"[channels] follow-up in thread {root[:8]} failed: {ex!r}")
        finally:
            self.busy.discard(root)

    async def run(self):
        pipe_log(f"[channels] watcher started ({self.function_id or 'this Pipe'})")
        while True:
            state = await self.function_state()
            if state == "gone":
                pipe_log("[channels] Pipe function deleted: watcher stops")
                return
            followed = None
            if state != "inactive":
                try:
                    followed = await self.tick()
                except Exception as ex:
                    pipe_log(f"[channels] watcher pass failed: {ex!r}")
                    followed = True
            if not followed and not self.busy:
                pipe_log("[channels] no thread followed: watcher stops")
                return
            await asyncio.sleep(_CHANNEL_POLL_S)


_channel_watcher_task = None


def _channel_watch_slot(function_id) -> str:
    return f"{_CHANNEL_WATCH_ATTR}_{function_id}" if function_id else _CHANNEL_WATCH_ATTR


def _ensure_channel_watcher(valves_getter):
    """Start the watcher when a thread is followed. Its slot (per function id)
    on Open WebUI's socket module lets a new load cancel the old one."""
    global _channel_watcher_task
    try:
        if _channel_watcher_task is not None and not _channel_watcher_task.done():
            return _channel_watcher_task
        try:
            import open_webui.socket.main as _owui_socket_main
        except Exception:
            return None
        state_dir = _state_dir(getattr(valves_getter(), "STATE_DIR", ""))
        if not (_read_json_file(_channel_state_path(state_dir)) or {}).get("threads"):
            return None
        function_id = _composer_own_function_id()
        slot = _channel_watch_slot(function_id)
        stale = getattr(_owui_socket_main, slot, None)
        if stale is not None and stale is not _channel_watcher_task:
            try:
                stale.cancel()
                pipe_log("[channels] cancelled the previous load's watcher")
            except Exception:
                pass
        watcher = _ChannelWatcher(valves_getter, function_id=function_id)
        _channel_watcher_task = asyncio.get_running_loop().create_task(watcher.run())
        setattr(_owui_socket_main, slot, _channel_watcher_task)
        return _channel_watcher_task
    except Exception as ex:
        pipe_log(f"[channels] could not start the watcher: {ex}")
        return None
