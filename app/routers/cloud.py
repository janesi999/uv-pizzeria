"""Cloud: verejné API pre web (/api/…) a synchronizácia s pizzeriou (/sync/…, s tajným tokenom)."""
import asyncio
import hmac
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import OutboxOrder
from app.schemas import WebOrderIn
from app.services import cloud
from app.timeutil import now_utc

public = APIRouter(prefix="/api", tags=["web"])
sync = APIRouter(prefix="/sync", tags=["sync"])

MAX_WAIT_S = 25


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def _limit(request: Request, name: str) -> None:
    if not request.app.state.limits[name].allow(_client_ip(request)):
        raise HTTPException(429, "Príliš veľa požiadaviek. Skúste to o chvíľu.")


# ---------- verejné API ----------

@public.get("/stav")
def web_status(request: Request, db: Session = Depends(get_db)) -> dict:
    """Či web práve prijíma objednávky (pizzeria online, zapnuté, otvorené)."""
    _limit(request, "read")
    return cloud.status(db).as_dict()


@public.post("/objednavky")
async def web_order(request: Request, db: Session = Depends(get_db)):
    _limit(request, "order")
    try:
        data = WebOrderIn.model_validate(await request.json())
    except (ValidationError, ValueError) as e:
        msgs = [err["msg"].removeprefix("Value error, ") for err in e.errors()] if isinstance(e, ValidationError) \
            else ["Neplatné dáta"]
        return JSONResponse({"ok": False, "errors": msgs}, status_code=422)
    try:
        row = await run_in_threadpool(cloud.create_web_order, db, data)
    except cloud.CloudError as e:
        return JSONResponse({"ok": False, "errors": [str(e)], "fields": e.fields}, status_code=e.status_code)
    return {"ok": True, "id": row.id, "token": row.token, "total_cents": row.total_cents}


@public.get("/objednavky/{order_id}")
def web_order_status(order_id: str, t: str, request: Request, db: Session = Depends(get_db)) -> dict:
    _limit(request, "read")
    row = db.get(OutboxOrder, order_id)
    if row is None or not hmac.compare_digest(row.token, t):
        raise HTTPException(404, "Objednávka neexistuje")
    return cloud.public_order_status(row)


# ---------- synchronizácia s pizzeriou ----------

def require_sync_token(request: Request) -> None:
    expected = request.app.state.settings.sync_token
    if not expected:
        raise HTTPException(503, "Synchronizácia nie je nastavená (SYNC_TOKEN)")
    got = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(got.encode(), expected.encode()):
        raise HTTPException(401, "Neplatný token")


@sync.put("/menu", dependencies=[Depends(require_sync_token)])
async def sync_menu(request: Request, db: Session = Depends(get_db)) -> dict:
    data = await request.json()
    await run_in_threadpool(cloud.apply_menu, db, data)
    return {"ok": True, "pizzas": len(data.get("pizzas", []))}


@sync.post("/poll", dependencies=[Depends(require_sync_token)])
async def sync_poll(request: Request, db: Session = Depends(get_db)) -> dict:
    """Jedna požiadavka = heartbeat + potvrdenia + zmeny stavov; vráti nové objednávky.

    Ak nič nie je, počká až `wait` sekúnd (long-poll) – nová objednávka tak príde takmer hneď.
    """
    body = await request.json()

    def write() -> None:
        cloud.record_heartbeat(db, body.get("heartbeat") or {})
        cloud.apply_acks(db, body.get("acks") or [])
        cloud.apply_updates(db, body.get("updates") or [])
        cloud.purge_old(db)
        db.commit()

    await run_in_threadpool(write)
    deadline = time.monotonic() + max(0, min(float(body.get("wait") or 0), MAX_WAIT_S))
    while True:
        rows = await run_in_threadpool(cloud.pending, db)
        if rows or time.monotonic() >= deadline or await request.is_disconnected():
            break
        db.rollback()  # ukončí čítaciu transakciu, aby sme videli nové objednávky
        await asyncio.sleep(1)

    def take() -> list[dict]:
        cloud.mark_sent(db, rows)
        db.commit()
        return [{"id": r.id, "payload": r.payload, "created_at": r.created_at.isoformat()} for r in rows]

    return {"orders": await run_in_threadpool(take), "server_time": now_utc().isoformat()}
