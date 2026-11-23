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

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from contextlib import closing
from pathlib import Path
import random
import shutil
import sqlite3
from typing import Any, Callable, Iterable, Mapping

from . import _native
from .diagnosis import diagnose_database
from .evidence import EvidenceWorkspace, file_sha256

_NativeError = getattr(_native, "StorqNativeError", RuntimeError)


@dataclass(frozen=True)
class FaultConfiguration:
    """A deterministic fault applied only to a disposable working copy."""

    kind: str = "none"
    trigger_after: int = 0
    offset: int | None = None
    length: int = 1
    seed: int = 0

    def validate(self) -> None:
        if self.kind not in {"none", "truncate", "corrupt", "interrupt"}:
            raise ValueError(
                "fault kind must be one of: none, truncate, corrupt, interrupt"
            )
        if self.trigger_after < 0:
            raise ValueError("trigger_after must not be negative")
        if self.kind != "none" and self.trigger_after < 1:
            raise ValueError("trigger_after must be positive for an active fault")
        if self.offset is not None and self.offset < 0:
            raise ValueError("offset must not be negative")
        if self.length < 1:
            raise ValueError("length must be positive")


def _jsonable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, bytes):
        return {"type": "bytes", "length": len(value)}
    if isinstance(value, Mapping):
        return {"type": "mapping", "keys": sorted(str(key) for key in value)}
    if isinstance(value, (list, tuple)):
        return {"type": "sequence", "length": len(value)}
    return {"type": type(value).__name__}


def _workload_identity(workload: list[Mapping[str, Any]]) -> str:
    encoded = json.dumps(workload, sort_keys=True, default=_jsonable).encode()
    return sha256(encoded).hexdigest()


def _fault_identity(fault: FaultConfiguration) -> str:
    return sha256(json.dumps(asdict(fault), sort_keys=True).encode()).hexdigest()


def _apply_fault(path: Path, fault: FaultConfiguration, operation_count: int) -> str:
    if fault.kind == "none" or operation_count < fault.trigger_after:
        return "not_triggered"
    if fault.kind == "interrupt":
        raise InterruptedError("Deterministic fault interruption was injected")
    if fault.kind == "truncate":
        size = fault.offset if fault.offset is not None else max(
            0, path.stat().st_size - fault.length
        )
        with path.open("r+b") as file:
            file.truncate(size)
        return f"truncated_to_{size}"

    data = bytearray(path.read_bytes())
    if not data:
        return "skipped_empty_file"
    start = fault.offset if fault.offset is not None else 0
    if start >= len(data):
        return "skipped_offset_out_of_range"
    end = min(len(data), start + fault.length)
    randomizer = random.Random(fault.seed)
    for index in range(start, end):
        data[index] ^= randomizer.randrange(1, 256)
    path.write_bytes(data)
    return f"corrupted_offsets_{start}_{end}"


def run_fault_scenario(
    source: str | Path,
    workspace_root: str | Path,
    workload: Iterable[Mapping[str, Any]],
    *,
    fault: FaultConfiguration | None = None,
    execution_adapter: Callable[[sqlite3.Connection, Mapping[str, Any]], Any] | None = None,
    seed: int = 0,
    include_sensitive: bool = False,
) -> dict[str, Any]:
    """Run a workload against an isolated copy and write a forensic report.

    The source is copied into an :class:`EvidenceWorkspace` and is never used
    as the execution target. The default adapter accepts ``sql`` and optional
    ``parameters`` entries. Faults are deterministic file-level simulations,
    not claims about physical power-loss behavior.
    """
    selected_fault = fault or FaultConfiguration(seed=seed)
    selected_fault.validate()
    operations = [dict(operation) for operation in workload]
    evidence = EvidenceWorkspace(workspace_root, source)
    working = evidence.workspace / "working.sqlite"
    shutil.copy2(evidence.evidence, working)
    source_hash = file_sha256(evidence.source)
    execution_errors: list[str] = []
    observations: list[dict[str, Any]] = []
    fault_observation = "not_triggered"

    def default_adapter(connection: sqlite3.Connection, operation: Mapping[str, Any]) -> Any:
        sql = operation.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError("default execution adapter requires a non-empty sql entry")
        parameters = operation.get("parameters", ())
        cursor = connection.execute(sql, parameters)
        if operation.get("fetch"):
            return cursor.fetchall()
        if operation.get("commit", True):
            connection.commit()
        return None

    adapter = execution_adapter or default_adapter
    evidence.record(
        "scenario_started",
        seed=seed,
        workload_identity=_workload_identity(operations),
        fault_configuration=asdict(selected_fault),
        sensitive_values_included=include_sensitive,
    )
    try:
        with closing(sqlite3.connect(working)) as connection:
            for index, operation in enumerate(operations, start=1):
                if selected_fault.kind != "none" and index == selected_fault.trigger_after:
                    connection.commit()
                    fault_observation = _apply_fault(
                        working, selected_fault, index
                    )
                    evidence.record(
                        "fault_applied",
                        operation_index=index,
                        observation=fault_observation,
                    )
                trace = {
                    "operation_index": index,
                    "operation_id": operation.get("operation_id", str(index)),
                    "sql_sha256": sha256(
                        str(operation.get("sql", "")).encode()
                    ).hexdigest(),
                    "parameter_count": len(operation.get("parameters", ())),
                }
                if include_sensitive:
                    trace["parameters"] = operation.get("parameters", ())
                try:
                    result = adapter(connection, operation)
                    trace["status"] = "passed"
                    if operation.get("fetch"):
                        trace["result_shape"] = [len(result)]
                except Exception as error:
                    trace["status"] = "failed"
                    trace["error"] = f"{type(error).__name__}: {error}"
                    execution_errors.append(trace["error"])
                observations.append(trace)
                evidence.record("workload_operation", **trace)
    except InterruptedError as error:
        execution_errors.append(f"{type(error).__name__}: {error}")
        evidence.record("scenario_interrupted", error=str(error))

    try:
        diagnosis = diagnose_database(working)
    except (OSError, sqlite3.Error, RuntimeError, _NativeError) as error:
        diagnosis = {
            "status": "inconclusive",
            "error": f"{type(error).__name__}: {error}",
        }
        evidence.record("diagnosis_inconclusive", error=diagnosis["error"])

    source_unchanged = file_sha256(evidence.source) == source_hash
    report = {
        "schema_version": 1,
        "status": "failed" if execution_errors else "completed",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source": str(evidence.source),
        "working_copy": str(working.resolve()),
        "evidence_workspace": str(evidence.workspace.resolve()),
        "source_sha256": source_hash,
        "working_copy_sha256": file_sha256(working),
        "source_unchanged": source_unchanged,
        "reproducibility": {
            "seed": seed,
            "workload_identity": _workload_identity(operations),
            "fault_identity": _fault_identity(selected_fault),
            "fault_configuration": asdict(selected_fault),
        },
        "observed": {
            "operations": observations,
            "execution_errors": execution_errors,
            "fault": fault_observation,
            "diagnosis": diagnosis,
        },
        "inferred_causes": [],
        "limitations": [
            "Faults were applied only to a disposable copy.",
            "This simulation does not prove physical power-loss durability.",
            "Inferred causes require independent evidence and are not asserted here.",
        ],
    }
    report_path = evidence.workspace / "forensic-report.json"
    report_path.write_text(
        json.dumps(report, indent=2, sort_keys=True, default=_jsonable),
        encoding="utf-8",
    )
    evidence.record(
        "scenario_completed",
        report=str(report_path.resolve()),
        source_unchanged=source_unchanged,
    )
    report["report"] = str(report_path.resolve())
    report["evidence_manifest"] = str(evidence.manifest_path.resolve())
    return report
