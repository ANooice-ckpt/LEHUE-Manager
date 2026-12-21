"""Operator and participant mistakes with isolated TEST storage and credentials."""
from datetime import date, timedelta
import sqlite3

import pytest

from test_web_admin import _reload_stack


@pytest.fixture
def study(tmp_path, monkeypatch):
    _, database, _, _, admin, main = _reload_stack(monkeypatch, str(tmp_path))
    today = date.fromisoformat(admin.local_today())
    with database.db() as conn:
        conn.execute("""INSERT INTO study_subjects(participant_id,status,created_at_utc,updated_at_utc)
                        VALUES('001','scheduled','now','now')""")
    admin.upsert_device({"pack_id": "D01", "light_serial": "L1"}, "pi")
    return database, admin, main, today


def _begin(study, stage):
    database, admin, _, today = study
    if stage == "scheduled":
        return {}
    card = admin.prepare_subject("001", {"pack_id": "D01"}, "pi", "http://localhost")
    if stage == "preparing":
        return card
    with database.db() as conn:
        conn.execute("UPDATE study_subjects SET status='ready'")
    if stage == "ready":
        return card
    admin.start_subject("001", {
        "pack_id": "D01", "start_date": (today-timedelta(days=3)).isoformat(),
        "end_date": today.isoformat(),
    }, "pi", "http://localhost")
    if stage == "closing":
        admin.end_exposure("001", {}, "pi")
    return card


@pytest.mark.parametrize("stage", ["scheduled", "preparing", "ready", "running", "closing"])
def test_immediate_withdrawal_keeps_custody_and_never_reactivates(study, stage):
    from app.modules.participant import service as portal
    from app.modules.gps import service as gps
    database, admin, _, today = study
    card = _begin(study, stage)
    before = admin.list_subjects()[0]
    with pytest.raises(ValueError, match="编号"):
        admin.withdraw_subject("001", {"confirm_participant_id":"002"}, "pi")
    assert admin.list_subjects()[0]["status"] == before["status"]
    body = {"confirm_participant_id":"001", "expected_revision":before["revision"]}
    assert admin.withdraw_subject("001", body, "pi")["status"] == "withdrawn"
    assert admin.withdraw_subject("001", body, "ra")["duplicate"]
    after = admin.list_subjects()[0]
    assert after["withdrawn_by"] == "pi" and after["withdrawn_at_utc"]
    assert after["status"] == "withdrawn" and not after["portal_enabled"] and not after["awaiting_final_morning"]
    assert after["final_end"] == before["final_end"]
    assert not admin.contact_link("001","pi")
    with database.db() as conn:
        assert not conn.execute("SELECT 1 FROM participants WHERE is_active=1").fetchone()
        assert not conn.execute("SELECT 1 FROM device_assignments WHERE effective_to_utc=''").fetchone()
        assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='participant.withdraw'").fetchone()[0] == 1
    for action in (admin.create_portal_link, admin.create_or_rotate_gps_credential, admin.reveal_credentials):
        with pytest.raises(ValueError):
            action("001","pi")
    if card:
        assert not gps.authenticate_participant("001", card["gps_password"])
        token = card["portal_url"].split("/p/")[1]
        with pytest.raises(LookupError):
            portal.portal_state(token)
        assert admin.list_devices()[0]["status"] == "returning"
        admin.update_device_flow("D01", "confirm-returned", "ra")
        assert admin.list_subjects()[0]["logistics_status"] == "returned"
    else:
        assert admin.list_devices()[0]["status"] == "available"


def test_stop_during_upload_retires_pending_but_keeps_manual_records_and_answers(study):
    from app.modules.light import service as light
    database, admin, _, today = study
    _begin(study, "running")
    with database.db() as conn:
        row = light._reserve(conn, "001", today.isoformat(), "file.csv", 500, "abc", False, "oss", "portal")
        conn.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,study_day,form_key,answers_json,submitted_at_utc)
                        VALUES('001',?,2,'morning','{}','now')""", ((today-timedelta(days=2)).isoformat(),))
    admin.add_incident({"participant_id":"001","summary":"核对设备回收"}, "pi")
    admin.daily_qc(True, "pi")
    admin.withdraw_subject("001", {"confirm_participant_id":"001"}, "pi")
    admin.daily_qc(True, "pi")
    with database.db() as conn:
        saved = conn.execute("SELECT * FROM lighting_files").fetchone()
        assert saved["upload_status"] == "abandoned" and saved["object_key"] == row["object_key"]
        assert conn.execute("SELECT COUNT(*) FROM questionnaire_responses").fetchone()[0] == 1
        assert [r[0] for r in conn.execute("SELECT summary FROM incidents WHERE status='open'")] == ["核对设备回收"]
    assert not any(g["contact_allowed"] for g in admin.list_incidents())


def test_stale_cancel_cannot_kill_a_new_round_or_overwrite_notes(study):
    _, admin, _, _ = study
    _begin(study, "preparing")
    revision = admin.list_subjects()[0]["revision"]
    stale = {"expected_revision":revision, "reason":"change of plan", "device_sent":False}
    admin.cancel_preparation("001", stale, "pi")
    admin.prepare_subject("001", {"pack_id":"D01"}, "pi", "http://localhost")
    with pytest.raises(ValueError, match="变更"):
        admin.cancel_preparation("001", stale, "ra")
    latest = admin.list_subjects()[0]["revision"]
    admin.update_subject("001", {"expected_revision":latest, "notes":"first"}, "pi")
    with pytest.raises(ValueError, match="变更"):
        admin.update_subject("001", {"expected_revision":latest, "notes":"second"}, "ra")
    assert admin.list_subjects()[0]["notes"] == "first"


def test_hold_scopes_never_change_qc_and_group_action_is_atomic(study):
    _, admin, _, today = study
    _begin(study, "running")
    day = (today-timedelta(days=3)).isoformat()
    other = (today-timedelta(days=2)).isoformat()
    before = admin.daily_qc(True,"pi")
    row = {"participant_id":"001","date_local":day,"summary":"换机当天","hold_contact":True}
    uid = admin.add_incident(row, "pi")
    assert admin.add_incident(row, "pi") == uid
    assert not admin.contact_link("001","pi",day)
    assert admin.contact_link("001","pi",other)
    assert not admin.contact_link("001","pi")
    after = admin.daily_qc(True,"pi")
    assert after["summary"] == before["summary"]
    assert after["rows"][0]["contact_held"] and not after["rows"][0]["contact_allowed"]
    assert not after["rows"][1]["contact_held"]
    assert uid in [r["incident_uid"] for group in admin.list_incidents() for r in group["issues"]]
    with pytest.raises(ValueError):
        admin.update_incident_group([uid,"absent"], "closed", "pi")
    assert not admin.contact_link("001","pi",day)
    admin.update_incident_group([uid], "closed", "pi")
    assert admin.contact_link("001","pi",day)
    all_days = admin.add_incident({**row,"date_local":""}, "pi")
    assert not admin.contact_link("001","pi",other)
    admin.update_incident_status(all_days, "closed", "pi")
    assert admin.contact_link("001","pi",other)


def test_audit_failure_rolls_back_withdrawal(study):
    database, admin, _, _ = study
    _begin(study, "running")
    with database.db() as conn:
        conn.execute("""CREATE TRIGGER simulate_error BEFORE INSERT ON audit_log
                        WHEN NEW.action='participant.withdraw' BEGIN SELECT RAISE(ABORT,'simulated'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        admin.withdraw_subject("001", {"confirm_participant_id":"001"}, "pi")
    assert admin.list_subjects()[0]["status"] == "running"
    assert admin.list_devices()[0]["status"] == "in_use"
    assert admin.contact_link("001","pi")


def test_replacement_then_withdrawal_requires_both_returns_in_either_order(study):
    _, admin, _, today = study
    _begin(study, "running")
    admin.upsert_device({"pack_id":"D02","light_serial":"L2"}, "ra")
    admin.replace_subject_device("001", {"pack_id":"D02","effective_date":today.isoformat()}, "ra")
    admin.withdraw_subject("001", {"confirm_participant_id":"001"}, "pi")
    assert admin.list_subjects()[0]["pending_return_packs"] == ["D01","D02"]
    admin.update_device_flow("D02","confirm-returned","pi")
    assert admin.list_subjects()[0]["logistics_status"] == "returning"
    assert admin.list_subjects()[0]["pending_return_packs"] == ["D01"]
    admin.update_device_flow("D02","make-available","ra")
    admin.update_device_flow("D01","confirm-returned","pi")
    assert admin.list_subjects()[0]["logistics_status"] == "returned"
    assert not admin.list_subjects()[0]["pending_return_packs"]


def test_early_end_warns_before_excluding_later_facts(study):
    from app.modules.light import service as light
    from app.modules.study.closeout import LaterRecords
    database, admin, _, today = study
    _begin(study,"running")
    former = (today - timedelta(days=2)).isoformat()
    with database.db() as conn:
        light._reserve(conn, "001", today.isoformat(), "old.csv", 100, "bbb", False, "oss", "portal")
        conn.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,study_day,form_key,answers_json,submitted_at_utc)
                        VALUES('001',?,3,'evening','{}','now')""", ((today-timedelta(days=1)).isoformat(),))
    request = {"final_end":former, "reason":"停测"}
    for ack in (None, True, today.isoformat()):
        with pytest.raises(LaterRecords, match="问卷、光谱"):
            admin.end_exposure("001",{**request,"confirm_excluded_after":ack},"pi",early=True)
    assert not admin.list_subjects()[0]["awaiting_final_morning"]
    admin.end_exposure("001",{**request,"confirm_excluded_after":former},"pi",early=True)
    with database.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM questionnaire_responses").fetchone()[0] == 1
        assert conn.execute("SELECT upload_status FROM lighting_files").fetchone()[0] == "abandoned"
    assert not admin.contact_link("001","pi",today.isoformat())
    assert admin.contact_link("001","pi",former)


def test_real_http_stop_rejects_stale_links_and_repeated_requests_are_safe(study):
    from fastapi.testclient import TestClient
    database, admin, main, today = study
    card = _begin(study, "running")
    portal_url = "/api/v1/portal/" + card["portal_url"].split("/p/")[1]
    endpoint = "/api/v1/web/subjects/001"
    with TestClient(main.app, base_url="http://127.0.0.1:8085") as client:
        setup = client.post("/api/v1/web/setup", json={
            "username":"pi", "display_name":"PI", "password":"strong-field-test-01",
        })
        headers = {"X-CSRF-Token":setup.json()["csrf_token"]}
        assert client.get(portal_url).status_code == 200
        original = client.get("/api/v1/web/subjects").json()[0]
        action = {"confirm_participant_id":"001","expected_revision":original["revision"]}
        assert client.post(endpoint+"/withdraw",json=action).status_code == 403
        problem = client.post("/api/v1/web/incidents",headers=headers,json={
            "participant_id":"001","hold_contact":True,"summary":"核对设备",
        }).json()
        assert not client.get(endpoint+"/contact-link").json()["portal_url"]
        assert client.get(portal_url).status_code == 200
        assert client.post("/api/v1/web/incidents/group-status",headers=headers,json={
            "incident_uids":[problem["incident_uid"]],"status":"closed",
        }).is_success
        assert client.get(endpoint+"/contact-link").json()["portal_url"]
        with database.db() as conn:
            conn.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,study_day,form_key,answers_json,submitted_at_utc)
                            VALUES('001',?,4,'evening','{}','now')""", (today.isoformat(),))
        warning = client.post(endpoint+"/terminate",headers=headers,json={
            "final_end":(today-timedelta(days=1)).isoformat(),"reason":"停测",
        })
        assert warning.status_code == 409 and warning.json()["detail"]["code"] == "later_records"
        assert client.post(endpoint+"/withdraw",headers=headers,json=action).is_success
        assert client.post(endpoint+"/withdraw",headers=headers,json=action).json()["duplicate"]
        assert client.get(portal_url).status_code == 404
        assert not client.get(endpoint+"/contact-link").json()["portal_url"]
        assert client.post("/api/v1/gps/owntracks",auth=("001",card["gps_password"]),
                           json={"_type":"location","_id":"late","lat":39,"lon":116,"tst":1790000000}).status_code == 403
        assert client.post(endpoint+"/portal",headers=headers,json={}).status_code == 400
        assert client.post(endpoint+"/gps-credential",headers=headers,json={}).status_code == 400
