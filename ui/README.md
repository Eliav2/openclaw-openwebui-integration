# Claw Status integration preview

Review only. This is not a second production renderer or a release installer.
Start with [the isolated browser recipe](../e2e/stock_baseline.md). There is
no stand-alone page, developer server or synthetic client API. The stock chat
and real Pipe inject the Claw trigger. The browser signs into a disposable
Open WebUI 0.14.3 instance, starts a scripted child and opens the actual Action.

## Boundaries and lifecycle

* The existing Action owns identity, checks and reads, not Svelte. The sandbox
  installer replaces the Python renderer **constants in memory**, by identifier,
  and fails if one is missing. It compiles the result before any upload. The
  browser receives an IIFE on open and section data via the existing JSON
  substitution, execute events and dialog guards. The frontend uses the same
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
  The locale provider follows the page direction; UI copy stays English.
  Drawer.Content draggable=false limits swiping to the grabber;
  native scrolling stays with the body. Restore the external composer
  trigger explicitly because it is not a child of the Svelte component.
  Avoid parallel global Escape listeners or an independent focus trap.
* [Vite library mode](https://vite.dev/guide/build#library-mode) builds one
  self-contained bundle. A separate hosted app would bypass OWUI event
  routing, keyboard handlers and stacking, so it cannot prove integration.

## Evidence and cutover gates

Before cutover the production Action must echo detailRequest on both
success and error. Only the isolated stock adapter does so today; without
it a late response can replace a newer snapshot of the same child.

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
on the review PR. CI checks compilation and renderer substitution, not this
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

No cutover until the following have independent parity evidence:

- Owner and restricted users, cross-tab and stale events, old task markers,
  navigation and toolbar opens, session recovery and slow or failed sources.
- Compact refusal, timeout, refresh, Thinking preference save and rollback,
  provider-specific billing, scheduled invalidation, command expansion,
  child refresh, pagination, failure and deleted child states. Exercise actual server refusals and timeouts
  separately from browser-injected failures.
- Physical-device scroll/drag conflicts, snap and dismissal behavior,
  assistive technologies and reduced motion. The stock probe exercises Chromium touch
  emulation, not physical devices.
- Review runtime validation, the prerelease drawer dependency, bundle transfer
  per open, and the production packaging path. A later single cutover must
  remove the old templates, not leave two live paths. No production artifact,
  dependency pin or stock application has been replaced by this experiment.

### Loading the isolated preview

Use **both** stock_ui.preview_pipe(pipe_source, bundle) for the sandbox Pipe
and stock_ui.preview(action_source, bundle) for its Action. Swap both on
the same build. The Action also emits the composer on each status run;
both snippets use the bundle digest in their version guard.

The idle callback issues one authenticated POST (preview-ui mode on the
existing Action endpoint, not a new route). The response holds code only,
never a chat message. The browser verifies SHA-256 before importing a
temporary Blob URL and revokes it after import. A shared page promise
coalesces taps and composer deliveries. This is memory-only, not a durable
browser cache. A reload, changed digest or failed fetch requires a new
request. A cold early tap waits for preload. Requires a secure context
and CSP allowing Blob module imports; validate the target before cutover.
No separate frame: the Action attaches to the mounted session. Until
ownership is known an intercepted toolbar click does not mount anything.

Run `uv run --with-requirements requirements-browser.txt python e2e/preview_loading.py`
after the UI build. It uses loopback HTTP with gzip and synthetic responses.
Phone measurements use Chromium 4x CPU throttling and a second rAF after
visible geometry, an upper-bound estimate rather than physical display time.
