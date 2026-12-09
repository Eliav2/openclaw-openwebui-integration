# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built artifacts directly.
# Source of truth: src/openclaw_pipe_pkg/<module>.py + build.py
# ------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Open WebUI's registry of what runs in a chat: each chat request, and each
# turn writer's hold. Open WebUI 0.14.0 renamed it from tasks to runs: the
# module (`open_webui.tasks` became `open_webui.runs`), its functions and
# local dict, the request's `__metadata__` key and the message `meta` key
# (`task_id` became `run_id`). These resolve whichever this Open WebUI has.

OWUI_RUNS_MODULE = "open_webui.runs"  # 0.14.0 and later
OWUI_TASKS_MODULE = "open_webui.tasks"  # up to 0.13.5
# The id of a chat request in `__metadata__` and in its message's `meta`.
OWUI_RUN_ID_KEY = "run_id"
OWUI_TASK_ID_KEY = "task_id"
# `stop_run(redis, run_id)` / `stop_task(redis, task_id)`, the only stop shape used.
_OWUI_STOP_PARAMS = (["redis", OWUI_RUN_ID_KEY], ["redis", OWUI_TASK_ID_KEY])


def _owui_runs_module(load: bool = True):
    """Open WebUI's runs module, or None. Without `load`, only one already imported."""
    for name in (OWUI_RUNS_MODULE, OWUI_TASKS_MODULE):
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    if not load:
        return None
    import importlib
    for name in (OWUI_RUNS_MODULE, OWUI_TASKS_MODULE):
        try:
            return importlib.import_module(name)
        except ImportError:
            continue
    return None


def _owui_runs_module_or_raise():
    mod = _owui_runs_module()
    if mod is None:
        raise ImportError(f"no {OWUI_RUNS_MODULE} or {OWUI_TASKS_MODULE}")
    return mod


def _owui_runs_attr(mod, runs_name: str, tasks_name: str):
    """`runs_name` on 0.14.0's module, else `tasks_name` (the 0.13 name)."""
    value = getattr(mod, runs_name, None)
    return value if value is not None else getattr(mod, tasks_name)


def _owui_local_runs(load: bool = True) -> dict:
    """This worker's running requests by id (`runs`, before 0.14.0 `tasks`); {} when unknown."""
    mod = _owui_runs_module(load)
    if mod is None:
        return {}
    for name in ("runs", "tasks"):
        registry = getattr(mod, name, None)
        if registry is not None:
            return registry  # the live dict, empty or not: a run added later shows in it
    return {}


async def _owui_run_ids_by_chat(redis, chat_id: str) -> list:
    """Ids of the requests Open WebUI runs in `chat_id`. ImportError without the module."""
    mod = _owui_runs_module_or_raise()
    return await _owui_runs_attr(mod, "list_run_ids_by_item_id", "list_task_ids_by_item_id")(redis, chat_id)


async def _owui_create_run(redis, coroutine, chat_id: str):
    """Run `coroutine` as Open WebUI's run of `chat_id`: (its id, its asyncio task)."""
    mod = _owui_runs_module_or_raise()
    return await _owui_runs_attr(mod, "create_run", "create_task")(redis, coroutine, id=chat_id)


def _owui_stop_run_fn(mod):
    """Open WebUI's per-run Stop (`stop_run`, before 0.14.0 `stop_task`), or None
    when missing or not `(redis, id)` async."""
    import inspect
    fn = getattr(mod, "stop_run", None) or getattr(mod, "stop_task", None)
    try:
        params = list(inspect.signature(fn).parameters) if fn is not None else []
    except (TypeError, ValueError):
        params = []
    return fn if params in _OWUI_STOP_PARAMS and inspect.iscoroutinefunction(fn) else None


def _owui_request_run_id(meta: dict | None) -> str | None:
    """A request's run id from its `__metadata__`, or a message's from its `meta`."""
    meta = meta or {}
    return meta.get(OWUI_RUN_ID_KEY) or meta.get(OWUI_TASK_ID_KEY)


def _owui_run_meta_key() -> str:
    """The message `meta` key Open WebUI reads a message's run id from."""
    mod = _owui_runs_module()
    return OWUI_TASK_ID_KEY if getattr(mod, "__name__", None) == OWUI_TASKS_MODULE else OWUI_RUN_ID_KEY
