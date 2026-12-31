"""Compare exact retrieval modes on small, frozen binary judgments."""

import json
from pathlib import Path
from statistics import mean

from benchmarks.relevance import metrics
from dashboard.cluster import SEED
from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.vectors import REVISION, MiniLM

LABELS = Path(__file__).with_name("judgments.json")
WEIGHTS = {"bm25": 0.0, "semantic": 1.0, "hybrid": 0.6}


def evaluate(model, k=3):
    index = Index(model)
    for i, text in enumerate(SEED, 1):
        index.put(f"doc-{i:03}", prepare(text), text)
    labels = json.loads(LABELS.read_text())
    if len({q for q, _ in labels}) != len(labels):
        raise ValueError("Duplicate query")
    rows = []
    for query, ids in labels:
        relevant = set(ids)
        if (
            not relevant
            or not relevant <= index.length.keys()
            or len(relevant) != len(ids)
        ):
            raise ValueError(f"Invalid labels for {query}")
        stats = index.stats(query)
        results = {}
        for mode, weight in WEIGHTS.items():
            request = pb.Query(text=query, k=k, semantic_weight=weight)
            ranking = [h.id for h in index.rank(request, stats)]
            recall, ndcg = metrics(ranking, relevant, k)
            results[mode] = {"hits": ranking, "recall": recall, "ndcg": ndcg}
        rows.append({"query": query, "relevant": ids, "results": results})
    averages = {
        mode: {
            metric: round(mean(row["results"][mode][metric] for row in rows), 4)
            for metric in ("recall", "ndcg")
        }
        for mode in WEIGHTS
    }
    return {
        "documents": len(SEED),
        "queries": len(rows),
        "k": k,
        "weights": WEIGHTS,
        "averages": averages,
        "per_query": rows,
    }


if __name__ == "__main__":
    report = evaluate(MiniLM("data/minilm"))
    print(json.dumps({"minilm_revision": REVISION, **report}, indent=2))
