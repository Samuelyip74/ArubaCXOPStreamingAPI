"""Copy a stopped, drained dual-replica outbox to a new shared-database outbox."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory


def convert(source: Path, destination: Path):
    if destination.exists():
        raise FileExistsError(destination)
    with TemporaryDirectory(dir=destination.parent) as directory:
        stage = Path(directory) / "outbox.sqlite"
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(stage)) as db:
                src.backup(db)
                cursors = dict(db.execute("SELECT target, pending FROM cursors"))
                if cursors != {"vm1": 0, "vm2": 0} or db.execute("SELECT 1 FROM frames LIMIT 1").fetchone():
                    raise ValueError("both replica queues must be drained before conversion")
                with db:
                    db.execute("DELETE FROM cursors")
                    db.execute("INSERT INTO cursors VALUES ('shared',0,0)")
        stage.chmod(0o600)
        os.link(stage, destination)  # Publish atomically without replacing a live outbox.


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    convert(args.source, args.destination)
