# Storq Documentation

Storq is used through its pip-installed Python SDK. The C++ implementation is
an internal part of building the native extension included in supported
wheels; it is not a separate user API. These guides describe the Python
features that are available and identify unimplemented or unsupported
functionality.

## Start here

- [Project purpose and capabilities](project-purpose.md): what Storq is for,
  what it does, and what it does not do.
- [Installation and first use](getting-started.md): install from pip or build
  and install the package from a local checkout.
- [Runnable Python examples](../example/README.md): separate scripts for the
  supported Python API areas.
- [Python API reference](python-api.md): imported names and example code for
  native Python functions, workload generation, records, and file formats.

## Guides and API references

- [Workflows and test suites](workflows-and-testing.md): orchestration,
  dependencies, lifecycle, a runnable inspection workflow and test, and
  capability placeholders.
- [Reports and benchmarks](reporting-and-benchmarking.md): report objects,
  exporters, history, charts, callback benchmarks, statistics, and comparison
  examples.
- [Reliability features and limitations](reliability-modules.md): which
  reliability operations are available through Python and which are not.
- [Safety and support boundaries](safety-and-limitations.md): data safety,
  simulation limits, optional dependencies, and known incomplete features.
- [Repair/recovery implementation roadmap](../changes.md): proposed stages,
  required safety properties, and acceptance criteria for future repair work.
- [Implementation phases](../phase.md): detailed phase dependencies and
  acceptance checks for managed SQLite access, backups, and recovery.
- [Managed SQLite contract](managed-sqlite-contract.md): Phase 1 design
  decisions for connections, health checks, backups, and recovery boundaries.

## One-minute summary

Install the package with pip, then import it as `storq`. Use
`storq.inspect_format()` for basic read-only SQLite inspection, or the
experimental Storq-format and record APIs for Storq-owned files. The Python
extension exposes selected runtime, SQLite inspection, workload generation,
native-format, record, hash-index persistence, and native-WAL operations. It
does **not** expose page analysis, fault injection, crash simulation, recovery
verification, or forensics as Python calls.

Some Python workflow and testing helpers are orchestration scaffolding for
features that are not available through the installed SDK yet.

The getting-started guide includes install and local build commands. Each API
guide includes example code for its implemented entry points and notes where
an API is only a placeholder or has limited Python bindings.
