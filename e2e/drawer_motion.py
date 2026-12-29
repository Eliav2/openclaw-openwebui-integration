"""Run after the UI build and bun test/build.js. All browser traffic is synthetic."""

import sys
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from preview_back import SETUP, DRAWER

UI = Path(__file__).resolve().parents[1] / "ui"
SIZE = {"width": 390, "height": 780}
FRAME = """<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<style>*{box-sizing:border-box}</style><body><textarea>Draft</textarea></body>"""


def page(browser, rtl=False):
    p = browser.new_page(
        viewport=SIZE,
        has_touch=True,
        is_mobile=True,
        reduced_motion="reduce" if rtl else "no-preference",
    )
    p.set_default_timeout(3500)
    p.route("**/*", lambda r: r.fulfill(content_type="text/html", body=FRAME))
    if rtl:
        p.add_init_script(
            "document.addEventListener('DOMContentLoaded',()=>{document.documentElement.dir='rtl';document.documentElement.className='dark'})"
        )
    return p


def boxes(p):
    return p.locator(".claw-popup").evaluate_all(
        "els=>els.map(e=>{const r=e.getBoundingClientRect();return [r.y,r.width,r.height]})"
    )


def touch(cdp, kind, x, y):
    cdp.send(
        "Input.dispatchTouchEvent",
        {
            "type": "touch" + kind,
            "touchPoints": [] if kind == "End" else [{"x": x, "y": y}],
        },
    )


def drag(p, target, distance, reverse=False):
    box = target.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    cdp = p.context.new_cdp_session(p)
    try:
        touch(cdp, "Start", x, y)
        for i in range(1, 13):
            touch(cdp, "Move", x, y + distance * i / 12)
        if reverse:
            p.evaluate(
                "() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))"
            )
            live = boxes(p)
            # A rear transition delayed by 200 ms would lag a moving finger.
            expected = SIZE["width"] * 0.05 * distance / live[-1][2]
            assert abs(live[0][1] - SIZE["width"] * 0.95 - expected) < 2, live
        p.wait_for_timeout(230)
        middle = boxes(p)
        if reverse:
            for i in range(11, 2, -1):
                touch(cdp, "Move", x, y + distance * i / 12)
            p.wait_for_timeout(230)
        touch(cdp, "End", x, y)
        return middle
    finally:
        cdp.detach()


def trace(p):
    p.evaluate("""() => {
      window.samples=[];
      window.bottoms=[];
      function sample(){
        const footer=document.querySelector('.claw-popup footer');
        if(footer) bottoms.push(footer.getBoundingClientRect().bottom);
        samples.push([...document.querySelectorAll('.claw-popup')].map(e=>{
          const r=e.getBoundingClientRect();return [r.y,r.width,r.height]}));
        window.sampleId=requestAnimationFrame(sample)
      }
      sample()
    }""")


def finish(p, count):
    settled(p, count)
    p.evaluate("()=>new Promise(requestAnimationFrame)")
    return p.evaluate("() => {cancelAnimationFrame(sampleId);return samples}")


def near(a, b):
    # CSS pixels, not frame counts: tolerate device rounding, not a changed snap.
    return len(a) == len(b) and all(
        abs(x - y) < 1 for u, v in zip(a, b) for x, y in zip(u, v)
    )


def check_footer(p, closed=False):
    # 16px peek + 5% shrink on the 82vh sheet, plus border and rounding.
    bottoms = p.evaluate("bottoms")
    height = SIZE["height"]
    assert min(bottoms) > height - 52 and max(bottoms) <= height + 1, (
        min(bottoms),
        max(bottoms),
    )
    if closed:
        assert abs(bottoms[-1] - height) < 2
        print("footer during dismissal", min(bottoms), max(bottoms), bottoms[-1])


def stack(browser, snap, rtl):
    p = page(browser, rtl)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.goto(f"http://localhost/#{snap}")
    p.add_script_tag(path=str(UI / "dist/test/test.js"))
    dialogs = p.locator("[role=dialog]")
    handle = p.locator(".claw-grab").last

    def open_level(i):
        p.get_by_text("Start" if i == 1 else f"Open {i - 1}", exact=True).tap()
        expect(dialogs).to_have_count(i)
        expect(dialogs.last).to_have_accessible_name(f"Level {i}")
        expect(dialogs.last).to_be_focused()
        expect(dialogs.last).to_have_attribute("dir", "rtl" if rtl else "ltr")
        p.wait_for_timeout(400)
        return boxes(p)

    trace(p)
    root = open_level(1)
    painted = [f for f in finish(p, 1) if f]
    if rtl:
        assert all(near(f, root) for f in painted[2:]), painted[:6]
    else:
        assert any(root[0][0] + 5 < f[0][0] < SIZE["height"] - 5 for f in painted)
        assert near(painted[-1], root)
    assert abs(root[0][0] - (1 - snap) * SIZE["height"]) < 1, root
    trace(p)
    pair = open_level(2)
    finish(p, 2)
    check_footer(p)
    assert (
        p.locator(".claw-grab").first.evaluate("e=>getComputedStyle(e).opacity") == "0"
    )
    assert abs(pair[1][0] - pair[0][0] - 16) < 1
    trace(p)
    middle = drag(p, handle, 300, True)
    frames = finish(p, 2)
    # At 300/640 travel the rear width gains about 9 px. The bounds
    # separate no progress from a whole layer (19.5 px) even on slow CI.
    assert 5 < middle[0][1] - pair[0][1] < 15, middle
    assert abs(middle[1][0] - pair[1][0] - 300) < 3
    assert near(pair, frames[-1])
    assert max(f[1][0] for f in frames) < middle[1][0] + 5
    trace(p)
    p.get_by_text("Steps", exact=True).last.tap()
    p.get_by_text("Step 49", exact=True).last.wait_for()
    assert all(near(f, pair) for f in finish(p, 2))
    trigger = p.locator(".claw-trigger").last
    held = drag(p, trigger, 80, True)
    assert abs(held[1][0] - pair[1][0] - 80) < 3
    expect(trigger).to_have_attribute("aria-expanded", "true")
    p.wait_for_timeout(450)
    assert near(boxes(p), pair)
    triple = open_level(3)
    assert abs(triple[-1][2] - 0.62 * SIZE["height"]) < 1
    assert triple[0][1] < triple[1][1] < triple[2][1]
    trace(p)
    short = drag(p, handle, 60)
    frames = finish(p, 3)
    assert short[0][1] > triple[0][1] + 1 and short[1][1] > triple[1][1] + 1
    assert near(frames[-1], triple)
    if not rtl:
        peak = max(range(len(frames)), key=lambda j: frames[j][-1][0])
        assert any(
            triple[-1][0] + 2 < f[-1][0] < short[-1][0] - 2 for f in frames[peak:]
        ), "front jumped on release"
    assert max(f[-1][0] for f in frames) < triple[-1][0] + 70
    trace(p)
    p.keyboard.press("Escape")
    frames = [f[:2] for f in finish(p, 2) if len(f) >= 2]
    assert near(frames[-1], pair), (frames[-1], pair)
    # Both layers share the transition clock. Compare within a sampled
    # frame, not wall-clock milliseconds, even when the runner drops frames.
    settled = [
        next(
            j
            for j in range(len(frames))
            if all(near([f[i]], [pair[i]]) for f in frames[j:])
        )
        for i in range(2)
    ]
    assert abs(settled[0] - settled[1]) <= 2, settled
    if rtl:
        assert (
            p.locator(".claw-popup").last.evaluate(
                "e=>getComputedStyle(e).transitionDuration"
            )
            == "0s"
        )
    else:
        assert any(triple[0][1] + 1 < f[0][1] < pair[0][1] - 1 for f in frames)
    expect(p.get_by_text("Open 2", exact=True)).to_be_focused()
    p.go_back()
    p.wait_for_timeout(450)
    assert near(boxes(p), root)
    expect(p.get_by_text("Open 1", exact=True)).to_be_focused()
    reopened = open_level(2)
    assert near(reopened, pair)
    assert drag(p, handle, 300, True)[0][1] > reopened[0][1] + 5
    p.wait_for_timeout(450)
    assert near(boxes(p), pair)
    trace(p)
    dragged = drag(p, handle, 480)
    finish(p, 1)
    assert abs(dragged[1][0] - pair[1][0] - 480) < 3
    check_footer(p, closed=True)
    expect(dialogs).to_have_count(1)
    p.wait_for_timeout(450)
    assert near(boxes(p), root)
    open_level(2)
    open_level(3)
    for i in [2, 1, 0]:
        trace(p)
        p.go_back()
        expect(dialogs).to_have_count(i)
        leaving = [f[-1][0] for f in finish(p, i) if len(f) == i + 1]
        if not rtl:
            assert leaving and max(leaving) - min(leaving) > 20, leaving
    p.get_by_text("Start", exact=True).press("Enter")
    expect(dialogs).to_have_count(1)
    expect(dialogs.first).to_be_focused()
    assert (
        p.locator(".claw-popup").evaluate("e=>getComputedStyle(e).outlineWidth")
        == "2px"
    )
    assert not errors, errors
    p.wait_for_timeout(350)
    assert near(boxes(p), root)
    print(
        "snap",
        snap,
        "RTL",
        rtl,
        "before/drag/after",
        root,
        middle,
        boxes(p),
        flush=True,
    )
    p.close()


def reopen(browser, reduced, back):
    """Reopen through the same composer loading API before the previous outro ends."""
    p = page(browser)
    p.emulate_media(reduced_motion="reduce" if reduced else "no-preference")
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.goto("http://localhost/start")
    p.add_script_tag(path=str(UI / "dist/claw.js"))
    p.evaluate("""() => {
      document.body.style.height = "3200px";
      history.replaceState({prior:true}, "", "/prior");
      history.pushState({chat:true}, "", "/chat");
      scrollTo(0, 640);
      const trigger = document.createElement("button");
      trigger.style.cssText = "position:fixed;top:10px;left:10px";
      trigger.id = "open";
      trigger.textContent = "Status";
      document.body.append(trigger);
      trigger.onclick = () => ClawPreview.loading(document.createElement("div"),
        "test", () => {}, () => {}, () => trigger);
      trigger.focus();
      trigger.click();
    }""")
    close = p.locator(".claw-drawer button.close")
    close.wait_for()
    p.wait_for_function(
        "history.state?.clawRoot && document.body.style.overflow === 'hidden'"
    )
    p.wait_for_timeout(300)
    leaving = p.evaluate(
        """back => new Promise(resolve => {
      const sheet = document.querySelector(".claw-drawer");
      function reopen(){
        const exiting = sheet.hasAttribute('data-leaving');
        document.querySelector('#open').click();
        resolve(exiting);
      }
      if(back){
        addEventListener('popstate', () => requestAnimationFrame(reopen), {once:true});
        history.back();
      } else {
        document.querySelector('.claw-drawer button.close').click();
        requestAnimationFrame(reopen);
      }
    })""",
        back,
    )
    assert leaving == (not reduced)
    p.wait_for_timeout(450)
    expect(p.locator(".claw-drawer")).to_have_count(1)
    expect(p.locator(".claw-scrim")).to_have_count(1)
    expect(close).to_be_enabled()
    close.tap()
    expect(p.locator("[role=dialog],.claw-scrim")).to_have_count(0)
    p.wait_for_timeout(300)
    state = """() => [scrollY, document.body.style.overflow,document.documentElement.style.overflow,
        document.querySelectorAll('[inert],[aria-hidden=true]').length,document.activeElement.id,
        location.pathname, !!history.state?.clawRoot]"""
    print("reopen", reduced, back, leaving, p.evaluate(state), flush=True)
    assert p.evaluate(state) == [640, "", "", 0, "open", "/chat", False]
    p.go_back()
    p.wait_for_timeout(300)
    assert p.evaluate("location.pathname === '/prior' && history.state?.prior")
    assert not p.locator("[role=dialog],.claw-scrim").count()
    assert not errors, errors
    p.close()


def interrupted_close(browser, cause):
    p = page(browser)
    p.goto("http://localhost/start")
    p.add_script_tag(path=str(UI / "dist/claw.js"))
    p.evaluate("""() => {
        window.startStatus = () => ClawPreview.loading(
            document.createElement('div'), 'test', () => {}, () => {});
    }""")
    if cause == "detail":
        p.evaluate(SETUP)
        p.get_by_role("button", name="done row").tap()
        p.locator(DRAWER).wait_for()
        assert p.evaluate("!!history.state.clawDetail && !history.state.clawRoot")
    else:
        p.evaluate("startStatus()")
        p.wait_for_function("!!history.state?.clawRoot")
        p.evaluate(
            """cause => {
            history.go = () => {
                delete history.go;
                if (cause === 'throw') throw Error('history unavailable');
            };
        }""",
            cause,
        )
    p.evaluate("""() => {
        window.__openclawStatus.closeDialog();
        if (!window.__openclawStatusClosing) throw Error("no shared close");
        startStatus();
    }""")
    # Wait past the old layer's exit and the queued history traversal.
    p.wait_for_timeout(1400)
    expect(p.locator(".claw-drawer")).to_have_count(1, timeout=1000)
    assert p.evaluate("!!history.state?.clawRoot && !history.state.clawDetail")
    assert p.evaluate("!('__openclawStatusClosing' in window)")
    p.locator(".claw-drawer button.close").tap()
    expect(p.locator(".claw-drawer")).to_have_count(0)
    p.close()


def cancelled_exit(browser):
    p = page(browser)
    p.goto("http://localhost/#0.68")
    p.add_script_tag(path=str(UI / "dist/test/test.js"))
    for label in ("Start", "Open 1", "Open 2"):
        p.get_by_text(label, exact=True).tap()
    p.wait_for_timeout(350)
    before = boxes(p)
    assert len(before) == 3
    p.evaluate("""async () => {
      const top = document.querySelectorAll('.claw-drawer')[2];
      dispatchEvent(new PopStateEvent('popstate',{state:{depth:2}}));
      await new Promise(requestAnimationFrame);
      if (!top.hasAttribute('data-leaving')) throw Error('exit did not start');
      dispatchEvent(new PopStateEvent('popstate',{state:{depth:3}}));
    }""")
    p.wait_for_timeout(400)
    assert not p.locator("[data-leaving],[data-returning],[style*='--return-']").count()
    assert near(boxes(p), before)
    p.close()


def locked(p, count):
    expect(p.locator("[role=dialog]")).to_have_count(count)
    assert p.evaluate("""() => getComputedStyle(document.body).overflow === 'hidden'
        && getComputedStyle(document.body).pointerEvents === 'none'
        && !!document.activeElement.closest('[role=dialog]')""")


def rotate(browser, composer, detail):
    p = page(browser)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.goto("http://localhost/chat")
    p.add_script_tag(path=str(UI / "dist/claw.js"))
    start = "ClawPreview.open({messageId:'m',dialogId:'test'});"
    if composer:
        start = """ClawPreview.loading(document.createElement('div'),'test',()=>{},()=>{});
          window.__openclawStatus.session.loading=false;"""
    p.evaluate(
        SETUP.replace("ClawPreview.open({dialogId:'test',subagentPollMs:350});", start)
    )
    p.get_by_role("button", name="done row").wait_for()
    if detail:
        p.get_by_role("button", name="done row").tap()
        p.evaluate("load()")
    for size in (SIZE, {"width": 844, "height": 390}, SIZE):
        p.set_viewport_size(size)
        p.wait_for_timeout(450)
        locked(p, 2 if detail else 1)
        if detail:
            expect(p.locator(DRAWER)).to_be_visible()
    if detail:
        p.go_back()
        locked(p, 1)
    p.locator(".claw-drawer button.close").tap()
    expect(p.locator("[role=dialog]")).to_have_count(0)
    assert not errors, errors
    p.close()


def background_open(browser, mid_exit):
    # Playwright keeps pages active. Model a hidden tab by suspending the
    # outgoing Svelte animation clock; leave history and focus traps real.
    p = page(browser)
    p.goto("http://localhost/chat")
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    script = (
        "(()=>{"
        + (UI / "dist/claw.js").read_text()
        + "\nClawPreview.open({messageId:'m',dialogId:'test'});})();"
    )
    p.add_script_tag(content=script)
    p.wait_for_timeout(400)
    locked(p, 1)
    p.evaluate(
        """mid => {
      const animate = Element.prototype.animate;
      Element.prototype.animate = function(...args) {
        const a = animate.apply(this,args);
        a.pause();
        return a;
      };
      if(mid) window.__openclawStatus.closeDialog();
      Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange'));
    }""",
        mid_exit,
    )
    p.add_script_tag(content=script)
    p.wait_for_timeout(1400)
    assert p.locator("[role=dialog]").count() == 1, errors
    p.evaluate(
        "delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))"
    )
    locked(p, 1)
    assert not errors, errors
    p.close()


def inline_replacement(browser, first, second, detail, triple=False, composer=False):
    """Each message action evaluates the bundle in a fresh closure."""
    p = page(browser)
    errors = []
    p.on("pageerror", lambda error: errors.append(str(error)))
    p.goto("http://localhost/chat")

    p.evaluate("history.replaceState({host:true}, '', '/chat')")

    def launch(path):
        p.add_script_tag(
            content="(()=>{"
            + Path(path).read_text()
            + "\nClawPreview.open({messageId:'message',dialogId:'test',subagentPollMs:350});})();"
        )
        p.evaluate(
            SETUP.replace("history.pushState({host:true}, '', '/chat');", "").replace(
                "ClawPreview.open({dialogId:'test',subagentPollMs:350});", ""
            )
        )

    if composer:
        p.add_script_tag(path=str(first))
        p.evaluate(
            "ClawPreview.loading(document.createElement('div'),'test',()=>{},()=>{})"
        )
        p.wait_for_function("!!history.state?.clawRoot")
    else:
        launch(first)
    if detail:
        p.get_by_role("button", name="done row").tap()
        expect(p.locator(DRAWER)).to_be_focused()
        p.evaluate("load()")
    launch(second)
    if triple:
        launch(second)
    p.wait_for_timeout(650)
    state = """()=>[document.querySelectorAll('[role=dialog]').length,
      getComputedStyle(document.body).overflow,getComputedStyle(document.body).pointerEvents,
      !!document.activeElement.closest('[role=dialog]')]"""
    opened = p.evaluate(state)
    if triple:
        p.go_back()
    else:
        p.evaluate("window.__openclawStatus?.closeDialog()")
    p.wait_for_timeout(450)
    closed = p.evaluate(state)
    if triple:
        assert p.evaluate(
            "location.pathname === '/chat' && history.state?.host && !history.state.clawRoot"
        )
    assert p.evaluate("!('__openclawStatusClosing' in window)")
    hidden = p.locator("[inert],[aria-hidden=true]").count()
    p.close()
    assert (
        not errors
        and opened == [1, "hidden", "none", True]
        and closed == [0, "visible", "auto", False]
        and not hidden
    ), (errors, opened, closed, hidden)


def replacement(browser, previous):
    """Open the previous built bundle, then use the new one in the same document."""
    p = page(browser)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.goto("http://localhost/chat")
    p.add_script_tag(path=previous)
    p.evaluate(SETUP)
    row = p.get_by_role("button", name="done row")
    row.tap()
    expect(p.locator(DRAWER)).to_be_focused()
    p.add_script_tag(path=str(UI / "dist/claw.js"))
    # Same route, no extra router entry during replacement.
    p.evaluate(SETUP.replace("history.pushState({host:true}, '', '/chat');", ""))
    expect(p.locator("[role=dialog]")).to_have_count(1)
    expect(p.locator(".claw-popup")).to_have_count(1)
    row.tap()
    p.evaluate("load()")
    expect(p.locator(DRAWER)).to_be_focused()
    p.keyboard.press("Escape")
    expect(row).to_be_focused()
    p.keyboard.press("Escape")
    expect(p.locator("[role=dialog]")).to_have_count(0)
    expect(p.locator("textarea")).to_have_value("Draft")
    p.locator("textarea").tap()
    assert not errors, errors
    p.close()
    print("PASS replacement", flush=True)


def settled(p, count=1):
    p.wait_for_function("""count => {
      const sheets = document.querySelectorAll('.claw-window');
      return sheets.length === count && [...sheets].every(el =>
        !el.matches('[data-dragging],[data-leaving]') &&
        !el.getAnimations({subtree:true}).some(a => (a.pending || a.playState === 'running')
          && a.effect.getTiming().iterations !== Infinity))
    }""", arg=count)


def scroll_back(browser, nested, steps):
    p = page(browser)
    try:
        p.goto("http://localhost/start")
        p.add_script_tag(path=str(UI / "dist/claw.js"))
        p.evaluate(SETUP)
        if nested:
            p.locator("[data-openclaw-row=done]").tap()
            p.evaluate("""() => {
              const {args,resolve} = calls.at(-1);
              window.__openclawStatus.session.receive({
                childSessionKey:args.taskId, task:{title:'Run',task:'Read',status:'done'},
                items:Array.from({length:60},(_,i)=>({kind:'text',id:'i'+i,text:'Step '+i}))
              }, args.detailRequest);
              resolve({status:'ok'});
            }""")
        else:
            p.evaluate("""() => window.__openclawStatus.session.fill('background', {rows:
              Array.from({length:40},(_,i)=>({id:'cmd'+i,title:'Build '+i,status:'running'}))})""")
        count = 2 if nested else 1
        settled(p, count)
        sheet = p.locator(".claw-window").last
        body = sheet.locator(".claw-body")
        cdp = p.context.new_cdp_session(p)
        start = boxes(p)
        for scroll in (40, 72, 150, 450, 0):
            assert body.evaluate("(e,n)=>{e.scrollTop=n;return e.scrollTop}", scroll) == scroll
            x, y = 130, body.bounding_box()["y"] + 28
            assert body.evaluate("(e,[x,y])=>e.contains(document.elementFromPoint(x,y))", [x,y])
            trace(p)
            touch(cdp, "Start", x, y)
            distance = 200 if scroll else 60
            for i in range(1, steps + 1):
                touch(cdp, "Move", x, y + distance * i / steps)
            p.evaluate("()=>new Promise(requestAnimationFrame)")
            held = boxes(p)
            touch(cdp, "End", x, y)
            if not scroll:
                assert held[-1][0] > start[-1][0] + 40, held
                break
            assert near(start, held), (nested, steps, scroll, start, held)
            assert all(near(start, frame) for frame in finish(p, count)), (nested, steps, scroll)
            assert body.evaluate("e=>e.scrollTop") < scroll
            if scroll <= 150:
                assert body.evaluate("e=>e.scrollTop") == 0
    finally:
        p.close()


def control_setup(p):
    p.set_default_timeout(4000)
    p.route("**/*", lambda r: r.fulfill(content_type="text/html", body=FRAME))
    p.goto("http://localhost/start")
    p.add_script_tag(path=str(UI / "dist/claw.js"))
    p.evaluate(SETUP)
    p.evaluate("""() => {
      const s=window.__openclawStatus.session;
      Object.assign(s.identity,{chatId:'c',messageId:'m',sessionId:'s'});
      s.fill('context',{context:{pct:10,usedTokens:'1',totalTokens:'2'}});
      window.requests=[];
      s.ask=async mode=>{requests.push(mode);return {status:'ok'}};
    }""")
    settled(p)


def touch_control(browser, control):
    p = page(browser)
    try:
        control_setup(p)
        if control == "fold":
            p.evaluate("""() => window.__openclawStatus.session.fill('background',
                {rows:[{id:'cmd',title:'Build',status:'done'}]})""")
            button = p.locator("[data-openclaw-fold=background]")
            expect(button).to_have_attribute("aria-expanded", "false")
        else:
            button = p.locator("header ." + control)
        expect(button).to_be_enabled()
        settled(p)
        button.evaluate("e => { window.activations=0; e.addEventListener('click',()=>activations++) }")
        initial = boxes(p)
        assert drag(p, button, 52)[0][0] > initial[0][0] + 35
        settled(p)
        assert near(initial, boxes(p))
        assert p.evaluate("activations") == 0
        assert "compact" not in p.evaluate("requests")
        if control == "fold":
            expect(button).to_have_attribute("aria-expanded", "false")

        # Chrome still synthesizes a tap with 7 CSS px of finger movement.
        rect = button.bounding_box()
        x, y = rect["x"] + rect["width"]/2, rect["y"] + rect["height"]/2
        cdp = p.context.new_cdp_session(p)
        touch(cdp, "Start", x, y)
        touch(cdp, "Move", x, y + 7)
        touch(cdp, "End", x, y + 7)
        p.wait_for_function("() => activations === 1")
        if control == "fold":
            expect(button).to_have_attribute("aria-expanded", "true")
        elif control == "compact":
            assert p.evaluate("requests").count("compact") == 1
        else:
            expect(button).to_have_count(0)
    finally:
        p.close()


def mouse_drag(browser, control, path="down"):
    p = browser.new_page(viewport=SIZE)
    try:
        control_setup(p)
        button = p.locator("header ." + control)
        expect(button).to_be_enabled()
        rect = button.bounding_box()
        x, y = rect["x"] + rect["width"]/2, rect["y"] + rect["height"]/2
        initial = boxes(p)
        p.mouse.move(x, y)
        p.mouse.down()
        if path == "stationary":
            # Advance only the sheet, keeping the mouse over the same control.
            button.evaluate("""e=>e.closest('.claw-window').style.translate='0 10px'""")
            assert button.evaluate("(e,[x,y])=>e.contains(document.elementFromPoint(x,y))", [x,y])
            p.mouse.up()
            assert p.evaluate("requests").count("compact") == 1
            return
        p.mouse.move(x, y + 60, steps=15)
        p.evaluate("()=>new Promise(requestAnimationFrame)")
        assert boxes(p)[0][0] > initial[0][0] + 40
        assert button.evaluate("(e,[x,y])=>e.contains(document.elementFromPoint(x,y))", [x,y+60])
        if path == "return":
            p.mouse.move(x, y, steps=15)
            p.evaluate("()=>new Promise(requestAnimationFrame)")
            assert near(initial, boxes(p))
        p.mouse.up()
        assert "compact" not in p.evaluate("requests")
        settled(p)
        assert near(initial, boxes(p))
        if control == "compact":
            button.click()
            expect(button).to_be_enabled()
            button.press("Enter")
            assert p.evaluate("requests").count("compact") == 2
        else:
            button.click()
            expect(button).to_have_count(0)
    finally:
        p.close()


def pull_surface(browser):
    p = page(browser)
    try:
        p.goto("http://localhost/start")
        p.add_script_tag(path=str(UI / "dist/claw.js"))
        p.evaluate(SETUP)
        p.evaluate("""() => window.__openclawStatus.session.fill('background', {rows:
          Array.from({length:40},(_,i)=>({id:'cmd'+i,title:'Build '+i,status:'running'}))})""")
        sheet = p.locator(".claw-window")
        body = sheet.locator(".claw-body")
        grip = sheet.locator(".claw-grab")
        cdp = p.context.new_cdp_session(p)

        def snap(fraction):
            p.wait_for_function("""f => {
              const el=document.querySelector('.claw-window')
              return el && Math.abs(el.getBoundingClientRect().top-innerHeight*(1-f))<1 &&
                !el.getAnimations().some(a=>a.pending || a.playState==='running')
            }""", arg=fraction)

        def pull(target, delta, x=100, offset=20, steps=18):
            y = target.bounding_box()["y"] + offset
            assert target.evaluate("(el,[x,y])=>el.contains(document.elementFromPoint(x,y))", [x,y])
            touch(cdp, "Start", x, y)
            for i in range(1, steps + 1):
                touch(cdp, "Move", x, y + delta*i/steps)
            p.evaluate("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
            held = sheet.bounding_box()["y"]
            touch(cdp, "End", x, y)
            return held

        def corners(button):
            assert button.evaluate("""e=>{
              const {left,right,top,bottom}=e.getBoundingClientRect()
              return [left+5,right-5].every(x=>[top+5,bottom-5].every(y=>
                e.contains(document.elementFromPoint(x,y))))
            }"""), button

        snap(.68)
        fold = p.locator("[data-openclaw-fold=background]")
        for toggle in (fold, p.locator("[data-openclaw-fold=subagents]")):
            toggle.tap()
        body.evaluate("e=>e.scrollTop=0")
        expect(fold).to_have_attribute("aria-expanded", "false")
        p.wait_for_function("()=>!document.querySelector('.claw-window').getAnimations({subtree:true}).some(a=>a.playState==='running'&&a.effect.getTiming().iterations!==Infinity)")
        assert pull(fold, 55) > SIZE["height"] * .32 + 35
        snap(.68)
        expect(fold).to_have_attribute("aria-expanded", "false")
        corners(sheet.locator("header .compact"))
        corners(sheet.locator("header .close"))
        p.locator("[data-openclaw-fold=subagents]").tap()
        p.locator("[data-openclaw-row=done]").tap()
        p.evaluate("load()")
        back = p.locator(DRAWER + " header button")
        expect(back).to_be_visible()
        back.scroll_into_view_if_needed()
        corners(back)
        back.tap()
        expect(p.locator(DRAWER)).to_have_count(0)
        fold.tap()
        expect(fold).to_have_attribute("aria-expanded", "true")
        snap(.68)
        drag(p, grip, -210)
        snap(.96)
        top = sheet.bounding_box()["y"]
        assert pull(sheet.locator("header"), 190) > top + 100
        snap(.68)
        # Outside the painted 42x5 bar, within the enlarged target.
        assert grip.evaluate("e=>document.elementFromPoint(150,e.getBoundingClientRect().y+16)===e")
        pull(grip, -210, 150, 16)
        snap(.96)
        close = sheet.locator("header .close")
        assert pull(close, 140, close.bounding_box()["x"] + 12) > top + 90
        snap(.68)
        drag(p, grip, -210)
        snap(.96)
        # Focusing the previous row on return from details can scroll the list.
        assert body.evaluate("e=>{e.scrollTop=0;return e.scrollTop}") == 0
        assert pull(body, 190, 10) > top + 100
        snap(.68)
        pull(sheet.locator("header"), 360, steps=8)
        expect(sheet).to_have_count(0)
    finally:
        p.close()


def command_wheel(browser, shape, *, touch_capable=False):
    p = browser.new_page(viewport={"width": 1280, "height": 780}, has_touch=touch_capable)
    try:
        p.route("**/*", lambda r: r.fulfill(content_type="text/html", body=FRAME))
        p.goto("http://localhost/start")
        p.add_script_tag(path=str(UI / "dist/claw.js"))
        p.evaluate(SETUP)
        command = {"short": "pwd", "wide": "x" * 400, "tall": "pwd\n" * 200}[shape]
        p.evaluate("""command => window.__openclawStatus.session.fill('background', {rows:
          Array.from({length:24},(_,i)=>({id:'cmd'+i,title:'Build '+i,status:'running',command}))})""",
                   command)
        row = p.locator("[data-openclaw-bg-row=cmd6] button.claw-row")
        if not row.count():
            p.locator("[data-openclaw-fold=background]").click()
        sheet = p.locator(".claw-window").element_handle()
        row.click()
        pre = p.locator("[data-openclaw-command]")
        pre.wait_for()
        # A cancelled transition rejects Animation.finished. Observe the original
        # sheet instead, including replacements for animations cancelled mid-frame.
        p.wait_for_function("""sheet => {
          const row = sheet.querySelector('[data-openclaw-bg-row=cmd6]');
          return sheet.isConnected && sheet.dataset.state === 'open' &&
            document.querySelectorAll('.claw-window').length === 1 &&
            row?.querySelector('button.claw-row')?.ariaExpanded === 'true' &&
            row.querySelector('[data-openclaw-command]')?.getBoundingClientRect().height > 0 &&
            !sheet.getAnimations({subtree:true}).some(a => a.pending || a.playState === 'running');
        }""", arg=sheet)
        assert pre.evaluate("e=>e.scrollWidth>e.clientWidth") == (shape == "wide")
        assert pre.evaluate("e=>e.scrollHeight>e.clientHeight") == (shape == "tall")

        def wheel(position, delta, inner):
            before = pre.evaluate("""(e,pos)=>{
              e.scrollIntoView({block:'center'});
              e.scrollTop=pos;
              return [e.scrollTop,e.closest('.claw-body').scrollTop]
            }""", position)
            pre.hover()
            p.mouse.wheel(0, delta)
            p.wait_for_function("""([before,delta,inner])=>{
              const e=document.querySelector('[data-openclaw-command]');
              return ((inner ? e.scrollTop : e.closest('.claw-body').scrollTop) -
                before[inner ? 0 : 1])*delta>0
            }""", arg=[before, delta, inner], timeout=1500)
            after = pre.evaluate("e=>[e.scrollTop,e.closest('.claw-body').scrollTop]")
            assert after[int(inner)] == before[int(inner)], (shape, before, after)
            assert pre.is_visible() and p.locator(".claw-window").count() == 1
            print("wheel", shape, before, after)

        if shape == "tall":
            wheel(0, 60, True)
            wheel(120, -60, True)
        wheel(0, -60, False)
        wheel(pre.evaluate("e=>e.scrollHeight"), 60, False)
    finally:
        p.close()


def command_block(browser, width, dark, bundle=UI / "dist/claw.js"):
    p = page(browser, dark)
    try:
        p.set_viewport_size({"width": width, "height": 780})
        p.goto("http://localhost/start")
        p.add_script_tag(path=str(bundle))
        p.evaluate(SETUP)
        p.evaluate("""command => window.__openclawStatus.session.fill('background', {rows:
          Array.from({length:12},(_,i)=>({id:'cmd'+i,title:'Build '+i,status:'running',command}))})""",
                   "\n".join("  /" + "x"*400 for _ in range(200)))
        row = p.locator("[data-openclaw-bg-row=cmd0] button.claw-row")
        if not row.count():
            p.locator("[data-openclaw-fold=background]").tap()
        assert not row.get_attribute("title")
        row.tap()
        pre = p.locator("[data-openclaw-command]")
        pre.wait_for()
        p.wait_for_timeout(300)
        pre.evaluate("e=>e.scrollIntoView({block:'center'})")
        p.wait_for_timeout(100)
        assert pre.evaluate("""e=>e.scrollWidth>e.clientWidth && e.scrollHeight>e.clientHeight &&
          e.clientHeight<=innerHeight/2 && e.closest('.claw-body').scrollWidth<=e.closest('.claw-body').clientWidth""")
        initial = boxes(p)
        cdp = p.context.new_cdp_session(p)

        def swipe(dx, dy):
            x, y = pre.evaluate("""e=>{let b=e.getBoundingClientRect(),x=b.left+b.width/2,y=b.top+b.height/2;
              if(!e.contains(document.elementFromPoint(x,y))) throw Error('missed code');
              return [x,y]}""")
            touch(cdp, "Start", x, y)
            for i in range(1, 9):
                touch(cdp, "Move", x + dx*i/8, y + dy*i/8)
            p.wait_for_timeout(150)
            assert boxes(p) == initial
            touch(cdp, "End", x+dx, y+dy)
            p.wait_for_timeout(250)
            assert boxes(p) == initial and pre.is_visible()

        swipe(-100, 0)
        assert pre.evaluate("e=>e.scrollLeft>0")
        swipe(0, -80)
        assert pre.evaluate("e=>e.scrollTop>0")
        top = pre.evaluate("e=>{e.scrollTop=e.scrollHeight;return e.closest('.claw-body').scrollTop}")
        swipe(0, -80)
        moved = pre.evaluate("e=>e.closest('.claw-body').scrollTop") - top
        assert 0 < moved <= 81, moved  # one handoff, not native plus manual scrolling
        assert pre.get_attribute("data-touch") is None
        cdp.detach()
        row.tap()
        pre.wait_for(state="hidden")
        row.tap()
        pre.wait_for()
        if width < 640:
            p.set_viewport_size({"width": 844, "height": 390})
            p.wait_for_timeout(300)
            expect(p.locator(".claw-window")).to_have_count(1)
            p.set_viewport_size({"width": width, "height": 780})
            p.wait_for_timeout(300)
            expect(p.locator(".claw-window")).to_have_count(1)
    finally:
        p.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for nested in (False, True):
            for steps in (8, 36):
                scroll_back(browser, nested, steps)
        for control in ("fold", "compact", "close"):
            touch_control(browser, control)
        for control in ("compact", "close"):
            mouse_drag(browser, control)
        mouse_drag(browser, "compact", "return")
        mouse_drag(browser, "compact", "stationary")
        pull_surface(browser)
        for shape in ("short", "wide", "tall"):
            command_wheel(browser, shape)
        command_wheel(browser, "short", touch_capable=True)
        for width in (360, 390, 1280):
            for dark in (False, True):
                command_block(browser, width, dark)
        for composer in (False, True):
            for detail in (False, True):
                rotate(browser, composer, detail)
        for mid_exit in (False, True):
            background_open(browser, mid_exit)
        bundle = UI / "dist/claw.js"
        for first in (bundle, *sys.argv[1:]):
            for detail in (False, True):
                inline_replacement(browser, first, bundle, detail)
            inline_replacement(browser, first, bundle, False, composer=True)
        inline_replacement(browser, bundle, bundle, False, triple=True)
        if len(sys.argv) > 1:
            replacement(browser, sys.argv[1])
        for cause in ("detail", "throw", "timeout"):
            interrupted_close(browser, cause)
        cancelled_exit(browser)
        for reduced in (False, True):
            for back in (False, True):
                reopen(browser, reduced, back)
        for position, rtl in [(0.68, False), (0.96, True)]:
            stack(browser, position, rtl)
        browser.close()
