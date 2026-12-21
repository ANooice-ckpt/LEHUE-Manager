"""Live, single-task review for authenticated operators. Bulk export remains PI-only."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException

from app.core.db import db
from app.core.web_security import require_operator
from app.modules.admin.incidents import current_link
from .outreach import contact_message
from .service import daily_qc_rows, light_diagnostics


router = APIRouter(prefix="/api/v1/web")


@router.get("/lighting/{upload_uid}/hours")
def light_hours(upload_uid: str, operator=Depends(require_operator)):
    with db() as conn:
        raw = conn.execute(
            """SELECT f.upload_uid, f.participant_id, f.date_local, f.quality,
                      q.study_timezone, q.hours_json, q.median_interval_seconds,
                      q.spectrum_bins, q.longest_gap_seconds
               FROM lighting_files f JOIN study_subjects s ON s.participant_id=f.participant_id
               LEFT JOIN lighting_hourly_qc q ON q.upload_uid=f.upload_uid
               WHERE f.upload_uid=? AND s.status IN ('running','completed') AND f.is_test=0
                 AND f.upload_status='qc'
                 AND f.date_local BETWEEN COALESCE(NULLIF(s.start_date,''),s.expected_start)
                                     AND COALESCE(NULLIF(s.final_end,''),NULLIF(s.end_date,''),s.expected_end)""",
            (upload_uid,),
        ).fetchone()
    if not raw:
        raise HTTPException(status_code=404, detail="本次光谱核查记录不可用，请刷新。")
    row = dict(raw)
    hours = json.loads(row["hours_json"] or "[]")
    status = "available" if hours else "legacy" if row["hours_json"] is None else "unavailable"
    return {**{k: row[k] for k in ("participant_id", "date_local", "upload_uid", "study_timezone")},
            **light_diagnostics({**row, "has_hours": bool(hours)}), "hourly_status": status, "hours": hours}


@router.get("/subjects/{participant_id}/qc-contact")
def qc_contact(participant_id: str, date_local: date, incidents_only: bool = False, with_link: bool = False,
               operator=Depends(require_operator)):
    """A listed issue can be obsolete or manually archived by the time a user clicks."""
    from app.modules.admin.followups import recent

    day = date_local.isoformat()
    empty = {"contact_text": "", "portal_url": "", "recent": None}
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE" if with_link else "BEGIN")
        rows = daily_qc_rows(participant_id=participant_id, date_local=day, active_only=True, conn=conn)
        if not rows or not rows[0]["contact_types"]:
            return empty
        kinds = rows[0]["contact_types"]
        if incidents_only:
            open_types = {r[0] for r in conn.execute(
                """SELECT incident_type FROM incidents WHERE participant_id=? AND date_local=?
                   AND source='acquisition_qc' AND status='open'""", (participant_id, day))}
            kinds = [kind for kind in kinds if kind in open_types]
        text = contact_message(participant_id, day, kinds)
        if not text:
            return empty
        followup = recent(conn, participant_id, day)
        active = bool(followup and datetime.fromisoformat(followup["next_at_utc"].replace("Z", "+00:00"))
                      > datetime.now(timezone.utc))
        owned = bool(active and followup["operator"] == operator.username and followup["status"] == "claimed")
        if (active and not owned) or (with_link and not owned):
            return {**empty, "blocked": True, "recent": followup}
        url = current_link(conn, participant_id, operator.username, day) if with_link else ""
    if with_link and not url:
        return empty
    return {"contact_text": text, "portal_url": url, "recent": followup, "claimed": owned}
