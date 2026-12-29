"""Synthetic participant submissions for a marked, isolated local demo only."""

from datetime import date, datetime, time, timedelta, timezone
import json
from random import Random
from zoneinfo import ZoneInfo

from app.core import config
from app.modules.participant import diary
from app.modules.questionnaire.forms import FORM_VERSION, for_recall, get_form, validate_answers
from app.modules.study.schedule import form_target_date, moment_available, study_bounds


def _utc(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _profile(pid):
    return int(pid) if pid.isdecimal() else sum(map(ord, pid))


def wake_minute(pid: str, day: date) -> int:
    """Local calendar-day wake time shared by the diary and the recorder."""
    jitter = Random(f"{pid}-{day}-wake").randint(-8, 18)
    return (390 if day.weekday() < 5 else 450) + _profile(pid) % 5 * 11 + jitter


def _record(conn, pid, day, number, key, answers, instant, now, delay=3):
    """Simulate distinct measurement, client submission and server receipt times."""
    sent = instant + timedelta(seconds=47 + number % 31)
    arrived = sent + timedelta(seconds=delay)
    if arrived > now or (key != "s2" and form_target_date(key, arrived) < day):
        return None
    form = get_form(key)
    measured = status = ""
    if key != "s2":
        if moment_available(key, day, instant):
            measured, status = _utc(instant), "in_window"
        else:
            form = for_recall(form)
            answers.pop("alertness", None)
            answers.pop("next_wake_constraint", None)
            status = "missed"
    answers = validate_answers(form, answers)
    conn.execute(
        """INSERT INTO questionnaire_responses(
           participant_id,date_local,calendar_date_local,study_day,form_key,form_version,
           answers_json,submitted_at_utc,client_submitted_at_utc,alertness_at_utc,moment_status)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (
            pid,
            day.isoformat(),
            arrived.date().isoformat(),
            number,
            key,
            FORM_VERSION,
            json.dumps(answers, ensure_ascii=False),
            _utc(arrived),
            _utc(sent),
            measured,
            status,
        ),
    )
    return arrived


def _activity(conn, person, day, mode, receipt, awake, evening, now, rng):
    started = receipt + timedelta(seconds=25)
    submitted = started + timedelta(seconds=rng.randint(50, 140))
    if submitted > now or form_target_date("evening", submitted) != day:
        return
    workday = day.weekday() < 5
    start = awake.hour * 60 + awake.minute
    finish = evening.hour * 60 + evening.minute
    # These are the times on the exposure date even when recalled the next morning.
    if workday:
        leave = start + rng.randint(26, 46)
        shift_end = rng.randint(1020, 1110)
        commute = rng.randint(21, 48)
        schedule = [
            (leave, "home"),
            (leave + 9, "walk"),
            (leave + 9 + commute, "vehicle"),
            (720, "work"),
            (765, "indoor"),
            (785, "walk"),
            (shift_end, "work"),
            (shift_end + commute, "vehicle"),
            (shift_end + commute + 9, "walk"),
            (finish, "home"),
        ]
    elif rng.randrange(3):
        schedule = [
            (600, "home"),
            (625, "walk"),
            (700, "outdoor"),
            (770, "indoor"),
            (790, "walk"),
            (finish, "home"),
        ]
    else:
        schedule = [(finish, "home")]
    segments = []
    for end, activity in schedule:
        segments.append(dict(start=start, end=end, activity=activity))
        start = end
    extra = [dict(hour=15, minutes=rng.randint(4, 12))] if workday and rng.randrange(3) == 0 else []
    data = dict(
        version=diary.VERSION,
        date_local=day.isoformat(),
        mode=mode,
        confirmed=True,
        is_workday=workday,
        segments=segments,
        short_outings=extra,
        outings_status="added" if extra else "none",
        vehicle_status="reported" if workday else "none",
        outdoor_status="reported" if len(segments) > 1 else "none",
    )
    # A now-completed participant was still running when they submitted the diary.
    diary.save(
        conn,
        {**person, "status": "running"},
        data,
        submitted,
        config.settings.study_timezone,
        _utc(started),
        _utc(submitted - timedelta(seconds=2)),
    )


def _participant(conn, person, now):
    pid = person["participant_id"]
    start, end = study_bounds(person)
    if person["status"] not in ("running", "completed") or not start or not end:
        raise ValueError("Demo forms require a started participant and an exposure period")
    profile = _profile(pid)
    evening_minute = (1360, 1400, 1272, 1330, 1290, 1375, 1340)[profile % 7]
    awake = datetime.combine(start, time.min, now.tzinfo) + timedelta(minutes=wake_minute(pid, start))
    for offset in range((min(end, now.date()) - start).days + 1):
        day = start + timedelta(days=offset)
        number = offset + 1
        rng = Random(f"{pid}-{day}")
        midnight = datetime.combine(day, time(), now.tzinfo)
        evening = midnight + timedelta(minutes=evening_minute + rng.randint(-9, 12))
        bedtime = evening + timedelta(minutes=rng.randint(12, 37))
        next_day = day + timedelta(days=1)
        wake = midnight + timedelta(days=1, minutes=wake_minute(pid, next_day))
        wear = (
            "light_off"
            if person.get("light_review") == number
            else "phone_away"
            if person.get("gps_gap") == number
            else "ax3_off"
            if (profile + number) % 37 == 0
            else "none"
        )
        pm = am = None
        if number != person.get("evening_missing"):
            pm = _record(
                conn,
                pid,
                day,
                number,
                "evening",
                dict(
                    alertness=rng.choice(["somewhat_sleepy", "sleepy_easy", "sleepy_effort", "very_sleepy"]),
                    day_energy=rng.randint(-2, 2),
                    day_mood=rng.randint(-1, 3),
                    day_activation=rng.randint(-2, 2),
                    nap_duration=rng.choice(["none", "none", "within_30_minutes", "30_to_60_minutes"]),
                    wear_events=[wear],
                    wear_periods=[rng.choice(["morning", "afternoon"])] if wear != "none" else [],
                    next_wake_constraint="yes" if next_day.weekday() < 5 else "no",
                ),
                evening,
                now,
            )
        if number != person.get("morning_missing"):
            morning = wake + timedelta(minutes=rng.randint(1, 7))
            if (profile + number) % 11 == 0:
                morning = midnight + timedelta(days=1, hours=13, minutes=rng.randint(5, 50))
            poor = rng.randrange(5) == 0
            scores = {
                key: rng.randint(-2, 0) if poor else rng.randint(0, 3)
                for key in (
                    "sleep_quality",
                    "sleep_recovery",
                    "sleep_continuity",
                    "sleep_sufficiency",
                    "sleep_onset_ease",
                    "wake_ease",
                )
            }
            am = _record(
                conn,
                pid,
                day,
                number,
                "morning",
                dict(
                    alertness="sleepy_easy" if poor else rng.choice(["neutral", "rather_alert", "alert"]),
                    bedtime=bedtime.strftime("%H:%M"),
                    wake_time=wake.strftime("%H:%M"),
                    sleep_influences=[rng.choice(["caffeine", "environment", "work_or_life"]) if poor else "none"],
                    **scores,
                ),
                morning,
                now,
                delay=1320 if (profile + number) % 9 == 0 else 4,
            )
        if (profile + number) % 4:
            if am and (not pm or number % 3 == 0):
                _activity(conn, person, day, "morning", am, awake, evening, now, rng)
            elif pm:
                _activity(conn, person, day, "evening", pm, awake, evening, now, rng)
        awake = wake

    if (person["status"] == "completed" or person.get("awaiting_final_morning")) and not person.get("s2_missing"):
        submitted = datetime.combine(end + timedelta(days=1), time(10, profile % 50), now.tzinfo)
        _record(
            conn,
            pid,
            end,
            (end - start).days + 1,
            "s2",
            dict(
                routine_change="minor" if profile % 3 == 0 else "usual",
                special_events="无",
                location_or_schedule_change="有两天居家办公" if profile % 3 == 0 else "无",
                burden=("none", "upload", "diary", "lighting")[profile % 4],
                report_preference=person.get("report_preference", "yes" if profile % 3 else "no"),
                final_feedback=("无", "早晨开录提醒很有用", "周末起床会晚一点")[profile % 3],
            ),
            submitted,
            now,
        )


def seed_forms(conn, people, now):
    """Seed historical submissions in the caller's existing demo transaction."""
    settings = config.settings
    root = settings.data_dir.resolve()
    if settings.runtime_env != "test" or root.name != "test" or not (root.parent / ".lehue-local-demo").is_file():
        raise RuntimeError("Synthetic forms require a marked local TEST demo")
    database = next(row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main")
    if not conn.in_transaction or not database or not settings.db_path.samefile(database):
        raise RuntimeError("Expected the active demo database transaction")
    if now.utcoffset() is None:
        raise ValueError("Expected timezone-aware demo time")
    local_now = now.astimezone(ZoneInfo(settings.study_timezone))
    for person in people:
        _participant(conn, person, local_now)
