# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built openclaw_pipe.py directly.
# Source of truth: src/openclaw_pipe_pkg/<module>.py + build.py
# ------------------------------------------------------------------


# What the agent remembers vs what the chat shows (ELI-183).
#
# The Pipe sends only the newest user message, but OWUI's chat is a tree
# (Edit, Regenerate, branch arrows), so the agent's session drifts from it.
# The "line" stores the message ids last sent per chat. Walking up from the
# new user message's parents to the line tells regenerate, edit, deleted or
# branch, and only then a short note (`_history_note`) goes before the message.
# A clone or fork with no Gateway session gets the copied messages once
# (`_history_seed`). OWUI may call twice for one reply (ELI-82), so the line
# keeps the last reply id and its prefix. With several models at once
# (ELI-329) each Pipe model gets its own session ("column") and line.

HISTORY_TAIL_MAX = 64
# About 8k tokens.
HISTORY_SEED_MAX_CHARS = 32_000
HISTORY_QUOTE_CHARS = 60
HISTORY_LINE_DIR = "history-line"
HISTORY_LINE_KEEP_S = 180 * 86400
MULTI_MODEL_COLUMNS_MAX = 16
HISTORY_REPLY_MAX_CHARS = 8_000
_history_line_pruned = False

_DETAILS_BLOCK = re.compile(r"<details\b[^>]*>.*?</details>", re.S | re.I)


def _history_line_id(chat_id: str, column: int = 0) -> str:
    """Line file name: the chat id, plus `-m<column>` for columns > 0."""
    return f"{chat_id}-m{column}" if column else chat_id


def _pipe_model_column(model, models, model_idx=None) -> tuple[int, int]:
    """(column, Pipe model count) of a request among `user_message.models`.

    Pipe models share `model`'s function id; `model_idx` tells a model picked twice apart.
    """
    if not (isinstance(model, str) and "." in model and isinstance(models, list)):
        return 0, 1
    prefix = model.split(".", 1)[0] + "."
    ours = [m for m in models if isinstance(m, str) and m.startswith(prefix)]
    if len(ours) < 2 or model not in ours:
        return 0, 1
    if isinstance(model_idx, int) and 0 <= model_idx < len(models) and models[model_idx] == model:
        column = len([m for m in models[:model_idx] if isinstance(m, str) and m.startswith(prefix)])
    else:
        column = ours.index(model)
    return min(column, MULTI_MODEL_COLUMNS_MAX - 1), len(ours)


def _history_column_of(state_dir: str, chat_id: str, ids) -> int | None:
    """The column whose line holds one of `ids`, or None. Columns are made in
    order, so stop at the first one without a line."""
    ids = [i for i in ids if i]
    for column in range(MULTI_MODEL_COLUMNS_MAX):
        path = _history_line_path(state_dir, _history_line_id(chat_id, column))
        if column and not os.path.exists(path):
            break
        tail = _history_line_read(state_dir, _history_line_id(chat_id, column))["tail"]
        if any(i in tail for i in ids):
            return column
    return None


async def _reply_column(state_dir: str, chat_id: str | None, model, metadata: dict) -> int:
    """The column (session) for this reply: the model's place when several are
    picked, else the column holding the message it follows, else 0."""
    um = metadata.get("user_message") if isinstance(metadata.get("user_message"), dict) else {}
    models = um.get("models")
    model_idx = None
    if chat_id and isinstance(models, list) and models.count(model) > 1 and metadata.get("message_id"):
        try:
            model_idx = await _owui_history_rows(chat_id).model_idx(metadata["message_id"])
        except Exception as ex:
            pipe_log(f"[history] chat {chat_id[:8]}: no column index for the reply: {ex!r}")
    column, count = _pipe_model_column(model, models, model_idx)
    if count > 1:
        return column
    if chat_id:
        found = _history_column_of(state_dir, chat_id, [metadata.get("user_message_id"), um.get("parentId")])
        if found is not None:
            return found
    return 0


def _history_line_path(state_dir: str, chat_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", chat_id)[:120]
    return os.path.join(state_dir, HISTORY_LINE_DIR, f"{safe}.json")


def _history_line_read(state_dir: str, chat_id: str) -> dict:
    data = _read_json_file(_history_line_path(state_dir, chat_id))
    if not isinstance(data, dict) or not isinstance(data.get("tail"), list):
        return {"tail": []}
    return data


def _history_line_write(state_dir: str, chat_id: str, data: dict) -> None:
    """Replace the line under a lock: two OWUI workers may answer one chat."""
    global _history_line_pruned
    path = _history_line_path(state_dir, chat_id)
    try:
        import fcntl
    except ImportError:
        fcntl = None
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        with open(path + ".lock", "a") as lock:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
            _write_json_file(path, data)
    except Exception as ex:
        pipe_log(f"[history] could not save the line of chat {chat_id[:8]}: {ex}")
        return
    if not _history_line_pruned:
        _history_line_pruned = True
        _history_line_prune(os.path.dirname(path), time.time() - HISTORY_LINE_KEEP_S)


def _history_line_prune(folder: str, cutoff: float) -> None:
    """Drop lines older than `cutoff`; OWUI never reports chat deletion.
    Age comes from the .json, since lock files are never written."""
    for name in os.listdir(folder):
        if not name.endswith(".json"):
            continue
        full = os.path.join(folder, name)
        try:
            if os.path.getmtime(full) < cutoff:
                os.remove(full)
                with contextlib.suppress(FileNotFoundError):
                    os.remove(full + ".lock")
        except OSError:
            pass


def _owui_keeps_rows() -> bool:
    """Whether this Open WebUI keeps message rows (0.13.5+); False when that cannot be told."""
    try:
        return bool(_owui_history_in_rows())
    except Exception:
        return False


class MetaReadError(RuntimeError):
    """A message row's meta could not be read although Open WebUI keeps message rows."""


class _OwuiHistoryRows:
    """Reads the line needs, by row, never loading the whole chat (ELI-115)."""

    def __init__(self, chat_id: str):
        self.chat_id = chat_id

    async def _row(self, message_id: str, *columns):
        from sqlalchemy import select
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chat_messages import ChatMessage

        async with get_async_db_context() as db:
            return (await db.execute(
                select(*[getattr(ChatMessage, c) for c in columns])
                .where(ChatMessage.id == f"{self.chat_id}-{message_id}"))).first()

    async def parent(self, message_id: str) -> tuple:
        """(the row exists, its parent id)."""
        row = await self._row(message_id, "parent_id")
        return (row is not None, row[0] if row is not None else None)

    async def text(self, message_id: str) -> str | None:
        row = await self._row(message_id, "content")
        return None if row is None else _coerce_text(row[0])

    async def model_idx(self, message_id: str) -> int | None:
        """The reply's `modelIdx`: in the chat row's blob, or from Open WebUI 0.13.5 in the message row's data."""
        if _owui_history_in_rows():
            row = await self._row(message_id, "data")
            idx = (row[0] or {}).get("modelIdx") if row is not None else None
            return idx if isinstance(idx, int) else None
        from sqlalchemy import select
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat

        async with get_async_db_context() as db:
            row = (await db.execute(
                select(Chat.chat["history"]["messages"][message_id]["modelIdx"].as_integer())
                .where(Chat.id == self.chat_id))).first()
        return row[0] if row and row[0] is not None else None

    async def message(self, message_id: str) -> tuple:
        """(role, text, model id) of a message; role None when it has no row."""
        row = await self._row(message_id, "role", "content", "model_id")
        if row is None:
            return None, None, None
        return row[0], _coerce_text(row[1]), row[2]

    async def meta(self, message_id: str) -> dict:
        """A message's `meta` ({} when it has none, or its Open WebUI keeps no message rows). A failed read, or no
        row, on an Open WebUI that keeps rows raises MetaReadError: it is not "no meta" (ELI-593)."""
        try:
            row = await self._row(message_id, "meta")
        except Exception as ex:
            if _owui_keeps_rows():
                raise MetaReadError(repr(ex)) from ex
            return {}
        if row is None and _owui_keeps_rows():
            raise MetaReadError(f"no row for message {message_id[:8]}")
        return row[0] if row is not None and isinstance(row[0], dict) else {}

    async def internal(self, message_id: str) -> bool:
        """An internal message (Open WebUI 0.13.5's message rows): no one's words in this chat (ELI-589).
        An unread meta answers False here, unlike the send's mark (`_internal_type`): this only picks what
        the history shows of the message, and no gate reads it."""
        try:
            return (await self.meta(message_id)).get("internal") is True
        except MetaReadError:
            return False

    async def origin(self) -> str | None:
        """The chat this one was cloned or forked from, if any."""
        from sqlalchemy import select
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat

        async with get_async_db_context() as db:
            row = (await db.execute(select(Chat.chat["originalChatId"].as_string())
                                    .where(Chat.id == self.chat_id))).first()
        return row[0] if row and row[0] else None


async def _history_change(tail: list, user_id: str, reply_id: str, rows,
                          user_parent: str | None = None, commands=()) -> dict:
    """Compare a request with the line: {kind, replaced, shown, tail}.

    `kind` is None, "regenerate", "edit", "deleted" or "branch". `user_parent`
    is used if the user message's row is not written yet. `commands`: messages
    that went to the Gateway as commands, which the agent never read: not shown.
    """
    if user_id in tail:
        meet, walked = tail.index(user_id), []
    else:
        meet, walked = -1, [user_id]
        found, cur = await rows.parent(user_id)
        if not found:
            cur = user_parent
        while cur and len(walked) <= HISTORY_TAIL_MAX:
            if cur in tail:
                meet = tail.index(cur)
                break
            walked.append(cur)
            found, cur = await rows.parent(cur)
            if not found:
                break
    replaced = tail[meet + 1:]
    shown = [m for m in reversed(walked[1:]) if m not in commands]
    new_tail = (tail[:meet + 1] + list(reversed(walked)) + [reply_id])[-HISTORY_TAIL_MAX:]
    if not replaced:
        kind = None
    elif user_id in tail:
        kind = "regenerate"
    elif shown:
        kind = "branch"
    else:
        # Edit keeps the original message as a sibling: same parent.
        found, parent = await rows.parent(replaced[0])
        anchor = tail[meet] if meet >= 0 else None
        kind = "edit" if found and parent == anchor else "deleted"
    return {"kind": kind, "replaced": replaced, "shown": shown, "tail": new_tail}


def _history_quote(text: str | None) -> str:
    text = row_bodies(text) or text   # a message row's words, never its markup (ELI-589)
    text = " ".join((text or "").split())
    if len(text) > HISTORY_QUOTE_CHARS:
        text = text[:HISTORY_QUOTE_CHARS - 1].rstrip() + "…"
    return json.dumps(text, ensure_ascii=False)


def _messages(n: int) -> str:
    return f"{n} message" + ("" if n == 1 else "s")


async def _shown_in_full(shown: list, rows) -> str:
    """The shown messages in full, within the per-reply and total caps."""
    entries, used = [], 0
    for mid in shown:
        if await rows.internal(mid):
            continue   # a message row: another chat's words, not this branch's (ELI-589)
        role, text, _ = await rows.message(mid)
        text = _DETAILS_BLOCK.sub("", text or "").strip()
        if role not in ("user", "assistant") or not text:
            continue
        if len(text) > HISTORY_REPLY_MAX_CHARS:
            text = text[:HISTORY_REPLY_MAX_CHARS - 1].rstrip() + "…"
        entry = f"{'User' if role == 'user' else 'Assistant'}: {text}"
        if used + len(entry) + 2 > HISTORY_SEED_MAX_CHARS:
            break
        entries.append(entry)
        used += len(entry) + 2
    return "\n\n".join(entries)


async def _shown_from_other_model(shown: list, rows, model_prefix: str | None) -> bool:
    """Whether a shown reply came from a non-Pipe model."""
    for mid in shown:
        role, _, model_id = await rows.message(mid)
        if role == "assistant" and model_id and model_prefix and not model_id.startswith(model_prefix):
            return True
    return False


async def _history_note(change: dict, rows, in_full: bool = False) -> str:
    """Short note for a history change. `in_full`: a branch note carries the
    shown messages, since the agent never saw them."""
    kind, replaced, shown = change["kind"], change["replaced"], change["shown"]
    if kind == "regenerate":
        after = f" and the {_messages(len(replaced) - 1)} after it" if len(replaced) > 1 else ""
        return (f"[Open WebUI: the user asked for a new answer to the message below. "
                f"Your earlier answer to it{after} is no longer in the chat; answer it again.]")
    if kind == "edit":
        old = _history_quote(await rows.text(replaced[0]))
        after = f", and the {_messages(len(replaced) - 1)} after it are" if len(replaced) > 1 else " is"
        return (f"[Open WebUI: the user edited their message {old}. The message below replaces it; "
                f"the original{after} no longer in the chat.]")
    if kind == "deleted":
        gone = ("the last message you remember was" if len(replaced) == 1
                else f"the last {_messages(len(replaced))} you remember were")
        return (f"[Open WebUI: {gone} deleted from the chat. "
                f"The message below follows what is left.]")
    first_old = _history_quote(await rows.text(replaced[0]))
    first_new = _history_quote(await rows.text(shown[0]))
    if in_full:
        whole = await _shown_in_full(shown, rows)
        if whole:
            return (f"[Open WebUI: the chat shows answers of several models side by side and the user "
                    f"went on from another one. {_messages(len(replaced))} from {first_old} on are no "
                    f"longer shown; it now shows {_messages(len(shown))} from {first_new} on, here in "
                    f"full:]\n\n{whole}\n\n[End of those messages. The user's new message follows.]")
    return (f"[Open WebUI: the user switched to another branch of the chat. {_messages(len(replaced))} "
            f"from {first_old} on are no longer shown; it now shows {_messages(len(shown))} from "
            f"{first_new} on, then the message below.]")


def _voice_note(metadata) -> str:
    """Note for an OWUI voice call (`features.voice`), else ""."""
    features = metadata.get("features") if isinstance(metadata, dict) else None
    if not (isinstance(features, dict) and features.get("voice") is True):
        return ""
    return ("[Open WebUI voice call: your reply will be read aloud. Answer in the user's language, "
            "in one to three short spoken sentences unless they ask for more. Plain speech only: "
            "no markdown, lists, tables, code, links or emoji. Say numbers and times the way you "
            "would say them out loud.]\n\n")


# The chat's system prompt. Open WebUI writes the prompts people set into the request's
# system message, and also its own instructions for features the agent doesn't get
# (voice mode, code interpreter, skills, knowledge, tool servers). So the Pipe reads
# the three people set from where they are kept, not from that message, and joins
# them in Open WebUI's order: the model's (Admin > Models), the chat's folder's, then
# the user's (the chat's Controls, else Settings > General).
SYSTEM_ROLE = "system"          # a chat message's role
OWUI_ADMIN_ROLE = "admin"       # an Open WebUI user's role
FOLDER_READ = "read"            # has_folder_access permission

async def _model_system_prompt(metadata: dict) -> str:
    """The prompt set on the model Open WebUI ran (a workspace model's own), read
    from its row as functions.py does: the model in the metadata has it removed
    (utils/models.py `public_model_params`)."""
    model = metadata.get("model") if isinstance(metadata.get("model"), dict) else {}
    if not model.get("id"):
        return ""
    try:
        from open_webui.models.models import Models
        row = await Models.get_model_by_id(model["id"])
        params = row.params.model_dump() if row and row.params else {}
        return params.get("system") or ""
    except Exception as ex:
        pipe_log(f"[system prompt] model {model['id']} not read: {ex!r}")
        return ""


def _user_system_prompt(metadata: dict) -> str:
    """The system messages the browser sent, before Open WebUI added its own:
    the chat's Controls prompt, else the user's (main.py `chat_context`)."""
    context = metadata.get("chat_context") if isinstance(metadata.get("chat_context"), dict) else {}
    texts = [_coerce_text(m.get("content")).strip() for m in context.get("messages") or []
             if isinstance(m, dict) and m.get("role") == SYSTEM_ROLE]
    return "\n".join(t for t in texts if t)


async def _folder_system_prompt(metadata: dict, chat_id: str | None, user_id: str | None) -> str:
    """The prompt of the chat's folder, with Open WebUI's access rule
    (middleware.py: a non-admin needs read access to the folder)."""
    try:
        from open_webui.models.chats import Chats
        from open_webui.models.folders import Folders
        from open_webui.models.users import Users
        from open_webui.utils.access_control.folders import has_folder_access
        folder_id = (await Chats.get_chat_folder_id(chat_id, user_id) if chat_id and user_id else None) \
            or metadata.get("folder_id")
        if not folder_id:
            return ""
        folder = await Folders.get_folder_by_id(folder_id)
        user = await Users.get_user_by_id(user_id) if user_id else None
        if not folder or not user:
            return ""
        if user.role != OWUI_ADMIN_ROLE and not await has_folder_access(user.id, folder, FOLDER_READ,
                                                                         db=None):
            return ""
        return (folder.data or {}).get("system_prompt") or ""
    except Exception as ex:
        pipe_log(f"[system prompt] folder of chat {str(chat_id)[:8]} not read: {ex!r}")
        return ""


async def _resolved_prompt(text: str, metadata: dict, user_id: str | None) -> str:
    """`text` with Open WebUI's prompt variables filled in, as it does for any model."""
    try:
        from open_webui.models.users import Users
        from open_webui.utils.payload import resolve_system_prompt
        user = await Users.get_user_by_id(user_id) if user_id else None
        return await resolve_system_prompt(text, metadata, user)
    except Exception as ex:
        pipe_log(f"[system prompt] variables not filled in: {ex!r}")
        return text


async def _system_prompt_note(metadata: dict, chat_id: str | None, user_id: str | None) -> str:
    """The chat's system prompt as a note for the agent, else "". OpenClaw has no
    per-request system prompt, so it goes before every message; the agent's own
    instructions still come first and win."""
    parts = []
    for text in (await _model_system_prompt(metadata),
                 await _folder_system_prompt(metadata, chat_id, user_id),
                 _user_system_prompt(metadata)):
        text = (await _resolved_prompt(text, metadata, user_id)).strip() if text else ""
        if text:
            parts.append(text)
    if not parts:
        return ""
    return ("[Open WebUI system prompt for this chat (set on the model, the chat's folder or by "
            "the user in Open WebUI; it comes with every message):]\n"
            + "\n".join(parts) + "\n[End of the system prompt. The user's message follows.]\n\n")


def _with_system_note(note: str, message: str) -> str:
    """`message` as sent to the Gateway: the system prompt note first, except on a
    command, which the Gateway reads from the message's start and would then miss."""
    return message if not note or _is_gateway_command(message) else note + message


# Why a new session gets the chat's earlier messages (`_history_seed`).
SEED_COPY = "copy"
SEED_COLUMN = "column"
SEED_TEMPORARY = "temporary"
_SEED_WHY = {
    SEED_COPY: ("this chat is a copy of another chat. You have not seen its earlier messages",
                "copied"),
    SEED_COLUMN: ("this chat shows answers of several models side by side, and you are one of "
                  "them. You have not seen its earlier messages", "earlier"),
    SEED_TEMPORARY: ("this is a temporary chat (a side chat opened from another chat, or a "
                     "temporary chat) that starts with messages you have not seen", "earlier"),
}


def _thread_is_finish(message):
    """Copied prompts may retain text but lose stock message metadata."""
    if message.get("role") != _ASSISTANT_ROLE:
        return False
    if (message.get("meta") or {}).get("openclaw_finish"):
        return True
    text = _coerce_text(message.get("content"))
    if f"/c/{_THREAD_PREFIX}" not in text:
        return False
    return all(re.fullmatch(r"\*\*.+\*\*: .+ \[.+\]\(/c/oc-thread-[0-9a-f]{32}\)", line.strip())
               for line in text.splitlines())


def _history_seed(messages: list, side_by_side: bool = False, kind: str | None = None) -> str:
    """Earlier messages for a new session, newest kept first within the cap.
    `side_by_side`: a new model column rather than a copied chat; `kind` names
    the reason outright (SEED_*)."""
    entries = []
    for m in messages:
        role = m.get("role")
        if _thread_is_finish(m):
            continue
        if role not in ("user", "assistant"):
            continue
        text = _DETAILS_BLOCK.sub("", _coerce_text(m.get("content"))).strip()
        if text:
            entries.append(f"{'User' if role == 'user' else 'Assistant'}: {text}")
    if not entries:
        return ""
    kept, used = [], 0
    for entry in reversed(entries):
        if used + len(entry) + 2 > HISTORY_SEED_MAX_CHARS:
            if not kept:   # the newest alone is too long: keep its end
                kept.append("…" + entry[-(HISTORY_SEED_MAX_CHARS - 1):])
            break
        kept.append(entry)
        used += len(entry) + 2
    left_out = len(entries) - len(kept)
    cut = f"; the oldest {_messages(left_out)} are left out to fit" if left_out else ""
    why, which = _SEED_WHY[kind or (SEED_COLUMN if side_by_side else SEED_COPY)]
    return (f"[Open WebUI: {why}, so here they are{cut}:]\n\n" + "\n\n".join(reversed(kept))
            + f"\n\n[End of the {which} messages. The user's new message follows.]")


async def _gateway_has_session(conn, session_key: str) -> bool | None:
    """Whether the Gateway has the session; None when the lookup failed. A caller
    seeds a session only on False: seeding one that exists would repeat the chat."""
    try:
        lst = await conn.send_request("sessions.list", {"search": session_key[-36:], "limit": 10},
                                      timeout=15)
    except Exception as ex:
        pipe_log(f"[history] session lookup for {session_key[-12:]} failed, not seeded: {ex!r}")
        return None
    return _lists_session(lst, session_key)


def _lists_session(lst: dict, session_key: str) -> bool:
    """Whether a sessions.list answer has `session_key`."""
    return any(r.get("key") == session_key for r in lst.get("sessions") or [])


# Temporary chats (Open WebUI's side chats and temporary chats) have no row, so
# nothing tells the Pipe when one is closed: the browser drops it without a word.
# Open WebUI forgets one TEMPORARY_CHAT_TTL after its last message (utils/chat.py)
# and refuses it from then on, so its session can never get a message again. Each
# session the Pipe makes for one is recorded here; on each of that user's messages,
# in any chat, their sessions whose chats Open WebUI has forgotten are deleted.
TEMPORARY_SESSIONS_FILE = "temporary-sessions.json"
# Open WebUI's prefixes, for a release without open_webui.utils.chat_id.
TEMPORARY_CHAT_ID_PREFIXES = ("temporary:", "local:")


def _is_temporary_chat(chat_id: str | None) -> bool:
    try:
        from open_webui.utils.chat_id import is_temporary_chat_id
    except ImportError:
        return bool(chat_id) and chat_id.startswith(TEMPORARY_CHAT_ID_PREFIXES)
    return is_temporary_chat_id(chat_id)


async def _temporary_chat_alive(request, chat_id: str) -> bool:
    """Whether Open WebUI still keeps the temporary chat; True when it can't tell.
    Without redis Open WebUI keeps them in each worker's memory (utils/chat.py), so
    with several workers this one's answer says nothing about the others' chats."""
    try:
        from open_webui.env import UVICORN_WORKERS
        from open_webui.utils.chat import get_temporary_chat
        redis = getattr(getattr(getattr(request, "app", None), "state", None), "redis", None)
        if redis is None and UVICORN_WORKERS > 1:
            return True
        return await get_temporary_chat(redis, chat_id) is not None
    except Exception as ex:
        pipe_log(f"[history] temporary chat {chat_id[:20]}: state unknown, kept: {ex!r}")
        return True


def _temporary_sessions_read(state_dir: str) -> dict:
    """The record as it is (written whole by os.replace, so no lock to read it)."""
    data = _read_json_file(os.path.join(state_dir, TEMPORARY_SESSIONS_FILE))
    return data if isinstance(data, dict) else {}


def _temporary_sessions_update(state_dir: str, change) -> dict:
    """Apply `change(records)` to the record under its lock; returns the result."""
    path = os.path.join(state_dir, TEMPORARY_SESSIONS_FILE)
    try:
        import fcntl
    except ImportError:
        fcntl = None
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    with open(path + ".lock", "a") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        data = _read_json_file(path)
        records = data if isinstance(data, dict) else {}
        change(records)
        _write_json_file(path, records)
        return records


# OpenClaw answers a lifecycle patch with "Session <key> changed before patch. Retry." while the session's
# last writes land (a run that just ended): list it again and retry within a second or two.
_SESSION_CHANGED = "changed before patch"
_SESSION_CHANGED_TRIES = 4
_SESSION_CHANGED_WAIT_S = 1.0


# Every session change on the Gateway (an archive, a delete, any client's) invalidates the plugin and exec
# approvals pending at that moment: the Gateway checks "requester authority" against a global access revision
# that each change bumps ("Approval requester authority changed": the tool call is blocked and the card the
# user answers is moot; OpenClaw 2026.10.10 and 2026.11.7, upstream #170994, fixed in 2026.12.1). So the Pipe
# deletes a session only when the Gateway lists no pending approval (asked of the Gateway, so another
# client's approval counts too), after waiting up to _QUIET_MAX_WAIT_S for it to clear.
_QUIET_POLL_S = 1.0
_QUIET_MAX_WAIT_S = 600.0
_APPROVAL_LIST_METHODS = ("plugin.approval.list", "exec.approval.list")
_APPROVAL_LIST_TIMEOUT_S = 10


class _ChangeHeldBack(Exception):
    """An approval was still pending at the cap: the session change is skipped (a delete leaves the session,
    a title attempt waits for the next turn)."""


async def _approvals_pending(conn) -> bool | None:
    """Whether the Gateway lists a pending approval; None when it cannot be asked."""
    offered = getattr(conn, "gateway_methods", None) or ()
    asked = False
    for method in _APPROVAL_LIST_METHODS:
        if method not in offered:
            continue
        try:
            rows = await conn.send_request(method, {}, timeout=_APPROVAL_LIST_TIMEOUT_S)
        except Exception:
            return None
        asked = True
        if isinstance(rows, dict):
            rows = [v for v in rows.values() if isinstance(v, list)]
        if rows and any(rows):
            return True
    return False if asked else None


async def _quiet_before_session_change(conn, turns_open=None, max_wait_s=None) -> None:
    """Returns when a session may be changed: no approval pending on the Gateway and, when `turns_open`
    is given, none of the caller's turns open. At the cap (`max_wait_s`, default _QUIET_MAX_WAIT_S) it raises
    _ChangeHeldBack if an approval is still pending, and goes ahead if open turns were the only reason to
    wait (or the Gateway cannot be asked)."""
    deadline = time.monotonic() + (_QUIET_MAX_WAIT_S if max_wait_s is None else max_wait_s)
    while True:
        pending = await _approvals_pending(conn) is True
        if not pending and not (turns_open and turns_open()):
            return
        if time.monotonic() >= deadline:
            if pending:
                raise _ChangeHeldBack()
            return
        await asyncio.sleep(_QUIET_POLL_S)


# The Pipe's own session changes (create, archive, delete of a title or temporary session) and its turns exclude
# each other: a change starts only when no turn is open and ends before a new turn starts (the turn waits, at most
# _TURN_START_WAIT_MAX_S), so a plugin approval a turn asks (always after its start) never overlaps one of them.
# Checking "no turn open" and then changing would not do: a turn that starts right after the check asks its
# approval while the change lands (pinned E2E 1: the next test starts as the last chat's title session is deleted).
_SESSION_CHANGING = 0
_TURN_START_WAIT_MAX_S = 3.0
_TURN_START_POLL_S = 0.01


@contextlib.asynccontextmanager
async def _quiet_session_change(conn, turns_open=None, max_wait_s=None):
    """`async with`: the body may change sessions. Raises _ChangeHeldBack (before the body) when an approval is
    pending at the cap."""
    global _SESSION_CHANGING
    deadline = time.monotonic() + (_QUIET_MAX_WAIT_S if max_wait_s is None else max_wait_s)
    while True:
        await _quiet_before_session_change(conn, turns_open, max(0.0, deadline - time.monotonic()))
        # No await between this check and the increment: a turn cannot start in between.
        if not (turns_open and turns_open()) or time.monotonic() >= deadline:
            break
    _SESSION_CHANGING += 1
    try:
        yield
    finally:
        _SESSION_CHANGING -= 1


async def _wait_for_no_session_change() -> None:
    """A turn starts only when none of the Pipe's own session changes is in progress (a few hundred
    milliseconds at most). Bounded on purpose: a user's turn is never held longer than the cap, and a log line
    says when the cap was hit with a change still running (that turn may lose an approval it asks meanwhile)."""
    deadline = time.monotonic() + _TURN_START_WAIT_MAX_S
    while _SESSION_CHANGING > 0 and time.monotonic() < deadline:
        await asyncio.sleep(_TURN_START_POLL_S)
    if _SESSION_CHANGING > 0:
        pipe_log(f"[warning] a turn starts with a session change still running after {_TURN_START_WAIT_MAX_S:g} s "
                 "(a slow Gateway): a plugin approval it asks in the next moments may be cancelled")


async def _delete_session(conn, session_key: str, session_change=None) -> bool:
    """Gone afterwards. Archive, then delete: an operator.write connection may
    delete only an archived session (sessions.delete `archivedOnly`).
    `session_change`, a callable returning an async context manager (`_quiet_session_change`), wraps every
    attempt's calls: the caller holds the delete back while it must not touch sessions (ELI-577c); the
    manager may raise _ChangeHeldBack to skip it."""
    for attempt in range(_SESSION_CHANGED_TRIES):
        try:
            async with (session_change() if session_change is not None else contextlib.nullcontext()):
                lst = await conn.send_request("sessions.list", {"search": session_key[-36:], "limit": 10},
                                              timeout=15)
                row = next((r for r in lst.get("sessions") or [] if r.get("key") == session_key), None)
                if row is None:
                    return True
                # OpenClaw 2026.10.10 refuses an archive without the session's id (a stale key must not hit a
                # replacement); the id the list just gave is that session's.
                named = {"expectedSessionId": row["sessionId"]} if row.get("sessionId") else {}
                await _run_request(conn, RUN_PATCH, {"key": session_key, "archived": True, **named}, timeout=15)
                await conn.send_request("sessions.delete", {"key": session_key, "archivedOnly": True,
                                                            "deleteTranscript": True, **named}, timeout=15)
                return True
        except _ChangeHeldBack:
            raise
        except Exception as ex:
            if _SESSION_CHANGED in str(ex) and attempt + 1 < _SESSION_CHANGED_TRIES:
                await asyncio.sleep(_SESSION_CHANGED_WAIT_S)
                continue
            pipe_log(f"[history] session {session_key[-24:]} not deleted: {ex!r}")
            return False
    return False


async def _delete_unless_approval_pending(conn, session_key: str, turns_open=None) -> bool:
    """The cleanup starts inside a turn of its own, so that turn must not hold it: `turns_open` tells
    whether ANOTHER turn is open (a pending approval always holds it). One still pending after the wait
    leaves the session and its record for the next turn."""
    try:
        return await _delete_session(conn, session_key,
                                     session_change=functools.partial(_quiet_session_change, conn, turns_open))
    except _ChangeHeldBack:
        pipe_log(f"[history] session {session_key[-24:]} left: an approval was still pending")
        return False


async def _temporary_sessions_tend(conn, request, state_dir: str, session_key: str, chat_id: str,
                                   user_id: str, turns_open=None) -> None:
    """On each of the user's turns: record the session if its chat is temporary, then
    delete the user's sessions whose chats Open WebUI forgot. Any chat's turn, so a
    side chat's session goes even if the user never opens another one. The file
    work runs off the event loop."""
    try:
        if _is_temporary_chat(chat_id):
            records = await asyncio.to_thread(_temporary_sessions_update, state_dir, lambda r: r.__setitem__(
                session_key, {"chat_id": chat_id, "user_id": user_id}))
        else:
            records = await asyncio.to_thread(_temporary_sessions_read, state_dir)
    except Exception as ex:
        pipe_log(f"[history] temporary sessions not read: {ex!r}")
        return
    gone = [key for key, rec in records.items()
            if key != session_key and isinstance(rec, dict) and rec.get("user_id") == user_id
            and not await _temporary_chat_alive(request, rec.get("chat_id") or "")]
    deleted = [key for key in gone if await _delete_unless_approval_pending(conn, key, turns_open)]
    if deleted:
        await asyncio.to_thread(_temporary_sessions_update, state_dir,
                                lambda r: [r.pop(key, None) for key in deleted])
        pipe_log(f"[history] deleted {len(deleted)} session(s) of temporary chats Open WebUI forgot")


async def _history_prefix(conn, state_dir: str, chat_id: str | None, session_key: str,
                          metadata: dict, messages: list, column: int = 0, model=None,
                          command: str | None = None) -> str:
    """Prefix that syncs the agent with the chat ("" normally); updates the line.
    `command`: the message is a Gateway command, which goes as typed (the Gateway
    reads it from the message's start): it gets no note and leaves the line where
    the agent's memory is, so the next message's note compares the chat as it is
    then with what the agent saw (ELI-376). A reset (/new) moves the line here:
    the session starts afresh."""
    user_id = metadata.get("user_message_id")
    reply_id = metadata.get("message_id")
    if not (chat_id and user_id and reply_id):
        return ""   # not a user's turn in a saved chat (e.g. a scheduled turn)
    line_id = _history_line_id(chat_id, column)
    line = _history_line_read(state_dir, line_id)
    if line.get("reply") == reply_id:
        return line.get("prefix") or ""   # Open WebUI's second call for this reply
    if command is not None:
        if _is_gateway_reset(command):
            line = {"tail": [user_id, reply_id]}
        else:
            line = {**line, "commands": ((line.get("commands") or []) + [user_id, reply_id])[-HISTORY_TAIL_MAX:]}
        _history_line_write(state_dir, line_id, {**line, "reply": reply_id, "prefix": ""})
        return ""
    rows = _owui_history_rows(chat_id)
    um = metadata.get("user_message") if isinstance(metadata.get("user_message"), dict) else {}
    user_parent = um.get("parentId")
    prefix = ""
    try:
        change = await _history_change(line["tail"], user_id, reply_id, rows, user_parent,
                                       line.get("commands") or ())
        if change["kind"]:
            in_full = False
            if change["kind"] == "branch":
                prefixed = isinstance(model, str) and "." in model
                in_full = (len(um.get("models") or []) > 1 or await _shown_from_other_model(
                    change["shown"], rows, model.split(".", 1)[0] + "." if prefixed else None))
            prefix = await _history_note(change, rows, in_full) + "\n\n"
            pipe_log(f"[history] chat {chat_id[:8]}: {change['kind']}, {len(change['replaced'])} "
                     f"replaced, {len(change['shown'])} shown")
        elif not line["tail"] and len(messages) > 1 and column \
                and await _gateway_has_session(conn, session_key) is False:
            seed = _history_seed(messages[:-1], side_by_side=True)
            if seed:
                prefix = seed + "\n\n"
                pipe_log(f"[history] chat {chat_id[:8]}: new model column {column}, "
                         f"seeding {len(seed)} chars")
        elif not line["tail"] and len(messages) > 1 and _is_temporary_chat(chat_id) \
                and await _gateway_has_session(conn, session_key) is False:
            # A side chat: the earlier messages are the chat it was opened from. Its own
            # session (the key is its own chat id), never that chat's.
            seed = _history_seed(messages[:-1], kind=SEED_TEMPORARY)
            if seed:
                prefix = seed + "\n\n"
                pipe_log(f"[history] chat {chat_id[:20]}: temporary, seeding {len(seed)} chars")
        elif not line["tail"] and len(messages) > 1 and await rows.origin() \
                and await _gateway_has_session(conn, session_key) is False:
            seed = _history_seed(messages[:-1])
            if seed:
                prefix = seed + "\n\n"
                pipe_log(f"[history] chat {chat_id[:8]}: a copy, seeding {len(seed)} chars")
    except Exception as ex:
        pipe_log(f"[history] chat {chat_id[:8]}: could not compare with the line: {ex!r}")
        return ""
    _history_line_write(state_dir, line_id, {"tail": change["tail"], "reply": reply_id,
                                             "prefix": prefix})
    return prefix


def _owui_history_rows(chat_id: str):
    return _OwuiHistoryRows(chat_id)


# What a regenerated reply to another session's message says instead (ELI-589).
REGENERATE_ROW_NOTE = ("_This reply answered a message another session sent, which can't be sent again. "
                       "To ask for a new answer, send a message._")


# The user turn's provenance when its meta could not be read: not typed by the user as far as we know (ELI-593).
INTERNAL_UNKNOWN = "unknown"
META_READ_RETRY_S = 0.2


async def _user_turn_meta(metadata: dict) -> dict | None:
    """The `meta` of this request's user turn ({} without a saved chat or message rows), or None when it cannot
    be read: no user turn id, no row, or a read that failed twice. Its provenance is then unknown, and an
    unknown message is not claimed as typed (ELI-593)."""
    chat_id, user_id = metadata.get("chat_id"), metadata.get("user_message_id")
    if not chat_id or _is_temporary_chat(str(chat_id)):
        return {}
    if not user_id:
        return None if _owui_keeps_rows() else {}
    rows = _owui_history_rows(chat_id)
    for attempt in range(2):
        try:
            meta = await rows.meta(user_id)
            return meta if isinstance(meta, dict) else {}
        except MetaReadError as ex:
            pipe_log(f"[history] chat {chat_id[:8]}: the user turn's meta could not be read ({ex})"
                     + ("; retrying" if not attempt else "; its provenance is unknown"))
            if not attempt:
                await asyncio.sleep(META_READ_RETRY_S)
    return None


async def _answers_an_inter_session_row(metadata: dict) -> bool:
    """Whether this request's user turn is a row the Pipe wrote: only a regenerate of the reply under it
    asks for that. Open WebUI's own `send_message` rows carry no mark and go to the agent as before."""
    return bool((await _user_turn_meta(metadata) or {}).get(ROW_META_MARK))


def _internal_type(meta) -> str | None:
    """None for a message someone typed; for one Open WebUI marks internal (`meta.internal`: its
    `send_message` rows, sub-agent and timer reports), its `meta.type`, or "" without one (ELI-593).
    A meta that could not be read (None) is INTERNAL_UNKNOWN: fail closed, never claimed as typed."""
    if meta is None:
        return INTERNAL_UNKNOWN
    if not isinstance(meta, dict) or meta.get("internal") is not True:
        return None
    kind = meta.get("type")
    return kind if isinstance(kind, str) else ""


# ---------------------------------------------------------------------------
# A message sent from a page that missed a delivery (ELI-604)
# ---------------------------------------------------------------------------
# Another session's message, or a reply the agent started, goes under the chat's leaf while the user's
# page can still show the old one (a phone in the background misses the page's events). The page then
# sends with the old leaf as parent, and Open WebUI stores it there (`insert_chat_turn` keeps the page's
# parentId): two branches, "2/2", and the agent is told the user switched branch. The message goes to
# the end of the newer branch instead, as Open WebUI's own queue does for a running reply.

# Open WebUI's event that makes the user's open tabs load the chat again.
CHAT_RELOAD_EVENT = "chat:reload"


def _written_for_the_user(message: dict) -> bool:
    """A message no one typed in this chat: a reply the agent started, or a message Open WebUI marks
    internal (another session's message row, a `send_message` row). An Edit's original is typed."""
    if message.get("role") == _ASSISTANT_ROLE:
        return True
    return message.get("role") == _USER_ROLE and (message.get("meta") or {}).get("internal") is True


async def _chain_stale_send_now(chat_id: str, user_id: str, reply_id: str) -> str | None:
    """Move user message `user_id` to the end of the branch written beside it before it, under the chat's
    row lock; its new parent, or None when it stays. Only a message whose replies have not started moves
    (never a regenerate), and only after a branch no one typed (never an Edit's)."""
    from open_webui.models.chats import Chats
    from open_webui.models.chat_messages import ChatMessages

    async with Chats._chat_transaction(chat_id) as (db, chat):
        if chat is None:
            return None
        msgs = (await _owui_locked_history(db, chat, [user_id])).get("messages") or {}
        message = msgs.get(user_id) or {}
        parent_id = message.get("parentId")
        if message.get("role") != _USER_ROLE or not parent_id:
            return None
        reply_ids = list(message.get("childrenIds") or [])
        # Before Open WebUI 0.13.5 any read is the whole chat: only these ids are looked at.
        loaded = ((await _owui_locked_history(db, chat, reply_ids)).get("messages") or {}) if reply_ids else {}
        replies = [loaded.get(c) or {} for c in reply_ids]
        if reply_id not in reply_ids or any(r.get("done") is True or r.get("content") for r in replies):
            return None
        siblings = [c for c in ((await _owui_locked_history(db, chat, [parent_id])).get("messages") or {})
                    .get(parent_id, {}).get("childrenIds") or [] if c != user_id]
        if not siblings:
            return None
        sibling_rows = (await _owui_locked_history(db, chat, siblings)).get("messages") or {}
        newest = max(siblings, key=lambda c: (sibling_rows.get(c) or {}).get("timestamp") or 0)
        before = sibling_rows.get(newest) or {}
        if not _written_for_the_user(before) or (before.get("timestamp") or 0) > (message.get("timestamp") or 0):
            return None
        history = await _owui_locked_history(db, chat)
        msgs = history.setdefault("messages", {})
        leaf_id = _deepest_leaf_id(msgs, newest)
        if not leaf_id or leaf_id == user_id or user_id not in msgs or leaf_id not in msgs:
            return None
        old_parent, leaf = msgs.get(parent_id) or {}, msgs[leaf_id]
        changed = {
            user_id: {**msgs[user_id], "parentId": leaf_id},
            leaf_id: {**leaf, "childrenIds": [*(leaf.get("childrenIds") or []), user_id]},
        }
        if parent_id in msgs:
            changed[parent_id] = {**old_parent, "childrenIds": [
                c for c in old_parent.get("childrenIds") or [] if c != user_id]}
        msgs.update(changed)
        _owui_keep_locked_history(chat, history)
        chat.updated_at = int(time.time())
        # Open WebUI before 0.13.5 keeps message rows beside the blob too, and reads a parent from them first.
        for mid, m in changed.items():
            await ChatMessages.upsert_message(mid, chat_id, m.get("user_id") or chat.user_id, m, db=db)
        return leaf_id


async def _chain_stale_send(metadata: dict, emit) -> None:
    """A user turn's message that a stale page sent beside a newer branch goes after it; the page reloads
    to show it there, and `metadata`'s user message names its new parent, so the agent is not told of a
    branch switch. A failed check leaves the message where it is and the turn goes on."""
    chat_id, user_id, reply_id = (metadata.get(k) for k in ("chat_id", "user_message_id", "message_id"))
    if not (chat_id and user_id and reply_id) or _is_temporary_chat(str(chat_id)):
        return
    async def move_and_tell() -> None:
        # One shielded step: a cancel (Stop, Send now) never leaves a moved message the page does not know of.
        try:
            parent = await _chain_stale_send_now(chat_id, user_id, reply_id)
        except Exception as ex:
            pipe_log(f"[history] chat {chat_id[:8]}: could not check where message {user_id[:8]} belongs: {ex!r}")
            return
        if not parent:
            return
        if isinstance(metadata.get("user_message"), dict):
            metadata["user_message"]["parentId"] = parent
        pipe_log(f"[history] chat {chat_id[:8]}: message {user_id[:8]} was sent beside a newer branch; "
                 f"moved after {parent[:8]}")
        if emit:
            with contextlib.suppress(Exception):
                await emit({"type": CHAT_RELOAD_EVENT})

    await _uncancellable(move_and_tell())

