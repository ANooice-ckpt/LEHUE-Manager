"""Isolated workbench snapshots. No account or production data is consumed."""
from datetime import datetime, timedelta, timezone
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


def test_admin_assets_include_the_whole_workspace(setup):
    _, _, _, main, _, _ = setup
    client = TestClient(main.app)
    css = client.get("/admin/style.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    for selector in (".heat-strip", ".subject-detail", ".device-heading", ".intake-head"):
        assert selector in css.text
    assert "function drawDesk(" in client.get("/admin/app.js").text
    palette = client.get("/brand/iris.css")
    assert palette.status_code == 200 and "--an-iris: #232333" in palette.text
    assert palette.text.strip() in css.text
    symbol = "/brand/LEHUE_L4-C_App.svg"
    icon = client.get(symbol)
    assert icon.headers["content-type"].startswith("image/svg+xml")
    assert 'viewBox="0 0 512 512"' in icon.text and 'fill="#232333"' in icon.text
    assert client.get("/brand/LEHUE_L4-C_App_180.png").content.startswith(b"\x89PNG")
    assert client.get("/brand/LEHUE_L4-C_App.ico").content.startswith(b"\x00\x00\x01\x00")
    for path in ("/admin", "/", "/p/synthetic"):
        html = client.get(path).text
        assert f'src="{symbol}"' in html and f'href="{symbol}"' in html
        assert 'name="theme-color" content="#232333"' in html
        if path != "/admin":
            assert 'href="/brand/iris.css"' in html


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


def test_collection_grid_uses_exposure_day_cutoff_receipts_and_contact_holds(setup, monkeypatch):
    dbm, _, admin, _, desk, _ = setup
    with dbm.db() as c:
        c.execute("UPDATE study_subjects SET status='withdrawn' WHERE participant_id != '032'")
        c.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,form_key,answers_json,
                     submitted_at_utc) VALUES('032','2026-12-20','evening','{}','now')""")
        c.executemany("""INSERT INTO lighting_files(upload_uid,participant_id,date_local,original_filename,
                      stored_path,file_size_bytes,sha256,uploaded_at_utc,parser_version,quality,upload_status,is_test)
                      VALUES(?,'032',?,'unit.csv','unit',1,'unit','now','unit',?,?,?)""", [
            ("test", "2026-12-16", "valid", "qc", 1),
            ("discarded", "2026-12-17", "valid", "abandoned", 0),
            ("complete", "2026-12-18", "valid", "qc", 0),
            ("incomplete", "2026-12-19", "insufficient", "qc", 0),
            ("uploading", "2026-12-20", "unreadable", "uploaded", 0),
        ])
    hold = admin.add_incident({"participant_id": "032", "date_local": "2026-12-20",
                               "summary": "pause", "hold_contact": True}, "ra")
    monkeypatch.setattr(desk, "clock", lambda: local(17, 59))
    subject, = admin.dashboard()["running"]
    days = subject["collection_days"]
    assert subject["total_days"] == len(days) == 14
    assert [d["light"] for d in days[-6:]] == ["missing", "missing", "ok", "review", "pending", "missing"]
    assert [d["due"] for d in days] == [True] * 12 + [False, False]
    assert [i for i, d in enumerate(days, 1) if d["held"]] == [13]
    assert days[-2]["evening"] and not days[-2]["morning"]
    monkeypatch.setattr(desk, "clock", lambda: local(18))
    result = admin.dashboard()
    days = result["running"][0]["collection_days"]
    assert [d["due"] for d in days] == [True] * 13 + [False]
    assert days[-2]["held"] and not days[-2]["morning"]
    assert not any(item["contact"] for item in result["workbench"]["tasks"][0]["items"]
                   if item["date_local"] == "2026-12-20")
    admin.update_incident_status(hold, "closed", "ra")
    assert not any(d["held"] for d in admin.dashboard()["running"][0]["collection_days"])
    admin.add_incident({"participant_id": "032", "summary": "pause all", "hold_contact": True}, "ra")
    assert all(d["held"] for d in admin.dashboard()["running"][0]["collection_days"])


def test_collection_grid_includes_quiet_subjects_and_stops_at_final_exposure(setup, monkeypatch):
    dbm, _, admin, _, desk, _ = setup
    with dbm.db() as c:
        c.execute("UPDATE study_subjects SET status='withdrawn' WHERE participant_id NOT IN ('030','031')")
        c.execute("""UPDATE study_subjects SET start_date='2026-12-21', end_date='2027-01-03'
                     WHERE participant_id='030'""")
        c.execute("""UPDATE study_subjects SET final_end='2026-12-20', awaiting_final_morning=1
                     WHERE participant_id='031'""")
    monkeypatch.setattr(desk, "latest_online_state", lambda *_: {"status": "online", "last_received_at_utc": "now"})
    result = admin.dashboard()
    assert {row["participant_id"] for row in result["workbench"]["tasks"]} == {"031"}
    roster = {row["participant_id"]: row for row in result["running"]}
    assert roster.keys() == {"030", "031"}
    assert roster["030"]["total_days"] == 14
    assert roster["030"]["collection_days"] == [
        {"morning": False, "evening": False, "light": "missing", "due": False, "held": False}
    ]
    final = roster["031"]["collection_days"]
    assert len(final) == roster["031"]["total_days"] == 13
    assert final[-1]["morning"] and not final[-1]["due"]


def test_dashboard_pipeline_matches_actionable_candidate_list_and_completed_subjects(setup):
    dbm, _, admin, *_ = setup
    with dbm.db() as c:
        c.execute("UPDATE study_subjects SET status='completed' WHERE participant_id IN ('001','002')")
        c.execute("UPDATE study_subjects SET status='withdrawn' WHERE participant_id='003'")
    with admin.identity_db() as c:
        c.executemany("""INSERT INTO candidates(candidate_uid,age_group,willingness,in_latest_snapshot,
                      linked_participant_id,created_at_utc,updated_at_utc) VALUES(?,?,?,?,?,'now','now')""", [
            ("new", "", "", 1, None),
            ("callback", "25-34", "愿意", 1, None),
            ("booked", "25-34", "愿意", 1, None),
            ("returned", "25-34", "愿意", 1, None),
            ("minor", "未满18岁", "愿意", 1, None),
            ("refused-survey", "25-34", "不愿意参加", 1, None),
            ("declined", "25-34", "愿意", 1, None),
            ("past", "25-34", "愿意", 0, None),
            ("linked", "25-34", "愿意", 1, "001"),
        ])
        c.executemany("INSERT INTO contact_logs(candidate_uid,outcome,contacted_at_utc) VALUES(?,?,'now')", [
            ("callback", "no_answer"), ("booked", "scheduled"),
            ("returned", "declined"), ("returned", "reconfirmed"),
            ("declined", "follow_up"), ("declined", "declined"),
        ])
    visible = {row["candidate_uid"] for row in admin.list_candidates()
               if row["in_latest_snapshot"] and not row["linked_participant_id"] and not row["reference_only"]}
    assert visible == {"new", "callback", "booked", "returned"}
    metrics = admin.dashboard()["metrics"]
    assert metrics["actionable"] == len(visible)
    assert metrics["completed"] == 2 and metrics["running"] == 29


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


@pytest.mark.parametrize("status,hours", [("contacted", 4), ("waiting", 12)])
def test_contact_log_after_receipt_requires_own_claim_and_never_reissues_text(setup, status, hours):
    dbm, _, _, _, _, events = setup
    day = "2026-12-20"

    def state(who, change=None):
        return events.get_state("032", day, "morning", who, change)

    with pytest.raises(HTTPException, match="认领"):
        state("alice", {"status": status, "previous_id": 0})
    claim = state("alice", {"status": "claimed", "previous_id": 0})
    change = {"status": status, "previous_id": claim["last"]["id"]}
    with dbm.db() as c:
        c.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,form_key,answers_json,
                     submitted_at_utc) VALUES('032',?,'morning','{}','now')""", (day,))
    with pytest.raises(HTTPException, match="停止催补"):
        state("alice")
    with pytest.raises(HTTPException, match="停止催补"):
        state("bob", {"status": "claimed", "previous_id": change["previous_id"]})
    with pytest.raises(HTTPException, match="认领"):
        state("bob", change)
    logged = state("alice", change)
    assert logged["last"]["status"] == status and logged["message"] == ""
    assert logged["blocked"] and not logged["claimed"]
    assert datetime.fromisoformat(logged["last"]["next_at_utc"]) - events._now() == timedelta(hours=hours)
    assert state("alice", change) == logged
    with dbm.db() as c:
        assert c.execute("SELECT COUNT(*) FROM field_followups").fetchone()[0] == 2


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
