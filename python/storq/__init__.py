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

try:
    from . import _native as _native
except ImportError:
    import types
    import sys
    _native = types.ModuleType("_native")
    _native.__getattr__ = lambda name: None
    sys.modules[__name__ + "._native"] = _native

Runtime = getattr(_native, "Runtime", None)
RuntimeState = getattr(_native, "RuntimeState", None)
SQLiteAdapter = getattr(_native, "SQLiteAdapter", None)
SQLiteInspector = getattr(_native, "SQLiteInspector", None)
DatabaseEngine = getattr(_native, "DatabaseEngine", None)
AdapterState = getattr(_native, "AdapterState", None)
AdapterConfig = getattr(_native, "AdapterConfig", None)
DatabaseConnectionConfig = getattr(_native, "DatabaseConnectionConfig", None)
SQLiteConnection = getattr(_native, "SQLiteConnection", None)
SQLiteTransaction = getattr(_native, "SQLiteTransaction", None)
SnapshotRequest = getattr(_native, "SnapshotRequest", None)
SnapshotMetadata = getattr(_native, "SnapshotMetadata", None)
SQLiteSnapshot = getattr(_native, "SQLiteSnapshot", None)
WorkloadConfig = getattr(_native, "WorkloadConfig", None)
TransactionGenerator = getattr(_native, "TransactionGenerator", None)
TransactionOracle = getattr(_native, "TransactionOracle", None)
KeyDistribution = getattr(_native, "KeyDistribution", None)
SchedulingPolicy = getattr(_native, "SchedulingPolicy", None)
inspect_format = getattr(_native, "inspect_format", None)
supported_storq_page_sizes = getattr(_native, "supported_storq_page_sizes", None)
create_storq_database = getattr(_native, "create_storq_database", None)
inspect_storq_database = getattr(_native, "inspect_storq_database", None)
scan_database_pages = getattr(_native, "scan_database_pages", None)
inspect_sqlite_wal = getattr(_native, "inspect_sqlite_wal", None)
RecordID = getattr(_native, "RecordID", None)
RecordManager = getattr(_native, "RecordManager", None)
HashIndex = getattr(_native, "HashIndex", None)
NativeWAL = getattr(_native, "NativeWAL", None)

from .managed import (
    ExternalDatabaseModificationError, IdempotencyKeyConflictError,
    JournalCorruptionError, JournalDecisionError, JournalIncompleteError,
    JournalInUseError, JournalReplayError, JournalTransactionAbortedError,
    JournalUnsupportedSQLError, ManagedHealthPolicy, ManagedInvariantError,
    ManagedOperationRecord, ManagedSQLiteDatabase, ManagedTransactionRecord,
    PostCommitHealthCheckError, RecoveryPointCreationError,
    RecoveryPointPolicy, RecoveryPointRetentionError, RecoveryPolicy,
    RecoveryResult,
    TransactionJournalError, open_database,
)
from .evidence import EvidenceWorkspace, create_evidence_workspace, file_sha256
from .diagnosis import diagnose_database
from .forensics import (
    FaultConfiguration,
    RecoveryCertificationConfiguration,
    run_fault_scenario,
    run_recovery_certification,
)
from .fixtures import generate_sqlite_fixtures

# Workflow orchestration API
from . import workflows
from .workflows import (
    Workflow, WorkflowBuilder, WorkflowConfig, WorkflowContext, WorkflowStatus,
    StepStatus, WorkflowResult, WorkflowEvent, WorkflowHistory,
)
from .workflows import templates
from .workflows import steps
from . import reporting
from .reporting import (
    Report, ReportMetadata, ReportSection, ReportFinding, ReportStatistics,
    ReportEvidence, ReportChart, ReportTimeline, ReportTable, ReportExportResult,
    ReportingConfig, ReportBuilder, ReportingEngine, ReportDataNormalizer,
    ReportComparison, compare_reports, ReportHistory, report_history,
)
from . import testing
from .testing import TestConfig, TestStatus, TestResult, SuiteResult, TestCase, TestSuite
from .testing import (
    page_integrity, wal_integrity, recovery_consistency, storage_reliability,
    fault_tolerance, transaction_consistency, concurrency_reliability,
)
tests = testing
from . import format
from . import benchmarking
from .benchmarking import (
    BenchmarkConfig, BenchmarkMeasurement, BenchmarkResult, BenchmarkEngine, Benchmark,
    BenchmarkSuite, BenchmarkComparison, compare_benchmarks, BenchmarkHistory,
    latency_stats, percentile, BenchmarkWorkload, WorkloadManager, workload, create_workload,
)

__all__ = [
    "Runtime", "RuntimeState", "SQLiteAdapter", "SQLiteInspector",
    "DatabaseEngine", "AdapterState", "AdapterConfig",
    "DatabaseConnectionConfig", "WorkloadConfig", "TransactionGenerator",
    "SQLiteConnection", "SQLiteTransaction", "ManagedSQLiteDatabase",
    "ManagedHealthPolicy", "ManagedInvariantError", "ManagedOperationRecord",
    "ManagedTransactionRecord", "PostCommitHealthCheckError",
    "RecoveryResult", "ExternalDatabaseModificationError",
    "TransactionJournalError", "JournalCorruptionError",
    "JournalIncompleteError", "JournalInUseError", "JournalDecisionError",
    "JournalReplayError", "JournalUnsupportedSQLError",
    "JournalTransactionAbortedError", "IdempotencyKeyConflictError",
    "RecoveryPointPolicy", "RecoveryPolicy", "RecoveryPointCreationError",
    "RecoveryPointRetentionError",
    "SnapshotRequest", "SnapshotMetadata", "SQLiteSnapshot",
    "open_database",
    "EvidenceWorkspace", "create_evidence_workspace", "file_sha256",
    "diagnose_database",
    "FaultConfiguration", "RecoveryCertificationConfiguration",
    "run_fault_scenario", "run_recovery_certification",
    "generate_sqlite_fixtures",
    "TransactionOracle", "KeyDistribution", "SchedulingPolicy",
    "inspect_format",
    "scan_database_pages", "inspect_sqlite_wal",
    "supported_storq_page_sizes", "create_storq_database", "inspect_storq_database",
    "RecordID", "RecordManager",
    "HashIndex", "NativeWAL",
    "Workflow", "WorkflowBuilder", "WorkflowConfig", "WorkflowContext",
    "WorkflowStatus", "StepStatus", "WorkflowResult", "WorkflowEvent",
    "WorkflowHistory", "templates", "steps", "workflows",
    "Report", "ReportMetadata", "ReportSection", "ReportFinding",
    "ReportStatistics", "ReportEvidence", "ReportChart", "ReportTimeline",
    "ReportTable", "ReportExportResult", "ReportingConfig", "ReportBuilder",
    "ReportingEngine", "ReportDataNormalizer", "ReportComparison",
    "compare_reports", "ReportHistory", "report_history", "reporting",
    "testing", "TestConfig", "TestStatus", "TestResult", "SuiteResult", "TestCase", "TestSuite",
    "page_integrity", "wal_integrity", "recovery_consistency", "storage_reliability",
    "fault_tolerance", "transaction_consistency", "concurrency_reliability",
    "tests",
    "benchmarking", "BenchmarkConfig", "BenchmarkMeasurement", "BenchmarkResult",
    "BenchmarkEngine", "Benchmark", "BenchmarkSuite", "BenchmarkComparison",
    "compare_benchmarks", "BenchmarkHistory", "latency_stats", "percentile",
    "BenchmarkWorkload", "WorkloadManager", "workload", "create_workload",
]
