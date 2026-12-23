"""Cold native Action mount and updates, using only synthetic session data."""
import ast
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def check(browser):
    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page.set_default_timeout(4000)
    page.route("http://localhost/chat", lambda route: route.fulfill(content_type="text/html", body="<body></body>"))
    page.goto("http://localhost/chat")
    page.evaluate("""() => {
      localStorage.locale = 'he-IL';
      window.fetch = async (_, init) => {
        window.request = JSON.parse(init.body);
        return Response.json({});
      };
    }""")
    source = Path(__file__).resolve().parents[1] / "openclaw_status_action.py"
    tree = ast.parse(source.read_text())
    names = {"_STATUS_BUNDLE", "_json_for_js", "_render_modal_open_js"}
    tree.body = [n for n in tree.body if getattr(n, "name", None) in names or
                 (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in names)]
    scope = {"json": json}
    exec(compile(tree, str(source), "exec"), scope)
    page.evaluate(scope["_render_modal_open_js"]({
        "dialogId": "native", "initialTask": {"id": "child", "childSessionKey": "agent:child"},
        "subagentPollMs": 60000, "backgroundPollMs": 60000,
    }))
    page.wait_for_function("window.request?.taskId === 'agent:child'")
    assert page.get_by_text("חזרה", exact=True).evaluate("el=>getComputedStyle(el).direction") == "rtl"
    page.evaluate("""() => {
      const s = window.__openclawStatus.session;
      s.receive({childSessionKey:'agent:child',task:{title:'Child'},
        items:[{kind:'user',text:'**question** <img src=x>'}]}, window.request.detailRequest);
      s.fill('background',{rows:[{id:'a',title:'Kept'}],fetchedAt:200,source:'new'});
      s.fill('background',{rows:[],fetchedAt:100,source:'old'});
      s.fill('background',{refill:true,errors:['offline'],fetchedAt:300});
      s.fill('context',{fetchedAt:150,source:'old'});
    }""")
    assert page.locator("blockquote strong").inner_text() == "question"
    assert not page.locator("blockquote img").count()
    assert page.evaluate("""() => {
      const s = window.__openclawStatus.session;
      return s.fetched === 200 && s.source === 'new' && s.sections.background.rows[0].title === 'Kept';
    }""")
    page.get_by_text("חזרה", exact=True).click()
    page.get_by_text("הקשר", exact=True).wait_for()
    page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        check(pw.chromium.launch())
