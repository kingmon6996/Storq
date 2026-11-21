import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import storq


def main() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / "source.sqlite"
        backup_directory = root / "backups"

        with closing(sqlite3.connect(source)) as connection:
            connection.execute(
                "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)"
            )
            connection.execute(
                "INSERT INTO items(name) VALUES (?)",
                ("recovery point",),
            )
            connection.commit()

        with storq.open_database(source) as managed:
            manifest = managed.create_backup(
                backup_directory,
                retain=7,
                full_integrity=True,
            )
            print("Verified backup:", manifest["generation"])

            plan = managed.plan_restore(
                backup_directory,
                root / "candidate.sqlite",
            )
            print("Restore plan:", plan["status"],
                  plan["selected_generation"],
                  plan["potential_data_loss_seconds"])

            restore = managed.restore_backup_to(
                root / "candidate.sqlite",
                backup_directory,
                full_integrity=True,
            )
            print("Restore result:", restore["status"],
                  restore["candidate_sha256"])


if __name__ == "__main__":
    main()
