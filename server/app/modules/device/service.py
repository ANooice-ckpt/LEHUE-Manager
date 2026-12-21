"""Device custody, hardware snapshots and physical handover intervals."""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.core import config
from app.core.audit import audit, record_audit
from app.core.db import check_revision, db
from . import checks


PACK_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,15}$")


def _check_serials(conn, pack, light, ax3):
    for field, value, label in (("light_serial", light, "光谱仪"), ("ax3_serial", ax3, "AX3")):
        if value:
            other = conn.execute(
                f"SELECT pack_id FROM device_packs WHERE pack_id<>? AND trim({field})=? COLLATE NOCASE LIMIT 1",
                (pack, value.strip()),
            ).fetchone()
            if other:
                raise ValueError(f"{label}序列号已在 {other['pack_id']} 登记，请先核对原设备")


def _utc(value: str) -> datetime:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("设备时间缺少时区，请先核对历史分配")
    return stamp.astimezone(timezone.utc)


def start_assignment(conn, participant_id, device, day, effective_utc, reason, operator, now):
    """Claim [effective_utc, infinity) after closing the previous assignment in the same transaction."""
    if device["ax3_pending_assignment"]:
        raise ValueError("请完成上次 AX3 取数确认后再发放")
    start = _utc(effective_utc)
    previous = conn.execute(
        """SELECT participant_id,pack_id,effective_to_utc FROM device_assignments
           WHERE participant_id=? OR pack_id=?""", (participant_id, device["pack_id"]),
    )
    for row in previous:
        if not row["effective_to_utc"] or _utc(row["effective_to_utc"]) > start:
            raise ValueError(f"交接时间与历史分配重叠，请核对设备 {row['pack_id']} 和被试 {row['participant_id']}")
    if config.settings.runtime_env == "prod":
        _check_serials(conn, device["pack_id"], device["light_serial"], device["ax3_serial"])
    conn.execute(
        """INSERT INTO device_assignments(participant_id,pack_id,effective_from_date,effective_from_utc,
           reason,assigned_by,created_at_utc,light_serial,ax3_serial) VALUES(?,?,?,?,?,?,?,?,?)""",
        (participant_id, device["pack_id"], day, effective_utc, reason, operator, now,
         device["light_serial"], device["ax3_serial"]),
    )


def assigned_serials(conn, subject):
    assignment = conn.execute(
        """SELECT light_serial,ax3_serial FROM device_assignments
           WHERE participant_id=? AND pack_id=? ORDER BY id DESC LIMIT 1""",
        (subject["participant_id"], subject["pack_id"]),
    ).fetchone()
    return tuple(assignment) if assignment else (None, None)


def list_devices():
    with db() as conn:
        return [dict(r) for r in conn.execute(
            """SELECT p.*, a.participant_id ax3_pending_participant_id, a.ax3_serial ax3_pending_serial
               FROM device_packs p LEFT JOIN device_assignments a ON a.id=p.ax3_pending_assignment
               ORDER BY p.pack_id"""
        )]


def list_device_assignments(participant_id: str = ""):
    with db() as conn:
        if participant_id:
            rows = conn.execute(
                "SELECT * FROM device_assignments WHERE participant_id=? ORDER BY effective_from_utc",
                (participant_id,),
            )
        else:
            rows = conn.execute("SELECT * FROM device_assignments ORDER BY effective_from_utc DESC")
        return [dict(row) for row in rows]


def upsert_device(data: dict[str, Any], operator: str):
    pack = str(data.get("pack_id") or "").strip().upper()
    if not PACK_RE.fullmatch(pack):
        raise ValueError("pack_id should look like D01 or PACK-01")
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT * FROM device_packs WHERE pack_id=?", (pack,)).fetchone()
        check_revision(existing, data)
        if data.get("create_only") is True and existing:
            raise ValueError("设备已登记，请刷新并核对序列号")
        requested_status = str(data.get("status") or (existing["status"] if existing else "available"))
        if requested_status not in {"available", "outbound", "in_use", "returning", "returned", "repair", "disabled"}:
            raise ValueError("unknown device status")
        returned_fault = bool(existing and existing["status"] == "returned" and requested_status in {"repair", "disabled"})
        if existing and existing["current_participant_id"] and requested_status != existing["status"] and not returned_fault:
            raise ValueError("occupied device status is managed by starting or completing the study")
        status = requested_status
        fields = [str(data.get(key, existing[key] if existing else "") or "").strip()
                  for key in ("light_serial", "ax3_serial", "notes")]
        if (existing and existing["status"] in {"in_use", "outbound", "returning"}
                and tuple(fields[:2]) != (existing["light_serial"], existing["ax3_serial"])):
            raise ValueError("设备仍在外，不能改写序列号；请办理换机或收回后登记换件")
        if existing and existing["ax3_pending_assignment"] and (
                requested_status == "available" or fields[1] != existing["ax3_serial"]):
            raise ValueError("请先核对 AX3 取数结果，再重新发放或更换腕表")
        if not existing or tuple(fields[:2]) != (existing["light_serial"], existing["ax3_serial"]):
            _check_serials(conn, pack, fields[0], fields[1])
        conn.execute(
            """INSERT INTO device_packs(pack_id,status,current_participant_id,light_serial,ax3_serial,notes,updated_at_utc)
               VALUES(?,?,'',?,?,?,?) ON CONFLICT(pack_id) DO UPDATE SET status=excluded.status,light_serial=excluded.light_serial,ax3_serial=excluded.ax3_serial,notes=excluded.notes,updated_at_utc=excluded.updated_at_utc""",
            (pack,status,*fields,now),
        )
        if returned_fault:
            conn.execute("UPDATE device_packs SET current_participant_id='' WHERE pack_id=?", (pack,))
    audit(operator, "device.upsert", "device_pack", pack, {
        "previous_serials": [existing["light_serial"], existing["ax3_serial"]] if existing else None,
        "serials": fields[:2],
    })
    return pack


def update_device_flow(pack_id: str, action: str, operator: str, changes: dict | None = None) -> dict:
    pack_id = pack_id.strip().upper()
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        device = conn.execute("SELECT * FROM device_packs WHERE pack_id=?", (pack_id,)).fetchone()
        if not device:
            raise ValueError("device pack not found")
        check_revision(device, changes or {})
        if action == "confirm-returned" and device["status"] == "returning":
            checks.mark_returned(conn, device)
            conn.execute("UPDATE device_packs SET status='returned',returned_date=?,updated_at_utc=? WHERE pack_id=?", (datetime.now(ZoneInfo(config.settings.study_timezone)).date().isoformat(), now, pack_id))
            # A replacement can leave multiple packs in the participant's hands.
            # Returning the newer one first must not make the older one disappear.
            conn.execute(
                """UPDATE study_subjects SET logistics_status='returned',updated_at_utc=?
                   WHERE participant_id=? AND (pack_id=? OR logistics_status='returning')
                     AND NOT EXISTS(SELECT 1 FROM device_packs d
                       WHERE d.current_participant_id=study_subjects.participant_id
                       AND d.status IN ('in_use','outbound','returning'))""",
                (now, device["current_participant_id"], pack_id),
            )
            status = "returned"
        elif action == "review-ax3" and device["status"] in {"returned", "repair", "disabled"}:
            checks.review_ax3(conn, device, changes or {}, operator, now)
            status = device["status"]
        elif action == "make-available" and device["status"] == "returned":
            if device["ax3_pending_assignment"]:
                if config.settings.runtime_env == "test" and not (changes or {}).get("ax3_review_status") and (
                        changes is None or (not device["ax3_serial"] and "assignment_id" not in changes)):
                    # Only the old TEST fixtures without a checklist may return
                    # simulated hardware. Never silently attest a backup.
                    changes = {"assignment_id": device["ax3_pending_assignment"], "ax3_review_status": "exception",
                               "ax3_review_note": "旧版 TEST 模拟周转，未核对取数"}
                checks.review_ax3(conn, device, changes or {}, operator, now)
            conn.execute("UPDATE device_packs SET status='available',current_participant_id='',updated_at_utc=? WHERE pack_id=?", (now, pack_id))
            status = "available"
        else:
            raise ValueError("invalid device logistics transition")
        record_audit(conn, operator, f"device.{action}", "device_pack", pack_id,
                     {"participant_id": device["current_participant_id"]})
    return {"ok": True, "pack_id": pack_id, "status": status}


def replace_subject_device(participant_id: str, data: dict[str, Any], operator: str, *, today: str, now: str) -> dict:
    new_pack = str(data.get("pack_id") or "").strip().upper()
    effective_date = str(data.get("effective_date") or today).strip()
    reason = str(data.get("reason") or "device replacement").strip()
    try:
        effective_day = date.fromisoformat(effective_date)
    except ValueError as exc:
        raise ValueError("effective_date must use YYYY-MM-DD") from exc
    if effective_day > date.fromisoformat(today):
        raise ValueError("这里只登记已发生的换机，不能填写未来日期")
    handover_time = str(data.get("effective_time") or "").strip()
    if effective_date != today and not handover_time:
        raise ValueError("补录换机请同时填写实际交接时间，不使用登记时间代替")
    effective_utc = now
    if handover_time:
        if not re.fullmatch(r"\d{2}:\d{2}", handover_time):
            raise ValueError("换机时间必须使用 HH:MM")
        try:
            handover = datetime.fromisoformat(f"{effective_date}T{handover_time}").replace(tzinfo=ZoneInfo(config.settings.study_timezone))
        except ValueError as exc:
            raise ValueError("换机时间必须使用 HH:MM") from exc
        effective_utc = handover.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if handover.astimezone(timezone.utc) > datetime.fromisoformat(now.replace("Z", "+00:00")):
            raise ValueError("这里只登记已发生的换机，交接时间不能晚于现在")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        subject = conn.execute("SELECT * FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
        preparation = bool(subject and subject["status"] in {"scheduled", "ready"} and subject["preparation_started_at_utc"])
        if not subject or not (preparation or (subject["status"] == "running" and not subject["awaiting_final_morning"])):
            raise ValueError("device replacement is available only during preparation, Ready or active running")
        check_revision(subject, data)
        if not new_pack or new_pack == subject["pack_id"]:
            raise ValueError("select a different available device pack")
        if data.get("previous_pack_id") and data["previous_pack_id"] != subject["pack_id"]:
            raise ValueError("当前设备已变更，请刷新后核对换机记录")
        current_assignment = conn.execute(
            "SELECT effective_from_date,effective_from_utc FROM device_assignments WHERE participant_id=? AND pack_id=? AND effective_to_utc='' ORDER BY id DESC LIMIT 1",
            (participant_id, subject["pack_id"]),
        ).fetchone()
        earliest = current_assignment["effective_from_date"] if current_assignment else subject["start_date"]
        if earliest and effective_date < earliest and not preparation:
            raise ValueError("换机日期不能早于当前设备分配的开始日期")
        if current_assignment and current_assignment["effective_from_utc"] and datetime.fromisoformat(effective_utc.replace("Z", "+00:00")) < datetime.fromisoformat(current_assignment["effective_from_utc"].replace("Z", "+00:00")):
            raise ValueError("换机时间不能早于当前设备分配时间")
        replacement = conn.execute("SELECT * FROM device_packs WHERE pack_id=?", (new_pack,)).fetchone()
        check_revision(replacement, data, "pack_revision")
        if not replacement or replacement["status"] != "available" or replacement["current_participant_id"]:
            raise ValueError("replacement device pack is not available")
        old_device = conn.execute(
            "SELECT status FROM device_packs WHERE pack_id=? AND current_participant_id=?",
            (subject["pack_id"], participant_id),
        ).fetchone()
        if not old_device or old_device["status"] not in {"in_use", "outbound"}:
            raise ValueError("原设备的占用情况已变化，请核对交接记录")
        replacement_status = old_device["status"] if preparation and old_device and old_device["status"] in {"outbound", "in_use"} else "in_use"
        claimed = conn.execute(
            """UPDATE device_packs SET status='in_use',current_participant_id=?,issued_date=?,returned_date='',
               expected_return_date=?,updated_at_utc=? WHERE pack_id=? AND status='available' AND current_participant_id=''""",
            (participant_id, effective_date, subject["end_date"] or subject["expected_end"], now, new_pack),
        )
        if claimed.rowcount != 1:
            raise ValueError("replacement device pack is no longer available")
        if replacement_status != "in_use":
            conn.execute("UPDATE device_packs SET status=? WHERE pack_id=?", (replacement_status, new_pack))
        old_pack = subject["pack_id"]
        open_assignment = conn.execute(
            """SELECT 1 FROM device_assignments
               WHERE participant_id=? AND pack_id=? AND effective_to_utc='' LIMIT 1""",
            (participant_id, old_pack),
        ).fetchone()
        if not open_assignment:
            legacy_start = subject["start_date"] or effective_date
            legacy_utc = datetime.fromisoformat(legacy_start).replace(tzinfo=ZoneInfo(config.settings.study_timezone)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            conn.execute(
                """INSERT INTO device_assignments(participant_id,pack_id,effective_from_date,effective_from_utc,
                   reason,assigned_by,created_at_utc) VALUES(?,?,?,?,?,?,?)""",
                (participant_id, old_pack, legacy_start, legacy_utc, "existing assignment", operator, now),
            )
        previous_date = effective_date
        conn.execute(
            """UPDATE device_assignments SET effective_to_date=?,effective_to_utc=?
               WHERE participant_id=? AND pack_id=? AND effective_to_utc=''""",
            (previous_date, effective_utc, participant_id, old_pack),
        )
        start_assignment(conn, participant_id, replacement, effective_date, effective_utc, reason, operator, now)
        conn.execute("UPDATE study_subjects SET pack_id=?,updated_at_utc=? WHERE participant_id=?", (new_pack, now, participant_id))
        if preparation:
            checks.reset_light_test(conn, participant_id, now)
        else:
            # A real handover must be recorded even if verification is still outstanding.
            conn.execute("""UPDATE device_assignments SET swap_check='pending'
                            WHERE participant_id=? AND pack_id=? AND effective_to_utc=''""",
                         (participant_id, new_pack))
        conn.execute(
            "UPDATE device_packs SET status='returning',updated_at_utc=? WHERE pack_id=? AND current_participant_id=?",
            (now, old_pack, participant_id),
        )
        record_audit(conn, operator, "participant.device.replace", "participant", participant_id,
                     {"old_pack": old_pack, "new_pack": new_pack, "effective_date": effective_date,
                      "effective_from_utc": effective_utc, "reason": reason})
    return {"ok": True, "participant_id": participant_id, "old_pack": old_pack, "pack_id": new_pack,
            "effective_date": effective_date, "repeat_teaching": preparation}
