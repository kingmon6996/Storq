import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import storq


def main() -> None:
    with TemporaryDirectory() as directory:
        database = Path(directory) / "diagnosis.sqlite"
        with closing(sqlite3.connect(database)) as connection:
            connection.execute(
                "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)"
            )
            connection.execute(
                "INSERT INTO items(name) VALUES (?)",
                ("sample",),
            )
            connection.commit()

        before = storq.file_sha256(database)
        result = storq.diagnose_database(database)
        after = storq.file_sha256(database)

        print("Source unchanged:", before == after)
        print("Format:", result["format"])
        print("Pages:", result["pages"]["complete_analysis"],
              result["pages"]["total_pages_analyzed"])
        print("WAL:", result["wal"]["status"])
        print("Findings:", result["pages"]["findings"])


if __name__ == "__main__":
    main()
