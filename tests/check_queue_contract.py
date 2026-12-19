"""Check the real upstream API in CI, without importing OWUI or the pipe."""
import ast
import os
from pathlib import Path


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
