# BUILD FRAGMENT: assembled into openclaw_pipe.py by build.py (see src/frontmatter.txt).
# Messages kept in the chat while the Gateway is unreachable (ELI-504).
#
# A turn whose connect fails (`pending_retryable`) does not error. Its message
# id goes into the chat's `meta.openclaw_pending` (an ordered list) and the
# empty reply is marked `meta.delivery: "pending"`, with what the pipe needs to
# send it again. The chat stays the single source of truth: no queue of our
# own. One worker per process delivers the list's head once the Gateway is
# back, by running the stored turn through the pipe again (`_pending_run`), so
# the answer streams into the waiting bubble. The state is in Open WebUI's DB,
# so an Open WebUI restart or a redeploy loses nothing.
#
#   pending  -> sending  (`_pending_claim_head`: one claimer wins)
#   sending  -> delivered (`_pending_delivered`: chat.send was accepted)
#   sending  -> pending  (`_pending_release`: the Gateway went away again)
#
# Never twice: the claim is a compare-and-set under the chat's row lock, and the
# resend uses the first send's idempotency key (`pipe_run_id(..., at=sent_at)`),
# which the Gateway answers with the run it already has.

PENDING_META_KEY = "openclaw_pending"  # chat.meta: [{"id": message id, "at": send time, "function": its Pipe}]
PENDING_FUNCTION = "function"  # list entry: the id of the Pipe function that kept the message
PENDING_DELIVERY = "delivery"  # message meta
PENDING_STATE_PENDING = "pending"
PENDING_STATE_SENDING = "sending"
PENDING_STATE_DELIVERED = "delivered"
PENDING_STATE_STOPPED = "stopped"
PENDING_STATE_FAILED = "failed"
PENDING_LIVE_STATES = (PENDING_STATE_PENDING, PENDING_STATE_SENDING)
PENDING_PAYLOAD = "pending_payload"  # message meta: the turn to run again
PENDING_SENT_AT = "pending_sent_at"  # message meta: when the user sent it
PENDING_CLAIM = "pending_claim"  # message meta: {"proc", "at"} of the claimer
PENDING_ARMED = "pending_armed"  # message meta: the request's own save is behind us
PENDING_REQUEST = "pending_request"  # message meta: the Open WebUI task of the request that kept it
# Pipe metadata of a replay: the original send time.
PENDING_REPLAY_META = "openclaw_pending_sent_at"

# A claim nobody finished is taken over after this long. A claim of a process on this host that is
# gone (checked as the turn writers' are) is taken at once; one of a process that may still run is not.
PENDING_LEASE_S = 300
PENDING_TEXT_ITEM_PREFIX = "msg_pending_"
PENDING_ITEM_ADDED = "response.output_item.added"  # a Responses event the pipe yields for a card or a note
# A reply handed to the turn writer is waited for, polling its message, up to this long.
PENDING_WRITER_POLL_S = 5.0
PENDING_WRITER_WAIT_S = 7200
PENDING_BACKOFF_FIRST_S = 2.0
PENDING_BACKOFF_MAX_S = 60.0
PENDING_BACKOFF_FACTOR = 2
# A message kept for later holds its whole body (images included).
PENDING_PAYLOAD_MAX_BYTES = 16 * 1024 * 1024
PENDING_AGENT_NOTE = ("[system] The user wrote the message below at {when}. The Gateway was down, "
                      "so it reaches you late: answer it as written then.\n\n")
# Metadata a client may send with a message it held back itself (ELI-403's browser outbox): when
# the user wrote it. Seconds or milliseconds.
PENDING_SENT_AT_META = "sent_at"
PENDING_MILLISECONDS_FROM = 1e11
PENDING_TIME_FORMAT = "%H:%M"
PENDING_DAY_TIME_FORMAT = "%d/%m %H:%M"
PENDING_SECONDS_PER_DAY = 86400
PENDING_ERROR_TEXT = "**Error delivering your message:** {error}"
# What a kept message carries, for the send that comes later. Who sent it, the model and the chat are read
# again then (`_pending_turn`): a field is added here only when it says nothing about them.
PENDING_KEPT_BODY = ("messages", "reasoning_effort")
PENDING_KEPT_META = ("session_id", "features", "chat_context", "base_user_prompt", "sources", "variables",
                     "chat_variables")
PENDING_KEPT_INSIDE = {"features": ("voice",), "chat_context": ("messages",)}
# Open WebUI's `share_mode` of a shared chat or folder: others may write in it.
OWUI_SHARE_MODE = "share_mode"
OWUI_SHARE_CONTINUE = "continue"
# Of the user's message, what the pipe reads from a request's `user_message`.
PENDING_ASKED_FIELDS = ("id", "parentId", "models", "timestamp")
# Why a kept message is not sent (UI_TEXT).
PENDING_NO_SENDER = "pending_no_sender"
PENDING_NO_CHAT_ACCESS = "pending_no_chat_access"
PENDING_NO_MODEL = "pending_no_model"
# Not a Gateway failure: an earlier message of the chat still waits, so this one queues behind it.
PENDING_BEHIND_CODE = "earlier-message-waits"


def pending_retryable(ex) -> bool:
    """Whether waiting can fix this connect or send failure."""
    if not isinstance(ex, GatewayError):
        return False
    error = ex.error or {}
    return (error.get("code") in GATEWAY_UNREACHABLE_CODES or error.get("code") == PENDING_BEHIND_CODE
            or error.get("retryable") is True)


def _pending_when(sent_at: float, now: float | None = None) -> str:
    """The send time, with the day when it was not today."""
    now = time.time() if now is None else now
    same_day = time.strftime("%Y%m%d", time.localtime(sent_at)) == time.strftime("%Y%m%d", time.localtime(now))
    return time.strftime(PENDING_TIME_FORMAT if same_day else PENDING_DAY_TIME_FORMAT,
                         time.localtime(sent_at))


def pending_sent_note(sent_at: float, lang: str, now: float | None = None) -> str:
    return ui_text("pending_sent", lang, when=_pending_when(sent_at, now))


def pending_agent_note(sent_at: float, now: float | None = None) -> str:
    return PENDING_AGENT_NOTE.format(when=_pending_when(sent_at, now))


def pending_sent_time(metadata, now: float | None = None) -> float:
    """When the user wrote the message: the client's `sent_at` when it sends one, else the
    Open WebUI message's own timestamp, else now. Never later than now."""
    now = time.time() if now is None else now
    meta = metadata if isinstance(metadata, dict) else {}
    message = meta.get("user_message") if isinstance(meta.get("user_message"), dict) else {}
    for value in (meta.get(PENDING_SENT_AT_META), message.get("timestamp")):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return min(value / 1000 if value >= PENDING_MILLISECONDS_FROM else float(value), now)
    return now


def _pending_kept(body, metadata) -> dict:
    """The fields of a request that are kept with its message, and nothing else."""
    def only(source, keys) -> dict:
        return {k: source[k] for k in keys if k in source} if isinstance(source, dict) else {}
    meta = only(metadata, PENDING_KEPT_META)
    for key, inside in PENDING_KEPT_INSIDE.items():
        if key in meta:
            meta[key] = only(meta[key], inside)
    return {"body": only(body, PENDING_KEPT_BODY), "metadata": meta}


def _pending_payload(body, metadata) -> dict | None:
    """What a later send of this message needs of the request, as JSON; None when it is too big or
    cannot be stored."""
    try:
        payload = json.loads(json.dumps(_pending_kept(body, metadata), default=lambda _o: None))
        if len(json.dumps(payload)) > PENDING_PAYLOAD_MAX_BYTES:
            pipe_log("  pending: the message is too big to keep for later")
            return None
        return payload
    except Exception as ex:
        pipe_log(f"  pending: the message cannot be kept for later: {ex!r}")
        return None


def _pending_owns(stub: dict) -> bool:
    """A waiting reply is not an orphan: the worker delivers it."""
    return (stub.get("meta") or {}).get(PENDING_DELIVERY) in PENDING_LIVE_STATES


_PENDING_SENT: dict = {}


def _pending_sent_event(message_id: str) -> asyncio.Event:
    """Set when `message_id`'s message reached the Gateway (`_pending_delivered`)."""
    return _PENDING_SENT.setdefault(message_id, asyncio.Event())


# ── The state, under the chat's row lock ──

async def _pending_txn(chat_id: str, edit):
    return await _uncancellable(_pending_txn_now(chat_id, edit))


async def _pending_txn_now(chat_id: str, edit):
    """Run `edit(messages, chat_meta) -> (result, {message_id: fields})` in one transaction:
    it may change `chat_meta` in place, and the fields are saved into their messages as
    Open WebUI's own upsert does. None when the chat is not saved."""
    from open_webui.models.chats import Chats
    from open_webui.models.chat_messages import ChatMessages
    from sqlalchemy.orm.attributes import flag_modified

    async with Chats._chat_transaction(chat_id) as (db, chat):
        if chat is None:
            return None
        history = await _owui_locked_history(db, chat)
        was_meta = chat.meta or {}
        chat_meta = dict(was_meta)
        result, saves = edit(history.get("messages") or {}, chat_meta)
        if not saves and chat_meta == was_meta:
            return result  # nothing changed: the chat is not rewritten
        for message_id, fields in saves.items():
            message = Chats.upsert_message_to_history(history, message_id, Chats._clean_null_bytes(fields))
            await ChatMessages.upsert_message(message_id, chat_id, message.get("user_id") or chat.user_id,
                                              message, db=db)
        _owui_keep_locked_history(chat, history)
        chat.meta = chat_meta
        flag_modified(chat, "meta")
        chat.updated_at = int(time.time())
        return result


def _pending_queue_of(chat_meta: dict) -> list:
    queue = chat_meta.get(PENDING_META_KEY)
    return [e for e in queue if isinstance(e, dict) and e.get("id")] if isinstance(queue, list) else []


def _pending_is_own(entry: dict) -> bool:
    """Whether this Pipe function kept the message: another one's is delivered by that one, with its own
    Gateway and models. An entry from before the function was recorded is nobody's until
    `_pending_recover` gives it to the function its reply's model belongs to."""
    return entry.get(PENDING_FUNCTION) == _composer_own_function_id()


def _pending_set_queue(chat_meta: dict, queue: list) -> None:
    """The list into the chat's meta; an empty one is not written where there was none."""
    if queue or PENDING_META_KEY in chat_meta:
        chat_meta[PENDING_META_KEY] = queue


def _pending_meta_without(meta: dict, *keys) -> dict:
    return {k: v for k, v in meta.items() if k not in keys}


async def _pending_enqueue(chat_id: str, message_id: str, payload: dict, sent_at: float,
                           request_task_id: str | None = None) -> bool:
    """Keep the message: listed in the chat and marked on its reply, with its payload."""
    def edit(messages, chat_meta):
        message = messages.get(message_id)
        if message is None:
            return False, {}
        queue = _pending_queue_of(chat_meta)
        if not any(e["id"] == message_id for e in queue):
            queue.append({"id": message_id, "at": sent_at, PENDING_FUNCTION: _composer_own_function_id()})
        _pending_set_queue(chat_meta, queue)
        meta = _pending_meta_without(message.get("meta") or {}, PENDING_CLAIM, PENDING_ARMED)
        return True, {message_id: {"meta": {**meta, PENDING_DELIVERY: PENDING_STATE_PENDING,
                                            PENDING_SENT_AT: sent_at, PENDING_PAYLOAD: payload,
                                            PENDING_REQUEST: request_task_id}}}
    try:
        return bool(await _pending_txn(chat_id, edit))
    except Exception as ex:
        pipe_log(f"  pending: keeping {message_id[:8]}... failed: {ex!r}")
        return False


async def _pending_arm(chat_id: str, message_id: str) -> bool:
    """After the request's own end-of-reply save (which writes `done: true`): the reply
    waits (`done: false`) and the worker may claim it."""
    def edit(messages, chat_meta):
        message = messages.get(message_id) or {}
        meta = message.get("meta") or {}
        if meta.get(PENDING_DELIVERY) != PENDING_STATE_PENDING:
            return False, {}
        return True, {message_id: {"done": False, "meta": {**meta, PENDING_ARMED: True}}}
    return bool(await _pending_txn(chat_id, edit))


def _pending_claim_stale(held: dict, proc: str, now: float) -> bool:
    """Whether a recorded claim may be taken over: its lease ran out, or its process is gone.
    A process of this host and boot is looked up as the turn writers' are; one elsewhere may
    still run, so only its lease ends the claim."""
    if now - held.get("at", 0) > PENDING_LEASE_S:
        return True
    owner = held.get("proc") or ""
    if owner == proc:
        return False
    m = _WRITER_ID_RE.match(owner)
    import socket
    if not m or (m.group("host"), m.group("boot")) != (socket.gethostname(), _boot_id()):
        return False
    return int(m.group("pid")) == os.getpid() or _proc_start(int(m.group("pid"))) != m.group("start")


async def _pending_claim_head(chat_id: str, proc: str, now: float, mine=_pending_is_own) -> dict | None:
    """The chat's first waiting message of this Pipe function (or whose entry is `mine`), claimed for `proc`: {chat_id, message_id, payload, sent_at,
    user_id, model, asked, authors}, the last four as the chat has them now, or None (nothing waits,
    it is not armed yet, or somebody else holds it).
    Entries whose reply is gone or was ended meanwhile are dropped on the way."""
    def edit(messages, chat_meta):
        queue = _pending_queue_of(chat_meta)
        saves: dict = {}
        claim = None
        for entry in [e for e in queue if mine(e)]:
            head = entry["id"]
            message = messages.get(head)
            meta = (message or {}).get("meta") or {}
            if message is None or meta.get(PENDING_DELIVERY) not in PENDING_LIVE_STATES:
                queue.remove(entry)
                continue
            if meta.get(PENDING_ARMED) and message.get("done") is True:
                # Finished by the page (a Stop saved it): never sent.
                saves[head] = {"meta": {**_pending_meta_without(meta, PENDING_PAYLOAD, PENDING_CLAIM),
                                        PENDING_DELIVERY: PENDING_STATE_STOPPED}}
                queue.remove(entry)
                continue
            held_live = (meta.get(PENDING_DELIVERY) == PENDING_STATE_SENDING
                         and not _pending_claim_stale(meta.get(PENDING_CLAIM) or {}, proc, now))
            if meta.get(PENDING_ARMED) and not held_live:
                saves[head] = {"meta": {**meta, PENDING_DELIVERY: PENDING_STATE_SENDING,
                                        PENDING_CLAIM: {"proc": proc, "at": now}}}
                payload = meta.get(PENDING_PAYLOAD)
                claim = {"chat_id": chat_id, "message_id": head,
                         "payload": payload if isinstance(payload, dict) else {},
                         "sent_at": meta.get(PENDING_SENT_AT), "user_id": message.get("user_id"),
                         "model": message.get("model"), "asked": messages.get(message.get("parentId")) or {},
                         "authors": _message_authors(messages)}
            break
        _pending_set_queue(chat_meta, queue)
        return claim, saves
    return await _pending_txn(chat_id, edit)


def _pending_held_by_other(meta: dict, proc: str | None) -> bool:
    """The claim on the message is another process's: this one has no say."""
    owner = (meta.get(PENDING_CLAIM) or {}).get("proc")
    return proc is not None and owner is not None and owner != proc


async def _pending_release(chat_id: str, message_id: str, proc: str | None = None) -> None:
    """The send did not happen (the Gateway is away again): back to waiting."""
    def edit(messages, chat_meta):
        meta = (messages.get(message_id) or {}).get("meta") or {}
        if meta.get(PENDING_DELIVERY) != PENDING_STATE_SENDING or _pending_held_by_other(meta, proc):
            return None, {}
        return None, {message_id: {"meta": {**_pending_meta_without(meta, PENDING_CLAIM),
                                            PENDING_DELIVERY: PENDING_STATE_PENDING}}}
    try:
        await _pending_txn(chat_id, edit)
    except Exception as ex:
        pipe_log(f"  pending: releasing {message_id[:8]}... failed: {ex!r}")


async def _pending_delivered(chat_id: str, message_id: str, state: str = PENDING_STATE_DELIVERED,
                             proc: str | None = None) -> None:
    """The message is off the list: the Gateway has it (or, for another `state`, it will not
    be sent again). Left to the process that holds the claim when it is another one."""
    def edit(messages, chat_meta):
        if _pending_held_by_other((messages.get(message_id) or {}).get("meta") or {}, proc):
            return None, {}
        chat_meta[PENDING_META_KEY] = [e for e in _pending_queue_of(chat_meta) if e["id"] != message_id]
        message = messages.get(message_id)
        if message is None:
            return None, {}
        meta = _pending_meta_without(message.get("meta") or {}, PENDING_PAYLOAD, PENDING_CLAIM, PENDING_ARMED)
        return None, {message_id: {"meta": {**meta, PENDING_DELIVERY: state}}}
    try:
        await _pending_txn(chat_id, edit)
    except Exception as ex:
        pipe_log(f"  pending: marking {message_id[:8]}... delivered failed: {ex!r}")
    if state == PENDING_STATE_DELIVERED:
        _pending_sent_event(message_id).set()


async def _pending_waiting(chat_id: str) -> bool:
    """Whether an earlier message of this chat still waits for this Pipe function: a new one goes behind it."""
    try:
        from sqlalchemy import select
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat
        async with get_async_db_context() as db:
            meta = (await db.execute(select(Chat.meta).where(Chat.id == chat_id))).scalar_one_or_none()
        return any(_pending_is_own(e) for e in _pending_queue_of(meta or {}))
    except Exception as ex:
        pipe_log(f"  pending: reading the chat's list failed: {ex!r}")
        return False


async def _pending_let_go(chat_id: str, message_id: str) -> bool:
    """End the waiting of a reply its chat's list no longer has: no worker will ever find it. Decided under
    the chat's lock, where the list and the mark are always written together. False: it is listed, or
    does not wait."""
    def edit(messages, chat_meta):
        meta = (messages.get(message_id) or {}).get("meta") or {}
        if (meta.get(PENDING_DELIVERY) not in PENDING_LIVE_STATES
                or any(e["id"] == message_id for e in _pending_queue_of(chat_meta))):
            return False, {}
        return True, {message_id: {"meta": {
            **_pending_meta_without(meta, PENDING_PAYLOAD, PENDING_CLAIM, PENDING_ARMED),
            PENDING_DELIVERY: PENDING_STATE_FAILED}}}
    return bool(await _pending_txn(chat_id, edit))


# ── The turn runs again ──

async def _pending_emitter(chat_id: str, message_id: str, user_id: str | None):
    """Open WebUI's own emitter for the message: statuses are saved and shown as in a request."""
    from open_webui.socket.main import get_event_emitter
    return await get_event_emitter(
        {"chat_id": chat_id, "message_id": message_id, "user_id": user_id}, update_db=True)


def _pending_fold(output: list, chunk) -> bool:
    """Fold one thing the pipe yielded into the reply's `output`, as Open WebUI's middleware
    does for a request: text goes into a message item, a Responses `added` event (a tool card,
    a note) replaces its item or is appended. True when `output` changed."""
    if isinstance(chunk, str):
        if not chunk:
            return False
        last = output[-1] if output else None
        if last and last.get("type") == OUTPUT_MESSAGE_ITEM and str(last.get("id", "")).startswith(PENDING_TEXT_ITEM_PREFIX):
            last["content"][0]["text"] += chunk
        else:
            output.append({"type": OUTPUT_MESSAGE_ITEM, "id": f"{PENDING_TEXT_ITEM_PREFIX}{uuid.uuid4().hex[:12]}",
                           "status": "completed", "role": "assistant",
                           "content": [{"type": "output_text", "text": chunk}]})
        return True
    if isinstance(chunk, dict) and chunk.get("type") == PENDING_ITEM_ADDED \
            and isinstance(chunk.get("item"), dict):
        item = copy.deepcopy(chunk["item"])
        at = next((n for n, i in enumerate(output) if item.get("id") and i.get("id") == item["id"]), None)
        if at is None:
            output.append(item)
        else:
            output[at] = item
        return True
    return False


async def _pending_wait_writer(chat_id: str, message_id: str) -> None:
    """The turn writer has the reply (an event gap handed it over): wait until it saves it
    finished, so the chat's next message is not sent into the same run."""
    from open_webui.models.chats import Chats
    deadline = time.monotonic() + PENDING_WRITER_WAIT_S
    while time.monotonic() < deadline:
        message = await Chats.get_message_by_id_and_message_id(chat_id, message_id)
        if message is None or message.get("done") is True:
            return
        await asyncio.sleep(PENDING_WRITER_POLL_S)


class _PendingNotSent(Exception):
    """A kept message that is not sent. `reason` is its line in UI_TEXT, shown in the reply."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _message_authors(messages: dict) -> set:
    """The user ids on a chat's messages."""
    return {m["user_id"] for m in messages.values() if m.get("user_id")}


async def _pending_only_owner_writes(chat, authors: set) -> bool:
    """Whether nobody but its owner can write in this chat, or did: it is not shared, its folder is the
    owner's and does not let others continue its chats, and it holds no message of anybody else."""
    from open_webui.models.folders import Folders
    from open_webui.models.shared_chats import SharedChats
    if authors - {chat.user_id} or await SharedChats.get_by_chat_id(chat.id):
        return False
    if not chat.folder_id:
        return True
    folder = await Folders.get_folder_by_id(chat.folder_id)
    return bool(folder and folder.user_id == chat.user_id
                and (folder.data or {}).get(OWUI_SHARE_MODE) != OWUI_SHARE_CONTINUE)


async def _reply_user(chat, user_id: str | None, authors: set):
    """The Open WebUI user a reply was made for, read now: `user_id` is the reply's own, `authors` the ids on
    the chat's messages. Open WebUI writes that id itself, whoever saves the chat; before 0.13.5 the first
    reply of a new chat can lack it, and is its owner's when nobody else can write there. Raises
    `_PendingNotSent` when the user is not known or can no longer write in the chat."""
    from open_webui.models.chats import Chats
    from open_webui.models.users import Users
    if not user_id and await _pending_only_owner_writes(chat, authors):
        user_id = chat.user_id
    user = await Users.get_user_by_id(user_id) if user_id else None
    if user is None:
        raise _PendingNotSent(PENDING_NO_SENDER)
    if await Chats.get_accessible_chat_by_id(chat.id, user, permission="write", chat=chat) is None:
        raise _PendingNotSent(PENDING_NO_CHAT_ACCESS)
    return user


async def _pending_model(user, model_id) -> str:
    """The Pipe's model that `model_id` runs, when `user` may use it now: Open WebUI's own check for a
    request (functions.py)."""
    from fastapi import HTTPException
    from open_webui.config import BYPASS_ADMIN_ACCESS_CONTROL
    from open_webui.env import BYPASS_MODEL_ACCESS_CONTROL
    from open_webui.models.models import Models
    from open_webui.utils.access_control import check_model_access
    row = await Models.get_model_by_id(model_id) if model_id else None
    try:
        await check_model_access(user, row, BYPASS_MODEL_ACCESS_CONTROL or (
            user.role == OWUI_ADMIN_ROLE and BYPASS_ADMIN_ACCESS_CONTROL))
    except HTTPException as ex:
        raise _PendingNotSent(PENDING_NO_MODEL) from ex
    runs = str((row.base_model_id if row else None) or model_id or "")
    if not runs.startswith(tuple(_own_model_prefixes())):
        raise _PendingNotSent(PENDING_NO_MODEL)
    return runs


async def _pending_turn(chat, claim: dict) -> tuple[dict, dict, dict]:
    """(body, metadata, user) of a claimed message's send: what was kept with it, and the user, the model
    and the chat as Open WebUI has them now. Raises `_PendingNotSent` when it may not go."""
    user = await _reply_user(chat, claim["user_id"], claim["authors"])
    model = await _pending_model(user, claim["model"])
    kept = _pending_kept(claim["payload"].get("body"), claim["payload"].get("metadata"))
    asked = {k: claim["asked"][k] for k in PENDING_ASKED_FIELDS if k in claim["asked"]}
    metadata = {**kept["metadata"], "chat_id": chat.id, "message_id": claim["message_id"], "user_id": user.id,
                "user_message_id": asked.get("id"), "user_message": asked, "folder_id": chat.folder_id,
                "model": {"id": claim["model"]}, PENDING_REPLAY_META: claim["sent_at"]}
    return {**kept["body"], "model": model}, metadata, user.model_dump()


async def _pending_finish(emit, claim: dict, text: str, output: list) -> None:
    """The reply ends here, with `text` (and `output`) when there is any."""
    fields = {"done": True}
    if text.strip() or output:
        fields.update(content=text, output=output)
    await _owui_upsert_message(claim["chat_id"], claim["message_id"], fields)
    await emit({"type": "status", "data": {"description": "", "done": True}})
    await _emit_completion(emit, {"done": True, "content": text, **({"output": output} if output else {})})


async def _pending_refuse(chat, claim: dict, reason: str) -> None:
    """A kept message that may not go: off the list, and its reply says why (to the chat's owner when
    its sender is not known)."""
    chat_id, message_id = claim["chat_id"], claim["message_id"]
    pipe_log(f"  pending: {message_id[:8]}... in chat {chat_id[:8]}... is not sent ({reason})")
    await _pending_delivered(chat_id, message_id, PENDING_STATE_FAILED, proc=_pending_process_token())
    text = ui_text(reason, ui_lang(claim["payload"].get("metadata")))
    output: list = []
    _pending_fold(output, text)
    shown_to = chat.user_id if reason == PENDING_NO_SENDER else claim["user_id"] or chat.user_id
    emit = await _pending_emitter(chat_id, message_id, shown_to)
    await _pending_finish(emit, claim, text, output)


async def _pending_run(pipe, claim: dict) -> bool:
    """Run the kept turn through the pipe, with no request of Open WebUI's: its text and tool cards
    go into the waiting reply as a request's would, and the reply is finished at the end. The
    pipe flips `delivery` itself once chat.send was accepted (`_pending_delivered`). What the turn
    did decides the rest, not what it showed: it went back to waiting (`turn.deferred`, already
    released), the turn writer took the reply over (`turn.handed_over`, left open), or it ended
    here, sent or with an error."""
    from open_webui.models.chats import Chats
    chat_id, message_id = claim["chat_id"], claim["message_id"]
    try:
        chat = await Chats.get_chat_by_id(chat_id)
        if chat is None:  # Open WebUI answers a failed read the same way: the message keeps waiting
            raise LookupError("the chat could not be read")
        body, metadata, user = await _pending_turn(chat, claim)
    except _PendingNotSent as ex:
        await _pending_refuse(chat, claim, ex.reason)
        return False
    except Exception as ex:
        pipe_log(f"  pending: {message_id[:8]}... in chat {chat_id[:8]}... could not be prepared, it waits: {ex!r}")
        await _pending_release(chat_id, message_id, _pending_process_token())
        return False
    user_id = user["id"]
    emit = await _pending_emitter(chat_id, message_id, user_id)
    turn = _TurnState()
    text, output, sent_output = "", [], []
    try:
        # A replayed message is a turn like any other: it starts outside a running session change and
        # counts as open (a plugin approval it asks must not meet one).
        async with _turn_in_flight(), contextlib.aclosing(pipe._pipe_impl(
            body, emit, __event_call__=None, __user__=user,
            __metadata__=metadata, __request__=None, __task__=None, _turn=turn,
        )) as turn_gen:
            async for chunk in turn_gen:
                text += chunk if isinstance(chunk, str) else ""
                if _pending_fold(output, chunk):
                    for event in _relay_output_events(sent_output, output):
                        await emit({"type": "response:completion", "data": event})
                    sent_output = copy.deepcopy(output)
    except Exception as ex:
        pipe_log(f"  pending: the kept turn of {message_id[:8]}... failed: {ex!r}")
        if not turn.deferred and not turn.handed_over:
            error = PENDING_ERROR_TEXT.format(error=ex)
            text += error
            _pending_fold(output, error)
    sent = _pending_sent_event(message_id).is_set()
    _PENDING_SENT.pop(message_id, None)
    if turn.deferred:
        return False  # the Gateway went away again: the pipe put it back to waiting
    if turn.handed_over:
        await _pending_wait_writer(chat_id, message_id)  # the turn writer finishes this reply
        return sent
    if not sent:
        await _pending_delivered(chat_id, message_id, PENDING_STATE_FAILED, proc=_pending_process_token())
    await _pending_finish(emit, claim, text, output)
    if sent and getattr(pipe.valves, "PUBLISH_CHAT_FINISHED", False):
        await _publish_chat_finished(chat_id, message_id, user_id)
    pipe_log(f"  pending: {message_id[:8]}... in chat {chat_id[:8]}...: "
             f"{'delivered' if sent else 'ended with an error'} ({len(text)} chars)")
    return sent


async def _pending_arm_after_request(pipe, ref: dict) -> None:
    """The deferred request's own save comes first, then the reply waits and the worker wakes."""
    request = _owui_request_task(ref.get("request_task_id"))
    if request is not None and not request.done():
        await asyncio.wait({request})
    try:
        if await _pending_arm(ref["chat_id"], ref["message_id"]):
            await _relay_emit_event(ref["user_id"], ref["chat_id"], ref["message_id"],
                                    {"type": "chat:completion", "data": {"content": "", "done": False}})
    except Exception as ex:
        pipe_log(f"  pending: waiting for the gateway, {ref['message_id'][:8]}... not armed: {ex!r}")
        return
    _ensure_pending_delivery(pipe, force=True)


# ── The worker: once per process ──

def _pending_process_token() -> str:
    """Names this Open WebUI process; a claim of another one is dead."""
    try:
        import open_webui.socket.main as holder
    except Exception:
        holder = sys.modules[__name__]
    token = getattr(holder, "_openclaw_pending_proc", None)
    if token is None:
        token = turn_writer_id()
        setattr(holder, "_openclaw_pending_proc", token)
    return token


async def _pending_lists() -> dict:
    """{chat id: its list} of the chats with one. It asks the chats, not the unfinished replies' models: a
    workspace model can change or go while a message waits. Reads each chat's `meta` (a few bytes) only."""
    from sqlalchemy import String, cast, select
    from open_webui.internal.db import get_async_db_context
    from open_webui.models.chats import Chat
    async with get_async_db_context() as db:
        rows = (await db.execute(select(Chat.id, Chat.meta).where(
            cast(Chat.meta, String).like(f"%{PENDING_META_KEY}%")))).all()
    return {chat_id: queue for chat_id, meta in rows if (queue := _pending_queue_of(meta or {}))}


async def _pending_chats() -> list:
    """Chats with a message this Pipe function kept."""
    return [chat_id for chat_id, queue in (await _pending_lists()).items() if any(map(_pending_is_own, queue))]


async def _pending_adopt_unnamed(chat_id: str, message_ids: set) -> None:
    """Record this Pipe function on the chat's entries in `message_ids` that name none."""
    def edit(_messages, chat_meta):
        _pending_set_queue(chat_meta, [
            {**e, PENDING_FUNCTION: _composer_own_function_id()}
            if not e.get(PENDING_FUNCTION) and e["id"] in message_ids else e
            for e in _pending_queue_of(chat_meta)])
        return None, {}
    await _pending_txn(chat_id, edit)


async def _pending_functions(chat_id: str, message_ids: list) -> tuple[dict, set]:
    """({message id: the function its reply's model belongs to now, "" when it has none}, the ids of all
    functions Open WebUI has, switched off or not). A failed read raises: nothing is decided on it."""
    from sqlalchemy import select
    from open_webui.internal.db import get_async_db_context
    from open_webui.models.chat_messages import ChatMessage
    from open_webui.models.functions import Function
    from open_webui.models.models import Model
    rows_of = {f"{chat_id}-{m}": m for m in message_ids}
    async with get_async_db_context() as db:
        rows = (await db.execute(
            select(ChatMessage.id, ChatMessage.model_id, Model.base_model_id)
            .outerjoin(Model, Model.id == ChatMessage.model_id).where(ChatMessage.id.in_(rows_of)))).all()
        functions = set((await db.execute(select(Function.id))).scalars().all())
    named = {rows_of[row_id]: (base or model or "").partition(MODEL_ID_SEPARATOR)[0] for row_id, model, base in rows}
    return {m: named.get(m, "") for m in message_ids}, functions


async def _pending_end_nobodys(chat_id: str, queue: list) -> None:
    """The chat's entries that are not this Pipe function's: one that names no function is taken when its
    reply's model is ours; one whose function is deleted, or that names none and has no function's model
    any more, will be delivered by nobody, and its reply says so. A function that is only switched off
    keeps its messages."""
    others = [e for e in queue if not _pending_is_own(e)]
    if not others:
        return
    models, functions = await _pending_functions(chat_id, [e["id"] for e in others])
    function_of = {e["id"]: e.get(PENDING_FUNCTION) or models[e["id"]] for e in others}
    ours = {e["id"] for e in others
            if not e.get(PENDING_FUNCTION) and function_of[e["id"]] == _composer_own_function_id()}
    if ours:
        await _pending_adopt_unnamed(chat_id, ours)
    nobodys = {m for m, function in function_of.items() if m not in ours and function not in functions}
    if not nobodys:
        return
    from open_webui.models.chats import Chats
    chat = await Chats.get_chat_by_id(chat_id)
    if chat is None:
        return

    def mine(entry) -> bool:
        return entry["id"] in nobodys
    await _pending_arm_orphans(chat_id, mine)
    while (claim := await _pending_claim_head(chat_id, _pending_process_token(), time.time(), mine)) is not None:
        await _pending_refuse(chat, claim, PENDING_NO_MODEL)


async def _pending_arm_orphans(chat_id: str, mine=_pending_is_own) -> int:
    """Arm the chat's entries whose request ended before it armed them (Open WebUI went down in
    between): none of them is delivered otherwise. A request still running in this process
    arms its own."""
    def edit(messages, chat_meta):
        saves = {}
        for entry in _pending_queue_of(chat_meta):
            meta = (messages.get(entry["id"]) or {}).get("meta") or {}
            if (not mine(entry) or meta.get(PENDING_DELIVERY) != PENDING_STATE_PENDING
                    or meta.get(PENDING_ARMED)):
                continue
            request = _owui_request_task(meta.get(PENDING_REQUEST))
            if request is None or request.done():
                saves[entry["id"]] = {"done": False, "meta": {**meta, PENDING_ARMED: True}}
        return len(saves), saves
    return await _pending_txn(chat_id, edit) or 0


async def _pending_recover() -> int:
    """At a worker's start, once per load: settle the entries that are not this Pipe function's, then arm
    what a stopped Open WebUI left unarmed."""
    armed = 0
    for chat_id, queue in (await _pending_lists()).items():
        try:
            await _pending_end_nobodys(chat_id, queue)
        except Exception as ex:
            pipe_log(f"[pending] chat {chat_id[:8]}...: whose messages wait could not be settled: {ex!r}")
        armed += await _pending_arm_orphans(chat_id)
    if armed:
        pipe_log(f"[pending] armed {armed} message(s) a stopped Open WebUI left unarmed")
    return armed


# The delivery run of each chat that has one going. The next message of a chat goes once it
# ended: sent while the first still runs, it would be steered into that run and answered in
# the first one's reply.
_pending_runs: dict = {}


async def _pending_pass(chats: list, proc: str, deliver) -> bool:
    """Deliver each chat's waiting messages in order, until one does not go or one's run is
    still going. True when something still waits."""
    waiting = False
    for chat_id in chats:
        while True:
            running = _pending_runs.get(chat_id)
            if running is not None and not running.done():
                waiting = True
                break
            claim = await _pending_claim_head(chat_id, proc, time.time())
            if claim is None:
                # Nothing to claim: the list is empty, or its head is not armed or held.
                waiting = await _pending_waiting(chat_id) or waiting
                break
            if not await deliver(claim):
                waiting = True
                break
    return waiting


async def _pending_deliver(pipe, claim: dict) -> bool:
    """Run one claimed message; True once the Gateway has it (the run goes on by itself)."""
    sent = asyncio.ensure_future(_pending_sent_event(claim["message_id"]).wait())
    task = spawn_background(_pending_run(pipe, claim))
    _pending_runs[claim["chat_id"]] = task
    task.add_done_callback(lambda _t: (_pending_runs.pop(claim["chat_id"], None), _pending_wake.set()))
    try:
        done, _pending = await asyncio.wait({task, sent}, return_when=asyncio.FIRST_COMPLETED)
        return sent in done or (task in done and task.exception() is None and bool(task.result()))
    finally:
        sent.cancel()


async def _pending_worker(pipe) -> None:
    proc = _pending_process_token()
    delay = PENDING_BACKOFF_FIRST_S
    pipe_log("[pending] delivery worker started")
    try:
        await _pending_recover()
    except Exception as ex:
        pipe_log(f"[pending] recovery of unarmed messages failed: {ex!r}")
    while True:
        try:
            chats = await _pending_chats()
            if not chats:
                pipe_log("[pending] nothing waits: worker stops")
                return
            await _get_gateway_connection(lambda: pipe.valves)
            if not await _pending_pass(chats, proc, functools.partial(_pending_deliver, pipe)):
                delay = PENDING_BACKOFF_FIRST_S
                continue
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            pipe_log(f"[pending] gateway not reachable yet ({type(ex).__name__}); retrying in {delay:.0f} s")
        try:
            await asyncio.wait_for(_pending_wake.wait(), delay)
            delay = PENDING_BACKOFF_FIRST_S  # woken: a run ended or a message was kept
        except asyncio.TimeoutError:
            delay = min(delay * PENDING_BACKOFF_FACTOR, PENDING_BACKOFF_MAX_S)
        _pending_wake.clear()


_PENDING_SLOT_ATTR = "_openclaw_pending_worker"
_pending_task = None
_pending_discovered = False
_pending_wake = asyncio.Event()


def _pending_slot(function_id) -> str:
    return f"{_PENDING_SLOT_ATTR}_{function_id}" if function_id else _PENDING_SLOT_ATTR


def _ensure_pending_delivery(pipe, *, force: bool = False):
    """The worker, started once per process: a new load of the function cancels the old
    load's worker (its slot on Open WebUI's socket module). Without `force` it looks once
    per load, which finds what waited through an Open WebUI restart; a deferral forces it."""
    global _pending_task, _pending_discovered
    try:
        if _pending_task is not None and not _pending_task.done():
            _pending_wake.set()
            return _pending_task
        if _pending_discovered and not force:
            return None
        try:
            import open_webui.socket.main as holder
        except Exception:
            return None
        _pending_discovered = True
        slot = _pending_slot(_composer_own_function_id())
        stale = getattr(holder, slot, None)
        if stale is not None and stale is not _pending_task and not stale.done():
            stale.cancel()
            pipe_log("[pending] cancelled the previous load's worker")
        _pending_task = asyncio.get_running_loop().create_task(_pending_worker(pipe))
        setattr(holder, slot, _pending_task)
        return _pending_task
    except Exception as ex:
        pipe_log(f"[pending] could not start the worker: {ex!r}")
        return None
