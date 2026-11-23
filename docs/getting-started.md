# Install and Use Storq

Source repository: <https://github.com/PRAVANJAN1/storq-low>

Storq is used through its Python SDK. Install the published Python distribution
with pip; the C++ implementation is included internally in supported wheels
and is not a separate user API.

## Install

Install the `storq-test` distribution; import it as `storq`:

```shell
python -m pip install storq-test
```

For visualization and PDF export support, install the optional dependencies:

```shell
python -m pip install "storq-test[full-reporting]"
```

Wheels are built for CPython 3.10–3.14 on Linux, Windows, and macOS. Prefer a
wheel installation; no build tools are needed when pip can install a
compatible prebuilt wheel. The release workflow publishes the `storq-test`
distribution.

## Build and install the package from a local checkout

A source build needs Python development headers and a C++20 compiler. The
Python build backend supplies CMake; for the direct CMake build below, install
CMake 3.20 or newer. Storq also needs the SQLite development headers and
library. On Windows, install Visual Studio Build Tools with the
**Desktop development with C++** workload and install SQLite through vcpkg:

```powershell
git clone https://github.com/microsoft/vcpkg.git "$env:USERPROFILE\vcpkg"
$env:VCPKG_ROOT = "$env:USERPROFILE\vcpkg"
& "$env:VCPKG_ROOT\bootstrap-vcpkg.bat" -disableMetrics
& "$env:VCPKG_ROOT\vcpkg.exe" install sqlite3:x64-windows-static-md
$env:CMAKE_PREFIX_PATH = "$env:VCPKG_ROOT\installed\x64-windows-static-md"
```

If vcpkg is already installed, set `VCPKG_ROOT` to that existing directory
instead of cloning it again.

On Linux or macOS, install the SQLite development package with the system
package manager before building. From the repository root, create an isolated
environment and build a wheel:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip wheel . --no-deps --wheel-dir dist
```

Install the wheel produced for your Python version and platform:

```powershell
$wheel = Get-ChildItem .\dist\storq-test-*.whl | Select-Object -First 1
python -m pip install --no-deps --force-reinstall $wheel.FullName
```

The wheel build compiles the C++ core and the `storq._native` extension. To
build the native C++ library, examples, and tests directly instead:

```powershell
cmake -S . -B build -DSTORQ_BUILD_EXAMPLES=ON -DSTORQ_BUILD_TESTS=ON
cmake --build build --config Release
ctest --test-dir build -C Release --output-on-failure
```

If SQLite is installed outside the default CMake search paths, pass its
package prefix, for example:

```powershell
cmake -S . -B build -DCMAKE_PREFIX_PATH="$env:CMAKE_PREFIX_PATH" `
  -DSTORQ_BUILD_EXAMPLES=ON -DSTORQ_BUILD_TESTS=ON
```

These are separate build modes: the CMake-only build does not install the
Python package. The Python wheel build disables the C++ example and test
targets by default. When using MSVC, keep MSYS2/UCRT compiler and include
paths out of the build environment; mixing those headers with MSVC can make
the native compilation fail.

## Verify the installation

```python
import storq
import storq._native

print(storq.__file__)
print(storq._native.__file__)
assert callable(storq.inspect_format)
```

The native module path should end with the platform extension suffix (such as
`.pyd` on Windows or `.so` on Linux/macOS). Native operations are unavailable
if Python loaded the source fallback instead.

For examples of the other supported APIs, see the [Python API
reference](python-api.md), [workflow and test
guide](workflows-and-testing.md), and [reports and benchmarks
guide](reporting-and-benchmarking.md).

## Inspect a SQLite database

```python
import storq

result = storq.inspect_format("sample.sqlite")
print(result.format)
print(result.page_size, result.page_count)
print(result.header_valid, result.structure_valid)
```

This Python API performs basic read-only format inspection. It does not modify
the file or expose all the lower-level analysis functions in Storq's internal
implementation.

## Create and use a Storq file

The Storq format is experimental and should not be used as a production
database. Create a file, then open a record manager for it:

```python
import storq

path = "demo.storq"
storq.create_storq_database(path, 4096)

records = storq.RecordManager(path)
records.open()
try:
    record_id = records.insert({
        "name": "sample",
        "active": True,
        "score": 12.5,
        "notes": None,
        "blob": b"\x01\x02",
    })
    print(record_id, records.read(record_id))
finally:
    records.close()
```

Supported record values are null, boolean, integer, float, string, and bytes.
Record operations are not transactions and are not automatically journaled.

## Explore the SDK

- [Python API reference](python-api.md): imported functions and classes.
- [Workflows and test suites](workflows-and-testing.md): Python orchestration
  and which built-in steps are currently available.
- [Reports and benchmarks](reporting-and-benchmarking.md): reports, optional
  exporters, and callback-based benchmarks.
- [Safety and limitations](safety-and-limitations.md): data-safety guidance
  and support boundaries.
