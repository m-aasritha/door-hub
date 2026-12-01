"""Tiny local stand-in for the Foursquare Places API (for demos/tests without a key).
Run:  uvicorn tools.fake_foursquare:app --port 8790
Then: FOURSQUARE_API_KEY=anything FOURSQUARE_BASE_URL=http://127.0.0.1:8790 PLACES_PROVIDER=foursquare ./run.sh
It enforces the same auth/version headers as the real API so wiring mistakes show up."""
from fastapi import FastAPI, Header, HTTPException, Query

app = FastAPI(title="fake foursquare")
IMG = "https://images.unsplash.com/photo-{}?fm=jpg&q=80&x="  # prefix + "800x600" + suffix -> a valid image URL
SUF = "&w=1000&h=620&fit=crop"


def place(i, name, cat, short, dlat, dlng, rating, ph, hours=True, price=2):
    return {"fsq_place_id": f"4b00000000000000000{i:05d}", "name": name, "latitude": 16.5062 + dlat, "longitude": 80.648 + dlng,
            "categories": [{"fsq_category_id": f"c{i}", "name": cat, "short_name": short}],
            "location": {"address": f"{10 + i} MG Road", "locality": "Vijayawada", "region": "Andhra Pradesh", "country": "IN",
                         "formatted_address": f"{10 + i} MG Road, Vijayawada, Andhra Pradesh"},
            "distance": 100 * i, "rating": rating, "price": price, "stats": {"total_ratings": 80 + i * 37},
            "hours": {"open_now": hours, "display": "Mon-Sun 8:00 AM-11:00 PM", "is_local_holiday": False},
            "photos": [{"fsq_photo_id": f"p{i}", "prefix": IMG.format(ph), "suffix": SUF, "width": 1920, "height": 1440}] if ph else []}


PLACES = [
    place(1, "Foursquare Demo Biryani Palace", "Biryani Restaurant", "Biryani", 0.0030, 0.0020, 9.1, "1563379091339-03b21ab4a4f8"),
    place(2, "Foursquare Demo Tiffin Centre", "South Indian Restaurant", "South Indian", -0.0020, 0.0030, 8.6, "1668236543090-82eba5ee5976"),
    place(3, "Foursquare Demo Green Leaf", "Vegetarian / Vegan Restaurant", "Vegetarian", 0.0050, -0.0040, 7.8, "1546833999-b9f581a1996d", hours=False),
    place(4, "Foursquare Demo Coastal Kitchen", "Seafood Restaurant", "Seafood", -0.0060, -0.0020, 8.2, None),  # no photo -> curated cover
    place(5, "Foursquare Demo Chai Point", "Coffee Shop", "Coffee Shop", 0.0010, 0.0060, 6.9, "1555396273-367ea4eb4db5", price=1),
    place(6, "Demo City Bank (not food)", "Bank", "Bank", 0.0020, 0.0010, None, None),
]


def _auth(authorization: str, version: str):
    if authorization != "Bearer " + authorization.removeprefix("Bearer ") or not authorization.startswith("Bearer ") or len(authorization) < 12:
        raise HTTPException(401, detail={"message": "Invalid request token."})
    if version != "2025-06-17":
        raise HTTPException(400, detail={"message": "Missing or unsupported X-Places-Api-Version."})


def _project(p, fields):
    if not fields:
        return p
    keep = set(fields.split(",")) | {"fsq_place_id"}
    return {k: v for k, v in p.items() if k in keep}


@app.get("/places/search")
def search(ll: str = Query(...), radius: int = 22000, query: str = "", limit: int = 10, fields: str = "", sort: str = "",
           authorization: str = Header(""), x_places_api_version: str = Header("")):
    _auth(authorization, x_places_api_version)
    assert radius <= 100000 and limit <= 50
    return {"results": [_project(p, fields) for p in PLACES[:limit]]}


@app.get("/places/{pid}")
def details(pid: str, fields: str = "", authorization: str = Header(""), x_places_api_version: str = Header("")):
    _auth(authorization, x_places_api_version)
    for p in PLACES:
        if p["fsq_place_id"] == pid:
            return _project(p, fields)
    raise HTTPException(404, detail={"message": "Place not found"})
