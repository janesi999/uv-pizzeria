"""WebSocket /ws – živé aktualizácie pre pult a kuchyňu."""
import asyncio
import contextlib

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.services.live import hub

router = APIRouter(tags=["live"])

PING_SECONDS = 25  # udrží spojenie cez Wi-Fi / proxy a klient spozná výpadok


@router.websocket("/ws")
async def ws(websocket: WebSocket) -> None:
    await websocket.accept()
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
