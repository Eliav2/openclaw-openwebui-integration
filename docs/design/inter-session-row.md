# Inter-session row (ELI-589)

A run another session starts with `sessions_send` used to show only its reply in the chat, as if the agent had started talking on its own. The Pipe now writes the message that session sent above the reply, as Open WebUI's own inter-chat message row.

## What Open WebUI already has

Open WebUI 0.13 shows a user message with `meta.internal: true` and `meta.type: "message"` as a row, not a bubble (`isInternalMessage`, `UserMessage.svelte`). Its built-in `send_message` tool writes these rows. The content is one or more blocks:

```text
<message from="<chat id>" title="<title>">
<the words>
</message>
```

The page parses them with `^<message from="([^"]*)" title="([^"]*)">\n([\s\S]*?)\n</message>(?=\n\n<message |$(?![\s\S]))` and shows each block folded as "title · first line", with a chevron. Opened, it shows the words as Markdown and an **Open thread** button that opens `/c/<from>` in a page tab.

The Pipe adds no frontend code and no Open WebUI patch: it writes this format. The row arrived in 0.13.5, together with Open WebUI's own writer of it (`open_webui.utils.subagents.insert_internal_message`). 0.13.4 and older show the same markup as a plain message from the user. So the Pipe writes a row only when that writer exists (`_owui_shows_message_rows`), and reads no history otherwise.

## Where the words come from

`chat.history` gives a `sessions_send` turn the provenance `{kind: "inter_session", sourceTool: "sessions_send", sourceSessionKey, sourceChannel}`. From OpenClaw 2026.10.2 the turn's role is `assistant`. Its idempotency key is `<run id>:user`, the run whose reply the writer is opening (`forwarded_turn`).

The Gateway's events carry no provenance (`sessions.changed` and the `agent`/`chat` events), so the writer reads it. It reads `chat.history` once, the last `ROW_HISTORY_LIMIT` messages, when it claims a new message for an agent turn (`_TurnWriter._inter_session_row`):
- **When:** at the run's first showable item, which comes after the Gateway stored the turn.
- **Skipped:** pipe runs, cron wakes and cron results never come from `sessions_send`, so they skip the read.
- **Fallback:** a read that fails, or a turn that is not there, leaves the reply as before, with no row.

## Where the row goes

`_claim_turn_message` takes the row and, for a new message only, inserts it under the chat's deepest leaf. The reply goes under the row, in the same transaction under the chat's row lock. Open tabs get all of it in the claim's one `chat:messages` event, so the row appears live.

- **The row's id** is `uuid5(ROW_NS, <reply id>)`, so a repeated claim finds it.
- **Takeover:** a claim that takes over an existing message never adds a row. The message stays where it is.
- **Branching:** the row is the user turn the reply answers, so the chat stays one branch: leaf → row → reply. A second run that starts at the same time chains after the reply, as before.

## Who gets a row

Only a chat of a user listed in `OWNER_USERS` (the manager's privacy decision). In anyone else's chat (a guest's, a user not on the list, every user's when `OWNER_USERS` is empty), the reply shows alone, as before: no row, no words, no title. The check runs before the history read, so such a chat costs nothing.

## The link and the title (an owner's chat)

| The sending session | `from` (Open thread) | Title |
| --- | --- | --- |
| An Open WebUI chat of the same user, on any agent, by Open WebUI's database | that chat | `↪ <its title>` |
| An Open WebUI chat of anyone else, a missing one, or this chat itself | this chat | `↪ Another session` |
| A session on a channel (a Telegram or WhatsApp DM...) | this chat | `↪ Telegram` (the channel's name) |

**Ownership.** The owner test is the strict one `_strictly_listed_owner` applies to inter-session rows:
- an empty `OWNER_USERS` is no owner;
- a shared channel thread is none either;
- so is an unreadable valve list.

A guest's chat never gets a row, so it never learns that another session wrote to it, which one, its chat id or its title.

**Why `from` is this chat when there is no link.** Open WebUI's message row always shows Open thread:
- **An empty `from`:** checked on 0.13.5, Open thread opens a blank New Chat tab.
- **The sender's chat:** it would put another chat's id into this one.
- **This chat:** Open thread opens the chat the row is in, which names nobody.

**The words.** A body line `</message>` would end the row early, and with a following `<message ...>` line it would add a second row with a `from` of the sender's choosing. Such a line is written as `&lt;/message>`. A title loses `"`, `<` and `>`, is put on one line, and is cut at `ROW_TITLE_MAX`.

## What the agent and other code see

- **The agent:** the row is an Open WebUI message only. The agent's session already has the turn, so the Pipe never sends a row to the Gateway:
  - **A new message:** the Pipe sends only the user's new message (`messages[-1]`), and the row sits before the reply.
  - **Regenerate of the reply:** the request's user turn is the row itself. The Pipe tells it by its mark in `meta` (`openclaw_row`), sends nothing, and the new reply says to send a message instead (`REGENERATE_ROW_NOTE`). Open WebUI's own `send_message` rows carry no mark: they are another chat's message the agent has not had yet, and go to it as before.
  - **A branch replay** (the user went on from another model's answers): internal rows are left out of the messages replayed in full (`_shown_in_full`), and a quote in a history note shows a row's words, never its markup (`row_bodies`).
- **claude-connectors' write gate** (workspace) counts a `<message from=...>` row in a turn as a relayed message, never the owner's own words. It shipped before rows did (ELI-589, part 1).

## Not in this change

- **A sub-agent's result** (`subagent_announce`) already has its own presentation: the parent's reply, or a Sub-agent card when the parent stays silent ([Agent turns](./agent-turns.md)). A row there would show the result twice.
- **A cron job's prompt** (`internal_system`/`cron`): wake turns and 2026.11.5's hidden cron runs are written by their own paths (`_wake_bind`, `_adopt_cron_result`), and a row would need each of them.
- **ELI-593:** passing Open WebUI's `meta.internal` and `type` of the user's message into the metadata block the Gateway gets. The Pipe does not see that `meta` today: it would need a chat lookup inside the turn's assembly.
