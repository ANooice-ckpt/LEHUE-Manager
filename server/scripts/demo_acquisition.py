"""Synthetic GPS and light records for the isolated local demonstration only.

Dates, routes and sensor readings are invented. The application computes GPS
coverage, hourly light diagnostics and teaching readiness from the records.
"""

from __future__ import annotations

import math
import re
from contextlib import ExitStack
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.core import config
from app.modules.gps.archive import canonical_json, event_uid
from app.modules.gps.service import iso_utc
from app.modules.light import service as light
from app.modules.light.storage import file_sha256
from scripts.demo_forms import wake_minute

_DAY = timedelta(days=1)
_BACKFILL = timedelta(minutes=42)


def _check_demo(conn, now):
    settings = config.settings
    root = settings.data_dir.resolve()
    if (
        settings.runtime_env != "test"
        or settings.light_storage_backend != "local"
        or root.name != "test"
        or not (root.parent / ".lehue-local-demo").is_file()
        or now.utcoffset() is None
    ):
        raise RuntimeError("Synthetic acquisition requires a marked local test directory and aware clock")
    database = next(row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main")
    if not database or not settings.db_path.samefile(database):
        raise RuntimeError("Connection does not belong to this demo")
    return now.astimezone(ZoneInfo(settings.study_timezone)).replace(microsecond=0)


def _seed(pid):
    if not re.fullmatch(r"[A-Za-z0-9-]{1,48}", pid):
        raise ValueError("Invalid demo ID")
    return sum((i + 1) * ord(c) for i, c in enumerate(pid))


def _location(pid, recorded):
    # Fictional walking loops around Beijing Olympic Forest Park. Vary each
    # route's centre, phase and direction. Stationary periods include jitter.
    seed = _seed(pid)
    minutes = recorded.hour * 60 + recorded.minute + recorded.second / 60
    clock = minutes + seed % 31
    phase = (clock // 60 + min(1.0, (clock % 60) / 46)) * math.tau
    phase = phase * (-1 if seed % 2 else 1) + seed
    lat = 40.014 + (seed % 7 - 3) * 0.00055 + 0.0036 * math.sin(phase) + 0.00004 * math.cos(clock)
    lon = 116.390 + (seed % 5 - 2) * 0.0007 + 0.005 * math.cos(phase) + 0.00005 * math.sin(clock)
    return {
        "_type": "location",
        "_id": f"demo-{int(recorded.timestamp())}",
        "tst": int(recorded.timestamp()),
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "acc": 5 + (int(clock) + seed) % 12,
    }


def _fix(conn, pid, recorded, received, streams, stack, *, teaching=False):
    payload = _location(pid, recorded)
    uid = event_uid(payload)
    stamp, delivery = iso_utc(recorded), iso_utc(received)
    row = conn.execute(
        """INSERT INTO raw_events(participant_id,event_uid,owntracks_event_id,message_type,
           recorded_at_utc,received_at_utc,headers_user,headers_device,raw_json,archive_ok)
           VALUES(?,?,?,'location',?,?,?,'demo',?,1)""",
        (pid, uid, payload["_id"], stamp, delivery, pid, canonical_json(payload)),
    )
    conn.execute(
        """INSERT INTO gps_locations(raw_event_id,participant_id,recorded_at_utc,received_at_utc,
           lat,lon,accuracy_m,source,is_teaching) VALUES(?,?,?,?,?,?,?,'demo',?)""",
        (row.lastrowid, pid, stamp, delivery, payload["lat"], payload["lon"], payload["acc"], int(teaching)),
    )
    # Match the application's append-only receipt-day archive, buffering each
    # day's synthetic batch to avoid opening the same JSONL file 1,000+ times.
    day = received.date()
    if day not in streams:
        root = config.settings.data_dir.resolve()
        path = config.settings.raw_archive_dir / f"{day}.jsonl"
        if not path.resolve().is_relative_to(root):
            raise RuntimeError("Archive outside demo")
        streams[day] = stack.enter_context(path.open("a", encoding="utf-8", newline="\n"))
    record = dict(
        participant_id=pid,
        event_uid=uid,
        headers_user=pid,
        headers_device="demo",
        ingest_issue="",
        server_received_at_utc=delivery,
        payload=payload,
    )
    streams[day].write(canonical_json(record) + "\n")


def append_demo_fix(conn, participant_id, now, *, backfill=False):
    """Optional live fix for active simulated people. Respect user-triggered closeout."""
    now = _check_demo(conn, now)
    recorded = now - (_BACKFILL if backfill else timedelta(seconds=3))
    subject = conn.execute(
        """SELECT start_date,end_date,formal_started_at_utc FROM study_subjects
           WHERE participant_id=? AND status='running' AND awaiting_final_morning=0
             AND final_end='' AND exposure_ended_at_utc=''""",
        (participant_id,),
    ).fetchone()
    if not subject or not subject["start_date"] <= recorded.date().isoformat() <= subject["end_date"]:
        return False
    if subject["formal_started_at_utc"] and recorded < datetime.fromisoformat(subject["formal_started_at_utc"]):
        return False
    if conn.execute(
        """SELECT 1 FROM gps_locations WHERE participant_id=? AND recorded_at_utc>=?
           AND is_teaching=0 LIMIT 1""",
        (participant_id, iso_utc(recorded)),
    ).fetchone():
        return False
    with ExitStack() as stack:
        _fix(conn, participant_id, recorded, now, {}, stack)
    return True


def _gps_day(conn, person, index, start, stop, now, streams, stack):
    pid = person["participant_id"]
    state = person.get("gps", "live")
    if state == "never":
        return
    delivery = (
        now
        - {
            "live": timedelta(seconds=10),
            "stale": timedelta(minutes=25),
            "offline": timedelta(hours=3),
            "backfilling": timedelta(seconds=15),
        }[state]
    )
    latest = delivery - (_BACKFILL if state == "backfilling" else timedelta(seconds=3))
    end = min(stop - timedelta(seconds=10), latest)
    if end < start:
        return
    # A full day has just over the default 1,000 points. Anchor at the final
    # fix so the delay shown by the workbench is not a sampling artifact.
    step = timedelta(seconds=73 + _seed(pid) % 9)
    for n in range((end - start) // step, -1, -1):
        at = end - step * n
        if index == person.get("gps_gap") and 11 <= at.hour < 15 and at != latest:
            continue
        received = delivery if at == latest else at + timedelta(seconds=3)
        _fix(conn, pid, at, received, streams, stack)


def _light_csv(path, pid, start, end, *, review, teaching):
    seed = _seed(pid) + start.toordinal()
    # A misconfigured 20 s interval leaves half the expected bins populated,
    # producing actionable diagnostics without changing eligibility thresholds.
    interval = 20 if review else 10
    with path.open("x", encoding="ascii", newline="\n") as out:
        out.write(
            "Modify Time,Photopic Lux,Melanopic,Is Saturate,"
            + ",".join(f"{nm} nm" for nm in range(390, 710, 20))
            + "\n"
        )
        at = start
        while at < end:
            daylight = max(0, math.sin(math.pi * (at.hour + at.minute / 60 - 6) / 12))
            lux = round((26 + 520 * daylight) * (1 + 0.22 * math.sin(seed + at.minute / 10)))
            saturated = int(not teaching and (at.minute * 60 + at.second + seed * 10) % 3110 == 0)
            spectrum = "1,2,3,3,5,6,7,8,9,9,8,7,6,5,3,2" if daylight > 0.35 else "0,0,0,1,1,2,2,3,3,4,4,5,5,4,3,2"
            out.write(
                f"{at.replace(tzinfo=None)},{lux},{round(lux * (0.51 + 0.31 * daylight))},{saturated},{spectrum}\n"
            )
            at += timedelta(seconds=interval)


def _light(conn, pid, start, end, uploaded, *, review=False, teaching=False):
    _seed(pid)
    day = start.date().isoformat()
    filename = f"{pid}_{day}_LIGHT_demo.csv"
    key = light._new_key(pid, day, filename)
    root = config.settings.data_dir.resolve()
    path = root / key
    if not path.resolve().is_relative_to(root):
        raise RuntimeError("Light file outside demo")
    path.parent.mkdir(parents=True, exist_ok=True)
    _light_csv(path, pid, start, end, review=review, teaching=teaching)
    stamp = iso_utc(uploaded)
    row = light._reserve(
        conn,
        pid,
        day,
        filename,
        path.stat().st_size,
        file_sha256(path),
        teaching,
        "local",
        "demo",
        prepared_at=stamp,
    )
    summary = light.parse_light_path(filename, path, day, is_test=teaching)
    light._write_qc(conn, row, summary, key=key, uploaded_at=stamp, verified_at=stamp)


def seed_teaching(conn, participant_id, now):
    """Simulate a short GPS and light preflight for a prepared, scheduled person."""
    now = _check_demo(conn, now)
    at = now - timedelta(minutes=30)
    with ExitStack() as stack:
        _fix(conn, participant_id, at, at + timedelta(seconds=2), {}, stack, teaching=True)
    _light(conn, participant_id, at, at + timedelta(seconds=90), at + timedelta(minutes=2), teaching=True)
    row = conn.execute("SELECT status FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
    if row["status"] != "ready":
        raise RuntimeError("Demo subject must be prepared for the teaching upload")


def _light_day(conn, person, index, midnight, start, closed, now):
    pid = person["participant_id"]
    day = midnight.date()
    if day >= now.date() or index == person.get("light_missing"):
        return
    # Normally the recorder starts shortly after waking. On a handover day
    # it starts early so recording ends before the physical return. Earlier
    # recordings are capped to avoid any overlap with that last file.
    next_day = day + _DAY
    next_morning = midnight + _DAY + timedelta(minutes=wake_minute(pid, next_day))
    upload = min(now, next_morning + timedelta(minutes=10 + _seed(pid) % 18))
    if now < next_morning:
        return
    closing = closed and closed.date() == day
    wake = 300 if closing else wake_minute(pid, day) + 4 + _seed(pid) % 8
    begin = max(start, midnight + timedelta(minutes=wake))
    if closing:
        end = min(closed, midnight + timedelta(hours=23, minutes=45))
    else:
        end = begin + timedelta(hours=20)
        if closed and closed.date() == next_day:
            end = min(end, midnight + _DAY + timedelta(hours=4, minutes=55))
    if begin < end <= upload:
        _light(conn, pid, begin, end, upload, review=index == person.get("light_review"))


def seed_acquisition(conn, people, now):
    """Populate an empty set of synthetic study histories inside the caller's transaction."""
    now = _check_demo(conn, now)
    streams = {}
    with ExitStack() as stack:
        for person in people:
            pid = person["participant_id"]
            _seed(pid)
            first = date.fromisoformat(person["start_date"])
            last = min(date.fromisoformat(person["end_date"]), now.date())
            row = conn.execute(
                "SELECT formal_started_at_utc,exposure_ended_at_utc FROM study_subjects WHERE participant_id=?",
                (pid,),
            ).fetchone()
            opened = datetime.fromisoformat(row["formal_started_at_utc"]) if row["formal_started_at_utc"] else None
            closed = (
                datetime.fromisoformat(row["exposure_ended_at_utc"]).astimezone(now.tzinfo)
                if row["exposure_ended_at_utc"]
                else None
            )
            for i in range((last - first).days + 1):
                day = first + _DAY * i
                midnight = datetime.combine(day, time.min, tzinfo=now.tzinfo)
                start = max(midnight, opened.astimezone(now.tzinfo)) if opened else midnight
                stop = min(midnight + _DAY, closed) if closed else midnight + _DAY
                _gps_day(conn, person, i + 1, start, stop, now, streams, stack)
                _light_day(conn, person, i + 1, midnight, start, closed, now)
