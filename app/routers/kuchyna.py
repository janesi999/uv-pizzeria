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
from app.services import timing
from app.templating import templates
from app.timeutil import now_utc
from app.web_auth import require

KITCHEN_ROLES = ("pekar", "admin")
router = APIRouter(prefix="/kuchyna", tags=["kuchyna"], dependencies=[Depends(require(*KITCHEN_ROLES))])

KITCHEN_STATUSES = ("caka_na_schvalenie", "prijata", "pecie_sa")
# Kuchyňa smie len tieto kroky; rušenie, vydanie a rozvoz rieši pult.
KITCHEN_ACTIONS = {"prijata": "Schváliť", "zamietnuta": "Zamietnuť", "pecie_sa": "Pečie sa", "upecena": "Upečené"}


def _sort_key(o: Order):
    # hore čakajúce na schválenie (okrem tých, kde sa čaká na zákazníka), potom podľa „hotové do“
    return (not (o.status == "caka_na_schvalenie" and not o.awaiting_customer), o.ready_by, o.daily_number)


def kitchen_actions(o: Order) -> list[str]:
    if o.awaiting_customer:
        return []  # rozhoduje zákazník (pult mu volá / SMS)
    return [s for s in order_svc.next_statuses(o) if s in KITCHEN_ACTIONS]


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
        "pending": sum(o.status == "caka_na_schvalenie" and not o.awaiting_customer for o in orders),
        "actions": kitchen_actions,
        "suggest": timing.proposal_suggestions,
        "late_min": lambda o: int((now - o.ready_by).total_seconds() // 60),
        "now": now,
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
    elif order.awaiting_customer:
        error = f"Pri objednávke #{order.daily_number} sa čaká na odpoveď zákazníka"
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


@router.post("/objednavka/{order_id}/navrh", response_class=HTMLResponse)
def propose(order_id: str, request: Request, cas: str = Form(""), db: Session = Depends(get_db),
            user: User = Depends(require(*KITCHEN_ROLES))):
    """Navrhnúť iný čas pre objednávku na čas."""
    order = db.get(Order, order_id)
    error = None
    if order is None:
        error = "Objednávka neexistuje"
    else:
        try:
            order_svc.propose_time(db, order, cas.strip(), user_name=user.name, user_id=user.id)
            db.commit()
            live.order_changed(order, "proposal")
        except order_svc.OrderError as e:
            db.rollback()
            error = f"#{order.daily_number}: {e}"
    return templates.TemplateResponse(request, "kuchyna/_board.html", board_ctx(db, error))
