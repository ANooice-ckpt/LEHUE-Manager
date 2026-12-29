"""Manual incident tracking and participant-facing reminders."""
from __future__ import annotations

import secrets
from datetime import date
from typing import Any

from app.core import config
from app.core.audit import now_iso, record_audit
from app.core.db import db
from app.core.security import decrypt_credential
from app.modules.acquisition_qc.outreach import ACTIONS, contact_message
from app.modules.study.followup import active_holds, can_remind


def contact_link(participant_id: str, operator: str, day: str = "") -> str:
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return current_link(conn, participant_id, operator, day)


def current_link(conn, participant_id: str, operator: str, day: str) -> str:
    """Use the same transaction for eligibility, live receipts, link and audit."""
    if not can_remind(active_holds(conn), participant_id, day):
        return ""
    subject = conn.execute(
        """SELECT portal_token_ciphertext,start_date,COALESCE(NULLIF(final_end,''),end_date) last_day
           FROM study_subjects WHERE participant_id=? AND status='running'""",
        (participant_id,),
    ).fetchone()
    if not subject or not subject[0] or (day and not subject["start_date"] <= day <= subject["last_day"]):
        return ""
    domain = config.settings.domain.strip().rstrip("/")
    origin = (f"https://{domain}" if domain not in {"", "localhost", "127.0.0.1"}
              else f"http://127.0.0.1:{config.settings.local_http_port}")
    record_audit(conn, operator, "participant.contact_link.view", "participant", participant_id)
    return f"{origin}/p/{decrypt_credential(subject[0])}"


def list_incidents():
    with db() as conn:
        conn.execute("BEGIN")
        holds = active_holds(conn)
        active = {row[0]: (row[1],row[2]) for row in conn.execute(
            """SELECT participant_id,start_date,COALESCE(NULLIF(final_end,''),end_date)
               FROM study_subjects WHERE status='running'"""
        )}
        rows = [dict(r) for r in conn.execute("SELECT * FROM incidents ORDER BY status='closed',updated_at_utc DESC")]
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in rows:
        participant_id, date_local = row["participant_id"], row["date_local"]
        # Records without both canonical grouping fields remain separate rather
        # than collapsing unrelated manual notes into one anonymous group.
        key = (participant_id, date_local, "") if participant_id and date_local else (participant_id, date_local, row["incident_uid"])
        group = groups.setdefault(key, {
            "participant_id": participant_id,
            "date_local": date_local,
            "issues": [],
            "updated_at_utc": row["updated_at_utc"],
        })
        group["issues"].append({
            name: row[name]
            for name in ("incident_uid", "source", "incident_type", "summary", "notes", "status", "severity", "hold_contact")
        })
        summary_prefix = f"{participant_id} 暴露日 {date_local}："
        if group["issues"][-1]["summary"].startswith(summary_prefix):
            group["issues"][-1]["summary"] = group["issues"][-1]["summary"][len(summary_prefix):]
        group["updated_at_utc"] = max(group["updated_at_utc"], row["updated_at_utc"])

    result = []
    for group in groups.values():
        open_issues = [item for item in group["issues"] if item["status"] != "closed"]
        group["status"] = "open" if open_issues else "closed"
        group["open_count"] = len(open_issues)
        group["issue_count"] = len(group["issues"])
        pid = group["participant_id"]
        day = group["date_local"]
        in_period = pid in active and day and active[pid][0] <= day <= active[pid][1]
        # This list is a snapshot. The copy action rechecks current receipts and holds.
        kinds = [i["incident_type"] for i in open_issues
                 if i["source"] == "acquisition_qc" and i["incident_type"] in ACTIONS]
        group["contact_text"] = contact_message(pid, day, kinds) if in_period and can_remind(holds, pid, day) else ""
        group["contact_allowed"] = bool(group["contact_text"])
        result.append(group)
    result.sort(key=lambda group: group["updated_at_utc"], reverse=True)
    result.sort(key=lambda group: group["status"] == "closed")
    return result


def add_incident(data: dict[str, Any], operator: str):
    pid = str(data.get("participant_id") or "").strip()
    day = str(data.get("date_local") or "").strip()
    summary = str(data.get("summary") or "").strip()
    hold = data.get("hold_contact", False)
    if type(hold) is not bool or (hold and not pid):
        raise ValueError("暂停催补需要明确被试编号和暂停范围")
    if day:
        try:
            day = date.fromisoformat(day).isoformat()
        except ValueError as exc:
            raise ValueError("请核对异常发生日期") from exc
    source = str(data.get("source") or "manual").strip()
    if source == "acquisition_qc" or not summary:
        raise ValueError("请选择人工记录来源并填写具体情况")
    kind = str(data.get("incident_type") or "other").strip()
    notes = str(data.get("notes") or "").strip()
    uid = str(data.get("incident_uid") or f"inc_{secrets.token_hex(8)}")
    now = now_iso()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if pid:
            subject = conn.execute("SELECT status FROM study_subjects WHERE participant_id=?", (pid,)).fetchone()
            if not subject:
                raise ValueError("找不到对应被试，请核对编号")
            if hold and subject["status"] not in {"scheduled", "ready", "running"}:
                raise ValueError("被试已结束参与，无需暂停催补")
        existing = conn.execute(
            """SELECT incident_uid FROM incidents WHERE status='open' AND participant_id=? AND date_local=?
               AND source=? AND incident_type=? AND summary=? AND notes=? AND hold_contact=?
               AND severity=? AND assigned_ra=?""",
            (pid, day, source, kind, summary, notes, int(hold), data.get("severity") or "normal",
             data.get("assigned_ra") or ""),
        ).fetchone()
        if existing:
            return existing[0]
        if uid.startswith("acq_") or conn.execute("SELECT 1 FROM incidents WHERE incident_uid=?", (uid,)).fetchone():
            raise ValueError("异常编号已使用，请刷新列表")
        conn.execute(
            """INSERT INTO incidents(incident_uid,participant_id,date_local,source,incident_type,severity,
               assigned_ra,summary,notes,hold_contact,created_at_utc,updated_at_utc) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uid, pid, day, source, kind, str(data.get("severity") or "normal"),
             str(data.get("assigned_ra") or ""), summary, notes, int(hold), now, now),
        )
        record_audit(conn, operator, "incident.create", "incident", uid,
                     {"participant_id": pid, "day": day, "hold_contact": hold})
    return uid


def update_incident_group(uids, status: str, operator: str, *, strict=True):
    """A stale group must not partially archive or re-open unrelated issues."""
    if status not in {"open", "closed"}:
        raise ValueError("invalid incident status")
    if not isinstance(uids, list) or not uids or any(not isinstance(uid, str) or not uid for uid in uids):
        raise ValueError("请选择需要处理的异常")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        now = now_iso()
        group = None
        for uid in dict.fromkeys(uids):
            row = conn.execute("SELECT * FROM incidents WHERE incident_uid=?", (uid,)).fetchone()
            if not row:
                raise ValueError("incident not found")
            key = (row["participant_id"], row["date_local"])
            if group is not None and (key != group or not all(key)):
                raise ValueError("一次只能处理同一被试同一日的异常")
            group = key
            if row["status"] == status:
                if strict:
                    raise ValueError("异常已由其他操作处理，请刷新后再试")
                continue
            conn.execute("UPDATE incidents SET status=?,auto_resolved=0,updated_at_utc=? WHERE incident_uid=?",
                         (status, now, uid))
            record_audit(conn, operator, "incident.status", "incident", uid,
                         {"status": status, "hold_contact": bool(row["hold_contact"])})


def update_incident_status(uid: str, status: str, operator: str):
    update_incident_group([uid], status, operator, strict=False)
