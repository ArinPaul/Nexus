# Request flow and storage

The [public API](../nexus/api.proto) separates client operations from internal partition RPCs. The [local launcher](../nexus/local.py) starts two shard processes on loopback ports 50052 and 50053 and a coordinator on 50051.

## Write path

1. The [coordinator](../nexus/server.py) hashes the UTF-8 document ID with an eight-byte BLAKE2b digest. The unsigned big-endian value modulo the shard count selects a position in the ordered address list.
2. The selected shard persists the document in SQLite. It maintains postings, document lengths, term frequencies, a prefix trie, and vectors in memory. Replacing a document removes its old contributions.
3. On restart the shard rebuilds the [index](../nexus/index.py) from stored documents. Allow time and memory for this rebuild when sizing a shard.

Changing the standalone shard count or address order can redirect a replacement to the wrong database. Export and reindex into fresh stores for topology changes, or use [managed migration](replication.md).

## Read path

1. For a search, the coordinator requests `Describe` from every shard. It sums document counts, token totals, and query-term document frequencies and checks model compatibility.
2. Each shard receives a `Rank` request with the shared statistics and returns at most k hits. The [scoring rules](search-ranking.md) are identical across shards.
3. The coordinator sorts by descending score and breaks ties by ascending document ID. A hit outside a shard's top k already has k local hits ahead of it, so it cannot enter the global top k under that ordering. Approximate retrieval can still miss a candidate before ranking.
4. For autocomplete, shards look up a prefix in their tries. The coordinator merges, deduplicates, and limits the sorted terms.

The coordinator fails incomplete reads when a required partition is unavailable. Standalone mode provides no cross-shard transaction. The [coordinator](../nexus/server.py) shares a three-second budget across downstream calls, bounded by the client deadline. Standalone searches check the write counter after collecting statistics and after ranking. A changed counter forces a retry, with at most three attempts. Managed searches [pin one published position](replication.md#snapshot-visibility) across both rounds.

See [sharding tests](../tests/test_sharding.py) and [recovery tests](../tests/test_recovery.py).
