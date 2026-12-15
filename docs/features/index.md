# Features

The complete feature list, grouped by where you meet it. Each entry links to the page and section with the full explanation, the valves that control it, and a screenshot of it (or, for the parts with nothing on screen, the log lines that show them).

Applies to: Pipe, Action

## Markers

Everything here works as soon as the Pipe is installed, except entries marked:

- **needs agent setup:** the integration provides the mechanism, but your agent has to know the convention, see [agent skills](../install/agent-skills.md);
- **separate function:** ships as its own file and installs separately, see [Status button](../install/status-action.md). Push notifications are a separate project, see [push notifications](../install/web-push.md).

## In the chat

- [**Real-time streaming**](./chat.md#streaming): replies appear token by token, not all at once at the end
- [**Status lines in your language**](./chat.md#status-lines-in-your-language): the Pipe's status row and notes in Open WebUI's interface language, Hebrew or English, short enough for a phone
- [**Native tool cards**](./chat.md#tool-cards): tool calls render as Open WebUI's own two-phase cards, expandable to their input and output
- [**Commands and their output**](./chat.md#commands-and-their-output): a command, a read, a search or a web lookup opens as `$ command` and its output in a code block that scrolls, as Open WebUI shows its own coding agents' calls
- [**Sub-agent cards**](./chat.md#sub-agent-cards): a sub-agent the agent starts shows as a card named after it, with the head of its task and whether it started
- [**Failed tools marked**](./chat.md#failed-tools): failed calls are labelled live, and a call that never returns is closed rather than left spinning
- [**Embed your own page in tool-using replies**](./chat.md#embed-your-own-page-in-tool-using-replies): a hook that adds a page you serve to a reply when it makes a matching tool call; the Pipe ships no such page
- [**Maps in the chat**](./map.md) _(needs the `map` Gateway plugin)_: places, a route or a day plan the agent talks about come with an interactive map in the reply, a numbered stops list with copy-coordinates buttons, and a drawing that stays when there is no WebGL or no network; it is still there after a reload
- [**Take-over link**](./chat.md#a-link-to-take-over-from-the-agent): when the agent hands you a page to do a step yourself (a login, a CAPTCHA) and waits, the reply gets a Take control link that opens it in a new tab
- [**Questions as cards**](./questions.md) _(needs agent setup)_: agent questions become Open WebUI's question cards (text, yes/no, single choice, multi-select by number), a masked dialog for a secret, and survive a reload
- [**Plugin approvals in the chat**](./questions.md#plugin-approvals): a tool call a plugin holds for approval, in an owner's chat, asks you in the question card with the decisions the plugin allows (Deny, Allow once, Always allow), instead of failing with "no approval route"; guests' chats and channel threads are denied at once, sub-agents are not asked
- [**Thinking level**](./chat.md#thinking-level): Open WebUI's Reasoning Effort per chat, or your own default, clamped to the levels the model supports
- [**The model's thinking**](./chat.md#the-models-thinking): when the model thinks before it answers, the reply shows Open WebUI's collapsed "Thought for N seconds" block above the answer, in every user's chat while [`SHOW_THINKING`](../configuration.md#show_thinking) is on, except in a channel's shared thread _(needs the Gateway to send the text: [claude-cli needs a flag](./chat.md#the-models-thinking))_
- [**Images and files from the agent**](./chat.md#images-and-files-from-the-agent) _(needs agent setup)_: `MEDIA:` files, and images an agent's own image tool made, are uploaded to the Open WebUI Files API and attached natively
- [**Image input**](./chat.md#images-you-attach): images you attach are forwarded to the agent
- [**Voice calls**](./chat.md#voice-calls): a message you speak in Open WebUI's voice mode reaches the agent with a note that the reply will be read aloud, so it answers in short spoken sentences without markup
- [**Composer toggles**](./chat.md#what-the-composer-toggles-do): Open WebUI's web search, code interpreter, tools and integrations toggles do not reach the agent, which uses only the tools your Gateway gives it
- [**Slash commands in the / menu**](./chat.md#slash-commands-as-prompts): the Gateway's slash commands as prompts in Open WebUI's `/` menu, kept in sync, without touching your own prompts
- [**Usage and goal line**](./chat.md#usage-and-goal-line): under a reply, context and rate limits in owner users' chats, and the goal when the session has one
- [**Context compaction marked**](./chat.md#context-compaction): when the Gateway compacts the session mid-reply, the reply shows a collapsed "Context compacted" block where it happened
- [**Chat titles**](./chat.md#chat-titles): chats name themselves, on a separate agent so it never queues behind your conversation
- [**Push notifications**](../install/web-push.md) _(separate project, [open-webui-pwa-push](https://github.com/Eliav2/open-webui-pwa-push))_: a notification on your phone or computer when a reply finishes, agent turns included, with the chat's title only, not while you are looking at that chat

## Sessions and models

- [**Persistent sessions**](./sessions-and-models.md#one-session-per-chat): one stable OpenClaw session per Open WebUI chat, so the agent remembers context across messages
- [**Edit, Regenerate, Fork and Clone**](./sessions-and-models.md#edit-regenerate-fork-and-clone): when you edit, regenerate, switch branches or delete messages, the agent is told what the chat no longer shows; a forked or cloned chat starts with the copied messages
- [**Several models side by side**](./sessions-and-models.md#several-models-side-by-side): each OpenClaw model you send one message to answers in its own session, on its own model, and going on after you pick a reply continues in the right one
- [**Model picker**](./sessions-and-models.md#model-picker): one entry per model your Gateway knows, discovered with `models.list`
- [**Picker size cap**](./sessions-and-models.md#picker-size-cap): keeps the picker from flooding with every model the Gateway knows
- [**Owner users**](./owner-users.md): only the users you list act with the Gateway owner's rights

## In channels

- [**Threads in channels**](./channels.md#a-mention-opens-a-thread): a mention in an Open WebUI channel gets its answer in a thread, one session shared by everyone in it, with what was said before the mention
- [**Following a thread**](./channels.md#following-the-thread): the agent answers a message in its thread that is meant for it without a new mention, and stays out of the rest
- [**Owner commands in a thread**](./channels.md#commands-from-an-owner): a `/think`, `/compact`, `/stop`, `/help` or `/model <name>` from an owner in a followed thread goes to the Gateway as typed, with no relevance question, and its reply is posted in the thread; any other command (such as `/status`, whose reply would show private details to the thread) is an ordinary message

## Status

- [**Status dialog**](./status.md#the-status-dialog) _(separate function)_: context, rate limits, background work and sub-agents, fetched live on demand, each section on its own, from the message toolbar or the composer
- [**Compact from the dialog**](./status.md#compact): run `/compact` on the session and watch the numbers change
- [**Sub-agent drawer**](./status.md#sub-agent-drawer): each sub-agent's run as a read-only chat, its tool calls as cards, growing while it runs
- [**Backend diagnostics**](../troubleshooting.md): prefixed logs for every reply, save decision and tool call

## Replies the agent starts

- [**Cron jobs and `sessions_send`**](./agent-turns.md#where-these-replies-come-from): a reply the agent starts lands in your chat as a normal reply, live, with tool cards, and no message from you
- [**Messages from another session**](./agent-turns.md#messages-from-another-session): the message another session sent with `sessions_send` shows above its reply as a row you can open, with a link to the sending chat for owners
- [**Sub-agent results**](./agent-turns.md#sub-agent-results): a finished sub-agent's result reaches the chat through its parent's reply, or as a Sub-agent card when the parent stays silent
- [**Open tabs update live**](./agent-turns.md#what-you-see): the reply appears in an open tab without a reload, and Stop works on it; a message sent from a tab that missed it goes after it, never into a second branch
- [**`chat.finished` for every reply**](./agent-turns.md#telling-other-functions-a-reply-finished): the Pipe can publish Open WebUI's `chat.finished` event when an OpenClaw reply is saved (not for a stopped reply or one that is only the Pipe's note), agent turns included, for push notifiers, webhooks and notification targets

## Reliability

- [**Persistent connection**](./reliability.md#persistent-connection): one shared WebSocket, reconnecting on its own with backoff
- [**Messages kept while the Gateway is down**](./reliability.md#messages-kept-while-the-gateway-is-down): a message sent while the Gateway is down waits in the chat ("Waiting for the gateway…") and is delivered, in order and once, with the time you sent it, when the Gateway is back, also across an Open WebUI restart
- [**Messages while the agent works**](./reliability.md#messages-sent-while-the-agent-works): a message you send mid-run is in the chat at once, with no queue to click, and gets a real reply once the current work is done; several waiting messages are answered together, in one turn
- [**Reload and restart safety**](./reliability.md#reload-mid-reply): reload mid-reply and the partial answer is still there; a restart of [Open WebUI](./reliability.md#open-webui-restarts) or [the Gateway](./reliability.md#gateway-restarts) mid-reply continues the same reply
- [**No split replies**](./reliability.md#a-reply-that-ends-before-its-run): a reply whose stream ends early is finished in place, rebuilt from the run's transcript, instead of leaving its tail in a second message
- [**Recovery from lost events**](./reliability.md#lost-events): lost events are filled in from the Gateway's transcript, and silence is never mistaken for the end
- [**Stop that actually stops**](./reliability.md#stop): aborts the run and kills the tool that is still running
- [**Send now keeps the run**](./reliability.md#send-now): Send now continues the running reply and then answers your message, instead of killing it
- [**Clean redeploys**](./reliability.md#redeploys): each Pipe copy keeps its own connection, and a redeploy never leaves a duplicate connection writing every message twice
- [**Background tasks skipped**](./reliability.md#open-webui-background-tasks): Open WebUI's own title, tag, follow-up, emoji and autocomplete calls never reach your agent
- [**Continue Response handled**](./reliability.md#continue-response): Open WebUI's Continue button leaves a finished reply as it was and says why, instead of sending the agent its own reply
- [**Actionable errors**](../troubleshooting.md): failures name the valve, the config key and the command that fixes them

## Setup

- [**Ed25519 device auth**](../install/pairing.md): challenge/response handshake, with a device identity that survives restarts and reinstalls
- [**Installer**](../install/installer.md): wizard, in-place updates that keep your valves, backups, healthcheck
- [**Valves**](../configuration.md): everything configurable from the Open WebUI admin UI, no file access and no restart

## Two functions

| File | Open WebUI type | Purpose |
| --- | --- | --- |
| [`openclaw_pipe.py`](../../openclaw_pipe.py) | [Pipe](https://docs.openwebui.com/features/extensibility/plugin/functions/pipe) (manifold) | The chat integration: almost everything above |
| [`openclaw_status_action.py`](../../openclaw_status_action.py) | [Action](https://docs.openwebui.com/features/extensibility/plugin/functions/action) | The toolbar button (a crab claw) and the dialog, titled Claw; reuses the Pipe's live connection and device identity, so there is no second pairing |

Both are generated from the same `src/openclaw_pipe_pkg/` source fragments. Contributing: [Development](../development.md).
