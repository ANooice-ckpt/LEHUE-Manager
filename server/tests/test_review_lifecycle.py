from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest

from test_web_admin import _reload_stack


@pytest.fixture
def stack(tmp_path, monkeypatch):
    _, database, identities, _, admin, _ = _reload_stack(monkeypatch, str(tmp_path))
    with database.db() as c:
        c.execute("""INSERT INTO study_subjects(participant_id,status,start_date,end_date,created_at_utc,updated_at_utc)
                     VALUES ('001','running','2026-09-01','2026-09-14','now','now')""")
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 15, 16, tzinfo=ZoneInfo('Asia/Shanghai')).astimezone(tz)
    monkeypatch.setattr(admin, "datetime", Clock)
    return database, identities, admin


def test_day15_uses_planned_day_for_both_admin_views_and_normal_end(stack):
    database, _, admin = stack
    with database.db() as c:
        for key in ("morning", "evening"):
            c.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,study_day,form_key,answers_json,submitted_at_utc)
                         VALUES ('001','2026-09-14',14,?,'{}','now')""", (key,))
    row = admin.list_subjects()[0]
    assert row["study_day"] == 14 and row["questionnaire_today_completed"] == 2
    assert admin.dashboard()["metrics"]["questionnaire_today"] == 2
    for target in ("2026-09-15", "2026-09-13"):
        with pytest.raises(ValueError):
            admin.end_exposure("001", {"final_end": target}, "pi")
    assert admin.end_exposure("001", {}, "pi")["final_end"] == "2026-09-14"
    with pytest.raises(ValueError):
        admin.complete_subject("001", {"force": "false", "reason": "test"}, "pi")
    with database.db() as c:
        assert c.execute("SELECT status FROM study_subjects").fetchone()[0] == "running"


def test_early_end_and_extension_are_explicit(stack):
    _, _, admin = stack
    admin.update_subject("001", {"planned_end": "2026-09-15"}, "pi")
    with pytest.raises(ValueError):
        admin.end_exposure("001", {"final_end": "2026-09-14"}, "pi", early=True)
    result = admin.end_exposure("001", {"final_end": "2026-09-14", "reason": "设备返修"}, "pi", early=True)
    assert result["final_end"] == "2026-09-14"


def test_backdated_handover_checks_history_and_keeps_serials(stack):
    database, _, admin = stack
    with database.db() as c:
        c.execute("UPDATE study_subjects SET pack_id='D01'")
        c.execute("""INSERT INTO study_subjects(participant_id,status,pack_id,created_at_utc,updated_at_utc)
                     VALUES ('002','completed','D02','now','now')""")
        c.executemany("""INSERT INTO device_packs(pack_id,status,current_participant_id,light_serial,ax3_serial,updated_at_utc)
                         VALUES (?,?,?,'L-old','A-old','now')""", [("D01", "in_use", "001"), ("D02", "available", "")])
        c.executemany("""INSERT INTO device_assignments(participant_id,pack_id,effective_from_date,effective_from_utc,
                            effective_to_utc,created_at_utc) VALUES(?,?,'2026-09-01','2026-09-01T00:00:00Z',?,'now')""",
                      [("001", "D01", ""), ("002", "D02", "2026-09-10T08:00:00Z")])
    handover = {"pack_id": "D02", "effective_date": "2026-09-10"}
    with pytest.raises(ValueError, match="重叠"):
        admin.replace_subject_device("001", {**handover, "effective_time": "15:59"}, "pi")
    admin.replace_subject_device("001", {**handover, "effective_time": "16:00"}, "pi")
    admin.end_exposure("001", {}, "pi")
    admin.update_device_flow("D02", "confirm-returned", "pi")
    admin.update_device_flow("D02", "make-available", "pi")
    admin.upsert_device({"pack_id": "D02", "light_serial": "L-new", "ax3_serial": "A-new"}, "pi")
    assert admin.list_device_assignments("001")[-1]["light_serial"] == "L-old"
    assert admin.list_subjects()[0]["ax3_serial"] == "A-old"
    assert admin.list_device_assignments("002")[0]["light_serial"] is None


def test_two_operators_preparing_same_person_do_not_claim_two_packs(stack):
    database, _, admin = stack
    with database.db() as c:
        c.execute("UPDATE study_subjects SET status='scheduled',start_date='',end_date=''")
    for pack in ("D01", "D02"):
        admin.upsert_device({"pack_id": pack, "light_serial": pack + "-L"}, "pi")
    start = Barrier(2)
    def prepare(pack):
        start.wait(timeout=10)
        try:
            admin.prepare_subject("001", {"pack_id": pack}, "pi", "http://localhost")
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(prepare, ["D01", "D02"])) == 1
    assert len(admin.list_device_assignments()) == 1
    assert sum(bool(d["current_participant_id"]) for d in admin.list_devices()) == 1


def test_failed_identity_write_rolls_back_both_databases(stack):
    import sqlite3
    database, identities, admin = stack
    uid = admin.add_candidate({}, "pi")
    with identities.identity_db() as c:
        c.execute("""CREATE TRIGGER fail_link BEFORE UPDATE OF linked_participant_id ON candidates
                     BEGIN SELECT RAISE(ABORT,'simulated failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        admin.promote_candidate(uid, {"participant_id": "002"}, "pi")
    with database.db() as c:
        assert not c.execute("SELECT 1 FROM study_subjects WHERE candidate_uid=?", (uid,)).fetchone()


def test_external_s1_check_and_contact_link_are_individual(stack):
    database, _, admin = stack
    with database.db() as c:
        c.execute("UPDATE study_subjects SET status='scheduled',start_date='',end_date=''")
    admin.upsert_device({"pack_id": "D01", "light_serial": "L-01"}, "pi")
    admin.prepare_subject("001", {"pack_id": "D01"}, "pi", "http://localhost")
    with database.db() as c:
        c.execute("UPDATE study_subjects SET status='ready'")
    admin.start_subject("001", {"pack_id": "D01", "start_date": "2026-09-01",
                                "end_date": "2026-09-14", "s1_confirmed": True}, "pi", "http://localhost")
    subject = admin.list_subjects()[0]
    assert subject["s1_confirmed_at_utc"] and subject["s1_confirmed_by"] == "pi"
    link = admin.contact_link("001", "pi")
    assert "/p/" in link
    for payload in [admin.daily_qc(True, "pi"), admin.list_incidents()]:
        assert link.rsplit("/", 1)[1] not in str(payload)


def test_maintenance_retains_last_success_without_exposing_error_details(stack, caplog):
    from app.core.operations import monitored, maintenance_status
    monitored("daily_qc", lambda: 1)
    last = maintenance_status()["jobs"]["daily_qc"]["last_success_utc"]
    def fail():
        raise RuntimeError("private-test-value")
    with pytest.raises(RuntimeError):
        monitored("daily_qc", fail)
    status = maintenance_status()["jobs"]["daily_qc"]
    assert last and status["last_success_utc"] == last and status["error"] == "RuntimeError"
    assert "private-test-value" not in str(status) + caplog.text
