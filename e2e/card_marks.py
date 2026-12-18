"""What a tool card draws for failed and done, by Open WebUI's version (no Playwright: the unit job loads it;
tests/test_card_marks_unit.py).

Before 0.14.1 a card has a status icon in front of its label: a red `.text-red-500` X when it failed, a green
`.text-emerald-500` check when done. From 0.14.1 (ToolCallDisplay.svelte) there is no status icon in front: a failed or denied
card ends its label row with a plain XMark svg (no colour class), a done card draws nothing. Each version has its own mark and
only its own counts, so a 0.14.0 card that lost its red class is not read as failed because it has an X path, and the other way.
"""

import json

STATUS_ICONS_DROPPED = (0, 14, 1)
RED_ICON = ".text-red-500"
GREEN_ICON = ".text-emerald-500"
X_PATH = "path[d^='M6.28 5.22']"


def failed_mark(version: tuple) -> str:
    """The selector of a failed card's mark, inside the card."""
    return X_PATH if version >= STATUS_ICONS_DROPPED else RED_ICON


def js_literal(text: str) -> str:
    """`text` as a JavaScript string literal: the one way a mark reaches page JS (record_texts.py uses it too). Never a Python
    repr: a selector has quotes of its own, and repr writes a non-printable character as \\U..., which JS reads as the letter U."""
    return json.dumps(text)


def card_icons_js(version: tuple, failed: str | None = None, green: str | None = None) -> str:
    """A page function: for each tool card of the first reply, 'red' (failed), 'green' (done, drawn) or null.
    `failed` and `green` replace the version's marks (a test passes marks with quotes in them)."""
    failed = failed_mark(version) if failed is None else failed
    done = "null" if version >= STATUS_ICONS_DROPPED else f"b.querySelector({js_literal(green or GREEN_ICON)}) ? 'green' : null"
    return ("() => [...[...document.querySelectorAll('.chat-assistant')][0].querySelectorAll('[role=button]')]"
            f".map(b => b.querySelector({js_literal(failed)}) ? 'red' : {done})")


def expected_icons(version: tuple) -> list:
    """What E2E_CARDS' failed card and its done card draw once done."""
    return ["red", None] if version >= STATUS_ICONS_DROPPED else ["red", "green"]
