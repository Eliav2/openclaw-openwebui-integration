# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built openclaw_pipe.py directly.
# Source of truth: src/openclaw_pipe_pkg/<module>.py + build.py
# ------------------------------------------------------------------


# Run states that gate the queue. A blacklist of terminal states is unsafe:
# an idle session reports "idle", which it would count as active.
_ACTIVE_RUN_STATES = ("active", "running", "streaming", "queued")
# Gateway questions (secret requests, ELI-96; the ask_user tool, ELI-216).
_QUESTION_HOOKS = (question_requested, question_resolved)
# Plugin approvals are asked in the chat (approvals.py).
_APPROVAL_HOOKS = (plugin_approval_requested, plugin_approval_resolved)
# Slash commands mirrored into Open WebUI's Prompts (slash_prompts.py).
_SLASH_PROMPTS_HOOK = _slash_prompts_on_metadata_changed


def _session_active_from_signals(describe_status, list_has_active_run) -> bool:
    """A session has a run if `sessions.describe` says a run state or
    `sessions.list` says `hasActiveRun` (ELI-56). describe's status flips to
    'done' during a `sessions_yield` gap, while the Gateway still steer-merges
    a message sent then; `hasActiveRun` stays true.
    """
    if describe_status in _ACTIVE_RUN_STATES:
        return True
    return bool(list_has_active_run)


# Marks a retry body after a thinking-level rejection: it sends no level, not
# even the user's thinking default.
THINKING_DROPPED_KEY = "openclaw_thinking_dropped"
# The `sessions.changed` reason of a run the Gateway holds for capacity, its
# global lane full (2026.11.5 `registerAgentRunCapacityWait`).
CAPACITY_WAIT_REASON = "run-capacity"
# A run's end as its session row reports it. 2026.11.5's enum is queued, running,
# done, failed, interrupted, killed, timeout (sessions-row-*.mjs
# SessionRunStatusSchema); `cancelled` is an older Gateway's stop (ELI-512).
STOPPED_STATUSES = ("cancelled", "killed")
# A run past its deadline: the row's status, and the `stopReason` of its aborted end.
TIMEOUT_STATUS = "timeout"
# The UI_TEXT line a reply with no text says for its run's end.
_TEXTLESS_END_KEYS = {"failed": "response_failed", TIMEOUT_STATUS: "response_timed_out"}


def _stopped_note(lang) -> str:
    return ui_text("stopped_reason", lang)


def _textless_end_note(status, lang) -> str | None:
    """What a reply with no text says for its run's row `status`, else None."""
    if status in STOPPED_STATUSES:
        return _stopped_note(lang)
    key = _TEXTLESS_END_KEYS.get(status)
    return ui_text(key, lang) if key else None


def _thinking_rejection_retry_body(body, recovered, resolved_thinking):
    """The retry body for a textless turn whose preview-recovered text is the
    Gateway's thinking-level rejection, else None (ELI-85 follow-up). The retry
    sends no level at all, so it cannot match twice in a row, whether or not
    the rejected ladder could be recorded.
    """
    if not recovered or resolved_thinking is None:
        return None
    if parse_thinking_rejection(recovered) is None:
        return None
    retry_body = dict(body)
    retry_body.pop("reasoning_effort", None)
    retry_body[THINKING_DROPPED_KEY] = True
    return retry_body


# Bounds only a Send now follow-up that never comes (tab closed or reloaded).
# Nothing signals that: a socket drop reconnects with a new sid while the
# page and its queued message survive (ELI-95).
_SEND_NOW_HOLD_S = 120.0
# Internal handover only, never inferred from browser input.
CANCEL_SEND_NOW = "send_now"
_STEER_ASSISTANT = "assistant"
_QUEUE_HISTORY_BUDGET_S = 0.2
_QUEUE_IN_PROGRESS = "in_progress"
_STEER_PROBE_SECONDS = 8
_QUEUE_PROOF_WINDOW_S = 120  # retain the exact commit waiter after the stream closes

# The agent stream a Codex-runtime run reports its items on, images included.
CODEX_ITEM_STREAM = "codex_app_server.item"
# The Gateway attaches a run's images after its final, then pushes
# `sessions.changed` phase `message` (ELI-322). This bounds a Gateway that never does.
_RUN_IMAGES_MAX_WAIT_S = 30.0


async def _current_load(pipe, request):
    """The current load's Pipe when `pipe` belongs to an older load, else None
    (ELI-102). A turn the old load admitted would otherwise meet its retired
    connection and be lost."""
    prefix = _function_module_prefix(__name__)
    if request is None or not prefix.startswith("function_"):
        return None
    try:
        from open_webui.functions import get_function_module_by_id

        current = await get_function_module_by_id(request, prefix[len("function_"):])
    except Exception as ex:
        pipe_log(f"  current load lookup failed, serving this turn here: {ex!r}")
        return None
    if current is None or current is pipe or type(current).__module__ == __name__:
        return None
    return current


_QUEUE_SOCKET_EVENT = "events:chat"
_QUEUE_READ_EVENT = "last_read_at"
_QUEUE_JOIN_EVENT = "join"
_QUEUE_LEAVE_EVENT = "leave"
_QUEUE_SOCKET_NAMESPACE = "/"


class _QueueVisibility:
    """One catch-up per committed pair. No prompt, output or session tokens stored."""

    def __init__(self, room, read):
        self.room, self.read = room, read
        self.entries = collections.OrderedDict()

    @staticmethod
    def viewing(session, uid, chat):
        return (session and session.get("id") == uid
                and chat in (_session_chat_ids(session) or ()))

    async def viewers(self, uid, chat):
        # OWUI scopes Redis to the room and batches the session reads.
        viewers = set()
        async for batch in self.room.get_session_pool_batches(room=f"chat:{chat}"):
            viewers.update(sid for sid, session in batch if self.viewing(session, uid, chat))
        return viewers

    def begin(self, uid, chat, claim, viewers):
        # Publish synchronously in claim order, never from a late Redis read.
        key = uid, chat
        self.entries[key] = (claim, viewers, None)
        self.entries.move_to_end(key)
        while len(self.entries) > _REPLY_RUNS_MAX:
            self.entries.popitem(last=False)

    def committed(self, uid, chat, claim, answer):
        key = uid, chat
        entry = self.entries.get(key)
        if entry and entry[0] == claim:
            self.entries[key] = (claim, entry[1], answer)

    def candidates(self, sid, chat):
        return {uid: entry for (uid, cid), entry in self.entries.items()
                if cid == chat and entry[2] and sid not in entry[1]}

    async def loaded(self, sid, chat, candidates=None):
        if candidates is None:
            candidates = self.candidates(sid, chat)
        if not candidates:
            return
        session = await asyncio.to_thread(self.room.SESSION_POOL.get, sid) or {}
        uid = session.get("id")
        key = uid, chat
        entry = candidates.get(uid)
        if not entry or self.entries.get(key) is not entry or not self.viewing(session, uid, chat):
            return
        row = await self.read(chat)
        session = await asyncio.to_thread(self.room.SESSION_POOL.get, sid)
        if self.entries.get(key) is not entry or not self.viewing(session, uid, chat):
            return
        # Consume once, including a branch change. Never revive an old
        # notification when the reader eventually switches back.
        self.entries.pop(key)
        if not row or row.user_id != uid or row.current_message_id != entry[2]:
            return
        await self.room.sio.emit("events", {"chat_id": chat, "message_id": entry[2],
                                 "data": {"type": CHAT_RELOAD_EVENT}}, to=sid)


def _queue_visibility(room, read):
    handlers = room.sio.handlers.get(_QUEUE_SOCKET_NAMESPACE, {})
    original = handlers.get(_QUEUE_SOCKET_EVENT)
    if not original:
        return None
    existing = getattr(original, "__dict__", {}).get("_oc_queue_visibility")
    if existing is not None:
        return existing
    watch = _QueueVisibility(room, read)

    # Chat.svelte 0.14.0:3858 / 0.14.3:4017: after installing the
    # initial history and tick(), the visible page reports last_read_at.
    # A room join alone is too early: the pending GET can still win.
    joining = {}

    @functools.wraps(original)
    async def chat_events(sid, data):
        chat = data.get("chat_id") if isinstance(data, dict) else None
        if not isinstance(chat, str) or not isinstance(data.get("data"), dict):
            return await original(sid, data)
        event = data["data"].get("type")
        key = sid, chat
        # Socket handlers can overlap. A read received while OWUI authorizes
        # the join must wait for membership. Never emit for a join alone.
        pending = None
        if event == _QUEUE_JOIN_EVENT:
            pending = joining[key] = {}
        elif event == _QUEUE_LEAVE_EVENT:
            joining.pop(key, None)
        try:
            result = await original(sid, data)
        finally:
            if pending is not None and joining.get(key) is pending:
                joining.pop(key)
            else:
                pending = None
        try:
            if watch.entries and event == _QUEUE_READ_EVENT:
                if key in joining:
                    joining[key].update(watch.candidates(sid, chat))
                else:
                    await watch.loaded(sid, chat)
            elif result is True and pending:
                await watch.loaded(sid, chat, pending)
        except Exception as ex:
            pipe_log(f"Queue visibility: {type(ex).__name__}")
        return result

    chat_events._oc_queue_visibility = watch
    handlers[_QUEUE_SOCKET_EVENT] = chat_events
    return watch


async def _watch_queue_load(uid, chat):
    try:
        import open_webui.socket.main as room
        from open_webui.models.chats import Chats
        watch = _queue_visibility(room, Chats.get_chat_metadata_by_id)
        if watch:
            return watch, await watch.viewers(uid, chat)
    except Exception as ex:
        pipe_log(f"Queue visibility unavailable: {type(ex).__name__}")
    return None, None


async def _settle_cancel_intent(conn, session_key, run_id, chat_id, event_call,
                                message_id=None, task_id=None):
    """Only an explicit internal handover is not a native cancel."""
    # A non-OWUI stream with no request id and no page keeps the API disconnect policy.
    intent = "stop" if (task_id or event_call) and not owui_shutting_down() else None
    if conn.take_handover_cancel(session_key, task_id):
        intent = CANCEL_SEND_NOW
    if intent == "stop" and chat_id and message_id:
        # Before the request's own `done: true` save, which follows.
        await _mark_stopped(chat_id, message_id, _owui_request_task(task_id))
    elif intent == CANCEL_SEND_NOW and chat_id and message_id:
        # Send now on a reply Open WebUI may hold messages under (0.13.4+): they follow now.
        _answer_held_on_send_now(chat_id, message_id)
    conn.settle_parked_turn(session_key, run_id, intent, hold_s=_SEND_NOW_HOLD_S)


# Open WebUI 0.12.3 creates a chat as "New Chat" (main.py, not translated).
_OWUI_NEW_CHAT_TITLE = "New Chat"
# What Open WebUI strips before titling a chat from a message (middleware.py
# background_tasks_handler), plus skill mentions (utils/skills.py).
_OWUI_TITLE_STRIP_RE = re.compile(
    r'<details\b[^<>]*>(?:(?!<details\b).)*?<\/details>|!\[[^\[\]]*\]\([^()]*\)', re.S | re.I)
_OWUI_SKILL_ID = r'(?:[a-z0-9_-]+|terminal:[^|>\s]+)'
_OWUI_SKILL_MENTION_RE = re.compile(
    rf'<(?:\$({_OWUI_SKILL_ID})(?:\|([^>]*))?|/({_OWUI_SKILL_ID})\|([^>]*))>')


def _message_text(content) -> str:
    """A message's text: the string, or the text blocks of a block list
    (images and files left out)."""
    if isinstance(content, list):
        return "\n".join(p["text"] for p in content if isinstance(p, dict)
                         and p.get("type") == "text" and isinstance(p.get("text"), str))
    return content if isinstance(content, str) else ""


def _owui_title_from_message(content) -> str:
    """The title Open WebUI would give a chat from its first message (the Pipe
    skips its title task)."""
    text = _OWUI_TITLE_STRIP_RE.sub("", _message_text(content)).strip()
    return _OWUI_SKILL_MENTION_RE.sub(lambda m: m.group(2) or m.group(4) or m.group(0), text)


def _title_is_owui_default(title, chat: dict) -> bool:
    """True while the title is still one Open WebUI set by itself ("New Chat"
    or the first message)."""
    if title in (None, "", _OWUI_NEW_CHAT_TITLE):
        return True
    messages = ((chat or {}).get("history") or {}).get("messages") or {}
    return any(title == _owui_title_from_message(m.get("content"))
               for m in messages.values() if m.get("role") == "user" and not m.get("parentId"))


# Auto-title (ELI-577): one attempt in flight per chat, and a chat whose attempt failed waits
# BASE s, then twice that, up to MAX s, so a broken title-gen agent cannot cost a run on every message.
_TITLE_BACKOFF_BASE_S = 120.0
_TITLE_BACKOFF_MAX_S = 3600.0
_TITLE_STATE_LIMIT = 1000
# inflight: chat ids; failed: chat id -> (failures, retry not before); chosen: chat id -> the chosen title
# last seen (a turn of a chat whose title is unchanged since is not read again).
_TITLE_STATE = {"inflight": set(), "failed": {}, "chosen": {}}


# What a chat title looks like, in any language, and how an answer becomes one (ELI-577c). Clean first,
# reject last: a valid title wrongly rejected means the chat never gets one, a little noise costs less.
# Cleaned: markdown (`**x**`, `# x`, `- x`), wrapping quotes, a label ("Title:", "Hebrew -", "כותרת מוצעת:"),
# a tail that talks about the title ("— but I'll use ...", "(Hebrew title below)"). Then rejected: more than
# one line, no letter or a placeholder, long (words are counted, not matched, so every language counts alike),
# tags or control characters, a second sentence, a quoted phrase, an explanation or a refusal, mojibake.
_TITLE_MAX_CHARS = 50
_TITLE_MAX_WORDS = 9      # an emoji counts as a word
_TITLE_LINES_RE = re.compile(r"[\n\r\x0b\x0c\x85\u2028\u2029]")
_TITLE_MARKDOWN_LEAD_RE = re.compile(r"^\s*(?:#{1,6}|[-*•>])\s+")
# Emphasis needs boundaries: `**Crab**` is bold, `2*3*4` and `2 * 3` are multiplication.
_TITLE_MARKDOWN_PAIR_RE = re.compile(r"(?<![\w*_])(\*{1,3}|_{2,3})(?=[^\s*_])(.+?)(?<=[^\s*_])\1(?![\w*_])")
_TITLE_MARKDOWN_EDGE_RE = re.compile(r"^[*_`]{1,3}(?=\S)|(?<=\S)[*_`]{1,3}$")
_TITLE_EDGE_QUOTES_RE = re.compile(r"^[\s\"'“”‘’«»]+|[\s\"'“”‘’«»]+$")
_TITLE_WRAPPERS = {'"': '"', "'": "'", "“": "”", "‘": "’", "«": "»"}
# A label before the title: "Title:", "Hebrew title:", "French title -", "Suggested title:", "Title (Hebrew):",
# "Hebrew:", "English -", "כותרת מוצעת:", "כותרת בעברית:". A modifier or a language word counts only before "title"
# (or, for Hebrew and English, as the whole label), so "New - ideas", "Final: the answer" and "Italian - recipes"
# are kept whole, like "Best title: how to pick".
_TITLE_LABEL_MODIFIERS = "suggested|proposed|new|final|short"
_TITLE_LABEL_LANGUAGES = "hebrew|english|arabic|russian|french|spanish|german|italian|portuguese|chinese|japanese"
_TITLE_LABEL_RE = re.compile(
    rf"^(?:(?:(?:{_TITLE_LABEL_MODIFIERS}|{_TITLE_LABEL_LANGUAGES}) )?title(?: \([^)]*\))?|hebrew|english|עברית|אנגלית|"
    r"כותרת(?: מוצעת)?(?: בעברית| באנגלית)?)\s*[:\-–—]\s+", re.I)
_TITLE_TAIL_RE = re.compile(r"\s+[—–-]\s+(?:but|though|however|note|i['’]ll|i will|i can)\b.*$", re.I)
# "(Hebrew title below)": the title is not in this answer, so there is nothing to clean it to.
_TITLE_NOTE_RE = re.compile(r"\([^)]*\b(?:title|translation|below|above)\b[^)]*\)|\([^)]*(?:כותרת|עברית|אנגלית|למטה)[^)]*\)", re.I)
_TITLE_BAD_CHARS_RE = re.compile(r"[`<>\ufffd\x00-\x1f\x7f-\x9f\u2028\u2029]")
_TITLE_LETTER_RE = re.compile(r"[^\W\d_]")
_TITLE_PLACEHOLDERS = frozenset({"untitled", "n a", "na", "none", "null", "no title", "title", "new chat",
                                 "ללא כותרת", "בלי כותרת", "כותרת"})
# A sentence ends at a word of 3+ letters before a period; "Dr.", "U.S.", "e.g." and a mid-title "?" or "!" do not.
_TITLE_SENTENCE_RE = re.compile(r"[^\W\d_]{3,}\.\s+[^\W\d_]")
_TITLE_ABBREVIATIONS = frozenset({"mrs", "prof", "inc", "ltd", "etc", "vs", "jr", "sr"})
# Quotes inside a title (ELI-577e): a balanced pair around 1-4 words is a name ("הבריחה", "The Matrix") and fine in
# a title that has other words. A " between two letters is a Hebrew acronym mark (מע"מ) and one after a digit an
# inch sign (12"): neither is a quote. Not fine: a quote that opens the title (an answer that goes on after a quoted
# phrase), an unbalanced or empty pair, a phrase of more than _TITLE_QUOTED_MAX_WORDS words.
_TITLE_QUOTE_CHARS_RE = re.compile(r"[\"“”«»]")
_TITLE_ACRONYM_OR_INCH_RE = re.compile(r"(?<=[^\W\d_])\"(?=[^\W\d_])|(?<=\d)\"")
# A single Hebrew prefix letter (in, the, and, like, to, from, that) at the start of a word before a " that has a partner
# later opens a quote (ב"הבריחה", ל"שקשוקה"); with no partner it is an acronym mark (מ"מ).
# It starts a word (after whitespace or at the start, not after an opening quote) and at least two letters follow it,
# so מ"מ, ש"ח and an acronym right after “ are marks, not openers.
_TITLE_PREFIX_QUOTE_RE = re.compile(r"(?<!\S)([בהוכלמש])\"(?=[^\W\d_]{2})")
_TITLE_QUOTED_RE = re.compile(r"(?<![^\W_])\"(?=[^\s\"])([^\"]*?[^\s\"])\"(?![^\W_])|“([^”]+)”|«([^»]+)»")
_TITLE_QUOTED_MAX_WORDS = 4
# Case matters for "I": "I can't see your UI" explains, "I Will Survive" is a song.
_TITLE_EXPLAINS_RE = re.compile(
    r"^(?:I\s+(?:can|cannot|will|would|don|am|see|think|need|have|do|did|won)\b|"
    r"I['’](?:m (?:sorry|unable|not able|afraid)|ll (?:use|go|pick|suggest|choose|title)|ve (?:chosen|picked))\b|"
    r"(?i:sorry\b[,.!]?\s+(?:i|but|can|we|no)\b|unfortunately(?:,|\s+(?:i|there|we|no|it|this|that)\b)|as an ai\b|"
    r"sure\b[,!:.]|okay\b[,:]|let me\b|"
    r"(?:cannot|can['’]?t|could not|couldn['’]t|won['’]t|unable|not able)\s+(?:to\s+)?(?:\w+\s+){0,2}?"
    r"(?:generate|create|make|provide|write|come up|determine|tell|see|find|title)\b|"
    r"need(?:s|ed)?\s+(?:more|some|additional)\s+(?:context|information|info|details)|"
    r"(?:there is |there['’]s )?not enough (?:context|information|info)|no (?:conversation|context) (?:was |is )?(?:provided|given|available)|"
    r"(?:please|(?:could|can|would) you(?: please)?)\s+(?:provide|share|send|paste|give|tell|clarify|specify|upload)\b|here(?:['’]s| is| are)\b.*\btitle\b|"
    r"(?:hebrew|english) title\s+(?:for|of|is|would)\b|title\s*:)|"
    r"מצטער|סליחה|לצערי|אין לי גישה|לא ראיתי|לא הצלחתי|אני לא יכול|הנה\s+(?:ה)?כותרת|כותרת\s*:)")
_TITLE_SEGMENT_RE = re.compile(r"[:;]\s+|\s[—–-]\s")
# A Hebrew title read as Windows-1252: "ðŸ…", "×ª×•…" (three or more × before a character a Hebrew letter becomes).
_TITLE_MOJIBAKE_RE = re.compile(r"ðŸ|â€|Ã[\u0080-\u00bf]")
_TITLE_MOJIBAKE_HEBREW_RE = re.compile(r"×[\u0080-\u00aa\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u02c6\u02dc\u2013\u2014"
                                       r"\u2018-\u201a\u201c-\u201e\u2020-\u2022\u2026\u2030\u2039\u203a\u20ac\u2122]")
_TITLE_MOJIBAKE_HEBREW_MIN = 3


_STRAIGHT_QUOTE = '"'
_CLOSING_QUOTES = "”»"


def _is_closing_quote(title: str, at: int) -> bool:
    """Whether the quote character at `at` can close a pair: a curly or guillemet closer, or a straight " that
    follows a non-space and is not followed by a letter or digit (so neither a quote that opens a word nor an
    acronym mark between two letters)."""
    char = title[at]
    if char in _CLOSING_QUOTES:
        return True
    if char != _STRAIGHT_QUOTE:
        return False
    before = title[at - 1] if at else " "
    after = title[at + 1] if at + 1 < len(title) else " "
    return not before.isspace() and not after.isalnum()


def _without_acronym_marks(title: str) -> str:
    """The title with the " of acronyms (מע"מ), inch signs (12") and unpaired prefix marks (מ"מ) taken out, so
    what is left are real quotes; a prefix letter before a quote whose next quote character closes it gets a space
    after it (analysis only, the title is not changed), so the quote can open a pair. The next quote character
    decides: acronym marks are skipped (ל"ארה"ב" keeps its closing quote), and a quote that opens a word is no closer."""
    def prefix(m):
        # An acronym mark is skipped; another prefix mark is not (it opens a name of its own).
        nxt = next((q for q in _TITLE_QUOTE_CHARS_RE.finditer(title, m.end())
                    if not _TITLE_ACRONYM_OR_INCH_RE.match(title, q.start())
                    or _TITLE_PREFIX_QUOTE_RE.match(title, q.start() - 1)), None)
        return m.group(1) + (' "' if nxt and _is_closing_quote(title, nxt.start()) else "")
    return _TITLE_ACRONYM_OR_INCH_RE.sub("", _TITLE_PREFIX_QUOTE_RE.sub(prefix, title))


def _unwrap_quotes(title: str) -> str:
    """Quotes around the whole answer come off. Otherwise a pair inside the title stays; with no pair at all, quotes
    at its edges are noise and come off too."""
    title = title.strip()
    for _ in range(3):
        closer = _TITLE_WRAPPERS.get(title[:1])
        if len(title) > 1 and closer and title[-1] == closer and not (
                title[0] == closer and title[0] in title[1:-1]):
            title = title[1:-1].strip()
        else:
            break
    if not _TITLE_QUOTED_RE.search(_without_acronym_marks(title)):
        title = _TITLE_EDGE_QUOTES_RE.sub("", title)
    return title


def _quotes_ok(title: str) -> bool:
    plain = _without_acronym_marks(title)
    spans = list(_TITLE_QUOTED_RE.finditer(plain))
    rest = _TITLE_QUOTED_RE.sub(" ", plain)
    if _TITLE_QUOTE_CHARS_RE.search(rest):
        return False           # a quote with no partner
    if not spans:
        return True
    if any(not 1 <= len(m.group(0)[1:-1].split()) <= _TITLE_QUOTED_MAX_WORDS
           or _TITLE_QUOTE_CHARS_RE.search(m.group(0)[1:-1]) for m in spans):
        return False           # a phrase that is too long, or has a quote inside it
    return spans[0].start() > 0 and bool(_TITLE_LETTER_RE.search(rest))   # a quote may not open the title


def _tidy_title(raw) -> str:
    """The answer with its wrappers taken off: markdown, quotes, a label, a note about the title."""
    title = (raw or "").strip()
    for _ in range(3):
        before = title
        title = _TITLE_MARKDOWN_LEAD_RE.sub("", title)
        title = _TITLE_MARKDOWN_PAIR_RE.sub(lambda m: m.group(2), title)
        title = _TITLE_MARKDOWN_EDGE_RE.sub("", title)
        title = _unwrap_quotes(title)
        title = _TITLE_LABEL_RE.sub("", title)
        title = _TITLE_TAIL_RE.sub("", title)
        title = title.strip()
        if title == before:
            break
    return title


def _sentence_break(title: str) -> bool:
    return any(m.group(0).split(".")[0].lower() not in _TITLE_ABBREVIATIONS for m in _TITLE_SENTENCE_RE.finditer(title))


def _is_a_title(title: str) -> bool:
    if not title or len(title) > _TITLE_MAX_CHARS or len(title.split()) > _TITLE_MAX_WORDS:
        return False
    if _TITLE_LINES_RE.search(title) or _TITLE_BAD_CHARS_RE.search(title) or _TITLE_NOTE_RE.search(title):
        return False
    if not _TITLE_LETTER_RE.search(title) or re.sub(r"[\W_]+", " ", title).strip().lower() in _TITLE_PLACEHOLDERS:
        return False
    if _sentence_break(title) or not _quotes_ok(title):
        return False
    # An explanation can open the answer or follow a title-like prefix ("Crab greeting: I can't tell which").
    if any(_TITLE_EXPLAINS_RE.search(part) for part in _TITLE_SEGMENT_RE.split(title)):
        return False
    return not (_TITLE_MOJIBAKE_RE.search(title)
                or len(_TITLE_MOJIBAKE_HEBREW_RE.findall(title)) >= _TITLE_MOJIBAKE_HEBREW_MIN)


_TITLE_SESSION_DELETE_RETRY_S = 30.0

# The Pipe changes sessions (a title run's temp session is created and later deleted) only at a quiet moment
# (history._quiet_session_change): never while the Gateway lists a pending approval, never while one of its turns
# is open (its turn holds the card or question), and a turn never starts in the middle of one of these changes.
# A pending approval skips a title attempt (the next turn tries again) and, at the 10 minute cap, a delete (the
# session stays): a leaked session is cheap, a cancelled approval is not.
_TURNS_IN_FLIGHT = 0
_OPEN_TURNS: set = set()        # a token per open turn, so a task a turn spawned can tell its own turn from others
_CURRENT_TURN: contextvars.ContextVar = contextvars.ContextVar("pipe_turn", default=None)


def _turns_open() -> bool:
    return _TURNS_IN_FLIGHT > 0


def _other_turns_open(own) -> bool:
    """Whether a turn other than `own` is open (a task a turn spawned must not wait for that turn itself)."""
    return _TURNS_IN_FLIGHT - (1 if own in _OPEN_TURNS else 0) > 0


@contextlib.asynccontextmanager
async def _turn_in_flight():
    """Every turn that reaches the Gateway runs inside this: Open WebUI's request (`Pipe.pipe`) and a kept
    message run again (`_pending_run`). It starts only when none of the Pipe's own session changes is
    running, and counts as open until it ends: a session change never starts inside it."""
    global _TURNS_IN_FLIGHT
    await _wait_for_no_session_change()
    # No await from here to the increment: a session change cannot start in between.
    token = object()
    _CURRENT_TURN.set(token)
    _OPEN_TURNS.add(token)
    _TURNS_IN_FLIGHT += 1
    try:
        yield
    finally:
        _TURNS_IN_FLIGHT -= 1
        _OPEN_TURNS.discard(token)


async def _delete_title_session(conn, session_key: str) -> None:
    """Delete a title run's temp session; a delete that failed (a Gateway hiccup) is tried once more
    after a short wait, so a leak needs two failures in a row. An approval still pending after the
    wait leaves the session (`_ChangeHeldBack`): no second try."""
    quiet = functools.partial(_quiet_session_change, conn, _turns_open)
    try:
        if await _delete_session(conn, session_key, session_change=quiet):
            return
        await asyncio.sleep(_TITLE_SESSION_DELETE_RETRY_S)
        await _delete_session(conn, session_key, session_change=quiet)
    except _ChangeHeldBack:
        pipe_log(f"[title] session {session_key[-24:]} left: an approval was still pending")


def _title_clock() -> float:
    return time.monotonic()


def _title_back_off(chat_id: str) -> None:
    failed = _TITLE_STATE["failed"]
    count = failed.get(chat_id, (0, 0.0))[0] + 1
    delay = min(_TITLE_BACKOFF_BASE_S * 2 ** (count - 1), _TITLE_BACKOFF_MAX_S)
    failed[chat_id] = (count, _title_clock() + delay)
    if len(failed) > _TITLE_STATE_LIMIT:
        for old in sorted(failed, key=lambda k: failed[k][1])[:_TITLE_STATE_LIMIT // 2]:
            del failed[old]


def _title_remember_chosen(chat_id: str, title) -> None:
    chosen = _TITLE_STATE["chosen"]
    chosen.pop(chat_id, None)
    chosen[chat_id] = title
    while len(chosen) > _TITLE_STATE_LIMIT:
        del chosen[next(iter(chosen))]


def _title_may_try(chat_id: str) -> bool:
    if chat_id in _TITLE_STATE["inflight"]:
        return False
    return _title_clock() >= _TITLE_STATE["failed"].get(chat_id, (0, 0.0))[1]


async def _set_title_unless_chosen(chat_id: str, title: str) -> bool:
    """Title the chat under its row lock unless a title was chosen meanwhile
    (ELI-182). Never cut short by a cancel (ELI-205)."""
    return await _uncancellable(_set_title_unless_chosen_now(chat_id, title))


async def _set_title_unless_chosen_now(chat_id: str, title: str) -> bool:
    from open_webui.models.chats import Chats
    async with Chats._chat_transaction(chat_id) as (db, chat):
        if chat is None or not _title_is_owui_default(
                chat.title, {"history": await _owui_locked_history(db, chat)}):
            return False
        title = title.replace("\x00", "")
        chat.title = title
        chat.chat = {**(chat.chat or {}), "title": title}
        return True


@dataclass
class _TurnState:
    """What one reply still owes the user if it is cancelled or closed now.

    `unsent`: accepted user messages not yet sent. `run_id` / `queue`: the run
    being consumed. `waiting`: earlier cancelled replies whose messages are in
    `unsent`, each ended with a note once those are sent or dropped (ELI-188).
    `handed_over`: the turn writer took the message over. `deferred`: the Gateway
    was unreachable, so the message waits in the chat for the pending worker (ELI-504).
    `note_only`: the reply's whole text is a Pipe note saying where its answer is.
    `limit_parked`: a usage limit parked the reply (ELI-556); its resume publishes the answer.
    """
    conn: object = None
    session_key: str | None = None
    chat_id: str | None = None
    reply: dict | None = None
    waiting: list = field(default_factory=list)
    status_open: bool = False
    handed_over: bool = False
    deferred: bool = False
    unsent: list = field(default_factory=list)
    attachments: list = field(default_factory=list)
    run_id: str | None = None
    queue: object = None
    run_text: dict | None = None
    parked: bool = False
    pickup_in_flight: bool = False
    note_only: bool = False
    embeds: list = field(default_factory=list)   # the whole `embeds` this reply last sent: a continuation keeps them
    limit_parked: bool = False
    # The provenance of `unsent` (`_internal_type`): None typed, else the internal type; kept when it is
    # parked, carried or handed on, so a message never changes provenance with its owner (ELI-593).
    internal: str | None = None
    parent: object = None   # the outer reply's state, for a reply run again inside it


class Pipe:
    """Open WebUI Pipe that routes messages through the OpenClaw Gateway over
    a persistent WebSocket. Valves: see `Valves` or docs/configuration.md.
    """

    class Valves(BaseModel):
        GATEWAY_URL: str = Field(
            default="localhost:18789",
            description="Required. Your OpenClaw Gateway as host:port, for example "
                "192.168.1.10:18789. Use a wss:// prefix for a Gateway behind "
                "a TLS proxy, for example wss://gateway.example.ts.net (port "
                "443 unless you give one). A ws:// or http:// prefix is "
                "accepted and means the same as none. It must be reachable from the Open WebUI backend, which is not "
                "necessarily the same network as your browser."
        )
        GATEWAY_TOKEN: str = Field(
            default="",
            description="Required. The Gateway API token: the value of "
                "`gateway.auth.token` in your OpenClaw config. Ask whoever runs "
                "the Gateway if you don't manage it yourself."
        )
        DEVICE_IDENTITY: str = Field(
            default="",
            description="(Advanced -- normally leave empty.) Ed25519 device "
                "identity JSON. The pipe generates one on first connect and "
                "persists it in STATE_DIR. Set this only to import an "
                "already-approved identity, or to make the companion Status "
                "Action reuse this exact device instead of raising a second "
                "pairing request."
        )
        NATIVE_THREADS: bool = Field(
            default=False,
            description="Show new sub-agent runs as native child chats on the reviewed single-process "
                        "Open WebUI version. Disable to stop creating threads without removing saved chats."
        )
        NATIVE_THREAD_USERS: str = Field(
            default="",
            description="Open WebUI user ids or emails, comma-separated, allowed to use native threads. "
                        "Empty or malformed means nobody. Use * alone for everyone. Does not grant Gateway rights."
        )
        STATE_DIR: str = Field(
            default="/data/openclaw-bridge",
            description="Directory inside the Open WebUI container where the "
                "device identity and Gateway token are stored. Must survive "
                "restarts: if it is not writable the pipe silently falls back "
                "to /tmp, and you will be asked to approve the device again "
                "after every restart."
        )
        OWNER_USERS: str = Field(
            default="",
            description="Open WebUI user ids or emails, comma-separated, whose "
                "chats act with full owner rights on the Gateway. Leave empty "
                "and every user acts as the owner (the old behaviour). When set, "
                "everyone else talks to the Gateway over a separate connection "
                "with read and write access only, so their turns lose the "
                "owner-only tools (such as automations and messages on your "
                "other channels). This is not a sandbox: they keep every tool "
                "your OpenClaw tool policy allows non-owner turns, which can "
                "include running commands and reading files. Use it whenever "
                "someone other than the Gateway's owner can sign in to Open WebUI."
        )
        SHOW_THINKING: bool = Field(
            default=True,
            description="Show the model's thinking in a reply as Open WebUI's own collapsible \"Thought for N "
                "seconds\" block: \"Thinking...\" while the model thinks, collapsed when it answers. Every user's chat gets it, and the thinking can quote "
                "your memory and system context: turn this off on an install with untrusted users. The shared "
                "thread of a channel never gets it. It needs the Gateway's claude process started with `--thinking-display summarized`, "
                "else Claude Code sends no thinking text and nothing shows."
        )
        AGENT_ID: str = Field(
            default="main",
            description="Which OpenClaw agent handles these chats. Leave as "
                "'main' unless your Gateway defines additional named agents."
        )
        ENABLE_FILE_SERVER: bool = Field(
            default=True,
            description="Start a small HTTP server on port 18791 to serve "
                "agent-generated images and files. Only used when USE_OWUI_FILES "
                "is off; a failed upload is never sent here. Note it is "
                "unauthenticated -- leave off if port 18791 is exposed. Turning it off "
                "closes the port at the next model list or message, no "
                "Open WebUI restart needed."
        )
        USE_OWUI_FILES: bool = Field(
            default=True,
            description="Recommended. Upload agent-generated images and files "
                "through Open WebUI's own Files API so they attach natively and "
                "work over HTTPS. Each file is stored as the chat owner's (a channel "
                "reply's: the mentioning user's). A file that cannot be uploaded "
                "shows as an error in the reply, never as a file-server link."
        )
        SEND_STOP_ON_CANCEL: bool = Field(
            default=True,
            description="Recommended. When you press Stop, also send the agent "
                "a /stop, so a tool it is running is actually killed -- aborting "
                "the stream alone can leave the tool running."
        )
        INTERRUPT_GRACE_SECONDS: float = Field(
            default=10.0,
            description="Fallback for clients that provide neither a request ID nor an event callback. "
                "After a disconnect, a follow-up can take over the run within this many seconds. "
                "Without a follow-up the run stops. Set to 0 to stop immediately. "
                "Open WebUI's Stop and Send now cancel the running reply without waiting for this window."
        )
        AUTO_SEND_WHILE_RUNNING: bool = Field(
            default=True,
            description="Send follow-ups directly to the Pipe while a reply runs. Turn off to use Open WebUI’s saved message queue."
        )
        OWUI_BASE_URL: str = Field(
            default="http://127.0.0.1:8080",
            description="Open WebUI's own base URL, resolved by the Open WebUI "
                "backend itself and not by your browser. The default is correct "
                "for a standard single-container install; change it only if "
                "Open WebUI cannot reach itself at 127.0.0.1:8080."
        )
        FILE_SERVER_BASE_URL: str = Field(
            default="http://localhost:18791",
            description="Base URL of the built-in media file "
                "server, used only when USE_OWUI_FILES is off. The "
                "browser resolves this URL, not OWUI, so the default only works when "
                "you browse OWUI from the same host. Point it at an address your "
                "browser can reach if you turn uploads off."
        )
        DEFAULT_MODEL: str = Field(
            default="",
            description="Model used when you pick 'OpenClaw · Default'. Leave empty to "
                "use the agent's own configured model. The dropdown lists models "
                "discovered from your Gateway; before the first successful "
                "connection it shows a built-in example list that may not match "
                "your Gateway.",
            json_schema_extra={
                "input": {"type": "select", "options": "get_model_options"}
            }
        )
        MAX_MODELS: int = Field(
            default=30,
            description="Maximum number of models to show in the selector.",
            ge=1,
            le=100
        )
        AUTO_TITLE: bool = Field(
            default=True,
            description="Auto-generate a chat title from the first exchange after a finished reply, "
                "while the chat still has Open WebUI's own title (like native OWUI). "
                "Uses a fast model; best-effort, non-blocking. Never replaces a title "
                "the user chose."
        )
        PUBLISH_CHAT_FINISHED: bool = Field(
            default=False,
            description="Publish Open WebUI's 'chat.finished' event when an OpenClaw reply "
                "is saved, for every reply the Pipe writes (also cron, sub-agent and "
                "other agent turns), with source 'openclaw-pipe'. Event functions "
                "(such as a push notifier), event webhooks and notification "
                "targets receive it. Open WebUI's own 'chat.finished' still fires "
                "when the chat request ends, which for OpenClaw can be before the "
                "reply does, so a consumer that gets both should keep this one. A "
                "user with an Open WebUI notification target (Settings > "
                "Notifications) that has 'chat.finished' on gets both for a reply to a chat message, so two "
                "notifications; a reply an agent started (cron, sub-agent, "
                "sessions_send) has no chat request and gets only this one. The event's data holds the full "
                "reply text in 'message'."
        )
        COMPOSER_STATUS_BUTTON: bool = Field(
            default=True,
            description="Add an OpenClaw 'Claw' button to the composer row of "
                "OpenClaw chats (it opens the same dialog as the Status Action's "
                "message button, so that Action must be installed). Installed "
                "into the page at the start of each turn and when a tab opens an "
                "OpenClaw chat. Turn off to stop delivering it; an already open "
                "tab keeps it until reload."
        )
        CHANNEL_THREAD_DEBOUNCE_S: float = Field(
            default=15,
            description="Channels: after a new message in a thread the agent "
                "follows, wait this many seconds for more before deciding whether "
                "to answer, so a burst of messages gets one reply. 0: decide at once."
        )
        CHANNEL_THREAD_IDLE_HOURS: float = Field(
            default=24,
            description="Channels: stop following a thread after this many hours "
                "without a message. A new mention follows it again."
        )
        CHANNEL_CONTEXT_LIMIT: int = Field(
            default=50,
            description="Channels: at most this many messages go to the agent with "
                "one turn (the newest ones); the turn says how many were left out."
        )
        LIVE_VIEW_URL: str = Field(
            default="",
            description="(Optional.) Show the agent's browser live inside a "
                "reply: when a reply first uses a browser tool, this URL is "
                "added to it as an embed. {chat_id} and {message_id} are "
                "replaced with the chat's and the reply's ids. It needs a "
                "service that serves such a page for the agent's browser. "
                "Empty: off."
        )
        LIVE_VIEW_TOOLS: str = Field(
            default=(r"^browser\b"
                     r"|^(?:\S*openclaw\S*|\$\{?\w+\}?)\s+browser\s+(?:--?\S+\s+)*(?:open|navigate|goto|click|type"
                     r"|press|fill|hover|scroll|screenshot|snapshot|evaluate|tabs?|focus|close|start)\b(?!.*\s--help\b)"
                     r"|^(?:\S*/)?(?:chromium(?:-browser)?|google-chrome(?:-stable)?|chrome)(?=\s|$)(?!.*\s--(?:version|help)\b)"
                     r"|^(?:(?:npx|bunx|pnpm\s+(?:dlx|exec)|bun\s+x)\s+(?:-\S+\s+)*)?playwright"
                     r"\s+(?:test|screenshot|open|codegen)\b"
                     r"|^uv\s+run\b.*--with[ =]playwright\b"),
            description="Which tool calls count as browser use for "
                "LIVE_VIEW_URL: a regular expression, case-insensitive, "
                "searched in the tool's name and in each command of its "
                "`command` argument (from the command word on, so a word "
                "inside a quoted string, a heredoc or a file being written "
                "never counts). The default takes the browser tool, "
                "`openclaw browser` commands (how the agent drives its "
                "browser through exec), Chromium or Chrome started as a "
                "command, Playwright's CLI running its open, codegen or "
                "screenshot command or its runner, and "
                "`uv run --with playwright`. Add your own wrapper scripts "
                "here if your agent starts a browser through one: they are "
                "matched the same way, in command position."
        )
        LIVE_VIEW_USERS: str = Field(
            default="",
            description="Open WebUI user ids or emails, comma-separated, whose "
                "replies get LIVE_VIEW_URL. Empty: everyone's, once "
                "LIVE_VIEW_URL is set."
        )
        CONTROL_LINK_PATTERN: str = Field(
            default="",
            description="(Optional.) A link the agent hands you to take over "
                "from it, such as a page that lets you drive its browser for a "
                "login or a CAPTCHA: a regular expression searched in each "
                "tool result. Its first match, an http(s) URL, is added to the "
                "reply as a \"Take control\" link that opens in a new tab, once "
                "per link and chat. Empty: off."
        )
        SYNC_SLASH_COMMANDS: bool = Field(
            default=False,
            description="Offer the Gateway's slash commands in Open WebUI's / "
                "menu: each becomes a Workspace Prompt that every user can "
                "see, kept in sync with the Gateway. A prompt you made "
                "yourself is never changed: a command with the same name is "
                "skipped. Turning this off deletes the prompts the sync made. "
                "The Gateway still refuses an owner-only command from a user "
                "who is not the owner."
        )
        SLASH_COMMANDS_EXCLUDE: str = Field(
            default="stop,new,reset,model,status,compact",
            description="Slash commands not to offer as prompts, "
                "comma-separated. Of the defaults, Open WebUI runs /status, "
                "/compact and /model itself when you send them alone, so they "
                "never reach OpenClaw; /stop has the Stop button; /new and "
                "/reset would reset the session under an open chat."
        )
        PROMPT_PREFIX: str = Field(
            default="",
            description="Put this in front of every synced prompt's command, "
                "for example oc_ to show /oc_status and keep them together in "
                "the menu. Empty: the command is the Gateway's own name."
        )
        SYNC_INTERVAL_MIN: int = Field(
            default=30,
            description="How often, in minutes, to check the Gateway for "
                "changed commands, at most. A check is one small request, made "
                "in the background after a message. A page load and the "
                "Gateway's own change notice also start one.",
            ge=1,
            le=1440
        )
        TITLE_GEN_AGENT_ID: str = Field(
            default="title-gen",
            description="Agent id used for background chat-title generation. It must "
                "exist on the Gateway (default 'title-gen'); if it does not, titles are "
                "silently skipped. Kept separate from AGENT_ID so title generation never "
                "queues behind your conversation."
        )

        # Open WebUI looks an `options` method up on the Valves class itself (utils/plugin.py
        # resolve_valves_schema_options).
        @classmethod
        def get_model_options(cls):
            """Model options for the DEFAULT_MODEL valve dropdown, from the cache
            in the live Pipe's STATE_DIR (`Pipe._current_state_dir`).
            """
            cache = _read_json_file(
                os.path.join(_state_dir(Pipe._current_state_dir()), MODELS_CACHE_NAME)
            )
            cached = cache.get("models") if cache else None
            models = cached or _FALLBACK_MODELS
            # Before the first connection this is an example list, as in pipes().
            suffix = "" if cached else UNVERIFIED_MODEL_SUFFIX
            return [
                {
                    "value": m["key"],
                    "label": f"{_friendly_name(m)} ({_provider_from_key(m['key'])}){suffix}",
                }
                for m in models
            ]

    # The Pipe has no user valves: Open WebUI draws its own Valves button in the composer for a Pipe that has
    # them (ELI-442). The user's thinking default is a key in their settings (thinking.py), changed in the
    # Status dialog. Some readers are classmethods with no valves of their own: they read STATE_DIR off the live
    # Pipe, whose `valves` Open WebUI replaces when an admin saves them.
    _instance = None

    def __init__(self):
        self.valves = self.Valves()
        type(self)._instance = self

    @classmethod
    def _current_state_dir(cls) -> str:
        return getattr(getattr(cls._instance, "valves", None), "STATE_DIR", "") or ""

    async def _status_all_threaded(self, owner, chat, keys, pending=(), new=()):
        """Fold only for verified threads or eligible active spawns still being handled."""
        try:
            if not keys or not await _thread_enabled(self.valves, owner):
                return False
            root = _owui_session_key(self.valves.AGENT_ID, owner, chat)
            store = _ThreadStore(self.valves.STATE_DIR)
            links = await _thread_db(store.status_threads, owner, chat, root)
            ids = []
            for key in keys:
                if not _thread_native(key):
                    return False
                if links.get(key):
                    ids.append(links[key])
                elif key not in pending and not (key in new and key not in links):
                    return False
            if not ids:
                return True
            rows = await _status_thread_rows(owner, ids)
            return all((meta := rows.get(cid)) and meta.get("internal") is True
                       and meta.get("type") == _THREAD_TYPE and meta.get("openclaw_thread") == _THREAD_MARK
                       and meta.get("parent_chat_id") == chat for cid in ids)
        except Exception:
            return False

    async def pipes(self):
        """One model-selector entry per Gateway model, plus 'Default'."""
        # The first model list after a deploy: with the valve off, close a
        # file server an earlier load left on the port.
        if not self.valves.ENABLE_FILE_SERVER:
            _stop_file_server()
        # Every page load lists models: the earliest point to start the
        # watchers after an Open WebUI restart or redeploy.
        _ensure_composer_watcher(lambda: self.valves)
        _ensure_orphan_reconcile(lambda: self.valves)
        if getattr(self.valves, "NATIVE_THREADS", False):
            spawn_background(_thread_recover(self))
        _ensure_pending_delivery(self)
        _ensure_channel_watcher(lambda: self.valves)
        _ensure_slash_prompts(lambda: self.valves, force=True)
        _ensure_no_owui_hold(lambda: self.valves.AUTO_SEND_WHILE_RUNNING)
        _note_handover_reach()
        models, source = await _discover_models_with_source(self.valves)

        if len(models) > self.valves.MAX_MODELS:
            models = models[:self.valves.MAX_MODELS]

        # A hardcoded list is a guess: say so in the selector. `id` stays the
        # untouched routing key.
        unverified = source == MODELS_SOURCE_FALLBACK
        entries = []
        for m in models:
            friendly = _friendly_name(m)
            provider = _provider_from_key(m["key"])
            name = f"{friendly} ({provider}) · OpenClaw"
            if unverified:
                name += UNVERIFIED_MODEL_SUFFIX
            entries.append({"id": m["key"], "name": name})

        # Default always works: it clears the override and uses the agent's own
        # model. It carries the warning when discovery came back empty.
        default_name = "OpenClaw · Default"
        if unverified and not entries:
            default_name += UNVERIFIED_MODEL_SUFFIX
        return [{"id": "default", "name": default_name}] + entries

    def _selected_preset(self, body):
        """Extract the model key from the OWUI model string."""
        model = str(body.get("model", ""))
        # Split on the FIRST dot: model keys can hold dots ("gemini-3.1-pro").
        suffix = model.split(".", 1)[-1]
        if suffix == "default":
            return "default"
        return suffix  # raw model key

    def _model_override_for_preset(self, preset):
        """Return the model string to pass to sessions.patch."""
        if preset == "default":
            return self.valves.DEFAULT_MODEL.strip() or None
        return preset


    async def _auto_title(self, body, conn, visible_message_text, owui_origin_chat_id,
                          session_key="", user_id="", message_id=None):
        """Title the chat after a finished turn, while its title is still Open WebUI's own and
        unless one was chosen (ELI-577: from the first reply on, not on one moment only). The text
        is the chat's first message and the reply to it, or this turn's reply when the request
        holds none. One attempt in flight per chat; a failure backs off. Best effort: failures are
        only logged.
        """
        if not self.valves.AUTO_TITLE:
            return

        messages = body.get("messages", [])
        # A temporary chat (`local:`) is never saved: the id is stable once Open WebUI has saved it.
        if (not messages or not owui_origin_chat_id or not visible_message_text
                or str(owui_origin_chat_id).startswith("local:")):
            return

        user_msgs = [m for m in messages if m.get("role") == "user"]
        assistant_msgs = [m for m in messages if m.get("role") == _ASSISTANT_ROLE and not _thread_is_finish(m)]
        if not user_msgs:
            return
        # Without Open WebUI's file context (`<details>`) and images: what the user typed.
        user_text = (_owui_title_from_message(user_msgs[0].get("content")) or
                     _message_text(user_msgs[0].get("content")))[:400]
        assistant_preview = (_message_text(assistant_msgs[0].get("content")) if assistant_msgs else "").strip()
        assistant_preview = (assistant_preview or visible_message_text)[:400]

        chat_id = owui_origin_chat_id
        if not _title_may_try(chat_id):
            return
        _TITLE_STATE["inflight"].add(chat_id)
        try:
            from open_webui.models.chats import Chats
            # Most turns find a chosen title that no one changed: read the title alone, not the whole chat.
            # Whether a title is Open WebUI's own is decided only by the full check below, never by
            # comparing it with the request's first message (an attached file or an edit changes that).
            read_title = getattr(Chats, "get_chat_title_by_id", None)
            title_now = await read_title(chat_id) if read_title is not None else None
            if title_now is not None and _TITLE_STATE["chosen"].get(chat_id) == title_now:
                return
            chat = await Chats.get_chat_by_id(chat_id)
            # No row yet (Open WebUI has not saved the chat): nothing to title; the next turn tries.
            if chat is None:
                return
            if not _title_is_owui_default(chat.title, chat.chat):
                _title_remember_chosen(chat_id, chat.title)
                pipe_log(f"Auto-title: chat {chat_id}: its title was chosen; no title")
                return
            pipe_log(f"Auto-title: generating title for chat {chat_id}")
            # The title run carries this chat's text, so it uses the chat's owner status.
            owner = await _sender_is_owner(conn, session_key)
            try:
                title = await self._generate_title_text(conn, user_text, assistant_preview, owner=owner)
            except _ChangeHeldBack:
                pipe_log(f"Auto-title: chat {chat_id}: an approval is pending; the next turn tries again")
                return
            if not title:
                _title_back_off(chat_id)
                return
            if not await _set_title_unless_chosen(chat_id, title):
                pipe_log(f"Auto-title: chat {chat_id}: its title was chosen meanwhile; kept")
                return
            _TITLE_STATE["failed"].pop(chat_id, None)
            pipe_log(f"Auto-title: chat {chat_id}: set to '{title}'")
            # As Open WebUI does for its own titles: the tab and sidebar retitle.
            await _relay_emit_event(user_id, chat_id, message_id,
                                    {"type": "chat:title", "data": title})
        except Exception as e:
            _title_back_off(chat_id)
            pipe_log(f"Auto-title: failed (non-fatal): {e}")
        finally:
            _TITLE_STATE["inflight"].discard(chat_id)

    async def _generate_title_text(self, conn, user_msg: str,
                                    assistant_msg: str, owner: bool = True) -> str | None:
        """A 3-5 word title + emoji from a temp-session run, read from its own
        signals. Runs under TITLE_GEN_AGENT_ID so it never queues behind the
        conversation's CLI process.
        """
        prompt = (
            "Create a concise title (3-5 words) with a relevant emoji "
            "for this conversation. Write the title in the language of the user's message. "
            "Output ONLY the title, nothing else -- no quotes, no explanation.\n\n"
            f"User message: {user_msg}\n\n"
            f"Assistant response: {assistant_msg}"
        )

        agent_id = self.valves.TITLE_GEN_AGENT_ID.strip() or "title-gen"
        title_session = f"agent:{agent_id}:title-gen-{uuid.uuid4().hex[:12]}"
        run_id = f"title-{title_session}"
        # Listen before sending: a fast run can end before chat.send returns.
        queue = conn.register_consumer(title_session, run_id)
        sent = False
        try:
            try:
                # Creating the session is a session change: not with an approval pending (_ChangeHeldBack
                # ends the attempt without a back-off), and open turns do not hold it (the title is of a
                # reply that just ended; the delete is what waits for them).
                async with _quiet_session_change(conn, _turns_open, 0.0):
                    sent = True
                    resp = await _run_request(
                        conn, RUN_SEND,
                        dict(sessionKey=title_session, message=prompt, idempotencyKey=run_id),
                        timeout=15, owner=owner,
                    )
            except _ChangeHeldBack:
                raise
            except Exception as e:
                pipe_log(f"Auto-title: chat.send failed: {e}")
                return None
            if resp.get("runId") and resp["runId"] != run_id:
                conn.unregister_consumer(title_session, run_id, queue=queue)
                run_id = resp["runId"]
                queue = conn.register_consumer(title_session, run_id)
            text = ""
            while True:
                msg = await queue.get()
                kind = msg.get("type")
                if kind == _RESTART_MARKER_TYPE:
                    pipe_log("Auto-title: Gateway restarted; no title")
                    return None
                if kind == _ROW_MARKER_TYPE:
                    row = msg.get("row") or {}
                    if row.get("hasActiveRun") is False and (
                            msg.get("resync") or row.get("lastRunId") == run_id):
                        hist = await conn.session_history(title_session, limit=10)
                        found, whole = _history_text_for_run(hist, run_id)
                        return self._clean_title_text(whole or text) if (found or text) else None
                    continue
                payload = msg.get("payload") or {}
                data = payload.get("data") or {}
                if payload.get("stream") == "assistant":
                    text += data.get("delta") or ""
                if payload.get("stream") == "lifecycle" and data.get("phase") == "error":
                    pipe_log(f"Auto-title: title run failed: {data.get('error')}")
                    return None
                if payload.get("stream") == _STREAM_LIFECYCLE and data.get("phase") == _PHASE_END:
                    # The run's end (a retired connection sends it too, and no event follows): what the
                    # run wrote, else its transcript, else no title. Never wait for a final that may not come.
                    if text.strip():
                        return self._clean_title_text(text)
                    try:
                        found, whole = _history_text_for_run(await conn.session_history(title_session, limit=10), run_id)
                    except Exception:
                        return None
                    return self._clean_title_text(whole) if found and whole else None
                if payload.get("state") in ("error", "aborted"):
                    return None
                if payload.get("state") == "final":
                    final = _coerce_text(payload.get("message")) if payload.get("message") else ""
                    return self._clean_title_text(final or text)
        finally:
            conn.unregister_consumer(title_session, run_id)
            # The title run is a session of its own and nothing else would ever delete it. In the
            # background: the title is shown without waiting for the archive and the delete.
            if sent:
                spawn_background(_delete_title_session(conn, title_session))

    @staticmethod
    def _clean_title_text(raw: str) -> str | None:
        """The title in the model's answer, or None when the answer is not a title (ELI-577c): the
        title-gen agent sometimes explains itself instead of titling, and that was saved as the title."""
        title = _tidy_title(raw)
        return title if _is_a_title(title) else None

    async def pipe(self, body, __event_emitter__, __event_call__=None,
                   __user__=None, __metadata__=None, __request__=None,
                   __task__=None, __task_body__=None):
        """Main entry point: hands a turn admitted by a superseded load of this
        Function to the current load.
        """
        # The persisted ID remains read-only even after disabling Threads.
        meta = __metadata__ or {}
        if any(_thread_chat(source.get(field)) for source in (meta, body, body.get("metadata"))
               if isinstance(source, dict) for field in ("chat_id", "session_id", "conversation_id")):
            if not __task__:
                yield ui_text("thread_read_only", ui_lang(meta))
            return
        with log_scope(chat_id=(__metadata__ or {}).get("chat_id")):
            remember_owui_server()
            _ensure_no_owui_hold(lambda: self.valves.AUTO_SEND_WHILE_RUNNING)
            current = await _current_load(self, __request__)
            if current is not None:
                pipe_log("Turn admitted by a superseded load of this Function: the current "
                         f"load ({type(current).__module__}) serves it")
                async with contextlib.aclosing(current.pipe(
                    body, __event_emitter__, __event_call__=__event_call__,
                    __user__=__user__, __metadata__=__metadata__, __request__=__request__,
                    __task__=__task__, __task_body__=__task_body__,
                )) as turn_gen:
                    async for item in turn_gen:
                        yield item
                return
            # Compares a timestamp; a due check runs in the background.
            _ensure_slash_prompts(lambda: self.valves)
            # aclosing: close the inner generator now, so its cancel handling runs
            # before the next message arrives.
            async with _turn_in_flight(), contextlib.aclosing(self._pipe_impl(
                body, __event_emitter__, __event_call__=__event_call__,
                __user__=__user__, __metadata__=__metadata__, __request__=__request__,
                __task__=__task__, __task_body__=__task_body__,
            )) as turn_gen:
                shown = bool(__task__)  # a background task's request writes no reply
                async for item in turn_gen:
                    if item and not shown:
                        shown = True
                        await _show_reply_running(__metadata__)
                    yield item

    async def _pipe_impl(self, body, __event_emitter__, __event_call__=None,
                   __user__=None, __metadata__=None, __request__=None,
                   __task__=None, __task_body__=None, _initial_visible_text="",
                   _send_texts=None, _waiting=None, _send_attachments=None, _turn=None,
                   _send_internal=None):
        """One reply: a cancel or close at any point hands what it still owes to
        the next message (`park_cancelled_turn`). `_pipe_turn` parks for itself
        while streaming; this catches every other point. OWUI ends a reply by
        cancelling its task or closing the generator.

        `_send_texts`, `_waiting`, `_send_attachments`: carried-over messages to
        send instead of this request's text, and `_send_internal` their mark (`_internal_type`): the request's
        own meta does not describe messages carried in from another one. `_turn`: the reply's state, kept by a caller that
        needs to know how it ended (a kept message run again, `_pending_run`).
        """
        turn = _turn if _turn is not None else _TurnState(waiting=list(_waiting or []))
        emitter = None
        if __event_emitter__:
            async def emitter(event):
                if isinstance(event, dict) and event.get("type") == "status":
                    turn.status_open = not (event.get("data") or {}).get("done")
                await __event_emitter__(event)
        request = _owui_request_task(_owui_request_run_id(__metadata__))
        if request is not None and _send_texts is None:
            def _request_ended(_task):
                # Open WebUI ended the request with this reply's status line
                # open and nobody else owns the message, so nothing would close
                # it (ELI-200). See `_close_reply_status`.
                if turn.deferred:
                    return  # waiting for the Gateway: its status line stays open
                if ((turn.status_open or _task.cancelled()) and not turn.parked
                        and not turn.handed_over and turn.reply):
                    spawn_background(_close_reply_status(turn.reply))
                # A handed-over reply is published by its turn writer instead.
                # A reply that is only the Pipe's note is no news: nothing to publish (ELI-512).
                elif (not _task.cancelled() and _task.exception() is None and not turn.parked
                        and not turn.handed_over and turn.reply and not turn.note_only
                        and not turn.limit_parked
                        and getattr(self.valves, "PUBLISH_CHAT_FINISHED", False)):
                    r = turn.reply
                    spawn_background(_publish_chat_finished(r["chat_id"], r["message_id"], r["user_id"]))
            request.add_done_callback(_request_ended)
        try:
            async with contextlib.aclosing(self._pipe_turn(
                body, emitter, __event_call__=__event_call__,
                __user__=__user__, __metadata__=__metadata__,
                __request__=__request__, __task__=__task__,
                __task_body__=__task_body__,
                _initial_visible_text=_initial_visible_text,
                _send_texts=_send_texts, _send_attachments=_send_attachments, turn=turn,
                _send_internal=_send_internal,
            )) as turn_gen:
                async for item in turn_gen:
                    yield item
        except (asyncio.CancelledError, GeneratorExit) as stop:
            if (not turn.parked and turn.conn is not None and turn.session_key
                    and (turn.unsent or turn.run_id)):
                turn.parked = True
                pipe_log(
                    f"Reply {type(stop).__name__} outside the stream loop: parking "
                    f"{len(turn.unsent)} unsent message(s), run "
                    f"{str(turn.run_id)[:20]}"
                )
                # This reply never sent its message: the reply that does says so.
                waiting = list(turn.waiting)
                if turn.unsent and turn.reply and turn.reply not in waiting:
                    waiting.append(turn.reply)
                turn.conn.park_cancelled_turn(
                    turn.session_key, turn.run_id, turn.queue, turn.unsent,
                    float(getattr(self.valves, "INTERRUPT_GRACE_SECONDS", 0) or 0),
                    attachments=turn.attachments, internal=turn.internal,
                    send_stop=self.valves.SEND_STOP_ON_CANCEL and not turn.pickup_in_flight,
                    run_text=turn.run_text,
                    settle=functools.partial(
                        _settle_cancel_intent, turn.conn, turn.session_key,
                        turn.run_id, turn.chat_id, __event_call__,
                        message_id=(__metadata__ or {}).get("message_id"),
                        task_id=_owui_request_run_id(__metadata__)),
                    waiting=waiting,
                )
            raise

    async def _pipe_turn(self, body, __event_emitter__, __event_call__=None,
                   __user__=None, __metadata__=None, __request__=None,
                   __task__=None, __task_body__=None, _initial_visible_text="",
                   _send_texts=None, _send_attachments=None, turn=None, _send_internal=None):
        """One reply over the shared persistent WS connection.
        `_initial_visible_text` seeds the snapshot for the thinking-rejection
        retry, so its note persists on reload.
        """
        state = _PipeTurn(
            self, body, __event_emitter__, __event_call__, __user__, __metadata__,
            __request__, __task__, __task_body__, _initial_visible_text, _send_texts, turn,
            _send_attachments, _send_internal)
        async with contextlib.aclosing(state.run()) as items:
            async for item in items:
                yield item


_EXEC_TOOL = "exec"
_EMBEDDED_RUNTIME = "openclaw"
_EXEC_INTERRUPTION_FROM = (2026, 12, 7)


def _interrupts_exec(conn):
    version = getattr(conn, "gateway_version", None)
    return not version or _version_at_least(version, _EXEC_INTERRUPTION_FROM)


def _exec_busy(renderer):
    if renderer:
        args = getattr(renderer, "_active_tool_args", {})
        for call, name in renderer._active_tool_names.items():
            target = _deferred_call_view(name, args.get(call, "")) or (name, "")
            if _bare_tool_name(target[0]) == _EXEC_TOOL:
                return True
    return False


def _running_exec(conn, session, rid):
    # Direct sends hand the original stream to its writer before admission.
    pump = conn._turn_pumps.get((session, rid))
    if pump:
        return _exec_busy(pump.writer.renderer if pump.writer else (pump.handover or {}).get("renderer"))
    return _exec_busy(conn._run_renderers.get(f"{session}:{rid}"))


async def _repair_queue_buffer(chat, uid, reply, prompt, new, stale, correction):
    """Compare and repair only the exact old stream on the committed branch."""
    from open_webui.models.chat_messages import ChatMessages
    from open_webui.models.chats import Chats
    async with Chats._chat_transaction(chat) as (db, row):
        if not row or row.user_id != uid:
            return
        rows = await ChatMessages.get_messages_map_by_message_ids(chat, [reply, prompt, new], db=db)
        old = (rows or {}).get(reply) or {}
        if (prompt not in (old.get("childrenIds") or [])
                or (rows.get(prompt) or {}).get("parentId") != reply
                or (rows.get(new) or {}).get("parentId") != prompt):
            return
        patch = {}
        content = old.get("content") or ""
        stale_output = _output_reply_text(old.get("output")) == stale.strip()
        # OWUI serializes an extra newline at a tool boundary. Permit
        # whitespace differences only with independent stale output proof.
        if content == stale or (stale_output and _settle_text(content) == _settle_text(stale)):
            patch["content"] = correction["content"]
        if stale_output:
            patch["output"] = correction["output"]
        if patch:
            await ChatMessages.upsert_message(reply, chat, uid, {**old, **patch}, db=db)


class _PipeTurn:
    """One reply of `Pipe._pipe_turn`, in phases `prepare`, `admit`, `consume`
    and `finish` (ELI-147). A phase that ends the reply early sets `ended`."""

    # The user turn's type when Open WebUI marks it internal, "" with no type, None if typed (ELI-593).
    internal_type: str | None = None
    _original_correction = None
    queue_output = pickup_job = queue_proof = None
    pickup_again = False

    def __init__(self, pipe, body, __event_emitter__, __event_call__, __user__,
                 __metadata__, __request__, __task__, __task_body__,
                 _initial_visible_text, _send_texts, turn, _send_attachments=None, _send_internal=None):
        # The agent was told an unanswered secret never came (once per reply).
        self.secret_not_received_sent = False
        self.pipe = pipe
        self.body = body
        self.__event_emitter__ = __event_emitter__
        self.__event_call__ = __event_call__
        self.__user__ = __user__
        self.__metadata__ = __metadata__
        # The user's UI language for every line this reply shows (texts.py).
        self.lang = ui_lang_remember((__user__ or {}).get("id") if isinstance(__user__, dict) else None,
                                     __metadata__)
        self.__request__ = __request__
        self.__task__ = __task__
        self.__task_body__ = __task_body__
        self._initial_visible_text = _initial_visible_text
        self._send_texts = _send_texts
        self._send_attachments = _send_attachments
        self._send_internal = _send_internal
        self.turn = turn
        self.ended = False
        self.queue_listener = self.queue_claim = self.queue_output = self.queued_boundary = None
        self.queue_ready_run = None
        self.queue_deferred = False
        self._our_run_id = None
        self.system_note = ""
        self.pending_sent_at = None
        # The final status lines, shown unsaved until the end snapshot saves them.
        self.final_statuses = []
        # A "Queued"/"Waiting" status line is up: the run's first event replaces it (ELI-511).
        self.wait_line_shown = False

    @property
    def our_run_id(self):
        return getattr(self, "_our_run_id", None)

    @our_run_id.setter
    def our_run_id(self, run_id):
        # Every way this reply gets a run (send, adopt, steer, resume, answer)
        # names it on the log lines from here on (ELI-368).
        self._our_run_id = run_id
        log_run(run_id)

    async def run(self):
        # A run of its own: a retry or resend inside the same reply never logs
        # the previous run's id before its own is known, and the caller's run
        # id comes back after.
        with log_scope(chat_id=_LOG_CHAT.get()):
            try:
                for phase in (self.prepare, self.admit, self.consume, self.finish):
                    async with contextlib.aclosing(phase()) as items:
                        async for item in items:
                            if item is self._original_correction and item is not None:
                                self._original_correction = None
                                yield item
                            elif self.queue_output is None:
                                yield item
                            else:
                                await self._relay_queue_output(item)
                    if self.ended:
                        return
            finally:
                if self.queue_output is not None:
                    try:
                        await self._save_queue_output()
                    except Exception as ex:
                        pipe_log(f"OWUI queue final save failed: {type(ex).__name__}")
                if getattr(self, "reply_call_registered", False):
                    self.conn.unregister_reply_call(self.session_key, id(self))
                try:
                    # Lines no end snapshot saved (a cancel before it) still get saved.
                    await self.save_final_statuses()
                finally:
                    _secret_asker_leave(self)

    def _chat_send_params(self, **kw) -> dict:
        """This turn's `chat.send` params: its session and chat, and the user turn's internal mark."""
        return _owui_chat_send_params(session_key=self.session_key, owui_chat_id=self.owui_origin_chat_id,
                                      owui_user_id=self.owui_origin_user_id, internal=self.internal_type, **kw)

    async def _steer_probe(self):
        """A Stop wakes admission even when the Gateway has stopped answering."""
        probe = asyncio.create_task(self._session_run_active(steer_only=True))
        stop = asyncio.create_task(self.steer_closed.wait())
        try:
            done, _ = await asyncio.wait((probe, stop), timeout=_STEER_PROBE_SECONDS,
                                         return_when=asyncio.FIRST_COMPLETED)
            return probe in done and not self.steer_closed.is_set() and probe.result()
        finally:
            for task in (probe, stop):
                if not task.done():
                    task.cancel()
            await asyncio.gather(probe, stop, return_exceptions=True)

    def _listen_queue(self):
        """The reply's event queue serializes catch-up, commits and Stop with all model events."""
        if (self.channel_id or self.internal_type is not None or not self.owui_origin_user_id
                or not self.owui_message_id or not self.owui_origin_chat_id
                or not hasattr(self.queue, "put_control") or not self.__event_emitter__
                or not self.__user__ or self.__user__.get("id") != self.owui_origin_user_id):
            return
        listeners = _install_queue_listener()
        if listeners is None:
            return
        key = (self.owui_origin_chat_id, self.owui_origin_user_id, self.owui_message_id)
        if key in listeners:
            return
        self.queue_listener = listeners, key
        self.queue_dirty = False

        self.queue_saved_during_reply = False

        def notify(*, saved=True):
            if saved:
                self.queue_saved_during_reply = True
            # A question modal is awaited by the consumer itself. Leave it
            # unanswered so native drain can start the saved follow-up.
            if getattr(self, "question_in_modal", False) and not self.steer_closed.is_set():
                spawn_background(self.leave_question(HANDOVER_PARK_TIMEOUT_S))
                return
            if not self.queue_dirty and not self.steer_closed.is_set():
                self.queue_dirty = True
                self.queue.put_control({"type": _QUEUE_NOTICE, "reply": key[-1]})

        listeners[key] = notify
        # In direct mode no catch-up read or pickup. Keep a passive listener
        # for a real save if the administrator switches modes mid-reply.
        if not getattr(getattr(self.pipe, "valves", None), "AUTO_SEND_WHILE_RUNNING", False):
            notify(saved=False)  # close the save-before-subscribe gap

    def _unlisten_queue(self):
        if getattr(self, "queue_listener", None):
            listeners, key = self.queue_listener
            listeners.pop(key, None)
            self.queue_listener = None

    def _clear_claim(self):
        if getattr(self, "queue_claim", None):
            idem, _, _ = self.queue_claim
            self.conn._queue_commits.pop((self.session_key, idem), None)
            self.queue_claim = None
            self.turn.pickup_in_flight = False
            if getattr(self.conn, "_retired", False):
                self.conn._close_if_retired_and_idle()

    def _close_steering(self):
        if not hasattr(self, "steer_closed") or self.steer_closed.is_set():
            return
        self.steer_closed.set()
        # Cancel preparation only. After admission the single send must
        # finish, including its explicit refusal/restore path.
        if not self.queue_claim and self.pickup_job and not self.pickup_job.done():
            self.pickup_job.cancel()
        self._unlisten_queue()
        if self.queue_claim and self.queue_proof:
            self.settle_pickup = spawn_background(self._late_queue_commit())
        else:
            self._clear_claim()

    def _queue_starting(self, run):
        # A live run id can precede Claude's guarded input backend. An early
        # chat.send can be accepted as a follow-up, so it cannot be retried.
        runtime = getattr(self, "session_runtime", None)
        # Embedded steering interrupts an outstanding exec wait. Keep its
        # result on the original card; CLI backends own their input boundary.
        renderer = getattr(self, "renderer", None)
        if runtime == _EMBEDDED_RUNTIME and _interrupts_exec(self.conn) and _exec_busy(renderer):
            return True
        if runtime:
            return runtime == CLAUDE_CLI_RUNTIME and self.queue_ready_run != run
        model = getattr(self, "model_override", None) or getattr(self, "session_model_key", None) or ""
        return self.queue_ready_run != run and model.startswith(
            (ANTHROPIC_PREFIX + "claude-", LEGACY_CLAUDE_CLI_PREFIX))

    def _observe_queue_progress(self, run, stream):
        host = self.our_run_id
        if not host or not self.queue_listener or (run and run != host):
            return
        # Session-only events may wake a sole active consumer, but cannot
        # prove that Claude attached its input backend to this exact run.
        if run == host and stream in ("tool", "assistant", THINKING_STREAM):
            self.queue_ready_run = host
        if self.queue_deferred and not self._queue_starting(host) and self._queue_active(host):
            self.queue_deferred = False
            self._schedule_pickup()

    def _queue_active(self, run):
        return (self.queue_listener and not self.steer_closed.is_set() and not self.ended
                and not self.aborted and not self.done and self.our_run_id == run
                and not getattr(self.steer_task, "cancelling", lambda: False)()
                and self.conn.live_runs(self.session_key) == {run})

    def _schedule_pickup(self):
        # send_section can be held by another call waiting for THIS run to finish.
        # Never await admission, describe, or the send response from the event reader.
        if self.pickup_job and not self.pickup_job.done():
            self.pickup_again = True
            return
        self.pickup_job = spawn_background(self._drain_notices())

    async def _drain_notices(self):
        while self.queue_listener and not self.steer_closed.is_set():
            self.pickup_again = False
            try:
                await self._pickup_queue()
            except Exception as ex:
                pipe_log(f"OWUI queue read failed: {type(ex).__name__}")
            if not self.pickup_again:
                break

    async def _claim_queue(self, queued, idem, *, restore=False, key=None):
        """Compare and claim the exact persisted leaves under OWUI's own locks. A lost
        RPC response must not cause OWUI's idle drain to send an input twice."""
        from open_webui.models.chat_messages import ChatMessages
        from open_webui.models.chats import Chats
        from open_webui.utils.subagents import _parent_locks, has_pending_tool_approval
        chat, user, reply = key or self.queue_listener[1]
        pending = {"status": "pending"}
        claimed = {"status": "openclaw_unconfirmed", "request": idem}
        async with _parent_locks.setdefault(chat, asyncio.Lock()):
            async with Chats._chat_transaction(chat) as (db, row):
                if not row or row.user_id != user or (not restore and row.current_message_id != reply):
                    return False
                ids = [m["id"] for m in queued]
                by_id = await ChatMessages.get_messages_map_by_message_ids(chat, [reply, *ids], db=db) or {}
                parent = by_id.get(reply) or {}
                if (parent.get("role") != _STEER_ASSISTANT or len(set(ids)) != len(ids)
                        or (not restore and (parent.get("done") is not False
                                             or has_pending_tool_approval(parent.get("output"))))):
                    return False
                for item in queued:
                    msg = by_id.get(item["id"]) or {}
                    if (msg.get("role") != _USER_ROLE or msg.get("id") != item["id"]
                            or msg.get("parentId") != reply or msg.get("user_id") != user
                            or msg.get("content") != item["content"] or msg.get("files") or msg.get("childrenIds")
                            or msg.get("model") != parent.get("model") or item["id"] not in parent.get("childrenIds", [])
                            or msg.get("meta") != (claimed if restore else pending)):
                        return False
                for mid in ids:
                    await ChatMessages.upsert_message(mid, chat, user, {
                        **by_id[mid], "meta": pending if restore else claimed}, db=db)
        return True

    async def _pickup_queue(self):
        from open_webui.utils.subagents import get_queued_messages
        if self.queue_claim or not self.queue_listener:
            return
        chat, user, reply = self.queue_listener[1]
        run, conn, sk = self.our_run_id, self.conn, self.session_key
        queued = await get_queued_messages(chat, user, reply)
        if not queued or any(
                not m.get("id") or m.get("user_id") != user or m.get("files")
                or m.get("meta") != {"status": "pending"} or not isinstance(m.get("content"), str)
                or not m["content"].strip() or m["content"].lstrip().startswith("/") for m in queued):
            return
        if not self._queue_active(run) or self._queue_starting(run):
            self.queue_deferred = True
            if getattr(self, "session_runtime", None) == _EMBEDDED_RUNTIME and self._queue_active(run):
                pipe_log("OWUI queue: pending until exec result")
            return
        idem = f"{_steer_prefix(chat)}{queued[0]['id']}"
        params = self._chat_send_params(message="\n\n".join(m["content"] for m in queued),
                                        thinking=self.resolved_thinking, idempotency_key=idem)
        params.update(queueMode="steer", suppressCommandInterpretation=True)

        key = (chat, user, reply)

        async def restore_pending():
            # Keep this exact claim across one local transaction retry.
            # Never retry an ownership mismatch or a Gateway send.
            try:
                return await self._claim_queue(queued, idem, restore=True, key=key)
            except Exception as ex:
                pipe_log(f"OWUI queue: retrying local restore: {type(ex).__name__}")
            try:
                return await self._claim_queue(queued, idem, restore=True, key=key)
            except Exception as ex:
                pipe_log(f"OWUI queue: local restore failed: {type(ex).__name__}")
                return False

        async def release():
            if await restore_pending():
                self._clear_claim()
                _answer_held_messages(chat, reply)
                return
            pipe_log("OWUI queue: could not release the matching claim")
            await self._warn_unconfirmed()

        async def admit_once():
            if not self._queue_active(run) or not await self._steer_probe():
                return False
            # The describe probe may be the first source of the default model.
            if self._queue_starting(run):
                self.queue_deferred = True
                return False
            if self.gateway_active_run_ids and self.gateway_active_run_ids != [run]:
                return False
            if not self._queue_active(run):
                return False
            watch, viewers = await _watch_queue_load(user, chat)
            if not self._queue_active(run):
                return False
            try:
                if not await _uncancellable(self._claim_queue(queued, idem, key=key)):
                    return False
            except asyncio.CancelledError:
                # The DB write finishes under shield. This code has not dispatched.
                await _uncancellable(release())
                raise
            if not self._queue_active(run):
                await _uncancellable(release())
                return False
            if self._queue_starting(run):
                # A tool can start during the database await. Restore only
                # this claim; no RPC left and no native drain while busy.
                self.queue_deferred = True
                if not await _uncancellable(restore_pending()):
                    self.queue_deferred = False
                    await self._warn_unconfirmed()
                elif not self._queue_active(run):
                    _answer_held_messages(chat, reply)
                elif self.queue_deferred and not self._queue_starting(run):
                    self.queue_deferred = False
                    self._schedule_pickup()
                return False
            self._queue_edges = {}
            self.queue_claim = idem, run, queued
            self.queue_claim_key = key
            self.queue_watch = watch
            if watch:
                watch.begin(user, chat, idem, viewers)
            proof = self.queue_proof = asyncio.get_running_loop().create_future()

            def confirmed(into):
                if into != run or proof.done():
                    return
                proof.set_result(into)
                if not self.steer_closed.is_set():
                    self.queue.put_control({"type": _QUEUE_NOTICE, "idem": idem, "into": into})

            if not hasattr(conn, "_queue_commits"):
                conn._queue_commits = {}
            # A separate turn writer would otherwise create a third bubble
            # from the steer run's terminal frame (especially across reload).
            conn.mark_delivered_live(sk, idem)
            conn._queue_commits[sk, idem] = confirmed
            self.turn.pickup_in_flight = True
            return True

        try:
            async with conn.send_section(sk):
                await _run_request(conn, RUN_SEND, params, timeout=30, admit_once=admit_once)
        except GatewayError as ex:
            if (self.queue_claim and self.queue_claim[0] == idem and not self.queue_proof.done()
                    and (ex.error.get("retryable") is True or ex.error.get("code") == GATEWAY_NOT_READY_CODE)):
                await _uncancellable(release())
            pipe_log("OWUI queue: Gateway refused pickup; no automatic steer retry")
        except Exception as ex:
            pipe_log(f"OWUI queue: awaiting delivery proof after {type(ex).__name__}")

    async def _settle_and_refresh(self, refs):
        await _settle_steered_replies(self.conn, self.session_key, refs, lang=self.lang)
        if self.queue_output is not None:
            # The original middleware can have sent a final whole-run snapshot
            # before the transcript split. Refresh the entire affected branch.
            await self.__event_emitter__({"type": "chat:reload"})

    async def _late_queue_commit(self):
        """A terminal frame can precede proof. Keep the exact waiter through the
        transcript-settle window, with no retry or delay of Stop."""
        confirmed = False
        try:
            if self.pickup_job and not self.pickup_job.done():
                await asyncio.shield(self.pickup_job)
            if not self.queue_claim:
                return
            delivery = await asyncio.wait_for(self._read_saved_proof(), timeout=_QUEUE_PROOF_WINDOW_S)
            confirmed = bool(delivery)
            if delivery:
                await self._queue_boundary(delivery[0], **delivery[1])
                if self.queue_claim:
                    await self._warn_queue_save()
            else:
                await self._warn_unconfirmed()
        except Exception as ex:
            pipe_log(f"OWUI queue late settlement failed: {type(ex).__name__}")
            if confirmed:
                await self._warn_queue_save()
            else:
                await self._warn_unconfirmed()
        finally:
            self._clear_claim()

    async def _warn_queue_save(self):
        await _emit_status(self.__event_emitter__, ui_text("queue_save_failed", self.lang), done=True)

    async def _read_saved_proof(self):
        """Subscribe before reading. A closing frame bearing the input's own ID
        proves a separate answer, NOT a steer; never fabricate a host match."""
        idem, run, _ = self.queue_claim
        while True:
            subscribe = getattr(self.conn, "session_message_event", None)
            changed = subscribe(self.session_key) if subscribe else None
            session_signal = getattr(self.conn, "session_change_event", None)
            settled = session_signal(self.session_key) if session_signal else None
            history = {}
            if hasattr(self.conn, "session_history"):
                history = await _history_once_connected(
                    self.conn, self.session_key, "saved input", limit=RUN_HISTORY_LIMIT)
            target = _history_steer_target(history, idem)
            if target and target != run:
                return
            if self.queue_proof.done() or target == run:
                span = _history_span_messages(history, idem)
                if span is None and settled is not None and await _session_list_active(
                        self.conn, self.session_key) is False:
                    # The host can settle without its own final transcript copy.
                    # Use only this confirmed input's bounded tail, never the
                    # latest assistant text of the session.
                    history = await _history_once_connected(
                        self.conn, self.session_key, "settled saved input", limit=RUN_HISTORY_LIMIT)
                    span = _history_span_messages(history, idem) or _history_steered_tail(history, idem)
                if span is not None or changed is None:
                    return {"idem": idem, "into": run}, {"late": True, "span": span}
            if _history_ran(history, idem):
                span = _history_run_messages(history, idem)
                if span is not None:
                    return {"idem": idem}, {"late": True, "span": span, "standalone": True}
            if changed is None:
                await asyncio.shield(self.queue_proof)
                continue
            events = {asyncio.create_task(signal.wait()) for signal in (changed, settled) if signal is not None}
            try:
                waits = events if self.queue_proof.done() else events | {self.queue_proof}
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for event in events:
                    event.cancel()
                await asyncio.gather(*events, return_exceptions=True)

    def _feed_queue_frame(self, payload):
        """Show immediately. Remember only offsets, not a copy of each snapshot."""
        live = self.renderer
        old_item, offset = live._assistant_item_id, len(live.text)
        added = live.feed(payload)
        if (payload.get("stream") == _STEER_ASSISTANT and old_item
                and old_item != live._assistant_item_id and not live._cli_cursor_id
                and getattr(self, "session_runtime", None) != CLAUDE_CLI_RUNTIME
                and payload.get("runId") == self.our_run_id):
            fragment = payload["data"].get("delta")
            if (isinstance(fragment, str) and fragment and live.text[offset:].endswith(fragment)
                    and not live.text[offset:-len(fragment)].strip()):
                self._queue_edges[offset] = len(live.text) - len(fragment)
        return added

    async def _early_queue_split(self, run, idem):
        """A different item can still belong to the old reply. Only a keyed
        transcript span ending at an observed item edge proves ownership."""
        edges = getattr(self, "_queue_edges", None)
        live = self.renderer
        if not edges or live.text != self.visible_message_text:
            return None
        try:
            history = await asyncio.wait_for(
                self.conn.session_history(self.session_key, retry=False), _QUEUE_HISTORY_BUDGET_S)
            rows = history["messages"]
            keys = [_history_user_run_id(row) for row in rows]
            prior = getattr(self, "steered_span_run", None) or run
            if keys.count(prior) != 1 or keys.count(idem) != 1:
                return None
            left, right = keys.index(prior), keys.index(idem)
            span = rows[left + 1:right]
            boundary = _history_renderer(span, self.lang).text
            end = len(boundary)
            if (end not in edges or (rows[right].get("__openclaw") or {}).get("steerTargetRunId") != run
                    or any(row.get("role") == _USER_ROLE for row in span)
                    or boundary != live.text[:end]):
                return None
        except Exception as ex:
            pipe_log(f"Queue boundary history unavailable: {type(ex).__name__}")
            return None
        tail = live.text[edges[end]:]
        if not tail or not end or not live.output:
            return None
        output = copy.deepcopy(self.queue_output if self.queue_output is not None else live.output)
        if not output or output[-1].get("type") != OUTPUT_MESSAGE_ITEM:
            return None
        block = output[-1]["content"][0]
        moved = live.text[end:]
        if not block["text"].endswith(moved):
            return None
        block["text"] = block["text"][:-len(moved)]
        if not block["text"] and self.queue_output is not None:
            output.pop()
        for item in output:
            if item.get("status") == _QUEUE_IN_PROGRESS:
                item["status"] = "completed"
        return {"content": live.text[:end], "output": output}, tail

    async def _commit_queue_pair(self, user, queued, idem, meta, fields, *, correction=None):
        """Stock insert_queued_turn semantics with compare-and-set of the head.
        Render first. No RPC or second transaction inside OWUI's parent lock."""
        from open_webui.models.chat_messages import ChatMessages
        from open_webui.models.chats import Chats
        from open_webui.utils.subagents import _parent_locks

        chat, uid, reply = self.queue_claim_key
        mids = {m["id"] for m in queued}
        if not mids or len(mids) != len(queued) or user.id != uid:
            return None
        prompt, answer = str(uuid.uuid4()), str(uuid.uuid4())
        now = int(time.time())

        async def commit():
            async with _parent_locks.setdefault(chat, asyncio.Lock()):
                async with Chats._chat_transaction(chat) as (db, row):
                    if not row or row.user_id != uid:
                        return None
                    rows = await ChatMessages.get_messages_map_by_message_ids(
                        chat, [reply, *mids, prompt, answer], db=db) or {}
                    parent = rows.get(reply) or {}
                    if parent.get("role") != _STEER_ASSISTANT:
                        return None
                    # A commit may succeed before its caller sees an error.
                    # Only accept our exact, already linked pair on re-read.
                    if prompt in rows or answer in rows:
                        if (prompt in (parent.get("childrenIds") or []) and not mids.intersection(rows)
                                and (rows.get(prompt) or {}).get("parentId") == reply
                                and (rows.get(answer) or {}).get("parentId") == prompt):
                            return prompt, answer
                        return None
                    children = parent.get("childrenIds") or []
                    if not mids.issubset(children):
                        return None
                    for item in queued:
                        leaf = rows.get(item["id"]) or {}
                        if (leaf.get("role") != _USER_ROLE or leaf.get("parentId") != reply
                                or leaf.get("user_id") != uid or leaf.get("id") != item["id"]
                                or leaf.get("model") != parent.get("model") or leaf.get("childrenIds")
                                or leaf.get("content") != item["content"] or leaf.get("files")
                                or leaf.get("meta") != {"status": "openclaw_unconfirmed", "request": idem}):
                            return None
                    message = {
                        "id": prompt, "role": _USER_ROLE, "parentId": reply, "childrenIds": [answer],
                        "model": parent.get("model"), "user_id": uid, "user": {"id": uid, "name": user.name},
                        "timestamp": now, "meta": {}, "content": "\n\n".join(m["content"] for m in queued),
                    }
                    response = {
                        **{k: parent[k] for k in ("model", "modelName", "modelIdx", "user_id") if k in parent},
                        "id": answer, "role": _STEER_ASSISTANT, "parentId": prompt, "childrenIds": [],
                        "timestamp": now, "meta": {**meta, "openclaw_run": idem}, "content": "", "done": False, **fields,
                    }
                    parent = {**parent, **(correction or {}), "childrenIds": [k for k in children if k not in mids] + [prompt]}
                    if not await ChatMessages.delete_message_ids_by_chat_id(chat, mids, db=db):
                        raise RuntimeError("Queue claim removal failed")
                    for mid, data in ((reply, parent), (prompt, message), (answer, response)):
                        await ChatMessages.upsert_message(mid, chat, uid, data, db=db)
                    if row.current_message_id == reply:
                        row.current_message_id = answer
                    row.updated_at = now
            return prompt, answer

        try:
            return await commit()
        except Exception as ex:
            pipe_log(f"Queue close: retrying local transaction only ({type(ex).__name__})")
            return await commit()

    async def _queue_boundary(self, msg, *, late=False, span=None, standalone=False):
        split = None
        if not late and self.queue_claim:
            idem, run, _ = self.queue_claim
            if msg.get("idem") != idem or msg.get("into") != run:
                return
            try:
                split = await self._early_queue_split(run, idem)
            except asyncio.CancelledError:
                # Proof already arrived. Keep the normal unsplit handoff, not
                # a late copy of text still owned by the original stream.
                try:
                    await _uncancellable(self._write_queue_boundary(msg))
                except Exception as ex:
                    pipe_log(f"Queue close during Stop failed: {type(ex).__name__}")
                raise
        await _uncancellable(self._write_queue_boundary(msg, split, late, span, standalone))

    async def _write_queue_boundary(self, msg, split=None, late=False, span=None, standalone=False):
        """Only a committed user event naming the exact host run proves a steer.
        Keep the original HTTP task (including native cancellation); the new
        assistant gets the rest via OWUI's emitter, like a kept-message replay."""
        if not self.queue_claim:
            return
        idem, run, queued = self.queue_claim
        if msg.get("idem") != idem or self.our_run_id != run:
            return
        if (standalone and (not late or span is None)) or (not standalone and msg.get("into") != run):
            return
        from open_webui.models.users import Users
        chat, uid, reply = self.queue_claim_key
        user = await Users.get_user_by_id(uid)
        if not user or user.id != uid:
            return
        meta = {"run_id": _owui_request_run_id(self.__metadata__), "response_started_at": time.time()}
        fields = {}
        if late:
            fields["done"] = True
            if span == []:
                fields["content"] = ui_text("sent_with_next", self.lang)
            if span:
                part = _history_renderer(span, self.lang)
                fields.update(content=part.text.strip(), output=part.finished_output())
        if split:
            correction, tail = split
            fields.update(content=tail, output=[])
            _pending_fold(fields["output"], tail)
        pair = await self._commit_queue_pair(user, queued, idem, meta, fields,
                                             correction=correction if split else None)
        if not pair:
            return
        prompt, new = pair
        if split and self.queue_output is None:
            output = correction["output"]
            self._original_correction = {"type": "response.output_item.done",
                                         "output_index": len(output) - 1, "item": output[-1]}
            # Even a yielded correction may never reach a disconnected
            # consumer. Check for its exact stale snapshot after OWUI saves.
            request = _owui_request_task(meta["run_id"]) or self.steer_task
            stale = self.renderer.text
            request.add_done_callback(lambda _: spawn_background(
                _repair_queue_buffer(chat, uid, reply, prompt, new, stale, correction)))
        if getattr(self, "queue_watch", None):
            self.queue_watch.committed(uid, chat, idem, new)
        self._clear_claim()
        self._unlisten_queue()
        self.steered_earlier = {
            "chat_id": chat, "message_id": reply, "request_task_id": meta["run_id"],
            "span_run": getattr(self, "steered_span_run", None) or run, "before": self.steered_replies_before(),
        }
        if late:
            if not standalone:
                await _settle_steered_replies(self.conn, self.session_key, [
                    *self.steered_replies_before(), {"chat_id": chat, "message_id": new, "span_run": idem}
                ], lang=self.lang)
            emit = await _pending_emitter(chat, new, uid)
            await emit({"type": "chat:reload"})
            return
        previous = self.renderer
        previous_key = (chat, reply)
        if _live_replies().get(previous_key) is previous:
            _live_replies().pop(previous_key, None)
        prior_emitter = self.__event_emitter__
        prior_output, prior_text = self.queue_output, getattr(self, "queue_text", "")
        # Commit the output destination synchronously. Subsequent storage or
        # socket failures cannot route tokens back to the original middleware.
        self.owui_message_id = new
        self.__metadata__ = {**self.__metadata__, "message_id": new, "user_message_id": prompt}
        if self.turn.reply:
            self.turn.reply["message_id"] = new
        async def emit(event):
            emitter = await _pending_emitter(chat, new, uid)
            await emitter(event)
        self.__event_emitter__ = emit
        self.queue_output = []
        self.queue_text = ""
        self.renderer = _TurnRenderer(self.lang)
        self.renderer.show_thinking = self.show_thinking
        self.renderer.seed(previous.steer_baseline())
        _live_replies()[chat, new] = self.renderer
        self.visible_message_text = self.last_snapshot_text = ""
        self.text_yielded = False
        self.fence_item_start = len(self.assistant_stream_text)
        if split:
            self.queue_text = self.visible_message_text = tail
            self.queue_output = copy.deepcopy(fields["output"])
            self.renderer.restore(self.queue_output, tail)
            self.renderer._assistant_item_id = previous._assistant_item_id
            self.text_yielded = True
            self.fence_item_start -= len(tail)
        self.steered_span_run = idem
        self.text = "\n\n".join(m["content"] for m in queued)
        self.conn.register_run_target(self.session_key, run, chat, new, thinking=self.resolved_thinking,
            request_task_id=_owui_request_run_id(self.__metadata__), span_run=idem,
            before=self.steered_replies_before(), show_thinking=self.show_thinking)
        _remember_reply_run(chat, new, self.__metadata__)
        self._listen_queue()
        try:
            await self._move_pending(chat, uid, reply, new)
        except Exception as ex:
            pipe_log(f"OWUI queue: sibling migration failed: {type(ex).__name__}; re-reading")
            await self._move_pending(chat, uid, reply, new)
        fields = {"done": True}
        if split:
            fields.update(correction)
        elif prior_output is not None:
            fields.update(output=prior_output, content=prior_text)
        await self._persist_queue_reply(chat, reply, fields)
        # The continuation owns the new emitter. Finish the previous
        # bubble’s transient Thinking status even on a tool-only reply.
        try:
            if split:
                await _emit_completion(prior_emitter, fields)
            await _emit_status(prior_emitter, "", done=True)
        except Exception as ex:
            pipe_log(f"OWUI queue: prior status unavailable: {type(ex).__name__}")
        await self.__event_emitter__({"type": "chat:reload"})

    async def _move_pending(self, chat, uid, reply, new):
        """An input can land during admission. Move only still-pending typed
        siblings, before completing the previous reply can drain them."""
        from open_webui.models.chat_messages import ChatMessages
        from open_webui.models.chats import Chats
        from open_webui.utils.subagents import _parent_locks
        async with _parent_locks.setdefault(chat, asyncio.Lock()):
            async with Chats._chat_transaction(chat) as (db, row):
                if not row or row.user_id != uid or row.current_message_id != new:
                    return
                rows = await ChatMessages.get_messages_map_by_chat_id(chat, db=db) or {}
                parent, child = rows.get(reply), rows.get(new)
                if not parent or not child or child.get("done") is not False:
                    return
                pending = [mid for mid in parent.get("childrenIds") or [] if mid in rows
                           and rows[mid].get("parentId") == reply and rows[mid].get("user_id") == uid
                           and rows[mid].get("role") == _USER_ROLE and not rows[mid].get("childrenIds")
                           and rows[mid].get("meta") == {"status": "pending"}]
                if not pending:
                    return
                parent["childrenIds"] = [mid for mid in parent["childrenIds"] if mid not in pending]
                child["childrenIds"] = pending + (child.get("childrenIds") or [])
                for mid in pending:
                    rows[mid]["parentId"] = new
                for mid in (reply, new, *pending):
                    await ChatMessages.upsert_message(mid, chat, uid, rows[mid], db=db)

    async def _warn_unconfirmed(self):
        try:
            await _emit_status(self.__event_emitter__,
                               ui_text("queue_unconfirmed", self.lang),
                               done=True)
        except Exception as ex:
            pipe_log(f"Queue status unavailable: {type(ex).__name__}")

    async def _relay_queue_output(self, item):
        output = self.queue_output
        if isinstance(item, str):
            if not item:
                return
            # The input is already a delta. Only a new text block needs an
            # empty item before its first delta; never diff the previous text.
            size = len(output)
            self.queue_text += item
            _pending_fold(output, item)
            index = len(output) - 1
            last = output[index]
            events = []
            if index == size:
                events.append({"type": PENDING_ITEM_ADDED, "output_index": index,
                               "item": {**last, "content": [{"type": "output_text", "text": ""}]}})
            events.append({"type": "response.output_text.delta", "output_index": index,
                           "item_id": last["id"], "content_index": 0, "delta": item})
        else:
            # Card updates replace a slot rather than mutating its old value.
            before = output.copy()
            if not _pending_fold(output, item):
                return
            events = _relay_output_events(before, output)
        for event in events:
            await self.__event_emitter__({"type": "response:completion", "data": event})

    @staticmethod
    async def _persist_queue_reply(chat, reply, fields):
        # A falsy return is a failed save in OWUI. Only retry the idempotent
        # local snapshot, never the Gateway send or the queued-turn insert.
        if not await _owui_upsert_message(chat, reply, fields):
            if not await _owui_upsert_message(chat, reply, fields):
                raise RuntimeError("OWUI queue reply save failed")

    async def _save_queue_output(self):
        if self.queue_output is None or self.turn.handed_over:
            return
        fields = {"content": self.queue_text, "output": self.queue_output, "done": True}
        await self._persist_queue_reply(self.owui_origin_chat_id, self.owui_message_id, fields)
        await _emit_completion(self.__event_emitter__, fields)

    async def prepare(self):
        """The message, connection, session key, a cancelled run to take over,
        and the model patch."""
        if self.pipe.valves.ENABLE_FILE_SERVER:
            _start_file_server()
        else:
            _stop_file_server()
        # A message that waited for the Gateway runs again with its first send time (ELI-504).
        self.pending_sent_at = (self.__metadata__ or {}).get(PENDING_REPLAY_META)
        preset = self.pipe._selected_preset(self.body)
        self.model_override = self.pipe._model_override_for_preset(preset)

        # Thinking level (ELI-85): the chat's `reasoning_effort` (Open WebUI's
        # Advanced Params), else the user's thinking default. Absent means the
        # agent's own level; it is checked against the ladder after describe.
        user_default = await thinking_default_of(
            self.__user__ or {}, function_id_of(self.body.get("model")))
        self.requested_thinking = None if self.body.get(THINKING_DROPPED_KEY) else (
            normalize_thinking_level(self.body.get("reasoning_effort"))
            or normalize_thinking_level(user_default))
        self.session_thinking_ladder = None
        self.session_model_key = None
        self.session_runtime = None
        self.gateway_active_run_ids = []
        # (model key, ladder) last filed: the queue wait probes every 1.5 s.
        self._ladder_recorded = None

        # Skip OWUI background tasks. image_prompt_generation and
        # function_calling have a silent OWUI fallback for an empty answer;
        # moa_response_generation does not, so it is not skipped.
        if self.__task__ and self.__task__ in (
            "title_generation",
            "tags_generation",
            "follow_up_generation",
            "emoji_generation",
            "autocomplete_generation",
            "query_generation",
            "image_prompt_generation",
            "function_calling",
        ):
            pipe_log(f"Skipping OWUI background task: {self.__task__}")
            self.ended = True
            return

        # Continue Response (ELI-184): OpenClaw cannot continue a finished run,
        # and forwarding the reply would send the agent its own words as the
        # user's. So nothing is sent; a toast says why.
        messages = self.body.get("messages", [])
        if messages and messages[-1].get("role") == "assistant":
            pipe_log("Continue Response: the reply is complete, nothing sent to the agent")
            if self.__event_emitter__:
                await self.__event_emitter__({"type": "notification", "data": {
                    "type": "info",
                    "content": "Continue isn't supported for OpenClaw agents: the reply is "
                               "already complete. Send a message to ask for more."}})
            self.ended = True
            return

        # Regenerate of a reply to another session's message (ELI-589): its user turn is the Pipe's
        # inter-session row. The session already has that message; sending the row again would give
        # the agent another chat's words as this user's. Nothing is sent; the reply says why.
        user_turn_meta = await _user_turn_meta(self.__metadata__ or {})
        # A message Open WebUI marks internal is no one's typed words: the agent is told so (ELI-593).
        # A meta that could not be read is "unknown": never claimed as typed.
        self.internal_type = _internal_type(user_turn_meta)
        if self._send_texts is not None:
            # Carried messages keep the mark they came with (a thinking retry, an adopted run's continuation).
            self.internal_type = _merged_internal(self.internal_type, self._send_internal)
        if self.turn is not None:
            self.turn.internal = self.internal_type
        if (user_turn_meta or {}).get(ROW_META_MARK):
            pipe_log("Regenerate of a reply to another session's message: nothing sent to the agent")
            yield REGENERATE_ROW_NOTE
            self.ended = True
            return
        if self._send_texts is None and not self.__task__:
            # A page that had not loaded a delivery sent this message beside it: it goes after it (ELI-604).
            await _chain_stale_send(self.__metadata__ or {}, self.__event_emitter__)

        # OWUI sends content as a string, or as blocks when an image is attached.
        raw_content = messages[-1]["content"] if messages else ""
        self.text = _coerce_text(raw_content)
        # Open WebUI wraps a chat's files into the message; the typed text is kept apart (ELI-379).
        split = _file_context_split(self.text, (self.__metadata__ or {}).get("base_user_prompt"))
        self.file_context = ""
        if split:
            self.file_context, self.text = split
        has_image = _content_has_image(raw_content)
        self.image_attachments = _extract_image_attachments(raw_content) if has_image else []
        if not self.text and not self.image_attachments:
            if has_image:
                yield (
                    "**Couldn't read that image** -- only base64-embedded "
                    "images are supported right now. Please describe what's "
                    "in the image in words and send that instead."
                )
            else:
                yield "No message"
            self.ended = True
            return

        if has_image and not self.image_attachments:
            # The image could not become an attachment: say so, text still goes.
            yield ui_text("image_not_relayed", self.lang) + "\n\n"

        _ensure_orphan_reconcile(lambda: self.pipe.valves)
        _ensure_pending_delivery(self.pipe)
        # Follows the channel threads again after an Open WebUI restart.
        _ensure_channel_watcher(lambda: self.pipe.valves)
        await _emit_status(self.__event_emitter__, ui_text("thinking", self.lang), done=False)
        self.channel_id = _channel_id_of((self.__metadata__ or {}).get("chat_id"))
        self.channel_commit = None
        if (self.pipe.valves.COMPOSER_STATUS_BUTTON and not self._initial_visible_text
                and not self.channel_id):
            # Installs the composer Status button in this chat's tabs; idempotent.
            _ensure_composer_watcher(lambda: self.pipe.valves)
            await _emit_composer_button(
                self.__event_emitter__,
                session_id=(self.__metadata__ or {}).get("session_id"),
                chat_id=(self.__metadata__ or {}).get("chat_id"),
                chat_model=self.body.get("model"),
                model_prefixes=_composer_note_model(self.body.get("model")),
            )
        pipe_log(f"Messages: {len(messages)}, last role: "
                 f"{messages[-1]['role'] if messages else 'NONE'}")

        try:
            if self.pending_sent_at is None and await self.queued_behind_pending():
                raise GatewayError("an earlier message of this chat still waits for the gateway",
                                   error={"code": PENDING_BEHIND_CODE})
            self.conn = await _get_gateway_connection(lambda: self.pipe.valves)
        except GatewayError as e:
            await _emit_status(self.__event_emitter__, "", done=True)
            if await self.defer_for_gateway(e):
                self.ended = True
                return
            yield f"**Gateway connection error:** {e}"
            self.ended = True
            return
        if self.pending_sent_at is not None and not self.body.get(THINKING_DROPPED_KEY):
            yield pending_sent_note(self.pending_sent_at, self.lang) + "\n\n"


        if self.__metadata__:
            self.chat_id = (
                self.__metadata__.get("chat_id")
                or self.__metadata__.get("session_id")
                or self.__metadata__.get("conversation_id")
            )
            user_id = self.__metadata__.get("user_id", "unknown")
        else:
            self.chat_id = None
            user_id = "unknown"

        self.owui_origin_chat_id = self.chat_id
        self.owui_origin_user_id = user_id

        if not self.chat_id:
            self.chat_id = f"owui-{uuid.uuid4().hex[:12]}"
            pipe_log("WARNING: no chat_id in metadata, generated random:", self.chat_id)

        # Several models for one message: each reply gets its own session, so
        # they neither queue behind each other nor share an override (ELI-329).
        state_dir = _state_dir(getattr(self.pipe.valves, "STATE_DIR", ""))
        if self.channel_id:
            # A channel mention: the thread's session, and the text the agent
            # has not seen there yet (see channels.py).
            self.column = 0
            ctx = await _channel_mention_context(
                state_dir, self.channel_id, (self.__metadata__ or {}).get("message_id"),
                self.body.get("model") or "",
                int(getattr(self.pipe.valves, "CHANNEL_CONTEXT_LIMIT", 50) or 50))
            self.channel_root, self.channel_commit = ctx["root"], ctx["commit"]
            if not self._send_texts:
                self.text = ctx["text"]
                pipe_log(f"Channel mention: thread {ctx['root'][:8]}, {ctx['messages']} message(s) sent")
            self.session_key = _channel_session_key(self.pipe.valves.AGENT_ID, self.channel_id,
                                                    self.channel_root)
        else:
            self.column = await _reply_column(state_dir, self.owui_origin_chat_id, self.body.get("model"),
                                        self.__metadata__ or {})
            self.session_key = _owui_session_key(self.pipe.valves.AGENT_ID, user_id, self.chat_id,
                                                 self.column)
        if not self.channel_id and getattr(self.pipe.valves, "NATIVE_THREADS", False):
            try:
                await _thread_register(self)
            except Exception as ex:
                pipe_log(f"Native threads unavailable: {type(ex).__name__}")
        pipe_log(f"Session key: {self.session_key}")

        if self.turn is None:
            self.turn = _TurnState()
        self.turn.internal = self.internal_type
        self.turn.conn = self.conn
        self.turn.session_key = self.session_key
        self.turn.chat_id = self.owui_origin_chat_id
        # When the chat no longer shows what the agent remembers (Edit,
        # Regenerate, a branch switch, a copy), the message says so (ELI-183).
        # A Gateway command goes exactly as typed: nothing before it (ELI-376).
        command = self.text if _is_gateway_command(self.text) else None
        history_prefix = "" if self._send_texts or self.channel_id else await _history_prefix(
            self.conn, state_dir, self.owui_origin_chat_id, self.session_key,
            self.__metadata__ or {}, messages, self.column, self.body.get("model"), command=command)
        # The chat's system prompt (model, folder, user settings) goes first. Not in a
        # channel: Open WebUI writes its own prompt there, not the user's. Kept out of
        # `unsent`, so the duplicate check (ELI-82) compares only what the user sent;
        # it is added when the message goes out, and to a resume.
        self.system_note = "" if self.channel_id else await _system_prompt_note(
            self.__metadata__ or {}, self.owui_origin_chat_id, self.owui_origin_user_id)
        if self.pending_sent_at is not None:
            self.system_note += pending_agent_note(self.pending_sent_at)
        if not self.channel_id and self.owui_origin_chat_id and self.owui_origin_user_id:
            # A temporary chat's session is the Pipe's to delete once Open WebUI forgets the chat.
            own_turn = _CURRENT_TURN.get()
            spawn_background(_temporary_sessions_tend(
                self.conn, self.__request__, state_dir, self.session_key, self.owui_origin_chat_id,
                self.owui_origin_user_id, turns_open=lambda: _other_turns_open(own_turn)))
        # The file context goes once per session; a command goes without it.
        file_context, file_context_record = "", None
        if self.file_context and not command and not self._send_texts and not self.channel_id:
            file_context, file_context_record = await _file_context_message(
                self.conn, state_dir, self.session_key, (self.__metadata__ or {}).get("message_id"),
                self.file_context, (self.__metadata__ or {}).get("sources"))
        message = (history_prefix + ("" if command else _voice_note(self.__metadata__))
                   + (file_context + "\n" if file_context else "") + self.text)
        _file_context_hold(self.session_key, message, file_context_record)
        self.turn.unsent = list(self._send_texts) if self._send_texts else [message]
        self.turn.attachments = (list(self._send_attachments or []) if self._send_texts
                                 else list(self.image_attachments))
        meta = self.__metadata__ or {}
        if self.owui_origin_chat_id and meta.get("message_id") and not self.channel_id:
            self.turn.reply = {"chat_id": self.owui_origin_chat_id, "user_id": user_id,
                               "message_id": meta["message_id"],
                               "request_task_id": _owui_request_run_id(meta)}
        # What went out, for the thinking-rejection retry to send again.
        self.sent_texts = list(self.turn.unsent)
        self.sent_attachments = list(self.turn.attachments)

        # A cancel of the previous response just before this message is a
        # "Send now", not a Stop: take over its run and unsent messages
        # (`park_cancelled_turn`). Claimed early: the model patch can take
        # seconds and the grace window is short.
        self.adopted_run_id = None
        self.adopted_queue = None
        self.adopted_run_text = None
        own_task_id = _owui_request_run_id(self.__metadata__)
        if (self.owui_origin_chat_id and not self.channel_id
                and _owui_sends_mid_run(self.owui_origin_chat_id)
                and await _sent_from_a_page(self.__metadata__, self.owui_origin_user_id)):
            # From Open WebUI 0.13.4 a page sends this with no Send now cancelling the
            # running reply first: end it as one, so it is parked for this claim like on
            # 0.13.3 (ELI-509). An API client's message waits behind the run, as before.
            await _hand_over_running_reply(self.conn, self.session_key, own_task_id)
        claimed = await self.conn.claim_cancelled_turn(self.session_key)
        if self.owui_origin_chat_id and not self.channel_id:
            self.conn.register_reply_call(self.session_key, id(self), own_task_id, call=self)
            _remember_reply_run(self.owui_origin_chat_id, (self.__metadata__ or {}).get("message_id"),
                                self.__metadata__)
            self.reply_call_registered = True
        if claimed:
            self.turn.waiting = claimed.get("waiting", []) + self.turn.waiting
            if claimed["carried"]:
                self.turn.unsent = claimed["carried"] + self.turn.unsent
                # One send carries both: it is typed only when both were (fail closed).
                self.internal_type = self.turn.internal = _merged_internal(claimed.get("internal"), self.internal_type)
                self.turn.attachments = claimed.get("attachments", []) + self.turn.attachments
                pipe_log(
                    f"  carrying {len(claimed['carried'])} unsent message(s) "
                    "from the cancelled reply"
                )
            self.adopted_run_id = claimed["run_id"]
            self.adopted_queue = claimed["queue"]
            if self.adopted_run_id:
                self.adopted_run_text = claimed.get("run_text")
                self.turn.run_id = self.adopted_run_id
                self.turn.queue = self.adopted_queue
                self.turn.run_text = self.adopted_run_text
                pipe_log(
                    f"  new message right after a cancel: keeping run "
                    f"{self.adopted_run_id[:20]}... alive and continuing it in this "
                    "reply before sending the message"
                )

        # An image over the Gateway's cap is refused whole: shrink it once, after
        # the claim (which must not wait behind the fit), so every later send
        # carries the copy that fits. The whole list is checked, since a claimed
        # turn carries a cancelled reply's images. Only an oversized image leaves
        # the event loop, one fit at a time (each holds the decoded photo).
        if not self._send_texts and _images_over_cap(
                self.turn.attachments, self.conn.gateway_max_image_bytes):
            try:
                async with _image_fit_lock:
                    fitted = await asyncio.to_thread(
                        _fit_image_attachments, self.turn.attachments,
                        self.conn.gateway_max_image_bytes)
            except ImageTooLargeError as e:
                await _emit_status(self.__event_emitter__, "", done=True)
                yield str(e)
                # The messages claimed for this send will not go out with it.
                self.end_waiting_replies_unsent()
                self.ended = True
                return
            # The retry copy and this message's list hold the originals: swap in the fits.
            fitted_for = {id(a): f for a, f in zip(self.turn.attachments, fitted)}
            self.sent_attachments = [fitted_for.get(id(a), a) for a in self.sent_attachments]
            self.image_attachments = [fitted_for.get(id(a), a) for a in self.image_attachments]
            self.turn.attachments = fitted

        # Apply the model (ELI-59): a per-session lock and a TTL cache collapse a
        # burst's identical patches. A failure is reported, not retried: it
        # fails the same way twice (ELI-131).
        patch_err = None
        async with self.conn.model_patch_lock(self.session_key):
            if self.conn.model_patch_cached(self.session_key, self.model_override):
                pipe_log(
                    f"  model patch skipped (cached: "
                    f"{self.model_override or 'agent default'})"
                )
            else:
                try:
                    patch_resp = await _run_request(
                        self.conn, RUN_PATCH,
                        dict(key=self.session_key, model=self.model_override),
                        timeout=10
                    )
                    if not _model_patch_matches(self.model_override, patch_resp):
                        resolved_model = _resolved_model_key(patch_resp)
                        raise GatewayError(
                            "model override did not apply "
                            f"(wanted {self.model_override or 'agent default'}, "
                            f"got {resolved_model or 'agent default'})"
                        )
                    if self.model_override:
                        pipe_log(f"Applied model override: {self.model_override}")
                    else:
                        pipe_log("Cleared model override; using agent default")
                    self.conn.record_model_patched(self.session_key, self.model_override)
                except Exception as e:
                    patch_err = e
                    pipe_log(f"  [diag] model patch failed: {type(e).__name__}: {e!r}")
                if patch_err is not None:
                    self.conn.invalidate_model_patch(self.session_key)
        if patch_err is not None:
            await _emit_status(self.__event_emitter__, "", done=True)
            yield _explain_session_patch_failure(
                patch_err,
                model_override=self.model_override,
                agent_id=self.pipe.valves.AGENT_ID,
                user_text=self.text,
            )
            self.ended = True
            return

        # Tool cards for this session's runs whoever started them (`ensure_message_subscription`).
        await self.conn.ensure_message_subscription(self.session_key)
        # The run's messages come pushed from here on (ELI-381); a later mark that
        # differs means a push may be missing (`run_end_messages`). A failed
        # subscription gets none: no mark, so the reply reads `chat.history`.
        self.transcript_start = (self.conn.transcript_mark(self.session_key)
                                 if self.conn.subscribed_to_messages(self.session_key) else None)

    async def admit(self):
        """The run this reply streams: a duplicate Open WebUI call's (ELI-82), a
        taken-over run, or a fresh send once the session is idle."""
        # A message that arrives during a run becomes its own run, never a
        # steer-merge: that returns a phantom runId with no terminal, and the
        # bubble renders nothing. Whether a run is active is the Gateway's call
        # (sessions.describe): OWUI's worker processes each see only their own runs.

        # Open WebUI can call the pipe twice for one reply (ELI-82), up to ten
        # minutes apart. A second call with the same text follows the first
        # call's run instead of running it twice.
        reply_id = (self.__metadata__ or {}).get("message_id")
        prior = (self.conn.reply_sent(self.session_key, reply_id)
                 if self._send_texts is None and not self.adopted_run_id else None)
        if prior and prior["text"] == "\n\n".join(t for t in self.turn.unsent if t):
            pipe_log(f"  this reply already sent its message as run "
                     f"{prior['run_id'][:20]}... (a second call from Open WebUI); "
                     "following that run instead of sending it again")
            found = None
            while True:
                changed = self.conn.session_change_event(self.session_key)
                try:
                    hist = await self.conn.session_history(self.session_key, limit=RUN_HISTORY_LIMIT)
                except Exception as ex:
                    pipe_log(f"  chat.history for the sent run failed: {ex!r}")
                    break
                found = _stub_turn(hist, reply_id)
                if found is None or found["closed"]:
                    break
                if not await self._session_run_active():
                    # The closing message can land after the read above: read once more.
                    try:
                        hist = await self.conn.session_history(self.session_key, limit=RUN_HISTORY_LIMIT)
                        found = _stub_turn(hist, reply_id) or found
                    except Exception as ex:
                        pipe_log(f"  chat.history after the run ended failed: {ex!r}")
                    break
                await changed.wait()
            if found is not None:
                for item in _history_renderer(found["messages"]).finished_output():
                    if item.get("type") == "message":
                        yield (item.get("content") or [{}])[0].get("text", "")
                    else:
                        yield {"type": "response.output_item.added",
                               "output_index": _OUTPUT_APPEND_INDEX, "item": item}
                await _emit_status(self.__event_emitter__, "", done=True)
                self.ended = True
                return
            pipe_log("  the sent run is not in the transcript; sending the message")

        if (self.adopted_run_id and self.adopted_queue is None
                and not await self._session_run_active()):
            # It ended in the cancel/re-send gap with nothing buffered: send normally.
            pipe_log("  adopted run already ended; sending the message normally")
            self.adopted_run_id = None
            self.adopted_run_text = None
            self.turn.run_id = None
            self.turn.run_text = None
        if self.adopted_run_id:
            # Stream the adopted run's rest here; this message is sent afterwards
            # as its own run.
            self.our_run_id = self.adopted_run_id
            self.resolved_thinking = None
            self.pending_clamp_note = ""
            if self.adopted_queue is not None:
                self.queue = self.adopted_queue
            else:
                self.queue = self.conn.register_consumer(self.session_key, self.our_run_id)
            self.turn.queue = self.queue
            await _emit_status(
                self.__event_emitter__,
                ui_text("continuing", self.lang),
                done=False,
            )
        else:
            # The per-session lock covers wait + send + registration, so the next
            # waiter sees our run active instead of racing into the same idle
            # window, where the Gateway steer-merges it (ELI-56). Never prepend
            # `/queue followup`: the Gateway leaks it verbatim from a device send.
            # Messages waiting behind one run go out together (`hand_on`).
            joins = self._send_texts is None and bool(self.turn.reply) and not self.channel_id
            if joins:
                self.conn.send_waiters(self.session_key).append(self)
            try:
                async for item in self.wait_and_send(reply_id):
                    yield item
            finally:
                if joins:
                    self.conn.drop_send_waiter(self.session_key, self)
            if self.ended:
                return
        self.show_thinking = await _thinking_visible(self.conn, self.session_key, self.pipe.valves)
        self.register_target()

    async def queued_behind_pending(self) -> bool:
        """Whether an earlier message of this chat still waits for the Gateway: this one goes
        behind it, to keep the order (ELI-504)."""
        meta = self.__metadata__ or {}
        return bool(self.can_defer() and await _pending_waiting(meta["chat_id"]))

    def can_defer(self) -> bool:
        """A message of a saved chat, not a channel mention or an Open WebUI background task."""
        meta = self.__metadata__ or {}
        chat_id = meta.get("chat_id")
        return bool(chat_id and not _thread_chat(chat_id) and meta.get("message_id") and not _channel_id_of(chat_id)
                    and not self.__task__)

    async def defer_for_gateway(self, error, *, sending: bool = False) -> bool:
        """Keep this message in the chat for the pending worker instead of showing an error:
        its reply waits, marked, and the worker sends it once the Gateway is back (ELI-504).
        False when it cannot wait: the error is shown as before. A kept message that meets a
        down Gateway again goes back to waiting."""
        if not self.can_defer() or not pending_retryable(error):
            return False
        if sending and (self.turn.waiting or len(self.turn.unsent) > 1):
            return False  # several messages go as one send: shown, not kept
        meta = self.__metadata__ or {}
        chat_id, message_id = meta["chat_id"], meta["message_id"]
        if self.pending_sent_at is not None:
            await _pending_release(chat_id, message_id, _pending_process_token())
            if self.turn is not None:
                self.turn.deferred = True  # `_pending_run` leaves a reply that waits again as it is
            pipe_log(f"  pending: {message_id[:8]}... waits again ({error})")
            return True
        payload = _pending_payload(self.body, meta)
        sent_at = pending_sent_time(meta)
        if payload is None or not await _pending_enqueue(
                chat_id, message_id, payload, sent_at, _owui_request_run_id(meta)):
            return False
        await _emit_status(self.__event_emitter__, ui_text("gateway_wait", self.lang), done=False)
        if self.turn is not None:
            self.turn.deferred = True
        ref = {"chat_id": chat_id, "message_id": message_id, "user_id": meta.get("user_id"),
               "request_task_id": _owui_request_run_id(meta)}
        spawn_background(_pending_arm_after_request(self.pipe, ref))
        pipe_log(f"  pending: {message_id[:8]}... kept for the gateway ({error})")
        return True

    def end_waiting_replies_unsent(self) -> None:
        """The send carrying `turn.waiting`'s messages failed: those replies say so."""
        _end_unsent_replies(self.conn, self.turn.waiting, sent=False, note=ui_text("send_failed", self.lang))
        self.turn.waiting = []

    def hand_on(self) -> bool:
        """Hand this reply's message to the session's newest waiting reply,
        which sends both as one turn (ELI-188). Not when that reply asks for
        another thinking level: one send has one level. A command never joins:
        glued to other text it is no longer one, and no message joins across a
        waiting command, which would change what it applies to (ELI-376)."""
        order = list(self.conn.send_waiters(self.session_key))
        self.conn.drop_send_waiter(self.session_key, self)
        if _is_gateway_command(self.text) or self not in order:
            return False
        at = order.index(self)

        def across_a_command(w) -> bool:
            lo, hi = sorted((at, order.index(w)))
            return any(_is_gateway_command(x.text) for x in order[lo + 1:hi])
        waiters = [w for w in order if w is not self and not _is_gateway_command(w.text)
                   and not across_a_command(w)]
        mine = self.turn.reply["message_id"]
        later = next((w for w in reversed(waiters) if w.turn.reply["message_id"] != mine), None)
        if later is None or any(w.requested_thinking != self.requested_thinking for w in waiters):
            return False
        # A relayed message and a typed one never go as one send: each keeps its provenance (ELI-593).
        if later.internal_type != self.internal_type:
            return False
        at_text = getattr(later, "handed_texts", 0)
        at_image = getattr(later, "handed_images", 0)
        later.turn.unsent[at_text:at_text] = self.turn.unsent
        later.turn.attachments[at_image:at_image] = self.turn.attachments
        later.handed_texts = at_text + len(self.turn.unsent)
        later.handed_images = at_image + len(self.turn.attachments)
        later.turn.waiting = later.turn.waiting + self.turn.waiting + [self.turn.reply]
        pipe_log(f"  {len(self.turn.unsent)} queued message(s) go with a later one "
                 f"(reply {later.turn.reply['message_id'][:8]}...)")
        self.turn.unsent, self.turn.attachments, self.turn.waiting = [], [], []
        return True

    def steers_into_active_run(self) -> bool:
        """Whether this message is steered into the session's running run
        Text only, since the Gateway keeps images for a later turn; never in a
        channel thread; only into this chat's own run at the same model and
        thinking level."""
        return (not self.turn.attachments and not self.channel_id
                and (self.conn.user_turn_run_active(self.session_key, self.chat_id)
                     or self.gateway_lists_this_chats_reply_run())
                and self.conn.sent_settings.get(self.session_key)
                == (self.model_override, self.requested_thinking))

    def gateway_lists_this_chats_reply_run(self) -> bool:
        """The Gateway's own row names the session's one active run, it is this chat's reply run, and this
        connection has an open consumer for exactly that run: a run the Pipe has not seen a first event of yet
        (`live_runs` counts a consumer only once it started) is still the one the Gateway steers into (ELI-578:
        no 'Queued: waiting' flash before the steer). Without such a consumer (a restart mid-run, a run handed
        over to a turn writer, an ended one) the message queues as before."""
        ids = self.gateway_active_run_ids
        parsed = parse_pipe_run_id(ids[0]) if len(ids) == 1 else None
        return bool(parsed and parsed["kind"] == PIPE_RUN_REPLY and parsed["chat"] == self.chat_id
                    and self.conn.has_open_consumer(self.session_key, ids[0]))

    def _busy_direct_exec(self):
        return (getattr(self, "session_runtime", None) == _EMBEDDED_RUNTIME
                and _interrupts_exec(self.conn)
                and any(_running_exec(self.conn, self.session_key, rid)
                        for rid in self.conn.live_runs(self.session_key)))

    async def _before_direct_send(self):
        # Permission resolution and startup retries can race a new tool.
        if self.to_be_steered and self.session_runtime == _EMBEDDED_RUNTIME:
            while True:
                changed = self.conn.session_change_event(self.session_key)
                if not self._busy_direct_exec():
                    return
                await changed.wait()

    async def wait_and_send(self, reply_id):
        """Wait for the run to settle, then send as a fresh run (ELI-56) or hand on."""
        if gateway_below_minimum(self.conn.gateway_version):
            pipe_log(f"  not sent: Gateway {self.conn.gateway_version} is older than "
                     f"{MIN_GATEWAY_VERSION_TEXT}")
            await _emit_status(self.__event_emitter__, "", done=True)
            yield _plain_error(ERROR_OLD_GATEWAY,
                               f"OpenClaw Gateway {self.conn.gateway_version} is older than "
                               f"{MIN_GATEWAY_VERSION_TEXT}, the oldest this Pipe supports.",
                               self.text)
            self.end_waiting_replies_unsent()
            self.ended = True
            return
        async with self.conn.send_section(self.session_key):
            # Wait on `sessions.changed` pushes, re-reading state after each.
            # No poll and no ceiling (ELI-88): a ceiling would release a message
            # into a live run, where claude-cli drops it.
            self.to_be_steered = False

            async def active():
                # Steerable: the Gateway steers it in at the next tool boundary.
                busy = await self._session_run_active()
                if busy and self.steers_into_active_run():
                    if self._busy_direct_exec():
                        pipe_log("Direct steer: waiting for exec result")
                        return True
                    pipe_log("Session has an active run; sending now, to be steered into it")
                    self.to_be_steered = True
                    return False
                return busy

            async def queued():
                if self._busy_direct_exec():
                    await _emit_status(self.__event_emitter__, ui_text("steer_pending", self.lang), done=False)
                    self.wait_line_shown = True
                    return
                pipe_log("Session has an active run (gateway-authoritative); "
                         "queueing behind it")
                await _emit_status(
                    self.__event_emitter__,
                    ui_text("queued_wait", self.lang),
                    done=False,
                )
                self.wait_line_shown = True
            ever_active = await _wait_for_session_idle(
                self.conn, self.session_key, active, on_busy=queued)
            if ever_active and not self.to_be_steered:
                pipe_log("  active run settled; sending queued message as its own run")
            if self in self.conn.send_waiters(self.session_key) and self.hand_on():
                await _emit_status(self.__event_emitter__, "", done=True)
                self.ended = True
                return

            # The OWUI message id in the run id ties a reply orphaned by a
            # restart to its run (ELI-90, `_stub_turn`).
            def new_run_key(fresh=False):
                # A message kept for the Gateway sends again as it first would have, so a send
                # that did arrive is never run twice (ELI-504). A spent key is replaced.
                # A retry that drops the thinking level is a new run: its key is new too.
                return (pipe_run_id(self.chat_id, reply_id,
                                    at=None if fresh or self.body.get(THINKING_DROPPED_KEY)
                                    else self.pending_sent_at) if reply_id
                        else f"{_message_prefix(self.chat_id)}{time.time()}")
            idempotency_key = new_run_key()
            # Fit the level to this model's ladder (ELI-652): sent as it is when
            # offered, else not sent, with a note; never replaced by a guess.
            # A ladder the Gateway stated by a rejection beats describe's, which
            # overreports for catalog-gated models. Look up by `model_override`
            # (the routing key) first: the rejection names that key, and the
            # vendor key alone missed it every turn.
            _state_dir_valve = getattr(self.pipe.valves, "STATE_DIR", "")
            effective_ladder = _send_thinking_ladder(
                (self.model_override, self.session_model_key), self.session_thinking_ladder, _state_dir_valve)
            model_key = self.model_override or self.session_model_key
            runtime = self.session_runtime
            if runtime is None and self.requested_thinking == THINKING_OFF and _off_ignored_on_claude_cli(model_key):
                # Only then: the catalog file, read off the loop.
                runtime = await asyncio.to_thread(_model_runtime, model_key, _state_dir_valve)
            effective_ladder = _honoured_thinking_ladder(effective_ladder, model_key, runtime)
            self.resolved_thinking, thinking_note = fit_to_ladder(
                self.requested_thinking, effective_ladder)
            # Held until `visible_message_text` exists, so the note persists on reload.
            self.pending_clamp_note = ""
            if thinking_note:
                pipe_log(f"thinking: {thinking_note}")
                # Logged every time, shown once: the dropdown keeps the level.
                if self.conn.should_announce_thinking_note(self.session_key, thinking_note):
                    self.pending_clamp_note = f"_{thinking_note}_\n\n"
                    yield self.pending_clamp_note
            # Listen before sending: early events with no consumer would go to
            # the turn writer, which would take over the message mid-stream.
            self.queue = self.conn.register_consumer(self.session_key, idempotency_key)
            self.conn.sent_settings[self.session_key] = (self.model_override, self.requested_thinking)
            send_params = self._chat_send_params(
                message=_with_system_note(self.system_note,
                                          "\n\n".join(t for t in self.turn.unsent if t)),
                idempotency_key=idempotency_key,
                attachments=_numbered_attachments(
                    self.turn.attachments, combined=len(self.turn.unsent) > 1),
                thinking=self.resolved_thinking,
            )
            # One wait budget for the send and its resend, which take one route.
            send_started = time.monotonic()
            try:
                for resend in (False, True):
                    try:
                        send_resp = await _run_request(self.conn, RUN_SEND, send_params,
                                                       timeout=30, started=send_started,
                                                       before_send=self._before_direct_send)
                        break
                    except GatewayError as ex:
                        if resend or not is_unpublished_input(ex):
                            raise
                        # Committed but never published, and its key is spent (ELI-359): once
                        # more under a new key, which runs it once. A second refusal is shown.
                        self.conn.unregister_consumer(self.session_key, idempotency_key, queue=self.queue)
                        idempotency_key = new_run_key(fresh=True)
                        self.queue = self.conn.register_consumer(self.session_key, idempotency_key)
                        pipe_log(f"  chat.send: {ex}; sending once more as {idempotency_key}")
                        send_params = {**send_params, "idempotencyKey": idempotency_key}
            except asyncio.TimeoutError:
                self.conn.unregister_consumer(self.session_key, idempotency_key, queue=self.queue)
                await _emit_status(self.__event_emitter__, "", done=True)
                yield _plain_error(ERROR_TIMEOUT, "Gateway did not respond to chat.send", self.text)
                self.end_waiting_replies_unsent()
                self.ended = True
                return
            except Exception as e:
                self.conn.unregister_consumer(self.session_key, idempotency_key, queue=self.queue)
                await _emit_status(self.__event_emitter__, "", done=True)
                if await self.defer_for_gateway(e, sending=True):
                    self.end_waiting_replies_unsent()
                    self.ended = True
                    return
                yield _plain_error(ERROR_SEND, f"Error sending message: {e}", self.text)
                self.end_waiting_replies_unsent()
                self.ended = True
                return
            self.our_run_id = send_resp.get("runId") or idempotency_key
            pipe_log(f"Captured runId: {self.our_run_id}")
            if self.pending_sent_at is not None:
                # The Gateway has it: off the pending list (ELI-504).
                await _pending_delivered(self.owui_origin_chat_id, reply_id, proc=_pending_process_token())
            if self.our_run_id != idempotency_key:
                self.conn.unregister_consumer(self.session_key, idempotency_key, queue=self.queue)
                self.queue = self.conn.register_consumer(self.session_key, self.our_run_id)
            self.sent_texts = list(self.turn.unsent)
            self.sent_attachments = list(self.turn.attachments)
            self.conn.note_reply_sent(self.session_key, reply_id, self.our_run_id,
                                 "\n\n".join(t for t in self.sent_texts if t))
            self.turn.unsent = []
            self.turn.attachments = []
            await _file_context_commit(self.conn, _state_dir(getattr(self.pipe.valves, "STATE_DIR", "")),
                                       self.session_key, self.sent_texts)
            if getattr(self, "to_be_steered", False):
                self.wait_line_shown = False
                await _emit_status(self.__event_emitter__, ui_text("steer_pending", self.lang), done=False)
            if self.channel_commit is not None:
                # The Gateway has the turn: commit the thread's cursors.
                self.channel_commit()
                self.channel_commit = None
                _ensure_channel_watcher(lambda: self.pipe.valves)
            _end_unsent_replies(self.conn, self.turn.waiting, sent=True, lang=self.lang)
            self.turn.waiting = []
            self.turn.run_id = self.our_run_id
            self.turn.queue = self.queue
            self.turn.run_text = None

    def register_target(self):
        """After admission: tie the run to this reply's message."""
        # Tell the connection which OWUI message this run streams into, so a
        # turn writer can continue it if this inline turn ends first (see
        # _turn_route_now in writer.py).
        self.owui_message_id = (self.__metadata__ or {}).get("message_id")
        self.conn.register_run_target(
            self.session_key, self.our_run_id, self.owui_origin_chat_id, self.owui_message_id,
            thinking=self.resolved_thinking,
            request_task_id=_owui_request_run_id(self.__metadata__),
            steer_pending=bool(getattr(self, "to_be_steered", False)),
            show_thinking=self.show_thinking,
        )
        # An idle row read after admission means the run is over; one read
        # before may show the previous run's settle.
        self.admitted_at = float("-inf") if self.adopted_run_id else time.monotonic()
        if self.adopted_run_id:
            # Its first messages may have been pushed before this reply subscribed.
            self.transcript_start = None
        # After a gap the run's own final may be lost, so another settle may be the first sign.
        self.signals_lost = False
        if self.adopted_run_id and self.adopted_queue is not None:
            self.conn.seed_run_renderer(self.session_key, self.our_run_id, self.queue,
                                   run_text=self.adopted_run_text)
        self.bearer_token = _extract_request_bearer(self.__request__)

    async def consume(self):
        """The run's events, until its end, a handover or a cancel."""
        # A secret the run requests is asked on this reply's socket (ELI-96).
        _secret_asker_join(self)
        self.done = False
        self.event_count = 0
        self.text_yielded = False
        self.error_shown = ""  # the run's "**Error:**" line, once shown
        self.model_silent = False  # the run failed only because the model said nothing (ELI-336)
        self.aborted = False
        # The run whose own end said it was aborted (a stop from any surface), and
        # the Gateway's `stopReason` for it (ELI-512).
        self.aborted_run_id = None
        self.abort_stop_reason = None
        # The parked run was stopped, not claimed by a follow-up: the reply ends on
        # "Stopped" (ELI-512 P1-6). `status_closed`: the closing lines went out, so a
        # later stop shows it itself, after them.
        self.stopped_shown = False
        self.status_closed = False
        self.first_event_arrived = False
        # The run's last-call usage, from its `chat` final (ELI-177).
        self.run_usage = None
        # A send the Gateway queued or steered gets a lone `chat` final first.
        self.enqueued_not_started = False
        # The renderer a turn writer uses too (ELI-147). Its `received` text is
        # the baseline cumulative events are diffed against (ELI-80).
        self.renderer = _TurnRenderer(self.lang)
        # Whether this turn shows the model's thinking, decided once the run is sent (`_thinking_visible`).
        self.show_thinking = getattr(self, "show_thinking", False)
        self.renderer.show_thinking = self.show_thinking
        # Listed by the Status Action while this reply runs (ELI-186).
        live_key = (self.owui_origin_chat_id, getattr(self, "owui_message_id", None))
        if all(live_key):
            self.steer_task = asyncio.current_task()
            self.steer_closed = asyncio.Event()
            self._listen_queue()
            _live_replies()[live_key] = self.renderer
        # Raw shown text, the state the text hooks read. Carried over when
        # continuing another reply's run; `visible_message_text` starts empty.
        self.assistant_stream_text = ""
        if self.adopted_run_text:
            self.renderer.seed(self.adopted_run_text)
            self.assistant_stream_text = self.adopted_run_text.get("stream", "")
        self.visible_message_text = self._initial_visible_text + self.pending_clamp_note
        self.pending_prompt_text = ""
        self.pending_media_text = ""
        # Gateway image blocks show only when no MEDIA: directive did.
        self.media_shown = False
        self.end_history = None
        # Codex images: attached to the stored message after the final (ELI-322).
        self.images_made = 0
        # The reply's maps: page by map id, and the ids the chat was shown (`show_maps`).
        self.map_pages: dict = {}
        self.map_failed: dict = {}   # map id -> (tries, time) of a failed `map.get` (bounded while streaming)
        self.live_view_embed: str | None = None
        self.maps_shown: set[str] = set()
        # Paths the reply named: the Gateway stores each as an image block after
        # the final (ELI-328).
        self.gateway_media: set[str] = set()
        self.event_media: set[str] = set()   # bare names and URLs of `mediaUrls`, shown once
        self.last_snapshot_text = ""
        self.last_snapshot_time = 0.0
        self.snapshot_interval_s = 1.0
        self.snapshot_min_delta_chars = 250
        self.queued_shown = False
        # An interrupted run goes to the turn writer, whose settled row decides
        # who continues it (DESIGN 2.7).
        self.handed_over = False
        # A reply with no Open WebUI message (API) applies the owner rule itself.
        self.awaiting_owner = False
        self.owner_notice_before = False
        self.owner_resumes = 0
        self.owner_run = None
        # Background Agent calls keep the run open, so the reply says why (ELI-163).
        self.background_agents = 0
        # The run went on as a later steered message's answer: its run id.
        self.steered_into = None

        self.adopt_new_run = True
        try:
            while self.adopt_new_run:
                self.adopt_new_run = False
                self.fence_item_start = len(self.assistant_stream_text)
                try:
                    while not self.done:
                        # No silence timer: a quiet queue is often a long tool
                        # call. The run's own signals end the reply.
                        msg = await self.queue.get()
                        if msg.get("type") == _QUEUE_NOTICE:
                            try:
                                if msg.get("idem"):
                                    # Keep a running card and its result on the same side
                                    # of the boundary. No timer or second steer.
                                    if self.renderer._active_tool_names:
                                        self.queued_boundary = msg
                                    else:
                                        try:
                                            await self._queue_boundary(msg)
                                        finally:
                                            if self._original_correction is not None:
                                                yield self._original_correction
                                elif msg.get("reply") == self.owui_message_id and self.queue_listener:
                                    self.queue_dirty = False
                                    self._schedule_pickup()
                            except Exception as ex:
                                pipe_log(f"OWUI queue pickup failed: {type(ex).__name__}")
                            continue
                        if msg.get("type") == _ROW_MARKER_TYPE and self.awaiting_owner:
                            async for chunk in self.on_owner_row(msg):
                                yield chunk
                            continue

                        if msg.get("type") == _ROW_MARKER_TYPE:
                            async for chunk in self.on_settle_row(msg):
                                yield chunk
                            continue

                        if msg.get("type") == _RESTART_MARKER_TYPE:
                            self.on_restart()
                            continue

                        if msg.get("type") == _GAP_MARKER_TYPE:
                            self.on_gap()
                            continue

                        if msg.get("_steered"):
                            await self.on_steered(msg["_steered"])
                            continue

                        if msg.get("type") == _STEERED_MARKER_TYPE:
                            # A later message was steered in: the rest is its answer.
                            self.steered_into = msg.get("into")
                            self.done = True
                            pipe_log(f"  a later message was steered into run "
                                     f"{str(self.our_run_id)[:24]}...; this reply ends here")
                            continue

                        self.event_count += 1
                        self.first_event_arrived = True
                        payload = msg.get("payload", {})
                        stream = payload.get("stream")
                        data = payload.get("data", {})
                        name = data.get("name", "")
                        phase = data.get("phase", "")
                        state = payload.get("state", "")
                        if (self.event_count == 1 and state == "final" and msg.get("event") == "chat"
                                and not payload.get("message")):
                            self.enqueued_not_started = True

                        evt_session = payload.get("sessionKey", "")
                        evt_run_id = payload.get("runId", "")
                        if evt_session and evt_session != self.session_key:
                            pipe_log(f"  queue delivered wrong session: {evt_session[:40]}...")
                            continue
                        if evt_run_id and evt_run_id != self.our_run_id:
                            pipe_log(f"  queue delivered wrong run: {evt_run_id[:20]}...")
                            continue
                        if (self.wait_line_shown and not self.enqueued_not_started
                                and evt_run_id == self.our_run_id):
                            await self.show_run_started()

                        err = (str(data.get("error", "unknown"))
                               if stream == "lifecycle" and phase == "error" else "")
                        aborted_run = state == "aborted" or data.get("aborted") is True
                        if aborted_run:
                            self.aborted_run_id = self.our_run_id
                            self.abort_stop_reason = payload.get("stopReason") or data.get("stopReason")
                        if self.hand_over_after_kill(err, aborted_run):
                            continue
                        if not aborted_run and not err and state not in ("final", "error"):
                            self._observe_queue_progress(evt_run_id, stream)
                        async for chunk in self.on_completion(payload, stream, phase, state, err, aborted_run):
                            yield chunk

                        # One renderer, shared with the turn writer (ELI-147).
                        if (stream == CODEX_ITEM_STREAM and phase == "completed"
                                and data.get("type") == "imageGeneration"):
                            self.images_made += 1
                        if stream == COMPACTION_STREAM:
                            pipe_log(f"  Compaction: phase={phase} completed={data.get('completed')}")
                        if stream in ("assistant", "item", "tool", PIPE_NOTE_STREAM, COMPACTION_STREAM, THINKING_STREAM):
                            added = self._feed_queue_frame(payload) if self.queue_claim else self.renderer.feed(payload)
                            # The thinking block, as a Responses item OWUI folds into its output list (ELI-588).
                            for event in (a for a in added if _is_reasoning_event(a)):
                                yield event
                            for text in (a for a in added if isinstance(a, str)):
                                async for chunk in self.show_text(text):
                                    yield chunk
                        if stream == "assistant":
                            # `MEDIA:` lines the Gateway took out (ELI-328).
                            for url in _event_media_urls(data):
                                if _is_gateway_media_name(url):
                                    self.gateway_media.add(url)
                                elif url not in self.event_media:
                                    self.event_media.add(url)
                                    async for chunk in self.show_text(f"\nMEDIA:{url}\n"):
                                        yield chunk

                        # Tool cards are Responses items OWUI folds into its
                        # output list, never part of the message text (ELI-147).
                        if stream == "tool":
                            events = [a for a in added if isinstance(a, dict) and not _is_reasoning_event(a)]
                            if phase == "start":
                                pipe_log(f"  Tool start: {name}")
                                await self.maybe_show_live_view(name, data.get("args"))
                                if events and self.pending_media_text:
                                    # A held directive's code span ends here (ELI-111).
                                    held, self.pending_media_text = self.pending_media_text, ""
                                    resolved = await self.settle_held_media(held)
                                    self.assistant_stream_text += held
                                    self.record_visible_chunk(resolved)
                                    yield resolved
                                    self.text_yielded = True
                                for event in events:
                                    yield event
                                if events:
                                    self.fence_item_start = len(self.assistant_stream_text)

                            elif phase == "result":
                                pipe_log(
                                    f"  Tool result: {name} "
                                    f"({len(_tool_result_text(data.get('result', {})))} chars)"
                                    f"{' [error]' if data.get('isError') is True else ''}"
                                )
                                for event in events:
                                    yield event
                                await self.show_maps()
                                if self.queue_deferred:
                                    self._observe_queue_progress(evt_run_id, stream)
                                if self.queued_boundary and not self.renderer._active_tool_names:
                                    boundary, self.queued_boundary = self.queued_boundary, None
                                    try:
                                        try:
                                            await self._queue_boundary(boundary)
                                        finally:
                                            if self._original_correction is not None:
                                                yield self._original_correction
                                    except Exception as ex:
                                        pipe_log(f"OWUI queue boundary failed: {type(ex).__name__}")
                                if _is_background_agent_launch(name, _tool_result_text(data.get("result", {})),
                                                               data.get("isError") is True):
                                    self.background_agents += 1
                                    await _emit_status(self.__event_emitter__,
                                                       _background_agents_line(self.background_agents, self.lang))

                        # The Pipe's own notes (ELI-197), compaction's too (ELI-283).
                        if stream in (PIPE_NOTE_STREAM, COMPACTION_STREAM):
                            for event in (a for a in added if isinstance(a, dict)):
                                yield event
                            self.fence_item_start = len(self.assistant_stream_text)

                        if stream == "item":
                            pipe_log(f"  Item: kind={data.get('kind','')} "
                                     f"status={data.get('status','')} "
                                     f"title={str(data.get('title',''))[:50]}")

                except (asyncio.CancelledError, GeneratorExit) as stop:
                    self._close_steering()
                    await self.park(stop)
                    raise

                else:
                    released = self.renderer.flush()
                    if released:
                        async for chunk in self.show_text(released):
                            yield chunk
                    async for chunk in self.finish_held_prompt():
                        yield chunk
                    async for chunk in self.finish_held_media():
                        yield chunk
                    async for chunk in self.finish_final_images():
                        yield chunk
                    async for chunk in self.close_open_cards():
                        yield chunk
                    await self.show_maps(final=True)

        finally:
            self._close_steering()
            live_key = (self.owui_origin_chat_id, self.owui_message_id)
            if all(live_key) and _live_replies().get(live_key) is self.renderer:
                _live_replies().pop(live_key, None)
            if self.awaiting_owner:
                self.conn.stop_awaiting_owner(self.session_key, self.owner_run)
            # Read the usage line while still holding the consumer: dropping it
            # closes a retired connection and the request never answers (#157 gate).
            status_lines = []
            try:
                if not self.aborted and self.text_yielded and not self.adopted_run_id and not self.handed_over:
                    status_lines = await _build_usage_status_lines(
                        self.conn, self.session_key, run_usage=await self.own_run_usage(),
                        with_context=shows_context_fill(self.conn.gateway_version, bool(self.steered_into)))
            finally:
                # A parked queue belongs to whoever claims the run.
                if not self.turn.parked:
                    if (self.done and not self.aborted and self.our_run_id and not self.handed_over
                            and not self.steered_into):
                        # The run ended here: its trailing `chat` final must not
                        # read as an early end or an unshown run.
                        self.conn.mark_delivered_live(self.session_key, self.our_run_id)
                        self.conn.unregister_run_target(self.session_key, self.our_run_id)
                    self.conn.unregister_consumer(self.session_key, self.our_run_id, queue=self.queue)
                    # Kept while a steered-in message's reply continues the run.
                    self.conn.forget_run_transcript(self.session_key, self.our_run_id)
                    self.turn.run_id = None
                    self.turn.queue = None
            if self.adopted_run_id and not self.aborted:
                await _emit_status(
                    self.__event_emitter__, ui_text("sending_message", self.lang), done=False)
            else:
                # One `status` per fact, since OWUI clamps each to one line. All
                # done=True: done=False made them shimmer before the last one.
                emit = self.__event_emitter__
                # A stopped reply ends on its "Stopped": Open WebUI shows the last
                # line, and an empty one after it left the bubble blank (ELI-512).
                stopped = ui_text("stopped", self.lang)
                closing = (status_lines + [self.stopped_line()] if self.stopped_shown
                           else status_lines or [""])
                if self.end_snapshot_follows():
                    # The end snapshot's own write saves them: a row save less.
                    emit = await self.unsaved_emitter()
                    self.final_statuses = [{"description": line, "done": True} for line in closing]
                for line in closing[:-1]:
                    await _emit_status(emit, line, done=True)
                if closing[-1] == stopped:
                    await self.show_stopped(emit)
                else:
                    await _emit_status(emit, closing[-1], done=True)
                # A stop released while they went out comes after them (P1-6).
                self.status_closed = True
                if self.stopped_shown and closing[-1] not in (stopped, self.stopped_line()):
                    await self.show_stopped()
                # The request's emitter tracks this; the unsaved one goes around it.
                self.turn.status_open = False

    async def on_steered(self, steered: dict) -> None:
        """Continue the run this message was steered into. What it sent before
        belongs to the earlier reply, so its closing whole-text events are not
        shown again."""
        run_text = steered.get("run_text")
        if isinstance(run_text, asyncio.Future):
            run_text = await run_text
        run_text = dict(run_text or {})
        earlier = run_text.pop("earlier", None)
        # Steered, its own run stays registered until its lone final.
        await _emit_status(self.__event_emitter__, ui_text("thinking", self.lang), done=False)
        # Settled once the run ends (`_settle_steered_replies`).
        self.steered_earlier = steered.get("earlier") or earlier
        self.steered_span_run = self.our_run_id
        self.our_run_id = steered["run"]
        self.turn.run_id = self.our_run_id
        self.conn.register_run_target(
            self.session_key, self.our_run_id, self.owui_origin_chat_id, self.owui_message_id,
            thinking=self.resolved_thinking, request_task_id=_owui_request_run_id(self.__metadata__),
            span_run=self.steered_span_run, before=self.steered_replies_before(), show_thinking=self.show_thinking)
        self.conn.seed_run_renderer(self.session_key, self.our_run_id, self.queue, run_text)
        self.renderer.seed(run_text)
        self.assistant_stream_text = run_text.get("stream", "")
        self.fence_item_start = len(self.assistant_stream_text)
        self.event_count = 0

    def steered_replies_before(self) -> list:
        """Earlier replies of the run this message was steered into, in order."""
        earlier = getattr(self, "steered_earlier", None)
        if not earlier:
            return []
        return [*(earlier.get("before") or []), {k: v for k, v in earlier.items() if k != "before"}]

    async def on_owner_row(self, msg):
        """A session row while the reply waits for its interrupted run's owner."""
        step = await self.owner_step(msg.get("row") or {})
        if step is None:
            return
        if step[0] == "end":
            if step[1]:
                note = f"\n\n{step[1]}" if self.visible_message_text.strip() else step[1]
                self.record_visible_chunk(note)
                yield note
                self.text_yielded = True
            self.done = True
        else:
            # Continue in the run that continues this one.
            _kind, new_run, new_queue = step
            self.conn.unregister_consumer(self.session_key, self.our_run_id, queue=self.queue)
            self.queue, self.our_run_id = new_queue, new_run
            self.turn.run_id, self.turn.queue = self.our_run_id, self.queue
            self.admitted_at, self.signals_lost = time.monotonic(), False
        self.awaiting_owner = False
        self.conn.stop_awaiting_owner(self.session_key, self.owner_run)

    async def show_run_started(self):
        """The run is going: the "Queued"/"Waiting" line gives way to the line a
        running reply shows (ELI-511)."""
        self.wait_line_shown = False
        pipe_log("  run started; queued status replaced")
        try:
            await _emit_status(self.__event_emitter__, ui_text("thinking", self.lang), done=False)
        except Exception as exc:
            # Best effort: the run's event that started it still shows.
            pipe_log(f"  could not replace queued status: {exc!r}")

    async def on_settle_row(self, msg):
        """A session row: the queued status, or the run's end when its final was lost."""
        row = msg.get("row") or {}
        # Waiting only for a real wait: the Gateway's capacity wait, or another
        # live run of the session. 2026.11.5 reports every send `queued` while it
        # admits it (ELI-511).
        if row.get("status") == "queued" and not self.first_event_arrived \
                and not self.queued_shown \
                and (row.get("reason") == CAPACITY_WAIT_REASON
                     or self.conn.live_runs(self.session_key) - {self.our_run_id}):
            self.queued_shown = self.wait_line_shown = True
            pipe_log(f"  session row says queued ({row.get('reason')}); showing Waiting until the run starts")
            await _emit_status(
                self.__event_emitter__,
                ui_text("queued_behind", self.lang),
                done=False,
            )
        # An idle session read after admission means the run is over, whichever
        # run settled last.
        admitted = msg.get("read_at", time.monotonic()) >= self.admitted_at
        if admitted and msg.get("resync"):
            self.signals_lost = True
        tail = None
        if row.get("hasActiveRun") is False and (
                row.get("lastRunId") == self.our_run_id
                or (admitted and self.signals_lost)):
            # Its terminal event never reached this reply; the transcript has it.
            pipe_log(f"  run settled (row status {row.get('status')}, "
                     f"last run {str(row.get('lastRunId'))[:24]}) without its final")
            tail = await self.settled_tail(row)
        elif row.get("hasActiveRun") and msg.get("resync") and admitted:
            # The session is busy, maybe with a later run: only this run's closer says it ended.
            tail = await self.settled_tail(row, closer_only=True)
            if tail is not None:
                pipe_log("  run closed in the transcript during a gap")
        if tail is not None:
            if tail:
                self.record_visible_chunk(tail)
                yield tail
                self.text_yielded = True
                await self.maybe_emit_snapshot(force=True)
            self.done = True

    def on_restart(self):
        """The Gateway process changed under the run."""
        # A new Gateway process may recover the run or need a resume: its row
        # decides in the turn writer, unless the reply `keeps_its_run`.
        if not self.keeps_its_run and _hand_over_run(self.conn, self.session_key,
                self.our_run_id, thinking=self.resolved_thinking, read_row=True, after_restart=True):
            self.handed_over = self.done = self.turn.handed_over = True
        elif self.awaiting_owner:
            spawn_background(self.conn.push_row(self.session_key))
        elif not self.owui_message_id:
            self.await_owner()
        else:
            pipe_log("  Gateway restarted; no message to hand over, waiting")

    def on_gap(self):
        """Events were lost on the Gateway socket."""
        # The turn writer rebuilds the message from the transcript, so hand it
        # over (ELI-147) with what it showed and the queued events. The consumer
        # goes before any await. A reply that `keeps_its_run`, or has no
        # message, keeps streaming and loses what the gap lost.
        self.signals_lost = True
        queued = []
        if not self.keeps_its_run and self.owui_message_id:
            queued = self.queue.take_all()
            # The gap's queue can hold the restart marker too: the count is already past it.
            restarted = any(m.get("type") == _RESTART_MARKER_TYPE for m in queued)
            if _hand_over_run(
                    self.conn, self.session_key, self.our_run_id,
                    thinking=self.resolved_thinking, read_row=True, after_restart=restarted,
                    reply={"message_id": self.owui_message_id,
                           "renderer": copy.deepcopy(self.renderer),
                           "events": [m.get("payload") or {} for m in queued
                                      if m.get("type") == "event"]}):
                self.conn.unregister_consumer(self.session_key, self.our_run_id,
                                              queue=self.queue)
                self.handed_over = self.done = self.turn.handed_over = True
                return
        for m in queued:
            self.queue.put_control(m)
        pipe_log("  event gap (Gateway socket dropped): "
                 "what it lost stays lost in this reply")

    def hand_over_after_kill(self, err, aborted_run) -> bool:
        """True when an outside kill or a shutdown abort took the run out of this reply."""
        # DESIGN 2.7: after an outside kill or a post-shutdown abort, the
        # Gateway or a resume may continue the run, so the turn writer takes the
        # message and the settled row picks the owner. Read the row now: its
        # push can come before this reply reads the kill (ELI-159).
        if _EXTERNAL_KILL_RE.search(err) or (aborted_run and self.conn._shutdown_seen):
            if not self.keeps_its_run and _hand_over_run(self.conn, self.session_key,
                    self.our_run_id, thinking=self.resolved_thinking, read_row=True):
                self.handed_over = self.done = self.turn.handed_over = True
                return True
            if not self.owui_message_id:
                self.await_owner()
                return True
        return False

    def park_on_limit(self, err) -> str | None:
        """A run refused for the account's usage limit: park this reply to go on
        by itself after the reset (ELI-556). Returns the note it shows, or None
        when the error is another one or the reply has no chat to come back to."""
        if not _limit_error(err) or self.channel_id or not self.owui_message_id \
                or not self.owui_origin_chat_id or _is_temporary_chat(self.chat_id):
            return None
        now = time.time()
        reset_at = _limit_reset_at(str(err), now)
        prefix = "\n\n" if self.text_yielded else ""
        note = _limit_note(reset_at, self.lang, _limit_zone(str(err)))
        rec = {"chat_id": self.chat_id, "message_id": self.owui_message_id, "session_key": self.session_key,
               "user_id": self.owui_origin_user_id, "role": (self.__user__ or {}).get("role"),
               "text": self.text or "", "failed_at": now, "reset_at": reset_at, "note": note,
               "run_id": self.our_run_id, "thinking": self.resolved_thinking, "owner": _limit_owner(self.pipe.valves)}
        state_dir = _state_dir(getattr(self.pipe.valves, "STATE_DIR", ""))
        if not _limit_enqueue(state_dir, rec):
            return None   # not parked: the error shows as any other, with no promise
        # Up to the request's own state, which decides its publish (a retry runs a reply inside it).
        t = self.turn
        while t is not None:
            t.limit_parked, t = True, t.parent
        spawn_background(_limit_park(self.conn, state_dir, rec))
        return prefix + note

    async def on_completion(self, payload, stream, phase, state, err, aborted_run):
        """The run's end signals and the error lines they show."""
        if _limit_error(err) or _limit_error(payload.get("errorMessage")):
            # Text the renderer holds goes out first: a park's note must end the reply (ELI-556).
            released = self.renderer.flush()
            if released:
                async for chunk in self.show_text(released):
                    yield chunk
            if self.pending_media_text:
                # A held `MEDIA:` directive too, after the flush (which can hold a new one).
                held, self.pending_media_text = self.pending_media_text, ""
                resolved = await self.settle_held_media(held)
                self.assistant_stream_text += held
                self.record_visible_chunk(resolved)
                if resolved:
                    yield resolved
                    self.text_yielded = True
        if stream == "lifecycle" and phase == "end":
            self.done = True
            if (payload.get("data") or {}).get("yielded") is True and self.renderer.yielded is None:
                # The Gateway says the run yielded (2026.11.5), whatever its tool said.
                self.renderer.yielded = ""
            if ((payload.get("data") or {}).get("terminalReply") or {}).get("disposition") == _DISPOSITION_SILENT:
                # From 2026.11.7 a person's NO_REPLY in a webchat turn is accepted (upstream 9bec8f8): the run
                # ends `done` with no text and no error, where it used to fail with EMPTY_RESPONSE_ERROR (ELI-336).
                self.model_silent = True
                pipe_log("  lifecycle end: the model ended silent -> done, nothing shown")
            pipe_log("  lifecycle end -> done")
        elif _is_model_silence(err):
            self.model_silent = self.done = True
            pipe_log("  lifecycle error: the model ended without text -> done, nothing shown")
        elif err and (note := self.park_on_limit(err)):
            self.error_shown = note
            self.record_visible_chunk(note)
            yield note
            self.done = True
            pipe_log("  lifecycle error: the usage limit -> parked")
        elif err:
            self.error_shown = "\n\n" + _plain_error(ERROR_RUN, err, self.text)
            self.record_visible_chunk(self.error_shown)
            yield self.error_shown
            self.done = True
            pipe_log("  lifecycle error -> done")
        if state == "final" and payload.get("runId") in (None, self.our_run_id):
            usage = (payload.get("message") or {}).get("usage") \
                if isinstance(payload.get("message"), dict) else None
            if _usage_prompt_tokens(usage):
                self.run_usage = usage
        if state in ("final", "cancelled", "error", "aborted") or aborted_run:
            self.done = True
            pipe_log(f"  payload state='{state}' aborted={aborted_run} -> done")
        # A run refused before it started (an inline `/model` not allowed) says
        # why only here (ELI-139).
        run_error = str(payload.get("errorMessage") or "").strip() \
            if state == "error" else ""
        if _is_model_silence(run_error):
            self.model_silent = True
        elif run_error and not self.error_shown and (note := self.park_on_limit(run_error)):
            self.error_shown = note
            self.record_visible_chunk(note)
            yield note
        elif (run_error and not self.error_shown
                and _thinking_rejection_retry_body(
                    self.body, run_error, self.resolved_thinking) is None):
            self.error_shown = "\n\n" + _plain_error(ERROR_RUN, run_error, self.text)
            self.record_visible_chunk(self.error_shown)
            yield self.error_shown

    async def park(self, stop):
        """OWUI ended this response: park the run."""
        # Stop and Send now both end the response, as a task cancel or a
        # generator close at a yield; both land here. Park first, synchronously:
        # the run goes on with its events buffered, and on Send now continues
        # in this message through the turn writer (ELI-158). The awaits after
        # it may be interrupted themselves.
        self.aborted = True
        grace_s = float(getattr(self.pipe.valves, "INTERRUPT_GRACE_SECONDS", 0) or 0)
        self.turn.parked = True
        self.conn.park_cancelled_turn(
            self.session_key, self.our_run_id, self.queue, self.turn.unsent, grace_s,
            internal=self.turn.internal,
            # Native Stop and Send now both cancel the host. A session-wide
            # /stop would also abort the separately admitted queue request.
            send_stop=self.pipe.valves.SEND_STOP_ON_CANCEL and not self.turn.pickup_in_flight,
            attachments=self.turn.attachments,
            run_text={**self.renderer.steer_baseline(), "stream": self.assistant_stream_text},
            settle=functools.partial(
                _settle_cancel_intent, self.conn, self.session_key, self.our_run_id,
                self.owui_origin_chat_id, self.__event_call__, self.owui_message_id,
                _owui_request_run_id(self.__metadata__)),
            waiting=self.turn.waiting,
            reply=({"message_id": self.owui_message_id,
                    "renderer": copy.deepcopy(self.renderer)}
                   if self.owui_message_id and not self.keeps_its_run else None),
            on_stop=self.on_parked_stop,
        )
        pipe_log(
            f"Generator {type(stop).__name__}: run parked "
            f"{grace_s:g}s with {len(self.turn.unsent)} unsent "
            "message(s), in case a new message follows"
            if grace_s > 0 else
            f"Generator {type(stop).__name__}: sending chat.abort"
        )
        try:
            await self.maybe_emit_snapshot(force=True)
        except (Exception, asyncio.CancelledError) as ex:
            pipe_log(f"  stop snapshot skipped: {ex!r}")

    def on_parked_stop(self):
        """The parked run is stopped: a Stop, or no follow-up claimed it. A Send
        now or a message sent while it worked claims it instead, and this reply
        stays as it was (ELI-512 P1-6). Synchronous, as the release is: before
        the closing lines they end on "Stopped"; after them it follows them."""
        if self.stopped_shown:
            return
        self.stopped_shown = True
        if self.status_closed:
            spawn_background(self.show_stopped())
        reply = self.stopped_ref()
        if reply is not None:
            # After Open WebUI's own end-of-reply save: its cards are closed, and one stopped
            # before any text says so, so a reload and the chat's preview show it (ELI-512).
            spawn_background(_close_unsent_reply(self.conn, reply, ui_text("stopped_reason", self.lang),
                                                 only_if_empty=True))

    def stopped_reply_ref(self) -> dict | None:
        """This reply's message, when it was stopped before showing any run text; else None."""
        # What the reply shows, not the run's raw text: a held MEDIA line is in that but not shown.
        return None if getattr(self, "visible_message_text", "").strip() else self.stopped_ref()

    def stopped_ref(self) -> dict | None:
        """This stopped reply's message, for `_close_unsent_reply`; None in a channel."""
        chat_id, message_id = getattr(self, "owui_origin_chat_id", None), getattr(self, "owui_message_id", None)
        renderer = getattr(self, "renderer", None)
        if not chat_id or not message_id or getattr(self, "channel_id", None):
            return None
        return {"chat_id": chat_id, "message_id": message_id,
                "user_id": (self.__user__ or {}).get("id") if isinstance(self.__user__, dict) else None,
                "request_task_id": _owui_request_run_id(self.__metadata__),
                "lang": getattr(self, "lang", UI_LANG_DEFAULT),
                # The text it showed: it keeps it, whatever the saved content reads.
                "shown": getattr(self, "visible_message_text", ""),
                # Its cards as the run had them, closed: what it showed when it was stopped.
                "output": [i for i in (renderer.finished_output() if renderer is not None else [])
                           if i.get("type") in ("function_call", "function_call_output")]}

    def stopped_line(self) -> str:
        """The stopped reply's last status line: "Stopped", or the closing empty one when its
        saved text says it (`on_parked_stop`). The request's own save can land after that
        text's, so it never brings the line back (ELI-512 polish)."""
        return "" if self.stopped_reply_ref() is not None else ui_text("stopped", self.lang)

    async def show_stopped(self, emit=None):
        """The stopped reply's last line, or, if it cannot be sent, the
        closing empty one, so the status does not stay open."""
        for line in dict.fromkeys((self.stopped_line(), "")):
            try:
                await _emit_status(emit or self.__event_emitter__, line, done=True)
                return
            except Exception as ex:
                pipe_log(f"  closing status {line!r} skipped: {ex!r}")

    async def finish_held_prompt(self):
        """The run ended with a needs-input prompt held back: ask it, or show it."""
        if self.pending_prompt_text:
            # The held tail is a full trigger, or the run ended mid-buffer.
            # `maybe_answer_user_input` re-checks; a non-match shows as text.
            answer_res = await self.ask_held_prompt()
            if answer_res.handled:
                # Answered: the outer `while adopt_new_run` consumes the follow-up
                # with the same loop, not a separate copy.
                self.text_yielded = True
                detail_block = ""
                if answer_res.answer:
                    detail_block = _ask_user_detail_block(
                        answer_res.prompt_text or self.pending_prompt_text, answer_res.answer
                    )
                    self.record_visible_chunk(detail_block)
                    yield detail_block
                    await self.maybe_emit_snapshot(force=True)
                self.conn.note_turn_rewrite(self.owui_origin_chat_id, self.owui_message_id,
                                       self.pending_prompt_text, detail_block)
                self.pending_prompt_text = ""
                if answer_res.new_run_id and answer_res.new_run_id != self.our_run_id:
                    pipe_log(f"  continuing into new run: {answer_res.new_run_id[:20]}...")
                    self.switch_to_answer_run(answer_res)
                    self.conn.unregister_consumer(self.session_key, self.our_run_id, queue=self.queue)
                    self.queue = answer_res.queue or self.conn.register_consumer(
                        self.session_key, answer_res.new_run_id)
                    self.our_run_id = answer_res.new_run_id
                else:
                    pipe_log("  continuing in the same run after modal answer")
                self.done = False
                self.adopt_new_run = True
            else:
                # Not handled: show the prompt as text, without the directive line.
                fallback = _ask_user_fallback_text(self.pending_prompt_text)
                self.conn.note_turn_rewrite(self.owui_origin_chat_id, self.owui_message_id,
                                       self.pending_prompt_text, fallback)
                if fallback:
                    self.record_visible_chunk(fallback)
                    yield fallback
                    self.text_yielded = True
                self.pending_prompt_text = ""
                left = getattr(self, "question_left", None)
                if left is not None:
                    # Open WebUI has the question as text: the handover may end the request.
                    left.set()

    async def ask_held_prompt(self) -> UserInputResult:
        """`maybe_answer_user_input` for the held prompt, which a message sent
        meanwhile can leave unanswered (`leave_question`), as 0.13.3's Send now
        closed the card before it ended the request (ELI-509)."""
        if getattr(self, "queue_saved_during_reply", False) and self.queue_listener:
            from open_webui.utils.subagents import get_queued_messages
            chat, uid, reply = self.queue_listener[1]
            if await get_queued_messages(chat, uid, reply):
                return UserInputResult(False, None)
        ask = asyncio.ensure_future(self.maybe_answer_user_input(self.pending_prompt_text))
        self.question_left = asyncio.Event()
        self.question_ask, self.question_leaving = ask, False
        try:
            return await ask
        except asyncio.CancelledError:
            # Only a leave (`leave_question`) reads as unanswered; a cancel of this reply
            # goes on. `cancelling` is Python 3.11+.
            cancelling = getattr(asyncio.current_task(), "cancelling", None)
            if not (ask.cancelled() and self.question_leaving) or (cancelling and cancelling()):
                raise
            pipe_log("  question card left for a message sent meanwhile; the question ends the reply as text")
            return UserInputResult(False, None)
        finally:
            self.question_ask = None
            if not ask.done():
                ask.cancel()

    async def leave_question(self, timeout_s: float) -> None:
        """End the question card this reply waits on, unanswered, and wait until
        the question is in the reply as text (`ask_held_prompt`); at most `timeout_s`.
        A card already answered is not ended: its answer's delivery finishes first."""
        ask, left = getattr(self, "question_ask", None), getattr(self, "question_left", None)
        if ask is None or left is None or ask.done():
            return
        if not getattr(self, "question_in_modal", False):
            # Answered: its delivery to the run is not cut; the handover waits for it.
            await asyncio.wait({ask}, timeout=timeout_s)
            return
        self.question_leaving = True
        ask.cancel()
        try:
            await asyncio.wait_for(left.wait(), timeout_s)
        except asyncio.TimeoutError:
            pipe_log(f"  the question card's reply did not show its question within {timeout_s:g}s")

    async def finish_held_media(self):
        """The run ended with a MEDIA: directive held back: resolve it now."""
        if self.pending_media_text:
            # Nothing more is coming, so resolve it now; failure shows it as text.
            resolved = await self.settle_held_media(self.pending_media_text)
            self.record_visible_chunk(resolved)
            yield resolved
            self.text_yielded = True
            self.pending_media_text = ""

    async def run_end_messages(self, fresh: bool = False) -> dict:
        """The run's stored assistant messages, for its images and its usage
        line: as the Gateway pushed them (ELI-381), or, when a push may be
        missing, the session's `chat.history`, read once (`fresh`: again)."""
        if getattr(self, "transcript_start", None) == self.conn.transcript_mark(self.session_key):
            return self.conn.run_transcript(self.session_key, self.our_run_id)
        if self.end_history is None or fresh:
            if self.end_history is None:
                pipe_log("  run messages: a push may be missing (socket gap, rewrite or a run "
                         "taken over); reading chat.history")
            # As long as the usage line's other reads (`_build_usage_status_lines`).
            self.end_history = await self.conn.session_history(
                self.session_key, limit=RUN_TEXT_HISTORY_LIMIT, timeout=5)
        return self.end_history

    async def finish_final_images(self):
        """Show the Gateway `image` blocks of the run's stored messages: its
        image tool's (ELI-322) and each path the reply named (ELI-328). Bare-name
        MEDIA: images already showed."""
        if ((self.media_shown and not self.gateway_media) or self.handed_over or not self.our_run_id
                or self.steered_into):
            return
        loop = asyncio.get_running_loop()
        start = loop.time()
        expected = self.images_made + len(self.gateway_media)
        names = {os.path.basename(p) for p in self.gateway_media}

        def stored(hist):
            # A file the Gateway could not store is an `attachment_error` block.
            return (_history_image_blocks_for_run(hist, self.our_run_id),
                    [e for e in _history_media_errors_for_run(hist, self.our_run_id)
                     if os.path.basename(e) in names])
        async def read(fresh):
            return stored(await self.run_end_messages(fresh=fresh))
        try:
            (blocks, errors), complete = await self.conn.read_until_stored(
                self.session_key, read, lambda got: len(got[0]) + len(got[1]) >= expected,
                _RUN_IMAGES_MAX_WAIT_S, empty=([], []))
        except Exception as ex:
            pipe_log(f"  run images: chat.history failed: {ex!r}")
            return
        if not complete:
            pipe_log(f"  run images: WARNING: {len(blocks) + len(errors)} of {expected} stored "
                     f"after {_RUN_IMAGES_MAX_WAIT_S:.0f} s; the reply ends without the rest")
        if expected:
            pipe_log(f"  run made {self.images_made} image(s) and named {len(self.gateway_media)} "
                     f"file(s); {len(blocks)} stored after {(loop.time() - start) * 1000:.0f} ms")
        missing = _unstored_gateway_media(sorted(self.gateway_media),
                                          len(blocks) - self.images_made, errors)
        if not blocks and not missing:
            return
        shown = await _gateway_images_text(
            blocks, valves=self.pipe.valves, chat_id=self.owui_origin_chat_id,
            request_user_id=self._request_user_id(),
            __event_emitter__=self.__event_emitter__, missing=missing)
        if shown:
            pipe_log(f"  showed {len(blocks)} gateway image block(s), {len(missing)} missing")
            self.record_visible_chunk(shown)
            yield shown
            self.text_yielded = True

    async def close_open_cards(self):
        """Answer every tool card the run left open."""
        # Close every tool card left without a result: OWUI's own sweep does not
        # reliably reach it. A handed-over run's cards must close here too:
        # OWUI's post-stream sweep would run each open `function_call`, get
        # `Error: Tool "Bash" not found.` and send that as a new turn over the
        # writer's reply. The handed renderer keeps the call open.
        if not self.adopt_new_run:
            note = ("(interrupted -- the reply continues when the run resumes)"
                    if self.handed_over else TOOL_NO_RESULT_NOTE)
            for event in self.renderer.close_open_calls(note):
                pipe_log(f"  closing orphaned tool call {event['item']['call_id']}")
                yield event

    @property
    def keeps_its_run(self) -> bool:
        """The message holds more than this run (a Send now takeover, or a
        continued message): the turn writer rebuilds from the run alone, so no
        handover (ELI-153)."""
        return bool(self.adopted_run_id or self._initial_visible_text)

    async def finish(self):
        """After the run: held messages, a queued message taken back, a lost
        tail, the terminal snapshot, the title, and a textless reply's retry."""
        pipe_log(f"DONE -- {self.event_count} events processed, "
                 f"text yielded: {self.text_yielded}")
        _thread_schedule(getattr(self, "conn", None))
        if self.steered_into and not self.text_yielded and not self.aborted:
            # A later message was steered in first: the answer is in its reply.
            note = ui_text("sent_with_next", self.lang)
            self.turn.note_only = not self.visible_message_text.strip()
            self.record_visible_chunk(note)
            yield note
            self.text_yielded = True
        if self.adopted_run_id and not self.aborted:
            # The adopted run is over: send the owed messages via the recursive
            # call, seeded with what streamed so far so its snapshot is complete.
            send_texts = list(self.turn.unsent)
            send_attachments = list(self.turn.attachments)
            pipe_log(
                f"  adopted run {self.adopted_run_id[:20]}... finished; sending "
                f"{len(send_texts)} queued message(s)"
            )
            separator = "\n\n---\n\n" if self.visible_message_text.strip() else ""
            if separator:
                self.record_visible_chunk(separator)
                yield separator
            # The recursive reply owns them now.
            waiting, self.turn.waiting = self.turn.waiting, []
            self.turn.unsent = []
            self.turn.attachments = []
            async with contextlib.aclosing(self.pipe._pipe_impl(
                self.body, self.__event_emitter__,
                __event_call__=self.__event_call__, __user__=self.__user__,
                __metadata__=self.__metadata__, __request__=self.__request__,
                __task__=self.__task__, __task_body__=self.__task_body__,
                _initial_visible_text=self.visible_message_text,
                _send_texts=send_texts, _waiting=waiting,
                _send_attachments=send_attachments, _send_internal=self.internal_type,
                _turn=_TurnState(waiting=list(waiting or []), parent=self.turn),
            )) as continuation:
                async for item in continuation:
                    yield item
            return
        if self.handed_over:
            # The turn writer owns the message now (DESIGN 2.6, ELI-147).
            return
        if self.enqueued_not_started and not self.text_yielded and not self.aborted:
            # Steered into a run no reply here shows (a wake, another tab's).
            note = ui_text("steered_into_running", self.lang)
            self.turn.note_only = not self.visible_message_text.strip()
            self.record_visible_chunk(note)
            yield note
            self.text_yielded = True

        if not self.text_yielded:
            pipe_log(
                f"  [diag] PHANTOM (no text): our_run_id={str(self.our_run_id)[:40]} "
                f"first_event_arrived={self.first_event_arrived} aborted={self.aborted}"
            )

        # Terminal snapshot (ELI-57, `save_end_snapshot`): shows when the reply
        # never reaches Open WebUI's own end save, and to a read spanning it
        # (ELI-267). Only at the end: a mid-stream `replace` freezes the stream.
        if not self.aborted and self.text_yielded:
            await self.save_end_snapshot()

        if getattr(self, "steered_span_run", None) and not self.aborted:
            # Only the transcript shows where this message went in on claude-cli.
            spawn_background(self._settle_and_refresh([
                *self.steered_replies_before(),
                {"chat_id": self.owui_origin_chat_id, "message_id": self.owui_message_id,
                 "request_task_id": _owui_request_run_id(self.__metadata__),
                 "span_run": self.steered_span_run}]))

        if not self.aborted and self.text_yielded:
            spawn_background(
                self.pipe._auto_title(
                    self.body, self.conn, self.visible_message_text, self.owui_origin_chat_id,
                    session_key=self.session_key, user_id=self.owui_origin_user_id,
                    message_id=self.owui_message_id,
                )
            )

        if not self.aborted and not self.text_yielded and self.error_shown:
            # The error is the reply: nothing to recover.
            await self.maybe_emit_snapshot(force=True)
        elif not self.aborted and not self.text_yielded and self.renderer.silenced and any(
                i.get("type") == "function_call" for i in self.renderer.output):
            # Silence after tool calls is on purpose: the cards are the reply (ELI-227).
            pipe_log("  the run answered with silence after its tool cards")
        elif not self.aborted and not self.text_yielded and self.model_silent:
            # The model's silence is its answer: no error and no fallback line (ELI-336). Unless this run's own
            # text is in the transcript (a socket gap lost its deltas): by run id only, never by user text,
            # which could be an earlier answer to the same words. A steered reply's run id is the host run's,
            # whose closer is the whole host run: it reads its own span (recover_from_transcript's steered path).
            recovered = await (self.recover_from_transcript() if getattr(self, "steered_span_run", None)
                               else self.run_text_by_id())
            if recovered:
                pipe_log("  the run ended silent, but its text is in the transcript: shown")
                self.record_visible_chunk(recovered)
                yield recovered
                await self.save_end_snapshot()
            else:
                pipe_log("  the run ended silent: nothing shown")
        elif not self.aborted and not self.text_yielded and self.renderer.yielded is not None:
            # From 2026.11.5 an accepted yield ends the run; the children's
            # answer is a new run, in its own reply (ELI-512).
            pipe_log("  the run yielded to its sub-agents: their answer comes as a new run")
            waiting = "\n\n" + (self.renderer.yielded or ui_text("yield_wait", self.lang))
            self.record_visible_chunk(waiting)
            yield waiting
            await self.save_end_snapshot()
        elif not self.aborted and not self.text_yielded:
            recovered = await self.recover_from_transcript()
            retry_body = _thinking_rejection_retry_body(
                self.body, recovered, self.resolved_thinking)
            if retry_body is not None:
                # Record the ladder the Gateway just named before retrying:
                # describe cannot supply it.
                rejection = parse_thinking_rejection(recovered)
                learned = None
                if rejection:
                    learned = rejection["levels"]
                    _record_thinking_ladder(
                        learned,
                        model_key=rejection["model"] or self.session_model_key,
                        authoritative=True,
                        state_dir=getattr(self.pipe.valves, "STATE_DIR", ""),
                    )
                pipe_log(
                    f"thinking: Gateway rejected level {self.resolved_thinking!r} "
                    f"({recovered!r}); retrying once without an explicit level"
                )
                if learned:
                    supported = ", ".join(repr(lv) for lv in learned)
                    retry_note = (
                        f"_This model only supports thinking level "
                        f"{supported}, so {self.resolved_thinking!r} was dropped "
                        f"for this message. Remembered for next time._\n\n"
                    )
                else:
                    retry_note = (
                        f"_This model does not support thinking level "
                        f"{self.resolved_thinking!r}; sending without it instead._"
                        f"\n\n"
                    )
                self.record_visible_chunk(retry_note)
                yield retry_note
                async with contextlib.aclosing(self.pipe._pipe_impl(
                    retry_body, self.__event_emitter__,
                    __event_call__=self.__event_call__, __user__=self.__user__,
                    __metadata__=self.__metadata__, __request__=self.__request__,
                    __task__=self.__task__, __task_body__=self.__task_body__,
                    _initial_visible_text=self.visible_message_text,
                    _send_texts=self.sent_texts,
                    _send_attachments=self.sent_attachments, _send_internal=self.internal_type,
                    _turn=_TurnState(parent=self.turn),
                )) as retry:
                    async for item in retry:
                        yield item
                return
            if recovered:
                pipe_log("  recovered assistant text at final fallback")
                self.record_visible_chunk(recovered)
                yield recovered
                await self.save_end_snapshot()
            else:
                # No text and nothing recovered: show the run's real terminal state.
                # Its own aborted end first: 2026.11.5's row reads `status: null`
                # for a moment before `killed` (ELI-512).
                reason = self.run_end_note()
                try:
                    if reason is None:
                        desc = await self.conn.send_request(
                            "sessions.describe", dict(key=self.session_key), timeout=8)
                        row = desc.get("session") or {}
                        # Another run's end is not this reply's (ELI-512).
                        if row.get("lastRunId") == self.our_run_id:
                            reason = _textless_end_note(row.get("status"), self.lang)
                except Exception as ex:
                    pipe_log(f"  terminal-reason describe failed: {ex}")
                no_response_text = "\n\n" + (
                    reason or ui_text("no_reply_text", self.lang)
                )
                self.record_visible_chunk(no_response_text)
                yield no_response_text
                await self.save_end_snapshot()

    async def _session_run_active(self, *, steer_only=False) -> bool:
        self.gateway_active_run_ids = []   # set again by the describe below, when the row names them
        # describe.status flips to 'done' during a subagent-yield gap (ELI-56),
        # so a non-active status is confirmed with sessions.list's hasActiveRun.
        try:
            desc = await self.conn.send_request(
                "sessions.describe", dict(key=self.session_key), timeout=8
            )
            row = desc.get("session") or {}
            status = row.get("status")
            self.session_runtime = (row.get("agentRuntime") or {}).get("id") or self.session_runtime
            # Harvest the ladder from this describe at no extra cost. It is a
            # weak source: with no model catalog it overreports (all 8 levels
            # for claude-cli/claude-opus-5, real ladder ["off"]). Good for the
            # dropdown, not for clamping once the Gateway has ruled.
            self.session_model_key = _session_model_key(row)
            ladder = _session_thinking_ladder(desc)
            if ladder is not None:
                self.session_thinking_ladder = ladder
                if (self.session_model_key, ladder) != self._ladder_recorded:
                    # Marked only once cached, so a failed write is retried.
                    if _record_thinking_ladder(
                            ladder, model_key=self.session_model_key,
                            state_dir=getattr(self.pipe.valves, "STATE_DIR", "")):
                        self._ladder_recorded = (self.session_model_key, ladder)
            # There is no `activeRunId`.
            self.gateway_active_run_ids = [i for i in row.get("activeRunIds") or [] if isinstance(i, str)]
            if row.get("hasActiveRun") or row.get("activeRunIds") or status in _ACTIVE_RUN_STATES:
                return True
        except Exception as ex:
            # Fall back to the list probe, then to the per-worker registry.
            pipe_log(f"  active-check describe failed: {ex}")
            status = None
        if steer_only:
            # Never reconnect or trust a local consumer to authorize a steer.
            return False
        list_active = await _session_list_active(self.conn, self.session_key, missing=None)
        if list_active is not None:
            active = _session_active_from_signals(status, list_active)
            if active and status not in _ACTIVE_RUN_STATES:
                pipe_log(
                    f"  active-check: describe.status={status!r} but "
                    "list.hasActiveRun=True (subagent-yield gap; queueing)"
                )
            return active
        if self.conn.reconnecting:
            # Neither probe reached the Gateway, and the registry would say idle
            # for a run the turn writer holds, sending into a dead socket
            # (ELI-199). Wait for the reconnect, then read again.
            pipe_log("  active-check: the Gateway socket is reconnecting; "
                     "waiting for it before deciding")
            await self.conn.ensure_connected()
            return await self._session_run_active()
        return self.conn.active_run_id_for_session(self.session_key) is not None

    def await_owner(self) -> None:
        self.awaiting_owner, self.owner_notice_before = True, self.conn._stop_notice_seen
        self.owner_run = self.conn._awaiting_owner[self.session_key] = self.our_run_id
        pipe_log(f"  run {self.our_run_id[:24]}... interrupted, no message to hand over: "
                 "its row decides here")
        spawn_background(self.conn.push_row(self.session_key))

    async def owner_step(self, row: dict):
        """One row while waiting for the run's owner (DESIGN 2.7): ("switch",
        run, queue), ("end", note), or None to wait."""
        decision = next_continuation(row, self.owner_notice_before, self.owner_resumes)
        if decision == "gateway":
            # Recovered as a run whose turn names this one (rule E); until it is
            # committed, the next row looks again.
            try:
                messages = (await self.conn.session_history(self.session_key, limit=50,
                                                       max_chars=200)).get("messages") or []
            except Exception as ex:
                pipe_log(f"  chat.history for the recovery failed: {ex!r}")
                return None
            rec = next((r for r, _t in _history_user_turns(messages)
                        if recovery_source_run(messages, r) == self.our_run_id), None)
            if rec is None:
                return None
            pipe_log(f"  following the Gateway's recovery run {rec[:24]}...")
            return ("switch", rec, self.conn.register_consumer(self.session_key, rec))
        if decision == "wait":
            return None
        if decision == "resume":
            key = f"{_message_prefix(self.chat_id)}resume-{time.time()}"
            resume_queue = self.conn.register_consumer(self.session_key, key)
            try:
                resp = await _run_request(self.conn, RUN_SEND, self._chat_send_params(
                    message=_with_system_note(
                        self.system_note, _resume_directive(self.visible_message_text, self.text)),
                    idempotency_key=key, thinking=self.resolved_thinking), timeout=30)
            except Exception as ex:
                # The Gateway is closing: its next hello reads the row again.
                self.conn.unregister_consumer(self.session_key, key, queue=resume_queue)
                pipe_log(f"  resume refused ({ex}); trying again on the next row")
                return None
            self.owner_resumes += 1
            new_run = resp.get("runId") or key
            if new_run != key:
                self.conn.unregister_consumer(self.session_key, key, queue=resume_queue)
                resume_queue = self.conn.register_consumer(self.session_key, new_run)
            pipe_log(f"  resumed as {new_run[:32]}... ({self.owner_resumes}/{MAX_TURN_RESUMES})")
            return ("switch", new_run, resume_queue)
        if turn_owner(row, self.owner_notice_before) == "pipe":
            return ("end", ui_text("turn_cut_off", self.lang, tries=MAX_TURN_RESUMES))
        if (row or {}).get("status") in ("failed", "timeout") and row.get("lastRunError"):
            return ("end", _plain_error(ERROR_RUN, row["lastRunError"], self.text))
        return ("end", None)

    async def own_run_usage(self) -> dict | None:
        """The run's last-call usage: from its `chat` final, else its transcript
        messages (the final may come after the reply ended)."""
        if self.run_usage or not self.our_run_id:
            return self.run_usage
        try:
            hist = await self.run_end_messages()
        except Exception as ex:
            pipe_log(f"  usage line: chat.history failed: {ex!r}")
            return None
        usage = _history_usage_for_run(hist, self.our_run_id)
        if not usage:
            pipe_log("  usage line: the run's messages report no usage; using the session row")
        return usage

    @property
    def run_aborted(self) -> bool:
        """This reply's current run ended aborted: not a run it handed over from."""
        return self.aborted_run_id is not None and self.aborted_run_id == self.our_run_id

    def run_end_note(self) -> str | None:
        """What the run's own aborted end says: a Gateway deadline is a timeout, not a Stop."""
        if not self.run_aborted:
            return None
        stopped_by_deadline = self.abort_stop_reason == TIMEOUT_STATUS
        return _textless_end_note(TIMEOUT_STATUS if stopped_by_deadline else STOPPED_STATUSES[-1], self.lang)

    async def run_text_by_id(self) -> str | None:
        """This run's closing text in the transcript, by its run id; None when it has none or ended silent."""
        try:
            hist = await self.conn.session_history(self.session_key, limit=RUN_TEXT_HISTORY_LIMIT)
            found, whole = _history_text_for_run(hist, self.our_run_id)
            return whole if found else None
        except Exception as ex:
            pipe_log(f"  recovery by run id: chat.history failed: {ex!r}")
            return None

    async def recover_from_transcript(self) -> str | None:
        """The run's text read back by run id, else by user text (only for a run
        seen here: otherwise the last reply may be another run's). A steered
        reply's text is its own message's answer, never the run it went into."""
        span_run = getattr(self, "steered_span_run", None)
        if span_run:
            hist = await _await_steered_answer(self.conn, self.session_key, span_run,
                                               f"steered reply {str(self.owui_message_id)[:8]}...",
                                               host=self.our_run_id)
            span = (_history_steered_span(hist, span_run) or _history_steered_tail(hist, span_run)) if hist else None
            text = _history_renderer(span).text.strip() if span else ""
            if not text:
                pipe_log("  recovery: the steered message's answer is not in the transcript")
            return text or None
        whole = await self.run_text_by_id()
        if whole:
            return whole
        if not self.first_event_arrived:
            pipe_log("  recovery: nothing of this run seen, no text by its id")
            return None
        if self.run_aborted:
            # By user text the answer may be a later run's, to the same words (ELI-512).
            pipe_log("  recovery: the run was stopped, no text by its id")
            return None
        return await _recover_turn_text(self.conn, self.session_key, self.text)

    async def settled_tail(self, row: dict, closer_only: bool = False) -> str | None:
        """What this reply still owes once its run settled with no final here:
        the text after what arrived, or why nothing showed. `closer_only`:
        only this run's own closer counts; None without one."""
        try:
            hist = await self.conn.session_history(self.session_key, limit=RUN_TEXT_HISTORY_LIMIT)
        except Exception as ex:
            pipe_log(f"  settled run: chat.history failed: {ex!r}")
            hist = None
        found, whole = _history_text_for_run(hist, self.our_run_id) if hist else (False, None)
        if getattr(self, "steered_span_run", None) and not self.text_yielded and (found or not closer_only):
            # Nothing of it shown: its own message's answer, never the run it went into.
            return await self.recover_from_transcript() or ""
        if found and whole:
            if whole.startswith(self.renderer.received):
                return whole[len(self.renderer.received):]
            return "" if self.text_yielded else whole
        if closer_only:
            return "" if found else None
        if self.text_yielded:
            return ""
        status = row.get("status")
        if status in STOPPED_STATUSES:
            return _stopped_note(self.lang)
        if (status == TIMEOUT_STATUS and not row.get("lastRunError")
                and row.get("lastRunId") == self.our_run_id):
            return _textless_end_note(status, self.lang)
        if status in ("failed", "timeout"):
            err = row.get("lastRunError")
            return _plain_error(ERROR_RUN if err else ERROR_UNFINISHED, err, self.text)
        return await self.recover_from_transcript() or ""

    def record_visible_chunk(self, chunk: str):
        if chunk:
            self.visible_message_text += chunk

    async def maybe_emit_snapshot(self, *, force: bool = False):
        if not self.visible_message_text or self.visible_message_text == self.last_snapshot_text:
            return
        now = time.time()
        if (
            not force
            and self.last_snapshot_text
            and now - self.last_snapshot_time < self.snapshot_interval_s
            and len(self.visible_message_text) - len(self.last_snapshot_text) < self.snapshot_min_delta_chars
        ):
            return
        await _emit_message_snapshot(self.__event_emitter__, self.visible_message_text)
        self.last_snapshot_text = self.visible_message_text
        self.last_snapshot_time = now

    def end_snapshot_follows(self) -> bool:
        """`finish` saves this reply's end snapshot, which can carry its final
        status lines: the run ended here with text, and the snapshot can be
        an upsert (a live output copy is reachable through the request)."""
        return bool(not self.aborted and self.text_yielded and not self.adopted_run_id
                    and not self.handed_over and self.__request__ is not None
                    and self.__metadata__ and self.owui_message_id)

    async def unsaved_emitter(self):
        """This reply's emitter without its DB writes, as Open WebUI makes its
        own (`get_event_emitter(metadata, update_db=False)`)."""
        from open_webui.socket.main import get_event_emitter
        return await get_event_emitter(self.__metadata__, update_db=False)

    def final_statuses_committed(self, statuses):
        """`statuses` are in the message's saved statusHistory: no longer pending."""
        self.final_statuses = [x for x in self.final_statuses if not any(x is c for c in statuses)]

    async def save_final_statuses(self):
        """The final status lines no end snapshot carried, a save each as Open
        WebUI's emitter would have made. A line stays pending until its save
        commits: a failed save keeps it and the lines after it for the next try
        (the run's cleanup)."""
        if not getattr(self, "final_statuses", None):
            return
        from open_webui.models.chats import Chats
        while self.final_statuses:
            status = self.final_statuses[0]
            try:
                saved = await _uncancellable(_committed_then(
                    Chats.add_message_status_to_chat_by_id_and_message_id(
                        self.owui_origin_chat_id, self.owui_message_id, status),
                    lambda status=status: self.final_statuses_committed([status])))
            except Exception as ex:
                pipe_log(f"  saving the final status lines failed: {ex!r}")
                return
            if not saved:
                # Open WebUI returns None when its save failed.
                pipe_log("  saving the final status lines failed")
                return

    async def save_end_snapshot(self):
        """Save the reply as it stands before Open WebUI's end save, cards
        included via the live output copy (ELI-267), else text alone. The
        upsert also saves the final status lines."""
        output = await _live_output(self.__request__, self.owui_origin_chat_id, self.owui_message_id)
        if output is None:
            await self.maybe_emit_snapshot(force=True)
            await self.save_final_statuses()
            return
        fields = {"content": self.visible_message_text, "output": output}
        if self.final_statuses:
            statuses = list(self.final_statuses)
            try:
                # Committed lines leave the pending list inside the write, so a cancel
                # after the commit cannot have the run's cleanup save them again.
                saved = await _owui_upsert_message_with_statuses(
                    self.owui_origin_chat_id, self.owui_message_id, fields, statuses,
                    on_commit=lambda: self.final_statuses_committed(statuses))
            except Exception as ex:
                saved = False
                pipe_log(f"  end snapshot with the final status lines failed: {ex!r}")
            if not saved:
                await _owui_upsert_message(self.owui_origin_chat_id, self.owui_message_id, fields)
                await self.save_final_statuses()
        else:
            await _owui_upsert_message(self.owui_origin_chat_id, self.owui_message_id, fields)
        self.last_snapshot_text = self.visible_message_text
        self.last_snapshot_time = time.time()

    async def maybe_answer_user_input(self, prompt_text: str) -> UserInputResult:
        """Ask via an OWUI modal and deliver the answer (see UserInputResult).
        An answer steered into the same run still returns handled=True.
        """
        if not _is_user_input_prompt(prompt_text):
            return UserInputResult(False, None)
        reconnect_user_id = (
            self.owui_origin_user_id
            if self.owui_origin_user_id and self.owui_origin_user_id != "unknown"
            else None
        )
        self.question_in_modal = True
        try:
            answer = await _ask_user_input_modal(
                self.__event_call__,
                prompt_text,
                owui_user_id=reconnect_user_id,
                owui_chat_id=self.owui_origin_chat_id,
                owui_message_id=(self.__metadata__ or {}).get("message_id"),
                owui_session_id=(self.__metadata__ or {}).get("session_id"),
            )
        except Exception as ex:
            pipe_log(f"  user input modal failed; falling back to chat prompt: {ex}")
            answer = None
        finally:
            # From here the answer is delivered: `leave_question` lets that finish.
            self.question_in_modal = False
        if answer is None:
            pipe_log("  user input modal cancelled or empty answer")
            # The agent is told once per reply that the secret never came.
            if not _is_secret_prompt(prompt_text) or self.secret_not_received_sent:
                return UserInputResult(False, None)
            self.secret_not_received_sent = True
            answer = SECRET_NOT_RECEIVED_FOR_AGENT
        else:
            pipe_log("  user input answered via OWUI modal")
        await _emit_status(self.__event_emitter__, ui_text("sending_answer", self.lang), done=False)
        # The answer continues this reply: its run id names it (ELI-100 2.2).
        idempotency_key = (pipe_run_id(self.chat_id, self.owui_message_id, "input") if self.owui_message_id
                           else f"user-input-{self.chat_id}-{time.time()}")
        # Listen before sending: with no consumer, early events would open a
        # second writer on this reply's message.
        answer_queue = self.conn.register_consumer(self.session_key, idempotency_key)
        self.conn.continue_run_target(self.session_key, self.our_run_id, idempotency_key, shown=False)

        def unlisten():
            self.conn.unregister_consumer(self.session_key, idempotency_key, queue=answer_queue)
            self.conn.continue_run_target(self.session_key, idempotency_key, self.our_run_id, shown=False)
        try:
            send_resp = await _run_request(
                self.conn, RUN_SEND,
                _owui_chat_send_params(
                    session_key=self.session_key,
                    message=answer,
                    idempotency_key=idempotency_key,
                    owui_chat_id=self.owui_origin_chat_id,
                    owui_user_id=self.owui_origin_user_id,
                ),
                timeout=30,
            )
        except Exception as ex:
            # Not handled, so the caller shows the prompt text.
            pipe_log(f"  sending answer back failed: {ex}")
            unlisten()
            return UserInputResult(False, None)
        new_run_id = send_resp.get("runId") or None
        if new_run_id != idempotency_key:
            unlisten()  # steered into the live run, or renamed: as before
            answer_queue = None
        else:
            self.admitted_at, self.signals_lost = time.monotonic(), False
        await _emit_status(self.__event_emitter__, ui_text("answer_sent", self.lang), done=False)
        if new_run_id:
            pipe_log(f"  answer sent, new runId: {new_run_id[:20]}...")
        else:
            pipe_log("  answer sent, steering into active run (no new runId)")
        return UserInputResult(True, new_run_id, prompt_text=prompt_text, answer=answer,
                               queue=answer_queue)

    def switch_to_answer_run(self, answer_res: UserInputResult) -> None:
        """Continue the reply in the answer run."""
        if answer_res.queue is not None:
            self.conn.mark_delivered_live(self.session_key, self.our_run_id)
        else:
            self.conn.continue_run_target(self.session_key, self.our_run_id, answer_res.new_run_id)

    async def show_maps(self, final: bool = False):
        """Embed the reply's maps once each. The chat replaces its embeds list with an
        event's, so the event carries the whole list; with Open WebUI's own emitter it also
        saves it, so a reload shows the map. A map that could not be fetched is tried again
        by the next call (the reply's end makes the last one)."""
        if not self.__event_emitter__:
            return
        await _map_embeds(self.conn, self.session_key, self.renderer.output, self.map_pages, self.map_failed, final=final)
        ids = [i for i in _map_ids(self.renderer.output) if self.map_pages.get(i)]
        if all(i in self.maps_shown for i in ids):
            return
        if await self.emit_embeds():
            self.maps_shown.update(ids)

    async def emit_embeds(self) -> bool:
        """The reply's whole `embeds` (the live view, then its maps) to the chat."""
        pages = [self.map_pages[i] for i in _map_ids(self.renderer.output) if self.map_pages.get(i)]
        # A continuation of a reply (a Send now takeover starts another turn for the same message)
        # carries the maps of the turn before it: the chat replaces the whole list.
        outer = getattr(self.turn, "parent", None)
        while outer is not None and not outer.embeds:
            outer = outer.parent
        embeds = _merge_embeds(getattr(outer, "embeds", None),
                               ([self.live_view_embed] if self.live_view_embed else []) + pages)
        try:
            await self.__event_emitter__({"type": "embeds", "data": {"embeds": embeds, "replace": True}})
        except Exception as ex:
            pipe_log(f"  embeds failed: {ex!r}")
            return False
        self.turn.embeds = embeds
        return True

    async def maybe_show_live_view(self, tool_name, args):
        """Embed LIVE_VIEW_URL once, at the first browser tool call."""
        if getattr(self, "live_view_shown", False) or not self.__event_emitter__:
            return
        meta = self.__metadata__ or {}
        url = _live_view_url(
            self.pipe.valves, chat_id=self.owui_origin_chat_id, message_id=meta.get("message_id"),
            user_id=(self.__user__ or {}).get("id"), email=(self.__user__ or {}).get("email"),
            tool_name=tool_name, args_str=json.dumps(args or {}))
        if not url:
            return
        self.live_view_shown = True
        self.live_view_embed = url
        if await self.emit_embeds():
            pipe_log(f"  live view embed added: {url}")

    async def show_text(self, text: str):
        """New run text through the reply's text hooks: held while it may open
        a needs-input prompt or a `MEDIA:` filename is arriving."""
        # In an open fence a marker is a quote (ELI-107). A fence never spans items.
        shown = self.assistant_stream_text[self.fence_item_start:] + self.pending_media_text
        text, self.pending_prompt_text = _advance_input_prompt_buffer(
            self.pending_prompt_text, text, _fence_open_after(shown),
            at_line_start=not shown or shown.endswith("\n"))
        if not text:
            return
        # A split directive is held until complete; one in code is text (ELI-111).
        text, self.pending_media_text = _advance_media_buffer(
            self.pending_media_text, text, self.assistant_stream_text[self.fence_item_start:])
        if not text:
            return
        self.text_yielded = True
        shown_as = text
        if "MEDIA:" in text:
            shown_as = await self.settle_held_media(text)
        self.assistant_stream_text += text
        self.record_visible_chunk(shown_as)
        yield shown_as
        # No `replace` per delta: a mid-stream one freezes the visible stream.
        if shown_as is not text:
            await self.maybe_emit_snapshot()

    def _request_user_id(self):
        """The id of the user Open WebUI authenticated for this request (`__user__`), for a channel
        reply's upload owner (ELI-540). Never read from the message or its metadata text."""
        return self.__user__.get("id") if isinstance(self.__user__, dict) else None

    async def settle_held_media(self, held: str) -> str:
        """Resolve held `MEDIA:` text once its message item ends; one in code
        stays text (ELI-111). A path directive is dropped: its image is the
        run's stored block (ELI-328)."""
        ctx = self.assistant_stream_text[self.fence_item_start:]
        text, paths = _take_gateway_media(held, ctx)
        self.gateway_media.update(paths)
        resolved, handled = await _resolve_media_text(
            text,
            valves=self.pipe.valves,
            chat_id=self.owui_origin_chat_id,
            request_user_id=self._request_user_id(),
            __event_emitter__=self.__event_emitter__,
            ctx=ctx,
        )
        if handled:
            pipe_log("  resolved MEDIA: directive")
            self.media_shown = True
        if resolved != held:
            # A writer that takes this reply over shows the same.
            self.conn.note_turn_rewrite(self.owui_origin_chat_id, self.owui_message_id, held, resolved)
        return resolved
