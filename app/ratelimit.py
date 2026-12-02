"""Tiny in-memory sliding-window rate limiter (per client IP). Protects endpoints that spend paid API quota and the
auth routes. Single-process only; behind a reverse proxy, run uvicorn with --proxy-headers so request.client is the real IP."""
import time
from collections import deque

from fastapi import HTTPException, Request

from . import config


class RateLimiter:
    def __init__(self) -> None:
        self.hits: dict[str, deque] = {}

    def hit(self, key: str, limit: int, window: float) -> int:
        """Record a hit. Returns 0 if allowed, else the number of seconds to wait."""
        now = time.monotonic()
        q = self.hits.setdefault(key, deque())
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return max(1, int(window - (now - q[0])) + 1)
        q.append(now)
        if len(self.hits) > 5000:  # bound memory: drop idle keys
            for k in [k for k, v in self.hits.items() if not v or now - v[-1] > window]:
                self.hits.pop(k, None)
        return 0

    def blocked(self, key: str, limit: int, window: float) -> int:
        """Seconds left if `key` already has `limit` hits inside the window (does not record a hit), else 0."""
        now = time.monotonic()
        q = self.hits.get(key)
        if not q:
            return 0
        while q and now - q[0] > window:
            q.popleft()
        return max(1, int(window - (now - q[0])) + 1) if len(q) >= limit else 0

    def clear(self, key: str) -> None:
        self.hits.pop(key, None)

    def reset(self) -> None:
        self.hits.clear()


limiter = RateLimiter()


def limit(bucket: str, n: int, window: float = 60.0):
    """FastAPI dependency: at most `n` calls per `window` seconds per IP for this bucket."""
    def dep(request: Request) -> None:
        if not config.RATE_LIMIT:
            return
        ip = request.client.host if request.client else "?"
        retry = limiter.hit(f"{bucket}:{ip}", n, window)
        if retry:
            raise HTTPException(429, "Too many requests — please slow down and try again shortly.", headers={"Retry-After": str(retry)})
    return dep
