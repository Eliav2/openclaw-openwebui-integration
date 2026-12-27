# Native child chats: single-process preview

1. **Rollout and rollback.** Install this build with `NATIVE_THREADS` off.
   Set `NATIVE_THREAD_USERS` to a comma-separated list of Open WebUI account
   IDs or email addresses before enabling it. Only `*` alone allows everyone.
   An empty list, empty entry or invalid list allows nobody. This setting grants no extra Gateway permissions.
   To roll back, turn the switch off, **do not install an older Pipe**.
   A child chat ID begins with `oc-thread-`. Older versions can mistake
   such a chat for an independent session. This build keeps its history
   readable and refuses sends whether enabled or disabled. The next model-list
   load after re-enabling recovers pending finishes. A prefix or a copied
   chat marker never authorizes access.
2. **Private state.** STATE_DIR/native-threads.sqlite3 stores activation times and server receipts,
   including owner, root, real parent, child and run IDs, the task label, language, delivery flag and two message anchors. Persist the volume
   across installs and repairs. No fallback to temporary storage. Archive keeps
   the link. Stock parent deletion cascades to internal children. Missing owners,
   chats, receipts or Gateway ancestry deny routing. Before a production release,
   the Pipe must also sweep orphan receipts after account or chat deletion;
   do not infer deletion from a failed read. Preview reset removes its volume.
3. **Copies.** Stock clones can copy message or chat metadata, not the private
   binding. Children are separate rows associated with the original root ID.
   A new chat ID never looks up the original via a copied reference.
4. **Navigation.** Use the stock Threads list and close the tab to return.
   Only the main chat lists descendants, even after an intermediate child ends.
   After a reconnect, the open parent refreshes Threads even if all the new
   tasks finished offline. This also works with the composer button off.
   Internal chats are excluded from ordinary list/search; do not assign them
   a folder (folder counts include unread chats).
5. **Notifications.** Only the main response owns notifications. Project child
   output using message upserts and owner-room updates, not a second completion
   request or an extra parent announcement.
6. **Capacity.** There is no per-chat lifetime limit. Each distinct child
   session keeps its private receipt. Task labels are limited to 80 characters.
   Keep enough space for the thread chats and the receipt database.

These are preview constraints, not crash-recovery or multi-process guarantees.

Only hidden native subagents under an eligible main chat become threads; visible sessions, ACP sessions and their descendants keep their existing behavior.

## What the preview does not mirror

- Side-by-side model columns do not create native threads.

- Open WebUI task threads are for reading and Stop only. Use the main chat
  to send instructions. Stock 0.14.3 still shows the composer; the Pipe
  refuses sends on the server before contacting the Gateway.
- A continuation from another surface, such as Control UI, is part of the
  same task, not a separate conversation.
- Each live mirror buffers up to 256 events. If it falls behind, new events
  can be dropped. Text and tool updates may lag or have gaps until final
  history is read. A failed or truncated history read cannot guarantee that
  missing content is recovered. The mirror keeps the longer streamed text.
- Stopping the server is not a user Stop. The Gateway can continue working;
  loading the model list or reconnecting to the Gateway can restore a pending
  mirror. If repeated status reads fail, the reply warns that the task may
  still be running. The stock list is not authoritative in that case.

## Yield and Stop in the preview

A task waiting for its children can report both an ended status and no
active run on Gateway 2026.12.16. Neither proves completion. The mirror
checks the last accepted yield in history and waits for all direct child
mirrors. A missing receipt is not evidence
of completion: an outstanding yield still holds the thread open.

A paused task, or a task waiting for children, a background command or
a message, has no time limit. The Pipe needs two successful observations
at least one sweep (10 seconds) apart showing no active run, wait or
result, or confirming absence, before reporting lost contact. An outage
is not evidence of completion. A later verified end can replace that
provisional line in place, including after reconnect.

The Gateway can report a killed, inactive task while it prepares to
resume it. Without a known Stop, two connected observations a sweep
apart of that state or an interruption show **Interrupted; it may
continue.** This is not a final result. The shared list still watches
the task. A confirmed disappearance changes the line to **Ended;
result unknown.** A later verified result replaces the same line.
A cancellation by the agent can look identical to a restart on the
session list. The Pipe does not infer who cancelled it from that row.

The 60-second guard below applies only to Stop. In ten synthetic runs
the last helper's end preceded the first wake by 464 to 1,133 ms. The
guard is a margin, not a Gateway guarantee.

Stock cancellation removes the Open WebUI run. If the outcome is pending,
a successor continues listening in the same thread. An ended task gets its
real reply. A waiting task with helpers shows **Stopping…**, with no finish
line. After the last known descendant ends, the mirror allows 60 seconds
for settlement, then checks the task and descendants again. Only a killed
task with no active run and no running descendants can be confirmed stopped.
A failed check is not confirmation.

The receipt stores a pending Stop and attempted wake IDs until an outcome
is recorded. Stop checks ownership and ancestry, then uses the active ID
from the Gateway, not a cached event. If the ID changes it checks again.
When no ID is visible, a one-shot abort can target the verified child
session after a fresh activity check. This can interrupt an agent's
continuation in that session. It never targets the main chat or siblings.
An acknowledgement alone does not prove termination. A pending Stop
can finish after disablement. It cannot undo work performed during downtime.

The mirror attempts to abort at most three distinct verified wake runs on
the same session. This bounds repeated cancellation if settlement keeps
restarting work. A refusal, failed abort or further wake shows **Stop not
confirmed**. The actual outcome determines the finish. A late tracked wake
can correct the original line in place. Work already accepted before an
abort can still execute. The Pipe does not assume a modified Gateway.
Run `e2e/native_threads_yield.py` only on a fresh disposable depth-two
stack; it changes the test Pipe's valves.

### Completion messages

The Pipe adds a short assistant message with the task name, outcome and
a link to the child chat. It uses the writer's assistant insertion helper
and the stock chat transaction, not a new model request. A grandchild
reports in its actual parent's thread even though the list is flat.
Consecutive finishes share one message, with one deterministic key per
child run. An unrelated reply keeps its own content and branch. An
identifiable follow-up to this result goes below the finish.

A finish does not require a Gateway announcement. If delivery fails and
the Gateway files the result for the next turn, the chat still gets the
line. The agent may read the result on its next turn. The line itself is
not sent as a new prompt. Stock may show Continue or Regenerate on this
message. Neither can resume the task. Send instructions in the main chat.

The Pipe records the verified outcome on the private receipt before
posting. A single writer groups finishes by destination for 400 ms.
It waits behind an active reply, not a stale unfinished flag. A locked
database or a busy chat is retried automatically with exponential backoff
up to 30 seconds between tries, with no limit on attempts. A later message
in the child does not have to be overwritten to deliver a pending line.

Gateway lifecycle and session-end events trigger the checks. One shared
10-second sweep runs only while mirrors are open, to catch a missed
event without reading the parent transcript. Live text is coalesced for
up to 500 ms before starting a save. That bounds the batching delay, not
disk latency or event backlog. A restart reads the Gateway history again;
missing or truncated history can limit what is recoverable.

A confirmed deleted chat retires its receipt. A permissions change defers
access until the next model-list load or Gateway reconnect. A missing or
inaccessible Gateway session yields “Task unavailable; result unknown.”
A Stop is not confirmed while a known descendant is still active.

The Pipe leaves passive messages out of its title input and copied-chat
context. It skips Open WebUI's title, tag and suggestion requests. Open
WebUI itself controls the contents of cloned chats and requests it sends
to any separately configured model. This preview does not change them.

### Finding missed spawns

Creation waits for the immediate parent's insert. A shared metadata scan
also checks the Gateway list after reconnect, turn completion and child
events, and during the existing ten-second sweep while mirrors are open.
The activation time for each configured principal is stored separately
from process startup. Tasks created before activation are excluded.

A child key and its creation timestamp identify the spawn. The original
run ID can arrive later. A wake ID is not the spawn ID. A user Stop on
a task missing its run ID can look for the exact accepted spawn result in
the parent's history. Failure to establish that identity is not permission
to abort the session. The comparison itself does not fetch transcripts.

In Gateway 2026.12.16 the default list page is 100 rows
(`session-utils-list-Dlkb5VFY.mjs:12`). The Pipe requests one page of
500 matching rows. A missing event outside that page is not covered by
this check. The recent-ended child window is 30 minutes
(`subagent-run-liveness-YA_RBydA.mjs:9`, used by
`session-utils-core-DHV5RLWu.mjs:3`). This affects the child projection;
it is not a guarantee that a global search retains a session for exactly
30 minutes. An archived or removed session may no longer be discoverable.


## Reconnect check

On a fresh isolated 0.14.3 stack, run `e2e/native_threads_reconnect.py` with
the release Pipe installed. It uses synthetic accounts and changes the disposable
Pipe's valves. The reader keeps the same chat mounted while another tab starts
work. The test closes the reader's real WebSocket, verifies a new socket and
an accepted join, then checks the children request and the visible list.

The existing session-pool watcher observes each new socket/chat membership.
For an enabled owner's Pipe chat it sends a payload-free `chat:children`
refresh to that socket only. It does not replay messages. A lookup or send
error uses the watcher's bounded retry schedule (three attempts per membership).
If all attempts fail, reopening the chat still loads the list. As elsewhere
in this preview the check assumes one Open WebUI process.
