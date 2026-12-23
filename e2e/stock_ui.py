# /// script
# requires-python = ">=3.10"
# dependencies = ["click>=8.1", "rich>=13", "cryptography>=41"]
# ///
"""Verify release bytes or install both unmodified artifacts in isolated stock."""
import os
import sys
from pathlib import Path
from http import HTTPStatus

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://localhost:8080"
sys.path.insert(0, str(ROOT))


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-bundle"]:
        if (ROOT / "ui/dist/claw.js").read_bytes() != (ROOT / "ui/claw.js").read_bytes():
            sys.exit("Rebuild ui/claw.js and run python3 build.py --all")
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
    code = SPEC.artifact.read_text()
    client = OwuiClient(BASE, os.environ["OWUI_EMAIL"], os.environ["OWUI_PASSWORD"])
    client.login()
    status, result = client.request("POST", f"/api/v1/functions/id/{SPEC.id}/update", {
        "id": SPEC.id, "name": SPEC.name, "content": code, "meta": {"description": SPEC.description},
    })
    if status != HTTPStatus.OK or not isinstance(result, dict) or result.get("content") != code:
        sys.exit(f"Sandbox Action update failed ({status})")
    from install import FUNCTION_ID
    path = f"/api/v1/functions/id/{FUNCTION_ID}"
    _, pipe = client.request("GET", path)
    pipe_code = (ROOT / "openclaw_pipe.py").read_text()
    status, result = client.request("POST", path + "/update", {
        **{k: pipe[k] for k in ("id", "name", "meta")}, "content": pipe_code})
    if status != HTTPStatus.OK or result.get("content") != pipe_code:
        sys.exit("Sandbox composer update failed")
    print("Sandbox Action and composer verified")
