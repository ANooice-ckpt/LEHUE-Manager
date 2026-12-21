import importlib
import json
from datetime import datetime, timedelta, timezone


def _reload(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STUDY_TIMEZONE", "Asia/Shanghai")
    monkeypatch.setenv("QC_GAP_WARNING_SECONDS", "300")
    monkeypatch.setenv("QC_POOR_ACCURACY_M", "50")
    monkeypatch.setenv("GPS_DAILY_MIN_POINTS", "5")
    monkeypatch.setenv("GPS_DAILY_EDGE_COVERAGE_HOURS", "2")
    monkeypatch.setenv("GPS_DAILY_MAX_GAP_SECONDS", str(7 * 3600))
    import app.core.config as config; importlib.reload(config)
    import app.core.db as dbmod; importlib.reload(dbmod)
    import app.modules.gps.service as gps; importlib.reload(gps)
    dbmod.init_db()
    return dbmod, gps


def test_track_diagnostic_scans_qc_and_downsamples(monkeypatch, tmp_path):
    dbmod, gps = _reload(monkeypatch, tmp_path)
    now = datetime(2026, 8, 11, 4, 0, tzinfo=timezone.utc)
    times = [now - timedelta(minutes=30) + timedelta(seconds=5 * i) for i in range(40)]
    times += [times[-1] + timedelta(seconds=600 + 5 * i) for i in range(1, 21)]
    with dbmod.db() as conn:
        conn.execute(
            "INSERT INTO participants(participant_id,secret_salt,secret_hash,created_at_utc) VALUES('001','salt','hash',?)",
            (gps.iso_utc(now),),
        )
        conn.execute(
            "INSERT INTO study_subjects(participant_id,status,created_at_utc,updated_at_utc) VALUES('001','running',?,?)",
            (gps.iso_utc(now), gps.iso_utc(now)),
        )
        for index, recorded in enumerate(times):
            cur = conn.execute(
                """INSERT INTO raw_events(participant_id,event_uid,message_type,recorded_at_utc,received_at_utc,raw_json)
                   VALUES(?,?,?,?,?,'{}')""",
                ("001", f"track-{index}", "location", gps.iso_utc(recorded), gps.iso_utc(recorded)),
            )
            conn.execute(
                """INSERT INTO gps_locations(raw_event_id,participant_id,recorded_at_utc,received_at_utc,lat,lon,accuracy_m)
                   VALUES(?,?,?,?,?,?,?)""",
                (cur.lastrowid, "001", gps.iso_utc(recorded), gps.iso_utc(recorded), 39.9 + index / 10000, 116.4, 80 if index % 2 else 10),
            )

    result = gps.track_diagnostic("001", 1, now=now)

    assert result["total_point_count"] == len(times)
    assert result["latest_recorded_at_utc"] == gps.iso_utc(times[-1])
    assert result["max_gap_seconds"] == 605.0
    assert result["poor_accuracy_percentage"] == 50.0
    assert len(result["points"]) < len(times)
    assert result["points"][0]["recorded_at_utc"] == gps.iso_utc(times[0])
    assert result["points"][-1]["recorded_at_utc"] == gps.iso_utc(times[-1])
    assert sum(bool(point["break_before"]) for point in result["points"]) == 1


def test_raw_archive_filename_uses_study_timezone_day(monkeypatch, tmp_path):
    _, gps = _reload(monkeypatch, tmp_path)
    received = datetime(2026, 8, 10, 16, 30, tzinfo=timezone.utc)

    assert gps._append_raw_archive({"server_received_at_utc": gps.iso_utc(received)}, received)

    archive = gps.settings.raw_archive_dir / "2026-08-11.jsonl"
    assert archive.is_file()
    assert "2026-08-10T16:30:00Z" in archive.read_text(encoding="utf-8")
    assert not (gps.settings.raw_archive_dir / "2026-08-10.jsonl").exists()


def test_auth_cache_skips_pbkdf2_and_reset_invalidates(monkeypatch, tmp_path):
    dbmod, gps = _reload(monkeypatch, tmp_path)
    import app.core.security as security

    salt, digest = security.hash_secret("old-password")
    with dbmod.db() as conn:
        conn.execute(
            "INSERT INTO participants(participant_id,secret_salt,secret_hash,created_at_utc) VALUES('001',?,?,?)",
            (salt, digest, gps.iso_utc(datetime.now(timezone.utc))),
        )
        conn.execute(
            "INSERT INTO study_subjects(participant_id,status,created_at_utc,updated_at_utc) VALUES('001','running','now','now')"
        )
    calls = 0
    original = gps.verify_secret

    def counted(secret, stored_salt, stored_hash):
        nonlocal calls
        calls += 1
        return original(secret, stored_salt, stored_hash)

    monkeypatch.setattr(gps, "verify_secret", counted)
    assert gps.authenticate_participant("001", "old-password")
    assert gps.authenticate_participant("001", "old-password")
    assert calls == 1

    new_salt, new_digest = security.hash_secret("new-password")
    with dbmod.db() as conn:
        conn.execute(
            "UPDATE participants SET secret_salt=?,secret_hash=? WHERE participant_id='001'",
            (new_salt, new_digest),
        )
    assert not gps.authenticate_participant("001", "old-password")
    assert gps.authenticate_participant("001", "new-password")
    assert calls == 3


def test_backfill_state_and_daily_acquisition_coverage(monkeypatch, tmp_path):
    dbmod, gps = _reload(monkeypatch, tmp_path)
    now = datetime(2026, 8, 11, 12, tzinfo=timezone.utc)
    backfill = gps.online_state(gps.iso_utc(now), gps.iso_utc(now - timedelta(hours=1)), now=now)
    assert backfill["status"] == "backfilling"
    assert backfill["delivery_delay_seconds"] == 3600
    assert gps.online_state(gps.iso_utc(now), gps.iso_utc(now - timedelta(seconds=20)), now=now)["status"] == "live"

    start = datetime(2026, 8, 10, tzinfo=timezone.utc)
    offsets = [0.5, 6, 12, 18, 23.5]
    with dbmod.db() as conn:
        conn.execute(
            "INSERT INTO participants(participant_id,secret_salt,secret_hash,created_at_utc) VALUES('001','s','h',?)",
            (gps.iso_utc(now),),
        )
        for index, hours in enumerate(offsets):
            recorded = start + timedelta(hours=hours)
            cur = conn.execute(
                "INSERT INTO raw_events(participant_id,event_uid,message_type,recorded_at_utc,received_at_utc,raw_json) VALUES(?,?,?,?,?,'{}')",
                ("001", f"coverage-{index}", "location", gps.iso_utc(recorded), gps.iso_utc(recorded)),
            )
            conn.execute(
                "INSERT INTO gps_locations(raw_event_id,participant_id,recorded_at_utc,received_at_utc,lat,lon) VALUES(?,?,?,?,0,0)",
                (cur.lastrowid, "001", gps.iso_utc(recorded), gps.iso_utc(recorded)),
            )
    summary = gps.daily_acquisition_summary("001", gps.iso_utc(start), gps.iso_utc(start + timedelta(days=1)))
    assert summary["complete"] is True
    assert summary["point_count"] == 5
    assert summary["max_gap_seconds"] <= 7 * 3600

    with dbmod.db() as conn:
        conn.execute("DELETE FROM gps_locations WHERE raw_event_id NOT IN (SELECT MIN(raw_event_id) FROM gps_locations)")
    sparse = gps.daily_acquisition_summary("001", gps.iso_utc(start), gps.iso_utc(start + timedelta(days=1)))
    assert sparse["complete"] is False
    assert "low_point_count" in sparse["issues"]
    assert "early_last_point" in sparse["issues"]


def test_delivery_delay_is_telemetry_and_latest_received_uses_received_time(monkeypatch, tmp_path):
    dbmod, gps = _reload(monkeypatch, tmp_path)
    recorded = datetime(2026, 8, 11, 1, tzinfo=timezone.utc)
    received = [recorded + timedelta(hours=4), recorded + timedelta(minutes=1)]
    with dbmod.db() as conn:
        conn.execute(
            "INSERT INTO participants(participant_id,secret_salt,secret_hash,created_at_utc) VALUES('001','s','h',?)",
            (gps.iso_utc(recorded),),
        )
        for index in range(2):
            point_time = recorded + timedelta(seconds=index * 10)
            cur = conn.execute(
                "INSERT INTO raw_events(participant_id,event_uid,message_type,recorded_at_utc,received_at_utc,raw_json) VALUES(?,?,?,?,?,'{}')",
                ("001", f"delay-{index}", "location", gps.iso_utc(point_time), gps.iso_utc(received[index])),
            )
            conn.execute(
                "INSERT INTO gps_locations(raw_event_id,participant_id,recorded_at_utc,received_at_utc,lat,lon,accuracy_m) VALUES(?,?,?,?,0,0,10)",
                (cur.lastrowid, "001", gps.iso_utc(point_time), gps.iso_utc(received[index])),
            )

    summary = gps.qc_summary("001", "2026-08-11")

    assert summary["status"] == "OK"
    assert summary["warnings"] == []
    assert summary["delayed_delivery_count"] == 1
    assert summary["max_delivery_delay_seconds"] == 4 * 3600
    assert summary["last_received_at_utc"] == gps.iso_utc(received[0])


def test_real_gap_and_accuracy_still_warn(monkeypatch, tmp_path):
    dbmod, gps = _reload(monkeypatch, tmp_path)
    start = datetime(2026, 8, 11, 1, tzinfo=timezone.utc)
    with dbmod.db() as conn:
        conn.execute(
            "INSERT INTO participants(participant_id,secret_salt,secret_hash,created_at_utc) VALUES('001','s','h',?)",
            (gps.iso_utc(start),),
        )
        for index, seconds in enumerate((0, 600)):
            point_time = start + timedelta(seconds=seconds)
            cur = conn.execute(
                "INSERT INTO raw_events(participant_id,event_uid,message_type,recorded_at_utc,received_at_utc,raw_json) VALUES(?,?,?,?,?,'{}')",
                ("001", f"quality-{index}", "location", gps.iso_utc(point_time), gps.iso_utc(point_time)),
            )
            conn.execute(
                "INSERT INTO gps_locations(raw_event_id,participant_id,recorded_at_utc,received_at_utc,lat,lon,accuracy_m) VALUES(?,?,?,?,0,0,80)",
                (cur.lastrowid, "001", gps.iso_utc(point_time), gps.iso_utc(point_time)),
            )

    summary = gps.qc_summary("001", "2026-08-11")

    assert summary["status"] == "WARNING"
    assert f"max_gap>{gps.settings.qc_gap_warning_seconds}s" in summary["warnings"]
    assert f"accuracy>{gps.settings.qc_poor_accuracy_m}m:2" in summary["warnings"]


def _gps_subject(dbmod):
    with dbmod.db() as conn:
        conn.execute("INSERT INTO participants(participant_id,secret_salt,secret_hash,created_at_utc) VALUES('001','s','h','now')")
        conn.execute("""INSERT INTO study_subjects(participant_id,status,start_date,final_end,created_at_utc,updated_at_utc)
                        VALUES('001','running','2026-08-11','2026-08-11','now','now')""")


def test_fractional_gps_times_at_midnight_and_closeout(monkeypatch, tmp_path):
    dbmod, gps = _reload(monkeypatch, tmp_path)
    _gps_subject(dbmod)
    midnight = datetime(2026, 8, 10, 16, tzinfo=timezone.utc)
    for ms in (999, 1, -1, 0, 1000):
        gps.ingest("001", {"_type": "location", "tst": midnight.timestamp() + ms / 1000,
                           "lat": 0, "lon": 0}, None, None)
    assert len(gps.get_locations("001", "2026-08-10")) == 1
    assert [r["recorded_at_utc"] for r in gps.get_locations("001", "2026-08-11")] == [
        gps.iso_utc(midnight + timedelta(milliseconds=ms)) for ms in (0, 1, 999, 1000)]
    summary = gps.daily_acquisition_summary("001", gps.iso_utc(midnight), gps.iso_utc(midnight + timedelta(seconds=1)))
    assert summary["point_count"] == 3 and summary["first_delay_seconds"] == 0
    narrow = gps.daily_acquisition_summary("001", gps.iso_utc(midnight + timedelta(milliseconds=1)),
                                           gps.iso_utc(midnight + timedelta(milliseconds=999)))
    assert narrow["point_count"] == 1
    track = gps.track_diagnostic("001", 1, now=midnight)
    assert track["total_point_count"] == 2 and track["latest_recorded_at_utc"] == gps.iso_utc(midnight)
    with dbmod.db() as conn:
        for us in (0, 500001):
            end = midnight + timedelta(seconds=12, microseconds=us)
            conn.execute("UPDATE study_subjects SET awaiting_final_morning=1,exposure_ended_at_utc=?",
                         (gps.iso_utc(end),))
            for offset in (-1, 0, 1, 12000, 12001, 12500, 12501):
                t = midnight + timedelta(milliseconds=offset)
                assert gps.accepts_recorded_time(conn, "001", t) == (midnight <= t < end)


def test_closeout_filters_individual_motion_samples_before_archive(monkeypatch, tmp_path):
    dbmod, gps = _reload(monkeypatch, tmp_path)
    _gps_subject(dbmod)
    start = datetime(2026, 8, 10, 16, tzinfo=timezone.utc)
    base = int(start.timestamp() * 1000)
    with dbmod.db() as conn:
        conn.execute("""UPDATE study_subjects SET awaiting_final_morning=1,
                        exposure_ended_at_utc='2026-08-10T16:00:12.500000Z'""")

    def step(offset):
        return {"received_at_ms": base + 14000, "received_elapsed_realtime_ns": 20_000_000_000,
                "elapsed_realtime_ns": (6000 + offset) * 1_000_000, "values": [1.0]}

    def batch(uid, offsets):
        first = base + offsets[0]
        return {"_type": "mobile_motion", "_id": uid, "tst": first / 1000,
                "mobile_event": {"kind": "motion", "event_id": uid, "observed_at_ms": first,
                                 "payload": {"sensor_type": "step_detector", "samples": [step(t) for t in offsets]}}}

    for name, times in (("start", [-1, 0]), ("end", [11500, 12500, 13500])):
        packet = batch(name, times)
        assert gps.ingest("001", packet, None, None, start)["stored"]
        assert gps.ingest("001", packet, None, None, start)["duplicate"]
        assert packet == batch(name, times)
    assert not gps.ingest("001", batch("outside", [12500, 14000]), None, None, start)["stored"]
    invalid = batch("missing", [1000])
    del invalid["mobile_event"]["payload"]["samples"][0]["received_elapsed_realtime_ns"]
    assert not gps.ingest("001", invalid, None, None, start)["stored"]
    with dbmod.db() as conn:
        rows = conn.execute("SELECT raw_json, recorded_at_utc FROM raw_events ORDER BY id").fetchall()
        assert conn.execute("SELECT COUNT(*) FROM gps_locations").fetchone()[0] == 0
    archived = (gps.settings.raw_archive_dir / "2026-08-11.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == len(archived) == 2
    for row, line, ms, excluded in zip(rows, archived, (0, 11500), (1, 2)):
        packet = json.loads(row["raw_json"])
        assert packet == json.loads(line)["payload"]
        assert packet["excluded_sample_count"] == excluded
        assert row["recorded_at_utc"] == gps.iso_utc(start + timedelta(milliseconds=ms))
        assert packet["tst"] == (base + ms) / 1000
        assert packet["mobile_event"]["observed_at_ms"] == base + ms
        assert packet["mobile_event"]["payload"]["samples"] == [step(ms)]
