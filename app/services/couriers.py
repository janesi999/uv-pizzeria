"""Rozvozári: priradenie objednávok (aj dodatočne) a vyúčtovanie dňa (SPEC 4.1, 4.3, 4.3a).

Priradenie nie je podmienkou zmeny stavu – dá sa urobiť pri odchode, neskôr aj po doručení,
a kedykoľvek zmeniť. Každá zmena sa zapíše do histórie objednávky.
"""
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy.orm import Session, selectinload

from app.models import Order, OrderEvent
from app.models.order import PAYMENTS
from app.models.user import COURIER_COLORS, User
from app.services import orders as order_svc
from app.services import settings as settings_svc
from app.services import timing
from app.timeutil import now_utc

NOT_COUNTED = ("zrusena", "zamietnuta")
# čo rozvozár vidí ako „nepriradené“ – upečené a tie, ktoré už mohol odviezť a zabudol sa zapísať
UNASSIGNED_VISIBLE = ("upecena", "na_ceste", "dorucena")


class CourierError(ValueError):
    pass


def active_couriers(db: Session) -> list[User]:
    return db.query(User).filter_by(role="rozvozar", active=True).order_by(User.name).all()


def default_color(db: Session) -> str:
    used = {u.color for u in db.query(User).filter_by(role="rozvozar")}
    return next((c for c in COURIER_COLORS if c not in used), COURIER_COLORS[0])


def day_orders(db: Session, day: date | None = None):
    hours = settings_svc.get(db, "otvaracie_hodiny")
    day = day or timing.current_business_day(db)
    start, end = timing.business_day_bounds_utc(hours, day)
    return db.query(Order).options(selectinload(Order.items)) \
        .filter(Order.created_at >= start, Order.created_at < end)


def in_current_day(db: Session, order: Order) -> bool:
    start, end = timing.today_bounds_utc(db)
    return start <= order.created_at < end


def set_courier(db: Session, order: Order, courier_id: int | None, by: User) -> None:
    """Priradí / zmení / zruší rozvozára. Pult a admin kedykoľvek, rozvozár len sebe (viď nižšie)."""
    if order.type != "rozvoz":
        raise CourierError("Rozvozára sa dá priradiť len objednávke na rozvoz")
    courier = None
    if courier_id is not None:
        courier = db.get(User, courier_id)
        if courier is None or courier.role != "rozvozar":
            raise CourierError("Neznámy rozvozár")
        if not courier.active and courier.id != order.courier_id:
            raise CourierError(f"{courier.name} nie je aktívny rozvozár")
    if order.courier_id == courier_id:
        return
    before = order.courier.name if order.courier else None
    order.courier_id = courier_id
    order.courier = courier
    order.updated_at = now_utc()
    note = (f"rozvozár: {courier.name}" if courier else "rozvozár odobratý") + (f" (predtým {before})" if before and courier else "")
    order.events.append(OrderEvent(from_status=order.status, to_status=order.status, user_id=by.id,
                                   user_name=by.name, note=note))


# ---------- mobil rozvozára ----------

def take(db: Session, order: Order, me: User) -> None:
    """„Moja“: zapíše objednávku na seba (aj dodatočne); upečená prejde do na_ceste."""
    if not in_current_day(db, order):
        raise CourierError("Zapísať sa dá len dnešná objednávka")
    if order.courier_id and order.courier_id != me.id:
        raise CourierError(f"Objednávku #{order.daily_number} už má {order.courier.name}")
    if order.status in NOT_COUNTED:
        raise CourierError("Zrušená objednávka sa nedá zapísať")
    set_courier(db, order, me.id, me)
    if order.status == "upecena":
        order_svc.change_status(db, order, "na_ceste", user_name=me.name, user_id=me.id)


def release(db: Session, order: Order, me: User) -> None:
    """Odznačenie omylu – len vlastná objednávka v aktuálnom pracovnom dni."""
    if order.courier_id != me.id:
        raise CourierError("Odznačiť si môžeš len svoju objednávku")
    if not in_current_day(db, order):
        raise CourierError("Deň je už uzavretý – opravu urobí pult")
    set_courier(db, order, None, me)


def delivered(db: Session, order: Order, me: User) -> None:
    if order.courier_id != me.id:
        raise CourierError("Doručiť môžeš len svoju objednávku")
    if order.status == "upecena":
        order_svc.change_status(db, order, "na_ceste", user_name=me.name, user_id=me.id)
    if order.status != "na_ceste":
        raise CourierError(f"Objednávka #{order.daily_number} nie je na ceste")
    order_svc.change_status(db, order, "dorucena", user_name=me.name, user_id=me.id)


# ---------- vyúčtovanie ----------

@dataclass
class Row:
    label: str
    color: str | None = None
    courier_id: int | None = None
    orders: int = 0
    pizzas: int = 0
    by_payment: dict[str, int] = field(default_factory=lambda: {p: 0 for p in PAYMENTS})
    open_orders: int = 0  # ešte neukončené (nie doručené / vydané)

    @property
    def total(self) -> int:
        return sum(self.by_payment.values())

    def add(self, o: Order) -> None:
        self.orders += 1
        self.pizzas += o.pizza_count
        self.by_payment[o.payment] = self.by_payment.get(o.payment, 0) + o.total_cents
        if o.status not in ("dorucena", "vydana"):
            self.open_orders += 1


@dataclass
class Settlement:
    day: date
    couriers: list[Row]
    unassigned: Row
    unassigned_orders: list[Order]
    pizzeria: Row
    delivery_total: Row
    total: Row
    excluded: int  # zrušené / zamietnuté – nezapočítané


def settlement(db: Session, day: date) -> Settlement:
    orders = [o for o in day_orders(db, day).order_by(Order.daily_number).all()]
    rows: dict[int, Row] = {u.id: Row(u.name, u.color, u.id) for u in active_couriers(db)}
    unassigned = Row("Nepriradené")
    pizzeria = Row("Osobný odber + na mieste")
    delivery_total, total = Row("Rozvoz spolu"), Row("Spolu za deň")
    unassigned_orders, excluded = [], 0
    for o in orders:
        if o.status in NOT_COUNTED:
            excluded += 1
            continue
        total.add(o)
        if o.type != "rozvoz":
            pizzeria.add(o)
            continue
        delivery_total.add(o)
        if o.courier_id is None:
            unassigned.add(o)
            unassigned_orders.append(o)
        else:
            if o.courier_id not in rows:  # medzičasom deaktivovaný rozvozár
                c = o.courier
                rows[o.courier_id] = Row(c.name if c else "?", c.color if c else None, o.courier_id)
            rows[o.courier_id].add(o)
    couriers = sorted(rows.values(), key=lambda r: r.label.lower())
    return Settlement(day, couriers, unassigned, unassigned_orders, pizzeria, delivery_total, total, excluded)


def courier_summary(db: Session, me: User) -> Row:
    row = Row(me.name, me.color, me.id)
    for o in day_orders(db).filter(Order.courier_id == me.id).all():
        if o.status not in NOT_COUNTED:
            row.add(o)
    return row
