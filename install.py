#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "cryptography>=41",
#     "click>=8.1",
#     "rich>=13",
# ]
# ///
"""
Install, repair, and health-check the OpenClaw Gateway Pipe in Open WebUI.

The installer is intentionally restart-safe:
- update in place; never delete/recreate an existing function
- preserve existing valves, especially DEVICE_IDENTITY
- enable the function only when it is inactive; no blind toggles
- run an end-to-end smoke test before claiming success
- optionally approve the matching OpenClaw pairing request automatically

Zero-setup usage (uv resolves cryptography/click/rich automatically):

    uv run https://raw.githubusercontent.com/Eliav2/openclaw-openwebui-integration/main/install.py install --wizard

From a local clone:

    uv run install.py install
    # or, with deps installed manually: python3 install.py install
"""

from __future__ import annotations

import ast
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import click
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt


FUNCTION_ID = "openclaw_gateway"
DEFAULT_MODEL_ID = f"{FUNCTION_ID}.default"
# The Gateway session each smoke test runs in. Open WebUI drops a `metadata` field from the
# request and answers 404 to a top-level `chat_id` that names no chat, but passes a top-level
# `session_id` on to the Pipe, which uses it as its session when there is no chat id. Without
# one the Pipe starts a new session on every deploy. The basic test alone reuses a
# session within the day and keeps it from growing for good: every turn of a session resends
# its whole history, so a session that never ended would cost more with each deploy.
SMOKE_SESSION_PREFIX = "install-smoke"
ROUTE_SMOKE_SESSION_PREFIX = "install-route-smoke"


def smoke_session_id(prefix: str, now: datetime | None = None) -> str:
    return f"{prefix}-{(now or datetime.now(timezone.utc)).strftime('%Y-%m-%d')}"
ROOT = Path(__file__).resolve().parent
PIPE_FILE = ROOT / "openclaw_pipe.py"
DEFAULT_IDENTITY_FILE = ROOT / ".pipe_device_identity.json"
# PIPE_DEVICE_IDENTITY_FILE: where the installer keeps its copy of the device identity instead of next to install.py. The E2E stacks set it so that two stacks
# started from one checkout do not share (and race on) one file.
IDENTITY_FILE_ENV = "PIPE_DEVICE_IDENTITY_FILE"
BACKUP_DIR = ROOT / "backups"
SKILLS_DIR = ROOT / "skills"

console = Console()


def info(msg: str) -> None:
    console.print(f"  [green]✓[/green] {msg}")


def warn(msg: str) -> None:
    console.print(f"  [yellow]![/yellow] {msg}")


def fail(msg: str) -> None:
    console.print(f"  [red]✗[/red] {msg}")


def section(msg: str) -> None:
    console.rule(f"[bold]{msg}[/bold]")


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

@dataclass
class Config:
    owui_url: str
    owui_email: str
    owui_password: str
    gateway_url: str
    gateway_token: str
    agent_id: str
    state_dir: str
    owui_api_base_url: str
    file_server_base_url: str
    auto_approve: bool = True


def require_config(cfg: Config, *, need_gateway: bool) -> None:
    missing = []
    if not cfg.owui_email:
        missing.append("OWUI_EMAIL")
    if not cfg.owui_password:
        missing.append("OWUI_PASSWORD")
    if need_gateway and not cfg.gateway_token:
        missing.append("GATEWAY_TOKEN")
    if missing:
        raise SystemExit(
            "Missing required env/args: " + ", ".join(missing) + "\n"
            "Set OWUI_URL, OWUI_EMAIL, OWUI_PASSWORD, GATEWAY_URL, "
            "GATEWAY_TOKEN, AGENT_ID, or re-run with --wizard."
        )


def run_wizard(cfg: Config, *, need_gateway: bool) -> Config:
    console.print(
        Panel(
            "OpenClaw ↔ Open WebUI bridge -- setup wizard\n"
            "Press Enter to accept a default shown in brackets.",
            style="bold cyan",
        )
    )
    cfg.owui_url = Prompt.ask("Open WebUI base URL", default=cfg.owui_url)
    if not cfg.owui_email:
        cfg.owui_email = Prompt.ask("Open WebUI admin email")
    if not cfg.owui_password:
        cfg.owui_password = Prompt.ask("Open WebUI admin password", password=True)
    if need_gateway:
        console.print(
            "  [dim]Open WebUI connects to this address, so it must work from "
            "where Open WebUI runs. In Docker, localhost is the container: use "
            "host.docker.internal:18789 or the host's LAN address, and set "
            "gateway.bind on the Gateway so it listens there (see the docs' "
            "Two hosts page: lan listens on every interface).[/dim]"
        )
        cfg.gateway_url = Prompt.ask(
            "OpenClaw gateway address (host:port)", default=cfg.gateway_url
        )
        if not cfg.gateway_token:
            console.print(
                "  [dim]Find this under gateway.auth.token in your OpenClaw "
                "config, or ask your OpenClaw admin.[/dim]"
            )
            cfg.gateway_token = Prompt.ask("OpenClaw gateway token", password=True)
    cfg.agent_id = Prompt.ask("OpenClaw agent id", default=cfg.agent_id)
    return cfg



# --------------------------------------------------------------------------
# Agent-side skills
# --------------------------------------------------------------------------

def install_bundled_skills(force: bool = False) -> bool:
    """Install (or refresh) the bundled agent-side skills via the openclaw CLI.

    These teach the AGENT the two conventions the pipe listens for: the
    "OpenClaw needs input:" marker and the MEDIA: directive. Without them the
    pipe's ask-user and media features are advertised but unreachable, because
    nothing tells the model they exist.

    Skills must land where the AGENT runs, which is the Gateway host. This
    installer runs wherever the Open WebUI admin credentials are, and those are
    not always the same machine. Rather than ask, detect: the openclaw CLI is
    only present on the Gateway host, and that is already how this script
    decides whether it can auto-approve a device (see approve_pending_device).
    """
    if not SKILLS_DIR.is_dir():
        warn(f"no skills directory at {SKILLS_DIR}; run this from a clone")
        return False
    skills = sorted(d for d in SKILLS_DIR.iterdir() if (d / "SKILL.md").is_file())
    if not skills:
        warn(f"no skills found under {SKILLS_DIR}")
        return False
    if not shutil.which("openclaw"):
        warn("openclaw CLI not found here, so the agent-side skills were NOT "
             "installed.")
        console.print(
            "  [dim]That usually means the Gateway runs on another machine. "
            "Clone this repo there and run:[/dim]"
        )
        for d in skills:
            console.print(f"  [dim]  openclaw skills install ./skills/{d.name}[/dim]")
        return False

    ok = True
    for d in skills:
        # No --force by default. `install --force` is documented as overwriting
        # an existing workspace skill folder for the same slug, and OpenClaw
        # keeps NO history for skill installs, so a surprise overwrite of a
        # user-authored skill is unrecoverable. Learned the hard way: this very
        # function destroyed a hand-written skill during development.
        cmd = ["openclaw", "skills", "install", str(d)]
        if force:
            cmd.append("--force")
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0:
            info(f"skill installed: {d.name}")
        else:
            ok = False
            fail(f"skill install failed: {d.name}"
                 + ("" if force else "  (already present? re-run with --force to overwrite)"))
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            for line in detail[-3:]:
                console.print(f"    [dim]{line}[/dim]")
    return ok

# --------------------------------------------------------------------------
# OWUI API client
# --------------------------------------------------------------------------

class OwuiClient:
    def __init__(self, base_url: str, email: str, password: str):
        self.base_url = base_url.rstrip("/")
        self.email = email
        self.password = password
        self.token: str | None = None

    def request(self, method: str, path: str, data: dict | None = None,
                timeout: int = 30, require_json: bool = True) -> tuple[int, object]:
        body = json.dumps(data).encode() if data is not None else None
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", "replace")
                if not require_json:
                    return resp.status, text
                return resp.status, json.loads(text) if text else {}
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                payload = {"detail": text.strip()}
            return exc.code, payload
        except Exception as exc:
            return 0, {"detail": str(exc)}

    def login(self) -> None:
        status, payload = self.request(
            "POST",
            "/api/v1/auths/signin",
            {"email": self.email, "password": self.password},
        )
        if status != HTTPStatus.OK or not isinstance(payload, dict):
            raise SystemExit(f"OWUI login failed: {payload}")
        self.user_id = payload.get("id")
        self.token = payload.get("token") or payload.get("access_token")
        if not self.token:
            raise SystemExit(f"OWUI login did not return a token: {payload}")
        info(f"Logged into OWUI as {payload.get('name') or self.email}")


# --------------------------------------------------------------------------
# Device identity
# --------------------------------------------------------------------------

def generate_device_identity() -> dict:
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.hazmat.primitives import serialization
    import base64
    import hashlib

    pk = ed25519.Ed25519PrivateKey.generate()
    pub = pk.public_key()
    raw = pub.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return {
        "id": hashlib.sha256(raw).hexdigest(),
        "publicKey": base64.urlsafe_b64encode(raw).decode().rstrip("="),
        "privateKey": pk.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode(),
    }


def load_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except Exception as exc:
        warn(f"Could not read {path}: {exc}")
        return None


def save_json_private(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def parse_identity(raw: object) -> dict | None:
    if not raw:
        return None
    if isinstance(raw, dict):
        ident = raw
    else:
        try:
            ident = json.loads(str(raw))
        except json.JSONDecodeError:
            return None
    if ident.get("id") and ident.get("privateKey") and ident.get("publicKey"):
        return ident
    return None


def local_identity_file() -> Path:
    return Path(os.environ.get(IDENTITY_FILE_ENV) or DEFAULT_IDENTITY_FILE)


def save_identity(identity: dict) -> None:
    path = local_identity_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)       # PIPE_DEVICE_IDENTITY_FILE may name a directory that does not exist yet
    save_json_private(path, identity)


def choose_identity(existing_valves: dict) -> dict:
    valve_identity = parse_identity(existing_valves.get("DEVICE_IDENTITY"))
    if valve_identity:
        save_identity(valve_identity)
        info(f"Using DEVICE_IDENTITY from existing valves: {valve_identity['id'][:20]}...")
        return valve_identity

    file_identity = parse_identity(load_json(local_identity_file()))
    if file_identity:
        info(f"Using local device identity: {file_identity['id'][:20]}...")
        return file_identity

    ident = generate_device_identity()
    save_identity(ident)
    warn(f"Generated new device identity: {ident['id'][:20]}...")
    warn("This new identity must be approved once by OpenClaw.")
    return ident


# --------------------------------------------------------------------------
# Function / valve management
# --------------------------------------------------------------------------

def get_function(client: OwuiClient, function_id: str = FUNCTION_ID) -> dict | None:
    status, payload = client.request("GET", f"/api/v1/functions/id/{function_id}")
    if status == HTTPStatus.OK and isinstance(payload, dict) and payload.get("id") == function_id:
        return payload
    return None


def get_functions(client: OwuiClient) -> list[dict]:
    status, payload = client.request("GET", "/api/v1/functions/")
    if status == HTTPStatus.OK and isinstance(payload, list):
        return payload
    return []


def get_function_summary(client: OwuiClient, function_id: str = FUNCTION_ID) -> dict | None:
    for item in get_functions(client):
        if item.get("id") == function_id:
            return item
    return None


def get_valves(client: OwuiClient, function_id: str = FUNCTION_ID) -> dict:
    status, payload = client.request("GET", f"/api/v1/functions/id/{function_id}/valves")
    if status == HTTPStatus.OK and isinstance(payload, dict):
        return payload
    return {}


def post_valves(client: OwuiClient, function_id: str, current: dict, desired: dict) -> list:
    """Post `desired` as `function_id`'s whole valve set when it differs from
    `current`. Returns the names that changed (none: nothing was posted)."""
    changed = sorted(k for k, v in desired.items() if current.get(k) != v)
    if changed:
        status, payload = client.request(
            "POST", f"/api/v1/functions/id/{function_id}/valves/update", desired)
        if status != HTTPStatus.OK or not isinstance(payload, dict):
            raise SystemExit(f"Valve update failed: {payload}")
    return changed


def model_exists(client: OwuiClient) -> bool:
    status, payload = client.request("GET", "/api/v1/models")
    if status != HTTPStatus.OK or not isinstance(payload, dict):
        return False
    ids = {m.get("id") for m in payload.get("data", [])}
    has_default = DEFAULT_MODEL_ID in ids
    has_any_other = any(
        id.startswith(f"{FUNCTION_ID}.") and id != DEFAULT_MODEL_ID
        for id in ids
    )
    return has_default and has_any_other


def backup_function(fn: dict, valves: dict | None = None) -> None:
    BACKUP_DIR.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = BACKUP_DIR / f"{fn.get('id') or FUNCTION_ID}-{stamp}.json"
    path.write_text(json.dumps(fn, indent=2, ensure_ascii=False))
    os.chmod(path, 0o600)
    info(f"Backed up existing function to {path}")
    if valves is not None:
        valves_path = BACKUP_DIR / f"{fn.get('id') or FUNCTION_ID}-{stamp}-valves.json"
        valves_path.write_text(json.dumps(valves, indent=2, ensure_ascii=False))
        os.chmod(valves_path, 0o600)
        info(f"Backed up existing valves to {valves_path}")


ARTIFACT_URL = os.environ.get(
    "OPENCLAW_PIPE_ARTIFACT_URL",
    "https://raw.githubusercontent.com/Eliav2/openclaw-openwebui-integration"
    "/main/openclaw_pipe.py",
)


def _fetch_pipe_file() -> str:
    """Download openclaw_pipe.py for the no-clone install path.

    ``uv run https://.../install.py install`` hands us a lone temp copy of this
    script, so there is no artifact and no src/ tree beside it -- the deploy
    would otherwise die on "Pipe file not found" only AFTER the wizard has
    already collected the OWUI password and gateway token. Fetch the artifact
    from the same repo instead. Override the source with
    OPENCLAW_PIPE_ARTIFACT_URL (a fork, a pinned tag, or a local file server).
    """
    info(f"No local openclaw_pipe.py; fetching it from {ARTIFACT_URL}")
    try:
        with urllib.request.urlopen(ARTIFACT_URL, timeout=30) as resp:
            body = resp.read().decode("utf-8")
    except Exception as exc:
        raise SystemExit(
            f"Could not download the pipe artifact from {ARTIFACT_URL}: {exc}\n"
            "Run the installer from a clone instead:\n"
            "  git clone https://github.com/Eliav2/openclaw-openwebui-integration\n"
            "  cd openclaw-openwebui-integration && uv run install.py install"
        ) from exc
    # Cheapest honest check that we got the artifact and not a 404 page or an
    # HTML error body served with a 200.
    if "class Pipe" not in body:
        raise SystemExit(
            f"{ARTIFACT_URL} did not return the pipe artifact "
            f"(no top-level `class Pipe` in {len(body)} bytes). "
            "If you overrode OPENCLAW_PIPE_ARTIFACT_URL, check it points at the "
            "raw openclaw_pipe.py."
        )
    info(f"Fetched openclaw_pipe.py ({len(body.splitlines())} lines)")
    # Returned as text, not written to disk: the caller only needs the source,
    # and a write/read round trip would re-encode through the locale encoding
    # while the download decoded explicitly as UTF-8. The artifact contains
    # non-ASCII (·, Hebrew, Arabic), so that round trip is a latent corruption.
    return body


def _rebuild_pipe_file(pipe_file: Path) -> None:
    """Always regenerate the deployed artifact from src/ before deploying, so
    a forgotten ``python3 build.py`` step can never cause a stale deploy.

    When only the built artifact is present (e.g. remote ``uv run install.py``
    with no src/ tree at all), there is nothing to build and we deploy
    whatever is already there.
    """
    src_pkg = ROOT / "src" / "openclaw_pipe_pkg"
    build_script = ROOT / "build.py"
    if not (src_pkg.exists() and build_script.exists()):
        return
    import importlib.util

    spec = importlib.util.spec_from_file_location("_pipe_build", build_script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    built = mod.build()
    if not pipe_file.exists() or pipe_file.read_text() != built:
        pipe_file.write_text(built)
        info(f"Rebuilt {pipe_file.name} from src/openclaw_pipe_pkg/")


def update_or_create_function(client: OwuiClient, cfg: Config) -> dict:
    pipe_file = PIPE_FILE
    _rebuild_pipe_file(pipe_file)
    running_without_a_clone = not (ROOT / "src").exists() and not (ROOT / ".git").exists()
    if not pipe_file.exists() and running_without_a_clone:
        # No clone: running as `uv run <raw-url> install`, where __file__ is a
        # lone temp copy. Gate on "there is no repo here" rather than merely
        # "the artifact is missing" -- a partial checkout (sparse, blob-filtered,
        # or someone who deleted the artifact) would otherwise silently deploy
        # HEAD-of-main from the internet instead of failing loudly.
        return deploy_function_code(client, PIPE_SPEC, _fetch_pipe_file())
    if not pipe_file.exists():
        raise SystemExit(
            f"Pipe file not found: {pipe_file}\n"
            "Run `python3 build.py` first."
        )
    return deploy_function_code(client, PIPE_SPEC, pipe_file.read_text())


# --------------------------------------------------------------------------
# One installer core for the two Functions (ELI-146)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class FunctionSpec:
    """One Open WebUI Function this repo installs. The Pipe's installer is the
    rest of this file; install_action.py is a spec plus its own steps, run by
    `function_cli`."""
    id: str
    name: str
    type: str                      # "pipe" or "action"
    label: str                     # "Pipe", "Action" in messages
    description: str
    artifact: Path | None = None   # the Pipe resolves its own (it may need fetching, no clone)
    build_artifact: str = ""       # build.py's artifact object ("ACTION")
    valves: Callable | None = None         # (client): after create/update
    smoke: Callable | None = None          # (client) -> bool, after the content check
    status_checks: Callable | None = None  # (client) -> {field: must-be-true}


PIPE_SPEC = FunctionSpec(FUNCTION_ID, "OpenClaw Gateway", "pipe", "Pipe",
                         "OpenClaw Gateway Pipe - restart-safe persistent WS bridge")


def deploy_function_code(client: OwuiClient, spec: FunctionSpec, code: str) -> dict:
    """Update the Function in place (after a backup of it and its valves), or
    create it. Never deletes and recreates: valves survive. Returns the valves
    it had before."""
    meta = {"description": spec.description, "manifest": {}}
    existing = get_function(client, spec.id)
    preserved_valves = get_valves(client, spec.id) if existing else {}
    if existing:
        backup_function(existing, preserved_valves)
        status, payload = client.request(
            "POST", f"/api/v1/functions/id/{spec.id}/update",
            {"id": spec.id, "name": spec.name, "content": code, "meta": meta},
        )
        if status != HTTPStatus.OK or not isinstance(payload, dict) or payload.get("id") != spec.id:
            raise SystemExit(f"Function update failed: {payload}")
        info(f"Updated {spec.label} function in place")
        return preserved_valves
    status, payload = client.request(
        "POST", "/api/v1/functions/create",
        {"id": spec.id, "name": spec.name, "content": code, "type": spec.type, "meta": meta},
    )
    if status != HTTPStatus.OK or not isinstance(payload, dict) or payload.get("id") != spec.id:
        raise SystemExit(f"Function create failed: {payload}")
    info(f"Created {spec.label} function")
    return preserved_valves


def ensure_active(client: OwuiClient, spec: FunctionSpec) -> None:
    """Activate the Function if it is not, and make it global."""
    summary = get_function_summary(client, spec.id)
    if not summary:
        raise SystemExit("Function summary not found after create/update")

    if not summary.get("is_active"):
        status, payload = client.request("POST", f"/api/v1/functions/id/{spec.id}/toggle")
        if status != HTTPStatus.OK:
            raise SystemExit(f"Failed to activate function: {payload}")
        info(f"Activated {spec.label} function")
    else:
        info(f"{spec.label} function already active")

    summary = get_function_summary(client, spec.id) or {}
    if not summary.get("is_global"):
        status, payload = client.request("POST", f"/api/v1/functions/id/{spec.id}/toggle/global")
        if status != HTTPStatus.OK:
            raise SystemExit(f"Failed to make function global: {payload}")
        info(f"Made {spec.label} function global")
    else:
        info(f"{spec.label} function already global")


def rebuild_artifact(spec: FunctionSpec) -> None:
    """Regenerate the spec's artifact from src/ before deploying, as
    _rebuild_pipe_file does for the Pipe, so a forgotten build step can never
    cause a stale deploy."""
    build_script = ROOT / "build.py"
    if not build_script.exists():
        return
    import importlib.util

    module = importlib.util.spec_from_file_location(f"_{spec.type}_build", build_script)
    mod = importlib.util.module_from_spec(module)
    module.loader.exec_module(mod)
    built = mod.build(artifact=getattr(mod, spec.build_artifact))
    if not spec.artifact.exists() or spec.artifact.read_text() != built:
        spec.artifact.write_text(built)
        info(f"Rebuilt {spec.artifact.name} from src/")


def install_function(client: OwuiClient, spec: FunctionSpec) -> bool:
    """install/repair for a spec'd Function: deploy, activate, its valves,
    then confirm the server holds exactly the uploaded code, then its own
    smoke test."""
    section("Function")
    rebuild_artifact(spec)
    if not spec.artifact.exists():
        raise SystemExit(f"Artifact not found: {spec.artifact}")
    code = spec.artifact.read_text()
    deploy_function_code(client, spec, code)
    ensure_active(client, spec)
    if spec.valves:
        section("Valves")
        spec.valves(client)

    section("Smoke test")
    fn = get_function(client, spec.id)
    if not fn or fn.get("type") != spec.type or fn.get("content") != code:
        fail(f"{spec.label} function on the server is missing, of another type, or not the uploaded code")
        return False
    info(f"{spec.label} function type and content verified")
    return spec.smoke(client) if spec.smoke else True


def function_status(client: OwuiClient, spec: FunctionSpec) -> bool:
    summary = get_function_summary(client, spec.id)
    fn = get_function(client, spec.id) if summary else None
    state = {
        "function_exists": bool(summary),
        "is_active": bool(summary and summary.get("is_active")),
        "is_global": bool(summary and summary.get("is_global")),
        "content_current": bool(fn and spec.artifact.exists() and fn.get("content") == spec.artifact.read_text()),
    }
    if spec.status_checks and summary:
        state.update(spec.status_checks(client))
    console.print_json(json.dumps(state))
    return all(state.values())


def _in_host_netns() -> bool:
    """True unless this process provably runs in another network namespace than
    PID 1. Unreadable counts as the host: refusing a sandbox deploy is the safe
    side."""
    try:
        return os.readlink("/proc/self/ns/net") == os.readlink("/proc/1/ns/net")
    except OSError:
        return True


def sandbox_refusal(*, live: bool) -> str | None:
    """Why a deploy must not run, or None (ELI-221).

    A sandbox (e2e-local's run.sh) sets E2E_ROOT and runs in its own network
    namespace, where localhost is the sandbox's Open WebUI. With E2E_ROOT set
    in the host's namespace, the same command reaches the host's live Open
    WebUI instead, so it needs --live."""
    if live or not os.environ.get("E2E_ROOT") or not _in_host_netns():
        return None
    return ("Refusing to deploy: E2E_ROOT is set (a sandbox shell), but this runs in the "
            "host's network namespace, so the target is the host's live Open WebUI. "
            "Run it through the sandbox wrapper, or pass --live to deploy to the host.")


def live_option(f):
    return click.option("--live", is_flag=True, default=False,
                        help="Deploy to the host's Open WebUI even though E2E_ROOT is set "
                             "(a sandbox shell refuses that otherwise)")(f)


def owui_options(f):
    for option in reversed([
        click.option("--owui-url", envvar="OWUI_URL", default="http://localhost:8080",
                     show_default=True, help="Open WebUI base URL"),
        click.option("--owui-email", envvar="OWUI_EMAIL", default="", help="Open WebUI admin email"),
        click.option("--owui-password", envvar="OWUI_PASSWORD", default="", help="Open WebUI admin password"),
    ]):
        f = option(f)
    return f


def function_cli(spec: FunctionSpec):
    """install / repair / status for a spec'd Function, logged in with the
    same OWUI credentials install.py uses."""
    @click.group(help=f"Install, repair, and health-check the {spec.name} {spec.label}.")
    def cli() -> None:
        pass

    def run(command: str, owui_url: str, owui_email: str, owui_password: str, live: bool = False) -> None:
        refusal = command != "status" and sandbox_refusal(live=live)
        if refusal:
            raise SystemExit(refusal)
        if not owui_email or not owui_password:
            raise SystemExit("Missing required env/args: OWUI_EMAIL, OWUI_PASSWORD "
                             "(the same Open WebUI login install.py uses).")
        client = OwuiClient(owui_url.rstrip("/"), owui_email, owui_password)
        section("Login")
        client.login()
        if command == "status":
            section("Status")
            ok = function_status(client, spec)
        else:
            ok = install_function(client, spec)
        raise SystemExit(0 if ok else 1)

    def add(command: str, help_text: str) -> None:
        @cli.command(name=command, help=help_text)
        @owui_options
        @live_option
        def _command(owui_url: str, owui_email: str, owui_password: str, live: bool) -> None:
            run(command, owui_url, owui_email, owui_password, live)

    add("install", f"Create or update the {spec.label} function, then smoke test.")
    add("repair", "Same as install; use after a broken/partial setup.")
    add("status", "Print current state without changing anything.")
    return cli


def update_valves(client: OwuiClient, cfg: Config, preserved_valves: dict | None = None) -> dict:
    current = get_valves(client)
    preserved_valves = preserved_valves or {}
    existing = {**preserved_valves, **current}
    if preserved_valves and set(preserved_valves) - set(current):
        missing = ", ".join(sorted(set(preserved_valves) - set(current)))
        warn(f"Function update dropped valves; restoring: {missing}")
    ident = choose_identity(existing)
    ident_json = json.dumps(ident, separators=(",", ":"))

    required = {
        "GATEWAY_URL": cfg.gateway_url,
        "GATEWAY_TOKEN": cfg.gateway_token,
        "AGENT_ID": cfg.agent_id,
        "DEVICE_IDENTITY": ident_json,
        "STATE_DIR": cfg.state_dir,
        "OWUI_BASE_URL": cfg.owui_api_base_url,
    }
    # Switches an operator may turn off in the admin panel (ENABLE_FILE_SERVER
    # is the one to keep off: its server is unauthenticated). They start on,
    # and a re-run keeps what is stored, so a deploy does not turn one back on.
    initial = {
        "ENABLE_FILE_SERVER": True,
        "USE_OWUI_FILES": True,
        "SEND_STOP_ON_CANCEL": True,
    }
    if cfg.file_server_base_url:
        required["FILE_SERVER_BASE_URL"] = cfg.file_server_base_url

    desired = {**initial, **existing, **required}
    changed = post_valves(client, FUNCTION_ID, current, desired)
    info(f"Updated valves: {', '.join(changed)}" if changed else "Valves already up to date")
    return desired


# --------------------------------------------------------------------------
# OpenClaw device pairing helpers
# --------------------------------------------------------------------------

def run_openclaw_json(*args: str) -> dict | None:
    if not shutil.which("openclaw"):
        return None
    try:
        proc = subprocess.run(
            ["openclaw", *args, "--json"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception as exc:
        warn(f"openclaw {' '.join(args)} failed: {exc}")
        return None
    if proc.returncode != 0:
        warn(proc.stderr.strip() or proc.stdout.strip())
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None


def approve_pending_device(device_id: str) -> bool:
    if not shutil.which("openclaw"):
        warn("openclaw CLI not found; approve the pending device manually")
        return False
    devices = run_openclaw_json("devices", "list")
    if not devices:
        return False
    for req in devices.get("pending", []):
        if req.get("deviceId") == device_id:
            request_id = req.get("requestId") or req.get("id")
            if not request_id:
                continue
            proc = subprocess.run(
                ["openclaw", "devices", "approve", request_id],
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0:
                info(f"Approved pending OpenClaw device {device_id[:20]}...")
                return True
            warn(proc.stderr.strip() or proc.stdout.strip())
            return False
    warn(f"No pending OpenClaw request found for device {device_id[:20]}...")
    return False


def is_device_paired(device_id: str) -> bool:
    devices = run_openclaw_json("devices", "list")
    if not devices:
        return False
    return any(dev.get("deviceId") == device_id for dev in devices.get("paired", []))


# --------------------------------------------------------------------------
# Smoke tests
# --------------------------------------------------------------------------

def smoke_test(client: OwuiClient, *, repair_pairing: bool = False,
               valves: dict | None = None) -> bool:
    status, payload = client.request(
        "POST",
        "/api/chat/completions",
        {
            "model": DEFAULT_MODEL_ID,
            "messages": [
                {
                    "role": "user",
                    "content": "Config smoke test: reply with exactly OK_CONFIG_TEST",
                }
            ],
            "stream": False,
            "session_id": smoke_session_id(SMOKE_SESSION_PREFIX),
        },
        timeout=90,
    )
    if status != HTTPStatus.OK or not isinstance(payload, dict):
        fail(f"Smoke test HTTP failed: {payload}")
        return False

    content = (
        payload.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
    )
    if "OK_CONFIG_TEST" in content:
        info("Smoke test passed")
        return True

    if "pairing required" in content and repair_pairing and valves:
        ident = parse_identity(valves.get("DEVICE_IDENTITY"))
        if ident and approve_pending_device(ident["id"]):
            return smoke_test(client, repair_pairing=False, valves=valves)

    fail(f"Smoke test failed: {content[:300]}")
    return False


OPUS = "anthropic/claude-opus-5-5"
ASTRA = "openai/gpt-6.3-astra"
ASTRA_PROVIDER, ASTRA_MODEL = ASTRA.split("/")
ROUTE_STEPS = 2
USER_ROLE = "user"
ASSISTANT_ROLE = "assistant"
DELIVERY_MIRROR = "delivery-mirror"
FINAL_STOP = "stop"
TEXT_PART = "text"
TOOL_RESULT = "toolResult"
STATUS_TOOL = "session_status"
DECISION_EVENT = "model_fallback_decision"


def route_proof(key: str, nonce: str, history: dict, events: list) -> bool:
    """No inference from prose, a sticky fallback, or another run's success."""
    if (history.get("sessionKey") != key or not history.get("sessionId")
            or history.get("hasMore") is not False or len(events) != ROUTE_STEPS):
        return False
    failed, succeeded = events
    rid = failed.get("runId", "")
    if not re.fullmatch(rf"msg-{re.escape(nonce)}-\d+\.\d+", rid):
        return False
    common = dict(event=DECISION_EVENT, sessionId=history["sessionId"], runId=rid,
                  requestedProvider="anthropic", requestedModel="claude-opus-5-5",
                  fallbackStepFromModel=OPUS, fallbackStepToModel=ASTRA,
                  fallbackStepFromFailureReason="rate_limit")
    first = dict(common, decision="candidate_failed", attempt=1, candidateProvider="anthropic",
                 candidateModel="claude-opus-5-5", candidateRouteOrigin="requested",
                 reason="rate_limit", status=HTTPStatus.TOO_MANY_REQUESTS)
    second = dict(common, decision="candidate_succeeded", attempt=2, candidateProvider=ASTRA_PROVIDER,
                  candidateModel=ASTRA_MODEL, candidateRouteOrigin="configured-fallback",
                  fallbackStepFinalOutcome="succeeded")
    for actual, required, primary in ((failed, first, True), (succeeded, second, False)):
        if (actual.get("fallbackConfigured") is not True or actual.get("isPrimary") is not primary
                or actual.get("requestedModelMatched") is not primary
                or any(actual.get(k) != v for k, v in required.items())):
            return False

    return _run_matches(history, rid, ASTRA, fallback=True)


def _commit_key(message):
    outer = message.get("idempotencyKey")
    inner = message.get("__openclaw", {}).get("idempotencyKey")
    return outer or inner or ""


def _run_matches(history, rid, expected, *, fallback):
    messages = history.get("messages", [])
    if not messages or messages[0].get("role") != USER_ROLE:
        return False
    # Gateway can add context rows to a user turn. Only one submitted input is allowed.
    for m in messages:
        inner = m.get("__openclaw", {}).get("idempotencyKey")
        if inner and m.get("idempotencyKey") and inner != m["idempotencyKey"]:
            return False
    inputs = [_commit_key(m) for m in messages if m.get("role") == USER_ROLE and _commit_key(m)]
    if inputs != [rid + ":user"]:
        return False
    for m in messages:
        run = m.get("__openclaw", {}).get("runId")
        if run != rid and (run or m.get("role") != USER_ROLE):
            return False
    # Commentary also has stopReason=stop. The provider's answer has a distinct
    # commit key. A subsequent delivery mirror isn't another model answer.
    replies = [m for m in messages if m.get("role") == ASSISTANT_ROLE and m.get("model") != DELIVERY_MIRROR]
    finals = [m for m in replies if _commit_key(m).endswith(":assistant")]
    if not fallback and not finals:
        finals = [m for m in replies if m.get("stopReason") == FINAL_STOP]
    if len(finals) != 1 or finals[0] is not replies[-1]:
        return False
    final = finals[0]
    provider = final.get("provider")
    if not fallback and provider == CLAUDE_CLI:
        provider = "anthropic"
    return (f"{provider}/{final.get('model')}" == expected
            and final.get("stopReason") == FINAL_STOP
            and any(c.get("type") == TEXT_PART and c.get("text", "").strip() for c in final["content"])
            and any(m.get("role") == TOOL_RESULT and m.get("toolName") == STATUS_TOOL
                    and m.get("isError") is False for m in messages[:messages.index(final)]))


CLAUDE_CLI = "claude-cli"


def _gateway_read(method, params):
    result = subprocess.run(["openclaw", "gateway", "call", method, "--json", "--params", json.dumps(params)],
                            check=True, timeout=30, capture_output=True)
    return json.loads(result.stdout)


def _route_history(client, agent_id, nonce):
    if not isinstance(client.user_id, str) or not client.user_id or not agent_id:
        raise ValueError("Missing route identity")
    key = f"agent:{agent_id}:openwebui-{client.user_id}-{nonce}".lower()
    history = _gateway_read("chat.history", {"sessionKey": key, "limit": 100})
    if history.get("sessionKey") != key or not history.get("sessionId") or history.get("hasMore") is not False:
        raise ValueError("Missing or incomplete history")
    return key, history


_EVIDENCE_ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError, AttributeError, TypeError)


def _direct_history(client, agent_id, nonce, expected):
    try:
        _, history = _route_history(client, agent_id, nonce)
        rid, = {_commit_key(m).removesuffix(":user") for m in history["messages"]
                if m.get("role") == USER_ROLE and _commit_key(m)}
        return bool(re.fullmatch(rf"msg-{re.escape(nonce)}-\d+\.\d+", rid)
                    and _run_matches(history, rid, expected, fallback=False))
    except _EVIDENCE_ERRORS:
        return False


def verify_route_fallback(client: OwuiClient, nonce: str, agent_id="main") -> bool:
    """Local Gateway only. A remote/missing log or incomplete history cannot attest a fallback."""
    try:
        key, history = _route_history(client, agent_id, nonce)
        # Let the running Gateway resolve its own default, override and rotation.
        path = Path(_gateway_read("logs.tail", {"limit": 1})["file"])
        if not path.is_absolute() or not path.is_file():
            return False
        events = []
        with path.open(encoding="utf-8") as log:
            for line in log:
                if nonce in line:
                    event = json.loads(line).get("1")
                    if isinstance(event, dict) and event.get("event") == DECISION_EVENT:
                        events.append(event)
        if route_proof(key, nonce, history, events):
            info(f"Route smoke test passed (verified fallback) {events[0]['runId']} session={history['sessionId']}: "
                 f"{OPUS} rate_limit (429) -> configured {ASTRA}, final {ASTRA}")
            return True
    except _EVIDENCE_ERRORS:
        pass
    return False


# OWUI 0.14.0 joins str(chunk) for a non-streaming generator. Recognize only
# the Pipe's matched status call/output pair, not arbitrary prefixes. Consume
# the output as one quoted string, never as an answer or executable Python.
_STATUS_EVENTS = re.compile(
    r"\{'type': 'response\.output_item\.added', 'output_index': 1073741824, 'item': "
    r"\{'type': 'function_call', 'id': '(?P<call>[\w:.-]+)', 'name': 'session_status', "
    r"'arguments': '\{\}', 'status': 'in_progress'\}\}"
    r"\{'type': 'response\.output_item\.added', 'output_index': 1073741824, 'item': "
    r"\{'type': 'function_call_output', 'id': 'fco_(?P=call)', 'call_id': '(?P=call)', "
    r"'output': \[\{'type': 'output_text', 'text': "
    r"""(?P<status>'(?:[^'\\\r\n]|\\.)*'|"(?:[^"\\\r\n]|\\.)*")"""
    r"\}\], 'status': 'completed'\}\}"
)


def _status_agrees(events: re.Match, expected: str) -> bool:
    # Only decode the single quoted str captured above, never a dict or expression.
    # Require the canonical representation OWUI gets from str(dict).
    literal = events["status"]
    try:
        text = ast.literal_eval(literal)
    except (SyntaxError, ValueError):
        return False
    if repr(text) != literal or len(re.findall(r"\bModel[ \t]*:", text, re.I)) != 1:
        return False
    field = re.search(r"(?m)^[ \t]*(?:🧠[ \t]*)?Model:[ \t]*([^\s·]+)[ \t]*(?:·[^\n]+)?$", text)
    return field is not None and field[1] == expected


def route_smoke_test(client: OwuiClient, *, basic_ok: bool = False, agent_id="main") -> bool:
    """Verify the model-override route works for a dynamically discovered
    (non-default) model. Replaces the old hardcoded-"chatgpt" preset test,
    which no longer applies now that presets are discovered dynamically
    instead of hardcoded (see ELI-11)."""
    status, payload = client.request("GET", "/api/v1/models")
    if status != HTTPStatus.OK or not isinstance(payload, dict):
        fail(f"Route smoke test: could not list models: {payload}")
        return False
    ids = [m.get("id") for m in payload.get("data", [])]
    candidate = next(
        (i for i in ids if i.startswith(f"{FUNCTION_ID}.") and i != DEFAULT_MODEL_ID),
        None,
    )
    if not candidate:
        warn("Route smoke test skipped: no non-default model currently registered")
        return True
    expected_key = candidate.split(".", 1)[1]
    nonce = f"{ROUTE_SMOKE_SESSION_PREFIX}-{secrets.token_hex(16)}"

    status, payload = client.request(
        "POST",
        "/api/chat/completions",
        {
            "model": candidate,
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "Use session_status for current session, then answer "
                        "with only the exact model line."
                    ),
                }
            ],
            "stream": False,
            "session_id": nonce,
        },
        timeout=120,
    )
    if status != HTTPStatus.OK or not isinstance(payload, dict):
        fail(f"Route smoke HTTP failed: {payload}")
        return False

    content = (
        payload.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
    )
    if not isinstance(content, str) or not content.strip():
        return False
    events = _STATUS_EVENTS.match(content)
    answer = content[events.end():] if events else content
    direct = re.fullmatch(r"(?:🧠\s*)?(?:Model:\s*)?" + re.escape(expected_key), answer.strip())
    if direct and (_status_agrees(events, expected_key) if events else _direct_history(client, agent_id, nonce, expected_key)):
        info(f"Route smoke test passed ({expected_key})")
        return True

    if basic_ok and expected_key == OPUS and verify_route_fallback(client, nonce, agent_id):
        return True
    fail(f"Route smoke failed for {expected_key}: no exact answer or verified fallback ({nonce})")
    return False


# From Open WebUI 0.13.4 a message sent while a reply runs reaches the Pipe with that reply's
# request still live, and the Pipe ends it the way Open WebUI's Stop does
# (open_webui.tasks.stop_task(redis, task_id)), as a Send now (ELI-509). Releases it was
# tested on; a newer one may have changed that internal.
HANDOVER_FROM_OWUI = (0, 13, 4)
HANDOVER_TESTED_OWUI = ("0.13.4",)


def owui_version(client: OwuiClient) -> str | None:
    status, payload = client.request("GET", "/api/version")
    if status == HTTPStatus.OK and isinstance(payload, dict) and isinstance(payload.get("version"), str):
        return payload["version"]
    return None


def handover_status(version: str | None) -> str:
    """Whether a message sent while a reply runs keeps that reply on this Open WebUI."""
    parts = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", version or "")
    if not parts:
        return "unknown: Open WebUI's version could not be read"
    release = tuple(int(n) for n in parts.groups())
    if release < HANDOVER_FROM_OWUI:
        return "not needed: Open WebUI before 0.13.4 ends the running reply itself (Send now)"
    if ".".join(map(str, release)) in HANDOVER_TESTED_OWUI:
        return f"ok: tested on Open WebUI {version}"
    return (f"unverified: Open WebUI {version} is newer than the tested "
            f"{HANDOVER_TESTED_OWUI[-1]}; if the Pipe's log says 'stop_task is missing', a "
            "message sent while a reply runs no longer ends that reply's request")


def print_status(client: OwuiClient) -> bool:
    summary = get_function_summary(client)
    valves = get_valves(client) if summary else {}
    exists = bool(summary)
    active = bool(summary and summary.get("is_active"))
    global_ = bool(summary and summary.get("is_global"))
    model = model_exists(client)
    ident = parse_identity(valves.get("DEVICE_IDENTITY"))
    paired = bool(ident and is_device_paired(ident["id"]))
    version = owui_version(client)

    console.print_json(json.dumps({
        "function_exists": exists,
        "is_active": active,
        "is_global": global_,
        "model_visible": model,
        "has_gateway_url": bool(valves.get("GATEWAY_URL")),
        "has_gateway_token": bool(valves.get("GATEWAY_TOKEN")),
        "has_device_identity": bool(ident),
        "device_id": ident.get("id") if ident else None,
        "device_paired": paired,
        "open_webui_version": version,
        "send_while_running_handover": handover_status(version),
    }))
    return all([exists, active, global_, model, ident, paired])


def install_or_repair(client: OwuiClient, cfg: Config) -> dict:
    section("Function")
    preserved_valves = update_or_create_function(client, cfg)
    ensure_active(client, PIPE_SPEC)

    section("Valves")
    valves = update_valves(client, cfg, preserved_valves=preserved_valves)

    section("Model discovery")
    if model_exists(client):
        info(f"Model {DEFAULT_MODEL_ID} and at least one dynamic model are visible")
    else:
        raise SystemExit(
            f"Model {DEFAULT_MODEL_ID} and at least one dynamic model "
            "are not both visible after enabling"
        )
    return valves


# --------------------------------------------------------------------------
# Command orchestration
# --------------------------------------------------------------------------

def execute(command: str, cfg: Config) -> None:
    need_gateway = command in {"install", "repair", "healthcheck"}
    require_config(cfg, need_gateway=need_gateway)
    client = OwuiClient(cfg.owui_url, cfg.owui_email, cfg.owui_password)

    section("Login")
    client.login()

    if command == "status":
        section("Status")
        ok = print_status(client)
        raise SystemExit(0 if ok else 1)

    if command in {"install", "repair"}:
        valves = install_or_repair(client, cfg)
        section("Smoke test")
        ok = smoke_test(client, repair_pairing=cfg.auto_approve, valves=valves)
        section("Route smoke test")
        route_ok = route_smoke_test(client, basic_ok=ok, agent_id=valves.get("AGENT_ID", cfg.agent_id))
        raise SystemExit(0 if ok and route_ok else 1)

    if command == "healthcheck":
        section("Status")
        status_ok = print_status(client)
        section("Smoke test")
        valves = get_valves(client)
        smoke_ok = smoke_test(client, repair_pairing=cfg.auto_approve, valves=valves)
        section("Route smoke test")
        route_ok = route_smoke_test(client, basic_ok=smoke_ok, agent_id=valves.get("AGENT_ID", cfg.agent_id))
        raise SystemExit(0 if status_ok and smoke_ok and route_ok else 1)


# --------------------------------------------------------------------------
# CLI (click)
# --------------------------------------------------------------------------

def common_options(f):
    options = [
        click.option("--owui-url", envvar="OWUI_URL", default="http://localhost:8080",
                     show_default=True, help="Open WebUI base URL"),
        click.option("--owui-email", envvar="OWUI_EMAIL", default="",
                     help="Open WebUI admin email"),
        click.option("--owui-password", envvar="OWUI_PASSWORD", default="",
                     help="Open WebUI admin password"),
        click.option("--gateway-url", envvar="GATEWAY_URL", default="localhost:18789",
                     show_default=True, help="OpenClaw gateway address (host:port)"),
        click.option("--gateway-token", envvar="GATEWAY_TOKEN", default="",
                     help="OpenClaw gateway API token"),
        click.option("--agent-id", envvar="AGENT_ID", default="main",
                     show_default=True, help="OpenClaw agent id to route to"),
        click.option("--state-dir", envvar="OPENCLAW_BRIDGE_STATE_DIR",
                     default="/data/openclaw-bridge", show_default=True,
                     help="Pipe state directory inside the OWUI container"),
        click.option("--owui-api-base-url", envvar="OWUI_API_BASE_URL", default="",
                     help="Base URL the pipe uses to call OWUI's own API "
                          "(defaults to --owui-url)"),
        click.option("--file-server-base-url", envvar="FILE_SERVER_BASE_URL", default="",
                     help="Legacy media fallback base URL"),
        click.option("--auto-approve/--no-auto-approve", default=True,
                     help="Approve a matching pending OpenClaw device when a "
                          "smoke test reports 'pairing required'"),
        click.option("--wizard", "-w", is_flag=True, default=False,
                     help="Prompt interactively for any missing required values"),
        live_option,
    ]
    for option in reversed(options):
        f = option(f)
    return f


def _dispatch(command: str, **kwargs) -> None:
    live = kwargs.pop("live")
    refusal = command != "status" and sandbox_refusal(live=live)
    if refusal:
        raise SystemExit(refusal)
    wizard = kwargs.pop("wizard")
    cfg = Config(**kwargs)
    if wizard:
        cfg = run_wizard(cfg, need_gateway=command in {"install", "repair", "healthcheck"})
    cfg.owui_url = cfg.owui_url.rstrip("/")
    cfg.owui_api_base_url = (cfg.owui_api_base_url or cfg.owui_url).rstrip("/")
    execute(command, cfg)


@click.group()
def cli() -> None:
    """Install, repair, and health-check the OpenClaw Gateway Pipe in Open WebUI."""


@cli.command()
@common_options
def install(**kwargs) -> None:
    """Create or update the pipe function, valves, and run a smoke test."""
    _dispatch("install", **kwargs)


@cli.command()
@common_options
def repair(**kwargs) -> None:
    """Same as install; use after a broken/partial setup."""
    _dispatch("repair", **kwargs)


@cli.command()
@click.option("--force", "force", is_flag=True, default=False,
              help="Overwrite an existing skill of the same name (unrecoverable).")
def skills(force: bool) -> None:
    """Install or refresh the agent-side skills (run on the Gateway host).

    Separate from `install` because the skills belong where the AGENT runs,
    which is not always where Open WebUI runs. Needs no Open WebUI credentials.
    """
    section("Agent-side skills")
    raise SystemExit(0 if install_bundled_skills(force=force) else 1)


@cli.command()
@common_options
def status(**kwargs) -> None:
    """Print current state without changing anything."""
    _dispatch("status", **kwargs)


@cli.command()
@common_options
def healthcheck(**kwargs) -> None:
    """Status checks plus an end-to-end smoke test."""
    _dispatch("healthcheck", **kwargs)


if __name__ == "__main__":
    cli()
