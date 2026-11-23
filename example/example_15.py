"""Run a deterministic fault scenario against a disposable SQLite copy."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3

import storq


with TemporaryDirectory() as directory:
    root = Path(directory)
    source = root / "source.sqlite"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.commit()

    report = storq.run_fault_scenario(
        source,
        root / "evidence",
        [
            {"operation_id": "insert-1",
             "sql": "INSERT INTO items(name) VALUES (?)",
             "parameters": ("safe",)},
        ],
        fault=storq.FaultConfiguration(
            kind="corrupt",
            trigger_after=1,
            offset=100,
            length=1,
            seed=42,
        ),
    )
    print(report["status"], report["source_unchanged"])
    print(report["reproducibility"])
