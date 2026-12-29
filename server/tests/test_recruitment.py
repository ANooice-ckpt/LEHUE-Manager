"""Synthetic candidate cohorts and operator-only personal report progress."""
import pytest
from fastapi.testclient import TestClient

from test_web_admin import _reload_stack


def test_decline_blocks_stale_assignment_until_explicit_reconfirmation(monkeypatch, tmp_path):
    _, db, identities, _, svc, _ = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.admin.recruitment import summary
    uid = svc.add_candidate({"name": "Synthetic", "age_group": "24", "phone": "mock-phone"}, "alice")
    original = svc.list_candidates()[0]
    old_form = {"participant_id": "001", "expected_updated_at_utc": original["updated_at_utc"],
                "contact_revision": original["contact_revision"]}
    svc.add_candidate_contact(uid, {"outcome": "declined", "contact_revision": 0}, "bob")
    declined = svc.list_candidates()[0]
    assert declined["reference_only"] and declined["can_reconfirm"]
    assert not declined["phone"] and not declined["name"]
    assert summary()["totals"]["reference"] == 1
    for form in (old_form, {"participant_id": "001"}, dict(old_form, contact_revision=declined["contact_revision"])):
        with pytest.raises(ValueError, match="已拒绝"):
            svc.promote_candidate(uid, form, "alice")
    with db.db() as conn, identities.identity_db() as intake:
        assert not conn.execute("SELECT 1 FROM study_subjects").fetchone()
        assert not intake.execute("SELECT linked_participant_id FROM candidates").fetchone()[0]

    revision = declined["contact_revision"]
    with pytest.raises(ValueError, match="已拒绝"):
        svc.add_candidate_contact(uid, {"outcome": "scheduled", "contact_revision": revision}, "alice")
    with pytest.raises(ValueError, match="新的联系记录"):
        svc.add_candidate_contact(uid, {"outcome": "reconfirmed", "contact_revision": 0}, "alice")
    svc.add_candidate_contact(uid, {"outcome": "reconfirmed", "contact_revision": revision}, "bob")
    current = svc.list_candidates()[0]
    assert current["phone"] == "mock-phone" and not current["reference_only"]
    assert not current["can_reconfirm"]
    with pytest.raises(ValueError, match="新的联系记录"):
        svc.promote_candidate(uid, old_form, "alice")
    assert svc.promote_candidate(uid, dict(old_form, contact_revision=current["contact_revision"]), "alice") == "001"
    with identities.identity_db() as conn:
        events = conn.execute("SELECT outcome,operator_username FROM contact_logs ORDER BY id")
        assert [tuple(r) for r in events] == [("declined", "bob"), ("reconfirmed", "bob")]


def test_minors_reference_only_and_exceptions_keep_reviewable_answers(monkeypatch, tmp_path):
    _, _, identities, _, svc, _ = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.questionnaire import s0_import as s0
    for label in ("18岁以下", "１７ 周岁", "未满18周岁", "17.0", "12–17", "< 18", "≤17岁"):
        assert s0.underage(label)
    for label in ("18岁", "18–24岁", "18–20", "未知", "17-19", "45+", "55岁以上"):
        assert not s0.underage(label)
    text = (
        "序号,您的年龄,您的性别,您目前是否主要在北京市工作、学习或生活,您目前的日常作息更接近哪种,是否愿意参与设备实验,手机号\n"
        "1,18岁以下,女,是,日间固定作息为主,愿意,13800000001\n"
        "2,25–34岁,女,否,夜班或倒班为主,需要了解后再决定,13800000002\n"
        "3,45–54岁,男,是,日间弹性作息为主,愿意,13800000003\n"
    )
    s0.import_s0("test.csv", text.encode(), "pi")
    rows = {x["source_seq"]: x for x in svc.list_candidates()}
    assert rows["1"]["reference_only"] and rows["1"]["underage"]
    with identities.identity_db() as conn:
        assert conn.execute("SELECT age_group FROM candidates WHERE source_seq='1'").fetchone()[0] == "18岁以下"
    with pytest.raises(ValueError, match="未满 18"):
        svc.promote_candidate(rows["1"]["candidate_uid"], {"participant_id":"001"}, "pi")
    with pytest.raises(ValueError, match="勿联系"):
        svc.add_candidate_contact(rows["1"]["candidate_uid"], {"outcome":"declined"}, "ra")
    with pytest.raises(ValueError, match="勿联系"):
        svc.add_candidate_contact(rows["1"]["candidate_uid"], {"outcome":"reconfirmed"}, "ra")
    assert not rows["2"]["reference_only"] and len(rows["2"]["review_items"]) == 3
    assert not rows["3"]["review_items"]
    uid = rows["3"]["candidate_uid"]
    contact = {"outcome": "follow_up", "contact_revision": rows["3"]["contact_revision"]}
    svc.add_candidate_contact(uid, contact, "ra")
    with pytest.raises(ValueError, match="新的联系记录"):
        svc.add_candidate_contact(uid, contact, "pi")
    # Snapshot retracts the previously available adult. A stale modal must not enroll them.
    s0.import_s0("later.csv", "\n".join(text.splitlines()[:3]).encode(), "pi")
    with pytest.raises(ValueError, match="最新问卷"):
        svc.promote_candidate(uid, {"participant_id":"003"}, "pi")


def test_summary_uses_distinct_candidate_links_and_operational_evidence(monkeypatch, tmp_path):
    _, db, _, _, svc, _ = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.admin.recruitment import summary
    from app.modules.questionnaire import s0_import as s0
    text = (
        "序号,年龄,性别,身份,是否愿意参与设备实验,手机号,固定工位,自然光是否充足\n"
        "1,25–34岁,女,其他,不愿意,,至少75%,很少\n"
        "2,45–54岁,男,本科生或课程型学生,愿意,13800000002,至少75%,较多\n"
        "3,30–39,男,其他,愿意,13800000003,无固定主要位置,较多\n"
        "4,35–44岁,女,一般室内工作者,愿意,13800000004,不足50%,较少\n"
        "5,18–24岁,女,研究生或科研人员,愿意,13800000005,50%–75%,较多\n"
        "5,18–24岁,女,研究生或科研人员,愿意,13800000005,50%–75%,较多\n"
    )
    assert s0.import_s0("test.csv", text.encode(), "pi", "pilot")["imported"] == 6
    assert s0.import_s0("test.csv", text.encode(), "pi", "pilot")["duplicate"]
    rows = {x["source_seq"]: x for x in svc.list_candidates()}
    assert rows["2"]["imported"]
    svc.update_candidate(rows["2"]["candidate_uid"], {"source": "现场招募"}, "pi")
    assert next(x for x in svc.list_candidates() if x["source_seq"] == "2")["source"] == rows["2"]["source"]
    for seq in ("2", "3", "4"):
        svc.promote_candidate(rows[seq]["candidate_uid"], {"participant_id":seq.zfill(3)}, "pi")
    with db.db() as conn:
        conn.execute("""UPDATE study_subjects SET status='running',start_date='2026-09-01',
                        phone_checked_at_utc='2026-08-31T03:00:00Z'""")
        conn.execute("UPDATE study_subjects SET status='completed',logistics_status='returned' WHERE participant_id='002'")
        conn.execute("UPDATE study_subjects SET status='withdrawn' WHERE participant_id='004'")
    svc.add_candidate({"name":"mock name", "source":"现场招募"}, "ra")
    info = summary(source="S0 / pilot")
    n = info["totals"]
    assert (n["snapshot"], n["reference"], n["willing"], n["contactable"]) == (5,1,4,1)
    assert (n["assigned"], n["checked"], n["started"], n["withdrawn"], n["completed"], n["returned"]) == (3,3,3,1,1,1)
    sample = info["enrolled"]
    assert sample["total"] == sample["autumn"] == 2
    assert sample["age35_unknown"] == sample["age35"] == sample["age45"] == 1
    assert sample["fixed_access"] == sample["joint_unknown"] == 1
    assert sample["student"] == sample["identity_unknown"] == 1
    assert "1380000" not in repr(info) and "mock name" not in repr(info)
    assert summary()["totals"]["candidates"] == 6
    assert "batches" not in info
    assert not summary(source="手工 / 现场招募")["reports"]
    assert [r["id"] for r in info["reports"]] == ["002","003"]
    # A candidate removed from a new cumulative snapshot retains their linked history.
    s0.import_s0("later.csv", "\n".join(text.splitlines()[:2]).encode(), "pi", "pilot")
    assert summary()["totals"]["snapshot"] == 1
    assert summary()["totals"]["started"] == 3


def test_only_final_s2_provides_report_default_and_manual_decisions_win(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from fastapi import HTTPException
    _, db, _, _, _, _ = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.admin.recruitment import summary, update_report
    operator = SimpleNamespace(username="ra")
    with db.db() as conn:
        for pid, day, answers in (
            ("001", "14", '{"report_preference":"yes","final_feedback":"private text"}'),
            ("002", "14", '{"report_preference":"no"}'),
            ("003", "13", '{"report_preference":"yes"}'),
            ("004", "14", 'broken'),
            ("005", "14", '{"report_preference":"other"}'),
        ):
            conn.execute("""INSERT INTO study_subjects(participant_id,status,final_end,created_at_utc,updated_at_utc)
                            VALUES(?,'completed','2026-09-14','now','now')""", (pid,))
            conn.execute("""INSERT INTO questionnaire_responses(participant_id,date_local,form_key,answers_json,submitted_at_utc)
                            VALUES(?,?,'s2',?,'now')""", (pid, "2026-09-" + day, answers))
    info = summary()
    assert "private text" not in repr(info)
    assert info["totals"]["requested"] == 1
    assert [(x["status"], x["from_s2"]) for x in info["reports"]] == [
        ("requested", True), ("declined", True), ("unknown", False), ("unknown", False), ("unknown", False)
    ]
    with db.db() as conn:
        assert not conn.execute("SELECT * FROM participant_report_status").fetchall()
    with pytest.raises(HTTPException) as stale:
        update_report("002", {"status": "delivered", "expected_status": "unknown", "revision": 0}, operator)
    assert stale.value.status_code == 409
    update_report("001", {"status": "delivered", "expected_status": "requested", "revision": 0}, operator)
    update_report("002", {"status": "unknown", "expected_status": "declined", "revision": 0}, operator)
    info = summary()
    assert info["totals"]["delivered"] == 1
    assert [x["status"] for x in info["reports"][:2]] == ["delivered", "unknown"]
    assert not any(x["from_s2"] for x in info["reports"])


def test_report_progress_permissions_races_and_migration(monkeypatch, tmp_path):
    _, db, _, security, svc, main = _reload_stack(monkeypatch, str(tmp_path))
    pw = "synthetic-password-01"
    for role in ("ra","pi"):
        security.create_admin_user(role,pw,role=role)
    uid = svc.add_candidate({"phone":"13800000001"}, "pi")
    svc.promote_candidate(uid, {"participant_id":"001"}, "pi")
    with db.db() as conn:
        conn.execute("UPDATE study_subjects SET status='running'")
    with TestClient(main.app) as client:
        url = "/api/v1/web/recruitment"
        edit = url + "/reports/001"
        assert client.get(url).status_code == 401
        for role in ("pi","ra"):
            user = client.post("/api/v1/web/login", json=dict(username=role,password=pw)).json()
            headers = {"X-CSRF-Token":user["csrf_token"]}
            assert client.get("/api/v1/web/candidates").json()[0]["phone"] == "13800000001"
            assert client.get("/api/v1/web/subjects").json()[0]["phone"] == "13800000001"
        body = {"status":"requested", "revision":0}
        assert client.post(edit,json=body).status_code == 403
        assert client.post(edit,json=body,headers=headers).json()["revision"] == 1
        assert client.post(edit,json=body,headers=headers).json()["revision"] == 1
        assert client.post(edit,json={"status":"declined","revision":0},headers=headers).status_code == 409
        delivered = {"status":"delivered", "revision":1}
        assert client.post(edit,json=delivered,headers=headers).status_code == 409
        with db.db() as conn:
            conn.execute("UPDATE study_subjects SET status='completed'")
        assert client.post(edit,json=delivered,headers=headers).json()["revision"] == 2
        db.init_db()
        response = client.get(url).json()
        assert response["totals"]["delivered"] == response["totals"]["requested"] == 1
        assert response["reports"][0]["status"] == "delivered"
        with db.db() as conn:
            assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='participant.report_status'").fetchone()[0] == 2
            assert conn.execute("SELECT status FROM study_subjects").fetchone()[0] == "completed"


def test_stale_candidate_edit_and_reservation_are_rejected(monkeypatch, tmp_path):
    _, _, _, _, svc, _ = _reload_stack(monkeypatch, str(tmp_path))
    uid = svc.add_candidate({"name":"a","phone":"13800000009"}, "pi")
    first = svc.list_candidates()[0]["updated_at_utc"]
    svc.update_candidate(uid, {"name":"b","expected_updated_at_utc": first}, "ra")
    with pytest.raises(ValueError, match="资料已变化"):
        svc.update_candidate(uid, {"name":"c","expected_updated_at_utc": first}, "pi")
    with pytest.raises(ValueError, match="资料已变化"):
        svc.promote_candidate(uid, {"participant_id":"003","expected_updated_at_utc": first}, "pi")
    with pytest.raises(ValueError, match="预约结束"):
        svc.promote_candidate(uid, {"participant_id":"003","expected_start":"2026-10-02","expected_end":"2026-09-20"}, "pi")
    assert svc.list_candidates()[0]["name"] == "b"
    assert not svc.list_subjects()


def test_recruitment_conflict_counts_stay_explicit(monkeypatch, tmp_path):
    _, db, _, _, admin, _ = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.admin.recruitment import summary
    uid = admin.add_candidate({"name":"record"}, "pi")
    admin.promote_candidate(uid, {"participant_id":"001"}, "pi")
    with db.db() as conn:
        conn.execute("DROP INDEX idx_subject_candidate_uid")
        conn.execute("""INSERT INTO study_subjects(participant_id,candidate_uid,status,created_at_utc,updated_at_utc)
                        VALUES('002',?,'running','now','now')""", (uid,))
        conn.execute("""INSERT INTO study_subjects(participant_id,status,created_at_utc,updated_at_utc)
                        VALUES('003','completed','now','now')""")
    result = summary()
    assert result["conflicts"] == 1
    assert result["totals"]["assigned"] == 1
    assert result["completed"]["season_unknown"] == result["completed"]["identity_unknown"] == 1
    assert result["sources"] == ["无候选关联"]
