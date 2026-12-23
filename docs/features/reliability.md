# Reliability

What keeps a reply whole when things go wrong: one self-healing connection, messages that queue instead of colliding, replies that survive a reload or a restart of either side, a Stop that really stops, and redeploys that leave nothing behind.

Applies to: Pipe
Valves: `GATEWAY_URL`, `GATEWAY_TOKEN`, `STATE_DIR`, `SEND_STOP_ON_CANCEL`, `INTERRUPT_GRACE_SECONDS`

## Persistent connection

One WebSocket connection to the Gateway is shared by every chat, rather than one per message.

It reconnects on its own with exponential backoff, from 1 second up to 30, so a Gateway restart needs nothing from you. A message sent while it waits out a backoff does not wait for the next attempt: the Pipe tries at once and sends the message on that connection. If the Gateway is still down (it refuses the connection, as during a restart), the message waits for it, trying again every second, up to 2 minutes, and then gets its reply; past that, the message is [kept in the chat](#messages-kept-while-the-gateway-is-down) until the Gateway is back. A Gateway that is up but still starting (OpenClaw 2026.10.5 and later refuse connections until their startup sidecars run, then runs until the agent's database is inspected and prepared, for some seconds after a restart) is waited for: the Pipe connects and sends again after the wait each refusal names, up to 5 minutes, and the message gets its reply. Any other refusal the Gateway marks as retryable is sent again too, for up to 30 seconds, and so are two refusals OpenClaw 2026.11.5 and later give in the first moments after a restart without marking them retryable, though they say to retry: a request whose session changed under it, and one refused because the session's access facts are not readable yet. A message sent while the Gateway restarts is retried instead of failing. OpenClaw 2026.10.5 can also take a message right after a restart and then drop it, when another write lands on its database at that moment (`Pending input authority changed before publication`); its key is spent then, so the Pipe sends the message once more under a new key and it gets its reply. A second such refusal shows the error. A message already queued behind a running reply when the socket drops keeps waiting: while the Pipe cannot ask the Gateway whether that run is still going, it treats it as still going, and sends the message once it has reconnected and the run has finished. The Gateway sends a keepalive tick (every 30 seconds by default); a socket that sends no frame for two tick intervals is treated as dead and reconnected, rather than waited on forever.

The Pipe's log while the Gateway restarts (an excerpt):

```text
[openclaw-pipe] WS disconnected -- reconnecting... (sent none, received 1012 'service restart')
[openclaw-pipe]   reconnect in 1s (attempt 1)
[openclaw-pipe] Connecting to ws://localhost:18789
[openclaw-pipe]   reconnect failed: Could not connect to the OpenClaw Gateway at localhost:18789 (ConnectionRefusedError: [Errno 111] Connection refused). Is the Gateway running, and is the GATEWAY_URL valve pointing at it?
[openclaw-pipe]   reconnect in 2s (attempt 2)
[openclaw-pipe] Connecting to ws://localhost:18789
[openclaw-pipe]   reconnect failed: Could not connect to the OpenClaw Gateway at localhost:18789 (ConnectionRefusedError: [Errno 111] Connection refused). Is the Gateway running, and is the GATEWAY_URL valve pointing at it?
[openclaw-pipe]   reconnect in 4s (attempt 3)
[openclaw-pipe] Connecting to ws://localhost:18789
[openclaw-pipe]   Gateway restarted (bootId 9b526b46 -> 6dafeee8)
[openclaw-pipe] Connected to Gateway (persistent) [epoch 2]
```

Valves: [`GATEWAY_URL`](../configuration.md#gateway_url), [`GATEWAY_TOKEN`](../configuration.md#gateway_token). The full message path is in [Architecture](../architecture.md).

## Messages kept while the Gateway is down

A message sent while the Gateway is down is not lost, and you do not have to notice and send it again. After the 2 minutes the Pipe waits for a reconnect (see [Persistent connection](#persistent-connection)), the message is kept in the chat: its reply shows "Waiting for the gateway…" (in Hebrew, "אין חיבור כרגע, ממתין…", when Open WebUI is set to Hebrew; see [Status lines in your language](./chat.md#status-lines-in-your-language)) instead of an error. Once the Gateway is back, the message goes to the agent as you sent it, and the answer, tool cards included, streams into that same reply. The reply starts with the time you sent it (the message's own time in Open WebUI, or the `sent_at` a client sends in the request metadata, in seconds or milliseconds), and the agent is told the message is late and when you wrote it, so "do it now" is read at the time you meant.

Messages you send meanwhile in the same chat go behind it, at once, and reach the agent in the order you sent them, each once: a message is sent when the run of the one before it has ended, so each gets its own reply. A message that cannot wait, because waiting would not help (a wrong token, a refused device), still shows its error. A message that went together with others as one send, a channel mention and an Open WebUI background task are not kept.

Nothing of the Pipe's own holds the message: it stays in the chat, whose reply carries `meta.delivery` (`pending`, `sending`, `delivered`) and what the Pipe needs to send it again, and the chat's `meta.openclaw_pending` lists the waiting message ids in order. One background task per Open WebUI process (started once however often the Function is reloaded or updated) sends the first of each chat's list when the Gateway answers, trying again with a growing pause while it does not. The state is in Open WebUI's database, so a restart of Open WebUI or a redeploy while a message waits loses nothing: the first model listing after the start finds it. A message is claimed before it is sent, so two processes cannot send it twice: a claim is taken over only when its process is gone (looked up as the turn writers' are, on this host) or after 5 minutes (another host's process cannot be looked up). A send that reached the Gateway but was not recorded is sent again under its first idempotency key, which the Gateway answers with the run it already has. If Open WebUI stops between keeping a message and arming its reply, the first start after it arms the message again.

Stop does not take a waiting reply back in this version: Open WebUI keeps the stored copy of a message that is not done, so the page's Stop does not reach it. Delete the message to cancel it.

A waiting reply is not an orphan: the [orphaned reply sweep](#open-webui-restarts) leaves it to that task.

## Messages sent while the agent works

With [`AUTO_SEND_WHILE_RUNNING`](../configuration.md#auto_send_while_running) on (the default), keep **Enable Message Queue** on and send your follow-up normally. In a saved OpenClaw chat it goes straight to the Pipe as a new message. No second click is needed. The Gateway can steer a matching active run; Claude CLI takes the message at its next opportunity. For the embedded runtime, the Pipe waits for a running shell command’s result before steering, so its card keeps the output. A sent message does not by itself mean the model has read it.

**Saved queue mode (valve off).**

On Open WebUI releases with the saved queue API (tested on 0.14.0 and 0.14.3), with **Settings > Interface > Enable Message Queue** on in a saved chat, send text normally. No second click is needed. Open WebUI saves it in the queue. The Pipe reads pending text in order, sends it to the active run, and waits for confirmation naming that run. The first reply stays above your message. The agent continues under your message, without a second request to the model. Several messages read together appear as one message separated by blank lines.

Attachments, commands and pending approvals stay with Open WebUI. A chat without a matching local running reply also keeps its native queue. On servers with several server processes, a save in a different process may not notify the active reply; Open WebUI answers pending messages after the run. Temporary chats, releases without the saved queue API and chats with the queue disabled keep their native controls. [Send now](#send-now) is not a shortcut for steering.

When Claude CLI starts, the Pipe leaves your message in the queue until it sees a tool, thinking or answer event from that run. If the run ends first, Open WebUI handles the pending message.

The Pipe listens to the saved-message hook and checks the queue once at reply start. There is no browser script for steering. If the Gateway cannot confirm an input after dispatch, the Pipe does not submit it again automatically. Check the transcript before resending.

<img src="../img/message-sent-mid-run-light.png" alt="The queued follow-up above the composer while a command runs" width="320">

If you switch branches while the agent is reading your message, its answer stays on the original branch. A late answer is saved together with the message it answers. If saving fails, the Pipe retries the local write once, without sending your message again. **Delivered. Reply save failed.** means the agent received the message but the reply could not be saved.

## Reload mid-reply

Reload the page mid-reply, or open the chat on another device, and you see the answer so far instead of an empty reply. Open WebUI keeps the in-progress reply itself and shows it on reload.

<img src="../img/demos/reload-mid-reply.gif" alt="A note being written, the page reloaded part-way through, and the same reply back with the answer so far, still growing" width="800">

If your tab or socket dies mid-stream, the reply still finishes and is saved: Open WebUI runs and saves it on the server, not in the tab.

The device identity and token persist in `STATE_DIR`, so restarting Open WebUI or reloading the function never asks you to pair again. If `STATE_DIR` is not writable, the Pipe falls back to `/tmp/openclaw-bridge` and logs `STATE_DIR unavailable` loudly rather than failing. Details and the fix: [Device pairing](../install/pairing.md).

How Open WebUI keeps a message mid-run: [Rehydration](../rehydration-persistence.md).

Valve: [`STATE_DIR`](../configuration.md#state_dir), default `/data/openclaw-bridge`.

## Open WebUI restarts

Restarting or shutting down Open WebUI does not stop your agent. The run keeps going on the Gateway, and nothing is aborted. When Open WebUI is back, the Pipe finds the replies that were left unfinished:

- **Run still going:** the reply is picked up and streamed to the end in the same message.
- **Run ended while Open WebUI was down:** the reply is written from the run's transcript. A reply you stopped stays as it was: what you stopped is what it shows. Only a run that ended after Open WebUI's last finished reply counts as ended while it was down; a scheduled result written then keeps the time it was committed.
- **A message sent while Open WebUI was starting:** its reply is left to that message's own request, which answers it. Only a reply whose request was lost is finished by the Pipe.

## Gateway restarts

A Gateway restart in the middle of a reply does not cut it short. The reply continues in the same message, with no new message from you, and only one side continues it:

- **The Gateway recovers the run** after a crash or a planned restart, because the run is still marked running (OpenClaw 2026.10 marks it interrupted a few seconds after it starts; the Pipe keeps the message open until then). The Pipe follows the recovery run into the same message. From OpenClaw 2026.11.10 the Gateway resumes a run a restart or crash cut by an input it hides from the transcript, so the resumed run has no user message of its own; the Pipe takes the run that starts with none, after a restart, for the continuation of the reply it kept open. OpenClaw 2026.11.5 to 2026.11.9 recovered nothing after a crash: the reply ended with a note that the Gateway did not continue it.
- **The Pipe resumes the run** when the Gateway will not: the run's process was killed from outside (it exited with code 143 or 137, or a signal, as in a container stop), or the Gateway was shut down rather than restarted. From OpenClaw 2026.12.6 the Gateway refuses to resume a reply from Open WebUI after a restart or crash ("I did not run your saved work. The original requester's sign-in was not saved"), and says so only in its own log: when no recovery run has started 90 seconds after the reconnect, the Pipe resumes the reply itself, as a new send with your current permissions.

On a resume, the agent is told what you can already see and what you asked, so it continues rather than starting over, and your original message is never sent twice. No resume is sent into a session that is busy with another run. Only the session's last run is resumed: if another run started and was killed after yours, yours ends with a cut-off note and only that later one is resumed.

Resumes are capped at 3 per reply. Past that, the reply is finished with what it has and a note: "_(This reply was cut off: the run was interrupted again after 3 attempts to continue it.)_".

## The model account's usage limit

When the agent's model account has used up its usage window (Claude's "You've hit your session limit · resets 2:10pm"), OpenClaw ends the run with that error and does not wait for the reset. The Pipe does not show the error. The reply says it will go on by itself, "_(Out of model budget until 14:10. I'll continue on my own then.)_" (in Hebrew: "_(נגמר התקציב עד 14:10, אמשיך לבד.)_"), and 90 seconds after the reset the answer comes into that same message, with no new message from you. The time is the one the error names, in its time zone.

- **One message per chat.** When you send another message while the limit lasts, it is parked too and only the latest one is answered after the reset; the earlier reply keeps its note.
- **Sending again after the reset** answers you as usual, and the parked reply is left as it is: a parked reply goes on only if nothing happened in the chat since. It is skipped when the chat has a newer message of yours, when the reply was regenerated or edited, or when the reply or the chat was deleted.
- **Order.** Replies parked in several chats go on in the order they failed, the owner's (an admin's) first.
- **Hitting the limit again** parks the reply once more, until the next reset.
- **No reset time in the error:** it is tried again every hour, for up to 5 hours.

Parked replies are kept in the Pipe's state directory (`limit-parked.json`), so a restart of Open WebUI in the meantime loses none. This covers chats in Open WebUI, including messages the agent's own scripts send into a chat. Telegram, WhatsApp and scheduled jobs are not covered.

## A reply that ends before its run

Sometimes the reply's request ends while the run is still going: Open WebUI closed the stream, the request was torn down, or a restart was detected. The reply is not left short, and the rest does not show up in a second message. The Pipe has been following the same run on its persistent connection all along, so it keeps streaming text and tool cards into the same message until the run ends. Then it rebuilds the message from the run's transcript (`chat.history`), so it ends exactly as an uninterrupted reply would have. Images from `MEDIA:` lines and questions still work on this path.

This needs the Open WebUI message id, which a normal chat always has. It is always on.

## Lost events

If events are lost on the way (a dropped frame, a socket gap), the reply is rebuilt from the Gateway's own transcript (`chat.history`), which holds each message whole: text and tool cards lost in the middle are put back where they belong, and a run that ended while its final event was lost is closed from its settled session row. A reply with no Open WebUI message (an API request) keeps streaming instead, and what the gap lost there stays lost.

What the Pipe logs when the Gateway socket drops mid-reply (an excerpt):

```text
[openclaw-pipe] WS disconnected -- reconnecting... (sent none, received none)
[openclaw-pipe]   marked an event gap in 1 run queue(s)
```

Silence is never treated as the end of a reply. A long tool call or a long stretch of silent reasoning is waited on; the reply ends only on the run's own end, its settled session row, or a restart.

There is no timer and no event count: thousands of tool calls before the first word keep the reply open too. When a run ends without text, the reason comes from its real final state, so you see **Stopped.** (also for a stop from another surface, such as the Control UI or Telegram), **The response timed out.** Please try again. (also when the Gateway stops a run at its deadline), **The response failed.** Please try again., or the run's error, rather than a generic timeout. A reply whose run ended with no final event reached says **The reply didn't finish.** when its row has no error. A reply you stop in Open WebUI after it showed text keeps its "Stopped" status line; one stopped before any text says **Stopped.** in its text instead ([Stop](#stop)). A queued message does not stop the active run.  A run that ended because it waits for its sub-agents (`sessions_yield`) says so instead, and their answer follows as the next reply ([Sub-agent results](./agent-turns.md#sub-agent-results)). With no reason at all, the reply says "_(This turn produced no reply text.)_".

Always on.

## Stop

Pressing Stop in Open WebUI cancels the Pipe's reply. The Pipe first saves the partial answer, so what you already saw is not lost, then sends the Gateway a `chat.abort` for the run. Abort alone only ends the stream: a tool the agent started keeps running on the Gateway unless something also tells the agent to stop.

<img src="../img/demos/stop.gif" alt="Stop clicked while the test suite runs: the run ends and the running card is closed, not left spinning" width="800">

That is what `/stop` is for. With `SEND_STOP_ON_CANCEL` on (the default), the Pipe sends it right after the abort, so a long shell command or browser action is killed instead of running on against a chat nobody is watching.

The run's remaining output is never added to the stopped message later, and never posted as a message of its own. A reply stopped before it said anything is saved as "**Stopped.**" (in your [interface language](./chat.md#status-lines-in-your-language)) after its tool cards, so a reload and the chat show what happened instead of an empty bubble. That text says it, so its "Stopped" status line goes, and the reply says it once. A stopped reply's tool cards read as a finished reply's, with the same headers in your language: Open WebUI marks a card that was still open when you stopped `incomplete` and shows such a card, or a group with one, by the tool's name, so after its save the Pipe closes them, a call that never got its result saying "Stopped".

If the Pipe has already sent a queued message and is waiting for confirmation, Stop and Send now abort only the original run by ID. A session-wide `/stop` could cancel the queued message too. The Pipe waits for evidence of delivery instead of sending it again.

Valve: [`SEND_STOP_ON_CANCEL`](../configuration.md#send_stop_on_cancel) (on).

For API clients that provide neither a request ID nor an event callback, [`INTERRUPT_GRACE_SECONDS`](../configuration.md#interrupt_grace_seconds) sets how long a follow-up can take over after a disconnect. It does not delay Open WebUI's Stop or Send now.

## Send now

The arrow is Open WebUI's own **Send now**: it cancels the running reply and answers messages still pending. **Stop** also cancels the active reply. Neither action is intercepted. To add an instruction without stopping, send it with the message queue enabled and leave the arrow alone.

<img src="../img/send-now-light.png" alt="Open WebUI marks the running reply stopped after Send now" width="320">

## Redeploys

Open WebUI's function loader runs every redeploy as a brand-new Python module, with no teardown hook for the old one. Left alone, the previous deploy's Gateway connection would live on: still receiving events, and able to write every message into your chat a second time next to the new one.

The Pipe stores its live connection on Open WebUI's own socket module, which a redeploy never reloads, instead of in a module variable that resets each time. The next deploy finds it (and any other connection an older load of the same function left running), retires it with a short timeout, and only then opens its own. Redeploys clean up after themselves with no container restart. A reply that was streaming during the redeploy is finished by the retired connection, and a message that was queued behind a running reply is still sent by it once that reply ends; the retired connection closes after both are done. A retired connection from a build older than the device names would reconnect without a name if its socket dropped, which wipes the name the Gateway stored for the shared device, so the next deploy pins such a connection shut: it keeps reading its open socket until its runs are done, then closes it with a normal close frame. It takes no new work and never connects again. If the socket drops first, the replies still reading it end with what they showed and the new connection writes the rest of their runs into the same message. Until then the new connection leaves that reply alone, so it is written once. If the reply ends before its run does, the new connection writes the rest of the run into the same message. The same pattern reaps the fallback media file server on its port, so a redeploy never leaves two processes fighting over it.

Always on.

## Open WebUI background tasks

Open WebUI quietly calls the selected model for chores: a title after the first exchange, tags, a follow-up suggestion, an emoji, autocomplete as you type, a search query for its built-in search, an image prompt, tool selection, and, with its context compaction turned on, a summary of a long chat. Each call reaches the Pipe tagged with its task name: `title_generation`, `tags_generation`, `follow_up_generation`, `emoji_generation`, `autocomplete_generation`, `query_generation`, `image_prompt_generation`, `function_calling`, `context_compaction`.

In the log:

```text
[openclaw-pipe] Skipping OWUI background task: follow_up_generation
```

The Pipe checks that tag before anything else: a match is logged and the Pipe returns at once, so none of these ever reaches your agent. Unhandled, each would be an extra run in your real session: wasted tokens, a title prompt in the agent's context, and confusing entries in its history. Open WebUI falls back on its own for an empty answer to each of these. A compaction summary would otherwise be a full agent run on the whole chat before your message is sent, and it is never needed: OpenClaw keeps and compacts the session's history itself, and the Pipe never sends it Open WebUI's whole history. "Merge Responses" is not skipped, since its only output is the answer itself.

This is separate from the Pipe's own [chat titles](./chat.md#chat-titles), which run on a dedicated agent instead.

Always on, not configurable.

## Continue Response

Open WebUI's Continue Response button (▷ under the last reply) asks the model to extend that reply in place. An OpenClaw run cannot be continued once it has ended, so the Pipe sends nothing to the agent and adds nothing to the reply: the reply stays as it was, and a toast says Continue isn't supported. To get more, send a message.

In the log:

```text
[openclaw-pipe] Continue Response: the reply is complete, nothing sent to the agent
```

Without this, the agent was sent its own reply as if you had written it, and its answer was glued onto the end of the reply.

## Errors and logs

Errors name the valve, the config key or the command that fixes them, and every reply logs to the Open WebUI backend log with an `[openclaw-pipe]` prefix. Both are covered in [Troubleshooting](../troubleshooting.md).
