"""Check the real upstream API in CI, without importing OWUI or the pipe."""
import ast
import asyncio
import contextlib
import os
import time
from pathlib import Path
from types import SimpleNamespace


def _is_held(func, writer) -> bool:
    """Run Open WebUI's `queue_user_message` for `writer` in a chat of "owner" whose reply is running: whether it
    held the message. The names it uses are stubbed; a new one fails here and is looked at."""
    saved = []

    class Chats:
        _last_descendant_id = staticmethod(lambda _messages, parent_id: parent_id)

        @staticmethod
        @contextlib.asynccontextmanager
        async def _chat_transaction(_chat_id):
            yield None, SimpleNamespace(user_id="owner", updated_at=0)

    async def rows(_chat_id, db=None):
        return {"reply": {"id": "reply", "role": "assistant", "done": False, "model": "m"}}

    async def nothing_queued(_chat_id, _message_id):
        return False

    async def upsert(message_id, _chat_id, _user_id, message, db=None):
        saved.append((message.get("meta") or {}).get("status"))

    async def active(*_a):
        return True
    names = {"asyncio": asyncio, "time": time, "_parent_locks": {}, "Chats": Chats, "has_active_runs": active,
             "has_active_tasks": active,  # its name before 0.14.0
             "ChatMessages": SimpleNamespace(get_messages_map_by_chat_id=rows, has_queued_message=nothing_queued,
                                             upsert_message=upsert)}
    func.returns = None
    for arg in func.args.args:
        arg.annotation = None
    exec(compile(ast.Module([func], []), "queue_user_message", "exec"), names)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
    held = asyncio.run(names["queue_user_message"](
        request, "chat", SimpleNamespace(id=writer, name=writer), {"id": "new", "content": "x"}, "reply"))
    if held != ("pending" in saved):
        raise AssertionError(f"OWUI queue_user_message answered {held} but saved {saved}")
    return held


def check_only_the_owner_is_held(path):
    """The Pipe sends held messages on as the chat's owner (`_answer_held_messages_now`): right only while
    Open WebUI holds nobody else's."""
    func = next(n for n in ast.parse(Path(path).read_text()).body
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "queue_user_message")
    held = {writer: _is_held(func, writer) for writer in ("owner", "another")}
    if held != {"owner": True, "another": False}:
        raise AssertionError(f"OWUI holds messages of others than the chat's owner, or none: {held}")


def check_queue_contract(path):
    source = Path(__file__).resolve().parents[1] / "src/openclaw_pipe_pkg/turns.py"
    contract = next(ast.literal_eval(n.value) for n in ast.parse(source.read_text()).body
                    if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) == "_QUEUE_CONTRACT")
    module = ast.parse(Path(path).read_text())
    for name, names in contract.items():
        funcs = [node for node in module.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name]
        if len(funcs) != 1:
            raise AssertionError(f"OWUI async {name} missing/renamed")
        args = funcs[0].args
        if (tuple(a.arg for a in args.args) != names or args.posonlyargs or args.vararg or args.kwarg
                or args.kwonlyargs or args.defaults):
            raise AssertionError(f"OWUI changed {name}: expected {names}, got {ast.unparse(args)}")


if __name__ == "__main__":
    check_queue_contract(os.environ["OWUI_SUBAGENTS_SOURCE"])
    check_only_the_owner_is_held(os.environ["OWUI_SUBAGENTS_SOURCE"])
