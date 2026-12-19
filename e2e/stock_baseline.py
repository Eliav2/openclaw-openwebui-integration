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
ROOT = "#openclaw-status-modal-root"
DRAWER = "#openclaw-drawer-root"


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
    handle = modal.locator("[data-vaul-handle]")
    settle(modal)
    # Vaul shouldDrag rejects touches for 500 ms after opening or expanding.
    modal.page.wait_for_timeout(500)
    rect = handle.bounding_box()
    assert rect
    x, y = rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2
    assert handle.evaluate("(el,[x,y])=>el.contains(document.elementFromPoint(x,y))", [x, y])
    for n in range(13):
        cdp.send("Input.dispatchTouchEvent", {
            "type": "touchStart" if n == 0 else "touchMove",
            "touchPoints": [{"x": x, "y": y + n * distance / 12}],
        })
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


def observe(browser, output, width, theme, rtl):
    phone = width == 390
    ctx = browser.new_context(
        viewport={"width": width, "height": 844 if phone else 900},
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
        row["initial_focus"] = modal.evaluate("el => el.contains(document.activeElement)")
        row["direction"] = modal.evaluate("el => getComputedStyle(el).direction") == ("rtl" if rtl else "ltr")
        row["no_demo"] = not page.get_by_role("button", name=re.compile("demo", re.I)).count()
        settle(modal)
        assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")
        assert_trapped(page, modal)
        page.screenshot(path=output / f"{label}-status.png")
        child = page.locator(
            "#openclaw-status-section-subagents button", has_text="E2E_CHILDTASK"
        ).first
        if phone:
            child.tap()
        else:
            child.click()
        drawer = page.locator(DRAWER)
        drawer.wait_for()
        row["portal"] = drawer.evaluate("d=>d.parentElement===document.body")
        settle(drawer)
        assert drawer.evaluate("""el => {
            const z = n => Number(getComputedStyle(n).zIndex);
            const parent = document.querySelector('#openclaw-status-modal-root');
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
        row["drawer_closed"] = not drawer.is_visible()
        row["status_preserved"] = modal.is_visible()
        row["child_focus_restored"] = child.count() > 0 and child.evaluate(
            "e=>e===document.activeElement"
        )
        if modal.is_visible():
            page.keyboard.press("Escape")
            modal.wait_for(state="hidden")
        row["composer_focus_restored"] = button.evaluate(
            "e=>e===document.activeElement"
        )
        button.focus()
        page.keyboard.press("Enter")
        modal.wait_for()
        page.keyboard.press("Escape")
        modal.wait_for(state="hidden")
        row["single_focus_restored"] = button.evaluate("e=>e===document.activeElement")
        if phone:
            button.tap()
            modal.locator("[data-vaul-handle]").wait_for()
            assert_snap(modal, 0.68)
            # Exercise hybrid input: stationary cursor over the moving rows.
            page.mouse.move(195, 460)
            swipe_handle(cdp, modal, -192)
            assert_snap(modal, 0.96)
            assert_trapped(page, modal)
            swipe_handle(cdp, modal, 192)
            assert_snap(modal, 0.68)
            row["snap_cycle"] = True
            swipe_handle(cdp, modal, 264)
            modal.wait_for(state="hidden", timeout=4000)
            expect(button).to_be_focused()
            row["drag_closed"] = True
        assert not errors, errors
        print(json.dumps(row))
        (output / f"{label}.json").write_text(json.dumps(row, indent=2))
    except Exception:
        print(label, "Status state:", page.evaluate("""() => ({
            mounted: !!document.getElementById('openclaw-status-modal-root'),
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
        and capture.BASE == BASE
        and Path.home() == root / "home"
        and (root / "logs/owui.id").is_file()
        and os.readlink("/proc/self/ns/net") != os.readlink("/proc/1/ns/net")
        and os.environ.get("OWUI_IMAGE") == "ghcr.io/open-webui/open-webui:v0.14.3"
    ):
        sys.exit("Requires the isolated e2e-local stack and stock 0.14.3")
    output = root / "evidence"
    output.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (390, 1366):
            for theme in ("light", "dark"):
                for rtl in (False, True):
                    observe(browser, output, width, theme, rtl)
        browser.close()

    required = ("initial_focus", "direction", "no_demo", "drawer_closed", "status_preserved",
                "child_focus_restored", "composer_focus_restored", "single_focus_restored")
    failures = {}
    for case in sorted(output.glob("*.json")):
        data = json.loads(case.read_text())
        failures[case.stem] = [key for key in required if not data[key]]
    print("Matrix failures:", failures)
    assert len(failures) == 8 and not any(failures.values()), failures
