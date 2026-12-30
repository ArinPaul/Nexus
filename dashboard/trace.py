"""Record an isolated failover and migration exercise at image build time."""

import json
from pathlib import Path

from dashboard.cluster import Demo


def record():
    with Demo() as demo:
        steps = []
        expected = None
        for label, operation in [
            ("Read from the original layout", None),
            ("Stop east-01 and repeat the search", "toggle"),
            ("Restart east-01", "toggle"),
            ("Replay the journal into three groups", "migrate"),
        ]:
            if operation:
                demo.action(operation, {"group": "east"})
            hits = demo.action("search", {"text": "search"})["hits"]
            ids = [hit["id"] for hit in hits]
            if expected is None:
                expected = ids
            if not ids or ids != expected:
                raise RuntimeError("Failover changed search results")
            state = demo.state()
            steps.append(
                {
                    "label": label,
                    "ids": ids,
                    "running": sum(r["online"] for r in state["replicas"]),
                    "generation": state["generation"],
                    "counters": state["counters"],
                }
            )
        if (
            not steps[1]["counters"]["failovers"]
            or not steps[-1]["counters"]["cutovers"]
        ):
            raise RuntimeError("Exercise did not observe failover and migration")
        return steps


if __name__ == "__main__":
    Path("data/trace.json").write_text(json.dumps(record()))
