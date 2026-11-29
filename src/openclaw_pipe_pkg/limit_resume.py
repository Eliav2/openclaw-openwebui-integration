# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built artifacts directly.
# Source of truth: src/openclaw_pipe_pkg/<module>.py + build.py
# ------------------------------------------------------------------


# ---------------------------------------------------------------------------
# A reply that failed on the model account's usage limit, answered on its own
# once the limit resets (ELI-556).
#
# OpenClaw surfaces an exhausted subscription window as the run's error and
# does not wait for it (docs/concepts/retry.md). The Pipe parks the reply M
# instead: M is saved with one line saying it will go on by itself, and a
# record in M's meta and in the state dir's index names the reset time. Just
# after it, the Pipe sends a resume into the session (`_send_resume`, as after
# a restart) quoting the user's message, and a turn writer writes the answer
# into M over the note. One resume per park; a second limit parks it again.
#
# M is saved finished, not kept running: a running M holds an Open WebUI task
# for hours, which shows a Stop button and makes every new message in the
# chat a message "sent while the agent works".
# ---------------------------------------------------------------------------

LIMIT_PARK_META = "openclaw_limit_park"
# Open WebUI's roles: the owner's account is an admin, and fires first.
_OWNER_ROLE = "admin"
_USER_ROLE = "user"
LIMIT_INDEX_FILE = "limit-parked.json"
# The wording of the limit error as claude-cli reports it, e.g. "You've hit
# your session limit · resets 2:10pm (Asia/Jerusalem)".
_LIMIT_RE = re.compile(r"hit your (?:session |weekly |usage )?limit", re.I)
_LIMIT_RESET_RE = re.compile(
    r"resets\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)?\s*(?:\(([A-Za-z_]+/[A-Za-z_/+-]+|UTC)\))?", re.I)
# How long after the reset the resume goes: the window must have opened on the provider's side too.
LIMIT_RESUME_AFTER_S = 90
# A reset time the error does not give: try again this often, for this long.
LIMIT_RETRY_S = 3600
LIMIT_GIVE_UP_S = 5 * 3600


def _limit_error(text) -> bool:
    return bool(text) and bool(_LIMIT_RE.search(str(text)))


def _limit_plain(text) -> str:
    """The error without markdown escapes: the Gateway passes it as
    "resets 3\\:00pm \\(UTC\\)", sometimes escaped twice."""
    return re.sub(r"\\+([^\w\s])", r"\1", str(text or ""))


def _limit_zone(text: str):
    """The time zone the limit error names, else UTC."""
    m = _LIMIT_RESET_RE.search(_limit_plain(text))
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(m.group(4)) if m and m.group(4) else datetime.timezone.utc
    except Exception:
        return datetime.timezone.utc


def _limit_reset_at(text: str, now: float) -> float | None:
    """The epoch time the limit in `text` resets: the next time that wall
    clock time comes in its time zone. None when the text names no time."""
    m = _LIMIT_RESET_RE.search(_limit_plain(text))
    if not m:
        return None
    clock = f"{m.group(1)}:{m.group(2) or '00'}{m.group(3) or ''}"
    try:
        parsed = datetime.datetime.strptime(clock, "%I:%M%p" if m.group(3) else "%H:%M")
    except ValueError:
        return None
    here = datetime.datetime.fromtimestamp(now, _limit_zone(text))
    at = here.replace(hour=parsed.hour, minute=parsed.minute, second=0, microsecond=0)
    if at.timestamp() <= now:
        at += datetime.timedelta(days=1)
    return at.timestamp()


def _limit_fire_at(rec: dict, now: float) -> float | None:
    """When the parked reply `rec` resumes; None once it is past giving up."""
    if rec.get("reset_at"):
        return rec["reset_at"] + LIMIT_RESUME_AFTER_S
    # From the first failure: a re-park moves `failed_at`, not `first_failed_at`.
    if now - rec.get("first_failed_at", rec["failed_at"]) > LIMIT_GIVE_UP_S:
        return None
    return max(now, rec.get("last_try", rec["failed_at"]) + LIMIT_RETRY_S)


def _limit_note(reset_at: float | None, lang: str, zone=None) -> str:
    """The line a parked reply shows. `zone`: the one the error named, so the
    time reads as the error gave it."""
    if reset_at is None:
        return ui_text("limit_parked_unknown", lang)
    when = datetime.datetime.fromtimestamp(reset_at, zone or datetime.timezone.utc).strftime("%H:%M")
    return ui_text("limit_parked", lang, when=when)


async def _limit_user_message(rec: dict) -> tuple:
    """(id, timestamp, others) of the user message M answers, M's parent.
    `others`: the user messages of that same second already in the chat (an
    older branch's question), which are not news when the reply fires."""
    from open_webui.models.chats import Chats

    try:
        chat = await Chats.get_chat_by_id(rec["chat_id"])
        messages = ((chat.chat or {}).get("history") or {}).get("messages") or {}
        parent = messages.get((messages.get(rec["message_id"]) or {}).get("parentId")) or {}
        if parent.get("role") == _USER_ROLE:
            ts = parent.get("timestamp") or int(rec["failed_at"])
            others = sorted(m.get("id") for m in messages.values()
                            if m.get("role") == _USER_ROLE and m.get("id") != parent.get("id")
                            and (m.get("timestamp") or 0) == ts)
            return parent.get("id"), ts, others
    except Exception as ex:
        pipe_log(f"  limit: reading the parked message's chat failed: {ex!r}")
    return None, int(rec["failed_at"]), []


@contextlib.contextmanager
def _limit_index(state_dir: str):
    """The parked replies, read and written back under an flock: {M: record}."""
    path = os.path.join(state_dir, LIMIT_INDEX_FILE)
    with open(path + ".lock", "a") as lock:
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        except ImportError:
            pass
        data = _read_json_file(path) or {}
        yield data
        if not _write_json_file(path, data):
            raise OSError(f"writing {LIMIT_INDEX_FILE} failed")


async def _owui_user_role(user_id: str) -> str:
    """The Open WebUI role of `user_id`, for the fire order; "user" when unknown."""
    try:
        from open_webui.models.users import Users
        user = await _owui_call(Users.get_user_by_id, user_id)
        return getattr(user, "role", None) or _USER_ROLE
    except Exception:
        return _USER_ROLE


def _limit_order(records) -> list:
    """Fire order: admins' replies (the owner) first, then by when they failed."""
    return sorted(records, key=lambda r: (r.get("role") != _OWNER_ROLE, r["failed_at"]))


def _limit_enqueue(state_dir: str, rec: dict) -> bool:
    """Put M in the index; whether that is on disk. Before the note shows: a
    note promising a resume the index never got would wait forever. A newer
    park of the same chat replaces an older one: only the last unanswered
    message resumes."""
    rec.setdefault("first_failed_at", rec["failed_at"])
    try:
        with _limit_index(state_dir) as idx:
            for mid, old in list(idx.items()):
                if old.get("chat_id") == rec["chat_id"] and mid != rec["message_id"]:
                    idx.pop(mid)
            idx[rec["message_id"]] = rec
        return True
    except Exception as ex:
        pipe_log(f"  limit: could not park {rec['message_id'][:8]}...: {ex!r}")
        return False


async def _limit_park(conn: "_GatewayConnection", state_dir: str, rec: dict) -> None:
    """Complete a park `_limit_enqueue` made: the user message it answers, M's
    meta, the index again with those, and the timer."""
    if rec.get("user_ts") is None:
        rec["user_message_id"], rec["user_ts"], rec["user_same_ts"] = await _limit_user_message(rec)
    await _set_turn_meta(rec["chat_id"], rec["message_id"], {LIMIT_PARK_META: rec})
    if not _limit_enqueue(state_dir, rec):
        return
    when = rec.get("reset_at")
    pipe_log(f"  limit: parked {rec['message_id'][:8]}... in chat {rec['chat_id'][:8]}... until "
             f"{datetime.datetime.fromtimestamp(when).isoformat(timespec='minutes') if when else 'unknown, retried hourly'}")
    _limit_arm(conn, state_dir)


def _limit_arm(conn: "_GatewayConnection", state_dir: str) -> None:
    """Start the one timer that fires the parked replies in order, or wake the
    running one to read the index again. Never cancel it: it may be inside a
    fire, which has already taken its record out of the index."""
    task = getattr(conn, "_limit_timer", None)
    if task is not None and not task.done():
        conn._limit_wake.set()
        return
    conn._limit_wake = asyncio.Event()
    conn._limit_timer = spawn_background(_limit_timer(conn, state_dir))


async def _limit_wait(conn: "_GatewayConnection", delay: float) -> None:
    """Sleep until the next fire is due, or until a park wakes the timer."""
    try:
        await asyncio.wait_for(conn._limit_wake.wait(), timeout=max(0.0, delay))
    except asyncio.TimeoutError:
        pass


async def _limit_timer(conn: "_GatewayConnection", state_dir: str) -> None:
    if getattr(conn, "_limit_wake", None) is None:
        conn._limit_wake = asyncio.Event()
    while True:
        # Cleared before the index is read: a park after this read wakes the wait below.
        conn._limit_wake.clear()
        if conn._retired:
            return  # a newer deploy's connection reloads the index and fires them
        with _limit_index(state_dir) as idx:
            records = list(idx.values())
        if not records:
            return
        now = time.time()
        due, next_at = [], None
        for rec in _limit_order(records):
            at = _limit_fire_at(rec, now)
            if at is None or at <= now:
                due.append((rec, at is None))
            else:
                next_at = at if next_at is None else min(next_at, at)
        for rec, gave_up in due:
            with _limit_index(state_dir) as idx:
                # Only the record read above: a re-park since then replaced it.
                if idx.get(rec["message_id"]) != rec:
                    continue
                idx.pop(rec["message_id"])
            # The parked chat's ids on these lines, not those of the turn that armed this timer.
            with log_scope(chat_id=rec["chat_id"]):
                if gave_up:
                    pipe_log(f"  limit: gave up on {rec['message_id'][:8]}... (no reset time in {LIMIT_GIVE_UP_S // 3600} h)")
                    continue
                try:
                    await _limit_fire(conn, state_dir, rec)
                except Exception as ex:
                    pipe_log(f"  limit: resuming {rec['message_id'][:8]}... failed: {ex!r}")
        if next_at is not None:
            await _limit_wait(conn, next_at - time.time())


def _limit_skip_reason(history: dict, rec: dict) -> str | None:
    """Why the parked reply must not resume now, from the chat as it is."""
    messages = (history or {}).get("messages") or {}
    m = messages.get(rec["message_id"])
    if m is None:
        return "its message is gone"
    if not (m.get("content") or "").strip().endswith(rec["note"].strip()):
        return "its message has other content"
    branch, cur, seen = set(), history.get("currentId"), set()
    while cur and cur not in seen:
        seen.add(cur)
        branch.add(cur)
        cur = (messages.get(cur) or {}).get("parentId")
    if rec["message_id"] not in branch:
        return "its message is off the chat's current branch"
    known = {rec.get("user_message_id"), *(rec.get("user_same_ts") or ())}
    user_ts = rec.get("user_ts") or int(rec["failed_at"])
    if any(x.get("role") == _USER_ROLE and x.get("id") not in known
           and (x.get("timestamp") or 0) >= user_ts for x in messages.values()):
        return "a newer user message is in the chat"
    return None


def _limit_strip_note(output: list, content: str, note: str) -> tuple[list, str]:
    """M's saved (output, content) without the park note: what the user saw
    stream before the limit, which the resumed answer goes on from."""
    note = (note or "").strip()
    content = (content or "").rstrip()
    if note and content.endswith(note):
        content = content[:-len(note)].rstrip()
    output = copy.deepcopy(output or [])
    while output and note:
        last = output[-1]
        part = ((last.get("content") or [{}])[0]) if last.get("type") == OUTPUT_MESSAGE_ITEM else {}
        text = (part.get("text") or "").rstrip()
        if not text.endswith(note):
            break
        part["text"] = text[:-len(note)].rstrip()
        if part["text"]:
            break
        output.pop()
    return output, content


async def _limit_fire(conn: "_GatewayConnection", state_dir: str, rec: dict) -> None:
    """Resume the parked reply, unless the chat moved on."""
    sess, mid = rec["session_key"], rec["message_id"]
    run = pipe_run_id(rec["chat_id"], mid, "limit", at=rec["failed_at"])
    if (sess, run) in conn._turn_pumps or (rec["chat_id"], mid) in conn._turn_writers:
        return
    writer = _TurnWriter(conn, session_key=sess, chat_id=rec["chat_id"], user_id=rec["user_id"],
                         run_id=run, message_id=mid, takeover=True)
    writer.adopted = True
    writer.limit_park = rec
    writer.request = rec["text"]
    # Claimed before the send, in one transaction with the check that M is still there and
    # still the parked note: a writer never puts back a reply the user deleted meanwhile.
    writer.claim_check = lambda history: _limit_skip_reason(history, rec)
    if not await writer.open(takeover=True):
        why = (writer.claim_refused or "the chat is gone or another writer holds it")
        pipe_log(f"  limit: not resuming {mid[:8]}...: {why}")
        return
    saved = writer._claim["messages"].get(mid) or {}
    prefix_out, prefix_text = _limit_strip_note(saved.get("output"), _coerce_text(saved.get("content")),
                                                rec.get("note"))
    if prefix_text.strip() or prefix_out:
        # Text streamed before the limit: the answer goes on from it, never over it.
        writer.seed_prefix(rec.get("run_id") or pipe_run_id(rec["chat_id"], mid, "parked"),
                           prefix_out, prefix_text)
    # Registered before the send, so the resume's events find M's writer (as `_adopt_turn_message`).
    pump = conn._turn_pumps[(sess, run)] = _RunPump()
    pump.restarts_before = conn.gateway_restarts
    pump.writer = writer
    conn._turn_writers[(rec["chat_id"], mid)] = writer
    log_run(run)
    pump.task = spawn_background(_turn_pump_loop(conn, sess, run, (rec["user_id"], rec["chat_id"]), pump))
    spawn_background(conn.ensure_message_subscription(sess))
    pipe_log(f"  limit: resuming {mid[:8]}... in chat {rec['chat_id'][:8]}... as {run[:40]}...")
    await writer._send_resume(limit=True, key=run)


async def _limit_reload(conn: "_GatewayConnection", state_dir: str) -> None:
    """At load: arm the timer for replies parked before a restart."""
    try:
        with _limit_index(state_dir) as idx:
            parked = bool(idx)
    except Exception as ex:
        pipe_log(f"  limit: reading {LIMIT_INDEX_FILE} failed: {ex!r}")
        return
    if parked:
        _limit_arm(conn, state_dir)
