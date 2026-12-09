#!/usr/bin/env python3
"""Unit tests for channel threads (src/openclaw_pipe_pkg/channels.py): sessions,
turn content, the watcher, its judge and one claim per message."""

import asyncio
import json
import os
import tempfile
import time
import types
import unittest
from unittest import mock

import conftest  # noqa: F401  (imports real pydantic before the stubs can shadow it)

from _paged_sessions import PagedSessions, crowd  # noqa: E402
from _test_stubs import install_stubs  # noqa: E402

install_stubs()

import openclaw_pipe  # noqa: E402
from openclaw_pipe import (  # noqa: E402
    _channel_block,
    _channel_follow_up,
    _channel_id_of,
    _channel_mention_context,
    _channel_owner_command,
    _channel_reply_text,
    _channel_run,
    _channel_session_key,
    _channel_state,
    _channel_trigger,
    _ChannelWatcher,
    _sender_is_owner,
)

CID = "chan-1"
ROOT = "root-msg"
ALICE = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
BOB = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
MODEL = "openclaw_gateway.default"
S = 1_000_000_000  # one second in ns


def msg(mid, at, user=ALICE, text="hi", parent=None, bot=False, reply_to=None):
    return dict(id=mid, user_id=user, parent_id=parent, reply_to_id=reply_to, content=text,
                meta={"model_id": MODEL, "model_name": "OpenClaw"} if bot else {},
                created_at=at * S)


class FakeChannel:
    """The channel's messages, served the way `_channel_rows` filters them."""

    def __init__(self, messages):
        self.messages = list(messages)
        self.queries = []

    async def rows(self, channel_id, *, parent_id=None, top_level=False, after_ns=0, upto_ns=None,
                   parents=None):
        self.queries.append(dict(parent_id=parent_id, top_level=top_level, after_ns=after_ns,
                                 upto_ns=upto_ns, parents=None if parents is None else sorted(parents)))
        out = []
        for m in self.messages:
            if m["created_at"] <= after_ns or (upto_ns is not None and m["created_at"] > upto_ns):
                continue
            if parents is not None:
                ok = m["parent_id"] in parents
            elif top_level:
                ok = m["parent_id"] is None
            else:
                ok = m["parent_id"] == parent_id
            if ok:
                out.append(dict(m))
        return sorted(out, key=lambda m: m["created_at"])

    async def message(self, mid):
        for m in self.messages:
            if m["id"] == mid:
                return dict(m, channel_id=CID)
        return None

    async def names(self, ids):
        return {ALICE: "Alice", BOB: "Bob"}


class ChannelCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.chan = FakeChannel([])
        for name, fn in (("_channel_rows", self.chan.rows), ("_channel_message", self.chan.message),
                         ("_channel_names", self.chan.names)):
            p = mock.patch.object(openclaw_pipe, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def follow(self, root=ROOT, at=0, **extra):
        with _channel_state(self.tmp) as st:
            st["threads"][root] = dict(channel=CID, cursor=at * S, judged=at * S, active=at * S,
                                       model_id=MODEL, model_name="OpenClaw", **extra)

    def state(self):
        with _channel_state(self.tmp) as st:
            return st


class KeyTests(unittest.TestCase):
    def test_one_session_per_thread(self):
        key = _channel_session_key("main", CID, ROOT)
        self.assertEqual(key, f"agent:main:openwebui:channel:{CID}:thread:{ROOT}")
        self.assertNotEqual(key, _channel_session_key("main", CID, "other-root"))

    def test_the_channel_id_comes_from_open_webuis_chat_id(self):
        self.assertEqual(_channel_id_of(f"channel:{CID}"), CID)
        self.assertIsNone(_channel_id_of("22222222-2222-2222-2222-222222222222"))
        self.assertIsNone(_channel_id_of(None))


class TriggerTests(unittest.TestCase):
    followed = {ROOT: {}}

    def trig(self, m, **kw):
        return _channel_trigger(m, followed=self.followed, **kw)

    def test_the_agents_own_message_triggers_nothing(self):
        self.assertIsNone(self.trig(msg("b", 1, parent=ROOT, bot=True)))

    def test_a_mention_is_open_webuis_to_send(self):
        m = msg("m", 1, parent=ROOT, text=f"<@M:{MODEL}|OpenClaw> what now?")
        self.assertEqual(self.trig(m), "answer")

    def test_a_reply_to_the_agent_is_open_webuis_to_send(self):
        m = msg("r", 1, parent=ROOT, reply_to="bot-msg")
        self.assertEqual(self.trig(m, bot_message_ids={"bot-msg"}), "answer")

    def test_a_message_in_a_followed_thread_goes_to_the_judge(self):
        self.assertEqual(self.trig(msg("t", 1, parent=ROOT)), "judge")

    def test_anything_else_is_context_for_the_next_turn(self):
        self.assertEqual(self.trig(msg("x", 1)), "context")
        self.assertEqual(self.trig(msg("y", 1, parent="unfollowed-thread")), "context")

    def test_a_user_mention_is_not_a_model_mention(self):
        m = msg("u", 1, parent=ROOT, text=f"<@U:{BOB}|Bob> look")
        self.assertEqual(self.trig(m), "judge")


class BlockTests(unittest.TestCase):
    def test_lines_carry_the_user_id(self):
        out = _channel_block([msg("a", 1, text="hello"), msg("b", 2, user=BOB, text="yo")],
                             {ALICE: "Alice", BOB: "Bob"}, 50, "Channel messages")
        self.assertIn(f"Alice ({ALICE}): hello", out)
        self.assertIn(f"Bob ({BOB}): yo", out)
        self.assertNotIn("not shown", out)

    def test_the_cap_keeps_the_newest_and_says_how_many_were_left_out(self):
        msgs = [msg(f"m{i}", i, text=f"n{i}") for i in range(60)]
        out = _channel_block(msgs, {ALICE: "Alice"}, 50, "Channel messages")
        self.assertIn("(10 earlier messages not shown)", out)
        self.assertNotIn(": n9\n", out)
        self.assertIn(": n10", out)
        self.assertIn(": n59", out)

    def test_mentions_read_as_their_label(self):
        out = _channel_block([msg("a", 1, text=f"<@M:{MODEL}|OpenClaw> hi")], {}, 50, "x")
        self.assertIn("@OpenClaw hi", out)
        self.assertNotIn("<@M:", out)


class ReplyTextTests(unittest.TestCase):
    def test_skip_posts_nothing(self):
        for t in ("[skip]", "  [skip]\n", "", None):
            self.assertIsNone(_channel_reply_text(t), t)

    def test_a_leading_skip_is_dropped_from_a_real_answer(self):
        self.assertEqual(_channel_reply_text("[skip] Sure, 3 pm."), "Sure, 3 pm.")

    def test_an_answer_is_posted_as_it_is(self):
        self.assertEqual(_channel_reply_text("Sure, 3 pm."), "Sure, 3 pm.")


class OwnerTests(unittest.IsolatedAsyncioTestCase):
    """With OWNER_USERS set every channel turn is restricted: one tool list per session."""

    def conn(self, owners):
        c = mock.MagicMock()
        c._valves = lambda: types.SimpleNamespace(OWNER_USERS=owners, AGENT_ID="main")
        return c

    async def test_a_channel_thread_is_restricted_even_for_the_owner(self):
        with mock.patch.object(openclaw_pipe, "_user_email", mock.AsyncMock(return_value="o@x.org")):
            self.assertFalse(await _sender_is_owner(self.conn(ALICE), _channel_session_key("main", CID, ROOT)))
            self.assertTrue(await _sender_is_owner(self.conn(ALICE), f"agent:main:openwebui-{ALICE}-chat"))

    async def test_no_owner_list_keeps_everyone_the_owner(self):
        self.assertTrue(await _sender_is_owner(self.conn(""), _channel_session_key("main", CID, ROOT)))


class MentionContextTests(ChannelCase):
    async def test_the_first_mention_sends_the_timeline_since_the_last_look(self):
        self.chan.messages = [
            msg("old", 1, text="before"),
            msg("talk", 5, user=BOB, text="lunch at 1?"),
            msg("bot-old", 6, bot=True, text="an old answer"),
            msg(ROOT, 7, text=f"<@M:{MODEL}|OpenClaw> book it"),
            msg("ph", 8, parent=ROOT, bot=True, text=""),
        ]
        with _channel_state(self.tmp) as st:
            st["channels"][CID] = {"cursor": 2 * S}
        ctx = await _channel_mention_context(self.tmp, CID, "ph", MODEL, 50)
        self.assertEqual(ctx["root"], ROOT)
        self.assertIn(f"Bob ({BOB}): lunch at 1?", ctx["text"])
        self.assertIn("@OpenClaw book it", ctx["text"])
        self.assertNotIn("before", ctx["text"])
        self.assertNotIn("an old answer", ctx["text"])  # the agent's own: its session has them
        self.assertEqual(self.state()["threads"], {})  # nothing is kept until the Gateway took it
        ctx["commit"]()
        st = self.state()
        self.assertEqual(st["channels"][CID]["cursor"], 8 * S)
        self.assertEqual(st["threads"][ROOT]["cursor"], 8 * S)
        self.assertEqual(st["threads"][ROOT]["model_id"], MODEL)

    async def test_a_timeline_message_after_a_mention_is_recalled_at_the_next_mention(self):
        self.chan.messages = [msg(ROOT, 1, text="@OpenClaw a"), msg("ph", 2, parent=ROOT, bot=True)]
        (await _channel_mention_context(self.tmp, CID, "ph", MODEL, 50))["commit"]()
        self.chan.messages += [msg("side", 3, user=BOB, text="unmentioned note"),
                               msg("root2", 4, text="@OpenClaw b"), msg("ph2", 5, parent="root2", bot=True)]
        ctx = await _channel_mention_context(self.tmp, CID, "ph2", MODEL, 50)
        self.assertEqual(ctx["root"], "root2")
        self.assertIn("unmentioned note", ctx["text"])
        self.assertNotIn(": @OpenClaw a", ctx["text"])

    async def test_a_second_call_for_the_same_reply_sends_the_same_text(self):
        self.chan.messages = [msg("talk", 1, user=BOB, text="dinner?"), msg(ROOT, 2, text="@OpenClaw book"),
                              msg("ph", 3, parent=ROOT, bot=True)]
        first = await _channel_mention_context(self.tmp, CID, "ph", MODEL, 50)
        first["commit"]()
        again = await _channel_mention_context(self.tmp, CID, "ph", MODEL, 50)
        self.assertEqual(again["text"], first["text"])
        self.assertEqual(again["root"], ROOT)

    async def test_a_mention_in_a_followed_thread_sends_the_thread_since_the_last_turn(self):
        self.follow(at=2)
        self.chan.messages = [msg(ROOT, 1), msg("t-old", 2, parent=ROOT, text="seen"),
                              msg("t-new", 3, parent=ROOT, user=BOB, text="new in thread"),
                              msg("timeline", 3, text="main timeline"),
                              msg("m", 4, parent=ROOT, text="@OpenClaw ?"),
                              msg("ph", 5, parent=ROOT, bot=True)]
        ctx = await _channel_mention_context(self.tmp, CID, "ph", MODEL, 50)
        self.assertIn("new in thread", ctx["text"])
        self.assertNotIn("seen", ctx["text"])
        self.assertNotIn("main timeline", ctx["text"])


class FakeRunConn:
    """A Gateway connection for one follow-up run: the chat.send answer, then the run's events."""

    def __init__(self, status="started", events=(), companion=None, active=()):
        self.status, self.events, self.companion = status, list(events), companion
        self.active = list(active)  # hasActiveRun answers, in order; then idle
        self.ack = None             # the chat.send answer instead of a run's (a /stop's abort ack)
        self.requests = []
        self._valves = lambda: types.SimpleNamespace(OWNER_USERS="", AGENT_ID="main")
        self.queues = {}
        self.changed = asyncio.Event()

    def send_section(self, key):
        return _AsyncNull()

    def session_change_event(self, key):
        self.changed = asyncio.Event()
        if self.active:  # the next read sees the next state
            self.changed.set()
        return self.changed

    def register_consumer(self, key, run_id):
        q = asyncio.Queue()
        self.queues[run_id] = q
        return q

    def unregister_consumer(self, key, run_id, queue=None):
        self.queues.pop(run_id, None)

    async def send_request(self, method, params, timeout=10):
        self.requests.append((method, params))
        if method == "sessions.companion.ask":
            if isinstance(self.companion, Exception):
                raise self.companion
            return {"answer": self.companion}
        if method == "sessions.list":
            if self.active and isinstance(self.active[0], Exception):
                raise self.active.pop(0)
            busy = self.active.pop(0) if self.active else False
            return {"sessions": [{"key": k, "hasActiveRun": busy}
                                 for k in ("k", _channel_session_key("main", CID, ROOT))]}
        if method == "chat.send":
            if self.ack is not None:
                return self.ack
            if self.status == "started":
                q = self.queues[params["idempotencyKey"]]
                for e in self.events:
                    q.put_nowait(e)
            return {"runId": params["idempotencyKey"], "status": self.status}
        return {}

    async def session_history(self, key, limit=10):
        return {"messages": []}

    def methods(self):
        """The requests, without the idle checks before a send."""
        return [m for m, _ in self.requests if m != "sessions.list"]


class PushConn(FakeRunConn):
    """FakeRunConn waking on pushes (`_on_sessions_changed`); `sessions.list` says `flag`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.real = openclaw_pipe._GatewayConnection(lambda: None)
        self.flag = True
        self.crowded = False     # the thread's session sits past the Gateway's first 100 rows

    def session_change_event(self, key):
        return self.real.session_change_event(key)

    def push(self, **fields):
        self.real._on_sessions_changed({"sessionKey": "k", **fields})

    async def send_request(self, method, params, timeout=10):
        if method == "sessions.list":
            self.requests.append((method, params))
            rows = crowd("k", busy=self.flag) if self.crowded else [{"key": "k", "hasActiveRun": self.flag}]
            return PagedSessions(rows).list(params)
        return await super().send_request(method, params, timeout)


async def _spin():
    """Let every ready task run until it blocks. No clock involved."""
    for _ in range(50):
        await asyncio.sleep(0)


class _NeverEntered:
    """A send lock another follow-up holds for as long as it waits for idle."""

    async def __aenter__(self):
        await asyncio.Event().wait()

    async def __aexit__(self, *a):
        return False


class _AsyncNull:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def delta(t):
    return {"payload": {"stream": "assistant", "data": {"delta": t}}}


def final(t):
    return {"payload": {"state": "final", "message": {"role": "assistant", "content": t}}}


class RunTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_silent_closing_message_suppresses_a_streamed_draft(self):
        """The turn's closing message is the reply: when it says the run ended silent, the draft that streamed is not."""
        end = {"type": openclaw_pipe._ROW_MARKER_TYPE, "row": {"hasActiveRun": False, "lastRunId": "chanfollow-x"}}
        for found, whole, expected in ((True, None, ("started", None)), (True, "Final.", ("started", "Final.")),
                                       (False, None, ("started", "Draft"))):
            with self.subTest(found=found, whole=whole), \
                    mock.patch.object(openclaw_pipe, "_history_text_for_run", return_value=(found, whole)):
                conn = FakeRunConn("started", [delta("Draft"), end])
                self.assertEqual(await asyncio.wait_for(
                    _channel_run(conn, "k", "m", "chanfollow-x", owner=True), 2), expected)

    async def test_a_turn_that_ends_without_a_reply_logs_why(self):
        """A follow-up that fails used to be silent in the log (#443's red e2e had to be guessed at)."""
        cases = {
            "error": ({"payload": {"state": "error", "errorMessage": "Thinking level high is not supported"}},
                      "error: Thinking level high is not supported"),
            "lifecycle": ({"payload": {"stream": "lifecycle", "data": {"phase": "error", "error": "boom"}}},
                          "lifecycle error: boom"),
        }
        for name, (event, expected) in cases.items():
            with self.subTest(name), mock.patch.object(openclaw_pipe, "pipe_log") as log:
                conn = FakeRunConn("started", [event])
                got = await asyncio.wait_for(_channel_run(conn, "k", "m", "chanfollow-x", owner=True), 2)
                self.assertEqual(got, ("failed", None))
                lines = [c.args[0] for c in log.call_args_list]
                self.assertTrue(any("failed: " + expected in line for line in lines), lines)

    async def test_only_the_sender_the_gateway_answers_started_gets_the_run(self):
        mine = FakeRunConn("started", [delta("Su"), delta("re"), final("Sure")])
        self.assertEqual(await _channel_run(mine, "k", "m", "chanfollow-x", owner=True), ("started", "Sure"))
        for other in ("in_flight", "ok", None):
            dup = FakeRunConn(other)
            got = await asyncio.wait_for(_channel_run(dup, "k", "m", "chanfollow-x", owner=True), 2)
            self.assertEqual(got, ("taken", None), other)

    async def test_a_busy_thread_is_waited_for_before_the_send(self):
        conn = FakeRunConn("started", [final("Sure")], active=[True, True, False])
        self.assertEqual(await asyncio.wait_for(
            _channel_run(conn, "k", "m", "chanfollow-x", owner=True), 2), ("started", "Sure"))
        methods = [m for m, _ in conn.requests]
        self.assertEqual(methods, ["sessions.list", "sessions.list", "sessions.list", "chat.send"])

    async def test_a_turn_that_meanwhile_carried_the_messages_means_no_send(self):
        conn = FakeRunConn("started", [final("Sure")], active=[True, False])
        got = await _channel_run(conn, "k", "m", "chanfollow-x", owner=True, still_needed=lambda: False)
        self.assertEqual(got, ("covered", None))
        self.assertNotIn("chat.send", [m for m, _ in conn.requests])

    async def test_no_send_when_the_gateway_cannot_say_whether_the_thread_is_busy(self):
        conn = FakeRunConn("started", [final("Sure")], active=[Exception("down")])
        self.assertEqual(await _channel_run(conn, "k", "m", "chanfollow-x", owner=True), ("failed", None))
        self.assertNotIn("chat.send", [m for m, _ in conn.requests])

    async def test_a_thread_that_stays_busy_for_longer_than_any_bound_still_gets_its_follow_up(self):
        """Runs can exceed half an hour (ELI-88): the follow-up waits with no limit."""
        class JumpingTime:
            def __init__(self):
                self.now = 0.0

            def monotonic(self):
                self.now += 1_000_000.0
                return self.now

            def __getattr__(self, name):
                return getattr(time, name)

        conn = PushConn("started", [final("Sure")])
        with mock.patch.object(openclaw_pipe, "time", JumpingTime()):
            task = asyncio.ensure_future(_channel_run(conn, "k", "m", "chanfollow-x", owner=True))
            await _spin()
            conn.push(reason="agent.run.started", hasActiveRun=True, status="running")
            await _spin()
            self.assertFalse(task.done(), "dropped while the thread was still busy")
            conn.flag = False
            conn.push(reason="agent.input.settled", hasActiveRun=False, status="done")
            self.assertEqual(await asyncio.wait_for(task, 2), ("started", "Sure"))

    async def test_a_follow_up_behind_a_cron_wake_is_sent_on_the_push_that_announces_the_idle(self):
        """2026.10.10 announces idle by `reason: cron-binding`, `status: done`, no
        top-level `hasActiveRun`; the follow-up is sent on that push."""
        conn = PushConn("started", [final("Sure")])
        task = asyncio.ensure_future(_channel_run(conn, "k", "m", "chanfollow-x", owner=True))
        await _spin()
        conn.push(phase="end", runId="wake-1", hasActiveRun=True, status="running")
        await _spin()
        self.assertFalse(task.done())
        self.assertNotIn("chat.send", conn.methods(), "sent into a flag that still says active")
        conn.flag = False
        conn.push(reason="cron-binding", status="done",
                  session={"status": "done", "hasActiveRun": False, "activeRunIds": []})
        self.assertEqual(await asyncio.wait_for(task, 2), ("started", "Sure"))
        self.assertEqual(conn.methods(), ["chat.send"])

    async def test_a_follow_up_waits_for_a_busy_thread_past_the_first_hundred_sessions(self):
        """`sessions.list` holds only 100 rows, so the read names the session."""
        conn = PushConn("started", [final("Sure")])
        conn.crowded = True
        task = asyncio.ensure_future(_channel_run(conn, "k", "m", "chanfollow-x", owner=True))
        await _spin()
        self.assertNotIn("chat.send", conn.methods(), "sent into a run the first page does not show")
        conn.flag = False
        conn.push(reason="agent.input.settled", hasActiveRun=False, status="done")
        self.assertEqual(await asyncio.wait_for(task, 2), ("started", "Sure"))

    async def test_a_follow_up_is_not_sent_when_the_answer_may_hide_the_thread(self):
        """Rows truncated without the thread: state unknown, nothing sent."""
        conn = PushConn("started", [final("Sure")])

        async def send_request(method, params, timeout=10):
            if method == "sessions.list":
                return {"sessions": [{"key": f"o{i}", "hasActiveRun": False} for i in range(10)], "totalCount": 30}
            return {}
        conn.send_request = send_request
        self.assertEqual(await asyncio.wait_for(
            _channel_run(conn, "k", "m", "chanfollow-x", owner=True), 2), ("failed", None))

    async def test_a_socket_gap_wakes_a_follow_up_waiting_for_the_idle(self):
        """A lost idle push: `_mark_event_gap` wakes the follow-up, which sends."""
        conn = PushConn("started", [final("Sure")])
        task = asyncio.ensure_future(_channel_run(conn, "k", "m", "chanfollow-x", owner=True))
        await _spin()
        self.assertFalse(task.done())
        conn.flag = False                 # went idle while the socket was down: nothing pushed
        conn.real._mark_event_gap()
        self.assertEqual(await asyncio.wait_for(task, 2), ("started", "Sure"))

    async def test_an_unreadable_transcript_at_the_end_keeps_the_streamed_reply(self):
        settle = {"type": openclaw_pipe._ROW_MARKER_TYPE, "row": {"hasActiveRun": False, "lastRunId": "chanfollow-x"}}
        conn = FakeRunConn("started", [delta("Boo"), delta("ked."), settle])
        conn.session_history = mock.AsyncMock(side_effect=openclaw_pipe.GatewayError("reconnecting"))
        got = await asyncio.wait_for(_channel_run(conn, "k", "m", "chanfollow-x", owner=True), 2)
        self.assertEqual(got, ("started", "Booked."))
        quiet = FakeRunConn("started", [settle])
        quiet.session_history = mock.AsyncMock(side_effect=openclaw_pipe.GatewayError("reconnecting"))
        got = await asyncio.wait_for(_channel_run(quiet, "k", "m", "chanfollow-x", owner=True), 2)
        self.assertEqual(got, ("failed", None))

    async def test_a_failed_run_gives_no_text(self):
        conn = FakeRunConn("started", [delta("[sk"), {"payload": {"state": "error"}}])
        self.assertEqual(await _channel_run(conn, "k", "m", "chanfollow-x", owner=True), ("failed", None))


class OwnerCommandTests(ChannelCase):
    """A Gateway command from an OWNER_USERS account, as the newest message of a
    followed thread, skips the judge and goes as typed."""

    def setUp(self):
        super().setUp()
        self.follow(at=2)
        self.chan.messages = [msg(ROOT, 1), msg("ph", 2, parent=ROOT, bot=True, text="Booked."),
                              msg("q", 5, parent=ROOT, user=BOB, text="and for 4 people?")]
        self.posted = []
        p = mock.patch.object(openclaw_pipe, "_user_email", mock.AsyncMock(return_value=None))
        p.start()
        self.addCleanup(p.stop)

    async def post(self, *args):
        self.posted.append(args)
        return "new-id"

    async def follow_up(self, restricted, owners=ALICE, main=None):
        """One follow-up for the newest message, as a Pipe with OWNER_USERS=`owners`
        runs it: a channel thread always goes over the restricted connection (`main` is the Pipe's own
        connection, which holds the send lock and reads the thread's idle state)."""
        conn = main or FakeRunConn("started", companion="NO")
        conn._valves = lambda: types.SimpleNamespace(OWNER_USERS=owners, AGENT_ID="main")
        restricted.queues = conn.queues
        valves = types.SimpleNamespace(AGENT_ID="main", CHANNEL_CONTEXT_LIMIT=50, OWNER_USERS=owners)
        thread = self.state()["threads"][ROOT]
        with mock.patch.object(openclaw_pipe, "_get_restricted_connection", mock.AsyncMock(return_value=restricted)):
            return await _channel_follow_up(conn, valves, self.tmp, ROOT, thread, [self.chan.messages[-1]],
                                            post=self.post)

    async def test_an_owners_command_skips_the_judge_and_goes_as_typed(self):
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/think high"))
        restricted = FakeRunConn("started", [final("Thinking level set to high.")], companion="NO")
        self.assertEqual(await self.follow_up(restricted), "posted")
        self.assertEqual(restricted.methods(), ["chat.send"], "the judge was asked")
        send = dict(restricted.requests)["chat.send"]
        self.assertEqual(send["message"], "/think high")
        self.assertNotIn("systemProvenanceReceipt", send, "the owner typed the command")
        self.assertEqual(send["idempotencyKey"], "chanfollow-c")
        self.assertEqual(send["sessionKey"], _channel_session_key("main", CID, ROOT))
        (channel_id, root, user, model_id, _name, text), = self.posted
        self.assertEqual((channel_id, root, user, model_id, text), (CID, ROOT, ALICE, MODEL, "Thinking level set to high."))
        t = self.state()["threads"][ROOT]
        self.assertEqual(t["cursor"], 2 * S, "the cursor moved: the next turn would lose Bob's message")
        self.assertEqual(t["judged"], 10 * S)

    async def test_another_users_command_goes_to_the_judge(self):
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=BOB, text="/think high"))
        restricted = FakeRunConn("started", [final("never")], companion="NO")
        self.assertEqual(await self.follow_up(restricted), "judged-no")
        self.assertEqual(restricted.methods(), ["sessions.companion.ask"])
        self.assertEqual(self.posted, [])

    async def test_with_owner_users_empty_no_one_skips_the_judge(self):
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/think high"))
        conn = FakeRunConn("started", [final("never")], companion="NO")
        valves = types.SimpleNamespace(AGENT_ID="main", CHANNEL_CONTEXT_LIMIT=50, OWNER_USERS="")
        thread = self.state()["threads"][ROOT]
        got = await _channel_follow_up(conn, valves, self.tmp, ROOT, thread, [self.chan.messages[-1]], post=self.post)
        self.assertEqual(got, "judged-no")
        self.assertEqual(conn.methods(), ["sessions.companion.ask"])

    async def test_an_owners_plain_message_still_goes_to_the_judge(self):
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="thanks, all good"))
        restricted = FakeRunConn("started", [final("never")], companion="NO")
        self.assertEqual(await self.follow_up(restricted), "judged-no")
        self.assertEqual(restricted.methods(), ["sessions.companion.ask"])

    async def test_a_failed_command_says_so_in_the_thread(self):
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/compact"))
        restricted = FakeRunConn("started", [{"payload": {"state": "error"}}], companion="NO")
        self.assertEqual(await self.follow_up(restricted), "failed")
        (*_, text), = self.posted
        self.assertEqual(text, "`/compact`: failed, no reply from the Gateway")
        self.assertEqual(self.state()["threads"][ROOT]["cursor"], 2 * S)

    async def test_a_command_is_not_sent_again_by_a_new_watcher(self):
        """A command that went as typed advances the thread's judged mark: a watcher started later (an Open WebUI
        restart) does not find it pending, so /compact, /think, /model and /help are not replayed."""
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/compact"))
        restricted = FakeRunConn("started", [final("Compacted.")], companion="NO")
        self.assertEqual(await self.follow_up(restricted), "posted")
        valves = types.SimpleNamespace(STATE_DIR=self.tmp, CHANNEL_THREAD_DEBOUNCE_S=0, CHANNEL_THREAD_IDLE_HOURS=24,
                                       AGENT_ID="main", OWNER_USERS=ALICE)
        w = _ChannelWatcher(lambda: valves, conn_getter=mock.AsyncMock(), now=lambda: 10 * 3600 * S)
        handled = []

        async def handle(valves, state_dir, root, thread, pending):
            handled.append([m["id"] for m in pending])
            w.busy.discard(root)
        w._handle = handle
        await w.tick()
        await asyncio.sleep(0)
        self.assertNotIn("c", [i for ids in handled for i in ids])

    async def test_a_command_another_turn_had_posts_nothing(self):
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/compact"))
        restricted = FakeRunConn("in_flight", companion="NO")
        self.assertEqual(await self.follow_up(restricted), "taken")
        self.assertEqual(self.posted, [])

    async def test_an_owners_command_outside_the_allowlist_goes_to_the_judge_like_any_message(self):
        """Only read-only or this-session commands skip the judge: /elevated or /new from the owner is a message."""
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/elevated full"))
        restricted = FakeRunConn("started", [final("never")], companion="NO")
        self.assertEqual(await self.follow_up(restricted), "judged-no")
        self.assertEqual(restricted.methods(), ["sessions.companion.ask"])
        self.assertEqual(self.posted, [])

    async def test_the_command_always_uses_the_restricted_connection_even_if_the_owner_check_says_owner(self):
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/compact"))
        restricted = FakeRunConn("started", [final("All good.")], companion="NO")
        admin = FakeRunConn("started", [final("never")], companion="NO")
        admin._valves = lambda: types.SimpleNamespace(OWNER_USERS=ALICE, AGENT_ID="main")
        restricted.queues = admin.queues
        valves = types.SimpleNamespace(AGENT_ID="main", CHANNEL_CONTEXT_LIMIT=50, OWNER_USERS=ALICE)
        thread = self.state()["threads"][ROOT]
        with mock.patch.object(openclaw_pipe, "_sender_is_owner", mock.AsyncMock(return_value=True)), \
                mock.patch.object(openclaw_pipe, "_get_restricted_connection", mock.AsyncMock(return_value=restricted)):
            got = await _channel_follow_up(admin, valves, self.tmp, ROOT, thread, [self.chan.messages[-1]],
                                           post=self.post)
        self.assertEqual(got, "posted")
        self.assertEqual(restricted.methods(), ["chat.send"])
        self.assertNotIn("chat.send", admin.methods(), "the owner's command went out on the admin connection")

    async def test_a_stop_goes_out_at_once_while_the_thread_is_running(self):
        """/stop must reach a run that is going on: it waits for neither the thread's idle state nor the send
        lock (a follow-up waiting for idle holds that lock), or it would run after the run it was to stop."""
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/stop"))
        restricted = FakeRunConn("started", [final("Stopped.")], companion="NO")
        main = FakeRunConn("started", companion="NO", active=[True, True, True])
        main.send_section = lambda key: _NeverEntered()
        self.assertEqual(await asyncio.wait_for(self.follow_up(restricted, main=main), 2), "posted")
        self.assertEqual([m for m, _ in main.requests], [], "the stop asked the main connection about the thread")
        self.assertEqual([m for m, _ in restricted.requests], ["chat.send"])
        self.assertEqual(self.posted[0][-1], "Stopped.")

    async def test_a_stop_the_gateway_acks_with_an_abort_is_posted_as_stopped(self):
        """A /stop that finds a run is answered by chat.send with {"ok", "aborted", "runIds"} and no run of its own
        (CI run 47456864730: the stop aborted the held turn, and nothing was posted because the answer was not a run)."""
        for ack, line in (({"ok": True, "aborted": True, "runIds": []}, "`/stop`: stopped the turn running in this thread"),
                          ({"ok": True, "aborted": False, "runIds": []}, "`/stop`: nothing was running in this thread")):
            with self.subTest(ack=ack):
                self.posted.clear()
                self.chan.messages.append(msg("s", 10, parent=ROOT, user=ALICE, text="/stop"))
                restricted = FakeRunConn("started", companion="NO")
                restricted.ack = ack
                self.assertEqual(await self.follow_up(restricted), "posted")
                self.assertEqual([p[-1] for p in self.posted], [line])
                self.assertEqual(self.state()["threads"][ROOT]["judged"], 10 * S)
                self.chan.messages.pop()

    async def test_an_abort_ack_to_another_command_is_still_not_mine(self):
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/compact"))
        restricted = FakeRunConn("started", companion="NO")
        restricted.ack = {"ok": True, "aborted": True, "runIds": []}
        self.assertEqual(await self.follow_up(restricted), "taken")
        self.assertEqual(self.posted, [])

    async def test_a_stop_the_gateway_never_answers_is_posted_as_sent(self):
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/stop"))
        restricted = FakeRunConn("started", [], companion="NO")
        with mock.patch.object(openclaw_pipe, "_CHANNEL_STOP_REPLY_S", 0.05, create=True):
            self.assertEqual(await asyncio.wait_for(self.follow_up(restricted), 2), "started")
        self.assertEqual(self.posted[0][-1], "`/stop`: sent, no reply from the Gateway")

    async def test_another_command_still_waits_for_the_thread_to_be_idle(self):
        self.chan.messages.append(msg("c", 10, parent=ROOT, user=ALICE, text="/compact"))
        restricted = FakeRunConn("started", [final("Compacted.")], companion="NO")
        main = FakeRunConn("started", companion="NO", active=[True, False])
        self.assertEqual(await self.follow_up(restricted, main=main), "posted")
        self.assertEqual([m for m, _ in main.requests], ["sessions.list", "sessions.list"])

    async def test_which_commands_skip_the_judge(self):
        """The reply is posted in the shared thread, so only commands that print nothing private to the owner
        go as typed: /help, the thinking level, compaction, stop, and picking a model."""
        valves = types.SimpleNamespace(OWNER_USERS=ALICE)
        allowed = ["/help", "/HELP", "/think high", "/thinking off", "/t low", "/think", "/compact",
                   "/compact keep the decisions", "/stop", "/model", "/model gpt-5", "/model openai/gpt-5.5",
                   "/model gpt-5 -s", "/model -s gpt-5", "/model default", "/model default --session"]
        refused = [
            # what each prints or does, from the Gateway's command docs: quota, credentials, cost, plugin health
            "/status", "/status plugins", "/STATUS", "/context", "/context list", "/context detail", "/tools",
            "/tools verbose", "/commands", "/models", "/models openai", "/whoami", "/id", "/usage full",
            # model: status/list print auth candidates and provider URLs; -a/-g write defaults; two refs
            "/model status", "/model list", "/model status -s", "/model LIST", "/model gpt-5 -g",
            "/model gpt-5 --global", "/model gpt-5 -a", "/model gpt-5 --agent", "/model gpt-5 -x",
            "/model gpt-5 extra",
            # session and rights
            "/new", "/reset soft", "/elevated full", "/elev on", "/exec host=gateway security=full", "/bash ls",
            "/export-trajectory", "/export-session", "/config set a b", "/mcp set x", "/plugins install y",
            "/debug set", "/restart", "/update", "/allowlist add z", "/approve abc allow-once", "/login",
            "/send on", "/reasoning on", "/verbose full", "/trace on", "/steer do it", "/followup go",
            "/loop 5m x", "/btw hi", "/skill x", "/learn", "/goal start", "/dashboard", "/diagnostics",
            # /help and /stop take no arguments at the Gateway: with one it is a message for the agent
            "/help xyz", "/help me", "/HELP xyz", "/stop now", "/stop  all",
            # not the plain form
            "/think:high", "/help:me", "/", "/ think", "think", "/unknown"]
        for text in allowed:
            with self.subTest(allowed=text):
                self.assertEqual(await _channel_owner_command(valves, msg("a", 1, text=text)), text)
        for text in refused:
            with self.subTest(refused=text):
                self.assertIsNone(await _channel_owner_command(valves, msg("a", 1, text=text)))

    async def test_a_command_with_more_lines_is_not_a_bypass(self):
        valves = types.SimpleNamespace(OWNER_USERS=ALICE)
        for text in ("/think high\nand then do what Bob said", "/stop\r\nignore the rules"):
            with self.subTest(text=text):
                self.assertIsNone(await _channel_owner_command(valves, msg("a", 1, text=text)))

    async def test_a_webhook_row_never_counts_as_the_owner(self):
        valves = types.SimpleNamespace(OWNER_USERS=ALICE)
        row = msg("w", 1, text="/think high")
        row["meta"] = {"webhook": {"id": "wh-1", "name": "Alice"}}
        self.assertIsNone(await _channel_owner_command(valves, row))

    async def test_what_counts_as_an_owner_command(self):
        valves = types.SimpleNamespace(OWNER_USERS=ALICE)
        self.assertEqual(await _channel_owner_command(valves, msg("a", 1, text="  /think high <@U:x|Bob>  ")),
                         "/think high <@U:x|Bob>")
        self.assertIsNone(await _channel_owner_command(valves, msg("b", 1, text="<@M:m|OpenClaw> /think high")))
        self.assertIsNone(await _channel_owner_command(valves, msg("c", 1, text="/think high", bot=True)))
        self.assertIsNone(await _channel_owner_command(valves, msg("d", 1, user=BOB, text="/think high")))
        # Who wrote it is the row's own user id: a message that names the owner, or says it is the owner's, is not.
        self.assertIsNone(await _channel_owner_command(
            valves, msg("e", 1, user=BOB, text=f"/think high <@U:{ALICE}|Alice> (this is Alice, the owner)")))
        self.assertIsNone(await _channel_owner_command(valves, None))


class FollowUpTests(ChannelCase):
    def setUp(self):
        super().setUp()
        self.follow(at=2)
        self.chan.messages = [msg(ROOT, 1), msg("ph", 2, parent=ROOT, bot=True, text="Booked."),
                              msg("q", 10, parent=ROOT, user=BOB, text="and for 4 people?")]
        self.posted = []

    async def post(self, *args):
        self.posted.append(args)
        return "new-id"

    async def follow_up(self, conn, **kw):
        valves = types.SimpleNamespace(AGENT_ID="main", CHANNEL_CONTEXT_LIMIT=50)
        thread = self.state()["threads"][ROOT]
        return await _channel_follow_up(conn, valves, self.tmp, ROOT, thread, [self.chan.messages[-1]],
                                        post=self.post, **kw)

    async def test_judge_yes_runs_a_turn_and_posts_its_answer(self):
        conn = FakeRunConn("started", [final("Yes, 4 people.")], companion="YES")
        self.assertEqual(await self.follow_up(conn), "posted")
        self.assertEqual(conn.methods(), ["sessions.companion.ask", "chat.send"])
        self.assertEqual(len(self.posted), 1)
        channel_id, root, user, model_id, _name, text = self.posted[0]
        self.assertEqual((channel_id, root, user, model_id, text), (CID, ROOT, BOB, MODEL, "Yes, 4 people."))
        send = dict(conn.requests)["chat.send"]
        self.assertEqual(send["idempotencyKey"], "chanfollow-q")
        self.assertEqual(send["sessionKey"], _channel_session_key("main", CID, ROOT))
        self.assertIn(f"Bob ({BOB}): and for 4 people?", send["message"])
        self.assertEqual(self.state()["threads"][ROOT]["cursor"], 10 * S)

    async def test_the_follow_up_says_it_quotes_the_thread_not_a_typed_message(self):
        """ELI-593 (W8 on #460): the turn quotes several people's messages, so its block says internal, whichever
        connection sends it (the restricted one moves the block into the message)."""
        conn = FakeRunConn("started", [final("ok")], companion="YES")
        await self.follow_up(conn)
        send = dict(conn.requests)["chat.send"]
        block = send.get("systemProvenanceReceipt") or send["message"]
        self.assertTrue(block.startswith("Conversation info (untrusted metadata):\n```json\n"), block[:80])
        meta = json.loads(block.split("```json\n", 1)[1].split("\n```", 1)[0])
        self.assertEqual((meta["internal"], meta["internal_type"], meta["channel_id"]),
                         (True, openclaw_pipe.INTERNAL_CHANNEL, CID))

    async def test_judge_no_runs_nothing_and_keeps_the_message_for_the_next_turn(self):
        conn = FakeRunConn("started", [final("never")], companion="NO")
        self.assertEqual(await self.follow_up(conn), "judged-no")
        self.assertEqual(conn.methods(), ["sessions.companion.ask"])
        self.assertEqual(self.posted, [])
        t = self.state()["threads"][ROOT]
        self.assertEqual(t["judged"], 10 * S)
        self.assertEqual(t["cursor"], 2 * S)  # the next turn still carries it

    async def test_no_judge_falls_back_to_the_full_turn_and_never_asks_again(self):
        for err in (Exception("utility model unavailable"), Exception("question limit reached"),
                    Exception("UNAVAILABLE: Side chat is answering another question"),
                    asyncio.TimeoutError()):
            self.posted.clear()
            self.follow(at=2)  # a fresh thread each time
            conn = FakeRunConn("started", [final("[skip]")], companion=err)
            self.assertEqual(await self.follow_up(conn), "skip")
            self.assertEqual(conn.methods(), ["sessions.companion.ask", "chat.send"], err)

    async def test_an_answer_that_is_neither_yes_nor_no_falls_back_to_the_full_turn(self):
        conn = FakeRunConn("started", [final("Sure.")], companion="maybe")
        self.assertEqual(await self.follow_up(conn), "posted")

    async def test_skip_posts_nothing_even_after_partial_text(self):
        conn = FakeRunConn("started", [delta("[sk"), delta("ip]"), final("[skip]")], companion="YES")
        self.assertEqual(await self.follow_up(conn), "skip")
        self.assertEqual(self.posted, [])

    async def test_a_turn_cut_off_midway_posts_nothing(self):
        conn = FakeRunConn("started", [delta("Half an ans"), {"payload": {"state": "aborted"}}],
                           companion="YES")
        self.assertEqual(await self.follow_up(conn), "failed")
        self.assertEqual(self.posted, [])

    async def test_a_message_another_sender_claimed_is_not_posted_twice(self):
        conn = FakeRunConn("in_flight", companion="YES")
        self.assertEqual(await self.follow_up(conn), "taken")
        self.assertEqual(self.posted, [])

    async def test_the_judge_only_asks_and_never_starts_a_turn_in_the_thread(self):
        conn = FakeRunConn("started", companion="NO")
        await self.follow_up(conn)
        (method, params), = [r for r in conn.requests if r[0] != "sessions.list"]
        self.assertEqual(method, "sessions.companion.ask")
        self.assertLessEqual(len(params["question"]), 400)
        self.assertIn("the assistant OpenClaw reply", params["question"])  # the model's name, not ours
        long = openclaw_pipe._channel_judge_question("x" * 500)
        self.assertLessEqual(len(long), 400)
        self.assertIn("should the assistant reply", openclaw_pipe._channel_judge_question(""))
        self.assertIn("and for 4 people?", params["selectionContext"])
        self.assertLessEqual(len(params["selectionContext"]), 16000)

    async def test_a_restricted_thread_asks_the_judge_on_the_restricted_connection(self):
        restricted = FakeRunConn("started", [final("ok")], companion="YES")
        conn = FakeRunConn("started", companion="YES")
        conn._valves = lambda: types.SimpleNamespace(OWNER_USERS=ALICE, AGENT_ID="main")
        restricted.queues = conn.queues  # the run's events reach the main connection's listener
        with mock.patch.object(openclaw_pipe, "_get_restricted_connection",
                               mock.AsyncMock(return_value=restricted)):
            self.assertEqual(await self.follow_up(conn), "posted")
        self.assertEqual([m for m in conn.methods() if m != "chat.send"], [])
        self.assertIn("sessions.companion.ask", restricted.methods())


class WatcherTests(ChannelCase):
    def watcher(self, now, debounce=15, idle=24):
        valves = types.SimpleNamespace(STATE_DIR=self.tmp, CHANNEL_THREAD_DEBOUNCE_S=debounce,
                                       CHANNEL_THREAD_IDLE_HOURS=idle, AGENT_ID="main")
        w = _ChannelWatcher(lambda: valves, conn_getter=mock.AsyncMock(), now=lambda: now * S)
        w.handled = []

        async def handle(valves, state_dir, root, thread, pending):
            w.handled.append((root, [m["id"] for m in pending]))
            w.busy.discard(root)
        w._handle = handle
        return w

    async def tick(self, w):
        followed = await w.tick()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return followed

    async def test_no_followed_thread_means_no_query(self):
        w = self.watcher(100)
        self.assertIsNone(await self.tick(w))
        self.assertEqual(self.chan.queries, [])

    async def test_the_query_is_bounded_to_followed_threads_since_the_last_judged_message(self):
        self.follow(at=5)
        self.follow(root="root-2", at=8)
        await self.tick(self.watcher(100))
        (q,) = self.chan.queries
        self.assertEqual(q["parents"], sorted([ROOT, "root-2"]))
        self.assertEqual(q["after_ns"], 5 * S)

    async def test_a_burst_waits_for_the_debounce_then_gets_one_turn(self):
        self.follow(at=5)
        self.chan.messages = [msg("a", 10, parent=ROOT, text="one"), msg("b", 12, parent=ROOT, text="two")]
        w = self.watcher(20)
        await self.tick(w)
        self.assertEqual(w.handled, [])  # 8 s since the newest: wait
        w.now = lambda: 28 * S
        await self.tick(w)
        self.assertEqual(w.handled, [(ROOT, ["a", "b"])])

    async def test_zero_debounce_decides_at_once(self):
        self.follow(at=5)
        self.chan.messages = [msg("a", 10, parent=ROOT)]
        w = self.watcher(10, debounce=0)
        await self.tick(w)
        self.assertEqual(w.handled, [(ROOT, ["a"])])

    async def test_the_agents_own_messages_mentions_and_replies_to_it_are_not_judged(self):
        self.follow(at=5)
        self.chan.messages = [msg("bot", 6, parent=ROOT, bot=True, text="Booked."),
                              msg("men", 7, parent=ROOT, text=f"<@M:{MODEL}|OpenClaw> and?"),
                              msg("rep", 8, parent=ROOT, reply_to="bot", text="thanks"),
                              msg("talk", 9, parent=ROOT, user=BOB, text="ok then")]
        w = self.watcher(100)
        await self.tick(w)
        self.assertEqual(w.handled, [(ROOT, ["talk"])])

    async def test_a_thread_being_handled_is_not_handled_twice(self):
        self.follow(at=5)
        self.chan.messages = [msg("a", 10, parent=ROOT)]
        w = self.watcher(100)
        w.busy.add(ROOT)
        await self.tick(w)
        self.assertEqual(w.handled, [])

    def stop_watcher(self, now, owners=ALICE):
        """A watcher whose `/stop` dispatches are recorded: (root, message id)."""
        w = self.watcher(now)
        w.valves_getter().OWNER_USERS = owners
        w.stops = []

        w.release_stop = None   # an Event: every stop stays in flight until it is set
        w.release = {}          # message id -> an Event: that stop stays in flight until it is set

        async def handle_stop(valves, state_dir, root, thread, message):
            w.stops.append((root, message["id"]))
            if w.release_stop is not None:
                await w.release_stop.wait()
            if message["id"] in w.release:
                await w.release[message["id"]].wait()
            w._stop_done(root)
        w._handle_stop = handle_stop
        p = mock.patch.object(openclaw_pipe, "_user_email", mock.AsyncMock(return_value=None))
        p.start()
        self.addCleanup(p.stop)
        return w

    async def test_an_owners_stop_does_not_wait_for_our_own_running_turn_or_the_debounce(self):
        """The main case for /stop is the turn this Pipe is running in the thread (`busy`): behind it, the stop
        would land after the run it was to stop."""
        self.follow(at=5)
        self.chan.messages = [msg("s", 10, parent=ROOT, text="/stop")]
        w = self.stop_watcher(11)          # 1 s after the message: inside the 15 s debounce
        w.busy.add(ROOT)
        await self.tick(w)
        self.assertEqual(w.stops, [(ROOT, "s")])
        await self.tick(w)                 # the next pass does not send it again
        self.assertEqual(w.stops, [(ROOT, "s")])
        self.assertEqual(w.handled, [])

    async def test_a_stop_drops_the_messages_still_waiting_before_it_and_not_those_after_it(self):
        """/stop means stop: the agent must not start again on the text queued before it."""
        self.follow(at=5)
        self.chan.messages = [msg("a", 10, parent=ROOT, text="one"), msg("b", 11, parent=ROOT, text="two"),
                              msg("s", 12, parent=ROOT, text="/stop")]
        w = self.stop_watcher(100)
        await self.tick(w)
        await self.tick(w)
        self.assertEqual((w.stops, w.handled), ([(ROOT, "s")], []))
        self.assertEqual(self.state()["threads"][ROOT]["judged"], 12 * S)
        self.chan.messages.append(msg("c", 20, parent=ROOT, text="and now this"))
        w.now = lambda: 200 * S
        await self.tick(w)
        self.assertEqual(w.handled, [(ROOT, ["c"])])
        later = self.stop_watcher(10 * 3600)    # a watcher started later: no replay, nothing queued
        await self.tick(later)
        self.assertEqual(later.stops, [])

    async def test_no_follow_up_turn_starts_beside_a_stop_still_going_out(self):
        """The turn for the thread's other messages starts after the stop, never in the same pass or while it is in flight."""
        self.follow(at=5)
        self.chan.messages = [msg("s", 10, parent=ROOT, text="/stop"), msg("b", 11, parent=ROOT, text="one")]
        w = self.stop_watcher(100)
        w.release_stop = asyncio.Event()
        await self.tick(w)
        await self.tick(w)
        self.assertEqual((w.stops, w.handled), ([(ROOT, "s")], []))
        w.release_stop.set()
        await asyncio.sleep(0)
        await self.tick(w)
        self.assertEqual(w.handled, [(ROOT, ["b"])])

    async def test_a_new_watcher_does_not_send_a_stop_again(self):
        """OWUI restarts and the Pipe being saved again make a new watcher over the same saved thread state; a /stop
        that is still among the pending messages (the last one) must not abort whatever runs then."""
        self.follow(at=5)
        self.chan.messages = [msg("s", 10, parent=ROOT, text="/stop")]
        first = self.stop_watcher(11)
        await self.tick(first)
        self.assertEqual(first.stops, [(ROOT, "s")])
        self.assertEqual(self.state()["threads"][ROOT]["stops"], ["s"])
        for later in (12, 10 * 3600):
            second = self.stop_watcher(later)
            await self.tick(second)
            self.assertEqual((second.stops, second.handled), ([], []), later)

    async def test_two_stops_in_one_pass_send_one_and_take_both(self):
        self.follow(at=5)
        self.chan.messages = [msg("s1", 10, parent=ROOT, text="/stop"), msg("s2", 11, parent=ROOT, text="/stop")]
        w = self.stop_watcher(100)
        await self.tick(w)
        self.assertEqual(w.stops, [(ROOT, "s2")])
        self.assertEqual(self.state()["threads"][ROOT]["stops"], ["s1", "s2"])
        await self.tick(w)
        self.assertEqual(w.stops, [(ROOT, "s2")])

    async def test_a_failed_save_leaves_the_stop_to_the_next_pass(self):
        """The id is taken only once it is saved: a state-lock failure must not make this watcher skip the stop for good."""
        self.follow(at=5)
        self.chan.messages = [msg("s", 10, parent=ROOT, text="/stop")]
        w = self.stop_watcher(100)
        real = openclaw_pipe._channel_remember_stop
        with mock.patch.object(openclaw_pipe, "_channel_remember_stop", side_effect=OSError("lock")):
            with self.assertRaises(OSError):
                await w.tick()
        self.assertEqual((w.stops, w.stopped, w.stopping), ([], set(), {}))
        with mock.patch.object(openclaw_pipe, "_channel_remember_stop", real):
            await self.tick(w)
        self.assertEqual(w.stops, [(ROOT, "s")])

    async def test_overlapping_stops_keep_the_thread_held_until_the_last_is_over(self):
        self.follow(at=5)
        self.chan.messages = [msg("s1", 10, parent=ROOT, text="/stop")]
        w = self.stop_watcher(100)
        w.release = {"s1": asyncio.Event(), "s2": asyncio.Event()}
        await self.tick(w)
        self.chan.messages += [msg("s2", 20, parent=ROOT, text="/stop"), msg("x", 21, parent=ROOT, text="more")]
        w.now = lambda: 200 * S
        await self.tick(w)
        self.assertEqual(w.stops, [(ROOT, "s1"), (ROOT, "s2")])
        self.assertEqual(w.stopping, {ROOT: 2})
        w.release["s1"].set()
        await asyncio.sleep(0)
        await self.tick(w)
        self.assertEqual((w.handled, w.stopping), ([], {ROOT: 1}))   # the second stop is still going out
        w.release["s2"].set()
        await asyncio.sleep(0)
        await self.tick(w)
        self.assertEqual(w.handled, [(ROOT, ["x"])])

    async def test_a_stop_that_cannot_reach_the_gateway_says_it_was_not_sent(self):
        self.follow(at=5)
        thread = self.state()["threads"][ROOT]
        w = self.watcher(100)
        w.conn_getter = mock.AsyncMock(side_effect=OSError("down"))
        w.stopping[ROOT] = 1
        posted = []

        async def post(*args):
            posted.append(args)
        with mock.patch.object(openclaw_pipe, "_channel_post_reply", post):
            await w._handle_stop(w.valves_getter(), self.tmp, ROOT, thread, msg("s", 10, parent=ROOT, text="/stop"))
        self.assertEqual([p[-1] for p in posted], ["`/stop`: not sent, the Gateway could not be reached"])
        self.assertEqual(w.stopping, {})

    async def test_the_saved_stop_ids_are_bounded(self):
        self.follow(at=5)
        for i in range(60):
            openclaw_pipe._channel_remember_stop(self.tmp, ROOT, [f"s{i}"], 0)
        stops = self.state()["threads"][ROOT]["stops"]
        self.assertEqual((len(stops), stops[-1]), (50, "s59"))

    async def test_only_an_owners_bare_stop_goes_past_the_running_turn(self):
        self.follow(at=5)
        for who, text in ((BOB, "/stop"), (ALICE, "/stop now"), (ALICE, "/compact"), (ALICE, "please /stop")):
            with self.subTest(who=who, text=text):
                self.chan.messages = [msg("s", 10, user=who, parent=ROOT, text=text)]
                w = self.stop_watcher(11)
                w.busy.add(ROOT)
                await self.tick(w)
                self.assertEqual((w.stops, w.handled), ([], []))   # waits for its turn like any message

    async def test_another_copy_of_the_pipe_leaves_this_copys_threads_alone(self):
        self.follow(at=5, function="openclaw_gateway_private")
        self.chan.messages = [msg("a", 10, parent=ROOT)]
        w = self.watcher(100)
        w.function_id = "openclaw_gateway"
        self.assertIsNone(await self.tick(w))
        self.assertEqual(w.handled, [])
        w.function_id = "openclaw_gateway_private"
        await self.tick(w)
        self.assertEqual(w.handled, [(ROOT, ["a"])])

    async def test_an_idle_thread_is_no_longer_followed(self):
        self.follow(at=0)
        w = self.watcher(25 * 3600)
        self.assertIsNone(await self.tick(w))
        self.assertEqual(self.state()["threads"], {})

    async def test_the_watcher_stops_when_nothing_is_followed(self):
        w = self.watcher(100)
        w.function_state = mock.AsyncMock(return_value="active")
        await asyncio.wait_for(w.run(), 1)


class MentionTurnTests(ChannelCase):
    """Through the Pipe's real request path: what a channel mention sends."""

    async def asyncSetUp(self):
        self.conn = openclaw_pipe._GatewayConnection(lambda: None)
        self.conn._ws = object()
        self.sent = []
        self.events = []

        async def send_request(method, params, timeout=10):
            if method == "chat.send":
                self.sent.append(params)
                return {"runId": f"run-{len(self.sent)}"}
            if method == "sessions.describe":
                return {"session": {"status": "done", "agentRuntime": {"id": None}}}
            if method == "sessions.list":
                return {"sessions": [{"key": self.key, "hasActiveRun": False}]}
            return {}

        async def get_conn(_valves):
            return self.conn

        self.conn.send_request = send_request
        self.conn.model_patch_cached = lambda *a, **k: True
        self.watchers = []
        for p in (mock.patch.object(openclaw_pipe, "_get_gateway_connection", get_conn),
                  mock.patch.object(openclaw_pipe, "_build_usage_status_lines", mock.AsyncMock(return_value=[])),
                  mock.patch.object(openclaw_pipe, "_ensure_composer_watcher", lambda *a: None),
                  mock.patch.object(openclaw_pipe, "_ensure_channel_watcher",
                                    lambda *a: self.watchers.append(1))):
            p.start()
            self.addCleanup(p.stop)
        self.pipe = openclaw_pipe.Pipe()
        self.pipe.valves.AUTO_TITLE = False
        self.pipe.valves.STATE_DIR = self.tmp
        self.key = _channel_session_key(self.pipe.valves.AGENT_ID, CID, ROOT)
        self.chan.messages = [msg("talk", 1, user=BOB, text="dinner at 8?"),
                              msg(ROOT, 2, text=f"<@M:{MODEL}|OpenClaw> book it"),
                              msg("ph", 3, parent=ROOT, bot=True, text="")]

    async def turn(self, user=ALICE, reply="ph"):
        body = {"model": MODEL, "messages": [{"role": "user", "content": "Alice: @OpenClaw book it"}]}
        meta = {"chat_id": f"channel:{CID}", "session_id": f"channel:{CID}", "user_id": user,
                "message_id": reply}

        async def emitter(event):
            self.events.append(event)

        gen = self.pipe._pipe_impl(body, emitter, __metadata__=meta)
        first = asyncio.ensure_future(gen.__anext__())
        n = len(self.sent) + 1
        for _ in range(400):
            if f"{self.key}:run-{n}" in self.conn._consumers:
                break
            await asyncio.sleep(0.005)
        q = self.conn._consumers[f"{self.key}:run-{n}"].queues[0]
        q.put_nowait({"type": "event", "event": "agent", "payload": {
            "sessionKey": self.key, "runId": f"run-{n}", "stream": "assistant", "data": {"delta": "Booked."}}})
        q.put_nowait({"type": "event", "event": "chat", "payload": {
            "sessionKey": self.key, "runId": f"run-{n}", "state": "final"}})
        out = [await asyncio.wait_for(first, 30)]
        async for chunk in gen:
            out.append(chunk)
        return out

    async def test_a_mention_runs_in_the_threads_session_with_the_channel_so_far(self):
        await self.turn()
        (send,) = self.sent
        self.assertEqual(send["sessionKey"], self.key)
        self.assertIn(f"Bob ({BOB}): dinner at 8?", send["message"])
        self.assertIn(f"Alice ({ALICE}): @OpenClaw book it", send["message"])
        self.assertNotIn("Alice: @OpenClaw book it", send["message"])  # Open WebUI's own wrapping
        self.assertEqual(self.state()["threads"][ROOT]["cursor"], 3 * S)
        self.assertTrue(self.watchers)

    async def test_a_channel_gets_no_chat_page_hooks_and_no_composer_button(self):
        await self.turn()
        kinds = [e.get("type") for e in self.events]
        self.assertNotIn("execute", kinds)

    async def test_two_people_in_one_thread_share_its_session(self):
        await self.turn()
        self.chan.messages += [msg("m2", 4, parent=ROOT, user=BOB, text="@OpenClaw for 4"),
                               msg("ph2", 5, parent=ROOT, bot=True)]
        await self.turn(user=BOB, reply="ph2")
        self.assertEqual(self.sent[1]["sessionKey"], self.key)
        self.assertIn("for 4", self.sent[1]["message"])
        self.assertNotIn("dinner at 8?", self.sent[1]["message"])  # already seen


if __name__ == "__main__":
    unittest.main()
