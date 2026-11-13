from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import AppMode, get_settings
from app.db import get_db
from app.routers import admin, api, kuchyna, live, pult
from app.templating import templates


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="UV Pizzeria", debug=settings.debug)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    app.include_router(api.router)
    if settings.app_mode == AppMode.local:
        app.include_router(admin.router)
        app.include_router(pult.router)
        app.include_router(kuchyna.router)
        app.include_router(live.router)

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
