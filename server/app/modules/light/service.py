from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import zipfile
from datetime import date, datetime, timezone
from itertools import groupby
from pathlib import Path

from app.core.config import settings
from app.core.db import db
from app.modules.study.readiness import refresh_subject_ready
from app.modules.light.storage import file_sha256, get_light_storage
from app.modules.study.schedule import study_bounds

from app.modules.light.parser import (
    ALLOWED_EXTENSIONS, CONTENT_DATE_WARNING, EXPECTED_SAMPLES, PARSER_VERSION,
    VALID_THRESHOLD_PCT, _record_date, parse_file,
)

SHORT_COVERAGE_MINUTES = 8 * 60
_parse_slots = threading.BoundedSemaphore(2)
_logger = logging.getLogger(__name__)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_date(value: str) -> str:
    text = str(value or "").strip().replace(".", "-").replace("/", "-").replace("_", "-")
    match = re.match(r"^(20\d{2})-(\d{1,2})-(\d{1,2})$", text) or re.match(r"^(20\d{2})(\d{2})(\d{2})$", text)
    if not match:
        return ""
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
    except ValueError:
        return ""


def parse_light_path(filename: str, path: Path, date_local: str = "", *, is_test: bool = False) -> dict:
    return parse_file(
        filename, path, date_local, study_timezone=settings.study_timezone,
        require_spectrum=settings.runtime_env == "prod" and not is_test, teaching=is_test,
    )


def parse_light_bytes(filename: str, raw: bytes, date_local: str = "") -> dict:
    """Backward-compatible helper; normal ingestion parses from a temporary path."""
    suffix = Path(filename or "").suffix.lower()
    fd, name = tempfile.mkstemp(prefix="lehue-light-parse-", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        return parse_light_path(filename, Path(name), date_local)
    finally:
        Path(name).unlink(missing_ok=True)


async def request_to_temp(request, filename: str) -> Path:
    """Stream an HTTP body to a size-limited temporary file."""
    suffix = Path(filename or "").suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise ValueError("Lighting 只支持 .csv、.xlsx 或 .txt")
    fd, name = tempfile.mkstemp(prefix="lehue-light-upload-", suffix=suffix)
    path = Path(name)
    size = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            async for chunk in request.stream():
                size += len(chunk)
                if size > settings.light_upload_max_bytes:
                    raise ValueError(
                        f"Lighting 文件超过上传上限 "
                        f"{settings.light_upload_max_bytes // 1024 // 1024} MB"
                    )
                handle.write(chunk)
        if size == 0:
            raise ValueError("Lighting 文件为空")
        return path
    except Exception:
        path.unlink(missing_ok=True)
        raise


def _public_upload(row, duplicate: bool = False) -> dict:
    result = dict(row)
    result.pop("stored_path", None)
    result.pop("object_key", None)
    result.pop("sha256", None)
    result["duplicate"] = duplicate
    result["status"] = result.get("upload_status", "qc")
    result["uploaded"] = result["status"] in {"uploaded", "qc"}
    return result


def _parse_qc(filename: str, path: Path, date_local: str, *, is_test: bool) -> dict:
    try:
        with _parse_slots:
            return parse_light_path(filename, path, date_local, is_test=is_test)
    except (OSError, MemoryError):
        raise  # Local resource failures are retryable, not a diagnosis of the raw.
    except Exception as exc:
        return {
            "records_expected": EXPECTED_SAMPLES, "records_total": 0, "records_valid": 0,
            "records_saturated": 0, "valid_pct": 0.0, "quality": "unreadable",
            "photopic_mean": None, "photopic_median": None, "photopic_max": None,
            "melanopic_mean": None, "melanopic_median": None, "melanopic_max": None,
            "record_start": "", "record_end": "", "coverage_minutes": None,
            "parse_error": str(exc),
        }


def _validate_upload(participant_id: str, date_local: str, filename: str, size_bytes: int) -> tuple[str, str, str, str]:
    participant_id = str(participant_id or "").strip()
    date_local = normalize_date(date_local)
    filename = Path(str(filename or "")).name
    suffix = Path(filename).suffix.lower()
    if not date_local:
        raise ValueError("Lighting 暴露日期必须使用 YYYY-MM-DD")
    validate_filename_assignment(filename, participant_id, date_local)
    if suffix not in ALLOWED_EXTENSIONS:
        raise ValueError("Lighting 只支持 .csv、.xlsx 或 .txt")
    if size_bytes <= 0:
        raise ValueError("Lighting 文件为空")
    if size_bytes > settings.light_upload_max_bytes:
        raise ValueError(f"Lighting 文件超过上传上限 {settings.light_upload_max_bytes // 1024 // 1024} MB")
    with db() as conn:
        subject = conn.execute("SELECT status FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
        if not subject:
            raise ValueError("participant not found")
        if subject["status"] == "withdrawn":
            raise ValueError("被试已退出，不能继续上传 Lighting")
    return participant_id, date_local, filename, suffix


def validate_filename_assignment(filename: str, participant_id: str, date_local: str) -> None:
    # Recognize the project's explicit participant_date_LIGHT convention only.
    # Device-generated generic names are provenance, never guessed identities.
    match = re.fullmatch(r"(?P<pid>[A-Za-z0-9-]+)_(?P<day>\d{8}|\d{4}-\d{2}-\d{2})_LIGHT(?:[ _-].*)?\.(?:csv|xlsx|txt)", filename, re.I)
    if match:
        named_day = match["day"].replace("-", "")
        if match["pid"] != participant_id or named_day != date_local.replace("-", ""):
            raise ValueError("文件名中的被试编号或实验日与当前任务不一致；请选择正确原始文件，不要修改文件名绕过检查")


def _earlier_teaching(conn, row) -> bool:
    if not row["is_test"]:
        return False
    subject = conn.execute(
        "SELECT preparation_started_at_utc,light_test_since_utc,light_test_floor FROM study_subjects WHERE participant_id=?",
        (row["participant_id"],),
    ).fetchone()
    if row["id"] <= subject["light_test_floor"]:
        return True
    started = subject["light_test_since_utc"] or subject["preparation_started_at_utc"]
    if not started:
        return False
    # Use the server reservation, not OSS Last-Modified (second resolution).
    # Legacy rows only recorded uploaded_at_utc, including while pending.
    timestamp = row["prepared_at_utc"] or row["uploaded_at_utc"]
    return timestamp.rstrip("Z") < started.rstrip("Z")


def _existing_upload(conn, participant_id: str, date_local: str, digest: str, is_test: bool):
    rows = conn.execute(
        "SELECT * FROM lighting_files WHERE participant_id=? AND sha256=? ORDER BY id",
        (participant_id, digest),
    ).fetchall()
    if any(bool(row["is_test"]) != is_test for row in rows):
        raise ValueError("该文件已用于另一采集阶段，测试文件不能作为正式记录；请选择对应阶段的原始文件")
    same_day = next((r for r in rows if r["date_local"] == date_local), None)
    if same_day and same_day["upload_status"] == "qc":
        if _earlier_teaching(conn, same_day):
            raise ValueError("该文件已用于上次教学，请重新录制一段短时记录并上传")
        return same_day
    # An abandoned attempt no longer owns a date. Reopening it still has to
    # compete with every other live reservation under the SQLite write lock.
    assigned = [row for row in rows if row["date_local"] != date_local and row["upload_status"] != "abandoned" and not (
        row["upload_status"] == "qc" and row["parse_error"] == CONTENT_DATE_WARNING
        and _record_date(row["record_start"]) == date.fromisoformat(date_local)
    )]
    if assigned:
        assigned_dates = "、".join(dict.fromkeys(row["date_local"] for row in assigned))
        if any(row["upload_status"] in {"pending", "uploaded"} for row in assigned):
            raise ValueError(f"该文件在 {assigned_dates} 的上传尚未完成。请返回原任务完成检查；如选错日期，请联系主试放弃原上传后再选择正确任务")
        raise ValueError(f"这份原始文件已归属于 {assigned_dates} 实验日，不能重复归属到 {date_local}；请选择该日的原始文件。如原归属有误，请联系研究人员核对")
    return same_day


def _upload_row(conn, uid: str):
    row = conn.execute("SELECT * FROM lighting_files WHERE upload_uid=?", (uid,)).fetchone()
    if not row:
        raise ValueError("Lighting upload not found")
    return row


def _guard_assignment(conn, participant_id, day, is_test, portal_token_id, *, resuming=False):
    """Recheck after network IO, in the same write transaction as the state change."""
    subject = conn.execute("SELECT * FROM study_subjects WHERE participant_id=?", (participant_id,)).fetchone()
    if not subject:
        raise ValueError("participant not found")
    if portal_token_id is not None and (not portal_token_id or subject["portal_token_id"] != portal_token_id):
        raise LookupError("invalid participant link")
    if subject["status"] == "completed":
        raise ValueError("实验已结题，不能继续上传 Lighting")
    if subject["status"] == "withdrawn":
        raise ValueError("被试已退出，不能继续上传 Lighting")
    if is_test:
        if subject["phone_only"]:
            raise ValueError("当前是手机预检，请待发放设备后再上传光谱原件")
        if portal_token_id is None and not resuming:
            return  # An explicit operator import can classify a file as teaching only.
        if subject["status"] not in {"scheduled", "ready"} or not subject["preparation_started_at_utc"]:
            raise ValueError("教学阶段已结束，请刷新任务")
    else:
        start, end = study_bounds(subject)
        if subject["status"] != "running" or not start or not end or not start <= date.fromisoformat(day) <= end:
            raise ValueError("实验状态或日期已变更，请刷新任务")


def _guard_stage(conn, original, portal_token_id):
    latest = _upload_row(conn, original["upload_uid"])
    _guard_assignment(conn, latest["participant_id"], latest["date_local"], latest["is_test"], portal_token_id)
    if latest["upload_status"] == "abandoned":
        raise ValueError("这次上传已放弃，请重新选择原文件上传")
    if _earlier_teaching(conn, latest):
        raise ValueError("该上传是在上次教学时发起的，请在本次教学任务中重新选择文件")
    if latest["upload_status"] != "qc" and latest["object_key"] != original["object_key"]:
        raise ValueError("Lighting 上传已切换到新的重试，请重新选择文件")
    return latest


def _new_key(participant_id: str, day: str, filename: str, *, staging: bool = False) -> str:
    prefix = "pending" if staging else "light"
    return f"raw/lighting/{participant_id}/{day}/{prefix}_{secrets.token_hex(16)}{Path(filename).suffix.lower()}"


def _reserve(conn, participant_id, day, filename, size, digest, is_test, backend, uploaded_by, *, prepared_at=""):
    uid = f"light_{secrets.token_hex(10)}"
    key = _new_key(participant_id, day, filename, staging=True)
    conn.execute(
        """INSERT INTO lighting_files(
            upload_uid,participant_id,date_local,original_filename,stored_path,storage_backend,object_key,
            file_size_bytes,sha256,prepared_at_utc,uploaded_at_utc,uploaded_by,parser_version,quality,upload_status,is_test
        ) VALUES(?,?,?,?,?,?,?,?,?,?,'',?,?,'pending','pending',?)""",
        (uid, participant_id, day, filename, key, backend, key, size, digest,
         prepared_at or now_iso(), uploaded_by, PARSER_VERSION, int(is_test)),
    )
    return _upload_row(conn, uid)


def _audit_stage(conn, row, reason: str, *, operator="system", action="lighting.stage.replace"):
    # Preserve provenance when moving off an abandoned or damaged staging key.
    detail = {name: row[name] for name in (
        "participant_id", "date_local", "object_key", "original_filename", "file_size_bytes",
        "prepared_at_utc", "uploaded_at_utc",
    )}
    detail["previous_status"] = row["upload_status"]
    detail["reason"] = reason
    conn.execute(
        """INSERT INTO audit_log(occurred_at_utc,operator_username,action,entity_type,entity_id,detail_json)
           VALUES(?,?,?,'lighting_file',?,?)""",
        (now_iso(), operator, action, row["upload_uid"], json.dumps(detail, ensure_ascii=False)),
    )


def _abandon(conn, row, operator: str, reason: str):
    if row["upload_status"] not in {"pending", "uploaded"}:
        raise ValueError("只能放弃尚未完成上传或检查的文件")
    _audit_stage(conn, row, reason, operator=operator, action="lighting.abandon")
    conn.execute("UPDATE lighting_files SET upload_status='abandoned' WHERE upload_uid=?", (row["upload_uid"],))


def _new_teaching_attempt(conn, participant_id: str, digest: str):
    """An explicit new attempt may retire old, unfinished teaching transfers only."""
    if conn.execute(
        """SELECT 1 FROM lighting_files f JOIN study_subjects s ON s.participant_id=f.participant_id
           WHERE f.participant_id=? AND f.is_test=1 AND f.sha256=? AND f.id<=s.light_test_floor""",
        (participant_id, digest),
    ).fetchone():
        raise ValueError("该文件已用于上次教学，请用新光谱仪重新短时试录并上传")
    rows = conn.execute(
        """SELECT * FROM lighting_files WHERE participant_id=? AND sha256=? AND is_test=1
           AND upload_status<>'abandoned'""", (participant_id, digest),
    ).fetchall()
    for row in rows:
        if _earlier_teaching(conn, row):
            if row["upload_status"] == "qc":
                raise ValueError("该文件已用于上次教学，请重新录制一段短时记录并上传")
            _abandon(conn, row, "system", "本次教学重新上传，保留上次教学未完成的文件")


def abandon_pending(upload_uid: str, operator: str, reason: str) -> dict:
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("请填写放弃本次上传的原因")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _upload_row(conn, upload_uid)
        _abandon(conn, row, operator, reason)
        return {"ok": True, **_public_upload(_upload_row(conn, upload_uid))}


def _write_qc(conn, row, summary, *, key: str, uploaded_at: str, verified_at: str):
    conn.execute(
        """UPDATE lighting_files SET parser_version=:parser_version,
               records_expected=:records_expected,records_total=:records_total,records_valid=:records_valid,
               records_saturated=:records_saturated,valid_pct=:valid_pct,quality=:quality,
               photopic_mean=:photopic_mean,photopic_median=:photopic_median,photopic_max=:photopic_max,
               melanopic_mean=:melanopic_mean,melanopic_median=:melanopic_median,melanopic_max=:melanopic_max,
               record_start=:record_start,record_end=:record_end,coverage_minutes=:coverage_minutes,
               parse_error=:parse_error,stored_path=:key,object_key=:key,upload_status='qc',
               uploaded_at_utc=:uploaded_at,verified_at_utc=:verified_at WHERE upload_uid=:uid""",
        {**summary, "parser_version": PARSER_VERSION, "key": key, "uid": row["upload_uid"],
         "uploaded_at": uploaded_at, "verified_at": verified_at},
    )
    if row["is_test"]:
        refresh_subject_ready(conn, row["participant_id"], now_iso())
    else:
        # Side table keeps hour-level research metadata out of participant
        # responses and operational SELECT * scans. Persist with the raw QC.
        conn.execute(
            """INSERT INTO lighting_hourly_qc(upload_uid,study_timezone,hours_json,
                                             median_interval_seconds,spectrum_bins,longest_gap_seconds)
               VALUES(?,?,?,?,?,?) ON CONFLICT(upload_uid) DO UPDATE SET
               study_timezone=excluded.study_timezone,hours_json=excluded.hours_json,
               median_interval_seconds=excluded.median_interval_seconds,
               spectrum_bins=excluded.spectrum_bins,longest_gap_seconds=excluded.longest_gap_seconds""",
            (row["upload_uid"], settings.study_timezone,
             json.dumps(summary.get("hourly_qc", []), separators=(",", ":")),
             summary.get("median_interval_seconds"), summary.get("spectrum_bins"), summary.get("longest_gap_seconds")),
        )
    return _upload_row(conn, row["upload_uid"])


def _cleanup(storage, key: str):
    try:
        storage.delete(key)
    except Exception:
        # Cleanup is best effort. A temporary object is safe to retain and a
        # failed delete must not make the client retry a committed upload.
        _logger.warning("Lighting temporary object cleanup failed for %s", key)


def _teaching_window(conn, participant_id):
    return tuple(conn.execute(
        """SELECT preparation_started_at_utc, light_test_since_utc, light_test_floor, pack_id
           FROM study_subjects WHERE participant_id=?""", (participant_id,),
    ).fetchone())


def _publish(storage, path, participant_id, day, filename, digest, uploaded_by, is_test, *,
             portal_token_id, stage=None, original=None, teaching_window=None):
    """Only server-owned keys can become canonical. Competing writers use distinct keys."""
    size = path.stat().st_size
    verified_at = now_iso()
    key = _new_key(participant_id, day, filename)
    head = storage.save(path, key)
    if head.size_bytes != size or (head.sha256 and head.sha256 != digest):
        _cleanup(storage, key)
        raise RuntimeError("Lighting stored object does not match upload")
    try:
        summary = _parse_qc(filename, path, day, is_test=is_test)
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            _guard_assignment(conn, participant_id, day, is_test, portal_token_id,
                              resuming=bool(original and original["upload_status"] == "abandoned"))
            if teaching_window is not None and _teaching_window(conn, participant_id) != teaching_window:
                raise ValueError("测试期间已换机或重新准备，请使用当前设备短测原件")
            current = _existing_upload(conn, participant_id, day, digest, is_test)
            if current and current["upload_status"] == "qc":
                result = _public_upload(current, duplicate=True)
            else:
                # Check the reservation under the write lock after all network IO.
                if stage is not None:
                    if not current or current["upload_status"] != "uploaded" or current["object_key"] != stage["object_key"]:
                        raise ValueError("Lighting 上传已切换到新的重试，请重新选择文件")
                    if _earlier_teaching(conn, current):
                        raise ValueError("准备阶段已变化，请在本次教学任务中重新选择文件")
                elif current:
                    if (not original or original["object_key"] != current["object_key"]
                            or (current["upload_status"] == "abandoned" and original["upload_status"] != "abandoned")):
                        raise ValueError("Lighting 上传状态已变更，请重新选择文件")
                    # A server-side retry can finish a phone upload that stopped
                    # between prepare and PUT, using the same logical upload UID.
                    _audit_stage(conn, current, "server_retry")
                    conn.execute(
                        """UPDATE lighting_files SET uploaded_by=?,original_filename=?,file_size_bytes=?,
                           prepared_at_utc=CASE WHEN is_test=1 AND upload_status='abandoned' THEN ? ELSE prepared_at_utc END
                           WHERE upload_uid=?""", (uploaded_by, filename, size, verified_at, current["upload_uid"]),
                    )
                if current is None:
                    current = _reserve(conn, participant_id, day, filename, size, digest, is_test, storage.backend,
                                       uploaded_by, prepared_at=verified_at)
                if current["storage_backend"] != storage.backend:
                    raise ValueError("Lighting storage backend does not match current environment")
                received_at = current["uploaded_at_utc"] if current["upload_status"] == "uploaded" else ""
                row = _write_qc(conn, current, summary, key=key, uploaded_at=received_at or verified_at, verified_at=verified_at)
                result = _public_upload(row)
    except Exception:
        _cleanup(storage, key)
        raise
    if result["duplicate"]:
        _cleanup(storage, key)
    elif stage is not None and Path(stage["object_key"]).name.startswith("pending_"):
        _cleanup(storage, stage["object_key"])
    return result


def store_upload_path(participant_id: str, date_local: str, filename: str, source_path: Path, uploaded_by: str,
                      is_test: bool = False, *, portal_token_id: str | None = None) -> dict:
    source_path = Path(source_path)
    participant_id, date_local, filename, _ = _validate_upload(
        participant_id, date_local, filename, source_path.stat().st_size
    )
    digest = file_sha256(source_path)
    teaching_window = None
    with db() as conn:
        if is_test:
            conn.execute("BEGIN IMMEDIATE")
            _guard_assignment(conn, participant_id, date_local, True, portal_token_id)
            _new_teaching_attempt(conn, participant_id, digest)
            teaching_window = _teaching_window(conn, participant_id)
        existing = _existing_upload(conn, participant_id, date_local, digest, is_test)
    if existing and existing["upload_status"] == "qc":
        return _public_upload(existing, duplicate=True)
    return _publish(get_light_storage(), source_path, participant_id, date_local, filename, digest, uploaded_by,
                    is_test, portal_token_id=portal_token_id, original=existing, teaching_window=teaching_window)


def _replace_stage(conn, row, reason: str):
    _audit_stage(conn, row, reason)
    key = _new_key(row["participant_id"], row["date_local"], row["original_filename"], staging=True)
    conn.execute(
        """UPDATE lighting_files SET object_key=?,stored_path=?,upload_status='pending',uploaded_at_utc='',
           prepared_at_utc=CASE WHEN is_test=1 AND upload_status='abandoned' THEN ? ELSE prepared_at_utc END
           WHERE upload_uid=? AND object_key=? AND upload_status=?""",
        (key, key, now_iso(), row["upload_uid"], row["object_key"], row["upload_status"]),
    )


def _check_stage(storage, row, portal_token_id):
    """Observe OSS outside SQLite, then apply only to the revision we observed."""
    if row["storage_backend"] != storage.backend:
        raise ValueError("Lighting storage backend does not match current environment")
    uid, key = row["upload_uid"], row["object_key"]
    try:
        head = storage.head(key) if storage.exists(key) else None
    except Exception:
        with db() as conn:
            latest = _guard_stage(conn, row, portal_token_id)
        if latest["upload_status"] == "qc":
            return latest
        raise
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        latest = _guard_stage(conn, row, portal_token_id)
        if latest["upload_status"] != row["upload_status"]:
            return latest
        if head is not None and head.size_bytes == row["file_size_bytes"] and head.sha256 == row["sha256"]:
            # Metadata is only a hint that the PUT finished. Downloaded SHA256
            # must still match before assigning a canonical key.
            conn.execute(
                """UPDATE lighting_files SET upload_status='uploaded',uploaded_at_utc=?
                   WHERE upload_uid=? AND object_key=? AND upload_status='pending'""",
                (getattr(head, "modified_at_utc", "") or now_iso(), uid, key),
            )
        elif head is not None or row["upload_status"] == "uploaded":
            _replace_stage(conn, row, "metadata_mismatch" if head else "missing_object")
        return _upload_row(conn, uid)


def prepare_direct_upload(participant_id: str, date_local: str, filename: str, size_bytes: int, sha256: str,
                          is_test: bool = False, *, portal_token_id: str | None = None) -> dict:
    if settings.light_storage_backend != "oss":
        raise ValueError("Direct upload is available only with OSS storage")
    size_bytes = int(size_bytes)
    participant_id, date_local, filename, _ = _validate_upload(participant_id, date_local, filename, size_bytes)
    digest = str(sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Lighting SHA256 is invalid")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if is_test:
            _new_teaching_attempt(conn, participant_id, digest)
        row = _existing_upload(conn, participant_id, date_local, digest, is_test)
        _guard_assignment(conn, participant_id, date_local, is_test, portal_token_id,
                          resuming=bool(row and row["upload_status"] == "abandoned"))
        if row is None:
            row = _reserve(conn, participant_id, date_local, filename, size_bytes, digest, is_test, "oss", "participant_portal")
        elif row["file_size_bytes"] != size_bytes:
            raise ValueError("文件大小与原始登记不符，请核对文件")
        elif row["upload_status"] == "abandoned":
            # The previous signed URL may still work. Never reuse its destination.
            _replace_stage(conn, row, "explicit_retry")
            row = _upload_row(conn, row["upload_uid"])
    storage = None
    if row["upload_status"] != "qc":
        storage = get_light_storage()
        row = _check_stage(storage, row, portal_token_id)
    result = {**_public_upload(row, duplicate=row["upload_status"] == "qc"), "direct": True}
    if row["upload_status"] == "pending":
        signed = storage.presign_put(row["object_key"], row["sha256"], settings.oss_upload_url_seconds)
        result.update(upload_url=signed["url"], upload_headers=signed["headers"], expires_seconds=settings.oss_upload_url_seconds)
    return result


def complete_direct_upload(participant_id: str, upload_uid: str, *, portal_token_id: str | None = None) -> dict:
    with db() as conn:
        row = _upload_row(conn, upload_uid)
        if row["participant_id"] != participant_id or row["storage_backend"] != "oss":
            raise ValueError("Lighting upload not found")
        if row["upload_status"] == "qc" and _earlier_teaching(conn, row):
            raise ValueError("该文件已用于上次教学，请重新录制一段短时记录并上传")
    if row["upload_status"] == "abandoned":
        raise ValueError("这次上传已放弃，请重新选择原文件上传")
    if row["upload_status"] != "qc":
        storage = get_light_storage()
        row = _check_stage(storage, row, portal_token_id)
    if row["upload_status"] == "qc":
        return _public_upload(row, duplicate=True)
    if row["upload_status"] != "uploaded":
        raise ValueError("Lighting 上传未完成或文件不匹配，请重新选择原文件上传")
    try:
        path = storage.download_to_temp(row["object_key"])
    except Exception:
        with db() as conn:
            latest = _guard_stage(conn, row, portal_token_id)
        if latest["upload_status"] == "qc":
            return _public_upload(latest, duplicate=True)
        raise
    try:
        if path.stat().st_size != row["file_size_bytes"] or file_sha256(path) != row["sha256"]:
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                latest = _guard_stage(conn, row, portal_token_id)
                if latest["upload_status"] == "qc":
                    return _public_upload(latest, duplicate=True)
                if latest["object_key"] == row["object_key"]:
                    _replace_stage(conn, row, "checksum_mismatch")
            raise ValueError("Lighting 文件校验失败，请重新选择原文件上传")
        return _publish(storage, path, participant_id, row["date_local"], row["original_filename"],
                        row["sha256"], row["uploaded_by"], bool(row["is_test"]),
                        portal_token_id=portal_token_id, stage=row)
    finally:
        path.unlink(missing_ok=True)


def rerun_qc(upload_uid: str) -> dict:
    with db() as conn:
        row = _upload_row(conn, upload_uid)
    if row["upload_status"] != "qc":
        return complete_direct_upload(row["participant_id"], upload_uid)
    storage = get_light_storage()
    if row["storage_backend"] != storage.backend:
        raise ValueError("Lighting storage backend does not match current environment")
    qc_path = storage.download_to_temp(row["object_key"])
    try:
        if qc_path.stat().st_size != row["file_size_bytes"] or file_sha256(qc_path) != row["sha256"]:
            raise ValueError("Lighting canonical raw size or SHA256 does not match its registration")
        summary = _parse_qc(row["original_filename"], qc_path, row["date_local"], is_test=bool(row["is_test"]))
    finally:
        qc_path.unlink(missing_ok=True)
    with db() as conn:
        updated = _write_qc(conn, row, summary, key=row["object_key"], uploaded_at=row["uploaded_at_utc"],
                            verified_at=row["verified_at_utc"] or now_iso())
    return _public_upload(updated)


def store_upload(participant_id: str, date_local: str, filename: str, raw: bytes, uploaded_by: str) -> dict:
    """Compatibility entry point for existing Python callers and tests."""
    suffix = Path(filename or "").suffix.lower()
    fd, name = tempfile.mkstemp(prefix="lehue-light-upload-", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        return store_upload_path(participant_id, date_local, filename, Path(name), uploaded_by)
    finally:
        Path(name).unlink(missing_ok=True)


def is_eligible(row: dict) -> bool:
    return (not row.get("is_test") and row.get("upload_status", "qc") == "qc"
            and not filename_conflicts(row)
            and row.get("quality") == "valid" and not row.get("parse_error")
            and (row.get("coverage_minutes") is None or row["coverage_minutes"] >= SHORT_COVERAGE_MINUTES))


def filename_conflicts(row: dict) -> bool:
    try:
        validate_filename_assignment(row.get("original_filename", ""), row["participant_id"], row["date_local"])
    except ValueError:
        return True
    return False


def quality_rank(row: dict) -> tuple:
    return (
        0 if is_eligible(row) else 1,
        1 if row.get("parse_error") == CONTENT_DATE_WARNING or filename_conflicts(row) else 0,
        0 if row.get("upload_status", "qc") == "qc" else 1,
        {"valid": 0, "insufficient": 1, "unreadable": 2}.get(row.get("quality"), 9),
        -float(row.get("valid_pct") or 0),
        -int(row.get("id") or 0),
    )


def best_for_date(participant_id: str, date_local: str) -> dict | None:
    with db() as conn:
        rows = [dict(row) for row in conn.execute(
            """SELECT * FROM lighting_files WHERE participant_id=? AND date_local=?
               AND is_test=0 AND upload_status<>'abandoned'""", (participant_id, date_local),
        )]
    return min(rows, key=quality_rank) if rows else None


def portal_light_state(participant_id: str, date_local: str) -> dict:
    row = best_for_date(participant_id, date_local)
    if not row:
        return {"status": "missing", "uploaded": False, "quality": None, "valid_pct": None, "filename": None}
    upload_status = row.get("upload_status", "qc")
    if upload_status != "qc":
        return {
            "status": upload_status,
            "uploaded": upload_status == "uploaded",
            "quality": None,
            "valid_pct": None,
            "filename": row["original_filename"],
            "uploaded_at_utc": row["uploaded_at_utc"],
            "message": "等待上传完成" if upload_status == "pending" else "等待 QC",
        }
    eligible = is_eligible(row)
    review = not eligible and (row["quality"] == "valid" or row["parse_error"] == CONTENT_DATE_WARNING)
    return {
        "status": "done" if eligible else "needs_review" if review else row["quality"],
        "uploaded": True,
        "quality": "needs_review" if review else row["quality"],
        "valid_pct": row["valid_pct"],
        "records_valid": row["records_valid"],
        "records_expected": row["records_expected"],
        "filename": row["original_filename"],
        "uploaded_at_utc": row["uploaded_at_utc"],
        "message": "文件名归属冲突，请重新选择正确原始文件" if filename_conflicts(row) else row["parse_error"],
        "coverage_minutes": row.get("coverage_minutes"),
        "record_start": row.get("record_start", ""),
        "record_end": row.get("record_end", ""),
    }


def list_uploads(participant_id: str = "", date_local: str = "") -> list[dict]:
    clauses: list[str] = []
    params: list[str] = []
    if participant_id:
        clauses.append("participant_id=?")
        params.append(participant_id)
    if date_local:
        clauses.append("date_local=?")
        params.append(date_local)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with db() as conn:
        rows = conn.execute(
            f"""SELECT * FROM lighting_files {where}
                ORDER BY (upload_status IN ('pending','uploaded')) DESC,
                         date_local DESC,participant_id,uploaded_at_utc DESC,id DESC LIMIT 1000""", params,
        )
        return [_public_upload(row) for row in rows]


def export_hourly_qc() -> tuple[bytes, int]:
    """One file per attempt in the manifest. Never pool overlapping uploads."""
    archive = io.BytesIO()
    file_count = 0
    common = ("participant_id", "date_local", "upload_uid")
    fields = ("hour", "clock_date", "clock_hour", "observed_bins", "missing_bins", "valid_bins",
              "spectrum_bins", "saturated_bins", "longest_spectrum_gap_seconds")
    manifest = io.StringIO(newline="")
    inventory = csv.writer(manifest)
    inventory.writerow(common + ("study_timezone", "parser_version", "quality", "eligible", "preferred",
                                 "hourly_status", "rows"))
    visible = """
        SELECT f.participant_id, f.date_local, f.upload_uid, f.id, f.parser_version, f.upload_status,
               f.quality, f.valid_pct, f.parse_error, f.coverage_minutes, f.original_filename,
               q.study_timezone, q.hours_json
        FROM lighting_files f JOIN study_subjects s ON s.participant_id=f.participant_id
        LEFT JOIN lighting_hourly_qc q ON q.upload_uid=f.upload_uid
        WHERE s.status IN ('running','completed') AND f.is_test=0 AND f.upload_status='qc'
              AND f.date_local BETWEEN COALESCE(NULLIF(s.start_date,''),s.expected_start)
                                  AND COALESCE(NULLIF(s.final_end,''),NULLIF(s.end_date,''),s.expected_end)
        ORDER BY f.participant_id, f.date_local, f.id"""
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        with bundle.open("lighting_hours.csv", "w") as raw, io.TextIOWrapper(
            raw, encoding="utf-8-sig", newline=""
        ) as output, db() as conn:
            writer = csv.writer(output)
            writer.writerow(common + fields)
            items = (dict(row) for row in conn.execute(visible))
            for _, group in groupby(items, key=lambda r: (r["participant_id"], r["date_local"])):
                files = list(group)
                preferred = min(files, key=quality_rank)
                for row in files:
                    file_count += 1
                    key = [row[k] for k in common]
                    if key[0].lstrip().startswith(("=", "+", "-", "@")):
                        key[0] = "'" + key[0]
                    hours = json.loads(row["hours_json"] or "[]")
                    status = "available" if hours else ("legacy" if row["hours_json"] is None else "unavailable")
                    inventory.writerow(key + [row["study_timezone"], row["parser_version"], row["quality"],
                                               int(is_eligible(row)), int(row is preferred), status, len(hours)])
                    for h in hours:
                        writer.writerow(key + [h[k] for k in fields])
        bundle.writestr("lighting_files.csv", manifest.getvalue().encode("utf-8-sig"))
    return archive.getvalue(), file_count


# Compatibility for older scripts. New callers use acquisition_qc directly.
def daily_qc_rows() -> list[dict]:
    from app.modules.acquisition_qc.service import daily_qc_rows as compute
    return compute()


def run_daily_qc(operator: str) -> dict:
    from app.modules.acquisition_qc.service import run_daily_qc as run
    return run(operator)
