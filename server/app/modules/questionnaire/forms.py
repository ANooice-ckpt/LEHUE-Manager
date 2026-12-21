"""Formal daily questionnaire definitions and reusable validation.

This module has no FastAPI or database dependency. Other services, exports, or
local tools can import the same versioned forms without importing the web app.
Participant identity, local date, and Study Day are intentionally bound by the
calling service instead of being asked again in the questionnaire.
"""

from __future__ import annotations

import math
import re
from copy import deepcopy
from typing import Any

LEGACY_VERSION = "formal_v1"
FORM_VERSION = "formal_v2"

ALERTNESS_OPTIONS = [
    {"value": "extremely_alert", "label": "极度警醒"},
    {"value": "very_alert", "label": "非常警醒"},
    {"value": "alert", "label": "警醒"},
    {"value": "rather_alert", "label": "相对警醒"},
    {"value": "neutral", "label": "既不警醒但也不困倦"},
    {"value": "somewhat_sleepy", "label": "有点困倦"},
    {"value": "sleepy_easy", "label": "困倦，保持警醒不费力"},
    {"value": "sleepy_effort", "label": "困倦，保持警醒有点费力"},
    {"value": "very_sleepy", "label": "非常困倦"},
]

DEVICE_STATUS_OPTIONS = [
    {"value": "normal", "label": "正常"},
    {"value": "brief_interruption", "label": "有短时中断"},
    {"value": "obvious_abnormality", "label": "明显异常"},
    {"value": "uncertain", "label": "不确定"},
]

LEGACY_FORMS = {
    "morning": {
        "key": "morning",
        "title": "每日记录1-晨起后填写",
        "description": "起床后填写；编号、日期和 Study Day 已由系统自动绑定",
        "questions": [
            {"key": "bedtime", "source_number": 3, "type": "time", "label": "昨晚几点入睡", "required": True},
            {"key": "wake_time", "source_number": 4, "type": "time", "label": "今天醒来的时间", "required": True},
            {"key": "alertness", "source_number": 5, "type": "choice", "label": "请选择能描述你现在状态的选项", "options": ALERTNESS_OPTIONS, "required": True},
            {"key": "sleep_quality", "source_number": 6, "type": "scale", "label": "昨晚整体睡眠质量如何？", "min": -3, "max": 3, "low": "非常差", "high": "非常好", "required": True},
            {"key": "sleep_recovery", "source_number": 7, "type": "scale", "label": "今天醒来后是否精神恢复？", "min": -3, "max": 3, "low": "根本没有", "high": "完全", "required": True},
            {"key": "sleep_continuity", "source_number": 8, "type": "scale", "label": "昨晚睡眠是否安稳、连续？", "min": -3, "max": 3, "low": "非常不安", "high": "非常安稳", "required": True},
            {"key": "sleep_sufficiency", "source_number": 9, "type": "scale", "label": "昨晚的睡眠是否足够？", "min": -3, "max": 3, "low": "绝对太少", "high": "非常足够", "required": True},
            {"key": "sleep_onset_ease", "source_number": 10, "type": "scale", "label": "昨晚的入睡是否容易？", "min": -3, "max": 3, "low": "非常困难", "high": "非常容易", "required": True},
            {"key": "wake_ease", "source_number": 11, "type": "scale", "label": "早晨醒来是否容易？", "min": -3, "max": 3, "low": "非常困难", "high": "非常容易", "required": True},
            {
                "key": "sleep_influences",
                "source_number": 12,
                "type": "multichoice",
                "label": "昨晚是否有明显影响睡眠的情况？",
                "options": [
                    {"value": "none", "label": "没有"},
                    {"value": "caffeine_or_medication", "label": "服用咖啡因/药物"},
                    {"value": "environment", "label": "环境影响（如噪音等）"},
                    {"value": "work_or_life", "label": "工作/生活事务"},
                    {"value": "illness", "label": "生病"},
                    {"value": "other", "label": "其他影响"},
                ],
                "min_selections": 1,
                "exclusive": ["none"],
                "required": True,
            },
        ],
    },
    "evening": {
        "key": "evening",
        "title": "每日记录2-入睡前填写",
        "description": "入睡前填写；编号、日间活动日期和 Study Day 已由系统自动绑定",
        "questions": [
            {"key": "alertness", "source_number": 3, "type": "choice", "label": "请选择能描述你现在状态的选项", "options": ALERTNESS_OPTIONS, "required": True},
            {"key": "day_energy", "source_number": 4, "type": "scale", "label": "请根据今天起床后到现在的整体感受，选择最符合您今日状态的选项", "min": -3, "max": 3, "low": "精疲力竭", "high": "精力充沛", "required": True},
            {"key": "day_mood", "source_number": 5, "type": "scale", "label": "请根据今天起床后到现在的整体感受，选择最符合您今日状态的选项", "min": -3, "max": 3, "low": "悲伤", "high": "快乐", "required": True},
            {"key": "day_activation", "source_number": 6, "type": "scale", "label": "请根据今天起床后到现在的整体感受，选择最符合您今日状态的选项", "min": -3, "max": 3, "low": "放松", "high": "兴奋", "required": True},
            {
                "key": "nap_duration",
                "source_number": 7,
                "type": "choice",
                "label": "今日午睡总时长大约为？",
                "options": [
                    {"value": "none", "label": "无"},
                    {"value": "within_30_minutes", "label": "30分钟以内"},
                    {"value": "30_to_60_minutes", "label": "30-60分钟"},
                    {"value": "over_60_minutes", "label": "60分钟以上"},
                ],
                "required": True,
            },
            {
                "key": "device_status",
                "source_number": 8,
                "type": "matrix",
                "label": "今天设备记录是否基本正常？",
                "rows": [
                    {"key": "gps", "label": "GPS记录"},
                    {"key": "lighting", "label": "光照记录"},
                ],
                "options": DEVICE_STATUS_OPTIONS,
                "required": True,
            },
        ],
    },
    "s2": {
        "key": "s2",
        "title": "S2 实验结束问卷",
        "description": "结束正式曝光后填写；已有实验日和被试编号由系统绑定。",
        "questions": [
            {"key": "routine_change", "type": "choice", "label": "实验期间日常生活是否基本保持平常状态？", "options": [
                {"value": "usual", "label": "基本保持平常"}, {"value": "minor", "label": "有少量变化"}, {"value": "major", "label": "变化较大"}], "required": True},
            {"key": "special_events", "type": "text", "label": "特殊事件及大致日期（没有请填“无”）", "required": True},
            {"key": "location_or_schedule_change", "type": "text", "label": "工作/学习地点、居住地点或作息变化（没有请填“无”）", "required": True},
            {"key": "burden", "type": "choice", "label": "哪部分最影响参与体验？", "options": [
                {"value": "lighting", "label": "佩戴光照设备"}, {"value": "ax3", "label": "佩戴腕部设备"},
                {"value": "gps", "label": "GPS 记录"}, {"value": "questionnaire", "label": "每日问卷"},
                {"value": "upload", "label": "数据上传"}, {"value": "logistics", "label": "设备取还"}], "required": True},
            {"key": "report_preference", "type": "choice", "label": "是否希望获取个人光照与睡眠摘要报告？", "options": [
                {"value": "yes", "label": "是"}, {"value": "no", "label": "否"}], "required": True},
            {"key": "final_feedback", "type": "text", "label": "其他反馈（可选）", "required": False},
        ],
    },
}


def _formal_v2():
    """Keep the v1 vocabulary intact for old submissions and explicitly versioned retries."""
    forms = deepcopy(LEGACY_FORMS)
    morning, evening, end = (forms[key] for key in ("morning", "evening", "s2"))
    morning.update(title="晨间问卷", description="刚醒时先记此刻状态，开录后继续填昨夜的睡眠。")
    questions = morning["questions"]
    questions.insert(0, questions.pop(2))
    questions[-1].update(
        label="从下午到入睡前及夜间，有没有以下情况？",
        options=[
            {"value": "none", "label": "都没有"},
            {"value": "caffeine", "label": "下午或晚间摄入咖啡因"},
            {"value": "medication", "label": "服用可能影响睡眠的药物或褪黑素"},
            {"value": "environment", "label": "噪音、温度等环境干扰"},
            {"value": "work_or_life", "label": "工作或生活事务"},
            {"value": "illness", "label": "生病"},
            {"value": "other", "label": "其他情况"},
        ],
    )
    evening.update(title="睡前问卷", description="准备入睡时填写。先记此刻状态，再回顾今天。")
    for form in (morning, evening):
        form["questions"][0].update(label="此刻，你有多困？", moment=True)
    for q, label in zip(evening["questions"][1:4], ("精力", "心情", "激活程度")):
        q["label"] = label
    evening["questions"][1]["heading"] = "从起床到睡前，整体感受如何？"
    evening["questions"][-1:] = [
        {
            "key": "wear_events", "type": "multichoice", "required": True,
            "label": "清醒时，有没有发生这些情况？",
            "hint": "不含睡前按要求摘下吊坠充电。",
            "options": [
                {"value": "none", "label": "都没有"},
                {"value": "light_off", "label": "摘下光照吊坠或感光口被遮挡"},
                {"value": "phone_away", "label": "外出没带手机"},
                {"value": "ax3_off", "label": "取下腕表"},
                {"value": "other", "label": "其他设备异常"},
                {"value": "uncertain", "label": "不确定"},
            ],
            "min_selections": 1, "exclusive": ["none", "uncertain"],
        },
        {
            "key": "wear_periods", "type": "multichoice", "required": False,
            "label": "这些情况大约发生在哪些时段？（选填）",
            "options": [
                {"value": "morning", "label": "上午"},
                {"value": "afternoon", "label": "下午"},
                {"value": "evening", "label": "晚上至睡前"},
                {"value": "unknown", "label": "记不清"},
            ],
            "exclusive": ["unknown"],
        },
        {
            "key": "next_wake_constraint", "type": "choice", "required": True, "moment": True,
            "label": "按现在的安排，明早必须在某个时间前起床吗？",
            "hint": "跨过午夜时，指这次睡醒的早晨。",
            "options": [
                {"value": "yes", "label": "是"},
                {"value": "no", "label": "不用，可以自然醒"},
                {"value": "uncertain", "label": "还不确定"},
            ],
        },
    ]
    end["questions"][1].update(label="特殊事件及大致日期", none_shortcut=True)
    end["questions"][2].update(label="工作、学习地点、居住地点或作息变化", none_shortcut=True)
    end["questions"][3]["options"] = [
        {"value": "none", "label": "没有明显负担"},
        {"value": "lighting", "label": "佩戴光照设备"},
        {"value": "ax3", "label": "佩戴腕表"},
        {"value": "gps", "label": "定位记录"},
        {"value": "questionnaire", "label": "每日问卷"},
        {"value": "diary", "label": "活动日记"},
        {"value": "recorder", "label": "保存原件和重新开录"},
        {"value": "upload", "label": "上传光谱文件"},
        {"value": "logistics", "label": "设备取还"},
    ]
    for form in forms.values():
        for q in form["questions"]:
            q.pop("source_number", None)
    return forms


FORMS = _formal_v2()


def list_forms() -> list[dict[str, Any]]:
    """Return formal forms in participant-task order."""
    return [FORMS["morning"], FORMS["evening"]]


def get_form(form_key: str, version: str = FORM_VERSION) -> dict[str, Any] | None:
    return {LEGACY_VERSION: LEGACY_FORMS, FORM_VERSION: FORMS}.get(version, {}).get(form_key)


def for_recall(form):
    """Hide unrepeatable observations in late tasks without deleting genuine offline answers."""
    return {**form, "questions": [
        dict(q, required=False, recall_hidden=True) if q.get("moment") else q
        for q in form["questions"]
    ]}


def _missing(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _option_values(question: dict[str, Any]) -> set[str]:
    return {str(option["value"]) for option in question.get("options", [])}


def validate_answers(form: dict[str, Any], answers: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one final submission against a form definition."""
    if not isinstance(answers, dict):
        raise ValueError("问卷答案格式无效")
    normalized: dict[str, Any] = {}
    for question in form["questions"]:
        key = question["key"]
        value = answers.get(key)
        if question.get("required") and _missing(value):
            raise ValueError(f"请完成：{question['label']}")
        if _missing(value):
            normalized[key] = [] if question["type"] == "multichoice" else ""
            continue

        question_type = question["type"]
        if question_type in {"scale", "number"}:
            if isinstance(value, bool):
                raise ValueError(f"无效答案：{question['label']}")
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"无效答案：{question['label']}") from exc
            if not math.isfinite(number) or (question_type == "scale" and not number.is_integer()):
                raise ValueError(f"无效答案：{question['label']}")
            if number < float(question.get("min", number)) or number > float(question.get("max", number)):
                raise ValueError(f"答案超出范围：{question['label']}")
            normalized[key] = int(number) if number.is_integer() else number
        elif question_type == "time":
            text = str(value).strip()
            match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", text)
            if not match:
                raise ValueError(f"时间格式无效：{question['label']}")
            normalized[key] = text
        elif question_type == "choice":
            selected = str(value)
            if selected not in _option_values(question):
                raise ValueError(f"无效答案：{question['label']}")
            normalized[key] = selected
        elif question_type == "multichoice":
            if not isinstance(value, list):
                raise ValueError(f"无效答案：{question['label']}")
            selected = list(dict.fromkeys(str(item) for item in value))
            if not set(selected) <= _option_values(question):
                raise ValueError(f"无效答案：{question['label']}")
            if len(selected) < int(question.get("min_selections", 0)):
                raise ValueError(f"请至少选择一项：{question['label']}")
            exclusive = set(question.get("exclusive", []))
            if exclusive.intersection(selected) and len(selected) > 1:
                raise ValueError(f"排他选项不能与其他选项同时选择：{question['label']}")
            normalized[key] = selected
        elif question_type == "matrix":
            if not isinstance(value, dict):
                raise ValueError(f"无效答案：{question['label']}")
            allowed = _option_values(question)
            row_keys = {row["key"] for row in question.get("rows", [])}
            if set(value) != row_keys or any(str(selected) not in allowed for selected in value.values()):
                raise ValueError(f"请完成每一行：{question['label']}")
            normalized[key] = {row["key"]: str(value[row["key"]]) for row in question["rows"]}
        else:
            if not isinstance(value, str):
                raise ValueError(f"无效答案：{question['label']}")
            text = value.strip()
            if question.get("required") and not text:
                raise ValueError(f"请完成：{question['label']}")
            if len(text) > 2000:
                raise ValueError(f"文本过长：{question['label']}")
            normalized[key] = text
    if "wear_events" in normalized:
        if "device_status" in answers:
            raise ValueError("设备题已改为佩戴情况，请核对问卷版本")
        if normalized["wear_periods"] and {"none", "uncertain"}.intersection(normalized["wear_events"]):
            raise ValueError("仅在发生佩戴或设备异常时填写时段")
    return normalized
