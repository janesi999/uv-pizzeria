"""Kuchyňa (tablet): dva stĺpce – Rozvoz / Pizzeria, veľké písmo, Pečie sa → Upečené."""
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session, selectinload

from app.db import get_db
from app.models import Order, OrderItem
from app.models.order import ORDER_TYPES, STATUSES
from app.models.user import User
from app.services import live
from app.services import orders as order_svc
from app.templating import templates
from app.timeutil import now_utc
from app.web_auth import require

KITCHEN_ROLES = ("pekar", "admin")
router = APIRouter(prefix="/kuchyna", tags=["kuchyna"], dependencies=[Depends(require(*KITCHEN_ROLES))])

KITCHEN_STATUSES = ("caka_na_schvalenie", "prijata", "pecie_sa")
# Kuchyňa smie len tieto kroky; rušenie, vydanie a rozvoz rieši pult.
KITCHEN_ACTIONS = {"prijata": "Schváliť", "zamietnuta": "Zamietnuť", "pecie_sa": "Pečie sa", "upecena": "Upečené"}


def due_at(o: Order):
    """Kedy má byť objednávka hotová. Kým nie je odhad času (Etapa 5), berie sa čas prijatia."""
    return o.requested_time or o.estimated_time or o.created_at


def _sort_key(o: Order):
    return (o.status != "caka_na_schvalenie", due_at(o), o.daily_number)


def board_ctx(db: Session, error: str | None = None) -> dict:
    orders = db.query(Order).options(selectinload(Order.items).selectinload(OrderItem.mods)) \
        .filter(Order.status.in_(KITCHEN_STATUSES)).all()
    orders.sort(key=_sort_key)
    now = now_utc()
    return {
        "columns": [
            ("rozvoz", "Rozvoz", [o for o in orders if o.type == "rozvoz"]),
            ("pizzeria", "Pizzeria", [o for o in orders if o.type != "rozvoz"]),
        ],
        "pending": sum(o.status == "caka_na_schvalenie" for o in orders),
        "actions": lambda o: [s for s in order_svc.next_statuses(o) if s in KITCHEN_ACTIONS],
        "labels": KITCHEN_ACTIONS,
        "types": ORDER_TYPES,
        "statuses": STATUSES,
        "age_min": lambda o: max(0, int((now - o.created_at).total_seconds() // 60)),
        "error": error,
    }


@router.get("", response_class=HTMLResponse)
def kitchen_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "kuchyna/index.html", board_ctx(db))


@router.get("/tabula", response_class=HTMLResponse)
def board_partial(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "kuchyna/_board.html", board_ctx(db))


@router.post("/objednavka/{order_id}/stav", response_class=HTMLResponse)
def set_status(order_id: str, request: Request, to: str = Form(...), db: Session = Depends(get_db),
               user: User = Depends(require(*KITCHEN_ROLES))):
    order = db.get(Order, order_id)
    error = None
    if order is None:
        error = "Objednávka neexistuje"
    elif to not in KITCHEN_ACTIONS:
        error = "Táto zmena sa robí na pulte"
    else:
        try:
            order_svc.change_status(db, order, to, user_name=user.name, user_id=user.id)
            db.commit()
            live.order_changed(order, "status")
        except order_svc.OrderError:
            db.rollback()
            # typicky: niekto iný ju medzitým posunul – tabuľa sa len obnoví
            error = f"Objednávku #{order.daily_number} už medzitým zmenil niekto iný"
    return templates.TemplateResponse(request, "kuchyna/_board.html", board_ctx(db, error))
