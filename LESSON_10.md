# Lesson 10 · Transformer retrieval and approximate neighbors

## 1. Try an unfamiliar query

The small LSA model in [Lesson 6](LESSON_06.md) has no vocabulary for bicycle repair. We can now send a complete sentence through the [all-MiniLM-L6-v2 model](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) and use its output to search documents with different wording. The optional path uses CPU inference. The original search mode remains available.

Run from the project root after the normal setup. The first two commands install the optional Python libraries and download a specific revision of the tokenizer and ONNX weights. The files stay in ignored data/minilm. No documents or queries are sent out for inference.

```sh
make proto
.venv/bin/python -m pip install -r requirements-vector.txt
.venv/bin/python -m nexus.vectors
.venv/bin/python -m nexus.lesson_vectors
.venv/bin/python -m nexus.ann_eval
.venv/bin/python -m pytest -q tests/test_vectors.py
```

## 2. Follow one sentence

Take “How do I fix a flat tire?” The tokenizer turns the text in its original order into token IDs. The attention mask selects valid tokens. The transformer returns a vector for each token. Average those vectors and divide by the length of the result. A dot product between two unit vectors then measures their cosine similarity. For the pinned model the output has 384 coordinates. Inputs are truncated at 256 tokens including special tokens. Only the lexical index sees the entire body of a longer document.

A query that is a bag of counts loses word order. This is why the new path passes the original body through the shard when inserting or rebuilding documents. The small LRU stores up to 256 recent query embeddings in memory per model. It never stores result lists. Document updates therefore cannot leave stale results in the cache.

### [nexus/vectors.py](nexus/vectors.py)

**Line 1**  Pin the model revision and expected digests. The [model files](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41) are external assets. They are not included in Git or built into the Docker image.

```python
"""Optional MiniLM encoder and replaceable HNSW candidates."""

import hashlib
import os
import subprocess
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
FILES = {
    "tokenizer.json": "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
    "onnx/model.onnx": "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452",
}
```

**Line 19**  Check a local file by hashing its bytes. Stage each download under its destination directory so the verified file can be renamed into place. A network or digest error aborts installation.

```python
def verified(path, expected):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected


def fetch(folder):
    folder.mkdir(exist_ok=True, parents=True)
    for name, digest in FILES.items():
        dest = folder / Path(name).name
        if dest.exists() and verified(dest, digest):
            continue
        url = f"https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/{REVISION}/{name}"
        with TemporaryDirectory(dir=folder) as tmp:
            staged = Path(tmp) / dest.name
            subprocess.run(
                ["curl", "-fsSL", "--retry", "2", url, "-o", str(staged)], check=True
            )
            if not verified(staged, digest):
                raise ValueError(f"bad digest for {name}")
            # Publish verified bytes without exposing partial downloads.
            os.replace(staged, dest)
```

**Line 42**  Import optional dependencies only for this path. Verify both files again, compile the tokenizer, constrain the runtime to one intra-op CPU thread and cache repeated query encodings.

```python
class MiniLM:
    version = "minilm-mean-256:" + REVISION
    dim = 384

    def __init__(self, folder):
        import onnxruntime as ort
        from tokenizers import Tokenizer, Truncation

        for name, digest in FILES.items():
            if not verified(Path(folder) / Path(name).name, digest):
                raise ValueError(f"bad digest for {name}")
        self.tokenizer = Tokenizer.from_file(str(Path(folder) / "tokenizer.json"))
        self.tokenizer.truncation = Truncation(max_length=256)
        self.tokenizer.padding = None
        self.tokenizer = self.tokenizer.compile()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(Path(folder) / "model.onnx"),
            options,
            providers=["CPUExecutionProvider"],
        )
        self.query = lru_cache(maxsize=256)(self.encode_text)
```

**Line 66**  Use the actual ONNX input names. A leading dimension of one is the batch. Remove that dimension after inference. Average valid token states and normalize. The divisor guard avoids division by zero.

```python
    def encode_text(self, text):
        encoded = self.tokenizer.encode(text)
        fields = {
            "input_ids": encoded.ids,
            "attention_mask": encoded.attention_mask,
            "token_type_ids": encoded.type_ids,
        }
        inputs = {
            i.name: np.asarray([fields[i.name]], dtype=np.int64)
            for i in self.session.get_inputs()
        }
        hidden = self.session.run(None, inputs)[0][0]
        vector = hidden[np.asarray(encoded.attention_mask, dtype=bool)].mean(axis=0)
        return vector / (np.linalg.norm(vector) or 1)
```

**Line 82**  HNSW organizes nearby vectors as a graph. The index uses inner product for normalized vectors, M = 24 and a search budget of 384. Larger budgets can improve candidate recall while doing more work.

```python
class Graph:
    """FAISS row numbers are append-only. Track the current row for each ID."""

    def __init__(self, dim):
        import faiss

        self.graph = faiss.IndexHNSWFlat(dim, 24, faiss.METRIC_INNER_PRODUCT)
        self.graph.hnsw.efSearch = 384
        self.keys = []
        self.latest = {}
```

**Line 93**  FAISS assigns consecutive row numbers. A replacement appends a new row and updates the current row for that document ID. Over-fetch by the number of retired rows, ignore invalid IDs and stale rows, then cap the list. The module entry point only runs the fetcher.

```python
    def put(self, key, vector):
        self.graph.add(np.asarray([vector], dtype="float32"))
        self.latest[key] = len(self.keys)
        self.keys.append(key)

    def candidates(self, vector, limit):
        stale = len(self.keys) - len(self.latest)
        size = min(len(self.keys), limit + stale)
        if not size or not vector.any():
            return []
        _, rows = self.graph.search(np.asarray([vector], dtype="float32"), size)
        return [
            self.keys[i] for i in rows[0] if i >= 0 and self.latest[self.keys[i]] == i
        ][:limit]


if __name__ == "__main__":
    fetch(Path("data/minilm"))
```

## 3. Combine candidates and score them

For a hybrid query, take the union of the lexical matches and up to max(64, 4k) neighbors. Recompute the dot product against each current document vector and use the original hybrid formula. The graph can miss semantic neighbors, but every lexical candidate still gets scored. The graph is rebuilt under the shard lock when the row count exceeds 1.25 times the live document count plus 64. This limits stale rows at the cost of an occasional synchronous rebuild. Exact mode remains available by omitting --ann.

### [nexus/index.py](nexus/index.py)

**Line 64**  Keep the existing dictionaries and create a graph only when requested. The transformer needs text while the original LSA path consumes counts.

```python
class Index:
    def __init__(self, model, ann=False):
        self.graph = Graph(model.dim) if ann else None
        self.model = model
        self.postings = defaultdict(dict)
        self.forward = {}
        self.length = {}
        self.total = 0
        self.trie = Trie()
        self.vectors = {}

    def embed(self, counts, text=None):
        if hasattr(self.model, "encode_text"):
            if text is None:
                raise ValueError("transformers require original text")
            return self.model.encode_text(text)
        return self.model.encode(counts)
```

**Line 82**  Compute the embedding before mutating postings. Accept a vector prepared before the SQLite commit. Replace the old term frequencies and update the graph, rebuilding when needed.

```python
    def put(self, key, counts, text=None, vector=None):
        if vector is None:
            vector = self.embed(counts, text)
        # Remove old contributions before replacing an existing ID.
        self.total -= self.length.get(key, 0)
        for term in self.forward.get(key, ()):
            posting = self.postings[term]
            del posting[key]
            if not posting:
                del self.postings[term]
                self.trie.discard(term)
        self.forward[key] = counts
        self.length[key] = sum(counts.values())
        self.total += self.length[key]
        self.vectors[key] = vector
        if self.graph is not None:
            self.graph.put(key, vector)
            if len(self.graph.keys) > 1.25 * len(self.vectors) + 64:
                rebuilt = Graph(self.model.dim)
                for doc_id, embedding in self.vectors.items():
                    rebuilt.put(doc_id, embedding)
                self.graph = rebuilt
        for term, tf in counts.items():
            if term not in self.postings:
                self.trie.add(term)
            self.postings[term][key] = tf
```

**Line 109**  Use the same corpus statistics as in Lesson 5. Skip the vector path entirely at zero weight. When enabled, use the query cache and graph, then return only the winning Protobuf messages.

```python
    def stats(self, text):
        return pb.Stats(
            count=len(self.length),
            tokens=self.total,
            df={t: len(self.postings.get(t, ())) for t in set(tokenize(text))},
            model=self.model.version,
        )

    def rank(self, q, stats):
        scores = defaultdict(float)
        avg = stats.tokens / max(stats.count, 1)
        k1, b = 1.2, 0.75
        terms = prepare(q.text)
        for term in terms:
            df = stats.df[term]
            idf = math.log1p((stats.count - df + 0.5) / (df + 0.5))
            for key, tf in self.postings.get(term, {}).items():
                norm = 1 - b + b * self.length[key] / avg
                scores[key] += idf * tf * (1 + k1) / (tf + k1 * norm)

        weight = q.semantic_weight
        vector = None
        if weight:
            vector = (
                self.model.query(q.text)
                if hasattr(self.model, "query")
                else self.model.encode(terms)
            )
        # A semantic match may have no lexical overlap.
        candidates = self.vectors if weight else scores
        if weight and self.graph is not None:
            neighbors = self.graph.candidates(vector, max(64, 4 * q.k))
            candidates = set(neighbors).union(scores)

        def ranked_keys():
            for key in candidates:
                lexical = scores.get(key, 0.0)
                cosine = float(vector @ self.vectors[key]) if weight else 0.0
                score = lexical
                if weight:
                    score = (1 - weight) * lexical / (1 + lexical) + weight * max(
                        0, cosine
                    )
                if score > 1e-10:
                    yield -score, key, lexical, cosine

        # Unique IDs break ties. Build protobuf messages only for winners.
        return [
            pb.Hit(id=key, score=-negative, bm25=lexical, cosine=cosine)
            for negative, key, lexical, cosine in heapq.nsmallest(q.k, ranked_keys())
        ]
```

## 4. Separate relevance from neighbor recall

The first exercise pairs ten manually written questions with ten answers that deliberately use synonyms. BM25 alone got 0/10 top results correct. Hybrid and semantic-only each got 10/10 on this small contrast set. The graph can return every document at this size. This is a functional check with a strong selection bias, not evidence of general search quality.

### [nexus/lesson_vectors.py](nexus/lesson_vectors.py)

**Line 1**  The list order supplies the expected document ID for each question. Only the answer text is indexed.

```python
"""Cross-topic relevance checks using MiniLM and HNSW on a small labeled set."""

from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.vectors import MiniLM

CASES = [
    (
        "How do I fix a flat tire?",
        "Repair a punctured bicycle wheel and replace its inner tube.",
    ),
    ("Where can I borrow books?", "The public library lends novels to residents."),
    ("I forgot my password", "Recover access to your account using a reset link."),
    ("When does the train leave?", "Railway departure schedules and platform numbers."),
    ("How do I grow tomatoes?", "Planting vegetables in a sunny garden."),
    (
        "The laptop has no charge",
        "Troubleshooting a notebook battery and power adapter.",
    ),
    ("Cancel a flight", "Airline ticket refunds for passengers who cannot travel."),
    (
        "What will the weather be?",
        "Rainfall and temperature forecast for the coming week.",
    ),
    ("Take a photograph", "Camera settings for a sharp portrait."),
    ("I need a place to sleep", "Book a room at a hotel for tonight."),
]
```

**Line 30**  Use each question once per weight, request a single hit, count exact ID matches and return the totals for testing.

```python
def evaluate(folder="data/minilm"):
    model = MiniLM(folder)
    index = Index(model, ann=True)
    for i, (_, text) in enumerate(CASES):
        index.put(str(i), prepare(text), text)
    results = {}
    for weight in (0, 0.6, 1):
        correct = 0
        for i, (query, _) in enumerate(CASES):
            hits = index.rank(
                pb.Query(text=query, k=1, semantic_weight=weight), index.stats(query)
            )
            correct += int(bool(hits) and hits[0].id == str(i))
        results[weight] = correct
        print(f"weight={weight} top-1={correct}/{len(CASES)}")
    return results


if __name__ == "__main__":
    evaluate()
```

The second exercise compares the approximate candidate stage with exhaustive dot products on 10,000 synthetic normalized vectors and 100 probes. It measures neighbor recall, which differs from human relevance. With the same seed, [budget 96](benchmarks/ann-ef96.json) achieved 0.654 mean recall@10 and 0.369 ms p95. [Budget 384](benchmarks/ann.json) reached 0.964 and 2.267 ms p95. The selected setting favors recall. Measurements cover graph lookup and reranking only. They exclude text encoding, RPCs and document ingestion.

### [nexus/ann_eval.py](nexus/ann_eval.py)

**Line 1**  Generate a seeded matrix of unit vectors. Split it into documents and independent queries. Insert each document into the graph.

```python
"""Compare FAISS candidates with exhaustive search on a fixed synthetic dataset."""

import json
from time import perf_counter

import numpy as np

from nexus.vectors import Graph


def measure(count=10000, dim=384, probes=100):
    rng = np.random.default_rng(42)
    data = rng.standard_normal((count + probes, dim), dtype=np.float32)
    data /= np.linalg.norm(data, axis=1, keepdims=True)
    rows, queries = data[:count], data[count:]
    graph = Graph(dim)
    start = perf_counter()
    for i, row in enumerate(rows):
        graph.put(i, row)
    build = perf_counter() - start
```

**Line 21**  Sort all exact scores to form the reference. Search for 64 candidates per query, rerank, and count overlap in the first ten. Each missing true neighbor costs one tenth of that query's recall.

```python
    reference = np.argsort(-(queries @ rows.T), axis=1)[:, :10]
    recalls = []
    latencies = []
    for query, truth in zip(queries, reference, strict=True):
        start = perf_counter()
        candidates = graph.candidates(query, 64)
        ranked = sorted(candidates, key=lambda i: -float(query @ rows[i]))[:10]
        latencies.append((perf_counter() - start) * 1000)
        recalls.append(len(set(ranked) & set(truth)) / 10)
    return {
        "rows": count,
        "dimensions": dim,
        "queries": probes,
        "candidates": 64,
        "build_s": round(build, 3),
        "mean_recall_at_10": round(float(np.mean(recalls)), 4),
        "p95_lookup_ms": round(float(np.percentile(latencies, 95)), 3),
    }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
```

### [tests/test_vectors.py](tests/test_vectors.py)

**Line 1**  Test replacement, graph compaction, lexical preservation, truncation, embedding dimensions and a semantic regression threshold. The optional tests skip when their dependencies or weights are missing.

```python
from pathlib import Path

import numpy as np
import pytest

from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.lesson_vectors import evaluate
from nexus.model import Model
from nexus.vectors import Graph, MiniLM

pytest.importorskip("faiss")


def test_graph_filters_replaced_rows_and_handles_empty():
    graph = Graph(2)
    x, y = np.eye(2)
    assert graph.candidates(x, 2) == []
    graph.put("A", x)
    graph.put("B", x)
    graph.put("A", y)
    assert graph.candidates(x, 1) == ["B"]
    assert graph.candidates(y, 1) == ["A"]


def test_rebuild_preserves_postings():
    index = Index(Model("corpus.txt"), ann=True)
    for i in range(90):
        index.put("A", prepare("car" if i % 2 == 0 else "code"))
    assert len(index.graph.keys) < 65
    assert not index.trie.suggest("car", 1)
    assert (
        index.rank(
            pb.Query(text="code", k=1, semantic_weight=0.6), index.stats("code")
        )[0].id
        == "A"
    )


@pytest.mark.skipif(
    not Path("data/minilm/model.onnx").exists(), reason="run python -m nexus.vectors"
)
def test_minilm():
    model = MiniLM("data/minilm")
    assert len(model.tokenizer.encode("word " * 500).ids) == 256
    assert model.query("car").shape == (384,)
    assert model.query("car") @ model.query("automobile") > 0.7
    assert evaluate()[0.6] >= 8
```
