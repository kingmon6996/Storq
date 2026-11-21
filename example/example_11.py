import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import storq


def main() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / "source.sqlite"
        with closing(sqlite3.connect(source)) as connection:
            connection.execute(
                "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)"
            )

        workspace = storq.create_evidence_workspace(
            source,
            root / "isolated",
            backup_manifest={"generation": "example-backup", "verified": True},
        )
        verification = workspace.verify()
        candidate = workspace.new_candidate("candidate.sqlite")

        print("Evidence workspace:", workspace.workspace)
        print("Source unchanged:", verification["source_unchanged"])
        print("Evidence valid:", verification["evidence_valid"])
        print("Candidate reserved:", candidate)
        print("Action log:", workspace.action_log)


if __name__ == "__main__":
    main()
