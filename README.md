# Storq

Storq is a Python SDK for inspecting supported database formats and
experimenting with storage reliability. Install it with pip and use it from
Python as `import storq`. C++ is used internally to build the native extension
included in supported wheels; users interact with Storq through the Python SDK.

Storq is a developer tool, not a database server or a general-purpose repair
utility. Its current Python API provides read-only SQLite format inspection,
experimental Storq-format file and record operations, workload generation,
workflow orchestration, reports, and callback-based benchmarks. Some
reliability workflows and analyses are not exposed or implemented in Python;
see the [limitations](docs/safety-and-limitations.md).

Source code, releases, and issue tracking:
<https://github.com/PRAVANJAN1/storq-low>

## Install

Install the `storq-test` distribution; the Python import name is `storq`:

```shell
python -m pip install storq-test
```

For optional visualization and PDF-report dependencies:

```shell
python -m pip install "storq-test[full-reporting]"
```

Prebuilt wheels are built for CPython 3.10–3.14 on Linux, Windows, and macOS.
The release workflow targets the PyPI project `storq-test`.

## Quick start

```python
import storq

result = storq.inspect_format("sample.sqlite")
print(result.format, result.page_size, result.page_count)
print(result.header_valid, result.structure_valid)
```

Run the repository-wide implemented-API smoke test from the repository root:

```shell
python test.py
```

Check that the compiled extension is available when using native APIs:

```python
import storq
import storq._native

print(storq._native.__file__)
```

The native module path should point to a platform extension such as `.pyd` or
`.so`, not a Python fallback.

## Create and use a Storq file

The Storq format is experimental and is not a production database:

```python
import storq

path = "example.storq"
storq.create_storq_database(path, 4096)

records = storq.RecordManager(path)
records.open()
try:
    record_id = records.insert({"name": "Storq", "active": True})
    print(records.read(record_id))
finally:
    records.close()
```

Corrupt-file checks currently detect certain integrity failures; recovery in
the example and tests uses a verified backup rather than reconstructing
damaged data.

## Documentation

See the [documentation index](docs/index.md) for installation, Python API
reference, workflows and testing, reporting and benchmarking, and safety
limitations. Runnable scripts for the supported Python API are in
[example/](example/README.md). All user-facing examples are for the
pip-installed Python SDK. The proposed work for adding recovery and repair
