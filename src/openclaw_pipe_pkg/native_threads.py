# Native child chats: display flat, authorize along the original spawn chain.
# This private store belongs to the Pipe, not to the Open WebUI database.
import sqlite3

_THREAD_LIMIT = 20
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
            yield db

    def reserve(self, link):
        if not all(vars(link).values()) or link.key in (link.root_key, link.parent):
            raise PermissionError("Invalid receipt")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            count, = db.execute("SELECT COUNT(*) FROM bindings WHERE owner=? AND root=?",
                                (link.owner, link.root)).fetchone()
            if count >= _THREAD_LIMIT:
                return False
            return db.execute("INSERT OR IGNORE INTO bindings VALUES(?,?,?,?,?,?,?)",
                              tuple(vars(link).values())).rowcount == 1

    def find(self, chat):
        if not self.path.exists():
            return None
        with self.connect() as db:
            row = db.execute("SELECT * FROM bindings WHERE chat=?", (chat,)).fetchone()
        return _ThreadLink(*row) if row else None

    def chain(self, link):
        with self.connect() as db:
            if db.execute("SELECT * FROM bindings WHERE chat=?", (link.chat,)).fetchone() != tuple(vars(link).values()):
                raise PermissionError("Unknown receipt")
            chain = [link]
            while chain[-1].parent != link.root_key:
                row = db.execute("SELECT * FROM bindings WHERE key=? AND owner=? AND root=? AND root_key=?",
                                 (chain[-1].parent, link.owner, link.root, link.root_key)).fetchone()
                if not row or len(chain) >= _THREAD_LIMIT:
                    raise PermissionError("Incomplete receipt chain")
                chain.append(_ThreadLink(*row))
            return chain

    async def verify(self, link, caller, agent, read, rpc):
        if caller != link.owner or link.root_key != _owui_session_key(agent, caller, link.root):
            raise PermissionError("Wrong owner or root")
        chain = await asyncio.to_thread(self.chain, link)
        root = await read(link.root)
        if not root or root.user_id != caller or (root.meta or {}).get("internal"):
            raise PermissionError("Missing root")
        for edge in reversed(chain):
            child = await read(edge.chat)
            meta = child.meta or {} if child else {}
            if (not child or child.user_id != caller or meta.get("internal") is not True
                    or meta.get("openclaw_thread") != _THREAD_MARK
                    or meta.get("type") != _THREAD_TYPE or meta.get("parent_chat_id") != link.root):
                raise PermissionError("Missing child")
            await _thread_edge(edge, rpc)
        return link.key


async def _thread_edge(edge, rpc):
    row = (await rpc("sessions.describe", {"key": edge.key}, timeout=10)).get("session") or {}
    parents = {row[k] for k in ("spawnedBy", "parentSessionKey") if row.get(k)}
    if row.get("key", edge.key) != edge.key or parents != {edge.parent}:
        raise PermissionError("Session no longer belongs to this chat")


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


# Persistent recognition contract: even a build with the feature disabled must
# never route these identifiers as new root sessions. Neither marker grants access.
_THREAD_PREFIX = "oc-thread-"
_THREAD_MARK = "v1"


def _thread_chat(chat):
    return isinstance(chat, str) and chat.startswith(_THREAD_PREFIX)


async def _thread_target(valves, chat, caller, owner, rpc):
    if not _thread_chat(chat):
        return None
    if (not caller or caller != owner or not valves.NATIVE_THREADS
            or not await asyncio.to_thread(_thread_compatible)):
        raise PermissionError("Thread unavailable")
    from open_webui.models.chats import Chats
    store = _ThreadStore(valves.STATE_DIR)
    link = await asyncio.to_thread(store.find, chat)
    if not link:
        raise PermissionError("Missing binding")
    return await store.verify(link, caller, valves.AGENT_ID, Chats.get_chat_by_id, rpc)
