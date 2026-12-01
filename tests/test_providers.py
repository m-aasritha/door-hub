"""Google / open-data provider behaviour, with every external HTTP call mocked."""
import asyncio
import os


import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, covers, google, osm
from app.main import app


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    google._cache.clear()
    google.RESTAURANTS.clear()
    osm._geo_cache.clear()
    monkeypatch.setattr(osm, "_last_nominatim", 0.0)
    yield
    google._cache.clear()


def mock_client(monkeypatch, handler):
    async def _client():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), headers=osm.HEADERS)
    monkeypatch.setattr(osm, "_client", _client)
    monkeypatch.setattr(config, "OPEN_DATA", True)


OVERPASS = {"elements": [
    {"type": "node", "id": 1, "lat": 16.5070, "lon": 80.6490, "tags": {"amenity": "restaurant", "name": "Andhra Spice", "cuisine": "indian;regional",
     "addr:street": "MG Road", "addr:housenumber": "12", "diet:vegetarian": "only"}},
    {"type": "way", "id": 2, "center": {"lat": 16.5100, "lon": 80.6500}, "tags": {"amenity": "cafe", "name": "Filter Coffee Corner"}},
    {"type": "node", "id": 3, "lat": 16.5, "lon": 80.6, "tags": {"amenity": "restaurant"}},  # unnamed -> dropped
]}


def test_google_field_mask_has_required_fields():
    for f in ("places.photos", "places.displayName", "places.rating", "places.currentOpeningHours",
              "places.formattedAddress", "places.location"):
        assert f in google.NEARBY_MASK.split(",")
    for f in ("photos", "displayName", "rating", "currentOpeningHours", "formattedAddress", "location"):
        assert f in google.DETAILS_MASK.split(",")


class FakeResp:
    def __init__(self, data, status=200, headers=None, content=b""):
        self._d, self.status_code, self.headers, self.content, self.text = data, status, headers or {}, content, str(data)

    def json(self):
        return self._d


GPLACE = {"id": "ChIJtestPlace0001", "displayName": {"text": "Real Google Cafe"}, "rating": 4.4, "userRatingCount": 321,
          "primaryTypeDisplayName": {"text": "Indian restaurant"}, "formattedAddress": "MG Road, Vijayawada",
          "location": {"latitude": 16.507, "longitude": 80.649}, "currentOpeningHours": {"openNow": True},
          "photos": [{"name": "places/ChIJtestPlace0001/photos/AbC_123-xyz"}, {"name": "places/ChIJtestPlace0001/photos/second"}]}


def fake_google(monkeypatch, calls):
    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, headers=None, **k):
            calls.append(("POST", url, headers, json)); return FakeResp({"places": [GPLACE]})
        async def get(self, url, headers=None, params=None, **k):
            calls.append(("GET", url, headers, params))
            if "/media" in url:
                return FakeResp({}, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8JPEGDATA")
            return FakeResp(GPLACE)
    monkeypatch.setattr(google.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(config, "SERVER_KEY", "TESTKEY")


def test_keyed_nearby_sends_mask_and_maps_photo_rating_hours(monkeypatch):
    calls = []
    fake_google(monkeypatch, calls)
    res = asyncio.run(google.nearby(16.5062, 80.648, 2000))
    method, url, headers, body = calls[0]
    assert url == google.PLACES_NEARBY_URL and headers["X-Goog-FieldMask"] == google.NEARBY_MASK and headers["X-Goog-Api-Key"] == "TESTKEY"
    p = res[0]
    assert p["name"] == "Real Google Cafe" and p["rating"] == 4.4 and p["open_now"] is True and p["address"] == "MG Road, Vijayawada"
    assert p["photo"] == "places/ChIJtestPlace0001/photos/AbC_123-xyz"  # photos[0].name
    assert p["cover"] == "/api/photo?name=places/ChIJtestPlace0001/photos/AbC_123-xyz" and p["cover_is_photo"] and p["source"] == "google"


def test_place_details_hydrates_unknown_restaurant(monkeypatch):
    calls = []
    fake_google(monkeypatch, calls)
    p = asyncio.run(google.place_details("ChIJtestPlace0001"))
    assert calls[0][1] == google.PLACES_DETAILS_URL.format(id="ChIJtestPlace0001") and calls[0][2]["X-Goog-FieldMask"] == google.DETAILS_MASK
    assert p["name"] == "Real Google Cafe" and "ChIJtestPlace0001" in google.RESTAURANTS
    assert asyncio.run(google.place_details("osm-node-1")) is None and asyncio.run(google.place_details("../x")) is None


def test_photo_proxy_endpoint_caches_and_validates(monkeypatch):
    calls = []
    fake_google(monkeypatch, calls)
    with TestClient(app) as c:
        name = "places/ChIJtestPlace0001/photos/AbC_123-xyz"
        r = c.get("/api/photo", params={"name": name})
        assert r.status_code == 200 and r.content == b"\xff\xd8JPEGDATA" and r.headers["content-type"] == "image/jpeg"
        assert "max-age=86400" in r.headers["cache-control"] and "public" in r.headers["cache-control"] and r.headers["etag"]
        media = [x for x in calls if "/media" in x[1]][0]
        assert media[1] == f"https://places.googleapis.com/v1/{name}/media" and media[3]["maxWidthPx"] == 800 and media[3]["key"] == "TESTKEY"
        assert c.get("/api/photo", params={"name": name}, headers={"If-None-Match": r.headers["etag"]}).status_code == 304
        assert c.get("/api/photo", params={"name": "../../etc/passwd"}).status_code == 404
        assert c.get("/api/photo", params={"name": "places/x/photos/y/../z"}).status_code == 404


def test_menu_endpoint_uses_place_details_for_unseen_place(monkeypatch):
    fake_google(monkeypatch, [])
    with TestClient(app) as c:
        r = c.get("/api/restaurants/ChIJtestPlace0001/menu")
        assert r.status_code == 200 and r.json()["restaurant"]["name"] == "Real Google Cafe" and r.json()["items"]


def test_overpass_parsing_and_zero_key_listing(monkeypatch):
    mock_client(monkeypatch, lambda req: httpx.Response(200, json=OVERPASS) if "interpreter" in str(req.url) else httpx.Response(429))
    res = asyncio.run(google.nearby(16.5062, 80.648, 3000))
    names = [p["name"] for p in res]
    assert names == ["Andhra Spice", "Filter Coffee Corner"] and {p["source"] for p in res} == {"openstreetmap"}
    a = res[0]
    assert a["pure_veg"] and "veg" in a["tags"] and a["address"] == "12, MG Road" and a["rating"] is None
    assert a["cover"].startswith("https://images.unsplash.com/") and "ice" not in a["cover"]
    assert res[1]["cover"].startswith("https://images.unsplash.com/") and res[1]["lat"] == 16.51  # way -> center


def test_nominatim_poi_tier_when_overpass_down(monkeypatch):
    def handler(req):
        if "interpreter" in str(req.url):
            return httpx.Response(504, text="busy")
        assert "nominatim" in str(req.url) and req.headers["user-agent"].startswith("door-hub")
        q = req.url.params["q"]
        rows = [{"osm_type": "node", "osm_id": 77, "lat": "16.508", "lon": "80.65", "category": "amenity", "type": "restaurant",
                 "name": "Dolphin's Family Restaurant", "address": {"road": "Benz Circle Flyover", "city": "Vijayawada"},
                 "extratags": {"cuisine": "regional"}}] if q == "restaurant" else []
        return httpx.Response(200, json=rows)
    mock_client(monkeypatch, handler)
    res = asyncio.run(google.nearby(16.5062, 80.648, 3000))
    assert [p["name"] for p in res] == ["Dolphin's Family Restaurant"] and res[0]["place_id"] == "osm-node-77"


def test_everything_offline_falls_back_to_demo_catalog(monkeypatch):
    mock_client(monkeypatch, lambda req: (_ for _ in ()).throw(httpx.ConnectError("offline")))
    res = asyncio.run(google.nearby(16.5062, 80.648, 3000))
    assert {p["source"] for p in res} == {"demo"} and len(res) == 5 and "Babai Hotel Tiffins" in {p["name"] for p in res}
    assert all(p["cover"].startswith("https://images.unsplash.com/") for p in res)
    g = asyncio.run(google.geocode("Somewhere, Vijayawada"))
    assert g["demo"] and (g["lat"], g["lng"]) == google.DEMO_CENTER
    rt = asyncio.run(google.route((16.51, 80.65), (16.5062, 80.648)))
    assert rt["source"] == "estimate" and len(rt["points"]) >= 40


def test_nominatim_geocode_and_osrm_route(monkeypatch):
    def handler(req):
        u = str(req.url)
        if "nominatim" in u:
            return httpx.Response(200, json=[{"display_name": "Benz Circle, Vijayawada, India", "lat": "16.5062", "lon": "80.6480"}])
        assert "router.project-osrm.org" in u and "geometries=geojson" in u
        coords = [[80.648 + i * 0.001, 16.5062 + i * 0.0005] for i in range(300)]  # lng, lat
        return httpx.Response(200, json={"code": "Ok", "routes": [{"distance": 4321.4, "duration": 612.2, "geometry": {"coordinates": coords}}]})
    mock_client(monkeypatch, handler)
    g = asyncio.run(google.geocode("Benz Circle"))
    assert g["source"] == "nominatim" and g["lat"] == 16.5062 and g["lng"] == 80.648
    rt = asyncio.run(google.route((16.5062, 80.648), (16.65, 80.95)))
    assert rt["source"] == "osrm" and rt["distance_m"] == 4321 and rt["duration_s"] == 612
    assert len(rt["points"]) == 120 and rt["points"][0] == (16.5062, 80.648)  # thinned, endpoints kept, (lat, lng) order
    assert rt["points"][-1] == pytest.approx((16.5062 + 299 * 0.0005, 80.648 + 299 * 0.001))


def test_curved_route_is_not_a_straight_line():
    rt = google._curved_route((16.50, 80.60), (16.52, 80.70))
    pts = rt["points"]
    assert pts[0] == (16.50, 80.60) and pts[-1] == pytest.approx((16.52, 80.70))
    mid = pts[len(pts) // 2]
    straight_mid = (16.51, 80.65)
    assert abs(mid[0] - straight_mid[0]) + abs(mid[1] - straight_mid[1]) > 0.002


def test_cover_selection():
    assert "1563379091339" in covers.cover_for("demo-deccan-biryani", "Deccan Biryani House")
    assert covers.cover_for("osm-node-1", "Sri Biryani Palace") == covers.cover_for("osm-node-1", "Sri Biryani Palace")
    assert any(i in covers.cover_for("osm-node-2", "Udupi Dosa Corner") for i in covers.CATEGORIES["tiffins"])
    assert any(i in covers.cover_for("osm-node-3", "Cafe Coffee Day") for i in covers.CATEGORIES["cafe"])
    assert all(covers.cover_for(f"x{i}", "Random").startswith("https://") for i in range(20))


def test_config_exposes_default_location_and_source():
    with TestClient(app) as c:
        cfg = c.get("/api/config").json()
    assert cfg["default_location"] == {"lat": 16.5062, "lng": 80.648, "address": "Benz Circle, Vijayawada"}
    assert cfg["data_source"] == "demo"  # OPEN_DATA=0 in tests


def test_malformed_nominatim_payload_falls_back_cleanly(monkeypatch):
    mock_client(monkeypatch, lambda req: httpx.Response(200, json={"elements": []}) if "interpreter" in str(req.url) else httpx.Response(200, json={"oops": 1}))
    res = asyncio.run(google.nearby(16.5062, 80.648, 3000))  # both tiers unusable -> curated demo catalog
    assert {p["source"] for p in res} == {"demo"}


def test_limit_param_and_cap(monkeypatch):
    mock_client(monkeypatch, lambda req: httpx.Response(200, json={"elements": [
        {"type": "node", "id": i, "lat": 16.5 + i * 0.0001, "lon": 80.6, "tags": {"amenity": "restaurant", "name": f"R{i}"}} for i in range(1, 61)]})
        if "interpreter" in str(req.url) else httpx.Response(429))
    assert len(asyncio.run(google.nearby(16.5, 80.6, 3000))) == config.MAX_RESULTS == 40  # default cap
    assert len(asyncio.run(google.nearby(16.5, 80.6, 3000, limit=5))) == 5
    assert len(asyncio.run(google.nearby(16.5, 80.6, 3000, limit=60))) == 60  # served from the cached superset
    monkeypatch.setattr(config, "OPEN_DATA", False)
    with TestClient(app) as c:
        assert len(c.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6, "limit": 2}).json()) == 2
        assert c.get("/api/restaurants", params={"lat": 16.5, "lng": 80.6, "limit": 0}).status_code == 422
        assert c.get("/api/config").json()["max_results"] == 40


def test_demo_catalog_stays_in_vijayawada_regardless_of_default_location(monkeypatch):
    monkeypatch.setitem(config.DEFAULT_LOCATION, "lat", 28.6139)  # pretend the deployment starts in Delhi
    assert google.DEMO_CENTER == (16.5062, 80.6480)
