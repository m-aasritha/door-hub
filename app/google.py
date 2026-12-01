"""Restaurant data providers.

Keyed mode  (GOOGLE_MAPS_SERVER_KEY set): Google Places (New) nearby search + place details + photos,
                                           Geocoding API, Routes API (traffic-aware).
Zero-key mode: OpenStreetMap Overpass (restaurants) + Nominatim (geocoding) + OSRM (road-snapped routes),
               and if those are unreachable, the curated Benz Circle demo catalog and a curved route."""
import logging
import math
import re
import time
from collections import OrderedDict

import httpx

from . import config, foursquare, osm
from .covers import cover_for
from .menu import menu_for

PLACES_NEARBY_URL = "https://places.googleapis.com/v1/places:searchNearby"
PLACES_DETAILS_URL = "https://places.googleapis.com/v1/places/{id}"
PLACES_MEDIA_URL = "https://places.googleapis.com/v1/{name}/media"
GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"

# Field masks: displayName, rating, currentOpeningHours, formattedAddress, location and the full photos list.
NEARBY_MASK = ",".join(f"places.{f}" for f in (
    "id", "displayName", "rating", "userRatingCount", "priceLevel", "primaryTypeDisplayName",
    "currentOpeningHours", "formattedAddress", "location", "photos"))
DETAILS_MASK = ",".join(("id", "displayName", "rating", "userRatingCount", "priceLevel", "primaryTypeDisplayName",
                         "currentOpeningHours", "formattedAddress", "location", "photos"))
PHOTO_NAME_RE = re.compile(r"^places/[A-Za-z0-9_-]+/photos/[A-Za-z0-9_-]+$")

log = logging.getLogger("door-hub")


class LRUDict(OrderedDict):
    """Insert-ordered dict that evicts its oldest entries beyond `maxsize` (so long-running servers do not leak)."""

    def __init__(self, maxsize: int):
        super().__init__()
        self.maxsize = maxsize

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self.move_to_end(key)
        while len(self) > self.maxsize:
            self.popitem(last=False)


_cache: LRUDict = LRUDict(300)  # (lat, lng, radius, provider) -> (timestamp, results)
RESTAURANTS: LRUDict = LRUDict(3000)  # place_id -> restaurant (filled by nearby()/place_details())
_photo_cache: LRUDict = LRUDict(200)  # Google photo name -> (timestamp, bytes, content-type)
TTL = 60
PHOTO_TTL = 6 * 3600


class GoogleError(Exception):
    pass


def enabled() -> bool:
    return bool(config.SERVER_KEY)


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    r = 6371000
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


# ---------------- curated demo catalog (last-resort fallback) ----------------
DEMO_CENTER = (16.5062, 80.6480)  # fixed: the curated catalog describes real Vijayawada areas
_DEMO = [  # id, name, cuisines, rating, (eta min, eta max), dlat, dlng, area, extra tags ("veg" is derived from the menu)
    ("demo-babai-hotel", "Babai Hotel Tiffins", ["South Indian", "Tiffins"], 4.6, (20, 25), 0.0040, -0.0060,
     "Governorpet, Vijayawada", ["tiffins"]),
    ("demo-sweet-magic", "Sweet Magic Sweets & Restaurant", ["Andhra", "North Indian"], 4.5, (30, 35),
     -0.0030, 0.0050, "MG Road, Vijayawada", []),
    ("demo-minerva-coffee", "Minerva Coffee Shop", ["Tiffins", "Filter Coffee"], 4.4, (20, 30),
     0.0010, 0.0020, "Benz Circle, Vijayawada", ["tiffins"]),
    ("demo-deccan-biryani", "Deccan Biryani House", ["Hyderabadi", "Vijayawada Dum Biryani"], 4.7, (35, 40),
     -0.0070, -0.0040, "Labbipet, Vijayawada", ["biryani"]),
    ("demo-ruchis-coastal", "Ruchi's Coastal Kitchen", ["Seafood", "Spicy Andhra Meals"], 4.3, (30, 40),
     0.0060, 0.0080, "Gunadala, Vijayawada", []),
]


def _tags(name: str, ptype: str, rating: float | None, pure_veg: bool, extra: list[str]) -> list[str]:
    text = f"{name} {ptype}".lower()
    tags = set(extra)
    if "biryani" in text:
        tags.add("biryani")
    if any(k in text for k in ("tiffin", "dosa", "idli", "idly", "south indian", "udupi")):
        tags.add("tiffins")
    if pure_veg:
        tags.add("veg")
    if (rating or 0) >= 4.5:
        tags.add("top")
    return sorted(tags)


def _demo_restaurants() -> list[dict]:
    out = []
    for pid, name, cuisines, rating, eta, dlat, dlng, area, extra in _DEMO:
        pure_veg = all(i["veg"] for i in menu_for(pid))
        out.append({"place_id": pid, "name": name, "type": " · ".join(cuisines), "cuisines": cuisines,
                    "rating": rating, "rating_count": None, "address": f"{area} (demo listing)",
                    "lat": DEMO_CENTER[0] + dlat, "lng": DEMO_CENTER[1] + dlng, "open_now": True,
                    "photo": None, "price_level": None, "eta_min": eta[0], "eta_max": eta[1],
                    "pure_veg": pure_veg, "source": "demo",
                    "tags": _tags(name, " ".join(cuisines), rating, pure_veg, extra)})
    return out


# ---------------- Google Places ----------------
def _from_google(p: dict) -> dict:
    photos = p.get("photos") or []
    ptype = p.get("primaryTypeDisplayName", {}).get("text", "Restaurant")
    return {"place_id": p["id"], "name": p.get("displayName", {}).get("text", "Restaurant"), "type": ptype,
            "cuisines": [ptype], "rating": p.get("rating"), "rating_count": p.get("userRatingCount"),
            "address": p.get("formattedAddress", ""), "lat": p["location"]["latitude"], "lng": p["location"]["longitude"],
            "open_now": p.get("currentOpeningHours", {}).get("openNow"), "price_level": p.get("priceLevel"),
            "photo": photos[0]["name"] if photos else None,  # photos[0].name -> proxied via /api/photo
            "pure_veg": "vegetarian" in ptype.lower() or "vegan" in ptype.lower(), "source": "google"}


async def _google_nearby(lat: float, lng: float, radius_m: int) -> list[dict]:
    body = {"includedTypes": ["restaurant"], "maxResultCount": 20, "rankPreference": "POPULARITY",
            "locationRestriction": {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": float(radius_m)}}}
    headers = {"X-Goog-Api-Key": config.SERVER_KEY, "X-Goog-FieldMask": NEARBY_MASK}
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(PLACES_NEARBY_URL, json=body, headers=headers)
    except httpx.HTTPError as e:
        raise GoogleError(f"Places API unreachable: {e}")
    if r.status_code != 200:
        raise GoogleError(f"Places API error {r.status_code}: {r.text[:200]}")
    return [_from_google(p) for p in r.json().get("places", [])]


async def place_details(place_id: str) -> dict | None:
    """Place Details (New): used to hydrate a restaurant we have not seen yet (e.g. after a server restart)."""
    if place_id.startswith("fsq-"):
        fid = place_id[4:]
        if not re.fullmatch(r"[A-Za-z0-9]{10,}", fid):
            return None
        d = await foursquare.details(fid)
        if not d:
            return None
        d = _finish(d, None)
        RESTAURANTS[d["place_id"]] = d
        return d
    if not enabled() or not re.fullmatch(r"[A-Za-z0-9_-]{10,}", place_id) or place_id.startswith(("osm-", "demo-")):
        return None
    headers = {"X-Goog-Api-Key": config.SERVER_KEY, "X-Goog-FieldMask": DETAILS_MASK}
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(PLACES_DETAILS_URL.format(id=place_id), headers=headers)
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    p = _finish(_from_google(r.json()), None)
    RESTAURANTS[p["place_id"]] = p
    return p


async def photo(name: str) -> tuple[bytes, str] | None:
    """Fetch a Google place photo (maxWidthPx=800), cached in memory so repeat views do not trigger billed requests.
    The server key never leaves the server."""
    if not enabled() or not PHOTO_NAME_RE.match(name):
        return None
    hit = _photo_cache.get(name)
    if hit and time.time() - hit[0] < PHOTO_TTL:
        return hit[1], hit[2]
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as c:
            r = await c.get(PLACES_MEDIA_URL.format(name=name), params={"maxWidthPx": 800, "key": config.SERVER_KEY})
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    ctype = r.headers.get("content-type", "image/jpeg")
    _photo_cache[name] = (time.time(), r.content, ctype)
    return r.content, ctype


# ---------------- shared post-processing ----------------
def _finish(p: dict, origin: tuple[float, float] | None) -> dict:
    p.setdefault("tags", None)
    p["tags"] = p["tags"] or _tags(p["name"], " ".join(p.get("cuisines") or [p["type"]]), p.get("rating"), p["pure_veg"], [])
    # Real Google photo when we have one; otherwise a curated Indian-food cover (UI falls back again on error).
    if p.get("photo"):  # Google: proxied so the server key never reaches the browser
        p["cover"] = f"/api/photo?name={p['photo']}"
    elif p.get("photo_url"):  # Foursquare: public https CDN URL
        p["cover"] = p["photo_url"]
    else:
        p["cover"] = cover_for(p["place_id"], p["name"], p["type"])
    p["cover_is_photo"] = bool(p.get("photo") or p.get("photo_url"))
    p["cover_fallback"] = cover_for(p["place_id"], p["name"], p["type"])  # used by the UI if the primary cover fails to load
    if origin:
        p["distance_m"] = round(haversine_m(origin, (p["lat"], p["lng"])))
    if "eta_min" not in p:  # ~15 min prep + ~3 min per km at city speeds
        p["eta_min"] = round(15 + p.get("distance_m", 0) / 1000 * 3)
        p["eta_max"] = p["eta_min"] + 10
    return p


def _available(prov: str) -> bool:
    return {"google": enabled(), "foursquare": foursquare.enabled(), "osm": config.OPEN_DATA, "demo": True}.get(prov, False)


def provider_chain() -> list[str]:
    """Providers to try, in order. Forcing one (PLACES_PROVIDER) puts it first; fallbacks still follow in auto mode only."""
    order = ["google", "foursquare", "osm", "demo"]
    forced = config.PLACES_PROVIDER
    if forced in order and _available(forced):
        return [forced] if forced != "demo" else ["demo"]
    return [p for p in order if _available(p)]


def active_provider() -> str:
    """The preferred restaurant source: google | foursquare | osm | demo (see PLACES_PROVIDER)."""
    return provider_chain()[0]


async def _fetch_from(prov: str, lat: float, lng: float, radius_m: int) -> list[dict]:
    if prov == "google":
        return await _google_nearby(lat, lng, radius_m)
    if prov == "foursquare":
        try:
            return await foursquare.nearby(lat, lng, radius_m)
        except foursquare.FoursquareError as e:
            raise GoogleError(str(e))
    if prov == "osm":
        try:
            return await osm.nearby_open(lat, lng, radius_m)
        except osm.OpenDataError as e:
            raise GoogleError(str(e))
    return _demo_restaurants()


async def nearby(lat: float, lng: float, radius_m: int = 3000, limit: int | None = None) -> list[dict]:
    """Nearest restaurants. Walks the provider chain: a provider that errors, times out or returns nothing is skipped
    and the next one is tried (Google -> Foursquare -> OpenStreetMap -> demo catalog). With PLACES_PROVIDER forced to one
    source, its error is raised (502) instead of being hidden."""
    chain = provider_chain()
    limit = max(1, min(limit or config.MAX_RESULTS, 100))
    key = (round(lat, 3), round(lng, 3), radius_m, chain[0])
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < TTL:
        return hit[1][:limit]
    res: list[dict] = []
    skipped: list[str] = []
    last_err = ""
    chain_used = chain[0]
    for prov in chain:
        chain_used = prov
        try:
            res = await _fetch_from(prov, lat, lng, radius_m)
        except GoogleError as e:
            last_err = str(e)
            log.warning("restaurant provider %s failed: %s", prov, e)
            if config.PLACES_PROVIDER == prov:
                raise
            res = []
        if res:
            break
        skipped.append(prov)
    if not res:
        raise GoogleError(last_err or "No restaurant data available")
    res = [_finish(p, (lat, lng)) for p in res]
    if chain_used != "demo":  # honour the chosen radius: Nominatim's bounding box and loose provider results can overshoot it
        res = [p for p in res if p["distance_m"] <= radius_m * 1.05]
    for p in res:
        if skipped:
            p["fallback_from"] = skipped[0]  # lets the UI explain why a lower-priority source is showing
    res.sort(key=lambda p: p["distance_m"])
    res = res[:100]  # cache a generous superset; the caller's limit is applied on the way out
    for p in res:
        RESTAURANTS[p["place_id"]] = p
    _cache[key] = (time.time(), res)
    return res[:limit]


async def ensure_restaurant(place_id: str) -> dict | None:
    """Cached restaurant, or hydrate it via Place Details (Google/Foursquare) after a restart/cache eviction."""
    return RESTAURANTS.get(place_id) or await place_details(place_id)


# ---------------- geocoding ----------------
async def _google_geocode(address: str) -> dict | None:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(GEOCODE_URL, params={"address": address, "key": config.SERVER_KEY})
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise GoogleError(f"Geocoding unreachable: {e}")
    if data.get("status") == "ZERO_RESULTS":
        return None
    if data.get("status") != "OK":
        raise GoogleError(f"Geocoding error: {data.get('status')} {data.get('error_message', '')}")
    top = data["results"][0]
    loc = top["geometry"]["location"]
    return {"address": top["formatted_address"], "lat": loc["lat"], "lng": loc["lng"], "source": "google"}


async def geocode(address: str) -> dict | None:
    """Google -> Nominatim -> offline anchor. Provider errors fall through instead of failing the search."""
    if enabled():
        try:
            res = await _google_geocode(address)
            if res:
                return res
        except GoogleError as e:
            log.warning("Google geocoding failed, falling back: %s", e)
    if osm.enabled():
        try:
            res = await osm.geocode(address)
            if res:
                return res
            if not enabled():
                return None  # Nominatim answered: that address genuinely does not exist
        except osm.OpenDataError as e:
            log.warning("Nominatim geocoding failed, falling back: %s", e)
    # Offline: we cannot look the address up, so anchor to the default (Benz Circle) and flag it.
    return {"address": address, "lat": DEMO_CENTER[0], "lng": DEMO_CENTER[1], "demo": True, "source": "demo"}


async def reverse_geocode(lat: float, lng: float) -> str | None:
    """Coordinates -> short address (Google, then Nominatim). None when nothing could resolve it."""
    if enabled():
        try:
            async with httpx.AsyncClient(timeout=8) as c:
                r = await c.get(GEOCODE_URL, params={"latlng": f"{lat},{lng}", "key": config.SERVER_KEY})
            data = r.json()
            if data.get("status") == "OK" and data.get("results"):
                return ", ".join(data["results"][0]["formatted_address"].split(", ")[:3])
        except (httpx.HTTPError, ValueError):
            pass
    if osm.enabled() and osm.available():
        return await osm.reverse(lat, lng)
    return None


# ---------------- routing ----------------
def decode_polyline(s: str) -> list[tuple[float, float]]:
    pts, i, lat, lng = [], 0, 0, 0
    while i < len(s):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(s[i]) - 63
                i += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            d = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += d
            else:
                lng += d
        pts.append((lat / 1e5, lng / 1e5))
    return pts


def _curved_route(a, b, n=40) -> dict:
    """Last-resort route: a gentle arc (quadratic Bézier) that reads like a road, not a ruler line."""
    dist = haversine_m(a, b)
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    dx, dy = b[0] - a[0], b[1] - a[1]
    c = (mx - dy * 0.18, my + dx * 0.18)
    pts = [((1 - t) ** 2 * a[0] + 2 * (1 - t) * t * c[0] + t * t * b[0],
            (1 - t) ** 2 * a[1] + 2 * (1 - t) * t * c[1] + t * t * b[1]) for t in (i / n for i in range(n + 1))]
    dist *= 1.25  # arcs/roads are longer than the crow-flies line
    return {"points": pts, "distance_m": round(dist), "duration_s": max(120, round(dist / (25000 / 3600))), "source": "estimate"}


async def route(origin: tuple[float, float], dest: tuple[float, float]) -> dict:
    """Driving route {points, distance_m, duration_s, source}: Google Routes -> OSRM -> curved estimate."""
    if enabled():
        body = {"origin": {"location": {"latLng": {"latitude": origin[0], "longitude": origin[1]}}},
                "destination": {"location": {"latLng": {"latitude": dest[0], "longitude": dest[1]}}},
                "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE"}
        headers = {"X-Goog-Api-Key": config.SERVER_KEY,
                   "X-Goog-FieldMask": "routes.duration,routes.distanceMeters,routes.polyline.encodedPolyline"}
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.post(ROUTES_URL, json=body, headers=headers)
            rt = r.json()["routes"][0]
            return {"points": decode_polyline(rt["polyline"]["encodedPolyline"]), "distance_m": rt.get("distanceMeters", 0),
                    "duration_s": int(rt["duration"].rstrip("s")), "source": "google"}
        except Exception:  # fall through rather than fail the order
            pass
    if osm.enabled():
        try:
            return await osm.route(origin, dest)
        except osm.OpenDataError:
            pass
    return _curved_route(origin, dest)
