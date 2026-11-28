# Storq Automatic SQLite Recovery Roadmap

This document defines the implementation phases required to let Storq check
managed SQLite operations and recover a damaged database from the most recent
verified recovery point.

## Goal

Provide an explicit recovery policy through the Storq Python API:

```python
import storq

with storq.open_database(
    "application.sqlite",
    recovery=storq.RecoveryPolicy(
        enabled=True,
        strategy="latest_verified",
        checkpoints="transaction",
        health_check="quick",
        transaction_journal="application.storq-journal",
        retain=7,
    ),
) as database:
    with database.transaction() as transaction:
        transaction.execute(
            "UPDATE accounts SET balance = balance - ? WHERE id = ?",
            (100, 1),
        )
        transaction.execute(
            "UPDATE accounts SET balance = balance + ? WHERE id = ?",
            (100, 2),
        )
```

The API in this document is proposed. It must not be assumed to exist until
the corresponding phase is implemented.

## Recovery meaning

"Recover the last phase correctly" means restoring the database to the nearest
verified SQLite state and replaying every acknowledged, replay-safe managed
transaction after that state. It does not mean reconstructing corrupted pages
or undoing unknown external operations.

Storq must distinguish:

- a SQLite constraint or SQL error;
- an interrupted or uncertain commit;
- corruption detected by a health check;
- a checkpoint or backup created from a healthy database;
- a direct external modification that bypassed Storq;
- and a WAL or journal state that SQLite reports but Storq cannot verify.

Storq may only guarantee behavior for operations made through an active managed
connection. Direct SQLite connections, separate processes, file tools, and
external writes are outside Storq's write monitor.

Storq cannot promise that every SQL statement was validated before execution.
SQLite's SQL parser, constraints, and engine remain authoritative. Storq can
validate the managed statement boundary, transaction outcome, database health,
application invariants, and recovery metadata.

To recover acknowledged changes made since the last recovery point, Storq must
maintain a durable transaction journal outside the SQLite database being
protected. The journal stores replayable transaction inputs and a durable
commit decision. Storq may report a managed transaction as committed to the
caller only after both SQLite and the journal record its committed state. On
recovery, it restores a verified point and replays later committed journal
entries in sequence, recording progress so replay is not applied twice.

This guarantee applies only to replay-safe managed transactions. SQL using
nondeterministic functions, untracked external effects, unsupported extensions,
or writes outside Storq cannot be safely replayed by default. Such transactions
must be rejected under strict replay mode or marked non-replayable; in the
latter case Storq must stop for manual recovery rather than silently skip or
guess. The journal contains sensitive SQL inputs and therefore needs explicit
configuration, access controls, retention limits, and a documented encryption
option.

## Phase 1: Managed connection foundation

Status: existing foundation.

Complete:

- connect only to an existing file-backed SQLite database;
- expose read-only connections;
- use bound SQL parameters;
- execute writes in explicit transactions;
- commit on transaction-context success;
- rollback on transaction-context exceptions;
- preserve SQLite constraint behavior;
- expose `quick_check()` and `integrity_check()`;
- mark a connection unhealthy after corruption or uncertain outcomes;
- reject further managed writes after the connection becomes unhealthy.

Exit criteria:

- no SQL transaction silently retries or duplicates effects;
- no write is accepted after a confirmed unhealthy state;
- connection close always releases SQLite resources;
- tests cover rollback, constraints, read-only mode, and uncertain commit results.

## Phase 2: Recovery-point policy

Create a recovery-point metadata format and lifecycle.

Deliver:

- `RecoveryPoint` metadata with generation, source identity, timestamp,
  database size, journal mode, SQLite version, source hash, backup hash, and
  verification result, and, when transaction journaling is enabled, the
  highest committed transaction sequence included in the point;
- recovery-point creation after an explicitly named checkpoint or transaction;
- configurable `retain` generation count;
- a retention policy that never removes the last verified recovery point;
- immediate removal of incomplete or failed generations;
- JSON-safe manifests;
- source, backup, and sidecar inventory.

Policies:

- `off`: no automatic recovery points;
- `transaction`: create a candidate after every successfully committed managed
  transaction;
- `checkpoint`: create recovery points only when the caller requests them;
- `interval`: create recovery points after a configured transaction or time
  threshold.

Recommended defaults should favor `checkpoint` or explicit policy so automatic
full backups do not unexpectedly consume disk or I/O capacity.

Exit criteria:

- interrupted backup never appears as verified;
- retention is deterministic;
- every recovery point can identify the source and verification method;
- recovery-point verification is independent of source health;
- a recovery point is created only at a transaction fence and cannot include a
  transaction whose durable journal decision is unresolved.
- automatic checkpoint failures after SQL commit are surfaced as a distinct
  outcome that reports the database transaction committed.

## Phase 3: Transaction-level health monitoring

Status: implemented; native-dependent verification awaits a compatible
extension rebuild. Operation and transaction records are bounded in-memory
diagnostics; durable journaling remains Phase 4.

Record and verify managed operation boundaries.

Deliver:

- operation records containing SQL category, transaction ID, sequence number,
  timestamp, affected-row count when available, and commit state;
- parameters in diagnostics only when the caller enables sensitive data;
- before-commit application invariant hooks;
- optional post-commit SQLite `quick_check`;
- a configurable `on_commit` health policy;
- uncertainty reporting for I/O, busy, locked, or corruption errors.

Policies:

- `none`: no automatic health check;
- `quick`: run `quick_check` after policy-selected commits;
- `integrity`: run `integrity_check` only on explicit checkpoints or recovery;
- `custom`: run caller-provided invariants and health callbacks.

Storq must never claim that a successful SQL commit also proves physical disk
durability or that all application data is semantically correct.

Exit criteria:

- every managed transaction has a complete attempt state;
- SQL and parameter capture does not leak sensitive values by default;
- an uncertain commit is marked unsafe and blocks more managed writes;
- tests cover commit, rollback, constraint failure, timeout, and disconnect
  ambiguity.

Implemented behavior: managed statements and transactions expose bounded
operation/attempt histories, optional parameter capture is disabled by default,
configured invariants run before commit, and opt-in `quick`, `integrity`, or
custom health checks run after commit. Failed post-commit checks explicitly
report that the SQL transaction committed. Timeout/disconnect fault coverage
and durable operation records remain part of the later certification and
journal phases.

## Phase 4: Durable transaction journal and replay

Status: core journaling and explicit candidate replay are implemented in the
Python API; Phase 4 is not complete. Encryption, retention/compaction,
additional permission/durability testing, and broader crash/fault validation
remain open. Do not treat this as automatic repair or a guarantee for
arbitrary SQLite workloads.

Preserve acknowledged managed changes newer than the latest recovery point.

Deliver:

- an append-only, checksummed transaction journal stored separately from the
  protected SQLite database;
- a unique monotonically increasing transaction sequence and optional
  caller-supplied idempotency key;
- a durable transaction intent containing replayable SQL statements and bound
  values, written before SQLite execution;
- a durable committed or rolled-back decision, written only after SQLite has
  reported the corresponding outcome;
- transaction acknowledgement only after the committed decision is durable;
- transaction status lookup for callers handling a lost response;
- recovery replay from the recovery point's sequence through the last
  acknowledged committed sequence;
- a durable replay cursor and transaction IDs so restart during replay cannot
  apply a transaction twice; candidate transaction effects and their replay
  marker must commit atomically in the candidate;
- strict handling for incomplete, corrupt, missing, or out-of-order journal
  records.

Replay rules:

- re-execute only transactions whose commit decision is durable;
- preserve original transaction ordering and boundaries;
- replay only deterministic, supported SQL and bound values;
- require an idempotency key or documented resolution for a commit whose
  result was ambiguous to the caller;
- treat an intent without a durable committed decision as unacknowledged and
  do not replay it automatically;
- disallow or explicitly handle triggers, user-defined functions, virtual
  tables, nondeterministic expressions, and external side effects that cannot
  be replayed equivalently;
- never claim complete recovery if any acknowledged transaction is absent,
  invalid, or not replay-safe.

The journal must be flushed to the configured durability level before Storq
acknowledges a transaction. SQLite commit and external journal writes are not
one atomic operation; therefore the wrapper must represent intermediate and
uncertain states explicitly, fence further writes when needed, and recover from
durable commit decisions rather than guessing from a damaged database.

Current implementation notes:

- Configure with `open_database(..., transaction_journal="...")`; the path is
  separate from the database, and a single writer holds an exclusive lock.
- JSONL journal records are hash-chained and flushed with `fsync`. POSIX
  journal and lock files use owner-only permissions; Windows permissions
  depend on the containing directory's ACL.
- Each journaled transaction records SQL and bound values in cleartext.
  Supported parameter types are `None`, booleans, integers, finite floats,
  strings, bytes, and bytearrays.
- Replay accepts a strict deterministic SQL subset, runs only against an
  existing candidate, and advances a cursor atomically with each transaction.
  Candidate verification and promotion are not part of this phase.
- There is no journal encryption, key management, retention, or compaction.
  Checksums detect accidental alteration but do not authenticate journal
  contents. SQL side effects outside SQLite and writes outside the managed
  API are not captured.

Exit criteria:

- a transaction is not reported as successfully committed before its journal
  decision is durable;
- recovery restores a known recovery point and replays every later acknowledged
  replay-safe transaction in order;
- crashes between intent, SQLite commit, journal decision, and acknowledgement
  produce a documented, testable outcome;
- replay interruption and restart do not duplicate effects;
- a crash after SQLite commit but before the journal decision is durable is
  reported as uncertain and is never represented as an acknowledged commit;
- journal loss, corruption, or unsupported SQL blocks automatic promotion and
  is reported as incomplete recovery;
- tests cover sensitive-value redaction, journal permissions, retention, and
  configured encryption.

## Phase 5: Corruption detection and recovery trigger

Status: managed-operation error detection, external SQLite-writer detection,
and explicit candidate preparation/verification are implemented. Automatic
health polling, complete raw-file/WAL sidecar change detection, transaction
replay during candidate preparation, and promotion remain future work.

Add a recovery coordinator for managed connections.

Deliver:

- automatic detection before and after managed operations;
- detection after detected corruption, I/O uncertainty, and failed health
  checks;
- background or synchronous health monitoring only when explicitly configured;
- a `RecoveryResult` with status, selected point, elapsed data-loss window,
  verification evidence, and candidate path;
- a recovery reason and complete action log.

Current implementation notes:

- Corruption or uncertain I/O reported by managed SQLite operations, failed
  quick/integrity checks, and failed configured post-commit health checks set
  `recovery_required`.
- `PRAGMA data_version` is checked around managed statements. A detected write
  from another SQLite connection sets `inconclusive` and blocks further
  managed writes.
- `prepare_recovery_candidate()` is explicit: it selects the latest verified
  recovery point, restores it to a separate path, runs independent candidate
  checks, and returns a `RecoveryResult` with evidence and an in-memory action
  log. It never promotes or modifies the source.
- A healthy result means no issue was observed or an explicit SQLite check
  passed; it is not an integrity certification. Raw external file edits and
  all WAL/sidecar changes are not yet comprehensively detected. Candidate
  preparation does not replay post-checkpoint journal transactions.

Supported statuses:

- `healthy`;
- `inconclusive`;
- `recovery_required`;
- `recovery_ready`;
- `recovery_failed`;
- `promoted`.

The recovery trigger must not replace the source immediately. It must first
create and verify a separate candidate.

Exit criteria:

- corruption never silently continues to accept writes;
- a recovery trigger cannot modify or delete the damaged source;
- candidate verification passes completely before promotion;
- external database changes are reported as untrusted and block assumptions.

## Phase 6: WAL, sidecar, and point-in-time handling

Status: snapshot manifest inventory now records sidecar hashes and journal
mode, snapshot creation fences `PRAGMA data_version`, restore rejects existing
candidate sidecars, verification rejects candidate sidecars, and explicit
promotion preserves/removes/restores WAL/SHM/rollback sidecars. Live cross-process
sidecar consistency monitoring and journal/sidecar replay after promotion
remain open.

Handle SQLite WAL and rollback-journal state safely.

Deliver:

- active journal-mode detection;
- WAL, SHM, and rollback-journal inventory;
- consistency checks for source, backup, and candidate;
- an online backup method that works for active SQLite and WAL databases;
- candidate validation while avoiding direct source writes;
- documentation that SQLite checkpoint/WAL state may affect the selected
  recovery point.

Storq must not copy raw database and sidecar files independently and claim that
the combination is consistent. It must use SQLite backup APIs or a separately
validated equivalent.

Exit criteria:

- rollback-journal and WAL modes are tested;
- stale or invalid sidecars do not produce a false healthy result;
- candidate creation does not depend on copying only the main database file;
- recovery evidence identifies journal-mode and sidecar observations;
- a recovery point's transaction sequence agrees with the journal replay fence.

## Phase 7: Candidate restore and explicit promotion

Status: explicit candidate restore/replay/verification and guarded promotion
are implemented. Promotion requires a complete replay result when journaling
is enabled and preserves main-source rollback plus source-sidecar rollback
copies. It remains an explicit operation and does not occur automatically.

Complete the current backup restore foundation.

Deliver:

- restore the selected recovery point to a unique candidate path;
- replay all later acknowledged, replay-safe journal transactions into the
  candidate before verification;
- run bounded read-only format, `quick_check`, and configured
  `integrity_check`;
- optionally run application invariants against the candidate;
- block promotion for failed, incomplete, or inconclusive validation;
- close active managed connections before source replacement;
- retain a rollback copy of the previous source;
- archive the damaged source separately;
- replace or promote the source only as an explicit caller action.

Add explicit Python operations:

```python
candidate = database.restore_recovery_candidate(point)
verification = database.verify_recovery_candidate(candidate)
promotion = database.promote_recovery_candidate(
    candidate,
    preserve_damage=True,
)
```

The proposed API names must remain reserved and must not be implemented as
silent-promoting operations.

Exit criteria:

- promotion requires verification;
- promotion is atomic or recoverably reversible;
- open connections and external processes are detected before replacement;
- failures preserve a rollback path;
- tests cover interruption during restore, verification, and promotion;
- tests prove acknowledged replay-safe transactions after the selected point
  appear exactly once in the promoted candidate.

## Phase 8: Automatic policy execution

Status: opt-in `RecoveryPolicy` modes are implemented for observation,
candidate preparation, verified-promotion gating, and fail-closed behavior.
Automatic promotion remains fail-safe: active managed connections block
promotion, replay/verification evidence must pass, and no policy mode replaces
the source by default.

Add opt-in automatic recovery to `open_database()`.

Policies:

- `observe`: report corruption and block writes, but do not restore;
- `prepare_candidate`: restore and verify the latest point, but wait for caller
  approval;
- `promote_verified`: automatically restore, verify, and promote a verified
  candidate;
- `fail_closed`: stop the connection and require manual operator action.

Default policy: `observe`.

Automatic promotion must require all of the following:

- an enabled recovery policy;
- a successfully verified recovery point;
- a complete, valid journal and successful replay through the last acknowledged
  committed transaction;
- a complete candidate `integrity_check`;
- no prohibited side effects or unknown external modifications;
- a preserved rollback copy;
- an action-log entry before and after promotion.

On a successful restoration, Storq should provide an explicit result:

- selected recovery point;
- transactions or changes lost since that point;
- verification result;
- promoted path;
- rollback path;
- any unresolved integrity findings;
- any transaction that was not acknowledged, was non-replayable, or has an
  ambiguous outcome.

Exit criteria:

- no automatic promotion occurs by default;
- automatic recovery is reproducible and recorded;
- application invariants participate in candidate approval;
- a second process cannot be silently replaced under an active connection;
- tests simulate database corruption and verify return to the nearest valid
  recovery point with all later acknowledged replay-safe transactions restored.

## Phase 9: Independent verification

Status: evidence workspaces can write and hash append-only verification
reports, and candidate promotion can accept a separate independent verification
report that must pass. Existing format/page/WAL diagnosis and SQLite candidate
checks feed this boundary. Native rebuild/API coverage remains required for
complete independent page and health verification.

Make recovery verification independent of the database operation that detected
damage.

Deliver:

- independent format inspection;
- bounded page analysis;
- SQLite `quick_check` and `integrity_check`;
- application invariant verification;
- WAL/journal consistency findings;
- source and candidate SHA-256 or stronger integrity hashes;
- an evidence workspace containing manifests and append-only logs;
- a machine-readable verification report.

Verification must not imply reconstruction. A passing candidate means the
implemented checks passed; it does not prove semantic correctness or absence
of all corruption.

Exit criteria:

- candidate verification can proceed after the source connection is closed;
- a verification failure cannot become promoted;
- evidence verification detects source or evidence modification;
- reports distinguish observed findings from inferred causes.

## Phase 10: Fault, crash, and recovery certification

Status: reusable disposable fault scenarios and repeatable recovery
certification reports are implemented. The harness exports scenario/iteration
seeds, source hashes, execution observations, diagnosis findings, and
limitations. It never modifies the original source or performs automatic
promotion. Full production fault certification remains an external process
requirement.

Test recovery in controlled environments before recommending it for production.

Deliver:

- reusable fault scenarios for corruption, truncation, commit interruption,
  lock loss, and simulated process crash;
- deterministic seeds and operation traces;
- randomized rollback/restore test harnesses;
- integration tests for both journal and WAL modes;
- tests for interrupted backup, restore, verification, and promotion;
- tests for journal truncation, corruption, replay order, and replay restart;
- repeatable result export and report history.

Use disposable databases and isolated evidence directories. Do not inject faults
into production databases or intercept unrelated processes.

Exit criteria:

- predefined recovery certification scenarios pass consistently;
- all lost, uncertain, and preserved transactions are classified;
- every acknowledged replay-safe transaction after the selected recovery point
  is present exactly once after recovery;
- source files remain unchanged during fault simulation;
- physical power-loss guarantees are not claimed.

## Cross-phase Python API

The public API should remain explicit and small:

```python
policy = storq.RecoveryPolicy(...)
database = storq.open_database("application.sqlite", recovery=policy)

point = database.create_recovery_point()
points = database.list_recovery_points()
database.mark_transaction_checkpoint("before-migration")
database.check_health(full=False)

candidate = database.restore_recovery_candidate(point)
database.replay_committed_transactions(candidate, after=point)
result = database.verify_recovery_candidate(candidate)

if result["status"] == "passed":
    database.promote_recovery_candidate(candidate)
```

Keep low-level operations available for diagnostics, but do not hide recovery
actions in an ordinary SQL call.

## Acceptance test

The feature is complete only when Storq can demonstrate all of the following:

1. begin a managed transaction and commit it to a verified recovery point;
2. continue managed operations successfully;
3. inject or detect SQLite corruption only in a disposable test database;
4. mark the live connection unhealthy;
5. reject subsequent managed writes;
6. restore the last fully verified recovery point to a separate candidate;
7. verify the candidate independently;
8. promote it only according to the configured policy;
9. preserve the damaged source and rollback copy;
10. report exactly which recovery point was selected and why;
11. replay every later acknowledged replay-safe transaction exactly once;
12. report the elapsed loss window, transaction status, and unresolved
    limitations.

A database should never be described as "fully recovered" unless the selected
candidate passed every configured verification and invariant, and the complete
journal proves that every later acknowledged replay-safe transaction was
replayed exactly once. If a journal record is missing, corrupt, ambiguous, or
non-replayable, Storq must report incomplete recovery and require manual
resolution instead of claiming that all changes were recovered.

Acceptance status:

- The recovery acceptance subset currently passes 14 focused tests.
- Source preservation, replay restart, candidate/sidecar verification,
  explicit promotion guards, fault reproducibility, and independent evidence
  reports are covered.
- Full acceptance is not complete until 8 native-backed tests for health,
  named recovery points, and automatic checkpoint policies run against a
  rebuilt Storq native extension.
- No physical power-loss certification or guarantee is claimed; this remains
  a disposable-scenario certification boundary.
