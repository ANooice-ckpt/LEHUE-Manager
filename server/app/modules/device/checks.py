"""Field checks and custody evidence. Never infer consent or backups from historical records."""
from __future__ import annotations

from datetime import date

from app.core import config
from app.core.audit import record_audit


def migrate(conn):
    # The v0.8 preparation timestamp remains the GPS boundary. A new assignment
    # changes only the optical teaching boundary, even if both happen in one tick.
    for table, text_fields, integer_fields in (
        ("study_subjects", (
            "consent_confirmed_at_utc", "consent_confirmed_by", "phone_checked_at_utc",
            "phone_checked_by", "phone_check_exception", "preparation_override_reason",
            "light_test_since_utc",
        ), ("phone_only", "light_test_floor")),
        ("device_assignments", (
            "ax3_review_status", "ax3_reviewed_at_utc", "ax3_reviewed_by", "ax3_review_note",
            "swap_check", "swap_checked_at_utc", "swap_checked_by",
        ), ()),
        ("device_packs", (), ("ax3_pending_assignment",)),
    ):
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name in text_fields:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
        for name in integer_fields:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
        if table == "device_packs" and "ax3_pending_assignment" not in existing:
            for device in conn.execute("SELECT * FROM device_packs WHERE status='returned'").fetchall():
                mark_returned(conn, device)


def planned_days(subject):
    try:
        span = (date.fromisoformat(subject["expected_end"]) - date.fromisoformat(subject["expected_start"])).days
    except (ValueError, TypeError):
        return 14
    return span + 1 if span >= 0 else 14


def _reason(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 500:
        raise ValueError("请填写实际情况，限 500 字")
    return value.strip()


def check_enrollment(conn, subject, data, operator, now, *, phone_only=False, starting=False, gps_ok=False):
    """Keep legacy TEST clients usable, without silently checking any boxes."""
    previous = bool(subject["preparation_started_at_utc"])
    consent_at = previous and subject["consent_confirmed_at_utc"] or ""
    consent_by = previous and subject["consent_confirmed_by"] or ""
    s1_at = previous and subject["s1_confirmed_at_utc"] or ""
    s1_by = previous and subject["s1_confirmed_by"] or ""
    if not consent_at and data.get("consent_confirmed") is True:
        consent_at, consent_by = now, operator
    if not s1_at and data.get("s1_confirmed") is True:
        s1_at, s1_by = now, operator
    enforce = (config.settings.runtime_env == "prod" or phone_only or subject["phone_only"]
               or "consent_confirmed" in data or bool(consent_at))
    if enforce and not (consent_at and s1_at):
        raise ValueError("请先核对知情同意与外部 S1 入组问卷")
    checked_at = previous and subject["phone_checked_at_utc"] or ""
    checked_by = previous and subject["phone_checked_by"] or ""
    exception = previous and subject["phone_check_exception"] or ""
    if not phone_only and not checked_at and not exception:
        if gps_ok or data.get("phone_checked") is True:
            checked_at, checked_by = now, operator
        elif data.get("phone_check_exception"):
            exception, checked_by = _reason(data["phone_check_exception"]), operator
        elif enforce:
            raise ValueError("请先完成手机预检，现场例外需填明原因")
    conn.execute(
        """UPDATE study_subjects SET consent_confirmed_at_utc=?,consent_confirmed_by=?,
           s1_confirmed_at_utc=?,s1_confirmed_by=?,phone_checked_at_utc=?,phone_checked_by=?,
           phone_check_exception=? WHERE participant_id=?""",
        (consent_at, consent_by, s1_at, s1_by, checked_at, checked_by, exception, subject["participant_id"]),
    )
    if not starting:
        conn.execute(
            """UPDATE study_subjects SET preparation_override_reason='',phone_only=?,
               light_test_since_utc='',light_test_floor=0 WHERE participant_id=?""",
            (int(phone_only), subject["participant_id"]),
        )
    return {"consent_confirmed": bool(consent_at), "s1_confirmed": bool(s1_at),
            "phone_checked": bool(checked_at), "phone_exception": exception}


def reset_light_test(conn, participant_id, now):
    """Set a reservation cutoff independent of the hardware's unsynchronised clock."""
    conn.execute(
        """UPDATE study_subjects SET status='scheduled', ready_at_utc='', preparation_override_reason='',
           light_test_since_utc=?,light_test_floor=(
             SELECT COALESCE(MAX(id),0) FROM lighting_files WHERE participant_id=? AND is_test=1
           ) WHERE participant_id=?""", (now, participant_id, participant_id),
    )


def mark_returned(conn, device):
    pid, pack = device["current_participant_id"], device["pack_id"]
    assignment = conn.execute(
        """SELECT id FROM device_assignments WHERE participant_id=? AND pack_id=?
           ORDER BY id DESC LIMIT 1""", (pid, pack),
    ).fetchone()
    # Some old databases have no assignment history. Retain the audit trail
    # without inventing a handover time or editing someone else's assignment.
    assignment_id = assignment["id"] if assignment else -1
    if assignment:
        conn.execute("UPDATE device_assignments SET ax3_review_status='pending' WHERE id=?", (assignment_id,))
    conn.execute("UPDATE device_packs SET ax3_pending_assignment=? WHERE pack_id=?", (assignment_id, pack))


def review_ax3(conn, device, changes, operator, now):
    pending = device["ax3_pending_assignment"]
    if not pending:
        raise ValueError("取数确认已处理，请刷新设备列表")
    if type(changes.get("assignment_id")) is not int or changes["assignment_id"] != pending:
        raise ValueError("请核对本次设备分配与 AX3 取数结果")
    status = changes.get("ax3_review_status")
    note = ""
    if status == "exception":
        note = _reason(changes.get("ax3_review_note"))
    elif status != "backed_up":
        raise ValueError("请确认 AX3 原件已导出、可读并备份，或记录未取数原因")
    pack = device["pack_id"]
    if pending > 0:
        changed = conn.execute(
            """UPDATE device_assignments SET ax3_review_status=?,ax3_reviewed_at_utc=?,
               ax3_reviewed_by=?,ax3_review_note=? WHERE id=? AND pack_id=? AND ax3_review_status='pending'""",
            (status, now, operator, note, pending, pack),
        )
        if changed.rowcount != 1:
            raise ValueError("设备分配记录已变更，请刷新核对")
    conn.execute("UPDATE device_packs SET ax3_pending_assignment=0,revision=revision+1,updated_at_utc=? WHERE pack_id=?",
                 (now, pack))
    record_audit(conn, operator, "device.ax3.review", "device_pack", pack, {
        "assignment_id": pending if pending > 0 else None, "participant_id": device["current_participant_id"],
        "ax3_serial": device["ax3_serial"], "status": status, "note": note,
    })
