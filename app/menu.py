"""Menus (all prices in integer paise, i.e. ₹110 = 11000).

Google Places has no menu data, so menus are curated/generated here. Demo restaurants
have fixed menus; any other restaurant gets a stable, hash-selected menu from the
catalog. Replace with your restaurant-partner data in production."""
import hashlib

# name: (description, price in ₹, veg, category)
CATALOG: dict[str, tuple[str, int, bool, str]] = {
    "Ghee Karam Dosa": ("Crisp dosa with ghee and spicy karam podi", 110, True, "Tiffins"),
    "Masala Dosa": ("Golden dosa stuffed with potato masala", 90, True, "Tiffins"),
    "Idli Sambar": ("Soft steamed idlis with sambar and chutneys", 70, True, "Tiffins"),
    "Medu Vada": ("Crisp lentil doughnuts with sambar", 60, True, "Tiffins"),
    "Pesarattu": ("Green moong dosa with ginger chutney", 85, True, "Tiffins"),
    "Ven Pongal": ("Peppery ghee rice-and-dal porridge", 80, True, "Tiffins"),
    "Upma": ("Semolina cooked with curry leaves and cashew", 60, True, "Tiffins"),
    "Filter Coffee": ("Strong South Indian decoction coffee", 50, True, "Beverages"),
    "Masala Chai": ("Cardamom-ginger milk tea", 30, True, "Beverages"),
    "Vijayawada Boneless Chicken Biryani": ("Dum-cooked basmati with spicy boneless chicken", 320, False, "Biryani"),
    "Mutton Dum Biryani": ("Hyderabadi-style slow-cooked mutton biryani", 380, False, "Biryani"),
    "Hyderabadi Veg Dum Biryani": ("Vegetables and saffron rice sealed and dum-cooked", 240, True, "Biryani"),
    "Chicken 65": ("Spicy deep-fried chicken with curry leaves", 220, False, "Starters"),
    "Paneer Butter Masala": ("Paneer in a rich tomato-butter gravy", 260, True, "Curries"),
    "Dal Tadka": ("Yellow dal tempered with garlic and cumin", 180, True, "Curries"),
    "Garlic Naan": ("Tandoor naan brushed with garlic butter", 65, True, "Breads"),
    "Andhra Veg Thali": ("Rice, sambar, rasam, 2 curries, pickle, curd, papad", 210, True, "Meals"),
    "Andhra Chicken Curry Meals": ("Spicy Andhra chicken curry with rice, rasam, curd", 260, False, "Meals"),
    "Apollo Fish Fry": ("Tangy, spicy boneless fish fry", 290, False, "Seafood"),
    "Prawns Masala": ("Prawns in a coastal onion-tomato masala", 340, False, "Seafood"),
    "Fish Pulusu": ("Tamarind-based Andhra fish curry", 280, False, "Seafood"),
    "Curd Rice": ("Cooling curd rice with pomegranate and pickle", 70, True, "Meals"),
    "Gulab Jamun": ("Two warm milk dumplings in rose syrup", 80, True, "Desserts"),
    "Double Ka Meetha": ("Hyderabadi bread pudding with dry fruits", 90, True, "Desserts"),
}

DEMO_MENUS: dict[str, list[str]] = {
    "demo-babai-hotel": ["Ghee Karam Dosa", "Masala Dosa", "Idli Sambar", "Medu Vada", "Pesarattu",
                         "Ven Pongal", "Upma", "Filter Coffee"],
    "demo-sweet-magic": ["Andhra Veg Thali", "Paneer Butter Masala", "Dal Tadka", "Garlic Naan",
                         "Andhra Chicken Curry Meals", "Gulab Jamun", "Double Ka Meetha", "Masala Chai"],
    "demo-minerva-coffee": ["Idli Sambar", "Ghee Karam Dosa", "Medu Vada", "Upma", "Ven Pongal",
                            "Filter Coffee", "Masala Chai", "Curd Rice"],
    "demo-deccan-biryani": ["Vijayawada Boneless Chicken Biryani", "Mutton Dum Biryani",
                            "Hyderabadi Veg Dum Biryani", "Chicken 65", "Garlic Naan", "Gulab Jamun",
                            "Double Ka Meetha", "Masala Chai"],
    "demo-ruchis-coastal": ["Apollo Fish Fry", "Prawns Masala", "Fish Pulusu", "Andhra Chicken Curry Meals",
                            "Andhra Veg Thali", "Vijayawada Boneless Chicken Biryani", "Curd Rice", "Gulab Jamun"],
}


def _item(place_id: str, name: str) -> dict:
    desc, rupees, veg, cat = CATALOG[name]
    return {"id": hashlib.md5(f"{place_id}:{name}".encode()).hexdigest()[:10], "name": name,
            "description": desc, "price_paise": rupees * 100, "veg": veg, "category": cat}


def menu_for(place_id: str, veg_only: bool = False) -> list[dict]:
    names = DEMO_MENUS.get(place_id)
    if names is None:
        pool = [n for n, v in CATALOG.items() if v[2] or not veg_only]
        h = int(hashlib.sha256(place_id.encode()).hexdigest(), 16)
        start, step = h % len(pool), 5  # 5 is coprime with the pool sizes (24 all, 17 veg)
        names, seen = [], set()
        for i in range(len(pool)):
            n = pool[(start + i * step) % len(pool)]
            if n not in seen:
                seen.add(n); names.append(n)
            if len(names) == 9:
                break
    return [_item(place_id, n) for n in names]
