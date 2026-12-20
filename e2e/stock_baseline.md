# Stock composer and Status baseline

From an **isolated integration worktree**, with the workspace e2e-local runner,
Docker, cached Chromium matching requirements-browser.txt, bash and uv. Never
run start_stack.sh directly on a shared host. Use a fresh root per run.
The runner uses a separate network namespace, HOME, npm prefix, data, logs
and anonymous OWUI container. No host ports are published. The gateway and
scripted model use namespace-local 18789 and 18999. The browser and stock
OWUI use http://localhost:8080 (also WEBUI_URL and socket Origin).

Use main's standard installer (PR #513, 179ff90) for the 12.16 run.
This preview branch predates that change: its #510 installer rejects the
12.16 unwrapped dispatch_action result at route smoke. In a clean disposable
worktree, use the #513 installer for stack setup only; leave the Pipe, Action,
test assertions and release pins unchanged. For example, before the recipe
on this branch, write `git show 179ff90:install.py > w6_standard_install.py`
and `sed 's/^uv run install.py install/uv run w6_standard_install.py install/' e2e/start_stack.sh > e2e/w6_start_stack.sh`
to unused paths. Invoke `e2e/w6_start_stack.sh` instead of `e2e/start_stack.sh`
for startup only, not teardown. These local files are not release artifacts.

Run the following in one bash script. Keep stack.out and stack.env private:
they contain only disposable credentials but are **not** evidence files.

```bash
set -euo pipefail
umask 077
runner=/config/.openclaw/workspace/projects/e2e-local/run.sh
export E2E_ROOT="$(mktemp -d /tmp/stock-XXXXXX)"
export E2E_NET="net-${E2E_ROOT##*/}" E2E_OWUI="owui-${E2E_ROOT##*/}"
export OPENCLAW_VERSION=2026.12.16
export OWUI_IMAGE=ghcr.io/open-webui/open-webui:v0.14.3
echo "private results: $E2E_ROOT/evidence"
python3 build.py --check-all
(cd ui && bun install --frozen-lockfile && bun run check && bun run build)
trap '"$runner" bash e2e/start_stack.sh down' EXIT
"$runner" bash e2e/start_stack.sh >"$E2E_ROOT/stack.out" 2>&1
grep '^export ' "$E2E_ROOT/stack.out" | sed 's/^export //' | tr ' ' '\n' >"$E2E_ROOT/stack.env"
"$runner" uv run e2e/stock_ui.py
"$runner" uv run --with-requirements requirements-browser.txt python -u e2e/stock_baseline.py
```

After teardown, retain only evidence/ and remove the disposable root.
The probe refuses the host network namespace. Each case signs in via the form
in an empty Chromium context, navigates to the Pipe model and runs the repo's
scripted E2E_SPAWN_LONG fixture to seed a disposable parent and child.
No production model, account, chat, token injection or real task is involved.
Status reads their real sandbox session data. After the visual cases the guest saves Thinking
and sends a real Compact to the disposable session, after removing the
browser-injected refusal and timeout routes. It also checks refusal during
a slow turn and timeout with the disposable Action deadline set to zero
(restored in finally). The owner creates and removes
two non-delivering sandbox jobs, pages a real child with a temporary
one-message Action page limit, and inspects cleanup-deleted children.
No cancellation is performed.

The JSON records activation to visible dialog and to context text, in ms
(one local sample per case, not a performance threshold). The checks require
a socket upgrade and matching Origin after login, the actual composer button,
an e2e-default context count, the nested drawer and scrolling its task text.
Escape and focus outcomes are now required assertions. The harness installs the
preview only in the local namespace. To observe the original red baseline,
use the pre-preview assertions at commit 4aa779e and skip the UI build and
preview install.
RTL here means forced document direction, not translated labels. Touch means
Chromium emulation, not iOS hardware. Native wheel and simulated swipe exercise
overflow, not edge navigation or background scroll containment.

For private review, share only reviewed PNGs and JSON from evidence/ privately.
For a later interactive preview, launch a fresh stack with the same runner
and a browser inside its namespace, not a public tunnel. The preview checks focus, one-layer Escape, keyboard traversal,
backdrop stacking, window scroll position during task scrolling and mobile
handle dismissal. These are not repeat latency benchmarks. No preview server is installed.

## Baseline at c50428b

Stock 0.14.3, Gateway 2026.10.10, Playwright Chromium 1.64.1 package.
All eight combinations (1366x900 and 390x844, light/dark, LTR/RTL)
rendered the composer and real Status (fake / e2e-default, 10 / 200k tokens).
Wheel and touch scrolled the long task. The drawer mounted under body.
A single Status layer closed with focus on its opener. In all eight nested
cases Escape closed **both** layers and neither opener regained focus.
Desktop activation to mount was 14-41 ms, data 97-1900 ms (1900 on the
first case). Phone activation to mount was 55-77 ms, data 173-242 ms.
These include Playwright input overhead, not a service latency SLA.
