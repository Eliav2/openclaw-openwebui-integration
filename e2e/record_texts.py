"""The recorder script of the browser E2E tests (no Playwright: tests/test_card_marks_unit.py parses it for each version).

It runs in the page on every load: every distinct text each reply shows, the tool cards of each reply and its failed count, the
Status dialog's and the drawer's texts. The failed mark is a selector that differs by Open WebUI version (card_marks.py) and is
put in as a JSON string literal: a selector has quotes of its own, so it is never spliced into a quoted JS string.
"""

import card_marks

_TEMPLATE = """(() => {
  window.__seenBy = {};
  window.__cardsBy = {};
  window.__dialog = [];
  window.__drawer = [];
  const add = (list, v) => { if (v && list[list.length - 1] !== v) list.push(v); };
  const push = () => {
    for (const a of document.querySelectorAll('.chat-assistant')) {
      const m = a.closest('[id^="message-"]');
      const t = a.innerText.trim();
      if (!m || !t) continue;
      add(window.__seenBy[m.id] = window.__seenBy[m.id] || [], t);
      const rows = [...a.querySelectorAll('[role=button]')].map(b => b.innerText.trim());
      if (rows.length) add(window.__cardsBy[m.id] = window.__cardsBy[m.id] || [], JSON.stringify(
        {rows, running: a.querySelectorAll('[role=button] .shimmer').length,
         failed: a.querySelectorAll('[role=button] ' + __FAILED_MARK__).length, text: t}));
    }
    const d = document.querySelector('[data-testid=openclaw-status-modal-root]');
    add(window.__dialog, d && d.innerText.trim());
    const r = document.querySelector('[data-testid=openclaw-drawer-root]');
    const chip = document.getElementById('openclaw-drawer-chip');
    const stream = document.getElementById('openclaw-drawer-stream');
    add(window.__drawer, r && JSON.stringify({chip: chip ? chip.textContent.trim() : null,
                                              stream: stream ? stream.innerText.trim() : ''}));
  };
  new MutationObserver(push).observe(document, {subtree: true, childList: true, characterData: true});
})();"""


def record_texts(version: tuple) -> str:
    """The init script for an Open WebUI of `version`."""
    return _TEMPLATE.replace("__FAILED_MARK__", card_marks.js_literal(card_marks.failed_mark(version)))
