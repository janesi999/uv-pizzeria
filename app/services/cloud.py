"""Cloud (APP_MODE=cloud): prijíma objednávky z webu a drží ich vo fronte, kým ich pizzeria nepotvrdí.

- Menu, zóny a nastavenia sem posiela pizzeria (synchronizácia) – cloud ich ukladá do rovnakých
  tabuliek, takže cenu počíta ten istý app/services/pricing.py.
- Heartbeat: pizzeria sa ozýva každých ~15 s. Ak sa neozve dlhšie ako `heartbeat_timeout_s`,
  web prestane prijímať objednávky (SPEC 2).
- Objednávka má UUID od vzniku; pizzeria ju potvrdí (ack) a až potom je „doručená“.
"""
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.models import DeliveryZone, Extra, OutboxOrder, Pizza, Setting, Surcharge
from app.schemas import WebOrderIn
from app.services import orders as order_svc
from app.services import settings as settings_svc
from app.services import timing
from app.services.menu import PUBLIC_SETTINGS
from app.services.pricing import PricingError, price_order
from app.timeutil import hhmm, now_local, now_utc

# nastavenia, ktoré pizzeria posiela do cloudu (verejné + tie, ktoré cloud potrebuje na rozhodovanie)
SYNC_SETTINGS = PUBLIC_SETTINGS + ("prijimame_web_objednavky", "heartbeat_timeout_s")
HEARTBEAT_KEY = "sync.heartbeat"
PURGE_AFTER = timedelta(hours=48)  # osobné údaje v cloude držíme len nevyhnutne dlho (GDPR)


class CloudError(Exception):
    def __init__(self, message: str, status_code: int = 422, fields: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.fields = fields or {}


# ---------- menu z pizzerie ----------

def apply_menu(db: Session, data: dict) -> None:
    """Nahradí menu, zóny a nastavenia tým, čo poslala pizzeria (v jednej transakcii)."""
    for model in (Pizza, Extra, Surcharge, DeliveryZone):
        db.query(model).delete()
    db.flush()
    for i, p in enumerate(data["pizzas"]):
        db.add(Pizza(id=p["id"], number=p["number"], name=p["name"], ingredients=p.get("ingredients") or "",
                     weight_g=p.get("weight_g"), allergens=",".join(str(a) for a in p.get("allergens") or []),
                     price_cents=p["price_cents"], base=p["base"], included_extras=p.get("included_extras") or 0,
                     can_fold=bool(p.get("can_fold")), available=bool(p.get("available", True)),
                     sort_order=i, image=p.get("image")))
    for e in data["extras"]:
        db.add(Extra(id=e["id"], name=e["name"], amount=e.get("amount") or "", price_cents=e["price_cents"],
                     category=e["category"], available=bool(e.get("available", True))))
    for s in data["surcharges"]:
        db.add(Surcharge(id=s["id"], code=s["code"], name=s["name"], price_cents=s["price_cents"],
                         available=bool(s.get("available", True))))
    for z in data["delivery_zones"]:
        db.add(DeliveryZone(id=z["id"], name=z["name"], fee_cents=z["fee_cents"], min_order_cents=z["min_order_cents"],
                            delivery_minutes=z["delivery_minutes"], active=bool(z.get("active", True))))
    for key, value in (data.get("settings") or {}).items():
        if key in SYNC_SETTINGS:
            settings_svc.set_value(db, key, value)
    _set_raw(db, "sync.menu_at", now_utc().isoformat())
    db.commit()


# ---------- heartbeat ----------

def _get_raw(db: Session, key: str) -> str | None:
    row = db.get(Setting, key)
    return row.value if row else None


def _set_raw(db: Session, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


def record_heartbeat(db: Session, hb: dict) -> None:
    data = {"at": now_utc().isoformat(), "accepting": bool(hb.get("accepting", True)),
            "queue_pizzas": max(0, int(hb.get("queue_pizzas") or 0)), "version": str(hb.get("version") or "")}
    _set_raw(db, HEARTBEAT_KEY, json.dumps(data))


def heartbeat(db: Session) -> dict | None:
    raw = _get_raw(db, HEARTBEAT_KEY)
    if not raw:
        return None
    data = json.loads(raw)
    data["at"] = datetime.fromisoformat(data["at"])
    return data


@dataclass
class Status:
    accepting: bool
    reason: str          # online | offline | vypnute | zatvorene | bez_menu
    message: str
    phone: str
    queue_pizzas: int

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def status(db: Session) -> Status:
    s = settings_svc.get_all(db)
    phone = s["telefon"]
    hb = heartbeat(db)
    queue = hb["queue_pizzas"] if hb else 0
    phone_only = f"Momentálne prijímame objednávky len telefonicky: {phone}"
    if db.query(Pizza.id).first() is None:
        return Status(False, "bez_menu", phone_only, phone, queue)
    if hb is None or now_utc() - hb["at"] > timedelta(seconds=s["heartbeat_timeout_s"]):
        return Status(False, "offline", phone_only, phone, queue)
    if not s["prijimame_web_objednavky"] or not hb["accepting"]:
        return Status(False, "vypnute", phone_only, phone, queue)
    now = now_local()
    hours = s["otvaracie_hodiny"]
    if not timing.accepting_at(hours, now):  # rozhoduje čas prijatia na serveri (SPEC 4.4)
        last = timing.last_order_today(hours, now)
        if last and timing.is_open_at(hours, now):
            return Status(False, "po_poslednej",
                          f"Dnes už objednávky cez web neprijímame (posledná objednávka o {last}). "
                          f"Zavolajte nám: {phone}", phone, queue)
        return Status(False, "zatvorene", "Momentálne máme zatvorené. Objednávky prijímame počas otváracích hodín.",
                      phone, queue)
    return Status(True, "online", "", phone, queue)


# ---------- objednávka z webu ----------

def create_web_order(db: Session, data: WebOrderIn) -> OutboxOrder:
    st = status(db)
    if not st.accepting:
        raise CloudError(st.message, 503)
    fields = order_svc.validate(data)
    fields.update(order_svc.web_limits(db, data))
    if not data.consent:
        fields["consent"] = "Bez súhlasu so spracovaním údajov objednávku nemôžeme prijať"
    if fields:
        raise CloudError("; ".join(fields.values()), 422, fields)
    try:
        priced = order_svc.quote(db, data)
    except PricingError as e:
        raise CloudError(str(e), 422) from e
    if data.type == "rozvoz" and priced.zone and priced.subtotal_cents < priced.zone.min_order_cents:
        raise CloudError(priced.warnings[0] if priced.warnings else "Nesplnená minimálna objednávka", 422,
                         {"zone_id": priced.warnings[0] if priced.warnings else ""})
    if data.requested_time:
        est = timing.estimate(db, data.type, priced.zone.delivery_minutes if priced.zone else 0,
                              sum(i.qty for i in data.items), queue=st.queue_pizzas)
        problems = timing.requested_time_warnings(db, order_svc.parse_today_time(data.requested_time), est)
        if problems:
            raise CloudError(problems[0], 422, {"requested_time": problems[0]})
    row = OutboxOrder(id=str(uuid.uuid4()), token=secrets.token_urlsafe(24),
                      payload=data.model_dump_json(exclude={"consent"}), total_cents=priced.total_cents)
    db.add(row)
    db.commit()
    return row


def public_order_status(row: OutboxOrder) -> dict:
    return {
        "id": row.id, "status": row.status, "daily_number": row.daily_number,
        "requested_time": hhmm(row.requested_time) or None, "estimated_time": hhmm(row.estimated_time) or None,
        "proposed_time": hhmm(row.proposed_time) or None, "error": row.error, "total_cents": row.total_cents,
    }


# ---------- synchronizácia s pizzeriou ----------

def pending(db: Session, limit: int = 20) -> list[OutboxOrder]:
    return db.query(OutboxOrder).filter(OutboxOrder.delivered_at.is_(None)) \
        .order_by(OutboxOrder.created_at).limit(limit).all()


def mark_sent(db: Session, rows: list[OutboxOrder]) -> None:
    now = now_utc()
    for r in rows:
        r.attempts += 1
        r.last_attempt_at = now


def apply_acks(db: Session, acks: list[dict]) -> None:
    """ack: {id, ok, error?} – pizzeria objednávku prijala (ok) alebo ju nevedela vytvoriť."""
    now = now_utc()
    for a in acks:
        row = db.get(OutboxOrder, str(a.get("id")))
        if row is None or row.delivered_at is not None:
            continue
        row.delivered_at = now
        row.updated_at = now
        if not a.get("ok", True):
            row.status = "neprijata"
            row.error = str(a.get("error") or "Objednávku sa nepodarilo prijať")[:500]


def _dt(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def apply_updates(db: Session, updates: list[dict]) -> None:
    """Zmeny stavu webových objednávok z pizzerie (pre stránku so stavom objednávky)."""
    for u in updates:
        row = db.get(OutboxOrder, str(u.get("id")))
        if row is None:
            continue
        row.status = str(u.get("status") or row.status)[:30]
        row.daily_number = u.get("daily_number")
        row.requested_time = _dt(u.get("requested_time"))
        row.estimated_time = _dt(u.get("estimated_time"))
        row.proposed_time = _dt(u.get("proposed_time"))
        row.updated_at = now_utc()
        if row.delivered_at is None:  # stav prišiel skôr než ack – objednávka v pizzerii zjavne je
            row.delivered_at = row.updated_at


def purge_old(db: Session) -> int:
    limit = now_utc() - PURGE_AFTER
    return db.query(OutboxOrder).filter(OutboxOrder.created_at < limit,
                                        OutboxOrder.delivered_at.is_not(None)).delete()
