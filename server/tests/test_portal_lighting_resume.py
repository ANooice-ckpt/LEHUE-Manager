"""The portal can finish a lost PUT receipt without a second file selection."""
import hashlib
from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

from test_p0_lighting_identity import DAY, _oss, _rows, full_day, runtime


def test_resume_by_portal_after_reopen(monkeypatch, runtime, full_day, tmp_path):
    from app.main import app
    from app.modules.participant import service as portal

    _, dbmod, light = runtime
    storage = _oss(monkeypatch, runtime, tmp_path)
    monkeypatch.setattr(portal, "settings", light.settings)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 12, 15, tzinfo=tz)

    monkeypatch.setattr(portal, "datetime", Clock)
    path = "/api/v1/portal/" + portal.generate_portal_token("001")
    other = "/api/v1/portal/" + portal.generate_portal_token("002")
    details = dict(date_local=DAY, filename=full_day.name,
                   size_bytes=full_day.stat().st_size, sha256=hashlib.sha256(full_day.read_bytes()).hexdigest())
    with TestClient(app) as client:
        prepared = client.post(path + "/lighting/direct", json=details)
        assert prepared.status_code == 200
        uid = prepared.json()["upload_uid"]
        finish = f"/lighting/direct/{uid}/complete"
        # No PUT yet. A failed confirmation must not count as a completed task.
        assert client.post(path + finish).status_code == 400
        stage = _rows(dbmod)[0]
        assert stage["upload_status"] == "pending"
        storage.save(full_day, stage["object_key"])

    with TestClient(app) as reopened:
        state = reopened.get(path).json()
        waiting = {t["date_local"]: t["waiting"] for t in state["lighting_tasks"] if t["waiting"]}
        assert waiting == {DAY: [{"upload_uid": uid, "filename": full_day.name, "size_bytes": details["size_bytes"]}]}
        assert state["lighting"]["date_local"] == (date.fromisoformat(DAY) + timedelta(days=1)).isoformat()
        assert state["lighting"]["max_bytes"] == light.settings.light_upload_max_bytes
        assert uid not in reopened.get(other).text
        assert reopened.post(other + finish).status_code == 400
        assert reopened.post(path + finish).json()["status"] == "qc"
        assert reopened.post(path + finish).json()["duplicate"] is True
        assert uid not in reopened.get(path).text
        rows = _rows(dbmod)
        assert len(rows) == 1 and light.is_eligible(rows[0]) and rows[0]["date_local"] == DAY
        assert rows[0]["sha256"] == details["sha256"]
