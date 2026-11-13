"""Vyúčtovanie dňa (SPEC 4.3): Rozvoz po rozvozároch + Nepriradené, Pizzeria; podľa spôsobu platby."""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.order import PAYMENTS, STATUSES
from app.services import couriers, timing
from app.templating import templates
from app.web_auth import require

router = APIRouter(prefix="/vyuctovanie", tags=["vyuctovanie"], dependencies=[Depends(require("pult", "admin"))])


@router.get("", response_class=HTMLResponse)
def page(request: Request, den: str = "", db: Session = Depends(get_db)):
    today = timing.current_business_day(db)
    try:
        day = date.fromisoformat(den) if den else today
    except ValueError:
        day = today
    return templates.TemplateResponse(request, "vyuctovanie.html", {
        "s": couriers.settlement(db, day), "today": today, "payments": PAYMENTS, "statuses": STATUSES,
        "prev": day - timedelta(days=1), "next": day + timedelta(days=1) if day < today else None,
        "couriers": couriers.active_couriers(db), "L": {"statuses": STATUSES}, "active": "settlement",
    })
