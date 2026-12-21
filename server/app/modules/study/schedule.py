"""Keep today's recording instructions separate from tasks for earlier exposures."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.core import config


def _now() -> datetime:
    return datetime.now(ZoneInfo(config.settings.study_timezone))


def form_target_date(form_key: str, local_now: datetime | None = None) -> date:
    current = local_now or _now()
    if form_key in {"morning", "lighting"} or current.hour < config.settings.questionnaire_evening_cutoff_hour:
        return current.date() - timedelta(days=1)
    return current.date()


def moment_available(key: str, exposure_day: date, observed: datetime, *, woke=False) -> bool:
    """A coarse survey window, not evidence that a person actually just woke up.

    Use the uncapped target even after closeout. A cap pins the last task for
    follow-up but should not keep instantaneous questions open indefinitely.
    """
    if key == "morning":
        return observed.date() == exposure_day + timedelta(days=1) and observed.hour < 12
    if key == "evening":
        return not woke and form_target_date(key, observed) == exposure_day
    return False


def study_bounds(subject, *, fallback_end: date | None = None) -> tuple[date | None, date | None]:
    row = dict(subject)
    try:
        start = date.fromisoformat(row.get("start_date") or row.get("expected_start"))
    except (TypeError, ValueError):
        return None, None
    try:
        end = date.fromisoformat(row.get("final_end") or row.get("end_date") or row.get("expected_end"))
    except (TypeError, ValueError):
        end = fallback_end or start
    return start, max(start, end)


@dataclass(frozen=True)
class StudySchedule:
    start: date | None
    end: date | None
    display_date: date
    study_day: int
    total_days: int
    targets: dict[str, date]
    due_forms: dict[str, date]
    due_lighting: date | None
    closing: bool
    needs_recording: bool


def study_schedule(subject, local_now: datetime | None = None) -> StudySchedule:
    now = local_now or _now()
    today = now.date()
    row = dict(subject)
    start, end = study_bounds(row)
    running = row.get("status") == "running"
    closing = bool(running and row.get("awaiting_final_morning") and row.get("final_end"))
    display_date = min(today, end) if end else today
    targets = {}
    for key in ("morning", "evening", "lighting"):
        target = form_target_date(key, now)
        targets[key] = min(target, end) if end else target
    due_forms = {key: targets[key] for key in ("morning", "evening") if start and start <= targets[key]}
    return StudySchedule(
        start=start,
        end=end,
        display_date=display_date,
        study_day=max(0, (display_date - start).days + 1) if start else 0,
        total_days=(end - start).days + 1 if start and end else 0,
        targets=targets,
        due_lighting=targets["lighting"] if start and start <= targets["lighting"] else None,
        due_forms=due_forms,
        closing=closing,
        needs_recording=bool(running and not closing and start and end and start <= today <= end),
    )
