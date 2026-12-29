"""Synthetic field checks, including the seam between phone verification and custody."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from test_lighting_s0 import _teaching_csv
from test_web_admin import _reload_stack


ORIGIN = "http://localhost"
BASE = {"consent_confirmed": True, "s1_confirmed": True}


def test_migration_marks_only_unrestocked_returns_and_never_creates_handover():
    from app.modules.device import checks

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript("""
            CREATE TABLE study_subjects(participant_id TEXT PRIMARY KEY);
            CREATE TABLE device_assignments(id INTEGER PRIMARY KEY, participant_id TEXT, pack_id TEXT);
            CREATE TABLE device_packs(pack_id TEXT PRIMARY KEY, current_participant_id TEXT, status TEXT);
            INSERT INTO device_assignments VALUES(2, '001', 'D01'), (3, '002', 'D01');
            INSERT INTO device_packs VALUES('D01','002','returned'), ('D02','003','returned'),
                                           ('D03','','available'), ('D04','004','returning');
        """)
        checks.migrate(conn)
        checks.migrate(conn)
        assert dict(conn.execute("SELECT pack_id,ax3_pending_assignment FROM device_packs")) == {
            'D01':3, 'D02':-1, 'D03':0, 'D04':0,
        }
        assert dict(conn.execute("SELECT id,ax3_review_status FROM device_assignments")) == {2:'', 3:'pending'}
    finally:
        conn.close()


@pytest.fixture
def stack(monkeypatch, tmp_path):
    monkeypatch.setenv("STUDY_TIMEZONE", "Asia/Shanghai")
    config, database, _, _, admin, _ = _reload_stack(monkeypatch, str(tmp_path))
    today = admin.local_today()
    with database.db() as conn:
        conn.execute(
            """INSERT INTO study_subjects(participant_id,expected_start,expected_end,created_at_utc,updated_at_utc)
               VALUES('001',?,date(?, '+13 days'),'now','now')""", (today, today),
        )
    for pack in ("D01", "D02"):
        admin.upsert_device({"pack_id": pack, "light_serial": "L" + pack, "ax3_serial": "A" + pack}, "pi")
    return config, database, admin


@pytest.mark.parametrize(("fields", "status"), [
    ({"delivery_method": "现场领取"}, "in_use"),
    ({}, "in_use"),
    ({"tracking_number": "DEMO-TRACK"}, "outbound"),
    ({"delivery_method": "快递"}, "outbound"),
])
def test_handover_status_from_method_and_tracking(stack, fields, status):
    _, database, admin = stack
    admin.prepare_subject("001", {**BASE, "phone_checked": True, "pack_id": "D01", **fields}, "pi", ORIGIN)
    with database.db() as conn:
        assert conn.execute("SELECT logistics_status FROM study_subjects").fetchone()[0] == status
        assert conn.execute("SELECT status FROM device_packs WHERE pack_id='D01'").fetchone()[0] == status


def test_reschedule_moved_pack_keeps_its_handover_date(stack):
    _, database, admin = stack
    admin.prepare_subject("001", {**BASE, "phone_checked": True, "pack_id": "D01",
                                  "delivery_method": "快递"}, "pi", ORIGIN)
    with database.db() as conn:
        issued = conn.execute("SELECT issued_date FROM device_packs WHERE pack_id='D01'").fetchone()[0]
    admin.update_subject("001", {"planned_start": "2028-02-19"}, "pi")
    with database.db() as conn:
        pack = conn.execute("SELECT * FROM device_packs WHERE pack_id='D01'").fetchone()
        assert pack["expected_return_date"] == "2028-03-03" and pack["issued_date"] == issued


def _phone(admin):
    first = admin.prepare_subject("001", {**BASE, "phone_only": True}, "pi", ORIGIN)
    return first, first["portal_url"].rsplit("/", 1)[1]


def _gps():
    from app.modules.gps import service as gps
    gps.ingest("001", {"_type": "location", "tst": int(datetime.now(timezone.utc).timestamp()),
                       "lat": 39.91, "lon": 116.41}, "001", "test")


def test_phone_uses_no_pack_then_reuses_link_and_gps(stack, tmp_path):
    _, db, admin = stack
    from app.modules.admin.skip_preparation import skip_preparation_test
    from app.modules.participant import service as portal

    with pytest.raises(ValueError, match="知情同意"):
        admin.prepare_subject("001", {"phone_only": True}, "pi", ORIGIN)
    card, token = _phone(admin)
    initial = portal.portal_state(token)
    assert initial["lighting_tasks"] == [] and initial["progress"]["expected"] == 1
    assert all(d["status"] == "available" for d in admin.list_devices())
    assert not admin.list_device_assignments()
    with pytest.raises(ValueError, match="手机预检"):
        skip_preparation_test("001", "pi", {"reason": "不能提前跳过"})
    with pytest.raises(ValueError, match="手机预检"):
        admin.prepare_subject("001", {"pack_id": "D01"}, "pi", ORIGIN)
    path = tmp_path / "test.csv"
    today = admin.local_today()
    path.write_bytes(_teaching_csv(today))
    with pytest.raises(ValueError, match="手机预检"):
        portal.submit_lighting_path(token, today, path.name, path)
    _gps()
    assert portal.portal_state(token)["progress"]["completed"] == 1
    first, = admin.list_subjects()
    assert first["phone_checked_at_utc"] and first["phone_only"] and first["status"] == "scheduled"
    second = admin.prepare_subject("001", {"pack_id": "D01", "expected_revision": first["revision"]}, "ra", ORIGIN)
    assert (card["gps_password"], card["portal_url"]) == (second["gps_password"], second["portal_url"])
    assert portal.portal_state(token)["readiness"]["gps_test_received"]
    portal.submit_lighting_path(token, today, path.name, path)
    assert admin.list_subjects()[0]["status"] == "ready"
    admin.replace_subject_device("001", {"pack_id": "D02"}, "ra")
    state = portal.portal_state(token)
    assert state["readiness"] == {"gps_test_received": True, "lighting_test_uploaded": False, "ready": False}
    with pytest.raises(ValueError, match="上次教学"):
        portal.submit_lighting_path(token, today, path.name, path)
    with pytest.raises(ValueError, match="Ready"):
        admin.start_subject("001", {"start_date": today, "end_date": today}, "pi", ORIGIN)
    path.write_bytes(_teaching_csv(today, 11))
    portal.submit_lighting_path(token, today, path.name, path)
    assert admin.list_subjects()[0]["status"] == "ready"
    with db.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM lighting_files WHERE is_test=1").fetchone()[0] == 2


def test_cancel_phone_revokes_access_but_keeps_teaching(stack):
    _, db, admin = stack
    from app.modules.participant import service as portal
    _, token = _phone(admin)
    _gps()
    admin.cancel_preparation("001", {"reason": "设备不兼容", "device_sent": False}, "pi")
    with pytest.raises(LookupError):
        portal.portal_state(token)
    with db.db() as conn:
        assert not conn.execute("SELECT is_active FROM participants").fetchone()[0]
        assert conn.execute("SELECT COUNT(*) FROM gps_locations WHERE is_teaching=1").fetchone()[0] == 1
    assert not admin.list_subjects()[0]["phone_only"]
    assert not admin.list_device_assignments()
    new_card, new_token = _phone(admin)
    assert new_token != token and not portal.portal_state(new_token)["readiness"]["gps_test_received"]


def test_replacement_during_teaching_io_never_marks_new_pack_ready(stack, tmp_path, monkeypatch):
    _, db, admin = stack
    from app.modules.light import service as light
    from app.modules.participant import service as portal

    card = admin.prepare_subject("001", {**BASE, "pack_id": "D01", "phone_checked": True}, "pi", ORIGIN)
    token = card["portal_url"].rsplit("/", 1)[1]
    _gps()
    today = admin.local_today()
    path = tmp_path / "sample.csv"
    path.write_bytes(_teaching_csv(today))
    # A direct upload is staged but has not been confirmed. Local transfer
    # reaches the parser as another operator records a physical handover.
    with db.db() as conn:
        staged = light._reserve(conn, "001", today, path.name, 1, "f"*64, True, "oss", "participant_portal")
    parse = light._parse_qc
    def swap(*args, **kwargs):
        admin.replace_subject_device("001", {"pack_id": "D02"}, "ra")
        return parse(*args, **kwargs)
    monkeypatch.setattr(light, "_parse_qc", swap)
    with pytest.raises(ValueError, match="换机"):
        portal.submit_lighting_path(token, today, path.name, path)
    with db.db() as conn:
        assert light._earlier_teaching(conn, staged)
        with pytest.raises(ValueError, match="上次教学"):
            light._new_teaching_attempt(conn, "001", staged["sha256"])
        assert conn.execute("SELECT upload_status FROM lighting_files").fetchall()[0][0] == "pending"
        assert conn.execute("SELECT COUNT(*) FROM lighting_files").fetchone()[0] == 1
    row, = admin.list_subjects()
    assert row["gps_test_received"] and not row["lighting_test_uploaded"] and row["status"] == "scheduled"


@pytest.mark.parametrize("field", ["light_serial", "ax3_serial"])
def test_serials_are_unique_and_reclaimed_after_removal(stack, field):
    _, _, admin = stack
    first, second = admin.list_devices()
    with pytest.raises(ValueError, match="序列号"):
        admin.upsert_device({"pack_id": "D02", field: " " + first[field].lower()}, "pi")
    admin.upsert_device({"pack_id": "D01", field: ""}, "pi")
    admin.upsert_device({"pack_id": "D02", field: first[field]}, "ra")
    assert admin.list_devices()[1][field] == first[field]


def test_running_swap_task_keeps_existing_exposure_and_follows_active_assignment(stack):
    from fastapi import HTTPException
    from app.modules.admin.workbench import confirm_swap
    _, db, admin = stack
    admin.prepare_subject("001", {**BASE, "pack_id":"D01", "phone_checked":True}, "pi", ORIGIN)
    with db.db() as conn:
        conn.execute("UPDATE study_subjects SET status='ready'")
    subject = admin.list_subjects()[0]
    admin.start_subject("001", {**BASE, "start_date":subject["expected_start"], "end_date":subject["expected_end"]}, "pi", ORIGIN)
    admin.replace_subject_device("001", {"pack_id":"D02"}, "ra")
    old, new = admin.list_device_assignments("001")
    assert new["swap_check"]=="pending"
    assert any(s.get("swap_id")==new["id"] for s in admin.dashboard()["workbench"]["tasks"][0]["items"])
    def check(i):
        return confirm_swap("001", {"confirmed":True, "assignment_id":i}, SimpleNamespace(username="ra"))
    with pytest.raises(HTTPException):
        check(old["id"])
    assert check(new["id"])==check(new["id"])=={"ok":True}
    assert admin.list_subjects()[0]["status"]=="running"
    assert admin.list_device_assignments("001")[1]["swap_check"]=="confirmed"
    with db.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='device.swap.check'").fetchone()[0]==1


def test_matrix_and_pi_export_exclude_preparation_swap(stack, monkeypatch):
    from app.modules.admin import workbench

    _, db, admin = stack
    day = "2026-09-10"
    zone = ZoneInfo("Asia/Shanghai")
    with db.db() as conn:
        conn.execute("UPDATE study_subjects SET expected_start=?,expected_end=?", (day, day))
    monkeypatch.setattr(admin, "local_today", lambda: day)
    monkeypatch.setattr(workbench, "clock", lambda: datetime(2026, 9, 10, 20, tzinfo=zone))
    monkeypatch.setattr(admin, "now_iso", lambda: "2026-09-10T00:00:00Z")
    admin.prepare_subject("001", {**BASE, "pack_id": "D01", "phone_checked": True}, "pi", ORIGIN)
    monkeypatch.setattr(admin, "now_iso", lambda: "2026-09-10T01:00:00Z")
    admin.replace_subject_device("001", {"pack_id": "D02"}, "ra")
    with db.db() as conn:
        conn.execute("UPDATE study_subjects SET status='ready'")
    monkeypatch.setattr(admin, "now_iso", lambda: "2026-09-10T02:00:00Z")
    admin.start_subject("001", {**BASE, "start_date": day, "end_date": day}, "pi", ORIGIN)

    def check(expected):
        row, = workbench.timeline("001")["days"]
        exported = json.loads(workbench.export_days(SimpleNamespace(username="pi")).body)
        assert row["packs"] == exported["packs"] == expected
        assert not row["pack_time_review"] and not exported["pack_time_review"]

    check(["D02"])
    admin.upsert_device({"pack_id": "D03"}, "pi")
    monkeypatch.setattr(admin, "now_iso", lambda: "2026-09-10T03:00:00Z")
    admin.replace_subject_device("001", {"pack_id": "D03"}, "ra")
    check(["D02", "D03"])
    assert [r["pack_id"] for r in admin.list_device_assignments("001")] == ["D01", "D02", "D03"]


def test_matrix_midnight_end_and_legacy_assignment_times(stack, monkeypatch):
    from app.modules.admin import workbench

    _, db, _ = stack
    zone = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(workbench, "clock", lambda: datetime(2026, 9, 12, 12, tzinfo=zone))
    with db.db() as conn:
        conn.execute("""UPDATE study_subjects SET status='completed',start_date='2026-09-10',
                     final_end='2026-09-11',formal_started_at_utc='2026-09-10T02:00:00Z',
                     exposure_ended_at_utc='2026-09-11T01:00:00Z'""")
        conn.executemany("""INSERT INTO device_assignments(participant_id,pack_id,effective_from_date,
                         effective_from_utc,effective_to_date,effective_to_utc,created_at_utc)
                         VALUES('001',?,?,?,?,?,'now')""", [
            ("D01", "2026-09-10", "2026-09-10T01:00:00Z", "2026-09-11", "2026-09-10T16:00:00Z"),
            ("D02", "2026-09-11", "2026-09-11T00:00:00+08:00", "2026-09-11", "2026-09-11T01:00:00Z"),
            ("D01", "2026-09-11", "2026-09-11T01:00:00Z", "", ""),
        ])
    first, last = workbench.timeline("001")["days"]
    assert first["packs"] == ["D01"] and last["packs"] == ["D02"]
    assert not first["pack_time_review"] and not last["pack_time_review"]
    with db.db() as conn:
        conn.execute("UPDATE study_subjects SET formal_started_at_utc=''")
    first, last = workbench.timeline("001")["days"]
    assert first["pack_time_review"] and not last["pack_time_review"]
    with db.db() as conn:
        conn.execute("UPDATE device_assignments SET effective_to_utc='unknown' WHERE id=1")
    first, last = workbench.timeline("001")["days"]
    assert first["packs"] == ["D01"] and last["packs"] == ["D01", "D02"]
    assert first["pack_time_review"] and last["pack_time_review"]


def test_return_check_bound_to_old_assignment_even_after_repair(stack):
    _, db, admin = stack
    admin.prepare_subject("001", {**BASE, "pack_id": "D01", "phone_checked": True}, "pi", ORIGIN)
    admin.replace_subject_device("001", {"pack_id": "D02"}, "ra")
    old, new = admin.list_device_assignments("001")
    admin.update_device_flow("D01", "confirm-returned", "ra")
    device = admin.list_devices()[0]
    assert device["ax3_pending_assignment"] == old["id"]
    with pytest.raises(ValueError, match="本次设备分配"):
        admin.update_device_flow("D01", "make-available", "pi", {"assignment_id": new["id"], "ax3_review_status": "backed_up"})
    admin.upsert_device({"pack_id": "D01", "status": "repair"}, "ra")
    with pytest.raises(ValueError, match="取数"):
        admin.upsert_device({"pack_id": "D01", "status": "available"}, "ra")
    payload = {"assignment_id": old["id"], "ax3_review_status": "exception"}
    with pytest.raises(ValueError, match="实际情况"):
        admin.update_device_flow("D01", "review-ax3", "ra", payload)
    admin.update_device_flow("D01", "review-ax3", "ra", {**payload, "ax3_review_note": "腕表未使用"})
    admin.upsert_device({"pack_id": "D01", "status": "available"}, "ra")
    db.init_db()
    old, new = admin.list_device_assignments("001")
    assert old["ax3_review_status"] == "exception" and old["ax3_review_note"] == "腕表未使用"
    assert old["ax3_reviewed_by"] == "ra" and old["ax3_reviewed_at_utc"] and not new["ax3_review_status"]
    admin.cancel_preparation("001", {"reason": "改期", "device_sent": True}, "pi")
    admin.update_device_flow("D02", "confirm-returned", "ra")
    admin.update_device_flow("D02", "make-available", "ra", {"assignment_id": new["id"], "ax3_review_status": "backed_up"})
    assert admin.list_device_assignments("001")[1]["ax3_review_status"] == "backed_up"


def test_explicit_short_duration_and_manual_override(stack, monkeypatch):
    config, _, admin = stack
    from app.modules.admin.skip_preparation import skip_preparation_test

    # Exercise only the PROD field-validation switch. All stores remain in tmp_path.
    validations = SimpleNamespace(runtime_env="prod", study_timezone=config.settings.study_timezone)
    from app.modules.device import checks
    import app.modules.admin.skip_preparation as skip
    env = SimpleNamespace(settings=validations)
    monkeypatch.setattr(checks, "config", env)
    monkeypatch.setattr(skip, "config", env)
    with pytest.raises(ValueError, match="知情同意"):
        admin.prepare_subject("001", {"pack_id":"D01"}, "pi", ORIGIN)
    admin.prepare_subject("001", {**BASE, "pack_id": "D01", "phone_check_exception": "现场延后测试"}, "pi", ORIGIN)
    with pytest.raises(ValueError, match="原因"):
        skip_preparation_test("001", "pi")
    skip_preparation_test("001", "pi", {"reason": "已登记人工核对"})
    today = datetime.fromisoformat(admin.local_today()).date()
    body = {"start_date": today.isoformat(), "end_date": (today+timedelta(days=11)).isoformat(),
            "duration_confirmed": False}
    with pytest.raises(ValueError, match="12 天"):
        admin.start_subject("001", body, "ra", ORIGIN)
    admin.start_subject("001", {**body, "duration_confirmed": True}, "ra", ORIGIN)
    row, = admin.list_subjects()
    assert row["status"] == "running" and row["s1_confirmed_by"] == "pi"
    assert row["phone_check_exception"] and not row["phone_checked_at_utc"]
    assert row["preparation_override_reason"] == "已登记人工核对"
