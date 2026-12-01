"""Foursquare Places provider, with all HTTP mocked (no key / network needed)."""
import asyncio
import os


import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, foursquare, google
from app.main import app

PLACE = {"fsq_place_id": "4b1234567890abcdef123456", "name": "Spice Garden", "latitude": 16.5071, "longitude": 80.6491,
         "categories": [{"fsq_category_id": "x1", "name": "Indian Restaurant", "short_name": "Indian"}],
         "location": {"address": "12 MG Road", "locality": "Vijayawada", "region": "AP", "formatted_address": "12 MG Road, Vijayawada, AP"},
         "distance": 120, "rating": 8.6, "stats": {"total_ratings": 412},
         "hours": {"open_now": True, "display": "Open until 11 PM"}, "price": 2,
         "photos": [{"fsq_photo_id": "p1", "prefix": "https://fastly.4sqi.net/img/general/", "suffix": "/abc_def.jpg", "width": 1920, "height": 1440}]}
VEG = {**PLACE, "fsq_place_id": "4bveg00000000000000abcd", "name": "Green Leaf",
       "categories": [{"fsq_category_id": "x2", "name": "Vegetarian / Vegan Restaurant"}], "rating": 9.2, "photos": []}
BANK = {**PLACE, "fsq_place_id": "4bbank0000000000000abcde", "name": "City Bank", "categories": [{"fsq_category_id": "x3", "name": "Bank"}]}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    google._cache.clear()
    google.RESTAURANTS.clear()
    monkeypatch.setattr(config, "FOURSQUARE_API_KEY", "")
    monkeypatch.setattr(config, "PLACES_PROVIDER", "auto")
    monkeypatch.setattr(config, "FOURSQUARE_PREMIUM", True)
    yield
    google._cache.clear()


def mock_fsq(monkeypatch, handler, key="FSQKEY"):
    real = httpx.AsyncClient
    monkeypatch.setattr(foursquare.httpx, "AsyncClient", lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    monkeypatch.setattr(config, "FOURSQUARE_API_KEY", key)


def ok_handler(calls=None, results=None):
    def h(req):
        if calls is not None:
            calls.append(req)
        if req.url.path == "/places/search":
            return httpx.Response(200, json={"results": results if results is not None else [PLACE, VEG, BANK]})
        return httpx.Response(200, json=PLACE)  # details
    return h


def test_request_shape_headers_params_and_fields(monkeypatch):
    calls = []
    mock_fsq(monkeypatch, ok_handler(calls))
    asyncio.run(foursquare.nearby(16.5062, 80.648, 3000))
    req = calls[0]
    assert req.url.host == "places-api.foursquare.com" and req.url.path == "/places/search"
    assert req.headers["authorization"] == "Bearer FSQKEY" and req.headers["x-places-api-version"] == "2025-06-17"
    q = req.url.params
    assert q["ll"] == "16.5062,80.648" and q["radius"] == "3000" and int(q["limit"]) <= 50 and q["query"] == "restaurant"
    for f in ("fsq_place_id", "name", "latitude", "longitude", "categories", "location", "rating", "photos", "hours"):
        assert f in q["fields"].split(",")


def test_pro_only_mode_skips_premium_fields(monkeypatch):
    calls = []
    mock_fsq(monkeypatch, ok_handler(calls))
    monkeypatch.setattr(config, "FOURSQUARE_PREMIUM", False)
    asyncio.run(foursquare.nearby(16.5, 80.6, 5000))
    fields = calls[0].url.params["fields"].split(",")
    assert "name" in fields and not {"rating", "photos", "hours"} & set(fields)


def test_radius_is_capped_at_api_maximum(monkeypatch):
    calls = []
    mock_fsq(monkeypatch, ok_handler(calls))
    asyncio.run(foursquare.nearby(16.5, 80.6, 500000))
    assert calls[0].url.params["radius"] == "100000"


def test_normalize_maps_fields_scale_photo_and_credit_link(monkeypatch):
    p = foursquare.normalize(PLACE)
    assert p["place_id"] == "fsq-4b1234567890abcdef123456" and p["name"] == "Spice Garden" and p["source"] == "foursquare"
    assert (p["lat"], p["lng"]) == (16.5071, 80.6491)  # top-level latitude/longitude
    assert p["rating"] == 4.3 and p["rating_count"] == 412  # 8.6 / 10 -> 4.3 / 5
    assert p["open_now"] is True and p["price_level"] == 2 and p["address"] == "12 MG Road, Vijayawada, AP"
    assert p["cuisines"] == ["Indian"] and p["pure_veg"] is False
    assert p["photo_url"] == "https://fastly.4sqi.net/img/general/800x600/abc_def.jpg"  # prefix + size + suffix
    assert p["url"] == "https://foursquare.com/v/4b1234567890abcdef123456?ref=door-hub"
    assert foursquare.normalize(VEG)["pure_veg"] is True and foursquare.normalize(VEG)["photo_url"] is None


def test_photo_size_never_exceeds_source_and_rejects_non_https():
    small = {"prefix": "https://x.net/img/", "suffix": "/a.jpg", "width": 640, "height": 480}
    assert foursquare.photo_url(small) == "https://x.net/img/640x480/a.jpg"
    assert foursquare.photo_url({"prefix": "http://x.net/", "suffix": "/a.jpg"}) is None
    assert foursquare.photo_url({"prefix": "javascript:alert(1)//", "suffix": "x"}) is None


def test_non_food_places_dropped_and_malformed_rows_ignored(monkeypatch):
    rows = [PLACE, BANK, {"name": "no id"}, "garbage", {**PLACE, "fsq_place_id": "z" * 12, "latitude": "nan?"}, VEG]
    mock_fsq(monkeypatch, ok_handler(results=rows))
    res = asyncio.run(foursquare.nearby(16.5, 80.6, 3000))
    assert [r["name"] for r in res] == ["Spice Garden", "Green Leaf"]


def test_provider_priority_and_forcing(monkeypatch):
    assert google.active_provider() == "demo"  # OPEN_DATA=0, no keys
    monkeypatch.setattr(config, "FOURSQUARE_API_KEY", "k")
    assert google.active_provider() == "foursquare"
    monkeypatch.setattr(config, "SERVER_KEY", "g")
    assert google.active_provider() == "google"  # Google wins in auto
    monkeypatch.setattr(config, "PLACES_PROVIDER", "foursquare")
    assert google.active_provider() == "foursquare"
    monkeypatch.setattr(config, "PLACES_PROVIDER", "demo")
    assert google.active_provider() == "demo"


def test_end_to_end_listing_menu_and_config(monkeypatch):
    mock_fsq(monkeypatch, ok_handler())
    with TestClient(app) as c:
        assert c.get("/api/config").json()["data_source"] == "foursquare"
        rows = {r["name"]: r for r in c.get("/api/restaurants", params={"lat": 16.5062, "lng": 80.648}).json()}
        assert set(rows) == {"Spice Garden", "Green Leaf"} and {r["source"] for r in rows.values()} == {"foursquare"}
        sg, gl = rows["Spice Garden"], rows["Green Leaf"]
        assert sg["cover"] == "https://fastly.4sqi.net/img/general/800x600/abc_def.jpg" and sg["cover_is_photo"] and sg["rating"] == 4.3
        assert gl["cover"].startswith("https://images.unsplash.com/") and not gl["cover_is_photo"]  # no photo -> curated cover
        assert "top" in gl["tags"] and "veg" in gl["tags"] and gl["pure_veg"]
        m = c.get(f"/api/restaurants/{gl['place_id']}/menu").json()
        assert m["items"] and all(i["veg"] for i in m["items"])  # pure-veg venue -> veg-only menu
        assert m["restaurant"]["url"].startswith("https://foursquare.com/v/")


def test_menu_hydrates_unseen_place_via_details(monkeypatch):
    calls = []
    mock_fsq(monkeypatch, ok_handler(calls))
    with TestClient(app) as c:
        r = c.get("/api/restaurants/fsq-4b1234567890abcdef123456/menu")
        assert r.status_code == 200 and r.json()["restaurant"]["name"] == "Spice Garden"
        assert any(x.url.path == "/places/4b1234567890abcdef123456" for x in calls)
        assert c.get("/api/restaurants/fsq-../etc/menu").status_code == 404


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_auto_mode_falls_back_when_foursquare_fails(monkeypatch, status):
    mock_fsq(monkeypatch, lambda req: httpx.Response(status, json={"message": "Invalid request token."}))
    res = asyncio.run(google.nearby(16.5062, 80.648, 3000))
    assert {p["source"] for p in res} == {"demo"} and len(res) == 5  # app stays usable


def test_forced_foursquare_surfaces_the_error(monkeypatch):
    mock_fsq(monkeypatch, lambda req: httpx.Response(401, json={"message": "Invalid request token."}))
    monkeypatch.setattr(config, "PLACES_PROVIDER", "foursquare")
    with TestClient(app) as c:
        r = c.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6})
        assert r.status_code == 502 and "401" in r.json()["detail"] and "Invalid request token" in r.json()["detail"]


@pytest.mark.parametrize("payload", [[], {"results": "nope"}, {"oops": 1}, {"results": []}])
def test_malformed_payload_falls_back_not_crashes(monkeypatch, payload):
    mock_fsq(monkeypatch, lambda req: httpx.Response(200, json=payload))
    res = asyncio.run(google.nearby(16.5062, 80.648, 3000))
    assert {p["source"] for p in res} == {"demo"}


def test_network_error_falls_back(monkeypatch):
    def boom(req):
        raise httpx.ConnectError("down")
    mock_fsq(monkeypatch, boom)
    assert {p["source"] for p in asyncio.run(google.nearby(16.5062, 80.648, 3000))} == {"demo"}
