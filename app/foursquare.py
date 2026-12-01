"""Foursquare Places API (current version, 2025-06-17) provider.

Docs facts this module relies on (docs.foursquare.com/fsq-developers-places):
  * Base https://places-api.foursquare.com, `Authorization: Bearer <service key>`, header `X-Places-Api-Version: 2025-06-17`.
  * GET /places/search (ll, radius<=100000, query, limit<=50, fields, sort) and GET /places/{fsq_place_id} (fields).
  * Pro fields (default): fsq_place_id, name, categories, location, latitude, longitude, distance, tel, website ...
    Premium fields (billed higher): rating (0-10 scale), photos (prefix/suffix/width/height), hours (open_now), price, stats.
  * Photo URL = prefix + "WxH" + suffix.  Policy: credit Foursquare visually and link venue pages (see README).
Set FOURSQUARE_PREMIUM=0 to request Pro fields only (cheaper; no rating/photos/hours)."""
import httpx

from . import config

PRO_FIELDS = "fsq_place_id,name,latitude,longitude,categories,location,distance,tel,website"
PREMIUM_FIELDS = ",rating,photos,hours,price,stats"
FOOD_WORDS = ("restaurant", "café", "cafe", "coffee", "bakery", "food", "diner", "bistro", "eatery", "dhaba", "biryani",
              "tiffin", "pizza", "burger", "tea", "juice", "dessert", "ice cream", "sweet", "snack", "kitchen", "grill",
              "mess", "canteen", "steakhouse", "sandwich", "noodle", "buffet", "shawarma", "bar & grill")


class FoursquareError(Exception):
    pass


def enabled() -> bool:
    return bool(config.FOURSQUARE_API_KEY)


def _headers() -> dict:
    return {"Authorization": f"Bearer {config.FOURSQUARE_API_KEY}", "X-Places-Api-Version": config.FOURSQUARE_API_VERSION,
            "Accept": "application/json"}


def _fields() -> str:
    return PRO_FIELDS + (PREMIUM_FIELDS if config.FOURSQUARE_PREMIUM else "")


def photo_url(ph: dict, w: int = 800, h: int = 600) -> str | None:
    """prefix + size + suffix, never exceeding the photo's own max width/height (per the Photo Guide)."""
    prefix, suffix = ph.get("prefix"), ph.get("suffix")
    if not (prefix and suffix and prefix.startswith("https://")):  # only ever hand https URLs to the browser
        return None
    mw, mh = ph.get("width") or w, ph.get("height") or h
    return f"{prefix}{min(w, mw)}x{min(h, mh)}{suffix}"


def _address(loc: dict) -> str:
    if loc.get("formatted_address"):
        return loc["formatted_address"]
    return ", ".join(x for x in (loc.get("address"), loc.get("locality"), loc.get("region"), loc.get("postcode")) if x)


def _is_food(cats: list[dict]) -> bool:
    if not cats:
        return True  # uncategorised: keep, the query already matched "restaurant"
    return any(w in (c.get("name", "") + " " + c.get("short_name", "")).lower() for c in cats for w in FOOD_WORDS)


def normalize(p: dict) -> dict | None:
    """Map one Foursquare place to Door Hub's restaurant shape (rating 0-10 -> 0-5 stars)."""
    try:
        pid, name = p["fsq_place_id"], p["name"]
        lat, lng = float(p["latitude"]), float(p["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    cats = [c for c in (p.get("categories") or []) if isinstance(c, dict)]
    if not _is_food(cats):
        return None
    cuisines = [c.get("short_name") or c["name"] for c in cats if c.get("name")][:3] or ["Restaurant"]
    names_l = " ".join(c.get("name", "") for c in cats).lower()
    rating = p.get("rating")
    photos = [u for u in (photo_url(x) for x in (p.get("photos") or []) if isinstance(x, dict)) if u]
    hours = p.get("hours") if isinstance(p.get("hours"), dict) else {}
    stats = p.get("stats") if isinstance(p.get("stats"), dict) else {}
    return {"place_id": f"fsq-{pid}", "name": name, "type": ", ".join(cuisines), "cuisines": cuisines,
            "rating": round(float(rating) / 2, 1) if isinstance(rating, (int, float)) else None,
            "rating_count": stats.get("total_ratings") or None, "address": _address(p.get("location") or {}),
            "lat": lat, "lng": lng, "open_now": hours.get("open_now"), "price_level": p.get("price"),
            "photo": None, "photo_url": photos[0] if photos else None,
            "pure_veg": "vegetarian" in names_l or "vegan" in names_l, "source": "foursquare",
            "url": f"https://foursquare.com/v/{pid}?ref={config.FOURSQUARE_PROJECT_ID}"}


def _check(r: httpx.Response) -> None:
    if r.status_code != 200:
        try:
            msg = r.json().get("message", "")
        except Exception:
            msg = r.text[:120]
        raise FoursquareError(f"Foursquare API error {r.status_code}: {msg}")


async def nearby(lat: float, lng: float, radius_m: int) -> list[dict]:
    params = {"ll": f"{lat},{lng}", "radius": min(int(radius_m), 100000), "query": "restaurant", "limit": 50,
              "sort": "RELEVANCE", "fields": _fields()}
    try:
        async with httpx.AsyncClient(timeout=10, base_url=config.FOURSQUARE_BASE_URL) as c:
            r = await c.get("/places/search", params=params, headers=_headers())
        _check(r)
        data = r.json()
        rows = data.get("results", []) if isinstance(data, dict) else []
    except httpx.HTTPError as e:
        raise FoursquareError(f"Foursquare unreachable: {e}")
    except ValueError:
        raise FoursquareError("Foursquare returned invalid JSON")
    seen, out = set(), []
    for row in rows if isinstance(rows, list) else []:
        p = normalize(row) if isinstance(row, dict) else None
        if p and p["place_id"] not in seen:
            seen.add(p["place_id"])
            out.append(p)
    if not out:
        raise FoursquareError("Foursquare returned no restaurants")
    return out


async def details(fsq_place_id: str) -> dict | None:
    """Place Details: hydrate a restaurant we have not seen yet (e.g. after a restart)."""
    if not enabled():
        return None
    try:
        async with httpx.AsyncClient(timeout=10, base_url=config.FOURSQUARE_BASE_URL) as c:
            r = await c.get(f"/places/{fsq_place_id}", params={"fields": _fields()}, headers=_headers())
        if r.status_code != 200:
            return None
        return normalize(r.json())
    except (httpx.HTTPError, ValueError):
        return None
