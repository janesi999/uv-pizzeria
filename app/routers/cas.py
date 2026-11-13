"""Rýchle manuálne navýšenie odhadu (+10/+20/+30 min) – z pultu aj z kuchyne, bez adminu."""
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.services import timing
from app.services.live import hub
from app.services import settings as settings_svc
from app.templating import templates
from app.web_auth import require

router = APIRouter(prefix="/cas", tags=["cas"], dependencies=[Depends(require("pult", "pekar", "admin"))])

BOOST_CHOICES = (0, 10, 20, 30, 45)


def _ctx(db: Session, theme: str) -> dict:
    est = timing.estimate(db, "osobny_odber", 0, 1)
    return {"boost": settings_svc.get(db, "manualne_navysenie_min"), "choices": BOOST_CHOICES,
            "est": est, "theme": theme}


@router.get("/navysenie", response_class=HTMLResponse)
def boost_widget(request: Request, theme: str = "pult", db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "_navysenie.html", _ctx(db, theme))


@router.post("/navysenie", response_class=HTMLResponse)
def boost_set(request: Request, minutes: int = Form(...), theme: str = Form("pult"), db: Session = Depends(get_db)):
    timing.set_boost(db, minutes)
    db.commit()
    hub.publish({"type": "settings"})  # ostatné obrazovky si obnovia odhad
    return templates.TemplateResponse(request, "_navysenie.html", _ctx(db, theme))
