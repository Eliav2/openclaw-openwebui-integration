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
   including owner, root, real parent, child, and run IDs. Persist the volume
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
