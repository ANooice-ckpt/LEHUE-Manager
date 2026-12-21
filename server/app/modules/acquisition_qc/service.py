"""Combine exposure-day measurements, questionnaires and operational incidents."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from threading import Lock
from zoneinfo import ZoneInfo

from app.core import config
from app.core.db import db
from app.modules.gps import service as gps_service
from app.modules.light import service as light_service
from app.modules.study.schedule import study_bounds
from app.modules.study.followup import active_holds, can_remind


_run_lock = Lock()


def _now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _date_range(start: date, end: date):
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def _utc_bounds(day: date) -> tuple[str, str]:
    zone = ZoneInfo(config.settings.study_timezone)
    start = datetime.combine(day, time.min, tzinfo=zone).astimezone(timezone.utc)
    end = (datetime.combine(day, time.min, tzinfo=zone) + timedelta(days=1)).astimezone(timezone.utc)
    return start.isoformat().replace("+00:00", "Z"), end.isoformat().replace("+00:00", "Z")


def daily_qc_rows() -> list[dict]:
    now_local = datetime.now(ZoneInfo(config.settings.study_timezone))
    today = now_local.date()
    with db() as conn:
        conn.execute("BEGIN")
        holds = active_holds(conn)
        subjects = [dict(row) for row in conn.execute("SELECT participant_id,batch_id,status,start_date,end_date,final_end,awaiting_final_morning FROM study_subjects WHERE status IN ('running','completed') AND start_date<>'' ORDER BY participant_id")]
        forms = {(row["participant_id"], row["date_local"], row["form_key"]) for row in conn.execute("SELECT participant_id,date_local,form_key FROM questionnaire_responses")}
        light_rows = [dict(row) for row in conn.execute("SELECT * FROM lighting_files WHERE upload_status='qc' AND is_test=0")]
        pending = {(row[0], row[1]): row[2] for row in conn.execute(
            """SELECT participant_id,date_local,COUNT(*) FROM lighting_files
               WHERE is_test=0 AND upload_status IN ('pending','uploaded') GROUP BY participant_id,date_local"""
        )}
        best: dict[tuple[str, str], dict] = {}
        for row in light_rows:
            key = (row["participant_id"], row["date_local"])
            if key not in best or light_service.quality_rank(row) < light_service.quality_rank(best[key]):
                best[key] = row

        results: list[dict] = []
        for subject in subjects:
            start, planned_end = study_bounds(subject, fallback_end=today)
            if not start:
                continue
            end = min(planned_end, today)
            if end < start:
                continue
            for exposure_day in _date_range(start, end):
                day_text = exposure_day.isoformat()
                light = best.get((subject["participant_id"], day_text))
                pending_count = pending.get((subject["participant_id"], day_text), 0)
                start_utc, end_utc = _utc_bounds(exposure_day)
                gps_summary = gps_service.daily_acquisition_summary(
                    subject["participant_id"], start_utc, end_utc, conn=conn
                )
                gps = gps_summary["complete"]
                evening = (subject["participant_id"], day_text, "evening") in forms
                morning = (subject["participant_id"], day_text, "morning") in forms
                issues: list[dict[str, str]] = []
                due = exposure_day < today - timedelta(days=1) or (
                    exposure_day == today - timedelta(days=1) and now_local.hour >= config.settings.qc_day_close_hour
                )
                if due:
                    if not evening:
                        issues.append({"type": "missing_evening", "label": "当晚问卷"})
                    if not light and pending_count:
                        issues.append({"type": "pending_light", "label": "Lighting 已登记，等待上传或校验完成"})
                    elif not light:
                        issues.append({"type": "missing_light", "label": "Lighting未上传"})
                    elif light["quality"] == "insufficient":
                        issues.append({"type": "insufficient_light", "label": f"Lighting样本不足（{light['valid_pct']:.1f}%）"})
                    elif light["quality"] != "valid":
                        issues.append({"type": "unreadable_light", "label": "Lighting无法解析"})
                    if light and light["parse_error"] == light_service.CONTENT_DATE_WARNING:
                        issues.append({"type": "wrong_day_light", "label": light_service.CONTENT_DATE_WARNING})
                    elif light and light["parse_error"] and light["quality"] != "unreadable":
                        issues.append({"type": "review_light", "label": "Lighting 需核对：" + light["parse_error"]})
                    if light and light_service.filename_conflicts(light):
                        issues.append({"type": "wrong_assignment_light", "label": "Lighting文件名归属冲突"})
                    if light and light["coverage_minutes"] is not None and light["coverage_minutes"] < light_service.SHORT_COVERAGE_MINUTES:
                        issues.append({
                            "type": "short_light_coverage",
                            "label": f"Lighting记录明显过短（{light['coverage_minutes'] / 60:.1f}h）",
                        })
                    if gps_summary["point_count"] == 0:
                        issues.append({"type": "missing_gps", "label": "GPS"})
                    elif not gps:
                        details = [f"{gps_summary['point_count']}点"]
                        if "long_gap" in gps_summary["issues"]:
                            details.append(f"最大断档{gps_summary['max_gap_seconds'] / 3600:.1f}h")
                        first_day_partial = exposure_day == start and gps_summary["issues"] == ["late_first_point"]
                        issues.append({
                            "type": "first_day_partial" if first_day_partial else "insufficient_gps",
                            "label": "首日 GPS 未覆盖零点起的完整日，暂未计完整日；请主试核对实际启动时间" if first_day_partial else f"GPS覆盖不足（{'，'.join(details)}）",
                        })
                    if not morning:
                        issues.append({"type": "missing_morning", "label": "晨间问卷"})
                status = "pending" if not due else "missing" if issues else "ok"
                results.append({
                    "participant_id": subject["participant_id"], "batch_id": subject["batch_id"],
                    "contact_allowed": subject["status"] == "running" and can_remind(holds, subject["participant_id"], day_text),
                    "contact_held": not can_remind(holds, subject["participant_id"], day_text),
                    "date_local": day_text, "morning_date": day_text,
                    "study_day": (exposure_day - start).days + 1, "status": status,
                    "evening": evening, "morning": morning, "gps": gps,
                    "gps_quality": "ok" if gps else "missing" if gps_summary["point_count"] == 0 else "gps_insufficient",
                    "gps_point_count": gps_summary["point_count"],
                    "gps_first_recorded_at_utc": gps_summary["first_recorded_at_utc"],
                    "gps_last_recorded_at_utc": gps_summary["last_recorded_at_utc"],
                    "gps_max_gap_seconds": gps_summary["max_gap_seconds"],
                    "gps_coverage_issues": gps_summary["issues"],
                    "pending_lighting_count": pending_count,
                    "lighting": (("pending" if pending_count else "missing") if not light else
                                 "needs_review" if light["quality"] == "valid" and not light_service.is_eligible(light)
                                 else light["quality"]),
                    "light_valid_pct": light["valid_pct"] if light else None,
                    "light_records_valid": light["records_valid"] if light else None,
                    "light_records_total": light["records_total"] if light else None,
                    "light_record_start": light["record_start"] if light else "",
                    "light_record_end": light["record_end"] if light else "",
                    "light_coverage_minutes": light["coverage_minutes"] if light else None,
                    "photopic_mean": light["photopic_mean"] if light else None,
                    "melanopic_mean": light["melanopic_mean"] if light else None,
                    "issues": issues, "missing_items": "、".join(item["label"] for item in issues),
                })
    return results


def run_daily_qc(operator: str) -> dict:
    with _run_lock:
        return _sync_incidents(operator, daily_qc_rows())


def _sync_incidents(operator, rows):
    running_ids: set[str]
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        running_ids = {row["participant_id"] for row in conn.execute("SELECT participant_id FROM study_subjects WHERE status='running'")}
        expected_incidents: set[str] = set()
        valid_days: dict[str, int] = {}
        for row in rows:
            if row["status"] == "ok":
                valid_days[row["participant_id"]] = valid_days.get(row["participant_id"], 0) + 1
            if row["participant_id"] not in running_ids or row["status"] != "missing":
                continue
            for item in row["issues"]:
                if item["type"] == "first_day_partial":
                    continue  # Explain the boundary in QC without asking the participant to fabricate data.
                uid = f"acq_{row['participant_id']}_{row['date_local']}_{item['type']}"
                expected_incidents.add(uid)
                existing = conn.execute("SELECT status FROM incidents WHERE incident_uid=?", (uid,)).fetchone()
                summary = f"{row['participant_id']} 暴露日 {row['date_local']}：{item['label']}"
                now = _now_iso()
                if existing:
                    if existing["status"] != "closed":
                        conn.execute("UPDATE incidents SET status='open',summary=?,updated_at_utc=? WHERE incident_uid=?", (summary, now, uid))
                else:
                    conn.execute(
                        """INSERT INTO incidents(incident_uid,participant_id,date_local,source,incident_type,severity,status,summary,created_at_utc,updated_at_utc)
                           VALUES(?,?,?,?,?,'normal','open',?,?,?)""",
                        (uid, row["participant_id"], row["date_local"], "acquisition_qc", item["type"], summary, now, now),
                    )
        auto_open = [row["incident_uid"] for row in conn.execute("SELECT incident_uid FROM incidents WHERE source='acquisition_qc' AND status='open'")]
        for uid in auto_open:
            if uid not in expected_incidents:
                conn.execute("UPDATE incidents SET status='closed',updated_at_utc=? WHERE incident_uid=?", (_now_iso(), uid))
        participant_ids = {row["participant_id"] for row in rows}
        for participant_id in participant_ids:
            conn.execute("UPDATE study_subjects SET valid_days=?,updated_at_utc=? WHERE participant_id=?", (valid_days.get(participant_id, 0), _now_iso(), participant_id))
    return {
        "rows": rows,
        "summary": {
            "total": len(rows),
            "ok": sum(row["status"] == "ok" for row in rows),
            "missing": sum(row["status"] == "missing" for row in rows),
            "pending": sum(row["status"] == "pending" for row in rows),
        },
        "operator": operator,
    }
