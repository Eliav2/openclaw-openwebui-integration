"""A tool card's failed and done marks are read per Open WebUI version (e2e/card_marks.py), each version only by its own mark:
a 0.14.0 card that lost its red class is not read as failed because an X path is in it (the 0.14.1 mark), and a 0.14.1 card is
not read from a red class."""

import importlib.util
import json
import os
import shutil
import subprocess

import pytest

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "e2e", "card_marks.py")
_spec = importlib.util.spec_from_file_location("e2e_card_marks", _PATH)
card_marks = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(card_marks)

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node not installed")

V0140, V0141 = (0, 14, 0), (0, 14, 1)
X = "M6.28 5.22a.75.75 0 00-1.06 1.06"
# A card is the list of marks inside it: {"cls": class names, "d": a path's `d`}.
RED, GREEN, XMARK = {"cls": ["text-red-500"]}, {"cls": ["text-emerald-500"]}, {"d": X}
HARNESS = """
const [js, cards] = JSON.parse(process.argv[1]);
// querySelector for the simple selectors card_marks uses: `.class` and `path[d^='prefix']`.
const has = (card, sel) => card.some((m) => sel.includes('path[d^=')
  ? m.d && m.d.startsWith(sel.match(/\\^='([^']+)'/)[1]) : (m.cls || []).includes(sel.slice(1)));
const buttons = cards.map((card) => ({ querySelector: (sel) => (has(card, sel) ? {} : null) }));
global.document = { querySelectorAll: () => [{ querySelectorAll: () => buttons }] };
console.log(JSON.stringify(eval(js)()));
"""


def _icons(version, cards):
    js = card_marks.card_icons_js(version)
    out = subprocess.run(["node", "-e", HARNESS, json.dumps([js, cards])], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_a_0_14_0_failed_card_is_red_by_its_red_class_and_a_done_one_green():
    assert _icons(V0140, [[RED], [GREEN]]) == card_marks.expected_icons(V0140) == ["red", "green"]


def test_a_0_14_0_failed_card_that_lost_its_red_class_is_not_read_as_failed_by_an_x_path():
    assert _icons(V0140, [[XMARK], [GREEN]]) == [None, "green"]


def test_a_0_14_1_failed_card_is_the_x_path_and_a_done_card_nothing():
    assert _icons(V0141, [[XMARK], []]) == card_marks.expected_icons(V0141) == ["red", None]


def test_a_0_14_1_card_with_a_red_class_but_no_x_path_is_not_failed():
    assert _icons(V0141, [[RED], []]) == [None, None]


def test_the_failed_mark_of_each_version_is_its_own():
    assert card_marks.failed_mark(V0140) == ".text-red-500" and "text-red-500" not in card_marks.failed_mark(V0141)


# The recorder script is an init script: a syntax error in it silently drops every recording (__seenBy, __cardsBy, ...), so
# each version's script is parsed, and a splice of the mark into a quoted string (e5be780) is shown to fail the parse.
def _recorder():
    import sys
    e2e = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "e2e")
    sys.path.insert(0, e2e)
    try:
        spec = importlib.util.spec_from_file_location("e2e_record_texts", os.path.join(e2e, "record_texts.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(e2e)
    return mod


def _parses(script):
    out = subprocess.run(["node", "-e", "new Function(process.argv[1])", script], capture_output=True, text=True, timeout=30)
    return out.returncode == 0, out.stderr


@pytest.mark.parametrize("version", [V0140, V0141])
def test_the_recorder_script_parses_for_each_version_and_carries_its_failed_mark(version):
    script = _recorder().record_texts(version)
    ok, err = _parses(script)
    assert ok, err
    assert json.dumps(card_marks.failed_mark(version)) in script and "__FAILED_MARK__" not in script


def test_splicing_the_mark_into_a_single_quoted_string_does_not_parse_on_0_14_1():
    rec = _recorder()
    spliced = rec._TEMPLATE.replace("' + __FAILED_MARK__", " __FAILED_MARK__'").replace("__FAILED_MARK__", card_marks.failed_mark(V0141))
    assert not _parses(spliced)[0]


# A mark with ', " and a backslash, and an astral non-printable character (U+E0001): Python's repr writes that one as \\U000e0001,
# which JS reads as the letter U, so a repr-built script looks for another selector.
ODD = "a'b\"c\\d\U000e0001"
ODD_JS = """
const [js, odd] = JSON.parse(process.argv[1]);
const buttons = [{ querySelector: (sel) => (sel === odd.failed || sel === odd.green ? {} : null) },
                 { querySelector: (sel) => (sel === odd.green ? {} : null) }];
global.document = { querySelectorAll: () => [{ querySelectorAll: () => buttons }] };
console.log(JSON.stringify(eval(js)()));
"""


@pytest.mark.parametrize("version, want", [(V0140, ["red", "green"]), (V0141, ["red", None])])
def test_card_icons_js_reaches_a_mark_with_quotes_a_backslash_and_an_astral_character_unchanged(version, want):
    js = card_marks.card_icons_js(version, failed=ODD, green=ODD + "g")
    out = subprocess.run(["node", "-e", ODD_JS, json.dumps([js, {"failed": ODD, "green": ODD + "g"}])],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == want


def test_no_mark_reaches_js_through_a_python_repr():
    src = open(_PATH, encoding="utf-8").read() + open(_PATH.replace("card_marks", "record_texts"), encoding="utf-8").read()
    assert "!r}" not in src
