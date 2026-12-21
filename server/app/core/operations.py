"""Record background task outcomes without putting participant data in diagnostics."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from app.core import config
from app.core.db import db


log = logging.getLogger(__name__)


def monitored(job: str, action, *args):
    started = time.monotonic()
    error = ""
    try:
        return action(*args)
    except Exception as exc:
        error = type(exc).__name__
        log.error("Maintenance job %s failed (%s)", job, error)
        raise
    finally:
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        try:
            with db() as conn:
                conn.execute(
                    """INSERT INTO maintenance_status(job,last_attempt_utc,last_success_utc,duration_ms,error)
                       VALUES (?,?,?,?,?) ON CONFLICT(job) DO UPDATE SET
                       last_attempt_utc=excluded.last_attempt_utc, duration_ms=excluded.duration_ms,
                       last_success_utc=COALESCE(excluded.last_success_utc,maintenance_status.last_success_utc),
                       error=excluded.error""",
                    (job, now, None if error else now, int((time.monotonic()-started)*1000), error),
                )
        except Exception as exc:
            log.error("Unable to persist status of %s (%s)", job, type(exc).__name__)


def maintenance_status() -> dict:
    from app.modules.gps import service as gps
    with db() as conn:
        jobs = {r["job"]: dict(r) for r in conn.execute("SELECT * FROM maintenance_status")}
        uploads = conn.execute(
            """SELECT COUNT(*) pending, MIN(COALESCE(NULLIF(prepared_at_utc,''),NULLIF(uploaded_at_utc,''))) oldest
               FROM lighting_files WHERE is_test=0 AND upload_status IN ('pending','uploaded')"""
        ).fetchone()
    interval = config.settings.daily_qc_interval_seconds
    last_qc = jobs.get("daily_qc", {}).get("last_success_utc")
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(last_qc)).total_seconds() if last_qc else None
    return {"jobs": jobs, "gps": gps.archive_status(), "lighting": dict(uploads),
            "qc_enabled": interval > 0, "qc_overdue": bool(interval > 0 and age is not None and age > 2 * interval)}
