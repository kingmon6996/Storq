import sqlite3
from contextlib import closing
from pathlib import Path
import shutil

import pytest

import storq
from storq.evidence import EvidenceWorkspace, create_evidence_workspace, file_sha256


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


def test_managed_sqlite_does_not_create_missing_database(tmp_path):
    database = tmp_path / "missing.sqlite"

    with pytest.raises(FileNotFoundError):
        storq.open_database(database)
    with pytest.raises(FileNotFoundError):
        storq.open_database(database, read_only=True)

    assert not database.exists()


def test_managed_sqlite_unhealthy_connection_blocks_writes(tmp_path):
    database = tmp_path / "unhealthy.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()

    contents = bytearray(database.read_bytes())
    contents[0] ^= 0xFF
    database.write_bytes(contents)

    with storq.open_database(database) as managed:
        assert managed.is_healthy

        with pytest.raises(ValueError):
            managed.quick_check()

        assert not managed.is_healthy
        assert "quick_check" in managed.health_error

        with pytest.raises(storq._native.StorqNativeError, match="unhealthy"):
            managed.execute("INSERT INTO items DEFAULT VALUES")


def test_managed_sqlite_failed_commit_rolls_back_without_poisoning_connection(
    tmp_path,
):
    database = tmp_path / "deferred-foreign-key.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE child (parent_id INTEGER REFERENCES parent(id) "
            "DEFERRABLE INITIALLY DEFERRED)"
        )
        connection.commit()

    with storq.open_database(database) as managed:
        managed.execute("PRAGMA foreign_keys = ON")

        with pytest.raises(storq._native.StorqNativeError):
            with managed.transaction() as transaction:
                transaction.execute(
                    "INSERT INTO child(parent_id) VALUES (?)",
                    999,
                )

        assert managed.is_healthy
        assert managed.fetchone("SELECT COUNT(*) FROM child") == [0]


def test_managed_operation_history_tracks_statement_and_transaction_outcomes(
    tmp_path,
):
    database = tmp_path / "operation-history.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")

    with storq.open_database(
        database,
        health_policy=storq.ManagedHealthPolicy(include_parameters=True),
    ) as managed:
        with managed.transaction() as transaction:
            transaction.execute(
                "INSERT INTO items(name) VALUES (?)", "tracked"
            )
            transaction.fetchall("SELECT name FROM items")

        assert len(managed.transaction_history) == 1
        completed = managed.transaction_history[0]
        assert completed.status == "committed"
        assert len(completed.operation_sequences) == 2
        insert, select = managed.operation_history
        assert insert.sequence < select.sequence
        assert insert.transaction_id == select.transaction_id
        assert insert.category == "write"
        assert insert.commit_state == "committed"
        assert insert.parameters == ("tracked",)
        if hasattr(managed.connection, "_changes"):
            assert insert.affected_rows == 1
        else:
            assert insert.affected_rows is None
        assert select.category == "read"
        assert select.commit_state == "committed"
        assert select.parameters == ()


def test_managed_operation_history_redacts_parameters_by_default(tmp_path):
    database = tmp_path / "redacted-history.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (value TEXT)")

    with storq.open_database(database) as managed:
        managed.execute("INSERT INTO items(value) VALUES (?)", "private")

        record = managed.operation_history[0]
        assert record.parameters is None
        assert record.commit_state == "committed"
        assert record.error is None


def test_managed_histories_obey_configured_limit(tmp_path):
    database = tmp_path / "limited-history.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    policy = storq.ManagedHealthPolicy(history_limit=2)
    with storq.open_database(database, health_policy=policy) as managed:
        with managed.transaction() as transaction:
            for _ in range(3):
                transaction.execute("INSERT INTO items DEFAULT VALUES")

        assert [record.sequence for record in managed.operation_history] == [2, 3]
        assert managed.transaction_history[0].operation_sequences == (2, 3)


def test_operation_history_distinguishes_constraint_failure(tmp_path):
    database = tmp_path / "constraint-history.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO items(id) VALUES (1)")
        connection.commit()

    with storq.open_database(database) as managed:
        with pytest.raises((ValueError, storq._native.StorqNativeError)):
            managed.execute("INSERT INTO items(id) VALUES (1)")

        record = managed.operation_history[-1]
        assert record.error_category == "sqlite_constraint"
        assert record.commit_state == "failed"
        assert record.outcome_uncertain is False
        assert managed.transaction_history[-1].status == "failed"


def test_failed_invariant_rolls_back_managed_transaction(tmp_path):
    database = tmp_path / "invariant.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    policy = storq.ManagedHealthPolicy(invariants=(lambda database: False,))
    with storq.open_database(database, health_policy=policy) as managed:
        with pytest.raises(storq.ManagedInvariantError) as error:
            with managed.transaction() as transaction:
                transaction.execute("INSERT INTO items DEFAULT VALUES")

        assert error.value.transaction_committed is False
        assert managed.fetchone("SELECT COUNT(*) FROM items") == [0]
        assert managed.transaction_history[0].status == "rolled_back"
        assert managed.operation_history[0].commit_state == "rolled_back"

        with pytest.raises(storq.ManagedInvariantError):
            managed.execute("INSERT INTO items DEFAULT VALUES")
        assert managed.fetchone("SELECT COUNT(*) FROM items") == [0]
        assert managed.transaction_history[-2].status == "rolled_back"


def test_post_commit_quick_check_runs_after_managed_write(tmp_path):
    database = tmp_path / "post-commit-health.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    with storq.open_database(
        database,
        health_policy=storq.ManagedHealthPolicy(mode="quick"),
    ) as managed:
        managed.execute("INSERT INTO items DEFAULT VALUES")

        assert managed.is_healthy
        assert managed.fetchone("SELECT COUNT(*) FROM items") == [1]
        assert managed.operation_history[0].commit_state == "committed"


def test_failed_custom_post_commit_check_reports_committed_write(tmp_path):
    database = tmp_path / "failed-post-commit-health.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    policy = storq.ManagedHealthPolicy(
        mode="custom",
        health_check=lambda database: False,
    )
    with storq.open_database(database, health_policy=policy) as managed:
        with pytest.raises(storq.PostCommitHealthCheckError) as error:
            managed.execute("INSERT INTO items DEFAULT VALUES")

        assert error.value.transaction_committed is True
        assert error.value.check == "custom"
        assert not managed.is_healthy
        with pytest.raises(storq._native.StorqNativeError, match="unhealthy"):
            managed.execute("INSERT INTO items DEFAULT VALUES")
        assert managed.fetchone("SELECT COUNT(*) FROM items") == [1]


def test_managed_health_policy_rejects_ignored_health_callbacks():
    with pytest.raises(ValueError, match="only valid"):
        storq.ManagedHealthPolicy(
            mode="quick",
            health_check=lambda database: True,
        )


def test_transaction_journal_status_and_restart_safe_replay(tmp_path):
    database = tmp_path / "journal-source.sqlite"
    journal_path = tmp_path / "journal-source.storq-journal"
    backup_directory = tmp_path / "journal-backups"
    candidate = tmp_path / "journal-candidate.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT, payload BLOB)"
        )
        connection.commit()

    with storq.open_database(
        database, transaction_journal=journal_path
    ) as managed:
        transaction = managed.transaction(idempotency_key="first-write")
        with transaction:
            transaction.execute(
                "INSERT INTO items(name, payload) VALUES (?, ?)",
                "first",
                b"\x00\xff",
            )
            transaction.fetchall("SELECT COUNT(*) FROM items")

        assert managed.transaction_status(
            idempotency_key="first-write"
        )["status"] == "committed"
        with pytest.raises(storq.IdempotencyKeyConflictError):
            managed.transaction(idempotency_key="first-write").begin()

        managed.execute(
            "INSERT INTO items(name, payload) VALUES (?, ?)",
            "second",
            b"two",
        )
        with pytest.raises(RuntimeError, match="rollback"):
            with managed.transaction() as rolled_back:
                rolled_back.execute(
                    "INSERT INTO items(name, payload) VALUES (?, ?)",
                    "not-committed",
                    b"no",
                )
                raise RuntimeError("rollback")

        checkpoint = managed.create_backup(backup_directory)
        assert checkpoint["recovery_point"][
            "highest_committed_transaction_sequence"
        ] == 2
        managed.execute(
            "INSERT INTO items(name, payload) VALUES (?, ?)",
            "after-checkpoint",
            b"three",
        )
        shutil.copy2(checkpoint["backup"], candidate)

        replay = managed.replay_committed_transactions(
            candidate, after=checkpoint
        )
        assert replay["complete"] is True
        assert len(replay["replayed_transaction_ids"]) == 1
        assert replay["rolled_back_transactions_skipped"] == 1

        repeated = managed.replay_committed_transactions(
            candidate, after=checkpoint
        )
        assert repeated["replayed_transaction_ids"] == []

    with closing(sqlite3.connect(candidate)) as connection:
        rows = connection.execute(
            "SELECT name, payload FROM items ORDER BY id"
        ).fetchall()
    assert rows == [
        ("first", b"\x00\xff"),
        ("second", b"two"),
        ("after-checkpoint", b"three"),
    ]
    with storq.open_database(
        database, transaction_journal=journal_path
    ) as reopened:
        assert reopened.transaction_status(
            idempotency_key="first-write"
        )["status"] == "committed"


def test_transaction_journal_rejects_unsupported_sql_before_execution(tmp_path):
    database = tmp_path / "journal-unsupported.sqlite"
    journal_path = tmp_path / "journal-unsupported.storq-journal"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (value INTEGER)")
        connection.commit()

    with storq.open_database(
        database, transaction_journal=journal_path
    ) as managed:
        transaction = managed.transaction()
        with pytest.raises(storq.JournalTransactionAbortedError):
            with transaction:
                with pytest.raises(storq.JournalUnsupportedSQLError):
                    transaction.execute(
                        "INSERT INTO items(value) VALUES (random())"
                    )
                with pytest.raises(storq.JournalTransactionAbortedError):
                    transaction.execute(
                        "INSERT INTO items(value) VALUES (?)", 1
                    )

        assert managed.transaction_status(
            transaction_id=transaction.transaction_id
        )["status"] == "rolled_back"
        assert managed.fetchone("SELECT COUNT(*) FROM items") == [0]


def test_transaction_journal_detects_torn_intent_and_blocks_writes(tmp_path):
    from storq.managed import _TransactionJournal

    database = tmp_path / "torn.sqlite"
    journal_path = tmp_path / "torn.storq-journal"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()
    journal = _TransactionJournal(journal_path)
    journal.begin("incomplete-transaction", None)
    journal.close()

    reopened = _TransactionJournal(journal_path)
    try:
        assert reopened.transaction_status(
            "incomplete-transaction"
        )["status"] == "uncertain"
        with pytest.raises(storq.JournalIncompleteError):
            reopened.begin("later-transaction", None)
    finally:
        reopened.close()
    with storq.open_database(
        database, transaction_journal=journal_path
    ) as managed:
        assert managed.fetchone("SELECT COUNT(*) FROM items") == [0]
        with pytest.raises(storq.JournalIncompleteError):
            managed.execute("INSERT INTO items DEFAULT VALUES")


def test_journal_decision_failure_reports_committed_unacknowledged_write(
    tmp_path, monkeypatch,
):
    database = tmp_path / "journal-decision-failure.sqlite"
    journal_path = tmp_path / "journal-decision-failure.storq-journal"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()

    import storq.managed as managed_module

    original_fsync = managed_module.os.fsync
    fsync_count = 0

    def fail_commit_decision_fsync(descriptor):
        nonlocal fsync_count
        fsync_count += 1
        if fsync_count == 3:
            raise OSError("simulated journal decision flush failure")
        original_fsync(descriptor)

    with storq.open_database(
        database, transaction_journal=journal_path
    ) as managed:
        monkeypatch.setattr(
            managed_module.os, "fsync", fail_commit_decision_fsync
        )
        transaction = managed.transaction()
        with pytest.raises(storq.JournalDecisionError) as error:
            with transaction:
                transaction.execute("INSERT INTO items DEFAULT VALUES")

        assert error.value.transaction_committed is True
        assert error.value.acknowledged is False
        assert managed.transaction_status(
            transaction_id=transaction.transaction_id
        )["status"] == "committed_unacknowledged"
        with pytest.raises(storq.JournalIncompleteError):
            managed.execute("INSERT INTO items DEFAULT VALUES")
        assert managed.fetchone("SELECT COUNT(*) FROM items") == [1]


def test_transaction_journal_rejects_modified_checksum(tmp_path):
    from storq.managed import _TransactionJournal

    journal_path = tmp_path / "modified.storq-journal"
    journal = _TransactionJournal(journal_path)
    journal.begin("known-transaction", None)
    journal.decide("known-transaction", "rolled_back")
    journal.close()

    content = journal_path.read_bytes()
    content = content.replace(b'"outcome":"rolled_back"', b'"outcome":"committed"')
    journal_path.write_bytes(content)
    with pytest.raises(storq.JournalCorruptionError):
        _TransactionJournal(journal_path)


def test_transaction_journal_excludes_concurrent_managed_writers(tmp_path):
    database = tmp_path / "journal-lock.sqlite"
    journal_path = tmp_path / "journal-lock.storq-journal"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()

    with storq.open_database(
        database, transaction_journal=journal_path
    ):
        with pytest.raises(storq.JournalInUseError):
            storq.ManagedSQLiteDatabase(
                database, transaction_journal=journal_path
            )


def test_read_only_database_diagnosis(tmp_path):
    database = tmp_path / "diagnosis.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items(name) VALUES (?)", ("healthy",))
        connection.commit()

    before = file_sha256(database)
    diagnosis = storq.diagnose_database(database)
    after = file_sha256(database)

    assert before == after
    assert diagnosis["format"]["header_valid"] is True
    assert diagnosis["pages"]["complete_analysis"] is True
    assert diagnosis["wal"]["status"] in {"absent", "analyzed"}


def test_database_diagnosis_reports_page_damage_without_modifying_source(tmp_path):
    database = tmp_path / "damaged.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items(name) VALUES (?)", ("data",))
        connection.commit()

    data = bytearray(database.read_bytes())
    if len(data) >= 100:
        data[100] ^= 0xff
        database.write_bytes(data)
    before = file_sha256(database)

    diagnosis = storq.diagnose_database(database)

    assert file_sha256(database) == before
    assert "pages" in diagnosis
    assert "findings" in diagnosis["pages"]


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


def test_named_recovery_point_has_verified_inventory_and_transaction_fence(
    tmp_path,
):
    database = tmp_path / "recovery-point.sqlite"
    backup_directory = tmp_path / "recovery-points"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    with storq.open_database(database) as managed:
        with managed.transaction() as transaction:
            transaction.execute("INSERT INTO items DEFAULT VALUES")
            with pytest.raises(RuntimeError, match="after the active transaction"):
                managed.create_recovery_point(
                    "inside-transaction",
                    backup_directory=backup_directory,
                )

        point = managed.create_recovery_point(
            "after-first-commit",
            transaction_id="commit-1",
            backup_directory=backup_directory,
        )

        assert point["recovery_point"] == {
            "checkpoint": "after-first-commit",
            "transaction_id": "commit-1",
            "highest_committed_transaction_sequence": None,
        }
        assert point["source_identity"]["path"] == str(database.resolve())
        assert point["source_hash"] == point["source_identity"]["main_file_sha256"]
        assert point["backup_inventory"]["sha256"] == point["backup_sha256"]
        assert point["verification_status"] == "passed"
        assert point["journal_mode"] in {"delete", "wal"}
        assert {item["suffix"] for item in point["source_sidecars"]} == {
            "-wal",
            "-shm",
            "-journal",
        }
        assert managed.list_recovery_points(backup_directory) == [point]


def test_recovery_point_retention_is_per_source_database(tmp_path):
    backup_directory = tmp_path / "shared-recovery-points"
    databases = [tmp_path / "first.sqlite", tmp_path / "second.sqlite"]
    for database in databases:
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    with storq.open_database(databases[0]) as first:
        first.create_recovery_point(
            "first-1", backup_directory=backup_directory, retain=2
        )
    with storq.open_database(databases[1]) as second:
        second.create_recovery_point(
            "second-1", backup_directory=backup_directory, retain=2
        )
    with storq.open_database(databases[0]) as first:
        first.create_recovery_point(
            "first-2", backup_directory=backup_directory, retain=1
        )
        assert len(first.list_recovery_points(backup_directory)) == 1
    with storq.open_database(databases[1]) as second:
        assert len(second.list_recovery_points(backup_directory)) == 1


def test_transaction_recovery_policy_checkpoints_only_after_commit(tmp_path):
    database = tmp_path / "transaction-policy.sqlite"
    backup_directory = tmp_path / "transaction-points"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    policy = storq.RecoveryPointPolicy(
        mode="transaction",
        backup_directory=backup_directory,
        retain=2,
    )
    with storq.open_database(database, recovery_points=policy) as managed:
        with managed.transaction() as transaction:
            transaction.execute("INSERT INTO items DEFAULT VALUES")

        points = managed.list_recovery_points(backup_directory)
        assert len(points) == 1
        assert points[0]["recovery_point"]["checkpoint"].startswith(
            "transaction-"
        )
        assert points[0]["recovery_point"]["transaction_id"]

        managed.execute("INSERT INTO items DEFAULT VALUES")
        assert len(managed.list_recovery_points(backup_directory)) == 2


def test_interval_recovery_policy_uses_transaction_threshold(tmp_path):
    database = tmp_path / "interval-policy.sqlite"
    backup_directory = tmp_path / "interval-points"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    policy = storq.RecoveryPointPolicy(
        mode="interval",
        backup_directory=backup_directory,
        interval_transactions=2,
    )
    with storq.open_database(database, recovery_points=policy) as managed:
        for _ in range(1):
            with managed.transaction() as transaction:
                transaction.execute("INSERT INTO items DEFAULT VALUES")
        assert managed.list_recovery_points(backup_directory) == []

        with managed.transaction() as transaction:
            transaction.execute("INSERT INTO items DEFAULT VALUES")
        assert len(managed.list_recovery_points(backup_directory)) == 1


def test_automatic_checkpoint_failure_reports_committed_transaction(tmp_path):
    database = tmp_path / "checkpoint-failure.sqlite"
    invalid_directory = tmp_path / "not-a-directory"
    invalid_directory.write_text("block directory creation", encoding="utf-8")
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    policy = storq.RecoveryPointPolicy(
        mode="transaction",
        backup_directory=invalid_directory,
    )
    with storq.open_database(database, recovery_points=policy) as managed:
        with pytest.raises(storq.RecoveryPointCreationError) as error:
            with managed.transaction() as transaction:
                transaction.execute("INSERT INTO items DEFAULT VALUES")

        assert error.value.transaction_committed is True
        assert error.value.transaction_id
        assert managed.fetchone("SELECT COUNT(*) FROM items") == [1]


def test_recovery_point_policy_validates_intervals():
    with pytest.raises(ValueError):
        storq.RecoveryPointPolicy(mode="interval")
    with pytest.raises(ValueError):
        storq.RecoveryPointPolicy(mode="interval", interval_transactions=0)
    with pytest.raises(ValueError):
        storq.RecoveryPointPolicy(retain=0)


def test_verified_backup_restore_writes_distinct_candidate(tmp_path):
    database = tmp_path / "source.sqlite"
    backup_directory = tmp_path / "backups"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items(name) VALUES (?)", ("before",))
        connection.commit()

    with storq.open_database(database) as managed:
        first = managed.create_backup(backup_directory)
        managed.execute("INSERT INTO items(name) VALUES (?)", "after")
        second = managed.create_backup(backup_directory)
        source_hash = file_sha256(database)

        plan = managed.plan_restore(backup_directory)
        assert plan["status"] == "ready"
        assert plan["selected_generation"] == second["generation"]

        candidate = tmp_path / "recovered.sqlite"
        result = managed.restore_backup_to(candidate, backup_directory)

        assert result["status"] == "restored"
        assert result["source_modified"] is False
        assert result["selected_generation"] == second["generation"]
        assert candidate.exists()
        assert candidate.resolve() != database.resolve()
        assert file_sha256(database) == source_hash

        with closing(sqlite3.connect(candidate)) as restored:
            rows = restored.execute("SELECT name FROM items").fetchall()
            assert rows == [("before",), ("after",)]

        try:
            managed.restore_backup_to(database, backup_directory)
        except ValueError:
            pass
        else:
            raise AssertionError("Restore attempted to overwrite the source")


def test_wal_snapshot_manifest_reports_hashed_sidecars_and_standalone_backup(
    tmp_path,
):
    database = tmp_path / "wal-source.sqlite"
    backup_directory = tmp_path / "wal-backups"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items(name) VALUES ('wal-row')")
        connection.commit()
        connection.execute("PRAGMA wal_autocheckpoint=0")

    with storq.open_database(database) as managed:
        managed.execute("INSERT INTO items(name) VALUES ('managed-wal-row')")
        point = managed.create_backup(backup_directory)

    assert point["journal_mode"] == "wal"
    assert point["backup_sidecar_state"]["present_suffixes"] == []
    assert {item["suffix"] for item in point["source_sidecars"]} == {
        "-wal", "-shm", "-journal"
    }
    assert all(
        "sha256" in item if item["present"] else "sha256" not in item
        for item in point["source_sidecars"]
    )
    with closing(sqlite3.connect(point["backup"])) as backup:
        assert backup.execute(
            "SELECT name FROM items ORDER BY name"
        ).fetchall() == [("managed-wal-row",), ("wal-row",)]


def test_candidate_sidecar_blocks_verification(tmp_path):
    database = tmp_path / "candidate-sidecar-source.sqlite"
    candidate = tmp_path / "candidate-sidecar.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()
    with closing(sqlite3.connect(candidate)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()
    candidate.with_name(candidate.name + "-wal").write_bytes(b"untrusted")

    with storq.open_database(database) as managed:
        verification = managed.verify_recovered_candidate(candidate)

    assert verification["status"] == "failed"
    assert verification["candidate_sidecar_state"]["wal_present"] is True
    assert any(
        "sidecars" in limitation
        for limitation in verification["limitations"]
    )


def test_recovery_policy_validation_defaults_and_observe(tmp_path):
    database = tmp_path / "policy-observe.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()

    with pytest.raises(ValueError):
        storq.RecoveryPolicy(mode="automatic")
    with pytest.raises(TypeError):
        storq.RecoveryPolicy(preserve_damage="yes")

    policy = storq.RecoveryPolicy()
    assert policy.mode == "observe"
    with storq.open_database(database, recovery=policy) as managed:
        result = managed.execute_recovery_policy()
        assert result["policy"] == "observe"
        assert result["promoted"] is False
        assert result["candidate"] is None
        assert managed.recovery_result.status == "healthy"


def test_prepare_candidate_policy_creates_candidate_without_promotion(tmp_path):
    database = tmp_path / "policy-prepare.sqlite"
    backup_directory = tmp_path / "policy-backups"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()

    with storq.open_database(database) as managed:
        managed.create_backup(backup_directory)

    damaged = bytearray(database.read_bytes())
    damaged[0] ^= 0xFF
    database.write_bytes(damaged)

    policy = storq.RecoveryPolicy(mode="prepare_candidate")
    with storq.open_database(database, recovery=policy) as managed:
        result = managed.execute_recovery_policy(
            backup_directory=backup_directory
        )
        assert result["policy"] == "prepare_candidate"
        assert result["promoted"] is False
        assert result["status"] in {"recovery_ready", "recovery_failed"}
        if result["status"] == "recovery_ready":
            assert Path(result["candidate"]).is_file()


def test_fail_closed_and_promote_verified_block_safe_promotion(tmp_path):
    database = tmp_path / "policy-fail-closed.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()

    with storq.open_database(
        database, recovery=storq.RecoveryPolicy(mode="fail_closed")
    ) as managed:
        result = managed.execute_recovery_policy()
        assert result["status"] == "recovery_failed"
        assert result["promoted"] is False
        assert not managed.is_healthy

    promoted_policy = storq.RecoveryPolicy(mode="promote_verified")
    with storq.open_database(database, recovery=promoted_policy) as managed:
        blocked = managed.execute_recovery_policy(
            backup_directory=tmp_path / "missing-backups"
        )
        assert blocked["promoted"] is False
        assert blocked["status"] in {
            "blocked",
            "recovery_failed",
            "incomplete",
        }


def test_recovery_trigger_prepares_verified_candidate_without_source_changes(
    tmp_path,
):
    database = tmp_path / "trigger-source.sqlite"
    backup_directory = tmp_path / "trigger-backups"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items(name) VALUES ('verified')")
        connection.commit()

    with storq.open_database(database) as managed:
        point = managed.create_backup(backup_directory)

    damaged = bytearray(database.read_bytes())
    damaged[0] ^= 0xFF
    database.write_bytes(damaged)
    damaged_hash = file_sha256(database)

    with storq.open_database(database) as managed:
        result = managed.prepare_recovery_candidate(
            backup_directory=backup_directory
        )

        assert result.status == "recovery_ready", (
            result, managed.recovery_action_log
        )
        assert result.selected_point["generation"] == point["generation"]
        assert result.elapsed_data_loss_seconds is not None
        assert result.verification_evidence["verification"]["status"] == "passed"
        assert Path(result.candidate_path).is_file()
        assert file_sha256(database) == damaged_hash
        assert result.action_log[-1]["action"] == "candidate_verified"


def test_external_sqlite_write_marks_managed_recovery_inconclusive(tmp_path):
    database = tmp_path / "external-change.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()

    with storq.open_database(database) as managed:
        managed.execute("INSERT INTO items DEFAULT VALUES")
        with closing(sqlite3.connect(database)) as external:
            external.execute("INSERT INTO items DEFAULT VALUES")
            external.commit()

        with pytest.raises(storq.ExternalDatabaseModificationError):
            managed.execute("INSERT INTO items DEFAULT VALUES")
        with managed.transaction() as transaction:
            assert transaction.fetchone("SELECT COUNT(*) FROM items") == [2]
        assert managed.recovery_result.status == "inconclusive"
        assert managed.prepare_recovery_candidate().status == "inconclusive"


def test_restore_rejects_tampered_backup_generation(tmp_path):
    database = tmp_path / "source.sqlite"
    backup_directory = tmp_path / "backups"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")

    with storq.open_database(database) as managed:
        manifest = managed.create_backup(backup_directory)
        backup = Path(manifest["backup"])
        data = bytearray(backup.read_bytes())
        data[-1] ^= 0xff
        backup.write_bytes(data)

        assert managed.list_verified_backups(backup_directory) == []
        plan = managed.plan_restore(backup_directory)
        assert plan["status"] == "incomplete"
        assert plan["selected_generation"] is None


def test_phase7_restore_replays_once_and_blocks_incomplete_promotion(tmp_path):
    database = tmp_path / "phase7-source.sqlite"
    journal_path = tmp_path / "phase7.storq-journal"
    backup_directory = tmp_path / "phase7-backups"
    candidate = tmp_path / "phase7-candidate.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)"
        )
        connection.execute("INSERT INTO items(name) VALUES ('before')")
        connection.commit()

    with storq.open_database(
        database, transaction_journal=journal_path
    ) as managed:
        point = managed.create_backup(backup_directory)
        with managed.transaction(idempotency_key="phase7-after") as transaction:
            transaction.execute(
                "INSERT INTO items(name) VALUES (?)",
                "after",
            )

        result = managed.restore_recovery_candidate(
            point,
            candidate,
            full_integrity=True,
            check_foreign_keys=True,
        )

        assert result["status"] == "passed"
        assert result["complete"] is True
        assert result["replay"]["replayed_transaction_ids"]
        with closing(sqlite3.connect(candidate)) as recovered:
            rows = recovered.execute(
                "SELECT name FROM items ORDER BY name"
            ).fetchall()
        assert rows == [("after",), ("before",)]

        repeated = managed.replay_committed_transactions(
            candidate,
            after=point,
        )
        assert repeated["complete"] is True
        assert repeated["replayed_transaction_ids"] == []
        with closing(sqlite3.connect(candidate)) as recovered:
            rows = recovered.execute(
                "SELECT name FROM items ORDER BY name"
            ).fetchall()
        assert rows == [("after",), ("before",)]

        managed.close()
        blocked = managed.promote_recovered_candidate(
            candidate,
            recovery_result={
                "status": "failed",
                "complete": False,
            },
        )
        assert blocked["promoted"] is False
        assert blocked["status"] == "blocked"


def test_independent_verification_uses_evidence_workspace(tmp_path):
    source = tmp_path / "independent-source.sqlite"
    candidate = tmp_path / "independent-candidate.sqlite"
    evidence_root = tmp_path / "independent-evidence"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items(name) VALUES ('safe')")
        connection.commit()
    with closing(sqlite3.connect(candidate)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items(name) VALUES ('safe')")
        connection.commit()

    with storq.open_database(source) as managed:
        managed.close()
    with storq.open_database(source) as managed:
        managed.close()
        report = storq.create_evidence_workspace(
            source,
            evidence_root,
        )
        verification = report.verify()
        assert verification["source_unchanged"] is True
        assert verification["evidence_valid"] is True
        report_entry = report.write_verification_report(
            {
                "status": "passed",
                "source_hash": file_sha256(source),
                "candidate_hash": file_sha256(candidate),
            }
        )
        assert Path(report_entry["report"]).is_file()
        assert len(report_entry["sha256"]) == 64

    blocked = report
    assert blocked.verify()["source_unchanged"] is True


def test_independent_report_blocks_promotion(tmp_path):
    source = tmp_path / "independent-promotion-source.sqlite"
    candidate = tmp_path / "independent-promotion-candidate.sqlite"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()
    with closing(sqlite3.connect(candidate)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()

    with storq.open_database(source) as managed:
        managed.close()
        promotion = managed.promote_recovered_candidate(
            candidate,
            independent_verification={
                "status": "inconclusive",
                "limitations": ["Independent format analysis incomplete."],
            },
        )
        assert promotion["promoted"] is False
        assert promotion["status"] == "blocked"


def test_recovery_verification_and_explicit_promotion(tmp_path):
    database = tmp_path / "source.sqlite"
    backup_directory = tmp_path / "backups"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items(name) VALUES (?)", ("old",))
        connection.commit()

    managed = storq.open_database(database)
    managed.close()
    with storq.open_database(database) as managed:
        manifest = managed.create_backup(backup_directory)
        candidate = tmp_path / "candidate.sqlite"
        managed.restore_backup_to(candidate, backup_directory)

        verification = managed.verify_recovered_candidate(candidate)
        assert verification["status"] == "passed"
        assert verification["integrity_check"] == "passed"
        assert verification["foreign_key_check"] == "passed"

        managed.close()
        promotion = managed.promote_recovered_candidate(
            candidate,
            rollback_directory=tmp_path / "rollbacks",
        )
        assert promotion["promoted"] is True
        assert not candidate.exists()
        assert Path(promotion["rollback"]).exists()

        with closing(sqlite3.connect(database)) as promoted:
            assert promoted.execute("SELECT name FROM items").fetchall() == [("old",)]

    assert manifest["verified"] is True


def test_verification_blocks_foreign_key_violation(tmp_path):
    database = tmp_path / "source.sqlite"
    candidate = tmp_path / "candidate.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
    with closing(sqlite3.connect(candidate)) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute(
            "CREATE TABLE parents (id INTEGER PRIMARY KEY)"
        )
        connection.execute(
            "CREATE TABLE children "
            "(id INTEGER PRIMARY KEY, parent_id INTEGER,"
            "FOREIGN KEY(parent_id) REFERENCES parents(id))"
        )
        connection.execute("INSERT INTO children(parent_id) VALUES (999)")
        connection.commit()

    with storq.open_database(database) as managed:
        verification = managed.verify_recovered_candidate(candidate)
        assert verification["status"] == "failed"
        assert verification["foreign_key_check"] == "failed"

        managed.close()
        promotion = managed.promote_recovered_candidate(candidate)
        assert promotion["promoted"] is False
        assert promotion["status"] == "blocked"


def test_evidence_workspace_preserves_source_and_records_actions(tmp_path):
    source = tmp_path / "source.sqlite"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
    source_hash = file_sha256(source)

    workspace_root = tmp_path / "evidence"
    evidence = create_evidence_workspace(
        source,
        workspace_root,
        {"generation": "backup-1", "verified": True},
    )

    assert evidence.evidence.exists()
    assert evidence.verify()["source_unchanged"] is True
    assert evidence.verify()["evidence_valid"] is True
    assert evidence.to_dict()["source_sha256"] == source_hash
    assert evidence.action_log.exists()
    assert "evidence_created" in evidence.action_log.read_text(encoding="utf-8")
    assert "evidence_verified" in evidence.action_log.read_text(encoding="utf-8")

    candidate = evidence.new_candidate("candidate.sqlite")
    assert candidate.parent == evidence.workspace
    try:
        evidence.new_candidate("../escape.sqlite")
    except ValueError:
        pass
    else:
        raise AssertionError("Evidence workspace allowed a workspace escape")

    with closing(sqlite3.connect(source)) as connection:
        connection.execute("INSERT INTO items DEFAULT VALUES")
        connection.commit()
    result = evidence.verify()
    assert result["source_unchanged"] is False


def test_fault_scenario_is_reproducible_and_preserves_source(tmp_path):
    source = tmp_path / "source.sqlite"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.commit()

    workload = [
        {
            "operation_id": "insert",
            "sql": "INSERT INTO items(name) VALUES (?)",
            "parameters": ("private-value",),
        },
    ]
    fault = storq.FaultConfiguration(
        kind="corrupt", trigger_after=1, offset=100, length=2, seed=19
    )
    before = file_sha256(source)
    first = storq.run_fault_scenario(source, tmp_path / "evidence-1", workload,
                                     fault=fault)
    second = storq.run_fault_scenario(source, tmp_path / "evidence-2", workload,
                                      fault=fault)

    assert first["source_unchanged"] is True
    assert file_sha256(source) == before
    assert first["reproducibility"] == second["reproducibility"]
    assert first["observed"]["fault"] == second["observed"]["fault"]
    assert "parameters" not in first["observed"]["operations"][0]
    assert Path(first["report"]).exists()
    assert Path(first["evidence_manifest"]).exists()


def test_recovery_certification_exports_repeatable_disposable_runs(tmp_path):
    source = tmp_path / "certification.sqlite"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()
    before = file_sha256(source)
    workload = [{
        "operation_id": "insert",
        "sql": "INSERT INTO items DEFAULT VALUES",
    }]
    configuration = storq.RecoveryCertificationConfiguration(
        scenarios=("none", "corrupt", "interrupt"),
        seed=42,
        iterations=2,
    )
    first = storq.run_recovery_certification(
        source,
        tmp_path / "certification-1",
        workload,
        configuration=configuration,
    )
    second = storq.run_recovery_certification(
        source,
        tmp_path / "certification-2",
        workload,
        configuration=configuration,
    )

    assert len(first["runs"]) == 6
    assert first["source_hash_before"] == before
    assert first["source_hash_after"] == before
    assert all(run["source_unchanged"] for run in first["runs"])
    assert [
        (run["scenario"], run["iteration"], run["fault"], run["seed"])
        for run in first["runs"]
    ] == [
        (run["scenario"], run["iteration"], run["fault"], run["seed"])
        for run in second["runs"]
    ]
    assert Path(first["report"]).is_file()

    with pytest.raises(ValueError):
        storq.RecoveryCertificationConfiguration(
            scenarios=(),
        )
    with pytest.raises(ValueError):
        storq.RecoveryCertificationConfiguration(
            scenarios=("unknown",),
        )


def test_fault_scenario_rejects_non_disposable_fault_target(tmp_path):
    source = tmp_path / "source.sqlite"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()

    report = storq.run_fault_scenario(
        source,
        tmp_path / "evidence",
        [{"operation_id": "read", "sql": "SELECT 1", "fetch": True}],
        fault=storq.FaultConfiguration(kind="interrupt", trigger_after=1),
    )
    assert report["source_unchanged"] is True
    assert report["observed"]["execution_errors"]
    assert report["working_copy"] != str(source.resolve())


def test_generate_sqlite_fixtures(tmp_path):
    fixtures = storq.generate_sqlite_fixtures(tmp_path / "fixtures")

    assert Path(fixtures["healthy"]).exists()
    assert Path(fixtures["truncated"]).exists()
    assert Path(fixtures["malformed"]).exists()
    assert Path(fixtures["wal"]).exists()
    assert Path(fixtures["backup"]).exists()
    assert (tmp_path / "fixtures" / "fixtures.json").exists()
