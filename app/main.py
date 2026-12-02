import asyncio
import hashlib
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import config, contacts, google, notify, security, tracking
from . import twofactor as tf
from .db import Order, SessionLocal, User, init_db
from .menu import menu_for
from .ratelimit import limit, limiter

log = logging.getLogger("door-hub")

STATIC = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    if not config.AUTH_REQUIRE_2FA:
        log.warning("AUTH_REQUIRE_2FA=0: two-step verification is OFF; accounts sign in with email/phone + password only.")
    elif not (notify.email_configured() or notify.sms_configured() or config.AUTH_DEV_MODE):
        log.warning("Two-step verification cannot send codes: no SMTP_*/TWILIO_* settings and AUTH_DEV_MODE is off, so sign-up and "
                    "login will be refused. For localhost set AUTH_DEV_MODE=1 (run.bat does); for real use configure SMTP_*/TWILIO_*.")
    resumed = tracking.resume_all()  # orders that were mid-delivery when the server last stopped
    if resumed:
        log.info("resumed %d in-flight order(s)", resumed)
    yield
    for t in list(tracking.hub.tasks.values()):
        t.cancel()


app = FastAPI(title="Door Hub", lifespan=lifespan)


# ---------- auth (two steps: password, then a one-time code by email or SMS) ----------
class Signup(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=255)
    phone: str | None = Field(default=None, max_length=40)
    password: str = Field(min_length=6, max_length=200)
    channel: Literal["email", "sms"] = "email"  # where to send the code


class Login(BaseModel):
    identifier: str | None = Field(default=None, max_length=255)  # email or phone number
    email: str | None = Field(default=None, max_length=255)       # older clients
    password: str = Field(max_length=200)
    channel: Literal["email", "sms"] | None = None


class Verify(BaseModel):
    challenge_id: str = Field(max_length=64)
    code: str = Field(min_length=4, max_length=10)


class Resend(BaseModel):
    challenge_id: str = Field(max_length=64)
    channel: Literal["email", "sms"] | None = None


LOCAL_HINT = ("Verification codes aren't set up. Running on your own computer? Start the app with run.bat (or run.sh), or set "
              "AUTH_DEV_MODE=1 in .env and restart, to see codes on screen. To send real codes, set SMTP_* / TWILIO_* in .env.")
PUBLIC_MSG = "We can't send verification codes right now. Please try again later."


def _is_local(request: Request) -> bool:
    """True only for a browser talking straight to a server on the same machine (loopback address, localhost Host header,
    no proxy headers). Used just to decide how helpful an error message may be; it never unlocks anything."""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower() if not (request.headers.get("host") or "").startswith("[") \
        else (request.headers.get("host") or "").split("]")[0].strip("[]").lower()
    return bool(request.client and request.client.host in ("127.0.0.1", "::1") and host in ("localhost", "127.0.0.1", "::1")
                and not any(h in request.headers for h in ("x-forwarded-for", "forwarded", "x-real-ip")))


def _fail(e: tf.AuthError, request: Request | None = None) -> HTTPException:
    detail = e.detail
    if e.status == 503:  # delivery not configured: tell a developer how to fix it, tell a customer nothing technical
        detail = LOCAL_HINT if request is not None and _is_local(request) else PUBLIC_MSG
    return HTTPException(e.status, detail, headers={"Retry-After": str(e.retry_after)} if e.retry_after else None)


def current_user(authorization: str = Header(default="")) -> User:
    uid = security.read_token(authorization.removeprefix("Bearer ").strip())
    with SessionLocal() as db:
        user = db.get(User, uid) if uid else None
    if not user:
        raise HTTPException(401, "Not authenticated")
    return user


def _public(u: User) -> dict:
    return {"id": u.id, "name": u.name, "email": u.email, "phone": contacts.mask_phone(u.phone) if u.phone else None,
            "email_verified": u.email_verified, "phone_verified": u.phone_verified}


_DUMMY_HASH = security.hash_password("not-a-real-password")  # lets unknown accounts cost the same time as known ones


@app.post("/api/auth/signup", dependencies=[Depends(limit("auth", 20))])
def signup(body: Signup, request: Request):
    """Step 1 of sign-up: create the (unverified) account and send a code. The session starts only after /api/auth/verify."""
    email = body.email.lower().strip()
    phone = contacts.normalize_phone(body.phone) if body.phone and body.phone.strip() else None
    if body.phone and body.phone.strip() and not phone:
        raise HTTPException(422, "Enter a valid phone number, e.g. +91 98765 43210.")
    if body.channel == "sms" and not phone:
        raise HTTPException(422, "Add a phone number to receive the code by SMS.")
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        # With 2FA off nothing is ever "verified", so an existing account must NEVER be overwritten (that would be a takeover).
        if user and (not config.AUTH_REQUIRE_2FA or user.email_verified or user.phone_verified):
            raise HTTPException(409, "An account with this email already exists. Please log in.")
        if phone:
            other = db.scalar(select(User).where(User.phone == phone))
            if other and (not user or other.id != user.id):
                if not config.AUTH_REQUIRE_2FA or other.phone_verified or other.email_verified:
                    raise HTTPException(409, "That phone number is already registered. Please log in.")
                other.phone = None  # an abandoned, never-verified sign-up: release the number
                db.flush()
        name, pw = body.name.strip() or "Customer", security.hash_password(body.password)
        if user:  # never-verified earlier attempt (cannot log in): safe to replace its details
            user.name, user.password_hash, user.phone = name, pw, phone
        else:
            user = User(email=email, name=name, password_hash=pw, phone=phone)
            db.add(user)
        try:
            db.commit()
        except IntegrityError:
            raise HTTPException(409, "An account with this email already exists. Please log in.")
        if not config.AUTH_REQUIRE_2FA:  # credentials-only install: the account is created and the session starts now
            return {"token": security.make_token(user.id, mfa=False), "user": _public(user)}
        try:
            ch, code, via = tf.issue(db, user, "signup", body.channel)
        except tf.AuthError as e:
            raise _fail(e, request)
        return tf.describe(ch, user, via, code)


@app.post("/api/auth/login", dependencies=[Depends(limit("auth", 20))])
def login(body: Login, request: Request):
    """Step 1 of login: check the password, then send a code. No session is issued here."""
    ident = (body.identifier or body.email or "").strip()
    if not ident:
        raise HTTPException(422, "Enter your email or phone number.")
    lock = f"login:{ident.lower()}"
    wait = limiter.blocked(lock, 5, 900)  # five wrong passwords lock this account for 15 minutes
    if wait:
        raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.", headers={"Retry-After": str(wait)})
    with SessionLocal() as db:
        user = None
        if "@" in ident:
            user = db.scalar(select(User).where(User.email == ident.lower()))
        else:
            phone = contacts.normalize_phone(ident)
            if phone:  # a phone is a valid login id once verified (2FA on); with 2FA off nothing is verified, and numbers are unique
                q = select(User).where(User.phone == phone)
                user = db.scalar(q.where(User.phone_verified == True) if config.AUTH_REQUIRE_2FA else q)  # noqa: E712
        ok = security.verify_password(body.password, user.password_hash if user else _DUMMY_HASH) and user is not None
        if not ok:
            limiter.hit(lock, 5, 900)
            raise HTTPException(401, "Invalid email/phone or password")
        limiter.clear(lock)
        if not config.AUTH_REQUIRE_2FA:  # credentials validated: that is the whole login on a credentials-only install
            return {"token": security.make_token(user.id, mfa=False), "user": _public(user)}
        chans = tf.available_channels(user, "login")
        if not chans:
            raise _fail(tf.AuthError(503, "delivery not configured"), request)
        channel = body.channel if body.channel in chans else ("sms" if user.phone_verified and not user.email_verified and "sms" in chans else chans[0])
        try:
            ch, code, via = tf.issue(db, user, "login", channel)
        except tf.AuthError as e:
            raise _fail(e, request)
        return tf.describe(ch, user, via, code)


@app.post("/api/auth/verify", dependencies=[Depends(limit("verify", 20))])
def verify_code(body: Verify, request: Request):
    """Step 2: the one-time code. Success completes sign-up/login and returns the session token."""
    with SessionLocal() as db:
        try:
            user = tf.verify(db, body.challenge_id, body.code)
        except tf.AuthError as e:
            raise _fail(e, request)
        return {"token": security.make_token(user.id), "user": _public(user)}


@app.post("/api/auth/resend", dependencies=[Depends(limit("resend", 10))])
def resend_code(body: Resend, request: Request):
    """New code for the same challenge (30 s cooldown, max 3), optionally switching between email and SMS."""
    with SessionLocal() as db:
        try:
            ch, user, code, via = tf.resend(db, body.challenge_id, body.channel)
        except tf.AuthError as e:
            raise _fail(e, request)
        return tf.describe(ch, user, via, code)


@app.get("/api/me")
def me(user: User = Depends(current_user)):
    return _public(user)


# ---------- Google-backed data ----------
@app.get("/api/health")
def health():
    return {"ok": True, "provider": google.active_provider(), "chain": google.provider_chain()}


@app.get("/api/config")
def get_config():
    return {"maps_key": config.BROWSER_KEY or None, "google_live": google.enabled(),
            "data_source": {"osm": "open-data"}.get(google.active_provider(), google.active_provider()),
            "two_factor": config.AUTH_REQUIRE_2FA, "default_location": config.DEFAULT_LOCATION, "max_results": config.MAX_RESULTS, "delivery_fee_paise": config.DELIVERY_FEE_PAISE, "currency": "INR"}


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
