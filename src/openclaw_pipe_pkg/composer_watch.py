# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built artifacts directly.
# Source of truth: src/openclaw_pipe_pkg/<module>.py + build.py
# ------------------------------------------------------------------
#
# Pipe only (the Action artifact does not include this fragment).


# ---------------------------------------------------------------------------
# (c) Composer watcher: push the snippet when a tab opens an OpenClaw chat.
#
# Open WebUI 0.12 has no hook on a tab's `events:chat` join, so this polls
# the chats each SESSION_POOL entry shows (`_session_chat_ids`: "chat_ids" up to 0.14.1, "rooms" from 0.14.2). It sends with `sio.call` to
# that one socket: Chat.svelte acks `execute` only after running it and drops
# it (no ack) until the chat's history is loaded, so no ack means retry.
# ---------------------------------------------------------------------------

# Until the snippet lands, a Status click takes Open WebUI's slow path (it saves
# the whole chat), so poll fast. SESSION_POOL is in memory.
_COMPOSER_WATCH_INTERVAL_S = 0.5
_COMPOSER_WATCH_SETTLE_S = 0.5
_COMPOSER_WATCH_ACK_TIMEOUT_S = 4.0
_COMPOSER_WATCH_RETRY_S = 3.0
_COMPOSER_WATCH_ATTEMPTS = 3
_COMPOSER_WATCH_LIVENESS_S = 30.0
# Bound concurrent DB lookups on mass reconnect. Excess joins stay eligible
# for the next scan; one batch costs at most one socket ack window.
_THREAD_JOINS_PER_SCAN = 8

# Kept on `open_webui.socket.main` (see `_STALE_CONN_ATTR` in gateway.py) so a
# redeploy can cancel the old watcher. One slot per Pipe function id.
_COMPOSER_WATCH_ATTR = "_openclaw_composer_watcher_v1"


def _composer_watch_slot(function_id) -> str:
    """The attribute on OWUI's socket module holding `function_id`'s watcher."""
    return f"{_COMPOSER_WATCH_ATTR}_{function_id}" if function_id else _COMPOSER_WATCH_ATTR

_composer_watcher_task = None


async def _composer_chat_head(user_id, current_id, message) -> dict:
    """{"user_id", "message_id", "model"} of a chat: `message_id` is the snippet's
    targetMessageId(), `model` the newest assistant message's."""
    target, model, message_id = None, None, current_id
    for _ in range(500):
        if not message_id:
            break
        row = await message(message_id)
        if row is None:
            break
        role, parent_id, model_id = row
        if role == "assistant" and model is None:
            model = model_id
        if role == "user" and target is None:
            target = message_id
        if target is not None and model is not None:
            break
        message_id = parent_id
    return {"user_id": user_id, "message_id": target or current_id, "model": model}


class _ComposerWatcher:
    def __init__(self, valves_getter, prefixes_getter, function_id=None):
        self.valves_getter = valves_getter
        self.prefixes_getter = prefixes_getter
        self.function_id = function_id
        # (sid, chat_id) -> {"next": monotonic time, "attempts": int, "done": bool}
        self._pairs: dict = {}
        # Separate from the composer settle/ack lifecycle: one invalidation
        # per authenticated room membership, including when the button is off.
        self._thread_pairs: dict = {}

    def enabled(self) -> bool:
        try:
            return bool(getattr(self.valves_getter(), "COMPOSER_STATUS_BUTTON", True))
        except Exception:
            return False

    @staticmethod
    async def _session_pool_batches():
        """The socket session pool, batch by batch. From Open WebUI 0.14.0
        `get_session_pool_batches` is an async generator."""
        import open_webui.socket.main as _owui_socket_main
        getter = getattr(_owui_socket_main, "get_session_pool_batches", None)
        if getter is None:
            yield list((getattr(_owui_socket_main, "SESSION_POOL", None) or {}).items())
            return
        batches = getter()
        if hasattr(batches, "__aiter__"):
            async for batch in batches:
                yield batch
        else:
            for batch in batches:
                yield batch

    @staticmethod
    async def _chat_head(chat_id):
        """`_composer_chat_head` from the DB, one `chat_message` row per step.
        Reading the chat itself builds it all in Python, about 14x its JSON (ELI-115)."""
        from sqlalchemy import select
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat
        from open_webui.models.chat_messages import ChatMessage

        async with get_async_db_context() as db:
            row = (await db.execute(select(Chat.user_id, Chat.current_message_id)
                                    .where(Chat.id == chat_id))).first()
            if row is None:
                return None

            async def message(message_id):
                return (await db.execute(
                    select(ChatMessage.role, ChatMessage.parent_id, ChatMessage.model_id)
                    .where(ChatMessage.id == f"{chat_id}-{message_id}"))).first()
            return await _composer_chat_head(row[0], row[1], message)

    @staticmethod
    async def _call_sid(sid, payload) -> bool:
        """True when the tab acked, i.e. actually ran the snippet."""
        from open_webui.socket.main import sio
        try:
            await sio.call("events", payload, to=sid, timeout=_COMPOSER_WATCH_ACK_TIMEOUT_S)
            return True
        except Exception:
            return False

    async def function_state(self) -> str:
        """"active", "inactive", "gone" or "unknown" for this Pipe function."""
        if not self.function_id:
            return "unknown"
        try:
            from open_webui.models.functions import Functions
            fn = Functions.get_function_by_id(self.function_id)
            if asyncio.iscoroutine(fn):
                fn = await fn
        except Exception:
            return "unknown"
        if fn is None:
            return "gone"
        return "active" if getattr(fn, "is_active", True) else "inactive"

    async def _refresh_threads(self, sid, chat_id, user_id):
        from open_webui.socket.main import SESSION_POOL, sio

        if not await _thread_enabled(self.valves_getter(), user_id, retry_missing_email=True):
            return
        head = await self._chat_head(chat_id)
        if not head or head["user_id"] != user_id:
            return
        model = head["model"]
        if not isinstance(model, str) or not any(model.startswith(p) for p in self.prefixes_getter()):
            return
        # A switch or disconnect can race the owner lookup. Never emit to
        # a user room: another tab has its own Threads store and join.
        current = await asyncio.to_thread(SESSION_POOL.get, sid)
        if current and current.get("id") == user_id and chat_id in (_session_chat_ids(current) or []):
            await sio.emit("events", {"chat_id": chat_id, "data": {"type": "chat:children"}}, to=sid)

    async def _thread_join(self, key, attempts, clock):
        try:
            await asyncio.wait_for(self._refresh_threads(*key), _COMPOSER_WATCH_ACK_TIMEOUT_S)
        except Exception:
            # The same pool scan supplies bounded retries. No per-tab timer.
            self._thread_pairs[key] = attempts + 1, clock() + _COMPOSER_WATCH_RETRY_S
        else:
            self._thread_pairs[key] = _COMPOSER_WATCH_ATTEMPTS, clock()

    async def tick(self, now=None):
        composer = self.enabled()
        _track_chat_tabs(composer)
        threads = getattr(self.valves_getter(), "NATIVE_THREADS", False)
        if not threads:
            self._thread_pairs.clear()
        if not composer:
            self._pairs.clear()
            if not threads:
                return 0
        clock = time.monotonic if now is None else lambda: now
        now = clock()
        live = set()
        joined = {}
        due = []
        async for batch in self._session_pool_batches():
            for sid, session in batch:
                if not isinstance(session, dict):
                    continue
                user_id = session.get("id")
                for chat_id in _session_chat_ids(session) or []:
                    if threads and user_id:
                        joined[sid, chat_id, user_id] = None
                    if not composer:
                        continue
                    key = (sid, chat_id)
                    live.add(key)
                    st = self._pairs.get(key)
                    if st is None:
                        self._pairs[key] = {"next": now + _COMPOSER_WATCH_SETTLE_S,
                                            "attempts": 0, "done": False}
                        continue
                    if st["done"] or now < st["next"]:
                        continue
                    st["attempts"] += 1
                    due.append((key, user_id))
        for key in [k for k in self._pairs if k not in live]:
            del self._pairs[key]
            _chat_tab_left(*key)
        for key in self._thread_pairs.keys() - joined.keys():
            del self._thread_pairs[key]
        joins = []
        for key in joined:
            attempts, retry_at = self._thread_pairs.get(key, (0, now))
            if attempts < _COMPOSER_WATCH_ATTEMPTS and now >= retry_at:
                joins.append(self._thread_join(key, attempts, clock))
                if len(joins) == _THREAD_JOINS_PER_SCAN:
                    break

        if not due and not joins:
            return 0
        results = await asyncio.gather(
            *(self._push(sid, chat_id, user_id) for (sid, chat_id), user_id in due),
            *joins, return_exceptions=True,
        )
        pushed = 0
        for ((sid, chat_id), _user_id), result in zip(due, results):
            st = self._pairs.get((sid, chat_id))
            if isinstance(result, BaseException):
                pipe_log(f"[composer] push to {str(sid)[:8]} failed: {result}")
                result = "retry"
            if result == "acked":
                pushed += 1
                # The tab shows the chat: an ask_user card can go there (askuser.py).
                _chat_tab_ready(sid, chat_id)
            if st is None:
                continue
            if result == "retry" and st["attempts"] < _COMPOSER_WATCH_ATTEMPTS:
                st["next"] = now + _COMPOSER_WATCH_RETRY_S
            else:
                st["done"] = True
        return pushed

    async def _push(self, sid, chat_id, user_id) -> str:
        """"acked" (the tab ran it), "skip" (not ours to push), or "retry"."""
        if not user_id:
            return "skip"
        # The same stalled chat may also have a composer push due next scan.
        head = await asyncio.wait_for(self._chat_head(chat_id), _COMPOSER_WATCH_ACK_TIMEOUT_S)
        if head is None or head["user_id"] != user_id:
            return "skip"
        prefixes = self.prefixes_getter()
        model = head["model"]
        if not (isinstance(model, str) and any(model.startswith(p) for p in prefixes)):
            return "skip"
        message_id = head["message_id"]
        if not message_id:
            return "skip"
        code = _render_composer_button_js(session_id=sid, model_prefixes=prefixes, chat_id=chat_id,
                                          chat_model=model)
        acked = await self._call_sid(sid, {
            "chat_id": chat_id,
            "message_id": message_id,
            "data": {"type": "execute", "data": {"code": code}},
        })
        return "acked" if acked else "retry"

    async def run(self):
        _track_chat_tabs(self.enabled())
        try:
            await self._watch()
        finally:
            if _composer_watcher_task is None or _composer_watcher_task is asyncio.current_task():
                _track_chat_tabs(False)

    async def _watch(self):
        last_error = None
        next_liveness = 0.0
        state = "unknown"
        while True:
            try:
                now = time.monotonic()
                if now >= next_liveness:
                    next_liveness = now + _COMPOSER_WATCH_LIVENESS_S
                    state = await self.function_state()
                    if state == "gone":
                        pipe_log("[composer] Pipe function deleted; watcher stops")
                        return
                if state != "inactive":
                    await self.tick()
                last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                if str(ex) != last_error:
                    last_error = str(ex)
                    pipe_log(f"[composer] watcher tick failed: {ex}")
            await asyncio.sleep(_COMPOSER_WATCH_INTERVAL_S)


_composer_known_prefixes = [_COMPOSER_DEFAULT_MODEL_PREFIX]


def _composer_note_model(model_id=None) -> list:
    """Remember the Pipe's function id and served model prefixes, so chats are
    recognised under a non-default id. Returns the known prefixes."""
    for p in _composer_model_prefixes(model_id, own_id=_composer_own_function_id()):
        if p not in _composer_known_prefixes:
            _composer_known_prefixes.append(p)
    return list(_composer_known_prefixes)


def _ensure_composer_watcher(valves_getter):
    """Start the watcher once per deploy inside Open WebUI, cancelling a
    previous deploy's. Returns the task, or None."""
    global _composer_watcher_task
    try:
        valves = valves_getter()
        enabled = getattr(valves, "COMPOSER_STATUS_BUTTON", True) or getattr(valves, "NATIVE_THREADS", False)
        if enabled and _composer_watcher_task is not None and not _composer_watcher_task.done():
            return _composer_watcher_task
        try:
            import open_webui.socket.main as _owui_socket_main
        except Exception:
            return None
        function_id = _composer_own_function_id()
        slot = _composer_watch_slot(function_id)
        stale = getattr(_owui_socket_main, slot, None)
        # A disabled reload has no local task but still owns the previous
        # module's slot. Retire it before returning, including on hot disable.
        if stale is not None and (not enabled or stale is not _composer_watcher_task):
            try:
                stale.cancel()
            except Exception:
                pass
        if not enabled:
            if stale is not None:
                delattr(_owui_socket_main, slot)
            _composer_watcher_task = None
            _track_chat_tabs(False)
            return None
        _composer_note_model()
        watcher = _ComposerWatcher(valves_getter, lambda: list(_composer_known_prefixes),
                                   function_id=function_id)
        _composer_watcher_task = asyncio.get_running_loop().create_task(watcher.run())
        setattr(_owui_socket_main, slot, _composer_watcher_task)
        return _composer_watcher_task
    except Exception as ex:
        pipe_log(f"[composer] could not start the watcher: {ex}")
        return None
