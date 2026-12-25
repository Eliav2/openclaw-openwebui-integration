"""Review gate: any upstream change in these internal modules needs review.

Compare a local upstream checkout to a fixed reviewed commit, not to a
moving tag. Conservative by design: even an unrelated edit can trip it.
"""
from pathlib import Path
from subprocess import check_output
import sys

BASE = "dd63cdd5ee1124ca10ac73bdea8fae7744dc5be5"
CONTRACTS = {
    "models/chats.py": "ChatForm, Chats.insert_new_chat/internal_meta, is_chat_owner, get_children_by_parent_id, upsert_message_to_chat_by_id_and_message_id",
    "models/chat_messages.py": "ChatMessages.get_in_progress_chats, assistant.done",
    "utils/subagents.py": "delegation schema; reference insert_internal_message (not called)",
    "runs.py": "create_run, cleanup_run, has_active_runs, list_run_ids_by_item_id, stop_item_runs, stop_run, redis_run_command_listener",
    "socket/main.py": "sio.emit user room, get_event_emitter(update_db=False)",
    "routers/chats.py": "get_chat_children, running/waiting/done, access",
    "main.py": "app.state.redis, /runs, /runs/cancel",
    "threads.ts": "createChatThreads, events/chat:children",
    "ChatStatus.svelte": "Threads grouping, Stop",
    "Chat.svelte": "chat:completion, stopResponse, composer, run_ids",
    "Tabs.svelte": "child tabs and closeTab",
}

def check(repo, version):
    def blob(ref, path):
        return check_output(["git", "-C", str(repo), "rev-parse", "--verify", f"{ref}:{path}"]).strip()
    drift = []
    for module, contract in CONTRACTS.items():
        prefix = "backend/open_webui/" if module.endswith(".py") else "src/lib/components/chat/"
        if blob(BASE, prefix + module) != blob(version, prefix + module):
            drift.append(module)
            print("REVIEW:", module, contract)
    print(version, len(CONTRACTS), "modules;", len(drift), "changed")
    return not drift

if __name__ == "__main__":
    sys.exit(not check(Path(sys.argv[1]), sys.argv[2]))
