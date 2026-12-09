# Metadata Contract

What the integration puts in front of your agent on every user message.

Every user message that reaches the agent through the integration includes two
(untrusted) metadata blocks. Agents **should** read these to understand the
conversation context.

### Sender (untrusted metadata)

```json
{
  "label": "webchat",
  "id": "webchat"
}
```

- Always `"webchat"`: the Gateway client label for the integration WebSocket
  connection. This is a fixed value; the Gateway client-id registry does not
  accept custom labels for operator clients.
- Marked "untrusted" because values are not verified by the Gateway.
- Tells the agent the message came through the OWUI pipe, not another surface.

### Conversation info (untrusted metadata)

```json
{
  "chat_id": "11111111-2222-4333-8444-555555555555",
  "source": "openwebui",
  "user_id": "66666666-7777-4888-8999-000000000000"
}
```

| Field | Type | Always present | Description |
|-------|------|----------------|-------------|
| `chat_id` | string (UUID v4) | ✅ | The OWUI conversation UUID. Stable for the lifetime of the chat. A channel thread's follow-up turn has `channel_id` instead (see below). |
| `source` | string | ✅ | Always `"openwebui"`. **Use this, not Sender, to detect OWUI origin.** |
| `user_id` | string (UUID v4) | ⚠️ | The OWUI user UUID. **Omitted** when OWUI supplies no user id, the integration's internal fallback is the literal `unknown`, which is never emitted. Treat as optional. |
| `internal` | boolean | ❌ | `true` only when Open WebUI marks the message internal (`meta.internal`): its `send_message` rows (another chat's message), sub-agent and timer reports. Nobody typed it in this chat, so treat it as a relayed message, not the user's words. **Absent** on a message the user typed. |
| `internal_type` | string | ❌ | With `internal`: Open WebUI's `meta.type` (`message`, `subagent`, `timer`), or `channel` for a channel thread's follow-up turn, which quotes the thread's messages. `unknown` when the message's meta could not be read, or Open WebUI keeps message rows and the message has no row or id: never claimed as typed. `mixed` when one send carries messages of different types. Absent when Open WebUI gives none. A resume of an interrupted reply carries the mark its quoted send carried, and `unknown` when that send has no block to read. |

> The whole **Conversation info** block is emitted only when a `chat_id` is
> available, or on a channel thread's follow-up turn. Agents should handle its absence rather than assume it.
> An absent block does not mean typed: only a block with `source: "openwebui"` and no `internal` does. An
> owner's command typed in a channel thread (`/stop`, `/think`) goes as typed with no block, and a channel thread's
> session key (`agent:{AGENT_ID}:openwebui:channel:{channel_id}:thread:{root_id}`) names no chat.

### Usage patterns

- **Detect OWUI:** check `Conversation info.source == "openwebui"` (not Sender)
- **Get chat UUID:** extract `chat_id` for OWUI REST API calls (read history,
  check files)
- **Session key:** the integration derives
  `agent:{AGENT_ID}:openwebui-{user_id}-{chat_id}` (`AGENT_ID` is `main` by
  default; a non-default agent changes the key),
  matching the `chat_id` here
- **Relayed, not typed:** `internal: true` means the user did not write this message (Open WebUI 0.13.5+ marks these; older versions never do), for example a gate that refuses a write only the user may ask for
- **Distinguish surfaces:** OWUI has Conversation info; Discord has
  `Sessions` prefix; Control UI has neither

### Stability guarantee

The field types, names, and presence guarantees in this contract are stable
across releases unless a major version bump indicates otherwise. Changes
will be documented here.
