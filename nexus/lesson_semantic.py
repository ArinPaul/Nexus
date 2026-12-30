"""Explain a hybrid score and evaluate three retrieval modes."""

import math

import numpy as np

from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.model import Model

DOCUMENTS = {
    "A": "car road driver",
    "B": "vehicle highway transport",
    "C": "python code compiler",
    "D": "programming language developer",
    "E": "inverted index ranking",
    "F": "document query search",
    "G": "bicycle repair",
}
# Hand-labeled examples for this tiny collection.
JUDGMENTS = {
    "automobile": {"A", "B"},
    "software": {"C", "D"},
    "retrieval": {"E", "F"},
    "python": {"C"},
    "bicycle": {"G"},
    "car": {"A"},
}


def metrics(ids, relevant, k):
    discounts = [1 / math.log2(i + 2) for i in range(k)]
    found = [i for i, key in enumerate(ids[:k]) if key in relevant]
    recall = len(found) / len(relevant)
    dcg = sum(discounts[i] for i in found)
    ideal = sum(discounts[: len(relevant)])
    return recall, dcg / ideal


def collection():
    index = Index(Model("corpus.txt"))
    for key, text in DOCUMENTS.items():
        index.put(key, prepare(text))
    return index


def search(index, text, weight, k=2):
    query = pb.Query(text=text, k=k, semantic_weight=weight)
    return index.rank(query, index.stats(text))


def main():
    index = collection()
    vector = index.model.encode(prepare("automobile"))
    print("automobile:", np.round(vector, 4))
    print("A:", np.round(index.vectors["A"], 4))
    print(f"cosine={vector @ index.vectors['A']:.6f}")
    for weight in (0, 0.6, 1):
        rows = []
        print(f"\nweight={weight}")
        for text, labels in JUDGMENTS.items():
            hits = search(index, text, weight)
            ids = [hit.id for hit in hits]
            rows.append(metrics(ids, labels, 2))
            print(f"{text:12} {ids}")
        recall, ndcg = np.mean(rows, axis=0)
        print(f"mean recall@2={recall:.3f}  nDCG@2={ndcg:.3f}")

    for hit in search(index, "car", 0.6):
        print(
            f"{hit.id}: BM25={hit.bm25:.6f} cos={hit.cosine:.6f} score={hit.score:.6f}"
        )


if __name__ == "__main__":
    main()
