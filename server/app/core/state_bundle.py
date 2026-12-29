from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import time
import zipfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings
from app.core.db import init_db
from app.core.identity_db import init_identity_db
from app.core.snapshot_checks import PendingArchive, archive_limits, check_archives, check_bindings, snapshot_cut


STATE_BUNDLE_FORMAT = 1
DB_NAMES = ("lehue.sqlite3", "lehue_identity.sqlite3")
KEY_PATH = "metadata/credential_source_key"
REQUIRED_TABLES = {
    "lehue.sqlite3": {"participants", "study_subjects", "lighting_files", "raw_events"},
    "lehue_identity.sqlite3": {"admin_users", "candidates", "web_sessions"},
}


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")


def _version_tuple(value: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in value.split("."))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid state bundle app version: {value}") from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_database(source, destination: Path, *, clear_sessions: bool = False) -> None:
    with closing(sqlite3.connect(destination)) as dst:
        source.backup(dst)
        if clear_sessions:
            dst.execute("DELETE FROM web_sessions")
        dst.commit()


def _lighting_references(database: Path) -> list[dict]:
    with closing(sqlite3.connect(database)) as conn:
        rows = conn.execute(
            """SELECT upload_uid,storage_backend,object_key,sha256,file_size_bytes,upload_status
               FROM lighting_files ORDER BY id"""
        ).fetchall()
    return [
        {
            "upload_uid": row[0],
            "storage_backend": row[1],
            "bucket": settings.oss_bucket if row[1] == "oss" else "",
            "object_key": row[2],
            "sha256": row[3],
            "size": row[4],
            "upload_status": row[5],
            "portable": row[1] == "oss",
        }
        for row in rows
    ]


def _counts(main_database: Path, identity_database: Path) -> dict[str, int]:
    result: dict[str, int] = {}
    with closing(sqlite3.connect(main_database)) as conn:
        for table in (
            "study_subjects", "device_packs", "incidents", "gps_locations",
            "questionnaire_responses", "lighting_files", "raw_events",
        ):
            result[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        # A pre-upgrade snapshot can still have the previous schema.
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity_diaries'").fetchone():
            result["activity_diaries"] = conn.execute("SELECT COUNT(*) FROM activity_diaries").fetchone()[0]
    with closing(sqlite3.connect(identity_database)) as conn:
        for table in ("admin_users", "candidates", "contact_logs", "s0_imports"):
            result[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return result


def create_state_bundle(destination: Path) -> Path:
    """Create the single portable representation of a LEHUE runtime state."""
    source_key = settings.credential_encryption_key.strip()
    try:
        Fernet(source_key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError("The current CREDENTIAL_ENCRYPTION_KEY is not a valid Fernet key") from exc

    destination = Path(destination)
    if destination.suffix.lower() != ".zip":
        destination = destination / f"LEHUE_{settings.runtime_env.upper()}_state_bundle_{_utc_stamp()}.zip"
    destination.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="lehue-state-bundle-") as temporary_text:
        temporary = Path(temporary_text)
        main_copy = temporary / DB_NAMES[0]
        identity_copy = temporary / DB_NAMES[1]
        for attempt in range(4):
            try:
                with snapshot_cut(settings) as (main, identity, limits):
                    _copy_database(main, main_copy)
                    _copy_database(identity, identity_copy, clear_sessions=True)
                break
            except PendingArchive:
                if attempt == 3:
                    raise
                time.sleep(0.1 * (attempt + 1))
        check_bindings(main_copy, identity_copy)
        for name in DB_NAMES:
            _validate_database(temporary / name, name)
        _validate_credentials(main_copy, source_key)
        lighting = _lighting_references(main_copy)
        metadata = temporary / "metadata"
        metadata.mkdir()
        (metadata / "credential_source_key").write_text(source_key, encoding="ascii")
        manifest = {
            "state_bundle_format": STATE_BUNDLE_FORMAT,
            "project": settings.project_name,
            "runtime_environment": settings.runtime_env,
            "app_version": settings.app_version,
            "generated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "study_timezone": settings.study_timezone,
            "contents": [*DB_NAMES, "gps_raw/", KEY_PATH],
            "database_sha256": {name: _sha256(temporary / name) for name in DB_NAMES},
            "counts": _counts(main_copy, identity_copy),
            "credential_metadata": {
                "cipher": "fernet",
                "source_key_path": KEY_PATH,
                "encrypted_fields": ["participants.secret_ciphertext", "study_subjects.portal_token_ciphertext"],
            },
            "lighting_canonical_objects": lighting,
            "contains_local_lighting_references": any(not item["portable"] for item in lighting),
            "excludes": [
                "web_sessions", "Lighting raw bytes", "server .env", "DOMAIN",
                "RAM Role and OSS endpoint configuration", "ADMIN_TOKEN",
            ],
            "sensitive": True,
            "note": "Contains credentials and participant data. Store as a secret.",
        }
        # Publish only a complete ZIP. An interrupted or rejected export leaves
        # the last good destination untouched.
        with tempfile.TemporaryDirectory(prefix=".lehue-export-", dir=destination.parent) as output:
            staged = Path(output) / destination.name
            with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name in DB_NAMES:
                    archive.write(temporary / name, name)
                manifest["gps_archive"] = check_archives(main_copy, settings.raw_archive_dir, limits, archive)
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                archive.write(metadata / "credential_source_key", KEY_PATH)
            os.replace(staged, destination)
    return destination


def create_temporary_state_bundle() -> tuple[str, str]:
    temporary = Path(tempfile.mkdtemp(prefix="lehue_state_bundle_"))
    try:
        return str(create_state_bundle(temporary)), str(temporary)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def _safe_archive_names(archive: zipfile.ZipFile) -> set[str]:
    names = archive.namelist()
    if len(names) != len(set(names)):
        raise ValueError("State bundle ZIP contains duplicate paths")
    for name in names:
        path = PurePosixPath(name)
        if not name or name.startswith(("/", "\\")) or "\\" in name or ".." in path.parts:
            raise ValueError("State bundle ZIP contains an unsafe path")
    return set(names)


def _validate_database(path: Path, name: str) -> None:
    try:
        with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as conn:
            result = conn.execute("PRAGMA integrity_check").fetchone()
            if not result or result[0] != "ok":
                raise ValueError(f"State bundle database failed integrity check: {name}")
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"State bundle contains an invalid SQLite database: {name}") from exc
    missing = REQUIRED_TABLES[name] - tables
    if missing:
        raise ValueError(f"State bundle database {name} is missing required tables: {', '.join(sorted(missing))}")


def _validate_target_compatibility(manifest: dict, main_database: Path) -> None:
    if manifest.get("project") != settings.project_name:
        raise ValueError("State bundle belongs to a different project")
    source_env = str(manifest.get("runtime_environment") or "")
    if source_env != settings.runtime_env:
        raise ValueError(
            f"State bundle environment {source_env or 'unknown'} cannot replace {settings.runtime_env}; "
            "TEST and PROD state are isolated"
        )
    if manifest.get("state_bundle_format") != STATE_BUNDLE_FORMAT:
        raise ValueError("Unsupported state bundle format")
    if _version_tuple(manifest.get("app_version")) > _version_tuple(settings.app_version):
        raise ValueError("State bundle was created by a newer LEHUE version; upgrade the target first")
    source_zone = manifest.get("study_timezone")
    if not isinstance(source_zone, str) or not source_zone.strip():
        raise ValueError("State bundle is missing the study timezone. Verify the original study configuration.")
    if source_zone != settings.study_timezone:
        raise ValueError(
            f"State bundle study timezone {source_zone} differs from target {settings.study_timezone}. "
            "Verify STUDY_TIMEZONE before restoring. Exposure days cannot be converted automatically."
        )

    with closing(sqlite3.connect(main_database)) as conn:
        rows = conn.execute(
            "SELECT upload_uid,storage_backend,object_key,sha256,file_size_bytes,upload_status FROM lighting_files ORDER BY id"
        ).fetchall()
    manifest_lighting = manifest.get("lighting_canonical_objects")
    if not isinstance(manifest_lighting, list):
        raise ValueError("State bundle is missing the Lighting canonical-object manifest")
    database_references = [
        (row[0], row[1], row[2], row[3], row[4]) for row in rows
    ]
    manifest_references = [
        (
            item.get("upload_uid"), item.get("storage_backend"), item.get("object_key"),
            item.get("sha256"), item.get("size"),
        )
        for item in manifest_lighting
        if isinstance(item, dict)
    ]
    if manifest_references != database_references:
        raise ValueError("State bundle Lighting manifest does not match its database")
    for item, record in zip(manifest_lighting, rows, strict=True):
        if item.setdefault("upload_status", record[5]) != record[5]:
            raise ValueError("State bundle Lighting upload status mismatch")
    if settings.light_storage_backend == "oss" and any(row[1] != "oss" for row in rows):
        raise ValueError(
            "State bundle contains local-only Lighting raw references and cannot be applied to an OSS environment"
        )
    if settings.light_storage_backend == "oss":
        source_buckets = {
            str(item.get("bucket") or "")
            for item in manifest_lighting
            if item.get("storage_backend") == "oss"
        }
        if source_buckets and source_buckets != {settings.oss_bucket}:
            raise ValueError(
                "State bundle Lighting objects reference a different OSS bucket; copy the canonical objects first"
            )


def _extract_and_validate(source: Path, destination: Path) -> tuple[dict, str]:
    try:
        with zipfile.ZipFile(source) as archive:
            corrupt = archive.testzip()
            if corrupt is not None:
                raise ValueError(f"State bundle ZIP is corrupt at {corrupt}")
            names = _safe_archive_names(archive)
            required = {*DB_NAMES, "manifest.json", KEY_PATH}
            if not required <= names:
                raise ValueError("State bundle is missing databases, manifest, or credential metadata")
            try:
                manifest = json.loads(archive.read("manifest.json"))
                source_key = archive.read(KEY_PATH).decode("ascii").strip()
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ValueError("State bundle manifest or credential metadata is invalid") from exc
            for name in DB_NAMES:
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as reader, target.open("wb") as writer:
                    shutil.copyfileobj(reader, writer)
            gps_root = destination / "gps_raw"
            gps_root.mkdir(parents=True, exist_ok=True)
            for name in sorted(names):
                if name.startswith("gps_raw/") and not name.endswith("/"):
                    target = destination / Path(*PurePosixPath(name).parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(name) as reader, target.open("wb") as writer:
                        shutil.copyfileobj(reader, writer)
    except zipfile.BadZipFile as exc:
        raise ValueError("State bundle is not a valid ZIP archive") from exc

    try:
        Fernet(source_key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise ValueError("State bundle credential source key is invalid") from exc
    for name in DB_NAMES:
        expected = str(manifest.get("database_sha256", {}).get(name) or "")
        if not expected or _sha256(destination / name) != expected:
            raise ValueError(f"State bundle database checksum does not match manifest: {name}")
        _validate_database(destination / name, name)
    _validate_target_compatibility(manifest, destination / DB_NAMES[0])
    check_bindings(destination / DB_NAMES[0], destination / DB_NAMES[1])
    actual = check_archives(destination / DB_NAMES[0], gps_root, archive_limits(gps_root))
    if "gps_archive" in manifest and actual != manifest["gps_archive"]:
        raise ValueError("GPS archive checksum or file list mismatch")
    return manifest, source_key


def inspect_state_bundle(source: Path) -> dict:
    source = Path(source)
    with tempfile.TemporaryDirectory(prefix="lehue-state-inspect-") as temporary_text:
        manifest, source_key = _extract_and_validate(source, Path(temporary_text))
        _validate_credentials(Path(temporary_text) / DB_NAMES[0], source_key)
    return manifest


def _validate_credentials(database: Path, key: str) -> None:
    cipher = Fernet(key.encode("ascii"))
    with closing(sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)) as conn:
        try:
            for table, column in (("participants", "secret_ciphertext"), ("study_subjects", "portal_token_ciphertext")):
                columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                if column not in columns:
                    continue
                for row in conn.execute(f"SELECT {column} FROM {table} WHERE {column}<>''"):
                    cipher.decrypt(row[0].encode("ascii"))
        except (InvalidToken, UnicodeEncodeError) as exc:
            raise ValueError("Credential key cannot decrypt the database; this state cannot be exported as a usable State Bundle") from exc


def _preserve_unusable_state(backup_dir: Path, reason: str) -> Path:
    """Keep original bytes when damaged databases or an old key prevent a normal rollback."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    preserved = Path(tempfile.mkdtemp(prefix=f"before_restore_unusable_{_utc_stamp()}_", dir=backup_dir))
    for name, source in zip(DB_NAMES, (settings.db_path, settings.identity_db_path)):
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = Path(f"{source}{suffix}")
            if path.exists():
                shutil.copy2(path, preserved / f"{name}{suffix}")
    if settings.raw_archive_dir.exists():
        shutil.copytree(settings.raw_archive_dir, preserved / "gps_raw")
    marker = settings.data_dir / ".restore-in-progress"
    if marker.exists():
        shutil.copy2(marker, preserved / marker.name)
    (preserved / "RECOVERY_NOTE.txt").write_text(
        "This is a raw preservation copy, NOT a restorable State Bundle.\n"
        "Keep the original credential key/configuration for manual recovery.\n"
        "No original Lighting objects have been deleted.\n" + reason + "\n", encoding="utf-8",
    )
    return preserved


def _reencrypt_credentials(database: Path, source_key: str) -> None:
    source_cipher = Fernet(source_key.encode("ascii"))
    target_cipher = Fernet(settings.credential_encryption_key.strip().encode("ascii"))
    with closing(sqlite3.connect(database)) as conn:
        try:
            for table, key_column, cipher_column in (
                ("participants", "participant_id", "secret_ciphertext"),
                ("study_subjects", "participant_id", "portal_token_ciphertext"),
            ):
                columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                if cipher_column not in columns:
                    continue
                rows = conn.execute(
                    f"SELECT {key_column},{cipher_column} FROM {table} WHERE {cipher_column}<>''"
                ).fetchall()
                replacements = []
                for row_key, ciphertext in rows:
                    plaintext = source_cipher.decrypt(ciphertext.encode("ascii"))
                    replacements.append((target_cipher.encrypt(plaintext).decode("ascii"), row_key))
                conn.executemany(
                    f"UPDATE {table} SET {cipher_column}=? WHERE {key_column}=?", replacements
                )
            conn.commit()
        except (InvalidToken, UnicodeEncodeError) as exc:
            conn.rollback()
            raise ValueError("State bundle contains credential data that its source key cannot decrypt") from exc


@contextmanager
def _restore_lock():
    """Only one offline installer per environment. The OS releases locks on process exit."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with (settings.data_dir / ".restore.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Cannot obtain the offline restore lock. Check for another restore process.") from exc
        yield


def restore_state_bundle(source: Path, backup_dir: Path) -> tuple[Path, dict]:
    """Validate, create a rollback bundle, re-key credentials, then replace runtime state."""
    source, backup_dir = Path(source), Path(backup_dir)
    settings.data_dir.parent.mkdir(parents=True, exist_ok=True)
    with _restore_lock(), tempfile.TemporaryDirectory(
        prefix="lehue-state-restore-", dir=settings.data_dir.parent
    ) as temporary_text:
        temporary = Path(temporary_text)
        manifest, source_key = _extract_and_validate(source, temporary)
        _reencrypt_credentials(temporary / DB_NAMES[0], source_key)
        try:
            if (settings.data_dir / ".restore-in-progress").exists():
                raise ValueError("Previous restore interrupted. Its marker points to the original files and rollback.")
            for name, target in zip(DB_NAMES, (settings.db_path, settings.identity_db_path)):
                _validate_database(target, name)
            _validate_credentials(settings.db_path, settings.credential_encryption_key.strip())
            rollback = create_state_bundle(backup_dir / f"before_restore_{_utc_stamp()}.zip")
        except (ValueError, sqlite3.DatabaseError) as exc:
            rollback = _preserve_unusable_state(backup_dir, str(exc))
        _install_state(temporary, rollback)
    return rollback, manifest


def _install_state(staged: Path, rollback: Path) -> None:
    """Keep original files on the same volume until both schemas start successfully."""
    marker = settings.data_dir / ".restore-in-progress"
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    previous = marker.read_bytes() if marker.exists() else None
    original = Path(tempfile.mkdtemp(prefix="lehue-original-", dir=settings.data_dir.parent))
    targets = [settings.db_path, settings.identity_db_path, settings.raw_archive_dir]
    saved, installed = [], []
    try:
        pending = staged / marker.name
        with pending.open("w", encoding="utf8") as handle:
            json.dump({"original": str(original), "rollback": str(rollback)}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(pending, marker)
        for target in targets:
            paths = [target] if target == settings.raw_archive_dir else [
                target, *(Path(f"{target}{suffix}") for suffix in ("-wal", "-shm", "-journal"))
            ]
            for path in paths:
                if path.exists():
                    os.replace(path, original / path.name)
                    saved.append(path)
        for filename, target in zip((*DB_NAMES, "gps_raw"), targets):
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged / filename, target)
            installed.append(target)
        init_db()
        init_identity_db()
    except BaseException:
        for target in reversed(installed):
            for suffix in ("", "-wal", "-shm", "-journal"):
                path = Path(str(target) + suffix)
                if path.exists():
                    os.replace(path, staged / ("failed-" + path.name))
        for path in reversed(saved):
            os.replace(original / path.name, path)
        if previous is None:
            marker.unlink(missing_ok=True)
        else:
            marker.write_bytes(previous)
        original.rmdir()
        raise
    marker.unlink()
    shutil.rmtree(original)
