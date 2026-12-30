"""Publish a verified, consistent backup of the managed journal for cold recovery."""

import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path


def snapshot(journal, destination):
    uri = journal.resolve().as_uri() + "?mode=ro"
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        copy = Path(tmp) / "snapshot.db"
        with (
            closing(sqlite3.connect(uri, uri=True)) as source,
            closing(sqlite3.connect(copy)) as db,
        ):
            source.backup(db, pages=256)
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("backup failed integrity check")
            if not db.execute("SELECT id,active,model FROM state").fetchone():
                raise ValueError("uninitialized journal")
            count, position = db.execute(
                "SELECT count(*),coalesce(max(seq),0) FROM events"
            ).fetchone()
            if count != position:
                raise ValueError("unexpected journal gap")
            db.execute("PRAGMA journal_mode=DELETE")
        copy.chmod(0o600)
        os.link(copy, destination)
    return position


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print("Saved through event", snapshot(args.journal, args.destination))
