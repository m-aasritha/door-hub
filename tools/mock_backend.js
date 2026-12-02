// In-browser mock of the Door Hub API + WebSocket so the UI runs from a single HTML file (no server).
(() => {
  const DATA = __DATA__;
  const FEE = 3500, KEY = "demo-token-", TWO_FACTOR = false;  // like the real server's default: credentials are enough (flip to demo the code step)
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

  // ---- two-step verification (mirrors the real API; codes are always shown because the demo has no email/SMS provider) ----
  const challenges = {}, RESEND = 10;
  const rnd = () => String(Math.floor(Math.random() * 1e6)).padStart(6, "0");
  const mask = (ch, d) => ch === "sms" ? d.slice(0, 3) + "•".repeat(Math.max(3, d.length - 6)) + d.slice(-3) : d[0] + "***@" + d.split("@")[1];
  const normPhone = (raw) => { if (!raw) return null; let s = raw.replace(/[\s().-]/g, ""); if (s.startsWith("00")) s = "+" + s.slice(2);
    if (!s.startsWith("+")) { if (!/^\d+$/.test(s)) return null; s = "+91" + s.replace(/^0/, ""); } return /^\+[1-9]\d{7,14}$/.test(s) ? s : null; };
  const pub = (u) => ({ id: u.id, name: u.name, email: u.email, phone: u.phone ? mask("sms", u.phone) : null, email_verified: !!u.ev, phone_verified: !!u.pv });
  const chans = (u, purpose) => ["email", ...(u.phone && (purpose === "signup" || u.pv) ? ["sms"] : [])];
  const describe = (c, u) => ({ step: "verify", challenge_id: c.id, purpose: c.purpose, channel: c.channel, sent_to: mask(c.channel, c.dest), expires_in: 300, resend_in: RESEND, channels: chans(u, c.purpose), dev_code: c.code });
  const start = (u, purpose, channel) => { const c = { id: "c" + Math.random().toString(36).slice(2), uid: u.id, purpose, channel, dest: channel === "sms" ? u.phone : u.email, code: rnd(), attempts: 0, resends: 0, sent: Date.now(), done: false };
    challenges[c.id] = c; return c; };
  function authApi(path, b) {
    if (path === "/api/auth/signup") {
      const email = (b.email || "").toLowerCase().trim(), phone = normPhone(b.phone);
      if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return json({ detail: "Enter a valid email address." }, 422);
      if (b.phone && !phone) return json({ detail: "Enter a valid phone number, e.g. +91 98765 43210." }, 422);
      if (b.channel === "sms" && !phone) return json({ detail: "Add a phone number to receive the code by SMS." }, 422);
      let u = Object.values(users).find((x) => x.email === email);
      if (u && (!TWO_FACTOR || u.ev || u.pv)) return json({ detail: "An account with this email already exists. Please log in." }, 409);
      if (Object.values(users).some((x) => x.phone && x.phone === phone && x.id !== u?.id && (!TWO_FACTOR || x.ev || x.pv))) return json({ detail: "That phone number is already registered. Please log in." }, 409);
      if (!u) u = users[++uid] = { id: uid, email }; Object.assign(u, { name: (b.name || "").trim() || "Customer", phone, pw: b.password, ev: false, pv: false });
      if (!TWO_FACTOR) return json({ token: KEY + u.id, user: pub(u) });
      return json(describe(start(u, "signup", b.channel || "email"), u));
    }
    if (path === "/api/auth/login") {
      const ident = (b.identifier || b.email || "").trim().toLowerCase(), ph = ident.includes("@") ? null : normPhone(ident);
      const u = Object.values(users).find((x) => (ident.includes("@") ? x.email === ident : ph && x.phone === ph && (x.pv || !TWO_FACTOR)));
      if (!u || u.pw !== b.password) return json({ detail: "Invalid email/phone or password" }, 401);
      if (!TWO_FACTOR) return json({ token: KEY + u.id, user: pub(u) });
      const ok = chans(u, "login"); const ch = ok.includes(b.channel) ? b.channel : (u.pv && !u.ev && ok.includes("sms") ? "sms" : "email");
      return json(describe(start(u, "login", ch), u));
    }
    if (path === "/api/auth/verify") {
      const c = challenges[b.challenge_id]; if (!c || c.done) return json({ detail: "This verification has ended. Please start again." }, 400);
      if (c.attempts >= 5) { c.done = true; return json({ detail: "Too many incorrect attempts. Please start again." }, 429); }
      c.attempts++;
      if (String(b.code).trim() !== c.code) { const left = 5 - c.attempts; if (left <= 0) c.done = true;
        return json({ detail: left > 0 ? `Incorrect code. ${left} attempt${left === 1 ? "" : "s"} left.` : "Too many incorrect attempts. Please start again." }, 400); }
      c.done = true; const u = users[c.uid]; if (c.channel === "email") u.ev = true; else u.pv = true;
      return json({ token: KEY + u.id, user: pub(u) });
    }
    if (path === "/api/auth/resend") {
      const c = challenges[b.challenge_id]; if (!c || c.done) return json({ detail: "This verification has ended. Please start again." }, 400);
      const u = users[c.uid], wait = RESEND - (Date.now() - c.sent) / 1000;
      if (wait > 0) return json({ detail: `Please wait ${Math.ceil(wait)}s before requesting another code.` }, 429);
      if (c.resends >= 3) return json({ detail: "You've requested too many codes. Please start again." }, 429);
      if (b.channel && b.channel !== c.channel) { if (!chans(u, c.purpose).includes(b.channel)) return json({ detail: "That way of receiving a code isn't available for this account." }, 400); c.channel = b.channel; c.dest = b.channel === "sms" ? u.phone : u.email; }
      c.code = rnd(); c.resends++; c.attempts = 0; c.sent = Date.now(); return json(describe(c, u));
    }
    return json({ detail: "Not found" }, 404);
  }

  const realFetch = window.fetch.bind(window);
  window.fetch = async (url, opts = {}) => {
    const u = new URL(url, location.href), p = u.pathname, body = opts.body ? JSON.parse(opts.body) : null;
    if (!p.startsWith("/api/") && !p.includes("/api/")) return realFetch(url, opts);
    const path = p.slice(p.indexOf("/api/"));
    await new Promise((r) => setTimeout(r, 120));
    if (path === "/api/config") return json({ maps_key: null, google_live: false, data_source: "demo", default_location: DATA.default_location, two_factor: TWO_FACTOR, max_results: 40, delivery_fee_paise: FEE, currency: "INR" });
    if (path === "/api/restaurants") { const lat = +u.searchParams.get("lat"), lng = +u.searchParams.get("lng");
      return json(DATA.restaurants.map((r) => ({ ...r, distance_m: Math.round(hav([lat, lng], [r.lat, r.lng])) })).sort((x, y) => x.distance_m - y.distance_m)
        .slice(0, +u.searchParams.get("limit") || 40)); }
    if (path === "/api/reverse") { const lat = +u.searchParams.get("lat"), lng = +u.searchParams.get("lng");
      return json({ address: `Pinned location (${lat.toFixed(4)}, ${lng.toFixed(4)})`, resolved: false, lat, lng }); }
    let m = path.match(/^\/api\/restaurants\/([^/]+)\/menu$/);
    if (m) { const id = decodeURIComponent(m[1]), r = DATA.restaurants.find((x) => x.place_id === id);
      return r ? json({ restaurant: r, items: DATA.menus[id] }) : json({ detail: "Unknown restaurant" }, 404); }
    if (path === "/api/geocode") return json({ address: u.searchParams.get("address"), lat: 16.5062, lng: 80.6480, demo: true });
    if (path.startsWith("/api/auth/")) return authApi(path, body);
    const usr = userFrom(opts);
    if (path === "/api/me") return usr ? json(pub(usr)) : json({ detail: "Not authenticated" }, 401);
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
