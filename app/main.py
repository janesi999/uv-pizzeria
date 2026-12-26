import asyncio
import contextlib
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import AppMode, Settings, get_settings
from app import db_check, web_auth
from app.db import SessionLocal, engine, get_db
from app.ratelimit import RateLimiter
from app.routers import admin, admin_customers, admin_users, api, auth, cas, cloud, kuchyna, live, pult, pwa, rozvoz, vyuctovanie
from app.services import retention, sync
from app.templating import templates


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = []
        if settings.app_mode == AppMode.local and settings.cloud_url and settings.sync_token:
            client = sync.CloudClient(settings.cloud_url, settings.sync_token)
            tasks.append(asyncio.create_task(sync.run(SessionLocal, client, settings.sync_wait_s)))
        elif settings.app_mode == AppMode.local and settings.cloud_url:
            logging.getLogger("uvicorn.error").warning("CLOUD_URL je nastavené, ale chýba SYNC_TOKEN – bez cloudu.")
        if settings.app_mode == AppMode.local and settings.retention_task:
            tasks.append(asyncio.create_task(retention.run_forever(SessionLocal)))
        yield
        for task in tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="UV Pizzeria", debug=settings.debug, lifespan=lifespan)
    app.state.settings = settings
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    db_check.install(app)
    db_check.warn_if_outdated(engine)

    app.include_router(api.router)
    if settings.app_mode == AppMode.cloud:
        app.state.limits = {"order": RateLimiter(settings.order_rate_limit, 600), "read": RateLimiter(120, 60)}
        app.include_router(cloud.public)
        app.include_router(cloud.sync)
        origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
        if origins or settings.cors_origin_regex:
            app.add_middleware(CORSMiddleware, allow_origins=origins,
                               allow_origin_regex=settings.cors_origin_regex or None,
                               allow_methods=["GET", "POST"], allow_headers=["Content-Type"])
    if settings.app_mode == AppMode.local:
        if settings.secret_key in ("dev-insecure-key", "zmen-ma-na-nahodny-retazec") and not settings.debug:
            logging.getLogger("uvicorn.error").warning(
                "SECRET_KEY nie je nastavený – prihlásenie nie je bezpečné. Nastav ho v .env (README).")
        web_auth.install(app)
        app.include_router(auth.router)
        app.include_router(pwa.router)
        app.include_router(admin_users.router)  # pred admin.router – inak by ho zachytilo /admin/{slug}
        app.include_router(admin_customers.router)
        app.include_router(admin.router)
        app.include_router(pult.router)
        app.include_router(kuchyna.router)
        app.include_router(live.router)
        app.include_router(cas.router)
        app.include_router(rozvoz.router)
        app.include_router(vyuctovanie.router)

    def status(db: Session) -> dict:
        journal = db.execute(text("PRAGMA journal_mode")).scalar()
        try:
            revision = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
        except Exception:
            revision = None
        return {
            "status": "ok",
            "mode": settings.app_mode.value,
            "database": {"journal_mode": journal, "alembic_revision": revision},
        }

    @app.get("/health")
    def health(db: Session = Depends(get_db)) -> dict:
        return status(db)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, db: Session = Depends(get_db)):
        return templates.TemplateResponse(request, "index.html", {
            "info": status(db), "local": settings.app_mode == AppMode.local,
        })

    return app


app = create_app()
