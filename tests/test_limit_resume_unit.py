"""ELI-556: a reply that failed on the model account's usage limit goes on by itself after the reset.

Real case: Eliav's chat c9dc45f0, 2026-11-28 13:53-14:04 IL. 15 runs failed with "You've hit your
session limit · resets 2:10pm (Asia/Jerusalem)", the Pipe closed each reply empty, and nothing ran after
14:10 until he wrote again."""
import datetime
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

from test_pipe_unit import _TurnWriter, _TurnWriterCase

import openclaw_pipe as ocp

ERR = "You've hit your session limit · resets 2:10pm (Asia/Jerusalem)"
IL = ocp.datetime.timezone(ocp.datetime.timedelta(hours=2))   # Israel standard time in November
# 2026-11-28 13:54:12 in Israel
FAILED = datetime.datetime(2026, 11, 28, 13, 54, 12, tzinfo=IL).timestamp()
RESET = datetime.datetime(2026, 11, 28, 14, 10, tzinfo=IL).timestamp()


class ParseTests(unittest.TestCase):
    def test_the_real_error_is_a_limit(self):
        self.assertTrue(ocp._limit_error(ERR))
        self.assertTrue(ocp._limit_error("You've hit your weekly limit · resets Dec 1"))
        self.assertFalse(ocp._limit_error("CLI backend returned an empty response."))
        self.assertFalse(ocp._limit_error(None))

    def test_reset_time_in_its_time_zone(self):
        self.assertEqual(ocp._limit_reset_at(ERR, FAILED), RESET)

    def test_the_markdown_escaped_error_as_openclaw_passes_it(self):
        # Screenshots run 46215553318: the Gateway's error reads "resets 3\\:00pm \\(UTC\\)",
        # which parsed as 03:00 with no zone. Doubly escaped too, as some log paths carry it.
        esc = "LLM request rejected: You\\'ve hit your session limit · resets 2\\:10pm \\(Asia/Jerusalem\\)"
        self.assertEqual(ocp._limit_reset_at(esc, FAILED), RESET)
        self.assertEqual(ocp._limit_reset_at(esc.replace("\\", "\\\\"), FAILED), RESET)
        self.assertIn("14:10", ocp._limit_note(RESET, "en", ocp._limit_zone(esc)))

    def test_a_reset_before_now_is_tomorrow(self):
        late = datetime.datetime(2026, 11, 28, 23, 50, tzinfo=IL).timestamp()
        at = ocp._limit_reset_at("You've hit your session limit · resets 2:10am (Asia/Jerusalem)", late)
        self.assertEqual(at, datetime.datetime(2026, 11, 29, 2, 10, tzinfo=IL).timestamp())

    def test_24_hour_and_no_zone(self):
        now = datetime.datetime(2026, 11, 28, 10, 0, tzinfo=datetime.timezone.utc).timestamp()
        self.assertEqual(ocp._limit_reset_at("hit your limit · resets 14:10", now),
                         datetime.datetime(2026, 11, 28, 14, 10, tzinfo=datetime.timezone.utc).timestamp())

    def test_no_time_is_none(self):
        self.assertIsNone(ocp._limit_reset_at("You've hit your session limit", FAILED))
        self.assertIsNone(ocp._limit_reset_at("hit your limit · resets 13:75", FAILED))

    def test_fire_time(self):
        self.assertEqual(ocp._limit_fire_at({"reset_at": RESET, "failed_at": FAILED}, FAILED),
                         RESET + ocp.LIMIT_RESUME_AFTER_S)
        unknown = {"reset_at": None, "failed_at": FAILED}
        self.assertEqual(ocp._limit_fire_at(unknown, FAILED), FAILED + ocp.LIMIT_RETRY_S, "hourly")
        self.assertIsNone(ocp._limit_fire_at(unknown, FAILED + ocp.LIMIT_GIVE_UP_S + 1), "up to 5 h")

    def test_the_give_up_counts_from_the_first_failure(self):
        # CodeRabbit on #440: a re-park moves `failed_at`; the 5 h cap must not restart with it.
        rec = {"reset_at": None, "failed_at": FAILED + 4 * 3600, "first_failed_at": FAILED,
               "last_try": FAILED + 4 * 3600}
        self.assertIsNone(ocp._limit_fire_at(rec, FAILED + ocp.LIMIT_GIVE_UP_S + 1))

    def test_owner_first_then_by_failure(self):
        recs = [{"message_id": "x", "role": "user", "failed_at": 1},
                {"message_id": "y", "role": "admin", "failed_at": 3},
                {"message_id": "z", "role": "admin", "failed_at": 2}]
        self.assertEqual([r["message_id"] for r in ocp._limit_order(recs)], ["z", "y", "x"])

    def test_the_note_in_both_languages(self):
        he = ocp._limit_note(RESET, "he")
        self.assertIn("12:10", he, "UTC without a zone")
        self.assertIn("14:10", ocp._limit_note(RESET, "he", ocp._limit_zone(ERR)), "the zone the error named")
        self.assertIn("אמשיך לבד", he)
        self.assertIn("continue on my own", ocp._limit_note(RESET, "en"))
        self.assertIn("within the hour", ocp._limit_note(None, "en"))


NOTE = "_(note)_"


def chat_history(**changes):
    msgs = {
        "u1": {"id": "u1", "role": "user", "parentId": None, "childrenIds": ["m1"], "timestamp": 100},
        "m1": {"id": "m1", "role": "assistant", "parentId": "u1", "childrenIds": [], "content": NOTE},
    }
    for mid, m in changes.items():
        if m is None:
            msgs.pop(mid)
        else:
            msgs[mid] = {**msgs.get(mid, {}), **m}
    return {"messages": msgs, "currentId": changes.get("_current", "m1")}


REC = {"message_id": "m1", "user_message_id": "u1", "user_ts": 100, "note": NOTE}


class SkipTests(unittest.TestCase):
    def test_resumes_an_untouched_parked_reply(self):
        self.assertIsNone(ocp._limit_skip_reason(chat_history(), REC))

    def test_a_deleted_message(self):
        self.assertIn("gone", ocp._limit_skip_reason(chat_history(m1=None), REC))

    def test_content_beyond_the_note(self):
        self.assertIn("other content", ocp._limit_skip_reason(chat_history(m1={"content": "an answer"}), REC))

    def test_off_the_current_branch(self):
        h = chat_history(m2={"id": "m2", "role": "assistant", "parentId": "u1", "content": "regenerated"})
        h["currentId"] = "m2"
        self.assertIn("branch", ocp._limit_skip_reason(h, REC))

    def test_a_newer_user_message(self):
        h = chat_history(m1={"childrenIds": ["u2"]},
                         u2={"id": "u2", "role": "user", "parentId": "m1", "timestamp": 100})
        h["messages"]["a2"] = {"id": "a2", "role": "assistant", "parentId": "u2", "content": "x"}
        h["currentId"] = "m1"
        self.assertIn("newer user message", ocp._limit_skip_reason(h, REC),
                      "a re-send in the same second counts too")


class SiblingTests(unittest.TestCase):
    def history(self):
        return chat_history(u0={"id": "u0", "role": "user", "parentId": None, "timestamp": 100})

    def test_an_older_branch_question_of_the_same_second_is_not_news(self):
        self.assertIsNone(ocp._limit_skip_reason(self.history(), {**REC, "user_same_ts": ["u0"]}))

    def test_a_new_one_of_the_same_second_is(self):
        self.assertIn("newer user message", ocp._limit_skip_reason(self.history(), REC))


class EditAndFollowUpTests(unittest.TestCase):
    def test_an_edited_prefix_is_not_resumed(self):
        rec = {**REC, "prefix_digest": ocp._limit_digest("Part one.")}
        h = chat_history(m1={"content": "Part one.\n\n" + NOTE})
        self.assertIsNone(ocp._limit_skip_reason(h, rec))
        h = chat_history(m1={"content": "Part one, edited.\n\n" + NOTE})
        self.assertIn("edited", ocp._limit_skip_reason(h, rec))

    def test_a_follow_up_below_m_counts_even_in_the_same_second(self):
        h = chat_history(m1={"childrenIds": ["u2"]},
                         u2={"id": "u2", "role": "user", "parentId": "m1", "timestamp": 100})
        rec = {**REC, "user_same_ts": ["u2"]}   # read as a same-second sibling at the park
        self.assertIn("newer user message", ocp._limit_skip_reason(h, rec))


class StripNoteTests(unittest.TestCase):
    def test_keeps_what_streamed_before_the_note(self):
        out = [{"type": "message", "content": [{"type": "output_text", "text": "Part one.\n\n" + NOTE}]}]
        o, t = ocp._limit_strip_note(out, "Part one.\n\n" + NOTE, NOTE)
        self.assertEqual(t, "Part one.")
        self.assertEqual(o[0]["content"][0]["text"], "Part one.")

    def test_a_note_only_reply_leaves_nothing(self):
        out = [{"type": "message", "content": [{"type": "output_text", "text": NOTE}]}]
        self.assertEqual(ocp._limit_strip_note(out, NOTE, NOTE), ([], ""))


class _LimitCase(_TurnWriterCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = self.tmp.name
        chats = sys.modules["open_webui.models.chats"].Chats
        owui = self.owui

        async def get_chat_by_id(chat_id):
            return types.SimpleNamespace(id=chat_id, chat=owui.chat.chat) if chat_id == owui.chat_id else None
        chats.get_chat_by_id = staticmethod(get_chat_by_id)
        self.real_arm = ocp._limit_arm
        # A park waits for M's saved note to take its baseline: not here, unless a test sets it.
        wait = mock.patch.object(ocp, "LIMIT_BASELINE_WAIT_S", 0)
        wait.start()
        self.addCleanup(wait.stop)
        arm = mock.patch.object(ocp, "_limit_arm")
        self.arm = arm.start()
        self.addCleanup(arm.stop)

    def rec(self, **kw):
        return {"chat_id": self.CHAT, "message_id": "a1", "session_key": self.KEY, "user_id": self.USER,
                "role": "admin", "text": "what is the weather?", "failed_at": FAILED, "reset_at": RESET,
                "note": NOTE, **kw}

    def index(self):
        with open(os.path.join(self.state, ocp.LIMIT_INDEX_FILE)) as f:
            return json.load(f)


class ParkTests(_LimitCase):
    async def park(self, rec):
        """As the Pipe parks: enqueued first, then completed."""
        ocp._limit_enqueue(self.state, rec)
        await ocp._limit_park(self.conn, self.state, rec)

    async def test_the_completion_does_not_bring_back_a_replaced_park(self):
        # CodeRabbit on #440: a newer park of the chat landed while the older one completed.
        old = self.rec(message_id="a0", user_ts=1)
        ocp._limit_enqueue(self.state, old)
        ocp._limit_enqueue(self.state, self.rec(user_ts=2))
        await ocp._limit_park(self.conn, self.state, old)
        self.assertEqual(list(self.index()), ["a1"])

    async def test_the_timer_is_armed_even_when_the_completion_cannot_write(self):
        ocp._limit_enqueue(self.state, self.rec(user_ts=1))
        with mock.patch.object(ocp, "_write_json_file", lambda *_a: False):
            await ocp._limit_park(self.conn, self.state, self.rec(user_ts=1))
        self.arm.assert_called_once()

    async def test_an_unreadable_index_is_never_written_over(self):
        path = os.path.join(self.state, ocp.LIMIT_INDEX_FILE)
        with open(path, "w") as f:
            f.write("{not json")
        with self.assertRaises(OSError):
            with ocp._limit_index(self.state) as idx:
                idx["x"] = 1
        with open(path) as f:
            self.assertEqual(f.read(), "{not json")

    async def test_an_older_completion_does_not_overwrite_a_newer_park_of_m(self):
        old = self.rec(user_ts=1)
        ocp._limit_enqueue(self.state, self.rec(user_ts=1, failed_at=FAILED + 600, reset_at=RESET + 3600))
        self.assertFalse(ocp._limit_enqueue(self.state, old, ocp.LIMIT_ENQUEUE_UPDATE))
        self.assertEqual(self.index()["a1"]["failed_at"], FAILED + 600)

    async def test_a_failed_meta_write_still_arms_the_timer(self):
        rec = self.rec(user_ts=1)
        ocp._limit_enqueue(self.state, rec)
        with mock.patch.object(ocp, "_set_turn_meta", mock.AsyncMock(side_effect=RuntimeError("locked"))):
            await ocp._limit_park(self.conn, self.state, rec)
        self.arm.assert_called_once()

    async def test_the_baseline_is_what_m_shows_before_its_note(self):
        self.owui.chat.chat["history"]["messages"]["a1"]["content"] = "Part one.\n\n" + NOTE
        rec = self.rec(user_ts=1)
        await self.park(rec)
        self.assertEqual(self.index()["a1"]["prefix_digest"], ocp._limit_digest("Part one."))

    async def test_park_writes_meta_and_index_and_arms_the_timer(self):
        self.owui.chat.chat["history"]["messages"]["q1"]["timestamp"] = 90
        await self.park(self.rec())
        rec = self.index()["a1"]
        self.assertEqual((rec["user_message_id"], rec["user_ts"]), ("q1", 90))
        self.assertEqual(self.owui.msgs()["a1"]["meta"][ocp.LIMIT_PARK_META]["reset_at"], RESET)
        self.arm.assert_called_once()

    async def test_a_newer_park_in_the_chat_replaces_the_older(self):
        await self.park(self.rec(message_id="a0", user_ts=1))
        await self.park(self.rec(user_ts=2))
        self.assertEqual(list(self.index()), ["a1"])

    async def test_reload_arms_the_timer_only_when_something_is_parked(self):
        await ocp._limit_reload(self.conn, self.state)
        self.arm.assert_not_called()
        await self.park(self.rec(user_ts=1))
        self.arm.reset_mock()
        await ocp._limit_reload(self.conn, self.state)
        self.arm.assert_called_once()


class TimerTests(_LimitCase):
    async def test_fires_due_replies_in_order_and_leaves_the_rest(self):
        fired = []
        with ocp._limit_index(self.state) as idx:
            idx["late"] = self.rec(message_id="late", reset_at=ocp.time.time() + 3600, user_ts=1)
            idx["b"] = self.rec(message_id="b", role="user", reset_at=1, failed_at=1, user_ts=1)
            idx["a"] = self.rec(message_id="a", role="admin", reset_at=1, failed_at=2, user_ts=1)
            idx["old"] = self.rec(message_id="old", reset_at=None, failed_at=1, user_ts=1)

        async def fire(conn, state_dir, rec):
            fired.append(rec["message_id"])

        async def stop(_conn, _s):
            raise ocp.asyncio.CancelledError
        with mock.patch.object(ocp, "_limit_fire", fire), mock.patch.object(ocp, "_limit_wait", stop):
            with self.assertRaises(ocp.asyncio.CancelledError):
                await ocp._limit_timer(self.conn, self.state)
        self.assertEqual(fired, ["a", "b"], "the owner's first; past 5 h with no reset time: dropped")
        self.assertEqual(list(self.index()), ["late"])

    async def test_each_fire_logs_under_its_own_chat_not_the_arming_turns(self):
        with ocp._limit_index(self.state) as idx:
            idx["a"] = self.rec(message_id="a", chat_id="parked-chat", reset_at=1, user_ts=1)
        seen = []

        async def fire(conn, state_dir, rec):
            seen.append(ocp._LOG_CHAT.get())
        with ocp.log_scope(chat_id="arming-chat", run_id="arming-run"):
            with mock.patch.object(ocp, "_limit_fire", fire):
                await ocp._limit_timer(self.conn, self.state)
            self.assertEqual(ocp._LOG_CHAT.get(), "arming-chat")
        self.assertEqual(seen, ["parked-chat"])

    async def test_an_unreadable_index_does_not_end_the_timer(self):
        calls = []
        real = ocp._limit_index

        def flaky(state_dir):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("disk")
            return real(state_dir)

        async def wait(_conn, _s):
            pass
        with mock.patch.object(ocp, "_limit_index", flaky), mock.patch.object(ocp, "_limit_wait", wait):
            await ocp._limit_timer(self.conn, self.state)   # ends only on an empty index
        self.assertGreaterEqual(len(calls), 2)

    async def test_another_functions_parks_are_left_alone(self):
        with ocp._limit_index(self.state) as idx:
            idx["a"] = self.rec(message_id="a", reset_at=1, user_ts=1, owner="other|ws://elsewhere")
        with mock.patch.object(ocp, "_limit_fire", mock.AsyncMock()) as fire:
            await ocp._limit_timer(self.conn, self.state)
        fire.assert_not_awaited()
        self.assertEqual(list(self.index()), ["a"])

    async def test_a_park_during_a_fire_does_not_cancel_that_resume(self):
        # W8 on #440: several chats fire at reset+90 s while one hits the limit again;
        # that park re-arms the timer, which must not cancel the fire it is inside.
        with ocp._limit_index(self.state) as idx:
            idx["a"] = self.rec(message_id="a", chat_id="c-a", reset_at=1, failed_at=1, user_ts=1)
            idx["b"] = self.rec(message_id="b", chat_id="c-b", reset_at=1, failed_at=2, user_ts=1)
        done = []

        async def fire(conn, state_dir, rec):
            if rec["message_id"] == "a":
                with ocp._limit_index(state_dir) as idx:
                    idx["c"] = self.rec(message_id="c", chat_id="c-c", reset_at=ocp.time.time() + 3600, user_ts=1)
                ocp._limit_arm(conn, state_dir)
            await ocp.asyncio.sleep(0)
            done.append(rec["message_id"])
        with mock.patch.object(ocp, "_limit_fire", fire), mock.patch.object(ocp, "_limit_arm", self.real_arm):
            ocp._limit_arm(self.conn, self.state)
            for _ in range(20):
                await ocp.asyncio.sleep(0)
            self.assertEqual(done, ["a", "b"], "both resumes ran to the end")
            self.assertEqual(list(self.index()), ["c"])
            self.conn._limit_timer.cancel()

    async def test_fires_only_the_record_it_popped(self):
        # A record re-parked (or fired by another timer) since the snapshot is not fired.
        with ocp._limit_index(self.state) as idx:
            idx["a"] = self.rec(message_id="a", reset_at=1, user_ts=1)
        real = ocp._limit_order

        def order(records):
            out = real(records)
            with ocp._limit_index(self.state) as idx:
                idx.pop("a")
            return out
        with mock.patch.object(ocp, "_limit_order", order), \
                mock.patch.object(ocp, "_limit_fire", mock.AsyncMock()) as fire:
            await ocp._limit_timer(self.conn, self.state)
        fire.assert_not_awaited()

    async def test_a_retired_connection_fires_nothing(self):
        with ocp._limit_index(self.state) as idx:
            idx["a"] = self.rec(message_id="a", reset_at=1, user_ts=1)
        self.conn._retired = True
        with mock.patch.object(ocp, "_limit_fire", mock.AsyncMock()) as fire:
            await ocp._limit_timer(self.conn, self.state)
        fire.assert_not_awaited()
        self.assertEqual(list(self.index()), ["a"])


class FireTests(_LimitCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.owui.chat.chat["history"]["messages"]["a1"]["content"] = NOTE
        self.owui.chat.chat["history"]["messages"]["q1"]["timestamp"] = 90
        self.sent = []

        async def run_request(conn, kind, params, timeout=30):
            self.sent.append(params)
            return {"runId": params["idempotencyKey"]}
        p = mock.patch.object(ocp, "_run_request", run_request)
        p.start()
        self.addCleanup(p.stop)
        loop = mock.patch.object(ocp, "_turn_pump_loop", mock.AsyncMock())
        loop.start()
        self.addCleanup(loop.stop)

    async def test_resumes_into_m_with_the_limit_key_and_the_users_message(self):
        rec = self.rec(user_message_id="q1", user_ts=90)
        await ocp._limit_fire(self.conn, self.state, rec)
        (params,) = self.sent
        key = ocp.pipe_run_id(self.CHAT, "a1", "limit", at=FAILED)
        self.assertEqual(params["idempotencyKey"], key)
        self.assertIn("usage limit", params["message"])
        self.assertIn("what is the weather?", params["message"])
        writer = self.conn._turn_writers[(self.CHAT, "a1")]
        self.assertEqual((writer.message_id, writer.limit_park["message_id"]), ("a1", "a1"))
        self.assertIn((self.KEY, key), self.conn._turn_pumps)

    async def test_fires_once(self):
        rec = self.rec(user_message_id="q1", user_ts=90)
        await ocp._limit_fire(self.conn, self.state, rec)
        await ocp._limit_fire(self.conn, self.state, rec)
        self.assertEqual(len(self.sent), 1)

    async def test_a_reply_the_user_moved_past_is_not_resumed(self):
        h = self.owui.chat.chat["history"]
        h["messages"]["q2"] = {"id": "q2", "role": "user", "parentId": "a1", "childrenIds": [], "timestamp": 95}
        await ocp._limit_fire(self.conn, self.state, self.rec(user_message_id="q1", user_ts=90))
        self.assertEqual(self.sent, [])
        self.assertNotIn((self.CHAT, "a1"), self.conn._turn_writers)


    async def test_a_reply_deleted_before_the_claim_is_never_put_back(self):
        # CodeRabbit on #440: the claim checks M under the chat's lock; a missing M is not inserted.
        self.owui.chat.chat["history"]["messages"].pop("a1")
        await ocp._limit_fire(self.conn, self.state, self.rec(user_message_id="q1", user_ts=90))
        self.assertEqual(self.sent, [])
        self.assertNotIn("a1", self.owui.chat.chat["history"]["messages"])

    async def test_text_streamed_before_the_limit_is_kept_and_continued(self):
        msgs = self.owui.chat.chat["history"]["messages"]
        msgs["a1"]["content"] = "The tickets so far: 12 open.\n\n" + NOTE
        msgs["a1"]["output"] = [{"type": "message", "content": [
            {"type": "output_text", "text": msgs["a1"]["content"]}]}]
        await ocp._limit_fire(self.conn, self.state, self.rec(user_message_id="q1", user_ts=90))
        (params,) = self.sent
        self.assertIn("12 open.", params["message"], "the directive quotes what the user saw")
        self.assertIn("Continue that reply", params["message"])
        writer = self.conn._turn_writers[(self.CHAT, "a1")]
        self.assertEqual(writer.renderer.text, "The tickets so far: 12 open.")
        self.assertEqual(len(writer.runs), 2, "the seeded run, then the resume")

    async def test_an_image_the_resume_cannot_carry_is_named(self):
        async def run_request():
            return "", 1, None
        with mock.patch.object(_TurnWriter, "_run_request", lambda self: run_request()):
            await ocp._limit_fire(self.conn, self.state, self.rec(user_message_id="q1", user_ts=90, text=""))
        (params,) = self.sent
        self.assertIn("1 attachment", params["message"])

    async def test_a_failed_claim_puts_the_park_back_with_a_backoff(self):
        rec = self.rec(user_message_id="q1", user_ts=90)
        with mock.patch.object(_TurnWriter, "open", mock.AsyncMock(side_effect=RuntimeError("database is locked"))):
            await ocp._limit_fire(self.conn, self.state, rec)
        back = self.index()["a1"]
        self.assertEqual(back["claim_tries"], 1)
        self.assertGreater(ocp._limit_fire_at(back, ocp.time.time()), ocp.time.time())
        self.assertEqual(self.sent, [])

    async def test_a_failed_claim_releases_its_writer_and_wakes_the_timer(self):
        self.conn._limit_wake = ocp.asyncio.Event()
        released = []
        with mock.patch.object(_TurnWriter, "open", mock.AsyncMock(side_effect=RuntimeError("locked"))), \
                mock.patch.object(_TurnWriter, "release", lambda w: released.append(w)):
            await ocp._limit_fire(self.conn, self.state, self.rec(user_message_id="q1", user_ts=90))
        self.assertEqual(len(released), 1)
        self.assertTrue(self.conn._limit_wake.is_set())

    async def test_a_connection_retired_during_the_open_leaves_the_park_to_its_successor(self):
        async def open_and_retire(w, takeover=False):
            self.conn._retired = True
            return True
        with mock.patch.object(_TurnWriter, "open", open_and_retire):
            await ocp._limit_fire(self.conn, self.state, self.rec(user_message_id="q1", user_ts=90))
        self.conn._retired = False
        self.assertEqual(self.sent, [])
        self.assertIn("a1", self.index())
        self.assertNotIn((self.CHAT, "a1"), self.conn._turn_writers)

    async def test_the_resume_keeps_the_requests_thinking(self):
        await ocp._limit_fire(self.conn, self.state, self.rec(user_message_id="q1", user_ts=90, thinking="off"))
        self.assertEqual(self.conn._turn_writers[(self.CHAT, "a1")].thinking, "off")

    async def test_the_resumed_text_starts_its_own_item(self):
        msgs = self.owui.chat.chat["history"]["messages"]
        msgs["a1"]["content"] = "A\n\n" + NOTE
        msgs["a1"]["output"] = [{"type": "message", "id": "x", "content": [
            {"type": "output_text", "text": msgs["a1"]["content"]}]}]
        await ocp._limit_fire(self.conn, self.state, self.rec(user_message_id="q1", user_ts=90))
        r = self.conn._turn_writers[(self.CHAT, "a1")].renderer
        r._append_text("B")
        self.assertEqual(len(r.output), 2)
        self.assertEqual(r.output[0]["content"][0]["text"], "A")

    async def test_a_refused_limit_resume_is_sent_again_as_itself(self):
        calls = []

        async def refuse(conn, kind, params, timeout=30):
            calls.append(params)
            if len(calls) == 1:
                raise ConnectionError("closing")
            return {"runId": params["idempotencyKey"]}
        with mock.patch.object(ocp, "_run_request", refuse):
            await ocp._limit_fire(self.conn, self.state, self.rec(user_message_id="q1", user_ts=90))
            writer = self.conn._turn_writers[(self.CHAT, "a1")]
            self.assertTrue(writer.pending_resume)
            await writer.on_hello()
        self.assertEqual(calls[0]["idempotencyKey"], calls[1]["idempotencyKey"])
        self.assertIn("usage limit", calls[1]["message"])
        self.assertFalse(writer.pending_resume)


class ReparkTests(_LimitCase):
    async def test_a_second_limit_parks_m_again(self):
        w = _TurnWriter(self.conn, session_key=self.KEY, chat_id=self.CHAT, user_id=self.USER,
                        run_id="r1", message_id="a1", takeover=True)
        w.limit_park = self.rec(user_message_id="q1", user_ts=90)
        w.finalize = mock.AsyncMock()
        w.final_saved = True
        later_err = "You've hit your session limit · resets 7:10pm (Asia/Jerusalem)"
        with mock.patch.object(ocp, "_limit_park", mock.AsyncMock()) as park:
            await w.end({"status": "failed", "lastRunError": later_err, "lastRunId": "r1"})
        note = w.finalize.await_args.kwargs["note"]
        self.assertIn("19:10", note, "the new reset, in the error's zone")
        rec = park.await_args.args[2]
        self.assertEqual(rec["note"], note)
        self.assertEqual((rec["message_id"], rec["user_message_id"]), ("a1", "q1"))

    async def test_a_handed_over_reply_parks_on_its_first_limit(self):
        # CodeRabbit on #440: a reply a socket gap handed to the writer has no park yet.
        chat = "24c342e4-50fa-442e-9b93-c215ed135f3a"   # a saved chat's ids (a pipe run id names them)
        mid = "5b0e2f8c-6f1a-4a43-9a51-3c1d2e4f5a6b"
        run = ocp.pipe_run_id(chat, mid)
        w = _TurnWriter(self.conn, session_key=self.KEY, chat_id=chat, user_id=self.USER,
                        run_id=run, message_id=mid)
        w.finalize = mock.AsyncMock()
        w.final_saved = True
        with mock.patch.object(ocp, "_limit_park", mock.AsyncMock()) as park, \
                mock.patch.object(ocp, "_state_dir", lambda _d: self.state):
            await w.end({"status": "failed", "lastRunError": ERR, "lastRunId": run})
        rec = park.await_args.args[2]
        self.assertEqual((rec["message_id"], rec["run_id"]), (mid, run))
        self.assertIn(mid, self.index(), "on disk before the note shows")
        self.assertEqual(w.finalize.await_args.kwargs["note"], rec["note"])
        self.assertTrue(w.limit_reparked, "a note-only reply: nothing published")

    async def test_a_park_that_cannot_be_written_shows_the_error(self):
        w = _TurnWriter(self.conn, session_key=self.KEY, chat_id=self.CHAT, user_id=self.USER,
                        run_id="r1", message_id="a1", takeover=True)
        w.limit_park = self.rec()
        w.finalize = mock.AsyncMock()
        with mock.patch.object(ocp, "_limit_park", mock.AsyncMock()) as park, \
                mock.patch.object(ocp, "_write_json_file", lambda *_a: False):
            await w.end({"status": "failed", "lastRunError": ERR, "lastRunId": "r1"})
        park.assert_not_awaited()
        self.assertNotIn("note", w.finalize.await_args.kwargs if w.finalize.await_args else {})

    async def test_a_note_that_was_not_saved_is_not_parked(self):
        w = _TurnWriter(self.conn, session_key=self.KEY, chat_id=self.CHAT, user_id=self.USER,
                        run_id="r1", message_id="a1", takeover=True)
        w.limit_park = self.rec()
        w.finalize = mock.AsyncMock()   # final_saved stays False
        with mock.patch.object(ocp, "_limit_park", mock.AsyncMock()) as park, \
                mock.patch.object(ocp, "_state_dir", lambda _d: self.state):
            await w.end({"status": "failed", "lastRunError": ERR, "lastRunId": "r1"})
        park.assert_not_awaited()
        self.assertNotIn("a1", self.index())

    async def test_a_cron_reply_does_not_park(self):
        chat = "24c342e4-50fa-442e-9b93-c215ed135f3a"
        mid = "5b0e2f8c-6f1a-4a43-9a51-3c1d2e4f5a6b"
        w = _TurnWriter(self.conn, session_key=self.KEY, chat_id=chat, user_id=self.USER,
                        run_id=ocp.pipe_run_id(chat, mid, "input"), message_id=mid)
        w.cron_run = {"job": "j", "start": 1}
        self.assertFalse(w._limit_parkable())

    async def test_another_error_is_not_parked(self):
        w = _TurnWriter(self.conn, session_key=self.KEY, chat_id=self.CHAT, user_id=self.USER,
                        run_id="r1", message_id="a1", takeover=True)
        w.limit_park = self.rec()
        with mock.patch.object(ocp, "_limit_park", mock.AsyncMock()) as park, \
                mock.patch.object(w, "finalize", mock.AsyncMock()):
            await w.end({"status": "failed", "lastRunError": "boom", "lastRunId": "r1"})
        park.assert_not_awaited()


class InlineTests(unittest.TestCase):
    def turn(self, **kw):
        t = ocp._PipeTurn.__new__(ocp._PipeTurn)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = tmp.name
        base = dict(channel_id=None, owui_message_id="m1", owui_origin_chat_id="c1", chat_id="c1",
                    owui_origin_user_id="u1", session_key="k", text="hi", lang="he", text_yielded=False,
                    pipe=types.SimpleNamespace(valves=types.SimpleNamespace(STATE_DIR=self.state)), conn=None,
                    turn=ocp._TurnState(), _our_run_id="r1", resolved_thinking=None)
        t.__dict__.update(base, **kw)
        t.__user__ = {"role": "admin"}
        return t

    def test_a_limit_error_shows_the_note_and_parks(self):
        with mock.patch.object(ocp, "spawn_background") as spawn, \
                mock.patch.object(ocp, "_limit_park", mock.MagicMock()) as park:
            note = self.turn().park_on_limit(ERR)
        self.assertIn("אמשיך לבד", note)
        spawn.assert_called_once()
        rec = park.call_args.args[2]
        self.assertEqual((rec["chat_id"], rec["message_id"], rec["text"], rec["role"]), ("c1", "m1", "hi", "admin"))

    def test_the_park_is_on_disk_before_the_note_and_blocks_the_publish(self):
        t = self.turn()
        with mock.patch.object(ocp, "spawn_background"), mock.patch.object(ocp, "_limit_park", mock.MagicMock()):
            t.park_on_limit(ERR)
        with open(os.path.join(self.state, ocp.LIMIT_INDEX_FILE)) as f:
            self.assertEqual(json.load(f)["m1"]["run_id"], "r1")
        self.assertTrue(t.turn.limit_parked)

    def test_a_retry_inside_the_request_marks_the_requests_state(self):
        # CodeRabbit on #440: a thinking retry runs the reply with its own state, whose parent is
        # the request's, which decides the publish.
        outer = ocp._TurnState()
        t = self.turn(turn=ocp._TurnState(parent=outer))
        with mock.patch.object(ocp, "spawn_background"), mock.patch.object(ocp, "_limit_park", mock.MagicMock()):
            t.park_on_limit(ERR)
        self.assertTrue(outer.limit_parked)

    def test_held_text_goes_out_before_the_note(self):
        t = self.turn(visible_message_text="", error_shown=None, done=False, pending_media_text="")
        t.renderer = types.SimpleNamespace(flush=lambda: "held tail")

        async def show_text(text):
            yield text
        t.show_text = show_text

        async def collect():
            return [c async for c in t.on_completion({}, "lifecycle", "error", None, ERR, None)]
        with mock.patch.object(ocp, "spawn_background"), mock.patch.object(ocp, "_limit_park", mock.MagicMock()):
            chunks = ocp.asyncio.run(collect())
        self.assertEqual(chunks[0], "held tail")
        self.assertIn("אמשיך לבד", chunks[-1])

    def test_a_held_media_directive_is_settled_before_the_note(self):
        t = self.turn(visible_message_text="", error_shown=None, done=False, assistant_stream_text="",
                      pending_media_text="MEDIA:/tmp/x.png")
        t.renderer = types.SimpleNamespace(flush=lambda: "")

        async def settle(held):
            return "![x](/files/x)"
        t.settle_held_media = settle

        async def collect():
            return [c async for c in t.on_completion({}, "lifecycle", "error", None, ERR, None)]
        with mock.patch.object(ocp, "spawn_background"), mock.patch.object(ocp, "_limit_park", mock.MagicMock()):
            chunks = ocp.asyncio.run(collect())
        self.assertEqual(chunks[0], "![x](/files/x)")
        self.assertEqual(t.pending_media_text, "")
        self.assertIn("אמשיך לבד", chunks[-1])

    def test_no_note_when_the_park_cannot_be_written(self):
        # CodeRabbit on #440: a note promising a resume the index never got.
        with mock.patch.object(ocp, "_write_json_file", lambda *_a: False), \
                mock.patch.object(ocp, "spawn_background") as spawn:
            self.assertIsNone(self.turn().park_on_limit(ERR))
        spawn.assert_not_called()

    def test_other_errors_and_channels_do_not_park(self):
        self.assertIsNone(self.turn().park_on_limit("boom"))
        self.assertIsNone(self.turn(channel_id="ch1").park_on_limit(ERR))
        self.assertIsNone(self.turn(owui_message_id=None).park_on_limit(ERR))
        for temp in ("local:abc", "temporary:abc"):
            self.assertIsNone(self.turn(chat_id=temp).park_on_limit(ERR), temp)


if __name__ == "__main__":
    unittest.main()
