# Audit log — mistakes found, causes, fixes

Every item below was **reproduced** (probe script, failing test, or browser run) before it was fixed, and now has a regression test
(`tests/test_reliability.py`, `tests/test_providers.py`, or `tests/e2e/ui_check.js`).

## Backend, data sources and fallbacks
| # | Mistake | Cause | Fix |
|---|---|---|---|
| 1 | Restaurants/geocoding returned **HTTP 502** whenever Google rejected a call (billing off, quota, 403) | Provider errors were raised straight to the route; fallback only existed for "no key" | Provider chain **Google → Foursquare → OpenStreetMap → demo**; failures are logged and skipped, results carry `fallback_from` so the UI explains it. Forced `PLACES_PROVIDER` still surfaces its error. Geocoding: Google → Nominatim → offline anchor |
| 2 | In dense areas the **nearest** restaurants could be missing | Overpass `out center 60` returns the first 60 by OSM id, not by distance | Ask for 250, sort by distance, then cut |
| 3 | Results beyond the chosen radius | Nominatim category search uses a square box; radius never re-checked | Radius filter on every live source (empty result → UI offers "Search 10 km") |
| 4 | Each search stalled ~8 s while open-data services were down | No memory of recent failure | Circuit breaker: skip open data for 60 s after a total failure |
| 5 | "Task was destroyed but pending" noise; possible cross-loop lock errors | Cancelled race tasks never awaited; module-level `asyncio.Lock` | Tasks reaped with `gather`; one lock per event loop |
| 6 | `.env` silently ignored the **first key** on Windows; quotes/comments kept in values; a bad number **crashed startup**; `SECRET_KEY=change-me` accepted; secret changed every restart | `read_text()` with default encoding keeps the UTF‑8 BOM; naive `split("=")`; unguarded `int()/float()`; random secret per start | BOM/`export`/quote/inline-comment aware loader; safe numeric parsing with warnings; placeholder treated as unset; generated secret persisted to `.secret_key` |
| 7 | Order times shown **hours off** for non-UTC users | SQLite returns naive datetimes; JSON had no offset so browsers read UTC as local | Always serialise as UTC with `Z` |
| 8 | Orders stuck at "Order Placed/Preparing" after a restart; a resumed ride **restarted from the beginning** | Resume only happened when someone opened a WebSocket, and always from step 1 | `resume_all()` at startup; ride resumes from persisted status/ETA; unfinished orders older than 2 h are closed out |
| 9 | A failing delivery step could strand an order silently | Unhandled exception in a fire-and-forget task | Route lookup falls back to an arc; DB writes off the loop and guarded; done-callback logs and lets the next connect restart |
| 10 | Memory grew without bound | No eviction for tracking state, restaurant lookups, caches | Finished orders evicted after a grace period; bounded LRU stores |
| 11 | JWT visible in access logs | WebSocket token travelled in the URL | Token sent in the **first message**; URL token no longer accepted; ping/pong + idle timeout |
| 12 | Anyone could drain paid API quota / brute-force login | No rate limiting | Per-IP sliding-window limits on search, geocode, reverse, photo, auth, orders (`RATE_LIMIT=0` to disable) |
| 13 | Every photo view was a billed Google request | Photo proxy had no server cache | 6 h in-memory cache + ETag/Cache-Control |
| 14 | Ordering failed with "unknown restaurant" after a restart; blocking DB calls inside async handler | `create_order` read only the in-memory cache; sync SQLAlchemy on the event loop | Hydrate via Place Details; insert in a threadpool |
| 15 | Whitespace-only addresses accepted; up to 800 items per order; duplicate-email race returned 500 | Missing validators / no IntegrityError handling | Validators (address, ≤50 items), 409 on race |
| 16 | "Use current location" stored the literal text "Current location" as the delivery address | No reverse geocoding | `/api/reverse` (Google → Nominatim), short labels like "Koramangala, Bengaluru" |
| 17 | Tests shared one SQLite file that a module fixture deleted mid-run | Cleanup in the wrong scope; env set in several modules | Single `conftest.py` (env, per-test state reset, session DB) |

**Currency/prices:** no mismatch found. Every menu, cart line, delivery fee and order-history line is integer paise rendered as ₹; the server rebuilds totals from its own
menu (a client-sent `price_paise` is ignored — tested). Improvements: order history and the tracker now itemise each line and the ₹35 fee, and quantities are capped client-side to match the server.

## Frontend
| # | Mistake | Cause | Fix |
|---|---|---|---|
| 18 | A slow older search could overwrite a newer one | No request sequencing | Sequence tokens for search and menu loads |
| 19 | Blank grid on API errors; "No restaurants match this filter" shown for a zero-result search | No error/empty states | Skeletons, error panel with **Try again**, empty panel with **Search 10 km**/**Back to Benz Circle**, filter-empty panel with **Reset** |
| 20 | A failed order threw the user out of the drawer with a notice at the top of the page | `closeDrawer()` in the catch block | Error shown inline above the button; cart kept; 401 re-opens login, 404 refreshes the list |
| 21 | Keyboard focus lost on every +/−; no focus trap; per-render listeners | Whole body re-rendered, listeners re-attached | Focus restored to the control used; Tab trapped in the drawer; delegated listeners |
| 22 | Tracker froze silently if the socket dropped; no recovery after a server restart | No `onclose` handling | Exponential-backoff reconnect (+ heartbeat), polling fallback while down, visibility-change reconnect, "Live / Reconnecting…" banner |
| 23 | Google map could hang forever or show Google's error overlay with a bad key | No load timeout; `gm_authFailure` unhandled | 8 s load timeout, auth-failure hook and try/catch → built-in SVG map with the same route/scooter |
| 24 | Failed Google/Foursquare photo jumped straight to an emoji | `onerror` only removed the image | Chain: primary → curated cover (`cover_fallback`) → gradient + emoji |
| 25 | **Phones: page wider than the screen (zoomed out)**, chip strip 360 px tall | `flex-direction: column` + `flex-wrap: wrap` made the line as wide as the chip row; `flex-basis` acts as height in a column | `nowrap`, `min-width:0`, `flex:0 0 auto` on phones |
| 26 | My own overflow check missed #25 | On mobile emulation the layout viewport *grows* with content, so `scrollWidth > innerWidth` is never true | Check now also requires `innerWidth == device width` |
| 27 | Standalone demo drifted from the real API | Mock written once | Mock mirrors WS first-message auth, ping/pong, `/api/reverse`, order validation, `status_text`, `interval_ms`; rebuilt from the real CSS/JS |
| 28 | UI tests existed only as scratch scripts | — | `tests/e2e/ui_check.js` (83 checks, spawns its own servers) |

## Enhancements
* **Discovery:** radius selector (1/3/5/10 km), sort (nearest / top rated / fastest), name-or-cuisine filter, filter chips with live counts (impossible ones disabled), recent searches,
  short readable address labels, reverse-geocoded current location, source/fallback notices, "Sample menu" label on generated menus, distances shown in m/km.
* **Tracking:** continuous scooter glide timed to the server's update interval, plain-language status text, live "x m away" and ETA countdown, itemised order summary,
  resume-from-saved-progress, automatic "Your Orders" refresh on every transition plus a 12 s safety poll.
