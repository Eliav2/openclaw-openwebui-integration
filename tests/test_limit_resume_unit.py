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
    async def test_park_writes_meta_and_index_and_arms_the_timer(self):
        self.owui.chat.chat["history"]["messages"]["q1"]["timestamp"] = 90
        await ocp._limit_park(self.conn, self.state, self.rec())
        rec = self.index()["a1"]
        self.assertEqual((rec["user_message_id"], rec["user_ts"]), ("q1", 90))
        self.assertEqual(self.owui.msgs()["a1"]["meta"][ocp.LIMIT_PARK_META]["reset_at"], RESET)
        self.arm.assert_called_once()

    async def test_a_newer_park_in_the_chat_replaces_the_older(self):
        await ocp._limit_park(self.conn, self.state, self.rec(message_id="a0", user_ts=1))
        await ocp._limit_park(self.conn, self.state, self.rec(user_ts=2))
        self.assertEqual(list(self.index()), ["a1"])

    async def test_reload_arms_the_timer_only_when_something_is_parked(self):
        await ocp._limit_reload(self.conn, self.state)
        self.arm.assert_not_called()
        await ocp._limit_park(self.conn, self.state, self.rec(user_ts=1))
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


class ReparkTests(_LimitCase):
    async def test_a_second_limit_parks_m_again(self):
        w = _TurnWriter(self.conn, session_key=self.KEY, chat_id=self.CHAT, user_id=self.USER,
                        run_id="r1", message_id="a1", takeover=True)
        w.limit_park = self.rec(user_message_id="q1", user_ts=90)
        w.finalize = mock.AsyncMock()
        later_err = "You've hit your session limit · resets 7:10pm (Asia/Jerusalem)"
        with mock.patch.object(ocp, "_limit_park", mock.AsyncMock()) as park:
            await w.end({"status": "failed", "lastRunError": later_err, "lastRunId": "r1"})
        note = w.finalize.await_args.kwargs["note"]
        self.assertIn("19:10", note, "the new reset, in the error's zone")
        rec = park.await_args.args[2]
        self.assertEqual(rec["note"], note)
        self.assertEqual((rec["message_id"], rec["user_message_id"]), ("a1", "q1"))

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
        base = dict(channel_id=None, owui_message_id="m1", owui_origin_chat_id="c1", chat_id="c1",
                    owui_origin_user_id="u1", session_key="k", text="hi", lang="he", text_yielded=False,
                    pipe=types.SimpleNamespace(valves=types.SimpleNamespace(STATE_DIR="")), conn=None)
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

    def test_other_errors_and_channels_do_not_park(self):
        self.assertIsNone(self.turn().park_on_limit("boom"))
        self.assertIsNone(self.turn(channel_id="ch1").park_on_limit(ERR))
        self.assertIsNone(self.turn(owui_message_id=None).park_on_limit(ERR))


if __name__ == "__main__":
    unittest.main()
