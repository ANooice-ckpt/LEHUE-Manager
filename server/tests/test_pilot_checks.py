"""Synthetic teaching, clock-bin, and recruitment checks, without production state."""
import csv
import io
import zipfile
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from test_lighting_s0 import _teaching_csv
from test_web_admin import _reload_stack

DAY = "2026-09-10"
EXPORT = "/api/v1/web/lighting/hourly-export"


def test_s0_reference_answers_and_ambiguous_old_bins(monkeypatch, tmp_path):
    _, _, identity, _, admin, _ = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.questionnaire import s0_import as s0
    header = "序号,年龄,性别,手机系统,是否愿意参加本批次设备研究（无现金补贴）,固定工位,自然光是否充足,手机号\n"
    raw = header + (
        "1,20,男,Android,不愿意,无固定主要位置,较多,\n"
        "2,30,女,Android,不愿意,50%–75%,较多,\n"
        "3,30,女,Android,愿意,50% 至不足 75%,很少,13800000003\n"
        "4,40,男,iOS,需要了解后再决定,至少75%,一般,13800000004\n"
        "5,35,女,iOS,愿意,不足50%,较少,13800000005\n"
    )
    s0.import_s0("zero.csv", raw.encode(), "pi", "pilot")
    with identity.identity_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == 5
        assert conn.execute("SELECT COUNT(*) FROM candidates WHERE phone=''").fetchone()[0] == 2
        # Previously-derived groups must not leak back into the current filter.
        conn.execute("UPDATE candidates SET exposure_mechanism='固定位置主导 × 日光可达',phone='Android' WHERE source_seq='2'")
    by_seq = {r["source_seq"]: r for r in admin.list_candidates()}
    assert by_seq["1"]["reference_only"] and not by_seq["1"]["phone"]
    assert by_seq["2"]["reference_only"] and not by_seq["2"]["phone"]
    assert not by_seq["1"]["exposure_mechanism"] and not by_seq["2"]["exposure_mechanism"]
    assert by_seq["3"]["exposure_mechanism"] == "非固定位置主导 × 日光受限"
    assert by_seq["4"]["exposure_mechanism"] == "固定位置主导 × 日光可达"
    assert by_seq["5"]["exposure_mechanism"] == "非固定位置主导 × 日光受限"
    with pytest.raises(ValueError, match="不参与"):
        admin.promote_candidate(by_seq["1"]["candidate_uid"], {"participant_id": "001"}, "pi")
    assert not s0._mapped({"手机系统":"Android"})["phone"]
    assert not s0._stable_keys("", "Android", "")


def test_teaching_format_and_sampling(monkeypatch, tmp_path):
    _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.light.service import parse_light_path
    path = tmp_path / "test.csv"

    def check(data):
        path.write_bytes(data)
        return parse_light_path(path.name, path, DAY, is_test=True)["parse_error"]

    for seconds in (8, 10, 12):
        assert check(_teaching_csv(DAY, seconds)) == ""
    for seconds in (1, 7, 13, 60):
        assert "10 秒" in check(_teaching_csv(DAY, seconds))
    assert check(_teaching_csv(DAY, 0))
    assert check(_teaching_csv("2026-09-09"))
    assert check(_teaching_csv(DAY).replace(b",No,", b",Yes,", 1))
    assert check(_teaching_csv(DAY).replace(b"0.001", b"", 1))
    assert check(_teaching_csv(DAY).replace(b"Time,", b"Label,"))
    assert check(_teaching_csv(DAY).replace(b"100,80", b"100,"))


def _raw():
    start = datetime.fromisoformat(DAY + "T07:00:00")
    header = _teaching_csv(DAY).splitlines()[0].decode()
    rows = [header]
    for i in range(7200):
        t = start + timedelta(seconds=10*i)
        rows.append(f"{t},100,80,{'Yes' if 12 <= t.hour < 14 else 'No'}" + ",0.001"*16)
    rows.append(rows[1])  # an exact duplicate must not generate more coverage
    return "\n".join(rows).encode()


def _csv(bundle, name):
    return list(csv.DictReader(io.StringIO(bundle.read(name).decode("utf-8-sig"))))


def test_hourly_qc_bins_permissions_and_history(monkeypatch, tmp_path):
    _, db, _, security, _, main = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.light import service as light
    password = "synthetic-password-01"
    for username in ("ra", "pi"):
        security.create_admin_user(username, password, role=username)
    with db.db() as conn:
        for pid in ("001", "002", "003"):
            conn.execute("""INSERT INTO study_subjects(participant_id,status,start_date,end_date,
            created_at_utc,updated_at_utc) VALUES(?,'running','2026-09-01','2026-09-14','now','now')""", (pid,))
    result = light.store_upload("001", DAY, "private.csv", _raw(), "pi")
    assert light.is_eligible(result) and result["records_valid"] == 6480
    assert "hourly_qc" not in result
    short = _teaching_csv(DAY)
    light.store_upload("001", DAY, "partial.csv", short, "pi")
    light.store_upload("002", DAY, "withdrawn.csv", short, "pi")
    legacy = light.store_upload("003", DAY, "older.csv", short, "pi")
    path = tmp_path / "practice.csv"
    path.write_bytes(_teaching_csv(DAY, 11))
    light.store_upload_path("001", DAY, "practice.csv", path, "pi", is_test=True)
    with db.db() as conn:
        conn.execute("UPDATE study_subjects SET status='withdrawn' WHERE participant_id='002'")
        conn.execute("UPDATE study_subjects SET status='completed',final_end=? WHERE participant_id='003'", (DAY,))
        conn.execute("DELETE FROM lighting_hourly_qc WHERE upload_uid=?", (legacy["upload_uid"],))
    with TestClient(main.app) as client:
        assert client.get(EXPORT).status_code == 401
        assert client.post("/api/v1/web/login", json=dict(username="ra", password=password)).is_success
        assert client.get(EXPORT).status_code == 403
        assert client.post("/api/v1/web/login", json=dict(username="pi", password=password)).is_success
        response = client.get(EXPORT)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            files = _csv(bundle, "lighting_files.csv")
            hours = _csv(bundle, "lighting_hours.csv")
            assert b"private.csv" not in bundle.read("lighting_files.csv")
        assert [(f["participant_id"],f["eligible"],f["preferred"],f["hourly_status"]) for f in files] == [
            ("001","1","1","available"), ("001","0","0","available"), ("003","0","1","legacy")]
        hh = [h for h in hours if h["upload_uid"]==result["upload_uid"]]
        assert len(hh) == 27 and len(hours) == 27+24
        assert hh[0]["missing_bins"] == "360" and hh[7]["spectrum_bins"] == "360"
        assert hh[7]["longest_spectrum_gap_seconds"] == "0"
        assert hh[12]["saturated_bins"] == "360" and hh[12]["spectrum_bins"] == "0"
        assert hh[13]["longest_spectrum_gap_seconds"] == "3600" and hh[13]["missing_bins"] == "0"
        assert hh[24]["clock_hour"] == "0" and hh[24]["clock_date"] == "2026-09-11"
        assert sum(int(h["spectrum_bins"]) for h in hh) == 6480
        light.rerun_qc(legacy["upload_uid"])
        with zipfile.ZipFile(io.BytesIO(client.get(EXPORT).content)) as bundle:
            assert _csv(bundle, "lighting_files.csv")[-1]["hourly_status"] == "available"
