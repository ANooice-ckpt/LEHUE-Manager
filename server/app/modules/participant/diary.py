"""Optional activity records belong to an exposure day, independently of daily QC."""
from __future__ import annotations

import json
from datetime import date, timedelta, timezone

from app.modules.study.schedule import form_target_date, study_bounds

VERSION = "activity_v1"
ACTIVITIES = ("home", "work", "indoor", "vehicle", "walk", "outdoor", "unknown")
END_MINUTE = 36 * 60  # The same waking day can continue past midnight.


def _number(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("请核对活动的起止时间和外出时长")
    return value


def _date(value):
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        except ValueError:
            pass
    raise ValueError("请核对活动日记的实验日")


def _normalize(data):
    if data.get("version") != VERSION:
        raise ValueError("日记版本已更新，请刷新后重新核对")
    if data.get("confirmed") is not True or type(data.get("is_workday")) is not bool:
        raise ValueError("请核对日程及工作日类型后再提交")
    segments, outings = data.get("segments"), data.get("short_outings")
    if (not isinstance(segments, list) or len(segments) > 144 or
            not isinstance(outings, list) or len(outings) > 36):
        raise ValueError("日记时段格式无效")
    normalized = []
    for item in segments:
        if not isinstance(item, dict) or item.get("activity") not in ACTIVITIES:
            raise ValueError("请选择有效的活动类别")
        start = _number(item.get("start"), 0, END_MINUTE - 1)
        end = _number(item.get("end"), start + 1, END_MINUTE)
        normalized.append(dict(start=start, end=end, activity=item["activity"]))
    normalized.sort(key=lambda x: x["start"])
    if any(x["end"] > y["start"] for x, y in zip(normalized, normalized[1:])):
        raise ValueError("活动时段不能重叠，请先调整起止时间")
    extras = {}
    for item in outings:
        if not isinstance(item, dict):
            raise ValueError("短时外出格式无效")
        hour = _number(item.get("hour"), 0, 35)
        if hour in extras:
            raise ValueError("请合并同一小时的短时外出")
        extras[hour] = _number(item.get("minutes"), 1, 60)
    status = data.get("outings_status")
    if status not in ("none", "unknown", "added", "unreported") or (status == "added") != bool(extras):
        raise ValueError("请核对额外的短时外出记录")
    if not normalized and not extras and status != "none":
        raise ValueError("可只记户外或乘车时段，记不清也可跳过日记")
    template = data.get("template_date", "")
    if template != "":
        _date(template)
    return {
        "is_workday": int(data["is_workday"]), "template_date": template, "outings_status": status,
        "segments_json": json.dumps(normalized, separators=(",", ":")),
        "short_outings_json": json.dumps([dict(hour=h, minutes=m) for h, m in sorted(extras.items())],
                                         separators=(",", ":")),
    }


def hourly(day, segments, outings):
    """Preserve the untouched source ranges. Never impute the clock minute of a short outing."""
    extra = {item["hour"]: item["minutes"] for item in outings}
    last = max([23, *extra, *((s["end"] - 1) // 60 for s in segments)])
    hours = []
    for h in range(last + 1):
        minutes = dict.fromkeys(ACTIVITIES, 0)
        for s in segments:
            minutes[s["activity"]] += max(0, min(s["end"], (h+1)*60) - max(s["start"], h*60))
        short = extra.get(h, 0)
        free = 60 - sum(minutes.values())
        # Use unreported minutes first. Prorate only the remainder among non-outdoor
        # contexts, using largest remainders so the hour still contains exactly 60 min.
        keys = [k for k in ACTIVITIES if k not in ("walk", "outdoor")]
        pool = sum(minutes[k] for k in keys)
        cost = max(0, short - free)
        if cost > pool:
            raise ValueError("同一小时的户外活动合计超过 60 分钟，请勿重复添加")
        if cost:
            allocation = {k: divmod(minutes[k] * cost, pool) for k in keys}
            remainder = cost - sum(v[0] for v in allocation.values())
            order = sorted(keys, key=lambda k: -allocation[k][1])
            for i, k in enumerate(order):
                minutes[k] -= allocation[k][0] + int(i < remainder)
        minutes["outdoor"] += short
        hours.append(dict(hour=h, clock_date=(day + timedelta(days=h//24)).isoformat(),
                          clock_hour=h%24, **minutes, unreported=max(0, free-short), short_outdoor=short))
    return hours


def _ranges(row):
    return dict(segments=json.loads(row["segments_json"]), short_outings=json.loads(row["short_outings_json"]),
                outings_status=row["outings_status"])


def serialize(row):
    item = {k: row[k] for k in row.keys() if k not in ("id", "segments_json", "short_outings_json")}
    item.update(_ranges(row))
    item["hours"] = hourly(_date(item["date_local"]), item["segments"], item["short_outings"])
    return item


def _template(conn, pid, start, day):
    row = conn.execute(
        """SELECT date_local,segments_json,short_outings_json,outings_status FROM activity_diaries
           WHERE participant_id=? AND date_local>=? AND date_local<? AND is_workday=1 AND version=?
           ORDER BY date_local DESC LIMIT 1""", (pid, start.isoformat(), day, VERSION),
    ).fetchone()
    return dict(date_local=row["date_local"], **_ranges(row)) if row else None


def tasks(conn, subject, now):
    """Show one optional card after the corresponding main questionnaire, including the final morning."""
    start, end = study_bounds(subject)
    if subject["status"] != "running" or not start or not end:
        return []
    target = form_target_date("evening", now)
    if not start <= target <= end:
        return []
    day, pid = target.isoformat(), subject["participant_id"]
    forms = {row[0] for row in conn.execute(
        "SELECT form_key FROM questionnaire_responses WHERE participant_id=? AND date_local=?", (pid, day),
    )}
    # After midnight the prior evening remains available until the morning answers
    # are in. The participant can still be awake. A late server receipt alone is not a morning diary.
    mode = "morning" if target < now.date() and "morning" in forms else "evening"
    done = conn.execute("SELECT 1 FROM activity_diaries WHERE participant_id=? AND date_local=?", (pid, day)).fetchone()
    available = mode in forms and not done
    return [dict(task_id="activity:"+day, version=VERSION, date_local=day, study_day=(target-start).days+1,
                 mode=mode, completed=bool(done), available=available, is_workday=target.weekday()<5,
                 template=_template(conn, pid, start, day) if available else None)]


def save(conn, subject, data, now, zone, started, sent):
    pid = subject["participant_id"]
    target = _date(data.get("date_local"))
    day = target.isoformat()
    start, end = study_bounds(subject)
    if subject["status"] != "running" or not start or not end or not start <= target <= end:
        raise ValueError("当前状态或日期不能提交该日记")
    fields = _normalize(data)
    previous = conn.execute("SELECT * FROM activity_diaries WHERE participant_id=? AND date_local=?", (pid, day)).fetchone()
    if previous:
        if not all(previous[k] == v for k, v in fields.items()) or previous["mode"] != data.get("mode"):
            raise ValueError("这一天已有不同日记，未覆盖原记录。如需更正请联系主试")
        return dict(ok=True, duplicate=True, date_local=day, submitted_at_utc=previous["submitted_at_utc"])
    task = next((t for t in tasks(conn, subject, now) if t["date_local"] == day), None)
    if not task or not task["available"] or task["mode"] != data.get("mode"):
        raise ValueError("请先完成对应的睡前或晨起问卷，确认日记时间窗后再提交")
    if fields["template_date"] and fields["template_date"] != (task["template"] or {}).get("date_local"):
        raise ValueError("上一个工作日已变更，请刷新核对")
    hourly(target, json.loads(fields["segments_json"]), json.loads(fields["short_outings_json"]))
    submitted = now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    fields.update(participant_id=pid, date_local=day, study_day=task["study_day"], version=VERSION,
                  mode=task["mode"], calendar_date_local=now.date().isoformat(), study_timezone=zone,
                  client_started_at_utc=started, client_submitted_at_utc=sent, submitted_at_utc=submitted)
    conn.execute("""INSERT INTO activity_diaries(
        participant_id,date_local,study_day,version,mode,is_workday,template_date,segments_json,
        short_outings_json,outings_status,client_started_at_utc,client_submitted_at_utc,submitted_at_utc,
        calendar_date_local,study_timezone) VALUES(
        :participant_id,:date_local,:study_day,:version,:mode,:is_workday,:template_date,:segments_json,
        :short_outings_json,:outings_status,:client_started_at_utc,:client_submitted_at_utc,:submitted_at_utc,
        :calendar_date_local,:study_timezone)""", fields)
    return dict(ok=True, duplicate=False, date_local=day, submitted_at_utc=submitted)
