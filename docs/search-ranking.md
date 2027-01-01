# Search ranking

## Lexical retrieval

The [index](../nexus/index.py) looks up postings for each distinct query term. For a term occurring f times in a document of length L, its BM25 contribution is

```text
idf = ln(1 + (N - df + 0.5) / (df + 0.5))
contribution = idf * f * (k1 + 1) / (f + k1 * (1 - b + b * L / avgL))
```

N counts all documents, df counts documents containing the term, and avgL is the global mean token count. Nexus sums contributions using k1 = 1.2 and b = 0.75. Global statistics keep shard placement from changing the IDF. See the [numerical tests](../tests/test_bm25.py).

## Hybrid retrieval

At weight zero the score is raw BM25. At positive weight w the engine bounds the lexical component and clips negative cosine similarity.

```text
score = (1 - w) * bm25 / (1 + bm25) + w * max(0, cosine)
```

Scores across the two modes use different scales. Compare ranked results on representative queries when tuning w.

The default [LSA model](../nexus/model.py) projects TF-IDF vectors into three dimensions using singular value decomposition of the [bundled corpus](../corpus.txt). Queries entirely outside its vocabulary get no semantic signal. The small corpus makes the quick start reproducible and limits domain coverage.

## MiniLM and FAISS

Install the optional runtime and download the pinned model using curl via the asset loader.

```sh
.venv/bin/python -m pip install -r requirements-vector.txt
.venv/bin/python -m nexus.vectors
make check
```

Use `--model-dir data/minilm` on every shard or replica for MiniLM. Add `--ann` for approximate retrieval. The [managed Compose setup](deployment.md) configures the vector services. The [encoder](../nexus/vectors.py) mean-pools and normalizes 384-dimensional embeddings with a 256-token input limit. Each encoder caches up to 256 query vectors.

FAISS HNSW contributes up to max(64, 4k) vector candidates. Nexus unions these with lexical candidates and rescores the resulting set. Replacements leave obsolete rows that are filtered out until a rebuild. Higher search effort trades latency for recall. The [ANN benchmark](benchmarking.md#vector-candidate-recall) measures this separately from relevance.
