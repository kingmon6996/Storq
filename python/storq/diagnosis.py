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

from pathlib import Path
from typing import Any

from . import _native
from .evidence import file_sha256


def _enum_name(value: Any) -> str:
    name = getattr(value, "name", None)
    return str(name) if name else str(value)


def _page_finding(finding: Any) -> dict[str, Any]:
    byte_offset = getattr(finding, "byte_offset", None)
    if byte_offset is not None and hasattr(byte_offset, "unpack"):
        byte_offset = byte_offset
    return {
        "type": _enum_name(finding.type),
        "severity": _enum_name(finding.severity),
        "page_number": finding.page_number,
        "byte_offset": byte_offset,
        "description": finding.description,
        "expected": finding.expected,
        "observed": finding.observed,
        "confirmed": finding.confirmed,
    }


def _wal_issue(issue: Any) -> dict[str, Any]:
    return {
        "type": _enum_name(issue.type),
        "severity": _enum_name(issue.severity),
        "frame_number": issue.frame_number,
        "byte_offset": issue.byte_offset,
        "description": issue.description,
        "expected": issue.expected,
        "observed": issue.observed,
        "valid": issue.valid,
    }


def diagnose_database(
    path: str | Path,
    *,
    include_wal: bool = True,
    maximum_pages: int = 100000,
    maximum_frames: int = 1000000,
) -> dict[str, Any]:
    """Run read-only format, page, and optional WAL diagnosis."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Database does not exist: {path}")
    if not path.is_file():
        raise ValueError("Diagnosis source must be a regular file")

    scan_pages = getattr(_native, "scan_database_pages", None)
    inspect_wal = getattr(_native, "inspect_sqlite_wal", None)
    if scan_pages is None:
        raise RuntimeError("The Storq native page analyzer is unavailable")

    inspection = _native.inspect_format(str(path))

    page_options = _native.PageAnalysisOptions()
    page_options.limits.maximum_pages = maximum_pages
    page_result = scan_pages(str(path), page_options)

    wal_result = None
    wal_status = "not_requested"
    wal_path = Path(str(path) + "-wal")
    if include_wal:
        if inspect_wal is None:
            wal_status = "native_unavailable"
        elif wal_path.exists():
            wal_options = _native.WALAnalysisOptions()
            wal_options.limits.maximum_frames = maximum_frames
            native_wal = inspect_wal(str(wal_path), wal_options)
            wal_result = {
                "path": str(wal_path),
                "status": "analyzed",
                "file_size": native_wal.file_size,
                "total_frames": native_wal.total_frames,
                "valid_frames": native_wal.valid_frames,
                "invalid_frames": native_wal.invalid_frames,
                "committed_transactions": native_wal.committed_transactions,
                "incomplete_transactions": native_wal.incomplete_transactions,
                "last_commit_frame": native_wal.last_commit_frame,
                "header_valid": native_wal.header_valid,
                "checksums_valid": native_wal.checksums_valid,
                "structurally_valid": native_wal.structurally_valid,
                "complete_analysis": native_wal.complete_analysis,
                "issues": [_wal_issue(issue) for issue in native_wal.issues],
            }
            wal_status = "analyzed"
        else:
            wal_status = "absent"

    result = {
        "source": str(path.resolve()),
        "source_sha256": file_sha256(path),
        "format": {
            "format": _enum_name(inspection.format),
            "file_size": inspection.file_size,
            "page_size": inspection.page_size,
            "page_count": inspection.page_count,
            "header_valid": inspection.header_valid,
            "structure_valid": inspection.structure_valid,
        },
        "pages": {
            "complete_analysis": page_result.complete_analysis,
            "total_pages_analyzed": page_result.total_pages_analyzed,
            "valid_pages": page_result.valid_pages,
            "pages_with_warnings": page_result.pages_with_warnings,
            "corrupted_pages": page_result.corrupted_pages,
            "unsupported_pages": page_result.unsupported_pages,
            "total_findings": page_result.total_findings,
            "findings": [_page_finding(item) for item in page_result.findings],
        },
        "wal": {
            "status": wal_status,
            "report": wal_result,
        },
        "limitations": [
            "Read-only diagnosis does not repair or modify the source.",
            "A valid header or successful integrity check does not prove logical correctness.",
        ],
    }
    return result
