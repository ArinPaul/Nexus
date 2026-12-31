"""Assemble a clean Space tree without credentials, Git history, or local data."""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPACE = Path(__file__).resolve().parent


def package(dest):
    dest.mkdir(parents=True, exist_ok=False)
    for name in ("README.md", "Dockerfile"):
        shutil.copyfile(SPACE / name, dest / name)
    for name in (
        "requirements.txt",
        "requirements-vector.txt",
        "corpus.txt",
        "benchmarks/replicated-load.json",
        "benchmarks/snapshot-load.json",
        "benchmarks/quality.json",
        "benchmarks/ann.json",
        "benchmarks/ann-ef96.json",
        "nexus/api.proto",
        "dashboard/index.html",
        "dashboard/app.js",
        "dashboard/style.css",
        *(
            "nexus/" + n + ".py"
            for n in (
                "__init__",
                "index",
                "managed",
                "metrics",
                "model",
                "replica",
                "server",
                "snapshot",
                "transport",
                "vectors",
                "dev_certs",
            )
        ),
        *(
            "dashboard/" + n + ".py"
            for n in ("__init__", "cluster", "catalog", "public", "trace")
        ),
    ):
        (dest / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / name, dest / name)


if __name__ == "__main__":
    package(Path(sys.argv[1]))
