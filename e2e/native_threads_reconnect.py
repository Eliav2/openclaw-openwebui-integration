"""Reconnect a stock Threads reader. Run only in a fresh isolated stack with synthetic accounts."""

from pathlib import Path
import os, sys, json, re, time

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
api(
    v + "/update",
    {
        **settings,
        "COMPOSER_STATUS_BUTTON": False,
        "NATIVE_THREADS": True,
        "NATIVE_THREAD_USERS": "*",
    },
)
assert api(v).get("NATIVE_THREADS") is True and not api(v)["COMPOSER_STATUS_BUTTON"]
installed = api("functions/id/openclaw_gateway")
assert (
    installed["content"]
    == (Path(__file__).resolve().parents[1] / "openclaw_pipe.py").read_text()
)

with sync_playwright() as pw:
    b = pw.chromium.launch()
    producer = c.signed_in_page(b, token, c.DESKTOP)
    c.new_chat(producer, c.MODEL)
    chat = c.send(producer, "E2E_SPAWN_SILENT")

    def rows():
        return api("chats/" + chat + "/children")

    def finished(x):
        return x.get("status") not in ("running", "waiting")

    seed = c.poll(rows, lambda r: len(r) == 1 and all(map(finished, r)), "seed")
    print("SEED", [(x["title"], x["status"]) for x in seed])
    ctx = c.new_session_context(b, token, **c.PHONE)
    p = ctx.new_page()
    calls = []
    joins = []
    sids = []
    links = []
    pending = []
    events = []
    offline = False

    def ws(w):
        # Hold connection attempts until the test restores network access.
        if offline:
            pending.append(w)
            return
        server = w.connect_to_server()
        links.append((w, server))
        expected = set()

        def incoming(m):
            if isinstance(m, str):
                if m.startswith("40{"):
                    sids.append(json.loads(m[2:])["sid"])
                if m in expected:
                    joins.append(m)
                if "chat:children" in m and chat in m:
                    events.append(m)
            w.send(m)

        def outgoing(m):
            if isinstance(m, str):
                match = re.fullmatch(r"42(\d+)(\[.*\])", m)
                if match:
                    frame = json.loads(match[2])
                    if (
                        frame[0] == "events:chat"
                        and frame[1].get("chat_id") == chat
                        and frame[1]["data"]["type"] == "join"
                    ):
                        expected.add("43" + match[1] + "[true]")
            server.send(m)

        server.on_message(incoming)
        w.on_message(outgoing)

    p.route_web_socket(re.compile("socket.io"), ws)
    p.on(
        "request",
        lambda req: (
            calls.append(req.url) if "/chats/" + chat + "/children" in req.url else None
        ),
    )
    p.goto(c.BASE + "/c/" + chat)
    p.wait_for_selector("#chat-input", timeout=50000)
    p.locator('button[aria-label="Status"]:visible').first.click(timeout=10000)
    p.get_by_text("1 done", exact=True).first.wait_for(timeout=12000)
    node = p.locator("#chat-input").element_handle()
    print("mounted", len(calls), len(links), len(sids), len(joins))
    assert links and joins and sids

    def wait(test, seconds):
        end = time.monotonic() + seconds
        while not test() and time.monotonic() < end:
            p.wait_for_timeout(100)
        return test()

    def parent():
        return api("chats/" + chat)["chat"]["history"]["messages"]

    other = []
    producer.on(
        "request",
        lambda req: (
            other.append(req.url) if "/chats/" + chat + "/children" in req.url else None
        ),
    )
    for mode in ("finished", "repeat", "running"):
        # Block fallback polling as well as closing both ends of the actual WebSocket.
        offline = True
        ctx.set_offline(True)
        w, server = links[-1]
        w.close()
        server.close()
        p.get_by_text(re.compile("Connection lost")).first.wait_for(timeout=12000)
        if mode == "finished":
            c.send(producer, "Run the Long reply scenario")
            second = c.poll(
                rows,
                lambda r: len(r) == 2 and all(map(finished, r)),
                "offline children",
            )
            added = next(x["id"] for x in second if x["id"] != seed[0]["id"])
            c.poll(
                parent,
                lambda m: any(added in str(v.get("content")) for v in m.values()),
                "finish",
            )
        if mode == "running":
            c.send(producer, "Run the Cancellation scenario")
            c.poll(
                rows,
                lambda r: any(
                    x["title"] == "Cancellation" and not finished(x) for x in r
                ),
                "running child",
            )
        print("OFFLINE", mode, [(x["title"], x["status"]) for x in rows()])
        n = len(calls)
        j = len(joins)
        k = len(set(sids))
        e = len(events)
        o = len(other)
        offline = False
        ctx.set_offline(False)
        for w in pending:
            w.close()
        pending.clear()
        assert wait(lambda: len(joins) > j and len(set(sids)) > k, 28)
        wanted = "Cancellation" if mode == "running" else "2 done"
        ok = wait(
            lambda: (
                len(calls) > n and p.get_by_text(wanted, exact=True).first.is_visible()
            ),
            12,
        )
        print(
            "SAME",
            mode,
            node.evaluate("e=>e.isConnected"),
            p.url,
            "children GET",
            len(calls) - n,
            "events",
            len(events) - e,
            "other GET",
            len(other) - o,
            "visible",
            p.locator("li:visible").all_inner_texts()[:5],
        )
        p.screenshot(path=root / (mode + ".png"))
        assert (
            node.evaluate("e=>e.isConnected") and p.url == c.BASE + "/c/" + chat and ok
        )
        if mode == "running":
            assert any(
                x["title"] == "Cancellation" and x["status"] == "running"
                for x in rows()
            )
        assert sum(str(v.get("content")).count(added) for v in parent().values()) == 1
        if mode == "repeat":
            assert len(calls) == n + 1 and len(other) == o and len(events) == e + 1
    b.close()
