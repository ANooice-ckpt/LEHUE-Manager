"""Aggregate intake and active sample coverage. Never copy identity details into the study DB."""
from __future__ import annotations

from collections import Counter
from datetime import date

from fastapi import APIRouter, Depends, HTTPException

from app.core import config
from app.core.audit import now_iso, record_audit
from app.core.db import db
from app.core.web_security import require_operator, require_operator_write
from app.modules.questionnaire import s0_import

router = APIRouter()


def migrate(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS participant_report_status (
        participant_id TEXT PRIMARY KEY REFERENCES study_subjects(participant_id) ON DELETE CASCADE,
        status TEXT NOT NULL CHECK(status IN ('unknown','requested','declined','delivered')),
        revision INTEGER NOT NULL,
        updated_at_utc TEXT NOT NULL
    )""")


# The survey and manual corrections share one effective status on reads and writes.
# Only project the final day's preference. A manual decision (including "unknown")
# or actual delivery remains authoritative.
_REPORT_COLUMNS = """
    COALESCE(r.status,
        CASE WHEN json_valid(q.answers_json) THEN
            CASE json_extract(q.answers_json, '$.report_preference')
                WHEN 'yes' THEN 'requested' WHEN 'no' THEN 'declined' END
        END, 'unknown') AS report_status,
    COALESCE(r.revision,0) AS report_revision
"""
_REPORT_TABLES = """
    FROM study_subjects s LEFT JOIN participant_report_status r USING(participant_id)
    LEFT JOIN questionnaire_responses q ON q.participant_id=s.participant_id
        AND s.final_end<>'' AND q.date_local=s.final_end AND q.form_key='s2'
"""


@router.post("/api/v1/web/recruitment/reports/{participant_id}")
def update_report(participant_id: str, data: dict, operator=Depends(require_operator_write)):
    """A manual log only. Does not send messages or change study completion."""
    status = data.get("status")
    if status not in ("unknown", "requested", "declined", "delivered") or type(data.get("revision")) is not int:
        raise HTTPException(400, "请核对报告状态与版本")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            f"""SELECT s.status study_status, {_REPORT_COLUMNS}
                {_REPORT_TABLES} WHERE s.participant_id=?""", (participant_id,)
        ).fetchone()
        if not row or row["study_status"] not in ("running", "completed"):
            raise HTTPException(409, "仅可为运行中或已结题的被试登记个人报告")
        if status == "delivered" and row["study_status"] != "completed":
            raise HTTPException(409, "结题后可登记已交付")
        if row["report_status"] == status:
            return {"status": status, "revision": row["report_revision"]}
        if (row["report_revision"] != data["revision"]
                or data.get("expected_status", row["report_status"]) != row["report_status"]):
            raise HTTPException(409, "报告状态已变更，请刷新后核对")
        revision = row["report_revision"] + 1
        conn.execute(
            """INSERT INTO participant_report_status(participant_id,status,revision,updated_at_utc)
               VALUES(?,?,?,?) ON CONFLICT(participant_id) DO UPDATE SET
               status=excluded.status, revision=excluded.revision, updated_at_utc=excluded.updated_at_utc""",
            (participant_id, status, revision, now_iso())
        )
        record_audit(conn, operator.username, "participant.report_status", "participant", participant_id,
                     {"previous": row["report_status"], "status": status, "revision": revision})
    return {"status": status, "revision": revision}


# Classify only explicit labels. Old free-text categories remain visible as unknown.
_IDENTITY = {
    "企事业单位/机关办公人员": "office",
    "一般室内工作者": "office",
    "研究生或科研人员": "research",
    "高校/科研人群": "research",
    "本科生或课程型学生": "student",
    "本科生及课程型学生": "student",
}
_JOINT = {
    f"{fixed} × {light}": f"{f}_{l}"
    for f, fixed in (("fixed", "固定位置主导"), ("mobile", "非固定位置主导"))
    for l, light in (("access", "日光可达"), ("limited", "日光受限"))
}


def _coverage(counter: Counter, candidate: dict, start: str):
    counter["total"] += 1
    try:
        month = date.fromisoformat(start).month
        counter[("winter", "spring", "summer", "autumn")[month % 12 // 3]] += 1
    except (TypeError, ValueError):
        counter["season_unknown"] += 1
    band = s0_import.age_bounds(candidate.get("age_group", ""))
    for threshold in (35, 45):
        if not band or band[0] < 18 or band[0] < threshold <= band[1]:
            counter[f"age{threshold}_unknown"] += 1
        elif band[0] >= threshold:
            counter[f"age{threshold}"] += 1
    counter[_IDENTITY.get(candidate.get("identity_type"), "identity_unknown")] += 1
    combo = s0_import._mechanism_category(candidate.get("fixed_position_ratio", ""), candidate.get("indoor_daylight", ""))
    counter[_JOINT.get(combo, "joint_unknown")] += 1


def _read_cohort():
    """Use a single read transaction. Never join by phone or infer links across imports."""
    with db() as conn:
        conn.execute("ATTACH DATABASE ? AS intake", (str(config.settings.identity_db_path),))
        conn.execute("BEGIN")
        # Small projection without names, phone values, free text or questionnaire raw data.
        candidates = {r["candidate_uid"]: dict(r) for r in conn.execute(
            """SELECT c.candidate_uid,c.linked_participant_id,c.in_latest_snapshot,c.willingness,
                      c.s0_source_id,c.source,(c.s0_import_uid<>'') imported,c.age_group,c.identity_type,
                      c.fixed_position_ratio,c.indoor_daylight,
                      (TRIM(c.wechat)<>'' OR (TRIM(c.phone)<>'' AND c.phone<>c.phone_os)) reachable,
                      COALESCE(l.outcome,'') outcome
               FROM intake.candidates c
               LEFT JOIN (SELECT candidate_uid,MAX(id) id FROM intake.contact_logs GROUP BY candidate_uid) last
                 ON last.candidate_uid=c.candidate_uid
               LEFT JOIN intake.contact_logs l ON l.id=last.id"""
        )}
        subjects = [dict(r) for r in conn.execute(
            f"""SELECT s.participant_id,s.candidate_uid,s.status,s.logistics_status,
                       s.start_date,s.formal_started_at_utc,s.phone_checked_at_utc, {_REPORT_COLUMNS}
                {_REPORT_TABLES} ORDER BY s.participant_id"""
        )]
    # Don't inflate headcounts by assigning ambiguous records or attaching unknown participants
    # to a guessed source. Existing conflict resolution remains manual.
    owners = Counter(r["candidate_uid"] for r in subjects if r["candidate_uid"])
    records = []
    conflicts = set()
    for subject in subjects:
        key = subject["candidate_uid"]
        candidate = candidates.get(key, {})
        if key and (owners[key] != 1 or candidate.get("linked_participant_id") != subject["participant_id"]):
            conflicts.add(key)
            continue
        records.append((candidate, subject))
    for key, candidate in candidates.items():
        if key in owners:
            continue
        if candidate["linked_participant_id"]:
            conflicts.add(key)
        elif candidate["in_latest_snapshot"]:
            records.append((candidate, {}))
    return records, len(conflicts)


def _source(row):
    if not row:
        return "无候选关联"
    if row["imported"]:
        return f"S0 / {row['s0_source_id']}"
    return "手工 / " + (row["source"] or "未注明")


@router.get("/api/v1/web/recruitment")
def summary(source: str = "", operator=Depends(require_operator)):
    records, conflicts = _read_cohort()
    sources = set()
    totals, enrolled, completed = Counter(), Counter(), Counter()
    reports = []
    for candidate, subject in records:
        channel = _source(candidate)
        sources.add(channel)
        if source and source != channel:
            continue
        if candidate:
            totals["candidates"] += 1
            if candidate["imported"] and candidate["in_latest_snapshot"]:
                totals["snapshot"] += 1
            minor = s0_import.underage(candidate["age_group"])
            if not subject and (minor or s0_import.reference_only(candidate["willingness"]) or
                                candidate["outcome"] == "declined"):
                totals["reference"] += 1
            elif candidate["outcome"] != "declined":
                if candidate["reachable"] and not subject:
                    totals["contactable"] += 1
                if not minor and candidate["willingness"].strip().startswith("愿意"):
                    totals["willing"] += 1
        if not subject:
            continue
        state = subject["status"]
        totals["assigned"] += 1
        if state in ("scheduled", "ready"):
            totals["waiting"] += 1
        if subject["phone_checked_at_utc"]:
            totals["checked"] += 1
        if subject["logistics_status"] == "returned":
            totals["returned"] += 1
        if state == "withdrawn":
            totals["withdrawn"] += 1
            if subject["formal_started_at_utc"] or subject["start_date"]:
                totals["started"] += 1
            continue
        if state not in ("running", "completed"):
            continue
        totals["started"] += 1
        _coverage(enrolled, candidate, subject["start_date"])
        report = subject["report_status"]
        reports.append({"id": subject["participant_id"], "status": report, "completed": state == "completed",
                        "revision": subject["report_revision"],
                        "from_s2": not subject["report_revision"] and report in ("requested", "declined")})
        if state == "completed":
            totals["completed"] += 1
            _coverage(completed, candidate, subject["start_date"])
            if report in ("requested", "delivered"):
                totals["requested"] += 1
            if report == "delivered":
                totals["delivered"] += 1
    return {"totals": totals, "enrolled": enrolled, "completed": completed,
            "reports": reports, "conflicts": conflicts, "sources": sorted(sources)}
