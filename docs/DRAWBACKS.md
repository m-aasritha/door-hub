# Known drawbacks (current)

> Updated after the audit in [AUDIT.md](AUDIT.md). Items marked ✅ were fixed there; the rest are still open.

Each item marked **verified** was checked against the running app or the code, not assumed. Ordered by how much they matter before real users touch this.
Nothing here is fixed yet; "Fix" is the suggested remedy.

## High — product / money / security
1. ⚠️ (now labelled, still open) **Menus and prices are invented for real businesses.** Google, Foursquare and OpenStreetMap give a venue, never a menu; `app/menu.py` generates one.
   A user can "order" from a real restaurant that never hears about it. The menu now shows a "Sample menu & prices for this demo" notice.
   *Fix:* label menus "Sample menu", or only enable ordering for onboarded partner restaurants with their own menu table.
2. **Delivery tracking is a simulation.** Courier position, ETA and status changes come from timers in `app/tracking.py`, not a driver app.
   *Fix:* a courier app/API posting real GPS + status events; keep the simulator behind a `DEMO` flag.
3. **No payments, no restaurant or courier side.** Orders are written to SQLite and go nowhere. *Fix:* payment provider (webhooks) + a restaurant accept/reject flow.
4. ✅ **Open endpoints that spend paid quota** — now rate limited per IP (search 60/min, geocode 30, reverse 20, photo 600, auth 10, orders 20). `/api/restaurants`, `/api/geocode`, `/api/photo` need no login and have no rate limit
   (**verified**: 60 rapid calls, 60 × HTTP 200). Anyone can drain your Google/Foursquare quota. *Fix:* per-IP rate limiting, and a short cache on geocode/photo.
5. ✅ **Google photo proxy server-side cache** — added (6 h LRU). (**verified**). Every browser cache miss is another billed Photos request; each restaurant card loads one.
   *Fix:* cache photo bytes (disk/Redis) keyed by photo name; keep ETag/Cache-Control.
6. ◐ **Auth weaknesses.** ✅ fixed: generated `SECRET_KEY` persists, `change-me` rejected, WS token no longer in URLs, login throttled. Still open (see also docs/AUTH.md: two-step login now exists; no password reset yet): If `SECRET_KEY` is unset it is random per start (**verified**), so every login dies on restart and multiple workers disagree.
   The WebSocket token travels in the URL and shows up in access logs (**verified**: `…/ws/orders/1?token=eyJ…`). The JWT lives in `localStorage`, readable by any XSS
   (output is escaped, but there is no CSP). No login throttling, lockout, email verification, password reset or token revocation.
   *Fix:* require `SECRET_KEY`, send the WS token in the first message or a subprotocol, httpOnly cookies, CSP, rate-limit auth routes.

## Medium — reliability / scale
7. ◐ **Single-process, in-memory state.** ✅ eviction + restart resume added. Still open: multiple workers need Redis pub/sub. Tracking tasks, the latest order state, restaurant lookups and caches live in process memory.
   A restart restarts an in-flight ride from the beginning; a second worker cannot serve another worker's WebSocket. None of it is evicted
   (**verified**: no `del`/`pop`/TTL sweep for `hub.state`, `hub.routes`, `RESTAURANTS`, `_geo_cache`) — memory only grows. *Fix:* Redis pub/sub + TTL eviction.
8. ✅ **WebSocket reconnect** — implemented (backoff, polling fallback). (**verified**: no `onclose` handling). A dropped connection freezes the tracker silently. *Fix:* reconnect with backoff; the server already replays state.
9. ◐ **Database:** ✅ DB work moved off the event loop. Still open: `create_all` only, no migrations (**verified**) — any column change breaks existing databases (it already happened once, `total_cents` → `total_paise`).
   SQLite; synchronous DB calls inside `async` handlers block the event loop (**verified** in `create_order`). *Fix:* Alembic + Postgres + sync endpoints or `run_in_threadpool`.
10. **No idempotency on `POST /api/orders`;** a retried request creates a second order. The 25 km limit uses straight-line distance, not the road route. No cancel/refund.
11. ✅ **Geolocation orders have a real address** — reverse geocoded. "Use Current Location" stores the literal text "Current location" (**verified**) because nothing reverse-geocodes it.

## Medium — data quality
12. **Open-data mode is best-effort.** Public Overpass/Nominatim/OSRM are rate-limited with no SLA and ask not to be used for production traffic.
    OSM has no ratings or photos, and `open_now` is unknown: `opening_hours` is collected but never evaluated (**verified**). Quality of names/cuisines varies by area.
13. **Foursquare** (new in this change): `rating`, `photos` and `hours` are *Premium* fields (billed higher; `FOURSQUARE_PREMIUM=0` requests Pro fields only).
    Food places are picked by category *name* heuristics because I could not verify a stable category-id taxonomy. Foursquare's policy asks for a visual credit
    (logo) and a link back; the app uses a text credit + link, so swap in their logo before launch. Verified only against mocks and a header-enforcing fake server — never against the real API (no key).
14. **Stock cover images** (Unsplash) are matched by cuisine keyword, not the venue's own photo, so they can mislead. Rating scales differ per source (Google 5, Foursquare 10 → converted), so "Top Rated" is not comparable across sources.

## Lower — process
15. ✅ **Browser/UI tests** are now in `tests/e2e/ui_check.js`. I ran Playwright checks from scratch scripts; only the API/provider tests are committed (**verified**: `tests/` has pytest files only).
    The keyed Google path is covered by mocks only. No CI, linter, Dockerfile, health endpoint or structured logging.
16. **Compliance/UX gaps:** no terms/privacy page or geolocation consent copy, no focus trap in the drawer, English only, no taxes/tips, flat delivery fee.
