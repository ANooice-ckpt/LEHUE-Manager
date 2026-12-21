import csv
import io
import json
import zipfile

from fastapi.testclient import TestClient

from test_web_admin import _reload_stack


EXPORT = "/api/v1/web/activity-diaries/export"
SUBJECT = "/api/v1/web/subjects/{}/activity-diaries"
NOW = "2026-09-03T00:30:00Z"


def test_activity_review_and_export(monkeypatch, tmp_path):
    _, dbmod, _, security, _, main = _reload_stack(monkeypatch, str(tmp_path))
    password = "synthetic-password-01"
    for username in ("ra", "pi"):
        security.create_admin_user(username, password, role=username)
    with dbmod.db() as conn:
        for pid, status in (("001", "running"), ("002", "completed"), ("003", "withdrawn")):
            conn.execute("""INSERT INTO study_subjects(participant_id,status,start_date,end_date,
                final_end,portal_token_ciphertext,created_at_utc,updated_at_utc)
                VALUES(?,?,'2026-09-01','2026-09-14',?,'must-stay-private',?,?)""",
                         (pid, status, "2026-09-01" if pid == "002" else "", NOW, NOW))
            for day in (1, 2):
                conn.execute("""INSERT INTO activity_diaries(participant_id,date_local,study_day,version,
                    mode,is_workday,template_date,segments_json,short_outings_json,outings_status,
                    client_started_at_utc,client_submitted_at_utc,submitted_at_utc,calendar_date_local,study_timezone)
                    VALUES(?,?,?,'activity_v1',?,1,?,?,?,'added',?,?,?,'2026-09-03','Asia/Shanghai')""",
                    (pid, f"2026-09-0{day}", day, "morning" if day == 2 else "evening",
                     "2026-09-01" if day == 2 else "",
                     json.dumps([dict(start=720, end=780, activity="work"),
                                 dict(start=1430, end=1450, activity="vehicle")]),
                     json.dumps([dict(hour=12, minutes=15)]), NOW, NOW, NOW))
        conn.execute("""UPDATE activity_diaries SET outings_status='none',short_outings_json='[]'
                        WHERE participant_id='002' AND study_day=1""")

    with TestClient(main.app) as client:
        assert client.get(SUBJECT.format("001")).status_code == 401
        assert client.get(EXPORT).status_code == 401
        assert client.post("/api/v1/web/login", json=dict(username="ra", password=password)).is_success
        assert client.get(EXPORT).status_code == 403
        response = client.get(SUBJECT.format("001"))
        assert response.headers["cache-control"] == "no-store"
        entries = response.json()
        assert [(e["participant_id"], e["study_day"]) for e in entries] == [("001", 2), ("001", 1)]
        assert entries[0]["template_date"] == "2026-09-01"
        assert entries[0]["mode"] == "morning"
        assert entries[0]["hours"][12]["work"] == 45
        assert "must-stay-private" not in response.text
        assert client.get(SUBJECT.format("003")).json() == []
        assert client.post("/api/v1/web/login", json=dict(username="pi", password=password)).is_success
        response = client.get(EXPORT)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-type"] == "application/zip"
        assert "attachment" in response.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            lines = bundle.read("activity_diaries.jsonl")
            assert b"must-stay-private" not in lines
            raw = [json.loads(line) for line in lines.splitlines()]
            hours = list(csv.DictReader(io.StringIO(bundle.read("activity_hours.csv").decode("utf-8-sig"))))
    # Final exposure day excludes later submitted records from analysis, without deleting them.
    assert [(r["participant_id"], r["study_day"]) for r in raw] == [("001", 1), ("001", 2), ("002", 1)]
    assert raw[1] == {k: v for k, v in entries[0].items() if k != "hours"}
    assert raw[1]["segments"][0] == dict(start=720, end=780, activity="work")
    assert len(hours) == 3 * 25
    assert hours[12]["outdoor"] == hours[12]["short_outdoor"] == "15"
    assert hours[0]["unreported"] == hours[50]["unreported"] == "60"
    assert hours[0]["no_outdoor_day"] == "0" and hours[50]["no_outdoor_day"] == "1"
    assert hours[0]["outdoor_status"] == "reported" and hours[50]["outdoor_status"] == "none"
    assert hours[0]["vehicle_status"] == "reported" and hours[0]["no_vehicle_day"] == "0"
    assert hours[0]["client_started_at_utc"] == NOW and hours[0]["client_submitted_at_utc"] == NOW
    assert hours[24]["participant_id"] == "001" and hours[24]["vehicle"] == "10"
    assert hours[24]["date_local"] == "2026-09-01" and hours[24]["clock_date"] == "2026-09-02"
    assert [i for i, row in enumerate(hours) if row["clock_overlap"] == "1"] == [24, 25]
    with dbmod.db() as conn:
        log = conn.execute("SELECT * FROM audit_log WHERE action='activity_diary.export'").fetchall()
        assert len(log) == 1 and log[0]["operator_username"] == "pi"
        assert json.loads(log[0]["detail_json"]) == {"diary_count": 3}
        assert conn.execute("SELECT count(*) FROM activity_diaries").fetchone()[0] == 6


def test_v2_explicit_zero_unreported_and_uncertain_vehicle_are_distinct(monkeypatch, tmp_path):
    _, dbmod, *_ = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.admin.activity import export_diaries

    with dbmod.db() as conn:
        conn.execute("""INSERT INTO study_subjects(participant_id,status,start_date,end_date,created_at_utc,updated_at_utc)
            VALUES('001','running','2026-09-01','2026-09-14',?,?)""", (NOW, NOW))
        for day, status in enumerate(("none", "unreported", "unknown"), start=1):
            conn.execute("""INSERT INTO activity_diaries(participant_id,date_local,study_day,version,
                mode,is_workday,segments_json,short_outings_json,outings_status,outdoor_status,vehicle_status,
                client_started_at_utc,client_submitted_at_utc,submitted_at_utc,calendar_date_local,study_timezone)
                VALUES('001',?,?,'activity_v2','evening',1,'[]','[]','none','none',?,?,?,?,'2026-09-03','Asia/Shanghai')""",
                (f"2026-09-0{day}", day, status, NOW, NOW, NOW))
    archive, total = export_diaries()
    assert total == 3
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        rows = list(csv.DictReader(io.StringIO(z.read("activity_hours.csv").decode("utf-8-sig"))))
    assert len(rows) == 72
    assert [(row["vehicle_status"], row["no_vehicle_day"]) for row in rows[::24]] == [
        ("none", "1"), ("unreported", "0"), ("unknown", "0")]
    assert all(row["no_outdoor_day"] == "1" and row["clock_overlap"] == "0" for row in rows)


def test_upgrade_preserves_v1_rows_and_is_idempotent(monkeypatch, tmp_path):
    import sqlite3
    _, dbmod, *_ = _reload_stack(monkeypatch, str(tmp_path))
    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE activity_diaries(version TEXT, outings_status TEXT);
            INSERT INTO activity_diaries VALUES('activity_v1', 'none');
        """)
        dbmod._ensure_diary_columns(conn)
        dbmod._ensure_diary_columns(conn)
        original = dict(conn.execute("SELECT * FROM activity_diaries").fetchone())
        assert original == dict(version="activity_v1", outings_status="none", outdoor_status=None, vehicle_status=None)
