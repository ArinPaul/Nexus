---
title: Nexus Search
emoji: 🔍
colorFrom: indigo
colorTo: purple
sdk: static
app_file: index.html
models:
  - sentence-transformers/all-MiniLM-L6-v2
---
# Nexus Search

Try searching for **automobile** with semantic weights 0 and 0.6. Explore 2,048 sample documents and Python standard library excerpts. This free browser demo uses an inverted index, BM25, prefix completion and precomputed MiniLM vectors. Custom queries average known term vectors. Browser performance depends on your device.

[Benchmarks](https://arinpaul56-nexus-search.static.hf.space/#benchmarks) compares recorded BM25, MiniLM and hybrid results on 24 labeled queries and shows snapshot-read latency over 100,000 documents. Browser workload timings are measured separately.

The Cluster view shows a recorded Docker snapshot and failover exercise. Run the Python implementation locally for live gRPC, FAISS and replica controls.

[Source and architecture](https://github.com/ArinPaul/Nexus) · [Python license](https://docs.python.org/3/license.html)
