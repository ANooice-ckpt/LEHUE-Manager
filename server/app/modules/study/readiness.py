"""One teaching decision for both portals and automatic transition to Ready."""
from __future__ import annotations

import sqlite3


def preparation_gps_received(conn: sqlite3.Connection, participant_id: str, prepared_at: str) -> bool:
    """Teaching needs a newly recorded fix, not just delivery of an old queue."""
    return bool(prepared_at and conn.execute(
        """SELECT 1 FROM gps_usable_locations WHERE participant_id=? AND rtrim(received_at_utc,'Z')>=rtrim(?,'Z')
           AND julianday(recorded_at_utc)>=julianday(?)-60.0/86400
           AND julianday(recorded_at_utc)>=julianday(received_at_utc)-600.0/86400
           AND julianday(recorded_at_utc)<=julianday(received_at_utc)+60.0/86400 LIMIT 1""",
        (participant_id, prepared_at, prepared_at),
    ).fetchone())


def preparation_results(conn: sqlite3.Connection, participant_id: str, prepared_at: str):
    """Current parser records short-run format failures in parse_error.
    Keep prior QC decisions without rescanning historical teaching files.
    """
    if not prepared_at:
        return False, None
    gps_ok = preparation_gps_received(conn, participant_id, prepared_at)
    subject = conn.execute(
        "SELECT phone_only,light_test_since_utc,light_test_floor FROM study_subjects WHERE participant_id=?",
        (participant_id,),
    ).fetchone()
    if not subject or subject["phone_only"]:
        return gps_ok, None
    light = conn.execute(
        """SELECT *, (quality<>'unreadable' AND records_total>0
                      AND (parse_error='' OR parser_version IN ('light-v4','light-v5'))) AS teaching_passed
           FROM lighting_files WHERE participant_id=? AND is_test=1 AND upload_status='qc'
             AND id>? AND rtrim(COALESCE(NULLIF(prepared_at_utc,''),uploaded_at_utc),'Z')>=rtrim(?,'Z')
           ORDER BY teaching_passed DESC, uploaded_at_utc DESC, id DESC LIMIT 1""",
        (participant_id, subject["light_test_floor"], subject["light_test_since_utc"] or prepared_at),
    ).fetchone()
    return gps_ok, light


def refresh_subject_ready(conn: sqlite3.Connection, participant_id: str, ready_at_utc: str) -> bool:
    """Persist Ready after real GPS and parser-readable Lighting preparation returns."""
    subject = conn.execute(
        "SELECT status,preparation_started_at_utc,phone_only FROM study_subjects WHERE participant_id=?",
        (participant_id,),
    ).fetchone()
    if not subject or subject["status"] != "scheduled" or not subject["preparation_started_at_utc"]:
        return False
    prepared_at = subject["preparation_started_at_utc"]
    if subject["phone_only"]:
        if preparation_gps_received(conn, participant_id, prepared_at):
            conn.execute(
                """UPDATE study_subjects SET phone_checked_at_utc=?,phone_checked_by='GPS'
                   WHERE participant_id=? AND phone_checked_at_utc=''""", (ready_at_utc, participant_id),
            )
        return False
    gps_ok, lighting = preparation_results(conn, participant_id, prepared_at)
    if not gps_ok or not lighting or not lighting["teaching_passed"]:
        return False
    conn.execute(
        "UPDATE study_subjects SET status='ready',ready_at_utc=?,updated_at_utc=? WHERE participant_id=? AND status='scheduled'",
        (ready_at_utc, ready_at_utc, participant_id),
    )
    return True
