"""Participant-facing prompts use action codes only. Never insert operator free text."""
from __future__ import annotations

from datetime import date, timedelta


ACTIONS = ("missing_evening", "missing_morning", "missing_light", "pending_light")


def contact_message(pid: str, day: str, kinds) -> str:
    if not pid or not day:
        return ""
    try:
        exposure = date.fromisoformat(day)
        wake = exposure + timedelta(days=1)
    except (ValueError, OverflowError):
        return ""
    tasks = []
    if "missing_evening" in kinds:
        tasks.append(f"补填 {exposure} 睡前问卷中还记得的内容")
    if "missing_morning" in kinds:
        tasks.append(f"补填 {wake} 晨间问卷中还记得的内容")
    if "pending_light" in kinds:
        tasks.append(f"打开 {exposure} 的光谱任务，先点「继续确认」，按页面提示处理")
    elif "missing_light" in kinds:
        tasks.append(f"如已保存 {exposure} 的光谱原件，请在对应任务上传")
    if not tasks:
        return ""
    note = "无需回忆当时的困倦程度。" if "missing_evening" in kinds or "missing_morning" in kinds else ""
    return (f"LEHUE 采集提醒｜被试 {pid}\n方便时请打开被试入口，" + "、".join(tasks) +
            f"。{note}如已处理请忽略，有困难可联系主试。")
