"""Exercise concurrent writes, SQLite backup and restart in temporary storage."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from nexus import api_pb2 as pb
from nexus.server import Shard


def backup(shard, destination):
    # Exclusive creation protects any existing backup from replacement.
    with Path(destination).open("xb"):
        pass
    with shard.lock, closing(sqlite3.connect(destination)) as copy:
        shard.db.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("Backup integrity check failed")


def inspect(path):
    with closing(Shard(path, "corpus.txt")) as shard:
        index = shard.index
        return len(index.length), len(index.postings.get("car", {})), index.total


def run(folder):
    live = folder / "live.db"
    snapshot = folder / "snapshot.db"
    with closing(Shard(live, "corpus.txt")) as shard:

        def write(i):
            shard.Put(pb.Document(id=str(i), text=f"car road item{i}"), None)

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(write, range(40)))
        backup(shard, snapshot)
        shard.Put(pb.Document(id="0", text="python compiler"), None)
    return inspect(snapshot), inspect(live)


def main():
    with TemporaryDirectory() as folder:
        before, after = run(Path(folder))
        print("                  documents  car postings  tokens")
        for name, values in [("Restored backup", before), ("Restarted live", after)]:
            print(f"{name:17} {values[0]:9} {values[1]:13} {values[2]:7}")


if __name__ == "__main__":
    main()
