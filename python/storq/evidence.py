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

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile
import uuid
from typing import Any, Mapping


def file_sha256(path: str | Path) -> str:
    digest = sha256()
    with Path(path).open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolved(path: str | Path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


class EvidenceWorkspace:
    """Create and record an immutable read-only evidence copy."""

    def __init__(self, root: str | Path, source: str | Path,
                 backup_manifest: Mapping[str, Any] | None = None):
        source = _resolved(source)
        root = _resolved(root)

        if not source.exists():
            raise FileNotFoundError(f"Evidence source does not exist: {source}")
        if not source.is_file():
            raise ValueError("Evidence source must be a regular file")
        if source.is_symlink():
            raise ValueError("Evidence source must not be a symbolic link")

        root.mkdir(parents=True, exist_ok=True)
        if root.is_symlink():
            raise ValueError("Evidence workspace root must not be a symbolic link")

        workspace = Path(tempfile.mkdtemp(prefix="storq-evidence-", dir=root))
        evidence = workspace / "pre-recovery.db"
        if evidence.exists():
            raise ValueError("Evidence destination unexpectedly exists")
        if evidence.resolve(strict=False) == source:
            raise ValueError("Evidence destination cannot alias the source")

        self.root = root
        self.workspace = workspace
        self.source = source
        self.evidence = evidence
        self.action_log = workspace / "actions.jsonl"

        source_hash = file_sha256(source)
        source_size = source.stat().st_size
        try:
            shutil.copy2(source, evidence)
        except BaseException:
            self.record("evidence_copy_failed")
            raise

        evidence_hash = file_sha256(evidence)
        if evidence_hash != source_hash:
            self.record("evidence_copy_failed", expected=source_hash, observed=evidence_hash)
            raise RuntimeError("Evidence copy verification failed")
        if evidence.resolve(strict=False) == source:
            raise RuntimeError("Evidence copy aliases the source")

        manifest = {
            "schema_version": 1,
            "workspace_id": workspace.name,
            "workspace": str(workspace.resolve()),
            "source": str(source),
            "evidence": str(evidence.resolve()),
            "source_size": source_size,
            "source_sha256": source_hash,
            "evidence_sha256": evidence_hash,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "backup_manifest": dict(backup_manifest or {}),
        }
        self.manifest = manifest
        self.manifest_path = workspace / "manifest.json"
        self.manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        self.record("evidence_created", source_sha256=source_hash,
                    evidence_sha256=evidence_hash)

    def record(self, action: str, **details: Any) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "action": action,
            **details,
        }
        with self.action_log.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry, sort_keys=True) + "\n")

    def verify(self) -> dict[str, Any]:
        source_hash = file_sha256(self.source)
        evidence_hash = file_sha256(self.evidence)
        source_unchanged = source_hash == self.manifest["source_sha256"]
        evidence_valid = evidence_hash == self.manifest["evidence_sha256"]
        result = {
            "source_unchanged": source_unchanged,
            "evidence_valid": evidence_valid,
            "source_sha256": source_hash,
            "evidence_sha256": evidence_hash,
        }
        self.record("evidence_verified", **result)
        return result

    def new_candidate(self, filename: str = "candidate.sqlite") -> Path:
        if not filename or Path(filename).name != filename:
            raise ValueError("Candidate filename must be a plain filename")
        candidate = self.workspace / filename
        if candidate.exists():
            raise ValueError("Candidate destination already exists")
        if not _is_within(candidate.resolve(strict=False), self.workspace.resolve()):
            raise ValueError("Candidate must remain inside the evidence workspace")
        self.record("candidate_reserved", candidate=str(candidate.resolve()))
        return candidate

    def to_dict(self) -> dict[str, Any]:
        return dict(self.manifest)

    def write_verification_report(
        self,
        report: Mapping[str, Any],
        filename: str = "verification-report.json",
    ) -> dict[str, Any]:
        if not filename or Path(filename).name != filename:
            raise ValueError("Report filename must be a plain filename")
        report_path = self.workspace / filename
        if report_path.exists():
            raise FileExistsError(
                f"Verification report already exists: {report_path}"
            )
        if not _is_within(report_path.resolve(strict=False), self.workspace.resolve()):
            raise ValueError("Verification report must remain in evidence workspace")
        report_path.write_text(
            json.dumps(dict(report), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        report_hash = file_sha256(report_path)
        result = {
            "report": str(report_path.resolve()),
            "sha256": report_hash,
            "status": dict(report).get("status", "inconclusive"),
        }
        self.record(
            "verification_report_written",
            report=str(report_path.resolve()),
            sha256=report_hash,
            status=result["status"],
        )
        return result


def create_evidence_workspace(
    source: str | Path,
    workspace_root: str | Path,
    backup_manifest: Mapping[str, Any] | None = None,
) -> EvidenceWorkspace:
    return EvidenceWorkspace(workspace_root, source, backup_manifest)
