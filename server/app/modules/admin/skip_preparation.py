from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.core import config
from app.core.audit import record_audit
from app.core.db import check_revision, db
from app.core.web_security import require_operator_write
from . import service

router = APIRouter()


def skip_preparation_test(participant_id: str, operator: str, changes: dict | None = None) -> dict[str, object]:
    """Manually promote an in-preparation scheduled subject to Ready without fabricating test data."""
    now = service.now_iso()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        subject = conn.execute(
            "SELECT status,preparation_started_at_utc,revision,phone_only FROM study_subjects WHERE participant_id=?",
            (participant_id,),
        ).fetchone()
        if not subject:
            raise ValueError("participant not found")
        check_revision(subject, changes or {})
        if subject["status"] != "scheduled" or not subject["preparation_started_at_utc"]:
            raise ValueError("only a participant currently in preparation testing can skip the test")
        if subject["phone_only"]:
            raise ValueError("手机预检尚未分配设备，不能跳过光谱测试")
        reason = (changes or {}).get("reason", "")
        if not isinstance(reason, str) or len(reason) > 500 or (not reason.strip() and config.settings.runtime_env != "test"):
            raise ValueError("请填写跳过测试的实际原因，限 500 字")
        reason = reason.strip() or "TEST 模拟跳过"
        updated = conn.execute(
            """UPDATE study_subjects
               SET status='ready',ready_at_utc=?,updated_at_utc=?,preparation_override_reason=?
               WHERE participant_id=? AND status='scheduled' AND preparation_started_at_utc<>''""",
            (now, now, reason, participant_id),
        )
        if updated.rowcount != 1:
            raise ValueError("participant preparation state changed; refresh and try again")

        record_audit(conn, operator, "participant.prepare.skip", "participant", participant_id,
                     {"readiness_override": True, "test_data_fabricated": False, "reason": reason})
    return {
        "ok": True,
        "participant_id": participant_id,
        "status": "ready",
        "ready_at_utc": now,
        "readiness_override": True,
    }


@router.post("/api/v1/web/subjects/{participant_id}/skip-preparation-test")
def skip_preparation_test_route(participant_id: str, data: dict | None = None, operator=Depends(require_operator_write)):
    try:
        return skip_preparation_test(participant_id, operator.username, data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
