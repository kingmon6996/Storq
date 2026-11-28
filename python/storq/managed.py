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

import base64
import copy
import hashlib
import json
import math
import os
import re
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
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
class RecoveryResult:
    status: str
    reason: str
    selected_point: dict[str, Any] | None = None
    elapsed_data_loss_seconds: float | None = None
    verification_evidence: dict[str, Any] | None = None
    candidate_path: str | None = None
    action_log: tuple[dict[str, Any], ...] = ()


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


class TransactionJournalError(RuntimeError):
    pass


class JournalCorruptionError(TransactionJournalError):
    pass


class JournalIncompleteError(TransactionJournalError):
    pass


class JournalInUseError(TransactionJournalError):
    pass


class IdempotencyKeyConflictError(TransactionJournalError):
    def __init__(self, idempotency_key: str, transaction: dict[str, Any]):
        super().__init__(
            f"Idempotency key {idempotency_key!r} already belongs to "
            f"transaction {transaction['transaction_id']} "
            f"({transaction['status']})"
        )
        self.idempotency_key = idempotency_key
        self.transaction = transaction


class JournalDecisionError(TransactionJournalError):
    def __init__(
        self,
        transaction_id: str,
        transaction_outcome: str,
        cause: Exception,
    ):
        super().__init__(
            f"SQLite transaction {transaction_outcome}, but its journal "
            f"decision was not made durable: {cause}"
        )
        self.transaction_id = transaction_id
        self.transaction_outcome = transaction_outcome
        self.transaction_committed = transaction_outcome == "committed"
        self.acknowledged = False
        self.cause = cause


class JournalTransactionAbortedError(TransactionJournalError):
    def __init__(self, transaction_id: str):
        super().__init__(
            "The transaction contained a failed or unsupported journaled "
            "statement and was rolled back"
        )
        self.transaction_id = transaction_id
        self.transaction_committed = False


class JournalUnsupportedSQLError(TransactionJournalError):
    pass


class JournalReplayError(TransactionJournalError):
    def __init__(
        self,
        transaction_id: str | None,
        last_replayed_sequence: int,
        cause: Exception,
    ):
        super().__init__(
            f"Transaction replay stopped at sequence "
            f"{last_replayed_sequence}: {cause}"
        )
        self.transaction_id = transaction_id
        self.last_replayed_sequence = last_replayed_sequence
        self.cause = cause


class ExternalDatabaseModificationError(RuntimeError):
    """Raised when an external write makes managed recovery assumptions unsafe."""


def _journal_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _encode_journal_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError("Journaled float parameters must be finite")
        return value
    if isinstance(value, (bytes, bytearray)):
        return {
            "$storq_type": "bytes",
            "base64": base64.b64encode(value).decode("ascii"),
        }
    raise TypeError(
        "Journaled SQLite parameters must be None, bool, int, finite float, "
        "str, bytes, or bytearray"
    )


def _decode_journal_value(value: Any) -> Any:
    if isinstance(value, dict) and value.get("$storq_type") == "bytes":
        try:
            return base64.b64decode(value["base64"], validate=True)
        except (KeyError, ValueError) as error:
            raise JournalCorruptionError(
                "Journal contains an invalid binary parameter"
            ) from error
    return value


class _TransactionJournal:
    _GENESIS = "0" * 64

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve(strict=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_stream = None
        self._records: list[dict[str, Any]] = []
        self._transactions: dict[str, dict[str, Any]] = {}
        self._idempotency_keys: dict[str, str] = {}
        self._next_record_sequence = 1
        self._next_transaction_sequence = 1
        self._previous_checksum = self._GENESIS
        self._blocked_error: str | None = None
        self._acquire_lock()
        try:
            created = False
            if not self.path.exists():
                descriptor = os.open(
                    self.path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o600,
                )
                os.close(descriptor)
                created = True
            if os.name != "nt":
                os.chmod(self.path, 0o600)
                if created:
                    _fsync_directory(self.path.parent)
            self._load()
        except BaseException:
            self.close()
            raise

    def _acquire_lock(self) -> None:
        lock_path = self.path.with_name(self.path.name + ".lock")
        self._lock_stream = lock_path.open("a+b")
        try:
            if os.name != "nt":
                os.chmod(lock_path, 0o600)
            self._lock_stream.seek(0, os.SEEK_END)
            if self._lock_stream.tell() == 0:
                self._lock_stream.write(b"\0")
                self._lock_stream.flush()
            self._lock_stream.seek(0)
        except BaseException:
            self._lock_stream.close()
            self._lock_stream = None
            raise
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(
                    self._lock_stream.fileno(), msvcrt.LK_NBLCK, 1
                )
            else:
                import fcntl
                fcntl.flock(
                    self._lock_stream.fileno(),
                    fcntl.LOCK_EX | fcntl.LOCK_NB,
                )
        except (OSError, ImportError) as error:
            self._lock_stream.close()
            self._lock_stream = None
            raise JournalInUseError(
                f"Unable to exclusively lock transaction journal {self.path}"
            ) from error

    def close(self) -> None:
        if self._lock_stream is None:
            return
        try:
            self._lock_stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(
                    self._lock_stream.fileno(), msvcrt.LK_UNLCK, 1
                )
            else:
                import fcntl
                fcntl.flock(self._lock_stream.fileno(), fcntl.LOCK_UN)
        finally:
            self._lock_stream.close()
            self._lock_stream = None

    @property
    def blocked(self) -> bool:
        return self._blocked_error is not None

    @property
    def blocked_error(self) -> str | None:
        return self._blocked_error

    @property
    def highest_committed_sequence(self) -> int:
        committed = [
            item["sequence"]
            for item in self._transactions.values()
            if item["status"] == "committed"
        ]
        return max(committed, default=0)

    @property
    def last_transaction_sequence(self) -> int:
        return self._next_transaction_sequence - 1

    def _load(self) -> None:
        if not self.path.exists():
            return
        content = self.path.read_bytes()
        if content and not content.endswith(b"\n"):
            raise JournalCorruptionError(
                "Transaction journal ends with an incomplete record"
            )
        for line_number, raw_line in enumerate(content.splitlines(), start=1):
            try:
                record = json.loads(raw_line)
                self._verify_record(record, line_number)
                self._apply_record(record, line_number)
            except JournalCorruptionError:
                raise
            except (TypeError, ValueError, KeyError, json.JSONDecodeError) as error:
                raise JournalCorruptionError(
                    f"Invalid transaction journal record at line {line_number}"
                ) from error
            self._records.append(record)
            self._next_record_sequence += 1
            self._previous_checksum = record["checksum"]
        pending = [
            item for item in self._transactions.values()
            if item["status"] == "pending"
        ]
        if pending:
            item = pending[0]
            item["status"] = "uncertain"
            self._blocked_error = (
                "A transaction intent has no durable decision: "
                + item["transaction_id"]
            )

    def _verify_record(self, record: Any, line_number: int) -> None:
        if not isinstance(record, dict):
            raise JournalCorruptionError(
                f"Invalid transaction journal record at line {line_number}"
            )
        checksum = record.get("checksum")
        previous = record.get("previous_checksum")
        if (
            record.get("schema_version") != 1
            or record.get("record_sequence") != self._next_record_sequence
            or previous != self._previous_checksum
            or not isinstance(checksum, str)
        ):
            raise JournalCorruptionError(
                f"Transaction journal chain is invalid at line {line_number}"
            )
        unsigned = {key: value for key, value in record.items() if key != "checksum"}
        expected = hashlib.sha256(_journal_json(unsigned)).hexdigest()
        if checksum != expected:
            raise JournalCorruptionError(
                f"Transaction journal checksum failed at line {line_number}"
            )

    def _apply_record(self, record: dict[str, Any], line_number: int) -> None:
        event = record.get("event")
        transaction_id = record.get("transaction_id")
        transaction_sequence = record.get("transaction_sequence")
        if not isinstance(transaction_id, str) or not transaction_id:
            raise JournalCorruptionError(
                f"Missing transaction identity at line {line_number}"
            )
        if event == "intent":
            if self.blocked or transaction_id in self._transactions:
                raise JournalCorruptionError(
                    f"Unexpected transaction intent at line {line_number}"
                )
            if transaction_sequence != self._next_transaction_sequence:
                raise JournalCorruptionError(
                    f"Out-of-order transaction sequence at line {line_number}"
                )
            idempotency_key = record.get("idempotency_key")
            if idempotency_key is not None:
                if not isinstance(idempotency_key, str) \
                        or idempotency_key in self._idempotency_keys:
                    raise JournalCorruptionError(
                        f"Duplicate or invalid idempotency key at line {line_number}"
                    )
                self._idempotency_keys[idempotency_key] = transaction_id
            self._transactions[transaction_id] = {
                "transaction_id": transaction_id,
                "sequence": transaction_sequence,
                "idempotency_key": idempotency_key,
                "started_at": record.get("timestamp"),
                "status": "pending",
                "statements": [],
                "decision_at": None,
            }
            self._next_transaction_sequence += 1
            return

        transaction = self._transactions.get(transaction_id)
        if (
            transaction is None
            or transaction["sequence"] != transaction_sequence
            or transaction["status"] != "pending"
        ):
            raise JournalCorruptionError(
                f"Journal record has no matching pending intent at line {line_number}"
            )
        if event == "statement":
            statement = record.get("statement")
            if not isinstance(statement, dict):
                raise JournalCorruptionError(
                    f"Invalid statement record at line {line_number}"
                )
            transaction["statements"].append(statement)
            return
        if event == "decision":
            outcome = record.get("outcome")
            if outcome not in {"committed", "rolled_back", "uncertain"}:
                raise JournalCorruptionError(
                    f"Invalid decision at line {line_number}"
                )
            transaction["status"] = outcome
            transaction["decision_at"] = record.get("timestamp")
            if outcome == "uncertain":
                self._blocked_error = (
                    "A transaction has an uncertain outcome: "
                    + transaction_id
                )
            return
        raise JournalCorruptionError(
            f"Unknown transaction journal event at line {line_number}"
        )

    def _append(self, event: str, transaction_id: str, **fields) -> None:
        self._ensure_writable()
        record = {
            "schema_version": 1,
            "record_sequence": self._next_record_sequence,
            "event": event,
            "transaction_id": transaction_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "previous_checksum": self._previous_checksum,
            **fields,
        }
        checksum = hashlib.sha256(_journal_json(record)).hexdigest()
        record["checksum"] = checksum
        line = _journal_json(record) + b"\n"
        try:
            with self.path.open("ab") as stream:
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as error:
            self._blocked_error = f"Journal append failed: {error}"
            raise TransactionJournalError(self._blocked_error) from error
        self._records.append(record)
        self._next_record_sequence += 1
        self._previous_checksum = checksum
        try:
            self._apply_record(record, self._next_record_sequence - 1)
        except JournalCorruptionError as error:
            self._blocked_error = str(error)
            raise

    def _ensure_writable(self) -> None:
        if self._blocked_error is not None:
            raise JournalIncompleteError(
                f"Journal writes are blocked: {self._blocked_error}"
            )

    def block(self, message: str) -> None:
        if self._blocked_error is None:
            self._blocked_error = message

    def mark_decision_uncertain(
        self, transaction_id: str, outcome: str, message: str
    ) -> None:
        transaction = self._transactions.get(transaction_id)
        if transaction is not None and transaction["status"] == "pending":
            transaction["status"] = f"{outcome}_unacknowledged"
        self.block(message)

    def begin(self, transaction_id: str, idempotency_key: str | None) -> None:
        self._ensure_writable()
        if any(
            item["status"] == "pending"
            for item in self._transactions.values()
        ):
            self.block("An earlier transaction has no durable decision")
            raise JournalIncompleteError(self._blocked_error)
        if idempotency_key is not None:
            existing_id = self._idempotency_keys.get(idempotency_key)
            if existing_id is not None:
                raise IdempotencyKeyConflictError(
                    idempotency_key, self.transaction_status(existing_id)
                )
        self._append(
            "intent",
            transaction_id,
            transaction_sequence=self._next_transaction_sequence,
            idempotency_key=idempotency_key,
        )

    def append_statement(
        self,
        transaction_id: str,
        sql: str,
        operation: str,
        parameters: tuple[Any, ...],
    ) -> None:
        transaction = self._transactions.get(transaction_id)
        if transaction is None or transaction["status"] != "pending":
            raise JournalIncompleteError(
                "Cannot journal a statement without a pending transaction intent"
            )
        if len(parameters) == 1 and isinstance(parameters[0], dict):
            style = "named"
            source = parameters[0]
            if not all(isinstance(key, str) for key in source):
                raise TypeError(
                    "Journaled named parameter keys must be strings"
                )
            values = {
                key: _encode_journal_value(value)
                for key, value in source.items()
            }
        else:
            style = "positional"
            positional = parameters
            if len(parameters) == 1 and isinstance(
                parameters[0], (tuple, list)
            ):
                positional = tuple(parameters[0])
            values = [_encode_journal_value(value) for value in positional]
        self._append(
            "statement",
            transaction_id,
            transaction_sequence=transaction["sequence"],
            statement={
                "sql": sql,
                "operation": operation,
                "parameter_style": style,
                "parameters": values,
            },
        )

    def decide(self, transaction_id: str, outcome: str) -> None:
        transaction = self._transactions.get(transaction_id)
        if transaction is None or transaction["status"] != "pending":
            raise JournalIncompleteError(
                "Cannot record a decision without a pending transaction intent"
            )
        self._append(
            "decision",
            transaction_id,
            transaction_sequence=transaction["sequence"],
            outcome=outcome,
        )

    def transaction_status(self, transaction_id: str) -> dict[str, Any]:
        transaction = self._transactions.get(transaction_id)
        if transaction is None:
            raise KeyError(transaction_id)
        return {
            key: value
            for key, value in transaction.items()
            if key != "statements"
        }

    def status_by_key(self, idempotency_key: str) -> dict[str, Any]:
        transaction_id = self._idempotency_keys.get(idempotency_key)
        if transaction_id is None:
            raise KeyError(idempotency_key)
        return self.transaction_status(transaction_id)

    def replay_entries(
        self, after_sequence: int
    ) -> tuple[int, list[dict[str, Any]]]:
        if self.blocked:
            raise JournalIncompleteError(
                f"Journal is incomplete: {self._blocked_error}"
            )
        target_sequence = self.highest_committed_sequence
        if after_sequence > target_sequence:
            raise JournalIncompleteError(
                "Recovery point sequence is newer than the journal's "
                "highest committed sequence"
            )
        entries = []
        for sequence in range(after_sequence + 1, target_sequence + 1):
            transaction = next(
                (
                    item for item in self._transactions.values()
                    if item["sequence"] == sequence
                ),
                None,
            )
            if transaction is None or transaction["status"] not in {
                "committed", "rolled_back"
            }:
                raise JournalIncompleteError(
                    f"Transaction sequence {sequence} is missing or unresolved"
                )
            entries.append(transaction)
        return target_sequence, entries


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


def _journal_table_references(sql: str) -> list[str]:
    return re.findall(
        r"\b(?:FROM|JOIN|INTO|UPDATE)\s+([A-Za-z_][A-Za-z0-9_]*)\b",
        sql,
        flags=re.IGNORECASE,
    )


_JOURNAL_SAFE_FUNCTIONS = {
    "ABS", "AVG", "CAST", "CHAR", "COALESCE", "COUNT", "HEX", "IFNULL",
    "INSTR", "LENGTH", "LOWER", "MAX", "MIN", "NULLIF", "QUOTE", "ROUND",
    "RTRIM", "SUBSTR", "SUBSTRING", "SUM", "TRIM", "UNICODE", "UPPER",
}
_JOURNAL_SQL_PAREN_KEYWORDS = {
    "CONFLICT", "EXISTS", "FILTER", "IN", "OVER", "SELECT", "VALUES",
}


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


@dataclass(frozen=True)
class RecoveryPolicy:
    mode: str = "observe"
    preserve_damage: bool = True
    rollback_directory: str | Path | None = None
    full_integrity: bool = True
    check_foreign_keys: bool = True

    def __post_init__(self):
        if self.mode not in {
            "observe",
            "prepare_candidate",
            "promote_verified",
            "fail_closed",
        }:
            raise ValueError(
                "mode must be observe, prepare_candidate, "
                "promote_verified, or fail_closed"
            )
        if not isinstance(self.preserve_damage, bool):
            raise TypeError("preserve_damage must be a bool")
        if not isinstance(self.full_integrity, bool):
            raise TypeError("full_integrity must be a bool")
        if not isinstance(self.check_foreign_keys, bool):
            raise TypeError("check_foreign_keys must be a bool")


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
    def __init__(
        self,
        database: ManagedSQLiteDatabase,
        transaction,
        idempotency_key: str | None = None,
    ):
        self._database = database
        self._transaction = transaction
        self._transaction_id = uuid.uuid4().hex
        self._idempotency_key = idempotency_key
        self._started = False

    @property
    def is_active(self) -> bool:
        return self._transaction.is_active

    @property
    def transaction_id(self) -> str:
        return self._transaction_id

    def begin(self):
        if self._started:
            raise RuntimeError("A managed transaction cannot be started twice")
        self._database._begin_managed_transaction(
            self._transaction_id, self._idempotency_key
        )
        try:
            self._transaction.begin()
        except Exception as error:
            self._database._record_sqlite_failure(
                error, action="managed_transaction_begin_failed"
            )
            try:
                self._database._write_journal_decision(
                    self._transaction_id, "rolled_back"
                )
            except JournalDecisionError:
                self._database._finish_managed_transaction(
                    self._transaction_id, "uncertain", str(error)
                )
                raise
            self._database._finish_managed_transaction(
                self._transaction_id, "failed", str(error)
            )
            raise
        self._started = True
        return self

    def commit(self) -> None:
        if not self._started or not self._transaction.is_active:
            raise RuntimeError("The managed transaction has not begun")
        self._database._check_external_database_change()
        if self._database._external_change_detected \
                and self._database._active_transaction_mutated:
            transaction_id = self._transaction_id
            try:
                self._transaction.rollback()
            except Exception as error:
                self._database._record_sqlite_failure(
                    error, action="managed_transaction_rollback_failed"
                )
                self._database._finish_managed_transaction(
                    transaction_id, "uncertain", str(error)
                )
                raise
            try:
                self._database._write_journal_decision(
                    transaction_id, "rolled_back"
                )
            except JournalDecisionError:
                self._database._finish_managed_transaction(
                    transaction_id, "uncertain",
                    "External database modification detected",
                )
                raise
            self._database._finish_managed_transaction(
                transaction_id, "rolled_back",
                "External database modification detected",
            )
            raise ExternalDatabaseModificationError(
                "The managed transaction was rolled back because another "
                "connection modified the database"
            )
        if self._transaction_id in self._database._failed_journal_transactions:
            try:
                self._transaction.rollback()
                self._database._write_journal_decision(
                    self._transaction_id, "rolled_back"
                )
            except Exception as error:
                self._database._record_sqlite_failure(
                    error, action="managed_transaction_rollback_failed"
                )
                self._database._finish_managed_transaction(
                    self._transaction_id, "uncertain", str(error)
                )
                raise
            self._database._finish_managed_transaction(
                self._transaction_id, "rolled_back"
            )
            raise JournalTransactionAbortedError(self._transaction_id)
        self._database._run_invariants(
            self._transaction_id, self._transaction
        )
        try:
            self._transaction.commit()
        except Exception as error:
            self._database._record_sqlite_failure(
                error, action="managed_transaction_commit_failed"
            )
            transaction_id = self._transaction_id
            if self._transaction.is_active:
                try:
                    self._transaction.rollback()
                except Exception as rollback_error:
                    self._database._record_sqlite_failure(
                        rollback_error,
                        action="managed_transaction_rollback_failed",
                    )
                    self._database._mark_journal_blocked(
                        f"Rollback outcome is uncertain: {rollback_error}"
                    )
                    self._database._finish_managed_transaction(
                        transaction_id,
                        "uncertain",
                        f"{error}; rollback failed: {rollback_error}",
                    )
                    raise
                try:
                    self._database._write_journal_decision(
                        transaction_id, "rolled_back"
                    )
                except JournalDecisionError:
                    self._database._finish_managed_transaction(
                        transaction_id, "uncertain", str(error)
                    )
                    raise
                self._database._finish_managed_transaction(
                    transaction_id, "rolled_back", str(error)
                )
            else:
                if self._database._journal is not None:
                    try:
                        self._database._write_journal_decision(
                            transaction_id, "uncertain"
                        )
                    except JournalDecisionError:
                        self._database._finish_managed_transaction(
                            transaction_id, "uncertain", str(error)
                        )
                        raise
                    self._database._mark_journal_blocked(
                        "SQLite commit outcome is uncertain"
                    )
                self._database._finish_managed_transaction(
                    transaction_id,
                    "uncertain",
                    str(error),
                )
            raise

        transaction_id = self._transaction_id
        try:
            self._database._write_journal_decision(
                transaction_id, "committed"
            )
        except JournalDecisionError:
            self._database._finish_managed_transaction(
                transaction_id, "uncertain",
                "SQLite committed but its journal decision was not durable",
            )
            raise
        self._database._finish_managed_transaction(
            transaction_id, "committed"
        )
        self._database._after_managed_commit(transaction_id)

    def rollback(self) -> None:
        if not self._started:
            self._transaction.rollback()
            return
        transaction_id = self._transaction_id
        try:
            self._transaction.rollback()
        except Exception as error:
            self._database._record_sqlite_failure(
                error, action="managed_transaction_rollback_failed"
            )
            self._database._mark_journal_blocked(
                f"Rollback outcome is uncertain: {error}"
            )
            self._database._finish_managed_transaction(
                transaction_id, "uncertain", str(error)
            )
            raise
        try:
            self._database._write_journal_decision(
                transaction_id, "rolled_back"
            )
        except JournalDecisionError:
            self._database._finish_managed_transaction(
                transaction_id, "uncertain", "SQLite rolled back"
            )
            raise
        self._database._finish_managed_transaction(
            transaction_id, "rolled_back"
        )

    def execute(self, sql: str, *parameters: Any) -> None:
        self._database._execute_statement(
            self._transaction.execute, sql, parameters, operation="execute"
        )

    def fetchall(self, sql: str, *parameters: Any) -> list[list[Any]]:
        return self._database._execute_statement(
            self._transaction.fetchall, sql, parameters, operation="fetchall"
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
            if item["present"]:
                item["sha256"] = file_sha256(path)
        inventory.append(item)
    return inventory


def _remove_sqlite_sidecars(database_path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        Path(str(database_path) + suffix).unlink(missing_ok=True)


def _sidecar_state(database_path: Path) -> dict[str, Any]:
    sidecars = _sidecar_inventory(database_path)
    present = [item for item in sidecars if item["present"]]
    return {
        "sidecars": sidecars,
        "present_suffixes": [item["suffix"] for item in present],
        "wal_present": any(
            item["suffix"] == "-wal" and item["present"]
            for item in sidecars
        ),
        "shm_present": any(
            item["suffix"] == "-shm" and item["present"]
            for item in sidecars
        ),
        "rollback_journal_present": any(
            item["suffix"] == "-journal" and item["present"]
            for item in sidecars
        ),
    }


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
                 health_policy: ManagedHealthPolicy | None = None,
                 transaction_journal: str | Path | None = None,
                 recovery: RecoveryPolicy | None = None):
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
        if recovery is not None and not isinstance(recovery, RecoveryPolicy):
            raise TypeError("recovery must be a RecoveryPolicy")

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
        self.recovery = recovery or RecoveryPolicy()
        self.journal_path: Path | None = None
        self._journal: _TransactionJournal | None = None
        self._journal_blocked_error: str | None = None
        self._failed_journal_transactions: set[str] = set()
        journal_path = None
        if transaction_journal is not None:
            journal_path = Path(transaction_journal).expanduser().resolve(
                strict=False
            )
            if journal_path == path.resolve(strict=False):
                raise ValueError(
                    "Transaction journal must be separate from the SQLite database"
                )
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
        self._active_transaction_mutated = False
        self._running_health_callback = False
        self._fail_closed = False
        self._data_version: int | None = None
        self._external_change_detected = False
        self._recovery_actions: list[dict[str, Any]] = []
        self._recovery_result = RecoveryResult(
            status="healthy",
            reason=(
                "No managed issue has been observed; this is not an "
                "integrity certification."
            ),
        )
        if self.recovery_points.mode in {"transaction", "interval"} and (
            not hasattr(_native.SQLiteConnection, "in_transaction")
            or not hasattr(_native.SQLiteConnection, "_statement_is_read_only")
        ):
            raise RuntimeError(
                "Automatic recovery-point policies require a rebuilt Storq native extension"
            )
        if journal_path is not None:
            self._journal = _TransactionJournal(journal_path)
            self.journal_path = journal_path
            self._journal_blocked_error = self._journal.blocked_error
        self._commits_since_recovery_point = 0
        self._last_recovery_point_at = datetime.now(timezone.utc)
        self.adapter = _native.SQLiteAdapter()
        adapter_config = _native.AdapterConfig()
        adapter_config.database_path = str(path)
        try:
            self.adapter.initialize(adapter_config)
        except BaseException:
            if self._journal is not None:
                self._journal.close()
            raise

        connection_config = _native.DatabaseConnectionConfig()
        connection_config.database_path = str(path)
        connection_config.read_only = read_only
        connection_config.timeout = timedelta(milliseconds=timeout_ms)
        try:
            self.connection = self.adapter.connect(connection_config)
        except BaseException:
            self.adapter.shutdown()
            if self._journal is not None:
                self._journal.close()
            raise

    def __enter__(self) -> ManagedSQLiteDatabase:
        try:
            self.connection.open()
            self._initialize_recovery_monitor()
        except BaseException as error:
            self._record_sqlite_failure(
                error, action="connection_open_failed"
            )
            try:
                self.close()
            except BaseException as cleanup_error:
                raise cleanup_error from error
            raise
        return self

    def __exit__(self, exception_type, exception, traceback) -> bool:
        self.close()
        return False

    def close(self) -> None:
        try:
            self.connection.close()
        finally:
            try:
                self.adapter.shutdown()
            finally:
                if self._journal is not None:
                    self._journal.close()

    @property
    def is_open(self) -> bool:
        return self.connection.is_open

    @property
    def is_healthy(self) -> bool:
        if self._fail_closed:
            return False
        if (
            self._recovery_actions
            and self._recovery_actions[-1].get("action")
            == "monitor_initialization_failed"
        ):
            return True
        return bool(getattr(self.connection, "is_healthy", True))

    @property
    def health_error(self) -> str:
        if self._fail_closed:
            return "Fail-closed recovery policy requires manual operator action"
        return str(getattr(self.connection, "health_error", ""))

    def _record_recovery_state(
        self,
        status: str,
        reason: str,
        action: str,
        *,
        selected_point: dict[str, Any] | None = None,
        elapsed_data_loss_seconds: float | None = None,
        verification_evidence: dict[str, Any] | None = None,
        candidate_path: str | None = None,
    ) -> RecoveryResult:
        event = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "action": action,
            "status": status,
            "reason": reason,
        }
        if candidate_path is not None:
            event["candidate_path"] = candidate_path
        if selected_point is not None:
            event["selected_generation"] = selected_point.get("generation")
        self._recovery_actions.append(event)
        self._recovery_result = RecoveryResult(
            status=status,
            reason=reason,
            selected_point=copy.deepcopy(selected_point),
            elapsed_data_loss_seconds=elapsed_data_loss_seconds,
            verification_evidence=copy.deepcopy(verification_evidence),
            candidate_path=candidate_path,
            action_log=tuple(copy.deepcopy(self._recovery_actions)),
        )
        return copy.deepcopy(self._recovery_result)

    def _initialize_recovery_monitor(self) -> None:
        try:
            self._data_version = self._read_data_version()
        except Exception as error:
            category, uncertain = _error_category(error)
            status = (
                "recovery_required"
                if category in {"sqlite_corruption", "sqlite_io"} or uncertain
                else "inconclusive"
            )
            self._record_recovery_state(
                status,
                f"Unable to establish the SQLite external-change baseline: {error}",
                "monitor_initialization_failed",
            )
            return
        self._record_recovery_state(
            "healthy",
            "Connection opened; no integrity certification has been performed.",
            "connection_opened",
        )

    def _read_data_version(self) -> int:
        rows = self.connection.fetchall("PRAGMA data_version")
        if len(rows) != 1 or len(rows[0]) != 1 \
                or isinstance(rows[0][0], bool) \
                or not isinstance(rows[0][0], int):
            raise RuntimeError("SQLite returned an invalid PRAGMA data_version")
        return rows[0][0]

    def _check_external_database_change(self) -> None:
        if self._data_version is None or self._external_change_detected:
            return
        try:
            current_version = self._read_data_version()
        except Exception as error:
            category, uncertain = _error_category(error)
            status = (
                "recovery_required"
                if category in {"sqlite_corruption", "sqlite_io"} or uncertain
                else "inconclusive"
            )
            self._data_version = None
            self._record_recovery_state(
                status,
                f"Unable to verify the database change version: {error}",
                "external_change_check_failed",
            )
            return
        if current_version != self._data_version:
            self._external_change_detected = True
            self._record_recovery_state(
                "inconclusive",
                "PRAGMA data_version changed outside this managed connection; "
                "recovery-point assumptions are untrusted.",
                "external_change_detected",
            )

    def _record_sqlite_failure(
        self, error: Exception, *, action: str
    ) -> None:
        category, uncertain = _error_category(error)
        if category not in {"sqlite_corruption", "sqlite_io"} and not uncertain:
            return
        self._record_recovery_state(
            "recovery_required",
            f"Managed SQLite operation reported {category}: {error}",
            action,
        )

    @property
    def recovery_result(self) -> RecoveryResult:
        return copy.deepcopy(self._recovery_result)

    @property
    def recovery_action_log(self) -> tuple[dict[str, Any], ...]:
        return tuple(copy.deepcopy(self._recovery_actions))

    @property
    def operation_history(self) -> tuple[ManagedOperationRecord, ...]:
        return tuple(self._operation_records)

    @property
    def transaction_history(self) -> tuple[ManagedTransactionRecord, ...]:
        return tuple(self._transaction_records)

    def execute(self, sql: str, *parameters: Any) -> None:
        if self._journal is not None:
            self._ensure_journal_writable()
        if (
            not self._fail_closed
            and not self.is_healthy
            and self._is_mutating_statement(sql, _sql_category(sql))
        ):
            native_error = getattr(_native, "StorqNativeError", None)
            if native_error is not None:
                raise native_error("Managed SQLite connection is unhealthy")
        self._run_managed_statement(
            self.connection.execute,
            lambda transaction: transaction.execute,
            sql,
            parameters,
            operation="execute",
        )

    def fetchall(self, sql: str, *parameters: Any) -> list[list[Any]]:
        return self._run_managed_statement(
            self.connection.fetchall,
            lambda transaction: transaction.fetchall,
            sql,
            parameters,
            operation="fetchall",
        )

    def fetchone(self, sql: str, *parameters: Any) -> list[Any] | None:
        rows = self.fetchall(sql, *parameters)
        return rows[0] if rows else None

    def _in_transaction(self) -> bool:
        return bool(getattr(self.connection, "in_transaction", False))

    def transaction(
        self, *, idempotency_key: str | None = None
    ) -> _ManagedSQLiteTransaction:
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str)
            or not idempotency_key.strip()
            or len(idempotency_key) > 256
        ):
            raise ValueError(
                "idempotency_key must be a non-empty string of at most 256 characters"
            )
        if idempotency_key is not None and self._journal is None:
            raise ValueError(
                "idempotency_key requires transaction_journal configuration"
            )
        self._ensure_journal_writable()
        return _ManagedSQLiteTransaction(
            self,
            self.connection.transaction(),
            idempotency_key,
        )

    def _run_managed_statement(
        self, execute, transaction_execute, sql: str,
        parameters: tuple[Any, ...], *, operation: str,
    ):
        category = _sql_category(sql)
        needs_journal_transaction = (
            self._journal is not None
            and self._active_transaction_id is None
            and self._needs_journal_transaction(sql, category)
        )
        needs_invariant_transaction = (
            self._active_transaction_id is None
            and self.health_policy.invariants
            and not self.read_only
            and self._needs_invariant_transaction(sql, category)
        )
        if needs_journal_transaction or needs_invariant_transaction:
            transaction = self.transaction()
            with transaction:
                return self._execute_statement(
                    transaction_execute(transaction._transaction),
                    sql,
                    parameters,
                    operation=operation,
                )
        if self._journal is not None and category == "transaction":
            raise TransactionJournalError(
                "Use database.transaction() instead of transaction-control SQL "
                "when journaling is enabled"
            )
        return self._execute_statement(
            execute, sql, parameters, operation=operation
        )

    @staticmethod
    def _is_read_only_pragma(sql: str) -> bool:
        normalized = " ".join(sql.strip().rstrip(";").strip().lower().split())
        return normalized in {
            "pragma data_version",
            "pragma journal_mode",
            "pragma quick_check",
            "pragma integrity_check",
            "pragma foreign_key_check",
        }

    def _statement_mutates_database(
        self, sql: str, category: str, *, default: bool
    ) -> bool:
        if category == "pragma" and self._is_read_only_pragma(sql):
            return False
        statement_is_read_only = getattr(
            self.connection, "_statement_is_read_only", None
        )
        if callable(statement_is_read_only):
            try:
                return not statement_is_read_only(sql)
            except ValueError:
                return default
        return default

    def _needs_journal_transaction(self, sql: str, category: str) -> bool:
        if category == "read":
            return False
        if category == "pragma":
            return self._statement_mutates_database(
                sql, category, default=("=" in sql)
            )
        return True

    def _needs_invariant_transaction(self, sql: str, category: str) -> bool:
        if category in {"write", "schema"}:
            return True
        if category not in {"with", "pragma"}:
            return False
        return self._statement_mutates_database(sql, category, default=False)

    def _validate_journal_statement(self, sql: str) -> None:
        if not isinstance(sql, str):
            raise JournalUnsupportedSQLError(
                "Journaled statements must be SQL strings"
            )
        normalized = sql.strip()
        if normalized.endswith(";"):
            normalized = normalized[:-1].rstrip()
        if (
            not normalized
            or ";" in normalized
            or "--" in normalized
            or "/*" in normalized
            or "*/" in normalized
            or "__storq_replay_cursor" in normalized.lower()
        ):
            raise JournalUnsupportedSQLError(
                "Journaled SQL cannot contain comments, multiple statements, "
                "or the reserved replay-cursor table"
            )

        category = _sql_category(normalized)
        if category not in {"read", "write"}:
            raise JournalUnsupportedSQLError(
                "The journal supports only deterministic SELECT and "
                "INSERT/UPDATE/DELETE statements"
            )
        if category == "write" and not re.match(
            r"^\s*(INSERT|UPDATE|DELETE)\b", normalized, re.IGNORECASE
        ):
            raise JournalUnsupportedSQLError(
                "Only INSERT, UPDATE, and DELETE can be replayed"
            )
        if category == "read" and re.match(
            r"^\s*WITH\b", normalized, re.IGNORECASE
        ):
            raise JournalUnsupportedSQLError(
                "Common-table expressions are not in the strict replay subset"
            )
        if re.search(
            r"\b(CURRENT_DATE|CURRENT_TIME|CURRENT_TIMESTAMP)\b",
            normalized,
            flags=re.IGNORECASE,
        ):
            raise JournalUnsupportedSQLError(
                "Nondeterministic SQLite time keywords are not replayable"
            )

        references = _journal_table_references(normalized)
        if category == "write" and not references:
            raise JournalUnsupportedSQLError(
                "Unable to identify a replayable write target"
            )
        referenced_tables = {name.lower() for name in references}
        function_sql = normalized
        insert_columns = re.search(
            r"\bINSERT\s+INTO\s+[A-Za-z_][A-Za-z0-9_]*\s*(\([^)]*\))",
            function_sql,
            flags=re.IGNORECASE,
        )
        if insert_columns is not None:
            function_sql = (
                function_sql[:insert_columns.start(1)]
                + " "
                + function_sql[insert_columns.end(1):]
            )
        for function_name in re.findall(
            r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(",
            function_sql,
        ):
            upper_name = function_name.upper()
            if upper_name in _JOURNAL_SAFE_FUNCTIONS \
                    or upper_name in _JOURNAL_SQL_PAREN_KEYWORDS:
                continue
            if function_name.lower() in referenced_tables:
                continue
            raise JournalUnsupportedSQLError(
                f"Function {function_name!r} is not in the deterministic replay subset"
            )

        for table_name in referenced_tables:
            if table_name.startswith("sqlite_"):
                raise JournalUnsupportedSQLError(
                    "SQLite internal tables cannot be journaled"
                )
            table_rows = self.connection.fetchall(
                "SELECT type, sql FROM sqlite_master WHERE name = ?",
                table_name,
            )
            if not table_rows or table_rows[0][0] != "table":
                raise JournalUnsupportedSQLError(
                    f"Journaled SQL must reference ordinary tables; "
                    f"{table_name!r} is not one"
                )
            create_sql = str(table_rows[0][1] or "").lower()
            if "create virtual table" in create_sql:
                raise JournalUnsupportedSQLError(
                    f"Virtual table {table_name!r} cannot be replayed"
                )
            if re.search(
                r"\b(CURRENT_DATE|CURRENT_TIME|CURRENT_TIMESTAMP)\b|"
                r"\b(RANDOM|RANDOMBLOB|DATETIME|JULIANDAY|STRFTIME|"
                r"UNIXEPOCH)\s*\(",
                create_sql,
            ):
                raise JournalUnsupportedSQLError(
                    f"Table {table_name!r} has a nondeterministic schema default"
                )

        if category == "write":
            trigger_rows = self.connection.fetchall(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' LIMIT 1"
            )
            if trigger_rows:
                raise JournalUnsupportedSQLError(
                    "Replay is disabled while the database contains triggers"
                )

    def _execute_statement(
        self,
        execute,
        sql: str,
        parameters: tuple[Any, ...],
        *,
        operation: str,
    ):
        if self._fail_closed and self._is_mutating_statement(
            sql, _sql_category(sql)
        ):
            raise RuntimeError(
                "Managed writes are blocked by the fail_closed recovery policy"
            )
        category = _sql_category(sql)
        self._check_external_database_change()
        mutating = self._is_mutating_statement(sql, category)
        if self._active_transaction_id is not None and mutating:
            self._active_transaction_mutated = True
        if self._external_change_detected and mutating:
            raise ExternalDatabaseModificationError(
                "Managed writes are blocked because an external database "
                "modification made recovery assumptions untrusted"
            )
        transaction_id = self._active_transaction_id or uuid.uuid4().hex
        was_in_managed_transaction = self._active_transaction_id is not None
        if self._journal is not None \
                and transaction_id in self._failed_journal_transactions:
            raise JournalTransactionAbortedError(transaction_id)
        if self._journal is not None and was_in_managed_transaction:
            self._ensure_journal_writable()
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
            if self._journal is not None and was_in_managed_transaction:
                self._ensure_journal_writable()
                if operation not in {"execute", "fetchall"}:
                    raise JournalUnsupportedSQLError(
                        f"Unsupported journal operation: {operation}"
                    )
                self._validate_journal_statement(sql)
                self._journal.append_statement(
                    transaction_id, sql, operation, parameters
                )
            result = execute(sql, *parameters)
            self._check_external_database_change()
        except Exception as error:
            self._record_sqlite_failure(error, action="managed_operation_failed")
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
            if self._journal is not None and was_in_managed_transaction:
                self._failed_journal_transactions.add(transaction_id)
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
        return self._statement_mutates_database(
            sql, category, default=(category in {"write", "schema"})
        )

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

    def _begin_managed_transaction(
        self,
        transaction_id: str,
        idempotency_key: str | None,
    ) -> str:
        if self._fail_closed:
            raise RuntimeError(
                "Managed writes are blocked by the fail_closed recovery policy"
            )
        if self._active_transaction_id is not None:
            raise RuntimeError("A managed transaction is already active")
        self._check_external_database_change()
        self._ensure_journal_writable()
        if self._journal is not None:
            self._journal.begin(transaction_id, idempotency_key)
        self._active_transaction_id = transaction_id
        self._active_transaction_mutated = False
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

    def _ensure_journal_writable(self) -> None:
        if self._journal_blocked_error is not None:
            raise JournalIncompleteError(
                f"Managed writes are blocked by the transaction journal: "
                f"{self._journal_blocked_error}"
            )
        if self._journal is not None and self._journal.blocked:
            self._journal_blocked_error = self._journal.blocked_error
            raise JournalIncompleteError(
                f"Managed writes are blocked by the transaction journal: "
                f"{self._journal_blocked_error}"
            )

    def _mark_journal_blocked(self, message: str) -> None:
        if self._journal is None:
            return
        self._journal_blocked_error = message
        self._journal.block(message)
        mark_unhealthy = getattr(self.connection, "_mark_unhealthy", None)
        if callable(mark_unhealthy):
            mark_unhealthy(f"Transaction journal is blocked: {message}")

    def _write_journal_decision(
        self, transaction_id: str, outcome: str
    ) -> None:
        if self._journal is None:
            return
        try:
            self._journal.decide(transaction_id, outcome)
        except Exception as error:
            self._mark_journal_blocked(str(error))
            self._journal.mark_decision_uncertain(
                transaction_id, outcome, str(error)
            )
            raise JournalDecisionError(
                transaction_id, outcome, error
            ) from error
        if outcome == "uncertain":
            self._mark_journal_blocked(
                f"Transaction {transaction_id} has an uncertain outcome"
            )

    def transaction_status(
        self,
        *,
        transaction_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if self._journal is None:
            raise RuntimeError(
                "transaction_status requires transaction_journal configuration"
            )
        if (transaction_id is None) == (idempotency_key is None):
            raise ValueError(
                "Provide exactly one of transaction_id or idempotency_key"
            )
        if transaction_id is not None:
            return self._journal.transaction_status(transaction_id)
        return self._journal.status_by_key(idempotency_key)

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
            self._active_transaction_mutated = False
        self._failed_journal_transactions.discard(transaction_id)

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
            self._mark_journal_blocked(
                f"Rollback outcome is uncertain: {error}"
            )
            self._finish_managed_transaction(
                transaction_id, "uncertain", str(error)
            )
            raise
        try:
            self._write_journal_decision(transaction_id, "rolled_back")
        except JournalDecisionError:
            self._finish_managed_transaction(
                transaction_id, "uncertain", "SQLite rolled back"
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
            self._record_recovery_state(
                "recovery_required",
                f"Post-commit {check_name} health check failed: {error}",
                "post_commit_health_check_failed",
            )
            raise PostCommitHealthCheckError(
                transaction_id, check_name, None, error
            ) from error

        if not passed:
            self.connection._mark_unhealthy(
                f"Post-commit {check_name} health check reported: {findings}"
            )
            self._record_recovery_state(
                "recovery_required",
                f"Post-commit {check_name} health check reported: {findings}",
                "post_commit_health_check_failed",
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
            self._record_sqlite_failure(
                error, action=f"{check}_failed"
            )
            self.connection._mark_unhealthy(
                f"SQLite {check} failed: {error}"
            )
            raise

        if rows != ["ok"]:
            self._record_recovery_state(
                "recovery_required",
                f"SQLite {check} reported: {'; '.join(rows)}",
                f"{check}_failed",
            )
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
        if self._active_transaction_id is not None \
                or self.connection.in_transaction:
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
        if self._active_transaction_id is not None or self._in_transaction():
            raise RuntimeError(
                "Create backups only after the active transaction commits"
            )
        self._ensure_journal_writable()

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
            source_data_version_before = self._read_data_version()
            journal_mode_rows = self.fetchone("PRAGMA journal_mode")
            if not journal_mode_rows:
                raise RuntimeError("Unable to determine SQLite journal mode")
            journal_mode = str(journal_mode_rows[0]).lower()
            if journal_mode in {"off", "memory"}:
                raise RuntimeError(
                    f"SQLite journal mode {journal_mode!r} is unsupported for verified recovery points"
                )

            snapshot.create(request)
            source_data_version_after = self._read_data_version()
            if source_data_version_before != source_data_version_after:
                raise ExternalDatabaseModificationError(
                    "The source data_version changed while creating the "
                    "recovery snapshot"
                )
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
            source_sidecars = _sidecar_inventory(source_path)
            manifest = {
                "schema_version": 2,
                "generation": generation,
                "source": str(source_path),
                "source_identity": source_identity,
                "source_hash": source_identity["main_file_sha256"],
                "source_size": source_stat.st_size,
                "source_sidecars": source_sidecars,
                "source_sidecar_state": _sidecar_state(source_path),
                "backup_sidecar_state": {
                    "sidecars": [],
                    "present_suffixes": [],
                    "wal_present": False,
                    "shm_present": False,
                    "rollback_journal_present": False,
                },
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
                    "highest_committed_transaction_sequence": (
                        self._journal.highest_committed_sequence
                        if self._journal is not None else None
                    ),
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

    def replay_committed_transactions(
        self,
        candidate: str | Path,
        *,
        after: int | dict[str, Any] = 0,
    ) -> dict[str, Any]:
        if self._journal is None:
            raise RuntimeError(
                "Transaction replay requires transaction_journal configuration"
            )
        if isinstance(after, bool):
            raise TypeError("after must be a transaction sequence or recovery point")
        if isinstance(after, int):
            base_sequence = after
        elif isinstance(after, dict):
            recovery_point = after.get("recovery_point")
            base_sequence = (
                recovery_point.get("highest_committed_transaction_sequence")
                if isinstance(recovery_point, dict) else None
            )
            if base_sequence is None:
                raise JournalIncompleteError(
                    "Recovery point does not contain a journal sequence fence"
                )
        else:
            raise TypeError(
                "after must be a transaction sequence or recovery-point manifest"
            )
        if isinstance(base_sequence, bool) or not isinstance(base_sequence, int) \
                or base_sequence < 0:
            raise ValueError("Recovery-point sequence must be a non-negative integer")

        target_sequence, _ = self._journal.replay_entries(base_sequence)
        candidate_path = Path(candidate).expanduser().resolve(strict=False)
        if candidate_path == self.path.resolve(strict=False):
            raise ValueError("Replay candidate must differ from the source database")
        if not candidate_path.exists() or not candidate_path.is_file():
            raise FileNotFoundError(
                f"Replay candidate must be an existing database file: {candidate_path}"
            )

        replayed_ids: list[str] = []
        skipped_rollback_count = 0
        last_sequence = base_sequence
        with ManagedSQLiteDatabase(candidate_path) as recovered:
            with recovered.transaction() as transaction:
                transaction.execute(
                    'CREATE TABLE IF NOT EXISTS "__storq_replay_cursor" ('
                    "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                    "base_sequence INTEGER NOT NULL, "
                    "last_sequence INTEGER NOT NULL, "
                    "last_transaction_id TEXT NOT NULL)"
                )
                cursor = transaction.fetchone(
                    'SELECT base_sequence, last_sequence '
                    'FROM "__storq_replay_cursor" WHERE singleton = 1'
                )
                if cursor is None:
                    transaction.execute(
                        'INSERT INTO "__storq_replay_cursor" '
                        "(singleton, base_sequence, last_sequence, "
                        "last_transaction_id) VALUES (1, ?, ?, ?)",
                        base_sequence,
                        base_sequence,
                        f"checkpoint:{base_sequence}",
                    )
                elif cursor[0] != base_sequence:
                    raise JournalIncompleteError(
                        "Candidate replay cursor was initialized from a "
                        "different recovery-point sequence"
                    )
                last_sequence = (
                    base_sequence if cursor is None else int(cursor[1])
                )

            if last_sequence < base_sequence or last_sequence > target_sequence:
                raise JournalIncompleteError(
                    "Candidate replay cursor is outside the journal's replay range"
                )
            _, entries = self._journal.replay_entries(last_sequence)
            for entry in entries:
                sequence = entry["sequence"]
                if sequence != last_sequence + 1:
                    raise JournalIncompleteError(
                        f"Replay sequence gap before transaction {sequence}"
                    )
                try:
                    with recovered.transaction() as transaction:
                        if entry["status"] == "committed":
                            for statement in entry["statements"]:
                                sql = statement["sql"]
                                recovered._validate_journal_statement(sql)
                                encoded = statement["parameters"]
                                if statement["parameter_style"] == "named":
                                    parameters = {
                                        name: _decode_journal_value(value)
                                        for name, value in encoded.items()
                                    }
                                    args = (parameters,)
                                else:
                                    args = tuple(
                                        _decode_journal_value(value)
                                        for value in encoded
                                    )
                                if statement["operation"] == "fetchall":
                                    transaction.fetchall(sql, *args)
                                elif statement["operation"] == "execute":
                                    transaction.execute(sql, *args)
                                else:
                                    raise JournalCorruptionError(
                                        "Journal contains an unsupported SQL operation"
                                    )
                        transaction.execute(
                            'UPDATE "__storq_replay_cursor" '
                            "SET last_sequence = ?, last_transaction_id = ? "
                            "WHERE singleton = 1 AND last_sequence = ?",
                            sequence,
                            entry["transaction_id"],
                            last_sequence,
                        )
                    last_sequence = sequence
                    if entry["status"] == "committed":
                        replayed_ids.append(entry["transaction_id"])
                    else:
                        skipped_rollback_count += 1
                except Exception as error:
                    raise JournalReplayError(
                        entry["transaction_id"], last_sequence, error
                    ) from error

        result = {
            "status": "complete",
            "complete": True,
            "candidate": str(candidate_path),
            "base_sequence": base_sequence,
            "last_replayed_sequence": last_sequence,
            "target_sequence": target_sequence,
            "replayed_transaction_ids": replayed_ids,
            "rolled_back_transactions_skipped": skipped_rollback_count,
        }
        replay_path = candidate_path.with_suffix(
            candidate_path.suffix + ".storq-replay.json"
        )
        replay_path.write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        result["replay_evidence"] = str(replay_path.resolve())
        return result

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
        for suffix in ("-wal", "-shm", "-journal"):
            if Path(str(candidate_path) + suffix).exists():
                raise FileExistsError(
                    f"Restore candidate sidecar already exists: "
                    f"{candidate_path}{suffix}"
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

    def execute_recovery_policy(
        self,
        *,
        candidate: str | Path | None = None,
        backup_directory: str | Path | None = None,
    ) -> dict[str, Any]:
        policy = self.recovery
        if policy.mode == "observe":
            self._record_recovery_state(
                self._recovery_result.status,
                "Observe policy: detection and write blocking only; "
                "no candidate or source modification.",
                "observe_policy",
            )
            return {
                "status": self._recovery_result.status,
                "promoted": False,
                "candidate": None,
                "rollback": None,
                "policy": policy.mode,
                "recovery_result": self.recovery_result,
            }

        if policy.mode == "fail_closed":
            self._fail_closed = True
            mark_unhealthy = getattr(
                self.connection,
                "_mark_unhealthy",
                None,
            )
            if callable(mark_unhealthy):
                mark_unhealthy(
                    "Fail-closed recovery policy requires manual operator action"
                )
            state = self._record_recovery_state(
                "recovery_failed",
                "Fail-closed policy blocks writes and source promotion.",
                "fail_closed",
            )
            return {
                "status": state.status,
                "promoted": False,
                "candidate": None,
                "rollback": None,
                "policy": policy.mode,
                "recovery_result": state,
            }

        recovery = self.prepare_recovery_candidate(
            candidate=candidate,
            backup_directory=backup_directory,
            full_integrity=policy.full_integrity,
        )
        if policy.mode == "prepare_candidate":
            return {
                "status": recovery.status,
                "promoted": False,
                "candidate": recovery.candidate_path,
                "rollback": None,
                "policy": policy.mode,
                "recovery_result": recovery,
            }

        if recovery.status != "recovery_ready":
            return {
                "status": (
                    "blocked"
                    if recovery.status == "healthy"
                    else recovery.status
                ),
                "promoted": False,
                "candidate": recovery.candidate_path,
                "rollback": None,
                "policy": policy.mode,
                "recovery_result": recovery,
                "limitations": [
                    (
                        "No recovery candidate is needed; automatic promotion "
                        "was not performed."
                        if recovery.status == "healthy"
                        else "Automatic promotion requires a fully verified "
                        "candidate."
                    )
                ],
            }
        if not recovery.verification_evidence:
            return {
                "status": "inconclusive",
                "promoted": False,
                "candidate": recovery.candidate_path,
                "rollback": None,
                "policy": policy.mode,
                "recovery_result": recovery,
                "limitations": ["Independent verification evidence is missing."],
            }

        replay = recovery.verification_evidence.get("replay")
        if self._journal is not None \
                and (not isinstance(replay, dict)
                     or replay.get("complete") is not True):
            return {
                "status": "incomplete",
                "promoted": False,
                "candidate": recovery.candidate_path,
                "rollback": None,
                "policy": policy.mode,
                "recovery_result": recovery,
                "limitations": [
                    "Post-checkpoint transaction replay did not complete."
                ],
            }

        if self.is_open:
            return {
                "status": "blocked",
                "promoted": False,
                "candidate": recovery.candidate_path,
                "rollback": None,
                "policy": policy.mode,
                "recovery_result": recovery,
                "limitations": [
                    "Close the managed connection before automatic promotion."
                ],
            }

        recovery_result = {
            "status": "passed",
            "complete": True,
            "candidate": recovery.candidate_path,
            "replay": replay,
            "verification": recovery.verification_evidence.get(
                "verification"
            ),
        }
        promotion = self.promote_recovered_candidate(
            recovery.candidate_path,
            full_integrity=policy.full_integrity,
            check_foreign_keys=policy.check_foreign_keys,
            rollback_directory=policy.rollback_directory,
            preserve_damage=policy.preserve_damage,
            recovery_result=recovery_result,
        )
        if promotion.get("promoted") is True:
            self._record_recovery_state(
                "promoted",
                "Verified candidate promoted by the promote_verified policy.",
                "automatic_promotion",
                candidate_path=recovery.candidate_path,
                selected_point=recovery.selected_point,
                elapsed_data_loss_seconds=(
                    recovery.elapsed_data_loss_seconds
                ),
                verification_evidence=recovery.verification_evidence,
            )
        return {
            "status": promotion["status"],
            "promoted": promotion["promoted"],
            "candidate": recovery.candidate_path,
            "rollback": promotion.get("rollback"),
            "policy": policy.mode,
            "recovery_result": self.recovery_result,
            "promotion": promotion,
        }

    def prepare_recovery_candidate(
        self,
        candidate: str | Path | None = None,
        backup_directory: str | Path | None = None,
        *,
        full_integrity: bool = True,
    ) -> RecoveryResult:
        if not isinstance(full_integrity, bool):
            raise TypeError("full_integrity must be a bool")
        if self._active_transaction_id is not None or self._in_transaction():
            raise RuntimeError(
                "A recovery candidate cannot be prepared during a transaction"
            )

        self._check_external_database_change()
        if self._external_change_detected:
            return self._record_recovery_state(
                "inconclusive",
                "External database modification or an unreliable change "
                "baseline prevents safe recovery-point selection.",
                "recovery_candidate_blocked",
            )
        if self._recovery_result.status == "recovery_ready" \
                and self._recovery_result.candidate_path is not None \
                and Path(self._recovery_result.candidate_path).is_file():
            return self.recovery_result

        try:
            findings = self.quick_check()
        except Exception as error:
            self._record_sqlite_failure(
                error, action="recovery_health_check_failed"
            )
            findings = None

        if self._external_change_detected:
            return self._record_recovery_state(
                "inconclusive",
                "An external database modification was detected during "
                "assessment; recovery-point assumptions are untrusted.",
                "recovery_candidate_blocked",
            )
        if findings == ["ok"] and self._recovery_result.status == "healthy":
            return self._record_recovery_state(
                "healthy",
                "SQLite quick_check passed; no recovery candidate is needed.",
                "recovery_assessment",
            )
        if self._recovery_result.status not in {
            "recovery_required", "recovery_failed"
        }:
            return self._record_recovery_state(
                "inconclusive",
                "The database could not be classified as healthy or damaged; "
                "no recovery candidate was prepared.",
                "recovery_assessment_inconclusive",
            )
        if self._external_change_detected:
            return self._record_recovery_state(
                "inconclusive",
                "An external database modification was detected during "
                "assessment; recovery-point assumptions are untrusted.",
                "recovery_candidate_blocked",
            )

        try:
            source_hash_before = file_sha256(self.path)
            plan = self.plan_restore(backup_directory)
        except Exception as error:
            return self._record_recovery_state(
                "recovery_failed",
                f"Unable to select a verified recovery point: {error}",
                "recovery_point_selection_failed",
            )
        if plan["status"] != "ready":
            return self._record_recovery_state(
                "recovery_failed",
                str(plan["reason"]),
                "recovery_point_selection_failed",
            )

        candidate_path = Path(candidate).expanduser().resolve(strict=False) \
            if candidate is not None else self.path.with_name(
                f"{self.path.name}.recovery-{uuid.uuid4().hex}.sqlite"
            ).resolve(strict=False)
        if candidate_path == self.path.resolve(strict=False):
            raise ValueError("Recovery candidate must differ from the source database")

        self._record_recovery_state(
            "recovery_required",
            "Restoring the latest verified recovery point to a separate candidate.",
            "candidate_restore_started",
            candidate_path=str(candidate_path),
        )
        try:
            restored = self.restore_backup_to(
                candidate_path,
                backup_directory,
                full_integrity=full_integrity,
            )
            if restored.get("status") != "restored":
                return self._record_recovery_state(
                    "recovery_failed",
                    str(restored.get("reason", "Recovery candidate restore failed.")),
                    "candidate_restore_failed",
                    candidate_path=str(candidate_path),
                )
            self._check_external_database_change()
            selected_point = next(
                (
                    point for point in self.list_verified_backups(
                        backup_directory
                    )
                    if point.get("generation")
                    == restored.get("selected_generation")
                ),
                None,
            )
            replay = None
            if selected_point is None:
                return self._record_recovery_state(
                    "recovery_failed",
                    "The restored candidate has no matching verified "
                    "recovery-point manifest.",
                    "recovery_point_manifest_missing",
                    candidate_path=str(candidate_path),
                )
            if self._journal is not None:
                replay = self.replay_committed_transactions(
                    candidate_path,
                    after=selected_point,
                )
                if replay.get("complete") is not True:
                    return self._record_recovery_state(
                        "recovery_failed",
                        "Post-checkpoint transaction replay did not complete.",
                        "candidate_replay_failed",
                        selected_point=selected_point,
                        candidate_path=str(candidate_path),
                    )
            verification = self.verify_recovered_candidate(
                candidate_path,
                full_integrity=full_integrity,
                check_foreign_keys=True,
            )
            self._check_external_database_change()
            source_hash_after = file_sha256(self.path)
        except Exception as error:
            return self._record_recovery_state(
                "recovery_failed",
                f"Recovery candidate creation or verification failed: {error}",
                "candidate_preparation_failed",
                candidate_path=str(candidate_path),
            )

        selected_point = next(
            (
                point for point in self.list_verified_backups(backup_directory)
                if point.get("generation") == restored.get("selected_generation")
            ),
            None,
        )
        evidence = {
            "restore": restored,
            "replay": replay,
            "verification": verification,
            "source_hash_before": source_hash_before,
            "source_hash_after": source_hash_after,
            "external_change_monitor": (
                "available" if self._data_version is not None else "unavailable"
            ),
        }
        if self._external_change_detected \
                or source_hash_before != source_hash_after:
            self._external_change_detected = True
            return self._record_recovery_state(
                "inconclusive",
                "The source database changed while preparing the candidate; "
                "external modifications make the result untrusted.",
                "source_change_during_recovery",
                selected_point=selected_point,
                elapsed_data_loss_seconds=restored.get(
                    "potential_data_loss_seconds"
                ),
                verification_evidence=evidence,
                candidate_path=str(candidate_path),
            )
        if selected_point is None:
            return self._record_recovery_state(
                "recovery_failed",
                "The restored candidate no longer has a matching verified "
                "recovery-point manifest.",
                "recovery_point_manifest_missing",
                elapsed_data_loss_seconds=restored.get(
                    "potential_data_loss_seconds"
                ),
                verification_evidence=evidence,
                candidate_path=str(candidate_path),
            )
        if verification["status"] != "passed":
            return self._record_recovery_state(
                "recovery_failed",
                "The restored candidate did not pass independent verification.",
                "candidate_verification_failed",
                selected_point=selected_point,
                elapsed_data_loss_seconds=restored.get(
                    "potential_data_loss_seconds"
                ),
                verification_evidence=evidence,
                candidate_path=str(candidate_path),
            )
        reason = (
            "A separate candidate was restored and passed independent "
            "verification; the source database was not changed."
        )
        if self._data_version is None:
            reason += (
                " External SQLite-writer monitoring was unavailable during "
                "assessment."
            )
        return self._record_recovery_state(
            "recovery_ready",
            reason,
            "candidate_verified",
            selected_point=selected_point,
            elapsed_data_loss_seconds=restored.get(
                "potential_data_loss_seconds"
            ),
            verification_evidence=evidence,
            candidate_path=str(candidate_path),
        )

    def restore_recovery_candidate(
        self,
        point: dict[str, Any],
        candidate: str | Path,
        *,
        full_integrity: bool = True,
        check_foreign_keys: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(point, dict):
            raise TypeError("point must be a recovery-point manifest")
        if not isinstance(full_integrity, bool):
            raise TypeError("full_integrity must be a bool")
        if not isinstance(check_foreign_keys, bool):
            raise TypeError("check_foreign_keys must be a bool")
        if self._active_transaction_id is not None or self._in_transaction():
            raise RuntimeError(
                "A recovery candidate cannot be restored during a transaction"
            )
        if self._external_change_detected:
            return {
                "status": "blocked",
                "complete": False,
                "candidate": None,
                "verification": None,
                "replay": None,
                "limitations": [
                    "Recovery is blocked while external database modification "
                    "or an unreliable change baseline is detected."
                ],
            }

        candidate_path = Path(candidate).expanduser().resolve(strict=False)
        if candidate_path == self.path.resolve(strict=False):
            raise ValueError("Recovery candidate must differ from the source database")
        if candidate_path.exists():
            raise FileExistsError(
                f"Recovery candidate already exists: {candidate_path}"
            )

        backup_value = point.get("backup")
        if not isinstance(backup_value, str):
            return {
                "status": "failed",
                "complete": False,
                "candidate": str(candidate_path),
                "verification": None,
                "replay": None,
                "limitations": ["Selected recovery point has no backup path."],
            }
        selected_backup = Path(backup_value).expanduser().resolve(strict=False)
        if not selected_backup.exists() or not selected_backup.is_file():
            return {
                "status": "failed",
                "complete": False,
                "candidate": str(candidate_path),
                "verification": None,
                "replay": None,
                "limitations": ["Selected recovery point backup does not exist."],
            }
        expected_hash = point.get("backup_sha256", point.get("sha256"))
        if not isinstance(expected_hash, str) \
                or file_sha256(selected_backup) != expected_hash:
            return {
                "status": "failed",
                "complete": False,
                "candidate": str(candidate_path),
                "verification": None,
                "replay": None,
                "limitations": ["Selected recovery point backup failed its hash check."],
            }

        candidate_path.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        temporary = candidate_path.with_name(
            candidate_path.name + ".storq-restore.tmp"
        )
        temporary.unlink(missing_ok=True)
        try:
            shutil.copy2(selected_backup, temporary)
            _remove_sqlite_sidecars(temporary)
            with closing(sqlite3.connect(
                f"file:{temporary}?mode=ro",
                uri=True,
            )) as connection:
                pragma = (
                    "PRAGMA integrity_check"
                    if full_integrity else "PRAGMA quick_check"
                )
                rows = connection.execute(pragma).fetchall()
                if len(rows) != 1 or str(rows[0][0]).lower() != "ok":
                    raise RuntimeError(
                        "Restored recovery-point candidate failed SQLite verification"
                    )
            temporary.replace(candidate_path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            candidate_path.unlink(missing_ok=True)
            raise
        restored = {
            "status": "restored",
            "source": str(self.path.resolve()),
            "candidate": str(candidate_path),
            "selected_generation": point.get("generation"),
            "candidate_sha256": file_sha256(candidate_path),
            "verification": (
                "integrity_check" if full_integrity else "quick_check"
            ),
            "verified": True,
            "source_modified": False,
        }

        replay = None
        if self._journal is not None:
            try:
                replay = self.replay_committed_transactions(
                    candidate_path,
                    after=point,
                )
                replay_complete = replay.get("complete") is True
            except Exception as error:
                replay = {
                    "status": "incomplete",
                    "complete": False,
                    "candidate": str(candidate_path),
                    "error": str(error),
                }
                replay_complete = False
        else:
            replay_complete = True

        verification = self.verify_recovered_candidate(
            candidate_path,
            full_integrity=full_integrity,
            check_foreign_keys=check_foreign_keys,
        )
        complete = replay_complete and verification["status"] == "passed"
        result = {
            "status": "passed" if complete else "failed",
            "complete": complete,
            "candidate": str(candidate_path),
            "selected_point": point,
            "restore": restored,
            "replay": replay,
            "verification": verification,
            "limitations": (
                []
                if complete
                else [
                    "Candidate replay or verification did not complete."
                ]
            ),
        }
        result_path = candidate_path.with_suffix(
            candidate_path.suffix + ".storq-recovery.json"
        )
        result_path.write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return result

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
            _remove_sqlite_sidecars(temporary)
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
        candidate_sidecars = _sidecar_state(candidate_path)
        status = "passed"
        limitations: list[str] = []
        if (
            candidate_sidecars["wal_present"]
            or candidate_sidecars["shm_present"]
            or candidate_sidecars["rollback_journal_present"]
        ):
            status = "failed"
            limitations.append(
                "Candidate sidecars are present; raw sidecars must not be "
                "copied or applied outside SQLite snapshot restore."
            )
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
            "candidate_sidecar_state": candidate_sidecars,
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

    def verify_recovery_independently(
        self,
        candidate: str | Path,
        *,
        evidence_root: str | Path | None = None,
        full_integrity: bool = True,
        check_foreign_keys: bool = True,
        include_wal: bool = True,
        maximum_pages: int = 100000,
        maximum_frames: int = 1000000,
        invariants: tuple[Callable[[dict[str, Any]], bool | None], ...] = (),
    ) -> dict[str, Any]:
        if self.is_open:
            raise RuntimeError(
                "Close the managed connection before independent verification"
            )
        if not isinstance(full_integrity, bool):
            raise TypeError("full_integrity must be a bool")
        if not isinstance(check_foreign_keys, bool):
            raise TypeError("check_foreign_keys must be a bool")
        if not isinstance(include_wal, bool):
            raise TypeError("include_wal must be a bool")
        if isinstance(maximum_pages, bool) or not isinstance(
            maximum_pages, int
        ) or maximum_pages < 1:
            raise ValueError("maximum_pages must be a positive integer")
        if isinstance(maximum_frames, bool) or not isinstance(
            maximum_frames, int
        ) or maximum_frames < 1:
            raise ValueError("maximum_frames must be a positive integer")
        if not isinstance(invariants, tuple) or not all(
            callable(invariant) for invariant in invariants
        ):
            raise ValueError("invariants must be a tuple of callables")

        candidate_path = Path(candidate).expanduser().resolve(strict=False)
        source_path = self.path.resolve(strict=False)
        if candidate_path == source_path:
            raise ValueError("Candidate must differ from the source database")

        from .evidence import create_evidence_workspace
        from .diagnosis import diagnose_database

        workspace = create_evidence_workspace(
            source_path,
            evidence_root if evidence_root is not None else
            source_path.with_name(source_path.name + ".storq-evidence"),
        )
        workspace.record(
            "independent_verification_started",
            candidate=str(candidate_path),
        )

        limitations: list[str] = []
        try:
            source_diagnosis = diagnose_database(
                workspace.evidence,
                include_wal=include_wal,
                maximum_pages=maximum_pages,
                maximum_frames=maximum_frames,
            )
        except Exception as error:
            source_diagnosis = {
                "status": "inconclusive",
                "error": str(error),
            }
            limitations.append(
                "Source evidence diagnosis could not complete."
            )
        try:
            candidate_diagnosis = diagnose_database(
                candidate_path,
                include_wal=include_wal,
                maximum_pages=maximum_pages,
                maximum_frames=maximum_frames,
            )
        except Exception as error:
            candidate_diagnosis = {
                "status": "inconclusive",
                "error": str(error),
            }
            limitations.append(
                "Candidate diagnosis could not complete."
            )

        candidate_verification = self.verify_recovered_candidate(
            candidate_path,
            full_integrity=full_integrity,
            check_foreign_keys=check_foreign_keys,
        )

        invariant_results: list[dict[str, Any]] = []
        for index, invariant in enumerate(invariants):
            try:
                result = invariant(candidate_verification)
                passed = result is not False
                invariant_results.append({
                    "index": index,
                    "status": "passed" if passed else "failed",
                    "result": result,
                })
            except Exception as error:
                invariant_results.append({
                    "index": index,
                    "status": "failed",
                    "error": str(error),
                })

        status = "passed"
        if candidate_verification["status"] != "passed":
            status = "failed"
        if any(item["status"] == "failed" for item in invariant_results):
            status = "failed"
        source_incomplete = (
            source_diagnosis.get("status") == "inconclusive"
            if isinstance(source_diagnosis, dict)
            and "status" in source_diagnosis
            else (
                isinstance(source_diagnosis, dict)
                and (
                    not source_diagnosis.get("pages", {}).get(
                        "complete_analysis", False
                    )
                    or not source_diagnosis.get("format", {}).get(
                        "structure_valid", False
                    )
                )
            )
        )
        candidate_incomplete = (
            candidate_diagnosis.get("status") == "inconclusive"
            if isinstance(candidate_diagnosis, dict)
            and "status" in candidate_diagnosis
            else (
                isinstance(candidate_diagnosis, dict)
                and (
                    not candidate_diagnosis.get("pages", {}).get(
                        "complete_analysis", False
                    )
                    or not candidate_diagnosis.get("format", {}).get(
                        "structure_valid", False
                    )
                )
            )
        )
        if source_incomplete or candidate_incomplete:
            if status == "passed":
                status = "inconclusive"

        source_hash = file_sha256(source_path)
        evidence_hash = file_sha256(workspace.evidence)
        candidate_hash = file_sha256(candidate_path)
        report = {
            "schema_version": 1,
            "status": status,
            "source": str(source_path),
            "candidate": str(candidate_path),
            "source_hash": source_hash,
            "candidate_hash": candidate_hash,
            "evidence": workspace.to_dict(),
            "evidence_hash": evidence_hash,
            "source_diagnosis": source_diagnosis,
            "candidate_diagnosis": candidate_diagnosis,
            "candidate_verification": candidate_verification,
            "application_invariants": invariant_results,
            "limitations": (
                limitations
                + candidate_verification["limitations"]
            ),
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }
        report_entry = workspace.write_verification_report(report)
        report["report"] = report_entry
        workspace.record(
            "independent_verification_completed",
            status=status,
            report=report_entry["report"],
            source_hash=source_hash,
            candidate_hash=candidate_hash,
        )
        return report

    def promote_recovered_candidate(
        self,
        candidate: str | Path,
        *,
        full_integrity: bool = True,
        check_foreign_keys: bool = True,
        rollback_directory: str | Path | None = None,
        preserve_damage: bool = True,
        recovery_result: dict[str, Any] | None = None,
        independent_verification: dict[str, Any] | None = None,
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
        if not isinstance(preserve_damage, bool):
            raise TypeError("preserve_damage must be a bool")
        if independent_verification is not None:
            if not isinstance(independent_verification, dict):
                raise TypeError(
                    "independent_verification must be a verification report"
                )
            if independent_verification.get("status") != "passed":
                return {
                    "status": "blocked",
                    "promoted": False,
                    "candidate": str(candidate_path),
                    "source": str(source_path),
                    "verification": None,
                    "rollback": None,
                    "limitations": [
                        "Promotion blocked until independent verification "
                        "passes.",
                        *independent_verification.get("limitations", []),
                    ],
                }
        if recovery_result is not None:
            if not isinstance(recovery_result, dict):
                raise TypeError("recovery_result must be a recovery result dictionary")
            if recovery_result.get("complete") is not True \
                    or recovery_result.get("status") != "passed":
                return {
                    "status": "blocked",
                    "promoted": False,
                    "candidate": str(candidate_path),
                    "source": str(source_path),
                    "verification": None,
                    "rollback": None,
                    "limitations": [
                        "Promotion blocked until candidate restore, replay, "
                        "and verification are complete."
                    ],
                }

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
        source_sidecar_state_before = _sidecar_state(source_path)
        candidate_sidecar_state_before = _sidecar_state(candidate_path)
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
        rollback_sidecars: dict[str, str] = {}
        for sidecar_suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(source_path) + sidecar_suffix)
            if not sidecar.exists():
                continue
            rollback_sidecar = rollback_root / (
                source_path.name
                + sidecar_suffix
                + "."
                + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                + ".rollback"
            )
            shutil.copy2(sidecar, rollback_sidecar)
            rollback_sidecars[sidecar_suffix] = str(
                rollback_sidecar.resolve()
            )
        _remove_sqlite_sidecars(source_path)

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
            for sidecar_suffix, rollback_sidecar in rollback_sidecars.items():
                shutil.copy2(
                    rollback_sidecar,
                    Path(str(source_path) + sidecar_suffix),
                )
            raise

        if promoted:
            candidate_path.unlink(missing_ok=True)
            _remove_sqlite_sidecars(candidate_path)

        damaged_archive = None
        if preserve_damage:
            damaged_source_archive = rollback_root / (
                rollback.name + ".damaged-source.sqlite"
            )
            shutil.copy2(
                rollback,
                damaged_source_archive,
            )
            damaged_archive = str(damaged_source_archive.resolve())
            for sidecar_suffix, rollback_sidecar in rollback_sidecars.items():
                shutil.copy2(
                    rollback_sidecar,
                    Path(str(damaged_source_archive) + sidecar_suffix),
                )

        manifest = {
            "status": "promoted",
            "promoted": True,
            "candidate": str(candidate_path),
            "source": str(source_path),
            "rollback": str(rollback.resolve()),
            "rollback_sidecars": copy.deepcopy(rollback_sidecars),
            "source_sidecar_state_before": source_sidecar_state_before,
            "candidate_sidecar_state_before": candidate_sidecar_state_before,
            "source_hash_before": verification["source_hash"],
            "candidate_hash": verification["candidate_hash"],
            "verification": verification,
            "promoted_at": datetime.now(timezone.utc).isoformat(),
            "preserve_damage": preserve_damage,
            "damaged_source_archive": damaged_archive,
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
    transaction_journal: str | Path | None = None,
    recovery: RecoveryPolicy | None = None,
) -> ManagedSQLiteDatabase:
    return ManagedSQLiteDatabase(path, read_only=read_only,
                                 timeout_ms=timeout_ms,
                                 recovery_points=recovery_points,
                                 health_policy=health_policy,
                                 transaction_journal=transaction_journal,
                                 recovery=recovery)
