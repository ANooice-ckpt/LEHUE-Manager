from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.core.db import db, init_db
from app.core.identity_db import init_identity_db
from app.core.operations import monitored
from app.modules.gps import service as gps_service
from app.modules.acquisition_qc import service as acquisition_qc
from app.core.test_seed import install_test_seed_if_empty
from app.modules.gps.router import router as gps_router
from app.modules.admin.router import router as admin_router
from app.modules.acquisition_qc.router import router as qc_router
from app.modules.admin.skip_preparation import router as skip_preparation_router
from app.modules.participant.router import router as participant_router


WEB_ROOT = Path(__file__).resolve().parent / "web"
ADMIN_SCRIPTS = json.loads((WEB_ROOT / "admin_scripts.json").read_text(encoding="utf-8"))


async def _schedule(job, interval, action, *args, immediate=False):
    while True:
        if not immediate:
            await asyncio.sleep(interval)
        immediate = False
        try:
            await asyncio.to_thread(monitored, job, action, *args)
        except Exception:
            # monitored records the failure. Continue at the normal interval.
            continue


@asynccontextmanager
async def lifespan(app: FastAPI):
    if (settings.data_dir / ".restore-in-progress").exists():
        raise RuntimeError("Interrupted restore detected. Review rollback and repeat offline restore before startup.")
    install_test_seed_if_empty()
    init_db()
    init_identity_db()
    tasks = [asyncio.create_task(_schedule("gps_archive", 60, gps_service.reconcile_archives, immediate=True))]
    if settings.daily_qc_interval_seconds > 0:
        tasks.append(asyncio.create_task(_schedule("daily_qc", settings.daily_qc_interval_seconds,
                                                  acquisition_qc.run_daily_qc, "system:scheduler")))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(
    title=f"{settings.project_name} Server [{settings.runtime_env.upper()}]",
    version=settings.app_version,
    docs_url="/docs" if settings.enable_docs else None,
    redoc_url=None,
    lifespan=lifespan,
)
app.mount("/brand", StaticFiles(directory=WEB_ROOT / "brand"), name="brand")


@app.get("/admin/app.js")
def admin_js_bundle():
    """Serve one ordered bundle so admin pages need no frontend build step."""
    content = "\n;\n".join((WEB_ROOT / name).read_text(encoding="utf-8") for name in ADMIN_SCRIPTS)
    return Response(content=content, media_type="application/javascript", headers={"Cache-Control": "no-store"})


app.include_router(gps_router)
app.include_router(admin_router)
app.include_router(qc_router)
app.include_router(skip_preparation_router)
app.include_router(participant_router)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if (
        request.url.path.startswith("/admin")
        or request.url.path.startswith("/api/v1/web")
        or request.url.path.startswith("/p/")
        or request.url.path.startswith("/api/v1/portal/")
    ):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def root():
    return FileResponse(WEB_ROOT / "public.html", media_type="text/html")


@app.get("/public.css")
def public_css():
    return FileResponse(WEB_ROOT / "public.css", media_type="text/css")


@app.get("/health")
def health():
    try:
        with db() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "ok"}
    except sqlite3.Error:
        return JSONResponse(status_code=503, content={"status": "error"})
