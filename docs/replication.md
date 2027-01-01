# Replication and migration

The [managed gateway](../nexus/managed.py) owns one SQLite journal under an exclusive local lock. The [sample layout](../deploy/layout.json) defines two logical groups with two replicas each. Rendezvous hashing selects the group with the highest hash for a document ID and group name. Adding a replica within a group leaves ownership unchanged.

## When a write succeeds

1. The gateway serializes the update and commits its document body to the local journal.
2. A worker per member sends ordered batches. Each [replica](../nexus/replica.py) applies the documents it owns and advances its position even when a batch contains no local documents.
3. Acknowledgment waits for publication of a batch covering the write. Publication requires at least one replica with the expected model at that batch boundary in every group. Other copies can catch up later.

A client deadline can expire after the journal commit. Retrying the same ID and content replaces the document and can add another journal event. Coordinate concurrent writers if ordering matters.

## Snapshot visibility

The gateway tracks three journal positions under a condition variable.

| Field | Meaning |
| --- | --- |
| `epoch` | Latest durable append announced by the gateway |
| `target` | Upper bound for the current replay round, at most eight events ahead of the published position |
| `visible` | Latest published boundary shared by the groups |

The normal invariant is `visible <= target <= epoch`. A returning replica first catches up to the published boundary. The gateway can then use it for the next round. Empty batches advance even groups that own none of the updated documents.

### Read and write locks

1. A writer takes the append mutex, commits through a dedicated SQLite connection, then briefly takes the condition lock to announce the new head. It releases the append mutex before waiting for publication. Condition waits release their lock. The gateway allows up to 32 pending writes across 48 server workers. Excess writes receive `RESOURCE_EXHAUSTED` before entering the journal.
2. Each replica serializes `Apply` calls. While readers use the current index, a writer embeds the new documents, commits the document changes and durable position together, and updates a spare index. It replays the previous batch's prepared changes into that buffer first to bring it up to date. Swapping the two index references happens under the replica read lock.
3. A search copies the group references and pins `visible` under the gateway condition. It releases the condition before sending RPCs. The same stream and position travel with both `Describe` and `Rank`, or with `Prefix` for autocomplete. A replica serves only its current or retained position. A request releases its pin in a `finally` block, including on errors.
4. When every group has one member at `target`, the gateway publishes that boundary. Existing reads may finish at the former position. A further round waits until no pin needs the older buffer. Readers arriving after publication pin the new position and do not prolong the older pin.

The design bounds snapshot storage to two indexes per replica plus a batch of prepared changes. It increases memory and index maintenance work. An old pin can delay subsequent publication, so monitor `nexus_snapshot_lag` alongside individual replica lag. The gateway can remain ready with positive snapshot lag. Reads that start after a successful write acknowledgment see at least that write's position. A concurrent read can return the previous value.

### Restart and compatibility

Only the latest replica state is durable. After a gateway restart, new reads wait for the recovered journal head to become available in every group. If a replica restarts mid-query it can lose its old buffer. A secondary can still serve the pinned position. An unavailable snapshot is an error and never silently advances one shard. Regenerate bindings with `make proto` and deploy the updated gateway and replicas together to use the optional retained-position field in `Progress`.

## Failure behavior

| Condition | Effect |
| --- | --- |
| One member fails | The gateway can select another member holding the pinned snapshot. |
| A group is behind the journal head | Reads continue at the published snapshot if every group can serve it. Without a complete snapshot the gateway returns an error. |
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

## Query encoding during replay

For a semantic query, [Shard.Rank](../nexus/server.py) briefly checks the requested position and captures the encoder under the shard lock. The encoder is shared by the two buffers. Tokenization and query inference run outside the lock. The handler then reacquires it and selects the requested position again. Keeping the first index reference across inference would risk reading a recycled buffer.

Each participating shard encodes its own query. Lexical requests skip the encoder entirely. Postings traversal, vector scoring and top-k selection still hold the lock, so broad queries can queue behind one another. The [concurrency test](../tests/test_snapshots.py) pauses encoding while a replacement publishes and verifies both the old and new results.
