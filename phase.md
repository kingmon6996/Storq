# Storq Managed SQLite and Recovery Phases

This document expands the phase overview in [changes.md](changes.md) into
implementation milestones. The work is a proposal; none of the future
connection, backup, or recovery features described here should be treated as
available until implemented and tested.

## Phase 1 — Define the managed-database contract [DONE]

**Goal:** Specify exactly how an application opens and uses a database through
Storq, and what protection the managed connection can and cannot provide.

The decisions are recorded in the
[Managed SQLite Contract](docs/managed-sqlite-contract.md). The target
contract covers supported SQLite versions and journal modes, managed
connection/transaction ownership, parameter binding, health checks, backup
defaults/retention, and restore-versus-salvage boundaries. The API example in
that document is explicitly a design target, not an available API.

**Depends on:** none.

**Status:** Complete as a design phase only. No managed connection, backup, or
repair behavior was implemented in this phase. The local CPython 3.14 Windows
wheel built successfully, the native extension imported, and the Python test
suites passed (19 tests).

**Acceptance checks — passed:** the contract documents supported modes,
failure behavior, data-loss expectations, backup defaults, and that direct
SQLite access bypasses Storq's managed protections.

## Phase 2 — Implement managed SQLite connections [DONE]

**Goal:** Make Storq-managed connections a reliable application write path.

The C++ adapter has internal connection and transaction interfaces, but the
Python binding currently does not expose `connect()`. Complete and test the
adapter before publishing a Python context-managed connection and transaction
API. Support bound SQL parameters. Route mutations through transactions,
surface SQLite errors, and avoid silently retrying non-idempotent operations.

Add configurable health checks at appropriate boundaries. Check transaction
results and configured application invariants at commit; expose full SQLite
integrity checks as explicit or scheduled operations with visible costs and
results. When a serious problem is detected, stop managed writes according to
the documented policy and preserve diagnostics. A successful check is not a
guarantee that later corruption cannot occur.

**Depends on:** Phase 1.

**Status:** Implemented as an initial managed SQLite connection with
positional/named bound parameters, explicit transactions, context rollback,
read-only write rejection, metadata/query access, and quick/full integrity
checks. The local CPython 3.14 Windows wheel builds, 21 tests pass, and
`example/example_9.py` runs against the rebuilt package. Backup scheduling,
automatic recovery, and candidate promotion are not implemented.

**Acceptance checks:**

- CRUD and rollback work through the public managed API.
- Failed writes are surfaced and transaction boundaries are correct.
- Read-only connections reject mutations.
- A failed health check cannot appear as a successful write or recovery.
- Bypass limitations are documented.

## Phase 3 — Create consistent, verified backup generations [DONE]

**Goal:** Preserve multiple known recovery points using SQLite-consistent
backups.

Use SQLite's online backup API (or another explicitly validated
SQLite-supported method), not a byte-for-byte copy of a live main database
file. Handle WAL state consistently and define behavior with concurrent
readers and writers.

Store generations separately. Each backup manifest should record database
identity, creation time, SQLite/Storq versions, source and backup sizes,
backup method, and verification result. Reopen each completed backup
read-only and run the selected checks. Only verified generations may be
selected automatically for restore.

Add retention and disk-space handling. Never delete the last known-good
generation before its replacement is complete and verified. Document
permissions, sensitive-data retention, and any optional encryption behavior.

**Depends on:** Phase 1; integrates with Phase 2 connections.

**Status:** Implemented with SQLite's native online backup operation,
temporary-generation writes, quick/full integrity verification, JSON
manifests, verified-generation listing, and retention. The local CPython 3.14
Windows wheel builds, 22 tests pass, and `example/example_10.py` verifies two
backup generations. Automatic restore and promotion remain unimplemented.

**Acceptance checks:**

- Backups are consistent during activity for every supported journal mode.
- Truncated/invalid backup outputs fail verification.
- An interrupted backup cannot replace a prior verified generation.
- Retention never removes the last verified recovery point.

## Phase 4 — Harden evidence and workspace handling [DONE]

**Goal:** Make diagnosis and restore operations reproducible and prevent
accidental source modification.

Build on existing storage/recovery workspace code. Add helpers for unique
isolated workspaces, source identity checks, immutable evidence copies,
cryptographic hashes, and an append-only action log. Record backup IDs and
verification state with recovery evidence. Define cleanup behavior; failed
runs should retain evidence when configured.

Reject source/destination identity, unsafe paths, symlink escapes, and
workspace traversal. Keep all intermediate files within the authorized
workspace.

**Depends on:** Phase 1; backup metadata from Phase 3.

**Status:** [DONE] Implemented as `EvidenceWorkspace` / `create_evidence_workspace`
with unique isolated subdirectories, source/evidence SHA-256 verification,
JSON manifests, append-only JSONL action logs, source/symlink/path checks,
and plain-filename candidate reservation. Local validation verifies source
modification detection and workspace escape rejection. Recovery and candidate
promotion remain future phases.

**Acceptance checks:** source hashes remain unchanged; invalid paths fail
clearly; the destination cannot alias the source; workspace escape attempts
are rejected; actions and evidence can be correlated with a backup generation.

## Phase 5 — Connect read-only diagnosis [DONE]

**Goal:** Produce structured findings without changing the database.

Connect existing analyzers into a diagnosis report:

- `FormatInspector` for supported format and header checks.
- `PageAnalyzer` for supported page structures and bounded traversal.
- `WALAnalyzer` for SQLite WAL headers, frames, checksums, and truncation.
- SQLite-level integrity checks when the database can be opened.

Each finding should include location, severity, evidence, confidence, and
limitations. Diagnosis remains separate from writes, backup selection, and
recovery.

Relevant starting points: `src/format/format_inspector.cpp`,
`src/analysis/page_analyzer.cpp`, and `src/wal/wal_analyzer.cpp`.

**Depends on:** Phase 4 workspace/evidence conventions. This phase may be
developed in parallel with backup work, but must remain read-only.

**Status:** Implemented as native page/WAL bindings plus
`storq.diagnose_database()`. The result combines format, bounded page
analysis, optional SQLite WAL analysis, SHA-256 source identity, completeness
limitations, and structured findings. The local CPython 3.14 Windows wheel
builds and the suite passes with healthy and damaged-fixture diagnosis tests.
The API is read-only and does not repair data.

**Acceptance checks:** findings are bounded, reproducible, and explicit about
unsupported or incomplete analysis; inspection never modifies source bytes.

## Phase 6 — Restore verified backups and add scoped salvage [DONE]

**Goal:** Recover into a distinct candidate file, using verified backups
before attempting salvage.

Prefer the newest verified backup that passes validation. A restore recovers
only to that backup's point in time; report the recovery point and potential
data-loss window. If no backup is suitable, add a separate strategy interface
that reads an immutable evidence copy and writes a new output file.

Evaluate a supported SQLite salvage mechanism only for named corruption
cases, documenting SQLite-version, licensing, and feature requirements. Do
not make manual raw-page rewriting the default. Plan the operation first and
record every recovered, skipped, and rejected object. Preserve both the
damaged original and selected backup evidence.

The current `SQLiteRecoveryExecutor::execute()` in
`src/recovery/recovery_engine.cpp` only copies evidence; do not rename or
report that behavior as repair.

**Depends on:** Phases 3, 4, and 5.

**Status:** Implemented verified backup restore planning and execution for
the backup-restore portion. The API selects the newest reverified generation,
reports its recovery point/data-loss estimate, copies it to a temporary file,
verifies the candidate, and writes only to a distinct nonexistent candidate.
The source is never modified and candidate promotion/salvage remain explicitly
future-phase work. The local build passed 27 tests and example 13.

**Acceptance checks:**

- The selected backup is independently identified and verified before use.
- Restore and salvage write to a distinct destination and never modify source.
- Supported damaged fixtures produce a candidate with a clear recovery point.
- Unsupported damage returns `incomplete` or `inconclusive`, not success.
- Partial recovery reports omitted and rejected content.

## Phase 7 — Verify and explicitly promote recovered output [DONE]

**Goal:** Independently validate a candidate before any application switches
to it.

Extend `RecoveryVerificationEngine` only after a real restore/salvage path
exists:

- Reopen the candidate read-only.
- Run structural and SQLite integrity checks, including foreign-key checks
  where applicable.
- Compare against the selected backup and state explicitly which later
  commits may be missing.
- Compare transaction outcomes only with expected history collected
  independently of recovery.
- Use schema-specific inspection adapters where logical checks are needed;
  arbitrary schemas cannot be safely inferred.
- Run repeatability checks on isolated copies and compare meaningful logical
  state, not only file size.

Allow `inconclusive` when required evidence is absent. Promotion must be an
explicit operation after successful verification, with a retained rollback
path. Document open-connection handling, application downtime, and SQLite
`-wal`/`-shm` sidecar behavior. Never silently replace the source after a
failed or partial verification.

**Depends on:** Phase 6.

**Status:** Implemented explicit candidate verification and promotion for
SQLite integrity and foreign-key checks. Promotion is blocked unless the
candidate passes, requires the managed connection to be closed, preserves a
rollback copy, removes live source sidecars, and atomically replaces the
source only after verification. Local build passed 29 tests and example 14.

**Acceptance checks:** each verification result identifies the exact
candidate and backup generation; failed/incomplete checks block promotion;
rollback to the previous file is documented and testable.

## Phase 8 — Add reproducible fault testing and forensic evidence [DONE]

**Goal:** Test durability/recovery behavior only in controlled disposable
environments and preserve enough evidence to reproduce results.

Connect generated workload descriptions to a caller-controlled execution
adapter, then add fault/crash injection at Storq's storage boundary. Capture
seed, operation trace, fault configuration, snapshot identity, and recovery
report.

Correlate diagnosis, fault, execution, and verification events into a
timestamped evidence report. Preserve raw evidence references, distinguish
observations from inferred causes, and sanitize sensitive database values by
default. Never present correlation as proof of causation.

Tests must use disposable copies. Simulation cannot intercept writes made by
unrelated processes and cannot prove every physical power-loss outcome.

**Depends on:** Phases 4, 5, 6, and 7.

**Status:** Implemented as `FaultConfiguration` and
`run_fault_scenario()`. Workloads run through a caller-controlled adapter
against an isolated disposable copy. Deterministic truncate, byte-corruption,
and interruption simulations record seed, workload/fault identities, hashes,
operation traces, diagnosis, and an append-only evidence log. Sensitive
parameters are omitted by default, source paths are never used as execution
targets, and reports keep observations separate from inferred causes.

**Acceptance checks:** the same snapshot/configuration can reproduce a run;
fault tests cannot target production/source paths; reports preserve evidence
and clearly distinguish observed facts from hypotheses. The local build and
focused suite passed after implementation.

## Phase 9 — Publish stable APIs and pass release gates

**Goal:** Expose only completed, tested behavior to Python users.

After C++ contracts and behavior are stable, bind the supported connection,
backup, diagnosis, and recovery operations. Prefer explicit names such as
`open_database()`, `create_backup()`, `list_verified_backups()`,
`inspect_database()`, `plan_recovery()`, `restore_backup_to(destination)`,
`recover_to(destination)`, and `verify_recovery()` instead of an ambiguous
`repair()`.

Return typed results for status, source/destination, findings,
recovered/omitted counts, validations, action log, and limitations. Backup
results include generation ID and verification status; restore results
include recovery point and estimated data-loss window. Raise clear errors for
invalid inputs and unsupported damage.

Update `python/storq/_native.pyi`, workflow steps, examples, and API docs
together. A workflow step is not implemented just because it has a builder
method.

Add redistributable fixtures for healthy, truncated, malformed, WAL-backed,
and backup/restore scenarios, covering supported SQLite versions and
corruption cases. Tests must cover:

- Managed transaction use and correct backup behavior under concurrent load.
- Backup verification and retention failure cases.
- Distinct restore output and accurate recovery-point reporting.
- Source immutability and workspace isolation.
- Explicit partial/inconclusive outcomes and independent transaction oracles.
- Recovered output integrity and deterministic repeatability.
- Preserved diagnostics on every failure path.

Run C++ tests, Python binding tests, all examples, and package builds on
Windows, Linux, and macOS before claiming a protection or repair capability.

**Depends on:** Phases 1–8.

**Acceptance checks:** tested cross-platform APIs and complete documentation
exist for each advertised capability; unsupported operations remain
explicitly unavailable.

## Completion criteria

Storq-managed access is ready to advertise only when connection ownership,
transaction behavior, backup consistency/retention, and bypass limitations
are documented and tested. Recovery additionally requires named supported
cases, recovery-point/data-loss reporting, independent validation,
source-preservation guarantees, and tests.

Until then, describe Storq as a format-inspection and
reliability-experimentation toolkit—not a database protection service or
general-purpose repair utility.
