"""Synthetic daily submissions should work with the normal PI views and exports."""

from datetime import date, datetime, timezone
import io
import json
from zoneinfo import ZoneInfo
import zipfile

import pytest

from test_web_admin import _reload_stack


def test_local_demo_forms(monkeypatch, tmp_path):
    monkeypatch.setenv("STUDY_TIMEZONE", "Asia/Shanghai")
    monkeypatch.setenv("QUESTIONNAIRE_EVENING_CUTOFF_HOUR", "12")
    _, dbm, _, _, admin, _ = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.admin import activity, workbench
    from scripts.demo_forms import seed_forms, wake_minute

    now = datetime(2026, 12, 29, 22, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(workbench, "clock", lambda: now)
    subjects = [
        dict(
            participant_id="806",
            status="running",
            start_date="2026-12-17",
            end_date="2026-12-30",
            morning_missing=5,
            evening_missing=3,
            light_review=9,
        ),
        dict(participant_id="807", status="running", start_date="2026-12-29", end_date="2027-01-11"),
        dict(
            participant_id="811",
            status="running",
            start_date="2026-12-15",
            end_date="2026-12-28",
            awaiting_final_morning=1,
            s2_missing=True,
        ),
        dict(
            participant_id="812",
            status="completed",
            start_date="2026-12-15",
            end_date="2026-12-28",
            report_preference="yes",
        ),
    ]
    with dbm.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(RuntimeError, match="marked"):
            seed_forms(conn, subjects, now)
        (tmp_path / ".lehue-local-demo").touch()
        conn.executemany(
            """INSERT INTO study_subjects(participant_id,status,start_date,end_date,
            created_at_utc,updated_at_utc) VALUES(:participant_id,:status,:start_date,:end_date,'now','now')""",
            subjects,
        )
        conn.execute("SAVEPOINT before_waking")
        seed_forms(conn, subjects, now.replace(hour=5))
        assert not conn.execute(
            "SELECT 1 FROM questionnaire_responses WHERE calendar_date_local='2026-12-29'"
        ).fetchone()
        conn.execute("ROLLBACK TO before_waking")
        conn.execute("RELEASE before_waking")
        seed_forms(conn, subjects, now)
        assert conn.in_transaction

    payload, count = admin.questionnaire_export()
    rows = [json.loads(line) for line in payload.splitlines()]
    assert count == len(rows)
    assert all(
        r["form_version"] == "formal_v2"
        and datetime.fromisoformat(r["submitted_at_utc"].replace("Z", "+00:00")) <= now.astimezone(timezone.utc)
        for r in rows
    )
    assert {r["moment_status"] for r in rows} == {"in_window", "missed", ""}
    assert [(r["participant_id"], r["answers"]["report_preference"]) for r in rows if r["form_key"] == "s2"] == [
        ("812", "yes")
    ]
    assert [(r["participant_id"], r["form_key"]) for r in rows if r["date_local"] == "2026-12-29"] == [
        ("807", "evening")
    ]
    for r in rows:
        if r["form_key"] == "morning":
            minutes = wake_minute(r["participant_id"], date.fromisoformat(r["wake_date_local"]))
            assert r["answers"]["wake_time"] == f"{minutes // 60:02}:{minutes % 60:02}"
    days = workbench.timeline("806")["days"]
    assert not days[4]["morning"] and not days[2]["evening"]
    assert days[8]["wear"] == ["light_off"]
    assert any(d["diary"] for d in days)
    diaries = activity.subject_diaries("812")
    assert {d["mode"] for d in diaries} == {"morning", "evening"}
    assert all(len(d["hours"]) == 24 and d["version"] == "activity_v2" for d in diaries)
    payload, count = activity.export_diaries()
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert len(archive.read("activity_diaries.jsonl").splitlines()) == count > 0
        assert len(archive.read("activity_hours.csv").splitlines()) == 24 * count + 1
