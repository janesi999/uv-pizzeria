"""Rýchle manuálne navýšenie odhadu (+10/+20/+30 min) – z pultu aj z kuchyne, bez adminu."""
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.services import sync, timing
from app.services.live import hub
from app.services import settings as settings_svc
from app.templating import templates
from app.web_auth import require

router = APIRouter(prefix="/cas", tags=["cas"], dependencies=[Depends(require("pult", "pekar", "admin"))])

BOOST_CHOICES = (0, 10, 20, 30, 45)


def _web_state(request: Request, db: Session) -> tuple[str, str]:
    """Stav webových objednávok pre personál: (trieda, text)."""
    cfg = request.app.state.settings
    if not (cfg.cloud_url and cfg.sync_token):
        return "off", "Web: bez cloudu"
    if not settings_svc.get(db, "prijimame_web_objednavky"):
        return "off", "Web: vypnutý"
    if sync.state.connected:
        return "ok", "Web: online"
    return "err", "Web: bez spojenia"


def _ctx(request: Request, db: Session, theme: str) -> dict:
    est = timing.estimate(db, "osobny_odber", 0, 1)
    web_cls, web_text = _web_state(request, db)
    return {"boost": settings_svc.get(db, "manualne_navysenie_min"), "choices": BOOST_CHOICES,
            "est": est, "theme": theme, "web_cls": web_cls, "web_text": web_text,
            "web_error": sync.state.last_error}


@router.get("/navysenie", response_class=HTMLResponse)
def boost_widget(request: Request, theme: str = "pult", db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "_navysenie.html", _ctx(request, db, theme))


@router.post("/navysenie", response_class=HTMLResponse)
def boost_set(request: Request, minutes: int = Form(...), theme: str = Form("pult"), db: Session = Depends(get_db)):
    timing.set_boost(db, minutes)
    db.commit()
    hub.publish({"type": "settings"})  # ostatné obrazovky si obnovia odhad
    return templates.TemplateResponse(request, "_navysenie.html", _ctx(request, db, theme))
