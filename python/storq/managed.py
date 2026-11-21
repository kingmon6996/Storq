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
        if not read_only and not path.exists():
            raise FileNotFoundError(
                "Managed SQLite databases must already exist; "
                "database creation is not implicit"
            )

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
        try:
            self.connection.close()
        finally:
            self.adapter.shutdown()
        return False

    def close(self) -> None:
        try:
            self.connection.close()
        finally:
            self.adapter.shutdown()

    @property
    def is_open(self) -> bool:
        return self.connection.is_open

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
        rows = self.fetchall("PRAGMA quick_check")
        return [str(row[0]) for row in rows]

    def integrity_check(self) -> list[str]:
        rows = self.fetchall("PRAGMA integrity_check")
        return [str(row[0]) for row in rows]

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


def open_database(path: str | Path, *, read_only: bool = False,
                  timeout_ms: int = 5000) -> ManagedSQLiteDatabase:
    return ManagedSQLiteDatabase(path, read_only=read_only,
                                 timeout_ms=timeout_ms)
