# Native child chats: display flat, authorize along the original spawn chain.
# This private store belongs to the Pipe, not to the Open WebUI database.
import sqlite3
import weakref


_THREAD_SESSION = "session"
_THREAD_CREATED = "created"
_THREAD_INTENT = "stop_intent"
_STOP_READ, _STOP_CLEAR, _STOP_START, _STOP_CLAIM = "read", "clear", "start", "claim"
_THREAD_OUTCOME = "outcome"
_THREAD_ANCHOR_LANG = "lang"

_THREAD_LABEL_MAX = 80
_THREAD_ALL = "*"
_THREAD_PENDING = "pending"
_THREAD_TYPE = "subagent"
_THREAD_VERSION = "0.14.3"


@dataclass(frozen=True)
class _ThreadLink:
    owner: str
    root: str
    chat: str
    root_key: str
    parent: str
    key: str
    run: str


async def _thread_db(operation, *args, **kwargs):
    # Cancelling to_thread does not stop its SQLite transaction. Let it
    # release the connection before shutdown or a successor takes over.
    return await _uncancellable(asyncio.to_thread(operation, *args, **kwargs))


_THREAD_BIRTH = "birth:"
_THREAD_SPAWN_ID = "spawn_run"
_THREAD_PEOPLE = "people"
_THREAD_WAIT_TIMEOUT = "timeout"
_THREAD_OWN_STATE = "task_state"


def _thread_birth(key, created):
    return f"{_THREAD_BIRTH}{key}:{created}"


class _ThreadStore:
    def __init__(self, directory):
        self.directory = directory
        self.path = Path(directory) / "native-threads.sqlite3"

    @contextlib.contextmanager
    def connect(self):
        # Do not silently fall back to a temporary directory for identity data.
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            self.path.chmod(0o600)
            db.execute("""CREATE TABLE IF NOT EXISTS bindings(
                owner TEXT NOT NULL, root TEXT NOT NULL, chat TEXT PRIMARY KEY,
                root_key TEXT NOT NULL, parent TEXT NOT NULL,
                key TEXT UNIQUE NOT NULL, run TEXT UNIQUE NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS by_root ON bindings(owner, root)")
            db.execute("""CREATE TABLE IF NOT EXISTS anchors(
                chat TEXT PRIMARY KEY, anchor TEXT NOT NULL, reply TEXT NOT NULL, label TEXT NOT NULL,
                lang TEXT NOT NULL DEFAULT 'en', delivered INTEGER NOT NULL DEFAULT 0, outcome TEXT, created INTEGER NOT NULL DEFAULT 1)""")
            yield db

    @staticmethod
    def _upgrade_anchors(db):
        # Existing preview anchors predate recovery. Migrate under the writer lock.
        if _THREAD_ANCHOR_LANG not in {row[1] for row in db.execute("PRAGMA table_info(anchors)")}:
            db.execute("ALTER TABLE anchors ADD COLUMN lang TEXT NOT NULL DEFAULT 'en'")
            db.execute("ALTER TABLE anchors ADD COLUMN delivered INTEGER NOT NULL DEFAULT 0")

        if _THREAD_OUTCOME not in {row[1] for row in db.execute("PRAGMA table_info(anchors)")}:
            db.execute("ALTER TABLE anchors ADD COLUMN outcome TEXT")

        if _THREAD_CREATED not in {row[1] for row in db.execute("PRAGMA table_info(anchors)")}:
            db.execute("ALTER TABLE anchors ADD COLUMN created INTEGER NOT NULL DEFAULT 1")

        if _THREAD_INTENT not in {row[1] for row in db.execute("PRAGMA table_info(anchors)")}:
            db.execute("ALTER TABLE anchors ADD COLUMN stop_intent TEXT")

        if _THREAD_SPAWN_ID not in {row[1] for row in db.execute("PRAGMA table_info(anchors)")}:
            db.execute("ALTER TABLE anchors ADD COLUMN spawn_run TEXT")

        if _THREAD_OWN_STATE not in {row[1] for row in db.execute("PRAGMA table_info(anchors)")}:
            db.execute("ALTER TABLE anchors ADD COLUMN task_state TEXT")

        if _THREAD_PEOPLE not in {row[1] for row in db.execute("PRAGMA table_info(anchors)")}:
            db.execute("ALTER TABLE anchors ADD COLUMN people TEXT")

    def people(self, link, run=None, before=None):
        with self.connect() as db:
            if run:
                db.execute("BEGIN IMMEDIATE")
            self._upgrade_anchors(db)
            row = db.execute("SELECT people FROM anchors WHERE chat=?", (link.chat,)).fetchone()
            people = json.loads(row[0]) if row and row[0] else {}
            if run:
                if not row:
                    raise PermissionError("Missing receipt")
                people[run] = before
                db.execute("UPDATE anchors SET people=? WHERE chat=?", (json.dumps(people), link.chat))
            return people

    def task_state(self, link, state=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._upgrade_anchors(db)
            if state:
                db.execute("UPDATE anchors SET task_state=? WHERE chat=? AND delivered=0 AND outcome IS NULL",
                           (state, link.chat))
            row = db.execute("SELECT task_state FROM anchors WHERE chat=?", (link.chat,)).fetchone()
            return row[0] if row else None

    def spawn_id(self, link):
        if not link.run.startswith(_THREAD_BIRTH):
            return link.run
        with self.connect() as db:
            row = db.execute("SELECT spawn_run FROM anchors WHERE chat=?", (link.chat,)).fetchone()
            return row[0] if row else None

    def bind_spawn(self, link, run):
        if not isinstance(run, str) or not run or run.startswith("announce:"):
            return
        with self.connect() as db:
            db.execute("""UPDATE anchors SET spawn_run=COALESCE(spawn_run,?) WHERE chat=?
                AND EXISTS (SELECT 1 FROM bindings WHERE chat=anchors.chat AND run=? AND owner=?)""",
                       (run, link.chat, link.run, link.owner))

    def known_keys(self):
        with self.connect() as db:
            return {row[0] for row in db.execute("SELECT key FROM bindings")}

    def activation(self, allowed, now):
        """Remember when each allowlist entry first became eligible, not process start."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS activation (principal TEXT PRIMARY KEY, since INTEGER NOT NULL)")
            previous = dict(db.execute("SELECT principal,since FROM activation"))
            for principal in previous.keys() - allowed:
                db.execute("DELETE FROM activation WHERE principal=?", (principal,))
            for principal in allowed - previous.keys():
                db.execute("INSERT INTO activation VALUES (?,?)", (principal, now))
            return {principal: previous.get(principal, now) for principal in allowed}

    def stop_intent(self, link, action=_STOP_READ, run=None):
        # A new user turn invalidates even a previously queued recovery callback.
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._upgrade_anchors(db)
            row = db.execute("""SELECT stop_intent FROM anchors WHERE chat=? AND delivered=0
                AND EXISTS (SELECT 1 FROM bindings WHERE chat=anchors.chat AND run=? AND owner=?)""",
                             (link.chat, link.run, link.owner)).fetchone()
            if not row:
                return None
            attempts = json.loads(row[0]) if row[0] else None
            if action == _STOP_READ:
                return attempts
            if action == _STOP_CLEAR:
                attempts = None
            elif action == _STOP_START:
                attempts = attempts or []
            elif attempts is None or run in attempts or len(attempts) >= _THREAD_STOP_ROUNDS:
                return None
            else:
                attempts.append(run)
            db.execute("UPDATE anchors SET stop_intent=? WHERE chat=?",
                       (None if attempts is None else json.dumps(attempts), link.chat))
            return attempts

    def created(self, link):
        with self.connect() as db:
            row = db.execute("SELECT created FROM anchors WHERE chat=?", (link.chat,)).fetchone()
            return bool(row and row[0])

    def mark_created(self, link):
        with self.connect() as db:
            db.execute("UPDATE anchors SET created=1 WHERE chat=?", (link.chat,))

    def lost_keys(self):
        with self.connect() as db:
            self._upgrade_anchors(db)
            return {row[0] for row in db.execute("""SELECT b.key FROM bindings b
                JOIN anchors a ON b.chat=a.chat WHERE a.outcome IN ('lost','missing','gone','killed','aborted','cancelled')""")}

    def resume_lost(self, link):
        with self.connect() as db:
            return db.execute("""UPDATE anchors SET delivered=0,outcome=NULL
                WHERE chat=? AND outcome IN ('lost','missing','gone','killed','aborted','cancelled')""", (link.chat,)).rowcount == 1

    def reopen_stop(self, link):
        with self.connect() as db:
            return db.execute("""UPDATE anchors SET delivered=0, outcome=NULL
                WHERE chat=? AND delivered=1 AND outcome IN ('killed','aborted','cancelled','lost','missing','gone')
                AND EXISTS(SELECT 1 FROM bindings WHERE chat=anchors.chat AND run=? AND owner=?)""",
                              (link.chat, link.run, link.owner)).rowcount == 1

    def record(self, link, status):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._upgrade_anchors(db)
            db.execute("UPDATE anchors SET outcome=COALESCE(outcome,?), stop_intent=NULL WHERE chat=? AND delivered=0",
                       (status, link.chat))

    def outcome(self, link):
        with self.connect() as db:
            row = db.execute("SELECT outcome FROM anchors WHERE chat=?", (link.chat,)).fetchone()
            return row[0] if row else None

    def outstanding(self):
        if not self.path.exists():
            return []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._upgrade_anchors(db)
            rows = db.execute("""SELECT b.*, a.anchor, a.reply, a.lang FROM bindings b
                JOIN anchors a ON a.chat=b.chat WHERE a.delivered=0 ORDER BY b.rowid DESC""")
            return [(_ThreadLink(*row[:-3]), *row[-3:]) for row in rows]

    def delivered(self, link):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._upgrade_anchors(db)
            db.execute("""UPDATE anchors SET delivered=1, stop_intent=NULL WHERE chat=? AND EXISTS
                (SELECT 1 FROM bindings WHERE chat=anchors.chat AND run=? AND owner=?)""",
                       (link.chat, link.run, link.owner))

    def reserve(self, link, *, anchor=None, reply=None, label=None, lang="en", created=True, spawn=None):
        if not all(vars(link).values()) or link.key in (link.root_key, link.parent):
            raise PermissionError("Invalid receipt")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            added = db.execute("INSERT OR IGNORE INTO bindings VALUES(?,?,?,?,?,?,?)",
                              tuple(vars(link).values())).rowcount == 1

            if added and anchor and reply and label:
                self._upgrade_anchors(db)
                db.execute("INSERT INTO anchors(chat,anchor,reply,label,lang,created,spawn_run) VALUES(?,?,?,?,?,?,?)",
                           (link.chat, anchor, reply, label, lang, created, spawn))
            return added

    def reply(self, chat):
        with self.connect() as db:
            row = db.execute("SELECT reply FROM anchors WHERE chat=?", (chat,)).fetchone()
            return row[0] if row else None

    def destination(self, link):
        chain = self.chain(link)
        with self.connect() as db:
            row = db.execute("SELECT anchor,label FROM anchors WHERE chat=?", (link.chat,)).fetchone()
        if row:
            return (chain[1].chat if len(chain) > 1 else link.root, *row)
        return None

    def find(self, chat):
        if not self.path.exists():
            return None
        with self.connect() as db:
            row = db.execute("SELECT * FROM bindings WHERE chat=?", (chat,)).fetchone()
        return _ThreadLink(*row) if row else None

    def by_key(self, key):
        with self.connect() as db:
            row = db.execute("SELECT * FROM bindings WHERE key=?", (key,)).fetchone()
        return _ThreadLink(*row) if row else None

    def child_runs(self, link):
        return [(key, self.spawn_id(self.by_key(key))) for key, _ in self.children(link)]

    def children(self, link):
        with self.connect() as db:
            return db.execute("SELECT key, run FROM bindings WHERE parent=? AND owner=? AND root=? AND root_key=?",
                              (link.key, link.owner, link.root, link.root_key)).fetchall()

    def chain(self, link):
        with self.connect() as db:
            if db.execute("SELECT * FROM bindings WHERE chat=?", (link.chat,)).fetchone() != tuple(vars(link).values()):
                raise PermissionError("Unknown receipt")
            chain = [link]
            while chain[-1].parent != link.root_key:
                row = db.execute("SELECT * FROM bindings WHERE key=? AND owner=? AND root=? AND root_key=?",
                                 (chain[-1].parent, link.owner, link.root, link.root_key)).fetchone()
                if not row or any(parent.key == row[5] for parent in chain):
                    raise PermissionError("Incomplete receipt chain")
                chain.append(_ThreadLink(*row))
            return chain

    async def verify(self, link, caller, agent, read, rpc, *, unborn=False):
        if caller != link.owner or link.root_key != _owui_session_key(agent, caller, link.root):
            raise PermissionError("Wrong owner or root")
        chain = await _thread_db(self.chain, link)
        root = await read(link.root)
        if not root or root.user_id != caller or (root.meta or {}).get("internal"):
            raise PermissionError("Missing root")
        for edge in reversed(chain):
            if unborn and edge == link:
                continue
            child = await read(edge.chat)
            meta = child.meta or {} if child else {}
            if (not child or child.user_id != caller or meta.get("internal") is not True
                    or meta.get("openclaw_thread") != _THREAD_MARK
                    or meta.get("type") != _THREAD_TYPE or meta.get("parent_chat_id") != link.root):
                raise PermissionError("Missing child")
            if rpc is not None:
                await _thread_edge(edge, rpc)
        return link.key


class _ThreadGone(PermissionError):
    pass


async def _thread_edge(edge, rpc):
    response = await rpc("sessions.describe", {"key": edge.key}, timeout=10)
    if _THREAD_SESSION in response and response[_THREAD_SESSION] is None:
        raise _ThreadGone()
    row = response.get("session") or {}
    parents = {row[k] for k in ("spawnedBy", "parentSessionKey") if row.get(k)}
    if row.get("key", edge.key) != edge.key or parents != {edge.parent}:
        raise PermissionError("Session no longer belongs to this chat")
    return row


# The stock image ships compiled JS, not the four frontend sources checked by
# scripts/check_thread_contract.py. Verify the complete compiled JS set instead.
_THREAD_BACKEND = ("models/chats.py", "models/chat_messages.py", "utils/subagents.py",
                   "runs.py", "socket/main.py", "routers/chats.py", "main.py")
_THREAD_JS_PIN = "4b48e6f98ae2b3f6fbf4d6319ed3108032fc1f52de6898929b8d3a89b8329f0a"
_THREAD_PY_PIN = "95cb7f08f7d46d841fc41c85ad89c2342a334d16390151582ac6eaf7f445d635"


def _thread_digest(files, root):
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


@functools.lru_cache(maxsize=1)
def _thread_compatible():
    try:
        from open_webui.env import FRONTEND_BUILD_DIR, OPEN_WEBUI_DIR, VERSION
        backend, frontend = Path(OPEN_WEBUI_DIR), Path(FRONTEND_BUILD_DIR)
        return (VERSION == _THREAD_VERSION
                and _thread_digest([backend / path for path in _THREAD_BACKEND], backend) == _THREAD_PY_PIN
                and _thread_digest(frontend.glob("_app/immutable/**/*.js"), frontend) == _THREAD_JS_PIN)
    except (ImportError, OSError, TypeError):
        return False


async def _thread_writer_enabled(writer):
    valves = getattr(writer.conn, "_valves", None)
    return bool(valves and await _thread_enabled(valves(), writer.user_id))


async def _thread_enabled(valves, user):
    if not user or not getattr(valves, "NATIVE_THREADS", False):
        return False
    raw = getattr(valves, "NATIVE_THREAD_USERS", None)
    if not isinstance(raw, str):
        return False
    if raw.strip() == _THREAD_ALL:
        return True
    parts = [part.strip() for part in raw.split(",")]
    if not all(re.fullmatch(r"[\w.+-]+@[\w.-]+\.[\w-]+|[a-zA-Z0-9_-]+", part) for part in parts):
        return False
    allowed = _parse_owner_users(raw)
    return (user.lower() in allowed
            or _is_owner_user(allowed, user, await _user_email(user)))


def _thread_label(label, lang):
    name = " ".join((label or "").split()) or ui_text("thread_task", lang)
    if len(name) <= _THREAD_LABEL_MAX:
        return name
    cut = name[:_THREAD_LABEL_MAX - 1]
    return (cut.rpartition(" ")[0] or cut).rstrip() + "…"


_thread_send_locks = weakref.WeakValueDictionary()


def _thread_send_lock(chat):
    return _thread_send_locks.setdefault(chat, asyncio.Lock())


@contextlib.asynccontextmanager
async def _thread_send_guard(valves, chat, run=None, conn=None):
    if not _thread_chat(chat):
        yield
        return
    async with _thread_send_lock(chat):
        store = _ThreadStore(valves.STATE_DIR)
        link = await _thread_db(store.find, chat)
        if not link:
            raise PermissionError("Missing binding")
        if run:
            row = await _thread_edge(link, conn.send_request)
            prior = _thread_decide(row, chat=chat, session=link.key, history=None, people=await _thread_db(store.people, link))
            await _thread_db(store.people, link, run, prior.outcome)
        await _thread_db(store.stop_intent, link, _STOP_CLEAR)
        yield


_THREAD_STEER_WAIT_MS = 60000


async def _thread_steered_reply(turn):
    """An empty terminal send can mean the Gateway steered it into a resumed task."""
    from open_webui.models.chats import Chats
    try:
        valves = turn.pipe.valves
        store = _ThreadStore(valves.STATE_DIR)
        link = await _thread_db(store.find, turn.chat_id)
        if not link or link.key != turn.session_key or not await _thread_enabled(valves, link.owner):
            return ""
        async def transcript():
            await store.verify(link, turn.owui_origin_user_id, valves.AGENT_ID, Chats.get_chat_metadata_by_id,
                               turn.conn.send_request)
            return await turn.conn.send_request("sessions.get", {"key": link.key, "limit": _THREAD_HISTORY}, timeout=10)
        raw = await transcript()
        messages = raw.get("messages") or []
        answer = _thread_steered_text(messages, turn.our_run_id, turn.lang)
        if answer:
            return answer
        # A steer can be acknowledged before the resumed run writes any output.
        target = next(((m.get("__openclaw") or {}).get("steerTargetRunId") for m in messages
                       if _history_user_run_id(m) == turn.our_run_id), None)
        if not isinstance(target, str) or not target:
            return ""
        while True:
            result = await turn.conn.send_request("agent.wait", {"runId": target, "timeoutMs": _THREAD_STEER_WAIT_MS},
                                     timeout=_THREAD_STEER_WAIT_MS / 1000 + 5)
            if result.get("status") != _THREAD_WAIT_TIMEOUT:
                break
            await store.verify(link, turn.owui_origin_user_id, valves.AGENT_ID, Chats.get_chat_metadata_by_id,
                               turn.conn.send_request)
        raw = await transcript()
        return _thread_steered_text(raw.get("messages") or [], turn.our_run_id, turn.lang)
    except Exception as ex:
        pipe_log(f"Thread steer evidence unavailable: {type(ex).__name__}")
        return ""


async def _thread_target(valves, chat, caller, owner, rpc):
    if not _thread_chat(chat):
        return None
    if (not caller or caller != owner or not await _thread_enabled(valves, caller)
            or not await asyncio.to_thread(_thread_compatible)):
        raise PermissionError("Thread unavailable")
    from open_webui.models.chats import Chats
    store = _ThreadStore(valves.STATE_DIR)
    link = await _thread_db(store.find, chat)
    if not link:
        raise PermissionError("Missing binding")
    target = await store.verify(link, caller, valves.AGENT_ID, Chats.get_chat_metadata_by_id, rpc)
    async with _thread_send_lock(chat):
        await _thread_db(store.stop_intent, link, _STOP_CLEAR)
    return target


@dataclass(frozen=True)
class _ThreadRoot:
    owner: str
    chat: str
    key: str
    message: str
    model: str
    agent: str
    app: object
    pipe: object
    store: _ThreadStore
    lang: str


_THREAD_LIFECYCLE = "lifecycle"
_THREAD_EVENTS = 256
_THREAD_ROOT_LIMIT = 256
_THREAD_HISTORY = 100
async def _thread_has_user_turn(chat, message):
    """Only follow marked passive rows. A sibling or a missing child is not a user turn."""
    from open_webui.models.chats import Chats
    todo = list(message.get("childrenIds") or [])
    seen = set()
    while todo:
        mid = todo.pop()
        if mid in seen:
            continue
        seen.add(mid)
        child = await Chats.get_message_by_id_and_message_id(chat, mid)
        if not child:
            continue
        if child.get("role") == _USER_ROLE:
            return True
        if (child.get("meta") or {}).get(_THREAD_FINISH):
            todo.extend(child.get("childrenIds") or [])
    return False


async def _thread_recover(pipe, conn=None, only=None):
    """Resume only this Pipe's unfinished spawn receipts, never a new chat turn."""
    valves = pipe.valves
    if not await asyncio.to_thread(_thread_compatible):
        return
    store = _ThreadStore(valves.STATE_DIR)
    await _thread_activation(valves, store)
    pending = await _thread_db(store.outstanding)
    if not valves.NATIVE_THREADS:
        pending = [entry for entry in pending if await _thread_db(store.stop_intent, entry[0]) is not None]
        if not pending:
            return
    if conn is None:
        try:
            conn = await _get_gateway_connection(lambda: pipe.valves)
        except Exception:
            _thread_retry(pipe, None)
            return
    conn._thread_pipe = pipe
    conn._thread_changed = _thread_changed
    conn._thread_event = _thread_event
    conn._recover_threads = functools.partial(_thread_recover, pipe)
    parents = conn.__dict__.setdefault("_thread_parents", {})
    queues = conn.__dict__.setdefault("_thread_queues", {})
    if not only and valves.NATIVE_THREADS:
        _thread_schedule(conn)
    if not pending:
        return
    from open_webui.main import app
    from open_webui.models.chats import Chats
    from open_webui.runs import create_run
    for link, anchor, reply, lang in pending:
        if only and link.root != only:
            continue
        token = (link.key, link.run)
        intent = await _thread_db(store.stop_intent, link)
        if token in queues:
            if intent is not None:
                if getattr(queues[token], "stop_epoch", None) != getattr(conn, "connection_epoch", None):
                    queues[token].recovering_stop = True
                _thread_signal(queues[token])
            continue
        if intent is None and not await _thread_enabled(pipe.valves, link.owner):
            continue
        try:
            if not await _thread_db(store.created, link):
                if intent is not None:
                    continue
                await store.verify(link, link.owner, valves.AGENT_ID, Chats.get_chat_metadata_by_id,
                                   conn.send_request, unborn=True)
                parent = await Chats.get_chat_metadata_by_id(link.root)
                model = next(iter((parent.chat or {}).get("models") or []), None)
                root = _ThreadRoot(link.owner, link.root, link.root_key, anchor, model,
                                   valves.AGENT_ID, app, pipe, store, lang)
                try:
                    row = await _thread_edge(link, conn.send_request)
                except _ThreadGone:
                    row = {"status": _THREAD_UNKNOWN}
                existing = await Chats.get_chat_metadata_by_id(link.chat)
                if not existing:
                    try:
                        label = (await _thread_db(store.destination, link))[2]
                        existing = await _thread_save_chat(root, link, label, label, reply, str(uuid.uuid4()))
                    except Exception as ex:
                        pipe_log(f"Thread insert deferred: {type(ex).__name__}")
                if not existing:
                    status = row.get("status")
                    if (_thread_decide(row).settle
                            and await _thread_finish(root, link, conn, status)):
                        await _thread_db(store.delivered, link)
                    else:
                        _thread_retry(pipe, conn, link.root)
                    continue
                await _thread_db(store.mark_created, link)
            await store.verify(link, link.owner, valves.AGENT_ID, Chats.get_chat_metadata_by_id, None)
            status = await _thread_db(store.outcome, link)
            message = await Chats.get_message_by_id_and_message_id(link.chat, reply)
            if not message or not message.get("model"):
                _thread_retry(pipe, conn, link.root)
                continue
            root = _ThreadRoot(link.owner, link.root, link.root_key, anchor, message["model"],
                               valves.AGENT_ID, app, pipe, store, lang)
            parents.setdefault(link.root_key, root)
            if not status:
                try:
                    await store.verify(link, link.owner, valves.AGENT_ID, Chats.get_chat_metadata_by_id, conn.send_request)
                except _ThreadGone:
                    pass  # Let the mirror confirm absence across two sweeps.
            later = await _thread_has_user_turn(link.chat, message) if status else False
            # With no saved verdict, resume the same mirror even after a
            # person turn. A later question is not evidence the task ended.
            if status:
                verdict = _thread_decide({"status": status}, later=later, recorded=True)
                if verdict.stopped and not await _thread_descendants_idle(root, link, conn):
                    _thread_retry(pipe, conn, link.root)
                    continue
                if message.get("done") is False and not verdict.provisional:
                    # The process can die between the parent commit and the last
                    # child upsert. Restore that message only, never a later turn.
                    renderer = _TurnRenderer(lang)
                    renderer.restore(_thread_saved_output(message), _thread_saved_text(message))
                    spawn = await _thread_db(store.spawn_id, link)
                    if verdict.reason != _THREAD_UNKNOWN_TEXT and spawn:
                        try:
                            await store.verify(link, link.owner, valves.AGENT_ID, Chats.get_chat_metadata_by_id,
                                               conn.send_request)
                            hist = await conn.session_history(link.key, limit=_THREAD_HISTORY)
                            entries = _thread_reply_history(hist.get("messages") or [], link.chat, spawn)
                            full = _history_renderer(entries, lang)
                            if (len(full.text) >= len(renderer.text)
                                    and not any((m.get("__openclaw") or {}).get("truncated") for m in entries)):
                                renderer = full
                        except _ThreadGone:
                            pass
                    await _owui_upsert_message(link.chat, reply,
                                               _thread_output(renderer, True, verdict.reason, lang))
                if await _thread_finish(root, link, conn, status):
                    await _thread_db(store.delivered, link)
                else:
                    _thread_retry(pipe, conn, link.root)
                continue
            if await _owui_run_ids_by_chat(app.state.redis, link.chat):
                _thread_retry(pipe, conn, link.root)
                continue
            if token in queues or (intent is None and not await _thread_enabled(pipe.valves, link.owner)):
                continue
            queue = queues[token] = asyncio.Queue(_THREAD_EVENTS)
            queue.spawn_id = await _thread_db(store.spawn_id, link)
            queue.own_state = await _thread_db(store.task_state, link)
            queue.interim = queue.own_state == _THREAD_INTERIM
            if not queue.spawn_id:
                queue.listed = {}
            if intent is not None:
                queue.stopping = queue.durable_stop = queue.recovering_stop = True
                queue.wake_attempts = set(intent)
            installed = False
            try:
                await conn.ensure_message_subscription(link.key)
                parents[link.key] = root
                renderer = _TurnRenderer(lang)
                if not message.get("error"):
                    renderer.restore(_thread_saved_output(message), _thread_saved_text(message))
                queue.mirror_chat, queue.mirror_id = link.chat, str(uuid.uuid4())
                await create_run(app.state.redis, _thread_mirror(root, link, reply, conn, queue, renderer),
                                 id=link.chat, run_id=queue.mirror_id)
                installed = True
            finally:
                if not installed:
                    queues.pop(token, None)
                    parents.pop(link.key, None)
        except PermissionError:
            # get_chat_metadata_by_id swallows DB errors. Only a successful
            # locked read proving absence can retire a deleted chat.
            try:
                for cid in (link.root, link.chat):
                    async with Chats._chat_transaction(cid) as (_, chat):
                        missing = chat is None
                    if missing:
                        await _thread_db(store.delivered, link)
                        break
            except Exception:
                _thread_retry(pipe, conn, link.root)
            # Changed permissions are checked again on model list/reconnect.
        except Exception as ex:
            _thread_retry(pipe, conn, link.root)
            pipe_log(f"Native thread recovery deferred: {type(ex).__name__}")


async def _thread_register(turn):
    """Keep no request, message contents or bearer tokens in the routing index."""
    valves = turn.pipe.valves
    if (not await _thread_enabled(valves, turn.owui_origin_user_id) or not turn.__request__ or turn.column
            or not turn.owui_origin_chat_id or not (turn.__metadata__ or {}).get("message_id")
            or (turn.__user__ or {}).get("id") != turn.owui_origin_user_id
            or not await asyncio.to_thread(_thread_compatible)):
        return
    from open_webui.models.chats import Chats
    chat = await Chats.get_chat_metadata_by_id(turn.owui_origin_chat_id)
    if not chat or chat.user_id != turn.owui_origin_user_id or (chat.meta or {}).get("internal"):
        return
    if len((getattr(chat, "chat", None) or {}).get("models") or []) > 1:
        getattr(turn.conn, "_thread_parents", {}).pop(turn.session_key, None)
        return
    root = _ThreadRoot(chat.user_id, chat.id, turn.session_key, (turn.__metadata__ or {}).get("message_id"),
                       turn.body["model"], valves.AGENT_ID, turn.__request__.app, turn.pipe,
                       _ThreadStore(valves.STATE_DIR), turn.lang)
    await _thread_activation(valves, root.store)
    turn.conn._thread_pipe = turn.pipe
    turn.conn._thread_changed = _thread_changed
    turn.conn._thread_event = _thread_event
    turn.conn._recover_threads = functools.partial(_thread_recover, turn.pipe)
    parents = turn.conn.__dict__.setdefault("_thread_parents", {})
    parents[root.key] = root
    while len(parents) > _THREAD_ROOT_LIMIT:
        parents.pop(next(iter(parents)))


async def _thread_activation(valves, store):
    raw = getattr(valves, "NATIVE_THREAD_USERS", "") or ""
    allowed = _parse_owner_users(raw) if valves.NATIVE_THREADS else frozenset()
    if _THREAD_ALL in allowed and raw.strip() != _THREAD_ALL:
        allowed = frozenset()
    if not allowed and not store.path.exists():
        return {}
    return await _thread_db(store.activation, allowed, int(time.time() * 1000))


def _thread_schedule(conn):
    pipe = getattr(conn, "_thread_pipe", None)
    if not pipe or getattr(conn, "_thread_scan", None):
        return
    if not pipe.valves.NATIVE_THREADS:
        for queue in getattr(conn, "_thread_queues", {}).values():
            if getattr(queue, "durable_stop", False):
                _thread_signal(queue)
        return

    async def scan():
        try:
            await asyncio.sleep(_THREAD_BATCH_SECONDS)
            await _thread_compare(conn)
        except Exception as ex:
            for queue in getattr(conn, "_thread_queues", {}).values():
                _thread_absence(queue, False)
                queue.interrupted_since = None
            pipe_log(f"Thread comparison deferred: {type(ex).__name__}")
        finally:
            conn._thread_scan = None

    conn._thread_scan = spawn_background(scan())


async def _thread_post_interim(conn, store, group):
    """Prepare the sweep outside compare, then enqueue together before yielding."""
    def prepare():
        items = []
        for key, queue in group:
            link = store.by_key(key)
            if link:
                items.append((queue, link, store.destination(link)))
        return items

    try:
        queued = []
        for queue, link, destination in await _thread_db(prepare):
            root = conn._thread_parents.get(link.root_key)
            if (root and destination and getattr(queue, "interrupted_since", None) is not None
                    and not getattr(queue, "stopping", False)
                    and conn._thread_queues.get((link.key, link.run)) is queue):
                queued.append((queue, link, _thread_enqueue(root, link, conn, _THREAD_INTERIM, destination)))
        for queue, link, future in queued:
            if await asyncio.shield(future):
                queue.interim = True
                queue.own_state = await _thread_db(store.task_state, link, _THREAD_INTERIM)
    except Exception as ex:
        pipe_log(f"Interruption update deferred: {type(ex).__name__}")
    finally:
        for _, queue in group:
            queue.posting_interim = False


async def _thread_compare(conn):
    valves = conn._thread_pipe.valves
    store = _ThreadStore(valves.STATE_DIR)
    since = await _thread_activation(valves, store)
    if not since:
        return
    result = await conn.send_request("sessions.list", {"limit": _SESSIONS_PAGE, "search": "subagent:"}, timeout=15)
    rows = {r["key"]: r for r in result.get("sessions", []) if isinstance(r.get("key"), str)}
    group = []
    for (key, _), queue in list(conn._thread_queues.items()):
        row = rows.get(key)
        # A complete list is the first observation. Only a second absence
        # needs to wake the mirror and verify that the child is really gone.
        if getattr(queue, "interim", False):
            if row or result.get("hasMore") or len(rows) >= _SESSIONS_PAGE:
                _thread_absence(queue, False)
            elif not _thread_absence(queue, True):
                continue
        observed = _thread_decide(row or {})
        if row and observed.need == _THREAD_NEED_RESTART and not getattr(queue, "stopping", False):
            # The shared reader alone tracks an inactive restart candidate.
            epoch = getattr(conn, "connection_epoch", None)
            if getattr(queue, "interruption_epoch", None) != epoch:
                queue.interruption_epoch = epoch
                queue.interrupted_since = None
            if getattr(queue, "interrupted_since", None) is None:
                queue.interrupted_since = _thread_clock()
            elif (not getattr(queue, "interim", False)
                  and _thread_clock() - queue.interrupted_since >= _THREAD_SWEEP_SECONDS):
                if not getattr(queue, "posting_interim", False):
                    queue.posting_interim = True
                    group.append((key, queue))
            continue
        queue.interrupted_since = None
        if row and observed.active:
            _thread_absence(queue, False)
            if not getattr(queue, "stopping", False):
                continue
        if (row and not getattr(queue, "stopping", False) and getattr(queue, "retry_at", 0) > _thread_clock()
                and getattr(queue, "retry_run", None) == row.get("lastRunId")):
            continue
        if row and getattr(queue, "listed", None) is not None:
            queue.listed = row
        # One shared idle check. Only potential ends and outstanding Stops
        # require a targeted read, never every healthy running session.
        if (getattr(queue, "stopping", False) or getattr(queue, "quiet_since", None) is not None
                or (row and _subagent_ended(row))
                or (not row and not result.get("hasMore") and len(rows) < _SESSIONS_PAGE)):
            _thread_signal(queue)
    if group:
        spawn_background(_thread_post_interim(conn, store, group))
    lost = conn._thread_lost = await _thread_db(store.lost_keys)
    for key in lost.intersection(rows):
        row = rows[key]
        if not _thread_revisit(row):
            continue
        link = await _thread_db(store.by_key, key)
        if not link or (link.key, link.run) in conn._thread_queues:
            continue
        if (row.get("spawnedBy") or row.get("parentSessionKey")) != link.parent:
            continue
        if link.run.startswith(_THREAD_BIRTH) and _thread_birth(key, row.get("createdAt")) != link.run:
            continue
        if not await _thread_enabled(valves, link.owner):
            continue
        if not _thread_revisit(row, await _thread_db(store.outcome, link), link.chat,
                               await _thread_db(store.spawn_id, link), link.key):
            continue
        if await _thread_db(store.resume_lost, link):
            await _thread_recover(conn._thread_pipe, conn, only=link.root)
    known = await _thread_db(store.known_keys)
    parents = conn._thread_parents
    seen = set()

    async def adopt(key):
        if key in seen:
            return
        seen.add(key)
        row = rows[key]
        parent = row.get("spawnedBy") or row.get("parentSessionKey")
        born = row.get("createdAt")
        if (not parent or not isinstance(born, int) or born < min(since.values())
                or not re.fullmatch(r"agent:[^:]+:subagent:[^:]+", key)):
            return
        if parent in rows:
            await adopt(parent)
        if key in known:
            return
        root = parents.get(parent)
        if not root and parent in known:
            ancestor = await _thread_db(store.by_key, parent)
            if ancestor:
                root = parents.get(ancestor.root_key)
        parsed = conn.parse_owui_session_key(root.key if root else parent)
        if not parsed or not await _thread_enabled(valves, parsed[0]):
            return
        cutoff = since.get(_THREAD_ALL, since.get(parsed[0].lower()))
        if cutoff is None:
            cutoff = since.get((await _user_email(parsed[0]) or "").lower())
        if cutoff is None or born < cutoff:
            return
        receipt = {"createdAt": born, "label": row.get("label"), "listed": row}
        if root:
            await _thread_create(conn, root, parent, key, None, receipt)
        else:
            await _thread_autonomous(conn, parent, key, None, receipt)

    for key in rows:
        if key not in known:
            await adopt(key)


def _thread_changed(conn, key):
    if key in getattr(conn, "_thread_lost", ()):
        _thread_schedule(conn)
    for (session, _), queue in list(getattr(conn, "_thread_queues", {}).items()):
        if session == key:
            _thread_schedule(conn)
            _thread_signal(queue)


def _thread_event(conn, payload, spawned):
    parents = getattr(conn, "_thread_parents", None)
    if parents is None:
        return
    session, run = payload.get("sessionKey"), payload.get("runId")
    if session in getattr(conn, "_thread_lost", ()) and payload.get("stream") == _THREAD_LIFECYCLE:
        _thread_schedule(conn)
    queue = getattr(conn, "_thread_queues", {}).get((session, run))
    if isinstance(run, str) and payload.get("stream") == _THREAD_LIFECYCLE:
        observer = next((q for (key, _), q in conn._thread_queues.items() if key == session), None)
        if observer is not None:
            if (payload.get("data") or {}).get("phase") == _PHASE_START:
                observer.executing = run
            elif (payload.get("data") or {}).get("phase") in ("end", "error") and getattr(observer, "executing", None) == run:
                observer.executing = None
    # A subagent wake is a new announce run. Never adopt another chat's
    # event or an unrelated user turn on this same session.
    if queue is None and isinstance(run, str):
        queue = next((q for (key, _), q in getattr(conn, "_thread_queues", {}).items()
                      if key == session and getattr(q, "spawn_id", None) == run), None)
    if queue is None and isinstance(run, str) and (
            run.startswith(_THREAD_WAKE_PREFIX) or parse_announce_run_id(run)):
        queue = next((q for (key, _), q in getattr(conn, "_thread_queues", {}).items() if key == session), None)
        if queue is not None:
            queue.wake_run = run
            queue.wait_since = None
        elif (getattr(conn, "_thread_pipe", None) and payload.get("stream") == _THREAD_LIFECYCLE
              and (payload.get("data") or {}).get("phase") == _PHASE_START):
            spawn_background(_thread_late_wake(conn, session, run))
    if queue is not None and not queue.full():
        queue.put_nowait(payload)
    if not spawned or not spawned[3]:
        return
    _thread_schedule(conn)
    parent, key, _, _ = spawned
    creating = conn.__dict__.setdefault("_thread_creating", {})
    if key in creating:
        if spawned[3].get("runId"):
            creating[key].add_done_callback(lambda _: _thread_event(conn, {}, spawned))
        return
    predecessor = creating.get(parent)

    async def create():
        try:
            if predecessor:
                await asyncio.shield(predecessor)
            root = parents.get(parent)
            if root and root.pipe.valves.NATIVE_THREADS:
                await _thread_create(conn, root, *spawned)
            elif not root and getattr(conn, "_thread_pipe", None):
                await _thread_autonomous(conn, *spawned)
        finally:
            creating.pop(key, None)

    creating[key] = spawn_background(create())


async def _thread_autonomous(conn, parent, key, task, receipt):
    """The session key locates a candidate. The stored chat proves ownership."""
    from open_webui.main import app
    from open_webui.models.chats import Chats

    pipe = conn._thread_pipe
    valves = pipe.valves
    parsed = conn.parse_owui_session_key(parent)
    if not parsed or not await _thread_enabled(valves, parsed[0]):
        return
    owner, chat_id = parsed
    chat = await Chats.get_chat_metadata_by_id(chat_id)
    if (not chat or chat.id != chat_id or chat.user_id != owner or (chat.meta or {}).get("internal")
            or parent != _owui_session_key(valves.AGENT_ID, chat.user_id, chat.id)):
        pipe_log("Native thread skipped: unverified parent")
        return
    models = (chat.chat or {}).get("models") or []
    model = models[0] if len(models) == 1 else None
    if not model or not chat.current_message_id:
        pipe_log("Native thread skipped: no parent reply")
        return
    root = _ThreadRoot(owner, chat_id, parent, chat.current_message_id, model, valves.AGENT_ID,
                       app, pipe, _ThreadStore(valves.STATE_DIR), ui_lang_of(owner))
    conn._thread_parents[parent] = root
    await _thread_create(conn, root, parent, key, task, receipt)


async def _thread_create(conn, root, parent, key, task, receipt):
    if not await _thread_enabled(root.pipe.valves, root.owner):
        return
    from open_webui.models.chats import Chats
    from open_webui.runs import create_run

    spawn = receipt.get("runId")
    if spawn and spawn.startswith("announce:"):
        return
    born = receipt.get("createdAt")
    if not born:
        try:
            session = await conn.send_request("sessions.describe", {"key": key}, timeout=10)
            born = (session.get("session") or {}).get("createdAt")
        except Exception as ex:
            pipe_log(f"Thread metadata deferred: {type(ex).__name__}")
            return
    identity = _thread_birth(key, born) if born else spawn
    if not identity:
        return
    link = _ThreadLink(root.owner, root.chat, _THREAD_PREFIX + uuid.uuid4().hex,
                       root.key, parent, key, identity)
    queues = conn.__dict__.setdefault("_thread_queues", {})
    token = (key, link.run)
    previous = await _thread_db(root.store.by_key, key)
    if previous:
        if (previous.run == identity and previous.parent == parent and previous.owner == root.owner
                and previous.root_key == root.key and spawn):
            await _thread_db(root.store.bind_spawn, previous, spawn)
            if token in queues:
                queues[token].spawn_id = await _thread_db(root.store.spawn_id, previous)
        return
    if token in queues:
        if spawn:
            queues[token].spawn_id = spawn
        return
    queue = queues[token] = asyncio.Queue(_THREAD_EVENTS)
    queue.spawn_id = spawn
    queue.listed = receipt.get("listed")
    installed = reserved = False
    try:
        if not await Chats.is_chat_owner(root.chat, root.owner):
            return
        anchor = root.message
        if parent != root.key:
            ancestor = await _thread_db(root.store.by_key, parent)
            if not ancestor or ancestor.root != root.chat:
                return
            await root.store.verify(ancestor, root.owner, root.agent, Chats.get_chat_metadata_by_id, conn.send_request)
            anchor = await _thread_db(root.store.reply, ancestor.chat)
        await _thread_edge(link, conn.send_request)
        reply, delegation = str(uuid.uuid4()), str(uuid.uuid4())
        label = _thread_label(receipt.get("label"), root.lang)
        if not anchor or not await _thread_db(root.store.reserve, link, anchor=anchor,
                                                      reply=reply, label=label, lang=root.lang, created=False, spawn=spawn):
            return
        reserved = True
        if queue.spawn_id and not spawn:
            await _thread_db(root.store.bind_spawn, link, queue.spawn_id)
        conn._thread_parents[key] = root
        await conn.ensure_message_subscription(key)
        row = await _thread_save_chat(root, link, task, label, reply, delegation)
        if not row:
            return
        await _thread_db(root.store.mark_created, link)
        queue.mirror_chat, queue.mirror_id = link.chat, delegation
        await create_run(root.app.state.redis, _thread_mirror(root, link, reply, conn, queue),
                         id=link.chat, run_id=delegation)
        installed = True
    except Exception as ex:
        pipe_log(f"Native thread not created: {type(ex).__name__}")
    finally:
        if not installed:
            queues.pop(token, None)
            if reserved:
                _thread_retry(root.pipe, conn, link.root)


async def _thread_save_chat(root, link, task, label, reply, delegation):
    from open_webui.models.chats import Chats, ChatForm
    user = str(uuid.uuid4())
    stamp = int(time.time())
    prompt = task or ui_text("thread_task", root.lang)
    messages = {
        user: dict(id=user, role="user", parentId=None, childrenIds=[reply], models=[root.model],
                   timestamp=stamp, content=prompt),
        reply: dict(id=reply, role="assistant", parentId=user, childrenIds=[], model=root.model,
                    user_id=root.owner, timestamp=stamp, content="", done=False, meta={"run_id": delegation}),
    }
    form = ChatForm(chat=dict(id=link.chat, title=label,
                              models=[root.model], messages=[{"role": "user", "content": prompt}],
                              history=dict(currentId=reply, messages=messages)))
    if not await _thread_enabled(root.pipe.valves, root.owner):
        return
    row = await Chats.insert_new_chat(link.chat, root.owner, form, internal_meta=dict(
        internal=True, type=_THREAD_TYPE, openclaw_thread=_THREAD_MARK, parent_chat_id=root.chat,
        parent_message_id=root.message, delegation_id=delegation, mode="background"))
    return row


_THREAD_RETRY_DELAYS = (0.25, 0.75, 2.0)


class _ThreadDisabled(Exception):
    pass


class _ThreadReadUnavailable(Exception):
    pass


async def _thread_read(read):
    """Only retry reads. An ownership/ancestry refusal is never a reconnect."""
    for delay in (*_THREAD_RETRY_DELAYS, None):
        try:
            return await read()
        except PermissionError:
            raise
        except (GatewayError, OSError, asyncio.TimeoutError, _ThreadReadUnavailable) as ex:
            if delay is None:
                raise _ThreadReadUnavailable() from ex
            await asyncio.sleep(delay)


_THREAD_TOOL_RESULT = "toolResult"
_THREAD_WAITING = "thread_waiting"
_THREAD_WAKE_GRACE = 60  # Stop only: verify quiet descendants again after this guard.

_THREAD_WAKE_PREFIX = "announce:requester-settle:"


_THREAD_FINISH = "openclaw_finish"


def _thread_finish_seen(messages, mid):
    return any(mid in ((m.get("meta") or {}).get(_THREAD_FINISH) or [])
               for m in messages.values() if isinstance((m.get("meta") or {}).get(_THREAD_FINISH), list))


def _thread_insert_finish(history, anchor, owner, chat, run, label, status, lang, *, key=None, model=None, linked=True):
    """One passive assistant line per receipt, under the writer's chat lock."""
    messages = history["messages"]
    mid = row_message_id(f"thread:{chat}:{run}")
    verdict = _thread_decide({"status": status}, recorded=True)
    if not verdict.settle and not verdict.reason:
        return {}
    current = history.get("currentId")
    leaf = _deepest_leaf_id(messages, current, existing_only=True)
    path = set()
    cursor = leaf
    while cursor in messages and cursor not in path:
        path.add(cursor)
        if cursor == anchor:
            break
        cursor = messages[cursor].get("parentId")
    selected = anchor in path or anchor not in messages
    if not selected:
        leaf = _deepest_leaf_id(messages, anchor, existing_only=True)
    if leaf not in messages or any(mid in messages for mid in messages[leaf].get("childrenIds") or []):
        return {}
    # A short announce may beat the poll. Only its exact receipt can
    # put our line above that answer instead of after the current reply.
    wake = None
    announce = parse_announce_run_id((messages[leaf].get("meta") or {}).get("openclaw_run"))
    if key and announce == {"child_session": key, "child_run": run}:
        wake, leaf = leaf, messages[leaf].get("parentId")
        if leaf not in messages or messages[leaf].get("childrenIds") != [wake]:
            return {}
    if not wake and messages[leaf].get("role") == _USER_ROLE:
        previous = messages[leaf].get("parentId")
        if previous in messages and (messages[leaf].get("meta") or {}).get("status") == _THREAD_PENDING:
            # Stock looks up pending siblings by their original parent.
            leaf = previous
        elif previous in messages and messages[previous].get("childrenIds") == [leaf]:
            wake, leaf = leaf, previous
    parent = messages[leaf]
    name = _thread_label(label, lang)
    name = re.sub(r"([^\w\s-])", lambda m: f"&#{ord(m[0])};", name)
    detail = ui_text(verdict.reason or _THREAD_DONE, lang)
    line = f"**{name}**: {detail}"
    if linked:
        line += f" [{ui_text('thread_open', lang)}](/c/{chat})"
    for ident, message in messages.items():
        existing = (message.get("meta") or {}).get(_THREAD_FINISH)
        if not isinstance(existing, list) or mid not in existing:
            continue
        parts = message.get("content", "").split("  \n")
        index = existing.index(mid)
        if (index < len(parts) and message.get("user_id") == owner
                and any(ui_text(reason, lang) in parts[index] for reason in _THREAD_REPLACEABLE)
                and parts[index] != line):
            parts[index] = line
            messages[ident] = {**message, "content": "  \n".join(parts)}
            return {ident: messages[ident]}
        return {}
    if mid in messages:
        return {}
    meta = parent.get("meta") or {}
    keys = meta.get(_THREAD_FINISH)
    if isinstance(keys, list) and keys and parent.get("user_id") == owner:
        messages[leaf] = {**parent, "content": parent["content"] + "  \n" + line,
                          "meta": {**meta, _THREAD_FINISH: [*keys, mid]}}
        return {leaf: messages[leaf]}
    if wake:
        messages[leaf] = {**parent, "childrenIds": []}
    model = parent.get("model") or model
    changed = _append_turn_assistant(history, leaf, mid, owner, model, parent.get("modelName") or model,
                                     {_THREAD_FINISH: [mid]}, text=line)
    if wake:
        messages[mid]["childrenIds"] = [wake]
        messages[wake] = changed[wake] = {**messages[wake], "parentId": mid}
    if wake or not selected:
        history["currentId"] = current
    return changed


_THREAD_BATCH_SECONDS = 0.4
_THREAD_RETRY_MAX = 30
_THREAD_SWEEP_SECONDS = 10
_THREAD_FLUSH_SECONDS = 0.5
_THREAD_TICK = object()


def _thread_absence(queue, absent):
    if not absent:
        queue.absent_since = None
        return False
    if getattr(queue, "absent_since", None) is None:
        queue.absent_since = _thread_clock()
        return False
    return _thread_clock() - queue.absent_since >= _THREAD_SWEEP_SECONDS


def _thread_signal(queue):
    if not queue.full() and not getattr(queue, "check_pending", False):
        queue.check_pending = True
        queue.put_nowait(_THREAD_TICK)


def _thread_sweep(conn):
    # One timer per connection, and no timer or DB work without mirrors.
    conn._thread_timer = None
    queues = list(conn._thread_queues.values())
    if queues:
        _thread_schedule(conn)
        conn._thread_timer = asyncio.get_running_loop().call_later(_THREAD_SWEEP_SECONDS, _thread_sweep, conn)


def _thread_retry(pipe, conn, chat=None):
    retries = pipe.__dict__.setdefault("_thread_retries", {})
    delays = pipe.__dict__.setdefault("_thread_delays", {})
    if chat in retries or (not pipe.valves.NATIVE_THREADS and not chat):
        return

    async def later():
        delay = delays.get(chat, 1)
        await asyncio.sleep(delay)
        retries.pop(chat, None)
        delays[chat] = min(delay * 2, _THREAD_RETRY_MAX)
        try:
            await _thread_recover(pipe, conn, only=chat)
        except Exception as ex:
            pipe_log(f"Thread retry deferred: {type(ex).__name__}")
            _thread_retry(pipe, conn, chat)
        if chat not in retries:
            delays.pop(chat, None)

    retries[chat] = spawn_background(later())


async def _thread_finish(root, link, conn, status):
    """Store the verdict first. Share one serial writer across this Pipe's mirrors."""
    if status not in (_THREAD_INTERIM, _THREAD_STOPPING, _THREAD_UNCONFIRMED):
        await _thread_db(root.store.record, link, status)
    if not await _thread_enabled(root.pipe.valves, link.owner):
        return False
    destination = await _thread_db(root.store.destination, link)
    if not destination:
        return False
    return await asyncio.shield(_thread_enqueue(root, link, conn, status, destination))


def _thread_enqueue(root, link, conn, status, destination):
    future = asyncio.get_running_loop().create_future()
    pending = root.pipe.__dict__.setdefault("_thread_pending", {})
    pending.setdefault(destination[0], []).append((root, link, status, destination, future))
    if not getattr(root.pipe, "_thread_writing", False):
        root.pipe._thread_writing = True
        spawn_background(_thread_drain(root.pipe, conn))
    return future


async def _thread_drain(pipe, conn):
    try:
        while pipe._thread_pending:
            await asyncio.sleep(_THREAD_BATCH_SECONDS)
            for chat_id in list(pipe._thread_pending):
                items = pipe._thread_pending.pop(chat_id)
                saved = set()
                try:
                    saved = await _thread_batch(chat_id, items, conn)
                except Exception as ex:
                    pipe_log(f"Native finish batch deferred: {type(ex).__name__}")
                finally:
                    for root, link, _, _, future in items:
                        if not future.done():
                            future.set_result(link.run in saved)
    finally:
        pipe._thread_writing = False


async def _thread_busy(conn, chat_id):
    if any(k[0] == chat_id for k in getattr(conn, "_turn_writers", {})):
        return True
    # A waiting parent's mirror owns its own message, not the branch tail.
    mirrors = {q.mirror_id for q in getattr(conn, "_thread_queues", {}).values()
               if getattr(q, "mirror_chat", None) == chat_id}
    return bool(set(await _owui_run_ids_by_chat(_owui_redis(), chat_id)) - mirrors)


async def _thread_batch(chat_id, items, conn):
    from open_webui.models.chats import Chats
    from open_webui.models.chat_messages import ChatMessages
    from open_webui.socket.main import sio

    ready = []
    for root, link, status, destination, _ in items:
        if not await _thread_enabled(root.pipe.valves, link.owner):
            continue
        try:
            linked = await _thread_db(root.store.created, link)
            await root.store.verify(link, root.owner, root.agent, Chats.get_chat_metadata_by_id, None,
                                    unborn=not linked)
        except PermissionError:
            continue
        ready.append((root, link, status, destination, linked))
    if not ready:
        return set()
    # A stale done:false alone is not a run. Do not change the queue's tail
    # while a real request or its turn writer still has the chat.
    if await _thread_busy(conn, chat_id):
        return set()
    saved = set()
    changed = {}
    async with Chats._chat_transaction(chat_id) as (db, chat):
        if not chat or chat.user_id != ready[0][0].owner:
            return set()
        history = await _owui_locked_history(db, chat)
        for root, link, status, (_, anchor, label), linked in ready:
            if chat.user_id != link.owner or not root.pipe.valves.NATIVE_THREADS:
                continue
            patch = _thread_insert_finish(history, anchor, root.owner, link.chat, link.run,
                                          label, status, root.lang, key=link.key, model=root.model, linked=linked)
            mid = row_message_id(f"thread:{link.chat}:{link.run}")
            if patch or _thread_finish_seen(history["messages"], mid):
                saved.add(link.run)
                changed.update(patch)
        if changed:
            for mid, message in changed.items():
                await ChatMessages.upsert_message(mid, chat_id, message.get("user_id") or chat.user_id, message, db=db)
            _owui_keep_locked_history(chat, history)
            chat.updated_at = int(time.time())
    if changed:
        await sio.emit("events", {"chat_id": chat_id, "message_id": anchor,
                                  "data": {"type": CHAT_RELOAD_EVENT}}, room=f"user:{chat.user_id}")
    return saved


async def _thread_descendants_idle(root, link, conn):
    todo = [link]
    seen = set()
    while todo:
        parent = todo.pop()
        if parent.key in seen:
            return False
        seen.add(parent.key)
        for key, run in await _thread_db(root.store.children, parent):
            child = await _thread_db(root.store.by_key, key)
            if not child or child.parent != parent.key or (key, run) in conn._thread_queues:
                return False
            row = await _thread_edge(child, conn.send_request)
            if not _thread_decide(row, stopping=True).settle:
                return False
            if await _session_list_active(conn, key, missing=None, snapshot={}) is not False:
                return False
            todo.append(child)
    return True


_THREAD_STOP_ROUNDS = 3

_thread_clock = time.monotonic


async def _thread_stop_ready(root, link, conn, queue):
    if not await _thread_descendants_idle(root, link, conn):
        queue.quiet_since = None
        return False
    if getattr(queue, "quiet_since", None) is None:
        queue.quiet_since = _thread_clock()
        return False
    return _thread_clock() - queue.quiet_since >= _THREAD_WAKE_GRACE


async def _thread_stop_id(root, link, conn):
    run = await _thread_db(root.store.spawn_id, link)
    if run:
        return run
    try:
        history = await conn.session_history(link.parent, limit=_THREAD_HISTORY)
        for message in history.get("messages") or []:
            if message.get("role") != _THREAD_TOOL_RESULT or message.get("isError"):
                continue
            result = _spawned_child(dict(stream="tool", sessionKey=link.parent, data=dict(
                phase="result", name=message.get("toolName"), result=message.get("content"))))
            if result and result[1] == link.key and result[2]:
                await _thread_db(root.store.bind_spawn, link, result[2])
                return await _thread_db(root.store.spawn_id, link)
    except Exception as ex:
        pipe_log(f"Thread Stop identity unavailable: {type(ex).__name__}")
    return None


async def _thread_recover_silent(root, link, conn, queue):
    """A projected active run can be invisible to a newly connected socket."""
    if not (getattr(queue, "recovering_stop", False) and getattr(queue, "durable_stop", False)
            and getattr(queue, "stopping", False)):
        return
    from open_webui.models.chats import Chats
    async with _thread_send_lock(link.chat):
        epoch = conn.connection_epoch
        attempts = conn.__dict__.setdefault("_silent_stop_epochs", {})
        if attempts.get(link.chat) == epoch or await _thread_db(root.store.stop_intent, link) is None:
            return
        await root.store.verify(link, root.owner, root.agent, Chats.get_chat_metadata_by_id, conn.send_request)
        owner = await _sender_is_owner(conn, root.key)
        # History can carry IDs absent from the row. Never broaden a known target.
        history = await conn.session_history(link.key, limit=1, retry=False)
        fresh = {}
        active = await _session_list_active(conn, link.key, missing=None, snapshot=fresh)
        if active is not True:
            if active is False:
                _thread_signal(queue)
            return
        ids = fresh.get("activeRunIds") or history.get("activeRunIds")
        if ids:
            for run in ids:
                await _thread_abort_wake(root, link, conn, queue, run)
            return
        if history.get("hasActiveRun") is False or _thread_paused(fresh) or conn.connection_epoch != epoch:
            return
        if await _thread_db(root.store.stop_intent, link) is None:
            return
        attempts[link.chat] = epoch
        queue.stop_epoch = epoch

        async def admit():
            return conn.connection_epoch == epoch
        try:
            # One RPC, no automatic replay against a later run.
            result = await conn.abort(link.key, None, wait=True, owner=owner, admit_once=admit)
            if result and result.get("aborted"):
                # The terminal event may already be queued. Do not abort the
                # same wake twice and turn its second refusal into uncertainty.
                queue.__dict__.setdefault("wake_attempts", set()).update(result.get("runIds") or [])
                return True
            return False
        finally:
            _thread_signal(queue)  # acknowledgement is not proof of termination


async def _thread_abort_wake(root, link, conn, queue, run):
    if not getattr(queue, "stopping", False) or not isinstance(run, str):
        return
    original = await _thread_db(root.store.spawn_id, link)
    if getattr(queue, "durable_stop", False):
        children = await _thread_db(root.store.child_runs, link)
        if run.startswith(_THREAD_WAKE_PREFIX):
            prefix = f"{_THREAD_WAKE_PREFIX}{root.agent}:{link.key}:"
            if not any(run.startswith(f"{prefix}{child_run}:yield-") for _, child_run in children):
                return
        elif run == original and getattr(queue, "recovering_stop", False):
            pass
        elif not parse_announce_run_id(run):
            return
    if not run.startswith(_THREAD_WAKE_PREFIX) and run != original:
        announce = parse_announce_run_id(run)
        if not announce or (announce["child_session"], announce["child_run"]) not in await _thread_db(
                root.store.child_runs, link):
            return
    if run == original and not getattr(queue, "recovering_stop", False):
        return
    seen = queue.__dict__.setdefault("wake_attempts", set())
    if run in seen:
        return
    queue.quiet_since = None
    if len(seen) < _THREAD_STOP_ROUNDS:
        seen.add(run)
        from open_webui.models.chats import Chats
        await root.store.verify(link, root.owner, root.agent, Chats.get_chat_metadata_by_id, conn.send_request)
        owner = await _sender_is_owner(conn, root.key)
        if getattr(queue, "durable_stop", False):
            if await _thread_db(root.store.stop_intent, link, _STOP_CLAIM, run) is None:
                queue.stopping = False
                queue.stop_uncertain = True
                return
        try:
            receipt = await conn.abort(link.key, run, wait=True, owner=owner)
        except Exception as ex:
            pipe_log(f"Native wake Stop not confirmed: {type(ex).__name__}")
            receipt = None
        if receipt and receipt.get("aborted") and run in (receipt.get("runIds") or []):
            return
    queue.stop_uncertain = True
    queue.stopping = False


async def _thread_late_wake(conn, session, run):
    from open_webui.models.chats import Chats
    pipe = conn._thread_pipe
    store = _ThreadStore(pipe.valves.STATE_DIR)
    link = await _thread_db(store.by_key, session)
    if not link or not await _thread_enabled(pipe.valves, link.owner):
        return
    if not run.startswith(_THREAD_WAKE_PREFIX):
        child = parse_announce_run_id(run)
        if not child or (child["child_session"], child["child_run"]) not in await _thread_db(store.child_runs, link):
            return
    try:
        await store.verify(link, link.owner, pipe.valves.AGENT_ID, Chats.get_chat_metadata_by_id, conn.send_request)
        if await _thread_db(store.reopen_stop, link):
            await _thread_recover(pipe, conn, only=link.root)
    except PermissionError:
        pipe_log("Native wake skipped: receipt no longer authorized")


async def _thread_mirror(root, link, reply, conn, queue, renderer=None):
    from open_webui.models.chats import Chats
    from open_webui.socket.main import get_event_emitter, sio

    async def verify():
        if not await _thread_enabled(root.pipe.valves, link.owner):
            if not getattr(queue, "durable_stop", False) or await _thread_db(root.store.stop_intent, link) is None:
                raise _ThreadDisabled()
        return await root.store.verify(link, root.owner, root.agent, Chats.get_chat_metadata_by_id, conn.send_request)

    async def notify():
        await sio.emit("events", {"chat_id": root.chat, "data": {"type": "chat:children"}},
                       room=f"user:{root.owner}")

    renderer = renderer or _TurnRenderer(root.lang)
    emit = None

    async def publish(done, reason=None):
        data = _thread_output(renderer, done, reason, root.lang)
        await _owui_upsert_message(link.chat, reply, data)
        if emit:
            await emit({"type": "chat:completion", "data": data})

    async def describe():
        try:
            return await read_state()
        except _ThreadGone:
            return _thread_decide({"status": _THREAD_LOST})
        except Exception:
            _thread_absence(queue, False)
            raise

    async def read_state():
        await verify()
        row = await _thread_edge(link, conn.send_request)
        snapshot.clear()
        listed = getattr(queue, "listed", None)
        adopted = bool(listed and not getattr(queue, "spawn_id", None) and not getattr(queue, "stopping", False))
        if adopted:
            snapshot.update(listed)
            row = listed
        else:
            active = await _session_list_active(conn, link.key, missing=None, snapshot=snapshot)
            if active is None:
                raise _ThreadReadUnavailable()
            if active and not snapshot.get("activeRunIds") and row.get("lifecycleRunId"):
                snapshot["activeRunIds"] = [row["lifecycleRunId"]]
            if _THREAD_LAST_RUN in snapshot:
                row = {**row, "lastRunId": snapshot["lastRunId"]}
        facts = dict(listed=snapshot, people=await _thread_db(root.store.people, link), stopping=getattr(queue, "stopping", False),
                     previous=getattr(queue, "own_state", None), session=link.key,
                     spawn=await _thread_db(root.store.spawn_id, link), chat=link.chat)
        verdict = _thread_decide(row, **facts)
        if verdict.need == _THREAD_NEED_OWNER:
            await verify()
            result = await conn.send_request("sessions.get", {"key": link.key, "limit": _THREAD_HISTORY}, timeout=10)
            verdict = _thread_decide(row, evidence=result.get("messages"), **facts)
            if verdict.need == _THREAD_NEED_OWNER:
                queue.retry_delay = min((getattr(queue, "retry_delay", 0) or _THREAD_SWEEP_SECONDS) * 2, 300)
                queue.retry_at = _thread_clock() + queue.retry_delay
                queue.retry_run = row.get("lastRunId")
                return verdict
        queue.retry_at = queue.retry_delay = 0
        if verdict.settle:
            return _thread_decide({"status": verdict.outcome}, recorded=True)
        if verdict.state == _THREAD_PAUSE and not getattr(queue, "interim", False) and facts["previous"] != verdict.state:
            queue.own_state = await _thread_db(root.store.task_state, link, verdict.state)
        # The second projection in finish() adds descendants, guard and history.
        return _thread_decide(row, listed=snapshot, stopping=facts["stopping"])

    async def read_history():
        await verify()
        return await conn.session_history(link.key, limit=_THREAD_HISTORY)

    async def finish(verdict):
        nonlocal renderer
        guarded = None
        if verdict.stopped and await _thread_db(root.store.children, link):
            guarded = await _thread_stop_ready(root, link, conn, queue)
            if guarded and not (await describe()).stopped:
                queue.quiet_since = None
                guarded = False
        spawn = await _thread_db(root.store.spawn_id, link)
        facts = dict(chat=link.chat, spawn=spawn, guarded=guarded, stopping=verdict.stopped,
                     streamed=bool(renderer.text or renderer.output),
                     children=await children_running())
        row = {"status": verdict.outcome}
        result = _thread_decide(row, **facts)
        if result.need == _THREAD_NEED_HISTORY:
            if link.run.startswith(_THREAD_BIRTH) and not spawn:
                result = _thread_decide(row, listed=row, adopted=True, **facts)
            else:
                try:
                    history = await _thread_read(read_history)
                except _ThreadReadUnavailable:
                    history = None
                facts["children"] = await children_running()
                result = _thread_decide(row, history=history.get("messages") if isinstance(history, dict) else None,
                                        **facts)
        renderer, notice = _thread_render_decision(result, renderer, root.lang)
        return _THREAD_WAITING if result.need else notice

    async def children_running():
        # The queue remains registered through a child's own yield or transfer.
        # No receipt is not evidence of completion: history is checked too.
        children = await _thread_db(root.store.children, link)
        return any(token in conn._thread_queues for token in children)

    async def post_finish(status):
        try:
            return await _thread_finish(root, link, conn, status)
        except Exception as ex:
            pipe_log(f"Native finish row not saved: {type(ex).__name__}")

    async def stop_target():
        # Resolve only inside the immutable receipt's verified session.
        verdict = await _thread_read(describe)
        if verdict.settle:
            return None
        original = await _thread_stop_id(root, link, conn)
        if original:
            queue.spawn_id = original
        if not original:
            queue.stop_uncertain = True
            return None
        current = getattr(queue, "executing", None)
        if current and snapshot.get("hasActiveRun") and not snapshot.get("activeRunIds"):
            if not _person_run(link.chat, current) and current not in await _thread_db(root.store.people, link):
                return current
        if getattr(queue, "wake_run", None):
            return queue.wake_run
        ids = snapshot.get("activeRunIds") or []
        if len(ids) == 1 and isinstance(ids[0], str) and ids[0].startswith(_THREAD_WAKE_PREFIX):
            return ids[0]
        return original

    async def resume():
        # Stock removes the cancelled task and awaits its exit. Give the
        # successor a fresh ID so cleanup of the old run cannot remove it.
        from open_webui.runs import create_run
        delegation = str(uuid.uuid4())
        data = _thread_output(renderer, False, reason, root.lang)
        data["meta"] = {"run_id": delegation}
        await _owui_upsert_message(link.chat, reply, data)
        if emit:
            await emit({"type": "chat:completion", "data": data})
        queue.mirror_chat, queue.mirror_id = link.chat, delegation
        await create_run(root.app.state.redis, _thread_mirror(root, link, reply, conn, queue, renderer),
                         id=link.chat, run_id=delegation)

    snapshot = {}
    reason = _THREAD_UNAVAILABLE
    posted = done = shutdown = transferred = False
    try:
        try:
            await _thread_read(verify)
        except _ThreadGone:
            pass  # A second verified absence, a sweep later, is required.
        emit = await get_event_emitter(dict(chat_id=link.chat, message_id=reply, user_id=root.owner, internal=True),
                                       update_db=False)
        await notify()
        if queue.empty():
            _thread_signal(queue)
        if (link.key, link.run) in conn._thread_queues:
            if not getattr(conn, "_thread_timer", None):
                conn._thread_timer = asyncio.get_running_loop().call_later(_THREAD_SWEEP_SECONDS, _thread_sweep, conn)
        dirty = False
        flush_at = 0
        while True:
            if dirty and time.monotonic() >= flush_at:
                notice = (_THREAD_GAP_STOP if getattr(queue, "stop_uncertain", False)
                          else _THREAD_STOPPING if getattr(queue, "stopping", False) else None)
                await publish(False, notice)
                dirty = False
            if dirty:
                try:
                    event = await asyncio.wait_for(queue.get(), max(0, flush_at - time.monotonic()))
                except asyncio.TimeoutError:
                    continue
            else:
                event = await queue.get()
            if event is _THREAD_TICK:
                queue.check_pending = False
                event = None
            if event:
                if getattr(queue, "stopping", False):
                    await _thread_abort_wake(root, link, conn, queue, event.get("runId"))
                    if getattr(queue, "stop_uncertain", False):
                        await publish(False, _THREAD_GAP_STOP)
                renderer.feed(event)
                if event.get("stream") != _THREAD_LIFECYCLE:
                    if not dirty:
                        flush_at = time.monotonic() + _THREAD_FLUSH_SECONDS
                    dirty = True
                    continue
                if (event.get("data") or {}).get("phase") not in ("end", "error"):
                    continue
            verdict = await _thread_read(describe)
            status = verdict.outcome
            if not verdict.settle:
                if verdict.need == _THREAD_NEED_RESTART and getattr(queue, "stopping", False):
                    await post_finish(verdict.reason)
                    await publish(False, verdict.reason)
                _thread_absence(queue, False)
                queue.quiet_since = None
                if getattr(queue, "stopping", False):
                    if verdict.silent and not getattr(queue, "wake_run", None):
                        try:
                            acknowledged = await _thread_recover_silent(root, link, conn, queue)
                        except PermissionError:
                            raise
                        except Exception as ex:
                            pipe_log(f"Silent Stop not confirmed: {type(ex).__name__}")
                            acknowledged = False
                        if not acknowledged:
                            await publish(False, _THREAD_GAP_STOP)
                    for run in snapshot.get("activeRunIds") or []:
                        await _thread_abort_wake(root, link, conn, queue, run)
                    if getattr(queue, "stop_uncertain", False):
                        await publish(False, _THREAD_GAP_STOP)
                continue
            reason = await finish(verdict)
            if reason == _THREAD_WAITING:
                if verdict.stopped:
                    await publish(False, _THREAD_GAP_STOP if getattr(queue, "stop_uncertain", False)
                                  else _THREAD_STOPPING)
                    continue
                if not _thread_absence(queue, not await children_running()):
                    continue
                status = _THREAD_GONE if verdict.provisional and getattr(queue, "interim", False) else _THREAD_LOST
                reason = _thread_decide({"status":status}).reason
                done = status == _THREAD_GONE
                conn.__dict__.setdefault("_thread_lost", set()).add(link.key)
                posted = await post_finish(status)
                break
            done = True
            posted = await post_finish(status)
            break
    except asyncio.CancelledError:
        shutdown = owui_shutting_down()
        if shutdown:
            raise
        # Cancellation can interrupt the final history read, not just the
        # stream. Discard any provisional end until we know what happened.
        done, reason = False, _THREAD_UNCONFIRMED
        try:
            await _thread_read(verify)
            target = result = None
            try:
                saved = await _thread_db(root.store.stop_intent, link, _STOP_START)
                queue.durable_stop = saved is not None
                if queue.durable_stop and getattr(queue, "interim", False):
                    queue.stopping = True
                    await post_finish(_THREAD_STOPPING)
                queue.stop_epoch = getattr(conn, "connection_epoch", None)
                # A mirror retry on this very connection is not recovery.
                conn.__dict__.setdefault("_silent_stop_epochs", {})[link.chat] = queue.stop_epoch
            except Exception as ex:
                pipe_log(f"Stop intent not saved: {type(ex).__name__}")
                queue.stop_uncertain = True
            try:
                target = await stop_target()
                if target:
                    owner = await _sender_is_owner(conn, root.key)
                    result = await conn.abort(link.key, target, wait=True, owner=owner)
            except PermissionError:
                raise
            except Exception as ex:
                pipe_log(f"Native thread Stop not confirmed: {type(ex).__name__}")
            if getattr(queue, "stop_uncertain", False):
                reason = _THREAD_GAP_STOP
                await resume()
                transferred = True
                raise asyncio.CancelledError
            queue.stopping = bool(getattr(queue, "durable_stop", False) or
                                  (target and result and result.get("aborted") and target in (result.get("runIds") or [])))
            # An exact abort receipt acknowledges the request, not quiescence.
            # A concurrent natural finish must keep its real result.
            verdict = await _thread_read(describe)
            status, active = verdict.outcome, verdict.active
            accepted = result and result.get("aborted") and target in (result.get("runIds") or [])
            if verdict.settle:
                if target and verdict.stopped and not accepted:
                    raise _ThreadReadUnavailable()
                reason = await finish(verdict)
                if reason == _THREAD_WAITING:
                    queue.stopping = bool(await _thread_db(root.store.children, link))
                    queue.quiet_since = None
                    reason = _THREAD_STOPPING if queue.stopping else _THREAD_GAP_STOP
                    active = True
                else:
                    done = True
                    posted = await post_finish(status)
            if verdict.need == _THREAD_NEED_RESTART and verdict.reason and getattr(queue, "interim", False):
                reason = verdict.reason
                await post_finish(reason)
            if active:
                if getattr(queue, "interim", False):
                    reason = _THREAD_STOPPING
                if getattr(queue, "durable_stop", False):
                    queue.stopping = True
                await resume()
                transferred = True
        except PermissionError:
            done, reason = True, _THREAD_UNAVAILABLE
        except Exception as ex:
            pipe_log(f"Could not reconcile native Stop: {type(ex).__name__}")
        raise
    except _ThreadGone:
        done, reason = True, _THREAD_UNKNOWN_TEXT
        posted = await post_finish(_THREAD_UNKNOWN)
    except _ThreadDisabled:
        shutdown = True
    except _ThreadReadUnavailable:
        reason = (reason or _THREAD_UNREAD) if done else _THREAD_DISCONNECTED
        if getattr(queue, "stopping", False):
            reason = _THREAD_GAP_STOP
    except PermissionError:
        done = True
        reason = _THREAD_UNAVAILABLE
    except Exception as ex:
        pipe_log(f"Native thread ended: {type(ex).__name__}")
        reason = _THREAD_GAP_STOP if getattr(queue, "stopping", False) else _THREAD_DISCONNECTED
    finally:
        if not transferred:
            conn._thread_queues.pop((link.key, link.run), None)
            conn._thread_parents.pop(link.key, None)
            if not conn._thread_queues and getattr(conn, "_thread_timer", None):
                conn._thread_timer.cancel()
                conn._thread_timer = None
            if not shutdown and not owui_shutting_down():
                try:
                    await publish(done, reason)
                    if posted:
                        await _thread_db(root.store.delivered, link)
                    elif done or reason in (_THREAD_LOST_TEXT, _THREAD_DISCONNECTED, _THREAD_GAP_STOP, _THREAD_UNCONFIRMED):
                        _thread_retry(root.pipe, conn, link.root)
                except Exception as ex:
                    pipe_log(f"Native child save deferred: {type(ex).__name__}")
                    _thread_retry(root.pipe, conn, link.root)
                for (parent, _), pending in list(conn._thread_queues.items()):
                    if parent == link.parent:
                        _thread_signal(pending)
                await notify()


def _thread_saved_output(message):
    items = message.get("output") or []
    notice = message.get("openclaw_thread_notice")
    if notice and items and items[-1].get("id") == _NOTE_ITEM_PREFIX + "thread_notice":
        return items[:-1]
    return items


def _thread_saved_text(message):
    text = message.get("content") or ""
    notice = message.get("openclaw_thread_notice")
    if notice and text == notice:
        return ""
    return text.removesuffix("\n\n" + notice) if notice else text
