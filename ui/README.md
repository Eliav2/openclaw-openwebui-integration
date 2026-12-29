# Claw Status release integration

The normal Pipe and Action artifacts use a single Svelte renderer.
Start with [the isolated browser recipe](../e2e/stock_baseline.md). There is
no shipped stand-alone page, developer server or synthetic client API. The stock chat
and real Pipe inject the Claw trigger. The browser signs into a disposable
Open WebUI 0.14.3 instance, starts a scripted child and opens the actual Action.

## Boundaries and lifecycle

* The existing Action owns identity, checks and reads, not Svelte. The
  generated Action embeds the checked bundle. No runtime text substitution
  or second renderer is needed. The frontend uses the same
  Action POST endpoint. No new server route, host plugin, CDN or auth mechanism.
  The TypeScript contract is compile-time, not a runtime schema validator.
* The composer owns the opening node. Its valid() checks isConnected, so removing
  the placeholder during handoff makes the observer dismiss Status. Keep that
  exact node as the mount host, clear only shell attributes, and remove it after
  [unmount](https://svelte.dev/docs/svelte/imperative-component-api).
  The Session instance owns the requests and the existing burst limit.
  Closing aborts its reads, sends status-closed and unmounts. Timers are
  [effect resources with teardown](https://svelte.dev/docs/svelte/$effect);
  computed view data is derived. No system theme or direction override.
* [Ark Dialog](https://ark-ui.com/docs/components/dialog) and
  [Ark Drawer](https://ark-ui.com/docs/components/drawer) from @ark-ui/svelte
  5.25.4 own modality, portals, focus scope and Escape. Leave part IDs to
  Zag: overriding them breaks element lookup. Use data-testid for probes.
  Window direction follows the page or Hebrew locale. UI_TEXT supplies localized labels.
  Ark drags from the grabber, header or the top of the body. A press in
  a scrolled body keeps native scrolling until release, even at the top.
  A drag must not click the control that moved with the drawer. Restore the external composer
  trigger explicitly because it is not a child of the Svelte component.
  Avoid parallel global Escape listeners or an independent focus trap.
* `src/Collapsible.svelte` is the one way to expand something: sections, background
  commands and tool cards. It wraps [Ark Collapsible](https://ark-ui.com/docs/components/collapsible):
  Ark owns the state, the part IDs and the wait for the closing animation, and
  measures the content into `--height`, which style.css animates. Closed content
  is unmounted. "Show more" in the task is a text clamp, not a collapsible.
* [Vite library mode](https://vite.dev/guide/build#library-mode) builds one
  self-contained bundle. A separate hosted app would bypass OWUI event
  routing, keyboard handlers and stacking, so it cannot prove integration.

## Evidence and cutover gates

The production Action echoes detailRequest on success and error. The adapter
rejects stale reads even when the user reopens the same child.

The original UI failed initial focus, keeping Status open on child Escape,
returning focus to the child row and then returning it to the composer in all
eight combinations. The new probe checks 390x844 touch and 1366x900 desktop,
light/dark, host LTR/RTL on sandbox Gateway 2026.12.16. Dark cases emulate
reduced motion and check computed motion styles. Dialog names, the Close
control, the Thinking label, Tab containment, Escape and focus return are
browser checks, not a screen reader audit. It checks the socket origin, actual context data,
task overflow and scrolling, focus containment, layer ordering, two Escapes,
single-layer dismissal and phone handle drag. On mobile, Ark owns sequential
snaps at 68% and 96% of the viewport. The probe drags up, down and then
dismisses, checking footer visibility at both stops with a stationary mouse
over the moving list. Only synthetic QA images belong
on the review PR. CI checks compilation and source-to-artifact consistency, not this
private stock matrix.

Thinking uses the Action's ordered model-specific levels, not a local ladder.
The phone and desktop checks compare enabled options with the configured
Gateway catalog for the same session. They seed a retained high preference
outside the disposable model's offers, verify the disabled selected option,
then save Model default and reopen. Empty, unknown and unavailable source
notes use controlled fills. A missing catalog does not prove a level is
unsupported. No installer substitution is needed on the rebased branch.

After the visual matrix, the isolated probe sets OWNER_USERS on the disposable
Pipe, creates two ordinary accounts with read grants on the test model and
restores the valve in finally. It checks the owner history marker against
both restricted turns, the current chat and absence of the owner's child in
their subagent section. This is not a cross-user authorization audit.

The guest saves Thinking and reopens, performs a real Compact, and checks
refresh isolation with another tab. Rejected saves, Compact refusal and
timeout without socket notices, and a 503 refresh are browser-injected faults,
not real Gateway outages. Run the visual matrix first: stock overlays have
covered the expanded handle in runs after account setup. The test requires
an actual hit and never bypasses the overlay.

The desktop light LTR case also opens from the message toolbar during a
stock Copy toast, verifies focus while the toast is visible, then navigates
home and back and checks the reopened chat identity. The light LTR phone test keeps a stock Copy toast visible by stretching
2–5 second timers during Copy only. It checks the expanded handle below the
toast and real touch hits through expansion, collapse and dismissal.
After expansion the test adds a line to the stock toast and a controlled
second notification in the same container. This proves stack geometry,
not delivery of two independent events. While expanded, the sheet watches
visible Sonner bounds (resize, DOM changes and transition completion);
the Svelte effect disconnects on collapse or teardown. This avoids a
fixed single-line offset. SPA navigation mid-open remains unproven.

The guest also presses Compact during a scripted slow turn (real server busy
refusal). After that turn, the test sets only the disposable Action deadline
to zero, sends another real Compact and verifies the server timeout and
re-enabled control. The Action source is restored in finally. This exercises
the deadline branch, not a 180-second outage. Synthetic mounted-session fills
check scheduled stale text and replacement, command expansion across updates,
parent retention, earlier-step request identity and failed-refill rows.
Browser 503s exercise retries without fills and Compact busy isolation.
The owner case adds and removes an actual chat-scoped sandbox cron job
while the dialog stays open, excluding an unrelated job. A tool-using
child exercises real Gateway history offsets with the disposable Action
page size reduced from 1000 to one and then restored. The cleanup fixture
checks both child runs reached the model and disappeared from sessions.list
before opening the retained success and failure drawers. No synthetic
fills are used for these checks.

## Release parity map

See [the migration ledger](test-port.md) for retained test IDs. The unit
browser helper requires Chromium; it does not skip on a missing browser.

| Action operation | Surface | Verification |
|---|---|---|
| Chat identity, native toolbar and composer | Shared frame, owner-scoped reads | test_composer_unit, stock_baseline (owner, two ordinary accounts, two tabs) |
| Status and follow-up reads | Context, goal, rate limits, billing | test_status_action_unit, stock context and controlled no-provider fills |
| Compact | Header control, progress and errors | test_status_compact_unit, stock success, busy refusal and accelerated server timeout |
| Thinking reads and saves | Model-specific select and source note | test_eli652_thinking, test_thinking_pref_unit, stock unsupported and inherit, injected refused save |
| Background and schedule | Expandable command and scheduled rows | test_status_background_unit, test_status_scheduled_unit, real scheduled add/remove, controlled refill failures |
| Subagent rows and in-process agents | Folds, Retry, task details | test_status_subagents_unit, test_status_subagent_view_unit, stock child paging and deletion |
| Detail requests and legacy markers | Task, latest CLI progress, steps, cards, rich text, parent links | test_drawer_scope_unit, test_status_release_unit, test_status_action_unit, preview_races, preview_back |
| Status close, reload and recovery | Focus, history, source refresh | stock_baseline, preview_reload, preview_phone, mixed-version and blocked-execution tests in test_status_release_unit |

The stock 0.14.3 / Gateway 2026.12.16 run passed eight combinations and
25 follow-up checks, including a phone reload with both layers open and a
single Back to the previous URL. Separate Android emulator evidence uses
Chrome 159 at 411 CSS px and a local synthetic page with the release bundle.
Back closed one layer at a time. Reload returned history index 3 to 1;
Back reached the preceding page at index 0. A calibrated native 300 px
swipe in 252 ms dismissed the sheet. Slow streamed touch gestures snapped
back. This is not physical handset, screen-reader, OEM gesture, or mobile
network evidence. Scroll conflicts and reduced motion were checked in
desktop Chromium touch emulation.

## Packaging and loading

From the repository root, run:

```sh
(cd ui && bun install --frozen-lockfile && bun run check && bun run build && cp dist/claw.js claw.js)
python3 build.py --all
python3 e2e/stock_ui.py --check-bundle
python3 build.py --check-all
```

The standard installers consume those generated artifacts. No source
transformer runs on installation. Keep the reviewed lockfile and verify the
bundle digest on every build. See the PR for transfer and latency measurements.

The idle callback issues one authenticated POST (preview-ui mode on the
existing Action endpoint, not a new route). The response holds code only,
never a chat message. The browser verifies SHA-256 before importing a
temporary Blob URL and revokes it after import. A shared page promise
coalesces taps and composer deliveries. This is memory-only, not a durable
browser cache. A reload, changed digest or failed fetch requires a new
request. A cold early tap waits for preload. The idle path waits for page load and two animation
frames without a forced idle deadline. A failed download is retried on tap.
The digest requires a secure context. A blocked Blob import can fall back
to the host execution mechanism when allowed; otherwise the page shows a
plain reload instruction. Mixed-version tests use the previous generated
Action and composer in both directions and retain an unsent draft.
No separate frame: the Action attaches to the mounted session. Until
ownership is known an intercepted toolbar click does not mount anything.

Run `uv run --with-requirements requirements-browser.txt python e2e/preview_loading.py`
after the UI build. It uses loopback HTTP with gzip and synthetic responses.
Phone measurements use Chromium 4x CPU throttling and a second rAF after
visible geometry, an upper-bound estimate rather than physical display time.

## Mobile drawer stack

[Ark’s nested example](https://github.com/chakra-ui/ark/blob/8ba3f39d38cc5dfcd9b0b7c0f0135911d0e8e215/packages/svelte/src/lib/components/drawer/examples/nested.svelte#L13-L45)
keeps the swipe transform on Content and the visual stack on its inner popup.
Drawer.svelte shares one Ark stack through context, with a portal per layer
and a backdrop only on the first. Indent carries swipe progress to the
rear popups. Only rear popups use it. The caller owns navigation and labels.

[Zag resolves a snap](https://github.com/chakra-ui/zag/blob/3d6be5864508d45c06b7ce3a82a4d63ade490590/packages/machines/drawer/src/utils/snap-point.ts#L34-L47)
to a translation, not a change to its measured content height. Keep the
parent mounted. Its rear popup subtracts this translation while following
the frontmost height. The host has a stable viewport height; lazy data and
collapsing sections change the scroll area, not the stack's measurements.
No JS height observer, CSS round(), global hidden override or entry keyframe.

From the repo root, with the pinned browser installed:

```bash
(cd ui && bun run build && bun test/build.js)
uv run --with-requirements requirements-browser.txt python e2e/drawer_motion.py
```

An optional argument points to a previous claw.js for the open-tab test.
The recursive fixture is built separately in dist/test, never into claw.js.
