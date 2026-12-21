"""Correction, cancellation and retry boundaries for one immutable lighting file."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from test_lighting_s0 import _teaching_csv

from test_p0_lighting_identity import (
    DAY, NEXT_DAY, _oss, _prepare, _put_complete, _rows, full_day, runtime,
)


@pytest.mark.parametrize("sent", [False, True])
def test_wrong_day_abandon_frees_only_inactive_reservation(monkeypatch, runtime, full_day, tmp_path, sent):
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    wrong = _prepare(light, full_day, NEXT_DAY)
    if sent:
        storage.save(full_day, _rows(dbmod)[0]["object_key"])
        assert _prepare(light, full_day, NEXT_DAY)["status"] == "uploaded"
    with pytest.raises(ValueError, match=NEXT_DAY):
        _prepare(light, full_day, DAY)
    light.abandon_pending(wrong["upload_uid"], "pi", "选错了任务")
    abandoned, = _rows(dbmod)
    correct = _prepare(light, full_day, DAY)
    assert correct["upload_uid"] != wrong["upload_uid"]
    with pytest.raises(ValueError, match=DAY):
        _prepare(light, full_day, NEXT_DAY)
    with pytest.raises(ValueError):
        light.complete_direct_upload("001", wrong["upload_uid"])
    assert light.is_eligible(_put_complete(light, dbmod, storage, full_day, correct))
    with pytest.raises(ValueError, match=DAY):
        light.store_upload_path("001", NEXT_DAY, full_day.name, full_day, "admin:pi")
    assert _rows(dbmod)[0] == abandoned
    if sent:
        assert storage._path(abandoned["object_key"]).read_bytes() == full_day.read_bytes()
    assert sum(light.is_eligible(r) for r in _rows(dbmod)) == 1


def test_abandoned_day_competes_with_new_day_only_one_wins(monkeypatch, runtime, full_day, tmp_path):
    _, dbmod, light = runtime
    _oss(monkeypatch, runtime, tmp_path)
    wrong = _prepare(light, full_day, NEXT_DAY)
    light.abandon_pending(wrong["upload_uid"], "pi", "选错了任务")
    start = Barrier(2)

    def reserve(day):
        start.wait(timeout=10)
        try:
            return _prepare(light, full_day, day)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, [DAY, NEXT_DAY]))
    assert sum(bool(item) for item in results) == 1
    assert sum(r["upload_status"] == "pending" for r in _rows(dbmod)) == 1


def _prepare_again(dbmod):
    clock = datetime.now(timezone.utc)
    old = (clock - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    new = (clock - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='scheduled',preparation_started_at_utc=? WHERE participant_id='001'", (new,))
        conn.execute("""UPDATE lighting_files SET prepared_at_utc=?,
                     uploaded_at_utc=CASE WHEN uploaded_at_utc='' THEN '' ELSE ? END""", (old, old))
    return new


@pytest.mark.parametrize("direct", [False, True])
def test_past_teaching_qc_is_not_a_success_for_new_preparation(monkeypatch, runtime, full_day, tmp_path, direct):
    from app.modules.study.readiness import preparation_results
    _, dbmod, light = runtime
    if direct:
        storage = _oss(monkeypatch, runtime, tmp_path)
        prepare = lambda: _prepare(light, full_day, DAY, is_test=True)
        _put_complete(light, dbmod, storage, full_day, prepare())
    else:
        prepare = lambda: light.store_upload_path("001", DAY, full_day.name, full_day, "pi", is_test=True)
        prepare()
    new = _prepare_again(dbmod)
    before = _rows(dbmod)
    with pytest.raises(ValueError, match="重新录制"):
        prepare()
    with dbmod.db() as conn:
        assert preparation_results(conn, "001", new)[1] is None
    assert _rows(dbmod) == before
    full_day.write_bytes(_teaching_csv(DAY))
    current = prepare()
    if direct:
        _put_complete(light, dbmod, storage, full_day, current)
    assert prepare()["duplicate"]
    with dbmod.db() as conn:
        assert preparation_results(conn, "001", new)[1]["teaching_passed"]


@pytest.mark.parametrize("day", [DAY, NEXT_DAY])
def test_prior_teaching_pending_requires_a_fresh_put(monkeypatch, runtime, full_day, tmp_path, day):
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    first = _prepare(light, full_day, DAY, is_test=True)
    old_key = _rows(dbmod)[0]["object_key"]
    storage.save(full_day, old_key)
    new = _prepare_again(dbmod)
    with pytest.raises(ValueError):
        light.complete_direct_upload("001", first["upload_uid"])
    second = _prepare(light, full_day, day, is_test=True)
    assert second["status"] == "pending"
    next_row = _rows(dbmod)[-1]
    assert next_row["object_key"] != old_key and next_row["prepared_at_utc"] >= new
    assert storage._path(old_key).read_bytes() == full_day.read_bytes()
    assert _put_complete(light, dbmod, storage, full_day, second)["status"] == "qc"
    with pytest.raises(ValueError, match="另一采集阶段"):
        _prepare(light, full_day, day)


def test_withdrawn_blocks_new_admin_and_in_flight_portal_uploads(monkeypatch, runtime, full_day, tmp_path):
    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    pending = _prepare(light, full_day, DAY)
    key = _rows(dbmod)[0]["object_key"]
    storage.save(full_day, key)
    with dbmod.db() as conn:
        conn.execute("UPDATE study_subjects SET status='withdrawn' WHERE participant_id='001'")
    with pytest.raises(ValueError):
        light.complete_direct_upload("001", pending["upload_uid"])
    fresh = tmp_path / "fresh.csv"
    fresh.write_bytes(b"Photopic Lux,Melanopic\n100,80\n")
    with pytest.raises(ValueError, match="退出"):
        light.store_upload_path("001", DAY, fresh.name, fresh, "admin:pi", is_test=True)
    with pytest.raises(ValueError):
        light.store_upload("001", DAY, "other.csv", b"different", "admin:pi")
    assert storage.exists(key)
