"""Run only in a fresh disposable e2e stack with spawn depth two. Mutates synthetic accounts and valves."""

from pathlib import Path
import os, sys, sqlite3, uuid, urllib.error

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
    c.new_chat(page, c.MODEL)
    chat = c.send(page, "Plan a weekend in Lisbon for two people in May.")

    def rows():
        return api("chats/" + chat + "/children")

    for i in range(60):
        children = rows()
        if i % 8 == 0:
            print("children", [(x["title"], x["status"]) for x in children])
        if len(children) == 2:
            break
        page.wait_for_timeout(500)
    assert len(children) == 2
    page.reload()
    page.locator('button[aria-label="Status"]:visible').first.click(timeout=9000)
    row = page.locator("li:visible").filter(has_text="Check prices").last
    row.get_by_text("Stop", exact=True).wait_for(timeout=6000)
    assert all(x["status"] == "running" for x in rows())
    assert len(rows()) == 2
    page.wait_for_timeout(650)
    page.screenshot(path=root / "phone.png")
    target = next(x["id"] for x in children if x["title"] == "Check prices")
    print("both running", [(x["title"], x["status"]) for x in rows()])
    email, password = uuid.uuid4().hex + "@example.invalid", uuid.uuid4().hex
    c.api(
        "POST",
        "/api/v1/auths/add",
        dict(name="Second reader", email=email, password=password, role="user"),
        token,
    )
    other = c.sign_in(email, password)
    uid = c.api("GET", "/api/v1/auths/", token=other)["id"]
    c.api(
        "POST",
        "/api/v1/models/model/access/update?id=" + c.MODEL,
        dict(
            id=c.MODEL,
            base_model_id=None,
            name=c.MODEL,
            params={},
            meta={},
            access_grants=[
                dict(principal_type="user", principal_id=uid, permission="read")
            ],
        ),
        token,
    )
    assert not c.api("GET", "/api/v1/chats/" + chat + "/children", token=other)
    for path, body in [
        ("chats/" + target, None),
        ("chats/" + target + "/runs/cancel", {}),
        (
            "send",
            dict(
                model=c.MODEL,
                chat_id=target,
                id=str(uuid.uuid4()),
                messages=[dict(role="user", content="Review the plan")],
                stream=False,
            ),
        ),
    ]:
        try:
            c._request(
                "GET" if body is None else "POST",
                "/api/chat/completions" if path == "send" else "/api/v1/" + path,
                body,
                other,
            )
        except urllib.error.HTTPError as e:
            print("other refused", e.code)
            assert e.code in [401, 403, 404]
        else:
            raise AssertionError("other allowed")

    def size():
        history = api("chats/" + target)["chat"]["history"]
        return len(history["messages"][history["currentId"]]["content"])

    start = size()
    for _ in range(30):
        page.wait_for_timeout(250)
        if size() > start:
            break
    assert size() > start
    row.get_by_text("Stop", exact=True).click(timeout=4000)
    page.wait_for_timeout(1800)
    assert {r["title"]: r["status"] for r in rows()} == {
        "Check prices": "done",
        "Research": "running",
    }
    print("after stop", [(x["title"], x["status"]) for x in rows()])
    for child in children:
        data = api("chats/" + child["id"])
        print(
            child["title"],
            data["meta"].get("openclaw_thread"),
            [
                (m.get("done"), len(m.get("content", "")), bool(m.get("error")))
                for m in data["chat"]["history"]["messages"].values()
                if m["role"] == "assistant"
            ],
        )

    def messages(cid):
        return [
            m
            for m in api("chats/" + cid)["chat"]["history"]["messages"].values()
            if m["role"] == "assistant"
        ]

    print("stopped", messages(target)[-1].get("error"))
    desktop = c.signed_in_page(b, token, c.DESKTOP)
    for kind in ["Failure", "Timeout", "Long reply"]:
        c.new_chat(desktop, c.MODEL)
        rid = c.send(desktop, "Run the " + kind + " scenario")
        for n in range(80):
            children2 = api("chats/" + rid + "/children")
            if (
                children2
                and children2[0]["status"] == "done"
                and messages(children2[0]["id"])[-1].get("done")
            ):
                break
            desktop.wait_for_timeout(400)
        print(
            kind, [(x["status"], messages(x["id"])[-1].get("error")) for x in children2]
        )
        assert children2 and children2[0]["status"] == "done"
        if kind == "Long reply":
            long_chat = children2[0]["id"]
            expected = "x" * 11984 + " Final sentence."
            assert messages(long_chat)[-1]["content"] == expected
            desktop.goto(c.BASE + "/c/" + long_chat)
            for attempt in range(2):
                if attempt:
                    desktop.reload()
                desktop.locator(".chat-assistant").filter(has_text="Final sentence.").last.wait_for(timeout=12000)
                assert messages(long_chat)[-1]["content"] == expected
            print("PASS: 12000 characters; final sentence before and after reload")
            continue
        assert ("failed" if kind == "Failure" else "timed out") in messages(
            children2[0]["id"]
        )[-1]["error"]["content"]
    research = next(x["id"] for x in children if x["title"] == "Research")
    for n in range(150):
        if messages(research)[-1].get("done") and all(
            r["status"] == "done" for r in rows()
        ):
            break
        desktop.wait_for_timeout(500)
    print(
        "ended", messages(research)[-1].get("done"), messages(research)[-1].get("error")
    )
    assert messages(research)[-1].get("done") and not messages(research)[-1].get(
        "error"
    )
    assert "stopped" in messages(target)[-1]["error"]["content"]
    desktop.goto(c.BASE + "/c/" + chat)
    desktop.locator('button[aria-label="Status"]:visible').first.click(timeout=12000)
    desktop.wait_for_timeout(600)
    if not desktop.locator("li:visible").filter(has_text="Research").count():
        desktop.locator("button[aria-expanded]:visible").filter(
            has_text="done"
        ).last.click(timeout=5000)
    desktop.screenshot(path=root / "desktop.png")
    research = next(x["id"] for x in children if x["title"] == "Research")
    assert any(
        i.get("type") == "function_call" for i in messages(research)[-1]["output"]
    )
    print(
        "research",
        [
            (m.get("done"), len(m.get("output", [])), len(m.get("content", "")))
            for m in messages(research)
        ],
    )
    desktop.locator("li:visible").filter(has_text="Research").last.locator(
        "button"
    ).first.click(timeout=5000)
    desktop.wait_for_timeout(900)
    desktop.screenshot(path=root / "child.png")

    def follow(msg):
        before = len(messages(research))
        field = desktop.locator("[contenteditable=true]:visible").last
        field.click(timeout=6000)
        desktop.keyboard.insert_text("E2E_ECHO: " + msg)
        desktop.get_by_role("button", name="Send message", exact=True).last.click(
            timeout=6000
        )
        for n in range(50):
            if len(messages(research)) >= before + 1 and messages(research)[-1].get(
                "done"
            ):
                break
            desktop.wait_for_timeout(400)
        assert messages(research)[-1].get("done")

    follow("New itinerary")
    assert "New itinerary" in messages(research)[-1]["content"]
    db = sqlite3.connect(
        "file:"
        + str(root / "home/.openclaw/agents/main/agent/openclaw-agent.sqlite")
        + "?mode=ro",
        uri=True,
    )
    records = db.execute(
        "select label,message_role,count(*) from transcript_events join session_nodes on current_session_id=session_id where event_json like '%New itinerary%' group by label,message_role"
    ).fetchall()
    assert sorted(records) == [("Research", "assistant", 1), ("Research", "user", 1)]
    assert not db.execute(
        "select 1 from session_nodes where session_key like '%oc-thread-%'"
    ).fetchone()
    api(v + "/update", {**settings, "NATIVE_THREADS": False})
    follow("Do not send")
    assert "unavailable" in messages(research)[-1]["content"]
    assert not db.execute(
        "select 1 from transcript_events where event_json like '%Do not send%'"
    ).fetchone()
    b.close()
    print(
        "PASS: flat live threads, reload, ownership, Stop, failure, timeout, follow-up, disabled refusal"
    )
