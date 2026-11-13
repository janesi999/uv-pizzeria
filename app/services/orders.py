"""Vytváranie objednávok a zmeny stavov (SPEC 7)."""
import re
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Customer, Order, OrderEvent, OrderItem, OrderItemMod
from app.schemas import OrderIn
from app.services.pricing import PricedOrder, PricingError, price_order
from app.timeutil import local_day_bounds_utc, local_to_utc, now_local, now_utc


class OrderError(ValueError):
    pass


# ---- telefón ----

def normalize_phone(raw: str) -> str:
    """'0904 877 087' / '+421904877087' / '00421 904…' -> '+421904877087'."""
    s = re.sub(r"[^\d+]", "", raw or "")
    if s.startswith("00"):
        s = "+" + s[2:]
    elif s.startswith("0"):
        s = "+421" + s[1:]
    elif s and not s.startswith("+"):
        s = "+421" + s if len(s) == 9 else "+" + s
    return s


def is_valid_phone(phone: str) -> bool:
    return bool(re.fullmatch(r"\+\d{9,15}", phone))


def find_customer(db: Session, raw_phone: str) -> Customer | None:
    phone = normalize_phone(raw_phone)
    if not is_valid_phone(phone):
        return None
    return db.query(Customer).filter_by(phone=phone).one_or_none()


# ---- stavy ----

def next_statuses(order: Order) -> list[str]:
    """Povolené nasledujúce stavy. Prvý je „hlavný krok“ (veľké tlačidlo)."""
    s = order.status
    pickup = order.type != "rozvoz"
    table = {
        "caka_na_schvalenie": ["prijata", "zamietnuta", "zrusena"],
        "prijata": ["pecie_sa", "zrusena"],
        "pecie_sa": ["upecena", "zrusena"],
        "upecena": ["vydana" if pickup else "na_ceste", "zrusena"],
        "na_ceste": ["dorucena"],
    }
    return table.get(s, [])


def change_status(db: Session, order: Order, to: str, user_name: str | None = None,
                  user_id: int | None = None) -> None:
    if to not in next_statuses(order):
        raise OrderError(f"Zmena stavu {order.status} → {to} nie je povolená")
    order.events.append(OrderEvent(from_status=order.status, to_status=to, user_id=user_id, user_name=user_name))
    order.status = to
    order.updated_at = now_utc()


# ---- vytvorenie ----

def next_daily_number(db: Session, now: datetime | None = None) -> int:
    day = (now or now_local()).date()
    start, end = local_day_bounds_utc(day)
    current = db.query(func.max(Order.daily_number)).filter(
        Order.created_at >= start, Order.created_at < end).scalar()
    return (current or 0) + 1


def validate(data: OrderIn) -> dict[str, str]:
    """Kontrola povinných údajov podľa typu objednávky. Vráti {pole: chyba}."""
    err: dict[str, str] = {}
    if not data.items:
        err["items"] = "Objednávka nemá žiadnu pizzu"
    if data.type in ("rozvoz", "osobny_odber"):
        if not is_valid_phone(normalize_phone(data.phone)):
            err["phone"] = "Zadaj platné telefónne číslo"
        if not data.name:
            err["name"] = "Zadaj meno"
    elif data.phone and not is_valid_phone(normalize_phone(data.phone)):
        err["phone"] = "Neplatné telefónne číslo"
    if data.type == "rozvoz":
        if not data.address:
            err["address"] = "Zadaj adresu"
        if data.zone_id is None:
            err["zone_id"] = "Vyber zónu rozvozu"
    if data.requested_time:
        if _requested_dt(data.requested_time) <= now_local():
            err["requested_time"] = "Zvolený čas už prešiel"
    return err


def _requested_dt(hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return now_local().replace(hour=h, minute=m, second=0, microsecond=0)


def quote(db: Session, data: OrderIn) -> PricedOrder:
    return price_order(db, data.items, data.type, data.zone_id if data.type == "rozvoz" else None)


def create_order(db: Session, data: OrderIn, created_by: str | None = None,
                 user_id: int | None = None) -> Order:
    errors = validate(data)
    if errors:
        raise OrderError("; ".join(errors.values()))
    try:
        priced = quote(db, data)
    except PricingError as e:
        raise OrderError(str(e)) from e

    phone = normalize_phone(data.phone) if data.phone else ""
    customer = None
    if phone:
        customer = db.query(Customer).filter_by(phone=phone).one_or_none()
        if customer is None:
            customer = Customer(phone=phone)
            db.add(customer)
        if data.name:
            customer.name = data.name
        if data.type == "rozvoz":
            customer.last_address = data.address
            customer.last_zone_id = data.zone_id

    status = "caka_na_schvalenie" if data.requested_time else "prijata"
    order = Order(
        daily_number=next_daily_number(db),
        source="pizzeria" if data.type == "na_mieste" and data.source != "web" else data.source,
        type=data.type,
        table_number=(data.table_number or None) if data.type == "na_mieste" else None,
        status=status,
        customer=customer,
        name=data.name,
        phone=phone,
        address=data.address if data.type == "rozvoz" else "",
        zone_id=priced.zone.id if priced.zone else None,
        zone_name=priced.zone.name if priced.zone else "",
        payment=data.payment,
        note=data.note,
        requested_time=local_to_utc(_requested_dt(data.requested_time)) if data.requested_time else None,
        subtotal_cents=priced.subtotal_cents,
        delivery_fee_cents=priced.delivery_fee_cents,
        total_cents=priced.total_cents,
        created_by=created_by,
    )
    for pi in priced.items:
        order.items.append(OrderItem(
            pizza_id=pi.pizza.id, pizza_number=pi.pizza.number, pizza_name=pi.pizza.name,
            half_pizza_id=pi.half.id if pi.half else None,
            half_pizza_number=pi.half.number if pi.half else None,
            half_pizza_name=pi.half.name if pi.half else None,
            unit_price_cents=pi.base_cents, qty=pi.qty, note=pi.note, folded=pi.folded,
            mods=[OrderItemMod(kind=m.kind, ref_id=m.ref_id, code=m.code, name=m.name,
                               price_cents=m.price_cents, included=m.included) for m in pi.mods],
        ))
    order.events.append(OrderEvent(from_status=None, to_status=status, user_id=user_id, user_name=created_by))
    db.add(order)
    db.commit()
    return order
