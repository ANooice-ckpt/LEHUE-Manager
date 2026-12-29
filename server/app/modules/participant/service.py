from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.core.db import db
from app.modules.study.readiness import preparation_results
from app.core.security import decrypt_credential, encrypt_credential, hash_secret, verify_secret
from app.core.identity_db import identity_db
from app.core.owntracks import build_config
from app.modules.gps import service as gps_service
from app.modules.light import service as light_service
from app.modules.questionnaire import FORM_VERSION, LEGACY_VERSION, for_recall, get_form, list_forms, validate_answers
from app.modules.study.followup import active_holds
from app.modules.study.schedule import form_target_date, moment_available, study_bounds, study_schedule
from . import diary


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def local_today() -> date:
    return datetime.now(ZoneInfo(settings.study_timezone)).date()


def generate_portal_token(participant_id: str) -> str:
    selector = secrets.token_hex(8)
    secret = secrets.token_urlsafe(24)
    salt, digest = hash_secret(secret)
    now = now_iso()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute(
            "SELECT 1 FROM study_subjects WHERE participant_id=? AND status IN ('scheduled','ready','running')",
            (participant_id,),
        ).fetchone():
            raise ValueError("当前被试不能重新生成入口，请刷新状态")
        conn.execute(
            "UPDATE study_subjects SET portal_token_id=?,portal_token_salt=?,portal_token_hash=?,portal_token_ciphertext=?,portal_token_created_at_utc=?,updated_at_utc=? WHERE participant_id=?",
            (selector, salt, digest, encrypt_credential(f"{selector}.{secret}"), now, now, participant_id),
        )
    return f"{selector}.{secret}"


def _resolve_subject(token: str):
    try:
        selector, secret = token.strip().split(".", 1)
    except ValueError:
        return None
    if not selector or not secret or len(selector) > 40 or len(secret) > 100:
        return None
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM study_subjects WHERE portal_token_id=? AND portal_token_hash<>'' AND status<>'withdrawn'",
            (selector,),
        ).fetchone()
    if not row or not verify_secret(secret, row["portal_token_salt"], row["portal_token_hash"]):
        return None
    return row


def _clock_for_date(subject, target: date) -> tuple[str, int, int]:
    start, end = study_bounds(subject)
    if not start or not end:
        return target.isoformat(), 0, 0
    total = (end - start).days + 1
    day = (target - start).days + 1
    return target.isoformat(), day, total


def allowed_exposure_days(form_key: str, local_now: datetime | None = None) -> tuple[date, date]:
    target = form_target_date(form_key, local_now)
    return target, target - timedelta(days=1)


def form_assignment(subject, form_key: str, exposure_day: date, calendar_day: date | None = None) -> dict:
    calendar_day = calendar_day or local_today()
    _, study_day, total_days = _clock_for_date(subject, exposure_day)
    return {
        "calendar_date_local": calendar_day.isoformat(),
        "experiment_date_local": exposure_day.isoformat(),
        "date_local": exposure_day.isoformat(),
        "study_day": study_day,
        "total_days": total_days,
        "calendar_to_experiment_days": (exposure_day - calendar_day).days,
    }


def _display_date(value: date) -> str:
    return f"{value.month}月{value.day}日"


def form_time_scope(form_key: str, target: date) -> dict[str, str]:
    if form_key == "morning":
        following = target + timedelta(days=1)
        return {
            "label": "昨晚睡眠",
            "range": f"{_display_date(target)}晚 → {_display_date(following)}早",
            "explanation": (
                f"这次睡眠统一归入{_display_date(target)}实验日。即使实际到{_display_date(following)}凌晨才入睡，"
                "入睡和醒来请填写实际日历时钟时间。"
            ),
            "qc_exposure_date": target.isoformat(),
        }
    following = target + timedelta(days=1)
    return {
        "label": "今天白天",
        "range": f"{_display_date(target)}起床后 → 本次入睡前",
        "explanation": (
            f"指{_display_date(target)}这次起床后到本次入睡前的整个清醒时段。"
            f"如果实际到{_display_date(following)}凌晨才入睡，入睡日历日是{_display_date(following)}，"
            f"但这段清醒时间仍归入{_display_date(target)}实验日。"
        ),
        "qc_exposure_date": target.isoformat(),
    }


def _gps_state(participant_id: str) -> dict:
    with db() as conn:
        return gps_service.latest_online_state(conn, participant_id)


def _portal_progress(conn, subject, targets: dict[str, date], receipts: dict) -> dict:
    start, end = study_bounds(subject)
    if not start or not end:
        return {"completed": 0, "expected": 0, "percent": 0, "days": []}
    last_day = min(end, max(targets.values()))
    if last_day < start:
        return {"completed": 0, "expected": 0, "percent": 0, "days": []}
    lighting = {
        row["date_local"]
        for row in conn.execute(
            "SELECT * FROM lighting_files WHERE participant_id=? AND is_test=0",
            (subject["participant_id"],),
        ) if light_service.is_eligible(dict(row))
    }
    completed_total = expected_total = 0
    days = []
    current = start
    while current <= last_day:
        states = {
            "morning": "done" if ("morning", current.isoformat()) in receipts else "pending",
            "evening": "done" if ("evening", current.isoformat()) in receipts else "pending",
            "lighting": "done" if current.isoformat() in lighting else "pending",
        }
        due = {
            "morning": current <= targets["morning"],
            "evening": current <= targets["evening"],
            "lighting": current <= targets["lighting"],
        }
        for key in states:
            if not due[key] and states[key] != "done":
                states[key] = "not_due"
        expected = sum(due.values())
        completed = sum(due[key] and states[key] == "done" for key in states)
        completed_total += completed
        expected_total += expected
        days.append({
            "date_local": current.isoformat(),
            "study_day": (current - start).days + 1,
            "completed": completed,
            "expected": expected,
            "morning": states["morning"],
            "evening": states["evening"],
            "lighting": states["lighting"],
        })
        current += timedelta(days=1)
    return {
        "completed": completed_total,
        "expected": expected_total,
        "percent": round(completed_total / expected_total * 100) if expected_total else 0,
        "days": days,
    }


def _owntracks_available(subject) -> bool:
    # The status poll only needs availability. Build credentials on explicit download.
    preparation = subject["status"] in {"scheduled", "ready"} and subject["preparation_started_at_utc"]
    if subject["status"] != "running" and not preparation:
        return False
    with db() as conn:
        return bool(conn.execute(
            "SELECT 1 FROM participants WHERE participant_id=? AND is_active=1 AND secret_ciphertext<>''",
            (subject["participant_id"],),
        ).fetchone())


def owntracks_download(token: str, platform: str) -> tuple[str, dict]:
    subject = _resolve_subject(token)
    if not subject:
        raise LookupError("invalid participant link")
    if not _owntracks_available(subject):
        raise ValueError("GPS 配置当前不可用，请联系研究工作人员")
    with db() as conn:
        credential = conn.execute(
            "SELECT secret_ciphertext FROM participants WHERE participant_id=? AND is_active=1",
            (subject["participant_id"],),
        ).fetchone()
    if not credential or not credential["secret_ciphertext"]:
        raise ValueError("GPS 配置当前不可用，请联系研究工作人员")
    password = decrypt_credential(credential["secret_ciphertext"])
    return subject["participant_id"], build_config(subject["participant_id"], password, platform)


def _recommended_phone_os(participant_id: str) -> str:
    try:
        with identity_db() as conn:
            row = conn.execute(
                "SELECT phone_os FROM candidates WHERE linked_participant_id=? ORDER BY updated_at_utc DESC LIMIT 1",
                (participant_id,),
            ).fetchone()
    except sqlite3.Error:
        row = None
    value = str(row["phone_os"] or "").lower() if row else ""
    return "ios" if "ios" in value or "iphone" in value else "android" if "android" in value else ""


def _waiting_lighting(conn, subject, *, teaching=False):
    """Expose only this participant's unfinished transfers, without signed URLs or storage keys."""
    waiting = {}
    if settings.light_storage_backend != "oss" or (not teaching and subject["status"] != "running"):
        return waiting
    for row in conn.execute(
        """SELECT id,date_local,upload_uid,original_filename,file_size_bytes,prepared_at_utc,uploaded_at_utc
           FROM lighting_files WHERE participant_id=? AND is_test=? AND storage_backend='oss'
           AND uploaded_by='participant_portal' AND upload_status IN ('pending','uploaded')
           ORDER BY id DESC""", (subject["participant_id"], int(teaching)),
    ):
        if teaching and (row["id"] <= subject["light_test_floor"] or
                         (row["prepared_at_utc"] or row["uploaded_at_utc"]).rstrip("Z") <
                         (subject["light_test_since_utc"] or subject["preparation_started_at_utc"]).rstrip("Z")):
            continue
        waiting.setdefault(row["date_local"], []).append({
            "upload_uid": row["upload_uid"], "filename": row["original_filename"], "size_bytes": row["file_size_bytes"],
        })
    return waiting


def portal_state(token: str) -> dict:
    subject = _resolve_subject(token)
    if not subject:
        raise LookupError("invalid participant link")
    local_now = datetime.now(ZoneInfo(settings.study_timezone))
    if subject["status"] in {"scheduled", "ready"} and subject["preparation_started_at_utc"]:
        today = local_now.date().isoformat()
        with db() as conn:
            gps_ok, lighting_row = preparation_results(
                conn, subject["participant_id"], subject["preparation_started_at_utc"]
            )
            waiting = _waiting_lighting(conn, subject, teaching=True)
        light_state = light_service._public_upload(lighting_row) if lighting_row else {
            "status": "missing", "uploaded": False, "quality": None, "valid_pct": None,
        }
        light_state.update({
            "task_id": f"lighting-test:{today}", "title": "Lighting 测试上传", "date_local": today,
            "study_day": 0, "is_test": True, "direct_upload": settings.light_storage_backend == "oss",
            "max_bytes": settings.light_upload_max_bytes, "waiting": waiting.get(today, []),
            "time_scope": {"range": "准备测试", "explanation": "该文件仅用于验证 Lighting 实际上传链路，不计入正式 Study Day。"},
        })
        light_ok = bool(lighting_row and lighting_row["teaching_passed"])
        phone_only = bool(subject["phone_only"])
        expected = 1 if phone_only else 2
        light_state["test_passed"] = light_ok
        completed_tests = int(gps_ok) + int(light_ok)
        return {
            "study_title": "光迹计划（北京）", "portal_title": "LEHUE Study",
            "participant_id": subject["participant_id"], "study_timezone": settings.study_timezone,
            "status": "running", "lifecycle_status": subject["status"], "mode": "preparation", "date_local": today,
            "calendar_date_local": today, "experiment_date_local": "", "study_day": 0, "total_days": 0,
            "study": {"start_date": subject["expected_start"], "end_date": subject["expected_end"], "pack_id": subject["pack_id"]},
            "read_only": False, "owntracks": {"available": _owntracks_available(subject), "recommended_platform": _recommended_phone_os(subject["participant_id"])},
            "progress": {"completed": completed_tests, "expected": expected, "percent": round(completed_tests / expected * 100), "days": []},
            "readiness": {"gps_test_received": gps_ok, "lighting_test_uploaded": light_ok, "ready": subject["status"] == "ready"},
            "gps": _gps_state(subject["participant_id"]), "lighting": None if phone_only else light_state,
            "lighting_tasks": [] if phone_only else [light_state], "forms": [],
            "activity_diaries": [],
            "reminder_paused": True, "reminder_paused_dates": [],
            "notice": ("手机预检已收到定位。请暂停定位，待主试发放设备后再打开本页。"
                       if gps_ok else "手机预检。请按主试指引完成一次定位回传，暂时无需上传光谱。")
                      if phone_only else "教学模式。按 10 秒间隔短时试录，断开蓝牙，重连后保存并上传带采样时间和完整光谱的原件。GPS 回传和至少两条相邻、间隔 10 秒的有效光谱通过后自动就绪，不要求全天条数。",
            "help": [],
        }
    definitions = list_forms()
    schedule = study_schedule(subject, local_now)
    targets = schedule.targets
    closing_mode = schedule.closing
    study_start, study_end = schedule.start, schedule.end
    recording_complete = bool(study_end and local_now.date() > study_end)
    needs_recording = schedule.needs_recording
    with db() as conn:
        responses = conn.execute(
            """SELECT form_key,date_local,form_version,submitted_at_utc,client_submitted_at_utc
               FROM questionnaire_responses WHERE participant_id=? AND form_key IN ('morning','evening','s2')""",
            (subject["participant_id"],),
        ).fetchall()
        completed = {(r["form_key"], r["date_local"]): r["submitted_at_utc"] for r in responses}
        holds = sorted(day for pid, day in active_holds(conn) if pid == subject["participant_id"])
        progress = _portal_progress(conn, subject, targets, completed)
        waiting = _waiting_lighting(conn, subject)
        activity_diaries = diary.tasks(conn, subject, local_now)
    forms = []
    history_days = max(1, (min(local_now.date(), study_end) - study_start).days) if study_start and study_end else 1
    for days_back in range(history_days + 1):
        for definition in definitions:
            key = definition["key"]
            exposure_day = targets[key] - timedelta(days=days_back)
            is_makeup = exposure_day < form_target_date(key, local_now)
            assignment = form_assignment(subject, key, exposure_day, local_now.date())
            if not 1 <= assignment["study_day"] <= assignment["total_days"]:
                continue
            submitted_at = completed.get((key, assignment["date_local"]))
            if is_makeup and submitted_at:
                continue
            available = moment_available(
                key, exposure_day, local_now, woke=("morning", assignment["date_local"]) in completed
            )
            forms.append({
                **(definition if available else for_recall(definition)),
                "moment_available": available,
                "title": f"补填 {exposure_day.isoformat()} · {definition['title']}" if is_makeup else definition["title"],
                "version": FORM_VERSION,
                "task_id": f"{key}:{assignment['date_local']}",
                "is_makeup": is_makeup,
                "is_history": days_back > 1,
                **assignment,
                "time_scope": form_time_scope(key, exposure_day),
                "completed": bool(submitted_at),
                "submitted_at_utc": submitted_at,
            })
    exposure_date = targets["lighting"]
    lighting_tasks = []
    for days_back in range(history_days + 1):
        is_makeup, target = days_back > 0, exposure_date - timedelta(days=days_back)
        assignment = form_assignment(subject, "evening", target, local_now.date())
        if not 1 <= assignment["study_day"] <= assignment["total_days"]:
            continue
        item = light_service.portal_light_state(subject["participant_id"], target.isoformat())
        pending = waiting.get(target.isoformat(), [])
        if is_makeup and item.get("status") == "done" and not pending:
            continue
        item.update({
            "task_id": f"lighting:{target.isoformat()}",
            "max_bytes": settings.light_upload_max_bytes, "waiting": pending,
            "is_makeup": is_makeup,
            "is_history": days_back > 1,
            "title": f"补传 {target.isoformat()} Lighting" if is_makeup else "Lighting 光照记录",
            "date_local": target.isoformat(),
            "study_day": assignment["study_day"],
            "direct_upload": settings.light_storage_backend == "oss",
            "time_scope": {
                "range": f"{_display_date(target)}开始的记录",
                "explanation": (
                    "最终日次晨将原始数据保存到手机后上传；补传时选择对应实验日已保存的原始文件，无需开启新记录。网络失败保留原文件、稍后重试。"
                    if not needs_recording else
                    "选择这个实验日已保存的原始文件补传，不要为补传停止或重新开始今日记录。无法找到原文件时请联系主试。"
                    if is_makeup else
                    "次晨先将这份原始数据保存到手机，再开启当天记录并断开蓝牙、佩戴设备，随后上传。网络失败可稍后重试，不要删除原文件。"
                ),
            },
        })
        lighting_tasks.append(item)
    lighting = lighting_tasks[0] if lighting_tasks else {
        "status": "missing", "uploaded": False, "quality": None, "valid_pct": None,
        "date_local": exposure_date.isoformat(), "direct_upload": settings.light_storage_backend == "oss",
        "time_scope": form_time_scope("evening", exposure_date),
    }
    evening_at = completed.get(("evening", targets["evening"].isoformat()))
    morning_done = bool(completed.get(("morning", targets["morning"].isoformat())))
    first_day = needs_recording and local_now.date() == study_start
    # Before the study cut-off the same calendar day can be before sleep or after waking.
    choose_phase = bool(subject["status"] == "running" and not morning_done and study_start
                        and study_start <= targets["morning"] == targets["evening"]
                        and targets["morning"] == local_now.date() - timedelta(days=1)
                        and local_now.hour < settings.questionnaire_evening_cutoff_hour)
    evening_done = bool(evening_at and targets["evening"] == local_now.date())
    if choose_phase and evening_at:
        try:
            evening_done = datetime.fromisoformat(evening_at.replace("Z", "+00:00")).astimezone(
                local_now.tzinfo).date() == local_now.date()
        except ValueError:
            pass
    if subject["awaiting_final_morning"] and subject["final_end"]:
        final_day = date.fromisoformat(subject["final_end"])
        s2_done = completed.get(("s2", subject["final_end"]))
        forms.append({
            **get_form("s2"), "version": FORM_VERSION, "task_id": f"s2:{subject['final_end']}",
            "is_makeup": False, "calendar_date_local": local_now.date().isoformat(),
            "experiment_date_local": subject["final_end"], "date_local": subject["final_end"],
            "study_day": (final_day - date.fromisoformat(subject["start_date"])).days + 1,
            "total_days": (final_day - date.fromisoformat(subject["start_date"])).days + 1,
            "time_scope": {"label": "实验结束", "range": "结束正式曝光后", "explanation": "用于记录实验期间变化和参与体验。"},
            "completed": bool(s2_done), "submitted_at_utc": s2_done,
        })
    return {
        "study_title": "光迹计划（北京）",
        "portal_title": "LEHUE Study",
        "participant_id": subject["participant_id"],
        "study_timezone": settings.study_timezone,
        "status": subject["status"],
        "date_local": local_now.date().isoformat(),
        "calendar_date_local": local_now.date().isoformat(),
        "experiment_date_local": schedule.display_date.isoformat(),
        "study_day": schedule.study_day,
        "total_days": schedule.total_days,
        "study": {
            "start_date": subject["start_date"] or subject["expected_start"],
            "end_date": subject["end_date"] or subject["expected_end"],
            "pack_id": subject["pack_id"],
        },
        "read_only": subject["status"] != "running",
        "mode": "closing" if closing_mode else "study",
        "reminder_paused": "" in holds or subject["status"] != "running",
        "reminder_paused_dates": [day for day in holds if day],
        "owntracks": {"available": _owntracks_available(subject), "recommended_platform": _recommended_phone_os(subject["participant_id"])},
        "progress": progress,
        "gps": _gps_state(subject["participant_id"]),
        "lighting": lighting,
        "lighting_tasks": lighting_tasks,
        "activity_diaries": activity_diaries,
        "forms": forms,
        # A completed task can belong to a different submission in a second tab.
        # Report the original attempt even after a make-up task leaves the list.
        "questionnaire_receipts": {
            f"{row['form_key']}:{row['date_local']}": {
                key: row[key] for key in ("form_version", "submitted_at_utc", "client_submitted_at_utc")
            } for row in responses
        },
        "field_reminders": {
            "choose_phase": choose_phase,
            "needs_recording": needs_recording,
            "morning_open": moment_available("morning", targets["morning"], local_now),
            "morning_restart": {
                "show": needs_recording and not evening_done,
                "completed": morning_done,
                "first_day": first_day,
                "text": "首日直接开始今日记录并断开蓝牙" if first_day else "先保存前一天原始数据，再开始今日记录并断开蓝牙",
            },
            "evening_charge": {
                "show": subject["status"] == "running" and evening_done,
                "text": "睡前问卷已完成。请摘下光照吊坠，按教学要求放置并充电。明早再保存原件并上传。",
            },
            "wearing": "白天请按要求佩戴 Lighting；临时摘下后记得重新戴回。" if needs_recording else "",
            "raw_file": "上传后请保留 Lighting 原始文件，确认研究结束前不要删除。",
        },
        "notice": "实验已完成；此入口保留用于查看既有记录。" if subject["status"] == "completed" else (
            "正式曝光已结束；最终日次晨保存并上传最后一份 Lighting、填写最终晨间问卷，无需开启新记录。仍可补填睡前问卷和完成 S2；GPS 待缓存补传完再关闭。" if subject["awaiting_final_morning"] else
            "计划采集日期已结束；保存并补齐最后记录，无需开启新 Lighting。如已约定延期，请联系主试更新日期。" if recording_complete else
            "这是 LEHUE 被试专属工作入口。链接本身用于识别身份，请勿转发给他人。"
        ),
        "help": [
            {"title": "OwnTracks 没有回传", "text": "打开 OwnTracks，确认使用 Move 模式；允许始终定位、精确位置和后台运行，然后点一次上传/定位按钮。"},
            {"title": "问卷跨过午夜", "text": "晨间问卷记录昨晚睡眠；睡前问卷和 Lighting 仍归入入睡前开始的实验日。Portal 已自动标注归属日期。"},
            {"title": "Lighting 选错文件", "text": "直接重新上传正确的 CSV、XLSX 或 TXT。已收到的 raw 会保留，系统按实验日显示质量更好的结果。"},
        ],
    }


def _lighting_subject(token: str, date_local: str) -> tuple[sqlite3.Row, bool]:
    subject = _resolve_subject(token)
    if not subject:
        raise LookupError("invalid participant link")
    preparation_mode = subject["status"] in {"scheduled", "ready"} and bool(subject["preparation_started_at_utc"])
    if subject["status"] != "running" and not preparation_mode:
        raise ValueError("实验尚未处于运行状态，当前不能上传 Lighting")
    try:
        exposure_day = date.fromisoformat(date_local)
    except ValueError as exc:
        raise ValueError("Lighting 暴露日期必须使用 YYYY-MM-DD") from exc
    if preparation_mode:
        if subject["phone_only"]:
            raise ValueError("当前是手机预检，请待发放设备后再上传光谱原件")
        if exposure_day != local_today():
            raise ValueError("Lighting test upload date must be today")
        return subject, True
    # A selected task keeps its date even if midnight/closeout occurs before upload.
    start, end = study_bounds(subject)
    if not start or not end or not start <= exposure_day <= end:
        raise ValueError("所选实验日不在本次实验范围内")
    if exposure_day >= local_today():
        raise ValueError("请在该实验日的次晨保存并上传完整 Lighting 记录")
    return subject, False


def _lighting_participant(token: str, date_local: str) -> tuple[str, bool]:
    subject, is_test = _lighting_subject(token, date_local)
    return subject["participant_id"], is_test


def submit_lighting_path(token: str, date_local: str, filename: str, path: Path) -> dict:
    subject, is_test = _lighting_subject(token, date_local)
    return light_service.store_upload_path(
        subject["participant_id"], date_local, filename, path, "participant_portal",
        is_test=is_test, portal_token_id=subject["portal_token_id"],
    )


def prepare_lighting_direct(token: str, date_local: str, filename: str, size_bytes: int, sha256: str) -> dict:
    subject, is_test = _lighting_subject(token, date_local)
    return light_service.prepare_direct_upload(
        subject["participant_id"], date_local, filename, size_bytes, sha256,
        is_test=is_test, portal_token_id=subject["portal_token_id"],
    )


def complete_lighting_direct(token: str, upload_uid: str) -> dict:
    subject = _resolve_subject(token)
    if not subject:
        raise LookupError("invalid participant link")
    if subject["status"] != "running" and not (subject["status"] in {"scheduled", "ready"} and subject["preparation_started_at_utc"]):
        raise ValueError("the completed study portal is read-only")
    return light_service.complete_direct_upload(
        subject["participant_id"], upload_uid, portal_token_id=subject["portal_token_id"],
    )


def _client_submission_time(value: str) -> str:
    # Device time is an observation. Never use it for eligibility or assignment.
    if not value:
        return ""
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError
        return stamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("客户端提交时间必须包含时区") from exc


def submit_activity_diary(token: str, data: dict) -> dict:
    subject = _resolve_subject(token)
    if not subject:
        raise LookupError("invalid participant link")
    started = _client_submission_time(data.get("client_started_at_utc"))
    sent = _client_submission_time(data.get("client_submitted_at_utc"))
    if not started or not sent:
        raise ValueError("请保留日记的开始和提交时间")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        latest = conn.execute(
            "SELECT * FROM study_subjects WHERE participant_id=? AND portal_token_id=?",
            (subject["participant_id"], subject["portal_token_id"]),
        ).fetchone()
        if not latest:
            raise LookupError("invalid participant link")
        if study_bounds(latest) != study_bounds(subject):
            raise ValueError("实验日期已变更，请重新核对")
        now = datetime.now(ZoneInfo(settings.study_timezone))
        return diary.save(conn, latest, data, now, settings.study_timezone, started, sent)


def submit_questionnaire(
    token: str, form_key: str, answers: dict, date_local: str = "", *,
    form_version: str = "", client_submitted_at_utc: str = "",
    alertness_at_utc: str = "", recall_only: bool = False, after_waking: bool = False,
) -> dict:
    subject = _resolve_subject(token)
    if not subject:
        raise LookupError("invalid participant link")
    closing_mode = subject["status"] == "running" and bool(subject["awaiting_final_morning"])
    if subject["status"] != "running":
        raise ValueError("当前不能提交问卷")
    version = form_version or FORM_VERSION
    if version not in {FORM_VERSION, LEGACY_VERSION}:
        raise ValueError("问卷版本已更新，请刷新任务并核对答案")
    form = get_form(form_key, version)
    if not form:
        raise LookupError("questionnaire not found")
    if not isinstance(answers, dict):
        raise ValueError("问卷答案格式无效")
    if not isinstance(recall_only, bool) or not isinstance(after_waking, bool):
        raise ValueError("请核对问卷作答方式")
    if after_waking and (form_key != "evening" or version != FORM_VERSION or not date_local or recall_only):
        raise ValueError("起床后保留即时答案仅适用于指定实验日的新版睡前问卷")
    if (recall_only or alertness_at_utc) and (form_key == "s2" or version != FORM_VERSION):
        raise ValueError("该问卷不包含即时作答时间")
    if client_submitted_at_utc and not date_local:
        raise ValueError("待同步问卷必须指定原实验日")
    client_submitted = _client_submission_time(client_submitted_at_utc)
    local_now = datetime.now(ZoneInfo(settings.study_timezone))
    if form_key == "s2":
        if not closing_mode or not subject["final_end"]:
            raise ValueError("S2 is available only after formal exposure ends")
        exposure_day = date.fromisoformat(subject["final_end"])
        if date_local and date_local != exposure_day.isoformat():
            raise ValueError("S2 实验日与最终实验日不一致，请刷新任务")
        assignment = form_assignment(subject, form_key, exposure_day, local_now.date())
    else:
        try:
            exposure_day = date.fromisoformat(date_local) if date_local else form_target_date(form_key, local_now)
        except ValueError as exc:
            raise ValueError("实验日必须使用 YYYY-MM-DD") from exc
        # An explicitly opened task retains its date across midnight and closeout.
        if exposure_day > form_target_date(form_key, local_now):
            raise ValueError("该问卷尚未到填写时间；晨间问卷需在对应实验日的次日填写")
        start, end = study_bounds(subject)
        if not start or not end or not start <= exposure_day <= end:
            raise ValueError("所选实验日不在本次实验范围内")
        assignment = form_assignment(subject, form_key, exposure_day, local_now.date())
        if not 1 <= assignment["study_day"] <= assignment["total_days"]:
            raise ValueError("所选实验日不在本次实验范围内")
    observed = _client_submission_time(alertness_at_utc)
    moment_status = ""
    if form_key != "s2" and version == FORM_VERSION:
        # Distinguish device observation, user submission and server receipt.
        # Do not overwrite an earlier measured answer when a queued form arrives late.
        woke_at = None
        if form_key == "evening" and exposure_day < local_now.date():
            with db() as conn:
                woke_at = conn.execute(
                    """SELECT submitted_at_utc FROM questionnaire_responses
                       WHERE participant_id=? AND form_key='morning' AND date_local=?""",
                    (subject["participant_id"], assignment["date_local"]),
                ).fetchone()
        # The participant can report waking before the morning response is received.
        # Keep any earlier answers and assess their timestamps independently below.
        has_moment = any(answers.get(key) for key in ("alertness", "next_wake_constraint"))
        if after_waking and (exposure_day >= local_now.date() or not has_moment):
            raise ValueError("请核对待补填的睡前问卷日期和已记录的即时答案")
        available = moment_available(form_key, exposure_day, local_now, woke=after_waking or bool(woke_at))
        if not available or recall_only:
            form = for_recall(form)
        if recall_only and has_moment:
            raise ValueError("补填请跳过已错过的即时项目")
    normalized = validate_answers(form, answers or {})
    if form_key != "s2" and version == FORM_VERSION:
        if not normalized["alertness"]:
            if observed:
                raise ValueError("未记录即时状态时不能提交作答时刻")
            moment_status = "missed"
        elif not observed:
            moment_status = "untimed" if available else "late"
        else:
            instant = datetime.fromisoformat(observed).astimezone(local_now.tzinfo)
            if instant > local_now + timedelta(minutes=1) or (
                client_submitted and instant > datetime.fromisoformat(client_submitted)
            ):
                moment_status = "clock_conflict"
            else:
                woke = bool(woke_at and observed.rstrip("Z") >= woke_at["submitted_at_utc"].rstrip("Z"))
                moment_status = "in_window" if moment_available(form_key, exposure_day, instant, woke=woke) else "late"
    submitted = local_now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    try:
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # A concurrent reset or closeout must invalidate an in-flight check.
            latest = conn.execute(
                "SELECT * FROM study_subjects WHERE participant_id=? AND portal_token_id=?",
                (subject["participant_id"], subject["portal_token_id"]),
            ).fetchone()
            if not latest:
                raise LookupError("invalid participant link")
            if latest["status"] != "running" or study_bounds(latest) != study_bounds(subject):
                raise ValueError("实验状态或日期已变更，请刷新任务")
            conn.execute(
                """INSERT INTO questionnaire_responses(
                    participant_id,date_local,calendar_date_local,study_day,form_key,form_version,
                    answers_json,submitted_at_utc,client_submitted_at_utc,alertness_at_utc,moment_status
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    subject["participant_id"],
                    assignment["date_local"],
                    assignment["calendar_date_local"],
                    assignment["study_day"],
                    form_key,
                    version,
                    json.dumps(normalized, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                    submitted,
                    client_submitted,
                    observed,
                    moment_status,
                ),
            )
    except sqlite3.IntegrityError as exc:
        with db() as conn:
            existing = conn.execute(
                """SELECT answers_json,submitted_at_utc,client_submitted_at_utc,calendar_date_local,study_day,form_version
                   FROM questionnaire_responses WHERE participant_id=? AND date_local=? AND form_key=?""",
                (subject["participant_id"], assignment["date_local"], form_key),
            ).fetchone()
        if existing and existing["form_version"] == version and json.loads(existing["answers_json"]) == normalized:
            assignment = form_assignment(subject, form_key, exposure_day, date.fromisoformat(existing["calendar_date_local"]))
            return {"ok": True, "duplicate": True, "form_key": form_key, **assignment,
                    "study_day": existing["study_day"], "client_submitted_at_utc": existing["client_submitted_at_utc"],
                    "submitted_at_utc": existing["submitted_at_utc"]}
        raise ValueError("该实验日的这份问卷已经提交，无需重复填写") from exc
    return {"ok": True, "form_key": form_key, **assignment, "submitted_at_utc": submitted,
            "client_submitted_at_utc": client_submitted}
