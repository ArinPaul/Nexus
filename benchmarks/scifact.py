"""Exact retrieval on the BEIR SciFact archive. Keep raw data and vectors local."""

import csv
import hashlib
import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import ZipFile

import numpy as np

from benchmarks.relevance import metrics
from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.model import tokenize
from nexus.vectors import MiniLM

ARCHIVE = Path("data/scifact.zip")
SHA256 = "536e14446a0ba56ed1398ab1055f39fe852686ecad24a6306c80c490fa8e0165"


def load():
    if hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() != SHA256:
        raise ValueError("Unexpected SciFact archive")
    with ZipFile(ARCHIVE) as db:
        docs = {
            row["_id"]: (row["title"] + " " + row["text"]).strip()
            for row in map(json.loads, db.open("scifact/corpus.jsonl"))
        }
        queries = {
            row["_id"]: row["text"]
            for row in map(json.loads, db.open("scifact/queries.jsonl"))
        }

        def judgments(split):
            lines = db.read(f"scifact/qrels/{split}.tsv").decode().splitlines()
            labels = defaultdict(set)
            for row in csv.DictReader(lines, delimiter="\t"):
                if int(row["score"]) > 0:
                    labels[row["query-id"]].add(row["corpus-id"])
            return dict(labels)

        train, test = judgments("train"), judgments("test")
    return docs, queries, train, test


def disjoint_train(queries, train, test):
    held_out = {tuple(tokenize(queries[key])) for key in test}
    return {
        key: labels
        for key, labels in train.items()
        if tuple(tokenize(queries[key])) not in held_out
    }


def embeddings(model, texts):
    # Bind cached rows to the exact ordered inputs and encoder version.
    digest = hashlib.sha256(json.dumps([model.version, texts]).encode()).hexdigest()
    path = Path(f"data/scifact-{digest}.npy")
    if not path.exists():
        with ThreadPoolExecutor(max_workers=4) as pool:
            matrix = np.stack(list(pool.map(model.encode_text, texts)))
        temp = path.with_suffix(".tmp.npy")
        np.save(temp, matrix)
        temp.replace(path)
    return np.load(path, allow_pickle=False)


def rrf(lexical, semantic, constant, weight):
    """Fuse independent top-100 runs by one-based rank. Missing IDs score zero."""
    scores = defaultdict(float)
    for ranking, scale in ((lexical, 1 - weight), (semantic, weight)):
        for rank, key in enumerate(ranking, 1):
            scores[key] += scale / (constant + rank)
    return sorted(scores, key=lambda key: (-scores[key], key))


def rankings(index, text, vector, weights, settings):
    terms = prepare(text)
    stats = index.stats(text)

    def rank(weight):
        query = pb.Query(text=text, k=100, semantic_weight=weight)
        return [hit.id for hit in index.rank_prepared(query, stats, terms, vector)]

    lexical, semantic = rank(0), rank(1)
    yield "bm25", lexical
    yield "minilm", semantic
    for weight in weights:
        yield f"linear-{weight}", rank(weight)
    for c, w in settings:
        yield f"rrf-{c}-{w}", rrf(lexical, semantic, c, w)


def evaluate(index, queries, vectors, labels, weights, settings):
    scores = defaultdict(list)
    for key, relevant in labels.items():
        for mode, hits in rankings(
            index, queries[key], vectors[key], weights, settings
        ):
            scores[mode].append(metrics(hits, relevant, 10))
    return {
        mode: dict(zip(("recall@10", "ndcg@10"), np.mean(rows, axis=0), strict=True))
        for mode, rows in scores.items()
    }


def experiment():
    docs, queries, train, test = load()
    tuning = disjoint_train(queries, train, test)
    model = MiniLM("data/minilm")
    vectors = embeddings(model, list(docs.values()) + list(queries.values()))
    index = Index(model)
    for (key, text), vector in zip(docs.items(), vectors[: len(docs)], strict=True):
        index.put(key, prepare(text), vector=vector)
    qvec = dict(zip(queries, vectors[len(docs) :], strict=True))
    weights = [0.2, 0.4, 0.6, 0.8]
    settings = [(c, w) for c in (1, 10, 30, 60) for w in (0.25, 0.5, 0.75)]
    dev = evaluate(index, queries, qvec, tuning, weights, settings)
    # First grid point wins exact ties. Select before scoring the held-out queries.
    best_weight = max(weights, key=lambda w: dev[f"linear-{w}"]["ndcg@10"])
    best_rrf = max(settings, key=lambda x: dev[f"rrf-{x[0]}-{x[1]}"]["ndcg@10"])
    final = evaluate(index, queries, qvec, test, sorted({0.6, best_weight}), [best_rrf])
    return {
        "dataset": "BEIR SciFact",
        "archive_sha256": SHA256,
        "model": model.version,
        "documents": len(docs),
        "train_queries": len(train),
        "tuning_queries": len(tuning),
        "test_queries": len(test),
        "depth": 100,
        "selection": "train nDCG@10",
        "linear_weight": best_weight,
        "rrf_constant": best_rrf[0],
        "rrf_weight": best_rrf[1],
        "train": dev,
        "test": final,
    }


if __name__ == "__main__":
    print(json.dumps(experiment(), indent=2))
