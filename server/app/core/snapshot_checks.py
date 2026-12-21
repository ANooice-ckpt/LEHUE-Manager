"""Snapshot cut and integrity checks shared by export, inspection and restore."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

from app.core.db import connect
from app.core.identity_db import connect_identity
from app.modules.gps.archive import archive_guard, archive_identity, canonical_json


@contextmanager
def snapshot_cut(settings):
    # Pin both WAL readers while excluding commits. No write lock during backup,
    # compression, integrity scans or network IO. Archive appenders use the same
    # lock order (archive guard followed by a SQLite write transaction).
    with closing(connect()) as main, closing(connect_identity()) as identity:
        with archive_guard(), closing(connect()) as gate:
            gate.execute("ATTACH DATABASE ? AS identities", (str(settings.identity_db_path),))
            gate.execute("BEGIN IMMEDIATE")
            for reader, table in ((main, "raw_events"), (identity, "candidates")):
                reader.execute("BEGIN")
                reader.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
            if main.execute("SELECT 1 FROM raw_events WHERE archive_ok=0 LIMIT 1").fetchone():
                raise PendingArchive("GPS archive still has pending events")
            files = archive_limits(settings.raw_archive_dir)
            gate.rollback()
        yield main, identity, files


class PendingArchive(ValueError):
    pass


def archive_limits(root):
    return {path.relative_to(root).as_posix(): path.stat().st_size
            for path in sorted(root.rglob("*.jsonl"))}


def check_bindings(main: Path, identity: Path) -> None:
    with closing(sqlite3.connect(main)) as a, closing(sqlite3.connect(identity)) as b:
        study = sorted(a.execute("""SELECT candidate_uid,participant_id FROM study_subjects
                                     WHERE COALESCE(candidate_uid,'')<>''"""))
        linked = sorted(b.execute("""SELECT candidate_uid,linked_participant_id FROM candidates
                                      WHERE COALESCE(linked_participant_id,'')<>''"""))
        if study != linked or len({row[0] for row in study}) != len(study):
            raise ValueError("State bundle candidate binding mismatch between identity and research databases")


def check_archives(database: Path, root: Path, limits: dict[str, int], archive=None) -> dict:
    """Verify the exact captured prefixes. One bit per raw id detects missing/duplicate entries."""
    index = {}
    with closing(sqlite3.connect(database)) as conn:
        count, high_id = conn.execute("SELECT COUNT(*),COALESCE(MAX(id),0) FROM raw_events").fetchone()
        seen = bytearray(high_id // 8 + 1)
        matched = 0
        for name, size in limits.items():
            digest = hashlib.sha256()
            remaining = size
            output = archive.open("gps_raw/" + name, "w", force_zip64=True) if archive else nullcontext()
            lines = 0
            with (root / name).open("rb") as reader, output as writer:
                while remaining:
                    line = reader.readline(remaining)
                    if not line:
                        raise ValueError("GPS archive shortened during backup")
                    remaining -= len(line)
                    digest.update(line)
                    if writer:
                        writer.write(line)
                    lines += 1
                    try:
                        record = json.loads(line)
                        key = archive_identity(record)
                    except (ValueError, UnicodeError) as exc:
                        raise ValueError(f"Invalid GPS archive record in {name}, line {lines}") from exc
                    row = conn.execute("""SELECT id,received_at_utc,raw_json FROM raw_events
                                          WHERE participant_id=? AND event_uid=?""", key).fetchone()
                    if not row or row[1] != record.get("server_received_at_utc") or row[2] != canonical_json(record["payload"]):
                        raise ValueError(f"GPS archive does not match database in {name}, line {lines}")
                    slot, bit = divmod(row[0], 8)
                    if seen[slot] & (1 << bit):
                        raise ValueError(f"Duplicate GPS archive event in {name}, line {lines}")
                    seen[slot] |= 1 << bit
                    matched += 1
            index[name] = {"bytes": size, "lines": lines, "sha256": digest.hexdigest()}
        if matched != count:
            raise ValueError(f"GPS archive incomplete, matched {matched} of {count} database events")
    return index
