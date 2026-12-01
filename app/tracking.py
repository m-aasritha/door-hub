"""Real-time order tracking: a simulated courier moves along a real route, pushed to clients over WebSockets.

Reliability properties:
  * orders still active after a server restart are resumed at startup from their persisted status/ETA (no stale
    "Order Placed" rows, no ride restarting from the beginning);
  * a failing step (route lookup, DB write) can never leave an order stuck: routes fall back to an estimated arc and
    errors are logged, not swallowed;
  * finished orders are evicted from memory after a short grace period."""
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from fastapi import WebSocket
from sqlalchemy import select

from . import config, google
from .db import Order, SessionLocal

log = logging.getLogger("door-hub")
GRACE_SECONDS = 600  # keep a finished order's last state in memory this long, then evict
STALE_AFTER = timedelta(hours=2)  # an unfinished order this old is closed out instead of re-simulated
STATUS_TEXT = {"placed": "Order placed — waiting for the restaurant to accept",
               "preparing": "The restaurant is preparing your food",
               "on_the_way": "Your courier is on the way",
               "delivered": "Delivered — enjoy your meal!"}


class Hub:
    def __init__(self) -> None:
        self.clients: dict[int, set[WebSocket]] = {}
        self.state: dict[int, dict] = {}
        self.tasks: dict[int, asyncio.Task] = {}
        self.routes: dict[int, list] = {}

    async def attach(self, order_id: int, ws: WebSocket) -> None:
        """Register an already-accepted, authenticated socket and replay the latest state (incl. the route)."""
        self.clients.setdefault(order_id, set()).add(ws)
        if order_id in self.state:
            await ws.send_json({**self.state[order_id], "route": self.routes.get(order_id)})

    def disconnect(self, order_id: int, ws: WebSocket) -> None:
        subs = self.clients.get(order_id)
        if subs is not None:
            subs.discard(ws)
            if not subs:
                self.clients.pop(order_id, None)

    async def publish(self, order_id: int, msg: dict) -> None:
        self.state[order_id] = msg
        for ws in list(self.clients.get(order_id, ())):
            try:
                await ws.send_json(msg)
            except Exception:
                self.disconnect(order_id, ws)

    def forget(self, order_id: int) -> None:
        self.state.pop(order_id, None)
        self.routes.pop(order_id, None)
        self.tasks.pop(order_id, None)

    def reset(self) -> None:
        self.clients.clear(); self.state.clear(); self.routes.clear(); self.tasks.clear()


hub = Hub()


def _set_status(order_id: int, status: str, eta: int) -> None:
    with SessionLocal() as db:
        o = db.get(Order, order_id)
        if o:
            o.status, o.eta_seconds = status, eta
            db.commit()


async def _persist(order_id: int, status: str, eta: int) -> None:
    try:
        await asyncio.to_thread(_set_status, order_id, status, eta)  # off the event loop; a DB hiccup must not kill the ride
    except Exception:
        log.exception("could not persist status for order %s", order_id)


async def run_delivery(order_id: int, resume: bool = False) -> None:
    with SessionLocal() as db:
        o = db.get(Order, order_id)
        if not o or o.status == "delivered":
            return
        origin, dest = (o.rest_lat, o.rest_lng), (o.dest_lat, o.dest_lng)
        status0, eta0 = o.status, o.eta_seconds
    try:
        rt = await google.route(origin, dest)
    except Exception:
        log.exception("route lookup failed for order %s; using an estimated path", order_id)
        rt = google._curved_route(origin, dest)
    pts, total = rt["points"], max(int(rt["duration_s"]), 1)
    sp = max(config.SIM_SPEED, 0.01)
    ticks = max(len(pts) - 1, 1)
    step_s = max(total, 30) / ticks / sp  # seconds between position updates
    hub.routes[order_id] = [list(p) for p in pts]

    async def emit(status: str, eta: int, pos=None, with_route=False, persist=True):
        if persist:
            await _persist(order_id, status, eta)
        await hub.publish(order_id, {
            "order_id": order_id, "status": status, "status_text": STATUS_TEXT[status], "eta_seconds": eta,
            "courier": {"lat": pos[0], "lng": pos[1]} if pos else None,
            "route": hub.routes[order_id] if with_route else None,
            "distance_m": rt["distance_m"], "route_source": rt.get("source"),
            "interval_ms": round(step_s * 1000) if status == "on_the_way" else None})

    start_i = 0
    if resume and status0 == "on_the_way":  # continue from where the persisted ETA says the courier was
        start_i = min(ticks, max(0, round((1 - min(max(eta0, 0), total) / total) * ticks)))
    if status0 == "placed":
        await emit("placed", total + 900, with_route=True)
        await asyncio.sleep(5 / sp)
        status0 = "preparing"
    if status0 == "preparing":
        await emit("preparing", total + 600, with_route=True)
        await asyncio.sleep((5 if resume else 20) / sp)
    for i in range(start_i, len(pts)):
        eta = round(total * (1 - i / ticks))
        await emit("on_the_way", eta, pts[i], with_route=(i == start_i), persist=(i == start_i or i % 5 == 0))
        await asyncio.sleep(step_s)
    await emit("delivered", 0, pts[-1])
    asyncio.get_running_loop().call_later(GRACE_SECONDS, hub.forget, order_id)  # evict: memory must not grow forever


def _finished(order_id: int, task: asyncio.Task) -> None:
    if hub.tasks.get(order_id) is task:
        hub.tasks.pop(order_id, None)  # lets the next WebSocket connect restart a ride that crashed
    if not task.cancelled() and task.exception():
        log.error("delivery task for order %s crashed", order_id, exc_info=task.exception())


def start(order_id: int, resume: bool = False) -> None:
    if order_id in hub.tasks and not hub.tasks[order_id].done():
        return
    task = asyncio.create_task(run_delivery(order_id, resume))
    hub.tasks[order_id] = task
    task.add_done_callback(lambda t, oid=order_id: _finished(oid, t))


def resume_all() -> int:
    """At startup: resume orders that were mid-delivery when the server stopped. Anything older than STALE_AFTER is closed
    out as delivered (a simulated ride would long be over), so the list never shows ancient "Preparing" orders."""
    now, n = datetime.now(timezone.utc), 0
    with SessionLocal() as db:
        for o in db.scalars(select(Order).where(Order.status != "delivered")).all():
            created = o.created_at if o.created_at.tzinfo else o.created_at.replace(tzinfo=timezone.utc)
            if now - created > STALE_AFTER:
                o.status, o.eta_seconds = "delivered", 0
            else:
                start(o.id, resume=True)
                n += 1
        db.commit()
    return n
