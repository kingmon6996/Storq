# Storq Python examples

These scripts demonstrate the supported Python SDK, including the native
extension. Build/install Storq first using the [getting-started
guide](../docs/getting-started.md), then run a script from the repository root:

```powershell
python example\example_1.py
```

Each script creates any database or report files in a temporary directory.
The experimental Storq file and record examples are not transactional.

| File | Scope |
|---|---|
| `example_1.py` | Runtime lifecycle, SQLite adapter, SQLite metadata and read-only format inspection |
| `example_2.py` | Storq format creation/inspection and record CRUD |
| `example_3.py` | Deterministic workload generation and expected-outcome oracle |
| `example_4.py` | Workflow execution, serialization and history |
| `example_5.py` | Python test suites and the implemented page-integrity check |
| `example_6.py` | Reports, findings, export, comparison and history |
| `example_7.py` | Callback benchmarks, benchmark suites, statistics, exports and history |
| `example_8.py` | Persistence-only hash-index and native-WAL wrappers |
| `example_9.py` | Managed SQLite connection, transactions, bound parameters and health checks |
| `example_10.py` | Verified SQLite online-backup generations and manifests |
| `example_11.py` | Isolated evidence workspace, hashes and action log |
| `example_12.py` | Read-only format, page and WAL diagnosis |
| `example_13.py` | Explicit verified-backup restore into a distinct candidate |
| `example_14.py` | Candidate verification and explicit rollback-safe promotion |

These examples intentionally do not call Python APIs for page/WAL analysis,
fault injection, crash simulation, recovery verification or forensics: those
operations are not available through the installed Python SDK. Several
workflow and test names are placeholders; see the [limitations
guide](../docs/safety-and-limitations.md).
