# Door Hub — food delivery (Python full stack, India / INR)

**Backend:** FastAPI + SQLAlchemy (SQLite) + WebSockets · **Frontend:** vanilla JS single page · **Data:** Google Maps Platform

## Data sources (automatic)
| | With `GOOGLE_MAPS_SERVER_KEY` | Zero-key live mode (default) | Offline / `OPEN_DATA=0` |
|---|---|---|---|
| Restaurants | Google Places (New) Nearby Search — name, rating, open-now, address, location, photos | OpenStreetMap **Overpass** (mirrors raced) → **Nominatim** category search | Curated Benz Circle catalog |
| Single place | Place Details (New) when a place isn't cached | – | – |
| Cover image | Google photo `photos[0].name` via `/api/photo?name=…` (`maxWidthPx=800`, ETag + `Cache-Control`) | Curated Indian-food HTTPS covers | same |
| Geocoding | Geocoding API | Nominatim | Anchors to Benz Circle |
| Delivery route | Routes API (traffic-aware) | **OSRM** road-snapped route | Curved estimate |
| Live map | Google Maps JS (`GOOGLE_MAPS_BROWSER_KEY`) | Built-in SVG street-route map | same |

Open data has **no ratings, photos or exact open-now status**, so those cards say "Not rated" and show a curated cover. Every cover image has an
`onerror` fallback (emoji on a gradient), so a broken image icon never appears. Open-data providers are public, rate-limited services (Nominatim: max 1 request/s, handled);
for production traffic use your own instances or the Google keys.

## Foursquare Places (optional extra source)
Set `FOURSQUARE_API_KEY` (a *service key* from foursquare.com/developers). Priority in `PLACES_PROVIDER=auto`: **Google → Foursquare → OpenStreetMap → demo**;
force one with `PLACES_PROVIDER=google|foursquare|osm|demo`. Uses the current API (`places-api.foursquare.com`, `Authorization: Bearer`, `X-Places-Api-Version: 2025-06-17`):
`GET /places/search` (ll, radius ≤ 100 km, limit ≤ 50) and `GET /places/{fsq_place_id}`. Rating is converted from Foursquare's 0–10 scale to 5 stars; cover = first photo
(`prefix + 800x600 + suffix`). `rating`, `photos`, `hours` are Premium fields, so `FOURSQUARE_PREMIUM=0` limits requests to cheaper Pro fields (no rating/photos/hours).
If Foursquare errors (bad key, quota, outage) the app falls back to open data/demo automatically; with `PLACES_PROVIDER=foursquare` the error is shown instead.
Foursquare's policy requires crediting them visually and linking venue pages; the app shows a text credit and a "View on Foursquare" link (use their logo before launch).
Try it without a key: `uvicorn tools.fake_foursquare:app --port 8790` then run the app with `FOURSQUARE_API_KEY=x FOURSQUARE_BASE_URL=http://127.0.0.1:8790 PLACES_PROVIDER=foursquare`.
See [docs/DRAWBACKS.md](docs/DRAWBACKS.md) for known limitations.

## Defaults you can change (`.env`)
`DEFAULT_LAT` / `DEFAULT_LNG` / `DEFAULT_ADDRESS` set where the page starts (Benz Circle, Vijayawada by default; users can search anywhere).
`MAX_RESULTS` (default 40, max 100) caps results per search, and `/api/restaurants?limit=N` overrides it per request. Sources cap themselves too:
Google Nearby returns at most 20, Foursquare 50, Overpass up to 60. The curated demo catalog is always the five Vijayawada venues.

## Two-step sign-up / login
Password **then** a one-time code by email or SMS (`docs/AUTH.md`). Locally it works out of the box: `run.sh`/`run.bat` turn on `AUTH_DEV_MODE`, so the code is shown in the dialog.
For real delivery set `SMTP_*` (email) and/or `TWILIO_*` (SMS) in `.env` and leave `AUTH_DEV_MODE` off. With neither configured and dev mode off, sign-up and login refuse
(503) rather than skip the second factor. To sign in with just email/phone + password instead (private installs), set `AUTH_REQUIRE_2FA=0`; to check or repair an account run `python -m tools.account check you@example.com`.

## Currency
All money is stored and computed as integer **paise** (₹110 = 11000) and shown as ₹110 / ₹110.50 with Indian digit grouping.
Delivery fee is ₹35 (`DELIVERY_FEE_PAISE` in `app/config.py`, also served by `/api/config`). Orders more than `MAX_DELIVERY_KM` (25) from the restaurant are rejected.

## Quick demo (no install)
Open `demo/door-hub-demo.html` in a browser (double-click). It runs the real UI against an in-browser mock backend with the curated Benz Circle catalog
(it does not call OpenStreetMap/Google; cover photos load from the internet and fall back to emoji offline). For live data run the server below.
Rebuild it after UI changes with `python tools/build_demo.py`.

## Run on localhost
`./run.sh` (macOS/Linux) or `run.bat` (Windows) → http://localhost:8000. Or manually:
```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # add your Google keys
uvicorn app.main:app --reload
```
Open http://localhost:8000. Tests: `pytest`.
Set `SIM_SPEED=10` to speed up the courier simulation.

## How it works
- `GET /api/restaurants` → Google Places, cached 60 s. `GET /api/geocode`, `GET /api/photo` (proxied so the server key never reaches the browser).
- `POST /api/orders` validates items/prices server-side, saves the order, starts a courier simulation along the Google route.
- `WS /ws/orders/{id}?token=…` streams status, ETA and courier position (owner only).

## Known limits (honest notes)
- **Menus are curated/generated** (`app/menu.py`, Veg / Non-Veg flag on every dish): Google has no menu data. Replace with your restaurant-partner data.
- **No payments**: orders are created unpaid (add Stripe in `create_order`).
- **Courier is simulated**, not a real driver app; tracking state lives in process memory (use Redis pub/sub for multiple workers).
- Set a strong `SECRET_KEY` in production and restrict both Google keys.

## Tests
```bash
pytest                      # 105 backend/provider/reliability/2FA tests (no network, no keys)
node tests/e2e/ui_check.js  # 108 headless-browser checks (needs: npm i -D playwright && npx playwright install chromium)
```
The browser suite spawns its own servers (demo catalog, fake Foursquare, stubbed Google Maps) and checks phone/tablet/desktop layout,
failure/empty states, search races, image fallbacks, WebSocket reconnect, restart-resume and the Google-map and built-in-map paths.
Past mistakes and their fixes are recorded in [docs/AUDIT.md](docs/AUDIT.md).

## Security / ops notes
* Set a real `SECRET_KEY` (otherwise one is generated once and stored in `.secret_key`). The `change-me` placeholder is ignored.
* Public endpoints are rate limited per IP; behind a reverse proxy start uvicorn with `--proxy-headers` so the real client IP is used (`RATE_LIMIT=0` disables).
* The tracking WebSocket authenticates with its first message `{"type":"auth","token":"<jwt>"}`; tokens are never put in URLs.
