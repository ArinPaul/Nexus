# Local deployment

Use Docker with Compose v2. Run commands at the repository root. The configurations use separate volumes. Stopping them with the commands below preserves data.

## Standalone cluster

Stop any native local cluster using port 50051 first.

```sh
docker compose config --quiet
docker build -t nexus-search:local .
docker compose up -d --no-build --wait --wait-timeout 90
docker compose ps
```

Run the [client examples](../README.md#run-locally) against port 50051. Keep plaintext RPC endpoints on a trusted local network. Use SQLite's backup API for each shard while writes are paused to capture a consistent set.

```sh
docker compose down
```

## Managed cluster

The managed image includes MiniLM and FAISS. The [Compose file](../compose.managed.yaml) provisions a gateway, four replicas, and separate client identities. The monitoring profile adds Prometheus and Grafana.

```sh
docker build --build-arg VECTORS=1 -t nexus-search:managed .
docker compose -f compose.managed.yaml --profile monitoring up -d --wait --wait-timeout 120
docker compose -f compose.managed.yaml run --rm --no-deps writer put travel "bicycle puncture repair"
docker compose -f compose.managed.yaml run --rm --no-deps reader find "flat tire" --weight 0.6
```

The host gateway listens on loopback port 51051. Inspect [gateway metrics](http://127.0.0.1:19100/metrics), [Prometheus targets](http://127.0.0.1:19090/targets), and the [Grafana dashboard](http://127.0.0.1:13000/d/nexus). If a target is unavailable, check container health and logs before interpreting query latency.

```sh
docker compose -f compose.managed.yaml --profile monitoring ps
docker compose -f compose.managed.yaml logs --tail 50 gateway
```

The demo uses short-lived development certificates and local monitoring access. Before external use, provision managed identities and rotation, restrict monitoring access, and review [alerts](../deploy/alerts.yml) and [failure behavior](replication.md).

## Journal backups

With the managed gateway running, choose unused destination filenames. The [snapshot tool](../nexus/snapshot.py) uses SQLite's online backup API and checks integrity, initialization, and journal continuity.

```sh
docker compose -f compose.managed.yaml exec gateway python -B -m nexus.snapshot /data/gateway.db /data/saved.db
docker compose -f compose.managed.yaml cp gateway:/data/saved.db ./gateway-backup.db
```

Store the copy securely off-host with the matching layout and model version. Test recovery in isolation with a stopped gateway, a fresh journal volume containing the backup as `gateway.db`, and empty replica stores. Verify replay reaches the saved event position and check known document queries before routing traffic.

## Stop managed services

```sh
docker compose -f compose.managed.yaml --profile monitoring down
```
