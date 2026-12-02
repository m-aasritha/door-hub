/* Door Hub frontend (vanilla JS). All money is integer paise; the server is the source of truth for prices. */
const $ = (s, r = document) => r.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// ₹249 for whole rupees, ₹249.50 otherwise; Indian digit grouping (₹1,25,000).
const inr = (paise) => { const r = paise / 100, whole = Number.isInteger(r);
  return "₹" + r.toLocaleString("en-IN", { minimumFractionDigits: whole ? 0 : 2, maximumFractionDigits: 2 }); };
const STEPS = [["placed", "Order Placed"], ["preparing", "Preparing"], ["on_the_way", "Out for Delivery"], ["delivered", "Delivered"]];
const LABEL = Object.fromEntries(STEPS);
const ROUTE_LABEL = { google: "Google Routes", osrm: "real roads via OSRM", estimate: "estimated path" };
const FILTERS = [["all", "All"], ["veg", "Pure Veg"], ["biryani", "Biryani"], ["tiffins", "Tiffins"], ["top", "Top Rated"], ["open", "Open now"]];
const FILTER_TEST = { all: () => true, veg: (r) => r.tags?.includes("veg"), biryani: (r) => r.tags?.includes("biryani"),
  tiffins: (r) => r.tags?.includes("tiffins"), top: (r) => r.tags?.includes("top"), open: (r) => r.open_now === true };
const DEFAULT_LOC = { lat: 16.5062, lng: 80.6480, address: "Benz Circle, Vijayawada" };
const MAX_LINE_QTY = 20, MAX_ITEMS = 50;
const store = { get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode / quota: non-critical */ } } };

const state = { token: store.get("token", null), user: null, cfg: {}, loc: { ...DEFAULT_LOC }, list: [], filter: "all", q: "",
  sort: store.get("sort", "distance"), radius: store.get("radius", 3000), rest: null, menu: [], cart: {}, view: null, orders: [],
  pendingCheckout: false, placing: false, orderError: "", mapsBroken: false };
let trk = null; // active tracking session

// ---------------------------------------------------------------- helpers
async function api(path, opts = {}) {
  const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), opts.timeout || 20000);
  const headers = { "Content-Type": "application/json", ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}) };
  let r;
  try { r = await fetch(path, { ...opts, headers, signal: ctl.signal, body: opts.body ? JSON.stringify(opts.body) : undefined }); }
  catch (e) { throw new Error(e.name === "AbortError" ? "The request timed out — please try again." : "Can't reach the server. Check your connection and try again."); }
  finally { clearTimeout(timer); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = Array.isArray(data.detail) ? data.detail[0]?.msg?.replace(/^Value error, /, "") : data.detail;
    const e = new Error(d || (r.status === 429 ? "Too many requests — please wait a moment." : `Request failed (${r.status})`)); e.status = r.status; throw e;
  }
  return data;
}
function notice(msg, kind = "") { const n = $("#notice"); n.textContent = msg || ""; n.hidden = !msg; n.className = "notice" + (kind ? " " + kind : ""); }
const hav = (a, b) => { const R = 6371000, r = Math.PI / 180, dp = (b.lat - a.lat) * r, dl = (b.lng - a.lng) * r;
  const h = Math.sin(dp / 2) ** 2 + Math.cos(a.lat * r) * Math.cos(b.lat * r) * Math.sin(dl / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(h)); };
const fmtKm = (m) => m < 950 ? `${Math.round(m / 10) * 10} m` : `${(m / 1000).toFixed(1)} km`;

// ---------------------------------------------------------------- auth (two steps: password, then a one-time code by email or SMS)
const auth = { mode: "login", step: 1, ch: null, timer: null };   // ch = the pending verification challenge from the server
function renderAuth() {
  $("#auth-area").innerHTML = state.user
    ? `<span class="meta hello">Hi, ${esc(state.user.name)}</span><button class="ghost small" id="logout">Log out</button>`
    : `<button id="login-open">Log in</button>`;
}
$("#auth-area").addEventListener("click", (e) => {  // delegated: no per-render listeners to leak or duplicate
  if (e.target.id === "logout") logout();
  if (e.target.id === "login-open") openAuth("login");
});
function logout() {
  store.set("token", null); state.token = null; state.user = null; state.orders = []; state.cart = {};
  closeTracking(); renderAuth(); updateBadge();
  if (state.view === "orders" || state.view === "track" || state.view === "menu") closeDrawer();
}
const form = () => $("#auth-form");
const field = (n) => form().elements[n];
const authError = (m) => { $("#auth-error").textContent = m || ""; };
function openAuth(mode = "login") {
  setMode(mode); showStep(1); form().reset(); field("channel").value = "email"; authError("");
  $("#auth-dialog").showModal(); (mode === "signup" ? field("name") : field("identifier")).focus();
}
function setMode(m) {
  auth.mode = m; const su = m === "signup";
  $("#auth-title").textContent = su ? "Create your account" : "Log in";
  const two = state.cfg.two_factor !== false;
  $("#auth-sub").textContent = su ? (two ? "We'll send a one-time code to verify your email or phone." : "Create your account with your email and a password.")
                                  : (two ? "Enter your details — we'll then send you a one-time code." : "Enter your email or phone number and password.");
  $("#channel-pick").dataset.off = two ? "" : "1";
  form().querySelectorAll("[data-signup]").forEach((i) => { i.hidden = !su; });
  form().querySelectorAll("[data-login]").forEach((i) => { i.hidden = su; });
  field("password").autocomplete = su ? "new-password" : "current-password";
  $("#channel-pick").hidden = !su || state.cfg.two_factor === false; updateChannelPick();
  $("#auth-switch").textContent = su ? "Have an account? Log in" : "Need an account? Sign up";
  $("#auth-submit").textContent = "Continue";
}
function updateChannelPick() {  // SMS can only be chosen once a phone number has been typed
  const hasPhone = field("phone").value.trim().length >= 6, sms = form().querySelector("[name=channel][value=sms]");
  sms.disabled = !hasPhone; if (!hasPhone && sms.checked) field("channel").value = "email";
}
form().addEventListener("input", (e) => { if (e.target.name === "phone") updateChannelPick(); authError(""); });
function showStep(n) {
  auth.step = n; $("#step-credentials").hidden = n !== 1; $("#step-code").hidden = n !== 2;
  $("#auth-switch").hidden = n === 2; $("#auth-cancel").textContent = n === 2 ? "Back" : "Cancel";
  $("#auth-submit").textContent = n === 2 ? "Verify & continue" : "Continue";
  if (n === 1) { clearInterval(auth.timer); auth.ch = null; $("#dev-code").hidden = true; field("code").value = ""; }
}
function showChallenge(ch) {
  auth.ch = ch; showStep(2); authError(""); field("code").value = "";
  const via = ch.channel === "sms" ? "text message" : "email";
  $("#code-msg").innerHTML = `We sent a 6-digit code by ${via} to <b>${esc(ch.sent_to)}</b>. It expires in ${Math.round(ch.expires_in / 60)} minutes.`;
  const dev = $("#dev-code"); dev.hidden = !ch.dev_code;
  if (ch.dev_code) dev.innerHTML = `Dev mode: no ${via} provider is configured, so your code is <b>${esc(ch.dev_code)}</b>. <small>(Never shown on a real server.)</small>`;
  const other = (ch.channels || []).find((c) => c !== ch.channel), sw = $("#switch-channel");
  sw.hidden = !other; sw.dataset.channel = other || ""; sw.textContent = other === "sms" ? "Send by text message instead" : "Send by email instead";
  startResendTimer(ch.resend_in); field("code").focus();
}
function startResendTimer(seconds) {
  clearInterval(auth.timer); const btn = $("#resend"); let left = Math.max(0, seconds | 0);
  const tick = () => { btn.disabled = left > 0; btn.textContent = left > 0 ? `Resend code in ${left}s` : "Resend code"; if (left-- <= 0) clearInterval(auth.timer); };
  tick(); auth.timer = setInterval(tick, 1000);
}
const phoneish = (v) => /^[+\d][\d\s().-]{5,}$/.test(v) && !v.includes("@");
async function authStep1() {
  const su = auth.mode === "signup", v = (n) => field(n).value.trim(), body = { password: field("password").value };
  if (su) {
    if (!v("name")) return authError("Please enter your name.");
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v("email"))) return authError("Enter a valid email address.");
    if (v("phone") && !phoneish(v("phone"))) return authError("Enter a valid phone number, e.g. +91 98765 43210.");
    Object.assign(body, { name: v("name"), email: v("email"), phone: v("phone") || null, channel: field("channel").value });
  } else {
    if (!v("identifier")) return authError("Enter your email or phone number.");
    body.identifier = v("identifier");
  }
  if (body.password.length < 6) return authError("Your password must be at least 6 characters.");
  const res = await api(su ? "/api/auth/signup" : "/api/auth/login", { method: "POST", body });
  if (res.token) return finishAuth(res);  // two-step verification is off on this server: credentials were enough
  showChallenge(res);
}
async function finishAuth(res) {
  state.token = res.token; state.user = res.user; store.set("token", res.token);
  $("#auth-dialog").close(); showStep(1); renderAuth(); await loadOrders();
  if (state.pendingCheckout) { state.pendingCheckout = false; checkout(); }
}
async function authStep2() {
  const code = field("code").value.replace(/\D/g, "");
  if (code.length !== 6) return authError("Enter the 6-digit code.");
  await finishAuth(await api("/api/auth/verify", { method: "POST", body: { challenge_id: auth.ch.challenge_id, code } }));
}
form().onsubmit = async (e) => {
  e.preventDefault(); authError("");
  const btn = $("#auth-submit"); btn.disabled = true;
  try { await (auth.step === 1 ? authStep1() : authStep2()); }
  catch (err) {
    authError(err.message);
    if (auth.step === 2 && (err.status === 410 || /start again|has ended/i.test(err.message))) showStep(1);  // that code is dead: begin again
    else if (auth.step === 2) { field("code").value = ""; field("code").focus(); }
  } finally { btn.disabled = false; }
};
field("code").addEventListener("input", (e) => {  // digits only; submit automatically on the sixth digit
  e.target.value = e.target.value.replace(/\D/g, "").slice(0, 6); if (e.target.value.length === 6) form().requestSubmit();
});
$("#resend").onclick = () => resendCode();
$("#switch-channel").onclick = (e) => resendCode(e.target.dataset.channel);
async function resendCode(channel) {
  authError("");
  try { showChallenge(await api("/api/auth/resend", { method: "POST", body: { challenge_id: auth.ch.challenge_id, ...(channel ? { channel } : {}) } })); notice(""); }
  catch (err) { authError(err.message); if (/start again|has ended|expired/i.test(err.message)) showStep(1); }
}
$("#auth-switch").onclick = () => { authError(""); setMode(auth.mode === "login" ? "signup" : "login"); form().reset(); };
$("#auth-cancel").onclick = () => { authError(""); if (auth.step === 2) return showStep(1); state.pendingCheckout = false; $("#auth-dialog").close(); };
$("#auth-dialog").addEventListener("close", () => { clearInterval(auth.timer); showStep(1); });

// ---------------------------------------------------------------- discovery
const rememberSearch = (addr) => { if (!addr || addr === "Current location") return;
  const rec = [addr, ...store.get("recent", []).filter((a) => a !== addr)].slice(0, 6); store.set("recent", rec); renderRecent(); };
const renderRecent = () => { $("#recent-searches").innerHTML = store.get("recent", []).map((a) => `<option value="${esc(a)}"></option>`).join(""); };

$("#search-form").onsubmit = async (e) => {
  e.preventDefault();
  const a = $("#address").value.trim();
  if (a.length < 3) return notice("Enter a delivery address or area, e.g. Benz Circle, Vijayawada.", "warn");
  if (a === state.loc.address) return loadRestaurants();  // same place: just refresh
  const btn = $("#search-btn"); btn.disabled = true; btn.textContent = "Searching…";
  try {
    const g = await api(`/api/geocode?address=${encodeURIComponent(a)}`);
    state.loc = g; $("#address").value = g.address;
    if (!g.demo) rememberSearch(g.address);
    await loadRestaurants();
    if (g.demo) notice("Couldn't look that address up right now, so showing the default Benz Circle, Vijayawada area. Try again in a moment.", "warn");
  } catch (err) { notice(err.message, "warn"); }
  finally { btn.disabled = false; btn.textContent = "Search"; }
};
$("#locate-btn").onclick = () => {
  if (!navigator.geolocation) return notice("Your browser doesn't support location. Type an address instead.", "warn");
  const btn = $("#locate-btn"); btn.disabled = true;
  navigator.geolocation.getCurrentPosition(async (p) => {
    const lat = p.coords.latitude, lng = p.coords.longitude;
    let address = `Pinned location (${lat.toFixed(4)}, ${lng.toFixed(4)})`;
    try { address = (await api(`/api/reverse?lat=${lat}&lng=${lng}`, { timeout: 8000 })).address || address; } catch { /* keep the pinned label */ }
    state.loc = { lat, lng, address }; $("#address").value = address; btn.disabled = false; loadRestaurants();
  }, (err) => { btn.disabled = false;
    notice(err.code === 1 ? "Location permission was denied. Allow it in your browser, or type an address." : "Couldn't get your location. Type an address instead.", "warn"); },
  { timeout: 10000, maximumAge: 60000 });
};
$("#q").addEventListener("input", (e) => { state.q = e.target.value.trim().toLowerCase(); renderGrid(); });
$("#sort").addEventListener("change", (e) => { state.sort = e.target.value; store.set("sort", state.sort); renderGrid(); });
$("#radius").addEventListener("change", (e) => { state.radius = +e.target.value; store.set("radius", state.radius); loadRestaurants(); });
$("#filters").addEventListener("click", (e) => { const b = e.target.closest("[data-f]"); if (b && !b.disabled) { state.filter = b.dataset.f; renderGrid(); } });

let searchSeq = 0;  // only the newest search may update the page (older, slower responses are dropped)
async function loadRestaurants() {
  const seq = ++searchSeq;
  notice(""); showSkeleton();
  try {
    const list = await api(`/api/restaurants?lat=${state.loc.lat}&lng=${state.loc.lng}&radius=${state.radius}`, { timeout: 30000 });
    if (seq !== searchSeq) return;
    state.list = list; state.loadError = null;
    const f = list[0]?.fallback_from, src = list[0]?.source;
    if (f) notice(`${{ google: "Google", foursquare: "Foursquare", osm: "OpenStreetMap" }[f] || f} wasn't available, so these are ${src === "demo" ? "sample Benz Circle restaurants" : "live OpenStreetMap listings"} instead.`, "warn");
    else if (src === "openstreetmap") notice("Live OpenStreetMap listings (free open data). Ratings and Google photos appear once a Google or Foursquare key is set.");
    else if (src === "demo") notice("Demo catalog: sample Benz Circle restaurants (live data is disabled or unreachable).");
    renderGrid();
  } catch (e) {
    if (seq !== searchSeq) return;
    state.list = []; state.loadError = e.message; renderGrid();
  }
}
const showSkeleton = () => { $("#list-title").textContent = "Finding restaurants…";
  $("#restaurants").innerHTML = Array.from({ length: 6 }, () => `<div class="card skeleton" aria-hidden="true"><div class="img"></div><div class="body"><div class="sk l1"></div><div class="sk l2"></div></div></div>`).join(""); };

// Cover image: primary (Google/Foursquare photo or curated), then the curated fallback, then gradient + emoji. Never a broken icon.
const coverImg = (r) => r.cover ? `<img class="cover" src="${esc(r.cover)}" ${r.cover_fallback && r.cover_fallback !== r.cover ? `data-fb="${esc(r.cover_fallback)}"` : ""} alt="${esc(r.name)}" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : "";
function coverFailed(img) { const fb = img.dataset.fb; if (fb && !img.dataset.tried && img.src !== fb) { img.dataset.tried = "1"; img.src = fb; } else img.remove(); }
document.addEventListener("error", (e) => { const t = e.target; if (t?.tagName === "IMG" && t.classList.contains("cover")) coverFailed(t); }, true);
const sweepBroken = (root) => root.querySelectorAll("img.cover").forEach((i) => { if (i.complete && i.naturalWidth === 0) coverFailed(i); });
const emojiFor = (r) => r.tags?.includes("biryani") ? "🍛" : r.tags?.includes("tiffins") ? "🥞" : "🍽️";

function renderCredits() {
  const src = state.list[0]?.source, a = (h, t) => `<a href="${h}" target="_blank" rel="noopener">${t}</a>`;
  $("#credits").innerHTML = { openstreetmap: `Restaurant data ${a("https://www.openstreetmap.org/copyright", "© OpenStreetMap contributors")} · routes by ${a("https://project-osrm.org", "OSRM")}`,
    foursquare: `Restaurant data powered by ${a("https://foursquare.com", "<b>Foursquare</b>")}`,
    google: `Restaurant data & photos from ${a("https://developers.google.com/maps", "Google Maps Platform")}`,
    demo: "Sample data for demonstration only" }[src] || "";
}
function renderFilters() {
  const counts = Object.fromEntries(FILTERS.map(([k]) => [k, state.list.filter(FILTER_TEST[k]).length]));
  $("#filters").innerHTML = FILTERS.map(([k, l]) => { const dead = k !== "all" && !counts[k] && state.list.length;
    return `<button class="chip" role="tab" data-f="${k}" aria-selected="${state.filter === k}" ${dead ? "disabled" : ""} title="${dead ? "None of these restaurants match" : ""}">${l}${state.list.length ? ` <i>${counts[k]}</i>` : ""}</button>`; }).join("");
}
const sorters = { distance: (a, b) => a.distance_m - b.distance_m, eta: (a, b) => a.eta_min - b.eta_min || a.distance_m - b.distance_m,
  rating: (a, b) => (b.rating ?? -1) - (a.rating ?? -1) || a.distance_m - b.distance_m };
function emptyPanel(icon, title, msg, actions = "") { return `<div class="empty-panel"><div class="big">${icon}</div><h3>${esc(title)}</h3><p>${esc(msg)}</p><div class="row">${actions}</div></div>`; }

function renderGrid() {
  if (state.filter !== "all" && !state.list.some(FILTER_TEST[state.filter])) state.filter = "all";  // never strand the user on an empty filter
  renderFilters(); renderCredits();
  const grid = $("#restaurants"), where = state.loc.address || "you";
  if (state.loadError) {
    $("#list-title").textContent = "Couldn't load restaurants";
    grid.innerHTML = emptyPanel("⚠️", "Something went wrong", state.loadError, `<button data-act="retry">Try again</button>`); return wireEmpty();
  }
  if (!state.list.length) {
    $("#list-title").textContent = `No restaurants near ${where}`;
    grid.innerHTML = emptyPanel("🔍", "No restaurants found here", `Nothing within ${state.radius / 1000} km of ${where}.`,
      (state.radius < 10000 ? `<button data-act="wider">Search 10 km</button>` : "") + `<button class="ghost" data-act="home">Back to Benz Circle</button>`); return wireEmpty();
  }
  let rows = state.list.filter(FILTER_TEST[state.filter]);
  if (state.q) rows = rows.filter((r) => `${r.name} ${(r.cuisines || []).join(" ")} ${r.type} ${(r.tags || []).join(" ")}`.toLowerCase().includes(state.q));
  rows = [...rows].sort(sorters[state.sort] || sorters.distance);
  $("#list-title").textContent = `${rows.length} restaurant${rows.length === 1 ? "" : "s"} near ${where}`;
  if (!rows.length) { grid.innerHTML = emptyPanel("🍽️", "No restaurants match", "Try a different filter or search text.", `<button data-act="reset">Reset filters</button>`); return wireEmpty(); }
  grid.innerHTML = rows.map((r) => `
    <button class="card" data-id="${esc(r.place_id)}" aria-label="${esc(r.name)}">
      <div class="img" data-emoji="${emojiFor(r)}">${coverImg(r)}<span class="eta">${r.source === "google" || r.source === "demo" ? "" : "~"}${r.eta_min}–${r.eta_max} min</span></div>
      <div class="body"><div class="name">${esc(r.name)}</div>
        <div class="tags">${(r.cuisines || [r.type]).slice(0, 3).map((c) => `<span class="tag">${esc(c)}</span>`).join("")}${r.pure_veg ? `<span class="tag veg">Pure Veg</span>` : ""}</div>
        <div class="meta">${r.rating ? `★ ${r.rating}${r.rating_count ? ` (${r.rating_count})` : ""}` : "Not rated"} · ${fmtKm(r.distance_m)}</div>
        ${r.open_now == null ? "" : `<div><span class="badge ${r.open_now === false ? "closed" : ""}">${r.open_now === false ? "Closed" : "Open now"}</span></div>`}</div></button>`).join("");
  sweepBroken(grid);
}
function wireEmpty() {
  $("#restaurants").querySelectorAll("[data-act]").forEach((b) => b.onclick = () => ({
    retry: loadRestaurants, home: () => { state.loc = { ...(state.cfg.default_location || DEFAULT_LOC) }; $("#address").value = state.loc.address; loadRestaurants(); },
    wider: () => { $("#radius").value = state.radius = 10000; store.set("radius", 10000); loadRestaurants(); },
    reset: () => { state.filter = "all"; state.q = ""; $("#q").value = ""; renderGrid(); } }[b.dataset.act]()));
}
$("#restaurants").addEventListener("click", (e) => { const c = e.target.closest(".card[data-id]"); if (c) openMenu(c.dataset.id); });

// ---------------------------------------------------------------- drawer (focus-trapped, restores focus)
let lastFocus = null;
const focusables = () => [...$("#drawer").querySelectorAll("button:not([disabled]), a[href], input, select")].filter((x) => x.offsetParent !== null);
function openDrawer(view) {
  const d = $("#drawer"); if (!d.classList.contains("open")) lastFocus = document.activeElement;
  state.view = view; d.classList.add("open"); d.setAttribute("aria-hidden", "false"); $("#scrim").hidden = false; document.body.classList.add("noscroll");
  $("#drawer-close").focus({ preventScroll: true });
}
function closeDrawer() {
  $("#drawer").classList.remove("open"); $("#drawer").setAttribute("aria-hidden", "true"); $("#scrim").hidden = true; document.body.classList.remove("noscroll");
  state.view = null; lastFocus?.focus?.({ preventScroll: true });
}
$("#drawer-close").onclick = closeDrawer; $("#scrim").onclick = closeDrawer;
document.addEventListener("keydown", (e) => {
  if (!state.view) return;
  if (e.key === "Escape") return closeDrawer();
  if (e.key === "Tab") { const f = focusables(); if (!f.length) return; const first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); } }
});
const setFoot = (html) => { const f = $("#drawer-foot"); f.hidden = !html; f.innerHTML = html || ""; };
const vegMark = (v) => `<span class="vn ${v ? "" : "nv"}" title="${v ? "Veg" : "Non-Veg"}"></span>`;
const vegBadge = (v) => `<span class="vbadge ${v ? "" : "nv"}">${v ? "Veg" : "Non-Veg"}</span>`;

// ---------------------------------------------------------------- menu + cart
let menuSeq = 0;
async function openMenu(id) {
  const seq = ++menuSeq;
  try {
    const m = await api(`/api/restaurants/${encodeURIComponent(id)}/menu`);
    if (seq !== menuSeq) return;
    if (state.rest?.place_id !== id) state.cart = {};
    state.rest = m.restaurant; state.menu = m.items; state.orderError = ""; renderMenu(); openDrawer("menu"); $("#drawer-body").scrollTop = 0;
  } catch (e) {
    if (seq !== menuSeq) return;
    notice(e.message, "warn");
    if (e.status === 404) loadRestaurants();  // the list went stale (server restarted / cache expired): refresh it
  }
}
const cartLines = () => Object.entries(state.cart).map(([id, qty]) => ({ it: state.menu.find((m) => m.id === id), qty })).filter((l) => l.it);
const cartCount = () => Object.values(state.cart).reduce((a, b) => a + b, 0);
function stepperHtml(id) {
  const q = state.cart[id] || 0, full = q >= MAX_LINE_QTY || cartCount() >= MAX_ITEMS;
  return q ? `<div class="stepper"><button data-dec="${id}" aria-label="Remove one">−</button><span aria-live="polite">${q}</span><button data-inc="${id}" aria-label="Add one" ${full ? "disabled" : ""}>+</button></div>`
           : `<button class="ghost small" data-inc="${id}" ${full ? "disabled" : ""}>Add</button>`;
}
function renderMenu(focusSel) {
  const body = $("#drawer-body"), top = body.scrollTop, r = state.rest, cats = [...new Set(state.menu.map((i) => i.category))], lines = cartLines();
  $("#drawer-title").textContent = r.name;
  body.innerHTML = `<div class="img hero" data-emoji="${emojiFor(r)}">${coverImg(r)}</div>
    <div class="meta">${esc((r.cuisines || []).join(" · "))} · ${r.rating ? `★ ${r.rating}` : "Not rated"} · ${r.eta_min}–${r.eta_max} min</div>${r.address ? `<div class="meta">📍 ${esc(r.address)}</div>` : ""}${r.url ? `<div class="meta"><a href="${esc(r.url)}" target="_blank" rel="noopener">View on Foursquare ↗</a> · powered by Foursquare</div>` : ""}
    <div class="sample">ℹ️ Sample menu &amp; prices for this demo — ${esc(r.name)} isn't a Door Hub partner.</div>` +
    cats.map((c) => `<h4 class="cat">${esc(c)}</h4>` + state.menu.filter((i) => i.category === c).map((i) => `
      <div class="item"><div class="info"><div class="nm">${vegMark(i.veg)}${esc(i.name)} ${vegBadge(i.veg)}</div>
        <div class="meta">${esc(i.description)}</div><b>${inr(i.price_paise)}</b></div>${stepperHtml(i.id)}</div>`).join("")).join("") +
    (lines.length ? `<h4 class="cat">Your cart</h4>` + lines.map((l) => `<div class="item"><span>${l.qty} × ${esc(l.it.name)}</span><b>${inr(l.it.price_paise * l.qty)}</b></div>`).join("") : "");
  body.scrollTop = top; sweepBroken(body);
  if (focusSel) body.querySelector(focusSel)?.focus({ preventScroll: true });  // keep keyboard focus on the control just used
  if (!lines.length) return setFoot("");
  const sub = lines.reduce((a, l) => a + l.it.price_paise * l.qty, 0), fee = state.cfg.delivery_fee_paise ?? 0;
  setFoot(`${state.orderError ? `<div class="error" role="alert">${esc(state.orderError)}</div>` : ""}
    <div class="sum"><span>Subtotal</span><span>${inr(sub)}</span></div><div class="sum"><span>Delivery fee</span><span>${inr(fee)}</span></div>
    <div class="sum total"><span>Total</span><span>${inr(sub + fee)}</span></div><div class="meta">Deliver to: ${esc(state.loc.address)}</div>
    <button id="checkout" ${state.placing ? "disabled" : ""}>${state.placing ? "Placing order…" : `Place Order · ${inr(sub + fee)}`}</button>`);
}
$("#drawer-body").addEventListener("click", (e) => {  // delegated: one listener, never duplicated across re-renders
  if (state.view !== "menu") return;
  const inc = e.target.closest("[data-inc]"), dec = e.target.closest("[data-dec]");
  if (inc && !inc.disabled) { const id = inc.dataset.inc; if ((state.cart[id] || 0) < MAX_LINE_QTY && cartCount() < MAX_ITEMS) state.cart[id] = (state.cart[id] || 0) + 1; state.orderError = ""; renderMenu(`[data-inc="${id}"]`); }
  if (dec) { const id = dec.dataset.dec; if (--state.cart[id] <= 0) delete state.cart[id]; state.orderError = ""; renderMenu(state.cart[id] ? `[data-dec="${id}"]` : `[data-inc="${id}"]`); }
});
$("#drawer-foot").addEventListener("click", (e) => { if (e.target.id === "checkout") checkout(); });
async function checkout() {
  if (!state.user) { state.pendingCheckout = true; openAuth("login"); return; }
  if (state.placing || !cartLines().length) return;
  state.placing = true; state.orderError = ""; renderMenu();
  try {
    const o = await api("/api/orders", { method: "POST", body: { place_id: state.rest.place_id, address: state.loc.address || "Delivery address",
      lat: state.loc.lat, lng: state.loc.lng, items: Object.entries(state.cart).map(([item_id, qty]) => ({ item_id, qty })) } });
    state.cart = {}; state.placing = false; await loadOrders(); track(o);
  } catch (e) {  // keep the drawer and cart: show the problem next to the button instead of throwing the user out
    state.placing = false; state.orderError = e.message; renderMenu();
    if (e.status === 401) { state.token = null; state.user = null; store.set("token", null); renderAuth(); state.pendingCheckout = true; openAuth("login"); }
    if (e.status === 404) loadRestaurants();
  }
}

// ---------------------------------------------------------------- orders
const activeCount = () => state.orders.filter((o) => o.status !== "delivered").length;
function updateBadge() { const b = $("#orders-badge"), n = activeCount(); b.hidden = !n; b.textContent = n; }
async function loadOrders() {
  if (!state.token) return;
  try { state.orders = await api("/api/orders", { timeout: 10000 }); }
  catch (e) { if (e.status === 401) logout(); return; }
  updateBadge(); if (state.view === "orders") renderOrders();
}
function renderOrders() {
  $("#drawer-title").textContent = "Your orders"; setFoot("");
  const body = $("#drawer-body");
  if (!state.user) { body.innerHTML = emptyPanel("🔒", "Log in to see your orders", "Your order history and live tracking are tied to your account.", `<button data-act="login">Log in</button>`); return; }
  body.innerHTML = state.orders.length ? state.orders.map((o) => `
    <div class="item order"><div class="info"><div class="nm">${esc(o.restaurant.name)} <span class="pill ${o.status}">${LABEL[o.status] || o.status}</span></div>
      <ul class="lines">${o.items.map((i) => `<li><span>${i.qty} × ${esc(i.name)}</span><span>${inr(i.price_paise * i.qty)}</span></li>`).join("")}
        <li class="fee"><span>Delivery fee</span><span>${inr(o.total_paise - o.items.reduce((a, i) => a + i.price_paise * i.qty, 0))}</span></li></ul>
      <div><b>${inr(o.total_paise)}</b> <span class="meta">· ${new Date(o.created_at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" })}</span></div></div>
      <button class="small ghost" data-track="${o.id}">${o.status === "delivered" ? "View" : "Track"}</button></div>`).join("")
    : emptyPanel("🧾", "No orders yet", "Pick a restaurant to place your first order.");
}
$("#drawer-body").addEventListener("click", (e) => {
  const t = e.target.closest("[data-track]"); if (t) { const o = state.orders.find((x) => x.id == t.dataset.track); if (o) track(o); }
  if (e.target.closest("[data-act=login]")) openAuth("login");
});
$("#orders-btn").onclick = async () => { if (state.view === "orders") return closeDrawer(); openDrawer("orders"); renderOrders(); await loadOrders(); };
setInterval(() => { if (state.token && activeCount() > 0 && !document.hidden) loadOrders(); }, 12000);  // safety net behind the live socket

// ---------------------------------------------------------------- live tracking
let mapsPromise = null;
function loadMaps() {
  if (!state.cfg.maps_key || state.mapsBroken) return Promise.resolve(false);
  mapsPromise ??= new Promise((res) => {
    const timer = setTimeout(() => { state.mapsBroken = true; res(false); }, 8000);  // never hang the tracker waiting on Google
    window.__mapsReady = () => { clearTimeout(timer); res(!!window.google?.maps?.Map); };
    const s = document.createElement("script"); s.async = true;
    s.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(state.cfg.maps_key)}&callback=__mapsReady`;
    s.onerror = () => { clearTimeout(timer); state.mapsBroken = true; res(false); }; document.head.appendChild(s);
  });
  return mapsPromise;
}
// Google calls this when the key is invalid/billing is off: swap to the built-in map instead of leaving an error overlay.
window.gm_authFailure = () => { state.mapsBroken = true; const t = trk; if (!t || t.mapKind !== "g") return;
  t.mapKind = null; t.gmap = t.line = t.marker = null; t.mapRouteKey = null; t.mapEl.innerHTML = ""; buildMap(); };

function closeTracking() {
  if (!trk) return; const t = trk; trk = null; t.closed = true;
  clearTimeout(t.retryTimer); clearInterval(t.pingTimer); clearInterval(t.pollTimer); cancelAnimationFrame(t.raf);
  try { t.ws?.close(); } catch { /* already closed */ }
  try { t.marker?.setMap?.(null); t.line?.setMap?.(null); } catch { /* map gone */ }
}
function track(order) {
  closeTracking();
  const t = trk = { order, route: null, pos: null, etaAt: null, status: order.status, mapKind: null, raf: 0, retry: 0, wsState: "connecting", closed: false };
  openDrawer("track"); renderTrack(); connectWs(t);
}
function connectWs(t) {
  if (t !== trk || t.closed) return;
  const ws = t.ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/orders/${t.order.id}`);
  ws.onopen = () => { ws.send(JSON.stringify({ type: "auth", token: state.token })); t.retry = 0; setConn(t, "live");  // token goes in the first message, never the URL
    clearInterval(t.pingTimer); t.pingTimer = setInterval(() => { if (ws.readyState === 1) ws.send("ping"); }, 25000); };
  ws.onmessage = (ev) => { let m; try { m = JSON.parse(ev.data); } catch { return; } if (m.type === "pong") return; onTrackMsg(t, m); };
  ws.onclose = (ev) => {
    clearInterval(t.pingTimer); if (t !== trk || t.closed) return;
    if (ev.code === 4401) return setConn(t, "auth");                    // token rejected: reconnecting won't help
    if (t.status === "delivered") return setConn(t, "done");
    setConn(t, "retry"); startPoll(t);
    t.retryTimer = setTimeout(() => connectWs(t), Math.min(1000 * 2 ** t.retry++, 15000));  // 1s, 2s, 4s … 15s
  };
  ws.onerror = () => { /* onclose follows and handles the retry */ };
}
// While the socket is down, poll the REST API so status still advances and "Your Orders" stays correct.
function startPoll(t) {
  if (t.pollTimer) return;
  t.pollTimer = setInterval(async () => {
    if (t !== trk || t.wsState === "live") { clearInterval(t.pollTimer); t.pollTimer = null; return; }
    try { const o = await api(`/api/orders/${t.order.id}`, { timeout: 8000 });
      if (o.status !== t.status) { t.status = o.status; t.etaAt = Date.now() + (o.eta_seconds || 0) * 1000; paintStatus(); loadOrders(); } } catch { /* still offline */ }
  }, 6000);
}
function setConn(t, s) {
  t.wsState = s; const el = $("#conn"); if (t !== trk || !el) return;
  const m = { live: ["live", "● Live"], retry: ["warn", "Reconnecting…"], auth: ["warn", "Session expired — log in again to keep tracking"], done: ["live", ""], connecting: ["warn", "Connecting…"] }[s];
  el.className = "conn " + m[0]; el.textContent = m[1];
}
function renderTrack() {
  const t = trk; if (!t) return; const o = t.order, items = o.items || [];
  $("#drawer-title").textContent = `Order #${o.id} · ${o.restaurant.name}`; setFoot("");
  $("#drawer-body").innerHTML = `<div id="conn" class="conn"></div><div id="stepper" class="steps"></div><div class="status-text" id="status-text"></div>
    <div class="meta" id="eta-label"></div><div class="eta-big" id="eta">–</div>
    <div id="map" role="img" aria-label="Delivery map"></div>
    <div class="meta">Delivering to ${esc(o.destination.address)}</div>
    <h4 class="cat">Order summary</h4><ul class="lines">${items.map((i) => `<li><span>${i.qty} × ${esc(i.name)}</span><span>${inr(i.price_paise * i.qty)}</span></li>`).join("")}
      <li class="fee"><span>Delivery fee</span><span>${inr(o.total_paise - items.reduce((a, i) => a + i.price_paise * i.qty, 0))}</span></li>
      <li class="sum total"><span>Total</span><span>${inr(o.total_paise)}</span></li></ul>`;
  t.mapEl = $("#map"); t.mapKind = null; t.mapRouteKey = null; t.marker = null; t.gmap = null; t.line = null;
  setConn(t, t.wsState); paintStatus(); buildMap();
}
function paintStatus() {
  const t = trk; if (!t || state.view !== "track" || !$("#stepper")) return;
  const idx = STEPS.findIndex((s) => s[0] === t.status);
  $("#stepper").innerHTML = STEPS.map((s, i) => `<div class="step ${i <= idx ? "done" : ""} ${i === idx ? "cur" : ""}" ${i === idx ? 'aria-current="step"' : ""}>${s[1]}</div>`).join("");
  $("#status-text").textContent = t.statusText || "";
  paintEta();
}
function paintEta() {
  const t = trk; if (!t || state.view !== "track" || !$("#eta")) return;
  if (t.status === "delivered") { $("#eta-label").textContent = ""; $("#eta").textContent = "Delivered — enjoy your meal! 🎉"; return; }
  if (t.etaAt == null) { $("#eta").textContent = "–"; return; }
  const s = Math.max(0, Math.round((t.etaAt - Date.now()) / 1000)), d = t.pos ? hav(t.pos, t.order.destination) : t.distance;
  $("#eta-label").textContent = `Estimated arrival in${d != null ? ` · ${t.pos ? fmtKm(d) + " away" : fmtKm(d) + " route"}` : ""}`;
  $("#eta").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
setInterval(paintEta, 1000);

function onTrackMsg(t, m) {
  if (t !== trk || !m || !m.status) return;
  const changed = m.status !== t.status;
  t.status = m.status; t.statusText = m.status_text || t.statusText; t.etaAt = Date.now() + (m.eta_seconds || 0) * 1000;
  if (m.distance_m != null) { t.distance = m.distance_m; t.routeSource = m.route_source; }
  if (m.route) { t.route = m.route; buildMap(); }
  if (m.courier) moveCourier(t, m.courier, m.interval_ms);
  paintStatus();
  if (changed || m.status === "delivered") loadOrders();  // keep "Your Orders" + badge fresh on every transition
}

// ----- map: Google Maps JS when a browser key works, otherwise the built-in SVG street-route map -----
async function buildMap() {
  const t = trk; if (!t || !t.mapEl || state.view !== "track") return;
  const el = t.mapEl, o = t.order, pts = t.route || [[o.restaurant.lat, o.restaurant.lng], [o.destination.lat, o.destination.lng]];
  const key = `${pts.length}:${t.mapKind || "?"}`;
  if (t.mapRouteKey === key) return; t.mapRouteKey = key;
  const useGoogle = t.mapKind ? t.mapKind === "g" : await loadMaps();
  if (t !== trk || !el.isConnected) return;
  if (useGoogle && !state.mapsBroken) {
    try {
      t.mapKind = "g";
      if (!t.gmap) { t.gmap = new google.maps.Map(el, { center: o.destination, zoom: 14, disableDefaultUI: true, zoomControl: true });
        new google.maps.Marker({ map: t.gmap, position: o.destination, label: "🏠", title: "Delivery address" });
        new google.maps.Marker({ map: t.gmap, position: o.restaurant, label: "🍽", title: o.restaurant.name }); }
      t.line?.setMap(null); const path = pts.map(([lat, lng]) => ({ lat, lng }));
      t.line = new google.maps.Polyline({ map: t.gmap, path, strokeColor: "#e8590c", strokeWeight: 5, strokeOpacity: 0.9 });
      const b = new google.maps.LatLngBounds(); path.forEach((p) => b.extend(p)); t.gmap.fitBounds(b);
      if (t.pos) setCourier(t, t.pos);
      return;
    } catch { state.mapsBroken = true; t.gmap = t.line = t.marker = null; el.innerHTML = ""; }  // Google failed mid-way: use the built-in map
  }
  t.mapKind = "s"; el.classList.add("fallback"); drawSvg(t, el, pts);
}
function drawSvg(t, el, pts) {
  const lats = pts.map((p) => p[0]), lngs = pts.map((p) => p[1]);
  const la0 = Math.min(...lats), la1 = Math.max(...lats), ln0 = Math.min(...lngs), ln1 = Math.max(...lngs);
  const W = 300, H = 200, pad = 26, sx = ln1 - ln0 || 1e-6, sy = la1 - la0 || 1e-6, k = Math.min((W - 2 * pad) / sx, (H - 2 * pad) / sy);
  const ox = (W - sx * k) / 2, oy = (H - sy * k) / 2;
  t.pr = (lat, lng) => [ox + (lng - ln0) * k, H - oy - (lat - la0) * k];
  const [rx, ry] = t.pr(...pts[0]), [dx, dy] = t.pr(...pts[pts.length - 1]);
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Delivery route from the restaurant to your address"><rect width="${W}" height="${H}" fill="#eef3ea" rx="8"/>
    <polyline points="${pts.map((p) => t.pr(...p).join(",")).join(" ")}" fill="none" stroke="#e8590c" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
    <text x="${rx}" y="${ry}" font-size="18" text-anchor="middle">🍽️</text><text x="${dx}" y="${dy}" font-size="18" text-anchor="middle">🏠</text>
    <text id="fb-courier" font-size="20" text-anchor="middle" visibility="hidden">🛵</text></svg>
    <div class="meta">Built-in street-route map · ${ROUTE_LABEL[t.routeSource] || "route"}${state.cfg.maps_key && !state.mapsBroken ? "" : " — set GOOGLE_MAPS_BROWSER_KEY for the Google map."}</div>`;
  if (t.pos) setCourier(t, t.pos);
}
function setCourier(t, p) {
  t.pos = p;
  if (t.mapKind === "g" && t.gmap) { try { t.marker ??= new google.maps.Marker({ map: t.gmap, label: "🛵", zIndex: 9, title: "Courier" }); t.marker.setPosition(p); } catch { /* map torn down */ } }
  else if (t.mapKind === "s" && t.pr) { const c = $("#fb-courier"); if (!c) return; const [x, y] = t.pr(p.lat, p.lng);
    c.setAttribute("x", x); c.setAttribute("y", y); c.setAttribute("visibility", "visible"); }
}
// Glide the scooter between updates over the server's own update interval, so motion is continuous instead of stepping.
function moveCourier(t, target, intervalMs) {
  cancelAnimationFrame(t.raf);
  if (!t.pos || hav(t.pos, target) > 2000) return setCourier(t, target);  // first fix, or a big jump (reconnect/resume): snap
  const from = { ...t.pos }, dur = Math.min(Math.max(intervalMs || 1000, 250), 15000), t0 = performance.now();
  const step = (now) => { if (t !== trk) return; const f = Math.min(1, (now - t0) / dur);
    setCourier(t, { lat: from.lat + (target.lat - from.lat) * f, lng: from.lng + (target.lng - from.lng) * f });
    if (f < 1) t.raf = requestAnimationFrame(step); };
  t.raf = requestAnimationFrame(step);
}
document.addEventListener("visibilitychange", () => {  // coming back to the tab: refresh orders and reconnect immediately
  if (document.hidden) return; loadOrders();
  if (trk && trk.wsState === "retry") { clearTimeout(trk.retryTimer); trk.retry = 0; connectWs(trk); }
});

// ---------------------------------------------------------------- init
async function init() {
  try { state.cfg = await api("/api/config", { timeout: 10000 }); }
  catch (e) {
    $("#list-title").textContent = "Door Hub is unavailable";
    $("#restaurants").innerHTML = emptyPanel("🔌", "Can't reach the server", e.message, `<button onclick="location.reload()">Reload</button>`); return;
  }
  if (state.cfg.default_location) state.loc = { ...state.cfg.default_location };
  $("#sort").value = state.sort; $("#radius").value = String(state.radius);
  if (![...$("#radius").options].some((o) => o.value === String(state.radius))) { state.radius = 3000; $("#radius").value = "3000"; }
  if (state.token) { try { state.user = await api("/api/me", { timeout: 10000 }); } catch (e) { if (e.status === 401) { state.token = null; store.set("token", null); } } }
  renderAuth(); renderRecent(); loadOrders();
  $("#address").value = state.loc.address; loadRestaurants();
}
init();
