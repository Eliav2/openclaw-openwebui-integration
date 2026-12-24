"""Synthetic task transcripts. Replay one case with THREAD_TRACE_SEED=N THREAD_TRACE_COUNT=1."""

import asyncio
import ast
import contextlib
import sys
import tempfile
from pathlib import Path
import os
import random
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from _test_stubs import install_stubs

install_stubs()
import openclaw_pipe as pipe  # noqa: E402


# Expected visible results from the user-facing table, not the Pipe's status map.
LABEL = {
    "done": "Done.",
    "failed": "The task failed.",
    "timeout": "The task timed out.",
    "killed": "The task was stopped.",
}


def turn(run, kind):
    return dict(
        role="user",
        content="prompt",
        provenance={"kind": kind},
        __openclaw={"idempotencyKey": run + ":user"},
    )


class Scenario:
    """A fake Gateway emits real-shaped rows; the author of each answer is the oracle."""

    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.seed = seed
        self.events = []
        self.history = []
        self.expected = {"task": []}
        self.row = dict(key="agent:main:subagent:rail", spawnedBy="root", createdAt=101)
        self.owner = "task"
        self.later = False
        self.stop = False
        self.enabled = self.connected = True
        self.visible = dict(
            currentId="a",
            messages={"a": dict(id="a", role="assistant", childrenIds=[])},
        )
        self.spawn = "spawn"

    def answer(self, owner, word):
        self.expected.setdefault(owner, []).append(word)
        self.history.append(
            dict(role="assistant", content=word, __openclaw={"idempotencyKey": owner})
        )

    def ask(self):
        run = "msg-child-question-" + str(len(self.expected))
        self.events.append("send:" + run)
        self.later = True
        self.stop = False
        self.history.append(turn(run, "external_user"))
        self.answer(run, "person-" + str(len(self.expected)) + "!")

    def check(self, quiet=False):
        if not self.connected or not self.enabled:
            return
        verdict = pipe._thread_decide(
            self.row,
            later=self.later,
            spawn=self.spawn,
            chat="child", session="child",
            history=self.history,
            stopping=self.stop,
        )
        if not quiet:
            assert not verdict.settle, ("early finish", verdict)
            return
        assert verdict.outcome == self.end, (verdict, self.end)
        rendered = pipe._history_renderer(list(verdict.messages), "en").text
        for owner, words in self.expected.items():
            if owner != "task":
                found, reply = pipe._history_text_for_run(
                    {"messages": self.history}, owner
                )
                assert found and reply == words[0], (owner, reply)
            for word in words:
                assert rendered.count(word) == int(owner == "task"), (word, rendered)

    async def play(self, store):
        conn = SimpleNamespace(
            _thread_parents={
                "root": SimpleNamespace(
                    pipe=SimpleNamespace(valves=SimpleNamespace(NATIVE_THREADS=True))
                )
            },
            _thread_queues={},
        )
        links = {}

        async def create(conn, root, parent, key, task, receipt):
            await asyncio.sleep(0)
            link = pipe._ThreadLink(
                "u", "main", key, "root", parent, key, receipt["runId"]
            )
            if store.reserve(
                link, anchor="a", reply="reply", label=key, spawn=link.run
            ):
                links[key] = link
                conn._thread_parents[key] = root

        first = ("root", "child", "Rail", {"runId": self.spawn})
        second = ("child", "helper", "Fares", {"runId": "helper-run"})
        with (
            patch.object(pipe, "_thread_create", create),
            patch.object(pipe, "spawn_background", asyncio.create_task),
        ):
            if self.rng.getrandbits(1):
                self.events.append("row-first")
                await create(conn, conn._thread_parents["root"], *first)
            else:
                self.events.append("event-first")
                pipe._thread_event(conn, {}, first)
            pipe._thread_event(conn, {}, second)
            pipe._thread_event(
                conn, {}, ("foreign", "bad", "Private", {"runId": "other"})
            )
            await asyncio.gather(*conn._thread_creating.values())
            assert set(links) == {"child", "helper"}, (
                "lost helper or foreign task",
                list(links),
            )
        assert store.destination(links["helper"])[0] == "child"

        # A passive line under the spawn can arrive before a second helper ends.
        async def read(chat, mid):
            return {
                "role": "assistant",
                "meta": {"openclaw_finish": ["A"]},
                "childrenIds": [],
            }

        chats = SimpleNamespace(get_message_by_id_and_message_id=read)
        with patch.dict(
            sys.modules, {"open_webui.models.chats": SimpleNamespace(Chats=chats)}
        ):
            assert not await pipe._thread_has_user_turn(
                "child", {"childrenIds": ["A"]}
            ), "helper mistaken for user"
        queue = asyncio.Queue()
        conn._thread_queues[("child", self.spawn)] = queue
        for key, run in [("other", self.spawn), ("child", "msg-child-question-1")]:
            pipe._thread_event(
                conn, dict(sessionKey=key, runId=run, stream="assistant"), None
            )
        assert queue.empty(), "foreign or person event in spawn"
        self.play_turns()
        await self.settle(store, conn, links)

    async def settle(self, store, conn, links):
        # The real mirror owns receipt delivery. Only external I/O and the
        # elapsed guard are simulated. Replay each batch as after a crash.
        async def noop(*args, **kwargs):
            pass

        async def inline(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        async def owner(*args):
            return False

        modules = {
            "open_webui.models.chats": SimpleNamespace(
                Chats=SimpleNamespace(get_chat_metadata_by_id=noop)
            ),
            "open_webui.socket.main": SimpleNamespace(
                sio=SimpleNamespace(emit=noop), get_event_emitter=noop
            ),
        }
        rows = {
            "child": dict(self.row, key="child"),
            "helper": dict(
                key="helper", spawnedBy="child", status="done", hasActiveRun=False, lastRunId="helper-run"
            ),
        }
        missed = "list-failure" in self.events

        async def rpc(method, params, timeout):
            nonlocal missed
            if method == "sessions.get":
                return {"messages":self.history}
            if method == "sessions.describe":
                return {"session": rows[params["key"]]}
            assert method == "sessions.list"
            if missed:
                missed = False
                raise TimeoutError()
            return {"sessions": list(rows.values())}

        async def history(key, **kwargs):
            return {
                "messages": self.history
                if key == "child"
                else [dict(role="assistant", content="helper!")]
            }

        writes = {}

        async def save(chat, mid, data):
            writes[chat] = data

        visible = {
            "main": self.visible,
            "child": dict(
                currentId="a",
                messages={"a": dict(id="a", role="assistant", childrenIds=[])},
            ),
        }

        async def batch(chat, items, conn):
            for _, link, status, _, _ in items:
                for _ in range(2):
                    pipe._thread_insert_finish(
                        visible[chat],
                        "a",
                        "u",
                        link.chat,
                        link.run,
                        link.chat,
                        status,
                        "en",
                    )
            return {item[1].run for item in items}

        aborted = []

        async def abort(key, run, **kwargs):
            aborted.append(run)
            return {"aborted": True, "runIds": [run]}

        conn.abort = abort
        conn.send_request = rpc
        conn.session_history = history
        root = conn._thread_parents["root"]
        root.store = store
        root.pipe.valves.NATIVE_THREAD_USERS = "u"
        root.owner, root.agent, root.key, root.chat, root.lang = (
            "u",
            "main",
            "root",
            "main",
            "en",
        )
        with (
            patch.dict(sys.modules, modules),
            patch.object(store, "verify", noop),
            patch.object(pipe, "_thread_db", inline),
            patch.object(pipe, "_sender_is_owner", owner),
            patch.object(pipe, "_thread_batch", batch),
            patch.object(pipe, "_THREAD_BATCH_SECONDS", 0),
            patch.object(pipe, "_THREAD_RETRY_DELAYS", (0,)),
            patch.object(pipe, "_owui_upsert_message", save),
            patch.object(pipe, "spawn_background", asyncio.create_task),
        ):
            for key in ("helper", "child"):
                link = links[key]
                queue = asyncio.Queue()
                if key == "child" and self.stop:
                    store.stop_intent(link, "start")
                    queue.stopping = queue.durable_stop = True
                    await pipe._thread_abort_wake(
                        root, link, conn, queue, "msg-child-question-1"
                    )
                    await pipe._thread_abort_wake(
                        root,
                        link,
                        conn,
                        queue,
                        "announce:requester-settle:main:child:helper-run:yield-1",
                    )
                    assert aborted == [
                        "announce:requester-settle:main:child:helper-run:yield-1"
                    ], aborted
                    queue.quiet_since = pipe._thread_clock() - 120
                await asyncio.wait_for(
                    pipe._thread_mirror(root, link, "reply", conn, queue), 1
                )
                assert writes[key]["done"], writes[key]
                assert store.outcome(link) == rows[key]["status"]
                destination = "main" if key == "child" else "child"
                lines = [
                    m["content"]
                    for m in visible[destination]["messages"].values()
                    if m.get("meta")
                ]
                assert (
                    len(lines) == 1
                    and lines[0].count(f"(/c/{key})") == 1
                    and LABEL[rows[key]["status"]] in lines[0]
                ), lines
        assert not store.outstanding(), "receipt left open"
        for owner, words in self.expected.items():
            for word in words:
                assert writes["child"]["content"].count(word) == int(owner == "task"), (
                    writes
                )

    def play_turns(self):
        self.events.append("spawn")
        self.history.append(turn(self.spawn, "inter_session"))
        self.answer("task", "first!")
        self.row.update(status="running", hasActiveRun=True)
        self.check()
        reason = self.rng.choice(["children", "background-command", "message"])
        self.events.extend(["helper-start", "yield:" + reason])
        self.history.append(
            dict(
                role="toolResult",
                toolName="sessions_yield",
                content='{"status":"yielded"}',
            )
        )
        self.row.update(
            status="done",
            hasActiveRun=False,
            subagentRunState="paused",
            yieldWaitReasons=[reason],
        )
        events = self.rng.sample(
            [
                "restart",
                "disconnect",
                "reconnect",
                "drop",
                "list-failure",
                "off",
                "on",
                "send",
                "stop",
                "helper-end",
            ],
            self.rng.randrange(2, 11),
        )
        for event in events:
            self.events.append(event)
            if event == "send" and self.enabled and self.connected:
                self.ask()
                if self.rng.getrandbits(1):
                    self.ask()
            elif event == "stop" and self.enabled and self.connected:
                self.stop = True
            elif event == "off":
                self.enabled = False
            elif event == "on":
                self.enabled = True
            elif event == "disconnect":
                self.connected = False
            elif event == "reconnect":
                self.connected = True
            elif event == "restart":
                self.row = dict(self.row)
                self.history = list(self.history)
                if self.later:
                    assert not pipe._thread_decide(
                        self.row, later=True, spawn=self.spawn
                    ).settle, "restart closed waiting task"
            elif event in ("list-failure", "drop"):
                continue
            self.check()
        self.enabled = self.connected = True
        self.events.append("helper-end")
        run = self.rng.choice(
            [
                "announce:requester-settle:main:child:helper:yield-1",
                "exec-wake",
                "message-wake",
            ]
        )
        self.events.append("wake:" + run)
        marker = turn(run, "inter_session")
        if not run.startswith("announce:"):
            marker["provenance"] = dict(kind="internal_system",sourceTool="exec",runId=self.spawn)
        self.history.append(marker)
        self.row.update(
            status="running",
            hasActiveRun=True,
            subagentRunState=None,
            yieldWaitReasons=[],
        )
        self.check()
        self.end = (
            "killed" if self.stop else self.rng.choice(["done", "failed", "timeout"])
        )
        self.answer("task", "result!")
        self.history[-1]["__openclaw"]["runId"] = run
        self.events.append(self.end)
        self.row.update(status=self.end, hasActiveRun=False, lastRunId=run, endedAt=999)
        self.check(quiet=True)


class GeneratedThreadTests(unittest.TestCase):
    def test_single_decision_boundary(self):
        src = Path(__file__).resolve().parents[1] / "src" / "openclaw_pipe_pkg"
        keys = {
            "thread_done",
            "thread_stopped",
            "thread_failed",
            "thread_timeout",
            "thread_unknown",
            "thread_lost",
            "thread_stopping",
            "thread_gap_stop",
            "thread_empty",
            "thread_stop_uncertain",
        }
        for path in src.glob("*.py"):
            if path.name in {"texts.py", "thread_decision.py"}:
                continue
            text = path.read_text()
            if "thread_" not in text:
                continue
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant):
                    self.assertNotIn(node.value, keys, path)
                if path.name == "native_threads.py" and isinstance(node, ast.Compare):
                    self.assertNotRegex(
                        ast.unparse(node),
                        r"\b(row|snapshot|listed|session)\.get\('status'\)",
                    )

    def test_generated_orders(self):
        asyncio.run(self.orders())

    async def orders(self):
        start = int(os.getenv("THREAD_TRACE_SEED", "708000"))
        count = int(os.getenv("THREAD_TRACE_COUNT", "3000"))
        deadline = time.monotonic() + float(os.getenv("THREAD_TRACE_TIMEOUT", "45"))
        with tempfile.TemporaryDirectory() as directory:
            store = pipe._ThreadStore(directory)
            with store.connect() as db:
                db.execute("PRAGMA synchronous=OFF")

                @contextlib.contextmanager
                def connection():
                    with db:
                        yield db

                store.connect = connection
                for seed in range(start, start + count):
                    with db:
                        db.execute("DELETE FROM anchors")
                        db.execute("DELETE FROM bindings")
                    scenario = Scenario(seed)
                    try:
                        await scenario.play(store)
                        self.assertLess(time.monotonic(), deadline)
                    except Exception as exc:
                        self.fail(f"seed={seed} order={scenario.events}: {exc}")
