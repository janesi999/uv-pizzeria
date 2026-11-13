"""Vytváranie objednávok a zmeny stavov (SPEC 7)."""
import re
from datetime import datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Customer, Order, OrderEvent, OrderItem, OrderItemMod
from app.schemas import TIME_RE, OrderIn
from app.services import timing
from app.services.pricing import PricedOrder, PricingError, price_order
from app.timeutil import hhmm, local_to_utc, now_local, now_utc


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
        # webovú objednávku (možný žart) smie pizzeria zamietnuť aj po prijatí – kým sa nepečie
        "prijata": ["pecie_sa"] + (["zamietnuta"] if order.source == "web" else []) + ["zrusena"],
        "pecie_sa": ["upecena", "zrusena"],
        "upecena": ["vydana" if pickup else "na_ceste", "zrusena"],
        "na_ceste": ["dorucena"],
    }
    return table.get(s, [])


def pult_actions(order: Order) -> list[str]:
    """Čo smie pult. Objednávku na čas schvaľuje kuchyňa – pult ju môže len zrušiť, webovú aj zamietnuť
    (a pri návrhu iného času zapísať odpoveď zákazníka, viď accept/decline_proposal).
    Veľkú webovú objednávku „čo najskôr“ môže schváliť aj pult."""
    if order.status == "caka_na_schvalenie" and not order.size_check:
        return (["zamietnuta"] if order.source == "web" else []) + ["zrusena"]
    return next_statuses(order)


def web_limits(db: Session, data: OrderIn) -> dict[str, str]:
    """Ochrana proti žartom: max. počet pízz vo webovej objednávke. Na pult sa nevzťahuje."""
    from app.services import settings as settings_svc
    s = settings_svc.get_all(db)
    if sum(i.qty for i in data.items) > s["web_max_pizz"]:
        return {"items": f"Pri väčšej objednávke nám zavolajte: {s['telefon']}"}
    return {}


def change_status(db: Session, order: Order, to: str, user_name: str | None = None,
                  user_id: int | None = None, note: str | None = None) -> None:
    if to not in next_statuses(order):
        raise OrderError(f"Zmena stavu {order.status} → {to} nie je povolená")
    if order.status == "caka_na_schvalenie" and to == "prijata" and order.requested_time is None:
        # schválená veľká objednávka „čo najskôr“: odhad sa počíta od schválenia, nie od odoslania
        est = timing.estimate(db, order.type, order.delivery_minutes, order.pizza_count)
        order.estimated_time = local_to_utc(est.ready_at_local)
    order.events.append(OrderEvent(from_status=order.status, to_status=to, user_id=user_id,
                                   user_name=user_name, note=note))
    order.status = to
    order.updated_at = now_utc()


# ---- návrh iného času (SPEC 8, body 3–4) ----

def parse_today_time(hhmm_str: str) -> datetime:
    """'19:30' → dnešný dátum v čase pizzerie (aware)."""
    if not TIME_RE.match(hhmm_str or ""):
        raise OrderError("Čas musí byť v tvare HH:MM")
    return _requested_dt(hhmm_str)


def propose_time(db: Session, order: Order, hhmm_str: str, user_name: str | None = None,
                 user_id: int | None = None) -> None:
    """Kuchyňa navrhne iný čas. Objednávka ostáva čakať – na odpoveď zákazníka."""
    if order.status != "caka_na_schvalenie":
        raise OrderError("Iný čas sa dá navrhnúť len pri objednávke, ktorá čaká na schválenie")
    dt = parse_today_time(hhmm_str)
    if dt <= now_local():
        raise OrderError("Navrhnutý čas už prešiel")
    utc = local_to_utc(dt)
    if order.requested_time and utc == order.requested_time:
        raise OrderError("Navrhnutý čas je rovnaký ako zvolený")
    order.proposed_time = utc
    order.updated_at = now_utc()
    order.events.append(OrderEvent(from_status=order.status, to_status=order.status, user_id=user_id,
                                   user_name=user_name, note=f"navrhnutý iný čas {hhmm_str}"))


def accept_proposal(db: Session, order: Order, user_name: str | None = None, user_id: int | None = None) -> None:
    """Zákazník súhlasí s navrhnutým časom → objednávka je prijatá na nový čas."""
    if not order.awaiting_customer:
        raise OrderError("Objednávka nečaká na odpoveď zákazníka")
    t = order.proposed_time
    order.requested_time = order.estimated_time = t
    order.proposed_time = None
    change_status(db, order, "prijata", user_name, user_id, note=f"zákazník súhlasí s časom {hhmm(t)}")


def decline_proposal(db: Session, order: Order, user_name: str | None = None, user_id: int | None = None) -> None:
    if not order.awaiting_customer:
        raise OrderError("Objednávka nečaká na odpoveď zákazníka")
    t = order.proposed_time
    order.proposed_time = None
    change_status(db, order, "zrusena", user_name, user_id, note=f"zákazník nesúhlasí s časom {hhmm(t)}")


def overdue_approvals(db: Session, orders: list[Order]) -> list[Order]:
    """Objednávky na čas, ktoré kuchyňa neschválila do limitu (SPEC 8, bod 5)."""
    from app.services import settings as settings_svc
    limit = timedelta(minutes=settings_svc.get(db, "schvalenie_limit_min"))
    now = now_utc()
    return [o for o in orders if o.status == "caka_na_schvalenie" and not o.awaiting_customer
            and now - o.created_at >= limit]


# ---- vytvorenie ----

def next_daily_number(db: Session, now: datetime | None = None) -> int:
    """Poradové číslo v rámci pracovného dňa – pri zatváraní po polnoci sa o polnoci nezačína od 1."""
    from app.services import settings as settings_svc
    hours = settings_svc.get(db, "otvaracie_hodiny")
    start, end = timing.business_day_bounds_utc(hours, timing.business_day(hours, now or now_local()))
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


def estimate_for(db: Session, data: OrderIn, priced: PricedOrder) -> timing.Estimate:
    return timing.estimate(db, data.type, priced.zone.delivery_minutes if priced.zone else 0,
                           sum(i.qty for i in data.items))


def time_warnings(db: Session, data: OrderIn, est: timing.Estimate) -> list[str]:
    if not data.requested_time:
        return []
    dt = _requested_dt(data.requested_time)
    if dt <= now_local():
        return []  # to je chyba, nie upozornenie (validate)
    return timing.requested_time_warnings(db, dt, est)


def create_order(db: Session, data: OrderIn, created_by: str | None = None,
                 user_id: int | None = None, order_id: str | None = None) -> Order:
    """order_id: UUID z webu (cloud) – rovnaká objednávka má všade rovnaké id."""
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
    if data.source == "web" and not data.requested_time:
        from app.services import settings as settings_svc
        if sum(i.qty for i in data.items) > settings_svc.get(db, "web_schvalenie_nad_pizz"):
            status = "caka_na_schvalenie"  # veľkú webovú objednávku najprv potvrdí pult alebo kuchyňa
    est = estimate_for(db, data, priced)  # pred pridaním objednávky – pec ešte nepozná jej pizze
    requested = local_to_utc(_requested_dt(data.requested_time)) if data.requested_time else None
    estimated = requested or local_to_utc(est.ready_at_local)
    order = Order(
        **({"id": order_id} if order_id else {}),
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
        requested_time=requested,
        estimated_time=estimated,
        delivery_minutes=est.delivery_minutes,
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
                               price_cents=m.price_cents, included=m.included, replacement_name=m.replacement)
                  for m in pi.mods],
        ))
    order.events.append(OrderEvent(from_status=None, to_status=status, user_id=user_id, user_name=created_by))
    db.add(order)
    db.commit()
    return order
