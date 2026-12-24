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
   including owner, root, real parent, child and run IDs, the task label and the two message anchors. Persist the volume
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
  this preview does not resume the mirror on restart or reconcile unfinished
  rows. If repeated status reads fail, the reply warns that the task may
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

**Stage 2 decision:** should stopping a waiting task also prevent it waking
again? No supported operation with that guarantee was found on 2026.12.16.
A session-scoped abort in the gap reported no aborted runs, the child
continued, and the parent woke. Failed creation can leave a registry entry
and a reserved slot; reclaiming them belongs with Stage 2 reconciliation.

### Completion rows

A terminal observation by the child mirror writes a short internal subagent
row after the spawning reply, in the actual parent chat. The Threads list
itself stays flat. The existing chat transaction protects the branch and
the deterministic row ID makes a repeated write a no-op. An explicit
completed status keeps the row out of the stock pending-message queue.
No model call is requested. A later agent answer is a separate reply.

This is not yet a restart guarantee. Replaying a saved receipt, verifying
Stop on the Gateway and checking native links in the browser are separate
acceptance checks. An unconfirmed Stop is not proof of completion.
