"""Build a deterministic search collection and encode its documents once."""

import ast
import hashlib
import json
import sysconfig
from pathlib import Path

import numpy as np

from dashboard.cluster import SEED
from nexus.index import prepare
from nexus.vectors import MiniLM


def collection(size=2048):
    docs = {f"doc-{i:03}": body for i, body in enumerate(SEED, 1)}
    root = Path(sysconfig.get_path("stdlib"))
    candidates = {}
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if any(
            part
            in (
                "site-packages",
                "dist-packages",
                "test",
                "tests",
                "idlelib",
                "ensurepip",
                "venv",
                "__pycache__",
            )
            for part in rel.parts
        ):
            continue
        if any(part.startswith("_") and part != "__init__.py" for part in rel.parts):
            continue
        module = ".".join(rel.with_suffix("").parts).removesuffix(".__init__")
        tree = ast.parse(path.read_bytes(), filename=str(rel))
        for node in tree.body:
            if not isinstance(
                node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            ) or node.name.startswith("_"):
                continue
            items = [(node.name, node)]
            if isinstance(node, ast.ClassDef):
                items.extend(
                    (f"{node.name}.{m.name}", m)
                    for m in node.body
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and not m.name.startswith("_")
                )
            for name, item in items:
                desc = " ".join((ast.get_docstring(item) or "").split())
                if len(desc) < 24:
                    continue
                key = f"{module}.{name}"
                text = (
                    key.replace(".", " ")
                    + " • "
                    + desc[:240]
                    + ("…" if len(desc) > 240 else "")
                )
                try:
                    prepare(text)
                    text.encode()
                except ValueError:
                    continue
                candidates[key] = text
    keys = sorted(candidates, key=lambda key: hashlib.sha256(key.encode()).digest())
    docs.update((key, candidates[key]) for key in keys[: size - len(docs)])
    if len(docs) != size:
        raise ValueError(f"Only {len(docs)} eligible documents")
    return docs


if __name__ == "__main__":
    docs = collection()
    model = MiniLM("data/minilm")
    matrix = np.stack([model.encode_text(text) for text in docs.values()])
    np.save("data/vectors.npy", matrix, allow_pickle=False)
    Path("data/docs.json").write_text(json.dumps(docs))
    print(f"Prepared {len(docs)} examples and Python API excerpts")
