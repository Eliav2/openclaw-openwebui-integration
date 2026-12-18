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


if __name__ == "__main__":
    unittest.main()
