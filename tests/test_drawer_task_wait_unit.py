"""The "Show all" drawer test waits for the whole task, not for the label (e2e/drawer_waits.py).

Measured in a failing run on main: the box held 298 characters in 5 lines (scrollHeight == clientHeight == 160, inline max-height 40vh,
label "Show less", still attached): the spawn card's preview of the task, not the 121-line task.
"""

import importlib.util
import json
import os
import shutil
import subprocess

import pytest

E2E = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "e2e")


def _load(name):
    spec = importlib.util.spec_from_file_location("e2e_" + name, os.path.join(E2E, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


drawer_waits, fake_llm = _load("drawer_waits"), _load("fake_llm")
TASK = fake_llm.LONG_SPAWN_TASK
PREVIEW = TASK[:298]   # the spawn card's preview: the first lines, at most 300 characters (gateway.py SPAWN_TASK_CHARS)
LAST = TASK.splitlines()[-1]

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node not installed")

HARNESS = """
const [js, texts] = JSON.parse(process.argv[1]);
const check = eval(js);
console.log(JSON.stringify(texts.map((t) => {
  global.document = { querySelector: () => (t === null ? null : { textContent: t }) };
  return check();
})));
"""


def _holds(js, texts):
    out = subprocess.run(["node", "-e", HARNESS, json.dumps([js, texts])], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_the_preview_is_not_the_task_and_the_task_is():
    assert len(PREVIEW) == 298 and PREVIEW.count("\n") == 4 and LAST not in PREVIEW
    assert _holds(drawer_waits.task_whole_js(LAST), [None, PREVIEW, TASK]) == [False, False, True]


def test_the_old_wait_on_the_label_alone_holds_while_the_box_has_only_the_preview():
    # What the test waited for: the label "Show less", which "Show all" sets at once, for the preview too.
    labels = [{"label": "Show less", "text": PREVIEW}, {"label": "Show less", "text": TASK}]
    assert [m["label"] == "Show less" for m in labels] == [True, True]   # true at the preview: the read that failed
    assert _holds(drawer_waits.task_whole_js(LAST), [m["text"] for m in labels]) == [False, True]


def test_a_last_line_with_quotes_reaches_the_page_unchanged():
    odd = "Step 'x' \"y\" \\z"
    assert _holds(drawer_waits.task_whole_js(odd), ["a", "b " + odd + " c"]) == [False, True]
