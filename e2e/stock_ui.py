# /// script
# requires-python = ">=3.10"
# dependencies = ["click>=8.1", "rich>=13", "cryptography>=41"]
# ///
"""Install the preview Action only in W7's disposable stock stack.

The emitted Python still owns all reads, user checks, notifications and Action
modes. Replace only the renderer constants in memory, never the release file.
"""
import ast
import inspect
import os
import sys
from pathlib import Path
from http import HTTPStatus

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://localhost:8080"
sys.path.insert(0, str(ROOT))


async def preview_children(conn, parent, helpers):
    """One generation only; use the same row format and index as Status."""
    belongs = helpers["_is_child_of"]
    known = helpers["_subagent_children"](parent)
    rows = {key: row for key, row in known.items() if row and belongs(row, parent)}
    result = {}
    try:
        response = await conn.send_request(
            "sessions.list", dict(spawnedBy=parent, limit=50, includeLastMessage=True), timeout=5)
        for row in response["sessions"]:
            if belongs(row, parent):
                rows[row["key"]] = row
    except Exception:
        result["error"] = "Could not load child sessions."
    tasks = helpers["_subagent_tasks"](parent)
    ordered = sorted(rows.values(), key=helpers["_subagent_started"], reverse=True)
    result["rows"] = [helpers["_subagent_row"](row, tasks.get(row["key"])) for row in ordered]
    return result


def preview(source, bundle):
    session = "window.__openclawStatus?.session"
    replacements = {
        "_MODAL_OPEN_JS_TEMPLATE": "(()=>{" + bundle + "\nClawPreview.open(__OPENCLAW_IDENTITY__);})();",
        "_RESET_SECTIONS_JS": session + "?.reset(__OPENCLAW_DIALOG_ID__);",
        "_MODAL_COMPACTING_JS": "if(window.__openclawStatus)window.__openclawStatus.session.busy=true;",
        "_SECTIONS_ERROR_JS_TEMPLATE": session + "?.fail(__OPENCLAW_ERROR_MESSAGE__);",
        "_SECTION_ERROR_JS_TEMPLATE": session + "?.fill(__OPENCLAW_SECTION__,{error:__OPENCLAW_ERROR_MESSAGE__});",
        "_SCHEDULED_STALE_JS": "if(window.__openclawStatus)window.__openclawStatus.session.stale=__OPENCLAW_TEXT__;",
        "_DRAWER_FILL_JS_TEMPLATE": session + "?.receive(__OPENCLAW_STATUS_DATA__,requestId);",
        "_DRAWER_ERROR_JS_TEMPLATE": session + "?.drawerError(__OPENCLAW_TASK_KEY__,__OPENCLAW_ERROR_MESSAGE__,requestId);",
        "_DRAWER_OPEN_JS_TEMPLATE": session + "?.show(__OPENCLAW_TASK__);",
    }
    for section in ("context", "limits", "subagents", "background", "scheduled", "thinking", "agents"):
        replacements[f"_{section.upper()}_FILL_JS_TEMPLATE"] = (
            session + f"?.fill('{section}',__OPENCLAW_STATUS_DATA__);"
        )
    lines = source.splitlines(keepends=True)
    for node in reversed(ast.parse(source).body):
        if not isinstance(node, ast.Assign) or not isinstance(node.targets[0], ast.Name):
            continue
        key = node.targets[0].id
        if key in replacements:
            lines[node.lineno-1:node.end_lineno] = [f"{key} = {replacements.pop(key)!r}\n"]
    if replacements:
        raise ValueError(f"Missing renderer contracts: {list(replacements)}")
    code = "".join(lines)
    # Only the sandbox echoes the preview's request token. Keep stock
    # authorization and every detail success/error path in the same handler.
    call = "return await self._run_subagent_detail(body, __user__, __event_emitter__)"
    if code.count(call) != 1:
        raise ValueError("Unexpected detail dispatch")
    code = code.replace(call, """token = body.get("detailRequest")
            if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f-]{36}", token):
                token = None

            async def tagged(event):
                if event.get("type") == "execute":
                    data = event["data"]
                    data["code"] = "(()=>{const requestId=" + json.dumps(token) + ";" + data["code"] + "})();"
                return await __event_emitter__(event)

            return await self._run_subagent_detail(body, __user__, tagged)""")
    marker = '"childSessionKey": child_key,\n            "task":'
    if code.count(marker) != 1:
        raise ValueError("Unexpected detail payload")
    code = code.replace(marker, '"children": await preview_children(conn, child_key, globals()),\n            ' + marker)
    code += "\n" + inspect.getsource(preview_children)
    compile(code, "<isolated action>", "exec")
    return code


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-bundle"]:
        preview((ROOT / "openclaw_status_action.py").read_text(), (ROOT / "ui/dist/claw.js").read_text())
        sys.exit(0)
    root = Path(os.environ["E2E_ROOT"])
    if not (
        os.environ.get("E2E_STACK") == "1"
        and os.environ.get("OWUI_URL") == BASE
        and Path.home() == root / "home"
        and (root / "logs/owui.id").is_file()
        and os.readlink("/proc/self/ns/net") != os.readlink("/proc/1/ns/net")
        and os.environ.get("OWUI_IMAGE") == "ghcr.io/open-webui/open-webui:v0.14.3"
    ):
        sys.exit("Requires isolated stock harness")
    from install import OwuiClient
    from install_action import SPEC
    code = preview(SPEC.artifact.read_text(), (ROOT / "ui/dist/claw.js").read_text())
    client = OwuiClient(BASE, os.environ["OWUI_EMAIL"], os.environ["OWUI_PASSWORD"])
    client.login()
    status, result = client.request("POST", f"/api/v1/functions/id/{SPEC.id}/update", {
        "id": SPEC.id, "name": SPEC.name, "content": code, "meta": {"description": SPEC.description},
    })
    if status != HTTPStatus.OK or not isinstance(result, dict) or result.get("content") != code:
        sys.exit(f"Sandbox Action update failed ({status})")
    print("Sandbox Action verified")
