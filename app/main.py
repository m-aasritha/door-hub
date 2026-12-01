import asyncio
import hashlib
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import config, google, security, tracking
from .db import Order, SessionLocal, User, init_db
from .menu import menu_for
from .ratelimit import limit

log = logging.getLogger("door-hub")

STATIC = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    resumed = tracking.resume_all()  # orders that were mid-delivery when the server last stopped
    if resumed:
        log.info("resumed %d in-flight order(s)", resumed)
    yield
    for t in list(tracking.hub.tasks.values()):
        t.cancel()


app = FastAPI(title="Door Hub", lifespan=lifespan)


# ---------- auth ----------
class Signup(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=6, max_length=200)


class Login(BaseModel):
    email: str
    password: str


def current_user(authorization: str = Header(default="")) -> User:
    uid = security.read_token(authorization.removeprefix("Bearer ").strip())
    with SessionLocal() as db:
        user = db.get(User, uid) if uid else None
    if not user:
        raise HTTPException(401, "Not authenticated")
    return user


def _auth_payload(u: User) -> dict:
    return {"token": security.make_token(u.id), "user": {"id": u.id, "name": u.name, "email": u.email}}


@app.post("/api/auth/signup", dependencies=[Depends(limit("auth", 10))])
def signup(body: Signup):
    email = body.email.lower()
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.email == email)):
            raise HTTPException(409, "Email already registered")
        u = User(email=email, name=body.name.strip() or "Customer", password_hash=security.hash_password(body.password))
        db.add(u)
        try:
            db.commit()
        except IntegrityError:  # two simultaneous signups for the same email
            raise HTTPException(409, "Email already registered")
        return _auth_payload(u)


@app.post("/api/auth/login", dependencies=[Depends(limit("auth", 10))])
def login(body: Login):
    with SessionLocal() as db:
        u = db.scalar(select(User).where(User.email == body.email.lower()))
    if not u or not security.verify_password(body.password, u.password_hash):
        raise HTTPException(401, "Invalid email or password")
    return _auth_payload(u)


@app.get("/api/me")
def me(user: User = Depends(current_user)):
    return {"id": user.id, "name": user.name, "email": user.email}


# ---------- Google-backed data ----------
@app.get("/api/health")
def health():
    return {"ok": True, "provider": google.active_provider(), "chain": google.provider_chain()}


@app.get("/api/config")
def get_config():
    return {"maps_key": config.BROWSER_KEY or None, "google_live": google.enabled(),
            "data_source": {"osm": "open-data"}.get(google.active_provider(), google.active_provider()),
            "default_location": config.DEFAULT_LOCATION, "max_results": config.MAX_RESULTS, "delivery_fee_paise": config.DELIVERY_FEE_PAISE, "currency": "INR"}


@app.get("/api/restaurants", dependencies=[Depends(limit("search", 60))])
async def restaurants(lat: float = Query(ge=-90, le=90), lng: float = Query(ge=-180, le=180),
                      radius: int = Query(3000, ge=200, le=10000), limit: int = Query(config.MAX_RESULTS, ge=1, le=100)):
    try:
        return await google.nearby(lat, lng, radius, limit)
    except google.GoogleError as e:
        raise HTTPException(502, str(e))


@app.get("/api/restaurants/{place_id}/menu")
async def menu(place_id: str):
    rest = await google.ensure_restaurant(place_id)  # Place Details (New) if unseen
    if not rest:
        raise HTTPException(404, "This restaurant is no longer in the list — please search your area again.")
    return {"restaurant": rest, "items": menu_for(place_id, rest.get("pure_veg", False))}


@app.get("/api/geocode", dependencies=[Depends(limit("geocode", 30))])
async def geocode(address: str = Query(min_length=3, max_length=200)):
    res = await google.geocode(address.strip())  # falls back Google -> Nominatim -> offline anchor, never 502
    if not res:
        raise HTTPException(404, "Address not found — try a nearby landmark or a city name.")
    return res


@app.get("/api/reverse", dependencies=[Depends(limit("reverse", 20))])
async def reverse(lat: float = Query(ge=-90, le=90), lng: float = Query(ge=-180, le=180)):
    addr = await google.reverse_geocode(lat, lng)
    return {"address": addr or f"Pinned location ({lat:.4f}, {lng:.4f})", "resolved": bool(addr), "lat": lat, "lng": lng}


@app.get("/api/photo", dependencies=[Depends(limit("photo", 600))])
async def photo(name: str, request: Request):
    res = await google.photo(name)
    if not res:
        raise HTTPException(404)
    etag = '"' + hashlib.md5(res[0]).hexdigest() + '"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(res[0], media_type=res[1], headers={
        "Cache-Control": "public, max-age=86400, stale-while-revalidate=604800", "ETag": etag})


# ---------- orders ----------
class CartLine(BaseModel):
    item_id: str
    qty: int = Field(ge=1, le=20)


class NewOrder(BaseModel):
    place_id: str = Field(max_length=200)
    items: list[CartLine] = Field(min_length=1, max_length=40)
    address: str = Field(min_length=3, max_length=500)
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3:
            raise ValueError("Delivery address is required")
        return v

    @field_validator("items")
    @classmethod
    def _items(cls, v: list) -> list:
        if sum(i.qty for i in v) > 50:
            raise ValueError("Orders are limited to 50 items")
        return v


def _insert_order(user_id: int, body: NewOrder, rest: dict, lines: list, subtotal: int) -> dict:
    with SessionLocal() as db:
        o = Order(user_id=user_id, place_id=body.place_id, restaurant_name=rest["name"],
                  rest_lat=rest["lat"], rest_lng=rest["lng"], dest_address=body.address,
                  dest_lat=body.lat, dest_lng=body.lng, items_json=json.dumps(lines),
                  total_paise=subtotal + config.DELIVERY_FEE_PAISE)
        db.add(o)
        db.commit()
        return o.to_dict()


@app.post("/api/orders", status_code=201, dependencies=[Depends(limit("order", 20))])
async def create_order(body: NewOrder, user: User = Depends(current_user)):
    rest = await google.ensure_restaurant(body.place_id)  # hydrates via Place Details after a restart/eviction
    if not rest:
        raise HTTPException(404, "This restaurant is no longer in the list — please search your area again.")
    if google.haversine_m((rest["lat"], rest["lng"]), (body.lat, body.lng)) > config.MAX_DELIVERY_KM * 1000:
        raise HTTPException(400, f"Delivery address is more than {config.MAX_DELIVERY_KM} km from this restaurant")
    catalog = {i["id"]: i for i in menu_for(body.place_id, rest.get("pure_veg", False))}
    lines, subtotal = [], 0
    for ln in body.items:  # prices are always taken from the server, never the client
        item = catalog.get(ln.item_id)
        if not item:
            raise HTTPException(400, f"Unknown item {ln.item_id}")
        subtotal += item["price_paise"] * ln.qty
        lines.append({"name": item["name"], "qty": ln.qty, "price_paise": item["price_paise"], "veg": item["veg"]})
    out = await run_in_threadpool(_insert_order, user.id, body, rest, lines, subtotal)  # keep the event loop free
    tracking.start(out["id"])
    return out


@app.get("/api/orders")
def list_orders(user: User = Depends(current_user)):
    with SessionLocal() as db:
        rows = db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.id.desc()).limit(50)).all()
        return [o.to_dict() for o in rows]


@app.get("/api/orders/{order_id}")
def get_order(order_id: int, user: User = Depends(current_user)):
    with SessionLocal() as db:
        o = db.get(Order, order_id)
        if not o or o.user_id != user.id:
            raise HTTPException(404, "Order not found")
        return o.to_dict()


@app.websocket("/ws/orders/{order_id}")
async def order_ws(ws: WebSocket, order_id: int):
    """Live tracking. The client authenticates with its first message, {"type":"auth","token":"<jwt>"}, so the token never
    appears in the URL (and therefore never in access logs). Replies to {"type":"ping"} with {"type":"pong"}."""
    await ws.accept()
    try:
        first = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
        token = first.get("token") if isinstance(first, dict) and first.get("type") == "auth" else None
    except (asyncio.TimeoutError, ValueError, WebSocketDisconnect, RuntimeError):
        token = None
    uid = security.read_token(token) if isinstance(token, str) else None
    with SessionLocal() as db:
        o = db.get(Order, order_id)
        allowed = bool(uid and o and o.user_id == uid)
        status = o.status if o else None
        dest = (o.dest_lat, o.dest_lng) if o else None
    if not allowed:
        try:
            await ws.close(code=4401)
        except RuntimeError:
            pass
        return
    await tracking.hub.attach(order_id, ws)
    if status == "delivered" and order_id not in tracking.hub.state:
        await ws.send_json({"order_id": order_id, "status": "delivered", "status_text": tracking.STATUS_TEXT["delivered"],
                            "eta_seconds": 0, "courier": {"lat": dest[0], "lng": dest[1]}, "route": None})
    elif status != "delivered" and order_id not in tracking.hub.tasks:
        tracking.start(order_id, resume=True)  # a ride that crashed or was never resumed continues from its saved progress
    try:
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive_text(), timeout=90)
            except asyncio.TimeoutError:
                await ws.close(code=1001)  # idle: the client pings every ~25s, so this is a dead connection
                break
            if msg == "ping" or msg.startswith('{"type":"ping"'):
                await ws.send_json({"type": "pong"})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        tracking.hub.disconnect(order_id, ws)


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
