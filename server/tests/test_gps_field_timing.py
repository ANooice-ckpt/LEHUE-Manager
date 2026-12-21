"""Time-of-measurement and receipt must survive teaching, retry and closeout."""
from datetime import timedelta
import json

import pytest

from test_review_gps import POINT, RECEIVED, runtime


def _fix(gps, client, recorded, received, *, uid="fix", version=None):
    seconds = recorded.timestamp() if hasattr(recorded, "timestamp") else recorded
    if client == "traccar":
        from app.modules.gps import traccar_service
        return traccar_service.ingest("001", {
            "id": "001.packet-only", "timestamp": str(seconds), "lat": "32", "lon": "112",
        }, received, auth_version=version)
    return gps.ingest("001", dict(POINT, _id=uid, tst=seconds), None, "phone", received, auth_version=version)


def _count(gps, start=RECEIVED - timedelta(minutes=30), hours=24):
    return gps.daily_acquisition_summary(
        "001", gps.iso_utc(start), gps.iso_utc(start + timedelta(hours=hours)),
    )["point_count"]


@pytest.mark.parametrize("client", ["owntracks", "traccar"])
def test_bad_clock_preserves_redacted_facts_and_never_triggers_readiness(runtime, client):
    dbmod, gps, path = runtime
    now = gps.iso_utc(RECEIVED)
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='scheduled',preparation_started_at_utc=?", (now,))
        conn.execute("""INSERT INTO lighting_files(upload_uid,participant_id,date_local,original_filename,stored_path,
                     file_size_bytes,sha256,uploaded_at_utc,parser_version,quality,is_test,records_total)
                     VALUES('unit','001','2026-08-11','test.csv','unit',1,'unit',?,'unit','insufficient',1,1)""",
                     (now,))
    future = RECEIVED.replace(year=2099)
    for stamp, issue in ((future, "recorded_after_receipt"), (1780000000000, "invalid_tst")):
        result = _fix(gps, client, stamp, RECEIVED, uid=issue)
        assert result["archive_ok"] and result["ingest_issue"] == issue
        assert _fix(gps, client, stamp, RECEIVED, uid=issue)["duplicate"]
    if client == "owntracks":
        conflict = _fix(gps, client, RECEIVED, RECEIVED, uid="recorded_after_receipt")
        assert conflict["ingest_issue"] == "event_uid_conflict"
    _fix(gps, client, RECEIVED - timedelta(days=300), RECEIVED, uid="very-old")
    with dbmod.db() as conn:
        assert conn.execute("SELECT status FROM study_subjects").fetchone()[0] == "scheduled"
        assert gps.latest_online_state(conn, "001", RECEIVED)["status"] == "never"
        assert conn.execute("SELECT recorded_at_utc FROM raw_events WHERE ingest_issue='recorded_after_receipt'").fetchone()[0] == gps.iso_utc(future)
    assert gps.online_state(now, gps.iso_utc(future), RECEIVED)["status"] == "unknown"
    records = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert "packet-only" not in path.read_text(encoding="utf-8")
    assert float(records[1]["payload"]["timestamp" if client == "traccar" else "tst"]) == 1780000000000
    assert _count(gps) == 0
    assert _fix(gps, client, RECEIVED + timedelta(seconds=60), RECEIVED, uid="ok")["stored"]
    with dbmod.db() as conn:
        assert conn.execute("SELECT status FROM study_subjects").fetchone()[0] == "ready"
        assert gps.latest_online_state(conn, "001", RECEIVED)["status"] == "live"


@pytest.mark.parametrize("client", ["owntracks", "traccar"])
def test_teaching_backlog_keeps_measurement_phase_after_formal_start(runtime, client):
    dbmod, gps, _ = runtime
    formal = RECEIVED + timedelta(minutes=15)
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET preparation_started_at_utc=?,formal_started_at_utc=?",
                     (gps.iso_utc(RECEIVED), gps.iso_utc(formal)))
    _fix(gps, client, formal - timedelta(microseconds=1), formal, uid="teaching")
    assert _count(gps) == 0
    with dbmod.db() as conn:
        assert gps.latest_online_state(conn, "001", formal)["status"] == "never"
    # Older than the documented teaching interval, and still within the
    # backdated study day. Do not discard an ambiguous historical fix.
    _fix(gps, client, RECEIVED - timedelta(minutes=10), formal, uid="backlog")
    with dbmod.db() as conn:
        assert gps.latest_online_state(conn, "001", formal)["status"] == "backfilling"
    _fix(gps, client, formal, formal, uid="formal")
    assert _count(gps) == 2
    assert [r["is_teaching"] for r in gps.get_locations("001")] == [0, 1, 0]
    with dbmod.db() as conn:
        assert gps.latest_online_state(conn, "001", formal)["status"] == "live"


def test_planned_end_does_not_destroy_raw_and_extension_recomputes_coverage(runtime):
    dbmod, gps, _ = runtime
    next_day = RECEIVED + timedelta(days=1)
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET final_end='',end_date='2026-08-11'")
    _fix(gps, "owntracks", next_day, next_day)
    assert len(gps.get_locations("001")) == 1
    assert _count(gps, next_day) == 0
    with dbmod.db() as conn:
        assert gps.latest_online_state(conn, "001", next_day)["status"] == "never"
        conn.execute("UPDATE study_subjects SET end_date='2026-08-12'")
    assert _count(gps, next_day) == 1
    with dbmod.db() as conn:
        assert gps.latest_online_state(conn, "001", next_day)["status"] == "live"


def test_closeout_clips_prior_rows_and_accepts_real_backlog(runtime):
    dbmod, gps, _ = runtime
    cutoff = RECEIVED + timedelta(seconds=1, microseconds=750000)
    _fix(gps, "owntracks", cutoff, cutoff)
    assert _count(gps) == 1
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET awaiting_final_morning=1,exposure_ended_at_utc=?",
                     (gps.iso_utc(cutoff),))
        assert gps.latest_online_state(conn, "001", cutoff)["status"] == "never"
    assert _count(gps) == 0
    assert _fix(gps, "traccar", cutoff, cutoff)["ignored"] == "outside_exposure_period"
    _fix(gps, "traccar", cutoff - timedelta(microseconds=1), cutoff + timedelta(seconds=1))
    assert _count(gps) == 1 and len(gps.get_locations("001")) == 2
    with dbmod.db() as conn:
        assert gps.latest_online_state(conn, "001", cutoff + timedelta(seconds=1))["status"] == "backfilling"


@pytest.mark.parametrize("client", ["owntracks", "traccar"])
def test_withdrawn_rejects_inflight_events_and_direct_imports(runtime, client):
    dbmod, gps, path = runtime
    _fix(gps, client, RECEIVED, RECEIVED)
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='withdrawn'")
        assert not gps.accepts_recorded_time(conn, "001", RECEIVED)
        assert gps.latest_online_state(conn, "001", RECEIVED)["status"] == "never"
    for version in ("h", None):
        with pytest.raises(gps.CredentialRevoked):
            _fix(gps, client, RECEIVED + timedelta(seconds=1), RECEIVED, uid="later", version=version)
    assert len(path.read_bytes().splitlines()) == len(gps.get_locations("001")) == 1
