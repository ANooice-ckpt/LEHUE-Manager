"""Exercise synthetic data through the normal read models in an isolated directory."""

from datetime import datetime, timedelta
import json
from zoneinfo import ZoneInfo

import pytest

from test_web_admin import _reload_stack


def test_demo_acquisition_is_real_qc_and_local_only(tmp_path, monkeypatch):
    monkeypatch.setenv("LIGHT_STORAGE_BACKEND", "local")
    monkeypatch.setenv("STUDY_TIMEZONE", "Asia/Shanghai")
    config, dbm, *_ = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.gps import service as gps
    from app.modules.light import service as light
    from app.modules.acquisition_qc import service as qc
    from scripts.demo_acquisition import seed_acquisition, seed_teaching, append_demo_fix

    now = datetime(2026, 12, 21, 20, 15, tzinfo=ZoneInfo("Asia/Shanghai"))
    before = gps.iso_utc(now - timedelta(minutes=90))
    people = []
    with dbm.db() as conn:
        with pytest.raises(RuntimeError, match="marked"):
            seed_acquisition(conn, [], now)
        (tmp_path / ".lehue-local-demo").touch()
        for i, mode in enumerate(("live", "offline", "stale", "backfilling", "never", "teaching")):
            pid = str(810 + i)
            conn.execute(
                "INSERT INTO participants(participant_id,secret_salt,secret_hash,created_at_utc) VALUES(?,'','',?)",
                (pid, before),
            )
            if mode == "teaching":
                conn.execute(
                    """INSERT INTO study_subjects(participant_id,preparation_started_at_utc,created_at_utc,
                             updated_at_utc,pack_id) VALUES(?,?,?,?,'D01')""",
                    (pid, before, before, before),
                )
                seed_teaching(conn, pid, now)
                assert (
                    conn.execute("SELECT status FROM study_subjects WHERE participant_id=?", (pid,)).fetchone()[0]
                    == "ready"
                )
                continue
            start = "2026-12-17" if i == 0 else "2026-12-21"
            end = "2026-12-30"
            conn.execute(
                """INSERT INTO study_subjects(participant_id,status,start_date,end_date,created_at_utc,
                         updated_at_utc) VALUES(?,'running',?,?,?,?)""",
                (pid, start, end, before, before),
            )
            people.append(
                dict(
                    participant_id=pid,
                    start_date=start,
                    end_date=end,
                    gps=mode,
                    light_review=2,
                    light_missing=3,
                    gps_gap=2,
                )
            )
        conn.execute(
            """INSERT INTO participants(participant_id,secret_salt,secret_hash,created_at_utc)
                     VALUES('816','','',?)""",
            (before,),
        )
        conn.execute(
            """INSERT INTO study_subjects(participant_id,status,start_date,end_date,final_end,
                     exposure_ended_at_utc,created_at_utc,updated_at_utc)
                     VALUES('816','completed','2026-12-19','2026-12-20','2026-12-20','2026-12-20T15:50:00Z',?,?)""",
            (before, before),
        )
        completed = dict(participant_id="816", start_date="2026-12-19", end_date="2026-12-20")
        seed_acquisition(conn, [*people, completed], now)
        for p in people:
            assert gps.latest_online_state(conn, p["participant_id"], now)["status"] == p["gps"]
        assert append_demo_fix(conn, "810", now)
        assert not append_demo_fix(conn, "810", now)
        assert append_demo_fix(conn, "813", now, backfill=True)
        assert gps.latest_online_state(conn, "813", now)["status"] == "backfilling"
        conn.execute("UPDATE study_subjects SET awaiting_final_morning=1 WHERE participant_id='813'")
        assert not append_demo_fix(conn, "813", now + timedelta(minutes=3), backfill=True)
        rows = conn.execute("""SELECT * FROM lighting_files f JOIN lighting_hourly_qc q USING(upload_uid)
                               WHERE f.participant_id='810' ORDER BY f.date_local""").fetchall()
        assert len(rows) == 3 and light.is_eligible(dict(rows[0]))
        assert len(json.loads(rows[0]["hours_json"])) > 24
        assert "20" in qc.light_diagnostics(dict(rows[1]))["light_warning"]
        previous, final = conn.execute(
            "SELECT * FROM lighting_files WHERE participant_id='816' ORDER BY date_local"
        ).fetchall()
        assert light.is_eligible(dict(previous)) and light.is_eligible(dict(final))
        assert previous["record_end"] < final["record_start"] < final["record_end"] < "2026-12-20T23:50:00"
        assert previous["record_end"].startswith("2026-12-20") and previous["date_local"] == "2026-12-19"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert conn.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0] == sum(
            len(f.read_bytes().splitlines()) for f in config.settings.raw_archive_dir.glob("*.jsonl")
        )
    reports = qc.daily_qc_rows(participant_id="810", now_local=now)
    assert reports[0]["gps"] and not reports[1]["gps"]
    assert reports[2]["lighting"] == "missing"
    assert light.rerun_qc(rows[0]["upload_uid"])["quality"] == "valid"
    assert light.export_hourly_qc()[1] == 5


def test_demo_refuses_an_existing_database_and_uses_the_correct_loopback_port(tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    root = tmp_path / "workbench-demo-check"
    monkeypatch.setenv("LOAD_TEST_SEED", "false")
    monkeypatch.setenv("LIGHT_STORAGE_BACKEND", "local")
    monkeypatch.setenv("LEHUE_LOCAL_PORT", "18096")
    config, *_ = _reload_stack(monkeypatch, str(root))
    from app.core import owntracks, traccar
    from app.modules.admin import router
    from scripts import workbench_demo as demo

    for module in (demo, owntracks, traccar):
        monkeypatch.setattr(module, "settings", config.settings)
    for client in (owntracks, traccar):
        assert client.gps_endpoint().startswith("http://127.0.0.1:18096/")
    user = SimpleNamespace(username="trial", display_name="Trial", role="pi", csrf_token="test")
    assert not router.me(user)["local_demo"]
    (root / ".lehue-local-demo").write_text("test", encoding="utf-8")
    assert router.me(user)["local_demo"]
    with pytest.raises(FileExistsError):
        demo.create()
    with pytest.raises(RuntimeError, match="completed synthetic"):
        demo.serve()
    monkeypatch.setattr(demo, "settings", replace(config.settings, load_test_seed=True))
    with pytest.raises(RuntimeError, match="separate"):
        demo.create()
    assert (root / ".lehue-local-demo").read_text(encoding="utf-8") == "test"
