"""Curated cover images (HTTPS, Unsplash CDN) used when a restaurant has no Google photo.
Each ID was checked by eye to be the stated food. The UI also has an onerror fallback, so a dead URL never shows a broken icon."""
import hashlib

_BASE = "https://images.unsplash.com/photo-{id}?auto=format&fit=crop&w=1000&h=620&q=80"

CATEGORIES: dict[str, list[str]] = {
    "tiffins": ["1589301760014-d929f3979dbc", "1630383249896-424e482df921", "1668236543090-82eba5ee5976"],  # idli, idli-vada, dosa
    "biryani": ["1563379091339-03b21ab4a4f8", "1589302168068-964664d93dc0", "1633945274405-b6c8069047b0"],
    "north": ["1565557623262-b51c2513a641", "1631452180519-c014fe946bc7", "1603894584373-5ac82b2ae398"],  # naan+curry, paneer, butter chicken
    "meals": ["1546833999-b9f581a1996d", "1567337710282-00832b415979", "1626777552726-4a6b54c97e46"],  # thalis
    "seafood": ["1559847844-5315695dadae", "1574484284002-952d92456975"],  # prawn curry, fish curry
    "snacks": ["1601050690597-df0568f70950", "1610192244261-3f33de3f55e4", "1606491956689-2ea866880c84"],  # samosa, chaat, pav bhaji
    "grill": ["1599487488170-d11ec9c172f0"],  # kebabs
    "cafe": ["1555396273-367ea4eb4db5", "1517248135467-4c7edcad34c4"],  # café / restaurant interiors
    "default": ["1546833999-b9f581a1996d", "1585937421612-70a008356fbe", "1567188040759-fb8a883dc6d8"],
}
KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("biryani", ("biryani", "biriyani", "dum", "hyderabad", "pulao")),
    ("tiffins", ("tiffin", "dosa", "idli", "idly", "south indian", "udupi", "vada", "bhavan", "darshini")),
    ("cafe", ("cafe", "café", "coffee", "juice", "ice cream", "bakery", "tea", "shake", "dessert", "pizza", "burger", "italian", "sandwich", "continental")),
    ("seafood", ("seafood", "fish", "coastal", "prawn", "crab")),
    ("grill", ("kebab", "tandoor", "grill", "bbq", "barbecue", "shawarma")),
    ("snacks", ("chaat", "snack", "pani puri", "samosa", "fast food", "street", "sweet")),
    ("meals", ("meals", "andhra", "thali", "mess", "canteen", "veg", "gongura")),
    ("north", ("north indian", "punjabi", "mughlai", "curry", "tikka", "paneer", "dhaba", "chinese", "restaurant")),
]
# Fixed picks for the curated demo catalog so each venue gets a fitting, distinct photo.
PINNED = {
    "demo-babai-hotel": "1589301760014-d929f3979dbc",
    "demo-sweet-magic": "1546833999-b9f581a1996d",
    "demo-minerva-coffee": "1668236543090-82eba5ee5976",
    "demo-deccan-biryani": "1563379091339-03b21ab4a4f8",
    "demo-ruchis-coastal": "1559847844-5315695dadae",
}


def cover_for(place_id: str, name: str = "", text: str = "") -> str:
    if place_id in PINNED:
        return _BASE.format(id=PINNED[place_id])
    hay = f"{name} {text}".lower()
    cat = next((c for c, keys in KEYWORDS if any(k in hay for k in keys)), "default")
    pool = CATEGORIES[cat]
    return _BASE.format(id=pool[int(hashlib.md5(place_id.encode()).hexdigest(), 16) % len(pool)])
