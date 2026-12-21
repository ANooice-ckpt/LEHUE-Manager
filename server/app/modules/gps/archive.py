"""Recoverable append-only GPS archive. The DB row is the durable pending item."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.core import config
from app.core.db import db


_guard = threading.RLock()
_log = logging.getLogger(__name__)


@contextmanager
def archive_guard():
    """Acquire before the DB transaction, including when cutting a snapshot."""
    with _guard:
        yield


def canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest_uid(prefix: str, payload: dict) -> str:
    return f"{prefix}:{hashlib.sha256(canonical_json(payload).encode('utf-8')).hexdigest()}"


def event_uid(payload: dict[str, Any]) -> str:
    identifier = payload.get("_id")
    # Historical databases prefixed every truthy scalar, including float and
    # boolean IDs. A retry or a pre-event_uid JSONL line must resolve identically.
    if identifier and isinstance(identifier, (str, int, float)):
        return f"owntracks:{identifier}"
    return digest_uid("sha256", payload)


def archive_identity(record: dict) -> tuple[str, str]:
    """Accept both current records and pre-event_uid JSONL from either client."""
    if not isinstance(record, dict):
        raise ValueError("Invalid GPS archive record")
    participant_id, payload = record.get("participant_id"), record.get("payload")
    if not isinstance(participant_id, str) or not participant_id or not isinstance(payload, dict):
        raise ValueError("Incomplete GPS archive record")
    uid = record.get("event_uid")
    if not uid:
        if record.get("headers_device") == "traccar" and payload.get("_credential_redacted") is True:
            uid = digest_uid("traccar", payload)
        else:
            uid = event_uid(payload)
    if not isinstance(uid, str):
        raise ValueError("Invalid GPS archive event ID")
    return participant_id, uid


def archive_status() -> dict:
    with db() as conn:
        pending = conn.execute(
            "SELECT COUNT(*) n, MIN(received_at_utc) oldest FROM raw_events WHERE archive_ok=0"
        ).fetchone()
        issues = conn.execute(
            """SELECT COUNT(*) n, COUNT(*) FILTER (WHERE ingest_issue='event_uid_conflict') conflicts
               FROM raw_events WHERE ingest_issue<>''"""
        ).fetchone()
    return {"pending": pending["n"], "oldest_pending_at_utc": pending["oldest"],
            "invalid": issues["n"] - issues["conflicts"], "conflicts": issues["conflicts"]}


def _path(received: datetime) -> Path:
    settings = config.settings
    day = received.astimezone(ZoneInfo(settings.study_timezone)).date()
    return settings.raw_archive_dir / f"{day}.jsonl"


def _finish_tail(stream, path: Path) -> None:
    """A power loss can leave the last write torn. Preserve every complete record."""
    end = stream.seek(0, os.SEEK_END)
    if not end:
        return
    stream.seek(end - 1)
    if stream.read(1) == b"\n":
        return
    start = end
    while start:
        offset = max(0, start - 65536)
        stream.seek(offset)
        pos = stream.read(start - offset).rfind(b"\n")
        start = offset
        if pos >= 0:
            start += pos + 1
            break
    stream.seek(start)
    suffix = stream.read()
    try:
        json.loads(suffix)
    except (ValueError, UnicodeError):
        # Keep the exact torn bytes separately before removing this incomplete
        # line. Its committed raw row will be replayed by the pending scan.
        damaged = path.with_suffix(f".{hashlib.sha256(suffix).hexdigest()}.partial")
        with damaged.open("wb") as fragment:
            fragment.write(suffix)
            fragment.flush()
            os.fsync(fragment.fileno())
        stream.truncate(start)
        _log.warning("Preserved torn GPS archive tail in %s", damaged.name)
    else:
        stream.write(b"\n")


def append_raw_archive(record: dict, received: datetime) -> bool:
    path = _path(received)
    data = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    try:
        with _guard:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a+b") as stream:
                _finish_tail(stream, path)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        return True
    except OSError:
        _log.exception("GPS archive append failed for %s; raw event remains pending", path.name)
        return False


def _present(path: Path, candidates: dict) -> dict[tuple[str, str], bool]:
    """Scan once per affected receipt date, never for ordinary new arrivals."""
    found = {}
    try:
        stream = path.open("r+b")
    except FileNotFoundError:
        return found
    with stream:
        _finish_tail(stream, path)
        stream.seek(0)
        for line in stream:
            try:
                record = json.loads(line)
                key = archive_identity(record)
            except (ValueError, UnicodeError):
                continue
            if key in candidates:
                row = candidates[key]
                # Never append over an existing key with different content.
                # Keep it pending and visible for investigation.
                matched = (key not in found
                           and record.get("server_received_at_utc") == row["received_at_utc"]
                           and canonical_json(record["payload"]) == row["raw_json"])
                found[key] = matched
                if not matched:
                    _log.error("GPS archive key mismatch for raw event %s", row["id"])
        # A previous append may have failed specifically at fsync.
        if found:
            os.fsync(stream.fileno())
    return found


def flush_pending(append, *, limit: int | None = 500, event_id: int | None = None,
                  fresh: bool = False) -> dict:
    """Commit archive_ok after fsync. A replay never changes the receipt date or source."""
    if limit is not None and limit <= 0:
        raise ValueError("limit must be positive")
    checked = recovered = cursor = 0
    while limit is None or checked < limit:
        batch = min(500, limit - checked) if limit is not None else 500
        with _guard, db() as conn:
            # Serialize archive writes across workers as well as local threads.
            conn.execute("BEGIN IMMEDIATE")
            sql = "SELECT * FROM raw_events WHERE archive_ok=0 AND id>?"
            args = [cursor]
            if event_id is not None:
                sql += " AND id=?"
                args.append(event_id)
            rows = conn.execute(sql + " ORDER BY id LIMIT ?", (*args, batch)).fetchall()
            if not rows:
                break
            grouped = defaultdict(dict)
            for row in rows:
                cursor = row["id"]
                checked += 1
                try:
                    received = datetime.fromisoformat(row["received_at_utc"].replace("Z", "+00:00"))
                    path = _path(received)
                except (ValueError, OverflowError):
                    _log.error("Invalid GPS receipt timestamp for raw event %s", cursor)
                    continue
                grouped[path][(row["participant_id"], row["event_uid"])] = row
            for path, candidates in grouped.items():
                try:
                    found = {} if fresh else _present(path, candidates)
                except OSError:
                    _log.exception("Cannot verify GPS archive %s; retry deferred", path.name)
                    continue
                for key, row in candidates.items():
                    if found.get(key) is False:
                        continue
                    if key not in found:
                        try:
                            payload = json.loads(row["raw_json"])
                        except ValueError:
                            _log.error("Invalid JSON for raw event %s", row["id"])
                            continue
                        record = {name: row[name] for name in
                                  ("participant_id", "event_uid", "headers_user", "headers_device", "ingest_issue")}
                        record.update(server_received_at_utc=row["received_at_utc"], payload=payload)
                        received = datetime.fromisoformat(row["received_at_utc"].replace("Z", "+00:00"))
                        if not append(record, received):
                            continue
                    conn.execute("UPDATE raw_events SET archive_ok=1 WHERE id=?", (row["id"],))
                    recovered += 1
        if event_id is not None or len(rows) < batch:
            break
    pending = checked - recovered
    if event_id is None:
        with db() as conn:
            pending = conn.execute("SELECT COUNT(*) FROM raw_events WHERE archive_ok=0").fetchone()[0]
    return {"checked": checked, "recovered": recovered, "pending": pending}
