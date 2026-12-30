# Interactive search console

Run from the repository root with the Python environment and OpenSSL described in the [quick start](../README.md#run-locally).

```sh
make dashboard
```

Open [the dashboard](http://127.0.0.1:8791/). The default uses LSA. To use MiniLM embeddings and FAISS instead, install the [vector dependencies and assets](search-ranking.md#minilm-and-faiss) and run the following command after stopping the first instance.

```sh
make proto
OMP_NUM_THREADS=1 .venv/bin/python -m dashboard --vectors --port 8791
```

## What runs

The [Python bridge](../dashboard/__main__.py) serves the [web interface](../dashboard/app.js) on loopback. Its [cluster manager](../dashboard/cluster.py) starts a gateway and four replica servers inside a single Python process on separate loopback ports. They exchange real gRPC calls over mutual TLS. The bridge holds both reader and writer credentials. The browser uses local HTTP and has access to both roles through the demo controls.

All visitors to this local instance share a sandbox. Use sample data only. Keep the HTTP listener private. Ctrl+C closes the services and removes their temporary databases and certificates on normal shutdown. Downloaded snapshots retain document history after shutdown. Existing standalone and Docker volumes are independent.

## Demo sequence

1. In **Overview**, run a workload. The chart shows the last 48 calls for the selected method within a rolling history of 500. The horizontal axis shows sequential request IDs. P95 uses the nearest rank across the last 48 calls of all methods.
2. In **Search**, type a prefix for trie completions. Compare the same query with weights 0, 0.6, and 1. A zero weight skips vector lookup entirely. The bundled LSA model only knows words in its training corpus.
3. In **Documents**, save a new ID with a unique term. Find that term, replace the text under the same ID, and repeat the lexical search. Ownership follows the ID.
4. In **Cluster**, stop east-01 and run a workload. Failovers count secondary partition RPCs, so one search can increment the counter multiple times. Write a document, restart east-01, and watch the replica catch up. Migrating creates a fresh layout and replays the journal. The console serializes actions while it waits for cutover. Restart after nine migrations to reset the sandbox.
5. Test reader permissions. A denied write is expected and lowers the success rate. Export a verified snapshot to preserve the journal.
6. In **Benchmarks**, compare settings before interpreting results. The live workload runs 48 sequential reads. The historical files describe distinct multi-client load and vector recall experiments.

## Measurement boundaries

Startup indexes 18 documents and runs one workload. Session counts include those calls, autocomplete, and intentional permission failures. The client measures gRPC round-trip time, excluding browser and HTTP rendering. The page polls every 2.5 seconds while visible. The [Prometheus endpoint](http://127.0.0.1:8791/metrics) also includes internal replication and partition calls. For separate processes and Grafana, see [managed deployment](deployment.md#managed-cluster).
