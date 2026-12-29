from __future__ import annotations

import json
import secrets
import base64
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.core.audit import audit, record_audit
from app.core.operations import maintenance_status, monitored
from app.modules.acquisition_qc import service as acquisition_qc
from app.modules.questionnaire import s0_import
from app.modules.device import service as devices
from app.modules.device import checks as device_checks
from app.modules.device.service import list_devices, list_device_assignments, upsert_device, update_device_flow
from app.modules.study.schedule import study_schedule
from app.modules.study import closeout
from app.modules.study.closeout import closeout_checks, complete_subject
from app.core.db import check_revision, db
from app.modules.study.readiness import preparation_results
from app.core.identity_db import identity_db
from app.core.security import decrypt_credential, encrypt_credential, generate_secret, hash_secret
from app.core.owntracks import build_config
from app.modules.participant import service as participant_service
from app.modules.gps import service as gps_service
from app.modules.admin.incidents import (
    add_incident, contact_link, list_incidents, update_incident_status, update_incident_group,
)
from app.modules.admin.candidates import (
    add_candidate, add_candidate_contact, import_s0_file, list_candidates, promote_candidate, reservation_end, update_candidate,
)
from app.modules.light import service as light_service

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def local_today() -> str:
    return datetime.now(ZoneInfo(settings.study_timezone)).date().isoformat()


def questionnaire_export() -> tuple[bytes, int]:
    """PI-only UTF-8 JSONL, versioned answers and all observation clocks. No identity join."""
    lines = []
    with db() as conn:
        for raw in conn.execute(
            """SELECT q.participant_id,q.date_local,q.study_day,q.form_key,q.form_version,
                      q.calendar_date_local,q.alertness_at_utc,q.moment_status,q.client_submitted_at_utc,
                      q.submitted_at_utc,q.answers_json
               FROM questionnaire_responses q JOIN study_subjects s ON s.participant_id=q.participant_id
               WHERE s.status IN ('running','completed') AND q.form_key IN ('morning','evening','s2')
                 AND q.form_version IN ('formal_v1','formal_v2')
                 AND q.date_local BETWEEN COALESCE(NULLIF(s.start_date,''),s.expected_start)
                                  AND COALESCE(NULLIF(s.final_end,''),NULLIF(s.end_date,''),s.expected_end)
               ORDER BY q.participant_id,q.date_local,q.form_key"""
        ):
            row = dict(raw)
            row["answers"] = json.loads(row.pop("answers_json"))
            row["study_timezone"] = settings.study_timezone
            if row["form_key"] in ("morning", "evening"):
                row["wake_date_local"] = (date.fromisoformat(row["date_local"]) + timedelta(days=1)).isoformat()
            lines.append((json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
    return b"".join(lines), len(lines)


def _apply_schedule(conn, subjects, current=None):
    current = current or datetime.now(ZoneInfo(settings.study_timezone))
    completed = {tuple(row) for row in conn.execute(
        "SELECT participant_id,form_key,date_local FROM questionnaire_responses WHERE form_key IN ('morning','evening')"
    )}
    for row in subjects:
        schedule = study_schedule(row, current)
        running = row["status"] == "running"
        row["study_day"] = schedule.study_day if running else None
        due = schedule.due_forms if running else {}
        row["questionnaire_today_expected"] = len(due)
        row["questionnaire_today_completed"] = sum(
            (row["participant_id"], key, day.isoformat()) in completed for key, day in due.items()
        )
        row["lighting_target_date"] = schedule.due_lighting.isoformat() if schedule.due_lighting and running else ""


def dashboard() -> dict[str, Any]:
    from . import workbench
    now = workbench.clock()
    with identity_db() as conn:
        conn.execute("BEGIN")
        candidates = conn.execute("SELECT COUNT(*) n FROM candidates WHERE in_latest_snapshot=1 OR linked_participant_id IS NOT NULL").fetchone()["n"]
        # Match the candidate table's default filter without loading contact details.
        actionable = sum(
            not (s0_import.reference_only(row[0]) or s0_import.underage(row[1]))
            for row in conn.execute("""SELECT c.willingness,c.age_group FROM candidates c
                LEFT JOIN (SELECT candidate_uid,MAX(id) AS id FROM contact_logs GROUP BY candidate_uid) last
                  ON last.candidate_uid=c.candidate_uid
                LEFT JOIN contact_logs log ON log.id=last.id
                WHERE c.in_latest_snapshot=1 AND COALESCE(c.linked_participant_id,'')=''
                  AND COALESCE(log.outcome,'')<>'declined'""")
        )
    with db() as conn:
        conn.execute("BEGIN")
        active = conn.execute("SELECT COUNT(*) n FROM study_subjects WHERE status='running'").fetchone()["n"]
        scheduled = conn.execute("SELECT COUNT(*) n FROM study_subjects WHERE status IN ('scheduled','ready')").fetchone()["n"]
        ready = conn.execute("SELECT COUNT(*) n FROM study_subjects WHERE status='ready'").fetchone()["n"]
        completed = conn.execute("SELECT COUNT(*) FROM study_subjects WHERE status='completed'").fetchone()[0]
        open_incidents = conn.execute("SELECT COUNT(*) n FROM incidents WHERE status!='closed'").fetchone()["n"]
        available_packs = conn.execute("SELECT COUNT(*) n FROM device_packs WHERE status='available'").fetchone()["n"]
        gps_subjects = conn.execute("SELECT COUNT(*) n FROM participants p WHERE EXISTS (SELECT 1 FROM gps_usable_locations g WHERE g.participant_id=p.participant_id)").fetchone()["n"]
        recent_incidents = [dict(r) for r in conn.execute("SELECT * FROM incidents WHERE status!='closed' ORDER BY updated_at_utc DESC,id DESC")]
        running = [dict(r) for r in conn.execute("SELECT * FROM study_subjects WHERE status='running' ORDER BY start_date, participant_id")]
        _apply_schedule(conn, running, now)
        questionnaire_today = sum(s["questionnaire_today_completed"] for s in running)
        board = workbench.overview(conn, running, now)
        for s in running:
            s["portal_enabled"] = bool(s.get("portal_token_id"))
            for secret_field in ("portal_token_id", "portal_token_salt", "portal_token_hash", "portal_token_ciphertext", "portal_token_created_at_utc"):
                s.pop(secret_field, None)
    return {
        "maintenance": maintenance_status(),
        "workbench": board,
        "metrics": {
            "candidates": candidates,
            "actionable": actionable,
            "completed": completed,
            "scheduled": scheduled,
            "ready": ready,
            "running": active,
            "open_incidents": open_incidents,
            "available_packs": available_packs,
            "gps_subjects": gps_subjects,
            "questionnaire_today": questionnaire_today,
        },
        "running": running,
        "incidents": recent_incidents,
    }


def list_subjects():
    with db() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM study_subjects ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'ready' THEN 1 WHEN 'scheduled' THEN 2 ELSE 3 END, participant_id")]
        _apply_schedule(conn, rows)
        returns = {}
        for pid, pack in conn.execute(
            "SELECT current_participant_id,pack_id FROM device_packs WHERE status='returning' ORDER BY pack_id"
        ):
            returns.setdefault(pid, []).append(pack)
        for row in rows:
            row["pending_return_packs"] = returns.get(row["participant_id"], [])
            gps = gps_service.latest_online_state(conn, row["participant_id"])
            row["gps_status"] = gps["status"]
            row["gps_last_received_at_utc"] = gps["last_received_at_utc"]
            row["gps_delivery_delay_seconds"] = gps["delivery_delay_seconds"]
            target = row["lighting_target_date"]
            row["lighting_current"] = light_service.portal_light_state(row["participant_id"], target) if target else None
            row["lighting_today"] = row["lighting_current"]
            prepared_at = row.get("preparation_started_at_utc") or ""
            gps_ok, teaching = preparation_results(conn, row["participant_id"], prepared_at)
            row["gps_test_received"] = gps_ok
            row["lighting_test_uploaded"] = bool(teaching and teaching["teaching_passed"])
            if row["awaiting_final_morning"]:
                row["closeout"] = closeout_checks(conn, row)
            row["portal_enabled"] = bool(row.get("portal_token_id"))
            row["light_serial"], row["ax3_serial"] = devices.assigned_serials(conn, row)
            for secret_field in ("portal_token_id", "portal_token_salt", "portal_token_hash", "portal_token_ciphertext", "portal_token_created_at_utc"):
                row.pop(secret_field, None)
    with identity_db() as conn:
        names = {r["linked_participant_id"]: {"name":r["name"],"phone":r["phone"],"wechat":r["wechat"]} for r in conn.execute("SELECT linked_participant_id,name,phone,wechat FROM candidates WHERE linked_participant_id IS NOT NULL")}
    for row in rows:
        row.update(names.get(row["participant_id"], {}))
    return rows


def gps_track(participant_id: str, hours: int) -> dict[str, Any]:
    with db() as conn:
        if not conn.execute("SELECT 1 FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone():
            raise LookupError("participant not found")
    return gps_service.track_diagnostic(participant_id, hours)


def update_subject(participant_id: str, data: dict[str, Any], operator: str):
    with db() as conn:
        # A stale edit must not race the operation that ends exposure.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
        if not row:
            raise ValueError("participant not found")
        check_revision(row, data)
        actual_period = row["status"] in {"running", "completed"} or bool(row["start_date"])
        current_start = row["start_date"] if actual_period else row["expected_start"]
        current_end = row["end_date"] if actual_period else row["expected_end"]
        planned_start = str(data.get("planned_start", current_start) or "").strip()
        planned_end = str(data.get("planned_end", current_end) or "").strip()
        if not actual_period and planned_start != current_start and "planned_end" not in data:
            planned_end = reservation_end(planned_start, device_checks.planned_days(row))
        exposure_ended = bool(
            row["final_end"] or row["awaiting_final_morning"] or row["exposure_ended_at_utc"]
            or row["status"] in {"completed", "withdrawn"}
        )
        if exposure_ended and (planned_start != current_start or planned_end != current_end):
            raise ValueError("曝光已结束，不能通过编辑日期延长或重新开始实验；仍可编辑备注和负责人")
        for label, value in (("开始", planned_start), ("结束", planned_end)):
            if not value:
                continue
            try:
                date.fromisoformat(value)
            except ValueError as exc:
                raise ValueError(f"{label}日期必须使用 YYYY-MM-DD") from exc
        if planned_start and planned_end and planned_end < planned_start:
            raise ValueError("结束日期不能早于开始日期")
        if actual_period and planned_start != current_start:
            raise ValueError("start_date is locked after formal start")
        if row["status"] == "running" and not exposure_ended:
            if not planned_end:
                raise ValueError("运行中的实验必须保留计划结束日期")
            if planned_end < current_end and planned_end < local_today():
                raise ValueError("不能通过编辑把计划缩短到过去。提前结束请使用实验结束入口并记录原因")
        start_field = "start_date" if actual_period else "expected_start"
        end_field = "end_date" if actual_period else "expected_end"
        now = now_iso()
        conn.execute(
            f"UPDATE study_subjects SET assigned_ra=?,notes=?,{start_field}=?,{end_field}=?,updated_at_utc=? WHERE participant_id=?",
            (
                str(data.get("assigned_ra", row["assigned_ra"]) or "").strip(),
                str(data.get("notes", row["notes"]) or "").strip(),
                planned_start,
                planned_end,
                now,
                participant_id,
            ),
        )
        if not exposure_ended and row["pack_id"] and planned_end != current_end:
            # A prepared pack follows the reservation too. Never backdate a swap
            # to the study start or change the due date of an earlier return.
            conn.execute(
                """UPDATE device_packs SET expected_return_date=?,updated_at_utc=?
                   WHERE pack_id=? AND current_participant_id=? AND status IN ('outbound','in_use')""",
                (planned_end, now, row["pack_id"], participant_id),
            )
        record_audit(conn, operator, "subject.update", "participant", participant_id)


def create_or_rotate_gps_credential(participant_id: str, operator: str) -> str:
    secret = generate_secret()
    salt, digest = hash_secret(secret)
    ciphertext = encrypt_credential(secret)
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute(
            "SELECT 1 FROM study_subjects WHERE participant_id=? AND status IN ('scheduled','ready','running')",
            (participant_id,),
        ).fetchone():
            raise ValueError("当前被试不能重新生成定位凭据，请刷新状态")
        conn.execute(
            "INSERT INTO participants(participant_id,secret_salt,secret_hash,secret_ciphertext,is_active,created_at_utc) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(participant_id) DO UPDATE SET secret_salt=excluded.secret_salt,secret_hash=excluded.secret_hash,secret_ciphertext=excluded.secret_ciphertext,is_active=1",
            (participant_id, salt, digest, ciphertext, 1, now_iso()),
        )
    audit(operator, "gps.credential.rotate", "participant", participant_id)
    return secret


def create_portal_link(participant_id: str, operator: str) -> str:
    token = participant_service.generate_portal_token(participant_id)
    audit(operator, "participant.portal.rotate", "participant", participant_id)
    return f"/p/{token}"


def reveal_credentials(participant_id: str, operator: str) -> dict:
    with db() as conn:
        subject = conn.execute(
            "SELECT portal_token_id,portal_token_ciphertext FROM study_subjects WHERE participant_id=? AND status<>'withdrawn'",
            (participant_id,),
        ).fetchone()
        if not subject:
            raise ValueError("participant not found")
        gps = conn.execute(
            "SELECT secret_ciphertext FROM participants WHERE participant_id=?",
            (participant_id,),
        ).fetchone()
    gps_password = decrypt_credential(gps["secret_ciphertext"]) if gps and gps["secret_ciphertext"] else ""
    portal_token = decrypt_credential(subject["portal_token_ciphertext"]) if subject["portal_token_ciphertext"] else ""
    audit(operator, "participant.credentials.view", "participant", participant_id)
    return {
        "participant_id": participant_id,
        "gps_exists": gps is not None,
        "gps_password": gps_password,
        "portal_exists": bool(subject["portal_token_id"]),
        "portal_path": f"/p/{portal_token}" if portal_token else "",
    }


def onboarding_card(participant_id: str, operator: str, origin: str) -> dict:
    credentials = reveal_credentials(participant_id, operator)
    with db() as conn:
        subject = conn.execute("SELECT * FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
        if not subject:
            raise ValueError("participant not found")
        light_serial, ax3_serial = devices.assigned_serials(conn, subject)
    configured_domain = settings.domain.strip().rstrip("/")
    if configured_domain and configured_domain not in {"localhost", "127.0.0.1"}:
        origin = f"https://{configured_domain}"
    endpoint = f"{origin.rstrip('/')}/api/v1/gps/owntracks"
    portal_url = f"{origin.rstrip('/')}{credentials['portal_path']}" if credentials["portal_path"] else ""
    config = build_config(participant_id, credentials["gps_password"], "ios", endpoint=endpoint)
    config_json = json.dumps(config, ensure_ascii=False, separators=(",", ":"))
    device_text = " / ".join(filter(None, [subject["pack_id"], light_serial or "", ax3_serial or ""])) or "未登记"
    start = subject["start_date"] or subject["expected_start"]
    end = subject["end_date"] or subject["expected_end"]
    return {
        **credentials, "status": subject["status"], "start_date": start, "end_date": end,
        "pack_id": subject["pack_id"], "light_serial": light_serial or "", "ax3_serial": ax3_serial or "",
        "gps_url": endpoint, "portal_url": portal_url, "owntracks_config": config, "owntracks_config_json": config_json,
        "owntracks_uri": "owntracks:///config?inline=" + base64.b64encode(config_json.encode()).decode(),
        "contact_text": (
            f"LEHUE 入组信息\n被试：{participant_id}\n实验日期：{start or '待定'} 至 {end or '待定'}\n设备：{device_text}\n"
            f"被试入口：{portal_url}\n\nAndroid 使用 LEHUE 时，请在「连接研究」粘贴入口，核对编号。"
            "请按提示开启定位、允许后台运行，并检查问卷通知权限。\n"
            f"仅在主试安排使用备用 OwnTracks 时，按 HTTP / Move 模式设置。\n地址：{endpoint}\n用户名：{participant_id}\n"
            f"密码：{credentials['gps_password']}\n目标间隔 10 秒。请勿同时运行两种定位工具。\n"
            + ("目前仅做手机预检。请完成一次定位回传，核对后可暂停定位，待主试发放设备包再进行光谱短测。\n\n"
               if subject["phone_only"] else "教学请完成一次定位回传，并按 10 秒间隔试录光照，保存和上传含时间与光谱的设备原件。\n\n") +
            "正式首日直接开录、断开蓝牙并佩戴。此后醒来先点一下此刻困倦程度，"
            "再用厂商应用保存昨天原件、启动今天记录、断开蓝牙并佩戴。"
            "随后完成晨间问卷并上传昨天原件，上传失败可稍后重试。睡前填问卷并按教学要求放置、充电。活动日记可跳过。"
            "最后一个采集日的次晨只保存和上传最后一份原件、完成问卷，无需再开新记录。"
        ),
    }


def owntracks_config(participant_id: str, platform: str, operator: str) -> dict:
    credentials = reveal_credentials(participant_id, operator)
    password = credentials["gps_password"]
    if not password:
        raise ValueError("GPS credential is unavailable; rotate it before downloading configuration")
    return build_config(participant_id, password, platform)


def prepare_subject(participant_id: str, data: dict[str, Any], operator: str, origin: str) -> dict:
    phone_only = data.get("phone_only") is True
    pack = str(data.get("pack_id") or "").strip().upper()
    if phone_only and pack:
        raise ValueError("手机预检不分配设备包")
    if not phone_only and not pack:
        raise ValueError("an available device pack is required")
    gps_secret = generate_secret()
    gps_salt, gps_hash = hash_secret(gps_secret)
    selector, portal_secret = secrets.token_hex(8), secrets.token_urlsafe(24)
    portal_salt, portal_hash = hash_secret(portal_secret)
    now = now_iso()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        subject = conn.execute("SELECT * FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
        if not subject:
            raise ValueError("participant not found")
        binding = bool(subject["phone_only"] and subject["preparation_started_at_utc"] and not subject["pack_id"])
        if subject["status"] != "scheduled" or (subject["preparation_started_at_utc"] and (not binding or phone_only)):
            raise ValueError("only an unprepared scheduled participant can enter preparation")
        check_revision(subject, data)
        gps_ok = binding and preparation_results(conn, participant_id, subject["preparation_started_at_utc"])[0]
        checks = device_checks.check_enrollment(conn, subject, data, operator, now, phone_only=phone_only, gps_ok=gps_ok)
        if not binding:
            conn.execute(
                "INSERT INTO participants(participant_id,secret_salt,secret_hash,secret_ciphertext,is_active,created_at_utc) VALUES(?,?,?,?,1,?) "
                "ON CONFLICT(participant_id) DO UPDATE SET secret_salt=excluded.secret_salt,secret_hash=excluded.secret_hash,secret_ciphertext=excluded.secret_ciphertext,is_active=1",
                (participant_id, gps_salt, gps_hash, encrypt_credential(gps_secret), now),
            )
            conn.execute(
                """UPDATE study_subjects SET preparation_started_at_utc=?,portal_token_id=?,portal_token_salt=?,
                   portal_token_hash=?,portal_token_ciphertext=?,portal_token_created_at_utc=?,updated_at_utc=? WHERE participant_id=?""",
                (now, selector, portal_salt, portal_hash, encrypt_credential(f"{selector}.{portal_secret}"), now, now, participant_id),
            )
        if phone_only:
            record_audit(conn, operator, "participant.phone.prepare", "participant", participant_id, checks)
        else:
            device = conn.execute("SELECT * FROM device_packs WHERE pack_id=?", (pack,)).fetchone()
            check_revision(device, data, "pack_revision")
            if not device or device["status"] != "available" or device["current_participant_id"]:
                raise ValueError("device pack is not available")
            delivery_method = str(data.get("delivery_method") or "").strip()
            tracking_number = str(data.get("tracking_number") or "").strip()
            if delivery_method in {"现场领取", "现场发放", "自取"}:
                if tracking_number:
                    raise ValueError("现场领取无需物流单号，请核对发放方式")
                delivery_method = ""
            if tracking_number and not delivery_method:
                delivery_method = "快递"
            logistics_status = "outbound" if delivery_method else "in_use"
            conn.execute(
                """UPDATE study_subjects SET pack_id=?, delivery_method=?, logistics_status=?,
                   tracking_number=?,updated_at_utc=? WHERE participant_id=?""",
                (pack, delivery_method, logistics_status, tracking_number, now, participant_id),
            )
            claimed = conn.execute(
                """UPDATE device_packs SET status=?,current_participant_id=?,issued_date=?,returned_date='',expected_return_date=?,updated_at_utc=?
                   WHERE pack_id=? AND status='available' AND current_participant_id=''""",
                (logistics_status, participant_id, local_today(), subject["expected_end"], now, pack),
            )
            if claimed.rowcount != 1:
                raise ValueError("device pack is no longer available")
            devices.start_assignment(conn, participant_id, device, subject["expected_start"] or local_today(),
                                     now, "initial assignment", operator, now)
            if binding:
                device_checks.reset_light_test(conn, participant_id, now)
            record_audit(conn, operator, "participant.prepare", "participant", participant_id,
                         {"pack_id": pack, "logistics_status": logistics_status, **checks})
    return onboarding_card(participant_id, operator, origin)


def cancel_preparation(participant_id: str, data: dict[str, Any], operator: str) -> dict:
    reason = str(data.get("reason") or "").strip()
    if type(data.get("device_sent")) is not bool:
        raise ValueError("请明确设备已交付待收回，还是尚未交付且仍在主试手中")
    sent = data["device_sent"]
    if not reason:
        raise ValueError("cancellation reason is required")
    now = now_iso()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        subject = conn.execute("SELECT * FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
        if not subject or subject["status"] not in {"scheduled", "ready"} or not subject["preparation_started_at_utc"]:
            raise ValueError("only a prepared scheduled/Ready participant can be cancelled")
        check_revision(subject, data)
        pack = subject["pack_id"]
        if subject["phone_only"] and sent:
            raise ValueError("尚未发放设备包，请仅取消手机预检")
        pack_status = "returning" if sent else "available"
        conn.execute(
            """UPDATE study_subjects SET status='scheduled',pack_id='',preparation_started_at_utc='',ready_at_utc='',
               phone_only=0,consent_confirmed_at_utc='',consent_confirmed_by='',s1_confirmed_at_utc='',s1_confirmed_by='',
               phone_checked_at_utc='',phone_checked_by='',phone_check_exception='',preparation_override_reason='',
               light_test_since_utc='',light_test_floor=0,
               delivery_method='',logistics_status=?,tracking_number='',portal_token_id='',portal_token_salt='',
               portal_token_hash='',portal_token_ciphertext='',portal_token_created_at_utc='',close_notes=?,updated_at_utc=?
               WHERE participant_id=?""",
            ("returning" if pack_status == "returning" else "cancelled", reason, now, participant_id),
        )
        conn.execute("UPDATE participants SET is_active=0 WHERE participant_id=?", (participant_id,))
        if pack:
            if pack_status == "available":
                conn.execute(
                    """UPDATE device_packs SET status='available',current_participant_id='',issued_date='',
                       expected_return_date='',updated_at_utc=? WHERE pack_id=? AND current_participant_id=?""",
                    (now, pack, participant_id),
                )
            else:
                conn.execute(
                    "UPDATE device_packs SET status='returning',updated_at_utc=? WHERE pack_id=? AND current_participant_id=?",
                    (now, pack, participant_id),
                )
            conn.execute(
                """UPDATE device_assignments SET effective_to_date=?,effective_to_utc=?,reason=reason || ?
                   WHERE participant_id=? AND pack_id=? AND effective_to_utc=''""",
                (local_today(), now, f"; preparation cancelled: {reason}", participant_id, pack),
            )
        record_audit(conn, operator, "participant.prepare.cancel", "participant", participant_id, {"reason": reason, "pack_status": pack_status})
    return {"ok": True, "participant_id": participant_id, "status": "scheduled", "pack_status": pack_status}


def start_subject(participant_id: str, data: dict[str, Any], operator: str, origin: str):
    start = str(data.get("start_date") or "").strip()
    end = str(data.get("end_date") or "").strip()
    if not start or not end:
        raise ValueError("start_date and end_date are required")
    try:
        start_day, end_day = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as exc:
        raise ValueError("start_date and end_date must use YYYY-MM-DD") from exc
    if end_day < start_day:
        raise ValueError("end_date cannot be before start_date")
    now = now_iso()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        sub = conn.execute("SELECT * FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
        if not sub: raise ValueError("participant not found")
        if sub["status"] != "ready":
            raise ValueError("participant is not Ready; check GPS and the Lighting teaching upload")
        check_revision(sub, data)
        duration = (end_day - start_day).days + 1
        if sub["phone_only"]:
            raise ValueError("尚未发放设备，不能正式开始")
        if ((settings.runtime_env == "prod" or "duration_confirmed" in data)
                and (duration != 14 or duration != device_checks.planned_days(sub))
                and data.get("duration_confirmed") is not True):
            raise ValueError(f"请核对非标准实验周期，共 {duration} 天")
        checks = device_checks.check_enrollment(
            conn, sub, data, operator, now, starting=True,
            gps_ok=preparation_results(conn, participant_id, sub["preparation_started_at_utc"])[0],
        )
        requested_pack = str(data.get("pack_id") or "").strip().upper()
        if requested_pack and requested_pack != sub["pack_id"]:
            raise ValueError("device pack cannot be changed while starting; use replace-device first")
        pack = sub["pack_id"]
        dev = conn.execute("SELECT * FROM device_packs WHERE pack_id=?", (pack,)).fetchone()
        if not dev: raise ValueError("device pack not found")
        if dev["status"] not in {"outbound", "in_use"} or dev["current_participant_id"] != participant_id:
            raise ValueError("prepared device pack is no longer assigned to this participant")
        holder = conn.execute("SELECT participant_id FROM study_subjects WHERE status='running' AND awaiting_final_morning=0 AND pack_id=? AND participant_id<>?", (pack,participant_id)).fetchone()
        if holder: raise ValueError(f"device pack is already used by {holder['participant_id']}")
        gps = conn.execute("SELECT secret_ciphertext FROM participants WHERE participant_id=?", (participant_id,)).fetchone()
        if not gps or not gps["secret_ciphertext"]:
            gps_secret = generate_secret()
            gps_salt, gps_hash = hash_secret(gps_secret)
            conn.execute(
                "INSERT INTO participants(participant_id,secret_salt,secret_hash,secret_ciphertext,is_active,created_at_utc) VALUES(?,?,?,?,1,?) "
                "ON CONFLICT(participant_id) DO UPDATE SET secret_salt=excluded.secret_salt,secret_hash=excluded.secret_hash,secret_ciphertext=excluded.secret_ciphertext,is_active=1",
                (participant_id, gps_salt, gps_hash, encrypt_credential(gps_secret), now),
            )
        if not sub["portal_token_ciphertext"]:
            selector, portal_secret = secrets.token_hex(8), secrets.token_urlsafe(24)
            portal_salt, portal_hash = hash_secret(portal_secret)
            conn.execute(
                "UPDATE study_subjects SET portal_token_id=?,portal_token_salt=?,portal_token_hash=?,portal_token_ciphertext=?,portal_token_created_at_utc=? WHERE participant_id=?",
                (selector, portal_salt, portal_hash, encrypt_credential(f"{selector}.{portal_secret}"), now, participant_id),
            )
        conn.execute(
            """UPDATE study_subjects SET status='running',pack_id=?,start_date=?,end_date=?,updated_at_utc=?,
               formal_started_at_utc=? WHERE participant_id=?""",
            (pack, start, end, now, now, participant_id),
        )
        conn.execute(
            """UPDATE device_assignments SET effective_from_date=?
               WHERE participant_id=? AND pack_id=? AND effective_to_utc=''""",
            (start, participant_id, pack),
        )
        conn.execute("UPDATE device_packs SET status='in_use',current_participant_id=?,issued_date=?,expected_return_date=?,updated_at_utc=? WHERE pack_id=?", (participant_id,start,end,now,pack))
        conn.execute("UPDATE study_subjects SET logistics_status='in_use' WHERE participant_id=?", (participant_id,))
        record_audit(conn, operator, "participant.start", "participant", participant_id,
          {"pack_id": pack, "start_date": start, "end_date": end, "duration": duration, **checks})
    return onboarding_card(participant_id, operator, origin)


def end_exposure(participant_id: str, data: dict[str, Any], operator: str, *, early: bool = False):
    return closeout.end_exposure(participant_id, data, operator, today=local_today(), early=early)


def withdraw_subject(participant_id: str, data: dict[str, Any], operator: str):
    return closeout.withdraw_subject(participant_id, data, operator, today=local_today())


def replace_subject_device(participant_id: str, data: dict[str, Any], operator: str) -> dict:
    return devices.replace_subject_device(participant_id, data, operator, today=local_today(), now=now_iso())


def list_lighting_uploads(participant_id: str = "", date_local: str = ""):
    return light_service.list_uploads(participant_id, date_local)


def upload_lighting_path(participant_id: str, date_local: str, filename: str, path: Path, operator: str):
    result = light_service.store_upload_path(participant_id, date_local, filename, path, f"admin:{operator}")
    audit(operator, "lighting.upload", "lighting_file", result["upload_uid"], {"participant_id": participant_id, "date_local": date_local, "quality": result["quality"]})
    return result


def rerun_lighting_qc(upload_uid: str, operator: str):
    result = light_service.rerun_qc(upload_uid)
    audit(operator, "lighting.qc.rerun", "lighting_file", upload_uid, {"quality": result["quality"]})
    return result


def daily_qc(run: bool, operator: str = ""):
    result = monitored("daily_qc", acquisition_qc.run_daily_qc, operator) if run else None
    rows = result["rows"] if result else acquisition_qc.daily_qc_rows()
    summary = result["summary"] if result else {
        "total": len(rows),
        "ok": sum(row["status"] == "ok" for row in rows),
        "missing": sum(row["status"] == "missing" for row in rows),
        "pending": sum(row["status"] == "pending" for row in rows),
    }
    if run:
        audit(operator, "acquisition_qc.run", "daily_qc", "", summary)
    return {"rows": rows, "summary": summary, **({"operator": result["operator"]} if result else {})}
