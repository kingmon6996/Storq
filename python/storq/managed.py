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

import copy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import math
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Callable


@dataclass(frozen=True)
class ManagedOperationRecord:
    sequence: int
    transaction_id: str
    category: str
    timestamp: str
    affected_rows: int | None
    commit_state: str
    parameters: tuple[Any, ...] | None = None
    error_category: str | None = None
    error: str | None = None
    outcome_uncertain: bool = False


@dataclass(frozen=True)
class ManagedTransactionRecord:
    transaction_id: str
    started_at: str
    completed_at: str | None
    status: str
    operation_sequences: tuple[int, ...]
    error: str | None = None


@dataclass(frozen=True)
class ManagedHealthPolicy:
    mode: str = "none"
    invariants: tuple[Callable[[ManagedSQLiteDatabase], bool | None], ...] = ()
    health_check: Callable[[ManagedSQLiteDatabase], bool | None] | None = None
    include_parameters: bool = False
    history_limit: int = 1000

    def __post_init__(self):
        if self.mode not in {"none", "quick", "integrity", "custom"}:
            raise ValueError(
                "mode must be none, quick, integrity, or custom"
            )
        if not isinstance(self.invariants, tuple) or not all(
            callable(invariant) for invariant in self.invariants
        ):
            raise ValueError("invariants must be a tuple of callables")
        if self.mode == "custom" and not callable(self.health_check):
            raise ValueError(
                "custom mode requires a health_check callable"
            )
        if self.mode != "custom" and self.health_check is not None:
            raise ValueError(
                "health_check is only valid when mode is custom"
            )
        if self.health_check is not None and not callable(self.health_check):
            raise ValueError("health_check must be callable")
        if not isinstance(self.include_parameters, bool):
            raise ValueError("include_parameters must be a bool")
        if isinstance(self.history_limit, bool) or not isinstance(
            self.history_limit, int
        ) or self.history_limit < 1:
            raise ValueError("history_limit must be a positive integer")


class ManagedInvariantError(RuntimeError):
    def __init__(self, transaction_id: str):
        super().__init__(
            "A managed transaction was rolled back because an application "
            "invariant failed"
        )
        self.transaction_id = transaction_id
        self.transaction_committed = False


class PostCommitHealthCheckError(RuntimeError):
    def __init__(
        self,
        transaction_id: str,
        check: str,
        findings: Any,
        cause: Exception | None = None,
    ):
        super().__init__(
            f"The database transaction committed, but its {check} health "
            f"check failed: {cause if cause is not None else findings}"
        )
        self.transaction_id = transaction_id
        self.transaction_committed = True
        self.check = check
        self.findings = findings
        self.cause = cause


def _sql_category(sql: str) -> str:
    if not isinstance(sql, str):
        return "unknown"
    remaining = sql.lstrip()
    while remaining.startswith("--") or remaining.startswith("/*"):
        if remaining.startswith("--"):
            newline = remaining.find("\n")
            if newline < 0:
                return "unknown"
            remaining = remaining[newline + 1:].lstrip()
        else:
            end_comment = remaining.find("*/", 2)
            if end_comment < 0:
                return "unknown"
            remaining = remaining[end_comment + 2:].lstrip()
    end = 0
    while end < len(remaining) and (
        remaining[end].isalpha() or remaining[end] == "_"
    ):
        end += 1
    keyword = remaining[:end].upper()
    if keyword in {"INSERT", "UPDATE", "DELETE", "REPLACE"}:
        return "write"
    if keyword in {"CREATE", "ALTER", "DROP", "REINDEX", "VACUUM"}:
        return "schema"
    if keyword in {"SELECT", "VALUES", "EXPLAIN"}:
        return "read"
    if keyword == "PRAGMA":
        return "pragma"
    if keyword in {"BEGIN", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE"}:
        return "transaction"
    return keyword.lower() if keyword else "unknown"


def _error_category(error: Exception) -> tuple[str, bool]:
    message = str(error).lower()
    if "database is locked" in message or "locked" in message:
        return "sqlite_locked", False
    if "database is busy" in message or "busy" in message:
        return "sqlite_busy", False
    if "disk i/o" in message or "i/o error" in message:
        return "sqlite_io", True
    if "malformed" in message or "corrupt" in message or "not a database" in message:
        return "sqlite_corruption", True
    if "database or disk is full" in message or "disk is full" in message:
        return "sqlite_full", True
    if "constraint failed" in message:
        return "sqlite_constraint", False
    return "sqlite_or_application_error", False

from . import _native
from .evidence import file_sha256


@dataclass(frozen=True)
class RecoveryPointPolicy:
    mode: str = "checkpoint"
    backup_directory: str | Path | None = None
    retain: int = 7
    full_integrity: bool = False
    interval_transactions: int | None = None
    interval_seconds: float | None = None

    def __post_init__(self):
        if self.mode not in {"off", "transaction", "checkpoint", "interval"}:
            raise ValueError(
                "mode must be off, transaction, checkpoint, or interval"
            )
        if isinstance(self.retain, bool) or not isinstance(self.retain, int) \
                or self.retain < 1:
            raise ValueError("retain must be a positive integer")
        if not isinstance(self.full_integrity, bool):
            raise ValueError("full_integrity must be a bool")
        if self.mode == "interval":
            if self.interval_transactions is None \
                    and self.interval_seconds is None:
                raise ValueError(
                    "interval mode requires an interval transaction or time threshold"
                )
            if self.interval_transactions is not None and (
                isinstance(self.interval_transactions, bool)
                or not isinstance(self.interval_transactions, int)
                or self.interval_transactions < 1
            ):
                raise ValueError("interval_transactions must be a positive integer")
            if self.interval_seconds is not None and (
                isinstance(self.interval_seconds, bool)
                or not isinstance(self.interval_seconds, (int, float))
                or not math.isfinite(self.interval_seconds)
                or self.interval_seconds <= 0
            ):
                raise ValueError("interval_seconds must be finite and positive")
        elif self.interval_transactions is not None \
                or self.interval_seconds is not None:
            raise ValueError(
                "interval thresholds are only valid when mode is interval"
            )


class RecoveryPointCreationError(RuntimeError):
    """Report that a database commit succeeded but its checkpoint did not."""

    def __init__(
        self,
        transaction_id: str,
        cause: Exception,
        *,
        recovery_point_created: bool = False,
        recovery_point: dict[str, Any] | None = None,
    ):
        outcome = (
            "was created, but retention cleanup failed"
            if recovery_point_created
            else "could not be created"
        )
        super().__init__(
            "The database transaction committed, but its recovery point "
            f"{outcome}: {cause}"
        )
        self.transaction_id = transaction_id
        self.transaction_committed = True
        self.recovery_point_created = recovery_point_created
        self.recovery_point = recovery_point
        self.cause = cause


class RecoveryPointRetentionError(RuntimeError):
    """Report that a recovery point exists but old generations could not be pruned."""

    def __init__(self, recovery_point: dict[str, Any], cause: OSError):
        super().__init__(
            "The recovery point was created, but retention cleanup failed: "
            f"{cause}"
        )
        self.recovery_point = recovery_point
        self.cause = cause


class _ManagedSQLiteTransaction:
    def __init__(self, database: ManagedSQLiteDatabase, transaction):
        self._database = database
        self._transaction = transaction
        self._transaction_id: str | None = None

    @property
    def is_active(self) -> bool:
        return self._transaction.is_active

    def begin(self):
        self._transaction.begin()
        self._transaction_id = self._database._begin_managed_transaction()
        return self

    def commit(self) -> None:
        if self._transaction_id is None:
            raise RuntimeError("The managed transaction has not begun")
        self._database._run_invariants(
            self._transaction_id, self._transaction
        )
        try:
            self._transaction.commit()
        except Exception as error:
            transaction_id = self._transaction_id
            if self._transaction.is_active:
                try:
                    self._transaction.rollback()
                except Exception as rollback_error:
                    self._database._finish_managed_transaction(
                        transaction_id,
                        "uncertain",
                        f"{error}; rollback failed: {rollback_error}",
                    )
                    raise
                self._database._finish_managed_transaction(
                    transaction_id, "rolled_back", str(error)
                )
            else:
                _, uncertain = _error_category(error)
                self._database._finish_managed_transaction(
                    transaction_id,
                    "uncertain" if uncertain or not self._database.is_healthy
                    else "failed",
                    str(error),
                )
            raise

        transaction_id = self._transaction_id
        self._database._finish_managed_transaction(
            transaction_id, "committed"
        )
        self._database._after_managed_commit(transaction_id)

    def rollback(self) -> None:
        if self._transaction_id is None:
            self._transaction.rollback()
            return
        transaction_id = self._transaction_id
        try:
            self._transaction.rollback()
        except Exception as error:
            self._database._finish_managed_transaction(
                transaction_id, "uncertain", str(error)
            )
            raise
        self._database._finish_managed_transaction(
            transaction_id, "rolled_back"
        )

    def execute(self, sql: str, *parameters: Any) -> None:
        self._database._execute_statement(
            self._transaction.execute, sql, parameters
        )

    def fetchall(self, sql: str, *parameters: Any) -> list[list[Any]]:
        return self._database._execute_statement(
            self._transaction.fetchall, sql, parameters
        )

    def fetchone(self, sql: str, *parameters: Any) -> list[Any] | None:
        rows = self.fetchall(sql, *parameters)
        return rows[0] if rows else None

    def __enter__(self) -> _ManagedSQLiteTransaction:
        return self.begin()

    def __exit__(self, exception_type, exception, traceback) -> bool:
        if not self._transaction.is_active:
            return False
        if exception_type is None:
            self.commit()
        else:
            self.rollback()
        return False


def _write_json_atomically(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as file:
            json.dump(value, file, indent=2, sort_keys=True)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _sidecar_inventory(database_path: Path) -> list[dict[str, Any]]:
    inventory = []
    for suffix in ("-wal", "-shm", "-journal"):
        path = Path(str(database_path) + suffix)
        item: dict[str, Any] = {
            "suffix": suffix,
            "path": str(path.resolve(strict=False)),
        }
        try:
            stat = path.stat()
        except FileNotFoundError:
            item["present"] = False
        else:
            item["present"] = path.is_file()
            item["size"] = stat.st_size
            item["modified_ns"] = stat.st_mtime_ns
        inventory.append(item)
    return inventory


def _utc_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class ManagedSQLiteDatabase:
    """Own a Storq SQLite adapter and connection for a managed lifetime."""

    def __init__(self, path: str | Path, *, read_only: bool = False,
                 timeout_ms: int = 5000,
                 recovery_points: RecoveryPointPolicy | None = None,
                 health_policy: ManagedHealthPolicy | None = None):
        if getattr(_native, "SQLiteAdapter", None) is None:
            raise RuntimeError("The Storq native SQLite adapter is unavailable")
        if not isinstance(timeout_ms, int) or timeout_ms < 1:
            raise ValueError("timeout_ms must be a positive integer")
        if recovery_points is not None \
                and not isinstance(recovery_points, RecoveryPointPolicy):
            raise TypeError("recovery_points must be a RecoveryPointPolicy")
        if health_policy is not None \
                and not isinstance(health_policy, ManagedHealthPolicy):
            raise TypeError("health_policy must be a ManagedHealthPolicy")

        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(
                "Managed SQLite databases must already exist; database "
                "creation is not implicit"
            )
        if not path.is_file():
            raise ValueError("Managed SQLite database path must be a file")

        self.path = path
        self.read_only = read_only
        self.recovery_points = recovery_points or RecoveryPointPolicy()
        self.health_policy = health_policy or ManagedHealthPolicy()
        if self.health_policy.mode != "none" and (
            not hasattr(_native.SQLiteConnection, "is_healthy")
            or not hasattr(_native.SQLiteConnection, "_mark_unhealthy")
        ):
            raise RuntimeError(
                "Automatic managed health policies require a rebuilt Storq native extension"
            )
        self._operation_records: list[ManagedOperationRecord] = []
        self._transaction_records: list[ManagedTransactionRecord] = []
        self._next_operation_sequence = 1
        self._active_transaction_id: str | None = None
        self._running_health_callback = False
        if self.recovery_points.mode in {"transaction", "interval"} and (
            not hasattr(_native.SQLiteConnection, "in_transaction")
            or not hasattr(_native.SQLiteConnection, "_statement_is_read_only")
        ):
            raise RuntimeError(
                "Automatic recovery-point policies require a rebuilt Storq native extension"
            )
        self._commits_since_recovery_point = 0
        self._last_recovery_point_at = datetime.now(timezone.utc)
        self.adapter = _native.SQLiteAdapter()
        adapter_config = _native.AdapterConfig()
        adapter_config.database_path = str(path)
        self.adapter.initialize(adapter_config)

        connection_config = _native.DatabaseConnectionConfig()
        connection_config.database_path = str(path)
        connection_config.read_only = read_only
        connection_config.timeout = timedelta(milliseconds=timeout_ms)
        try:
            self.connection = self.adapter.connect(connection_config)
        except BaseException:
            self.adapter.shutdown()
            raise

    def __enter__(self) -> ManagedSQLiteDatabase:
        self.connection.open()
        return self

    def __exit__(self, exception_type, exception, traceback) -> bool:
        self.close()
        return False

    def close(self) -> None:
        self.connection.close()
        self.adapter.shutdown()

    @property
    def is_open(self) -> bool:
        return self.connection.is_open

    @property
    def is_healthy(self) -> bool:
        return bool(getattr(self.connection, "is_healthy", True))

    @property
    def health_error(self) -> str:
        return str(getattr(self.connection, "health_error", ""))

    @property
    def operation_history(self) -> tuple[ManagedOperationRecord, ...]:
        return tuple(self._operation_records)

    @property
    def transaction_history(self) -> tuple[ManagedTransactionRecord, ...]:
        return tuple(self._transaction_records)

    def execute(self, sql: str, *parameters: Any) -> None:
        self._run_managed_statement(
            self.connection.execute,
            lambda transaction: transaction.execute,
            sql,
            parameters,
        )

    def fetchall(self, sql: str, *parameters: Any) -> list[list[Any]]:
        return self._run_managed_statement(
            self.connection.fetchall,
            lambda transaction: transaction.fetchall,
            sql,
            parameters,
        )

    def fetchone(self, sql: str, *parameters: Any) -> list[Any] | None:
        rows = self.fetchall(sql, *parameters)
        return rows[0] if rows else None

    def _in_transaction(self) -> bool:
        return bool(getattr(self.connection, "in_transaction", False))

    def transaction(self):
        return _ManagedSQLiteTransaction(self, self.connection.transaction())

    def _run_managed_statement(
        self, execute, transaction_execute, sql: str,
        parameters: tuple[Any, ...],
    ):
        category = _sql_category(sql)
        if (
            self._active_transaction_id is None
            and self.health_policy.invariants
            and not self.read_only
            and self._needs_invariant_transaction(sql, category)
        ):
            transaction = self.transaction()
            with transaction:
                return self._execute_statement(
                    transaction_execute(transaction._transaction),
                    sql,
                    parameters,
                )
        return self._execute_statement(execute, sql, parameters)

    def _needs_invariant_transaction(self, sql: str, category: str) -> bool:
        if category in {"write", "schema"}:
            return True
        if category not in {"with", "pragma"}:
            return False
        statement_is_read_only = getattr(
            self.connection, "_statement_is_read_only", None
        )
        if not callable(statement_is_read_only):
            return False
        try:
            return not statement_is_read_only(sql)
        except ValueError:
            return False

    def _execute_statement(self, execute, sql: str, parameters: tuple[Any, ...]):
        category = _sql_category(sql)
        transaction_id = self._active_transaction_id or uuid.uuid4().hex
        was_in_managed_transaction = self._active_transaction_id is not None
        if self._running_health_callback and self._is_mutating_statement(
            sql, category
        ):
            raise RuntimeError(
                "Post-commit health callbacks must not modify the database"
            )

        sequence = self._next_operation_sequence
        self._next_operation_sequence += 1
        record = ManagedOperationRecord(
            sequence=sequence,
            transaction_id=transaction_id,
            category=category,
            timestamp=datetime.now(timezone.utc).isoformat(),
            affected_rows=None,
            commit_state="pending" if was_in_managed_transaction else "running",
            parameters=(
                copy.deepcopy(parameters)
                if self.health_policy.include_parameters else None
            ),
        )
        if not was_in_managed_transaction:
            self._transaction_records.append(
                ManagedTransactionRecord(
                    transaction_id=transaction_id,
                    started_at=record.timestamp,
                    completed_at=None,
                    status="active",
                    operation_sequences=(),
                )
            )
        self._operation_records.append(record)
        self._trim_history()
        self._append_transaction_operation(transaction_id, sequence)

        try:
            result = execute(sql, *parameters)
        except Exception as error:
            error_category, uncertain = _error_category(error)
            outcome_uncertain = uncertain or not self.is_healthy
            self._replace_operation(
                sequence,
                commit_state="uncertain" if outcome_uncertain
                else "failed",
                error_category=error_category,
                error=str(error),
                outcome_uncertain=outcome_uncertain,
            )
            if not was_in_managed_transaction:
                self._finish_managed_transaction(
                    transaction_id,
                    "uncertain" if outcome_uncertain else "failed",
                    str(error),
                )
            raise

        affected_rows = None
        changes = getattr(self.connection, "_changes", None)
        if category == "write" and callable(changes):
            affected_rows = changes()
        mutating = self._is_mutating_statement(sql, category)
        self._replace_operation(
            sequence,
            commit_state=(
                "pending"
                if was_in_managed_transaction
                else "committed"
            ),
            affected_rows=affected_rows,
        )

        if not was_in_managed_transaction:
            self._finish_managed_transaction(transaction_id, "committed")
        if (
            not was_in_managed_transaction
            and mutating
            and (
                self.health_policy.mode != "none"
                or self.recovery_points.mode in {"transaction", "interval"}
            )
        ):
            self._after_managed_commit(transaction_id)
        return result

    def _is_mutating_statement(self, sql: str, category: str) -> bool:
        statement_is_read_only = getattr(
            self.connection, "_statement_is_read_only", None
        )
        if callable(statement_is_read_only):
            return not statement_is_read_only(sql)
        return category in {"write", "schema"}

    def _trim_history(self) -> None:
        limit = self.health_policy.history_limit
        if len(self._operation_records) > limit:
            del self._operation_records[:-limit]
        if len(self._transaction_records) > limit:
            del self._transaction_records[:-limit]

    def _replace_operation(self, sequence: int, **changes) -> None:
        for index in range(len(self._operation_records) - 1, -1, -1):
            if self._operation_records[index].sequence == sequence:
                self._operation_records[index] = replace(
                    self._operation_records[index], **changes
                )
                return

    def _append_transaction_operation(
        self, transaction_id: str, sequence: int
    ) -> None:
        for index in range(len(self._transaction_records) - 1, -1, -1):
            record = self._transaction_records[index]
            if record.transaction_id == transaction_id:
                self._transaction_records[index] = replace(
                    record,
                    operation_sequences=(
                        *record.operation_sequences,
                        sequence,
                    )[-self.health_policy.history_limit:],
                )
                self._trim_history()
                return

    def _begin_managed_transaction(self) -> str:
        if self._active_transaction_id is not None:
            raise RuntimeError("A managed transaction is already active")
        transaction_id = uuid.uuid4().hex
        self._active_transaction_id = transaction_id
        self._transaction_records.append(
            ManagedTransactionRecord(
                transaction_id=transaction_id,
                started_at=datetime.now(timezone.utc).isoformat(),
                completed_at=None,
                status="active",
                operation_sequences=(),
            )
        )
        self._trim_history()
        return transaction_id

    def _finish_managed_transaction(
        self,
        transaction_id: str,
        status: str,
        error: str | None = None,
    ) -> None:
        for index in range(len(self._transaction_records) - 1, -1, -1):
            record = self._transaction_records[index]
            if record.transaction_id != transaction_id:
                continue
            self._transaction_records[index] = replace(
                record,
                completed_at=datetime.now(timezone.utc).isoformat(),
                status=status,
                error=error,
            )
            break
        for index, record in enumerate(self._operation_records):
            if record.transaction_id == transaction_id \
                    and record.commit_state == "pending":
                self._operation_records[index] = replace(
                    record, commit_state=status
                )
        if self._active_transaction_id == transaction_id:
            self._active_transaction_id = None

    def _run_invariants(self, transaction_id: str, transaction) -> None:
        for invariant in self.health_policy.invariants:
            try:
                result = invariant(self)
            except Exception:
                self._rollback_after_invariant_failure(
                    transaction_id, transaction
                )
                raise
            if result is False:
                self._rollback_after_invariant_failure(
                    transaction_id, transaction
                )
                raise ManagedInvariantError(transaction_id)
            if result is not None and result is not True:
                self._rollback_after_invariant_failure(
                    transaction_id, transaction
                )
                raise TypeError(
                    "Application invariants must return True, False, or None"
                )

    def _rollback_after_invariant_failure(
        self, transaction_id: str, transaction
    ) -> None:
        try:
            transaction.rollback()
        except Exception as error:
            self._finish_managed_transaction(
                transaction_id, "uncertain", str(error)
            )
            raise
        self._finish_managed_transaction(transaction_id, "rolled_back")

    def _run_post_commit_health_check(self, transaction_id: str) -> None:
        policy = self.health_policy
        if policy.mode == "none":
            return

        check_name = policy.mode
        try:
            if policy.mode == "quick":
                findings: Any = self.quick_check()
                passed = findings == ["ok"]
            elif policy.mode == "integrity":
                findings = self.integrity_check()
                passed = findings == ["ok"]
            else:
                self._running_health_callback = True
                try:
                    health_check = policy.health_check
                    if health_check is None:
                        raise RuntimeError(
                            "Custom health policy has no health_check callable"
                        )
                    findings = health_check(self)
                finally:
                    self._running_health_callback = False
                if findings not in (None, True, False):
                    raise TypeError(
                        "A custom health_check must return True, False, or None"
                    )
                passed = findings is not False
        except Exception as error:
            self._running_health_callback = False
            self.connection._mark_unhealthy(
                f"Post-commit {check_name} health check failed: {error}"
            )
            raise PostCommitHealthCheckError(
                transaction_id, check_name, None, error
            ) from error

        if not passed:
            self.connection._mark_unhealthy(
                f"Post-commit {check_name} health check reported: {findings}"
            )
            raise PostCommitHealthCheckError(
                transaction_id, check_name, findings
            )

    def _after_managed_commit(self, transaction_id: str) -> None:
        self._run_post_commit_health_check(transaction_id)
        policy = self.recovery_points
        self._commits_since_recovery_point += 1
        if policy.mode in {"off", "checkpoint"}:
            return
        if policy.mode == "transaction":
            should_checkpoint = True
        else:
            elapsed = (
                datetime.now(timezone.utc) - self._last_recovery_point_at
            ).total_seconds()
            should_checkpoint = (
                policy.interval_transactions is not None
                and self._commits_since_recovery_point
                >= policy.interval_transactions
            ) or (
                policy.interval_seconds is not None
                and elapsed >= policy.interval_seconds
            )
        if not should_checkpoint:
            return

        checkpoint = (
            f"{policy.mode}-{self._commits_since_recovery_point:08d}"
        )
        try:
            self.create_recovery_point(
                checkpoint,
                transaction_id=transaction_id,
                backup_directory=policy.backup_directory,
                retain=policy.retain,
                full_integrity=policy.full_integrity,
            )
        except RecoveryPointRetentionError as error:
            raise RecoveryPointCreationError(
                transaction_id,
                error,
                recovery_point_created=True,
                recovery_point=error.recovery_point,
            ) from error
        except Exception as error:
            raise RecoveryPointCreationError(transaction_id, error) from error

    def metadata(self):
        return self.connection.metadata()

    def synchronize(self) -> None:
        self.connection.synchronize()

    def quick_check(self) -> list[str]:
        return self._run_health_check("quick_check")

    def integrity_check(self) -> list[str]:
        return self._run_health_check("integrity_check")

    def _run_health_check(self, check: str) -> list[str]:
        try:
            rows = [
                str(row[0])
                for row in self.fetchall(f"PRAGMA {check}")
            ]
        except Exception as error:
            self.connection._mark_unhealthy(
                f"SQLite {check} failed: {error}"
            )
            raise

        if rows != ["ok"]:
            self.connection._mark_unhealthy(
                f"SQLite {check} reported: {'; '.join(rows)}"
            )
        return rows

    def create_recovery_point(
        self,
        checkpoint: str,
        *,
        transaction_id: str | None = None,
        backup_directory: str | Path | None = None,
        retain: int = 7,
        full_integrity: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(checkpoint, str) or not checkpoint.strip():
            raise ValueError("checkpoint must be a non-empty string")
        if len(checkpoint) > 256:
            raise ValueError("checkpoint must be at most 256 characters")
        if transaction_id is not None and (
            not isinstance(transaction_id, str) or not transaction_id.strip()
        ):
            raise ValueError("transaction_id must be a non-empty string")
        if not hasattr(self.connection, "in_transaction"):
            raise RuntimeError(
                "Named recovery points require a rebuilt Storq native extension"
            )
        if self.connection.in_transaction:
            raise RuntimeError(
                "Create recovery points only after the active transaction commits"
            )
        return self.create_backup(
            backup_directory,
            retain=retain,
            full_integrity=full_integrity,
            checkpoint=checkpoint,
            transaction_id=transaction_id,
        )

    def create_backup(self, backup_directory: str | Path | None = None,
                      *, retain: int = 7,
                      full_integrity: bool = False,
                      checkpoint: str | None = None,
                      transaction_id: str | None = None) -> dict[str, Any]:
        if self.read_only:
            raise ValueError("A read-only connection cannot create a source backup")
        if isinstance(retain, bool) or not isinstance(retain, int) or retain < 1:
            raise ValueError("retain must be a positive integer")
        if not isinstance(full_integrity, bool):
            raise ValueError("full_integrity must be a bool")
        if checkpoint is not None and (
            not isinstance(checkpoint, str)
            or not checkpoint.strip()
            or len(checkpoint) > 256
        ):
            raise ValueError("checkpoint must be a non-empty string of at most 256 characters")
        if transaction_id is not None and (
            not isinstance(transaction_id, str) or not transaction_id.strip()
        ):
            raise ValueError("transaction_id must be a non-empty string")
        if not self.is_open:
            raise RuntimeError("The managed SQLite connection is closed")
        if self._in_transaction():
            raise RuntimeError(
                "Create backups only after the active transaction commits"
            )

        directory = (
            Path(backup_directory).expanduser()
            if backup_directory is not None
            else self.path.with_name(self.path.name + ".storq-backups")
        ).resolve(strict=False)
        directory.mkdir(parents=True, exist_ok=True)
        generation = uuid.uuid4().hex
        temporary = directory / f".{generation}.sqlite.tmp"
        backup = directory / f"{generation}.sqlite"
        manifest_path = directory / f"{generation}.json"

        request = _native.SnapshotRequest()
        request.source_database = str(self.path.resolve())
        request.destination = str(temporary)

        snapshot = _native.SQLiteSnapshot()
        try:
            journal_mode_rows = self.fetchone("PRAGMA journal_mode")
            if not journal_mode_rows:
                raise RuntimeError("Unable to determine SQLite journal mode")
            journal_mode = str(journal_mode_rows[0]).lower()
            if journal_mode in {"off", "memory"}:
                raise RuntimeError(
                    f"SQLite journal mode {journal_mode!r} is unsupported for verified recovery points"
                )

            snapshot.create(request)
            with closing(sqlite3.connect(
                f"{temporary.resolve().as_uri()}?mode=ro",
                uri=True,
            )) as connection:
                pragma = (
                    "PRAGMA integrity_check"
                    if full_integrity else "PRAGMA quick_check"
                )
                rows = connection.execute(pragma).fetchall()
                verified = len(rows) == 1 and str(rows[0][0]).lower() == "ok"
            if not verified:
                raise RuntimeError("SQLite backup verification failed")
            temporary.replace(backup)

            source_path = self.path.resolve()
            source_stat = source_path.stat()
            source_identity = {
                "path": str(source_path),
                "size": source_stat.st_size,
                "modified_ns": source_stat.st_mtime_ns,
                "device": source_stat.st_dev,
                "inode": source_stat.st_ino,
                "main_file_sha256": file_sha256(source_path),
            }
            backup_stat = backup.stat()
            backup_hash = file_sha256(backup)
            created_at = datetime.now(timezone.utc).isoformat()
            manifest = {
                "schema_version": 2,
                "generation": generation,
                "source": str(source_path),
                "source_identity": source_identity,
                "source_hash": source_identity["main_file_sha256"],
                "source_size": source_stat.st_size,
                "source_sidecars": _sidecar_inventory(source_path),
                "backup": str(backup.resolve()),
                "backup_inventory": {
                    "path": str(backup.resolve()),
                    "size": backup_stat.st_size,
                    "sha256": backup_hash,
                    "sidecars": [],
                },
                "backup_size": backup_stat.st_size,
                "sha256": backup_hash,
                "backup_sha256": backup_hash,
                "created_at": created_at,
                "journal_mode": journal_mode,
                "sqlite_version": self.adapter.version,
                "verification_runtime_sqlite_version": sqlite3.sqlite_version,
                "verification": (
                    "integrity_check" if full_integrity else "quick_check"
                ),
                "verification_status": "passed",
                "recovery_point": {
                    "checkpoint": checkpoint,
                    "transaction_id": transaction_id,
                    "highest_committed_transaction_sequence": None,
                },
                "storq_backup_method": "sqlite3_backup",
                "verified": True,
            }
            _write_json_atomically(manifest_path, manifest)
        except BaseException:
            temporary.unlink(missing_ok=True)
            backup.unlink(missing_ok=True)
            manifest_path.unlink(missing_ok=True)
            raise

        try:
            self._prune_recovery_points(directory, retain)
        except OSError as error:
            raise RecoveryPointRetentionError(manifest, error) from error
        self._commits_since_recovery_point = 0
        self._last_recovery_point_at = datetime.now(timezone.utc)

        return manifest

    def list_recovery_points(
        self,
        backup_directory: str | Path | None = None,
    ) -> list[dict[str, Any]]:
        return self.list_verified_backups(backup_directory)

    def _verified_backup_entries(
        self,
        directory: Path,
    ) -> list[tuple[Path, dict[str, Any]]]:
        if not directory.exists():
            return []
        entries = []
        source_path = self.path.resolve(strict=False)
        resolved_directory = directory.resolve(strict=False)
        for path in directory.glob("*.json"):
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
                backup = Path(data.get("backup", ""))
                generation = data.get("generation")
                created_at = data.get("created_at")
                expected_hash = data.get("backup_sha256", data.get("sha256"))
                backup_resolved = backup.resolve(strict=False)
                managed_generation = (
                    isinstance(generation, str)
                    and len(generation) == 32
                    and uuid.UUID(hex=generation).hex == generation
                )
                if (
                    data.get("verified") is True
                    and data.get("source") is not None
                    and Path(data["source"]).resolve(strict=False) == source_path
                    and managed_generation
                    and path.stem == generation
                    and backup_resolved.parent == resolved_directory
                    and backup_resolved.stem == generation
                    and backup_resolved.suffix == ".sqlite"
                    and isinstance(created_at, str)
                    and isinstance(expected_hash, str)
                    and backup.exists()
                    and backup.is_file()
                    and file_sha256(backup) == expected_hash
                ):
                    _utc_datetime(created_at)
                    entries.append((path, data))
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                continue
        return sorted(
            entries,
            key=lambda entry: (
                _utc_datetime(entry[1]["created_at"]),
                entry[1]["generation"],
            ),
            reverse=True,
        )

    def list_verified_backups(self, backup_directory: str | Path | None = None) \
            -> list[dict[str, Any]]:
        directory = (
            Path(backup_directory).expanduser()
            if backup_directory is not None
            else self.path.with_name(self.path.name + ".storq-backups")
        ).resolve(strict=False)
        return [
            data for _, data in self._verified_backup_entries(directory)
        ]

    def _prune_recovery_points(self, directory: Path, retain: int) -> None:
        verified = self._verified_backup_entries(directory)
        for manifest_path, data in verified[retain:]:
            backup = Path(data["backup"]).resolve(strict=False)
            if backup.parent != directory.resolve(strict=False):
                continue
            backup.unlink()
            manifest_path.unlink()

    def plan_restore(self, backup_directory: str | Path | None = None,
                     candidate: str | Path | None = None) -> dict[str, Any]:
        verified = self.list_verified_backups(backup_directory)
        if not verified:
            return {
                "status": "incomplete",
                "reason": "No verified backup generation is available.",
                "selected_generation": None,
                "candidate": None,
                "potential_data_loss": None,
            }

        selected = verified[0]
        candidate_path = Path(candidate) if candidate is not None \
            else self.path.with_name(self.path.name + ".recovery-candidate.sqlite")
        candidate_path = candidate_path.resolve(strict=False)
        source_path = self.path.resolve(strict=False)
        if candidate_path == source_path:
            raise ValueError("Restore candidate must differ from the source database")
        if candidate_path.exists():
            raise FileExistsError(
                f"Restore candidate already exists: {candidate_path}"
            )

        created_at = datetime.fromisoformat(selected["created_at"])
        data_loss_seconds = max(
            0.0,
            (datetime.now(timezone.utc) - created_at).total_seconds(),
        )
        return {
            "status": "ready",
            "selected_generation": selected["generation"],
            "selected_backup": selected["backup"],
            "selected_created_at": selected["created_at"],
            "candidate": str(candidate_path),
            "potential_data_loss_seconds": data_loss_seconds,
        }

    def restore_backup_to(self, candidate: str | Path,
                          backup_directory: str | Path | None = None,
                          full_integrity: bool = True) -> dict[str, Any]:
        plan = self.plan_restore(backup_directory, candidate)
        if plan["status"] != "ready":
            return plan

        candidate_path = Path(plan["candidate"])
        selected_backup = Path(plan["selected_backup"])
        source_path = self.path.resolve(strict=False)
        if candidate_path == source_path:
            raise ValueError("Restore candidate must differ from the source database")
        if candidate_path.exists():
            raise FileExistsError(
                f"Restore candidate already exists: {candidate_path}"
            )
        candidate_path.parent.mkdir(parents=True, exist_ok=True)

        import shutil

        temporary = candidate_path.with_name(
            candidate_path.name + ".storq-restore.tmp"
        )
        temporary.unlink(missing_ok=True)
        try:
            shutil.copy2(selected_backup, temporary)
            with closing(sqlite3.connect(f"file:{temporary}?mode=ro", uri=True)) as connection:
                pragma = "PRAGMA integrity_check" if full_integrity \
                    else "PRAGMA quick_check"
                rows = connection.execute(pragma).fetchall()
                verification = len(rows) == 1 and str(rows[0][0]).lower() == "ok"
            if not verification:
                raise RuntimeError(
                    "Restored candidate failed SQLite verification"
                )
            temporary.replace(candidate_path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            candidate_path.unlink(missing_ok=True)
            raise

        manifest = {
            "status": "restored",
            "source": str(source_path),
            "candidate": str(candidate_path.resolve()),
            "selected_generation": plan["selected_generation"],
            "selected_created_at": plan["selected_created_at"],
            "potential_data_loss_seconds": plan["potential_data_loss_seconds"],
            "candidate_sha256": file_sha256(candidate_path),
            "verification": "integrity_check" if full_integrity else "quick_check",
            "verified": True,
            "source_modified": False,
        }
        action_path = candidate_path.with_suffix(
            candidate_path.suffix + ".storq-restore.json"
        )
        action_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return manifest

    def verify_recovered_candidate(
        self,
        candidate: str | Path,
        *,
        full_integrity: bool = True,
        check_foreign_keys: bool = True,
    ) -> dict[str, Any]:
        candidate_path = Path(candidate).expanduser().resolve(strict=False)
        source_path = self.path.resolve(strict=False)
        if candidate_path == source_path:
            raise ValueError("Candidate must differ from the source database")
        if not candidate_path.exists():
            return {
                "status": "failed",
                "candidate": str(candidate_path),
                "integrity_check": "not_run",
                "foreign_key_check": "not_run",
                "source_hash": file_sha256(self.path),
                "candidate_hash": None,
                "limitations": ["The recovered candidate does not exist."],
            }
        if not candidate_path.is_file():
            raise ValueError("Candidate must be a regular file")

        integrity_status = "passed"
        integrity_rows: list[str] = []
        foreign_key_rows: list[list[Any]] = []
        foreign_key_status = "not_checked"
        try:
            with closing(sqlite3.connect(
                f"file:{candidate_path}?mode=ro",
                uri=True,
            )) as connection:
                pragma = "PRAGMA integrity_check" if full_integrity \
                    else "PRAGMA quick_check"
                integrity_rows = [
                    str(row[0]) for row in connection.execute(pragma).fetchall()
                ]
                integrity_status = (
                    "passed"
                    if len(integrity_rows) == 1
                    and integrity_rows[0].lower() == "ok"
                    else "failed"
                )
                if check_foreign_keys:
                    foreign_key_rows = [
                        list(row) for row in connection.execute(
                            "PRAGMA foreign_key_check"
                        ).fetchall()
                    ]
                    foreign_key_status = (
                        "passed" if not foreign_key_rows else "failed"
                    )
        except sqlite3.Error as error:
            integrity_status = "failed"
            integrity_rows = [str(error)]

        candidate_hash = file_sha256(candidate_path)
        source_hash = file_sha256(self.path)
        status = "passed"
        limitations: list[str] = []
        if integrity_status != "passed":
            status = "failed"
            limitations.append("SQLite integrity validation did not pass.")
        if check_foreign_keys and foreign_key_status == "failed":
            status = "failed"
            limitations.append("Foreign-key validation found violations.")
        if not integrity_rows:
            status = "inconclusive"
            limitations.append("Integrity validation returned no result.")

        result = {
            "status": status,
            "candidate": str(candidate_path),
            "source": str(source_path),
            "integrity_check": integrity_status,
            "integrity_rows": integrity_rows,
            "foreign_key_check": foreign_key_status,
            "foreign_key_rows": foreign_key_rows,
            "source_hash": source_hash,
            "candidate_hash": candidate_hash,
            "limitations": limitations,
        }
        action_path = candidate_path.with_suffix(
            candidate_path.suffix + ".storq-verification.json"
        )
        action_path.write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return result

    def promote_recovered_candidate(
        self,
        candidate: str | Path,
        *,
        full_integrity: bool = True,
        check_foreign_keys: bool = True,
        rollback_directory: str | Path | None = None,
    ) -> dict[str, Any]:
        if self.is_open:
            raise RuntimeError(
                "Close the managed connection before promoting a candidate"
            )

        candidate_path = Path(candidate).expanduser().resolve(strict=False)
        source_path = self.path.resolve(strict=False)
        if candidate_path == source_path:
            raise ValueError("Candidate must differ from the source database")
        if not candidate_path.exists():
            raise FileNotFoundError(f"Recovered candidate does not exist: {candidate_path}")

        verification = self.verify_recovered_candidate(
            candidate_path,
            full_integrity=full_integrity,
            check_foreign_keys=check_foreign_keys,
        )
        if verification["status"] != "passed":
            return {
                "status": "blocked",
                "promoted": False,
                "candidate": str(candidate_path),
                "source": str(source_path),
                "verification": verification,
                "rollback": None,
                "limitations": [
                    "Promotion blocked until candidate verification passes.",
                    *verification["limitations"],
                ],
            }

        rollback_root = (
            Path(rollback_directory)
            if rollback_directory is not None
            else source_path.with_name(source_path.name + ".storq-rollbacks")
        )
        rollback_root.mkdir(parents=True, exist_ok=True)
        rollback = rollback_root / (
            source_path.name + "."
            + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            + ".rollback"
        )
        if rollback.exists():
            rollback = rollback.with_name(
                rollback.name + "-" + uuid.uuid4().hex
            )

        import shutil

        shutil.copy2(source_path, rollback)
        for sidecar_suffix in ("-wal", "-shm"):
            sidecar = Path(str(source_path) + sidecar_suffix)
            if sidecar.exists():
                sidecar.unlink()

        promoted = False
        try:
            temporary_source = source_path.with_name(
                source_path.name + ".storq-promotion.tmp"
            )
            temporary_source.unlink(missing_ok=True)
            shutil.copy2(candidate_path, temporary_source)
            temporary_source.replace(source_path)
            promoted = True
        except BaseException:
            if rollback.exists():
                shutil.copy2(rollback, source_path)
            raise

        if promoted:
            candidate_path.unlink(missing_ok=True)
            for suffix in ("-wal", "-shm"):
                candidate_sidecar = Path(str(candidate_path) + suffix)
                candidate_sidecar.unlink(missing_ok=True)

        manifest = {
            "status": "promoted",
            "promoted": True,
            "candidate": str(candidate_path),
            "source": str(source_path),
            "rollback": str(rollback.resolve()),
            "source_hash_before": verification["source_hash"],
            "candidate_hash": verification["candidate_hash"],
            "verification": verification,
            "promoted_at": datetime.now(timezone.utc).isoformat(),
            "limitations": [],
        }
        manifest_path = rollback_root / (
            rollback.name + ".promotion.json"
        )
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return manifest


def open_database(
    path: str | Path,
    *,
    read_only: bool = False,
    timeout_ms: int = 5000,
    recovery_points: RecoveryPointPolicy | None = None,
    health_policy: ManagedHealthPolicy | None = None,
) -> ManagedSQLiteDatabase:
    return ManagedSQLiteDatabase(path, read_only=read_only,
                                 timeout_ms=timeout_ms,
                                 recovery_points=recovery_points,
                                 health_policy=health_policy)
