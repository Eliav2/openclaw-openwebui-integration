# Status

The Status dialog shows a chat's context use, your rate limits, what runs in the background for it and the sub-agents its runs spawned, fetched live when you open it. From there you can compact the session, or open any sub-agent's drawer to read its run like a chat.

Applies to: Action (the composer's Claw button also needs the Pipe)
Valves: `GATEWAY_URL`, `GATEWAY_TOKEN`, `DEVICE_IDENTITY`, `STATE_DIR`, `AGENT_ID`, `CONTROL_UI_URL` (Action); `COMPOSER_STATUS_BUTTON` (Pipe)

## The Status dialog

_Separate function: install the Status Action first, see [Status button](../install/status-action.md)._

<img src="../img/status-dialog-light.png" alt="The Status dialog, titled Claw: context used, 5-hour and weekly rate limits, two running sub-agents" width="320">

_The rate limits in this screenshot are sample data._

The Status Action adds a button to the message toolbar. It opens a dialog, titled **Claw**, with seven sections: Context, Rate limits, [Background](#background), [Scheduled](#scheduled), [Subagents](#sub-agents), In-process agents and Thinking level.

<img src="../img/toolbar-button-light.png" alt="The Status Action's crab-claw button at the end of a reply's toolbar" width="300">

On phones, Claw opens as a bottom sheet. Drag the handle up to expand it. Pull down on the handle, the header or the top of the scrollable content to collapse it, then pull down again to dismiss it. If the list is scrolled, the first swipe only scrolls, even when it reaches the top. Lift your finger and pull again to move the sheet. On desktop it opens as a centered dialog. While the Action loads, placeholders appear in the same frame. Each section then reads its own source and fills the moment that source answers, with its own loading, empty and error state, so a slow or failing source shows in its own section only:

<img src="../img/status-dialog-loading-light.png" alt="Claw on a phone: Context and running Background tasks are visible while Rate limits is still loading" width="320">

_Here the rate limits were held back on purpose, to show it._

| Section | Reads |
|---|---|
| Context | `sessions.describe` |
| Rate limits | `usage.status`, for the provider Context's read names (the same request); `claudeCliUsage.status` only when `usage.status` has no windows |
| Background | `tasks.list` (OpenClaw 2026.9) or `sessions.processes.list` (2026.10), and the chat's last 40 messages |
| Scheduled | `cron.list` with the chat's `sessionKey` (the Gateway's own match), shared with every dialog of the chat until the Gateway's `cron` event |
| Subagents | `sessions.list` with `spawnedBy` (the current children, store rows only) and the [child index](#sub-agents); the sub-agents' transcripts (`sessions.preview`) only once the section is open, and a child's `chat.history` when its preview ends before the task (the preview keeps 800 characters of each message; OpenClaw 2026.12.15's spawn preamble is longer) |
| In-process agents | The chat's last 40 messages (the same read as Background's) |

Each source is read once per open, all at the same time. None grows with the chat: the chat's messages come from Open WebUI's message rows, the 40 newest of the current branch, so a 14 MB chat opens as fast as a new one. Open WebUI saves a reply's tool cards only when the reply ends, so for a reply still running the sections take its calls from the Pipe streaming it, in the same Open WebUI process. Nothing is read while the dialog is closed: closing it tells the Action, which stops following the chat's run and its running sub-agents. In-process agents needs no Gateway, so it fills even when the Gateway cannot be reached.

Opening the dialog sends a small request, from the toolbar button or the composer's: the chat, the message and the model. Open WebUI's own handler for an Action button uploads every message of the branch first and saves the whole chat again after, which on a big chat over a phone connection takes seconds; the Claw button skips it. The model comes from the page script's delivery, else from the reply's own avatar. The script arrives within about a second of opening a chat; a click before that, or on a reply that is not on an OpenClaw model, goes through Open WebUI's handler as before.

Background, Scheduled, Subagents and In-process agents fold, with their count in the title, for example "Background 3". When its data first arrives, a section opens if something in it is running. If every sub-agent has a thread and [Threads](../native-threads-preview.md) is enabled for you, Subagents starts folded instead. Its heading still shows the count and whether work is running. Later updates never open or fold a section. Tap to change it, or close and reopen the dialog to start again. When the dialog is taller than the screen, its sections scroll between the title bar and the footer, which stay in view, on a phone too:

<img src="../img/status-dialog-scrolled-light.png" alt="The Status dialog on a small phone, scrolled to its end: the title bar and the footer stay on screen" width="320">

Usage bars are colour coded (green under 60%, amber from 60%, red from 85%), with the colours inlined so a theme cannot make them invisible.

The footer says when the dialog last refreshed and whether it used the Pipe's live connection (`via pipe`) or opened its own (`via action-own`). It reuses the Pipe's connection when one is open, and otherwise connects with the Pipe's saved device identity from `STATE_DIR`, so there is never a second device to approve. The Action's own connection only reads: it never writes a reply into a chat.

The Action's valves mirror the Pipe's (`install_action.py` copies them over): [`GATEWAY_URL`](../configuration.md#gateway_url-1), [`GATEWAY_TOKEN`](../configuration.md#gateway_token-1), [`DEVICE_IDENTITY`](../configuration.md#device_identity-1), [`STATE_DIR`](../configuration.md#state_dir-1), [`AGENT_ID`](../configuration.md#agent_id-1), under [Status Action](../configuration.md#status-action) in Configuration. Its own [`CONTROL_UI_URL`](../configuration.md#control_ui_url) is kept across re-installs: set it to the address you open the OpenClaw Control UI at (including any `gateway.controlUi.basePath`), and the dialog header links to this chat's session there, and the sub-agent drawer to the child's, each in a new tab, through the Control UI's short-id route `/chat/<agent>/<id>`. Empty (the default): no link.

## Rate limits

Rate limits come from the Gateway's `usage.status`. On a Gateway whose only Anthropic credential is a Claude CLI login, OpenClaw 2026.9.1 and later report no Anthropic windows there. The dialog then asks the optional [`gateway-plugins/claude-cli-usage`](../../gateway-plugins/claude-cli-usage) Gateway plugin, which serves the weekly window (and the 5h window on plans that have one) read-only from the Claude CLI login. Without the plugin the section shows a note instead. After a failed fetch (a 429, a timeout) it keeps serving the last good windows, marked stale, and does not ask Anthropic again before the 429's `Retry-After` (at least one minute, at most 5 h). Installing the plugin: [Status button](../install/status-action.md).

A provider can answer with a plan but no usage windows: xAI's SuperGrok reports its plan, a summary such as "Included usage omitted" and its prepaid balance, and no percentages. The section then shows the provider's name, plan and summary, with one row for each billing figure, instead of the note. The note stays for a provider that has nothing to report, or none at all.

## Compact

A Compact pill in the dialog header runs `/compact` on the session. While it works, the dialog shows a distinct "Compacting..." state, then refreshes with the numbers after compaction.

<img src="../img/compact-before-light.png" alt="The Context section with its Compact pill" width="302">

Right after a compact, the context number can read far lower than what the next request carries: it counts the kept conversation, without the system prompt and tools. The next reply brings it up to date.

If the Gateway does not compact (the model refused the summary, say, or compaction is unavailable for the session), the Context section keeps its numbers and shows the Gateway's reason under them in red, for example "Compaction failed: Turn prefix summarization failed: 400 …". The `/compact` run ends as done either way, so the dialog reads the outcome from the run's own reply.

It waits up to 180 seconds, the same as the default timeout of `openclaw sessions compact`. If it takes longer, the dialog says so; compaction may still finish in the background.

While a reply is running, Compact refuses with "A response is currently in progress", rather than compacting the session under a running turn.

The `/compact` command becomes a turn in the session's stored transcript, so other tools that read that history see it, but it never appears as a message in the Open WebUI chat.

Typing `/compact` in the message box does not compact the session: Open WebUI 0.12 handles `/compact`, `/status`, `/fork` and `/model` itself, so they never reach OpenClaw. Use the Compact button in this dialog instead.

## Background

<img src="../img/status-dialog-background-light.png" alt="The Background section: four station imports running, each by its title with its command under it, a check that failed with exit 2, and a daily automation for this chat" width="320">

The Background section lists what runs for this chat outside a reply, running first, then the five newest that finished:

- **Commands** left running in the background (`exec` with `background`, or one that outlived its wait), named by the title the agent gave the call, with the command's first real step under it while it runs ("python3 ci_wake.py 163", without the `cd ...` before it or an inline script). A command without a title is named by that step. One that exits with a code other than 0 is Failed. Once it ends, the line under it says how: a failure's exit code or the signal that stopped it, and its last line of output ("exit 2 · islands: no such region"). Tap a command to open its code block. Swipe sideways to read long lines, or choose **Copy code** to copy the displayed text. On desktop, hovering also shows the command.
- **Agents**: Claude Code Agent calls started in the background, until the reply they hold open ends. A tap shows the task and the result, as under In-process agents.

Runs of the chat's automations are listed here like any other background task; the automations themselves (what is scheduled, and when it runs next) are under [Scheduled](#scheduled). Sub-agents are listed under Subagents.

The section reads only when the dialog opens. The commands come from the session's process list (`sessions.processes.list`); media jobs are not listed (the Gateway has no per-chat list of them). Automation runs are not in that list either: a running automation shows only under [Scheduled](#scheduled), first, as running. A Gateway without the process list says background commands are not available on it.

While a background agent holds a reply open, the reply's status row says so, so the chat does not look busy for no reason:

<img src="../img/background-agent-waiting-light.png" alt="A reply's status row: Waiting on 1 background agent" width="320">

It counts the background agents the reply started and stays until the reply ends.

## Scheduled

<img src="../img/status-dialog-scheduled-light.png" alt="The Scheduled section on a phone: two automations for this chat, one made in another chat, each counting down to its next run, with the time and who made it (wrapped, never cut), how often it runs and the first line of its message" width="320">

The Scheduled section lists the automations (OpenClaw cron jobs) that run in this chat, read-only, the running one first, then by when each runs next. A row has:

- its name, and a countdown to its next run ("in 2h05m", "now" once due), which counts down while the dialog is open; hover over it for the exact time;
- once, or how often: "Every 30 min", "Cron 0 9 * * 1-5 (Asia/Jerusalem)", "On github events";
- the exact time of the next run, on your clock;
- who made it: this chat, another chat of yours, the agent's main session, or another session (never another person's ids);
- its last error when it failed ("failed 3 times in a row: ...");
- the first line of the message it sends to the agent (or of the system event's text).

There is no cancel button yet: ask the agent, or use the Control UI.

**Which jobs are this chat's** is the Gateway's own rule (`cron.list` with `sessionKey`): a job whose target is `session:<this chat's session>`; a job made in this chat with the target "current", or given this chat's session at creation; and a job made from this chat's conversation. A job aimed at the agent's main session belongs to no chat and is not listed; neither is an isolated job, unless it was given this chat's session or made from this chat's conversation (then it is listed like the others).

**When it reads.** Once per chat when a dialog opens, shared by every dialog and tab on that chat. The Gateway sends a `cron` event when a job is added, changed, removed, starts or finishes; the open dialog reads again then, and only then (no timer). A lost connection counts as a change too. While the Gateway is unreachable the rows stay, marked out of date, and they update when the connection is back (no retries on a timer).

**Several pages, one dialog.** Open WebUI sends an Action's events to every page the same user has open, so a second tab or device receives the dialog's script and its fills too. The dialog therefore opens only on the page whose click asked for it (the composer's Status button sends the page's own id; the native action button sends none, and then every page shows it). Each fill names its dialog and any other page ignores it, the Action follows one ask per dialog (a newer ask ends the one before it without a fill), and a dialog stops asking for good after 30 requests in 10 seconds. Before this, two pages made every `cron` event double the requests, each holding a database session in Open WebUI. Every request the Action receives is logged with its mode (`[status-action] request mode=...`); a dialog's own polls are logged once a minute per mode, with the count of the others. A dialog replaced by a new one tells the Action the old one is closed.

**When it cannot read.** On a Gateway without `cron.list` the section says scheduled automations are unavailable, and when the read fails it shows the error; either way it never says "0". It shows only this chat's jobs, to anyone who can see the chat, owner or not: the Action reads with the Pipe's own Gateway connection, and the chat's session is the filter.

## Sub-agents

The Subagents section lists every child session this chat's runs spawned, ended ones included, newest first, up to 20 ("20 of N" when there are more). A running one's elapsed time counts up while the dialog is open; one that finishes meanwhile shows its end as soon as the Gateway pushes the change, and its last reply once that reaches its transcript (on the claude-cli runtime, just after its run ends). While the chat's own run goes on, including a reply just sent whose run has not started yet, a sub-agent it spawns after the dialog opened shows in it as soon as the Gateway pushes the new child's row, and Context is read again each time the chat's run starts or ends. With none running, the section opens folded and reads the sub-agents' transcripts (their tasks and latest replies) on its first tap:

<img src="../img/status-dialog-folded-light.png" alt="The Status sheet with the activity groups folded and their counts visible" width="320">

If that tap's request fails, for example when a phone loses its connection, the section says so and offers **Retry**.

<img src="../img/status-subagents-retry-light.png" alt="The Subagents section after a tap whose request was dropped: the error, and Retry" width="302">

The Gateway keeps an ended child in its children list for 30 minutes only, so the Pipe keeps a child index: each sub-agent it sees a chat spawn, and each one's last state as the dialog read it. It is one small file, `subagent-children.json` in the bridge state directory, so it survives restarts and redeploys; a chat untouched for 180 days is dropped from it, and each chat keeps its 200 newest children. Children spawned before the index existed are read in once, from one full list, the first time a dialog opens after the upgrade. A child spawned while the Pipe was not running shows while it runs and for 30 minutes after.

A sub-agent spawned with `cleanup: "delete"` loses its session a few seconds after it ends, and the Gateway keeps nothing of it to read. The Pipe records each child's row as the Gateway pushes its end, so it stays listed with its status and times; one that ended while the Pipe was not running is listed as "Ended". Its drawer shows that row and its task, and says its run was removed with its session.

**In-process agents** lists the chat's Claude Code Agent calls, which are not Gateway sessions, as their tool cards show them: running, in the background, returned, cut off or failed. A chat longer than 40 messages shows the calls in its last 40, and says so.

Each row is one line: the sub-agent's spawn label (else the first sentence of its task, cut to 60 characters), its status, and its time, with up to two lines of its latest reply below. A failed one shows its error instead: first what its run reported (the provider's own message when the Gateway passes it on, else the Gateway's error with the HTTP status), then in brackets the Gateway's summary (`lastRunError`). The Gateway picks that summary by the error's class, so on its own it can name another cause, for example "needs a short break" for a provider's 402 billing error. The Pipe reads the run's own error when the Gateway pushes the child's end, while the Gateway still holds it. When the transcript preview ends before the task, the title comes from the sub-agent's own history instead. The whole task is in its drawer. A sub-agent opened in the moment before its task reaches its transcript shows its session key until it does, then its task, in the open dialog.

## Sub-agent drawer

<img src="../img/subagent-drawer-light.png" alt="A running sub-agent's drawer on a phone: its name, status, model and the chat it came from, the head of its task, then its run so far with a tool card opened and the step it is on" width="320">

Select a sub-agent to see its details in a sheet on mobile or a centered dialog on desktop. On a phone, Status stays behind the details and follows the drag. Pull down on the handle, header or content at the top to dismiss just the details. As in Status, a swipe that starts in a scrolled list only scrolls. You can start a pull on a button, row or link without activating it. Code blocks, the selector and expanded scroll boxes keep their own gestures. **Back** returns to Status at the height you left it. Escape or the phone’s Back button closes one layer at a time. The details show the task name, status, model and parent when available. The parent link opens the chat or the parent task. **Show more** expands a long task into its own scrollable box. **Show less** returns to the first two lines.

<img src="../img/demos/status-dialog.gif" alt="The Status dialog opened from the composer, two sub-agents running in it; a click on one opens its drawer with its task and its run so far" width="800">

The run is read-only, oldest step first. Expand a tool call to see its input and output in separate code blocks. Fenced code in messages uses the same blocks. Scroll sideways to read long lines. **Copy code** copies only the text shown in that block. **Truncated** means part of the tool output was omitted. Messages sent during the task appear alongside the sub-agent’s replies. A failed task shows its error. If the session was removed, the drawer explains why its history is unavailable.

An in-process agent opens the same sheet: its task as the message that started it, and its result as the reply.

The drawer reads the sub-agent's whole transcript (`chat.history`). A very long run shows its newest steps and says how many earlier ones are left out, with **Show earlier steps** to read them too. While the sub-agent runs, the drawer refreshes about every 2.5 seconds, adds each new step and shows which step it is on ("Working… (step 3)"); if you scrolled up to read, it leaves you there. Closing it stops the refresh. When the steps show up depends on the runtime the sub-agent runs on:

- **OpenClaw's own runtime:** each step shows as it happens.
- **claude-cli runtime:** its messages and tool calls reach the transcript when its run ends, so while it runs the drawer says so and shows its latest line. A claude-cli sub-agent that is stopped before it ends keeps none of its tool calls, and the drawer says that too.

## Status button in the composer

The Pipe also adds a **Claw** button, with a crab claw, to the composer row of OpenClaw chats, right after the OpenClaw Thinking chip (or at the end of the composer's chips when that chip is off). When the chips leave no room for it, on a narrow phone, it sits at the end of the composer's left-hand buttons instead (after the + button; on Open WebUI 0.13.0, after the integrations button), so it is never scrolled out of sight. It opens the same dialog through the Status Action, so the Action must be installed.

<img src="../img/composer-status-light.png" alt="The Claw button in the composer, a crab claw among its buttons (Open WebUI 0.13.0)" width="374">

Open WebUI has no extension point for the composer, so the button is put into the page by JavaScript. If a future Open WebUI changes the composer and the anchor is not found, the button simply does not appear. It appears as soon as a tab opens an OpenClaw chat.

Turn it off with the Pipe's [`COMPOSER_STATUS_BUTTON`](../configuration.md#composer_status_button) valve. An already open tab keeps the button until you reload it.
