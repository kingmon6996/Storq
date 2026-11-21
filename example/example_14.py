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
                ("known-good",),
            )
            connection.commit()

        managed = storq.open_database(source)
        managed.close()
        with storq.open_database(source) as managed:
            managed.create_backup(backup_directory)
            candidate = root / "candidate.sqlite"
            managed.restore_backup_to(candidate, backup_directory)

            verification = managed.verify_recovered_candidate(candidate)
            print("Verification:", verification["status"],
                  verification["integrity_check"],
                  verification["foreign_key_check"])

            managed.close()
            promotion = managed.promote_recovered_candidate(
                candidate,
                rollback_directory=root / "rollbacks",
            )
            print("Promotion:", promotion["status"],
                  promotion["promoted"])
            print("Rollback:", promotion["rollback"])


if __name__ == "__main__":
    main()
