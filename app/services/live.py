"""Živé aktualizácie: rozosielanie udalostí pripojeným WebSocket klientom (pult, kuchyňa).

Server posiela len krátky signál „objednávka X sa zmenila“. Stránka si potom aktuálny
obsah načíta cez HTMX, takže stratená správa nič nepokazí (pri ďalšej sa všetko dorovná).

Funguje v rámci jedného procesu – lokálny server beží ako jeden uvicorn worker.
`publish()` sa dá volať z async kódu aj zo sync endpointov (bežia vo vláknach).
"""
import asyncio
import threading
from dataclasses import dataclass, field

from app.models import Order

QUEUE_LIMIT = 100


@dataclass(eq=False)
class Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(QUEUE_LIMIT))

    def _put(self, msg: dict) -> None:
        if self.queue.full():  # pomalý klient – najstaršiu správu zahodíme, aj tak si obsah načíta celý
            self.queue.get_nowait()
        self.queue.put_nowait(msg)


class Hub:
    def __init__(self) -> None:
        self._subs: set[Subscriber] = set()
        self._lock = threading.Lock()

    def subscribe(self) -> Subscriber:
        sub = Subscriber(loop=asyncio.get_running_loop())
        with self._lock:
            self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            self._subs.discard(sub)

    @property
    def count(self) -> int:
        return len(self._subs)

    def publish(self, msg: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        for sub in subs:
            try:
                sub.loop.call_soon_threadsafe(sub._put, msg)
            except RuntimeError:  # slučka klienta už skončila
                self.unsubscribe(sub)


hub = Hub()


def order_changed(order: Order, event: str) -> None:
    """event: 'created' | 'status'. Volať až po commite."""
    hub.publish({
        "type": "order",
        "event": event,
        "id": order.id,
        "daily_number": order.daily_number,
        "status": order.status,
        "order_type": order.type,
        "source": order.source,
    })
