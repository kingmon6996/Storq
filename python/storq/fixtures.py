# Copyright 2026 Team Classic Clove
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
from typing import Any


def generate_sqlite_fixtures(directory: str | Path) -> dict[str, str]:
    """Create disposable SQLite fixtures for tests and examples.

    This utility creates data files only. It does not infer corruption
    causes or claim a recovery result.
    """
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)

    healthy = root / "healthy.sqlite"
    with closing(sqlite3.connect(healthy)) as connection:
        connection.execute(
            "CREATE TABLE items "
            "(id INTEGER PRIMARY KEY, name TEXT NOT NULL, quantity INTEGER)"
        )
        connection.executemany(
            "INSERT INTO items(name, quantity) VALUES (?, ?)",
            [("alpha", 1), ("beta", 2), ("gamma", 3)],
        )
        connection.commit()

    truncated = root / "truncated.sqlite"
    with closing(sqlite3.connect(truncated)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO items DEFAULT VALUES")
        connection.commit()
    truncated.write_bytes(truncated.read_bytes()[:16])

    malformed = root / "malformed.sqlite"
    malformed.write_bytes(b"not a sqlite database")

    wal = root / "wal.sqlite"
    with closing(sqlite3.connect(wal)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items(name) VALUES ('wal-data')")
        connection.commit()

    backup = root / "backup.sqlite"
    shutil.copy2(healthy, backup)

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "fixtures": {
            "healthy": str(healthy.resolve()),
            "truncated": str(truncated.resolve()),
            "malformed": str(malformed.resolve()),
            "wal": str(wal.resolve()),
            "backup": str(backup.resolve()),
        },
        "limitations": [
            "Fixtures are disposable and do not represent all SQLite corruption.",
            "The WAL fixture may be checkpointed or have sidecars removed by SQLite.",
        ],
    }
    manifest_path = root / "fixtures.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return manifest["fixtures"]
