# Replies from the agent

A reply the agent starts without a message from you (a cron job, another session's `sessions_send`, a finished sub-agent's result) appears in your chat as a normal reply, live, with its tool cards. It sits at the end of the chat like any other reply, with no label on it. A reply to another session's `sessions_send` has the message that session sent above it, as a row you can open: see [Messages from another session](#messages-from-another-session).

Applies to: Pipe
Valves: `PUBLISH_CHAT_FINISHED`

## What you see

<img src="../img/agent-turn-light.png" alt="A reply a cron job wrote into the chat, with no user message above it" width="320">

When a run starts on a chat's session that you did not start from Open WebUI, the Pipe adds an assistant message at the end of that chat and streams the run into it, exactly as it streams your own replies: text token by token, tool cards that spin and complete, failed tools marked.

- **Tab open on the chat:** the message appears without a reload and the view moves to it. Open WebUI shows the chat as generating, and its Stop button works on it: Stop ends the message and stops the run. The run is stopped by its id (`sessions.abort`), so messages queued behind it stay; on OpenClaw 2026.9, where that finds no automation run, its task is cancelled instead.
- **Tab that opens the chat just as the reply starts:** it shows the reply too, also while it runs. Open WebUI can drop a message that arrives while the page is still loading the chat; the Pipe asks each tab on the chat whether it shows the reply once it has loaded, and sends the reply as it stands to a tab that does not. When the run ends, the finished reply goes to every open tab once more.
- **Tab open on another chat, or no tab at all:** the message is written to the chat anyway. Open it later and you see the finished reply, or the reply so far if the run is still going. Open WebUI's toast and notification for a reply finishing in another chat come for real replies only: a reply that is only the Pipe's own note (a message that went with your next one, or was not sent) ends quietly.
- **When the run fails,** the message ends with the run's error.
- **When the run ends,** the message is rebuilt from the run's own transcript (`chat.history`), so text or tool cards lost on the way are filled in. Anything the transcript lacks keeps what streamed.

The message appears with the run's first tool call or first real text. A run that only answers with a silent sentinel (`NO_REPLY`, `ANNOUNCE_SKIP`) gets no message; one that ran tools first keeps its tool cards, with no text. A run the Gateway sent into a reply that was still working (a background command's completion, taken in mid-turn) and that shows no text or tool call of its own gets no message either: its answer is in that reply. One that does show something keeps it in a message of its own.

Two such replies in a row chain one after the other in the order they started. They never become 1/2 and 2/2 variants of one message.

A message you send from a tab that has not shown such a reply yet (a phone in the background misses it until you look) goes after that reply too, not beside it: the tab loads the chat again and shows the reply, then your message, on one branch. The agent is not told you switched branch. This holds for a message another session sent and for any reply the agent started; a message you edit still makes a branch of its own.

The design behind this is in [Agent turns](../design/agent-turns.md).

## Where these replies come from

| Source | In the chat |
| --- | --- |
| A cron job that runs in this chat's session | a reply, live |
| Another session's `sessions_send` into this chat's session | the message it sent, as a row (owners' chats), then a reply, live |
| A sub-agent that finishes while its parent is idle | the parent's reply to the result, live |
| A sub-agent the parent waited for with `sessions_yield` (OpenClaw 2026.11.5+) | the parent's answer, as the next reply, live |
| A sub-agent that finishes while its parent is still running | part of the running reply |
| A command the agent left running in the background that ends | the agent's reply to its result, live, finished when that run ends |
| A Gateway restart recovery of an interrupted reply | continues that same reply |
| A heartbeat run | nothing |
| Any run on the session of a chat you deleted in Open WebUI | nothing: the chat stays deleted |

Heartbeats never get a message: the Gateway hides heartbeat output itself, and heartbeat tool cards in your chat would be noise. A cron job running in an isolated session never reaches the chat either, since it does not run on the chat's session.

## Messages from another session

When another session sends this chat's session a message with `sessions_send` (another chat's agent, a Telegram DM, the agent's main session), the message it sent appears above the reply, as Open WebUI's own message row: folded to one line with its title and first words. Click it to read the whole message.

<img src="../img/inter-session-row-light.png" alt="A folded row titled with the sending chat's name above the reply; opened, it shows the message it sent and an Open thread button" width="320">

- **The title says who sent it:**
  - The sending chat's own title, when it is another Open WebUI chat of yours (with any agent). **Open thread** opens that chat.
  - The channel's name, such as "Telegram", for a session on a channel.
  - "Another session" otherwise.
- **Only owners get the row.** In a chat of a user not listed in [`OWNER_USERS`](../configuration.md#owner_users), and in every chat when `OWNER_USERS` is empty, the reply shows alone, as before: nothing tells that chat another session sent it a message.
- **The row is part of the chat:** it is saved with the reply, shows in every open tab as it arrives, and stays after a reload. The agent's own transcript already has the message; the row is never sent to it again.
- **Regenerate** on such a reply sends nothing: the message came from another session, so the new reply says to send a message to ask again.
- **Not a row:** a cron job's prompt and a sub-agent's result keep their own way of showing (below). A reply whose message the Pipe cannot read from the Gateway has no row, as before.
- **Needs Open WebUI 0.13.5,** the first release with these rows. On an older one the reply shows alone, as before ([versions](../versions.md#what-each-feature-needs)).

The design behind this is in [Inter-session row](../design/inter-session-row.md).

## Sub-agent results

A sub-agent's own session is not a chat, so nothing is written for it directly. Its result reaches the chat through the parent:

<img src="../img/subagent-result-light.png" alt="The parent's first reply, then its reply to the sub-agent's result, with no message from you in between" width="320">

- **Parent idle:** the Gateway hands the result to the parent as a new run. That run is an ordinary reply in the chat, and it usually quotes or summarises the result.
- **Parent waits for it** (`sessions_yield`): from OpenClaw 2026.11.5 the wait ends the parent's run. Its reply ends with the line the agent gave for the wait (such as "Waiting for its result."), or "_(Waiting for the sub-agents: their answer comes in the next reply.)_" when it gave none. The parent's answer, once the sub-agents finish, is the next reply, with its tool cards left in the first one. On claude-cli that answer is kept whole, not replaced by Claude Code's "No response requested." placeholder for the turn the wait ended. On earlier OpenClaw versions the wait keeps the run going, and the answer is part of the same reply.
- **Parent still running:** the result is steered into the running parent run, and shows up in the reply you are already watching. That includes the parent's answer to an earlier sub-agent's result: when two sub-agents finish together, both answers stay in that one reply, a blank line apart.
- **Parent answers with silence** (`NO_REPLY`): you still get the result, as one **Sub-agent** card labelled with the name the parent gave it when it spawned it, or the first sentence of its task. Expand the card to read the result. On OpenClaw 2026.10 the Gateway counts that silence as a failed reply: the card carries its error ("Agent couldn't generate a response") below it, and the Gateway retries the delivery later. A retry adds no second card; one the parent answers aloud is a reply of its own.

To watch a sub-agent while it works, open it from the [Status dialog](./status.md#sub-agents).

## Stop, Send now and new messages

- **Stop** aborts the run and finishes the message with what it has.
- **Send now** (or Enter while the reply runs, with Open WebUI's message queue off) keeps the run going in the same message; your message is steered into it (2026.10.10+) or runs right after it.
- **A message you send while it streams** follows your message queue setting by default. To send it at once, enable [`AUTO_SEND_WHILE_RUNNING`](../configuration.md#auto_send_while_running). On OpenClaw 2026.10.10 and later the agent reads it at its next step and answers it under your message ([steering](./reliability.md#messages-sent-while-the-agent-works)); on older Gateways, or with images attached, the Pipe waits for the run to finish and then sends it as its own reply.

<img src="../img/demos/send-now.gif" alt="On a Gateway before OpenClaw 2026.10.10: a second message sent while a reply runs waits in Open WebUI's queue; Send now posts it at once, marked queued until the first reply finishes, and then it gets its own reply" width="800">

## Images, files and questions

A `MEDIA:` line in such a reply becomes an attached image or file, as in [your own replies](./chat.md#images-and-files-from-the-agent). The upload is stored as the chat owner's, as in your own replies, so it opens for the person whose chat it is. The same holds when a background task finishes and the agent answers it: an image the Gateway delivered to the chat for the task (an `image_generate` that completes later) is in that reply, with every part of the agent's text, the text it wrote before a tool call and the final text after it.

A reply that ends with a question asks it as a [question card](./questions.md#questions-in-replies-the-agent-starts) on the tab viewing the chat. With no such tab, the question stays as text.

## Telling other functions a reply finished

Open WebUI publishes a `chat.finished` event when a chat request ends. Event functions (for example a push notifier), event webhooks and notification targets act on it. For an OpenClaw reply that event can be wrong: a reply the agent starts has no request, so it never fires, and a reply that outlives its request (after a Gateway restart or lost events) fires it before the reply is done.

With [`PUBLISH_CHAT_FINISHED`](../configuration.md#publish_chat_finished) on, the Pipe publishes its own `chat.finished` once each reply is saved: a reply that ended in its request after Open WebUI's save, and every other reply after its last save. A stopped reply, one whose save failed, a reply that is only the Pipe's own note ("sent together with your next one"), and a reply in a temporary chat (Open WebUI doesn't save those) publish nothing. Each reply is published once, even when several paths finish it: the Pipe claims it in Open WebUI's Redis when Open WebUI has one (as it must when it runs more than one process), otherwise in the memory of its one process. The claim is never written to the chat. The event has Open WebUI's usual shape, with `source` set to `openclaw-pipe`:

```json
{"event": "chat.finished", "source": "openclaw-pipe",
 "subject": {"type": "chat", "id": "<chat id>"},
 "data": {"user_id": "<user id>", "chat_id": "<chat id>", "message_id": "<message id>",
          "model_id": "openclaw_gateway.main", "title": "<chat title>",
          "url": "https://<your Open WebUI>/c/<chat id>", "message": "<reply text>"}}
```

Open WebUI's own event still fires as well. A consumer that gets both for an OpenClaw model should keep the one with `source` `openclaw-pipe`.

Two things to know before you turn it on:

- **The full reply is in the event.** As in Open WebUI's own `chat.finished` (0.13.0 and later), `data.message` holds the whole reply text. Every event function, event webhook and notification target receives it. A consumer that sends the event off the server, such as a push notifier, should forward only the title and the link, never `message`.
- **Two notifications with a notification target.** A user whose notification target in Settings > Notifications has `chat.finished` on gets Open WebUI's event and the Pipe's for a reply to a chat message, so two notifications for it. A reply an agent started (cron, sub-agent, `sessions_send`) has no chat request, so the Pipe's event is its only one: turning off `chat.finished` on the target drops those too. A target can't tell the two apart; to get one notification per reply, turn the target's `chat.finished` off and notify from an event function or webhook that keeps only `source` `openclaw-pipe`.

## Restarts and reconnects

These replies follow the same rules as yours, see [Reliability](./reliability.md):

- **Gateway restart mid-run:** the reply is continued in the same message, by the Gateway's recovery or by a resume from the Pipe, never by both. See [Gateway restarts](./reliability.md#gateway-restarts).
- **Open WebUI restart mid-run:** when Open WebUI is back, the reply is picked up and finished.
- **Run ended while Open WebUI was down:** its reply is written from the transcript when Open WebUI starts. A reply you stopped stays as it was. Only a run that ended after Open WebUI's last finished reply counts as ended while it was down; a scheduled result written then keeps the time it was committed.
- **Lost connection:** the Pipe reconnects and finishes the message from the transcript once the run is over.

## Messages from older versions

Earlier versions of the Pipe posted these replies differently: with a "↳ ..." label line on top (such as "↳ Sub-agent finished"), only after the chat had been idle for a while, and sometimes as a 1/2 and 2/2 variant. Those messages keep their text as it was. Nothing rewrites them.

An old "↳ Sub-agent finished" message carries a hidden task marker. Clicking the toolbar Status button on one still opens the sub-agent drawer instead of the Status dialog, but for most of them the drawer can only say the details are no longer available, because the old task lookup is gone from OpenClaw.
