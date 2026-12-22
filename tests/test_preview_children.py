"""Direct-child list contract in the isolated preview."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from e2e import stock_ui


def read(current, indexed=None):
    conn = AsyncMock()
    if isinstance(current, Exception):
        conn.send_request.side_effect = current
    else:
        conn.send_request.return_value = {"sessions": current}
    action = Mock()
    action._subagent_children.return_value = indexed or {}
    action._subagent_tasks.return_value = {}
    action._is_child_of.side_effect = lambda row, key: row.get("spawnedBy") == key
    action._subagent_started.side_effect = lambda row: row.get("startedAt", 0)
    action._subagent_row.side_effect = lambda row, task: row
    value = asyncio.run(stock_ui.preview_children(conn, "branch", vars_for(action)))
    conn.send_request.assert_awaited_once()
    assert conn.send_request.call_args.args[1]["spawnedBy"] == "branch"
    return value


def vars_for(action):
    return {key: getattr(action, key) for key in ("_subagent_children", "_subagent_tasks",
            "_is_child_of", "_subagent_started", "_subagent_row")}


def row(key, status, started=0):
    return {"key": key, "spawnedBy": "branch", "status": status, "startedAt": started}


def test_first_level_only_latest_wins():
    live = row("a", "running", 2)
    failed = row("b", "failed", 1)
    gone = dict(row("c", "done"), gone=True)
    assert read([live, failed, dict(row("other", "done"), spawnedBy="a")],
                {"a": row("a", "queued"), "c": gone}) == {"rows": [live, failed, gone]}


def test_empty():
    assert read([]) == {"rows": []}


@pytest.mark.parametrize("cached", [True, False])
def test_error_is_not_empty(cached):
    saved = row("a", "done")
    result = read(TimeoutError("internal"), {"a": saved} if cached else {})
    assert result == {"rows": [saved] if cached else [], "error": "Could not load child sessions."}
