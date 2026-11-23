"""Comprehensive smoke test for Storq's implemented Python API."""

import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import storq


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def exercise_runtime():
    with storq.Runtime() as runtime:
        check(runtime.state is not None, "Runtime state unavailable")


def exercise_sqlite(root):
    source = root / "source.sqlite"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute(
            "CREATE TABLE items "
            "(id INTEGER PRIMARY KEY, name TEXT NOT NULL)"
        )
        connection.execute("INSERT INTO items(name) VALUES ('before')")
        connection.commit()

    adapter = storq.SQLiteAdapter()
    config = storq.AdapterConfig()
    config.database_path = str(source)
    adapter.initialize(config)
    check(adapter.can_open(source), "SQLiteAdapter cannot inspect valid SQLite")
    adapter.shutdown()

    check(
        storq.inspect_format(source).header_valid,
        "SQLite format header validation failed",
    )
    check(
        storq.SQLiteInspector().inspect(source).page_count >= 1,
        "SQLiteInspector returned no pages",
    )

    with storq.open_database(source) as database:
        check(database.quick_check() == ["ok"], "quick_check failed")
        check(database.integrity_check() == ["ok"], "integrity_check failed")
        database.execute("INSERT INTO items(name) VALUES (?)", "managed")
        with database.transaction() as transaction:
            transaction.execute(
                "INSERT INTO items(name) VALUES (:name)",
                {"name": "transaction"},
            )
        check(len(database.fetchall("SELECT * FROM items")) == 3,
              "Managed SQLite CRUD failed")

        backup = database.create_backup(
            root / "backups",
            retain=3,
            full_integrity=True,
        )
        check(backup["verified"], "Backup verification failed")
        check(
            len(database.list_verified_backups(root / "backups")) == 1,
            "Verified backup listing failed",
        )

        candidate = root / "candidate.sqlite"
        restored = database.restore_backup_to(candidate, root / "backups")
        check(restored["verified"], "Restore verification failed")
        verification = database.verify_recovered_candidate(candidate)
        check(verification["status"] == "passed",
              "Candidate verification failed")

    candidate_for_promotion = root / "candidate.sqlite"
    if candidate_for_promotion.exists():
        managed = storq.open_database(source)
        managed.close()
        promotion = managed.promote_recovered_candidate(
            candidate_for_promotion,
            rollback_directory=root / "rollbacks",
        )
        check(promotion["promoted"], "Candidate promotion failed")

    with storq.open_database(source, read_only=True) as database:
        try:
            database.execute("DELETE FROM items")
        except (storq._native.StorqNativeError, ValueError):
            pass
        else:
            raise AssertionError("Read-only managed connection accepted writes")

    diagnosis = storq.diagnose_database(source)
    check(diagnosis["format"]["header_valid"], "Diagnosis header failed")

    evidence = storq.create_evidence_workspace(
        source,
        root / "evidence",
        {"test": "comprehensive"},
    )
    check(evidence.verify()["evidence_valid"], "Evidence validation failed")
    evidence.new_candidate("evidence-candidate.sqlite")

    fault_report = storq.run_fault_scenario(
        source,
        root / "fault-evidence",
        [{"operation_id": "read", "sql": "SELECT 1", "fetch": True}],
        fault=storq.FaultConfiguration(
            kind="corrupt", trigger_after=1, offset=100, length=1, seed=42
        ),
    )
    check(
        fault_report["source_unchanged"],
        "Fault scenario modified the source",
    )

    fixtures = storq.generate_sqlite_fixtures(root / "fixtures")
    check(Path(fixtures["healthy"]).exists(), "Healthy fixture missing")
    check(Path(fixtures["truncated"]).exists(), "Truncated fixture missing")
    check(Path(fixtures["malformed"]).exists(), "Malformed fixture missing")


def exercise_storq_format(root):
    path = root / "format.storq"
    check(storq.format.supported_page_sizes(), "Storq page sizes unavailable")
    storq.format.create(path)
    metadata = storq.format.inspect(path)
    check(metadata.page_count >= 1, "Storq format creation failed")

    records = storq.RecordManager(str(path))
    records.open()
    try:
        record_id = records.insert({"name": "test", "active": True})
        check(records.exists(record_id), "Inserted record not found")
        check(records.read(record_id)["name"] == "test", "Record read failed")
        records.update(record_id, {"name": "updated"})
        check(records.read(record_id)["name"] == "updated", "Record update failed")
        records.delete(record_id)
        check(not records.exists(record_id), "Record delete failed")
    finally:
        records.close()


def exercise_workloads_workflows(root):
    config = storq.WorkloadConfig()
    config.random_seed = 42
    config.operation_count = 4
    config.transaction_count = 2
    transactions = storq.TransactionGenerator(config).generate()
    check(len(transactions) == 2, "Transaction workload generation failed")

    oracle = storq.TransactionOracle()
    for transaction in transactions:
        oracle.register_transaction(transaction)
        oracle.record_commit(
            transaction.transaction_id,
            transaction.commit_synchronized,
        )
    check(len(oracle.history) == 2, "Transaction oracle history failed")

    database = root / "workflow.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")

    workflow = (
        storq.WorkflowBuilder("comprehensive")
        .inspect_format(str(database))
        .build()
    )
    result = asyncio.run(workflow.execute())
    check(result.status == "completed", "Workflow execution failed")
    check(
        any(
            getattr(output, "header_valid", False)
            for output in result.outputs.values()
        ),
          "Workflow format inspection failed")


def exercise_testing_reporting_benchmarking(root):
    database = root / "suite.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")

    async def testing_reporting_benchmarking():
        suite = storq.TestSuite("comprehensive")
        suite.add(storq.page_integrity())
        suite_result = await suite.run(context={"database": str(database)})
        check(suite_result.passed == 1, "Page-integrity test failed")

        inspection = storq.inspect_format(database)
        report = (
            storq.ReportBuilder("Storq comprehensive test")
            .add_inspection(inspection)
            .add_finding(
                storq.ReportFinding(
                    finding_id="header",
                    title="Header",
                    severity="info",
                    description="Header checked",
                )
            )
            .build()
        )
        check(report.export(
            root / "report.json", "json"
        ).bytes_written > 0, "Report export failed")

        def operation():
            with closing(sqlite3.connect(database)) as connection:
                connection.execute("SELECT 1").fetchone()

        benchmark = storq.Benchmark(
            "comprehensive-benchmark",
            str(database),
        )
        result = await benchmark.run(
            iterations=1,
            warmup=0,
            operation_count=2,
            operation=operation,
        )
        check(result.status == "completed", "Benchmark failed")

    asyncio.run(testing_reporting_benchmarking())


def main():
    with TemporaryDirectory(prefix="storq-comprehensive-test-") as directory:
        root = Path(directory)
        exercise_runtime()
        exercise_sqlite(root)
        exercise_storq_format(root)
        exercise_workloads_workflows(root)
        exercise_testing_reporting_benchmarking(root)
    print("Storq comprehensive test: PASS")


if __name__ == "__main__":
    main()
