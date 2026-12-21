"""Exercise the optional diary via real Portal routes and isolated study databases."""
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from test_freeze_p0 import EVENING, MORNING, _clock, _subject
from test_web_admin import _reload_stack


@pytest.fixture
def study(monkeypatch, tmp_path):
    monkeypatch.setenv("QUESTIONNAIRE_EVENING_CUTOFF_HOUR", "12")
    monkeypatch.setenv("STUDY_TIMEZONE", "Asia/Shanghai")
    monkeypatch.setenv("DAILY_QC_INTERVAL_SECONDS", "0")
    _, dbmod, _, _, admin, main = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.participant import service as portal
    _subject(dbmod)
    base = "/api/v1/portal/" + portal.generate_portal_token("001")
    with TestClient(main.app) as client:
        yield client, base, dbmod, portal, admin


def _form(client, base, day, key="evening"):
    answers = {"evening": EVENING, "morning": MORNING, "s2": {
        "routine_change": "usual", "special_events": "无", "location_or_schedule_change": "无",
        "burden": "upload", "report_preference": "no",
    }}[key]
    response = client.post(base + "/questionnaires/" + key, json={"answers": answers, "date_local": day})
    assert response.status_code == 200, response.text


def _body(day, mode="evening", **overrides):
    stamp = datetime.fromisoformat(day + "T22:00:00+08:00")
    if mode == "morning":
        stamp += timedelta(hours=10)
    return dict(date_local=day, mode=mode, version="activity_v1", confirmed=True, is_workday=True,
                client_started_at_utc=(stamp - timedelta(seconds=35)).isoformat(),
                client_submitted_at_utc=stamp.isoformat(), outings_status="added",
                segments=[dict(start=420, end=480, activity="vehicle"), dict(start=480, end=1080, activity="work")],
                short_outings=[dict(hour=12, minutes=15)]) | overrides


def test_hourly_preserves_mixed_minutes_gaps_unknown_and_midnight():
    from app.modules.participant.diary import ACTIVITIES, hourly
    segments = [dict(start=480, end=505, activity="work"), dict(start=505, end=540, activity="home"),
                dict(start=540, end=552, activity="unknown"), dict(start=720, end=770, activity="walk"),
                dict(start=1425, end=1455, activity="vehicle")]
    hours = hourly(date(2026, 9, 1), segments, [dict(hour=8, minutes=15), dict(hour=9, minutes=5)])
    assert len(hours) == 25 and hours[7]["unreported"] == 60
    assert (hours[8]["work"], hours[8]["home"], hours[8]["outdoor"]) == (19, 26, 15)
    assert (hours[9]["unknown"], hours[9]["short_outdoor"], hours[9]["unreported"]) == (12, 5, 43)
    assert hours[23]["vehicle"] == hours[24]["vehicle"] == 15
    assert (hours[24]["clock_date"], hours[24]["clock_hour"]) == ("2026-09-02", 0)
    assert all(sum(h[k] for k in ACTIVITIES) + h["unreported"] == 60 for h in hours)
    with pytest.raises(ValueError):
        hourly(date(2026, 9, 1), segments, [dict(hour=12, minutes=11)])


def test_evening_after_midnight_retries_and_conflicting_answers(study, monkeypatch):
    client, base, dbmod, portal, _ = study
    day = "2026-09-01"
    path = base + "/activity-diary"
    _clock(monkeypatch, portal, day + "T08:00")
    assert client.get(base).json()["activity_diaries"] == []
    _clock(monkeypatch, portal, day + "T23:58")
    body = _body(day, client_started_at_utc="2026-09-01T23:59:45+08:00",
                 client_submitted_at_utc="2026-09-02T00:01:00+08:00")
    assert client.post(path, json=body).status_code == 400
    _form(client, base, day)
    _clock(monkeypatch, portal, "2026-09-02T00:01")
    state = client.get(base).json()
    task, = state["activity_diaries"]
    assert task["available"] and task["mode"] == "evening" and task["date_local"] == day
    result = client.post(path, json=body).json()
    assert result["ok"] and not result["duplicate"]
    after = client.get(base).json()
    assert after["activity_diaries"][0]["completed"] and after["progress"] == state["progress"]
    assert after["questionnaire_receipts"] == state["questionnaire_receipts"]
    _clock(monkeypatch, portal, "2026-09-02T08:00")
    _form(client, base, day, "morning")
    assert not client.get(base).json()["activity_diaries"][0]["available"]
    replay = dict(body, segments=body["segments"][::-1], client_submitted_at_utc="2026-09-02T00:00:00Z")
    assert client.post(path, json=replay).json() == dict(result, duplicate=True)
    assert client.post(path, json=dict(body, segments=[])).status_code == 400
    with dbmod.db() as conn:
        row, = conn.execute("SELECT * FROM activity_diaries")
        assert (row["participant_id"], row["study_day"], row["mode"]) == ("001", 1, "evening")
        assert (row["date_local"], row["calendar_date_local"]) == (day, "2026-09-02")
        assert row["client_started_at_utc"] == "2026-09-01T15:59:45Z"
        assert row["client_submitted_at_utc"] == row["submitted_at_utc"] == "2026-09-01T16:01:00Z"


def test_workday_template_is_per_participant_and_copy_does_not_overwrite(study, monkeypatch):
    client, base, dbmod, portal, _ = study
    with dbmod.db() as conn:
        conn.execute("""INSERT INTO study_subjects(participant_id,status,start_date,end_date,created_at_utc,updated_at_utc)
                        VALUES('002','running','2026-09-01','2026-09-14','now','now')""")
    other = "/api/v1/portal/" + portal.generate_portal_token("002")
    # A participant can declare a weekday off and a weekend day as work.
    for day, owner, work, end in [("2026-09-02", base, True, 480), ("2026-09-03", base, True, 500),
                                  ("2026-09-04", base, False, 520), ("2026-09-05", other, True, 530)]:
        _clock(monkeypatch, portal, day + "T22:00")
        _form(client, owner, day)
        body = _body(day, is_workday=work, segments=[dict(start=420, end=end, activity="home")])
        assert client.post(owner + "/activity-diary", json=body).status_code == 200
    day = "2026-09-07"
    _clock(monkeypatch, portal, day + "T22:00")
    assert client.get(base).json()["activity_diaries"][0]["template"] is None
    _form(client, base, day)
    task, = client.get(base).json()["activity_diaries"]
    template = task["template"]
    assert template["date_local"] == "2026-09-03" and template["segments"][0]["end"] == 500
    assert template["short_outings"] == [] and template["outings_status"] == "unreported"
    assert template["vehicle_suggestions"] == []
    url = base + "/activity-diary"
    for wrong in ("2026-09-02", "2026-09-04", "2026-09-05", day):
        assert client.post(url, json=_body(day, template_date=wrong)).status_code == 400
    assert client.post(url, json=_body(day, template_date=template["date_local"])).status_code == 200
    with dbmod.db() as conn:
        from app.modules.participant.diary import serialize
        rows = {r["date_local"]: serialize(r) for r in conn.execute("SELECT * FROM activity_diaries WHERE participant_id='001'")}
        assert rows[day]["template_date"] == "2026-09-03" and rows[day]["segments"][0]["end"] == 480
        assert rows["2026-09-03"]["segments"] == template["segments"]


def test_invalid_and_revoked_requests_do_not_create_diaries(study, monkeypatch):
    client, base, dbmod, portal, _ = study
    day = "2026-09-04"
    _clock(monkeypatch, portal, day + "T22:00")
    _form(client, base, day)
    url = base + "/activity-diary"
    assert client.post(url, content=b"{").status_code == 400
    for override in [
        dict(date_local="2026-09-03"), dict(date_local="2026-09-05"), dict(date_local="2026-08-31"),
        dict(date_local="20260904"), dict(mode="morning"), dict(version="v0"), dict(confirmed=False),
        dict(is_workday=1), dict(client_started_at_utc=""), dict(client_submitted_at_utc="2026-09-04T22:00"),
        dict(segments=[dict(start=True, end=60, activity="home")]),
        dict(segments=[dict(start=23, end=23, activity="home")]),
        dict(segments=[dict(start=0, end=2161, activity="work")]),
        dict(segments=[dict(start=0, end=50, activity="other")]),
        dict(segments=[dict(start=10, end=31, activity="work"), dict(start=30, end=40, activity="home")]),
        dict(short_outings=[dict(hour=36, minutes=5)]), dict(short_outings=[dict(hour=3, minutes=61)]),
        dict(short_outings=[dict(hour=6, minutes=10)] * 2), dict(outings_status="none"),
        dict(segments=[dict(start=720, end=770, activity="outdoor")]),
    ]:
        assert client.post(url, json=_body(day, **override)).status_code == 400, override
    portal.generate_portal_token("001")
    assert client.post(url, json=_body(day)).status_code == 404
    with dbmod.db() as conn:
        assert not conn.execute("SELECT 1 FROM activity_diaries").fetchone()


def test_v2_templates_separate_confirmable_rides_and_never_carry_outdoor(study, monkeypatch):
    client, base, _, portal, _ = study
    day = "2026-09-01"
    _clock(monkeypatch, portal, day + "T22:00")
    _form(client, base, day)
    prev = _body(day, version="activity_v2", outdoor_status="reported", vehicle_status="reported")
    prev["segments"].append(dict(start=1080, end=1110, activity="walk"))
    url = base + "/activity-diary"
    assert client.post(url, json=prev).status_code == 200
    day = "2026-09-02"
    _clock(monkeypatch, portal, day + "T22:00")
    _form(client, base, day)
    task, = client.get(base).json()["activity_diaries"]
    assert task["version"] == "activity_v2"
    assert task["template"] == dict(date_local=prev["date_local"], segments=prev["segments"][1:2],
                                    short_outings=[], outings_status="unreported",
                                    vehicle_suggestions=prev["segments"][:1])
    blank = _body(day, version=task["version"], segments=[], short_outings=[], outings_status="none",
                  vehicle_status="none", outdoor_status="none")
    assert client.post(url, json=blank).is_success
    assert client.post(url, json=blank).json()["duplicate"]
    assert client.post(url, json=dict(blank, vehicle_status="unknown")).status_code == 400
    day = "2026-09-03"
    _clock(monkeypatch, portal, day + "T22:00")
    _form(client, base, day)
    assert client.get(base).json()["activity_diaries"][0]["template"] is None


@pytest.mark.parametrize("vehicle,outdoor", [
    ("none","none"), ("unknown","unknown"), ("unknown","unreported"),
    ("unreported","none"), ("none","unreported"), ("reported","unknown"),
    ("unreported","reported")
])
def test_v2_status_fields_and_missing_hours(study, monkeypatch, vehicle, outdoor):
    client, base, dbmod, portal, _ = study
    day = "2026-09-04"
    _clock(monkeypatch, portal, day + "T22:00")
    _form(client, base, day)
    segments = [dict(start=540,end=600,activity="vehicle")] if vehicle=="reported" else []
    outings = [dict(hour=12,minutes=10)] if outdoor=="reported" else []
    body = _body(day, version="activity_v2", segments=segments, short_outings=outings,
                 vehicle_status=vehicle, outdoor_status=outdoor,
                 outings_status="added" if outings else outdoor)
    path = base + "/activity-diary"
    assert client.post(path, json=body).status_code == 200
    with dbmod.db() as conn:
        from app.modules.participant.diary import serialize
        row = serialize(conn.execute("SELECT * FROM activity_diaries").fetchone())
        assert (row["vehicle_status"], row["outdoor_status"]) == (vehicle, outdoor)
        assert len(row["hours"]) == 24 and row["hours"][0]["unreported"] == 60
        assert row["hours"][9]["vehicle"] == (60 if segments else 0)
        assert row["hours"][12]["outdoor"] == (10 if outings else 0)


def test_v2_reject_contradictory_and_empty_responses(study, monkeypatch):
    client, base, _, portal, _ = study
    day = "2026-09-04"
    _clock(monkeypatch, portal, day + "T22:00")
    _form(client, base, day)
    body = _body(day, version="activity_v2", segments=[], short_outings=[], outings_status="unreported")
    for change in [
        {}, dict(vehicle_status="reported"), dict(outdoor_status="yes"),
        dict(vehicle_status="unknown",segments=[dict(start=0,end=30,activity="vehicle")]),
        dict(outdoor_status="none",segments=[dict(start=0,end=30,activity="walk")]),
        dict(outdoor_status="unknown",short_outings=[dict(hour=10,minutes=10)],outings_status="added"),
        dict(outdoor_status="none",outings_status="unknown"),
    ]:
        assert client.post(base + "/activity-diary", json=body | change).status_code == 400, change


def test_cached_v1_page_receiving_new_task_preserves_its_explicit_outdoor_answer(study, monkeypatch):
    client, base, dbmod, portal, _ = study
    day = "2026-09-04"
    _clock(monkeypatch, portal, day + "T22:00")
    _form(client, base, day)
    task, = client.get(base).json()["activity_diaries"]
    body = _body(day, version=task["version"], segments=[], short_outings=[], outings_status="none")
    assert client.post(base + "/activity-diary", json=body).is_success
    with dbmod.db() as conn:
        row = conn.execute("SELECT * FROM activity_diaries").fetchone()
        assert (row["outdoor_status"], row["vehicle_status"]) == ("none", "unreported")


@pytest.mark.parametrize("submit", [True, False])
def test_final_morning_and_closeout_with_or_without_diary(study, monkeypatch, submit):
    from app.modules.acquisition_qc import service as qc
    from app.modules.light import service as light

    client, base, dbmod, portal, admin = study
    day = "2026-09-14"
    url = base + "/activity-diary"
    _clock(monkeypatch, portal, day + "T22:00")
    _clock(monkeypatch, admin, day + "T22:00")
    _form(client, base, day)
    admin.end_exposure("001", {}, "pi")
    _clock(monkeypatch, portal, "2026-09-15T08:00")
    body = _body(day, "morning", segments=[])
    assert client.post(url, json=body).status_code == 400
    _form(client, base, day, "morning")
    task, = client.get(base).json()["activity_diaries"]
    assert task["mode"] == "morning" and task["date_local"] == day and task["available"]
    assert client.post(url, json=_body(day)).status_code == 400
    if submit:
        assert client.post(url, json=body).status_code == 200
    _form(client, base, day, "s2")
    light.store_upload("001", day, "last.csv", b"Photopic Lux,Melanopic,Is Saturate\n" + b"100,80,No\n" * 7200, "pi")
    _clock(monkeypatch, portal, "2026-09-15T12:00")
    assert client.get(base).json()["activity_diaries"] == []
    if not submit:
        assert client.post(url, json=body).status_code == 400
    _clock(monkeypatch, qc, "2026-09-15T20:00")
    monkeypatch.setattr(qc.gps_service, "daily_acquisition_summary", lambda *a, **kw: dict(
        complete=True, point_count=7200, first_recorded_at_utc="", last_recorded_at_utc="", max_gap_seconds=10, issues=[]))
    final = admin.daily_qc(True, "pi")["rows"][-1]
    assert final["date_local"] == day and final["status"] == "ok" and not final["issues"]
    assert admin.complete_subject("001", {}, "pi")["status"] == "completed"
    assert client.post(url, json=body).status_code == 400
    with dbmod.db() as conn:
        assert conn.execute("SELECT valid_days FROM study_subjects").fetchone()[0] == 1
        rows = conn.execute("SELECT date_local,study_day,mode FROM activity_diaries").fetchall()
        assert [tuple(r) for r in rows] == ([(day, 14, "morning")] if submit else [])
