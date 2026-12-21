"""Distinct transitions for ending exposure, completing follow-up and stopping all participation."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.core import config
from app.core.audit import now_iso, record_audit
from app.core.db import check_revision, db
from app.modules.light import service as light_service


class LaterRecords(ValueError):
    """Operator must acknowledge data that would fall outside an earlier end."""


def _later_sources(conn, pid, final_day):
    day = final_day.isoformat()
    sources = []
    if conn.execute(
        "SELECT 1 FROM questionnaire_responses WHERE participant_id=? AND date_local>? LIMIT 1", (pid, day),
    ).fetchone():
        sources.append("问卷")
    if conn.execute(
        "SELECT 1 FROM activity_diaries WHERE participant_id=? AND date_local>? LIMIT 1", (pid, day),
    ).fetchone():
        sources.append("活动日记")
    if conn.execute(
        """SELECT 1 FROM lighting_files WHERE participant_id=? AND date_local>?
           AND is_test=0 AND upload_status<>'abandoned' LIMIT 1""", (pid, day),
    ).fetchone():
        sources.append("光谱或待传文件")
    midnight = datetime.combine(final_day + timedelta(days=1), time.min, ZoneInfo(config.settings.study_timezone))
    lower = midnight.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    if conn.execute(
        """SELECT 1 FROM gps_usable_locations WHERE participant_id=? AND recorded_at_utc>=?
           AND is_teaching=0 LIMIT 1""", (pid, lower),
    ).fetchone():
        sources.append("定位")
    return sources


def _retire_uploads(conn, participant_id, operator, reason, *, after=""):
    pending = conn.execute(
        """SELECT upload_uid,upload_status,object_key,date_local FROM lighting_files
           WHERE participant_id=? AND upload_status IN ('pending','uploaded')
           AND (?='' OR (is_test=0 AND date_local>?))""", (participant_id, after, after),
    ).fetchall()
    for item in pending:
        record_audit(conn, operator, "lighting.abandon", "lighting_file", item["upload_uid"],
                     {**dict(item), "reason": reason, "participant_id": participant_id})
    conn.executemany(
        "UPDATE lighting_files SET upload_status='abandoned' WHERE upload_uid=?",
        [(row["upload_uid"],) for row in pending],
    )


def _stop_followup(conn, participant_id, operator, now, reason):
    """Retire pending work without deleting evidence or closing manual issues."""
    _retire_uploads(conn, participant_id, operator, reason)
    conn.execute(
        """UPDATE incidents SET status='closed',updated_at_utc=?
           WHERE participant_id=? AND source='acquisition_qc' AND status='open'""", (now, participant_id),
    )


def withdraw_subject(participant_id: str, data: dict, operator: str, *, today: str) -> dict:
    """Immediate stop, including preparation and final morning. No missing-data gate."""
    if not isinstance(data, dict) or data.get("confirm_participant_id") != participant_id:
        raise ValueError("请重新核对并输入要退出的被试编号")
    note = data.get("reason") or ""
    if not isinstance(note, str):
        raise ValueError("请使用文字记录退出情况")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        subject = conn.execute("SELECT * FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
        if not subject:
            raise ValueError("participant not found")
        if subject["status"] == "withdrawn":
            return {"ok": True, "status": "withdrawn", "duplicate": True,
                    "withdrawn_at_utc": subject["withdrawn_at_utc"], "logistics_status": subject["logistics_status"]}
        if subject["status"] not in {"scheduled", "ready", "running"}:
            raise ValueError("当前状态无法登记退出，请核对被试编号及状态")
        check_revision(subject, data)
        now = now_iso()
        # The holder determines which devices are still out. A returned pack
        # could already be allocated to somebody else.
        outstanding = [r[0] for r in conn.execute(
            """SELECT pack_id FROM device_packs WHERE current_participant_id=?
               AND status IN ('in_use','outbound','returning')""", (participant_id,),
        )]
        conn.execute(
            """UPDATE device_packs SET status='returning',updated_at_utc=?
               WHERE current_participant_id=? AND status IN ('in_use','outbound')""", (now, participant_id),
        )
        conn.execute(
            """UPDATE device_assignments SET effective_to_date=?,effective_to_utc=?
               WHERE participant_id=? AND effective_to_utc=''""", (today, now, participant_id),
        )
        logistics = "returning" if outstanding else subject["logistics_status"]
        conn.execute(
            """UPDATE study_subjects SET status='withdrawn',awaiting_final_morning=0,
               withdrawn_at_utc=?,withdrawn_by=?,withdrawal_note=?,logistics_status=?,updated_at_utc=?,
               portal_token_id='',portal_token_salt='',portal_token_hash='',portal_token_ciphertext='',
               portal_token_created_at_utc='' WHERE participant_id=?""",
            (now, operator, note.strip(), logistics, now, participant_id),
        )
        conn.execute("UPDATE participants SET is_active=0,secret_ciphertext='' WHERE participant_id=?", (participant_id,))
        _stop_followup(conn, participant_id, operator, now, "被试退出")
        record_audit(conn, operator, "participant.withdraw", "participant", participant_id, {
            "from_status": subject["status"], "was_closing": bool(subject["awaiting_final_morning"]),
            "withdrawn_at_utc": now, "outstanding_packs": outstanding,
        })
    return {"ok": True, "status": "withdrawn", "withdrawn_at_utc": now,
            "logistics_status": logistics, "outstanding_packs": outstanding}


def end_exposure(participant_id: str, data: dict[str, Any], operator: str, *, today: str, early: bool = False) -> dict[str, Any]:
    now = now_iso()
    reason = str(data.get("reason") or "").strip()
    if early and not reason:
        raise ValueError("early termination reason is required")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        subject = conn.execute("SELECT * FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
        if not subject:
            raise ValueError("participant not found")
        if subject["status"] != "running" or subject["awaiting_final_morning"]:
            raise ValueError("only an active running participant can end exposure")
        check_revision(subject, data)
        start_day = date.fromisoformat(subject["start_date"])
        planned = subject["end_date"]
        final_end = str(data.get("final_end") or (today if early else planned)).strip()
        try:
            final_day = date.fromisoformat(final_end)
            planned_day = date.fromisoformat(planned)
        except ValueError as exc:
            raise ValueError("请核对计划和实际结束日期") from exc
        final_end = final_day.isoformat()
        if final_day > planned_day:
            raise ValueError("最后曝光日超出计划；如需延期，请先更新计划结束日期")
        if final_day < planned_day and not early:
            raise ValueError("按计划结束须使用计划末日；如提前终止，请填写原因")
        if final_day < start_day or final_day > date.fromisoformat(today):
            raise ValueError("final_end must be within the actual study period and not in the future")
        later = _later_sources(conn, participant_id, final_day) if early and final_day < planned_day else []
        if later:
            if data.get("confirm_excluded_after") != final_end:
                raise LaterRecords(
                    f"被试 {participant_id} 在 {final_end} 后已有{'、'.join(later)}。"
                    "继续会保留原记录、停止跟进超期上传，并将这些日期移出采集核查。确认最后曝光日无误？"
                )
            _retire_uploads(conn, participant_id, operator, reason, after=final_end)
        conn.execute(
            """UPDATE study_subjects SET final_end=?,end_date=?,awaiting_final_morning=1,completion_type=?,exposure_ended_at_utc=?,
               close_notes=?,updated_at_utc=? WHERE participant_id=?""",
            (final_end, final_end, "early_termination" if early else "normal", now, reason, now, participant_id),
        )
        if subject["pack_id"]:
            conn.execute(
                """UPDATE device_packs SET status='returning',updated_at_utc=?
                   WHERE pack_id=? AND current_participant_id=?""",
                (now, subject["pack_id"], participant_id),
            )
            conn.execute("UPDATE study_subjects SET logistics_status='returning' WHERE participant_id=?", (participant_id,))
            conn.execute(
                """UPDATE device_assignments SET effective_to_date=?,effective_to_utc=?
                   WHERE participant_id=? AND pack_id=? AND effective_to_utc=''""",
                (final_end, now, participant_id, subject["pack_id"]),
            )
        action = "participant.terminate" if early else "participant.exposure.end"
        record_audit(conn, operator, action, "participant", participant_id, {
            "final_end": final_end, "planned_end": planned, "reason": reason,
            "pack_id": subject["pack_id"], "later_sources": later,
        })
    return {"ok": True, "participant_id": participant_id, "status": "running", "awaiting_final_morning": True, "final_end": final_end, "logistics_status": "returning"}


def closeout_checks(conn, subject) -> dict:
    participant_id, final_end = subject["participant_id"], subject["final_end"]
    forms = {r[0] for r in conn.execute(
        "SELECT form_key FROM questionnaire_responses WHERE participant_id=? AND date_local=?",
        (participant_id, final_end),
    )}
    missing = [label for key, label in (("morning", "最终晨间问卷"), ("evening", "最终睡前问卷"), ("s2", "S2")) if key not in forms]
    lights = [dict(r) for r in conn.execute(
        "SELECT * FROM lighting_files WHERE participant_id=? AND date_local=? AND is_test=0", (participant_id, final_end),
    )]
    if not any(light_service.is_eligible(r) for r in lights):
        missing.append("最终日 Lighting 尚未通过采集检查")
    pending = [dict(r) for r in conn.execute(
        """SELECT upload_uid,date_local,upload_status FROM lighting_files
           WHERE participant_id=? AND is_test=0 AND date_local BETWEEN ? AND ? AND upload_status IN ('pending','uploaded')""",
        (participant_id, subject["start_date"], final_end),
    )]
    return {"missing": missing, "pending_uploads": pending}


def complete_subject(participant_id: str, data: dict[str, Any], operator: str) -> dict[str, Any]:
    force = data.get("force", False)
    if type(force) is not bool:
        raise ValueError("请明确是否强制结题")
    reason = str(data.get("reason") or "").strip()
    now = now_iso()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        subject = conn.execute("SELECT * FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
        if not subject or subject["status"] != "running" or not subject["awaiting_final_morning"] or not subject["final_end"]:
            raise ValueError("formal exposure must end before closeout")
        check_revision(subject, data)
        checks = closeout_checks(conn, subject)
        missing = checks["missing"]
        if checks["pending_uploads"]:
            missing = [*missing, f"{len(checks['pending_uploads'])} 份 Lighting 上传或检查尚未完成"]
        if missing and not force:
            raise ValueError("暂不能结题：" + "；".join(missing) + "。请完成补传；确实无法补齐时可填写原因强制结题")
        if force and not reason:
            raise ValueError("forced closeout reason is required")
        close_notes = reason if force else subject["close_notes"]
        conn.execute(
            "UPDATE study_subjects SET status='completed',awaiting_final_morning=0,close_notes=?,updated_at_utc=? WHERE participant_id=?",
            (close_notes, now, participant_id),
        )
        conn.execute("UPDATE participants SET is_active=0 WHERE participant_id=?", (participant_id,))
        _stop_followup(conn, participant_id, operator, now, "结题")
        record_audit(conn, operator, "participant.closeout.force" if force else "participant.closeout", "participant", participant_id, {"reason": reason, "unresolved": checks})
    return {"ok": True, "participant_id": participant_id, "status": "completed", "logistics_status": subject["logistics_status"]}
