"""Read-only daily GPS coverage cache with transactional invalidation."""
from __future__ import annotations

import threading
from collections import OrderedDict
from datetime import datetime, timedelta


_cache = OrderedDict()
_cache_lock = threading.Lock()
_max_entries = 8192
# Match the existing device-clock allowance in the preparation check.
CLOCK_TOLERANCE = timedelta(seconds=60)


def install_schema(conn) -> None:
    # Always invalidate in the same transaction as the raw point change. UTC
    # date buckets also work across local midnight, DST, and timezone changes.
    conn.execute("""CREATE TABLE IF NOT EXISTS gps_day_revisions(
        participant_id TEXT NOT NULL, utc_day TEXT NOT NULL, revision BLOB NOT NULL,
        PRIMARY KEY(participant_id,utc_day)
    ) WITHOUT ROWID""")
    # Separate databases even for windows containing only pre-migration data.
    conn.execute("INSERT OR IGNORE INTO gps_day_revisions VALUES('','',randomblob(16))")
    for action, records in (("INSERT", ("NEW",)), ("DELETE", ("OLD",)), ("UPDATE", ("OLD", "NEW"))):
        changes = "".join(
            f"""INSERT INTO gps_day_revisions VALUES(
                {record}.participant_id,substr({record}.recorded_at_utc,1,10),randomblob(16)
            ) ON CONFLICT(participant_id,utc_day) DO UPDATE SET revision=excluded.revision;"""
            for record in records
        )
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS gps_day_revision_{action}
                         AFTER {action} ON gps_locations BEGIN {changes} END""")


def point_statistics(conn, participant_id: str, start: datetime, end: datetime, bounds: tuple[str, str]):
    """Cache facts only. Current QC thresholds are always applied by the caller."""
    if start >= end:
        return 0, None, None, 0.0
    last_day = (end - timedelta(microseconds=1)).date()
    revisions = conn.execute(
        """SELECT utc_day,revision FROM gps_day_revisions
           WHERE participant_id=? AND utc_day BETWEEN ? AND ?
           UNION ALL SELECT utc_day,revision FROM gps_day_revisions
           WHERE participant_id='' AND utc_day=''""",
        (participant_id, start.date().isoformat(), last_day.isoformat()),
    )
    key = (participant_id, start, end, tuple(tuple(r) for r in revisions))
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]

    count = 0
    first = last = None
    max_gap = 0.0
    rows = conn.execute(
        """SELECT recorded_at_utc,received_at_utc FROM gps_usable_locations
           WHERE participant_id=? AND recorded_at_utc>=? AND recorded_at_utc<? AND is_teaching=0
           ORDER BY rtrim(recorded_at_utc,'Z'), raw_event_id""",
        (participant_id, *bounds),
    )
    for row in rows:
        try:
            recorded = datetime.fromisoformat(row[0])
            received = datetime.fromisoformat(row[1])
            if not start <= recorded < end or recorded - received > CLOCK_TOLERANCE:
                continue
        except (ValueError, TypeError):
            # Older databases may contain unparseable times. Leave the row
            # untouched, but don't count it toward a successful exposure.
            continue
        count += 1
        first = first or recorded
        if last is not None:
            max_gap = max(max_gap, (recorded - last).total_seconds())
        last = recorded
    result = count, first, last, max_gap
    with _cache_lock:
        _cache[key] = result
        if len(_cache) > _max_entries:
            _cache.popitem(last=False)
    return result
