"""Read-only activity diaries. The operational QC and payment counts stay separate."""

from __future__ import annotations

import csv
import io
import json
import zipfile

from app.core.db import db
from app.modules.participant import diary


_VISIBLE = """
    SELECT d.*
    FROM activity_diaries d JOIN study_subjects s ON s.participant_id=d.participant_id
    WHERE s.status IN ('running','completed')
      AND d.date_local BETWEEN COALESCE(NULLIF(s.start_date,''),s.expected_start)
                           AND COALESCE(NULLIF(s.final_end,''),NULLIF(s.end_date,''),s.expected_end)
"""


def subject_diaries(participant_id: str) -> list[dict]:
    with db() as conn:
        rows = conn.execute(_VISIBLE + " AND d.participant_id=? ORDER BY d.date_local DESC", (participant_id,))
        return [diary.serialize(row) for row in rows]


_KEYS = ("participant_id", "date_local", "study_day", "version", "mode", "is_workday",
         "template_date", "outings_status", "study_timezone", "submitted_at_utc")
_EXTRA = ("outdoor_status", "vehicle_status", "client_started_at_utc", "client_submitted_at_utc")
_HOURS = ("hour", "clock_date", "clock_hour", "home", "work", "indoor", "vehicle", "walk",
          "outdoor", "unknown", "unreported", "short_outdoor")


def _csv_cell(value):
    # The JSONL keeps exact identifiers, including those imported from older deployments.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _with_overlap(rows):
    # Keep at most two diaries in memory. A day can only extend into the next morning.
    # Mark both copies, including a blank copy, before a consumer joins sensor samples.
    previous = None
    for row in rows:
        entry = diary.serialize(row)
        for h in entry["hours"]:
            h["clock_overlap"] = 0
        if previous is not None:
            if previous["participant_id"] == entry["participant_id"]:
                for tail in previous["hours"][24:]:
                    if tail["clock_date"] == entry["date_local"]:
                        tail["clock_overlap"] = 1
                        entry["hours"][tail["clock_hour"]]["clock_overlap"] = 1
            yield previous
        previous = entry
    if previous is not None:
        yield previous


def export_diaries() -> tuple[bytes, int]:
    """Generate both views from one read, without persisting participant files on disk."""
    archive = io.BytesIO()
    raw = io.BytesIO()
    count = 0
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        with bundle.open("activity_hours.csv", "w") as target, io.TextIOWrapper(
            target, encoding="utf-8-sig", newline=""
        ) as output, db() as conn:
            writer = csv.writer(output)
            # Keep every legacy column at its original position.
            writer.writerow(_KEYS + ("no_outdoor_day",) + _HOURS + _EXTRA + ("no_vehicle_day", "clock_overlap"))
            for entry in _with_overlap(conn.execute(_VISIBLE + " ORDER BY d.participant_id, d.date_local")):
                hours = entry.pop("hours")
                raw.write((json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
                common = [_csv_cell(entry[k]) for k in _KEYS]
                # An untouched hour alone cannot establish zero outdoor exposure.
                common.append(int(entry["outdoor_status"] == "none"))
                additional = [_csv_cell(entry[k]) for k in _EXTRA] + [int(entry["vehicle_status"] == "none")]
                for hour in hours:
                    writer.writerow(common + [_csv_cell(hour[k]) for k in _HOURS] + additional + [hour["clock_overlap"]])
                count += 1
        bundle.writestr("activity_diaries.jsonl", raw.getvalue())
    return archive.getvalue(), count
