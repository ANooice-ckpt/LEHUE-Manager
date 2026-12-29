from __future__ import annotations

import json
import secrets
import shutil
import sqlite3
from pathlib import Path

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, Response as FastAPIResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from app.core import web_security
from app.core.config import settings
from app.modules.light import service as light_service
from app.core.web_security import (
    authenticate_admin,
    delete_session,
    new_session,
    require_operator,
    require_operator_write,
    require_pi,
    require_pi_write,
)
from . import activity, service, recruitment, workbench, followups
from .backup import create_system_backup
from app.core.owntracks import config_bytes, config_filename

router = APIRouter()
router.include_router(recruitment.router)
router.include_router(workbench.router)
router.include_router(followups.router)
WEB_ROOT = Path(__file__).resolve().parents[2] / "web"
INDEX = WEB_ROOT / "index.html"
ADMIN_STYLES = json.loads((WEB_ROOT / "admin_styles.json").read_text(encoding="utf-8"))
LEAFLET_ROOT = WEB_ROOT / "vendor" / "leaflet-1.9.4"


def _is_local_request(request: Request) -> bool:
    return (request.url.hostname or "").lower() in {"localhost", "127.0.0.1", "::1"}


def _set_session_cookie(response: Response, sid: str) -> None:
    response.set_cookie(
        "lehue_session",
        sid,
        httponly=True,
        secure=(settings.domain not in {"localhost", "127.0.0.1"}),
        samesite="strict",
        max_age=43200,
        path="/",
    )


@router.get("/admin", response_class=HTMLResponse)
def admin_page():
    return FileResponse(INDEX)


@router.get("/admin/style.css")
def admin_css():
    css = "\n".join((WEB_ROOT / name).read_text(encoding="utf-8") for name in ADMIN_STYLES)
    return Response(content=css, media_type="text/css")


@router.get("/admin/vendor/leaflet.css")
def leaflet_css():
    return FileResponse(LEAFLET_ROOT / "leaflet.css", media_type="text/css")


@router.get("/admin/vendor/leaflet.js")
def leaflet_js():
    return FileResponse(LEAFLET_ROOT / "leaflet.js", media_type="application/javascript")


@router.get("/api/v1/web/setup-status")
def setup_status(request: Request):
    return web_security.setup_status(local_request=_is_local_request(request))


@router.post("/api/v1/web/setup")
async def first_setup(request: Request, response: Response):
    data = await request.json()
    try:
        row = web_security.bootstrap_first_pi(
            str(data.get("username") or ""),
            str(data.get("password") or ""),
            str(data.get("display_name") or ""),
            str(data.get("setup_token") or ""),
            local_request=_is_local_request(request),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    sid, csrf = new_session(row["username"])
    _set_session_cookie(response, sid)
    service.audit(row["username"], "system.bootstrap", "admin_user", row["username"])
    return {
        "ok": True,
        "csrf_token": csrf,
        "user": {"username": row["username"], "display_name": row["display_name"], "role": row["role"]},
    }


@router.post("/api/v1/web/login")
async def login(request: Request, response: Response):
    data = await request.json()
    row = authenticate_admin(str(data.get("username") or ""), str(data.get("password") or ""))
    if not row:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    sid, csrf = new_session(row["username"])
    _set_session_cookie(response, sid)
    return {"ok": True, "csrf_token": csrf, "user": {"username":row["username"],"display_name":row["display_name"],"role":row["role"]}}


@router.post("/api/v1/web/logout")
def logout(response: Response, operator=Depends(require_operator), lehue_session: str | None = Cookie(default=None)):
    delete_session(lehue_session)
    response.delete_cookie("lehue_session", path="/")
    return {"ok": True}


@router.get("/api/v1/web/me")
def me(operator=Depends(require_operator)):
    return {
        "username": operator.username, "display_name": operator.display_name, "role": operator.role,
        "csrf_token": operator.csrf_token, "study_timezone": settings.study_timezone,
        "date_local": service.local_today(),
        "local_demo": settings.runtime_env == "test" and (settings.data_dir.parent / ".lehue-local-demo").is_file(),
    }


@router.get("/api/v1/web/deployment-check")
def deployment_check(operator=Depends(require_pi)):
    """Keep deployment metadata out of the public liveness endpoint."""
    return {"runtime_environment": settings.runtime_env, "light_storage_backend": settings.light_storage_backend}


@router.get("/api/v1/web/users")
def users(operator=Depends(require_pi)):
    return web_security.list_admin_users()


@router.post("/api/v1/web/users")
async def create_user(request: Request, operator=Depends(require_pi_write)):
    data = await request.json()
    password = str(data.get("password") or "") or secrets.token_urlsafe(18)
    try:
        web_security.create_admin_user(
            str(data.get("username") or ""),
            password,
            str(data.get("role") or "ra"),
            str(data.get("display_name") or ""),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    username = str(data.get("username") or "").strip().lower()
    service.audit(operator.username, "admin_user.create", "admin_user", username, {"role": str(data.get("role") or "ra")})
    return {"ok": True, "username": username, "password": password}


@router.post("/api/v1/web/users/{username}/active")
async def user_active(username: str, request: Request, operator=Depends(require_pi_write)):
    data = await request.json()
    try:
        web_security.set_admin_active(username, bool(data.get("is_active")), operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    service.audit(operator.username, "admin_user.active", "admin_user", username, {"is_active": bool(data.get("is_active"))})
    return {"ok": True}


@router.post("/api/v1/web/users/{username}/reset-password")
async def reset_password(username: str, request: Request, operator=Depends(require_pi_write)):
    data = await request.json()
    password = str(data.get("password") or "") or secrets.token_urlsafe(18)
    try:
        web_security.reset_admin_password(username, password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    service.audit(operator.username, "admin_user.password_reset", "admin_user", username)
    return {"ok": True, "username": username.strip().lower(), "password": password, "session_invalidated": True}


@router.get("/api/v1/web/backup")
def download_backup(operator=Depends(require_pi)):
    try:
        zip_path, temp_dir = create_system_backup()
    except ValueError as exc:
        raise HTTPException(
            status_code=409, detail="备份未通过一致性检查。请核对 GPS 待归档、归档文件、两库绑定和凭据后重试。"
        ) from exc
    service.audit(operator.username, "system.backup.download")
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=Path(zip_path).name,
        background=BackgroundTask(shutil.rmtree, temp_dir, True),
    )


@router.post("/api/v1/web/state-bundle/restore")
async def upload_and_restore_state_bundle(request: Request, operator=Depends(require_pi_write)):
    raise HTTPException(
        status_code=409,
        detail="在线恢复已禁用，避免覆盖同时到达的数据。请在服务器使用 scripts/server_snapshot.sh <test|prod> restore <filename.zip>；脚本会先停止 API，保留 rollback 后恢复。",
    )


@router.get("/api/v1/web/dashboard")
def dashboard(operator=Depends(require_operator)):
    return service.dashboard()


@router.get("/api/v1/web/candidates")
def candidates(operator=Depends(require_operator)):
    return service.list_candidates()


@router.post("/api/v1/web/candidates")
async def create_candidate(request: Request, operator=Depends(require_operator_write)):
    return {"candidate_uid": service.add_candidate(await request.json(), operator.username)}


@router.put("/api/v1/web/candidates/{candidate_uid}")
async def candidate_update(candidate_uid: str, request: Request, operator=Depends(require_operator_write)):
    try:
        service.update_candidate(candidate_uid, await request.json(), operator.username)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/candidates/{candidate_uid}/contact")
async def candidate_contact(candidate_uid: str, request: Request, operator=Depends(require_operator_write)):
    try:
        return service.add_candidate_contact(candidate_uid, await request.json(), operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/candidates/import-s0")
async def import_s0(request: Request, operator=Depends(require_operator_write)):
    try:
        return service.import_s0_file(await request.json(), operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/candidates/{candidate_uid}/promote")
async def promote(candidate_uid: str, request: Request, operator=Depends(require_operator_write)):
    try:
        return {"participant_id": service.promote_candidate(candidate_uid, await request.json(), operator.username)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/v1/web/subjects")
def subjects(operator=Depends(require_operator)):
    return service.list_subjects()


@router.get("/api/v1/web/subjects/{participant_id}/gps-track")
def subject_gps_track(participant_id: str, hours: int = 12, operator=Depends(require_operator)):
    try:
        return service.gps_track(participant_id, hours)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/v1/web/subjects/{participant_id}/activity-diaries")
def subject_activity_diaries(participant_id: str, operator=Depends(require_operator)):
    return activity.subject_diaries(participant_id)


@router.get("/api/v1/web/questionnaires/export")
def export_questionnaires(operator=Depends(require_pi)):
    data, count = service.questionnaire_export()
    service.audit(operator.username, "questionnaire.export", detail={"response_count": count})
    return Response(data, media_type="application/x-ndjson",
                    headers={"Content-Disposition": 'attachment; filename="questionnaires.jsonl"',
                             "Cache-Control": "no-store"})


@router.get("/api/v1/web/activity-diaries/export")
def export_activity_diaries(operator=Depends(require_pi)):
    archive, days = activity.export_diaries()
    service.audit(operator.username, "activity_diary.export", detail={"diary_count": days})
    return Response(
        archive, media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="activity-diaries.zip"'},
    )


@router.post("/api/v1/web/subjects/{participant_id}")
async def subject_update(participant_id: str, request: Request, operator=Depends(require_operator_write)):
    try:
        service.update_subject(participant_id, await request.json(), operator.username)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

@router.post("/api/v1/web/subjects/{participant_id}/gps-credential")
def gps_credential(participant_id: str, operator=Depends(require_operator_write)):
    try:
        return {"participant_id":participant_id,"password":service.create_or_rotate_gps_credential(participant_id, operator.username)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    except (sqlite3.Error, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=f"GPS credential generation failed: {exc}")


@router.post("/api/v1/web/subjects/{participant_id}/portal")
def participant_portal(participant_id: str, operator=Depends(require_operator_write)):
    try:
        return {"participant_id": participant_id, "path": service.create_portal_link(participant_id, operator.username)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except (sqlite3.Error, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=f"Participant portal generation failed: {exc}")


@router.post("/api/v1/web/subjects/{participant_id}/start")
async def start_subject(participant_id: str, request: Request, operator=Depends(require_operator_write)):
    try:
        return service.start_subject(
            participant_id, await request.json(), operator.username, str(request.base_url).rstrip("/")
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/subjects/{participant_id}/prepare")
async def prepare_subject(participant_id: str, request: Request, operator=Depends(require_operator_write)):
    try:
        return await run_in_threadpool(service.prepare_subject,
            participant_id, await request.json(), operator.username, str(request.base_url).rstrip("/")
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/subjects/{participant_id}/cancel-preparation")
async def cancel_preparation(participant_id: str, request: Request, operator=Depends(require_operator_write)):
    try:
        return service.cancel_preparation(participant_id, await request.json(), operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/v1/web/devices")
def devices(operator=Depends(require_operator)):
    return service.list_devices()


@router.get("/api/v1/web/device-assignments")
def device_assignments(participant_id: str = "", operator=Depends(require_operator)):
    return service.list_device_assignments(participant_id)


@router.post("/api/v1/web/devices")
async def device_upsert(request: Request, operator=Depends(require_operator_write)):
    try:
        return {"pack_id":service.upsert_device(await request.json(), operator.username)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/devices/{pack_id}/flow")
async def device_flow(pack_id: str, request: Request, operator=Depends(require_operator_write)):
    try:
        changes = await request.json()
        return service.update_device_flow(pack_id, str(changes.get("action") or ""), operator.username, changes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/subjects/{participant_id}/replace-device")
async def replace_device(participant_id: str, request: Request, operator=Depends(require_operator_write)):
    try:
        return service.replace_subject_device(participant_id, await request.json(), operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/v1/web/incidents")
def incidents(operator=Depends(require_operator)):
    return service.list_incidents()


@router.get("/api/v1/web/lighting")
def lighting_uploads(participant_id: str = "", date_local: str = "", operator=Depends(require_operator)):
    return service.list_lighting_uploads(participant_id, date_local)


@router.get("/api/v1/web/lighting/hourly-export")
def export_lighting_hourly(operator=Depends(require_pi)):
    archive, files = light_service.export_hourly_qc()
    service.audit(operator.username, "lighting.hourly_export", detail={"file_count": files})
    return Response(archive, media_type="application/zip", headers={
        "Content-Disposition": 'attachment; filename="lighting-hourly-qc.zip"',
    })


@router.post("/api/v1/web/lighting/upload")
async def lighting_upload(participant_id: str, date_local: str, filename: str, request: Request, operator=Depends(require_operator_write)):
    path = None
    try:
        path = await light_service.request_to_temp(request, filename)
        return await run_in_threadpool(service.upload_lighting_path, participant_id, date_local, filename, path, operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


@router.post("/api/v1/web/subjects/{participant_id}/end-exposure")
async def end_exposure(participant_id: str, request: Request, operator=Depends(require_operator_write)):
    try:
        return service.end_exposure(participant_id, await request.json(), operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/subjects/{participant_id}/terminate")
async def terminate_subject(participant_id: str, request: Request, operator=Depends(require_operator_write)):
    try:
        return service.end_exposure(participant_id, await request.json(), operator.username, early=True)
    except service.closeout.LaterRecords as exc:
        raise HTTPException(status_code=409, detail={"code":"later_records","message":str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/subjects/{participant_id}/withdraw")
def withdraw_subject(participant_id: str, data: dict, operator=Depends(require_operator_write)):
    try:
        return service.withdraw_subject(participant_id, data, operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/subjects/{participant_id}/complete")
async def complete_subject(participant_id: str, request: Request, operator=Depends(require_operator_write)):
    try:
        return service.complete_subject(participant_id, await request.json(), operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/lighting/{upload_uid}/qc")
def lighting_rerun_qc(upload_uid: str, operator=Depends(require_operator_write)):
    try:
        return service.rerun_lighting_qc(upload_uid, operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/lighting/{upload_uid}/abandon")
async def abandon_lighting(upload_uid: str, request: Request, operator=Depends(require_operator_write)):
    data = await request.json()
    reason = data.get("reason") if isinstance(data, dict) else None
    if not isinstance(reason, str) or not reason.strip():
        raise HTTPException(status_code=400, detail="请填写不再继续此项上传的原因")
    try:
        await run_in_threadpool(light_service.abandon_pending, upload_uid, operator.username, reason.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True}


@router.get("/api/v1/web/subjects/{participant_id}/credentials")
def participant_credentials(participant_id: str, operator=Depends(require_operator)):
    try:
        return service.reveal_credentials(participant_id, operator.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/v1/web/subjects/{participant_id}/onboarding")
def participant_onboarding(participant_id: str, request: Request, operator=Depends(require_operator)):
    try:
        return service.onboarding_card(
            participant_id, operator.username, str(request.base_url).rstrip("/")
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/v1/web/subjects/{participant_id}/owntracks/{platform}")
def participant_owntracks_config(participant_id: str, platform: str, operator=Depends(require_operator)):
    try:
        config = service.owntracks_config(participant_id, platform, operator.username)
        return FastAPIResponse(
            content=config_bytes(participant_id, config["password"], platform),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{config_filename(participant_id, platform)}"'},
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/v1/web/daily-qc")
def daily_qc(operator=Depends(require_operator)):
    return service.daily_qc(False)


@router.get("/api/v1/web/subjects/{participant_id}/contact-link")
def participant_contact_link(participant_id: str, date_local: str = "", operator=Depends(require_operator)):
    return {"portal_url": service.contact_link(participant_id, operator.username, date_local)}


@router.post("/api/v1/web/daily-qc/run")
def daily_qc_run(operator=Depends(require_operator_write)):
    return service.daily_qc(True, operator.username)


@router.post("/api/v1/web/incidents")
def incident_add(data: dict, operator=Depends(require_operator_write)):
    try:
        return {"incident_uid": service.add_incident(data, operator.username)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/incidents/group-status")
def incident_group_status(data: dict, operator=Depends(require_operator_write)):
    try:
        service.update_incident_group(data.get("incident_uids"), str(data.get("status") or ""), operator.username)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/web/incidents/{incident_uid}/status")
async def incident_status(incident_uid: str, request: Request, operator=Depends(require_operator_write)):
    try:
        service.update_incident_status(incident_uid, str((await request.json()).get("status") or ""), operator.username)
        return {"ok":True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
# End of operational Admin routes.
