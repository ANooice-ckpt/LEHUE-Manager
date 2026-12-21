"""Isolated workbench snapshots. No account or production data is consumed."""
from datetime import datetime, timezone
import json
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from test_web_admin import _reload_stack


def local(hour, minute=0):
    return datetime(2026, 12, 21, hour, minute, tzinfo=ZoneInfo("Asia/Shanghai"))


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("STUDY_TIMEZONE","Asia/Shanghai")
    monkeypatch.setenv("QC_DAY_CLOSE_HOUR","18")
    monkeypatch.setenv("QUESTIONNAIRE_EVENING_CUTOFF_HOUR","12")
    _, dbm, _, users, admin, main = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.admin import workbench, followups
    monkeypatch.setattr(workbench, "clock", lambda: local(10))
    monkeypatch.setattr(followups, "_now", lambda: workbench.clock().astimezone(timezone.utc))
    with dbm.db() as conn:
        for i in range(1,33):
            pid = f"{i:03}"
            conn.execute("""INSERT INTO study_subjects(participant_id,status,start_date,end_date,
                         assigned_ra,created_at_utc,updated_at_utc)
                         VALUES(?,'running','2026-12-08','2026-12-21','ra','now','now')""",(pid,))
            if i != 32:
                conn.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,form_key,
                    moment_status,answers_json,submitted_at_utc) VALUES(?,'2026-12-20','morning',?,'{}','now')""",
                    (pid, "missed" if i==1 else "in_window"))
            if i <= 13:
                conn.execute("""INSERT INTO incidents(incident_uid,participant_id,summary,created_at_utc,
                               updated_at_utc) VALUES(?,?,'operator note','now','now')""",(pid,pid))
    return dbm, users, admin, main, workbench, followups


def test_overview_keeps_full_roster_but_does_not_rerun_qc(setup, monkeypatch):
    dbm, _, admin, _, desk, _ = setup
    monkeypatch.setattr(desk.qc, "daily_qc_rows", lambda **kw: pytest.fail("GPS replay in homepage"))
    for hour, expected in ((10,"morning"),(12,"morning"),(18,"qc")):
        monkeypatch.setattr(desk, "clock", lambda: local(hour))
        result = admin.dashboard()
        assert len(result["running"]) == 32 and len(result["incidents"]) == 13
        board = result["workbench"]
        assert board["counts"]["morning_received"] == 31 and board["counts"]["morning_in_window"] == 30
        assert board["counts"].get("morning_open",0)==int(hour<12)
        assert board["tasks"][0]["participant_id"]=="032"
        first = board["tasks"][0]["items"][0]
        assert first["date_local"]=="2026-12-20" and first["contact"]==expected
        assert "operator note" not in json.dumps(board)
    with dbm.db() as c:
        assert c.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]==13
        assert not c.execute("SELECT 1 FROM field_followups").fetchone()


def test_first_last_days_and_withdrawal(setup):
    dbm,_,admin,*_=setup
    with dbm.db() as c:
        c.execute("UPDATE study_subjects SET status='withdrawn' WHERE participant_id NOT IN ('001','032')")
        c.execute("UPDATE study_subjects SET start_date='2026-12-21' WHERE participant_id='001'")
        c.execute("""UPDATE study_subjects SET end_date='2026-12-20',final_end='2026-12-20',
                  awaiting_final_morning=1 WHERE participant_id='032'""")
    board = admin.dashboard()["workbench"]
    assert board["counts"]["morning_due"] == board["counts"]["evening_due"] == 1
    assert board["counts"].get("morning_received",0)==0
    assert all(s["participant_id"] in ("001","032") for s in board["tasks"])
    assert not any(a["group"]=="morning" for s in board["tasks"] if s["participant_id"]=="001" for a in s["items"])


def test_handover_replay_claim_collision_and_fresh_receipt(setup, monkeypatch):
    dbm,_,admin,_,desk,events=setup
    day="2026-12-20"
    def state(operator="alice", change=None):
        return events.get_state("032",day,"morning",operator,change)
    claim={"status":"claimed","previous_id":0}
    assert not state()["message"]
    first=state(change=claim)
    assert first["claimed"] and "早上好" in first["message"]
    assert state(change=claim)==first
    assert state("bob")["blocked"]
    with pytest.raises(HTTPException):state("bob",claim)
    dbm.init_db()
    assert state()["last"]==first["last"]
    last=state(change={"status":"waiting","previous_id":first["last"]["id"]})
    assert last["blocked"] and not last["message"]
    monkeypatch.setattr(desk,"clock",lambda:local(22,1))
    again=state("bob",{"status":"claimed","previous_id":last["last"]["id"]})
    assert "无需回忆" in again["message"]
    uid=admin.add_incident({"participant_id":"032","date_local":day,"summary":"pause","hold_contact":True},"ra")
    with pytest.raises(HTTPException):state("bob")
    admin.update_incident_status(uid,"closed","ra")
    with dbm.db() as c:
        c.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,form_key,answers_json,
                    submitted_at_utc) VALUES('032',?,'morning','{}','now')""",(day,))
    with pytest.raises(HTTPException):state("bob")
    assert admin.dashboard()["workbench"]["counts"]["morning_received"]==32


def test_matrix_missing_days_correct_wake_pairing_and_export(setup):
    dbm,users,_,main,desk,_=setup
    with dbm.db() as c:
        c.execute("UPDATE study_subjects SET status='withdrawn' WHERE participant_id!='001'")
        c.execute("UPDATE questionnaire_responses SET answers_json=?", (json.dumps({"wake_time":"08:02","notes":"not shared"}),))
        c.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,form_key,answers_json,
                    submitted_at_utc) VALUES('001','2026-12-20','evening',?,'now')""",
                    (json.dumps({"wear_events":["light_off"],"wear_periods":["morning"]}),))
    result=desk.timeline("001")
    assert result["total_days"]==len(result["days"])==14 and result["risk"]
    older, today=result["days"][-2:]
    assert older["wear"]==["light_off"] and older["morning"]["moment_status"]=="missed"
    assert not older["wake_time"] and today["wake_time"]=="08:02" and not today["morning_open"]
    assert today["wake_to_first_minutes"] is None and today["morning_calendar"]=="2026-12-22"
    assert desk._wake_delay("08:02","2026-12-21","2026-12-21T08:12:00")==10
    for role in ("pi","ra"):
        users.create_admin_user(role,"board-test-only-pass",role=role)
    url="/api/v1/web/study-days/export"
    with TestClient(main.app) as client:
        assert client.get(url).status_code==401
        for role in ("ra","pi"):
            client.post("/api/v1/web/login",json={"username":role,"password":"board-test-only-pass"})
            assert client.get("/api/v1/web/subjects/002/timeline").status_code==404
            assert client.get("/api/v1/web/subjects/001/timeline").status_code==200
            response=client.get(url)
            if role=="ra":
                assert response.status_code==403
            else:
                assert "not shared" not in response.text and "phone" not in response.text
                assert [json.loads(x)["participant_id"] for x in response.text.splitlines()]==["001"]*14


def test_matrix_ignores_malformed_legacy_values(setup):
    dbm, _, _, _, desk, _ = setup
    with dbm.db() as c:
        c.execute("UPDATE questionnaire_responses SET answers_json=?", (json.dumps({"wake_time":"25:14"}),))
        c.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,form_key,answers_json,
                     submitted_at_utc) VALUES('001','2026-12-20','evening',?,'now')""",
                  (json.dumps({"wear_events":1,"wear_periods":"morning"}),))
    previous, today = desk.timeline("001")["days"][-2:]
    assert previous["wear"] == previous["periods"] == []
    assert previous["evening"] and today["wake_time"] is None
