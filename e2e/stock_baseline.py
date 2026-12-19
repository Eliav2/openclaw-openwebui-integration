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


def observe(browser, output, width, theme, rtl):
    phone = width == 390
    ctx = browser.new_context(
        viewport={"width": width, "height": 844 if phone else 900},
        has_touch=phone,
        color_scheme=theme,
    )
    page = ctx.new_page()
    page.set_default_timeout(20000)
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
        page.screenshot(path=output / f"{label}-status.png")
        child = page.locator(
            "#openclaw-status-section-subagents button", has_text="E2E_CHILDTASK"
        ).first
        child.click()
        drawer = page.locator(DRAWER)
        drawer.wait_for()
        row["portal"] = drawer.evaluate("d=>d.parentElement===document.body")
        drawer.locator('[data-openclaw-more="task"]').click()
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
        print(json.dumps(row))
        (output / f"{label}.json").write_text(json.dumps(row, indent=2))
    except Exception:
        print(label, page.url.split("?")[0], page.locator("body").inner_text()[-400:])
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
        for width in (1366, 390):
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
