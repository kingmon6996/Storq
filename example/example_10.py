import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import storq


def main() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        database = root / "backups.sqlite"
        backup_directory = root / "backups"

        with closing(sqlite3.connect(database)) as connection:
            connection.execute(
                "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)"
            )

        with storq.open_database(database) as managed:
            managed.execute(
                "INSERT INTO items(name) VALUES (?)",
                "generation-one",
            )
            first = managed.create_backup(
                backup_directory,
                retain=7,
                full_integrity=False,
            )
            print("Created:", first["generation"], first["verified"])

            managed.execute(
                "INSERT INTO items(name) VALUES (?)",
                "generation-two",
            )
            second = managed.create_backup(backup_directory, retain=7)
            print("Created:", second["generation"], second["verified"])

        with storq.open_database(database) as managed:
            generations = managed.list_verified_backups(backup_directory)
            print("Verified generations:", len(generations))
            for generation in generations:
                print(generation["generation"], generation["created_at"])

        print(
            "Backups remain future restore candidates; promotion and recovery "
            "are not implemented by Phase 3.",
        )


if __name__ == "__main__":
    main()
