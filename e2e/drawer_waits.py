"""The wait of the sub-agent drawer's "Show all" test (tests/test_drawer_task_wait_unit.py). No Playwright: the unit job loads it.

The drawer first shows a sub-agent's task as the spawn card's preview (the first lines, at most SPAWN_TASK_CHARS = 300 characters,
gateway.py), and the whole task replaces it once the run's own text arrives. "Show all" is there for the preview as well, so a test that
waits for the label "Show less" can read the box while it still holds the preview: 298 characters, 5 lines, which is shorter than the
40vh box, and "task text does not scroll" fails. It waits for the task's last line instead.
"""

import json

TASK_BOX = "document.querySelector('#openclaw-drawer-task [data-openclaw-block-text]')"


def task_whole_js(last_line: str) -> str:
    """A page predicate: the drawer's task box holds the task up to its last line (the task, not its preview)."""
    return f"() => {{ const box = {TASK_BOX}; return !!box && box.textContent.includes({json.dumps(last_line)}); }}"
