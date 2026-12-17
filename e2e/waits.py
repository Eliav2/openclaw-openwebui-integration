"""Wait conditions of the browser E2E tests that a unit test checks (tests/test_gateway_down_wait_unit.py).

Plain strings, no Playwright: the unit job collects e2e/ without it. Each is the body of a
predicate over `r`, the reply's {id, text, done} (see `_reply_js` in test_browser_flows.py).
"""

# The reply of a message kept while the Gateway was down, once the Gateway is back. The waiting
# bubble is already `done` and the answer reaches it as two earlier writes, the answer alone and
# the answer after the usage line, before the final write that carries the "Sent at" note first.
# Waiting for `done` and the answer alone passes at the first of those, and the "Sent at" assertion
# that follows reads the bubble before the note is in it (ELI-504; failed in CI four times).
KEPT_ANSWER_WITH_NOTE = "r.done && r.text.includes('BROWSER_KEPT') && r.text.includes('Sent at')"

# What the old test waited for.
KEPT_ANSWER_ALONE = "r.done && r.text.includes('BROWSER_KEPT')"
