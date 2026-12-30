# Lesson 6 · Semantic and hybrid retrieval

Why does searching for automobile retrieve a document containing only car, road and driver? This experiment reuses the actual ranker from [Lesson 2](LESSON_02.md) and changes how much credit comes from semantic similarity. Run from the repository root.

```sh
.venv/bin/python -m nexus.lesson_semantic
.venv/bin/python -m pytest -q tests/test_lesson_semantic.py
```

## 1. Learn a small vector space

Each line of [corpus.txt](corpus.txt) is a training document. The seven searchable documents below are a separate collection. The 12 training examples were designed around vehicles, software and retrieval. This is a small LSA demonstration, with no pretrained transformer or external model download.

```python
"""Learn a common latent space from one training document per line."""

import hashlib
import re
from collections import Counter
from pathlib import Path

import numpy as np


def tokenize(text):
    return re.findall(r"\w+", text.casefold())


class Model:
    def __init__(self, path):
        raw = Path(path).read_bytes()
        self.version = hashlib.sha256(raw).hexdigest()
        rows = [Counter(tokenize(line)) for line in raw.decode().splitlines()]
        words = sorted(set().union(*rows))
        if not words:
            raise ValueError("empty training vocabulary")
        # Dense SVD is intended for small training sets.
        if len(rows) * len(words) > 5_000_000:
            raise ValueError("training matrix too large")
        matrix = np.array([[row[w] for w in words] for row in rows], dtype=float)
        idf = 1 + np.log((1 + len(rows)) / (1 + (matrix > 0).sum(axis=0)))
        _, _, vt = np.linalg.svd(matrix * idf, full_matrices=False)
        self.basis = dict(zip(words, vt[:3].T * idf[:, None]))
        self.dim = min(3, len(vt))

    def encode(self, terms):
        vector = np.zeros(self.dim)
        for word, count in Counter(terms).items():
            if word in self.basis:
                vector += count * self.basis[word]
        return vector / (np.linalg.norm(vector) or 1)
```

1. Tokenize after case folding. Count token occurrences in each line. A sorted vocabulary gives each term a stable column. The SHA-256 digest identifies the training bytes for the shard consistency check.
2. Build a matrix with one row per training document and one column per word. A 1 in row zero's car column means car occurs once. The five-million-cell guard limits the dense training matrix. SVD requires additional memory.
3. Count how many rows contain each word using the Boolean matrix comparison. Multiply each column by its smoothed IDF, 1 + ln((1 + rows) / (1 + document frequency)). Car appears in two rows, so its weight is 1 + ln(13/3) ≈ 2.4663. This is a different formula from the BM25 IDF.
4. Singular value decomposition factors the weighted matrix X into U Σ Vᵀ. NumPy returns all three. The two underscores discard U and the singular values after fitting. Keeping three rows of Vᵀ and transposing gives each word three coordinates. Multiplying the rows by IDF means a new count vector projects as counts × IDF × V₃. Related terms can point in a similar direction even when their spelling differs.
5. To encode text, sum the word vectors with multiplicity. Dividing by the Euclidean length makes nonzero vectors unit length. An all-unknown input remains zero. The signs of coordinates may vary by numerical library. Apply the same basis to both sides.

## 2. Score a document

Cosine similarity is the dot product divided by both vector lengths. Since the vectors are normalized, the @ operator alone gives the similarity. The engine assigns a dot product of zero for a zero vector. Pure lexical search returns raw BM25. Hybrid scoring uses the following computation.

```python
lexical_component = bm25 / (1 + bm25)
semantic_component = max(0, cosine)
score = (1 - weight) * lexical_component + weight * semantic_component
```

For car and document A, BM25 is 1.640422 and cosine is 0.999844. At weight 0.6 the result is about 0.848415. For B the lexical component is zero, but similarity alone contributes about 0.599905. These scores order hits within a query. They are not probabilities.

## 3. Measure relevance separately from latency

Recall@2 is the fraction of the relevant set retrieved in the first two slots. Binary nDCG@2 rewards an early relevant result. Rank one gets 1, rank two gets 1 / log₂(3) ≈ 0.631. Divide their sum by the best achievable sum for that query. A single relevant item at rank two gives recall 1 and nDCG about 0.631. Average the six queries equally.

```text
automobile: [-0.9227 -0.      0.3856]
A: [-0.9087 -0.      0.4174]
cosine=0.999397

weight=0
automobile   []
software     []
retrieval    []
python       ['C']
bicycle      ['G']
car          ['A']
mean recall@2=0.500  nDCG@2=0.500

weight=0.6
automobile   ['B', 'A']
software     ['C', 'D']
retrieval    ['F', 'E']
python       ['C', 'D']
bicycle      ['G']
car          ['A', 'B']
mean recall@2=1.000  nDCG@2=1.000

weight=1
automobile   ['B', 'A']
software     ['C', 'D']
retrieval    ['F', 'E']
python       ['C', 'D']
bicycle      []
car          ['A', 'B']
mean recall@2=0.833  nDCG@2=0.833
A: BM25=1.640422 cos=0.999844 score=0.848415
B: BM25=0.000000 cos=0.999842 score=0.599905
```

Bicycle and repair are both missing from the training vocabulary. Semantic-only retrieval therefore misses G. BM25 preserves the literal match. All six hybrid cases scored 1 on these two metrics, although the second result for python is irrelevant under our labels. A precision metric would penalize that extra result. The judgments are illustrative, overlap training concepts and do not demonstrate generalization. A defensible next evaluation freezes a larger held-out query set before tuning the weight.

## Walk through the [complete program](nexus/lesson_semantic.py)

**Line 1**  Import numerical tools and the actual search classes. Define seven documents and six sets of relevant IDs. A set supports fast membership checks.

```python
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
```

**Line 31**  Build rank discounts from zero-based positions. Keep positions whose IDs are labeled relevant. The labels here are nonempty and the ranker returns unique IDs. Slice discounts to the number of relevant items to obtain the ideal gain.

```python
def metrics(ids, relevant, k):
    discounts = [1 / math.log2(i + 2) for i in range(k)]
    found = [i for i, key in enumerate(ids[:k]) if key in relevant]
    recall = len(found) / len(relevant)
    dcg = sum(discounts[i] for i in found)
    ideal = sum(discounts[: len(relevant)])
    return recall, dcg / ideal
```

**Line 40**  Prepare counts for each document. Construct the same Protobuf query used over gRPC and pass collection statistics to the ranker. This small exercise runs in one process.

```python
def collection():
    index = Index(Model("corpus.txt"))
    for key, text in DOCUMENTS.items():
        index.put(key, prepare(text))
    return index


def search(index, text, weight, k=2):
    query = pb.Query(text=text, k=k, semantic_weight=weight)
    return index.rank(query, index.stats(text))
```

**Line 52**  Inspect the query and document coordinates. Loop through lexical, hybrid and semantic weights. Store the two metrics for each query and average each column. Finally print both score components for car.

```python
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
```

## Read the [tests](tests/test_lesson_semantic.py)

Check rank discounts with known answers, compare unknown and known terms, and independently recompute one hybrid score. The tests avoid depending on SVD coordinate signs.

```python
import math

import numpy as np
import pytest

from nexus.lesson_semantic import collection, metrics, search


def test_metrics_reward_early_hits():
    assert metrics([], {"A"}, 2) == (0, 0)
    assert metrics(["B", "A"], {"A"}, 2) == pytest.approx((1, 1 / math.log2(3)))
    assert metrics(["A", "B"], {"B", "A", "C"}, 2) == pytest.approx((2 / 3, 1))


def test_semantic_recall_and_unknown_words():
    index = collection()
    assert not search(index, "automobile", 0)
    assert {h.id for h in search(index, "automobile", 0.6)} == {"A", "B"}
    assert not np.any(index.vectors["G"])
    assert not search(index, "bicycle", 1)
    assert search(index, "bicycle", 0.6)[0].id == "G"


def test_hybrid_formula():
    index = collection()
    hit = search(index, "car", 0.6)[0]
    assert hit.id == "A"
    assert np.linalg.norm(index.vectors["A"]) == pytest.approx(1)
    assert hit.score == pytest.approx(
        0.4 * hit.bm25 / (1 + hit.bm25) + 0.6 * hit.cosine
    )
```
