"""Operational read models. No writes to collection records or completion decisions."""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, date, time, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response

from app.core import config
from app.core.audit import audit, record_audit, now_iso
from app.core.db import db
from app.core.web_security import require_operator, require_operator_write, require_pi
from app.modules.acquisition_qc import service as qc
from app.modules.gps.service import latest_online_state
from app.modules.light.service import is_eligible, quality_rank
from app.modules.study.followup import active_holds, can_remind
from app.modules.study.schedule import study_bounds, study_schedule, moment_available
from app.modules.study.closeout import closeout_checks
from .followups import recent

router = APIRouter()


def clock():
    return datetime.now(ZoneInfo(config.settings.study_timezone))


def overview(conn, subjects, now):
    """Use indexed last GPS deliveries and saved diagnoses, never replay all GPS from the homepage."""
    today = now.date()
    yesterday = today - timedelta(days=1)
    am, pm = yesterday.isoformat(), today.isoformat()
    settings = config.settings
    holds = active_holds(conn)
    totals = Counter()
    tasks = []
    issues = defaultdict(list)
    archived = {tuple(r) for r in conn.execute("""SELECT participant_id,date_local,incident_type
        FROM incidents WHERE source='acquisition_qc' AND status='closed' AND auto_resolved=0""")}
    for r in conn.execute("""SELECT participant_id,date_local,incident_type,source,hold_contact
                FROM incidents WHERE status='open' ORDER BY updated_at_utc DESC"""):
        issues[r["participant_id"]].append(dict(r))
    for subject in subjects:
        pid = subject["participant_id"]
        plan = study_schedule(subject, now)
        start, end = plan.start, plan.end
        gps = latest_online_state(conn, pid, now)
        subject["gps_last_received_at_utc"] = gps["last_received_at_utc"]
        subject["gps_status"] = gps["status"]
        subject["total_days"] = plan.total_days
        subject["collection_days"] = []
        if not start or not end or start > today:
            continue
        forms = {(r[0], r[1]): r[2] for r in conn.execute(
            """SELECT date_local,form_key,moment_status FROM questionnaire_responses
               WHERE participant_id=? AND date_local BETWEEN ? AND ?""", (pid, start.isoformat(), pm))}
        items = []
        history = {}

        def add(group, day, title, detail, priority=3, contact="", upload_uid=""):
            held = not can_remind(holds, pid, day)
            if day not in history:
                history[day] = recent(conn, pid, day)
            if (pid, day, "missing_" + group) in archived:
                contact = ""
            items.append(dict(group=group, date_local=day, title=title, detail=detail, priority=priority,
                              held=held, contact="" if held else contact, followup=history[day],
                              upload_uid=upload_uid or ""))

        if start <= yesterday <= end:
            totals["morning_due"] += 1
            if (am, "morning") in forms:
                totals["morning_received"] += 1
                if forms[am, "morning"] == "in_window":
                    totals["morning_in_window"] += 1
            else:
                instant = moment_available("morning", yesterday, now)
                if instant and can_remind(holds, pid, am):
                    totals["morning_open"] += 1
                closed = now.hour >= settings.qc_day_close_hour
                add("morning", am, "晨表未收" + (" · 12:00 前" if instant else " · 可补回忆项"),
                    f"{pm} 晨起。先核对是否已提交待同步。" +
                    ("请勿为填写叫醒被试。" if instant else "无需回忆刚醒的困倦。"),
                    1 if now.hour >= 9 else 4,
                    "qc" if closed else "morning" if 9 <= now.hour < 23 else "")
        if start <= today <= end and not plan.closing:
            totals["evening_due"] += 1
            if (pm, "evening") in forms:
                totals["evening_received"] += 1
            elif 21 <= now.hour < 23 and moment_available("evening", today, now):
                add("evening", pm, "今晚睡前问卷未收", "让被试在准备入睡时自行填写，先核对是否需要跟进。", 2, "evening")
        if plan.needs_recording and gps["status"] in ("offline", "never", "backfilling", "unknown"):
            buffering = gps["status"] == "backfilling"
            add("gps", pm, "GPS 正在补传" if buffering else "GPS 暂无近期有效回传",
                "等待缓存回传后再看覆盖。" if buffering else "先核对网络、采集权限和最后一次实际记录时刻。", 3 if buffering else 2)
        swap = conn.execute("""SELECT id,pack_id,light_serial,effective_from_date FROM device_assignments
                WHERE participant_id=? AND pack_id=? AND effective_to_utc='' AND swap_check='pending'""",
                (pid, subject["pack_id"])).fetchone()
        if swap:
            add("device", swap["effective_from_date"], "换机后核验 · " + swap["pack_id"],
                f"核对新光谱仪 {swap['light_serial'] or '（序列号未登记）'}、10 秒间隔和实际开录状态。", 1)
            items[-1]["swap_id"] = swap["id"]
        # Review the preferred original, using the same deterministic ordering as daily QC.
        best = {}
        pending = Counter()
        for raw in conn.execute("""SELECT f.*,q.median_interval_seconds,q.spectrum_bins,q.longest_gap_seconds
                FROM lighting_files f LEFT JOIN lighting_hourly_qc q ON q.upload_uid=f.upload_uid
                WHERE f.participant_id=? AND f.date_local BETWEEN ? AND ?
                    AND f.is_test=0 AND f.upload_status<>'abandoned'""", (pid, start.isoformat(), min(today, end).isoformat())):
            light = dict(raw)
            day = light["date_local"]
            if light["upload_status"] != "qc":
                pending[day] += 1
            elif day not in best or quality_rank(light) < quality_rank(best[day]):
                best[day] = light
        if start <= yesterday <= end:
            totals["light_due"] += 1
            if am in best:
                totals["light_received"] += 1
                totals["light_eligible"] += int(is_eligible(best[am]))
            elif not pending[am] and now.hour >= 12:
                add("light", am, "前一日光谱未收", "先核对原件是否已保存或仍在上传。", 2,
                    "qc" if now.hour >= settings.qc_day_close_hour else "")
        for day, count in pending.items():
            add("light", day, f"光谱待确认 · {count} 份", "先查原上传状态，完成确认前勿重复要求上传。", 2)
            items[-1]["pending_uploads"] = count
        needs_review = set()
        for day, light in best.items():
            diag = qc.light_diagnostics(light)
            if diag["light_warning"] or not is_eligible(light):
                needs_review.add(day)
                add("light", day, "光谱需核对", diag["light_warning"] or "核对文件质量、归属和原件。",
                    2, upload_uid=light["upload_uid"])
        # An upper bound from already closed missing forms/files. No new GPS scan,
        # and no inference about AX3 or research eligibility.
        closed_end = min(end, yesterday if now.hour >= settings.qc_day_close_hour else yesterday - timedelta(days=1))
        # This grid describes receipts, not QC eligibility. Reuse this snapshot's
        # forms and preferred files. Only the detailed matrix needs daily GPS.
        for offset in range((min(today, end) - start).days + 1):
            day = start + timedelta(days=offset)
            key = day.isoformat()
            light = "missing"
            if key in needs_review:
                light = "review"
            elif pending[key]:
                light = "pending"
            elif key in best:
                light = "ok"
            subject["collection_days"].append({
                "evening": (key, "evening") in forms, "morning": (key, "morning") in forms,
                "light": light, "due": day <= closed_end, "held": not can_remind(holds, pid, key),
            })
        closing_days = max(0, (closed_end - start).days + 1)
        complete_files = sum(
            1 for d, raw in best.items() if d <= closed_end.isoformat()
            and (d, "morning") in forms and (d, "evening") in forms and is_eligible(raw)
        )
        possible = plan.total_days - closing_days + complete_files
        if not plan.closing and plan.total_days >= 10 and possible <= 10:
            add("review", min(today, end).isoformat(), "采集完整日余量不足",
                f"按已到核查时间的问卷与文件估计，若不补齐至多 {possible} 天。请查矩阵，另核 GPS 和实际佩戴。", 2)
        if plan.closing:
            check = closeout_checks(conn, subject)
            outstanding = check["missing"] + (["有未完成上传"] if check["pending_uploads"] else [])
            add("device", end.isoformat(), "等待收尾" if outstanding else "资料已齐，可结题",
                "、".join(outstanding) or "核对实物及腕表原件状态。", 2)
        elif end <= today + timedelta(days=1):
            add("device", end.isoformat(), "已到计划结束日" if end <= today else "明日到期",
                "核对是否延期、结束曝光和设备回收安排。", 2)
        for issue in issues[pid]:
            day, kind = issue["date_local"], issue["incident_type"]
            if issue["source"] != "acquisition_qc":
                add("review", day, "暂停催补" if issue["hold_contact"] else "人工异常待核对",
                    "到异常页核对内部记录。", 4)
                continue
            if not start.isoformat() <= day <= min(today, end).isoformat():
                continue
            if (kind == "missing_morning" and ((day, "morning") in forms or day == am)
                    or kind == "missing_evening" and (day, "evening") in forms):
                continue
            if "light" in kind and (day in best or day in pending or day == am):
                continue
            is_form = kind in ("missing_evening", "missing_morning")
            group = kind[8:] if is_form else "light" if "light" in kind else "gps"
            add(group, day, {"morning":"往日晨表待补","evening":"往日晚表待补","light":"往日光谱待核对",
                             "gps":"GPS 覆盖待复核"}[group], "上次核查记录，以最新回执为准。",
                3, "qc" if is_form or kind == "missing_light" else "")
        if not items:
            continue
        items.sort(key=lambda x: (x["held"], x["priority"]))
        tasks.append(dict(participant_id=pid, assigned_ra=subject["assigned_ra"],
                          study_day=plan.study_day, items=items))
    tasks.sort(key=lambda x: (x["items"][0]["held"], x["items"][0]["priority"], x["participant_id"]))
    returns = [dict(r) for r in conn.execute("""SELECT pack_id,COALESCE(NULLIF(current_participant_id,''),
        (SELECT participant_id FROM device_assignments WHERE id=device_packs.ax3_pending_assignment)) AS participant_id,
        status,expected_return_date,ax3_pending_assignment FROM device_packs WHERE status IN ('returning','returned')
        OR ax3_pending_assignment<>0
        ORDER BY expected_return_date, pack_id""")]
    return dict(tasks=tasks, counts=dict(totals), returns=returns, date_local=pm,
                local_time=now.isoformat(timespec="seconds"), close_hour=settings.qc_day_close_hour)


@router.post("/api/v1/web/subjects/{pid}/swap-check")
def confirm_swap(pid: str, data: dict, operator=Depends(require_operator_write)):
    assignment = data.get("assignment_id")
    if type(assignment) is not int or data.get("confirmed") is not True:
        raise HTTPException(400, "请核实新仪器后再登记。")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute("""SELECT a.pack_id,a.swap_check FROM device_assignments a
            JOIN study_subjects s ON s.participant_id=a.participant_id AND s.pack_id=a.pack_id
            WHERE s.status='running' AND a.participant_id=? AND a.id=? AND a.effective_to_utc=''""",
            (pid, assignment)).fetchone()
        if not current or not current["swap_check"]:
            raise HTTPException(409, "分配已改变，请刷新并核对实物。")
        if current["swap_check"] == "pending":
            conn.execute("""UPDATE device_assignments SET swap_check='confirmed',swap_checked_at_utc=?,
                            swap_checked_by=? WHERE id=?""", (now_iso(), operator.username, assignment))
            record_audit(conn, operator.username, "device.swap.check", "participant", pid,
                         {"assignment": assignment, "pack": current["pack_id"]})
    return {"ok": True}


def _answers(row):
    try:
        value = json.loads(row["answers_json"]) if row else {}
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def _wear_items(value, allowed):
    return [s for s in value if s in allowed] if isinstance(value, list) else []


def _receipt(form):
    if not form:
        return None
    return {key: form[key] for key in ("moment_status", "form_version", "alertness_at_utc",
                                      "client_submitted_at_utc", "submitted_at_utc")}


def _wake_delay(wake, day, recorded):
    if not (wake and recorded):
        return None
    try:
        first = datetime.fromisoformat(recorded)
        if first.tzinfo:
            first = first.astimezone(ZoneInfo(config.settings.study_timezone)).replace(tzinfo=None)
        awake = datetime.fromisoformat(day + "T" + wake)
        return round((first - awake).total_seconds() / 60)
    except (ValueError, TypeError):
        return None


def _utc_instant(value):
    if not value:
        return None
    try:
        instant = datetime.fromisoformat(value)
        return instant.astimezone(timezone.utc) if instant.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def _day_packs(day, subject, assignments):
    """Intersect half-open custody, formal exposure and local calendar windows."""
    zone = ZoneInfo(config.settings.study_timezone)
    midnight = datetime.combine(day, time.min, tzinfo=zone)
    lower = midnight.astimezone(timezone.utc)
    upper = (midnight + timedelta(days=1)).astimezone(timezone.utc)
    started = _utc_instant(subject["formal_started_at_utc"])
    stopped = _utc_instant(subject["exposure_ended_at_utc"])
    lower = max(lower, started or lower)
    upper = min(upper, stopped or upper)
    local_date = day.isoformat()
    final_day = subject["final_end"] or (subject["end_date"] if subject["status"] == "completed" else "")
    review = (not started and local_date == subject["start_date"]) or (not stopped and local_date == final_day)
    packs = []
    for row in assignments:
        first = _utc_instant(row["effective_from_utc"])
        last = _utc_instant(row["effective_to_utc"])
        # Date-only history cannot distinguish a midnight handover from one later that day.
        if not first and row["effective_from_date"] > local_date:
            continue
        if not last and row["effective_to_date"] and row["effective_to_date"] < local_date:
            continue
        active_from = max(lower, first or lower)
        if active_from >= min(upper, last or upper):
            continue
        packs.append((active_from, row["pack_id"]))
        if not first or (not last and (row["effective_to_date"] or row["effective_to_utc"])):
            review = True
    return [pack_id for _, pack_id in sorted(packs)], review


def _days(conn, subject, rows, now):
    pid = subject["participant_id"]
    start, end = study_bounds(subject)
    if not start or not end:
        return []
    forms = {(r["date_local"], r["form_key"]): r for r in conn.execute(
        "SELECT * FROM questionnaire_responses WHERE participant_id=?", (pid,))}
    diaries = {r[0]: r[1] for r in conn.execute(
        "SELECT date_local,mode FROM activity_diaries WHERE participant_id=?", (pid,))}
    assignments = conn.execute("""SELECT pack_id,effective_from_date,effective_to_date,
        effective_from_utc,effective_to_utc FROM device_assignments WHERE participant_id=? ORDER BY id""", (pid,)).fetchall()
    answer = []
    for row in rows:
        day = row["date_local"]
        d = date.fromisoformat(day)
        next_day = (d + timedelta(days=1)).isoformat()
        packs, pack_time_review = _day_packs(d, subject, assignments)
        morning = forms.get((day, "morning"))
        evening = forms.get((day, "evening"))
        wear = _answers(evening)
        # Wake time in morning[d] refers to calendar d+1, so the start of d uses morning[d-1].
        wake = _answers(forms.get(((d - timedelta(days=1)).isoformat(), "morning"))).get("wake_time") if d > start else None
        if not isinstance(wake, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", wake):
            wake = None
        record = {k: row.get(k) for k in (
            "participant_id", "date_local", "study_day", "status", "gps_quality", "gps_point_count",
            "gps_max_gap_seconds", "gps_boundary", "gps_first_recorded_at_utc", "gps_last_recorded_at_utc",
            "lighting", "light_records_valid", "light_record_start", "light_record_end", "light_coverage_minutes",
            "light_upload_uid", "light_warning", "light_interval_seconds", "light_spectrum_bins", "light_gap_seconds",
            "pending_lighting_count", "missing_items", "contact_held")}
        record.update(
            morning=_receipt(morning), evening=_receipt(evening), morning_calendar=next_day,
            morning_open=d < now.date(), evening_open=d <= now.date() and (
                d < now.date() or now.hour >= config.settings.questionnaire_evening_cutoff_hour),
            wear=_wear_items(wear.get("wear_events"), ("light_off","phone_away","ax3_off","other","uncertain","none")),
            periods=_wear_items(wear.get("wear_periods"), ("morning","afternoon","evening","unknown")),
            wake_time=wake, wake_to_first_minutes=_wake_delay(wake, day, row.get("light_record_start")),
            diary=diaries.get(day, ""), packs=packs, pack_time_review=pack_time_review,
        )
        answer.append(record)
    return answer


def timeline(pid):
    with db() as conn:
        conn.execute("BEGIN")
        now = clock()
        subject = conn.execute("""SELECT * FROM study_subjects
            WHERE participant_id=? AND status IN ('running','completed')""", (pid,)).fetchone()
        if not subject:
            raise HTTPException(404, "当前状态无法查看采集矩阵。")
        plan = study_schedule(subject, now)
        rows = qc.daily_qc_rows(conn=conn, now_local=now, participant_id=pid)
        days = _days(conn, subject, rows, now)
        counts = Counter(r["status"] for r in days)
        total = plan.total_days
        possible = counts["ok"] + counts["pending"] + max(total-len(days), 0)
        risk = ""
        if subject["status"] == "running" and total >= 10 and possible <= 10:
            risk = "若已判缺日期不再补齐，按现计划最多可达 %s 个采集完整日。请核对可补资料及后续安排。" % possible
        return dict(participant_id=pid, days=days, total_days=total, start=subject["start_date"],
                    end=subject["final_end"] or subject["end_date"], complete=counts["ok"], pending=counts["pending"],
                    risk=risk, timezone=config.settings.study_timezone)


@router.get("/api/v1/web/subjects/{pid}/timeline")
def read_timeline(pid: str, operator=Depends(require_operator)):
    return timeline(pid)


@router.get("/api/v1/web/study-days/export")
def export_days(operator=Depends(require_pi)):
    with db() as conn:
        conn.execute("BEGIN")
        now = clock()
        by_id = defaultdict(list)
        for row in qc.daily_qc_rows(conn=conn, now_local=now):
            by_id[row["participant_id"]].append(row)
        lines = []
        for subject in conn.execute("""SELECT * FROM study_subjects WHERE status IN ('running','completed')
                                       ORDER BY participant_id"""):
            for day in _days(conn, subject, by_id[subject["participant_id"]], now):
                day["study_timezone"] = config.settings.study_timezone
                lines.append(json.dumps(day, ensure_ascii=False) + "\n")
    audit(operator.username, "study_days.export", detail={"day_count": len(lines)})
    return Response("".join(lines), media_type="application/x-ndjson",
                    headers={"Content-Disposition": 'attachment; filename="study-days.jsonl"', "Cache-Control": "no-store"})
