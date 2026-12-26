"""Uchovávanie osobných údajov (SPEC 10) – na lokálnom serveri automaticky raz denne.

- objednávky a sumy ostávajú natrvalo (vyúčtovanie, štatistiky),
- objednávky staršie ako `anonymizacia_mesiacov` (12): vymaže sa meno, telefón, adresa a poznámka,
- zákazník bez objednávky `vymazanie_zakaznikov_mesiacov` (24): vymaže sa celý,
- admin môže zákazníka vymazať hneď (na jeho žiadosť) – jeho objednávky sa anonymizujú.
Cloud drží doručené webové objednávky najviac 48 h (app/services/cloud.py: purge_old).
"""
import asyncio
import json
import logging
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models import Customer, Order, Setting
from app.services import settings as settings_svc
from app.services import timing
from app.timeutil import local_to_utc, now_local, now_utc

log = logging.getLogger("uvicorn.error")
LAST_RUN_KEY = "retention.last_run"


def months_before(dt: datetime, months: int) -> datetime:
    """Rovnaký deň o `months` kalendárnych mesiacov skôr (31. → posledný deň kratšieho mesiaca)."""
    y, m = divmod(dt.month - 1 - months, 12)
    year, month = dt.year + y, m + 1
    for day in (dt.day, 30, 29, 28):
        try:
            return dt.replace(year=year, month=month, day=day)
        except ValueError:
            continue
    raise ValueError(dt)


def _has_personal_data():
    return or_(Order.name != "", Order.phone != "", Order.address != "", Order.note != "")


def _anonymize(q) -> int:
    # väzbu na zákazníka (customer_id) nechávame – podľa nej sa ráta jeho posledná objednávka (24 mesiacov);
    # keď sa zákazník vymaže, väzba zanikne (ON DELETE SET NULL)
    return q.filter(_has_personal_data()).update(
        {Order.name: "", Order.phone: "", Order.address: "", Order.note: ""}, synchronize_session=False)


def anonymize_orders(db: Session, before_utc: datetime) -> int:
    return _anonymize(db.query(Order).filter(Order.created_at < before_utc))


def delete_inactive_customers(db: Session, before_utc: datetime) -> int:
    last_order = db.query(Order.customer_id, func.max(Order.created_at).label("last")) \
        .filter(Order.customer_id.is_not(None)).group_by(Order.customer_id).subquery()
    stale = db.query(Customer).outerjoin(last_order, last_order.c.customer_id == Customer.id) \
        .filter(func.coalesce(last_order.c.last, Customer.created_at) < before_utc).all()
    for c in stale:
        forget_customer(db, c)
    return len(stale)


def forget_customer(db: Session, customer: Customer) -> int:
    """Vymaže zákazníka a anonymizuje všetky jeho objednávky (aj tie zapísané len s jeho telefónom)."""
    n = _anonymize(db.query(Order).filter(or_(Order.customer_id == customer.id, Order.phone == customer.phone)))
    db.query(Order).filter(Order.customer_id == customer.id).update({Order.customer_id: None}, synchronize_session=False)
    db.delete(customer)
    return n


@dataclass
class Result:
    ran_at: str
    anonymized_orders: int
    deleted_customers: int


def run(db: Session) -> Result:
    s = settings_svc.get_all(db)
    now = now_local()
    anon = anonymize_orders(db, local_to_utc(months_before(now, s["anonymizacia_mesiacov"])))
    deleted = delete_inactive_customers(db, local_to_utc(months_before(now, s["vymazanie_zakaznikov_mesiacov"])))
    result = Result(now.isoformat(timespec="minutes"), anon, deleted)
    row = db.get(Setting, LAST_RUN_KEY)
    value = json.dumps(asdict(result))
    if row is None:
        db.add(Setting(key=LAST_RUN_KEY, value=value))
    else:
        row.value = value
    db.commit()
    if anon or deleted:
        log.info("Osobné údaje: anonymizovaných objednávok %d, vymazaných zákazníkov %d", anon, deleted)
    return result


def last_run(db: Session) -> Result | None:
    row = db.get(Setting, LAST_RUN_KEY)
    return Result(**json.loads(row.value)) if row else None


def due(db: Session) -> bool:
    lr = last_run(db)
    return lr is None or datetime.fromisoformat(lr.ran_at).date() < now_local().date()


async def run_forever(session_factory) -> None:
    """Na pozadí lokálneho servera: raz za hodinu skontroluje, či sa dnes už čistilo."""
    while True:
        try:
            def once():
                with session_factory() as db:
                    if due(db):
                        run(db)
            await asyncio.to_thread(once)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # nikdy nezhodiť server
            log.warning("Čistenie osobných údajov zlyhalo: %s", e)
        await asyncio.sleep(3600)
