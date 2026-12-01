"""Regression tests for the audit fixes: config parsing, fallbacks, timestamps, tracking resume/eviction, WS auth, limits."""
import asyncio
import importlib
import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, google, osm, tracking
from app.db import Order, SessionLocal
from app.main import app


def signup(c, email):
    r = c.post("/api/auth/signup", json={"email": email, "name": "T", "password": "secret1"})
    assert r.status_code == 200, r.text
    return r.json()["token"], {"Authorization": f"Bearer {r.json()['token']}"}


def place_order(c, h, lat=16.51, lng=80.65):
    pid = c.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6}).json()[0]["place_id"]
    item = c.get(f"/api/restaurants/{pid}/menu").json()["items"][0]
    r = c.post("/api/orders", headers=h, json={"place_id": pid, "address": "1 Test Road", "lat": lat, "lng": lng,
                                               "items": [{"item_id": item["id"], "qty": 2}]})
    assert r.status_code == 201, r.text
    return r.json(), item


# ---------------- config ----------------
def reload_config(monkeypatch, tmp_path, env_text, **env):
    for k in ("GOOGLE_MAPS_SERVER_KEY", "FOURSQUARE_API_KEY", "SECRET_KEY", "MAX_RESULTS", "DEFAULT_LAT", "SIM_SPEED"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    (tmp_path / ".env").write_bytes(env_text)
    monkeypatch.setattr("pathlib.Path.resolve", lambda self: tmp_path / "app" / "config.py" if self.name == "config.py" else self, raising=False)
    import app.config as cfg
    monkeypatch.setattr(cfg, "ROOT", tmp_path)
    cfg._load_dotenv()
    return cfg


def test_dotenv_handles_bom_quotes_comments_export(monkeypatch, tmp_path):
    import os
    for k in ("GOOGLE_MAPS_SERVER_KEY", "FOURSQUARE_API_KEY", "GOOGLE_MAPS_BROWSER_KEY"):
        monkeypatch.delenv(k, raising=False)
    (tmp_path / ".env").write_bytes('﻿GOOGLE_MAPS_SERVER_KEY="AIzaQUOTED"\r\nexport FOURSQUARE_API_KEY=fsq123 # my key\r\n# comment\r\nGOOGLE_MAPS_BROWSER_KEY=\'brw\'\r\n'.encode("utf-8"))
    monkeypatch.setattr(config, "ROOT", tmp_path)
    config._load_dotenv()
    assert os.environ["GOOGLE_MAPS_SERVER_KEY"] == "AIzaQUOTED"  # first line survives the BOM; quotes stripped
    assert os.environ["FOURSQUARE_API_KEY"] == "fsq123"  # inline comment removed
    assert os.environ["GOOGLE_MAPS_BROWSER_KEY"] == "brw"


def test_bad_numeric_env_never_crashes_startup(monkeypatch):
    monkeypatch.setenv("MAX_RESULTS", "abc")
    monkeypatch.setenv("DEFAULT_LAT", "999")
    monkeypatch.setenv("SIM_SPEED", "-3")
    assert config._num("MAX_RESULTS", 40, 1, 100, cast=int) == 40
    assert config._num("DEFAULT_LAT", 16.5, -90, 90) == 16.5
    assert config._num("SIM_SPEED", 1.0, lo=0.01) == 1.0


def test_placeholder_secret_is_not_used_and_generated_one_persists(monkeypatch, tmp_path):
    monkeypatch.setenv("SECRET_KEY", "change-me")
    monkeypatch.setattr(config, "ROOT", tmp_path)
    first = config._secret()
    assert first != "change-me" and len(first) >= 32
    assert config._secret() == first  # persisted -> logins survive a restart
    assert (tmp_path / ".secret_key").read_text().strip() == first
    monkeypatch.setenv("SECRET_KEY", "my-real-secret-value")
    assert config._secret() == "my-real-secret-value"


# ---------------- timestamps ----------------
def test_order_timestamps_are_utc_with_offset_when_read_back():
    with TestClient(app) as c:
        _, h = signup(c, "ts@x.co")
        place_order(c, h)
        v = c.get("/api/orders", headers=h).json()[0]["created_at"]  # loaded from SQLite (naive) -> must still say UTC
        assert v.endswith("Z")
        assert abs(datetime.fromisoformat(v.replace("Z", "+00:00")) - datetime.now(timezone.utc)) < timedelta(minutes=2)


# ---------------- fallbacks ----------------
class Boom:
    status_code = 403
    text = '{"error":{"message":"billing not enabled"}}'
    headers: dict = {}
    def json(self): return {"status": "REQUEST_DENIED", "error_message": "billing"}


def break_google(monkeypatch):
    class C:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, *a, **k): return Boom()
        async def get(self, *a, **k): return Boom()
    monkeypatch.setattr(google.httpx, "AsyncClient", C)
    monkeypatch.setattr(config, "SERVER_KEY", "BADKEY")


def test_google_failure_falls_back_instead_of_502(monkeypatch):
    break_google(monkeypatch)
    res = asyncio.run(google.nearby(16.5062, 80.648))
    assert {p["source"] for p in res} == {"demo"} and res[0]["fallback_from"] == "google"
    g = asyncio.run(google.geocode("Benz Circle, Vijayawada"))
    assert g["demo"] and g["source"] == "demo"  # geocoding no longer raises when Google rejects the key


def test_forced_google_still_surfaces_its_error(monkeypatch):
    break_google(monkeypatch)
    monkeypatch.setattr(config, "PLACES_PROVIDER", "google")
    with TestClient(app) as c:
        r = c.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6})
        assert r.status_code == 502 and "403" in r.json()["detail"]


def test_api_returns_fallback_flag_end_to_end(monkeypatch):
    break_google(monkeypatch)
    with TestClient(app) as c:
        rows = c.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6}).json()
        assert rows and rows[0]["source"] == "demo" and rows[0]["fallback_from"] == "google"
        assert c.get("/api/geocode", params={"address": "Benz Circle"}).status_code == 200


def _mock_osm(monkeypatch, handler):
    async def _client():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), headers=osm.HEADERS)
    monkeypatch.setattr(osm, "_client", _client)
    monkeypatch.setattr(config, "OPEN_DATA", True)


def test_overpass_results_are_sorted_by_distance_not_id(monkeypatch):
    # 200 far venues come first by id; the 3 nearest have the highest ids. A server-side cut-off by id would lose them.
    els = [{"type": "node", "id": i, "lat": 16.5 + 0.02 + i * 1e-5, "lon": 80.6, "tags": {"amenity": "restaurant", "name": f"Far {i}"}} for i in range(1, 201)]
    els += [{"type": "node", "id": 900 + i, "lat": 16.5 + i * 1e-5, "lon": 80.6, "tags": {"amenity": "restaurant", "name": f"Near {i}"}} for i in range(3)]
    _mock_osm(monkeypatch, lambda r: httpx.Response(200, json={"elements": els}) if "interpreter" in str(r.url) else httpx.Response(429))
    res = asyncio.run(google.nearby(16.5, 80.6, 5000, limit=3))
    assert [p["name"] for p in res] == ["Near 0", "Near 1", "Near 2"]


def test_circuit_breaker_skips_open_data_after_total_failure(monkeypatch):
    calls = []

    def down(req):
        calls.append(str(req.url))
        raise httpx.ConnectError("down")
    _mock_osm(monkeypatch, down)
    assert {p["source"] for p in asyncio.run(google.nearby(16.5, 80.6))} == {"demo"}
    n = len(calls)
    assert n > 0
    t = time.monotonic()
    assert {p["source"] for p in asyncio.run(google.nearby(17.1, 81.2))} == {"demo"}  # different area: not served from cache
    assert len(calls) == n and time.monotonic() - t < 1  # no new network attempts while the breaker is open
    monkeypatch.setattr(osm, "_down_until", 0.0)  # cooldown over -> tries again
    asyncio.run(google.nearby(17.2, 81.3))
    assert len(calls) > n


def test_reverse_geocode_endpoint(monkeypatch):
    _mock_osm(monkeypatch, lambda r: httpx.Response(200, json={"display_name": "12, MG Road, Labbipet, Vijayawada Urban, NTR District, Andhra Pradesh, 520010, India",
                                                              "address": {"road": "MG Road", "suburb": "Labbipet", "city": "Vijayawada"}}))
    with TestClient(app) as c:
        r = c.get("/api/reverse", params={"lat": 16.5, "lng": 80.6}).json()
        assert r["resolved"] and r["address"] == "MG Road, Vijayawada"  # street + city, not a house number or a ward name
    monkeypatch.setattr(config, "OPEN_DATA", False)
    with TestClient(app) as c:
        r = c.get("/api/reverse", params={"lat": 12.34567, "lng": 78.9}).json()
        assert not r["resolved"] and "12.3457" in r["address"]  # never the useless literal "Current location"


def test_stores_are_bounded():
    for i in range(google.RESTAURANTS.maxsize + 50):
        google.RESTAURANTS[f"p{i}"] = {"n": i}
    assert len(google.RESTAURANTS) == google.RESTAURANTS.maxsize and "p0" not in google.RESTAURANTS


def test_photo_cache_avoids_repeat_upstream_calls(monkeypatch):
    calls = []

    class C:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url, **k):
            calls.append(url)
            r = httpx.Response(200, content=b"IMG", headers={"content-type": "image/jpeg"})
            return r
    monkeypatch.setattr(google.httpx, "AsyncClient", C)
    monkeypatch.setattr(config, "SERVER_KEY", "K")
    name = "places/ChIJabc123/photos/AAA_bbb"
    assert asyncio.run(google.photo(name)) == (b"IMG", "image/jpeg")
    assert asyncio.run(google.photo(name)) == (b"IMG", "image/jpeg")
    assert len(calls) == 1  # second view is served from cache (no extra billed request)


def test_every_restaurant_has_a_curated_cover_fallback():
    for p in asyncio.run(google.nearby(16.5, 80.6)):
        assert p["cover_fallback"].startswith("https://images.unsplash.com/")


# ---------------- rate limiting ----------------
def test_public_endpoints_are_rate_limited():
    with TestClient(app) as c:
        codes = [c.get("/api/geocode", params={"address": f"Place {i}"}).status_code for i in range(32)]
        assert codes[:30] == [200] * 30 and codes[30] == 429
        r = c.get("/api/geocode", params={"address": "again"})
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
        bad = [c.post("/api/auth/login", json={"email": "no@x.co", "password": "wrongpw"}).status_code for _ in range(12)]
        assert bad[:10] == [401] * 10 and 429 in bad[10:]  # brute-force protection on login


# ---------------- order validation / prices ----------------
def test_order_validation_and_server_side_prices():
    with TestClient(app) as c:
        _, h = signup(c, "v@x.co")
        pid = c.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6}).json()[0]["place_id"]
        items = c.get(f"/api/restaurants/{pid}/menu").json()["items"]
        base = {"place_id": pid, "address": "1 Test Road", "lat": 16.51, "lng": 80.65}
        assert c.post("/api/orders", headers=h, json={**base, "address": "   ", "items": [{"item_id": items[0]["id"], "qty": 1}]}).status_code == 422
        many = [{"item_id": it["id"], "qty": 20} for it in items[:3]]
        assert c.post("/api/orders", headers=h, json={**base, "items": many}).status_code == 422  # > 50 items total
        # a client-sent price is ignored: the total is always rebuilt from the server menu (+ ₹35 fee)
        r = c.post("/api/orders", headers=h, json={**base, "items": [{"item_id": items[0]["id"], "qty": 2, "price_paise": 1}]})
        assert r.status_code == 201 and r.json()["total_paise"] == items[0]["price_paise"] * 2 + 3500
        assert all(line["price_paise"] == items[0]["price_paise"] and isinstance(line["veg"], bool) for line in r.json()["items"])
        assert c.post("/api/orders", headers=h, json={**base, "place_id": "osm-node-0", "items": [{"item_id": "x", "qty": 1}]}).status_code == 404


# ---------------- websocket ----------------
def test_ws_token_in_url_is_not_accepted_and_ping_pong_works():
    with TestClient(app) as c:
        tok, h = signup(c, "w@x.co")
        order, _ = place_order(c, h)
        with c.websocket_connect(f"/ws/orders/{order['id']}?token={tok}") as ws:  # old style: URL token must NOT authenticate
            ws.send_json({"type": "noop"})
            with pytest.raises(Exception):
                ws.receive_json()
        with c.websocket_connect(f"/ws/orders/{order['id']}") as ws:
            ws.send_json({"type": "auth", "token": tok})
            ws.send_text("ping")
            seen = set()
            for _ in range(6):
                seen.add(ws.receive_json().get("type") or "state")
                if {"pong", "state"} <= seen:
                    break
            assert {"pong", "state"} <= seen
        # another user's order is refused
        tok2, _ = signup(c, "w2@x.co")
        with c.websocket_connect(f"/ws/orders/{order['id']}") as ws:
            ws.send_json({"type": "auth", "token": tok2})
            with pytest.raises(Exception):
                ws.receive_json()


def test_state_message_has_status_text_interval_and_route():
    with TestClient(app) as c:
        tok, h = signup(c, "m@x.co")
        order, _ = place_order(c, h)
        with c.websocket_connect(f"/ws/orders/{order['id']}") as ws:
            ws.send_json({"type": "auth", "token": tok})
            msgs = []
            while not msgs or msgs[-1].get("status") != "delivered":
                m = ws.receive_json()
                if "status" in m:
                    msgs.append(m)
        assert [m["status"] for m in msgs[:1]] and msgs[-1]["status_text"].startswith("Delivered")
        otw = [m for m in msgs if m["status"] == "on_the_way"]
        assert otw and all(m["interval_ms"] and m["interval_ms"] > 0 for m in otw)
        assert any(m.get("route") for m in msgs)  # the route was delivered at least once


# ---------------- tracking: restart / failure / eviction ----------------
def test_resume_all_continues_in_flight_orders_and_closes_stale_ones():
    with TestClient(app) as c:
        _, h = signup(c, "r@x.co")
        a, _ = place_order(c, h)
        b, _ = place_order(c, h)
        for _ in range(200):  # let both finish, then fake a crash mid-ride for `a` and an ancient unfinished `b`
            if all(o["status"] == "delivered" for o in c.get("/api/orders", headers=h).json()):
                break
            time.sleep(0.05)
        with SessionLocal() as db:
            oa, ob = db.get(Order, a["id"]), db.get(Order, b["id"])
            oa.status, oa.eta_seconds = "on_the_way", 30
            ob.status, ob.created_at = "preparing", datetime.now(timezone.utc) - timedelta(hours=5)
            db.commit()
    with TestClient(app) as c:  # "restart": lifespan runs resume_all()
        deadline = time.time() + 10
        while time.time() < deadline:
            rows = {o["id"]: o["status"] for o in c.get("/api/orders", headers={"Authorization": "Bearer " + security_token("r@x.co")}).json()}
            if rows[a["id"]] == "delivered":
                break
            time.sleep(0.05)
        assert rows[a["id"]] == "delivered"  # resumed and finished without anyone opening a WebSocket
        assert rows[b["id"]] == "delivered"  # stale order closed out instead of showing "Preparing" forever


def security_token(email):
    from app import security
    with SessionLocal() as db:
        from sqlalchemy import select
        from app.db import User
        return security.make_token(db.scalar(select(User).where(User.email == email)).id)


def test_ride_resumes_from_saved_progress_not_from_the_start(monkeypatch):
    seen = []
    real = tracking.hub.publish

    async def spy(order_id, msg):
        seen.append(msg["status"])
        await real(order_id, msg)
    monkeypatch.setattr(tracking.hub, "publish", spy)
    with TestClient(app) as c:
        tok, h = signup(c, "p@x.co")
        order, _ = place_order(c, h)
        for _ in range(200):
            if c.get("/api/orders", headers=h).json()[0]["status"] == "delivered":
                break
            time.sleep(0.05)
        with SessionLocal() as db:
            o = db.get(Order, order["id"])
            o.status, o.eta_seconds = "on_the_way", 5
            db.commit()
        tracking.hub.reset()  # as if the process had just restarted
        seen.clear()
        with c.websocket_connect(f"/ws/orders/{order['id']}") as ws:  # reconnecting client triggers the resume
            ws.send_json({"type": "auth", "token": tok})
            while ws.receive_json().get("status") != "delivered":
                pass
    assert "delivered" in seen and "placed" not in seen and "preparing" not in seen  # no status regression


def test_route_failure_cannot_strand_an_order(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("routing exploded")
    monkeypatch.setattr(google, "route", boom)
    with TestClient(app) as c:
        _, h = signup(c, "f@x.co")
        order, _ = place_order(c, h)
        for _ in range(200):
            if c.get("/api/orders", headers=h).json()[0]["status"] == "delivered":
                break
            time.sleep(0.05)
        assert c.get("/api/orders", headers=h).json()[0]["status"] == "delivered"


def test_finished_orders_are_evicted_from_memory(monkeypatch):
    monkeypatch.setattr(tracking, "GRACE_SECONDS", 0.05)
    with TestClient(app) as c:
        _, h = signup(c, "e@x.co")
        order, _ = place_order(c, h)
        for _ in range(200):
            if order["id"] not in tracking.hub.state and c.get("/api/orders", headers=h).json()[0]["status"] == "delivered":
                break
            time.sleep(0.05)
        assert order["id"] not in tracking.hub.state and order["id"] not in tracking.hub.routes and order["id"] not in tracking.hub.tasks


def test_geocode_label_is_short_and_readable(monkeypatch):
    _mock_osm(monkeypatch, lambda r: httpx.Response(200, json=[{
        "display_name": "Koramangala, Sri Lakshmi Devi Ward, Bengaluru South City Corporation, Bengaluru, Karnataka, 560034, India",
        "lat": "12.9357", "lon": "77.6240", "address": {"suburb": "Koramangala", "city": "Bengaluru", "state": "Karnataka"}}]))
    g = asyncio.run(google.geocode("Koramangala, Bengaluru"))
    assert g["address"] == "Koramangala, Bengaluru" and "Ward" in g["full_address"] and g["lat"] == 12.9357


def test_results_beyond_the_chosen_radius_are_dropped(monkeypatch):
    # Nominatim's category search uses a square box, so corners can lie beyond the circle the user asked for.
    els = [{"type": "node", "id": 1, "lat": 16.5 + 0.002, "lon": 80.6, "tags": {"amenity": "restaurant", "name": "Close"}},   # ~220 m
           {"type": "node", "id": 2, "lat": 16.5 + 0.040, "lon": 80.6, "tags": {"amenity": "restaurant", "name": "Far"}}]     # ~4.4 km
    _mock_osm(monkeypatch, lambda r: httpx.Response(200, json={"elements": els}) if "interpreter" in str(r.url) else httpx.Response(429))
    assert [p["name"] for p in asyncio.run(google.nearby(16.5, 80.6, 1000))] == ["Close"]
    assert [p["name"] for p in asyncio.run(google.nearby(16.5, 80.6, 5000))] == ["Close", "Far"]
    assert asyncio.run(google.nearby(16.5, 80.6, 200)) == []  # nothing that close: an empty list (UI offers a wider search), not an error
