"""Field regressions: physical returns, teaching, missed tasks, and recovery."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from test_web_admin import _reload_stack
from test_lighting_s0 import _teaching_csv
from test_freeze_p0 import _clock, _subject, MORNING
from test_test_snapshot import _stack


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    return _reload_stack(monkeypatch, str(tmp_path))


def _prepared(runtime):
    _, dbmod, _, _, svc, _ = runtime
    today = svc.local_today()
    with dbmod.db() as conn:
        conn.execute("INSERT INTO study_subjects(participant_id,expected_start,expected_end,created_at_utc,updated_at_utc) VALUES('001',?,?,'now','now')", (today, today))
    svc.upsert_device({"pack_id": "D01", "light_serial": "LIGHT-01", "ax3_serial": "AX3-01"}, "pi")
    return svc.prepare_subject("001", {"pack_id": "D01"}, "pi", "http://localhost")


@pytest.mark.parametrize("state", ["repair", "disabled"])
def test_cancel_return_then_fault_does_not_release_device_early(runtime, state):
    _, dbmod, _, _, svc, _ = runtime
    _prepared(runtime)
    with pytest.raises(ValueError, match="明确"):
        svc.cancel_preparation("001", {"reason": "退出"}, "pi")
    with pytest.raises(ValueError, match="明确"):
        svc.cancel_preparation("001", {"reason": "退出", "device_sent": "false"}, "pi")
    with dbmod.db() as conn:
        assert conn.execute("SELECT current_participant_id FROM device_packs WHERE pack_id='D01'").fetchone()[0] == "001"
    svc.cancel_preparation("001", {"reason": "退出", "device_sent": True}, "pi")
    with pytest.raises(ValueError, match="occupied"):
        svc.upsert_device({"pack_id": "D01", "status": state}, "pi")
    svc.update_device_flow("D01", "confirm-returned", "pi")
    svc.upsert_device({"pack_id": "D01", "status": state, "notes": "收回时发现故障"}, "pi")
    with dbmod.db() as conn:
        device = conn.execute("SELECT * FROM device_packs WHERE pack_id='D01'").fetchone()
        assert device["status"] == state and device["current_participant_id"] == ""
        assert (device["light_serial"], device["ax3_serial"]) == ("LIGHT-01", "AX3-01")
        subject = conn.execute("SELECT pack_id,logistics_status FROM study_subjects WHERE participant_id='001'").fetchone()
        assert tuple(subject) == ("", "returned")


def test_old_cancelled_return_does_not_change_new_preparation(runtime):
    _, dbmod, _, _, svc, _ = runtime
    _prepared(runtime)
    svc.cancel_preparation("001", {"reason": "改期", "device_sent": True}, "pi")
    svc.upsert_device({"pack_id": "D02"}, "pi")
    svc.prepare_subject("001", {"pack_id": "D02"}, "pi", "http://localhost")
    with dbmod.db() as conn:
        before = tuple(conn.execute("SELECT pack_id,logistics_status FROM study_subjects WHERE participant_id='001'").fetchone())
    svc.update_device_flow("D01", "confirm-returned", "pi")
    with dbmod.db() as conn:
        assert tuple(conn.execute("SELECT pack_id,logistics_status FROM study_subjects WHERE participant_id='001'").fetchone()) == before


def test_replacement_rejects_future_and_inverted_time_without_mutating(runtime, monkeypatch):
    _, dbmod, _, _, svc, _ = runtime
    _prepared(runtime)
    svc.upsert_device({"pack_id": "D02"}, "pi")
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='running',start_date='2026-09-01',end_date='2026-09-14'")
        conn.execute("UPDATE device_assignments SET effective_from_date='2026-09-02',effective_from_utc='2026-09-02T04:00:00Z'")
    monkeypatch.setattr(svc, "local_today", lambda: "2026-09-07")
    monkeypatch.setattr(svc, "now_iso", lambda: "2026-09-07T04:00:00Z")
    for day, time in [("2026-09-08", ""), ("2026-09-07", "13:00"), ("2026-09-01", "12:00"), ("2026-09-02", "11:59"), ("2026-09-03", ""), ("2026-09-03", "08:00+08:00")]:
        with pytest.raises(ValueError):
            svc.replace_subject_device("001", {"pack_id": "D02", "effective_date": day, "effective_time": time}, "pi")
        with dbmod.db() as conn:
            assert conn.execute("SELECT pack_id FROM study_subjects").fetchone()[0] == "D01"
            assert conn.execute("SELECT status FROM device_packs WHERE pack_id='D02'").fetchone()[0] == "available"
    svc.replace_subject_device("001", {"pack_id": "D02", "effective_date": "2026-09-05", "effective_time": "09:45"}, "pi")
    with dbmod.db() as conn:
        rows = conn.execute("SELECT effective_from_utc,effective_to_utc FROM device_assignments ORDER BY id").fetchall()
        assert rows[0][1] == rows[1][0] == "2026-09-05T01:45:00Z"


def _gps(dbmod, stamp, received):
    with dbmod.db() as conn:
        cursor = conn.execute("INSERT INTO raw_events(participant_id,event_uid,message_type,received_at_utc,raw_json) VALUES('001',?,'location',?,'{}')", (stamp, received))
        conn.execute("INSERT INTO gps_locations(raw_event_id,participant_id,recorded_at_utc,received_at_utc,lat,lon) VALUES(?,'001',?,?,39.9,116.4)", (cursor.lastrowid, stamp, received))


def test_teaching_requires_recent_recording_and_short_light_is_success(runtime, tmp_path):
    _, dbmod, _, _, svc, _ = runtime
    import app.modules.participant.service as portal
    import app.modules.light.service as light
    card = _prepared(runtime)
    token = card["portal_url"].rsplit("/", 1)[1]
    today = svc.local_today()
    short_file = tmp_path / "teaching.csv"
    short_file.write_bytes(_teaching_csv(today))
    light.store_upload_path("001", today, "test.csv", short_file, "test", is_test=True)
    now = datetime.now(timezone.utc)
    stamp = lambda dt: dt.isoformat().replace("+00:00", "Z")
    _gps(dbmod, stamp(now - timedelta(days=1)), stamp(now))
    with dbmod.db() as conn:
        dbmod.refresh_subject_ready(conn, "001", stamp(now))
    state = portal.portal_state(token)
    assert not state["readiness"]["gps_test_received"]
    assert state["lighting"]["quality"] == "insufficient" and state["lighting"]["test_passed"]
    assert state["progress"]["percent"] == 50
    _gps(dbmod, stamp(now), stamp(now))
    with dbmod.db() as conn:
        dbmod.refresh_subject_ready(conn, "001", stamp(now))
    state = portal.portal_state(token)
    assert state["readiness"]["ready"] and state["progress"]["percent"] == 100
    assert svc.list_subjects()[0]["gps_test_received"]
    short_file.write_bytes(b"not,a,lighting,file\n")
    light.store_upload_path("001", today, "bad.csv", short_file, "test", is_test=True)
    assert portal.portal_state(token)["lighting"]["test_passed"]  # Earlier successful practice still counts.


def test_history_tasks_and_final_morning_without_admin_click(runtime, monkeypatch):
    _, dbmod, _, _, _, _ = runtime
    import app.modules.participant.service as portal
    _subject(dbmod)
    token = portal.generate_portal_token("001")
    _clock(monkeypatch, portal, "2026-09-15T08:00:00")
    state = portal.portal_state(token)
    assert not state["field_reminders"]["morning_restart"]["show"]
    assert "无需开启" in state["notice"]
    assert state["study_day"] == 14
    assert any(f["date_local"] == "2026-09-01" and f["is_history"] for f in state["forms"])
    assert any(f["date_local"] == "2026-09-01" and f["is_history"] for f in state["lighting_tasks"])
    result = portal.submit_questionnaire(token, "morning", MORNING, "2026-09-01")
    retry = portal.submit_questionnaire(token, "morning", MORNING, "2026-09-01")
    assert retry["duplicate"] and retry["submitted_at_utc"] == result["submitted_at_utc"]
    assert not any(f["key"] == "morning" and f["date_local"] == "2026-09-01" for f in portal.portal_state(token)["forms"])
    with pytest.raises(ValueError, match="已经提交"):
        portal.submit_questionnaire(token, "morning", {**MORNING, "wake_time": "08:00"}, "2026-09-01")


def test_closeout_requires_final_tasks_and_no_pending_uploads(runtime):
    _, dbmod, _, _, svc, _ = runtime
    import app.modules.light.service as light
    _subject(dbmod)
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET final_end=end_date,awaiting_final_morning=1")
        for form in ("morning", "s2"):
            conn.execute("INSERT INTO questionnaire_responses(participant_id,date_local,study_day,form_key,answers_json,submitted_at_utc) VALUES('001','2026-09-14',14,?,'{}','now')", (form,))
    with pytest.raises(ValueError, match="最终睡前.*Lighting"):
        svc.complete_subject("001", {}, "pi")
    light.store_upload("001", "2026-09-14", "last.csv", b"Photopic Lux,Melanopic,Is Saturate\n" + b"100,80,No\n" * 7200, "pi")
    with dbmod.db() as conn:
        conn.execute("INSERT INTO questionnaire_responses(participant_id,date_local,study_day,form_key,answers_json,submitted_at_utc) VALUES('001','2026-09-14',14,'evening','{}','now')")
        conn.execute("INSERT INTO lighting_files(upload_uid,participant_id,date_local,original_filename,stored_path,file_size_bytes,sha256,uploaded_at_utc,parser_version,quality,upload_status) VALUES('pending','001','2026-09-13','earlier.csv','pending',0,'pending','now','v1','unreadable','uploaded')")
    assert svc.list_subjects()[0]["closeout"]["pending_uploads"][0]["upload_uid"] == "pending"
    with pytest.raises(ValueError, match="1 份"):
        svc.complete_subject("001", {}, "pi")
    with dbmod.db() as conn:
        assert conn.execute("SELECT status FROM study_subjects").fetchone()[0] == "running"
        conn.execute("UPDATE lighting_files SET upload_status='qc' WHERE upload_uid='pending'")
    assert svc.complete_subject("001", {}, "pi")["status"] == "completed"


def test_force_closeout_records_unresolved_tasks(runtime):
    _, dbmod, _, _, svc, _ = runtime
    _subject(dbmod)
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET final_end=end_date,awaiting_final_morning=1")
    with pytest.raises(ValueError, match="reason"):
        svc.complete_subject("001", {"force": True}, "pi")
    svc.complete_subject("001", {"force": True, "reason": "被试退出，最后记录无法补齐"}, "pi")
    with dbmod.db() as conn:
        detail = json.loads(conn.execute("SELECT detail_json FROM audit_log WHERE action='participant.closeout.force'").fetchone()[0])
        assert detail["reason"] == "被试退出，最后记录无法补齐"
        assert len(detail["unresolved"]["missing"]) == 4


def test_s0_cross_source_and_corrected_contact(runtime):
    _, _, idb, _, svc, _ = runtime
    import app.modules.questionnaire.s0_import as s0
    raw = lambda body: ("序号,您的年龄,您的性别,手机号,微信号\n" + body).encode()
    s0.import_s0("a.csv", raw("1,25,女,13800000001,alice\n"), "pi", "survey-a")
    with pytest.raises(ValueError, match="不能改归来源"):
        s0.import_s0("b.csv", raw("2,25,女,13800000001,alice\n"), "pi", "survey-b")
    with idb.identity_db() as conn:
        original = conn.execute("SELECT candidate_uid FROM candidates").fetchone()[0]
        conn.execute("UPDATE candidates SET phone='13800000009' WHERE candidate_uid=?", (original,))
    # The old, incorrect phone belongs to another person. It no longer binds
    # that person's row to the corrected candidate.
    s0.import_s0("c.csv", raw("1,25,女,13800000009,alice\n2,40,男,13800000001,bob\n"), "pi", "survey-a")
    with idb.identity_db() as conn:
        rows = conn.execute("SELECT candidate_uid,phone,s0_source_id FROM candidates ORDER BY source_seq").fetchall()
        assert len(rows) == 2 and rows[0]["candidate_uid"] == original
        assert rows[1]["candidate_uid"] != original and rows[1]["phone"] == "13800000001"
        assert conn.execute("SELECT COUNT(*) FROM s0_imports").fetchone()[0] == 2
    assert all(x["s0_source_id"] == "survey-a" for x in svc.list_candidates())


@pytest.mark.parametrize("database", ["db_path", "identity_db_path"])
def test_valid_bundle_can_replace_corrupt_current_database(monkeypatch, tmp_path, database):
    config, dbmod, _, bundles, _ = _stack(monkeypatch, tmp_path)
    _subject(dbmod)
    good = bundles.create_state_bundle(tmp_path / "good.zip")
    broken = b"damaged sqlite header from interrupted disk write"
    target = getattr(config.settings, database)
    target.write_bytes(broken)
    rollback, _ = bundles.restore_state_bundle(good, tmp_path / "backups")
    assert rollback.is_dir()
    assert (rollback / target.name).read_bytes() == broken
    with sqlite3.connect(config.settings.db_path) as conn:
        assert conn.execute("SELECT participant_id FROM study_subjects").fetchone()[0] == "001"


def test_bundle_export_rejects_wrong_key_and_restore_checks_source_first(monkeypatch, tmp_path):
    config, dbmod, _, bundles, _ = _stack(monkeypatch, tmp_path)
    _subject(dbmod)
    good = bundles.create_state_bundle(tmp_path / "good.zip")
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET portal_token_ciphertext=?", (Fernet(Fernet.generate_key()).encrypt(b"old-secret").decode(),))
    with pytest.raises(ValueError, match="cannot decrypt"):
        bundles.create_state_bundle(tmp_path / "bad-key.zip")
    assert not (tmp_path / "bad-key.zip").exists()
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    before = config.settings.db_path.read_bytes()
    with pytest.raises(ValueError, match="valid ZIP"):
        bundles.restore_state_bundle(bad, tmp_path / "backups")
    assert config.settings.db_path.read_bytes() == before
    rollback, _ = bundles.restore_state_bundle(good, tmp_path / "backups")
    assert rollback.is_dir()


def test_healthy_current_state_keeps_a_restorable_rollback(monkeypatch, tmp_path):
    config, dbmod, _, bundles, _ = _stack(monkeypatch, tmp_path)
    _subject(dbmod)
    good = bundles.create_state_bundle(tmp_path / "good.zip")
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET notes='before restoration'")
    rollback, _ = bundles.restore_state_bundle(good, tmp_path / "backups")
    assert rollback.is_file() and bundles.inspect_state_bundle(rollback)["counts"]["study_subjects"] == 1
    bundles.restore_state_bundle(rollback, tmp_path / "second-backups")
    with sqlite3.connect(config.settings.db_path) as conn:
        assert conn.execute("SELECT notes FROM study_subjects").fetchone()[0] == "before restoration"


def test_local_lighting_still_protects_other_environment_backup_bucket(runtime):
    config, *_ = runtime
    with pytest.raises(RuntimeError, match="other environment"):
        config.Settings(light_storage_backend="local", oss_bucket_test="test-private", oss_bucket_prod="prod-private", backup_oss_bucket="prod-private")


def test_first_day_late_start_is_explained_without_relaxing_valid_days(runtime, monkeypatch):
    _, dbmod, _, _, _, _ = runtime
    import app.modules.light.service as light
    _subject(dbmod, end="2026-09-01")
    import app.modules.acquisition_qc.service as qc
    _clock(monkeypatch, qc, "2026-09-03T08:00:00")
    with dbmod.db() as conn:
        conn.execute("INSERT INTO participants(participant_id,secret_salt,secret_hash,created_at_utc) VALUES('001','salt','hash','now')")
        for form in ("morning", "evening"):
            conn.execute("INSERT INTO questionnaire_responses(participant_id,date_local,study_day,form_key,answers_json,submitted_at_utc) VALUES('001','2026-09-01',1,?,'{}','now')", (form,))
        start = datetime(2026, 9, 1, tzinfo=timezone.utc)  # 08:00 local, normal first-day onboarding.
        for index in range(1920):
            stamp = (start + timedelta(seconds=30 * index)).isoformat().replace('+00:00', 'Z')
            cursor = conn.execute("INSERT INTO raw_events(participant_id,event_uid,message_type,received_at_utc,raw_json) VALUES('001',?,'location',?,'{}')", (stamp, stamp))
            conn.execute("INSERT INTO gps_locations(raw_event_id,participant_id,recorded_at_utc,received_at_utc,lat,lon) VALUES(?,'001',?,?,39.9,116.4)", (cursor.lastrowid, stamp, stamp))
    light.store_upload("001", "2026-09-01", "day.csv", b"Photopic Lux,Melanopic,Is Saturate\n" + b"100,80,No\n" * 7200, "pi")
    result = light.run_daily_qc("pi")
    assert len(result["rows"]) == 1  # No extra days after the scheduled end.
    assert [x["type"] for x in result["rows"][0]["issues"]] == ["first_day_partial"]
    with dbmod.db() as conn:
        assert conn.execute("SELECT valid_days FROM study_subjects").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM incidents WHERE status='open'").fetchone()[0] == 0
