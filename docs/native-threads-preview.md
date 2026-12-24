# Native child chats: single-process preview

1. **Recognition and rollback.** A child has a permanent server-issued chat ID
   beginning with `oc-thread-` and the stock server metadata
   `internal: true, type: subagent, openclaw_thread: v1`. The ID alone suffices
   to refuse a send; neither ID nor metadata authorizes it. No deferred sends.
   With the feature off, history stays readable. A missing model is not a guard:
   0.14.3 chose the default model when a retired model was removed.
   Restore the isolated snapshot on preview rollback. Stage 2 release plan only:
   first ship a refusal-only baseline recognizing this prefix, before enabling
   creation anywhere. Keep that version as the rollback floor.
2. **Private state.** STATE_DIR/native-threads.sqlite3 stores only server receipts,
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
   Internal chats are excluded from ordinary list/search; do not assign them
   a folder (folder counts include unread chats).
5. **Notifications.** Only the main response owns notifications. Project child
   output using message upserts and owner-room updates, not a second completion
   request or an extra parent announcement.
6. **Bound.** Reserve at most 20 distinct child sessions per owner/root,
   counting completed threads too. No eviction or backfill. Further children
   still run in the Gateway and remain accessible through Status.

These are preview constraints, not crash-recovery or multi-process guarantees.

## What the preview does not mirror

- A second run in the same Gateway child session does not create another
  thread. The first saved reply stays in the list as Done. A later task sent
  by the agent does not refresh that row or stream into its old reply. A new
  message typed in the child chat is a separate turn in that same session.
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
mirrors. A missing receipt (for instance, beyond the cap) is not evidence
of completion: an outstanding yield still holds the thread open.

In ten synthetic runs, the interval from the last child's recorded end to
the first requester-settle event in its parent's Gateway trajectory was
464, 489, 509, 607, 734, 761, 796, 854, 905 and 1,133 ms. A wake event is handled immediately. After no
known child remains active, the preview allows 60 seconds (30 normal poll
intervals, over 50 times the longest observation) for delayed settlement.
This is a bound on waiting, not a claim that work finished. On expiry the
reply warns that work may still be running. Stock can group it under Done
once no mirror remains registered. A later wake is not mirrored.

Stock cancellation removes the task and awaits its exit. When Stop is not
confirmed and work continues, the mirror registers a successor with a new
stock run ID. An ended task gets its real reply instead. During a yield,
stop the other task from the same list, then stop the waiting task again
if it resumes. The preview does not schedule a later Stop or issue a
cascade of its own. On stock 0.14.3 with Gateway 2026.12.16, stopping
the child woke the waiting parent. Without a second Stop the parent finished.
In the two-step check it woke after 464 ms, and a second Stop targeted the
resumed run. Both sessions then recorded a killed state. The separate
post-wake check left the child completed and only the parent stopped.
Run `e2e/native_threads_yield.py` on a fresh disposable depth-two stack
to repeat these checks; it changes the test Pipe's valves.

**Waiting tasks:** Stop does not promise to prevent a later wake. On stock
2026.12.16 a session abort can acknowledge the original run and kill its
helper, yet the helper's settlement can start another run. The preview
reports an unconfirmed Stop in the gap. A separate experiment suppressing
delivery on the dormant kill path is not part of this Pipe. Work already
accepted before cancellation may still execute. A follow-up without an
explicit yield can also start under a new announce ID not tracked by the
original mirror. Failed creation can leave a reserved slot.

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
message. Neither can resume the task. Send a new message in its thread.

A receipt is marked delivered after the parent write and child save.
Recovery checks the owner and ancestry again, skips active mirrors, and
uses the saved keys to avoid a second line if the first write committed.
This covers tested single-process restarts, not arbitrary crashes, deleted
history, switch-off draining, or multiple server processes. Preserve the private
state volume. A missing binding must not be reconstructed from chat text.
