import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import storq


def main() -> None:
    with TemporaryDirectory() as directory:
        database = Path(directory) / "sample.sqlite"
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")

        with storq.Runtime() as runtime:
            print("Runtime:", runtime.state)

        config = storq.AdapterConfig()
        config.database_path = str(database)
        adapter = storq.SQLiteAdapter()
        adapter.initialize(config)
        try:
            print("Adapter:", adapter.name, adapter.engine, adapter.state)
            print("Can open:", adapter.can_open(str(database)))
        finally:
            adapter.shutdown()

        metadata = storq.SQLiteInspector().inspect(str(database))
        print("SQLite metadata:", metadata.page_size, metadata.page_count)

        inspection = storq.inspect_format(database)
        print(
            "Format inspection:",
            inspection.format,
            inspection.header_valid,
            inspection.structure_valid,
        )


if __name__ == "__main__":
    main()
