"""Lokálny server ↔ cloud (beží v pizzerii, APP_MODE=local, ak je nastavené CLOUD_URL).

Pizzeria sa pripája na cloud sama (odchádzajúce spojenie – netreba verejnú IP ani porty).
V slučke:
  1. ak sa zmenilo menu/nastavenia → pošle ich do cloudu (PUT /sync/menu),
  2. POST /sync/poll: heartbeat + potvrdenia doručených objednávok + zmeny stavov webových objednávok;
     cloud odpovie novými objednávkami (alebo po ~15 s prázdnym zoznamom),
  3. nové objednávky vytvorí lokálne – podľa UUID, takže opakované doručenie nevytvorí duplikát.
Pri výpadku internetu skúša znova s rastúcim odstupom; prevádzka v pizzerii beží ďalej.
"""
import asyncio
import hashlib
import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.models import Order
from app.schemas import OrderIn
from app.services import live
from app.services import orders as order_svc
from app.services import settings as settings_svc
from app.services import timing
from app.services.cloud import SYNC_SETTINGS
from app.services.menu import menu_payload
from app.timeutil import local_day_bounds_utc, now_local, now_utc

log = logging.getLogger("uvicorn.error")
VERSION = "etapa7"


class SyncError(Exception):
    pass


class CloudClient:
    """HTTP klient na cloud (štandardná knižnica – žiadna ďalšia závislosť)."""

    def __init__(self, base_url: str, token: str):
        self.base = base_url.rstrip("/")
        self.token = token

    def request(self, method: str, path: str, body: dict, timeout: float) -> dict:
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method=method, headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {self.token}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise SyncError(f"cloud odpovedal {e.code}: {e.read()[:200]!r}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise SyncError(f"cloud nedostupný: {e}") from e


@dataclass
class SyncState:
    menu_hash: str | None = None
    updates_since: datetime | None = None
    acks: list[dict] = field(default_factory=list)
    connected: bool = False
    last_ok_at: datetime | None = None
    last_error: str = ""
    delivered: int = 0


state = SyncState()  # stav pre zobrazenie na pulte („Web: spojené“)


def _menu_body(db: Session) -> tuple[dict, str]:
    s = settings_svc.get_all(db)
    body = {**menu_payload(db), "settings": {k: s[k] for k in SYNC_SETTINGS}}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return body, digest


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _updates(db: Session, since: datetime | None) -> list[dict]:
    q = db.query(Order).filter(Order.source == "web")
    if since is None:  # po štarte pošleme stav všetkých dnešných webových objednávok
        q = q.filter(Order.created_at >= local_day_bounds_utc(now_local().date())[0])
    else:
        q = q.filter(Order.updated_at >= since)
    return [{"id": o.id, "status": o.status, "daily_number": o.daily_number,
             "requested_time": _iso(o.requested_time), "estimated_time": _iso(o.estimated_time),
             "proposed_time": _iso(o.proposed_time)} for o in q.all()]


def receive(db: Session, order_id: str, payload: str) -> tuple[dict, Order | None]:
    """Vytvorí webovú objednávku lokálne. Vráti (ack, nová objednávka alebo None)."""
    if db.get(Order, order_id) is not None:
        return {"id": order_id, "ok": True}, None  # už ju máme – len znova potvrdíme
    try:
        data = OrderIn.model_validate_json(payload)
        order = order_svc.create_order(db, data, created_by="web", order_id=order_id)
    except (ValidationError, order_svc.OrderError) as e:
        db.rollback()
        msg = str(e) if isinstance(e, order_svc.OrderError) else "Neplatné dáta objednávky"
        log.warning("Webovú objednávku %s sa nepodarilo prijať: %s", order_id, msg)
        return {"id": order_id, "ok": False, "error": msg}, None
    return {"id": order_id, "ok": True}, order


def sync_once(session_factory: Callable[[], Session], client: CloudClient, st: SyncState, wait: float) -> int:
    """Jedno kolo synchronizácie. Vráti počet nových objednávok. Pri chybe vyhodí SyncError."""
    with session_factory() as db:
        body, digest = _menu_body(db)
        if digest != st.menu_hash:
            client.request("PUT", "/sync/menu", body, timeout=30)
            st.menu_hash = digest
            log.info("Menu odoslané do cloudu (%d pízz)", len(body["pizzas"]))
        started = now_utc()
        updates = _updates(db, st.updates_since)
        hb = {"accepting": settings_svc.get(db, "prijimame_web_objednavky"),
              "queue_pizzas": timing.pizzas_in_kitchen(db), "version": VERSION}

    acks = list(st.acks)
    resp = client.request("POST", "/sync/poll", {"heartbeat": hb, "acks": acks, "updates": updates, "wait": wait},
                          timeout=wait + 15)
    # cloud ich prijal – nabudúce už neposielať
    st.acks = st.acks[len(acks):]
    st.updates_since = started - timedelta(seconds=1)

    new = 0
    for item in resp.get("orders", []):
        with session_factory() as db:
            ack, order = receive(db, item["id"], item["payload"])
            st.acks.append(ack)
            if order is not None:
                new += 1
                st.delivered += 1
                live.order_changed(order, "created")  # pult zazvoní, kuchyňa ju uvidí
                log.info("Nová webová objednávka #%s", order.daily_number)
    return new


async def run(session_factory: Callable[[], Session], client: CloudClient, wait: float) -> None:
    """Nekonečná slučka na pozadí lokálneho servera."""
    backoff = 2.0
    log.info("Synchronizácia s cloudom: %s", client.base)
    while True:
        try:
            new = await asyncio.to_thread(sync_once, session_factory, client, state, wait)
            if not state.connected:
                log.info("Spojenie s cloudom nadviazané")
            state.connected, state.last_ok_at, state.last_error = True, now_utc(), ""
            backoff = 2.0
            if not new and wait < 5:  # bez long-pollu by slučka bežala naprázdno
                await asyncio.sleep(5 - wait)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # nikdy nespadnúť – pizzeria musí bežať aj bez cloudu
            if state.connected or state.last_error != str(e):
                log.warning("Synchronizácia s cloudom zlyhala: %s", e)
            state.connected, state.last_error = False, str(e)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)
