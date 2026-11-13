"""Mobil rozvozára (SPEC 4.3a): dnešné nepriradené rozvozy, „Moja“, „Doručené“, odznačenie, môj súčet."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Order
from app.models.order import PAYMENTS, STATUSES
from app.models.user import User
from app.services import couriers, live
from app.services.orders import OrderError
from app.templating import templates
from app.web_auth import require

ROLES = ("rozvozar", "admin")
router = APIRouter(prefix="/rozvoz", tags=["rozvoz"], dependencies=[Depends(require(*ROLES))])


def _ctx(db: Session, me: User, error: str | None = None) -> dict:
    today = couriers.day_orders(db).filter(Order.type == "rozvoz").order_by(Order.daily_number).all()
    mine = [o for o in today if o.courier_id == me.id and o.status not in couriers.NOT_COUNTED]
    return {
        "me": me,
        "open": [o for o in mine if o.status not in ("dorucena",)],
        "done": [o for o in mine if o.status == "dorucena"],
        "unassigned": [o for o in today if o.courier_id is None and o.status in couriers.UNASSIGNED_VISIBLE],
        "summary": couriers.courier_summary(db, me),
        "payments": PAYMENTS, "statuses": STATUSES, "error": error,
    }


@router.get("", response_class=HTMLResponse)
def page(request: Request, db: Session = Depends(get_db), me: User = Depends(require(*ROLES))):
    return templates.TemplateResponse(request, "rozvoz/index.html", _ctx(db, me))


@router.get("/zoznam", response_class=HTMLResponse)
def partial(request: Request, db: Session = Depends(get_db), me: User = Depends(require(*ROLES))):
    return templates.TemplateResponse(request, "rozvoz/_list.html", _ctx(db, me))


ACTIONS = {"moja": couriers.take, "odznacit": couriers.release, "dorucene": couriers.delivered}


@router.post("/objednavka/{order_id}/{action}", response_class=HTMLResponse)
def act(order_id: str, action: str, request: Request, db: Session = Depends(get_db),
        me: User = Depends(require(*ROLES))):
    order = db.get(Order, order_id)
    error = None
    if order is None or action not in ACTIONS:
        error = "Objednávka neexistuje"
    else:
        try:
            ACTIONS[action](db, order, me)
            db.commit()
            live.order_changed(order, "courier")
        except (couriers.CourierError, OrderError) as e:
            db.rollback()
            error = str(e)
    return templates.TemplateResponse(request, "rozvoz/_list.html", _ctx(db, me, error))
