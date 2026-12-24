"""Replay: THREAD_LIFECYCLE_SEED=N THREAD_LIFECYCLE_COUNT=1. No network or real clock sleeps."""

import asyncio
import json
from collections import Counter
from contextlib import asynccontextmanager, contextmanager, ExitStack
import os
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from _test_stubs import install_stubs

install_stubs()
import openclaw_pipe as p  # noqa: E402


# Recorded sessions.list observations, milliseconds since the first sample.
# Omit identities and text. Preserve field absence, including absent vs [].
STOCK = json.loads(
    (Path(__file__).parent / "fixtures/native-thread-12.16.json").read_text()
)


OWNERSHIP = json.loads(
    (Path(__file__).parent / "fixtures/native-thread-ownership-12.16.json").read_text()
)


def frame(name, index, elapsed=0):
    offset, fields = STOCK[name][index]
    row = dict(fields)
    if "endedAt" in row:
        row["endedAt"] = 1000 + elapsed + offset
    if "lastRunId" in row:
        row["lastRunId"] = {
            "opaque": "spawn0",
            "msg-": "msg-child-question",
            "announce:requester-settle:": "announce:requester-settle:main:child:helper:yield-1",
        }[row["lastRunId"]]
    if row.get("activeRunIds"):
        row["activeRunIds"] = ["spawn0"]
    return row


def normalized(row):
    fields = dict(row)
    if "endedAt" in fields:
        fields["endedAt"] = isinstance(fields["endedAt"], int)
    if "lastRunId" in fields:
        fields["lastRunId"] = next(
            (
                s
                for s in ("announce:requester-settle:", "msg-")
                if fields["lastRunId"].startswith(s)
            ),
            "opaque",
        )
    if fields.get("activeRunIds"):
        fields["activeRunIds"] = ["active"]
    return fields


async def noop(*args, **kwargs):
    pass


async def yes(*args, **kwargs):
    return True


class World:
    """Real Pipe + SQLite receipts. Supply OWUI's chat transaction and the two Gateway projections."""

    def __init__(self, directory, seed):
        self.r = random.Random(seed)
        self.events = []
        self.now = 1
        self.valves = NS(
            STATE_DIR=directory,
            AGENT_ID="main",
            NATIVE_THREADS=True,
            NATIVE_THREAD_USERS="u",
        )
        self.store = p._ThreadStore(directory)

        self.pipe = NS(valves=self.valves)
        self.key = p._owui_session_key("main", "u", "main")
        self.app = NS(state=NS(redis=None))
        self.root = p._ThreadRoot(
            "u",
            "main",
            self.key,
            "anchor",
            "model",
            "main",
            self.app,
            self.pipe,
            self.store,
            "en",
        )
        self.rows = {}
        self.histories = {}
        self.abort_log = []
        self.jobs = []
        self.rpc_counts = Counter()
        self.outage = False
        self.busy = False
        self.chats = {
            "main": NS(
                id="main",
                user_id="u",
                meta={},
                history=dict(
                    currentId="anchor",
                    messages={
                        "anchor": dict(
                            id="anchor",
                            role="assistant",
                            childrenIds=[],
                            model="model",
                            content="Started.",
                        )
                    },
                ),
            )
        }
        self.new_socket()

    def new_socket(self):
        self.conn = NS(
            _thread_parents={self.key: self.root},
            _thread_queues={},
            _thread_pipe=self.pipe,
            connection_epoch=1,
            ensure_message_subscription=noop,
            send_request=self.rpc,
            session_history=self.history,
            abort=self.abort,
            parse_owui_session_key=lambda key: (
                ("u", "main") if key == self.key else None
            ),
        )

    async def rpc(self, method, params, timeout):
        self.rpc_counts[method] += 1
        if self.outage:
            raise TimeoutError()
        if method == "sessions.list":
            return {"sessions": [dict(row) for row in self.rows.values()]}
        if method == "agent.wait":
            assert params["runId"] == "resumed"
            if self.rpc_counts[method] == 1:
                self.now += 61
                return {"status": "timeout"}
            self.histories[self.main].append(self.pending_answer)
            return {"status": "ok"}
        if method == "sessions.get":
            return {"messages": self.histories[params["key"]]}
        assert method == "sessions.describe", method
        return {"session": self.rows.get(params["key"])}

    async def history(self, key, **kwargs):
        projected = []
        for m in self.histories[key]:
            if (m.get("provenance") or {}).get("kind") == "internal_system":
                continue
            projected.append(
                {
                    **m,
                    "__openclaw": {
                        k: v
                        for k, v in m.get("__openclaw", {}).items()
                        if k != "steerTargetRunId"
                    },
                }
            )
        return dict(messages=projected, hasActiveRun=self.rows[key]["hasActiveRun"])

    async def abort(self, key, run, **kwargs):
        assert self.rows[key]["hasActiveRun"]
        assert not run or not run.startswith(("msg-", "owui-steer:"))
        if run is None:
            assert await kwargs["admit_once"]()
        self.abort_log.append((key, run))
        self.rows[key].update(
            status="killed",
            hasActiveRun=False,
            hasActiveSubagentRun=False,
            subagentRunState="historical",
            endedAt=500,
        )
        if run is None:
            helper = self.store.children(self.store.by_key(key))[0][0]
            spawn = self.store.spawn_id(self.store.by_key(helper))
            run = f"announce:requester-settle:main:{key}:{spawn}:yield-1"
            self.rows[key]["lastRunId"] = run
            p._thread_event(
                self.conn,
                dict(
                    sessionKey=key, runId=run, stream="lifecycle", data={"phase": "end"}
                ),
                None,
            )
        return dict(aborted=True, runIds=[run])

    async def insert(self, chat, owner, form, internal_meta):
        self.chats[chat] = NS(
            id=chat, user_id=owner, history=form.chat["history"], meta=internal_meta
        )
        return self.chats[chat]

    async def read(self, chat):
        return self.chats.get(chat)

    async def message(self, chat, mid):
        return self.chats[chat].history["messages"].get(mid)

    async def save(self, chat, mid, data):
        self.chats[chat].history["messages"][mid].update(data)

    @asynccontextmanager
    async def transaction(self, chat):
        yield None, self.chats.get(chat)

    async def install(self, redis, coro, **kwargs):
        self.jobs.append(asyncio.create_task(coro))

    async def locked(self, db, chat):
        return chat.history

    async def runs(self, redis, chat):
        return ["other"] if self.busy and chat == "main" else []

    async def inline(self, fn, *args, **kwargs):
        return fn(*args, **kwargs)

    async def settle(self):
        # Flush ready callbacks without advancing the fake clock.
        for _ in range(24):
            await asyncio.sleep(0)
        for job in self.jobs:
            if job.done() and not job.cancelled():
                job.result()

    async def shutdown(self):
        with patch.object(p, "owui_shutting_down", lambda: True):
            tasks = self.jobs + list(getattr(self.pipe, "_thread_retries", {}).values())
            if getattr(self.conn, "_thread_scan", None):
                tasks.append(self.conn._thread_scan)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.jobs = []
            if getattr(self.conn, "_thread_timer", None):
                self.conn._thread_timer.cancel()

    def ports(self, context):
        db = context.enter_context(self.store.connect())
        db.execute("PRAGMA journal_mode=MEMORY")
        db.execute("PRAGMA synchronous=OFF")

        @contextmanager
        def connect(store):
            assert store.path == self.store.path
            with db:
                yield db

        context.enter_context(patch.object(p._ThreadStore, "connect", connect))
        self.store.activation({"u"}, 1)
        modules = {
            "open_webui.main": NS(app=self.app),
            "open_webui.models.chats": NS(
                Chats=NS(
                    is_chat_owner=yes,
                    get_chat_metadata_by_id=self.read,
                    insert_new_chat=self.insert,
                    get_message_by_id_and_message_id=self.message,
                    _chat_transaction=self.transaction,
                ),
                ChatForm=NS,
            ),
            "open_webui.socket.main": NS(sio=NS(emit=noop), get_event_emitter=noop),
            "open_webui.runs": NS(create_run=self.install),
            "open_webui.models.chat_messages": NS(ChatMessages=NS(upsert_message=noop)),
        }
        context.enter_context(patch.dict(sys.modules, modules))
        context.enter_context(
            patch.multiple(
                p,
                spawn_background=asyncio.create_task,
                _thread_compatible=lambda: True,
                _owui_upsert_message=self.save,
                _owui_locked_history=self.locked,
                _owui_keep_locked_history=lambda *args: None,
                _owui_run_ids_by_chat=self.runs,
                _owui_redis=lambda: None,
                _sender_is_owner=yes,
                _thread_clock=lambda: self.now,
                _THREAD_BATCH_SECONDS=0,
                _THREAD_RETRY_DELAYS=(0,),
                _thread_db=self.inline,
            )
        )

    def add(self, parent):
        n = len(self.rows)
        key = f"agent:main:subagent:t{n}"
        self.rows[key] = dict(
            key=key,
            spawnedBy=parent,
            createdAt=100 + n,
            label=f"Job{n}",
            **frame("normal", 0),
        )
        self.histories[key] = [
            dict(role="user", content="Start", idempotencyKey=f"spawn{n}:user")
        ]
        return key

    def event(self, key):
        row = self.rows[key]
        return (
            row["spawnedBy"],
            key,
            "Start",
            dict(
                runId="spawn" + key.split(":t")[-1],
                label=row["label"],
                createdAt=row["createdAt"],
            ),
        )

    def reply(self, key):
        link = self.store.by_key(key)
        return self.chats[link.chat].history["messages"][self.store.reply(link.chat)]

    def lines(self, key):
        link = self.store.by_key(key)
        chat = self.chats[self.store.destination(link)[0]]
        return [
            line
            for m in chat.history["messages"].values()
            if m.get("meta", {}).get("openclaw_finish")
            for line in m["content"].split("  \n")
            if f"(/c/{link.chat})" in line
        ]

    def check(self, key, expected=None):
        lines = self.lines(key)
        if expected is None:
            assert not lines, (key, lines)
        else:
            assert len(lines) == 1 and expected in lines[0], (key, lines, expected)

    async def compare(self):
        self.events.append("compare")
        await p._thread_compare(self.conn)
        await self.settle()

    async def spawn(self):
        self.roots = [self.add(self.key) for _ in range(self.r.randint(1, 4))]
        self.main = self.roots[0]
        parent = self.main
        for _ in range(self.r.randint(0, 3)):
            parent = self.add(parent)

        # A late event in the middle of compare, before reserve but after
        # queue registration. Both reads must converge on the same run.
        async def overlap(chat, owner):
            if not self.store.by_key(self.main):
                self.events.append("same-tick")
                await p._thread_create(self.conn, self.root, *self.event(self.main))
            return True

        with patch.object(
            sys.modules["open_webui.models.chats"].Chats, "is_chat_owner", overlap
        ):
            await self.compare()
        assert self.store.spawn_id(self.store.by_key(self.main)) == "spawn0", (
            "compare lost run"
        )
        for key in list(self.rows)[1:]:
            await p._thread_create(self.conn, self.root, *self.event(key))
        assert len(self.store.outstanding()) == len(self.rows)
        for key in self.rows:
            self.check(key)

    def finish(self, key):
        self.histories[key].append(
            dict(
                role="assistant",
                content="Final " + key + "!",
                idempotencyKey=self.store.spawn_id(self.store.by_key(key)),
            )
        )
        self.replace_state(key, frame("normal", -1))
        self.rows[key]["lastRunId"] = self.store.spawn_id(self.store.by_key(key))

    def replace_state(self, key, fields):
        row = self.rows[key]
        identity = {k: row[k] for k in ("key", "label", "createdAt", "spawnedBy")}
        row.clear()
        row.update(identity, **fields)

    async def restart(self):
        self.events.append("restart")
        await self.shutdown()
        self.pipe = NS(valves=self.valves)
        self.new_socket()
        await p._thread_recover(self.pipe, self.conn)
        await self.settle()

    async def reconnect(self):
        self.events.append("reconnect")
        self.conn.connection_epoch += 1
        await self.conn._recover_threads(self.conn)
        await self.settle()

    async def person(self, steer):
        self.events.append("steer" if steer else "write")
        link = self.store.by_key(self.main)
        turn = len(self.histories[self.main])
        run = f"owui-steer:{link.chat}:{turn}" if steer else f"msg-{link.chat}-{turn}"
        async with p._thread_send_guard(self.valves, link.chat, run, self.conn):
            assert self.store.stop_intent(link) is None, "send left a Stop armed"
            self.histories[self.main].extend(
                [
                    dict(role="user", content="question", idempotencyKey=run + ":user"),
                    dict(role="assistant", content=f"Private answer {turn}"),
                ]
            )
            chat = self.chats[link.chat].history
            mid = f"person{turn}"
            parent = chat["currentId"]
            chat["messages"][parent]["childrenIds"].append(mid)
            chat["messages"][mid] = dict(
                id=mid,
                role="user",
                content="question",
                parentId=parent,
                childrenIds=[mid + "a"],
            )
            chat["messages"][mid + "a"] = dict(
                id=mid + "a",
                role="assistant",
                content=f"Private answer {turn}",
                parentId=mid,
                childrenIds=[],
            )
            chat["currentId"] = mid + "a"

    async def gap(self, n):
        self.events.append("wait")
        row = self.rows[self.main]
        wait = self.r.choice(["wait-wake", "background", "message"])
        self.events.append(wait)
        self.replace_state(
            self.main,
            frame("background", 2) if wait == "background" else frame("wait-wake", 1),
        )
        if wait == "message":
            row["yieldWaitReasons"] = ["message"]
        self.histories[self.main].append(
            dict(
                role="toolResult",
                toolName="sessions_yield",
                content='{"status":"yielded"}',
            )
        )
        await self.person(bool(self.r.getrandbits(1)))
        await self.restart()
        self.check(self.main)
        assert not self.reply(self.main)["done"], "restart settled a waiting task"
        self.events.append("wake")
        self.replace_state(
            self.main,
            frame("background", 3) if wait == "background" else frame("wait-wake", 4),
        )
        self.histories[self.main].append(
            dict(role="user", content="resume", idempotencyKey=f"exec-event:{n}:user")
        )
        if self.r.getrandbits(1):
            await self.person(bool(self.r.getrandbits(1)))
        await self.compare()
        self.check(self.main)

    async def guard(self):
        link = self.store.by_key(self.main)
        self.events.append("stop")
        self.store.stop_intent(link, "start")
        self.replace_state(self.main, frame("silent", 3))
        self.events.append("silent")
        await self.restart()
        assert self.abort_log == [(self.main, None)], self.abort_log
        await self.compare()
        self.check(self.main)
        self.now += 59
        self.events.append("guard")
        await self.compare()
        self.check(self.main)
        self.now += 1
        await self.compare()
        self.check(self.main, "The task was stopped.")
        assert self.abort_log == [(self.main, None)]

    async def lost(self):
        self.events.append("disappear")
        row = self.rows.pop(self.main)
        await self.compare()
        self.check(self.main)
        self.now += 11
        await self.compare()
        self.check(self.main, "Lost contact")
        self.events.append("return")
        self.rows[self.main] = row
        self.finish(self.main)
        await self.compare()
        self.check(self.main, "Done.")

    async def foreign_end(self, state, label):
        self.events.append(state)
        steer = bool(self.r.getrandbits(1))
        await self.person(steer)
        question = self.histories[self.main][-2]["idempotencyKey"][:-5]
        if state == "killed" and not steer:
            scene = self.r.choice(["question-done", "question-failed"])
            self.events.append(scene)
            previous = None
            frames = OWNERSHIP[scene]
            killed = max(
                i
                for i, (_, sample) in enumerate(frames)
                if sample["status"] == "killed"
            )
            for elapsed, sample in frames[killed + 1 :]:
                if previous is not None:
                    self.now += (elapsed - previous) / 1000
                previous = elapsed
                fields = dict(sample)
                if "lastRunId" in fields:
                    fields["lastRunId"] = (
                        question if fields["lastRunId"] == "msg-" else "spawn0"
                    )
                if fields.get("activeRunIds"):
                    fields["activeRunIds"] = [question]
                if fields.get("endedAt"):
                    fields["endedAt"] = elapsed
                assert normalized(fields) == sample
                self.replace_state(self.main, fields)
                await self.compare()
                self.check(self.main, label)
        for run in (
            question,
            None,
        ):
            self.rows[self.main].update(
                status=self.r.choice(["done", "failed", "timeout"]), lastRunId=run
            )
            if self.r.getrandbits(1):
                await self.restart()
            await self.compare()
            self.check(self.main, label)
            assert "Private answer" not in self.reply(self.main)["content"]

    async def late_wake(self):
        self.events.extend(["stopped", "late-wake"])
        helper = self.store.children(self.store.by_key(self.main))[0][0]
        run = f"announce:requester-settle:main:{self.main}:{self.store.spawn_id(self.store.by_key(helper))}:yield-2"
        self.histories[self.main].append(
            {
                "role": "assistant",
                "content": "Actual late result",
                "__openclaw": {"runId": run},
            }
        )
        self.rows[self.main].update(status="done", lastRunId=run)
        await self.compare()
        self.check(self.main, "Done.")
        result = self.reply(self.main)
        assert (
            result["content"].count("Actual late result") == 1
            and "stopped" not in result["content"]
        ), result
        assert not result.get("error"), result

    async def interruption(self, gone):
        self.events.append("interrupted")
        row = self.rows[self.main]
        self.replace_state(self.main, frame("agent-kill", 1))
        row["status"] = self.r.choice(["interrupted", "killed"])
        await self.compare()
        self.check(self.main)
        if self.r.getrandbits(1):
            self.events.append("failed-sweep")
            self.now += 11
            self.outage = True
            p._thread_schedule(self.conn)
            await self.settle()
            self.outage = False
            await self.compare()
            self.check(self.main)
        if self.r.getrandbits(1):
            prior = dict(row)
            self.now += 12
            self.replace_state(self.main, frame("normal", 0))
            await self.compare()
            self.replace_state(self.main, prior)
            await self.compare()
            self.check(self.main)
        self.now += 10
        await self.compare()
        self.check(self.main, "Interrupted; it may continue.")
        assert self.store.outstanding()
        self.now += 120
        self.rpc_counts.clear()
        await self.compare()
        assert self.rpc_counts == {"sessions.list": 1}, self.rpc_counts
        self.check(self.main, "Interrupted; it may continue.")
        assert self.store.outcome(self.store.by_key(self.main)) is None, (
            "interim became terminal"
        )
        if not gone:
            await self.foreign_end(row["status"], "Interrupted; it may continue.")
        if gone:
            self.events.append("gone")
            del self.rows[self.main]
            await self.compare()
            self.now += 10
            await self.compare()
            self.check(self.main, "Ended; result unknown.")
        else:
            self.finish(self.main)
            await self.compare()
            self.check(self.main, "Done.")

    async def gateway_restart(self):
        # Stock 2026.12.16, times in ms relative to the graceful SIGTERM.
        # The historical row remained visible until after startup returned.
        self.events.append("gateway-restart")
        row = self.rows[self.main]
        shared = self.r.choice(
            ["restart-only", "question-before-output", "question-after-output"]
        )
        scene = self.r.choice([k for k in OWNERSHIP if k.startswith("restart-steer-")])
        samples = (
            OWNERSHIP[scene] if shared != "restart-only" else STOCK["restart-killed"]
        )
        previous = 0
        for elapsed, fields in samples:
            self.now += (elapsed - previous) / 1000
            previous = elapsed
            if fields["status"] == "done":
                break
            sample = dict(fields)
            if "lastRunId" in sample:
                sample["lastRunId"] = "spawn0"
            if sample.get("activeRunIds"):
                sample["activeRunIds"] = ["spawn0"]
            if sample.get("endedAt"):
                sample["endedAt"] = elapsed
            assert normalized(sample) == fields
            self.replace_state(self.main, sample)
            if fields["status"] == "killed":
                await self.reconnect()
            await self.compare()
            self.check(self.main)
        self.events.append("gateway-resume")
        self.finish(self.main)
        if shared != "restart-only":
            self.replace_state(
                self.main, dict(fields, lastRunId="resumed", endedAt=previous)
            )
            assert normalized({k: row[k] for k in fields}) == fields
        else:
            row["lastRunId"] = "resumed"
        entries = self.histories[self.main]
        entries[-1:] = [
            dict(
                role="user",
                content="Resume",
                provenance=dict(
                    sourceTool="restart", kind="internal_system", runId="spawn0"
                ),
            )
        ]
        self.events.append(shared)
        if shared != "question-before-output":
            entries.append(
                {
                    "role": "assistant",
                    "content": "Final " + self.main + "!",
                    "__openclaw": {"runId": "resumed"},
                }
            )
        if shared != "restart-only":
            await self.person(False)
            entries[-2]["__openclaw"] = {"steerTargetRunId": "resumed"}
            entries[-1]["__openclaw"] = {"runId": "resumed"}
            entries[-1]["content"] = "Answer to the question"
            link = self.store.by_key(self.main)
            request = NS(
                chat_id=link.chat,
                session_key=self.main,
                owui_origin_user_id="u",
                pipe=self.pipe,
                conn=self.conn,
                our_run_id=entries[-2]["idempotencyKey"][:-5],
                lang="en",
            )
            if shared == "question-before-output":
                self.pending_answer = entries.pop()
            assert await p._thread_steered_reply(request) == "Answer to the question"
        await self.compare()
        self.check(self.main, "Done.")
        text = self.reply(self.main)["content"]
        if shared != "restart-only":
            assert "Answer to the question" in text, text
        assert text.count("Final " + self.main + "!") == int(
            shared != "question-before-output"
        ), text

    async def boundary(self, source, identified, seen):
        key = self.add(self.key)
        self.main = key
        await p._thread_create(self.conn, self.root, *self.event(key))
        row = self.rows[key]
        link = self.store.by_key(key)
        self.events.extend([source, "with-id" if identified else "no-id"])
        run = "spawn0" if source == "spawn" else source + "-opaque"
        question = "msg-" + link.chat + "-q"
        history = self.histories[key]
        if source in ("resume", "command"):
            history.extend(
                [{"role": "toolResult", "content": "ok"} for _ in range(121)]
            )

        def end():
            history.append(
                dict(
                    role="assistant",
                    content="Task result",
                    stopReason="stop",
                    __openclaw={"runId": run},
                )
            )
            row.update(
                status="done",
                hasActiveRun=False,
                hasActiveSubagentRun=False,
                endedAt=101,
            )
            if identified:
                row["lastRunId"] = run
            if seen:
                p._thread_event(
                    self.conn,
                    dict(
                        sessionKey=key,
                        runId=run,
                        stream="lifecycle",
                        data={"phase": "end"},
                    ),
                    None,
                )

        if source in ("person", "steered"):
            async with p._thread_send_guard(
                self.valves, link.chat, question, self.conn
            ):
                self.events.append("end-seen" if seen else "end-missed")
                if source == "person":
                    end()
                history.append(
                    dict(
                        role="user",
                        content="question",
                        idempotencyKey=question + ":user",
                        __openclaw={"steerTargetRunId": run}
                        if source == "steered"
                        else {},
                    )
                )
                if source == "person":
                    history.append(
                        dict(
                            role="assistant",
                            content="Personal answer",
                            stopReason="stop",
                            __openclaw={"runId": question},
                        )
                    )
                    row.update(
                        status="failed", lastRunId=question if identified else None
                    )
                else:
                    self.now += 95
                    end()
        else:
            end()
        await self.compare()
        self.check(key, "Done.")
        assert "Task result" in self.reply(key)["content"], self.reply(key)
        assert not self.store.outstanding()

    async def play(self):
        await self.spawn()
        key = self.main
        row = self.rows[key]
        waits = self.r.randrange(4)
        if self.r.getrandbits(1):
            await self.person(bool(self.r.getrandbits(1)))
        if self.r.getrandbits(1):
            self.events.append("interrupt")
            self.replace_state(self.main, frame("agent-kill", 1))
            row["status"] = "interrupted"
            await self.compare()
            self.check(key)
            self.events.append("resume")
            self.replace_state(self.main, frame("normal", 0))
            await self.restart()
        for n in range(waits):
            await self.gap(n)
        if not hasattr(self.conn, "_recover_threads"):
            await self.restart()
        await self.reconnect()
        others = [k for k in self.rows if k != key]
        self.r.shuffle(others)
        for other in others:
            self.events.append("helper-end" if other not in self.roots else "peer-end")
            self.finish(other)
        await self.compare()
        await self.compare()
        await self.compare()
        for other in others:
            self.check(other, "Done.")
        mode = self.r.choice(
            ["guard", "lost", "busy", "send", "normal", "outage", "gateway"]
        )
        if self.r.randrange(4) == 0:
            mode = self.r.choice(["gone", "interim"])
        if mode == "guard" and not self.store.children(self.store.by_key(key)):
            mode = "gateway"
        if mode == "guard":
            await self.guard()
            if self.r.getrandbits(1):
                await self.foreign_end("stopped", "The task was stopped.")
            await self.late_wake()
        elif mode in ("gone", "interim"):
            await self.interruption(mode == "gone")
        elif mode == "gateway":
            await self.gateway_restart()
        elif mode == "lost":
            await self.lost()
        else:
            if mode == "send":
                self.events.append("stop")
                self.store.stop_intent(self.store.by_key(key), "start")
                await self.person(False)
                await self.reconnect()
                assert not self.abort_log
            if mode == "outage":
                self.events.append("outage")
                self.outage = True
                self.now += 70
                p._thread_changed(self.conn, key)
                await self.settle()
                self.check(key)
                self.outage = False
                await self.reconnect()
            if mode == "busy":
                self.events.append("busy")
                self.busy = True
                self.pipe._thread_delays = {"main": 0.01}
            self.finish(key)
            self.events.append("end")
            await self.compare()
            if mode == "busy":
                self.check(key)
                self.busy = False
                self.events.append("idle")
                retry = self.pipe._thread_retries.get("main")
                assert retry, "busy finish not retried"
                await retry
            self.check(key, "Done.")
        assert not self.store.outstanding(), "open receipt"
        if mode not in ("guard", "gone", "gateway"):
            text = self.reply(key)["content"]
            assert (
                text.count("Final " + key + "!") == 1 and "Private answer" not in text
            ), text


class LifecycleTests(unittest.TestCase):
    def test_interim_batch_survives_restart_without_reposting(self):
        asyncio.run(self.batch_restart())

    async def batch_restart(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as ctx:
            w = World(directory, 0)
            w.ports(ctx)
            writes = []
            batch = p._thread_batch

            async def counted(chat, items, conn):
                writes.append((chat, len(items)))
                return await batch(chat, items, conn)

            ctx.enter_context(patch.object(p, "_thread_batch", counted))
            try:
                tasks = [w.add(w.key) for _ in range(150)]
                for key in tasks:
                    await p._thread_create(w.conn, w.root, *w.event(key))
                    w.replace_state(key, frame("agent-kill", 1))
                await w.compare()
                w.now += 11
                await w.compare()
                self.assertEqual(writes, [("main", len(tasks))])
                await w.restart()
                await w.compare()
                w.now += 11
                await w.compare()
                self.assertEqual(writes, [("main", len(tasks))])
                w.rows.clear()
                await w.compare()
                w.now += 11
                await w.compare()
                self.assertFalse(w.store.outstanding())
                for key in tasks:
                    w.check(key, "Ended; result unknown.")
            finally:
                await w.shutdown()

    def test_recorded_continuations(self):
        scenes = json.loads(
            (
                Path(__file__).parent
                / "fixtures/native-thread-continuations-12.16.json"
            ).read_text()
        )
        for scene, frames in scenes.items():
            for offset, sample in frames:
                with self.subTest(scene=scene, offset=offset):
                    row = dict(sample)
                    if row.get("lastRunId"):
                        row["lastRunId"] = "opaque-continuation"
                    if row.get("endedAt"):
                        row["endedAt"] = offset
                    self.assertEqual(normalized(row), sample)
                    verdict = p._thread_decide(
                        row,
                        listed=row,
                        chat="child",
                        session="session",
                        history=[dict(role="assistant", content="Result")],
                        people={"msg-child-q": None} if scene == "Fares" else {},
                        stopping=scene == "Cancel" and offset == frames[-1][0],
                    )
                    self.assertEqual(verdict.settle, offset == frames[-1][0])
                    if verdict.settle:
                        self.assertEqual(
                            verdict.outcome, "killed" if scene == "Cancel" else "done"
                        )

    def test_recorded_frames(self):
        asyncio.run(self.replay())

    async def replay(self):
        # Expected outcomes from the scenario, never inferred from the classifier.
        ends = {
            "failure": "failed",
            "timeout": "timeout",
            "stop": "killed",
            "silent": "killed",
        }
        for name, frames in STOCK.items():
            with tempfile.TemporaryDirectory() as directory:
                w = World(directory, 0)
                for index, (_, fields) in enumerate(frames):
                    with self.subTest(scene=name, frame=index):
                        w.rows = {"session": frame(name, index)}
                        listing = (await w.rpc("sessions.list", {}, 1))["sessions"][0]
                        row = (await w.rpc("sessions.describe", {"key": "session"}, 1))[
                            "session"
                        ]
                        self.assertEqual(normalized(listing), fields)
                        self.assertEqual(normalized(row), fields)
                        stop = name in ("stop", "silent")
                        result = p._thread_decide(row, listed=listing, stopping=stop)
                        terminal = index == len(frames) - 1 or (
                            stop and index == len(frames) - 2
                        )
                        if name in ("agent-kill", "restart-killed") or not terminal:
                            self.assertFalse(result.settle)
                        else:
                            self.assertEqual(result.outcome, ends.get(name, "done"))
                        if name == "silent" and index == 3:
                            self.assertTrue(result.silent)

    def test_adopted_question_and_unknown_backoff(self):
        asyncio.run(self.adopted_question())

    async def adopted_question(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as ctx:
            w = World(directory, 33)
            w.ports(ctx)
            try:
                key = w.main = w.add(w.key)
                await w.compare()
                self.assertFalse(w.store.spawn_id(w.store.by_key(key)))
                w.replace_state(key, frame("agent-kill", 1))
                await w.compare()
                w.now += 11
                await w.compare()
                w.check(key, "Interrupted; it may continue.")
                await w.person(False)
                question = w.histories[key][-2]["idempotencyKey"][:-5]
                w.rows[key].update(status="failed", lastRunId=question)
                await w.compare()
                w.check(key, "Interrupted; it may continue.")
                w.rpc_counts.clear()
                w.now += 10
                await w.compare()
                self.assertEqual(w.rpc_counts, {"sessions.list": 1})
                w.now += 11
                await w.compare()
                self.assertEqual(w.rpc_counts["sessions.get"], 1)
                w.check(key, "Interrupted; it may continue.")
                w.rows[key].update(status="done", lastRunId="sessions-send")
                await w.compare()
                w.check(key, "Done.")
            finally:
                await w.shutdown()

    def test_run_sources(self):
        async def matrix():
            for source in (
                "spawn",
                "wake",
                "sessions_send",
                "resume",
                "command",
                "late-steer",
                "person",
                "steered",
            ):
                for identified in (True, False):
                    for seen in (True, False):
                        with (
                            self.subTest(
                                source=source, identified=identified, seen=seen
                            ),
                            tempfile.TemporaryDirectory() as directory,
                            ExitStack() as ctx,
                        ):
                            w = World(directory, 0)
                            w.ports(ctx)
                            try:
                                await w.boundary(source, identified, seen)
                            finally:
                                await w.shutdown()

        asyncio.run(matrix())

    def test_orders(self):
        asyncio.run(self.orders())

    async def orders(self):
        start = int(os.getenv("THREAD_LIFECYCLE_SEED", "533000"))
        count = int(os.getenv("THREAD_LIFECYCLE_COUNT", "100"))
        steps, pairs = Counter(), Counter()
        for seed in range(start, start + count):
            with tempfile.TemporaryDirectory() as directory, ExitStack() as ctx:
                w = World(directory, seed)
                w.ports(ctx)
                try:
                    await asyncio.wait_for(w.play(), 5)
                    steps.update(w.events)
                    pairs.update(zip(w.events, w.events[1:]))
                except Exception as exc:
                    raise AssertionError(
                        f"seed={seed} order={w.events}: {exc}"
                    ) from exc
                finally:
                    await w.shutdown()
        if output := os.getenv("THREAD_TRACE_REPORT"):
            Path(output).write_text(
                "".join(f"{s} {steps[s]}\n" for s in sorted(steps))
                + "".join(f"{a} {b} {n}\n" for (a, b), n in sorted(pairs.items()))
            )
