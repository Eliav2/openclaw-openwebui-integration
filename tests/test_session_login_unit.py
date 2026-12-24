"""A browser the suite signs in must hold a real Open WebUI session, not just a token written into its storage: from 0.14.2 the page
trades a stored token for a session cookie on load, finds none, and drops the token, so the page lands on /auth and `#chat-input`
never shows (E2E on open-webui:latest, run 50356233999). A token whose account the suite knows signs in through the form instead;
a token it knows nothing about keeps the old storage injection."""
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_capture():
    """capture.py without Playwright, which unit runs do not install."""
    fake = types.ModuleType("playwright.sync_api")
    fake.Page, fake.sync_playwright = object, None
    with mock.patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"), "playwright.sync_api": fake}):
        sys.path.insert(0, os.path.join(ROOT, "scripts", "screenshots"))
        try:
            sys.modules.pop("capture", None)
            import capture
        finally:
            sys.path.pop(0)
    return capture


capture = load_capture()


class FakeLocator:
    def __init__(self, page, selector):
        self.page, self.selector = page, selector

    @property
    def first(self):
        return self

    def fill(self, value):
        self.page.calls.append(("fill", self.selector, value))

    def click(self, **_):
        self.page.calls.append(("click", self.selector))


class FakePage:
    def __init__(self):
        self.calls = []

    def goto(self, url, **_):
        self.calls.append(("goto", url))

    def locator(self, selector):
        return FakeLocator(self, selector)

    def wait_for_url(self, predicate, **_):
        self.calls.append(("wait_for_url", predicate("http://x/") and not predicate("http://x/auth")))

    def close(self):
        self.calls.append(("close",))

    def wait_for_selector(self, selector, **_):
        self.calls.append(("wait_for_selector", selector))

    def keyboard_press(self, *_):
        pass

    @property
    def keyboard(self):
        return types.SimpleNamespace(press=lambda *_: None)

    def get_by_role(self, *_, **__):
        return types.SimpleNamespace(count=lambda: 0)


class FakeContext:
    def __init__(self, page):
        self.page = page

    def new_page(self):
        return self.page


class FakeBrowser:
    def __init__(self):
        self.page = FakePage()
        self.kwargs = None

    def new_context(self, **kwargs):
        self.kwargs = kwargs
        return FakeContext(self.page)


def stored_names(browser):
    state = browser.kwargs["storage_state"]
    return [e["name"] for o in state["origins"] for e in o["localStorage"]]


class SessionLoginTests(unittest.TestCase):

    def setUp(self):
        capture.LOGINS.clear()
        self.addCleanup(capture.LOGINS.clear)

    def test_a_known_account_signs_in_through_the_form_and_its_token_is_not_written_to_storage(self):
        capture.remember_login("tok", "a@e2e.invalid", "pw1")
        browser = FakeBrowser()
        capture.signed_in_page(browser, "tok", capture.DESKTOP)
        self.assertNotIn("token", stored_names(browser))
        self.assertIn("theme", stored_names(browser))
        calls = browser.page.calls
        self.assertIn(("goto", capture.BASE + "/auth"), calls)
        self.assertIn(("fill", "#email", "a@e2e.invalid"), calls)
        self.assertTrue(any(c[0] == "fill" and c[2] == "pw1" for c in calls))
        # the form is submitted before the app is opened
        self.assertLess(calls.index(("goto", capture.BASE + "/auth")), calls.index(("goto", capture.BASE + "/")))

    def test_an_unknown_token_is_still_written_to_storage(self):
        browser = FakeBrowser()
        capture.signed_in_page(browser, "tok", capture.DESKTOP)
        self.assertIn("token", stored_names(browser))
        self.assertNotIn(("goto", capture.BASE + "/auth"), browser.page.calls)

    def test_the_locale_is_kept_for_a_form_login(self):
        capture.remember_login("tok", "a@e2e.invalid", "pw1")
        browser = FakeBrowser()
        capture.signed_in_page(browser, "tok", capture.PHONE, ui_locale="he-IL")
        self.assertIn("locale", stored_names(browser))
        self.assertEqual(browser.kwargs["locale"], "he-IL")


class SessionLoadsTests(unittest.TestCase):
    """Open WebUI 0.14.3 refuses a session's 31st page load in two clock minutes and the page lands on /auth (ELI-728)."""

    def setUp(self):
        capture.LOGINS.clear()
        self.addCleanup(capture.LOGINS.clear)
        capture.remember_login("tok", "a@e2e.invalid", "pw1")
        self.page = FakePage()
        self.listeners = []
        self.page.context = types.SimpleNamespace(
            on=lambda event, fn: self.listeners.append((event, fn)),
            clear_cookies=lambda: self.page.calls.append(("clear_cookies",)))
        self.loads = capture.SessionLoads(self.page.context)

    def load(self, times, path=capture.SESSION_REFRESH_PATH):
        [(event, seen)] = self.listeners
        self.assertEqual(event, "request")
        for _ in range(times):
            seen(types.SimpleNamespace(url=capture.BASE + path))

    def test_the_session_is_kept_while_more_than_half_of_its_loads_are_left(self):
        self.load(14)
        self.load(40, "/api/v1/chats/")
        self.loads.renew(self.page, "tok")
        self.assertEqual(self.page.calls, [])

    def test_a_session_with_half_of_its_loads_used_is_replaced_and_counted_from_zero(self):
        self.load(15)
        self.loads.renew(self.page, "tok")
        calls = self.page.calls
        self.assertLess(calls.index(("clear_cookies",)), calls.index(("goto", capture.BASE + "/auth")))
        self.assertIn(("fill", "#email", "a@e2e.invalid"), calls)
        self.assertEqual(calls[-1], ("wait_for_selector", "#chat-input"))
        before = len(calls)
        self.load(14)
        self.loads.renew(self.page, "tok")
        self.assertEqual(len(calls), before)


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.body


def http_error(code):
    import io
    # capture's own urllib.error: load_capture() drops the modules its import added, so a fresh import is another class.
    return capture.urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(b'{"detail":"401 Unauthorized"}'))


class ExpiredTokenTests(unittest.TestCase):
    """From 0.14.2 the token /signin returns is a session's access token that lives 15 minutes, shorter than a run of the suite."""

    def setUp(self):
        capture.LOGINS.clear()
        capture.FRESH.clear()
        self.addCleanup(capture.LOGINS.clear)
        self.addCleanup(capture.FRESH.clear)

    def run_api(self, answers, token="old"):
        sent = []

        def urlopen(req, timeout=None):
            sent.append((req.get_method(), req.full_url.replace(capture.BASE, ""), req.headers.get("Authorization")))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return FakeResponse(answer)

        with mock.patch.object(capture.urllib.request, "urlopen", urlopen):
            return capture.api("GET", "/api/v1/chats/c1", token=token), sent

    def test_a_401_for_a_known_account_signs_in_again_and_repeats_the_call(self):
        capture.remember_login("old", "a@e2e.invalid", "pw1")
        got, sent = self.run_api([http_error(401), b'{"token": "new"}', b'{"ok": 1}'])
        self.assertEqual(got, {"ok": 1})
        self.assertEqual([(m, p) for m, p, _ in sent], [("GET", "/api/v1/chats/c1"), ("POST", "/api/v1/auths/signin"), ("GET", "/api/v1/chats/c1")])
        self.assertEqual(sent[0][2], "Bearer old")
        self.assertEqual(sent[2][2], "Bearer new")

    def test_the_fresh_token_is_used_by_the_next_call_without_another_sign_in(self):
        capture.remember_login("old", "a@e2e.invalid", "pw1")
        self.run_api([http_error(401), b'{"token": "new"}', b'{"ok": 1}'])
        _, sent = self.run_api([b'{"ok": 2}'])
        self.assertEqual([(m, p, a) for m, p, a in sent], [("GET", "/api/v1/chats/c1", "Bearer new")])

    def test_a_401_for_an_unknown_token_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
            self.run_api([http_error(401)])

    def test_a_second_401_is_an_error(self):
        capture.remember_login("old", "a@e2e.invalid", "pw1")
        with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
            self.run_api([http_error(401), b'{"token": "new"}', http_error(401)])


if __name__ == "__main__":
    unittest.main()
