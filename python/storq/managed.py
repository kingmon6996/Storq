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

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from contextlib import closing
from pathlib import Path
from typing import Any
import sqlite3
import uuid

from . import _native


class ManagedSQLiteDatabase:
    """Own a Storq SQLite adapter and connection for a managed lifetime."""

    def __init__(self, path: str | Path, *, read_only: bool = False,
                 timeout_ms: int = 5000):
        if getattr(_native, "SQLiteAdapter", None) is None:
            raise RuntimeError("The Storq native SQLite adapter is unavailable")
        if not isinstance(timeout_ms, int) or timeout_ms < 1:
            raise ValueError("timeout_ms must be a positive integer")

        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(
                "Managed SQLite databases must already exist; database "
                "creation is not implicit"
            )
        if not path.is_file():
            raise ValueError("Managed SQLite database path must be a file")

        self.path = path
        self.read_only = read_only
        self.adapter = _native.SQLiteAdapter()
        adapter_config = _native.AdapterConfig()
        adapter_config.database_path = str(path)
        self.adapter.initialize(adapter_config)

        connection_config = _native.DatabaseConnectionConfig()
        connection_config.database_path = str(path)
        connection_config.read_only = read_only
        connection_config.timeout = timedelta(milliseconds=timeout_ms)
        try:
            self.connection = self.adapter.connect(connection_config)
        except BaseException:
            self.adapter.shutdown()
            raise

    def __enter__(self) -> ManagedSQLiteDatabase:
        self.connection.open()
        return self

    def __exit__(self, exception_type, exception, traceback) -> bool:
        self.close()
        return False

    def close(self) -> None:
        self.connection.close()
        self.adapter.shutdown()

    @property
    def is_open(self) -> bool:
        return self.connection.is_open

    @property
    def is_healthy(self) -> bool:
        return self.connection.is_healthy

    @property
    def health_error(self) -> str:
        return self.connection.health_error

    def execute(self, sql: str, *parameters: Any) -> None:
        self.connection.execute(sql, *parameters)

    def fetchall(self, sql: str, *parameters: Any) -> list[list[Any]]:
        return self.connection.fetchall(sql, *parameters)

    def fetchone(self, sql: str, *parameters: Any) -> list[Any] | None:
        rows = self.fetchall(sql, *parameters)
        return rows[0] if rows else None

    def transaction(self):
        return self.connection.transaction()

    def metadata(self):
        return self.connection.metadata()

    def synchronize(self) -> None:
        self.connection.synchronize()

    def quick_check(self) -> list[str]:
        return self._run_health_check("quick_check")

    def integrity_check(self) -> list[str]:
        return self._run_health_check("integrity_check")

    def _run_health_check(self, check: str) -> list[str]:
        try:
            rows = [
                str(row[0])
                for row in self.fetchall(f"PRAGMA {check}")
            ]
        except Exception as error:
            self.connection._mark_unhealthy(
                f"SQLite {check} failed: {error}"
            )
            raise

        if rows != ["ok"]:
            self.connection._mark_unhealthy(
                f"SQLite {check} reported: {'; '.join(rows)}"
            )
        return rows

    def create_backup(self, backup_directory: str | Path | None = None,
                      *, retain: int = 7,
                      full_integrity: bool = False) -> dict[str, Any]:
        if self.read_only:
            raise ValueError("A read-only connection cannot create a source backup")
        if not isinstance(retain, int) or retain < 1:
            raise ValueError("retain must be a positive integer")

        directory = Path(backup_directory) if backup_directory is not None \
            else self.path.with_name(self.path.name + ".storq-backups")
        directory.mkdir(parents=True, exist_ok=True)
        generation = uuid.uuid4().hex
        temporary = directory / f".{generation}.sqlite.tmp"
        backup = directory / f"{generation}.sqlite"

        request = _native.SnapshotRequest()
        request.source_database = str(self.path)
        request.destination = str(temporary)

        snapshot = _native.SQLiteSnapshot()
        try:
            snapshot.create(request)
            with closing(sqlite3.connect(f"file:{temporary}?mode=ro", uri=True)) as connection:
                pragma = "PRAGMA integrity_check" if full_integrity else "PRAGMA quick_check"
                rows = connection.execute(pragma).fetchall()
                verified = len(rows) == 1 and str(rows[0][0]).lower() == "ok"
            if not verified:
                raise RuntimeError("SQLite backup verification failed")
            temporary.replace(backup)
        except BaseException:
            temporary.unlink(missing_ok=True)
            if backup.exists():
                backup.unlink(missing_ok=True)
            raise

        sha = sha256(backup.read_bytes()).hexdigest()
        manifest = {
            "schema_version": 1,
            "generation": generation,
            "source": str(self.path.resolve()),
            "backup": str(backup.resolve()),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "sqlite_version": sqlite3.sqlite_version,
            "storq_backup_method": "sqlite3_backup",
            "source_size": self.path.stat().st_size,
            "backup_size": backup.stat().st_size,
            "sha256": sha,
            "verification": "integrity_check" if full_integrity else "quick_check",
            "verified": True,
        }
        manifest_path = backup.with_suffix(".json")
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True),
            encoding="utf-8",
        )

        manifests = sorted(
            (
                path for path in directory.glob("*.json")
                if path.is_file()
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        verified_manifests = []
        for path in manifests:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("verified") is True:
                    verified_manifests.append((path, data))
            except (OSError, json.JSONDecodeError):
                continue
        for manifest_path_to_remove, data in verified_manifests[retain:]:
            old_backup = Path(data.get("backup", ""))
            if old_backup.parent.resolve() == directory.resolve() and old_backup.exists():
                old_backup.unlink()
            manifest_path_to_remove.unlink()

        return manifest

    def list_verified_backups(self, backup_directory: str | Path | None = None) \
            -> list[dict[str, Any]]:
        directory = Path(backup_directory) if backup_directory is not None \
            else self.path.with_name(self.path.name + ".storq-backups")
        if not directory.exists():
            return []
        manifests = []
        for path in directory.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                backup = Path(data.get("backup", ""))
                expected_hash = data.get("sha256")
                if (
                    data.get("verified") is True
                    and backup.exists()
                    and backup.is_file()
                    and expected_hash
                    and sha256(backup.read_bytes()).hexdigest() == expected_hash
                ):
                    manifests.append(data)
            except (OSError, json.JSONDecodeError):
                continue
        return sorted(manifests, key=lambda item: item["created_at"], reverse=True)

    def plan_restore(self, backup_directory: str | Path | None = None,
                     candidate: str | Path | None = None) -> dict[str, Any]:
        verified = self.list_verified_backups(backup_directory)
        if not verified:
            return {
                "status": "incomplete",
                "reason": "No verified backup generation is available.",
                "selected_generation": None,
                "candidate": None,
                "potential_data_loss": None,
            }

        selected = verified[0]
        candidate_path = Path(candidate) if candidate is not None \
            else self.path.with_name(self.path.name + ".recovery-candidate.sqlite")
        candidate_path = candidate_path.resolve(strict=False)
        source_path = self.path.resolve(strict=False)
        if candidate_path == source_path:
            raise ValueError("Restore candidate must differ from the source database")
        if candidate_path.exists():
            raise FileExistsError(
                f"Restore candidate already exists: {candidate_path}"
            )

        created_at = datetime.fromisoformat(selected["created_at"])
        data_loss_seconds = max(
            0.0,
            (datetime.now(timezone.utc) - created_at).total_seconds(),
        )
        return {
            "status": "ready",
            "selected_generation": selected["generation"],
            "selected_backup": selected["backup"],
            "selected_created_at": selected["created_at"],
            "candidate": str(candidate_path),
            "potential_data_loss_seconds": data_loss_seconds,
        }

    def restore_backup_to(self, candidate: str | Path,
                          backup_directory: str | Path | None = None,
                          full_integrity: bool = True) -> dict[str, Any]:
        plan = self.plan_restore(backup_directory, candidate)
        if plan["status"] != "ready":
            return plan

        candidate_path = Path(plan["candidate"])
        selected_backup = Path(plan["selected_backup"])
        source_path = self.path.resolve(strict=False)
        if candidate_path == source_path:
            raise ValueError("Restore candidate must differ from the source database")
        if candidate_path.exists():
            raise FileExistsError(
                f"Restore candidate already exists: {candidate_path}"
            )
        candidate_path.parent.mkdir(parents=True, exist_ok=True)

        import shutil

        temporary = candidate_path.with_name(
            candidate_path.name + ".storq-restore.tmp"
        )
        temporary.unlink(missing_ok=True)
        try:
            shutil.copy2(selected_backup, temporary)
            with closing(sqlite3.connect(f"file:{temporary}?mode=ro", uri=True)) as connection:
                pragma = "PRAGMA integrity_check" if full_integrity \
                    else "PRAGMA quick_check"
                rows = connection.execute(pragma).fetchall()
                verification = len(rows) == 1 and str(rows[0][0]).lower() == "ok"
            if not verification:
                raise RuntimeError(
                    "Restored candidate failed SQLite verification"
                )
            temporary.replace(candidate_path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            candidate_path.unlink(missing_ok=True)
            raise

        manifest = {
            "status": "restored",
            "source": str(source_path),
            "candidate": str(candidate_path.resolve()),
            "selected_generation": plan["selected_generation"],
            "selected_created_at": plan["selected_created_at"],
            "potential_data_loss_seconds": plan["potential_data_loss_seconds"],
            "candidate_sha256": sha256(candidate_path.read_bytes()).hexdigest(),
            "verification": "integrity_check" if full_integrity else "quick_check",
            "verified": True,
            "source_modified": False,
        }
        action_path = candidate_path.with_suffix(
            candidate_path.suffix + ".storq-restore.json"
        )
        action_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return manifest

    def verify_recovered_candidate(
        self,
        candidate: str | Path,
        *,
        full_integrity: bool = True,
        check_foreign_keys: bool = True,
    ) -> dict[str, Any]:
        candidate_path = Path(candidate).expanduser().resolve(strict=False)
        source_path = self.path.resolve(strict=False)
        if candidate_path == source_path:
            raise ValueError("Candidate must differ from the source database")
        if not candidate_path.exists():
            return {
                "status": "failed",
                "candidate": str(candidate_path),
                "integrity_check": "not_run",
                "foreign_key_check": "not_run",
                "source_hash": sha256(self.path.read_bytes()).hexdigest(),
                "candidate_hash": None,
                "limitations": ["The recovered candidate does not exist."],
            }
        if not candidate_path.is_file():
            raise ValueError("Candidate must be a regular file")

        integrity_status = "passed"
        integrity_rows: list[str] = []
        foreign_key_rows: list[list[Any]] = []
        foreign_key_status = "not_checked"
        try:
            with closing(sqlite3.connect(
                f"file:{candidate_path}?mode=ro",
                uri=True,
            )) as connection:
                pragma = "PRAGMA integrity_check" if full_integrity \
                    else "PRAGMA quick_check"
                integrity_rows = [
                    str(row[0]) for row in connection.execute(pragma).fetchall()
                ]
                integrity_status = (
                    "passed"
                    if len(integrity_rows) == 1
                    and integrity_rows[0].lower() == "ok"
                    else "failed"
                )
                if check_foreign_keys:
                    foreign_key_rows = [
                        list(row) for row in connection.execute(
                            "PRAGMA foreign_key_check"
                        ).fetchall()
                    ]
                    foreign_key_status = (
                        "passed" if not foreign_key_rows else "failed"
                    )
        except sqlite3.Error as error:
            integrity_status = "failed"
            integrity_rows = [str(error)]

        candidate_hash = sha256(candidate_path.read_bytes()).hexdigest()
        source_hash = sha256(self.path.read_bytes()).hexdigest()
        status = "passed"
        limitations: list[str] = []
        if integrity_status != "passed":
            status = "failed"
            limitations.append("SQLite integrity validation did not pass.")
        if check_foreign_keys and foreign_key_status == "failed":
            status = "failed"
            limitations.append("Foreign-key validation found violations.")
        if not integrity_rows:
            status = "inconclusive"
            limitations.append("Integrity validation returned no result.")

        result = {
            "status": status,
            "candidate": str(candidate_path),
            "source": str(source_path),
            "integrity_check": integrity_status,
            "integrity_rows": integrity_rows,
            "foreign_key_check": foreign_key_status,
            "foreign_key_rows": foreign_key_rows,
            "source_hash": source_hash,
            "candidate_hash": candidate_hash,
            "limitations": limitations,
        }
        action_path = candidate_path.with_suffix(
            candidate_path.suffix + ".storq-verification.json"
        )
        action_path.write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return result

    def promote_recovered_candidate(
        self,
        candidate: str | Path,
        *,
        full_integrity: bool = True,
        check_foreign_keys: bool = True,
        rollback_directory: str | Path | None = None,
    ) -> dict[str, Any]:
        if self.is_open:
            raise RuntimeError(
                "Close the managed connection before promoting a candidate"
            )

        candidate_path = Path(candidate).expanduser().resolve(strict=False)
        source_path = self.path.resolve(strict=False)
        if candidate_path == source_path:
            raise ValueError("Candidate must differ from the source database")
        if not candidate_path.exists():
            raise FileNotFoundError(f"Recovered candidate does not exist: {candidate_path}")

        verification = self.verify_recovered_candidate(
            candidate_path,
            full_integrity=full_integrity,
            check_foreign_keys=check_foreign_keys,
        )
        if verification["status"] != "passed":
            return {
                "status": "blocked",
                "promoted": False,
                "candidate": str(candidate_path),
                "source": str(source_path),
                "verification": verification,
                "rollback": None,
                "limitations": [
                    "Promotion blocked until candidate verification passes.",
                    *verification["limitations"],
                ],
            }

        rollback_root = (
            Path(rollback_directory)
            if rollback_directory is not None
            else source_path.with_name(source_path.name + ".storq-rollbacks")
        )
        rollback_root.mkdir(parents=True, exist_ok=True)
        rollback = rollback_root / (
            source_path.name + "."
            + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            + ".rollback"
        )
        if rollback.exists():
            rollback = rollback.with_name(
                rollback.name + "-" + uuid.uuid4().hex
            )

        import shutil

        shutil.copy2(source_path, rollback)
        for sidecar_suffix in ("-wal", "-shm"):
            sidecar = Path(str(source_path) + sidecar_suffix)
            if sidecar.exists():
                sidecar.unlink()

        promoted = False
        try:
            temporary_source = source_path.with_name(
                source_path.name + ".storq-promotion.tmp"
            )
            temporary_source.unlink(missing_ok=True)
            shutil.copy2(candidate_path, temporary_source)
            temporary_source.replace(source_path)
            promoted = True
        except BaseException:
            if rollback.exists():
                shutil.copy2(rollback, source_path)
            raise

        if promoted:
            candidate_path.unlink(missing_ok=True)
            for suffix in ("-wal", "-shm"):
                candidate_sidecar = Path(str(candidate_path) + suffix)
                candidate_sidecar.unlink(missing_ok=True)

        manifest = {
            "status": "promoted",
            "promoted": True,
            "candidate": str(candidate_path),
            "source": str(source_path),
            "rollback": str(rollback.resolve()),
            "source_hash_before": verification["source_hash"],
            "candidate_hash": verification["candidate_hash"],
            "verification": verification,
            "promoted_at": datetime.now(timezone.utc).isoformat(),
            "limitations": [],
        }
        manifest_path = rollback_root / (
            rollback.name + ".promotion.json"
        )
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return manifest


def open_database(path: str | Path, *, read_only: bool = False,
                  timeout_ms: int = 5000) -> ManagedSQLiteDatabase:
    return ManagedSQLiteDatabase(path, read_only=read_only,
                                 timeout_ms=timeout_ms)
