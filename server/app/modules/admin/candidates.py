"""Candidate records, S0 imports and assignment of a research ID."""
from __future__ import annotations

import base64
import binascii
import re
import secrets
from datetime import date, timedelta
from typing import Any

from app.core import config
from app.core.audit import audit, now_iso
from app.core.db import db
from app.core.identity_db import identity_db
from app.modules.questionnaire import s0_import


SUBJECT_RE = re.compile(r"^\d{3}$")
CANDIDATE_EDIT_FIELDS = [
    "name", "phone", "wechat", "source", "sex", "age_group", "identity_type",
    "work_district", "home_district", "phone_os", "pickup_method", "availability", "notes",
]


def list_candidates():
    with identity_db() as conn:
        return [s0_import.candidate_view(dict(r)) for r in conn.execute(
            """SELECT c.candidate_uid,c.linked_participant_id,c.name,c.phone,c.wechat,c.source,c.sex,c.age_group,
                      beijing_based,identity_type,education,health_rating,work_schedule,chronotype,activity_mode,
                      fixed_position_ratio,screen_time_ratio,indoor_daylight,artificial_light_reliance,
                      outdoor_time,exposure_mechanism,work_district,home_district,commute_mode,
                      commute_duration,phone_os,willingness,pickup_method,
                      availability,c.notes,source_seq,s0_source_id,(s0_import_uid<>'') imported,in_latest_snapshot,c.created_at_utc,c.updated_at_utc,
                      COALESCE(cl.outcome,'uncontacted') contact_outcome,
                      COALESCE(cl.id,0) contact_revision,
                      COALESCE(cl.next_action,'') contact_next_action,
                      COALESCE(cl.contacted_at_utc,'') last_contacted_at_utc
               FROM candidates c
               LEFT JOIN (SELECT candidate_uid, MAX(id) id FROM contact_logs GROUP BY candidate_uid) last
                      ON last.candidate_uid=c.candidate_uid
               LEFT JOIN contact_logs cl ON cl.id=last.id
               ORDER BY in_latest_snapshot DESC, linked_participant_id IS NOT NULL DESC, updated_at_utc DESC"""
        )]


def _check_contact_revision(latest, data):
    # Older forms have no revision. They are current only before the first contact.
    revision = data.get("contact_revision", 0)
    if type(revision) is not int or revision != (latest["id"] if latest else 0):
        raise ValueError("该候选人已有新的联系记录，请刷新后核对")


def add_candidate_contact(candidate_uid: str, data: dict[str, Any], operator: str) -> dict:
    outcome = str(data.get("outcome") or "").strip()
    allowed = {"uncontacted", "no_answer", "follow_up", "declined", "scheduled", "reconfirmed"}
    if outcome not in allowed:
        raise ValueError("invalid contact outcome")
    now = now_iso()
    with identity_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        candidate = conn.execute("""SELECT age_group,willingness,linked_participant_id,in_latest_snapshot
                                    FROM candidates WHERE candidate_uid=?""", (candidate_uid,)).fetchone()
        if not candidate:
            raise ValueError("candidate not found")
        if not candidate["linked_participant_id"] and (
            s0_import.reference_only(candidate["willingness"]) or s0_import.underage(candidate["age_group"])
        ):
            raise ValueError("该候选人仅保留作参考调查，请勿联系")
        latest = conn.execute(
            "SELECT id,outcome FROM contact_logs WHERE candidate_uid=? ORDER BY id DESC LIMIT 1", (candidate_uid,)
        ).fetchone()
        _check_contact_revision(latest, data)
        declined = not candidate["linked_participant_id"] and latest and latest["outcome"] == "declined"
        if outcome == "reconfirmed":
            if not declined or not candidate["in_latest_snapshot"]:
                raise ValueError("候选状态已变更，不能登记重新同意，请刷新后核对")
        elif declined:
            raise ValueError("候选人已拒绝参加，请勿联系。仅在本人主动重新同意后登记")
        conn.execute(
            """INSERT INTO contact_logs(candidate_uid,contacted_at_utc,channel,outcome,next_action,notes,operator_username)
               VALUES(?,?,?,?,?,?,?)""",
            (candidate_uid, now, str(data.get("channel") or "").strip(), outcome,
             str(data.get("next_action") or "").strip(), str(data.get("notes") or "").strip(), operator),
        )
    audit(operator, "candidate.contact", "candidate", candidate_uid, {"outcome": outcome})
    return {"ok": True, "candidate_uid": candidate_uid, "outcome": outcome}


def import_s0_file(data: dict[str, Any], operator: str) -> dict:
    filename = str(data.get("filename") or "").strip()
    encoded = str(data.get("content_b64") or "")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("S0 文件内容不是有效的 base64") from exc
    if len(raw) > 20 * 1024 * 1024:
        raise ValueError("S0 文件超过 20 MB，请确认选择了正确的问卷星累计表")
    result = s0_import.import_s0(filename, raw, operator, data.get("source_id") or "default")
    audit(operator, "s0.import", "s0_import", result["import_uid"], {key: result[key] for key in ("total", "imported", "filtered", "duplicate")})
    return result


def add_candidate(data: dict[str, Any], operator: str):
    uid = data.get("candidate_uid") or f"cand_{secrets.token_hex(6)}"
    now = now_iso()
    values = [str(data.get(field) or "").strip() for field in CANDIDATE_EDIT_FIELDS]
    with identity_db() as conn:
        conn.execute(
            f"INSERT INTO candidates(candidate_uid,{','.join(CANDIDATE_EDIT_FIELDS)},created_at_utc,updated_at_utc) VALUES(?{',?'*len(CANDIDATE_EDIT_FIELDS)},?,?)",
            [uid, *values, now, now],
        )
    audit(operator, "candidate.create", "candidate", uid)
    return uid


def update_candidate(candidate_uid: str, data: dict[str, Any], operator: str):
    now = now_iso()
    with identity_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM candidates WHERE candidate_uid=?", (candidate_uid,)).fetchone()
        if not row:
            raise ValueError("candidate not found")
        if "expected_updated_at_utc" in data and data["expected_updated_at_utc"] != row["updated_at_utc"]:
            raise ValueError("候选资料已变化，请刷新后核对")
        fields = [f for f in CANDIDATE_EDIT_FIELDS if f != "source" or not row["s0_import_uid"]]
        values = [str(data.get(field, row[field]) or "").strip() for field in fields]
        assignments = ",".join(f"{field}=?" for field in fields)
        conn.execute(
            f"UPDATE candidates SET {assignments},updated_at_utc=? WHERE candidate_uid=?",
            [*values, now, candidate_uid],
        )
    audit(operator, "candidate.update", "candidate", candidate_uid)


def _next_id(conn) -> str:
    # The caller holds BEGIN IMMEDIATE on both databases through the binding.
    # Closed/withdrawn subjects, GPS-only accounts and orphaned links stay reserved.
    used = {row[0] for row in conn.execute("""
        SELECT participant_id FROM study_subjects
        UNION ALL SELECT participant_id FROM participants
        UNION ALL SELECT linked_participant_id FROM identity_data.candidates
                  WHERE linked_participant_id IS NOT NULL
    """)}
    for number in range(1, 1000):
        sid = f"{number:03d}"
        if sid not in used:
            return sid
    raise ValueError("001 至 999 均已占用，无法自动分配编号")


def reservation_end(start: str, duration: int = 14) -> str:
    if not start:
        return ""
    try:
        return (date.fromisoformat(start) + timedelta(days=duration - 1)).isoformat()
    except (ValueError, OverflowError) as exc:
        raise ValueError("请核对预约起止日期") from exc


def promote_candidate(candidate_uid: str, data: dict[str, Any], operator: str):
    sid = str(data.get("participant_id") or "").strip()
    auto = data.get("auto_id") is True and not sid
    if not auto and not SUBJECT_RE.fullmatch(sid):
        raise ValueError("participant_id must be three digits, e.g. 006")
    now = now_iso()
    with db() as conn:
        conn.execute("ATTACH DATABASE ? AS identity_data", (str(config.settings.identity_db_path),))
        conn.execute("BEGIN IMMEDIATE")
        cand = conn.execute("SELECT * FROM identity_data.candidates WHERE candidate_uid=?", (candidate_uid,)).fetchone()
        if not cand:
            raise ValueError("candidate not found")
        if s0_import.reference_only(cand["willingness"]) and not cand["linked_participant_id"]:
            raise ValueError("筛选问卷中已明确不参与设备实验，保留作参考调查，不能直接赋 ID")
        existing_ids = [row["participant_id"] for row in conn.execute(
            "SELECT participant_id FROM study_subjects WHERE candidate_uid=? ORDER BY participant_id", (candidate_uid,),
        )]
        linked_id = cand["linked_participant_id"]
        if existing_ids or linked_id:
            bound_ids = sorted(set(existing_ids) | ({linked_id} if linked_id else set()))
            detail = ""
            if existing_ids != [linked_id]:
                detail = f"；请核对绑定：身份库 {linked_id or '无'}，研究库 {', '.join(existing_ids) or '无'}"
            raise ValueError(f"候选人已绑定被试 {', '.join(bound_ids)}，不能重复赋 ID；请刷新候选列表{detail}")
        if s0_import.underage(cand["age_group"]):
            raise ValueError("该候选人未满 18 岁，不能参加本次成人设备实验")
        if not cand["in_latest_snapshot"]:
            raise ValueError("候选人不在最新问卷累计表中，请刷新候选列表并核对来源")
        # Check the contact log under the same write lock as both sides of the binding.
        latest = conn.execute(
            "SELECT id,outcome FROM identity_data.contact_logs WHERE candidate_uid=? ORDER BY id DESC LIMIT 1",
            (candidate_uid,),
        ).fetchone()
        if latest and latest["outcome"] == "declined":
            raise ValueError("候选人已拒绝参加，不能赋 ID，请刷新候选列表")
        _check_contact_revision(latest, data)
        if "expected_updated_at_utc" in data and data["expected_updated_at_utc"] != cand["updated_at_utc"]:
            raise ValueError("候选资料已变化，请刷新后核对")
        start, end = (str(data.get(k) or "").strip() for k in ("expected_start", "expected_end"))
        if start and not end:
            end = reservation_end(start)
        try:
            days = [date.fromisoformat(day) for day in (start, end) if day]
        except ValueError as exc:
            raise ValueError("请核对预约起止日期") from exc
        if len(days) == 2 and days[1] < days[0]:
            raise ValueError("预约结束不能早于预约开始")
        if auto:
            sid = _next_id(conn)
        if conn.execute("SELECT 1 FROM study_subjects WHERE participant_id=?", (sid,)).fetchone():
            raise ValueError("participant_id already exists")
        responsible = str(data.get("assigned_ra") or "").strip() or operator
        conn.execute(
            """INSERT INTO study_subjects(participant_id,candidate_uid,status,expected_start,expected_end,
                                          assigned_ra,notes,created_at_utc,updated_at_utc)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (sid, candidate_uid, "scheduled", start, end, responsible, str(data.get("notes") or ""), now, now),
        )
        conn.execute("UPDATE identity_data.candidates SET linked_participant_id=?,updated_at_utc=? WHERE candidate_uid=?", (sid,now,candidate_uid))
    audit(operator, "candidate.promote", "participant", sid, {"candidate_uid": candidate_uid})
    return sid
