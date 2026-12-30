# Public demo on Hugging Face Spaces

The [Docker Space](../deploy/huggingface/Dockerfile) serves a shared, read-only search collection. It runs a gateway and four mTLS replica endpoints inside one Python process. This demonstrates distributed request routing on one host. The separate [managed deployment](deployment.md) runs multiple service containers.

## Preview the exact upload

From the repository root with Python 3.13, Docker, and the [local environment](../README.md#run-locally) available, run the following commands.

```sh
make space-image
docker run --rm -d --name nexus-space-preview --cpus=2 -p 127.0.0.1:8792:7860 nexus-search:space
.venv/bin/python deploy/huggingface/smoke.py http://127.0.0.1:8792
```

Open [the preview](http://127.0.0.1:8792/#search). Stop it with `docker stop nexus-space-preview`. The smoke check starts a workload and tests throttling. Run it against an isolated instance.

The build installs the pinned Python packages and verifies MiniLM assets. The [catalog builder](../dashboard/catalog.py) combines 18 examples and 2,030 CPython standard library excerpts. It normalizes whitespace, truncates longer docstrings, and adds API names. The running image serves the bundled Python license at `/python-license`. Vectors are encoded at build time. On startup the cluster rebuilds the journal, postings, prefix tries and FAISS graphs. Queries still use live model inference.

## Publish once

```sh
.venv/bin/python -m pip install huggingface-hub==2.8.0
.venv/bin/hf auth login
.venv/bin/hf auth whoami
make space-publish
```

Use an account with permission to create a public Space. The [publisher](../deploy/huggingface/publish.py) requests CPU Basic and creates `<signed-in-user>/nexus-search`. It refuses a name collision. It uploads only the [selected application files](../deploy/huggingface/package.py), polls the Space runtime and checks `/healthz`. Copy the reported HTTPS link to your portfolio after checking it in a signed-out browser.

If the Space already contains this deployment, update it explicitly.

```sh
.venv/bin/python -m deploy.huggingface.publish --update YOUR_USERNAME/nexus-search
```

The publisher checks the target and uses the current commit as the upload parent. For a failed build, inspect the Space build logs. For a runtime error, inspect the container logs. Redeploy a known working revision to roll back. A free Space can sleep after inactivity and may take time to resume. See [hardware and sleep settings](https://huggingface.co/docs/hub/spaces-gpus) and [Docker Spaces](https://huggingface.co/docs/hub/spaces-sdks-docker).

## Optional continuous deployment

After the first deployment, configure the GitHub repository Actions secret `HF_TOKEN` with a fine-grained token limited to the target Space. Set the Actions variable `HF_SPACE` to `YOUR_USERNAME/nexus-search`. Set the variable last to enable publishing. The [workflow](../.github/workflows/check.yaml) tests the engine, builds the Space image and exercises the public API before updating the Space on pushes to main. Pull requests have no publishing step. Remove the variable to disable deployment.

## Visitor boundaries

- Public search and autocomplete use the shared collection. Document previews build a one-request index. Only use sample data. The public request history masks search text. Internal inference caches can temporarily retain query strings.
- The gateway and replicas use loopback. Visitors cannot invoke the local dashboard's writer, snapshot export, migration, or stop controls. The cluster exercise plays back an isolated build-time test. The live counters refer to the running search demo.
- Request bodies are limited to 8 KiB. The process shares operation limits across visitors, including one 48-call workload every 15 seconds. An HTTP 429 means the shared quota is busy.
- The public service exposes readiness and dashboard aggregates. Raw process metrics remain in the local dashboard. The historical benchmark cards use separate recorded workloads.
