"""Free open-data providers used when no Google key is set (zero-key live mode):
OpenStreetMap Overpass (restaurants), Nominatim (geocoding) and OSRM (road-snapped routes).
Every function raises OpenDataError on failure so callers can fall back to the demo catalog."""
import asyncio
import math
import time

import httpx

from . import config

OVERPASS_URLS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
                 "https://overpass.private.coffee/api/interpreter"]
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSRM_URL = "https://router.project-osrm.org/route/v1/driving/{lng1},{lat1};{lng2},{lat2}"
# Public services ask for an identifying User-Agent; keep it generic (no personal details).
HEADERS = {"User-Agent": "door-hub-demo/1.0 (open-data fallback)", "Accept-Language": "en"}
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"

_geo_cache: dict[str, dict] = {}
_last_nominatim = 0.0
_locks: dict[int, asyncio.Lock] = {}
_down_until = 0.0  # circuit breaker: when every open-data provider failed, skip them until this monotonic time
_last_reverse = [0.0]


def _lock() -> asyncio.Lock:
    """One lock per running event loop (a module-level Lock breaks when the app/test harness runs several loops)."""
    key = id(asyncio.get_running_loop())
    if key not in _locks:
        if len(_locks) > 20:
            _locks.clear()
        _locks[key] = asyncio.Lock()
    return _locks[key]


class OpenDataError(Exception):
    pass


def enabled() -> bool:
    return config.OPEN_DATA


async def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=config.OPEN_DATA_TIMEOUT, headers=HEADERS)


def _label(display_name: str, addr: dict | None, street_first: bool = False) -> str:
    """Short, readable place label from a Nominatim result, e.g. "Koramangala, Bengaluru" instead of
    "Koramangala, Sri Lakshmi Devi Ward, Bengaluru South City Corporation, Bengaluru, Karnataka, 560034, India"."""
    parts = [x.strip() for x in display_name.split(",") if x.strip()]
    if not parts:
        return display_name
    addr = addr if isinstance(addr, dict) else {}
    head = parts[0]
    if street_first:  # reverse geocoding often starts with a house number or shop name; prefer the street/area
        head = addr.get("road") or addr.get("neighbourhood") or addr.get("suburb") or head
    city = addr.get("city") or addr.get("town") or addr.get("village") or addr.get("municipality") or addr.get("state_district") or addr.get("county")
    if city and city.lower() != head.lower():
        return f"{head}, {city}"
    return ", ".join(parts[:2])


def _address(t: dict) -> str:
    parts = [t.get("addr:housenumber"), t.get("addr:street"), t.get("addr:suburb") or t.get("addr:neighbourhood"),
             t.get("addr:city")]
    return ", ".join(p for p in parts if p)


def _parse_element(e: dict) -> dict | None:
    t = e.get("tags") or {}
    lat = e.get("lat") or (e.get("center") or {}).get("lat")
    lng = e.get("lon") or (e.get("center") or {}).get("lon")
    if not t.get("name") or lat is None or lng is None:
        return None
    amenity = t.get("amenity", "restaurant")
    cuisines = [c.strip().replace("_", " ").title() for c in t.get("cuisine", "").split(";") if c.strip()][:3]
    kind = {"restaurant": "Restaurant", "fast_food": "Fast food", "cafe": "Café"}.get(amenity, "Restaurant")
    vegan_only = t.get("diet:vegetarian") == "only" or t.get("diet:vegan") == "only"
    return {"place_id": f"osm-{e['type']}-{e['id']}", "name": t["name"], "type": ", ".join(cuisines) or kind,
            "cuisines": cuisines or [kind], "rating": None, "rating_count": None, "address": _address(t),
            "lat": lat, "lng": lng, "open_now": None, "photo": None, "price_level": None,
            "pure_veg": vegan_only, "source": "openstreetmap", "opening_hours": t.get("opening_hours")}


async def _overpass(url: str, q: str) -> list[dict]:
    try:
        async with await _client() as c:
            r = await c.post(url, data={"data": q})
        if r.status_code != 200:
            raise OpenDataError(f"Overpass HTTP {r.status_code}")
        out = [p for p in (_parse_element(e) for e in r.json().get("elements", [])) if p]
    except (httpx.HTTPError, ValueError) as e:
        raise OpenDataError(f"Overpass unavailable: {e}")
    if not out:
        raise OpenDataError("Overpass returned no restaurants")
    return out


async def nearby(lat: float, lng: float, radius_m: int) -> list[dict]:
    q = (f'[out:json][timeout:20];(nwr["amenity"~"^(restaurant|fast_food|cafe)$"]["name"]'
         f"(around:{int(radius_m)},{lat},{lng}););out center 250;")  # ordered by id, not distance: fetch plenty, caller sorts
    tasks = [asyncio.create_task(_overpass(u, q)) for u in OVERPASS_URLS]
    last: Exception | None = None
    try:
        for fut in asyncio.as_completed(tasks):
            try:
                return await fut
            except Exception as e:  # a provider failing in any way just means "try the other one"
                last = e
    finally:
        await _cancel(tasks)
    raise OpenDataError(str(last) or "open-data providers unavailable")


async def _nominatim_get(params: dict) -> list[dict]:
    """GET a Nominatim search, honouring its usage policy (<= 1 request/second, identifying User-Agent)."""
    global _last_nominatim
    async with _lock():
        wait = 1.1 - (time.time() - _last_nominatim)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_nominatim = time.time()
        try:
            async with await _client() as c:
                r = await c.get(NOMINATIM_URL, params={"format": "jsonv2", **params})
            if r.status_code != 200:
                raise OpenDataError(f"Nominatim HTTP {r.status_code}")
            rows = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise OpenDataError(f"Nominatim unavailable: {e}")
    if not isinstance(rows, list):
        raise OpenDataError("Nominatim returned an unexpected payload")
    return rows


async def geocode(address: str) -> dict | None:
    key = address.strip().lower()
    if key in _geo_cache:
        return _geo_cache[key]
    rows = await _nominatim_get({"q": address, "limit": 1, "addressdetails": 1})
    if not rows:
        return None
    try:
        full = rows[0]["display_name"]
        short = _label(full, rows[0].get("address"))  # Nominatim names are very long; keep a short, readable label
        res = {"address": short, "full_address": full, "lat": float(rows[0]["lat"]), "lng": float(rows[0]["lon"]),
               "source": "nominatim"}
    except (KeyError, ValueError, TypeError):
        raise OpenDataError("Nominatim returned an unexpected row")
    _geo_cache[key] = res
    if len(_geo_cache) > 500:
        _geo_cache.pop(next(iter(_geo_cache)))
    return res


def _parse_nominatim_poi(x: dict) -> dict | None:
    try:
        return _parse_nominatim_poi_unsafe(x)
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def _parse_nominatim_poi_unsafe(x: dict) -> dict | None:
    ex, ad = x.get("extratags") or {}, x.get("address") or {}
    t = {"amenity": x.get("type"), "name": x.get("name") or (x.get("namedetails") or {}).get("name"),
         "cuisine": ex.get("cuisine", ""), "diet:vegetarian": ex.get("diet:vegetarian"),
         "diet:vegan": ex.get("diet:vegan"), "opening_hours": ex.get("opening_hours"),
         "addr:housenumber": ad.get("house_number"), "addr:street": ad.get("road"),
         "addr:suburb": ad.get("suburb") or ad.get("neighbourhood"), "addr:city": ad.get("city") or ad.get("town")}
    return _parse_element({"type": x["osm_type"], "id": x["osm_id"], "lat": float(x["lat"]), "lon": float(x["lon"]), "tags": t})


async def nearby_via_nominatim(lat: float, lng: float, radius_m: int) -> list[dict]:
    """Second open-data tier when Overpass is unreachable: Nominatim category search inside a bounding box."""
    dlat = radius_m / 111320
    dlng = radius_m / (111320 * max(math.cos(math.radians(lat)), 0.01))
    viewbox = f"{lng - dlng},{lat + dlat},{lng + dlng},{lat - dlat}"
    seen, out = set(), []
    for q in ("restaurant", "cafe", "fast food"):
        for x in await _nominatim_get({"q": q, "limit": 40, "bounded": 1, "viewbox": viewbox, "addressdetails": 1,
                                       "extratags": 1, "namedetails": 1}):
            if not isinstance(x, dict) or x.get("category") != "amenity" or x.get("type") not in ("restaurant", "cafe", "fast_food"):
                continue
            p = _parse_nominatim_poi(x)
            if p and p["place_id"] not in seen:
                seen.add(p["place_id"])
                out.append(p)
    if not out:
        raise OpenDataError("Nominatim returned no restaurants")
    return out


async def route(origin: tuple[float, float], dest: tuple[float, float]) -> dict:
    url = OSRM_URL.format(lat1=origin[0], lng1=origin[1], lat2=dest[0], lng2=dest[1])
    try:
        async with await _client() as c:
            r = await c.get(url, params={"overview": "full", "geometries": "geojson"})
        data = r.json()
        if data.get("code") != "Ok":
            raise OpenDataError(f"OSRM: {data.get('code')}")
        rt = data["routes"][0]
        pts = [(lat, lng) for lng, lat in rt["geometry"]["coordinates"]]
        if len(pts) < 2:
            raise OpenDataError("OSRM returned an empty geometry")
        return {"points": _thin(pts, 120), "distance_m": round(rt["distance"]), "duration_s": max(60, round(rt["duration"])),
                "source": "osrm"}
    except (httpx.HTTPError, ValueError, KeyError, IndexError) as e:
        raise OpenDataError(f"OSRM unavailable: {e}")


def _thin(pts: list, limit: int) -> list:
    """Keep at most `limit` points (always including the endpoints) so websocket ticks stay reasonable."""
    if len(pts) <= limit:
        return pts
    step = (len(pts) - 1) / (limit - 1)
    return [pts[round(i * step)] for i in range(limit)]


async def _cancel(tasks: list) -> None:
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)  # reap them: no "Task was destroyed but it is pending" noise


def available() -> bool:
    return time.monotonic() >= _down_until


async def nearby_open(lat: float, lng: float, radius_m: int) -> list[dict]:
    """Race Overpass (all mirrors) against the Nominatim category search; the first success wins.
    If everything fails, a circuit breaker skips open data for OPEN_DATA_COOLDOWN seconds so each search does not
    sit through the full timeout while the services are down."""
    global _down_until
    if not available():
        raise OpenDataError("open-data providers recently failed; using fallback")
    tasks = [asyncio.create_task(nearby(lat, lng, radius_m)), asyncio.create_task(nearby_via_nominatim(lat, lng, radius_m))]
    last: Exception | None = None
    try:
        for fut in asyncio.as_completed(tasks):
            try:
                res = await fut
                _down_until = 0.0
                return res
            except Exception as e:  # a provider failing in any way just means "try the other one"
                last = e
    finally:
        await _cancel(tasks)
    _down_until = time.monotonic() + config.OPEN_DATA_COOLDOWN
    raise OpenDataError(str(last) or "open-data providers unavailable")


async def reverse(lat: float, lng: float) -> str | None:
    """Coordinates -> short human address via Nominatim reverse geocoding (first 3 name parts)."""
    key = f"rev:{round(lat, 4)},{round(lng, 4)}"
    if key in _geo_cache:
        return _geo_cache[key]["address"]
    async with _lock():
        wait = 1.1 - (time.time() - _last_reverse[0])
        if wait > 0:
            await asyncio.sleep(wait)
        _last_reverse[0] = time.time()
        try:
            async with await _client() as c:
                r = await c.get(NOMINATIM_REVERSE_URL, params={"format": "jsonv2", "lat": lat, "lon": lng, "zoom": 17, "addressdetails": 1})
            data = r.json() if r.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            return None
    name = data.get("display_name") if isinstance(data, dict) else None
    if not name:
        return None
    short = _label(name, data.get("address"), street_first=True)
    _geo_cache[key] = {"address": short}
    if len(_geo_cache) > 500:
        _geo_cache.pop(next(iter(_geo_cache)))
    return short
