"""Production logic with isolated synthetic study data only."""
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from test_web_admin import _reload_stack


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.setenv("GPS_DAILY_MIN_POINTS", "20")
    monkeypatch.setenv("GPS_DAILY_EDGE_COVERAGE_HOURS", "3")
    monkeypatch.setenv("GPS_DAILY_MAX_GAP_SECONDS", "7200")
    monkeypatch.setenv("STUDY_TIMEZONE", "Asia/Shanghai")
    monkeypatch.setenv("QC_DAY_CLOSE_HOUR", "18")
    _, dbm, _, users, admin, main = _reload_stack(monkeypatch, str(tmp_path))
    day = (date.fromisoformat(admin.local_today()) - timedelta(days=3)).isoformat()
    with dbm.db() as conn:
        conn.execute("""INSERT INTO study_subjects(participant_id,status,created_at_utc,updated_at_utc)
                        VALUES('001','scheduled','now','now')""")
    admin.upsert_device({"pack_id": "D01", "light_serial": "L1"}, "pi")
    admin.prepare_subject("001", {"pack_id": "D01"}, "pi", "http://localhost")
    with dbm.db() as conn:
        conn.execute("UPDATE study_subjects SET status='ready'")
    admin.start_subject("001", {"pack_id": "D01", "start_date": day, "end_date": day}, "pi", "http://localhost")
    for name in ("pi", "ra"):
        users.create_admin_user(name, "synthetic-password-01", role=name)
    return day, dbm, admin, main


def login(client, who):
    result = client.post("/api/v1/web/login", json={"username": who, "password": "synthetic-password-01"})
    return {"X-CSRF-Token": result.json()["csrf_token"]}


def mark_form(dbm, day, key):
    with dbm.db() as conn:
        conn.execute("""INSERT INTO questionnaire_responses
                        (participant_id,date_local,form_key,answers_json,submitted_at_utc)
                        VALUES('001',?,?,'{}','now')""", (day, key))


def test_recurrence_reopens_only_automatically_resolved_issues(run):
    from app.modules.acquisition_qc import service as qc
    from app.modules.light import service as light
    day, dbm, admin, _ = run
    raw = b"Photopic Lux,Melanopic,Is Saturate\n100,80,No\n"
    upload = light.store_upload("001", day, "measurements.csv", raw, "pi")
    qc.run_daily_qc("pi")
    uid = f"acq_001_{day}_insufficient_light"
    archived = f"acq_001_{day}_missing_morning"
    admin.update_incident_status(archived, "closed", "pi")
    hold = admin.add_incident({"participant_id":"001", "date_local":day, "hold_contact":True,
                               "summary":"keep paused"}, "pi")
    with dbm.db() as conn:
        conn.execute("UPDATE lighting_files SET quality='valid' WHERE upload_uid=?", (upload['upload_uid'],))
    qc.run_daily_qc("system")
    dbm.init_db()
    with dbm.db() as conn:
        assert tuple(conn.execute("SELECT status,auto_resolved FROM incidents WHERE incident_uid=?",
                                  (uid,)).fetchone()) == ("closed", 1)
    light.rerun_qc(upload["upload_uid"])
    for _ in range(2):
        results = qc.run_daily_qc("system")
        assert not results["rows"][0]["contact_types"] and results["rows"][0]["contact_held"]
    with dbm.db() as conn:
        statuses = dict(conn.execute("SELECT incident_uid,status FROM incidents"))
        assert statuses[archived] == "closed" and statuses[uid] == statuses[hold] == "open"
        assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='incident.recurred'").fetchone()[0] == 1
    admin.update_incident_status(hold, "closed", "pi")
    assert qc.daily_qc_rows()[0]["contact_types"] == ["missing_evening"]


def test_live_preview_rechecks_archive_submission_claim_and_study_hold(run):
    day, dbm, admin, main = run
    endpoint = "/api/v1/web/subjects/001"
    url = f"{endpoint}/qc-contact?incidents_only=true&date_local={day}"
    admin.add_incident({"participant_id":"001", "date_local":day, "incident_type":"missing_light",
                        "summary":"private lab notes"}, "pi")
    admin.daily_qc(True, "pi")
    group = admin.list_incidents()[0]
    assert "private" not in group["contact_text"] and "光谱原件" in group["contact_text"]
    assert f"{date.fromisoformat(day) + timedelta(days=1)} 晨间" in group["contact_text"]
    with TestClient(main.app) as client:
        assert client.get(url).status_code == 401
        headers = login(client, "ra")
        assert not client.get(url + "&with_link=1").json()["portal_url"]
        preview = client.get(url).json()
        assert preview["contact_text"] == group["contact_text"] and not preview["portal_url"]
        claim = {"date_local":day, "status":"claimed", "previous_id":0}
        assert client.post(endpoint + "/followup", json=claim, headers=headers).is_success
        assert client.get(url + "&with_link=1").json()["portal_url"]
        login(client, "pi")
        assert client.get(url).json()["blocked"]
        login(client, "ra")
        mark_form(dbm, day, "morning")
        fresh = client.get(url).json()
        assert "晨间" not in fresh["contact_text"] and "睡前" in fresh["contact_text"]
        for kind in ("missing_evening", "missing_light"):
            admin.update_incident_status(f"acq_001_{day}_{kind}", "closed", "pi")
        assert not client.get(url).json()["contact_text"]
        admin.update_incident_status(f"acq_001_{day}_missing_light", "open", "pi")
        assert client.get(url).json()["contact_text"]
        admin.add_incident({"participant_id":"001", "hold_contact":True, "summary":"paused"}, "pi")
        actual = client.get(url + "&with_link=1").json()
        assert not actual["contact_text"] and not actual["portal_url"] and not actual["recent"]


@pytest.mark.parametrize("interval, expected", [(5, 3600), (10, 7200)])
def test_cadence_and_hourly_drill_down_do_not_change_eligibility(run, interval, expected):
    from app.modules.light import service as light
    from app.modules.acquisition_qc import service as qc
    day, dbm, _, main = run
    first = datetime.fromisoformat(day + "T08:00:00")
    lines = ["Time,Photopic Lux,Melanopic,Is Saturate" + "".join(f",{n} nm" for n in range(400,416))]
    lines.extend(f"{first+timedelta(seconds=interval*i)},100,80,No" + ",0.001"*16 for i in range(7200))
    result = light.store_upload("001", day, "private.csv", "\n".join(lines).encode(), "pi")
    assert result["valid_pct"] == 100 and light.is_eligible(result)
    row = qc.daily_qc_rows(participant_id="001", date_local=day, active_only=True)[0]
    assert row["light_spectrum_bins"] == expected and row["light_interval_seconds"] == interval
    assert bool(row["light_warning"]) == (interval == 5)
    assert not any("light" in issue["type"] for issue in row["issues"])
    assert row["light_gap_seconds"] == 0
    url = f"/api/v1/web/lighting/{result['upload_uid']}/hours"
    with TestClient(main.app) as client:
        assert client.get(url).status_code == 401
        login(client, "ra")
        response = client.get(url)
        assert response.status_code == 200 and "private.csv" not in response.text
        details = response.json()
        assert details["hourly_status"] == "available"
        assert sum(h["spectrum_bins"] for h in details["hours"]) == expected
        assert len(details["hours"]) == (24 if interval == 5 else 28)
        with dbm.db() as conn:
            conn.execute("DELETE FROM lighting_hourly_qc")
        assert client.get(url).json()["hourly_status"] == "legacy"
        assert qc.daily_qc_rows()[0]["light_spectrum_bins"] is None
        with dbm.db() as conn:
            conn.execute("UPDATE study_subjects SET status='withdrawn'")
        assert client.get(url).status_code == 404


def test_last_day_partial_is_not_a_contact_item_but_real_gaps_still_surface(run):
    from app.modules.acquisition_qc import service as qc
    day, dbm, _, _ = run
    start = datetime.fromisoformat(day + "T00:00:00+08:00").astimezone(timezone.utc)
    stamp = lambda m: (start + timedelta(minutes=m)).isoformat().replace("+00:00","Z")
    with dbm.db() as conn:
        conn.execute("UPDATE study_subjects SET awaiting_final_morning=1,final_end=?,exposure_ended_at_utc=?",
                     (day, stamp(17*60)))
        for i in range(0, 17*60, 10):
            event = conn.execute("""INSERT INTO raw_events(participant_id,event_uid,message_type,received_at_utc,raw_json)
                                    VALUES('001',?,'location',?,'{}')""", (stamp(i),stamp(i)))
            conn.execute("""INSERT INTO gps_locations(raw_event_id,participant_id,recorded_at_utc,received_at_utc,lat,lon)
                            VALUES(?,'001',?,?,39.9,116.4)""", (event.lastrowid, stamp(i),stamp(i)))
    row = qc.run_daily_qc("pi")["rows"][0]
    assert row["gps_boundary"] == "last_day_partial" and not row["gps"]
    assert "last_day_partial" not in row["contact_types"]
    with dbm.db() as conn:
        assert not conn.execute("SELECT 1 FROM incidents WHERE incident_type='last_day_partial'").fetchone()
        conn.execute("DELETE FROM gps_locations WHERE recorded_at_utc>?", (stamp(13*60),))
    changed = qc.run_daily_qc("pi")["rows"][0]
    assert not changed["gps_boundary"]
    assert "insufficient_gps" in [i["type"] for i in changed["issues"]]


def test_target_and_pending_cutoff_use_one_snapshot(run):
    from app.modules.acquisition_qc import service as qc
    day, dbm, _, _ = run
    before = datetime.fromisoformat(day + "T10:00:00+08:00") + timedelta(days=1)
    with dbm.db() as conn:
        conn.execute("BEGIN")
        row = qc.daily_qc_rows(conn=conn, now_local=before, participant_id="001", date_local=day)[0]
        assert row["status"] == "pending" and not row["contact_types"]
        assert row["waking_date"] == before.date().isoformat()
        assert qc.daily_qc_rows(conn=conn, participant_id="002") == []
        row = qc.daily_qc_rows(conn=conn, now_local=before.replace(hour=18))[0]
        assert row["status"] == "missing" and "missing_morning" in row["contact_types"]
        conn.execute("UPDATE study_subjects SET status='completed'")
        assert not qc.daily_qc_rows(conn=conn, active_only=True)
        assert not qc.daily_qc_rows(conn=conn)[0]["contact_text"]
        assert conn.in_transaction
