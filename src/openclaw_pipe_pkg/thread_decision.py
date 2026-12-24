# Native task state and reply projection. No I/O or persisted mutations.
_THREAD_DISCONNECTED = "thread_disconnected"
_THREAD_STOPPED = "thread_stopped"
_THREAD_STOPPING = "thread_stopping"
_THREAD_GAP_STOP = "thread_gap_stop"
_THREAD_DONE = "thread_done"
_THREAD_LOST = "lost"
_THREAD_UNKNOWN = "missing"
_THREAD_GONE = "gone"
_THREAD_INTERIM = "interim"
_THREAD_INTERRUPTED = "interrupted"
_THREAD_NEED_OWNER = "owner"
_THREAD_RESUME_TOOLS = {"restart", "exec"}
_THREAD_LAST_RUN = "lastRunId"
_THREAD_INTERNAL = "internal_system"
_THREAD_NEED_RESTART = "restart"
_THREAD_REPLACEABLE = ("thread_lost", "thread_unknown", "thread_gone", "thread_interim", _THREAD_STOPPED, _THREAD_STOPPING, "thread_stop_uncertain")
_THREAD_ENDED = {_THREAD_GONE, _THREAD_LOST, _THREAD_UNKNOWN, "done", "completed", "failed", "error", "timeout", "killed", "cancelled", "aborted"}
_THREAD_REASON = {_THREAD_GONE: "thread_gone", _THREAD_LOST: "thread_lost", _THREAD_UNKNOWN: "thread_unknown", "failed": "thread_failed", "error": "thread_failed", "timeout": "thread_timeout",
                  "killed": _THREAD_STOPPED, "cancelled": _THREAD_STOPPED, "aborted": _THREAD_STOPPED}


def _thread_reply_history(messages, chat, spawn):
    """A person owns one turn, not the rest of the session. Keep subsequent wakes."""
    task = []
    question = False
    owners = {}
    for message in messages:
        run = _history_user_run_id(message)
        if run:
            question = run != spawn and _person_run(chat, run)
            owners[run] = question
        # A delayed closer can be committed after another question. Its ID
        # overrides position for that answer only, not for the next turn.
        person = question
        if isinstance(message, dict) and message.get("role") == _ASSISTANT_ROLE:
            # chat.history omits the internal wake prompt but keeps the
            # assistant's runId, including on the completion marker.
            meta = message.get("__openclaw")
            own = meta.get("runId") if isinstance(meta, dict) else None
            if isinstance(own, str) and own:
                person = owners.get(own, _person_run(chat, own))
            for key in _idempotency_keys(message):
                identity = key.removeprefix("cli-assistant:")
                if identity in owners:
                    person = owners[identity]
                    break
        if not person:
            task.append(message)
    return task


def _thread_steered_text(history, question, lang):
    """Select only the answer to this exact send, not earlier output of its host."""
    target = None
    answer = []
    for message in history:
        if not isinstance(message, dict):
            continue
        meta = message.get("__openclaw") or {}
        if message.get("role") == _USER_ROLE:
            if target:
                break
            if _history_user_run_id(message) == question:
                target = meta.get("steerTargetRunId")
        elif target and meta.get("runId") == target:
            answer.append(message)
    return _history_renderer(answer, lang).text if answer else ""


_THREAD_PAUSED = "paused"


def _thread_paused(row):
    return bool(row.get("subagentRunState") == _THREAD_PAUSED or row.get("yieldWaitReasons")
                or row.get("waitingForBackgroundProcess")
                or (row.get("hasActiveSubagentRun") and not row.get("hasActiveRun")))


def _thread_yielded(messages):
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        if message.get("role") == _THREAD_TOOL_RESULT:
            return _yield_acknowledgment(message.get("toolName") or "",
                                          _tool_result_text(message.get("content")),
                                          bool(message.get("isError"))) is not None
        if message.get("role") == _ASSISTANT_ROLE:
            return _ends_with_accepted_yield(message)
    return False


_THREAD_UNAVAILABLE = "thread_unavailable"
_THREAD_UNREAD = "thread_unread"
_THREAD_UNCONFIRMED = "thread_stop_uncertain"
_THREAD_LOST_TEXT = "thread_lost"
_THREAD_UNKNOWN_TEXT = "thread_unknown"
_THREAD_NEED_HISTORY = "history"
_THREAD_NEED_GUARD = "descendants"
_THREAD_NEED_ROW = "state"
_THREAD_NEED_SWEEP = "sweep"
_THREAD_ACTIVE = "running"
_THREAD_PAUSE = "waiting"
_THREAD_NEED = "pending"
_THREAD_NO_HISTORY = object()


@dataclass(frozen=True)
class _ThreadDecision:
    """Only an outcome may be posted. Missing evidence is never a label."""
    state: str
    outcome: str | None = None
    reason: str | None = None
    need: str | None = None
    messages: tuple = ()
    active: bool = False
    silent: bool = False

    @property
    def stopped(self):
        return self.reason == _THREAD_STOPPED

    @property
    def provisional(self):
        return self.outcome == _THREAD_LOST

    @property
    def settle(self):
        return self.outcome is not None and not self.active


def _thread_prior_result(entries, chat, people):
    # Admission is not execution. Only a terminal assistant entry, never a
    # submitted user turn, proves an otherwise overwritten task result.
    for m in reversed(entries or []):
        if not isinstance(m, dict) or m.get("role") != _ASSISTANT_ROLE:
            continue
        run = (m.get("__openclaw") or {}).get("runId")
        if not run or run in people or _person_run(chat, run):
            continue
        if _ends_with_accepted_yield(m):
            break
        return {"stop": "done", "error": "failed"}.get(m.get("stopReason"))


def _thread_decide(row, *, listed=None, adopted=False, later=False, spawn=None,
                   chat=None, children=False, guarded=None, history=_THREAD_NO_HISTORY,
                   streamed=False, stopping=False, absent=False, recorded=False, session=None, evidence=None, previous=None, resumed=None, people=None):
    """Pure: project verified Gateway facts into a task state and required next read.

    A saved outcome or a bare row can be projected without fetching history.
    Supplying a chat requests the reply decision, including transcript ownership.
    """
    listed = listed or {}
    status = row.get("status")
    active = bool(listed.get("hasActiveRun") or row.get("hasActiveRun"))
    paused = _thread_paused(row) or _thread_paused(listed)
    if adopted:
        status = listed.get("status")
        active = active or status in ("running", "queued")
    if active or paused:
        return _ThreadDecision(_THREAD_STOPPING if stopping else _THREAD_PAUSE if paused else _THREAD_ACTIVE,
                               active=True, silent=bool(stopping and active and not paused
                                                        and not listed.get("activeRunIds")))
    if chat and not recorded and (session or _THREAD_LAST_RUN in row) and status not in (_THREAD_LOST, _THREAD_UNKNOWN, _THREAD_GONE):
        run = row.get("lastRunId")
        if (run and (run in (people or {}) or _person_run(chat, run))) or (not run and people):
            before = next(reversed(people.values()), None) if people else None
            status = before or _thread_prior_result(evidence, chat, people or {})
            if not status:
                return _ThreadDecision(previous or _THREAD_NEED, need=_THREAD_NEED_OWNER)
            return _thread_decide({"status": status}, recorded=True)
    # 12.16 reports killed/historical before it admits a restart resume.
    # Even endedAt and both inactive flags together do not prove a Stop.
    if status == _THREAD_INTERRUPTED or (_THREAD_REASON.get(status) == _THREAD_STOPPED and not (stopping or recorded)):
        return _ThreadDecision(_THREAD_NEED, need=_THREAD_NEED_RESTART,
                               reason=_THREAD_UNCONFIRMED if stopping else None)
    if recorded and status in (_THREAD_INTERIM, _THREAD_STOPPING, _THREAD_UNCONFIRMED):
        return _ThreadDecision(_THREAD_NEED, reason="thread_interim" if status == _THREAD_INTERIM else status,
                               need=_THREAD_NEED_RESTART)
    if adopted:
        if status not in _THREAD_ENDED:
            return _ThreadDecision(_THREAD_NEED, need=_THREAD_NEED_ROW)
    if status not in _THREAD_ENDED:
        return _ThreadDecision(_THREAD_NEED, need=_THREAD_NEED_ROW)
    reason = _THREAD_REASON.get(status)
    state = reason or _THREAD_DONE
    if chat is None:
        return _ThreadDecision(state, status, reason)
    if reason == _THREAD_STOPPED and guarded is False:
        return _ThreadDecision(_THREAD_STOPPING, need=_THREAD_NEED_GUARD)
    if children:
        return _ThreadDecision(_THREAD_PAUSE, need=_THREAD_NEED_GUARD)
    if status == _THREAD_LOST:
        return (_ThreadDecision(state, status, reason) if absent else
                _ThreadDecision(_THREAD_NEED, need=_THREAD_NEED_SWEEP))
    if adopted:
        return _ThreadDecision(state, status, state)
    if history is _THREAD_NO_HISTORY:
        return _ThreadDecision(_THREAD_NEED, need=_THREAD_NEED_HISTORY)
    if not isinstance(history, list):
        return _ThreadDecision(state, status, reason or _THREAD_UNREAD)
    messages = _thread_reply_history(history, chat, spawn)
    if not reason and (_thread_yielded(messages) or not (messages or streamed)):
        if absent:
            return _ThreadDecision(_THREAD_LOST_TEXT, _THREAD_LOST, _THREAD_LOST_TEXT)
        return _ThreadDecision(_THREAD_NEED, need=_THREAD_NEED_SWEEP)
    return _ThreadDecision(state, status, reason, messages=tuple(messages))


def _thread_render_decision(decision, renderer, lang):
    """Render only selected messages; keep a fuller live stream on truncation."""
    if not decision.messages:
        return renderer, decision.reason
    cut = any((m.get("__openclaw") or {}).get("truncated") for m in decision.messages if isinstance(m, dict))
    complete = _history_renderer(list(decision.messages), lang)
    if not cut and len(complete.text) >= len(renderer.text) and (complete.text or complete.output):
        renderer = complete
    elif cut and not renderer.text and not decision.reason:
        return renderer, _THREAD_UNREAD
    return renderer, decision.reason


def _thread_output(renderer, done, reason, lang):
    data = dict(content=renderer.text, output=list(renderer.output), done=done, openclaw_thread_notice=None, error=None)
    if done and not reason and not renderer.text.strip() and not renderer.output:
        reason = "thread_empty"
    if reason:
        text = ui_text(reason, lang)
        data["content"] = (renderer.text + "\n\n" + text).strip()
        if done and reason != _THREAD_DONE:
            data["error"] = {"content": text}
        else:
            if not done:
                data["openclaw_thread_notice"] = text
            # Open WebUI renders structured output instead of content for tool replies.
            if data["output"]:
                data["output"].append({**_turn_note_item(text), "id": _NOTE_ITEM_PREFIX + "thread_notice"})
    return data


def _thread_revisit(row, previous=_THREAD_LOST, chat=None, spawn=None, session=None):
    if previous != _THREAD_LOST:
        # A new user turn is not a resumption of the spawn. A stopped or
        # unavailable task needs a real new outcome, not its old row again.
        run = row.get("lastRunId") or ""
        if chat and _person_run(chat, run):
            return False
        decision = _thread_decide(row, chat=chat, spawn=spawn, session=session, history=[], streamed=True)
        return decision.settle and decision.outcome not in (_THREAD_UNKNOWN, _THREAD_LOST)

    return not _thread_paused(row) and bool(row.get("hasActiveRun") or row.get("endedAt") or row.get("lastRunId"))
