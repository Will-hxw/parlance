"""FastAPI main application entrypoint, lifecycle hooks, and single-port frontend hosting."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import routes_advisor, routes_context, routes_meetings, routes_settings, ws
from app.config import FRONTEND_DIST_DIR, ensure_data_dirs
from app.deps import get_container
from app.logging_bus import log_bus, setup_logging


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    ensure_data_dirs()
    c = get_container()
    recovered = c.repo.recover_orphaned_recordings()
    if recovered:
        log_bus.emit("WARNING", "system", f"检测到 {recovered} 场未正常结束的录音会话，已安全切换为暂停状态")
    c.session_mgr.refiner.start()
    resumed = await c.session_mgr.refiner.resume_pending_from_db()
    if resumed:
        log_bus.emit("INFO", "system", f"已自动续译 {resumed} 条上次中断遗留的待精译发言")
    log_bus.emit("INFO", "system", "Parlance 后端服务已启动，本地 SQLite WAL 与精译队列就绪")
    yield
    await c.session_mgr.shutdown()
    c.db.close()


def create_app() -> FastAPI:
    app = FastAPI(title="会议 AI — 个人双语实时翻译与会议参谋系统", version="1.0.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(routes_meetings.router)
    app.include_router(routes_context.router)
    app.include_router(routes_advisor.router)
    app.include_router(routes_settings.router)
    app.include_router(ws.router)

    @app.get("/api/health")
    def health():
        return {"ok": True, "service": "meeting-ai-backend"}

    # Serve built React frontend from single local port when dist exists
    if FRONTEND_DIST_DIR.exists() and (FRONTEND_DIST_DIR / "index.html").exists():
        assets_dir = FRONTEND_DIST_DIR / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        dist_root = FRONTEND_DIST_DIR.resolve()

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str):
            candidate = (dist_root / full_path).resolve()
            if full_path and candidate.is_relative_to(dist_root) and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist_root / "index.html")

    return app


app = create_app()
