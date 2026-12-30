# Nexus on Hugging Face Spaces

[Open the live search playground](https://arinpaul56-nexus-search.static.hf.space/#search) · [Space repository](https://huggingface.co/spaces/ArinPaul56/nexus-search)

The demo uses a [free Static Space](https://huggingface.co/docs/hub/spaces-sdks-static). Creating a Docker Space required PRO for this deployment. No paid hardware or running backend is needed for the public link.

## Browser execution

The [exporter](../deploy/static/export.py) starts an isolated Nexus instance with external networking disabled. It records the replica positions after indexing 2,048 documents. It exports MiniLM embeddings for documents, sample queries and a finite vocabulary. Each vector is quantized to signed bytes and normalized after loading.

The [browser implementation](../deploy/static/browser.js) constructs postings and a prefix trie in memory. It uses exact vector scans over the quantized catalog. Custom queries average available term vectors when no precomputed phrase matches. Unknown terms can still match lexically. The document preview stays in the tab. Browser timings reflect that device. The cluster snapshot, gRPC failover trace and historical benchmark runs are recorded separately.

## Rebuild and deploy

Use Docker, Node.js and the Python environment described in [local setup](../README.md#run-locally). Run these commands from the repository root.

```sh
make space-image
make space-export
out=$(mktemp -d)
.venv/bin/python -m deploy.static.publish --output "$out/site"
node deploy/static/check.cjs "$out/site/collection.json"
.venv/bin/python -m http.server --bind 127.0.0.1 --directory "$out/site" 8080
```

After checking the local preview and stopping it with Ctrl+C, authenticate and update an existing public Static Space you control.

```sh
.venv/bin/python -m pip install huggingface-hub==2.8.0
.venv/bin/hf auth login
make space-publish HF_SPACE=YOUR_USERNAME/nexus-search
```

The [publisher](../deploy/static/publish.py) uploads only the static bundle. For optional automated updates configure the GitHub Actions secret `HF_TOKEN` with a token scoped to the Space and the variable `HF_SPACE` with its full identifier. The [workflow](../.github/workflows/check.yaml) publishes only after tests on pushes to main. Leave the variable unset to disable automatic updates.

## Full server preview on your machine

From the repository root with Python 3.13, Docker, and the [local environment](../README.md#run-locally) available, run the following commands.

```sh
make space-image
docker run --rm -d --name nexus-space-preview --cpus=2 -p 127.0.0.1:8792:7860 nexus-search:space
.venv/bin/python deploy/huggingface/smoke.py http://127.0.0.1:8792
```

Open [the preview](http://127.0.0.1:8792/#search). Stop it with `docker stop nexus-space-preview`. The smoke check starts a workload and tests throttling. Run it against an isolated instance.

The build installs the pinned Python packages and verifies MiniLM assets. The [catalog builder](../dashboard/catalog.py) combines 18 examples and 2,030 CPython standard library excerpts. It normalizes whitespace, truncates longer docstrings, and adds API names. The running image serves the bundled Python license at `/python-license`. Vectors are encoded at build time. On startup the cluster rebuilds the journal, postings, prefix tries and FAISS graphs. Queries still use live model inference.

## Docker visitor boundaries

- Public search and autocomplete use the shared collection. Document previews build a one-request index. Only use sample data. The public request history masks search text. Internal inference caches can temporarily retain query strings.
- The gateway and replicas use loopback. Visitors cannot invoke the local dashboard's writer, snapshot export, migration, or stop controls. The cluster exercise plays back an isolated build-time test. The live counters refer to the running search demo.
- Request bodies are limited to 8 KiB. The process shares operation limits across visitors, including one 48-call workload every 15 seconds. An HTTP 429 means the shared quota is busy.
- The public service exposes readiness and dashboard aggregates. Raw process metrics remain in the local dashboard. The historical benchmark cards use separate recorded workloads.
