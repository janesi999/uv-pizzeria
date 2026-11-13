"""WebSocket /ws – živé aktualizácie pre pult a kuchyňu."""
import asyncio
import contextlib

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from app.db import get_db
from app.services.live import hub
from app.web_auth import ws_user

router = APIRouter(tags=["live"])

PING_SECONDS = 25  # udrží spojenie cez Wi-Fi / proxy a klient spozná výpadok


@router.websocket("/ws")
async def ws(websocket: WebSocket, db: Session = Depends(get_db)) -> None:
    user = ws_user(websocket, db)
    db.close()  # spojenie môže trvať hodiny – nedržať otvorenú transakciu v SQLite
    await websocket.accept()
    if user is None:
        # 4401 = nie je prihlásený → klient obnoví stránku a dostane sa na prihlásenie.
        # (zatvorenie pred accept by prehliadač videl len ako 1006 bez kódu)
        await websocket.close(code=4401)
        return
    sub = hub.subscribe()

    async def pump() -> None:
        await websocket.send_json({"type": "hello"})
        while True:
            try:
                msg = await asyncio.wait_for(sub.queue.get(), PING_SECONDS)
            except TimeoutError:
                msg = {"type": "ping"}
            await websocket.send_json(msg)

    sender = asyncio.create_task(pump())
    try:
        while True:  # klient nič neposiela; čítame len kvôli zisteniu odpojenia
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        hub.unsubscribe(sub)
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sender
