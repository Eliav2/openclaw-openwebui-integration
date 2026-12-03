"""capture.py: `--only` on a scene runs the scene it builds on first, without its
images (review on #238)."""
import os
import sys
import tempfile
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


class FakePage:
    def evaluate(self, *a, **k):
        return None

    def screenshot(self, path, **k):
        open(path, "wb").close()


class PrerequisiteScenes(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in (("visible_text", lambda page, selector: ""), ("deny_hits", lambda text, extra: [])):
            patch = mock.patch.object(capture, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.ran = []

    def shooter(self, only):
        shooter = capture.Shooter(self.tmp.name, only)
        self.state = {}

        def long_chat(page):
            self.ran.append("subagents-long")
            shooter.shot(page, "subagents-long-dialog")
            self.state["chat"] = "c1"

        def drawer(page):
            self.ran.append("drawer-long-parent")
            shooter.shot(page, "drawer-long-parent")

        def run_all():
            page = FakePage()
            shooter.run("subagents-long", long_chat, page, needed_by=("drawer-long-parent",))
            if self.state.get("chat"):
                shooter.run("drawer-long-parent", drawer, page)
        return shooter, run_all

    def written(self, shooter):
        return sorted(os.path.basename(p) for p in shooter.written)

    def test_a_dependent_scene_alone_runs_its_prerequisite_without_its_images(self):
        shooter, run_all = self.shooter({"drawer-long-parent"})
        run_all()
        self.assertEqual(self.ran, ["subagents-long", "drawer-long-parent"])
        self.assertEqual(self.written(shooter), ["drawer-long-parent-light.png"])
        self.assertEqual(shooter.failures, [])

    def test_the_prerequisite_alone_writes_its_images_and_skips_the_dependent(self):
        shooter, run_all = self.shooter({"subagents-long"})
        run_all()
        self.assertEqual(self.ran, ["subagents-long"])
        self.assertEqual(self.written(shooter), ["subagents-long-dialog-light.png"])

    def test_no_selection_runs_and_writes_everything(self):
        shooter, run_all = self.shooter(None)
        run_all()
        self.assertEqual(self.written(shooter), ["drawer-long-parent-light.png", "subagents-long-dialog-light.png"])

    def test_an_unrelated_selection_runs_neither(self):
        shooter, run_all = self.shooter({"model-picker"})
        run_all()
        self.assertEqual(self.ran, [])

    def test_every_guarded_scene_is_declared_by_the_scene_that_makes_its_input(self):
        """Each scene run under `if scenes.<input>:` is listed in `needed_by` of
        the scene producing <input>."""
        with open(os.path.join(ROOT, "scripts", "screenshots", "capture.py"), encoding="utf-8") as fh:
            src = fh.read()
        main = src[src.index("scenes = Scenes(token, shooter)"):]
        producers = {"hero_chat": "hero-tool-cards", "long_chat": "subagents-long",
                     "background_chat": "status-background", "spawn_chat": "subagent-result"}
        import re
        for attr, producer in producers.items():
            m = re.search(r'shooter\.run\("%s",[^\n]*?(?:\n[^\n]*?)?needed_by=\(([^)]*)\)' % re.escape(producer), main)
            self.assertTrue(m, f"{producer} declares needed_by")
            declared = set(re.findall(r'"([^"]+)"', m.group(1)))
            guarded = set()
            for g in re.finditer(r"if scenes\.%s:\n((?:[ ]{16,}[^\n]*\n)+)" % attr, main):
                guarded |= set(re.findall(r'shooter\.run\("([^"]+)"', g.group(1)))
            self.assertTrue(guarded, f"scenes guarded by {attr}")
            self.assertEqual(guarded - declared, set(), f"{producer} must list them in needed_by")


    def test_a_selected_scene_that_never_ran_is_a_failure(self):
        """A removed or misspelled name (`thinking-toggle`, gone in #388) must not pass with no
        image written (CodeRabbit, #388)."""
        shooter, run_all = self.shooter({"thinking-toggle"})
        run_all()
        shooter.fail_unrun_selection()
        self.assertEqual(self.written(shooter), [])
        self.assertEqual(len(shooter.failures), 1)
        self.assertIn("thinking-toggle", shooter.failures[0])

    def test_a_selection_that_ran_adds_no_failure(self):
        shooter, run_all = self.shooter({"drawer-long-parent"})
        run_all()
        shooter.fail_unrun_selection()
        self.assertEqual(shooter.failures, [])


class ReplyFinishedWait(unittest.TestCase):
    """A shot of a "finished" reply was taken on its first token (review on #453: cursor,
    Thinking, Stop on screen). The wait is for the end of the reply and a text that stopped."""

    class Page:
        def __init__(self, texts, finished):
            self.texts, self.finished, self.waited = list(texts), finished, 0

        def wait_for_function(self, js, **k):
            pass

        def wait_for_timeout(self, ms):
            self.waited += ms

        def evaluate(self, js):
            if js == capture.LAST_REPLY_FINISHED:
                return self.finished
            return self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]

    def test_it_waits_until_the_text_stops_changing(self):
        page = self.Page(["Hel", "Hello", "Hello wor", "Hello world", "Hello world"], True)
        capture.wait_reply_finished(page, "the reply")
        self.assertEqual(page.texts, ["Hello world"], "it read the text until two reads agreed")
        self.assertGreaterEqual(page.waited, 3000)

    def test_a_reply_that_never_stops_changing_is_a_failure(self):
        class Streaming(self.Page):
            n = 0

            def evaluate(self, js):
                if js == capture.LAST_REPLY_FINISHED:
                    return True
                Streaming.n += 1
                return "x" * Streaming.n
        with self.assertRaises(TimeoutError):
            capture.wait_reply_finished(Streaming([], True), "the reply")

    def test_the_predicate_needs_no_stop_button_and_the_copy_button(self):
        js = capture.LAST_REPLY_FINISHED
        self.assertIn('button[aria-label="Stop"]', js)
        self.assertIn('button[aria-label="Copy"]', js)

    def test_a_note_without_a_copy_button_can_be_waited_for(self):
        self.assertIn('button[aria-label="Copy"]', capture.reply_finished_js(True))
        self.assertNotIn("Copy", capture.reply_finished_js(False))
        self.assertIn('button[aria-label="Stop"]', capture.reply_finished_js(False))

    def test_every_shot_of_a_finished_reply_waits_for_its_end(self):
        """Review on #453: three shots of a "finished" reply were taken mid-stream, on a needle
        in the text. A scene that shows a finished reply calls wait_reply_finished before its shot;
        a scene that shows a run still going on purpose is listed here."""
        import re
        src = open(os.path.join(ROOT, "scripts", "screenshots", "capture.py"), encoding="utf-8").read()
        waits_for_end = ("agent-turn", "first-reply", "image-input", "media-turn", "compaction-note",
                         "subagent-result", "error-message", "limit-note", "chat-titles", "tool-card-expanded",
                         "spawn-card", "composer-status", "toolbar-button")
        for name in waits_for_end:
            shot = src.index(f'self.s.shot(page, "{name}"')
            scene = src.rindex("\n    def ", 0, shot)
            self.assertIn("wait_reply_finished(", src[scene:shot], f"the {name} shot waits for the reply's end")


if __name__ == "__main__":
    unittest.main()
