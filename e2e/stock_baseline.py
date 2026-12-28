"""Observe the installed composer and Status in the disposable e2e-local namespace."""

import json
import os
import re
import sys
from pathlib import Path
from time import monotonic

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/screenshots"))
import capture  # noqa: E402

BASE = "http://localhost:8080"
BUTTON = 'button[aria-label="OpenClaw status"]'
ROOT = "[data-testid=openclaw-status-modal-root]"
DRAWER = "[data-testid=openclaw-drawer-root]"


def settle(layer):
    layer.evaluate("""async node => {
      await Promise.allSettled(node.getAnimations().map(animation => animation.finished));
    }""")


def assert_trapped(page, layer):
    for key in ("Shift+Tab", "Tab", "Tab"):
        page.keyboard.press(key)
        assert layer.evaluate("el => el.contains(document.activeElement)"), key


def assert_snap(modal, fraction):
    modal.evaluate("""async (el, target) => {
        const end = performance.now() + 2000;
        while (performance.now() < end &&
               Math.abs(1 - el.getBoundingClientRect().top / innerHeight - target) > .01)
            await new Promise(requestAnimationFrame);
    }""", fraction)
    settle(modal)
    bounds = modal.evaluate("""el => ({
        visible: 1 - el.getBoundingClientRect().top / innerHeight,
        bottom: el.querySelector('footer').getBoundingClientRect().bottom / innerHeight
    })""")
    assert abs(bounds["visible"] - fraction) < 0.02, bounds
    assert 0.96 < bounds["bottom"] <= 1.001, bounds


def swipe_handle(cdp, modal, distance):
    handle = modal.locator("[data-part=grabber]")
    settle(modal)

    rect = handle.bounding_box()
    assert rect
    x, y = rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2
    # Stock overlays can cover the expanded grab handle.
    # Wait for an actual hit, never click through or hide the notification.
    modal.page.wait_for_function("""([x,y]) =>
        !!document.elementFromPoint(x,y)?.closest('[data-part=grabber]')
    """, arg=[x, y], timeout=12000)
    assert handle.evaluate("(el,[x,y])=>el.contains(document.elementFromPoint(x,y))", [x, y])
    swipe_at(cdp, x, y, distance)


def swipe_at(cdp, x, y, distance):
    for n in range(13):
        cdp.send("Input.dispatchTouchEvent", {
            "type": "touchStart" if n == 0 else "touchMove",
            "touchPoints": [{"x": x, "y": y + n * distance / 12}],
        })
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


def copy_checks(page):
    """Controlled renderer fills after the real guest checks."""
    page.evaluate("""() => {
      const s = window.__openclawStatus.session;
      s.fill('limits', {provider:'?',windows:[]});
      for (const key of ['background','scheduled','subagents','agents'])
        s.fill(key, {rows:[]});
    }""")
    expect(page.locator("#openclaw-status-section-limits")).to_contain_text("This session has no provider yet.")
    for key, message in {
        "background": "Nothing in the background for this chat.",
        "scheduled": "Nothing scheduled for this chat.",
        "subagents": "No sub-agents in this chat.",
        "agents": "No Claude Code Agent calls in this chat.",
    }.items():
        section = page.locator("#openclaw-status-section-" + key)
        fold = section.locator("button.fold")
        if fold.get_attribute("aria-expanded") == "false":
            fold.tap()
        expect(section).to_contain_text(message)
    page.evaluate("""() => {
      const s = window.__openclawStatus.session;
      const task = {id:'empty',title:'Empty child',status:'done',childSessionKey:'empty'};
      s.show(task);
      s.receive({task,childSessionKey:'empty',items:[]});
    }""")
    drawer = page.locator(DRAWER)
    expect(drawer).to_contain_text("No messages.")
    page.evaluate("""() => {
      window.__openclawStatus.session.detail.items = [{kind:'tool',name:'Read',result:null}];
    }""")
    drawer.locator("[data-openclaw-card-button]").tap()
    expect(drawer.get_by_text("No result.")).to_be_visible()
    page.keyboard.press("Escape")
    drawer.wait_for(state="hidden")
    print("PASS empty groups, missing provider and drawer placeholders", flush=True)


def thinking_checks(context, output, token, user):
    """Compare real model offers and a retained preference; inject only catalog edge states."""
    path = "/api/v1/users/user/settings/update"
    key = "openclaw_gateway:prefs"
    for width in (390, 1366):
        page = context.new_page()
        page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
        try:
            capture.new_chat(page)
            chat = capture.send(page, "E2E_ECHO: QA_READY")
            page.locator(".chat-assistant", has_text="QA_READY").first.wait_for()
            catalog = capture.gateway_call("models.list", {
                "view": "configured", "sessionKey": f"agent:main:openwebui-{user}-{chat}"})
            model = next(m for m in catalog["models"] if m["provider"] == "fake" and m["id"] == "e2e-default")
            offers = [v["id"] if isinstance(v, dict) else v for v in model["thinkingLevels"]]
            assert offers and "high" not in offers
            capture.api("POST", path, {key: {"thinking_default": "high"}}, token)
            page.locator(BUTTON).click()
            section = page.locator("#openclaw-status-section-thinking")
            select = section.locator("select")
            expect(select).to_have_value("high")
            expect(select.locator("option:checked")).to_have_js_property("disabled", True)
            expect(select.locator("option:checked")).to_have_text("high (not offered by fake/e2e-default)")
            expect(section).to_contain_text("Your saved level high is kept")
            expect(section).to_contain_text("The levels are the ones the Gateway offers for fake/e2e-default.")
            expect(section).not_to_contain_text("clamped")
            assert select.locator("option:enabled").evaluate_all("opts => opts.map(o => o.value)") == ["default", *offers]
            expect(select.locator("option").first).to_have_text("Model default (inherit)")
            settle(page.locator(ROOT))
            section.screenshot(path=output / f"{width}-unsupported.png")
            assert section.locator("label").evaluate("""label => {
                const range = document.createRange();
                range.selectNodeContents(label.firstChild);
                return range.getClientRects().length === 1 && label.scrollWidth <= label.clientWidth + 1;
            }""")
            select.select_option(value="default")
            expect(section.locator("small")).to_have_text("Saved: Model default.")
            expect(select.locator("option:disabled")).to_have_text("high (not offered by fake/e2e-default)")
            page.keyboard.press("Escape")
            page.locator(ROOT).wait_for(state="hidden")
            page.locator(BUTTON).click()
            expect(select).to_have_value("default")
            expect(select.locator("option:disabled")).to_have_count(0)
            expect(section).to_contain_text("Model default sends no level")
            settle(page.locator(ROOT))
            section.screenshot(path=output / f"{width}-inherit.png")
            print("PASS Thinking catalog, retained unsupported, inherit save/reopen", width, offers, flush=True)
            for state, source in (("empty", "offers no thinking levels"),
                                  ("unknown", "lists no thinking levels"),
                                  ("unavailable", "Could not read the thinking levels")):
                page.evaluate("""state => window.__openclawStatus.session.fill('thinking', {
                  state, levels:['default'], current:'high', unsupported:true, unset:'default', model:'fake/test'
                })""", state)
                expect(section).to_contain_text(source)
                expect(select.locator("option:checked")).to_have_js_property("disabled", True)
                suffix = "not offered by fake/test" if state == "empty" else "saved, not checked"
                expect(select.locator("option:checked")).to_have_text(f"high ({suffix})")
            print("PASS controlled empty/unknown/unavailable Thinking notes", width, flush=True)
        finally:
            page.close()
            capture.api("POST", path, {key: {"thinking_default": "default"}}, token)


def mutation_checks(page, modal):
    """Save via the real Action; inject failures only in this disposable page."""
    select = modal.locator("#openclaw-thinking-default")
    note = modal.locator("#openclaw-status-section-thinking small")
    expect(note).to_contain_text("Advanced Params (Reasoning Effort)")
    expect(select).to_have_accessible_name("Thinking level")
    original = select.input_value()
    values = select.locator("option:enabled").evaluate_all("opts => opts.map(o => o.value)")
    alternative = next(value for value in values if value != original)
    def refill(route):
        if route.request.post_data_json.get("mode") == "thinking-default":
            page.evaluate("""() => {
              const s = window.__openclawStatus.session;
              s.fill('thinking', {...s.sections.thinking});
            }""")
        route.continue_()

    endpoint = "**/api/chat/actions/openclaw_status_action"
    page.route(endpoint, refill)
    select.select_option(value=alternative)
    expect(note).to_have_text(f"Saved: {alternative}.")
    expect(select).to_have_value(alternative)
    page.unroute(endpoint, refill)
    page.keyboard.press("Escape")
    modal.wait_for(state="hidden")
    page.locator(BUTTON).tap()
    expect(select).to_have_value(alternative)
    print("PASS Thinking persisted", flush=True)

    endpoint = "**/api/chat/actions/openclaw_status_action"

    refusals = iter(("Compact refused", "timeout"))

    def inject(route):
        mode = route.request.post_data_json.get("mode")
        if mode in ("thinking-default", "compact"):
            if mode == "thinking-default":
                expect(note).to_have_text("Saving...")
                expect(select).to_be_disabled()
            detail = next(refusals) if mode == "compact" else "Preference refused"
            route.fulfill(json={"status": "error", "detail": detail})
        else:
            route.continue_()

    page.route(endpoint, inject)
    try:
        select.select_option(value=original)
        expect(note).to_have_text("Could not save: Preference refused")
        expect(select).to_have_value(alternative)
        print("PASS Thinking rollback", flush=True)
        compact = modal.get_by_role("button", name="Compact", exact=True)
        compact.tap()
        expect(modal.get_by_role("alert").filter(has_text="Compact refused")).to_be_visible()
        expect(compact).to_be_enabled()
        compact.tap()
        expect(modal.get_by_role("alert").filter(has_text="timed out")).to_be_visible()
        expect(compact).to_be_enabled()
    finally:
        page.unroute(endpoint, inject)
    modal.get_by_role("button", name="Refresh").tap()
    expect(select).to_have_value(alternative)
    expect(modal.get_by_role("alert").filter(has_text="timed out")).to_have_count(0)
    print("PASS Compact timeout and refresh", flush=True)
    with page.expect_response(lambda r: r.url.endswith("/openclaw_status_action")
                              and r.request.post_data_json.get("mode") == "compact",
                              timeout=45000) as response:
        compact.tap()
    result = response.value.json()
    assert result["status"] in ("ok", "error")
    expect(compact).to_be_enabled()
    expect(modal.locator("#openclaw-status-section-context")).to_contain_text("200k tokens")
    if result["status"] == "error":
        detail = result["detail"]
        alert = "timed out" if detail == "timeout" else detail
        expect(modal.get_by_role("alert").filter(has_text=alert)).to_be_visible()
        print("PASS sandbox Compact error handling", flush=True)
    else:
        print("PASS sandbox Compact success", flush=True)


def server_checks(page, owner, key):
    """Real Action requests. Only the disposable server's deadline changes."""
    modal = page.locator(ROOT)
    page.keyboard.press("Escape")
    modal.wait_for(state="hidden")
    capture.send(page, "E2E_SLOW:12 CompactProbe")
    page.locator(".chat-assistant").filter(has_text="CompactProbe slow-1").first.wait_for()
    page.locator(BUTTON).tap()
    compact = modal.get_by_role("button", name="Compact", exact=True)

    def check(detail, pattern):
        with page.expect_response(lambda r: r.url.endswith("/openclaw_status_action")
                                  and r.request.post_data_json.get("mode") == "compact") as response:
            compact.tap()
        result = response.value.json()
        assert result == {"status": "error", "detail": detail}, (result.get("status"), result.get("detail") == "session busy")
        expect(modal.get_by_role("alert").filter(has_text=pattern)).to_be_visible()
        expect(compact).to_be_enabled()

    check("session busy", re.compile("in progress|session busy"))
    print("PASS server busy refusal", flush=True)
    page.locator(".chat-assistant").filter(has_text="slow-12").first.wait_for(timeout=30000)
    # The final streamed word precedes the terminal run event.
    page.locator('[id^="message-"]').filter(has=page.locator(".chat-assistant", has_text="slow-12")).last.locator(
        'button[aria-label="Copy"]').wait_for(state="attached", timeout=30000)
    deadline_at = monotonic() + 30
    while capture.gateway_call("sessions.describe", {"key": key})["session"].get("hasActiveRun"):
        assert monotonic() < deadline_at, "slow run still active"
        page.wait_for_timeout(500)
    path = "/api/v1/functions/id/openclaw_status_action"
    action = capture.api("GET", path, token=owner)
    original = {k: action[k] for k in ("id", "name", "content", "meta")}
    deadline = "_COMPACT_DEADLINE_S = 180"
    assert original["content"].count(deadline) == 1
    try:
        capture.api("POST", path + "/update", {
            **original, "content": original["content"].replace(deadline, "_COMPACT_DEADLINE_S = 0")
        }, owner)
        check("timeout", "timed out")
        print("PASS server deadline (zero seconds)", flush=True)
    finally:
        capture.api("POST", path + "/update", original, owner)


def group_checks(page):
    page.evaluate("""() => {
      const s = window.__openclawStatus.session;
      s.fill('scheduled', {rows:[{id:'s', title:'Morning', state:'running', cadence:'Daily'}]});
      s.fill('background', {rows:[{id:'c', title:'Build', status:'running', command:'echo QA'}]});
    }""")
    schedule = page.locator("#openclaw-status-section-scheduled")
    expect(schedule).to_contain_text("Daily")
    command = page.locator("#openclaw-status-section-background [data-openclaw-bg-row]")
    command.locator("button").tap()
    expect(command.locator("pre")).to_be_visible()
    page.evaluate("""() => {
      const s = window.__openclawStatus.session;
      s.stale = 'Schedule changed';
      s.fill('background', {rows:[{id:'c', title:'Build', status:'running', command:'echo updated'}]});
    }""")
    expect(schedule).to_contain_text("Schedule changed")
    expect(command.locator("pre")).to_be_visible()
    expect(command.locator("pre")).to_have_text("echo updated")
    page.evaluate("""() => window.__openclawStatus.session.fill('scheduled', {
        rows:[{id:'s', title:'Evening', state:'running', cadence:'Weekly'}]})""")
    expect(schedule).to_contain_text("Weekly")
    expect(schedule).not_to_contain_text("Schedule changed")
    page.evaluate("""() => window.__openclawStatus.session.fill('background', {
        rows:[{id:'c', title:'Build', status:'done', command:'echo complete'}]})""")
    expect(command.locator("pre")).to_be_visible()
    expect(command.locator("pre")).to_have_text("echo complete")
    endpoint = "**/api/chat/actions/openclaw_status_action"
    requests = []

    def rows(route):
        if route.request.post_data_json.get("mode") != "subagent-rows":
            route.continue_()
            return
        requests.append(True)
        route.fulfill(json={"status": "ok"})
        page.evaluate("""() => window.__openclawStatus.session.fill('subagents', {
           rows:[{id:'completed', title:'Replaced child', status:'done'}]})""")

    page.route(endpoint, rows)
    try:
        toggle = page.locator("button.fold").filter(has_text="Subagents")
        if toggle.get_attribute("aria-expanded") == "false":
            toggle.tap()
        page.evaluate("() => window.__openclawStatus.session.fill('subagents', {pending:true})")
        expect(page.get_by_text("Replaced child", exact=True)).to_be_visible()
        assert len(requests) == 1
    finally:
        page.unroute(endpoint, rows)
    print("PASS scheduled stale/refill and command expansion across refill", flush=True)


def refill_checks(page):
    endpoint = "**/api/chat/actions/openclaw_status_action"
    calls = []

    def no_fill(route):
        body = route.request.post_data_json
        if body.get("mode") in ("background-rows", "subagent-detail"):
            calls.append(body)
            route.fulfill(status=503, json={})
        else:
            route.continue_()

    page.route(endpoint, no_fill)
    try:
        page.evaluate("""() => {
          const s = window.__openclawStatus.session;
          s.identity.backgroundPollMs = s.identity.subagentPollMs = 250;
          s.busy = true;
          s.fill('background', {rows:[{id:'a', title:'Running job', status:'running'}]});
          s.fill('background', {rows:[], refill:true, errors:['Read failed']});
          const childSessionKey = 'test-child';
          const task = {id:'b', title:'Child', status:'running'};
          s.show({...task, childSessionKey});
          s.receive({task, childSessionKey, parent:{title:'Parent'}});
          s.receive({task, childSessionKey, parent:null, earlier:{count:1, more:false}});
        }""")
        drawer = page.locator(DRAWER)
        expect(drawer).to_contain_text("From Parent")
        drawer.get_by_text("Show earlier steps").tap()
        for _ in range(30):
            if all(sum(c["mode"] == mode and (mode == "background-rows" or c.get("earlier") is True)
                       for c in calls) >= 2
                   for mode in ("background-rows", "subagent-detail")):
                break
            page.wait_for_timeout(100)
        else:
            raise AssertionError("Missing no-fill retry")
        assert any(c.get("earlier") and c["taskId"] == "test-child" for c in calls)
        assert page.evaluate("""() => {
          const s = window.__openclawStatus.session;
          return s.busy && s.sections.background.rows[0].id === 'a';
        }""")
        assert page.evaluate("""() => {
          const s = window.__openclawStatus.session;
          s.receive({task:{...s.detail.task, status:'completed'}, childSessionKey:'test-child'});
          s.drawerError('test-child', 'Read failed');
          return s.detail.task.status === 'completed' && s.detail.parent.title === 'Parent';
        }""")
        print("PASS retained rows, parent, pagination, busy and no-fill retries", flush=True)
    finally:
        page.unroute(endpoint, no_fill)


def recovery_checks(page, modal):
    other = page.context.new_page()
    try:
        other.goto(page.url)
        other.locator(BUTTON).tap()
        other_modal = other.locator(ROOT)
        expect(other_modal).to_contain_text("200k tokens")
        identity = "window.__openclawStatus.identity.dialogId"
        other_id = other.evaluate(identity)
        original = page.evaluate(identity)
        assert original != other_id
        endpoint = "**/api/chat/actions/openclaw_status_action"

        def offline(route):
            if route.request.post_data_json.get("mode") == "status":
                route.fulfill(status=503, json={})
            else:
                route.continue_()

        page.route(endpoint, offline)
        try:
            refresh = modal.get_by_role("button", name="Refresh")
            refresh.tap()
            expect(modal.get_by_role("alert").filter(has_text="503")).to_be_visible()
        finally:
            page.unroute(endpoint, offline)
        refresh.tap()
        page.wait_for_function("(prior) => window.__openclawStatus?.identity.dialogId && "
                               "window.__openclawStatus.identity.dialogId !== prior", arg=original)
        expect(modal).to_contain_text("200k tokens")
        expect(modal.get_by_role("alert").filter(has_text="503")).to_have_count(0)
        assert other.evaluate(identity) == other_id
        other.keyboard.press("Escape")
        other_modal.wait_for(state="hidden")
        expect(modal).to_be_visible()
        print("PASS refresh recovery and same-account tab isolation", flush=True)
    finally:
        other.close()


def schedule_checks(page, key):
    section = page.locator("#openclaw-status-section-scheduled")
    section.locator("button.fold").tap()
    expect(section).to_contain_text("Nothing scheduled for this chat.")
    identity = "window.__openclawStatus.identity.dialogId"
    dialog = page.evaluate(identity)
    spec = {"schedule": {"kind": "every", "everyMs": 7200000}, "agentId": "main",
            "payload": {"kind": "agentTurn", "message": "QA scheduled task\nprivate second line"},
            "delivery": {"mode": "none"}}
    jobs = []
    try:
        for name, target in (("Unrelated job", "isolated"), ("QA live job", "session:" + key)):
            jobs.append(capture.gateway_call("cron.add", {**spec, "name": name, "sessionTarget": target})["id"])
        expect(section).to_contain_text("QA live job", timeout=30000)
        expect(section).to_contain_text("Every 2 h")
        expect(section).to_contain_text("QA scheduled task")
        expect(section).not_to_contain_text("private second line")
        expect(section).not_to_contain_text("Unrelated job")
        capture.gateway_call("cron.remove", {"id": jobs[-1]})
        jobs.pop()
        expect(section).to_contain_text("Nothing scheduled for this chat.", timeout=30000)
        assert page.evaluate(identity) == dialog
        print("PASS live chat-scoped schedule add/remove", flush=True)
    finally:
        for job in jobs:
            capture.gateway_call("cron.remove", {"id": job})


def child_checks(page, user, owner):
    path = "/api/v1/functions/id/openclaw_status_action"
    action = capture.api("GET", path, token=owner)
    original = {k: action[k] for k in ("id", "name", "content", "meta")}
    limit = "_DRAWER_HISTORY_PAGE = 1000"
    assert original["content"].count(limit) == 1
    section = page.locator("#openclaw-status-section-subagents")
    drawer = page.locator(DRAWER)

    def open_children():
        page.locator(BUTTON).tap()
        page.wait_for_function("() => !!window.__openclawStatus?.session.sections.subagents")
        fold = section.locator("button.fold")
        if fold.get_attribute("aria-expanded") == "false":
            fold.tap()

    capture.new_chat(page)
    capture.send(page, "E2E_SPAWN_PAGED")
    page.locator(".chat-assistant").filter(has_text="E2E_SPAWNED").first.wait_for()
    try:
        capture.api("POST", path + "/update", {
            **original, "content": original["content"].replace(limit, "_DRAWER_HISTORY_PAGE = 1")
        }, owner)
        open_children()
        section.locator("button", has_text="paged child").first.tap()
        expect(drawer).to_contain_text("E2E_TOOL_SAID_END", timeout=30000)
        expect(drawer).not_to_contain_text("E2E_TOOL_SAID_START")
        earlier = drawer.get_by_text("Show earlier steps")
        earlier.tap()
        expect(drawer).to_contain_text("E2E_TOOL_SAID_START")
        expect(drawer).to_contain_text("E2E_TOOL_SAID_END")
        expect(earlier).to_have_count(0)
        print("PASS child history offset paging", flush=True)
        page.keyboard.press("Escape")
        drawer.wait_for(state="hidden")
        page.keyboard.press("Escape")
        page.locator(ROOT).wait_for(state="hidden")
    finally:
        capture.api("POST", path + "/update", original, owner)

    capture.new_chat(page)
    chat = capture.send(page, "E2E_SPAWN_CLEANUP")
    page.locator(".chat-assistant").filter(has_text="E2E_CLEANUP_SPAWNED").first.wait_for()
    key = f"agent:main:openwebui-{user}-{chat}"
    deadline = monotonic() + 90
    while monotonic() < deadline:
        log = Path(os.environ["E2E_FAKE_LLM_LOG"]).read_text().splitlines()
        if all(any("[Subagent Task]" in line and tag in line for line in log)
               for tag in ("E2E_CLEAN_OK", "E2E_CLEAN_FAIL")) and not capture.gateway_call(
                   "sessions.list", {"spawnedBy": key, "limit": 10}).get("sessions"):
            break
        page.wait_for_timeout(1000)
    else:
        raise AssertionError("cleanup children did not run and disappear")
    open_children()
    for label in ("clean ok", "clean fail"):
        section.locator("button", has_text=label).first.tap()
        expect(drawer).to_contain_text("session was removed", timeout=20000)
        if label == "clean fail":
            expect(drawer).to_contain_text("returned a billing error")
        page.keyboard.press("Escape")
        drawer.wait_for(state="hidden")
    print("PASS deleted success and failed child drawers", flush=True)


def identity_checks(browser, output):
    """Only called inside the disposable stock stack, after the visual matrix."""
    from uuid import uuid4

    owner = capture.sign_in(os.environ["OWUI_EMAIL"], os.environ["OWUI_PASSWORD"])
    path = "/api/v1/functions/id/" + capture.MODEL.split(".", 1)[0] + "/valves"
    before = capture.api("GET", path, token=owner) or {}
    update = path + "/update"
    capture.api("POST", update, {**before, "OWNER_USERS": os.environ["OWUI_EMAIL"]}, owner)
    try:
        accounts = {"owner": owner}
        for kind in ("household", "guest"):
            email, password = uuid4().hex + "@e2e.invalid", uuid4().hex
            capture.api("POST", "/api/v1/auths/add", {
                "name": "QA", "email": email, "password": password, "role": "user",
            }, owner)
            accounts[kind] = capture.sign_in(email, password)
        users = {k: capture.api("GET", "/api/v1/auths/", token=t)["id"]
                 for k, t in accounts.items()}
        model = capture.MODEL
        capture.api("POST", "/api/v1/models/create", {
            "id": model, "base_model_id": None, "name": model,
            "params": {}, "meta": {}, "access_grants": [
                {"principal_type": "user", "principal_id": users[k], "permission": "read"}
                for k in ("household", "guest")
            ],
        }, owner)
        for kind, token in accounts.items():
            user = users[kind]
            page = capture.signed_in_page(browser, token, capture.PHONE)
            try:
                capture.new_chat(page, model)
                prompt = "E2E_SPAWN_LONG one helper" if kind == "owner" else "E2E_ECHO: QA_READY"
                capture.send(page, prompt)
                reply = "E2E_SPAWNED" if kind == "owner" else "QA_READY"
                page.locator(".chat-assistant").filter(has_text=reply).first.wait_for(timeout=20000)
                chat = page.url.split("/c/")[1].split("?")[0]
                history = capture.gateway_call("chat.history", {
                    "sessionKey": f"agent:main:openwebui-{user}-{chat}", "limit": 10,
                })
                turns = [m.get("__openclaw") or {} for m in history["messages"]
                         if m.get("role") == "user"]
                assert turns and all((t.get("senderIsOwner") is True) == (kind == "owner")
                                     for t in turns), kind
                page.locator(BUTTON).tap()
                modal = page.locator(ROOT)
                expect(modal.locator("#openclaw-status-section-context")).to_contain_text("200k tokens")
                expect(modal.locator("select")).to_be_enabled()
                assert page.evaluate("window.__openclawStatus.identity.chatId") == chat
                page.wait_for_function("() => !!window.__openclawStatus.session.sections.subagents")
                if kind == "owner":
                    expect(modal).to_contain_text("E2E_CHILDTASK")
                else:
                    expect(modal).not_to_contain_text("E2E_CHILDTASK")
                    assert not page.evaluate("""() =>
                        JSON.stringify(window.__openclawStatus.session.sections.subagents)
                          .includes('E2E_CHILDTASK')""")
                print("PASS identity", kind, flush=True)
                if kind == "owner":
                    schedule_checks(page, f"agent:main:openwebui-{user}-{chat}")
                    page.keyboard.press("Escape")
                    modal.wait_for(state="hidden")
                    child_checks(page, user, owner)
                    thinking_checks(page.context, output, owner, user)
                if kind == "guest":
                    mutation_checks(page, modal)
                    recovery_checks(page, modal)
                    server_checks(page, owner, f"agent:main:openwebui-{user}-{chat}")
                    copy_checks(page)
                    group_checks(page)
                    refill_checks(page)
            finally:
                page.context.close()
    finally:
        capture.api("POST", update, before, owner)


def observe(browser, output, width, theme, rtl):
    phone = width == 390
    ctx = browser.new_context(
        viewport={"width": width, "height": 844 if phone else 900},
        reduced_motion="reduce" if theme == "dark" else "no-preference",
        has_touch=phone,
        color_scheme=theme,
    )
    page = ctx.new_page()
    page.set_default_timeout(20000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)[:160]))
    label = f"{width}-{theme}-{'rtl' if rtl else 'ltr'}"
    cdp = ctx.new_cdp_session(page)
    cdp.send("Network.enable")
    origins = []
    cdp.on(
        "Network.webSocketWillSendHandshakeRequest",
        lambda ev: origins.append(ev["request"]["headers"].get("Origin")),
    )
    upgrades = []
    cdp.on(
        "Network.webSocketHandshakeResponseReceived",
        lambda ev: upgrades.append(ev["response"]["status"]),
    )
    try:
        page.goto(BASE + "/auth")
        page.locator("form input:visible").first.fill(os.environ["OWUI_EMAIL"])
        page.locator("input[type=password]").fill(os.environ["OWUI_PASSWORD"])
        with page.expect_response(BASE + "/api/v1/auths/signin") as login:
            page.locator("input[type=password]").press("Enter")
        assert login.value.ok
        page.wait_for_selector("#chat-input")
        capture.dismiss_popups(page)
        page.evaluate('(theme) => localStorage.setItem("theme", theme)', theme)
        origins.clear()
        upgrades.clear()
        capture.new_chat(page)
        if rtl:
            page.evaluate("document.documentElement.dir='rtl'")
        capture.send(page, "E2E_SPAWN_LONG one helper")
        page.locator(".chat-assistant").filter(has_text="E2E_SPAWNED").first.wait_for()
        button = page.locator(BUTTON)
        button.wait_for()
        page.screenshot(path=output / f"{label}-composer.png")
        button.focus()
        overflow = "() => [document.documentElement,document.body].map(el=>getComputedStyle(el).overflow)"
        unlocked = page.evaluate(overflow)
        start = monotonic()
        if phone:
            button.tap()
        else:
            page.keyboard.press("Enter")
        modal = page.locator(ROOT)
        modal.wait_for()
        mounted = monotonic()
        context = page.locator("#openclaw-status-section-context")
        expect(context).to_contain_text(re.compile(r"/ 200k tokens"), timeout=30000)
        filled = monotonic()
        assert origins and set(origins) == {BASE} and 101 in upgrades
        assert theme in page.locator("html").get_attribute("class").split()
        assert page.evaluate("getComputedStyle(document.body).direction") == (
            "rtl" if rtl else "ltr"
        )
        assert "e2e-default" in context.inner_text()
        assert button.evaluate(
            "e=>{const r=e.getBoundingClientRect(); return r.left>=0 && r.right<=innerWidth}"
        )
        row = dict(
            case=label,
            origin=origins[-1],
            ws=101,
            context=context.inner_text(),
            mount_ms=round((mounted - start) * 1000),
            filled_ms=round((filled - start) * 1000),
        )
        expect(modal).to_have_accessible_name("Claw")
        expect(modal.get_by_role("button", name="Close", exact=True)).to_be_visible()
        if theme == "dark":
            assert modal.evaluate("""el => [el,document.querySelector('.claw-scrim')].every(n =>
              getComputedStyle(n).transitionDuration === '0s' && getComputedStyle(n).animationName === 'none')""")
        row["initial_focus"] = modal.evaluate("el => el.contains(document.activeElement)")
        row["direction"] = modal.evaluate("el => getComputedStyle(el).direction") == ("rtl" if rtl else "ltr")
        row["no_demo"] = not page.get_by_role("button", name=re.compile("demo", re.I)).count()
        settle(modal)
        assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")
        assert_trapped(page, modal)
        assert button.evaluate("el=>!!el.closest('[inert],[aria-hidden=true]')")
        assert page.evaluate("document.body.hasAttribute('data-scroll-lock')")
        assert "hidden" in page.evaluate(overflow)
        page.screenshot(path=output / f"{label}-status.png")
        bounds = modal.bounding_box()
        bounds["height"] = min(bounds["height"], page.viewport_size["height"] - bounds["y"])
        page.screenshot(path=output / f"{label}-panel.png", clip=bounds,
                        mask=[modal.locator("a")])
        child = page.locator(
            "#openclaw-status-section-subagents button", has_text="E2E_CHILDTASK"
        ).first
        if phone:
            child.tap()
        else:
            child.click()
        drawer = page.locator(DRAWER)
        drawer.wait_for()
        expect(drawer).to_have_accessible_name("Agent details")
        row["portal"] = drawer.evaluate("d=>!document.querySelector('[data-testid=openclaw-status-modal-root]').contains(d)")
        settle(drawer)
        assert drawer.evaluate("""el => {
            const z = n => Number(getComputedStyle(n).zIndex);
            const parent = document.querySelector('[data-testid=openclaw-status-modal-root]');
            const shade = document.querySelector('.claw-child-scrim');
            return !!shade && z(parent) < z(shade) && z(shade) < z(el)
        }""")
        assert_trapped(page, drawer)
        before = page.evaluate("window.scrollY")
        more = drawer.locator('[data-openclaw-more="task"]')
        if phone:
            more.tap()
        else:
            more.click()
        box = page.locator("#openclaw-drawer-task [data-openclaw-block-text]")
        page.wait_for_function("""() => {
          const b=document.querySelector('#openclaw-drawer-task [data-openclaw-block-text]');
          return b && b.scrollHeight>b.clientHeight;
        }""")
        page.screenshot(path=output / f"{label}-nested.png")
        rect = box.bounding_box()
        x = rect["x"] + rect["width"] / 2
        y = rect["y"] + rect["height"] * 0.75
        if phone:
            for kind, dy in [
                ("touchStart", 0),
                ("touchMove", 40),
                ("touchMove", 90),
                ("touchEnd", 0),
            ]:
                cdp.send(
                    "Input.dispatchTouchEvent",
                    dict(
                        type=kind,
                        touchPoints=[] if kind == "touchEnd" else [dict(x=x, y=y - dy)],
                    ),
                )
        else:
            page.mouse.move(x, y)
            page.mouse.wheel(0, 150)
        page.wait_for_function("""() => document.querySelector(
            '#openclaw-drawer-task [data-openclaw-block-text]').scrollTop>0""")
        assert page.evaluate("window.scrollY") == before
        row["scrolled"] = "touch" if phone else "wheel"
        page.keyboard.press("Escape")
        drawer.wait_for(state="hidden")
        if phone:
            assert_snap(modal, 0.68)
        row["drawer_closed"] = not drawer.is_visible()
        row["status_preserved"] = modal.is_visible()
        expect(child).to_be_focused()
        row["child_focus_restored"] = child.count() > 0 and child.evaluate(
            "e=>e===document.activeElement"
        )
        if not phone:
            child.click()
            drawer.wait_for()
            assert_trapped(page, drawer)
            page.mouse.click(8, 8)
            drawer.wait_for(state="hidden")
            expect(modal).to_be_visible()
            expect(child).to_be_focused()
        if modal.is_visible():
            page.keyboard.press("Escape")
            modal.wait_for(state="hidden")
        page.wait_for_function("!document.body.hasAttribute('data-scroll-lock')")
        assert page.evaluate(overflow) == unlocked
        expect(button).to_be_focused()
        row["composer_focus_restored"] = button.evaluate(
            "e=>e===document.activeElement"
        )
        button.focus()
        page.keyboard.press("Enter")
        modal.wait_for()
        page.keyboard.press("Escape")
        modal.wait_for(state="hidden")
        expect(button).to_be_focused()
        row["single_focus_restored"] = button.evaluate("e=>e===document.activeElement")
        if phone:
            hold_toast = label == "390-light-ltr"
            if hold_toast:
                ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
                # Keep the actual Sonner notification through all three swipes.
                # Only stretch expiry timers scheduled during the Copy action.
                page.evaluate("""() => {
                  const timer = window.setTimeout;
                  window.setTimeout = (fn, delay, ...args) =>
                    timer(fn, delay >= 2000 && delay <= 5000 ? 30000 : delay, ...args);
                  window.restoreExpiry = () => { window.setTimeout = timer; };
                }""")
                page.locator('button[aria-label="Copy"]').last.tap()
                toast = page.locator("[data-sonner-toast]:not([data-qa-stack])").last
                expect(toast).to_be_visible()
                page.wait_for_timeout(500)
                page.evaluate("window.restoreExpiry()")
            button.tap()
            modal.locator("[data-part=grabber]").wait_for()
            assert_snap(modal, 0.68)
            # Exercise hybrid input: stationary cursor over the moving rows.
            if not hold_toast:
                page.mouse.move(195, 460)
            swipe_handle(cdp, modal, -192)
            assert_snap(modal, 0.96)
            if hold_toast:
                # Exercise the stock toast container at two heights and the
                # same DOM geometry as an expanded stack, without another API call.
                toast.evaluate("""el => {
                  el.append(document.createElement('br'), 'Second notification line');
                  el.style.height = 'auto';
                  const extra = document.createElement('li');
                  extra.dataset.sonnerToast = '';
                  extra.dataset.visible = 'true';
                  extra.dataset.qaStack = 'true';
                  extra.textContent = 'Stacked notification';
                  el.parentNode.append(extra);
                  extra.style.cssText = 'position:fixed;top:94px;left:0;width:100%;height:58px;transform:none;opacity:1';
                }""")
                page.wait_for_function("""() => {
                  const handle = document.querySelector('[data-testid=openclaw-status-modal-root] [data-part=grabber]');
                  const rows = [...document.querySelectorAll('[data-sonner-toast]')];
                  return rows.length >= 2 && rows.every(n => n.getBoundingClientRect().bottom <
                    handle.getBoundingClientRect().top);
                }""", timeout=4000)
                assert_snap(modal, 0.96)
                bounds = toast.bounding_box()
                assert modal.locator("[data-part=grabber]").bounding_box()["y"] > bounds["y"] + bounds["height"]
                expect(toast).to_be_visible()
                page.screenshot(path=output / "390-stack.png",
                                clip={"x": 0, "y": 0, "width": 390, "height": 440},
                                mask=[page.locator(".chat-assistant, #chat-input")])
                print("PASS stacked toast geometry", flush=True)
            assert_trapped(page, modal)
            swipe_handle(cdp, modal, 192)
            assert_snap(modal, 0.68)
            row["snap_cycle"] = True
            swipe_handle(cdp, modal, 300)
            modal.wait_for(state="hidden", timeout=4000)
            expect(button).to_be_focused()
            row["drag_closed"] = True
            if hold_toast:
                expect(toast).to_be_visible()
                print("PASS mobile toast through snap cycle and dismissal", flush=True)
        if label == "390-dark-ltr":
            page.wait_for_function("!history.state?.clawRoot && !history.state?.clawDetail")
            original_url = page.url
            page.goto(BASE + "/")
            page.locator("#chat-input").wait_for()
            home = page.url
            page.goto(original_url)
            button.wait_for()
            entry = page.evaluate("navigation.currentEntry.index")
            button.tap()
            expect(context).to_contain_text("200k tokens", timeout=30000)
            fold = page.locator("#openclaw-status-section-subagents button.fold[aria-expanded=false]")
            if fold.count():
                fold.tap()
            child.tap()
            drawer.wait_for()
            page.wait_for_function("!!history.state?.clawDetail")
            page.reload()
            button.wait_for()
            print("reload history delta", page.evaluate("navigation.currentEntry.index") - entry, flush=True)
            page.wait_for_function("i => navigation.currentEntry.index === i", arg=entry)
            expect(modal).to_have_count(0)
            expect(drawer).to_have_count(0)
            assert page.url == original_url
            page.go_back()
            expect(page).to_have_url(home)
            print("PASS stock reload from detail clears both layer entries", flush=True)
        if label == "1366-light-ltr":
            toolbar = page.locator('button[aria-label="OpenClaw Status"]').last
            page.locator(".chat-assistant").last.hover()
            ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
            page.locator('button[aria-label="Copy"]').last.click()
            toast = page.locator("[data-sonner-toast]").last
            expect(toast).to_be_visible()
            toolbar.click()
            modal.wait_for()
            expect(toast).to_be_visible()
            page.wait_for_function("root => document.querySelector(root)?.contains(document.activeElement)",
                                   arg=ROOT, timeout=3000)
            expect(toast).to_be_visible()
            print("PASS stock Copy toast coexists with toolbar dialog", flush=True)
            expect(context).to_contain_text("200k tokens")
            assert page.evaluate("window.__openclawStatus.identity.chatId === location.pathname.split('/').pop()")
            page.keyboard.press("Escape")
            modal.wait_for(state="hidden")
            page.goto(BASE + "/")
            page.locator("#chat-input").wait_for()
            expect(modal).to_have_count(0)
            page.go_back()
            button.click()
            expect(context).to_contain_text("200k tokens")
            assert page.evaluate("window.__openclawStatus.identity.chatId === location.pathname.split('/').pop()")
            print("PASS toolbar and history navigation", flush=True)
        assert not errors, errors
        print(json.dumps(row))
        (output / f"{label}.json").write_text(json.dumps(row, indent=2))
    except Exception:
        print(label, "Status state:", page.evaluate("""() => ({
            mounted: !!document.querySelector('[data-testid=openclaw-status-modal-root]'),
            active: document.activeElement?.tagName,
            sources: Object.keys(window.__openclawStatus?.session?.sections ?? {}),
            childButtons: document.querySelectorAll('#openclaw-status-section-subagents button').length
        })"""))
        raise
    finally:
        ctx.close()


if __name__ == "__main__":
    root = Path(os.environ["E2E_ROOT"])
    if not (
        os.environ.get("E2E_STACK") == "1"
        and os.environ.get("OPENCLAW_VERSION") == "2026.12.16"
        and capture.BASE == BASE
        and Path.home() == root / "home"
        and (root / "logs/owui.id").is_file()
        and os.readlink("/proc/self/ns/net") != os.readlink("/proc/1/ns/net")
        and os.environ.get("OWUI_IMAGE") == "ghcr.io/open-webui/open-webui:v0.14.3"
    ):
        sys.exit("Requires isolated e2e-local, Gateway 2026.12.16 and stock 0.14.3")
    output = root / "evidence"
    output.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        from preview_races import check
        browser = pw.chromium.launch()
        race_page = browser.new_page()
        check(race_page)
        race_page.close()
        for width in (390, 1366):
            for theme in ("light", "dark"):
                for rtl in (False, True):
                    observe(browser, output, width, theme, rtl)
        identity_checks(browser, output)
        browser.close()

    required = ("initial_focus", "direction", "no_demo", "drawer_closed", "status_preserved",
                "child_focus_restored", "composer_focus_restored", "single_focus_restored")
    failures = {}
    for case in sorted(output.glob("*.json")):
        data = json.loads(case.read_text())
        failures[case.stem] = [key for key in required if not data[key]]
    print("Matrix failures:", failures)
    assert len(failures) == 8 and not any(failures.values()), failures
