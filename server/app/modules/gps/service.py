from __future__ import annotations

import csv
import hashlib
import io
import math
import threading
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from statistics import median
from typing import Any

from app.core.config import settings
from app.core.db import db
from app.modules.study.readiness import refresh_subject_ready
from app.core.security import verify_secret
from .coverage import CLOCK_TOLERANCE, point_statistics
from .archive import (
    append_raw_archive as _append_raw_archive,
    archive_guard, archive_identity, archive_status, canonical_json, digest_uid, event_uid, flush_pending,
)

_auth_cache_lock = threading.Lock()
_auth_cache: dict[tuple[str, str, str], float] = {}
TARGET_SAMPLE_SECONDS = 10


class CredentialRevoked(PermissionError):
    """Authentication succeeded, but the subject or credential changed before commit."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def from_unix(value: Any) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def reconcile_archives(limit: int | None = 500) -> dict:
    return flush_pending(_append_raw_archive, limit=limit)


def _active_credential(conn, participant_id: str):
    return conn.execute(
        """SELECT p.secret_salt,p.secret_hash
           FROM participants p JOIN study_subjects s ON s.participant_id=p.participant_id
           WHERE p.participant_id=? AND p.is_active=1
             AND (s.status='running' OR (s.status IN ('scheduled','ready') AND s.preparation_started_at_utc<>''))""",
        (participant_id,),
    ).fetchone()


def authenticate_participant(participant_id: str, secret: str) -> bool:
    return credential_version(participant_id, secret) is not None


def credential_version(participant_id: str, secret: str) -> str | None:
    with db() as conn:
        row = _active_credential(conn, participant_id)
    if not row:
        return None
    now = time.monotonic()
    secret_fingerprint = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    cache_key = (participant_id, row["secret_hash"], secret_fingerprint)
    with _auth_cache_lock:
        if _auth_cache.get(cache_key, 0) > now:
            return row["secret_hash"]
    valid = verify_secret(secret, row["secret_salt"], row["secret_hash"])
    if valid and settings.gps_auth_cache_seconds > 0:
        with _auth_cache_lock:
            if len(_auth_cache) >= 2048:
                _auth_cache.clear()
            _auth_cache[cache_key] = now + settings.gps_auth_cache_seconds
    return row["secret_hash"] if valid else None


def _study_timing(conn, participant_id: str):
    return conn.execute(
        """SELECT status,preparation_started_at_utc,formal_started_at_utc,
                  awaiting_final_morning,start_date,end_date,final_end,exposure_ended_at_utc
           FROM study_subjects WHERE participant_id=?""", (participant_id,)
    ).fetchone()


def _exposure_window(subject) -> tuple[datetime | None, datetime | None]:
    """The planned end may still change. Only closeout restricts raw ingestion."""
    if not subject:
        return None, None
    if subject["awaiting_final_morning"] and (not subject["final_end"] or not subject["start_date"]):
        empty = datetime.min.replace(tzinfo=timezone.utc)
        return empty, empty
    start = _date_bounds(subject["start_date"])[0] if subject["start_date"] else None
    end_date = subject["final_end"] or subject["end_date"]
    end = _date_bounds(end_date)[1] if end_date else None
    if subject["exposure_ended_at_utc"]:
        stopped = datetime.fromisoformat(subject["exposure_ended_at_utc"])
        end = min(end, stopped) if end else stopped
    return start, end


def accepts_recorded_time(conn, participant_id: str, recorded: datetime | None) -> bool:
    subject = _study_timing(conn, participant_id)
    if subject and subject["status"] in {"withdrawn", "completed"}:
        return False
    if not subject or not subject["awaiting_final_morning"]:
        return True
    start, end = _exposure_window(subject)
    return recorded is not None and start <= recorded < end


def _teaching_point(subject, recorded: datetime) -> bool:
    if not subject or not subject["preparation_started_at_utc"]:
        return False
    if subject["status"] in {"scheduled", "ready"}:
        return True
    # Do not infer a teaching interval from an edit timestamp or a study date.
    # A late start entry alone is no reason to reject an earlier observation.
    if not subject["formal_started_at_utc"]:
        return False
    prepared = datetime.fromisoformat(subject["preparation_started_at_utc"])
    formal = datetime.fromisoformat(subject["formal_started_at_utc"])
    return prepared <= recorded < formal


def _clip_motion(packet: dict, start: datetime, end: datetime) -> dict | None:
    """Android batches use the first measurement for tst. Check every sample before either write."""
    event = packet.get("mobile_event")
    body = event.get("payload") if isinstance(event, dict) else None
    samples = body.get("samples") if isinstance(body, dict) else None
    if not isinstance(samples, list):
        return None
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    kept = []
    first_ms = None
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        wall = sample.get("received_at_ms")
        receipt = sample.get("received_elapsed_realtime_ns")
        observed = sample.get("elapsed_realtime_ns")
        if not all(type(t) is int for t in (wall, receipt, observed)) or not 0 <= observed <= receipt:
            continue
        # Match the phone's millisecond conversion, including sub-ms callback delays.
        ms = wall - (receipt - observed) // 1_000_000
        try:
            measured = epoch + timedelta(milliseconds=ms)
        except OverflowError:
            continue
        if start <= measured < end:
            if not kept:
                first_ms = ms
            kept.append(sample)
    if first_ms is None:
        return None
    if (len(kept) == len(samples) and event.get("observed_at_ms") == first_ms
            and packet.get("tst") == first_ms / 1000):
        return packet
    clipped = dict(event, observed_at_ms=first_ms, payload=dict(body, samples=kept))
    return dict(packet, tst=first_ms / 1000, mobile_event=clipped, excluded_sample_count=len(samples) - len(kept))


def finite_number(value: Any, *, low=None, high=None) -> float:
    if isinstance(value, bool):
        raise ValueError
    number = float(value)
    if not math.isfinite(number) or (low is not None and number < low) or (high is not None and number > high):
        raise ValueError
    return number


def _owntracks_location(payload: dict, recorded: datetime | None) -> tuple[dict | None, str]:
    """Keep malformed events in raw_events, out of the acquisition and teaching views."""
    if recorded is None:
        return None, "invalid_tst"
    fields = {}
    for key, low, high in (
        ("lat", -90, 90), ("lon", -180, 180), ("acc", 0, None), ("alt", None, None),
        ("vac", None, None), ("vel", None, None), ("cog", None, None), ("batt", None, None),
        ("bs", None, None), ("m", None, None),
    ):
        value = payload.get(key)
        if key not in {"lat", "lon"} and value is None:
            continue
        try:
            fields[key] = finite_number(value, low=low, high=high)
        except (TypeError, ValueError, OverflowError):
            return None, f"invalid_{key}"
    for key in ("conn", "t", "source", "tid"):
        value = payload.get(key)
        if isinstance(value, (dict, list)):
            return None, f"invalid_{key}"
        fields[key] = str(value) if value is not None else None
    return fields, ""


def _insert_location(conn, raw_id, participant_id, recorded, created, received, location, teaching):
    conn.execute(
        """INSERT INTO gps_locations(
               raw_event_id,participant_id,recorded_at_utc,created_at_utc,received_at_utc,
               lat,lon,accuracy_m,altitude_m,vertical_accuracy_m,velocity_kmh,course_deg,
               battery_pct,battery_status,connection,monitoring_mode,trigger,source,owntracks_tid,is_teaching
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (raw_id, participant_id, recorded, created, received,
         *(location.get(k) for k in ("lat", "lon", "acc", "alt", "vac", "vel", "cog", "batt",
                                     "bs", "conn", "m", "t", "source", "tid")), int(teaching)),
    )
    refresh_subject_ready(conn, participant_id, received)


@archive_guard()
def persist_event(
    participant_id: str, payload: dict, *, uid: str, msg_type: str,
    headers_user: str | None, headers_device: str | None, received: datetime,
    recorded: datetime | None, created: datetime | None = None, location: dict | None = None,
    issue: str = "", auth_version: str | None = None,
) -> dict[str, Any]:
    """Shared write boundary for OwnTracks and already-redacted Traccar events."""
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if auth_version is not None:
            credential = _active_credential(conn, participant_id)
            if not credential or credential["secret_hash"] != auth_version:
                raise CredentialRevoked("Invalid participant credential.")
        subject = _study_timing(conn, participant_id)
        if subject and subject["status"] in {"withdrawn", "completed"}:
            raise CredentialRevoked("Participant is no longer active.")
        original = payload
        if subject and subject["awaiting_final_morning"]:
            window = _exposure_window(subject)
            if msg_type == "mobile_motion":
                clipped = _clip_motion(payload, *window)
                if clipped is None:
                    return {"stored": False, "duplicate": False, "ignored": "outside_exposure_period"}
                payload = clipped
                recorded = from_unix(payload.get("tst"))
            elif recorded is None or not window[0] <= recorded < window[1]:
                return {"stored": False, "duplicate": False, "ignored": "outside_exposure_period"}

        if not issue and location is not None and recorded is not None and recorded - received > CLOCK_TOLERANCE:
            issue = "recorded_after_receipt"
        raw = canonical_json(payload)
        received_iso, recorded_iso, created_iso = iso_utc(received), iso_utc(recorded), iso_utc(created)
        existing_sql = """SELECT id,raw_json,archive_ok,ingest_issue FROM raw_events
                          WHERE participant_id=? AND event_uid=?"""
        existing = conn.execute(existing_sql, (participant_id, uid)).fetchone()
        if (existing and existing["raw_json"] != raw
                and (original is payload or existing["raw_json"] != canonical_json(original))):
            # A reused client ID must not hide a distinct packet, replace a
            # valid position, or produce a second location on every retry.
            uid = digest_uid("conflict", payload)
            issue = "event_uid_conflict"
            location = None
            existing = conn.execute(existing_sql, (participant_id, uid)).fetchone()
        if existing:
            raw_id = existing["id"]
            issue = existing["ingest_issue"]
        else:
            original_id = payload.get("_id") if not uid.startswith("traccar:") else None
            cur = conn.execute(
                """INSERT INTO raw_events(
                       participant_id,event_uid,owntracks_event_id,message_type,
                       recorded_at_utc,created_at_utc,received_at_utc,
                       headers_user,headers_device,raw_json,archive_ok,ingest_issue
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,0,?)""",
                (participant_id, uid, str(original_id) if original_id is not None else None, msg_type,
                 recorded_iso, created_iso, received_iso, headers_user, headers_device, raw, issue),
            )
            raw_id = cur.lastrowid
            if location is not None and not issue:
                _insert_location(conn, raw_id, participant_id, recorded_iso, created_iso, received_iso, location,
                                 _teaching_point(subject, recorded))

    # The durable pending row survives power loss before append and after fsync.
    archived = bool(existing and existing["archive_ok"])
    if not archived:
        result = flush_pending(_append_raw_archive, event_id=raw_id, fresh=not existing)
        archived = result["checked"] == result["recovered"]
    return {"stored": not existing, "duplicate": bool(existing), "event_uid": uid,
            "message_type": msg_type, "archive_ok": archived, "ingest_issue": issue}


def ingest(
    participant_id: str,
    payload: dict[str, Any],
    headers_user: str | None,
    headers_device: str | None,
    received_override: datetime | None = None,
    *, auth_version: str | None = None,
) -> dict[str, Any]:
    received = received_override.astimezone(timezone.utc) if received_override else utc_now()
    msg_type = str(payload.get("_type") or "unknown")
    recorded = from_unix(payload.get("tst"))
    location, issue = _owntracks_location(payload, recorded) if msg_type == "location" else (None, "")
    return persist_event(
        participant_id, payload, uid=event_uid(payload), msg_type=msg_type,
        headers_user=headers_user, headers_device=headers_device, received=received, recorded=recorded,
        created=from_unix(payload.get("created_at")), location=location, issue=issue, auth_version=auth_version,
    )


def _date_bounds(date_str: str) -> tuple[datetime, datetime]:
    """Convert a study-local YYYY-MM-DD into UTC boundaries for storage queries."""
    local_tz = ZoneInfo(settings.study_timezone)
    start_local = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=local_tz)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def _query_bounds(start: datetime, end: datetime, *, inclusive_end: bool = False) -> tuple[str, str]:
    # Bare UTC second prefixes keep the existing range index usable for both ...ssZ
    # and ...ss.ffffffZ. Check fractional edges after parsing the candidate rows.
    if end.microsecond or inclusive_end:
        end += timedelta(seconds=1)
    return iso_utc(start)[:19], iso_utc(end)[:19]


def get_locations(participant_id: str, date_str: str | None = None):
    sql = """
        SELECT g.*, r.headers_device AS owntracks_device_id
        FROM gps_usable_locations AS g
        JOIN raw_events AS r ON r.id = g.raw_event_id
        WHERE g.participant_id=?
    """
    args: list[Any] = [participant_id]
    if date_str:
        sql += " AND g.recorded_at_utc>=? AND g.recorded_at_utc<?"
        args.extend(_query_bounds(*_date_bounds(date_str)))
    sql += " ORDER BY rtrim(g.recorded_at_utc,'Z'), g.raw_event_id"
    with db() as conn:
        return conn.execute(sql, args).fetchall()


def participant_exists(participant_id: str) -> bool:
    with db() as conn:
        row = conn.execute("SELECT 1 FROM participants WHERE participant_id=?", (participant_id,)).fetchone()
    return row is not None


def latest_online_state(conn, participant_id: str, now: datetime | None = None) -> dict[str, Any]:
    """Most recent eligible delivery, with delayed observations kept at their own time."""
    subject = _study_timing(conn, participant_id)
    if not subject or subject["status"] in {"withdrawn", "completed"}:
        return online_state(None)
    teaching = subject["status"] in {"scheduled", "ready"}
    if teaching:
        if not subject["preparation_started_at_utc"]:
            return online_state(None)
        prepared = datetime.fromisoformat(subject["preparation_started_at_utc"])
        start, end = prepared - CLOCK_TOLERANCE, None
    else:
        start, end = _exposure_window(subject)

    rows = conn.execute(
        """SELECT received_at_utc, recorded_at_utc, is_teaching FROM gps_usable_locations
           WHERE participant_id=?
           ORDER BY rtrim(received_at_utc,'Z') DESC,raw_event_id DESC""", (participant_id,),
    )
    current = now or utc_now()
    for row in rows:
        if not teaching and row["is_teaching"]:
            continue
        try:
            received = datetime.fromisoformat(row["received_at_utc"])
            recorded = datetime.fromisoformat(row["recorded_at_utc"])
            if teaching and received < prepared:
                break
            if (start and recorded < start) or (end and recorded >= end):
                continue
            if recorded - received > CLOCK_TOLERANCE or received - current > CLOCK_TOLERANCE:
                continue
        except (TypeError, ValueError):
            continue
        state = online_state(row["received_at_utc"], row["recorded_at_utc"], current)
        if end and received >= end and state["status"] == "live":
            state["status"] = "backfilling"
        return state
    return online_state(None)


def online_state(
    last_received_at_utc: str | None,
    last_recorded_at_utc: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not last_received_at_utc:
        return {
            "status": "never", "last_received_at_utc": None, "last_recorded_at_utc": None,
            "seconds_since_last": None, "delivery_delay_seconds": None,
        }
    current = now or utc_now()
    try:
        received = datetime.fromisoformat(last_received_at_utc.replace("Z", "+00:00"))
        age = max(0, int((current - received).total_seconds()))
    except (TypeError, ValueError):
        age = None
        received = None
    try:
        recorded = datetime.fromisoformat(last_recorded_at_utc.replace("Z", "+00:00")) if last_recorded_at_utc else None
    except ValueError:
        recorded = None
    if recorded and not recorded.tzinfo:
        recorded = None
    delivery_delay = int((received - recorded).total_seconds()) if received and recorded else None
    if (age is None or received - current > CLOCK_TOLERANCE
            or (last_recorded_at_utc and (not recorded or recorded - received > CLOCK_TOLERANCE))):
        status = "unknown"
    elif age <= 600 and delivery_delay is not None and delivery_delay >= settings.gps_backfill_delay_seconds:
        status = "backfilling"
    elif age <= 600:
        status = "live"
    elif age <= 3600:
        status = "stale"
    else:
        status = "offline"
    return {
        "status": status,
        "last_received_at_utc": last_received_at_utc,
        "last_recorded_at_utc": last_recorded_at_utc,
        "seconds_since_last": age,
        "delivery_delay_seconds": delivery_delay,
    }


TRACK_SAMPLE_SECONDS = {1: TARGET_SAMPLE_SECONDS, 12: 30, 24: 50}


def daily_acquisition_summary(
    participant_id: str, start_utc: str, end_utc: str, *, conn=None,
) -> dict[str, Any]:
    start = datetime.fromisoformat(start_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
    end = datetime.fromisoformat(end_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
    with (db() if conn is None else nullcontext(conn)) as reader:
        lower, upper = _exposure_window(_study_timing(reader, participant_id))
        first_allowed = max(start, lower) if lower else start
        stop = min(end, upper) if upper else end
        count, first, last, max_gap = point_statistics(
            reader, participant_id, first_allowed, stop, _query_bounds(first_allowed, stop),
        )
    first_delay = (first - start).total_seconds() if first else None
    last_shortfall = (end - last).total_seconds() if last else None
    edge_limit = settings.gps_daily_edge_coverage_hours * 3600
    issues = []
    if count == 0:
        issues.append("no_points")
    else:
        if count < settings.gps_daily_min_points:
            issues.append("low_point_count")
        if first_delay is not None and first_delay > edge_limit:
            issues.append("late_first_point")
        if last_shortfall is not None and last_shortfall > edge_limit:
            issues.append("early_last_point")
        if max_gap > settings.gps_daily_max_gap_seconds:
            issues.append("long_gap")
    return {
        "complete": not issues,
        "point_count": count,
        "first_recorded_at_utc": iso_utc(first),
        "last_recorded_at_utc": iso_utc(last),
        "first_delay_seconds": round(first_delay, 1) if first_delay is not None else None,
        "last_shortfall_seconds": round(last_shortfall, 1) if last_shortfall is not None else None,
        "max_gap_seconds": round(max_gap, 1),
        "issues": issues,
    }


def track_diagnostic(participant_id: str, hours: int, now: datetime | None = None) -> dict[str, Any]:
    if hours not in TRACK_SAMPLE_SECONDS:
        raise ValueError("hours must be 1, 12 or 24")
    end = (now or utc_now()).astimezone(timezone.utc)
    start = end - timedelta(hours=hours)
    sample_seconds = TRACK_SAMPLE_SECONDS[hours]
    points: list[dict[str, Any]] = []
    total = 0
    poor = 0
    accuracy_count = 0
    max_gap = 0.0
    previous_time: datetime | None = None
    last_display_time: datetime | None = None
    last_row: dict[str, Any] | None = None
    pending_break = False

    with db() as conn:
        rows = conn.execute(
            """SELECT recorded_at_utc,lat,lon,accuracy_m
               FROM gps_usable_locations
               WHERE participant_id=? AND recorded_at_utc>=? AND recorded_at_utc<?
               ORDER BY rtrim(recorded_at_utc,'Z'), raw_event_id""",
            (participant_id, *_query_bounds(start, end, inclusive_end=True)),
        )
        for row in rows:
            recorded = datetime.fromisoformat(row["recorded_at_utc"].replace("Z", "+00:00"))
            if not start <= recorded <= end:
                continue
            total += 1
            if row["accuracy_m"] is not None:
                accuracy_count += 1
                poor += int(float(row["accuracy_m"]) > settings.qc_poor_accuracy_m)
            if previous_time is not None:
                gap = max(0.0, (recorded - previous_time).total_seconds())
                max_gap = max(max_gap, gap)
                if gap > settings.qc_gap_warning_seconds:
                    pending_break = True
            point = {
                "recorded_at_utc": row["recorded_at_utc"],
                "lat": row["lat"],
                "lon": row["lon"],
                "break_before": pending_break,
            }
            if last_display_time is None or (recorded - last_display_time).total_seconds() >= sample_seconds:
                points.append(point)
                last_display_time = recorded
                pending_break = False
            previous_time = recorded
            last_row = point

    if last_row is not None and (not points or points[-1]["recorded_at_utc"] != last_row["recorded_at_utc"]):
        last_row["break_before"] = pending_break
        points.append(last_row)

    return {
        "participant_id": participant_id,
        "window_hours": hours,
        "latest_recorded_at_utc": last_row["recorded_at_utc"] if last_row else None,
        "total_point_count": total,
        "max_gap_seconds": round(max_gap, 1),
        "poor_accuracy_percentage": round(poor / accuracy_count * 100, 1) if accuracy_count else None,
        "points": points,
        "gap_warning_seconds": settings.qc_gap_warning_seconds,
        "map": {
            "tile_url": settings.gps_tile_url,
            "attribution": settings.gps_tile_attribution,
        },
    }


def qc_summary(participant_id: str, date_str: str | None = None) -> dict[str, Any]:
    rows = get_locations(participant_id, date_str)
    if not rows:
        return {
            "participant_id": participant_id,
            "date_local": date_str,
            "study_timezone": settings.study_timezone,
            "status": "NO_DATA",
            "location_count": 0,
        }

    rec_times = [datetime.fromisoformat(r["recorded_at_utc"].replace("Z", "+00:00")) for r in rows]
    recv_times = [datetime.fromisoformat(r["received_at_utc"].replace("Z", "+00:00")) for r in rows]
    gaps = [(b-a).total_seconds() for a,b in zip(rec_times, rec_times[1:])]
    delays = [(recv-rec).total_seconds() for rec,recv in zip(rec_times, recv_times)]
    accs = sorted(float(r["accuracy_m"]) for r in rows if r["accuracy_m"] is not None)

    def p90(values: list[float]) -> float | None:
        if not values:
            return None
        idx = max(0, min(len(values)-1, int(round(0.9*(len(values)-1)))))
        return values[idx]

    max_gap = max(gaps) if gaps else 0.0
    poor_acc = sum(1 for a in accs if a > settings.qc_poor_accuracy_m)
    delayed = sum(1 for d in delays if d > settings.qc_delay_warning_seconds)

    warnings = []
    if max_gap > settings.qc_gap_warning_seconds:
        warnings.append(f"max_gap>{settings.qc_gap_warning_seconds}s")
    if poor_acc:
        warnings.append(f"accuracy>{settings.qc_poor_accuracy_m}m:{poor_acc}")

    return {
        "participant_id": participant_id,
        "date_local": date_str,
            "study_timezone": settings.study_timezone,
        "status": "WARNING" if warnings else "OK",
        "warnings": warnings,
        "location_count": len(rows),
        "first_recorded_at_utc": rows[0]["recorded_at_utc"],
        "last_recorded_at_utc": rows[-1]["recorded_at_utc"],
        "last_received_at_utc": iso_utc(max(recv_times)),
        "median_gap_seconds": round(median(gaps), 2) if gaps else None,
        "max_gap_seconds": round(max_gap, 2),
        "median_accuracy_m": round(median(accs), 2) if accs else None,
        "p90_accuracy_m": round(p90(accs), 2) if accs else None,
        "poor_accuracy_count": poor_acc,
        "delayed_delivery_count": delayed,
        "max_delivery_delay_seconds": round(max(delays), 2) if delays else None,
        "last_battery_pct": rows[-1]["battery_pct"],
        "last_device_tid": rows[-1]["owntracks_tid"],
        "last_device_id": rows[-1]["owntracks_device_id"],
    }


def export_csv(participant_id: str, date_str: str | None = None) -> str:
    rows = get_locations(participant_id, date_str)
    output = io.StringIO(newline="")
    fields = [
        "participant_id","recorded_at_utc","created_at_utc","received_at_utc",
        "lat","lon","accuracy_m","altitude_m","vertical_accuracy_m",
        "velocity_kmh","course_deg","battery_pct","battery_status","connection",
        "monitoring_mode","trigger","source","owntracks_tid","owntracks_device_id","is_teaching",
    ]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for r in rows:
        writer.writerow({k: r[k] for k in fields})
    return output.getvalue()
