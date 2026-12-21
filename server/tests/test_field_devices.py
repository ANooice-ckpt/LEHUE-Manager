"""Device edits and physical handovers from stale operator pages."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from test_web_admin import _reload_stack


@pytest.fixture
def field(monkeypatch, tmp_path):
    _, dbmod, _, _, service, _ = _reload_stack(monkeypatch, str(tmp_path))
    with dbmod.db() as conn:
        conn.executemany(
            "INSERT INTO study_subjects(participant_id,created_at_utc,updated_at_utc) VALUES(?,'now','now')",
            [("001",), ("002",)],
        )
    service.upsert_device({"pack_id": "D01", "light_serial": "S1", "create_only": True}, "pi")
    return dbmod, service


def test_two_editors_cannot_overwrite_one_device_revision(field):
    _, service = field
    original, = service.list_devices()
    ready = Barrier(2)

    def edit(operator):
        ready.wait(timeout=10)
        try:
            service.upsert_device({
                "pack_id": "D01", "notes": operator, "expected_revision": original["revision"],
            }, operator)
        except ValueError as exc:
            assert "已变更" in str(exc)
            return None
        return operator

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, ["pi", "ra"]))
    assert results.count(None) == 1
    with pytest.raises(ValueError, match="已登记"):
        service.upsert_device({"pack_id": "D01", "create_only": True, "light_serial": "other"}, "ra")
    saved, = service.list_devices()
    assert saved["notes"] == next(winner for winner in results if winner)
    assert saved["light_serial"] == "S1" and saved["revision"] > original["revision"]


def test_old_return_and_restock_buttons_cannot_act_on_the_next_round(field):
    dbmod, service = field

    def begin_return(pid):
        service.prepare_subject(pid, {"pack_id": "D01"}, "pi", "http://localhost")
        service.cancel_preparation(pid, {"reason": "改期", "device_sent": True}, "pi")
        device, = service.list_devices()
        assert (device["status"], device["current_participant_id"]) == ("returning", pid)
        return device["revision"]

    def act(action, revision):
        service.update_device_flow("D01", action, "ra", {"expected_revision": revision})

    first = begin_return("001")
    act("confirm-returned", first)
    old_restock = service.list_devices()[0]["revision"]
    act("make-available", old_restock)
    second = begin_return("002")
    with pytest.raises(ValueError, match="已变更"):
        act("confirm-returned", first)
    with dbmod.db() as conn:
        assert conn.execute(
            "SELECT logistics_status FROM study_subjects WHERE participant_id='002'"
        ).fetchone()[0] == "returning"
    act("confirm-returned", second)
    with pytest.raises(ValueError, match="已变更"):
        act("make-available", old_restock)
    returned, = service.list_devices()
    assert returned["status"] == "returned" and returned["current_participant_id"] == "002"
    act("make-available", returned["revision"])
    assert service.list_devices()[0]["status"] == "available"


def test_handover_checks_both_original_subject_and_chosen_spare(field):
    dbmod, service = field
    service.prepare_subject("001", {"pack_id": "D01"}, "pi", "http://localhost")
    service.upsert_device({"pack_id": "D02", "light_serial": "before"}, "pi")
    with dbmod.db() as conn:
        original = conn.execute("SELECT revision FROM study_subjects WHERE participant_id='001'").fetchone()[0]
        conn.execute("UPDATE study_subjects SET notes='changed' WHERE participant_id='001'")
        latest = conn.execute("SELECT revision FROM study_subjects WHERE participant_id='001'").fetchone()[0]
    request = {
        "pack_id": "D02", "previous_pack_id": "D01",
        "expected_revision": original, "pack_revision": service.list_devices()[1]["revision"],
    }
    with pytest.raises(ValueError, match="已变更"):
        service.replace_subject_device("001", request, "ra")
    request["expected_revision"] = latest
    service.upsert_device({"pack_id": "D02", "light_serial": "after"}, "pi")
    with pytest.raises(ValueError, match="已变更"):
        service.replace_subject_device("001", request, "ra")
    original_pack, spare = service.list_devices()
    assert original_pack["current_participant_id"] == "001" and spare["status"] == "available"
    assignment, = service.list_device_assignments("001")
    assert assignment["pack_id"] == "D01" and not assignment["effective_to_utc"]
    request["pack_revision"] = spare["revision"]
    service.replace_subject_device("001", request, "ra")
    before, after = service.list_device_assignments("001")
    assert before["effective_to_utc"] == after["effective_from_utc"]
    assert after["pack_id"] == "D02" and after["light_serial"] == "after"
