# Channels

Mention your agent in an Open WebUI channel and it answers in a thread. It then follows that thread: a message there that is meant for it gets an answer with no new mention, and the people in the thread can talk to each other without it chiming in.

Applies to: Pipe
Valves: `CHANNEL_THREAD_DEBOUNCE_S`, `CHANNEL_THREAD_IDLE_HOURS`, `CHANNEL_CONTEXT_LIMIT`, `OWNER_USERS`

<img src="../img/channel-thread-light.png" alt="A channel thread: the agent answers a mention, then a follow-up question from another user that does not mention it" width="800">

## A mention opens a thread

Open WebUI sends a channel message to a model when it mentions the model (`@OpenClaw`) or replies to the model's message, and shows the answer in a thread on that message. That thread is one OpenClaw session, shared by everyone who writes in it: `agent:<AGENT_ID>:openwebui:channel:<channel id>:thread:<message id>`.

The turn tells the agent what it has not seen yet:

- **The first mention in a thread:** the channel's messages since the agent last looked at the channel, so it knows what was said before anyone mentioned it.
- **A mention in a thread it follows:** the thread's messages since its last turn there.

Each message is one line, `[HH:MM] Name (user id): text`, oldest first. At most [`CHANNEL_CONTEXT_LIMIT`](../configuration.md#channel_context_limit) messages go with one turn, the newest ones, and the first line says how many earlier ones were left out. The agent's own replies are not sent again, an edit to a message it already saw is not sent again, and a message deleted before its next turn never reaches it. Images and files in channel messages are not sent.

## Following the thread

After answering, the agent follows the thread. When someone writes there without mentioning it:

1. The Pipe waits [`CHANNEL_THREAD_DEBOUNCE_S`](../configuration.md#channel_thread_debounce_s) seconds (15 by default) for more messages, so a burst gets one decision and at most one answer.
2. It asks a short question of your Gateway's utility model: are the new messages meant for the agent? The question goes with the thread's last 12 messages and the new ones, at most 15,000 characters (see [Privacy](#privacy)).
3. **Yes:** the agent gets a turn with the thread's new messages. It may still decide they were not for it and answer `[skip]`, and then nothing is posted. **No:** nothing runs, and the messages reach the agent with its next turn in that thread. **No utility model, or it is busy or fails:** the agent gets the turn and decides itself. The question is never asked twice.

When unsure, the agent stays silent. A mention always gets an answer.

### Commands from an owner

An owner's message in a followed thread that is one of a short list of Gateway commands goes to the Gateway exactly as typed when you are in [`OWNER_USERS`](../configuration.md#owner_users): no relevance question and no thread block around it, so the Gateway reads it as a command for the thread's session. The reply is posted in the thread. When the command fails or gives no reply, one short line in the thread says so. The messages around it still reach the agent with its next turn there.

The reply is read by everyone in the thread, so the list holds only commands that print nothing private to you:

- `/help`, with no arguments;
- `/think` (`/thinking`, `/t`): the thinking level of this session;
- `/compact`, and `/stop` with no arguments (`/stop` goes out at once, without waiting for the thread's current run to end, so it reaches that run, and it also drops the messages still waiting in the thread: only what is posted after it gets a turn);
- `/model`, alone or with a model name or `default`, and optionally `-s` (`--session`) for this session only.

Any other command from an owner is an ordinary message: it gets the relevance question like the rest, and the agent decides. That includes `/status` (quota, credential source, cost, plugin health), `/context` (workspace path, injected files, skills), `/tools`, `/commands`, `/models` and `/whoami` (what your setup holds), `/model status` and `/model list` (auth candidates and provider URLs), `/new` and `/reset` (they would replace the session everyone in the thread shares), `/elevated`, `/exec` and `/bash` (execution rights), `/config`, `/mcp`, `/plugins`, `/restart` and `/update` (the Gateway's own state), `/export-session` and `/export-trajectory` (they write files), and `/reasoning`, `/verbose` and `/trace` (they reveal internal reasoning and plugin diagnostics). `/model` with `-a`/`--agent` or `-g`/`--global`, which write the configured defaults, is also not on the list. A command must stand alone on one line in the plain `/word arguments` form: `/think:high`, `/help xyz`, `/stop now` (the Gateway takes those two only bare), or a command with more lines after it, is a message too.

- Only the newest message of a burst is looked at: in "text, then a command" the command runs; in "a command, then text" the burst gets the relevance question as usual.
- Someone not in `OWNER_USERS` who starts a message with `/` gets the relevance question like any other message. With `OWNER_USERS` empty, no one's commands skip it: everyone in a thread would. Who wrote the message is the message's own user id, never what its text says; the agent's own messages and a webhook's never count.
- The command always runs on the thread's connection without owner rights (see [Who has which rights](#who-has-which-rights)), whoever sent it.
- A message that mentions the agent is a normal mention turn, even when it contains a command.

If the agent is still busy in that thread (a long run, or a scheduled wake that is replying there), the follow-up waits for the run to end, however long that takes, and is sent then.

A thread with no message for [`CHANNEL_THREAD_IDLE_HOURS`](../configuration.md#channel_thread_idle_hours) hours (24 by default) is no longer followed; a new mention there follows it again. The Pipe reads the channel only while it follows at least one thread, and only the followed threads' new messages.

An Open WebUI that runs several processes still posts one answer per message: the Gateway runs the turn for a message once, and only the process that started it posts the answer.

## Who has which rights

When [`OWNER_USERS`](../configuration.md#owner_users) is set, every turn in a channel runs without owner rights, the owner's own mentions too. A thread is shared, and a session whose turns alternate between owner and non-owner tools would start over on each change. So in channels the agent has no owner-only tools, such as automations and messages on your other channels, for anyone. Your one-to-one chats keep them. With `OWNER_USERS` empty every turn runs as the owner, as in chats. See [Owner users](./owner-users.md).

Without owner rights is not a sandbox: the agent can still run commands and read files, as far as your OpenClaw tool policy allows non-owner turns to. See [Security](../security.md#the-agents-privileges).

## Privacy

- **Files the agent sends.** A `MEDIA:` file in a channel reply is uploaded as the user who mentioned the agent, the account Open WebUI signed in for that request after it checked their channel membership; a name in the message never decides it. See [Images and files from the agent](./chat.md#images-and-files-from-the-agent).
- **One agent.** Channel threads run on the Pipe's [`AGENT_ID`](../configuration.md#agent_id), the same agent as your chats. OpenClaw starts each of its sessions with that agent's workspace files, so a channel's turns can see the agent's private memory (for example `MEMORY.md`) and may quote it to everyone in the channel.
- **A thread is shared.** Everything the agent says in a thread, and everything it was told there, is visible to everyone who can read the thread.
- **The utility model sees the thread.** The relevance question sends the thread's last 12 messages and the new ones (at most 15,000 characters, names and user ids included) to the model your Gateway uses as its utility model, which may be another provider than your agent's.

To keep your private memory out of channels, give channels their own agent: install a second copy of the Pipe with its own [`AGENT_ID`](../configuration.md#agent_id), an agent with its own workspace, and mention that copy's model in channels. Each copy follows its own threads. This does not stop anyone from mentioning the first copy's model in a channel: limit who may use that model in Open WebUI (its access settings) to the people who may see that agent's memory.

## Limits

- The Pipe follows threads only while it is loaded: after Open WebUI restarts, it resumes when someone opens Open WebUI (it loads the model list) or the Pipe replies anywhere.
- Only Open WebUI's thread mode is supported (`CHANNEL_MODEL_RESPONSE_MODE=thread`, the default).
- After updating from a version without channel threads, each channel's conversation with the agent starts fresh once: the earlier per-user channel sessions are left as they were and no longer used.
