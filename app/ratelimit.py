"""Jednoduché obmedzenie počtu požiadaviek z jednej IP adresy (ochrana verejného API pred spamom).

V pamäti procesu – cloud beží ako jeden proces. Za reverse proxy (Etapa 9) treba brať IP
z hlavičky X-Forwarded-For, ktorú nastaví proxy.
"""
import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self, limit: int, window_s: float):
        self.limit = limit
        self.window = window_s
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            if len(self._hits) > 10_000:  # nedovoliť nekonečný rast pamäte
                for k in [k for k, v in self._hits.items() if not v]:
                    del self._hits[k]
            return True
