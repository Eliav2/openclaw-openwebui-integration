"""Run the shipped hook in Chromium (requirements-browser.txt plus a local Chromium)."""
import shutil
import unittest
from unittest.mock import patch

import openclaw_pipe as pipe

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright and shutil.which("chromium"), "local Chromium and Playwright required")
class SteerDOM(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=shutil.which("chromium"))

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.page = p = self.browser.new_page()
        self.addCleanup(p.close)
        p.route("**/*", lambda route: route.fulfill(content_type="text/html", body="""
        <div id="messages-container">
          <div id="message-old"><div class="chat-assistant">Earlier</div></div>
          <div id="message-r"><div class="chat-assistant">Running</div></div>
        </div>
        <div class="flex items-center gap-2 px-2"><div class="flex-1 min-w-0 flex items-center gap-2">
          <p class="truncate">queued</p></div>
          <button onclick="window.native++"><svg><path d="M4.5 10.5 12 3m0 0 7.5 7.5M12 3v18"/></svg></button>
        </div>"""))
        p.goto("http://localhost/c/chat")
        p.set_default_timeout(1800)
        p.evaluate("""() => {
          window.native = window.posts = window.reads = 0;
          window.state = {status:'ok',pending:[],receipts:[],history:{old:[{status:'not_sent',text:'earlier'}]}};
          window.fetch = async (url, opts) => {
            const body=JSON.parse(opts.body);
            if (body.mode === 'steer-text') {
              window.posts++;
              if (!window.success) throw Error('ambiguous');
              window.state.receipts=[{status:'steered',text:'queued'}];
              return {ok:true,json:async()=>({status:'ok'})};
            }
            window.reads++;
            if(window.absent) return {ok:false,status:404};
            if(window.failure) return {ok:false,status:window.failure};
            return {ok:true,json:async()=>window.state};
          };
        }""")

    def install(self):
        with patch.object(pipe, "_owui_sends_mid_run", return_value=True):
            self.page.add_script_tag(content=pipe._steer_hook("chat", "r", "model", "sid"))
        self.page.wait_for_function("window.reads > 0")

    def _check_lookup_failure(self, status):
        p = self.page
        self.install()
        p.evaluate("code => {window.reads=0; window.failure=code;}", status)
        p.click("button")
        p.locator("[data-oc-steer-note]").filter(has_text="Check delivery").wait_for()
        self.assertEqual(p.evaluate("[reads,posts,native]"), [1, 0, 0])
        # Recovery alone must not bind/send. The next explicit click can
        # confirm the row (busy released), but is not a delivery request.
        p.evaluate("window.failure=0; window.state.pending=[{id:'a',text:'queued'}]")
        self.assertEqual(p.evaluate("[reads,posts,native]"), [1, 0, 0])
        p.click("button")
        p.wait_for_selector("[data-oc-steer-ready]")
        self.assertEqual(p.evaluate("[reads,posts,native]"), [2, 0, 0])
        p.click("button")
        p.click("button")
        self.assertEqual(p.evaluate("[native,posts]"), [0, 1])

    def test_unbound_lookup_403_only_retries_on_explicit_click(self):
        self._check_lookup_failure(403)

    def test_unbound_lookup_500_only_retries_on_explicit_click(self):
        self._check_lookup_failure(500)

    def test_delivery_refreshes_receipt_once(self):
        p = self.page
        p.evaluate("window.success=true; window.state.pending=[{id:'a',text:'queued'}]")
        self.install()
        p.wait_for_selector("[data-oc-steer-ready]")
        p.evaluate("window.reads=0")
        p.click("button")
        p.locator("[data-oc-steer-receipts]").filter(has_text="Steer sent: queued").wait_for()
        self.assertEqual(p.evaluate("[reads,posts,native]"), [1, 1, 0])

    def test_absent_action_native(self):
        self.page.evaluate("window.absent=true")
        self.install()
        self.page.click("button")
        self.assertEqual(self.page.evaluate("[native,posts]"), [1, 0])

    def test_attachment_native(self):
        self.page.evaluate("""document.querySelector('p').insertAdjacentHTML('beforebegin',
            '<div class="flex items-center gap-1 shrink-0"><img/></div>')""")
        self.install()
        self.page.click("button")
        self.assertEqual(self.page.evaluate("[native,posts]"), [1, 0])

    def test_ambiguous_and_stale_never_cancel(self):
        p = self.page
        p.evaluate("window.state.pending=[{id:'a',text:'queued'},{id:'b',text:'queued'}]")
        self.install()
        p.click("button")
        p.evaluate("window.state.pending.pop()")
        p.click("button")
        p.wait_for_selector("[data-oc-steer-ready]")
        p.evaluate("document.querySelector('p').textContent='changed'")
        p.click("button")
        self.assertEqual(p.evaluate("[native,posts]"), [0, 0])

    def test_prior_receipt_after_new_reply(self):
        self.install()
        self.assertIn('earlier', self.page.locator('#message-old').inner_text())
