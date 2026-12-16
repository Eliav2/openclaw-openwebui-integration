"""chat.history refused as retryable (2026-12-15 11:39Z and 12:10Z): right after a turn the Gateway's transcript reconcile can fail
("[sessions/transcript-index] session transcript reconcile failed ... Agent admission requires its host owner") and `chat.history` then answers
UNAVAILABLE "session history is rebuilding; retry shortly" with retryable: true, retryAfterMs: 250 (chat-history-handler respondChatHistoryUnavailable).
The pipe read it once: "run images: chat.history failed" and the reply ended without the run's stored image blocks. The read is now sent again as the
refusal asks, for a bounded time."""
import types
import unittest
from unittest import mock

import conftest  # noqa: F401  (imports real pydantic before the stubs can shadow it)

from _test_stubs import install_stubs  # noqa: E402

install_stubs()

import openclaw_pipe as ocp  # noqa: E402

KEY = "agent:main:openwebui-user-1-chat-1"


def rebuilding(retryable=True):
    err = {"code": "UNAVAILABLE", "message": "session history is rebuilding; retry shortly", "details": {"method": "chat.history"}}
    if retryable:
        err.update(retryable=True, retryAfterMs=250)
    return ocp.GatewayError(err["message"], error=err)


class FakeConn:
    def __init__(self, answers):
        self.answers, self.sent = list(answers), []

    async def send_request(self, method, params, timeout=10):
        self.sent.append((method, dict(params), timeout))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def session_history(self, *a, **k):
        return await ocp._GatewayConnection.session_history(self, *a, **k)


class HistoryRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.slept = []
        p = mock.patch.object(ocp, "pipe_log", lambda *a, **k: None)
        p.start()
        self.addCleanup(p.stop)

        async def sleep(s):
            self.slept.append(s)
        p = mock.patch.object(ocp.asyncio, "sleep", sleep)
        p.start()
        self.addCleanup(p.stop)

    async def test_a_history_read_refused_as_rebuilding_is_sent_again_as_the_refusal_asks(self):
        conn = FakeConn([rebuilding(), rebuilding(), {"messages": [{"role": "assistant", "content": "hi"}]}])
        got = await conn.session_history(KEY, limit=5, timeout=5)
        self.assertEqual(len(conn.sent), 3)
        self.assertEqual({m for m, _p, _t in conn.sent}, {"chat.history"})
        self.assertEqual(self.slept, [0.25, 0.25])
        self.assertEqual(len(got["messages"]), 1)

    async def test_any_other_refusal_is_raised_at_once(self):
        for err in (rebuilding(retryable=False), ocp.GatewayError("gateway connection not ready (reconnecting)"), TimeoutError("x")):
            with self.subTest(err=repr(err)):
                conn = FakeConn([err, {"messages": []}])
                with self.assertRaises(Exception):
                    await conn.session_history(KEY, timeout=5)
                self.assertEqual(len(conn.sent), 1)

    async def test_a_gateway_that_keeps_refusing_gets_a_bounded_wait_then_the_error(self):
        conn = FakeConn([rebuilding() for _ in range(200)])
        clock = [1000.0]

        async def sleep(s):
            self.slept.append(s)
            clock[0] += s
        with mock.patch.object(ocp.asyncio, "sleep", sleep), mock.patch.object(ocp.time, "monotonic", lambda: clock[0]):
            with self.assertRaises(ocp.GatewayError):
                await conn.session_history(KEY, timeout=5)
        self.assertGreater(len(conn.sent), 3)
        self.assertLessEqual(sum(self.slept), ocp.HISTORY_RETRY_WAIT_S)


if __name__ == "__main__":
    unittest.main()
