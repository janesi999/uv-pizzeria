"""Pult (iPad): nová objednávka, zoznam objednávok, detail, balenie."""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session, selectinload

from app.db import get_db
from app.models import DeliveryZone, Order, OrderItem
from app.models.order import ACTIVE_STATUSES, FINAL_STATUSES, ORDER_TYPES, PAYMENTS, SOURCES, STATUSES
from app.schemas import OrderIn
from app.services import couriers, live, timing
from app.services import orders as order_svc
from app.services.pricing import PricingError
from app.models.user import User
from app.templating import templates
from app.web_auth import require
from app.timeutil import now_local, now_utc

PULT_ROLES = ("pult", "admin")
router = APIRouter(prefix="/pult", tags=["pult"], dependencies=[Depends(require(*PULT_ROLES))])

LABELS = {"types": ORDER_TYPES, "sources": SOURCES, "payments": PAYMENTS, "statuses": STATUSES}


def _load(db: Session, order_id: str) -> Order:
    order = db.query(Order).options(
        selectinload(Order.items).selectinload(OrderItem.mods), selectinload(Order.events),
    ).filter_by(id=order_id).one_or_none()
    if order is None:
        raise HTTPException(404, "Objednávka neexistuje")
    return order


DONE_PAGE = 25


def _active_orders(db: Session) -> list[Order]:
    return db.query(Order).options(selectinload(Order.items).selectinload(OrderItem.mods)) \
        .filter(Order.status.in_(ACTIVE_STATUSES)).order_by(Order.created_at).all()


def _done_query(db: Session):
    start, end = timing.today_bounds_utc(db)
    return db.query(Order).filter(Order.status.in_(FINAL_STATUSES), Order.created_at >= start, Order.created_at < end)


def _done_ctx(db: Session, page: int, error: str | None = None) -> dict:
    q = _done_query(db)
    total = q.count()
    pages = max(1, -(-total // DONE_PAGE))
    page = min(max(1, page), pages)
    done = q.options(selectinload(Order.items)).order_by(Order.updated_at.desc()) \
        .offset((page - 1) * DONE_PAGE).limit(DONE_PAGE).all()
    unassigned = q.filter(Order.type == "rozvoz", Order.courier_id.is_(None), Order.status == "dorucena").count()
    return {"done": done, "page": page, "pages": pages, "total": total, "unassigned": unassigned, "L": LABELS,
            "couriers": couriers.active_couriers(db), "error": error}


def _list_ctx(db: Session) -> dict:
    active = _active_orders(db)
    groups = [(s, [o for o in active if o.status == s]) for s in ACTIVE_STATUSES]
    overdue = order_svc.overdue_approvals(db, active)
    return {"groups": groups, "L": LABELS, "next_statuses": order_svc.pult_actions,
            "overdue": overdue, "overdue_ids": {o.id for o in overdue}, "now": now_utc(),
            "couriers": couriers.active_couriers(db)}


# ---------- stránky ----------

@router.get("", response_class=HTMLResponse)
def orders_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "pult/orders.html", {**_list_ctx(db), "done_count": _done_query(db).count()})


@router.get("/ukoncene", response_class=HTMLResponse)
def done_partial(request: Request, strana: int = 1, db: Session = Depends(get_db)):
    """Ukončené dnešné objednávky po stranách (načíta sa až po rozbalení)."""
    return templates.TemplateResponse(request, "pult/_done.html", _done_ctx(db, strana))


@router.get("/zoznam", response_class=HTMLResponse)
def orders_partial(request: Request, db: Session = Depends(get_db)):
    """HTMX: obsah zoznamu (pravidelné obnovovanie)."""
    return templates.TemplateResponse(request, "pult/_orders.html", _list_ctx(db))


@router.get("/nova", response_class=HTMLResponse)
def new_order_page(request: Request, db: Session = Depends(get_db)):
    zones = db.query(DeliveryZone).filter_by(active=True).order_by(DeliveryZone.name).all()
    return templates.TemplateResponse(request, "pult/new.html", {"zones": zones, "L": LABELS})


@router.get("/objednavka/{order_id}", response_class=HTMLResponse)
def order_detail(order_id: str, request: Request, db: Session = Depends(get_db)):
    order = _load(db, order_id)
    return templates.TemplateResponse(request, "pult/detail.html", {
        "o": order, "L": LABELS, "next": order_svc.pult_actions(order), "couriers": couriers.active_couriers(db),
    })


@router.get("/objednavka/{order_id}/balenie", response_class=HTMLResponse)
def packing(order_id: str, request: Request, db: Session = Depends(get_db)):
    order = _load(db, order_id)
    boxes = []
    for item in order.items:
        for n in range(item.qty):
            boxes.append(item)
    return templates.TemplateResponse(request, "pult/packing.html", {"o": order, "boxes": boxes, "L": LABELS})


@router.post("/objednavka/{order_id}/stav", response_class=HTMLResponse)
def set_status(order_id: str, request: Request, to: str = Form(...), view: str = Form("list"),
               db: Session = Depends(get_db), user: User = Depends(require(*PULT_ROLES))):
    """HTMX: zmena stavu. `view=list` vráti zoznam, `view=detail` presmeruje na detail."""
    order = _load(db, order_id)
    try:
        if to not in order_svc.pult_actions(order):
            raise order_svc.OrderError("Túto zmenu robí kuchyňa" if order.status == "caka_na_schvalenie"
                                       else f"Zmena stavu {order.status} → {to} nie je povolená")
        order_svc.change_status(db, order, to, user_name=user.name, user_id=user.id)
        db.commit()
    except order_svc.OrderError as e:
        db.rollback()
        if view == "list":
            return templates.TemplateResponse(request, "pult/_orders.html",
                                              {**_list_ctx(db), "error": str(e)})
        raise HTTPException(409, str(e))
    live.order_changed(order, "status")
    if view == "detail":
        return HTMLResponse("", headers={"HX-Redirect": f"/pult/objednavka/{order_id}"})
    return templates.TemplateResponse(request, "pult/_orders.html", _list_ctx(db))


@router.post("/objednavka/{order_id}/navrh/{answer}", response_class=HTMLResponse)
def proposal_answer(order_id: str, answer: str, request: Request, view: str = Form("list"),
                    db: Session = Depends(get_db), user: User = Depends(require(*PULT_ROLES))):
    """Kuchyňa navrhla iný čas, pult zavolal zákazníkovi a zapíše jeho odpoveď."""
    if answer not in ("suhlasi", "nesuhlasi"):
        raise HTTPException(404)
    order = _load(db, order_id)
    fn = order_svc.accept_proposal if answer == "suhlasi" else order_svc.decline_proposal
    try:
        fn(db, order, user_name=user.name, user_id=user.id)
        db.commit()
    except order_svc.OrderError as e:
        db.rollback()
        if view == "list":
            return templates.TemplateResponse(request, "pult/_orders.html", {**_list_ctx(db), "error": str(e)})
        raise HTTPException(409, str(e))
    live.order_changed(order, "status")
    if view == "detail":
        return HTMLResponse("", headers={"HX-Redirect": f"/pult/objednavka/{order_id}"})
    return templates.TemplateResponse(request, "pult/_orders.html", _list_ctx(db))


@router.post("/objednavka/{order_id}/rozvozar", response_class=HTMLResponse)
def assign_courier(order_id: str, request: Request, courier_id: str = Form(""), view: str = Form("list"),
                   page: int = Form(1),
                   db: Session = Depends(get_db), user: User = Depends(require(*PULT_ROLES))):
    """Priradiť / zmeniť / odobrať rozvozára – kedykoľvek, aj po doručení (SPEC 4.1)."""
    order = _load(db, order_id)
    try:
        couriers.set_courier(db, order, int(courier_id) if courier_id else None, user)
        db.commit()
    except (couriers.CourierError, ValueError) as e:
        db.rollback()
        if view == "done":
            return templates.TemplateResponse(request, "pult/_done.html", _done_ctx(db, page, str(e)))
        if view == "list":
            return templates.TemplateResponse(request, "pult/_orders.html", {**_list_ctx(db), "error": str(e)})
        raise HTTPException(409, str(e))
    live.order_changed(order, "courier")
    if view == "detail":
        return HTMLResponse("", headers={"HX-Redirect": f"/pult/objednavka/{order_id}"})
    if view == "vyuctovanie":
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    if view == "done":
        return templates.TemplateResponse(request, "pult/_done.html", _done_ctx(db, page))
    return templates.TemplateResponse(request, "pult/_orders.html", _list_ctx(db))


# ---------- JSON pre formulár novej objednávky ----------

@router.get("/api/zakaznik")
def customer_lookup(telefon: str, db: Session = Depends(get_db)) -> dict:
    c = order_svc.find_customer(db, telefon)
    if c is None:
        return {"found": False, "phone": order_svc.normalize_phone(telefon)}
    zone_ok = c.last_zone_id is not None and (z := db.get(DeliveryZone, c.last_zone_id)) is not None and z.active
    return {
        "found": True, "phone": c.phone, "name": c.name, "last_address": c.last_address,
        "last_zone_id": c.last_zone_id if zone_ok else None, "orders_count": len(c.orders),
    }


def _errors_from_validation(e: ValidationError) -> list[str]:
    return [err["msg"].removeprefix("Value error, ") for err in e.errors()]


@router.post("/api/cena")
async def price_preview(request: Request, db: Session = Depends(get_db)):
    """Náhľad ceny počas zadávania – rovnaký výpočet ako pri uložení."""
    try:
        data = OrderIn.model_validate(await request.json())
        priced = order_svc.quote(db, data)
        est = order_svc.estimate_for(db, data, priced)
    except ValidationError as e:
        return JSONResponse({"ok": False, "errors": _errors_from_validation(e)}, status_code=422)
    except PricingError as e:
        return JSONResponse({"ok": False, "errors": [str(e)]}, status_code=422)
    return {
        "ok": True,
        "items": [{
            "title": p.title, "qty": p.qty, "unit_total_cents": p.unit_total_cents,
            "line_total_cents": p.line_total_cents,
            "mods": [{"code": m.code, "name": m.name, "price_cents": m.price_cents, "included": m.included, "kind": m.kind,
                      "replacement": m.replacement, "label": m.label} for m in p.mods],
        } for p in priced.items],
        "subtotal_cents": priced.subtotal_cents,
        "delivery_fee_cents": priced.delivery_fee_cents,
        "total_cents": priced.total_cents,
        "warnings": priced.warnings + order_svc.time_warnings(db, data, est),
        "estimate_minutes": est.minutes,
        "estimated_time": est.ready_at_local.strftime("%H:%M"),
    }


@router.post("/api/objednavky")
async def create(request: Request, db: Session = Depends(get_db), user: User = Depends(require(*PULT_ROLES))):
    try:
        data = OrderIn.model_validate(await request.json())
    except ValidationError as e:
        return JSONResponse({"ok": False, "errors": _errors_from_validation(e)}, status_code=422)
    if data.source == "web":
        return JSONResponse({"ok": False, "errors": ["Pult nemôže vytvoriť web objednávku"]}, status_code=422)
    field_errors = order_svc.validate(data)
    if field_errors:
        return JSONResponse({"ok": False, "errors": list(field_errors.values()), "fields": field_errors},
                            status_code=422)
    try:
        order = order_svc.create_order(db, data, created_by=user.name, user_id=user.id)
    except order_svc.OrderError as e:
        return JSONResponse({"ok": False, "errors": [str(e)]}, status_code=422)
    live.order_changed(order, "created")
    return {"ok": True, "id": order.id, "daily_number": order.daily_number,
            "url": f"/pult/objednavka/{order.id}"}
