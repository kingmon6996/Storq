# Roadmap: Repair and Reliability Features

This is a proposed implementation plan, not a description of features that
are already available. Storq currently has **no general database repair
operation**. Do not use the roadmap as a promise that corrupted data can be
reconstructed.

## Current baseline

- The Python SDK offers read-only, basic SQLite format inspection and
  experimental Storq-format file and record operations.
- Python workload generation still produces operation descriptions, while
  Phase 8 adds a caller-controlled disposable execution harness and
  deterministic file-level fault simulations.
- Python workflow names for crash simulation and general repair remain
  unsupported; Phase 8 forensics explicitly does not claim physical
  power-loss behavior.
- C++ contains page and WAL analyzers, fault/crash components, and a recovery
  verification framework, but these are not exposed as complete Python
  recovery features.
- `SQLiteRecoveryExecutor::execute()` in
  `src/recovery/recovery_engine.cpp` currently copies a database into an
  isolated workspace as evidence. It does **not** repair or recover it.
- `SQLiteRecoveredStateInspector` cannot map arbitrary schemas to transaction
  history without caller-supplied inspection queries. The verifier can report
  inconclusive results when evidence is insufficient.

See [current Python limitations](docs/reliability-modules.md) and
[safety boundaries](docs/safety-and-limitations.md).

## Required safety contract

Every managed-access, backup, or recovery feature must preserve these rules:

1. Do not promise that SQLite can never be corrupted. Detectable corruption,
   process termination, storage failure, and writes from clients outside
   Storq remain possible.
2. The database is protected by Storq only when all application access is
   routed through its managed connection. SQLite files can still be opened
   and modified by other programs or processes.
3. Use SQLite transactions and its supported backup API; do not copy a live
   database file byte-for-byte as a substitute for a consistent backup,
   particularly when WAL mode is active.
4. Verify each backup before it can be selected for restore. Keep multiple
   generations so unnoticed corruption does not immediately overwrite the
   only good recovery point.
5. Recovery never overwrites the damaged source. Restore or salvage into a
   new destination, retain the original as evidence, and require validation
   and explicit promotion before switching application access.
6. Keep intermediate files in a newly created, isolated workspace. Reject
   source/destination identity and unsafe path or symlink cases.
7. Separate **write validation**, **backup**, **diagnosis**, **recovery**, and
   **verification**. A valid header, successful commit, or completed copy is
   not proof that all logical data is healthy.
8. Return explicit `passed`, `failed`, `incomplete`, or `inconclusive`
   outcomes. Report potentially lost rows and schema objects, and never
   present missing checks as a success.
9. Limit recovery to documented corruption cases. Unsupported damage must
   stop safely without modifying the source.

## Phase overview

The detailed phase plan, dependencies, and acceptance checks are in
[phase.md](phase.md). Work is staged so managed access and verified backups
exist before recovery is attempted:

1. **Done (design only; local build and tests passed):** define the
   managed-database contract in
   [docs/managed-sqlite-contract.md](docs/managed-sqlite-contract.md).
2. **Done:** implement managed SQLite connections and transaction-safe writes.
3. **Done:** create consistent, verified backup generations.
4. **Done:** harden evidence and isolated workspaces.
5. **Done:** connect read-only format, page and WAL diagnosis.
6. **Done (backup restore; salvage future):** restore verified backups to
   distinct candidates.
7. **Done:** verify and explicitly promote recovered output.
8. **Done:** add deterministic disposable fault scenarios and forensic
   evidence reports with sanitized traces and explicit limitations.
9. Expose stable Python APIs and pass cross-platform test/release gates.

## Definition of done

A managed-storage feature is ready to advertise only when its connection
ownership rules, transaction semantics, backup consistency/retention policy,
and bypass limitations are documented and tested. A repair/recovery feature
additionally requires documented supported input cases, recovery-point and
data-loss reporting, independent validation, source-preservation guarantees,
and tests. Until those gates are met, Storq should be described as a
format-inspection and reliability-experimentation toolkit, not a database
protection service or general-purpose repair utility.
