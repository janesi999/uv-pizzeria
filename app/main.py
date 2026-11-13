from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="UV Pizzeria", debug=settings.debug)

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
        return TEMPLATES.TemplateResponse(request, "index.html", {"info": status(db)})

    return app


app = create_app()
