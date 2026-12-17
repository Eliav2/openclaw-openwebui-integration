"""What a tool card draws for failed and done, by Open WebUI's version (no Playwright: the unit job loads it;
tests/test_card_marks_unit.py).

Before 0.14.1 a card has a status icon in front of its label: a red `.text-red-500` X when it failed, a green
`.text-emerald-500` check when done. From 0.14.1 (ToolCallDisplay.svelte) there is no status icon in front: a failed or denied
card ends its label row with a plain XMark svg (no colour class), a done card draws nothing. Each version has its own mark and
only its own counts, so a 0.14.0 card that lost its red class is not read as failed because it has an X path, and the other way.
"""

STATUS_ICONS_DROPPED = (0, 14, 1)
RED_ICON = ".text-red-500"
GREEN_ICON = ".text-emerald-500"
X_PATH = "path[d^='M6.28 5.22']"


def failed_mark(version: tuple) -> str:
    """The selector of a failed card's mark, inside the card."""
    return X_PATH if version >= STATUS_ICONS_DROPPED else RED_ICON


def card_icons_js(version: tuple) -> str:
    """A page function: for each tool card of the first reply, 'red' (failed), 'green' (done, drawn) or null."""
    green = "null" if version >= STATUS_ICONS_DROPPED else f"b.querySelector({GREEN_ICON!r}) ? 'green' : null"
    return ("() => [...[...document.querySelectorAll('.chat-assistant')][0].querySelectorAll('[role=button]')]"
            f".map(b => b.querySelector({failed_mark(version)!r}) ? 'red' : {green})")


def expected_icons(version: tuple) -> list:
    """What E2E_CARDS' failed card and its done card draw once done."""
    return ["red", None] if version >= STATUS_ICONS_DROPPED else ["red", "green"]
