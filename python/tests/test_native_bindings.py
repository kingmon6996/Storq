import sqlite3
from contextlib import closing
from pathlib import Path

import storq


def test_inspect_format_initializes_native_inspector(tmp_path):
    database = tmp_path / "sample.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")

    result = storq.inspect_format(database)

    assert result.format == storq._native.DatabaseFormat.SQLite
    assert result.header_valid
    assert result.structure_valid


def test_transaction_oracle_history_returns_bound_records():
    config = storq.WorkloadConfig()
    config.random_seed = 7
    config.operation_count = 2
    config.transaction_count = 1
    transaction = storq.TransactionGenerator(config).generate()[0]

    oracle = storq.TransactionOracle()
    oracle.register_transaction(transaction)
    oracle.record_commit(transaction.transaction_id, True)

    history = oracle.history
    assert len(history) == 1
    assert history[0].transaction_id == transaction.transaction_id
    assert history[0].expected_state == storq._native.ExpectedTransactionState.Committed


def test_managed_sqlite_connection_crud_and_transactions(tmp_path):
    database = tmp_path / "managed.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")

    with storq.open_database(database) as managed:
        managed.execute(
            "INSERT INTO items(name) VALUES (?)",
            "first",
        )
        assert managed.fetchone(
            "SELECT name FROM items WHERE id = 1"
        ) == ["first"]

        with managed.transaction() as transaction:
            transaction.execute(
                "INSERT INTO items(name) VALUES (:name)",
                {"name": "second"},
            )
            assert transaction.fetchall(
                "SELECT name FROM items WHERE name = :name",
                {"name": "second"},
            ) == [["second"]]

        try:
            with managed.transaction():
                managed.execute(
                    "INSERT INTO items(name) VALUES (?)",
                    "rolled-back",
                )
                raise RuntimeError("rollback test")
        except RuntimeError:
            pass

        assert managed.quick_check() == ["ok"]
        assert managed.fetchone(
            "SELECT name FROM items WHERE name = ?",
            "rolled-back",
        ) is None

    assert not managed.is_open


def test_managed_sqlite_read_only_rejects_writes(tmp_path):
    database = tmp_path / "readonly.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    with storq.open_database(database, read_only=True) as managed:
        assert managed.is_open
        try:
            managed.execute("INSERT INTO items DEFAULT VALUES")
        except (storq._native.StorqNativeError, ValueError):
            pass
        else:
            raise AssertionError("read-only managed connection accepted a write")


def test_managed_sqlite_verified_backup_generations(tmp_path):
    database = tmp_path / "backed-up.sqlite"
    backup_directory = tmp_path / "backups"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")

    with storq.open_database(database) as managed:
        managed.execute("INSERT INTO items(name) VALUES (?)", "first")
        first = managed.create_backup(backup_directory, retain=2)
        managed.execute("INSERT INTO items(name) VALUES (?)", "second")
        second = managed.create_backup(backup_directory, retain=2)

        assert first["verified"] is True
        assert second["verified"] is True
        assert first["generation"] != second["generation"]
        assert len(managed.list_verified_backups(backup_directory)) == 2

        backed_up = sqlite3.connect(first["backup"])
        try:
            rows = backed_up.execute("SELECT name FROM items").fetchall()
            assert rows == [("first",)]
        finally:
            backed_up.close()

        managed.execute("INSERT INTO items(name) VALUES (?)", "third")
        managed.create_backup(backup_directory, retain=2)
        assert len(managed.list_verified_backups(backup_directory)) == 2
