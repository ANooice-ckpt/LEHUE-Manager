"""Create or serve a synthetic, loopback-only workbench with its own empty TEST root.

Run from server with python -m scripts.workbench_demo create, then serve.
See docs/16_WORKBENCH.md. This utility never imports existing participants or accounts.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta, timezone
import logging
import os
from pathlib import Path
import secrets
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.core.db import db, init_db
from app.core.identity_db import identity_db, init_identity_db
from app.core.security import encrypt_credential, generate_secret, hash_secret
from app.modules.admin import service
from app.modules.device import checks, service as devices
from scripts.demo_acquisition import append_demo_fix, seed_acquisition, seed_teaching
from scripts.demo_forms import seed_forms

DAY = timedelta(days=1)
RA = ("林助理", "周助理", "陈助理")
# Day index is one-based, even on the last morning.
CASES = {
    "801": dict(day=11, morning_missing=10, light_review=10),
    "802": dict(day=8, gps="backfilling", gps_gap=5),
    "803": dict(day=6, light_missing=5),
    "804": dict(day=12, morning_missing=8, gps="offline"),
    "805": dict(day=7),  # New light meter awaiting the operator's check
    "806": dict(day=5, evening_missing=5),
    "807": dict(day=14, morning_missing=3, evening_missing=7),
    "808": dict(day=10, gps="stale", light_review=6),
    "809": dict(day=4),
    "810": dict(day=2),
    "811": dict(day=15, s2_missing=True),
    "812": dict(day=15),
    "781": dict(day=22),
    "782": dict(day=21),
    "783": dict(day=19),
    "784": dict(day=17),
}


def utc(t):
    return t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _root():
    root = settings.data_dir.parent.resolve()
    if (
        settings.runtime_env != "test"
        or settings.light_storage_backend != "local"
        or settings.load_test_seed
        or settings.domain not in {"127.0.0.1", "localhost"}
        or not os.environ.get("DATA_ROOT")
        or Path(os.environ["DATA_ROOT"]).resolve() != root
        or settings.data_dir.name != "test"
        or not root.name.startswith("workbench-demo-")
    ):
        raise RuntimeError("Specify a separate workbench-demo-* root, local TEST storage and disable test seed")
    return root


def _candidate_id(n):
    return f"demo-s0-{n}"


def _candidates(now, roster):
    names = (
        "林知夏 周景然 李言初 陈屿 许晴川 方以安 陈溪 何予清 赵宁 孙雨桐 苏沐 唐子恒 "
        "沈佳琪 顾南 杜安然 杨帆 魏远 陆青禾 秦一诺 江月 吴昕 何林 李行远 王松 "
        "卢佳宁 蒋雨晨 袁博文 高明朗 韩晓晴 贺景阳 齐悦 曹思源 孟涵 谢言 乔予宁 孔维佳 "
        "马可 方澜 徐思远 章乐 陈奕 宋嘉"
    ).split()
    intake = [
        "follow_up",
        "uncontacted",
        "scheduled",
        "no_answer",
        "uncontacted",
        "follow_up",
        "uncontacted",
        "reconfirmed",
        "uncontacted",
        "no_answer",
        "scheduled",
        "uncontacted",
        "uncontacted",
        "declined",
        "uncontacted",
        "uncontacted",
        "history",
        "history",
    ]
    with identity_db() as conn:
        for idx, (name, (pid, outcome)) in enumerate(
            zip(names, [(p, "scheduled") for p in roster] + [(None, x) for x in intake], strict=True)
        ):
            n = int(pid) if pid else 900 + idx - len(roster)
            candidate = _candidate_id(n)
            received = now - DAY * (43 - idx % 8) if pid else now - timedelta(hours=10 + 5 * (n - 900))
            category = idx % 4
            identity = ("研究生或科研人员", "企事业单位/机关办公人员", "一般室内工作者", "本科生或课程型学生")[
                category
            ]
            age = ("25–29", "35–39", "45–49", "18–24")[category]
            willingness = "不愿意参加" if n == 914 else "有意向，需确认时间" if n == 901 else "愿意参加"
            area = ("海淀区", "西城区", "东城区", "朝阳区", "丰台区")
            source = ("校园招募", "社区招募", "单位招募")[idx % 3]
            conn.execute(
                """INSERT INTO candidates(
                candidate_uid,linked_participant_id,name,phone,wechat,source,s0_source_id,source_seq,
                sex,age_group,beijing_based,identity_type,work_schedule,work_district,home_district,
                activity_mode,commute_mode,commute_duration,phone_os,pickup_method,willingness,availability,
                fixed_position_ratio,indoor_daylight,in_latest_snapshot,created_at_utc,updated_at_utc)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    candidate,
                    pid,
                    name,
                    f"000-0000-{n:04d}",
                    f"DEMO_{n}",
                    source,
                    f"S0-{idx % 3 + 1}",
                    str(n),
                    "女" if idx % 3 else "男",
                    "未满18" if n == 915 else age,
                    "是",
                    identity,
                    "轮班" if n == 906 else "日间固定作息为主" if idx % 2 else "日间弹性作息为主",
                    area[idx % 5],
                    area[(idx + category) % 5],
                    "室内为主" if idx % 2 else "室内外移动",
                    ("步行", "地铁", "骑行", "公交")[category],
                    ("15 分钟以内", "30–60 分钟", "15–30 分钟")[idx % 3],
                    ("Android", "iOS")[idx % 2],
                    ("现场领取", "快递")[idx % 2],
                    willingness,
                    ("下周一至周三下午", "工作日 18 点后", "周末上午")[idx % 3],
                    "≥75%" if idx % 3 else "小于50%",
                    "较多" if idx % 2 else "较少",
                    int(outcome != "history"),
                    utc(received),
                    utc(received),
                ),
            )
            if outcome in {"history", "uncontacted"}:
                continue
            for step, result in enumerate(["declined", outcome] if outcome == "reconfirmed" else [outcome]):
                action = {
                    "follow_up": "周五下午确认下周时间",
                    "scheduled": "约好现场领取",
                    "no_answer": "午休再试",
                    "declined": "不再联系",
                    "reconfirmed": "本人已重新确认参加",
                }[result]
                conn.execute(
                    """INSERT INTO contact_logs(candidate_uid,participant_id,contacted_at_utc,
                    channel,outcome,next_action,operator_username) VALUES(?,?,?,?,?,?,?)""",
                    (
                        candidate,
                        pid,
                        utc(received + timedelta(hours=1 + step)),
                        "微信" if idx % 2 else "电话",
                        result,
                        action,
                        RA[idx % 3],
                    ),
                )


def _profile(conn, pid, now, *, stage, start, pack="", closed=False, phone=False, outbound=False):
    operator = RA[int(pid) % 3]
    end = start + 13 * DAY
    started = stage in {"running", "completed"}
    prepared = bool(pack or phone)
    finished = closed or stage == "completed"
    stamp = utc(now)
    opened = datetime.combine(start, time.min, now.tzinfo)
    issued = opened - timedelta(hours=5) if started else now - timedelta(minutes=90)
    handover = datetime.combine(end, time(23, 50), now.tzinfo) if finished else None
    logistics = ("returning" if finished else "outbound" if outbound else "in_use") if pack else ""
    conn.execute(
        """INSERT INTO study_subjects(participant_id,candidate_uid,status,assigned_ra,
        expected_start,expected_end,start_date,end_date,formal_started_at_utc,exposure_ended_at_utc,final_end,
        awaiting_final_morning,completion_type,pack_id,phone_only,logistics_status,delivery_method,tracking_number,
        created_at_utc,updated_at_utc) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            pid,
            _candidate_id(pid),
            stage,
            operator,
            start.isoformat(),
            end.isoformat(),
            start.isoformat() if started else "",
            end.isoformat() if started else "",
            utc(opened) if started else "",
            utc(handover) if finished else "",
            end.isoformat() if finished else "",
            int(closed),
            "normal" if finished else "",
            pack,
            int(phone),
            logistics,
            "快递" if outbound else "",
            "DEMO-SF816" if outbound else "",
            utc(issued - 3 * DAY),
            stamp,
        ),
    )
    if not prepared:
        if stage == "withdrawn":
            conn.execute(
                """UPDATE study_subjects SET withdrawn_by=?, withdrawn_at_utc=?,
                         withdrawal_note='本人工作安排变更，预检前退出' WHERE participant_id=?""",
                (operator, stamp, pid),
            )
        return
    gps = generate_secret()
    token = generate_secret(24)
    selector = secrets.token_hex(8)
    conn.execute(
        """INSERT INTO participants(participant_id,secret_salt,secret_hash,secret_ciphertext,
        is_active,created_at_utc) VALUES(?,?,?,?,?,?)""",
        (pid, *hash_secret(gps), encrypt_credential(gps), int(stage != "completed"), utc(issued)),
    )
    conn.execute(
        """UPDATE study_subjects SET preparation_started_at_utc=?,ready_at_utc=?,consent_confirmed_at_utc=?,
        consent_confirmed_by=?,s1_confirmed_at_utc=?,s1_confirmed_by=?,phone_checked_at_utc=?,phone_checked_by=?,
        light_test_since_utc=?,portal_token_id=?,portal_token_salt=?,portal_token_hash=?,portal_token_ciphertext=?,
        portal_token_created_at_utc=? WHERE participant_id=?""",
        (
            utc(issued),
            utc(issued + timedelta(minutes=25)) if started else "",
            utc(issued),
            operator,
            utc(issued),
            operator,
            utc(issued) if pack else "",
            operator if pack else "",
            utc(issued) if pack else "",
            selector,
            *hash_secret(token),
            encrypt_credential(f"{selector}.{token}"),
            utc(issued),
            pid,
        ),
    )
    if not pack:
        return

    def assign(code, at, reason, until=None, *, swap=False):
        row = conn.execute("SELECT * FROM device_packs WHERE pack_id=?", (code,)).fetchone()
        devices.start_assignment(
            conn,
            pid,
            row,
            at.date().isoformat() if not started or swap else start.isoformat(),
            utc(at),
            reason,
            operator,
            utc(at),
        )
        state = "returning" if until else logistics
        conn.execute(
            """UPDATE device_packs SET current_participant_id=?,issued_date=?,expected_return_date=?,
            status=?,updated_at_utc=? WHERE pack_id=?""",
            (pid, at.date().isoformat(), end.isoformat(), state, stamp, code),
        )
        if until:
            conn.execute(
                """UPDATE device_assignments SET effective_to_date=?,effective_to_utc=?
                         WHERE participant_id=? AND pack_id=? AND effective_to_utc=''""",
                (until.date().isoformat(), utc(until), pid, code),
            )

    if pid == "805":
        swap = now - timedelta(hours=2)
        assign("D16", issued, "发机", swap)
        assign(pack, swap, "更换光谱仪", swap=True)
        conn.execute(
            "UPDATE device_assignments SET swap_check='pending' WHERE pack_id=? AND effective_to_utc=''", (pack,)
        )
    else:
        assign(pack, issued, "发机", handover)
    if finished and pid != "811":
        device = conn.execute("SELECT * FROM device_packs WHERE pack_id=?", (pack,)).fetchone()
        checks.mark_returned(conn, device)
        returned = min(now, handover + timedelta(hours=11))
        conn.execute(
            "UPDATE device_packs SET status='returned',returned_date=? WHERE pack_id=?",
            (returned.date().isoformat(), pack),
        )
        conn.execute("UPDATE study_subjects SET logistics_status='returned' WHERE participant_id=?", (pid,))
        if pid != "812":
            device = conn.execute("SELECT * FROM device_packs WHERE pack_id=?", (pack,)).fetchone()
            checks.review_ax3(
                conn,
                device,
                {"assignment_id": device["ax3_pending_assignment"], "ax3_review_status": "backed_up"},
                operator,
                utc(returned),
            )
            if pid != "784":
                conn.execute(
                    "UPDATE device_packs SET status='available',current_participant_id='' WHERE pack_id=?", (pack,)
                )


def _exceptions(conn, now):
    for pid, offset, source, note, hold, archived in (
        ("804", None, "暂时失联", "出差途中网络不稳定，周末再确认回传。", True, False),
        ("805", 0, "设备故障", "接口接触不良，已换新包，旧包待取回。", False, False),
        ("803", 1, "Lighting", "原件还在手机，已约明早重新上传。", False, False),
        ("809", 2, "GPS", "电量不足，充电后回传已恢复。", False, True),
    ):
        day = (now.date() - offset * DAY).isoformat() if offset is not None else ""
        at = utc(now - timedelta(hours=offset * 24 if offset else 1))
        conn.execute(
            """INSERT INTO incidents(incident_uid,participant_id,date_local,source,incident_type,
            status,hold_contact,summary,created_at_utc,updated_at_utc,assigned_ra)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "demo-" + pid,
                pid,
                day,
                source,
                "manual",
                "closed" if archived else "open",
                int(hold),
                note,
                at,
                at,
                RA[int(pid) % 3],
            ),
        )
    conn.execute(
        """INSERT INTO field_followups(participant_id,date_local,operator,status,at_utc,
                 next_at_utc,previous_id) VALUES('803',?,?,'waiting',?,?,0)""",
        (
            (now.date() - DAY).isoformat(),
            RA[803 % 3],
            utc(now - timedelta(hours=1)),
            utc(now + timedelta(hours=11)),
        ),
    )


def create():
    root = _root()
    # A pre-existing directory is always refused, even if it contains a marker.
    root.mkdir(parents=True, exist_ok=False)
    now = datetime.now(ZoneInfo(settings.study_timezone)).replace(microsecond=0)
    (root / ".lehue-local-demo").write_text(now.isoformat(), encoding="utf-8")
    init_db()
    init_identity_db()
    other = ["813", "814", "815", "816", "817", "818", "785", "786"]
    _candidates(now, list(CASES) + other)
    people = []
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for i in range(1, 25):
            note = {21: "光谱仪待更换充电线", 22: "腕表表带待更换"}.get(i, "")
            conn.execute(
                """INSERT INTO device_packs(pack_id,light_serial,ax3_serial,status,notes,updated_at_utc)
                VALUES(?,?,?,?,?,?)""",
                (
                    f"D{i:02}",
                    f"LT-26{i:03}",
                    f"AX-98{i:03}",
                    "repair" if i == 21 else "disabled" if i == 22 else "available",
                    note,
                    utc(now),
                ),
            )
        for pid, spec in CASES.items():
            n = int(pid)
            start = now.date() - (spec["day"] - 1) * DAY
            stage = "completed" if n < 800 else "running"
            closed = n in {811, 812}
            pack = f"D{n - 800:02}" if n >= 800 else f"D{n - 764:02}"
            _profile(conn, pid, now, stage=stage, start=start, pack=pack, closed=closed)
            preference = "no" if n in {782, 810} else "yes"
            people.append(
                dict(
                    spec,
                    participant_id=pid,
                    status=stage,
                    start_date=start.isoformat(),
                    end_date=(start + 13 * DAY).isoformat(),
                    awaiting_final_morning=int(closed),
                    report_preference=preference,
                )
            )
            if n in {781, 783}:
                conn.execute("INSERT INTO participant_report_status VALUES(?,?,1,?)", (pid, "delivered", utc(now)))
        for pid in other:
            stage = {"785": "withdrawn", "786": "cancelled"}.get(pid, "scheduled")
            pack = {"816": "D13", "817": "D14", "818": "D15"}.get(pid, "")
            start = now.date() + ({"813": 2, "814": 4, "815": 3, "816": 1, "785": -3, "786": -1}.get(pid, 0)) * DAY
            _profile(
                conn, pid, now, stage=stage, start=start, pack=pack, phone=pid == "815", outbound=pid == "816"
            )
            if pid in {"817", "818"}:
                seed_teaching(conn, pid, now)
        seed_forms(conn, people, now)
        _exceptions(conn, now)
        for person in people:
            print("Generating synthetic days for", person["participant_id"], flush=True)
            seed_acquisition(conn, [person], now)
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Invalid demo links")
    qc = service.daily_qc(True, "demo")
    print("QC", qc["summary"], "dashboard", service.dashboard()["metrics"], flush=True)
    (root / "demo-ready").write_text(now.isoformat(), encoding="utf-8")


def _tick():
    now = datetime.now(ZoneInfo(settings.study_timezone))
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for row in conn.execute(
            """SELECT participant_id FROM study_subjects
                WHERE status='running' AND awaiting_final_morning=0 AND ? BETWEEN start_date AND end_date""",
            (now.date().isoformat(),),
        ).fetchall():
            pid = row["participant_id"]
            if pid in CASES:
                mode = CASES[pid].get("gps", "live")
                if mode in ("live", "backfilling"):
                    append_demo_fix(conn, pid, now, backfill=mode == "backfilling")
                elif mode == "stale":
                    append_demo_fix(conn, pid, now - timedelta(minutes=25))


async def _heartbeats():
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logging.exception("Unable to refresh demo GPS")
        await asyncio.sleep(180)


def serve():
    root = _root()
    if not all(
        path.is_file()
        for path in [root / ".lehue-local-demo", root / "demo-ready", settings.db_path, settings.identity_db_path]
    ):
        raise RuntimeError("Use a completed synthetic demo only")
    import uvicorn
    from app.main import app

    original = app.router.lifespan_context

    @asynccontextmanager
    async def simulation(application):
        async with original(application):
            job = asyncio.create_task(_heartbeats())
            try:
                yield
            finally:
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)

    app.router.lifespan_context = simulation
    uvicorn.run(app, host="127.0.0.1", port=settings.local_http_port, access_log=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "serve"])
    (create if parser.parse_args().action == "create" else serve)()
