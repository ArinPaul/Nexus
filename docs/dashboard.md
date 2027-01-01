# Local dashboard

The [default launch](../README.md#interactive-dashboard) uses LSA. For MiniLM and FAISS, install the [vector dependencies and model](search-ranking.md#minilm-and-faiss), stop any dashboard on port 8791 and run from the repository root.

```sh
OMP_NUM_THREADS=1 .venv/bin/python -m dashboard --vectors --port 8791
```

## Session boundaries

The [HTTP bridge](../dashboard/__main__.py) serves [localhost:8791](http://127.0.0.1:8791/). Its [cluster manager](../dashboard/cluster.py) runs a gateway and four replica servers in one process. Internal gRPC calls use mutual TLS. The bridge holds both reader and writer credentials, so anyone with access to the HTTP listener can change the shared sandbox. Keep it on loopback and use sample data.

Normal shutdown removes temporary databases and certificates. Downloaded journal backups retain document history. Standalone stores and Compose volumes are independent.

## Reading the metrics

| Signal | Scope |
| --- | --- |
| Request history | Includes startup indexing, autocomplete and intentional permission failures. The session retains 500 calls. |
| Chart and p95 | The chart shows up to 48 calls for the selected method. P95 uses the last 48 calls across all methods. Timings cover client gRPC round trips and exclude HTTP and rendering. |
| Failovers | Counts secondary partition RPC attempts. A single search can increment this counter more than once. |
| Replica lag | Distance from the journal head. A lagging replica can coexist with a [readable snapshot](replication.md#snapshot-visibility). |
| Benchmarks | The session workload issues 48 sequential reads. [Load and ANN reports](benchmarking.md) and [search quality](../README.md#search-quality) come from separate runs. |

The dashboard polls every 2.5 seconds while visible. [Prometheus metrics](http://127.0.0.1:8791/metrics) include internal partition and replication calls. For separate processes and Grafana, see [managed deployment](deployment.md#managed-cluster).
