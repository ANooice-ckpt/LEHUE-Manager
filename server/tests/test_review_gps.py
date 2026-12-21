"""GPS recovery and validation against isolated, synthetic TEST databases."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib
import json

import pytest

from test_gps_track import _reload, _gps_subject


RECEIVED = datetime(2026, 8, 10, 16, 30, tzinfo=timezone.utc)
POINT = {"_type": "location", "_id": "point", "tst": RECEIVED.timestamp(), "lat": 32, "lon": 112}


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("LIGHT_STORAGE_BACKEND", "local")
    dbmod, gps = _reload(monkeypatch, tmp_path)
    _gps_subject(dbmod)
    return dbmod, gps, gps.settings.raw_archive_dir / "2026-08-11.jsonl"


def _send(gps, client="owntracks", received=RECEIVED):
    if client == "traccar":
        from app.modules.gps import traccar_service
        return traccar_service.ingest("001", {
            "id": "001.synthetic-only", "timestamp": str(POINT["tst"]), "lat": "32", "lon": "112",
        }, received)
    return gps.ingest("001", POINT, "001", "phone", received)


@pytest.mark.parametrize("client", ["owntracks", "traccar"])
@pytest.mark.parametrize("repaired_by", ["duplicate", "restart"])
def test_archive_repairs_preserve_original_receipt_and_redaction(runtime, monkeypatch, client, repaired_by):
    dbmod, gps, path = runtime
    with monkeypatch.context() as fault:
        fault.setattr(gps, "_append_raw_archive", lambda *a: False)
        result = _send(gps, client)
        assert result["stored"] and not result["archive_ok"]
        assert gps.archive_status()["oldest_pending_at_utc"] == gps.iso_utc(RECEIVED)
        assert gps.reconcile_archives() == {"checked": 1, "recovered": 0, "pending": 1}
    assert not path.exists()
    if repaired_by == "duplicate":
        retry = _send(gps, client, RECEIVED + timedelta(days=2))
        assert retry["duplicate"] and retry["archive_ok"]
    else:
        importlib.reload(gps)
        assert gps.reconcile_archives() == {"checked": 1, "recovered": 1, "pending": 0}
    assert gps.reconcile_archives() == {"checked": 0, "recovered": 0, "pending": 0}
    with dbmod.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM gps_locations").fetchone()[0] == 1
    assert list(path.parent.glob("*.jsonl")) == [path]
    text = path.read_text(encoding="utf-8")
    assert "synthetic-only" not in text
    record = json.loads(text)
    assert gps.archive_identity(record) == ("001", result["event_uid"])
    assert record["server_received_at_utc"] == gps.iso_utc(RECEIVED)
    assert record["event_uid"] == result["event_uid"]


@pytest.mark.parametrize("legacy", [False, True])
def test_fsync_before_db_commit_does_not_duplicate_either_client(runtime, legacy):
    dbmod, gps, path = runtime
    for client in ("owntracks", "traccar"):
        _send(gps, client)
    if legacy:
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        for item in records:
            item.pop("event_uid")
        path.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")
    before = path.read_bytes()
    with dbmod.db() as conn:
        conn.execute("UPDATE raw_events SET archive_ok=0")
    assert gps.reconcile_archives(limit=1) == {"checked": 1, "recovered": 1, "pending": 1}
    assert gps.reconcile_archives(limit=None) == {"checked": 1, "recovered": 1, "pending": 0}
    assert before == path.read_bytes()


def test_torn_last_line_recovery_does_not_damage_previous_event(runtime):
    dbmod, gps, path = runtime
    _send(gps)
    first_line = path.read_bytes()
    _send(gps, "traccar")
    torn = b'{"participant_id":"001","event_'
    path.write_bytes(first_line + torn)
    with dbmod.db() as conn:
        conn.execute("UPDATE raw_events SET archive_ok=0 WHERE headers_device='traccar'")
    assert gps.reconcile_archives()["recovered"] == 1
    assert path.read_bytes().startswith(first_line)
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert len(rows) == 2 and rows[-1]["event_uid"].startswith("traccar:")
    assert next(path.parent.glob("*.partial")).read_bytes() == torn


def test_same_archive_id_with_different_payload_is_not_appended_or_acknowledged(runtime):
    dbmod, gps, path = runtime
    _send(gps)
    record = json.loads(path.read_bytes())
    record["payload"]["lat"] = 0
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    with dbmod.db() as conn:
        conn.execute("UPDATE raw_events SET archive_ok=0")
    assert gps.reconcile_archives() == {"checked": 1, "recovered": 0, "pending": 1}
    assert len(path.read_bytes().splitlines()) == 1
    assert gps.get_locations("001")[0]["lat"] == POINT["lat"]


def test_retry_after_failed_fsync_rechecks_durability(runtime, monkeypatch):
    _, gps, path = runtime
    from app.modules.gps import archive

    def unavailable(_fd):
        raise OSError("simulated fsync failure")

    with monkeypatch.context() as fault:
        fault.setattr(archive.os, "fsync", unavailable)
        assert not _send(gps)["archive_ok"]
        assert gps.reconcile_archives()["pending"] == 1
    assert gps.reconcile_archives()["recovered"] == 1
    assert len(path.read_bytes().splitlines()) == 1


def test_interleaved_repair_and_retries_share_one_event(runtime, monkeypatch):
    dbmod, gps, path = runtime
    with monkeypatch.context() as fault:
        fault.setattr(gps, "_append_raw_archive", lambda *a: False)
        _send(gps)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda n: _send(gps) if n % 2 else gps.reconcile_archives(), range(12)))
    assert gps.archive_status()["pending"] == 0
    assert len(path.read_bytes().splitlines()) == 1
    with dbmod.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0] == 1


def test_conflicting_device_event_id_retains_both_facts_once(runtime):
    dbmod, gps, path = runtime
    _send(gps)
    changed = dict(POINT, lat=33, tst=POINT["tst"] + 1)
    result = gps.ingest("001", changed, "001", "other-phone", RECEIVED)
    assert result["stored"] and result["ingest_issue"] == "event_uid_conflict"
    assert gps.ingest("001", changed, "001", "other-phone", RECEIVED)["duplicate"]
    assert gps.archive_status()["conflicts"] == 1
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert [r["payload"]["lat"] for r in rows] == [32, 33]
    assert len({gps.archive_identity(row) for row in rows}) == 2
    assert [r["lat"] for r in gps.get_locations("001")] == [32]
    with dbmod.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM raw_events WHERE owntracks_event_id='point'").fetchone()[0] == 2


def test_invalid_owntracks_is_archived_without_counting_toward_ready_or_coverage(runtime):
    dbmod, gps, path = runtime
    stamp = gps.iso_utc(RECEIVED)
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='scheduled',preparation_started_at_utc=?", (stamp,))
        conn.execute("""INSERT INTO lighting_files(upload_uid,participant_id,date_local,original_filename,stored_path,
                     file_size_bytes,sha256,uploaded_at_utc,parser_version,quality,is_test,records_total)
                     VALUES('unit','001','2026-08-11','test.csv','unit',1,'unit',?,'unit','insufficient',1,1)""",
                     (stamp,))
    cases = [("lat", "invalid"), ("lon", -181), ("lat", True), ("acc", "N/A"),
             ("acc", -1), ("lat", "NaN"), ("tst", "inf"), ("lat", None)]
    for i, (key, value) in enumerate(cases):
        point = {**POINT, "_id": f"bad-{i}", key: value}
        result = gps.ingest("001", point, None, None, RECEIVED)
        assert result["ingest_issue"] == f"invalid_{key}"
        assert gps.ingest("001", point, None, None, RECEIVED)["duplicate"]
    assert gps.archive_status()["invalid"] == len(cases)
    assert len(path.read_bytes().splitlines()) == len(cases)
    with dbmod.db() as conn:
        assert conn.execute("SELECT status FROM study_subjects").fetchone()[0] == "scheduled"
        assert conn.execute("SELECT COUNT(*) FROM gps_locations").fetchone()[0] == 0
    assert gps.track_diagnostic("001", 1, now=RECEIVED)["points"] == []
    _send(gps)
    with dbmod.db() as conn:
        assert conn.execute("SELECT status FROM study_subjects").fetchone()[0] == "ready"
    assert gps.qc_summary("001")["location_count"] == 1


def test_historical_invalid_location_is_excluded_without_deleting_raw(runtime):
    dbmod, gps, _ = runtime
    _send(gps)
    with dbmod.db() as conn:
        conn.execute("UPDATE gps_locations SET accuracy_m='N/A'")
    assert gps.qc_summary("001")["location_count"] == 0
    assert gps.track_diagnostic("001", 1, now=RECEIVED)["points"] == []
    assert gps.daily_acquisition_summary(
        "001", gps.iso_utc(RECEIVED), gps.iso_utc(RECEIVED + timedelta(hours=1))
    )["point_count"] == 0
    with dbmod.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0] == 1


def test_revoked_in_flight_request_cannot_commit(runtime):
    dbmod, gps, path = runtime
    with dbmod.db() as conn:
        conn.execute("UPDATE participants SET is_active=0")
    with pytest.raises(PermissionError):
        gps.ingest("001", POINT, "001", "phone", RECEIVED, auth_version="h")
    with dbmod.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0] == 0
    assert not path.exists()


def test_cached_coverage_reuses_connection_and_invalidates_on_backfill_edit_delete(runtime):
    dbmod, gps, _ = runtime
    start = RECEIVED - timedelta(minutes=30)  # Local midnight.
    end = start + timedelta(days=1)

    def summary(conn=None):
        return gps.daily_acquisition_summary("001", gps.iso_utc(start), gps.iso_utc(end), conn=conn)

    assert summary()["point_count"] == 0
    _send(gps, received=RECEIVED + timedelta(days=1))
    with dbmod.db() as conn:
        statements = []
        conn.set_trace_callback(statements.append)
        assert summary(conn)["point_count"] == 1
        assert summary(conn)["point_count"] == 1
        assert sum("FROM gps_usable_locations" in sql for sql in statements) == 1
        assert not conn.in_transaction and conn.total_changes == 0
    # The local day intersects two UTC dates. Late data on either date must
    # invalidate the cached result immediately, regardless of receipt time.
    late = dict(POINT, _id="late", tst=(end - timedelta(minutes=5)).timestamp())
    gps.ingest("001", late, None, None, RECEIVED + timedelta(days=2))
    assert summary()["point_count"] == 2
    with dbmod.db() as conn:
        conn.execute("UPDATE gps_locations SET recorded_at_utc=? WHERE raw_event_id=2", (gps.iso_utc(end),))
        assert summary(conn)["point_count"] == 1
        conn.rollback()
    assert summary()["point_count"] == 2
    with dbmod.db() as conn:
        conn.execute("UPDATE gps_locations SET recorded_at_utc=? WHERE raw_event_id=2", (gps.iso_utc(start),))
        assert summary(conn)["first_recorded_at_utc"] == gps.iso_utc(start)
        conn.execute("DELETE FROM gps_locations")
    assert summary()["point_count"] == 0


@pytest.mark.parametrize("legacy_id", [1.5, True])
def test_historical_scalar_ids_survive_archive_reconciliation_and_snapshot(runtime, legacy_id):
    from app.core.snapshot_checks import archive_limits, check_archives
    dbmod, gps, path = runtime
    payload = dict(POINT, _id=legacy_id)
    gps.ingest("001", payload, "001", "phone", RECEIVED)
    record = json.loads(path.read_bytes())
    assert record.pop("event_uid") == f"owntracks:{legacy_id}"
    legacy_bytes = json.dumps(record).encode() + b"\r\n"
    path.write_bytes(legacy_bytes)
    with dbmod.db() as conn:
        conn.execute("UPDATE raw_events SET archive_ok=0")
    assert gps.reconcile_archives()["recovered"] == 1
    assert gps.ingest("001", payload, "001", "phone", RECEIVED)["duplicate"]
    check_archives(gps.settings.db_path, path.parent, archive_limits(path.parent))
    assert path.read_bytes() == legacy_bytes


def test_snapshot_rejects_non_event_lines_even_in_test(runtime):
    from app.core.snapshot_checks import archive_limits, check_archives
    _, gps, path = runtime
    _send(gps)
    data = path.read_bytes()
    assert check_archives(gps.settings.db_path, path.parent, archive_limits(path.parent))[path.name]["lines"] == 1
    for malformed in (b"{}", b'{"x":1}', b'{"event_uid":"missing-payload"}'):
        path.write_bytes(malformed + b"\n" + data)
        with pytest.raises(ValueError, match="Invalid GPS archive record"):
            check_archives(gps.settings.db_path, path.parent, archive_limits(path.parent))


def test_teaching_points_survive_formal_start_without_contributing_to_daily_coverage(runtime):
    dbmod, gps, path = runtime
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='scheduled',preparation_started_at_utc=?",
                     (gps.iso_utc(RECEIVED),))
    _send(gps)
    with dbmod.db() as conn:
        assert dbmod.preparation_gps_received(conn, "001", gps.iso_utc(RECEIVED))
        conn.execute("UPDATE study_subjects SET status='ready'")
    _send(gps, "traccar")
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='running'")
    window = ("001", gps.iso_utc(RECEIVED), gps.iso_utc(RECEIVED + timedelta(hours=1)))
    assert gps.daily_acquisition_summary(*window)["point_count"] == 0
    assert _send(gps)["duplicate"]
    formal = dict(POINT, _id="formal", tst=POINT["tst"] + 10)
    gps.ingest("001", formal, "001", "phone", RECEIVED + timedelta(seconds=10))
    assert gps.daily_acquisition_summary(*window)["point_count"] == 1
    assert [r["is_teaching"] for r in gps.get_locations("001")] == [1, 1, 0]
    assert len(path.read_bytes().splitlines()) == 3
