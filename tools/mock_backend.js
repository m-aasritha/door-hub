// In-browser mock of the Door Hub API + WebSocket so the UI runs from a single HTML file (no server).
(() => {
  const DATA = __DATA__;
  const FEE = 3500, KEY = "demo-token-";
  const users = {}, orders = []; let uid = 0, oid = 0;
  const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  const hav = (a, b) => { const R = 6371000, r = Math.PI / 180, dp = (b[0] - a[0]) * r, dl = (b[1] - a[1]) * r;
    const h = Math.sin(dp / 2) ** 2 + Math.cos(a[0] * r) * Math.cos(b[0] * r) * Math.sin(dl / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(h)); };
  const userFrom = (opts) => { const t = ((opts.headers || {}).Authorization || "").replace("Bearer ", ""); return users[t.replace(KEY, "")] || null; };
  const sims = {}; // order id -> {state, route, listeners}
  const TEXT = { placed: "Order placed — waiting for the restaurant to accept", preparing: "The restaurant is preparing your food",
    on_the_way: "Your courier is on the way", delivered: "Delivered — enjoy your meal!" };

  function startSim(o) {
    const a = [o.restaurant.lat, o.restaurant.lng], b = [o.destination.lat, o.destination.lng], N = 40;
    // gentle arc (quadratic Bezier) so the path reads like a road rather than a ruler line
    const c = [(a[0] + b[0]) / 2 - (b[1] - a[1]) * 0.18, (a[1] + b[1]) / 2 + (b[0] - a[0]) * 0.18];
    const route = Array.from({ length: N + 1 }, (_, i) => { const t = i / N, u = 1 - t;
      return [u * u * a[0] + 2 * u * t * c[0] + t * t * b[0], u * u * a[1] + 2 * u * t * c[1] + t * t * b[1]]; });
    const dist = hav(a, b) * 1.25, total = Math.max(120, Math.round(dist / (25000 / 3600))); // seconds of "real" ETA
    const S = sims[o.id] = { state: null, route, ls: new Set() };
    const emit = (status, eta, pos, withRoute) => { o.status = status; o.eta_seconds = eta;
      S.state = { order_id: o.id, status, status_text: TEXT[status], eta_seconds: eta, courier: pos ? { lat: pos[0], lng: pos[1] } : null, route: withRoute ? route : null,
        distance_m: Math.round(dist), route_source: "estimate", interval_ms: status === "on_the_way" ? 600 : null };
      S.ls.forEach((f) => f(S.state)); };
    emit("placed", total + 900, null, true);
    setTimeout(() => emit("preparing", total + 600, null, false), 1500);
    // Demo speed: the ride takes ~24 s while the ETA counts down in "real" seconds scaled 5x for visibility.
    setTimeout(() => { let i = 0; const tick = () => { emit("on_the_way", Math.round(total * (1 - i / N) / 5), route[i], i === 0);
      if (i++ < N) setTimeout(tick, 600); else emit("delivered", 0, route[N], false); }; tick(); }, 4500);
  }

  const realFetch = window.fetch.bind(window);
  window.fetch = async (url, opts = {}) => {
    const u = new URL(url, location.href), p = u.pathname, body = opts.body ? JSON.parse(opts.body) : null;
    if (!p.startsWith("/api/") && !p.includes("/api/")) return realFetch(url, opts);
    const path = p.slice(p.indexOf("/api/"));
    await new Promise((r) => setTimeout(r, 120));
    if (path === "/api/config") return json({ maps_key: null, google_live: false, data_source: "demo", default_location: DATA.default_location, max_results: 40, delivery_fee_paise: FEE, currency: "INR" });
    if (path === "/api/restaurants") { const lat = +u.searchParams.get("lat"), lng = +u.searchParams.get("lng");
      return json(DATA.restaurants.map((r) => ({ ...r, distance_m: Math.round(hav([lat, lng], [r.lat, r.lng])) })).sort((x, y) => x.distance_m - y.distance_m)
        .slice(0, +u.searchParams.get("limit") || 40)); }
    if (path === "/api/reverse") { const lat = +u.searchParams.get("lat"), lng = +u.searchParams.get("lng");
      return json({ address: `Pinned location (${lat.toFixed(4)}, ${lng.toFixed(4)})`, resolved: false, lat, lng }); }
    let m = path.match(/^\/api\/restaurants\/([^/]+)\/menu$/);
    if (m) { const id = decodeURIComponent(m[1]), r = DATA.restaurants.find((x) => x.place_id === id);
      return r ? json({ restaurant: r, items: DATA.menus[id] }) : json({ detail: "Unknown restaurant" }, 404); }
    if (path === "/api/geocode") return json({ address: u.searchParams.get("address"), lat: 16.5062, lng: 80.6480, demo: true });
    if (path === "/api/auth/signup" || path === "/api/auth/login") {
      const email = (body.email || "").toLowerCase(); let usr = Object.values(users).find((x) => x.email === email);
      if (path.endsWith("signup")) { if (usr) return json({ detail: "Email already registered" }, 409); usr = users[++uid] = { id: uid, email, name: body.name, pw: body.password }; }
      else if (!usr || usr.pw !== body.password) return json({ detail: "Invalid email or password" }, 401);
      return json({ token: KEY + usr.id, user: { id: usr.id, name: usr.name, email: usr.email } }); }
    const usr = userFrom(opts);
    if (path === "/api/me") return usr ? json({ id: usr.id, name: usr.name, email: usr.email }) : json({ detail: "Not authenticated" }, 401);
    if (!usr) return json({ detail: "Not authenticated" }, 401);
    if (path === "/api/orders" && opts.method === "POST") {
      const r = DATA.restaurants.find((x) => x.place_id === body.place_id), cat = Object.fromEntries(DATA.menus[body.place_id].map((i) => [i.id, i]));
      if (hav([r.lat, r.lng], [body.lat, body.lng]) > 25000) return json({ detail: "Delivery address is more than 25 km from this restaurant" }, 400);
      if ((body.address || "").trim().length < 3) return json({ detail: "Delivery address is required" }, 422);
      if (body.items.reduce((a, l) => a + l.qty, 0) > 50) return json({ detail: "Orders are limited to 50 items" }, 422);
      let sub = 0; const items = []; for (const l of body.items) { const it = cat[l.item_id]; if (!it) return json({ detail: "Unknown item" }, 400);
        sub += it.price_paise * l.qty; items.push({ name: it.name, qty: l.qty, price_paise: it.price_paise, veg: it.veg }); }
      const o = { id: ++oid, user_id: usr.id, restaurant: { place_id: r.place_id, name: r.name, lat: r.lat, lng: r.lng },
        destination: { address: body.address, lat: body.lat, lng: body.lng }, items, total_paise: sub + FEE, status: "placed", eta_seconds: 0, created_at: new Date().toISOString() };
      orders.unshift(o); startSim(o); return json(o, 201); }
    if (path === "/api/orders") return json(orders.filter((o) => o.user_id === usr.id).slice(0, 50));
    m = path.match(/^\/api\/orders\/(\d+)$/);
    if (m) { const o = orders.find((x) => x.id === +m[1] && x.user_id === usr.id); return o ? json(o) : json({ detail: "Order not found" }, 404); }
    return json({ detail: "Not found" }, 404);
  };

  window.WebSocket = class {
    constructor(url) { this.readyState = 0; const id = +url.match(/orders\/(\d+)/)[1]; this._id = id; this._authed = false;
      setTimeout(() => { this.readyState = 1; this.onopen && this.onopen({}); }, 0); }
    _emit(obj) { this.onmessage && this.onmessage({ data: JSON.stringify(obj) }); }
    send(data) {
      if (data === "ping") return setTimeout(() => this._emit({ type: "pong" }), 0);
      let msg; try { msg = JSON.parse(data); } catch { return; }
      if (msg.type !== "auth" || this._authed) return;
      const S = sims[this._id], uid = +String(msg.token || "").replace(KEY, "");
      const o = orders.find((x) => x.id === this._id);
      if (!users[uid] || !o || o.user_id !== uid || !S) { this.readyState = 3; return this.onclose && this.onclose({ code: 4401 }); }
      this._authed = true; this._f = (st) => this._emit(st); S.ls.add(this._f); this._S = S;
      if (S.state) setTimeout(() => this._f({ ...S.state, route: S.route }), 0);
    }
    close() { this._S?.ls.delete(this._f); this.readyState = 3; }
  };
})();
