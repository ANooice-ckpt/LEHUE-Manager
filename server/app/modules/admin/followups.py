"""Append-only handover records. A preview, a clipboard action and human contact differ."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException

from app.core import config
from app.core.audit import record_audit
from app.core.db import db
from app.core.web_security import require_operator, require_operator_write
from app.modules.study.followup import active_holds, can_remind
from app.modules.study.schedule import study_bounds, moment_available

router = APIRouter()
DURATIONS = {"claimed": 30, "contacted": 240, "waiting": 720}


def migrate(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS field_followups (
        id INTEGER PRIMARY KEY, participant_id TEXT NOT NULL REFERENCES study_subjects(participant_id),
        date_local TEXT NOT NULL, operator TEXT NOT NULL, status TEXT NOT NULL,
        at_utc TEXT NOT NULL, next_at_utc TEXT NOT NULL, previous_id INTEGER NOT NULL,
        UNIQUE(participant_id,date_local,previous_id))""")
    conn.execute("""CREATE INDEX IF NOT EXISTS idx_followup_last
                 ON field_followups(participant_id,date_local,id DESC)""")


def recent(conn, pid, day):
    row = conn.execute("""SELECT id,operator,status,at_utc,next_at_utc FROM field_followups
                          WHERE participant_id=? AND date_local=? ORDER BY id DESC LIMIT 1""",
                       (pid, day)).fetchone()
    return dict(row) if row else None


def _now():
    return datetime.now(timezone.utc)


def _stamp(instant):
    return instant.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _check(conn, pid, day, now):
    subject = conn.execute("SELECT * FROM study_subjects WHERE participant_id=? AND status='running'", (pid,)).fetchone()
    try:
        exposure = date.fromisoformat(day)
    except (ValueError, TypeError):
        exposure = None
    start, end = study_bounds(subject or {})
    if not (exposure and exposure.isoformat() == day and start and end and start <= exposure <= min(end, now.date())
            and can_remind(active_holds(conn), pid, day)):
        raise HTTPException(409, "该日期已暂停催补、超出实验范围或已停收，请刷新。")
    return exposure


def _message(conn, pid, day, exposure, kind, local):
    if not kind:
        return ""
    submitted = conn.execute("""SELECT 1 FROM questionnaire_responses
          WHERE participant_id=? AND date_local=? AND form_key=?""", (pid, day, kind)).fetchone()
    if submitted:
        raise HTTPException(409, "服务器已收到该问卷，已停止催补。")
    if conn.execute("""SELECT 1 FROM incidents WHERE participant_id=? AND date_local=?
            AND source='acquisition_qc' AND status='closed' AND auto_resolved=0 AND incident_type=?""",
            (pid, day, "missing_" + kind)).fetchone():
        raise HTTPException(409, "该项已由主试归档，请先核对异常记录。")
    if kind == "morning" and exposure == local.date() - timedelta(days=1):
        if moment_available(kind, exposure, local):
            return "早上好！如果已经起床，方便时请打开 LEHUE 填写今天的晨间问卷。若已提交请忽略。"
        return "方便时请打开 LEHUE，补充今天晨间问卷里还记得的内容。无需回忆刚醒时的困倦。"
    if kind == "evening" and exposure == local.date() and local.hour >= 21 and moment_available(kind, exposure, local):
        return "准备入睡时，请打开 LEHUE 填写今天的睡前问卷。若已提交请忽略。"
    raise HTTPException(409, "日期或时段已变，请刷新待办。")


def get_state(pid, day, kind, operator, change=None):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE" if change is not None else "BEGIN")
        now = _now()
        local = now.astimezone(ZoneInfo(config.settings.study_timezone))
        exposure = _check(conn, pid, day, local)
        last = recent(conn, pid, day)
        if kind not in ("", "morning", "evening"):
            raise HTTPException(400, "请核对待办时段")
        # A receipt can arrive between human contact and logging it. Recheck
        # eligibility only when previewing or claiming, never issue text on a log.
        recording = change is not None and change.get("status") in ("contacted", "waiting")
        message = "" if recording else _message(conn, pid, day, exposure, kind, local)
        already = last and last["next_at_utc"] > _stamp(now)
        own_claim = already and last["operator"] == operator and last["status"] == "claimed"
        if change is not None:
            status, version = change.get("status"), change.get("previous_id")
            if not isinstance(status, str) or status not in DURATIONS or type(version) is not int:
                raise HTTPException(400, "请刷新后选择跟进动作")
            current_version = last["id"] if last else 0
            if current_version != version:
                # Lost response followed by the identical retry is harmless.
                prior = conn.execute("SELECT previous_id FROM field_followups WHERE id=?", (current_version,)).fetchone()
                if not (prior and prior[0] == version and last["operator"] == operator and last["status"] == status):
                    raise HTTPException(409, "该日已有新的跟进记录，请刷新并核对，避免重复联系。")
            elif recording and not (last and last["operator"] == operator and last["status"] == "claimed"):
                raise HTTPException(409, "请先认领当天跟进，再登记实际联系结果。")
            elif already and (not own_claim or status == "claimed"):
                raise HTTPException(409, "已有人跟进，请等到下次复核时间。")
            else:
                end = _stamp(now + timedelta(minutes=DURATIONS[status]))
                conn.execute("""INSERT INTO field_followups
                    (participant_id,date_local,operator,status,at_utc,next_at_utc,previous_id)
                    VALUES (?,?,?,?,?,?,?)""", (pid, day, operator, status, _stamp(now), end, version))
                record_audit(conn, operator, "field.followup", "participant", pid,
                             {"date_local": day, "status": status, "next_at_utc": end})
                last = recent(conn, pid, day)
            already = last["next_at_utc"] > _stamp(now)
            own_claim = already and last["operator"] == operator and last["status"] == "claimed"
        return {"participant_id": pid, "date_local": day, "last": last, "claimed": bool(own_claim),
                "blocked": bool(already and not own_claim), "message": message if own_claim else ""}


@router.get("/api/v1/web/subjects/{pid}/followup")
def followup(pid: str, date_local: str, kind: str = "", operator=Depends(require_operator)):
    return get_state(pid, date_local, kind, operator.username)


@router.post("/api/v1/web/subjects/{pid}/followup")
def save_followup(pid: str, data: dict, operator=Depends(require_operator_write)):
    return get_state(pid, data.get("date_local"), data.get("kind", ""), operator.username, data)
