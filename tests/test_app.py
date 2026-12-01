import os

import pytest
from fastapi.testclient import TestClient

from app import google
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def ws_login(ws, token):
    """Authenticate a tracking WebSocket the way the browser does: first message carries the JWT (never the URL)."""
    ws.send_json({"type": "auth", "token": token})


def signup(client, email="a@b.co"):
    r = client.post("/api/auth/signup", json={"email": email, "name": "Ann", "password": "secret1"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_polyline_decode():
    pts = google.decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
    assert pts[0] == pytest.approx((38.5, -120.2), abs=1e-4)
    assert pts[-1] == pytest.approx((43.252, -126.453), abs=1e-3)


def test_auth_flow(client):
    h = signup(client)
    assert client.get("/api/me", headers=h).json()["name"] == "Ann"
    assert client.post("/api/auth/signup", json={"email": "a@b.co", "name": "x", "password": "secret1"}).status_code == 409
    assert client.post("/api/auth/login", json={"email": "a@b.co", "password": "wrong"}).status_code == 401
    assert client.get("/api/me").status_code == 401


def test_order_and_realtime_tracking(client):
    h = signup(client, "b@b.co")
    rests = client.get("/api/restaurants", params={"lat": 37.77, "lng": -122.41}).json()
    assert rests
    pid = rests[0]["place_id"]
    items = client.get(f"/api/restaurants/{pid}/menu").json()["items"]
    r = client.post("/api/orders", headers=h, json={"place_id": pid, "address": "1 Main St", "lat": 16.51, "lng": 80.65,
                                                      "items": [{"item_id": items[0]["id"], "qty": 2}]})
    assert r.status_code == 201
    order = r.json()
    assert order["total_paise"] == items[0]["price_paise"] * 2 + 3500
    token = h["Authorization"].split()[1]
    seen = set()
    with client.websocket_connect(f"/ws/orders/{order['id']}") as ws:
        ws_login(ws, token)
        while True:
            msg = ws.receive_json()
            seen.add(msg["status"])
            if msg["status"] == "delivered":
                break
    assert {"on_the_way", "delivered"} <= seen
    assert msg["route_source"] == "estimate" and msg["distance_m"] > 0


def test_ws_rejects_others(client):
    h = signup(client, "c@b.co")
    with client.websocket_connect("/ws/orders/1") as ws:
        ws.send_json({"type": "auth", "token": "bad"})
        with pytest.raises(Exception):  # server closes with 4401
            ws.receive_json()


def test_bad_item_rejected(client):
    h = signup(client, "d@b.co")
    pid = client.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6}).json()[0]["place_id"]
    r = client.post("/api/orders", headers=h, json={"place_id": pid, "address": "x street", "lat": 16.5, "lng": 80.6,
                                                      "items": [{"item_id": "nope", "qty": 1}]})
    assert r.status_code == 400


def test_tracking_resumes_after_restart(client):
    from app import tracking
    h = signup(client, "e@b.co")
    pid = client.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6}).json()[0]["place_id"]
    items = client.get(f"/api/restaurants/{pid}/menu").json()["items"]
    oid = client.post("/api/orders", headers=h, json={"place_id": pid, "address": "x street", "lat": 16.51, "lng": 80.65,
                                                        "items": [{"item_id": items[0]["id"], "qty": 1}]}).json()["id"]
    token = h["Authorization"].split()[1]
    with client.websocket_connect(f"/ws/orders/{oid}") as ws:
        ws_login(ws, token)
        while ws.receive_json()["status"] != "delivered":
            pass
    # simulate a server restart: in-memory tracking state is gone, DB says delivered
    tracking.hub.state.clear(); tracking.hub.tasks.clear()
    with client.websocket_connect(f"/ws/orders/{oid}") as ws:
        ws_login(ws, token)
        assert ws.receive_json()["status"] == "delivered"


def test_config_is_inr(client):
    cfg = client.get("/api/config").json()
    assert cfg["delivery_fee_paise"] == 3500 and cfg["currency"] == "INR"


def test_demo_restaurants_are_vijayawada(client):
    rests = {r["name"]: r for r in client.get("/api/restaurants", params={"lat": 16.5062, "lng": 80.648}).json()}
    assert set(rests) == {"Babai Hotel Tiffins", "Sweet Magic Sweets & Restaurant", "Minerva Coffee Shop",
                          "Deccan Biryani House", "Ruchi's Coastal Kitchen"}
    assert rests["Babai Hotel Tiffins"]["rating"] == 4.6 and (rests["Babai Hotel Tiffins"]["eta_min"], rests["Babai Hotel Tiffins"]["eta_max"]) == (20, 25)
    assert rests["Deccan Biryani House"]["rating"] == 4.7 and rests["Deccan Biryani House"]["eta_max"] == 40
    assert "biryani" in rests["Deccan Biryani House"]["tags"] and "tiffins" in rests["Minerva Coffee Shop"]["tags"]
    assert "top" in rests["Babai Hotel Tiffins"]["tags"] and "top" not in rests["Minerva Coffee Shop"]["tags"]
    assert all(r["distance_m"] < 2000 for r in rests.values())  # all within ~2 km of Benz Circle


def test_indian_menu_prices_and_veg_flags(client):
    client.get("/api/restaurants", params={"lat": 16.5062, "lng": 80.648})
    def menu(pid):
        return {i["name"]: i for i in client.get(f"/api/restaurants/{pid}/menu").json()["items"]}
    babai, deccan, sweet = menu("demo-babai-hotel"), menu("demo-deccan-biryani"), menu("demo-sweet-magic")
    assert babai["Ghee Karam Dosa"]["price_paise"] == 11000 and babai["Idli Sambar"]["price_paise"] == 7000
    assert babai["Filter Coffee"]["price_paise"] == 5000
    assert deccan["Vijayawada Boneless Chicken Biryani"]["price_paise"] == 32000
    assert sweet["Paneer Butter Masala"]["price_paise"] == 26000 and sweet["Garlic Naan"]["price_paise"] == 6500
    assert sweet["Andhra Veg Thali"]["price_paise"] == 21000 and sweet["Gulab Jamun"]["price_paise"] == 8000
    for m in (babai, deccan, sweet):
        assert all(isinstance(i["veg"], bool) for i in m.values())
    assert deccan["Vijayawada Boneless Chicken Biryani"]["veg"] is False and babai["Ghee Karam Dosa"]["veg"] is True
    rests = {r["place_id"]: r for r in client.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6}).json()}
    assert rests["demo-babai-hotel"]["pure_veg"] and not rests["demo-deccan-biryani"]["pure_veg"]


def test_generated_menu_for_unknown_place_is_stable_and_veg_only_works():
    from app.menu import menu_for
    assert menu_for("ChIJabc") == menu_for("ChIJabc")
    assert all(i["veg"] for i in menu_for("ChIJabc", veg_only=True))
    assert all(i["price_paise"] % 100 == 0 and i["price_paise"] > 0 for i in menu_for("ChIJxyz"))


def test_far_delivery_address_rejected(client):
    h = signup(client, "far@b.co")
    pid = client.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6}).json()[0]["place_id"]
    item = client.get(f"/api/restaurants/{pid}/menu").json()["items"][0]["id"]
    r = client.post("/api/orders", headers=h, json={"place_id": pid, "address": "San Francisco", "lat": 37.78,
                                                      "lng": -122.42, "items": [{"item_id": item, "qty": 1}]})
    assert r.status_code == 400 and "km" in r.json()["detail"]


def test_veg_tag_only_for_menus_without_non_veg(client):
    rests = {r["place_id"]: r for r in client.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6}).json()}
    pure = sorted(pid for pid, r in rests.items() if "veg" in r["tags"])
    assert pure == ["demo-babai-hotel", "demo-minerva-coffee"]
    assert all(r["pure_veg"] == ("veg" in r["tags"]) for r in rests.values())
