# Replication and migration

The [managed gateway](../nexus/managed.py) owns one SQLite journal under an exclusive local lock. The [sample layout](../deploy/layout.json) defines two logical groups with two replicas each. Rendezvous hashing selects the group with the highest hash for a document ID and group name. Adding a replica within a group leaves ownership unchanged.

## When a write succeeds

1. The gateway serializes the update and commits its document body to the local journal.
2. A worker per member sends ordered batches. Each [replica](../nexus/replica.py) applies the documents it owns and advances its position even when a batch contains no local documents.
3. Acknowledgment requires a current copy in every logical group. Other members can catch up later.

A client deadline can expire after the journal commit. Retrying the same ID and content replaces the document and can add another journal event. Coordinate concurrent writers if ordering matters.

## Failure behavior

| Condition | Effect |
| --- | --- |
| One member fails | The gateway can select another current member of that group. |
| A group has only stale members | Reads cannot return a complete current result until the group catches up. |
| A replica has a different stream or model | It cannot serve as an interchangeable copy. |
| Gateway host fails | Service depends on recovering the gateway and journal. There is no leader election. |

Every member processes the journal stream. Historical document bodies remain in the journal, so monitor disk usage and protect [backups](deployment.md#journal-backups).

## Change the layout

Provision a fresh generation with separate replica addresses, empty stores, the same model, and certificates valid for the new names. The demo certificates cover the bundled services only. Preserve the active layout file and take a journal snapshot first.

Atomically replace `deploy/layout.json` with the candidate configuration and reload the gateway.

```sh
docker compose -f compose.managed.yaml kill -s SIGHUP gateway
docker compose -f compose.managed.yaml logs --tail 50 gateway
```

The gateway replays history into the candidate while the active generation serves traffic. Cutover requires all candidate members at the journal head with the expected model. The gateway persists the new active configuration before draining the old one. Before cutover, restoring the active file and sending SIGHUP cancels staging. After cutover, use another migration for changes.

See the [managed integration tests](../tests/test_managed.py) for failure, migration, and restart scenarios.
