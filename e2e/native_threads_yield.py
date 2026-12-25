"""Run only in a fresh disposable e2e stack with spawn depth two. Mutates synthetic accounts and valves."""

from pathlib import Path
import os, sys, sqlite3, time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/screenshots"))
import capture as c
from playwright.sync_api import sync_playwright

if not (
    c.BASE == "http://localhost:8080"
    and os.environ["E2E_STACK"] == "1"
    and os.readlink("/proc/self/ns/net") != os.readlink("/proc/1/ns/net")
):
    raise SystemExit("Requires the disposable network namespace")
root = Path(os.environ["E2E_ROOT"])
if Path.home() != root / "home" or not (root / "logs/owui.id").is_file():
    raise SystemExit("No isolated stock instance")
token = c.signin()


def api(path, body=None):
    return c.api("GET" if body is None else "POST", "/api/v1/" + path, body, token)


v = "functions/id/openclaw_gateway/valves"
settings = api(v)
api(v + "/update", {**settings, "NATIVE_THREADS": True, "NATIVE_THREAD_USERS": "*"})
assert api(v).get("NATIVE_THREADS") is True
with sync_playwright() as pw:
    b = pw.chromium.launch()
    page = c.signed_in_page(b, token, c.PHONE)
    db = sqlite3.connect(
        "file:"
        + str(root / "home/.openclaw/agents/main/agent/openclaw-agent.sqlite")
        + "?mode=ro",
        uri=True,
    )
    for mode in ("gap-resume", "complete", "wake-stop", "gap-stop"):
        c.new_chat(page, c.MODEL)
        chat = c.send(page, "Plan a train trip to York.")

        def rows():
            return api("chats/" + chat + "/children")

        for _ in range(80):
            if len(rows()) >= 2:
                break
            page.wait_for_timeout(300)
        ids = {x["title"]: x["id"] for x in rows()}
        print(mode, sorted(ids))
        child = ids["Rail"]
        key = db.execute(
            "select session_key from session_nodes where label='Rail' and spawned_by like ?",
            ("%" + chat,),
        ).fetchone()[0]

        def message():
            hist = api("chats/" + child)["chat"]["history"]
            return next(m for m in hist["messages"].values()
                        if m["role"] == "assistant" and not (m.get("meta") or {}).get("openclaw_finish"))

        def states():
            return {x["title"]: x["status"] for x in rows()}

        def stop(name):
            print(
                "request",
                name,
                api("chats/" + ids[name] + "/runs/cancel", {}).get("status"),
            )

        def yielded():
            return db.execute(
                """select 1 from transcript_events join session_nodes on current_session_id=session_id where session_key=? and message_role='toolResult' and event_json like '%yielded%'""",
                (key,),
            ).fetchone()

        for _ in range(40):
            if yielded():
                break
            page.wait_for_timeout(200)
        assert yielded()
        page.wait_for_timeout(2500)
        print("gap", states(), message().get("done"))
        assert states() == {"Fares": "running", "Rail": "running"}
        def finish_rows(parent):
            messages = api("chats/" + parent)["chat"]["history"]["messages"].values()
            return [m for m in messages if (m.get("meta") or {}).get("openclaw_finish")]

        pressed = None
        if mode in ("gap-stop", "gap-resume"):
            pressed = time.monotonic()
            stop("Rail")
            page.wait_for_timeout(550)
            print("gap warning", message()["content"][-190:], states())
            assert "Stopping…" in message()["content"]
            assert states() == {"Fares": "running", "Rail": "running"}
            assert not finish_rows(chat)
            assert "was stopped" not in message()["content"]
            if mode == "gap-stop":
                stop("Fares")
        clicked = False
        for _ in range(340):
            msg = message()
            if (
                mode == "wake-stop"
                and not clicked
                and "WAKE_STARTED" in msg["content"]
                and not msg.get("done")
            ):
                print("wake seen", states())
                pressed = time.monotonic()
                stop("Rail")
                clicked = True
            if msg.get("done"):
                break
            page.wait_for_timeout(350)
        else:
            raise AssertionError((mode, "polls exhausted", states(), msg.get("done"), msg["content"][-160:]))
        if pressed is not None:
            confirmed_ms = time.time_ns() // 1_000_000
            helper_end_ms = db.execute(
                """select json_extract(entry_json,'$.endedAt') from session_nodes
                   where spawned_by=? and label='Fares'""", (key,),
            ).fetchone()[0]
            print("terminal", msg.get("id"), msg["content"][-160:], "observed ms", confirmed_ms,
                  "Gateway helper endedAt", helper_end_ms, "seconds since click", time.monotonic() - pressed)
            assert helper_end_ms is not None
            if "was stopped" in msg["content"]:
                assert confirmed_ms - helper_end_ms >= 60_000
        print(
            mode,
            "final",
            states(),
            msg.get("done"),
            msg["content"][-140:],
            msg.get("error"),
        )
        assert msg.get("done")
        if mode == "complete":
            assert "WAKE_FINISHED" in msg["content"]
        else:
            assert clicked == (mode == "wake-stop")
            assert "was stopped" in msg["content"]
            assert "WAKE_FINISHED" not in msg["content"]
        outcome = db.execute(
            """select json_extract(f.entry_json,'$.status'),json_extract(r.entry_json,'$.status'),
            min(t.created_at)-json_extract(f.entry_json,'$.endedAt')
            from session_nodes f join session_nodes r on f.spawned_by=r.session_key
            join trajectory_runtime_events t on t.session_id=r.current_session_id
            and t.run_id like 'announce:requester-settle:%'
            where r.session_key=? and f.label='Fares'""",
            (key,),
        ).fetchone()
        print("Gateway child, parent, wake ms", outcome)
        assert outcome[2] is not None
        assert outcome[:2] == (
            "killed" if mode == "gap-stop" else "done",
            "done" if mode == "complete" else "killed",
        )
        for parent, target in [(chat, child), (child, ids["Fares"])]:
            for _ in range(60):
                finishes = finish_rows(parent)
                if finishes:
                    break
                page.wait_for_timeout(500)
            assert len(finishes) == 1 and finishes[0]["content"].count(f"(/c/{target})") == 1
            expected = outcome[1 if parent == chat else 0]
            assert ("was stopped" in finishes[0]["content"]) == (expected == "killed")
        print("FINISH_OK", mode)
    b.close()
