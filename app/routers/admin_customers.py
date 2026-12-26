"""Admin: zákazníci – vyhľadanie, vymazanie na žiadosť (GDPR) a ručné spustenie čistenia (SPEC 10)."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Customer, Order
from app.routers.admin import NAV
from app.services import retention
from app.services import settings as settings_svc
from app.services.orders import normalize_phone
from app.templating import templates
from app.web_auth import require

router = APIRouter(prefix="/admin/zakaznici", tags=["admin"], dependencies=[Depends(require("admin"))])
PAGE = 50


@router.get("", response_class=HTMLResponse)
def customers(request: Request, q: str = "", strana: int = 1, ok: str = "", db: Session = Depends(get_db)):
    stats = db.query(Order.customer_id, func.count(Order.id).label("n"), func.max(Order.created_at).label("last")) \
        .group_by(Order.customer_id).subquery()
    query = db.query(Customer, stats.c.n, stats.c.last).outerjoin(stats, stats.c.customer_id == Customer.id)
    q = q.strip()
    if q:
        like = f"%{q}%"
        query = query.filter(or_(Customer.name.ilike(like), Customer.phone.like(f"%{normalize_phone(q) or q}%"),
                                 Customer.phone.like(like)))
    total = query.count()
    strana = max(1, strana)
    rows = query.order_by(func.coalesce(stats.c.last, Customer.created_at).desc()) \
        .offset((strana - 1) * PAGE).limit(PAGE).all()
    s = settings_svc.get_all(db)
    return templates.TemplateResponse(request, "admin/customers.html", {
        "nav": NAV, "active": "zakaznici", "rows": rows, "q": q, "page": strana, "pages": max(1, -(-total // PAGE)),
        "total": total, "ok": ok, "last_run": retention.last_run(db),
        "anon_m": s["anonymizacia_mesiacov"], "del_m": s["vymazanie_zakaznikov_mesiacov"],
    })


@router.post("/{customer_id:int}/vymazat")
def forget(customer_id: int, db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if c is None:
        raise HTTPException(404, "Zákazník neexistuje")
    n = retention.forget_customer(db, c)
    db.commit()
    return RedirectResponse(f"/admin/zakaznici?ok=vymazany-{n}", status_code=303)


@router.post("/cistenie")
def run_now(db: Session = Depends(get_db)):
    retention.run(db)
    return RedirectResponse("/admin/zakaznici?ok=cistenie", status_code=303)
