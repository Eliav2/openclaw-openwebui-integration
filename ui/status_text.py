"""Export just the dialog labels from the production UI_TEXT table for Vite."""
import ast
import json
from pathlib import Path

source = Path(__file__).resolve().parents[1] / "src/openclaw_pipe_pkg/texts.py"
tree = ast.parse(source.read_text(encoding="utf8"))
table = next(ast.literal_eval(n.value) for n in tree.body
             if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) == "UI_TEXT")
print(json.dumps({k.removeprefix("status_"): v for k, v in table.items() if k.startswith("status_")}))
