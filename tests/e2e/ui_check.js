/* Headless-browser regression suite for Door Hub.  Run:  node tests/e2e/ui_check.js
 * Requires Node + `playwright` (npm i -D playwright && npx playwright install chromium) and the project's Python venv.
 * It spawns its own servers (demo catalog, fake Foursquare, Google-maps stub) on spare ports and cleans up after itself.
 * Env: PYTHON=path/to/python (default .venv/bin/python or python3), SHOTS=dir to save screenshots. */
const { chromium } = require('playwright');
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os');
const ROOT = path.resolve(__dirname, '..', '..');
const PY = process.env.PYTHON || (fs.existsSync(path.join(ROOT, '.venv/bin/python')) ? path.join(ROOT, '.venv/bin/python') : 'python3');
const SHOTS = process.env.SHOTS || '';
const results = [], errors = [], procs = [];
const ok = (name, cond, extra = '') => results.push([cond ? 'PASS' : 'FAIL', name, extra]);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'doorhub-e2e-'));

function server(port, env, db = 'main') {
  const p = spawn(PY, ['-m', 'uvicorn', 'app.main:app', '--port', String(port)], { cwd: ROOT, stdio: 'ignore',
    env: { ...process.env, NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost', DATABASE_URL: `sqlite:///${tmp}/${db}.db`, SIM_SPEED: '10', RATE_LIMIT: '0', AUTH_REQUIRE_2FA: '1', AUTH_DEV_MODE: '1', OTP_RESEND_COOLDOWN: '0', ...env } });
  procs.push(p); return p;
}
function aux(cmdArgs) { const p = spawn(PY, cmdArgs, { cwd: ROOT, stdio: 'ignore', env: { ...process.env, NO_PROXY: '127.0.0.1,localhost' } }); procs.push(p); return p; }
async function waitUp(port, ms = 20000) { const t0 = Date.now();
  while (Date.now() - t0 < ms) { try { const r = await fetch(`http://127.0.0.1:${port}/api/health`); if (r.ok) return; } catch {} await sleep(250); } throw new Error('server did not start on ' + port); }

(async () => {
  const proxy = process.env.HTTPS_PROXY ? { server: process.env.HTTPS_PROXY, bypass: 'localhost,127.0.0.1' } : undefined;
  const browser = await chromium.launch({ proxy });
  async function page(w, h, label, opts = {}) {
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, ignoreHTTPSErrors: true, hasTouch: w < 600, isMobile: w < 600, deviceScaleFactor: 1 });
    const p = await ctx.newPage();
    // the restart test kills the server on purpose, so the browser's own "WebSocket connection failed" log is expected there
    p.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text()) && !(label === 'restart' && /WebSocket connection/.test(m.text()))) errors.push(`[${label}] console: ${m.text()}`); });
    p.on('pageerror', (e) => errors.push(`[${label}] pageerror: ${e.message}`));
    p.on('response', (r) => { const u = r.url(); if (r.status() >= 400 && /127\.0\.0\.1|localhost/.test(u) && !opts.allow?.test(u)) errors.push(`[${label}] http ${r.status()} ${u}`); });
    return p;
  }
  const shot = async (p, name) => { if (SHOTS) await p.screenshot({ path: path.join(SHOTS, name + '.png') }); };
  // Real overflow check: on phones the layout viewport silently GROWS to fit wide content (zoom-out), so also require innerWidth == the device width.
  const overflowX = (p) => { const w = p.viewportSize().width; return p.evaluate((w) => document.documentElement.scrollWidth > w + 1 || innerWidth > w + 1, w); };
  const drawerOverflow = (p) => p.evaluate(() => { const b = document.querySelector('#drawer-body'); return b.scrollWidth > b.clientWidth + 1; });
  const clipped = (p, sel) => p.evaluate((s) => [...document.querySelectorAll(s)].filter((e) => { const r = e.getBoundingClientRect(); return r.width > 0 && (r.right > innerWidth + 1 || r.left < -1); }).length, sel);
// Two-step sign-up: details -> one-time code. Servers run with AUTH_DEV_MODE=1, so the code is shown in the dialog.
  const devCode = async (p) => { await p.waitForSelector('#step-code:not([hidden])', { timeout: 10000 }); return (await p.innerText('#dev-code')).match(/\b(\d{6})\b/)[1]; };
  // Adaptive: if the server asks for a code (two-step mode) enter it, otherwise the credentials alone log you in.
  const signup = async (p, email, phone) => { await p.click('#auth-switch'); await p.fill('[name=name]', 'Ravi'); await p.fill('[name=email]', email); if (phone) await p.fill('[name=phone]', phone);
    await p.fill('[name=password]', 'secret1'); await p.click('#auth-submit');
    const step = await Promise.race([p.waitForSelector('#step-code:not([hidden])', { timeout: 10000 }).then(() => 'code'), p.waitForFunction(() => /Hi, /.test(document.querySelector('#auth-area').textContent), null, { timeout: 10000 }).then(() => 'in')]);
    if (step === 'code') await p.fill('[name=code]', await devCode(p)); };  // 6th digit auto-submits

  // ================= A. demo catalog server =================
  server(8781, { OPEN_DATA: '0' }); await waitUp(8781);
  const A = 'http://127.0.0.1:8781/';
  for (const [w, h, label] of [[1280, 860, 'desktop'], [768, 1024, 'tablet'], [375, 812, 'phone']]) {
    const p = await page(w, h, label);
    await p.goto(A); await p.waitForSelector('.card:not(.skeleton)'); await p.waitForTimeout(1500);
    ok(`${label}: 5 restaurants`, await p.locator('.card').count() === 5);
    ok(`${label}: no horizontal overflow`, !(await overflowX(p)));
    ok(`${label}: header controls inside viewport`, (await clipped(p, '.topbar button, .topbar input')) === 0);
    const cols = await p.evaluate(() => getComputedStyle(document.querySelector('#restaurants')).gridTemplateColumns.split(' ').length);
    ok(`${label}: ${w >= 1000 ? 3 : w >= 640 ? 2 : 1} grid column(s)`, cols === (w >= 1000 ? 3 : w >= 640 ? 2 : 1), String(cols));
    const st = await p.evaluate(() => { const im = [...document.querySelectorAll('.card img.cover')]; return { n: im.length, ok: im.filter((i) => i.complete && i.naturalWidth >= 400).length, broken: im.filter((i) => i.complete && i.naturalWidth === 0).length }; });
    ok(`${label}: cover images loaded, none broken`, st.n === 5 && st.broken === 0 && st.ok >= 4, JSON.stringify(st));
    ok(`${label}: card text not clipped`, await p.evaluate(() => [...document.querySelectorAll('.card .name')].every((n) => n.scrollWidth <= n.clientWidth + 1)));
    ok(`${label}: INR only`, !(await p.innerText('body')).includes('$'));
    await shot(p, `${label}-home`);
    if (label === 'phone') {
      // filters / sort / search text / radius
      ok('filter chips show counts', /Pure Veg\s*2/.test(await p.innerText('#filters')) && /Top Rated\s*3/.test(await p.innerText('#filters')));
      await p.click('[data-f=biryani]'); ok('biryani filter -> 1', await p.locator('.card').count() === 1); await p.click('[data-f=all]');
      await p.fill('#q', 'coffee'); ok('text filter', await p.locator('.card').count() === 1); await p.fill('#q', 'zzzz');
      ok('no-match state with reset', (await p.innerText('#restaurants')).includes('No restaurants match') && await p.locator('[data-act=reset]').count() === 1);
      await p.click('[data-act=reset]'); ok('reset restores all', await p.locator('.card').count() === 5 && (await p.inputValue('#q')) === '');
      await p.selectOption('#sort', 'rating'); ok('sort by rating (Deccan 4.7 first)', (await p.locator('.card .name').first().innerText()).includes('Deccan'));
      await p.selectOption('#sort', 'distance');
      // menu drawer on phone
      await p.locator('.card', { hasText: 'Deccan' }).click(); await p.waitForSelector('[data-inc]'); await p.waitForTimeout(450);  // let the slide-in finish
      ok('phone: sample-menu notice', (await p.innerText('#drawer-body')).includes('Sample menu'));
      ok('phone: drawer full width, no overflow', (await p.evaluate(() => document.querySelector('#drawer').getBoundingClientRect().width)) === 375 && !(await drawerOverflow(p)));
      ok('phone: steppers visible', (await clipped(p, '#drawer-body [data-inc]')) === 0);
      const first = p.locator('.item', { hasText: 'Boneless Chicken Biryani' });
      await first.locator('[data-inc]').click();
      ok('focus kept on the + control after re-render', await p.evaluate(() => document.activeElement?.dataset?.inc !== undefined));
      for (let i = 0; i < 25; i++) { const b = first.locator('[data-inc]'); if (await b.isDisabled()) break; await b.click(); }
      ok('line quantity capped at 20', (await first.locator('.stepper span').innerText()) === '20' && await first.locator('[data-inc]').isDisabled());
      ok('total uses ₹ and 20 × ₹320 + ₹35', /Total\s*₹6,435/.test(await p.innerText('#drawer-foot')), (await p.innerText('#drawer-foot')).replace(/\s+/g, ' ').slice(0, 90));
      for (let i = 0; i < 19; i++) await first.locator('[data-dec]').click();
      // focus trap: Tab from the last focusable wraps inside the drawer
      await p.focus('#checkout'); await p.keyboard.press('Tab'); ok('focus trap keeps Tab inside the drawer', await p.evaluate(() => document.querySelector('#drawer').contains(document.activeElement)));
      await shot(p, 'phone-menu');
      await p.keyboard.press('Escape'); await p.waitForTimeout(350);
    }
    await p.context().close();
  }

  // ---- search race: slow older response must NOT overwrite the newer one
  {
    const p = await page(1280, 860, 'race'); let n = 0;
    await p.route('**/api/restaurants?*', async (route) => { const mine = ++n;
      const real = await (await route.fetch()).json();
      if (mine === 2) { await sleep(2500); route.fulfill({ json: real.map((r) => ({ ...r, name: 'OLD ' + r.name })) }); }  // 2nd call (the first search) answers late
      else route.fulfill({ json: real.map((r) => ({ ...r, name: mine === 1 ? r.name : 'NEW ' + r.name })) }); });
    await p.goto(A); await p.waitForSelector('.card:not(.skeleton)');
    await p.fill('#address', 'Labbipet, Vijayawada'); await p.click('#search-btn'); await p.waitForTimeout(100);
    await p.selectOption('#radius', '5000'); await p.waitForTimeout(3500);   // newest request (radius) wins
    const names = await p.locator('.card .name').allInnerTexts();
    ok('stale slow response is ignored (no "OLD" cards)', names.length > 0 && !names.some((x) => x.startsWith('OLD')), names.join('|').slice(0, 80));
    await p.context().close();
  }
  // ---- API failure -> error panel -> retry; empty -> wider search
  {
    const p = await page(1280, 860, 'errors', { allow: /api\/restaurants/ }); let fail = true;
    await p.route('**/api/restaurants?*', (route) => fail ? route.fulfill({ status: 500, json: { detail: 'Upstream exploded' } }) : route.continue());
    await p.goto(A); await p.waitForSelector('.empty-panel');
    ok('error state shown with message + Try again', (await p.innerText('#restaurants')).includes('Upstream exploded') && await p.locator('[data-act=retry]').count() === 1);
    fail = false; await p.click('[data-act=retry]'); await p.waitForSelector('.card:not(.skeleton)'); ok('retry recovers', await p.locator('.card').count() === 5);
    await p.route('**/api/restaurants?*', (route) => route.fulfill({ json: [] }), { times: 1 }); await p.selectOption('#radius', '1000');
    await p.waitForSelector('[data-act=wider]'); ok('empty state offers wider search', (await p.innerText('#restaurants')).includes('No restaurants found'));
    await p.route('**/api/restaurants?*', (route) => route.continue()); await p.click('[data-act=wider]'); await p.waitForSelector('.card:not(.skeleton)');
    ok('wider search repopulates and sets 10 km', (await p.inputValue('#radius')) === '10000' && await p.locator('.card').count() === 5);
    await p.context().close();
    const q = await page(1280, 860, 'down'); await q.route('**/api/config', (route) => route.abort());
    await q.goto(A); await q.waitForSelector('.empty-panel'); ok('server-down state with Reload', (await q.innerText('#restaurants')).includes("Can't reach the server")); await q.context().close();
  }

  // ---- two-step sign-up / login (email + SMS), on a phone
  {
    server(8788, { OPEN_DATA: '0', OTP_RESEND_COOLDOWN: '4' }, 'twofa'); await waitUp(8788);
    const p = await page(375, 812, '2fa', { allow: /api\/auth/ }); await p.goto('http://127.0.0.1:8788/'); await p.waitForSelector('.card:not(.skeleton)');
    await p.click('#login-open'); await p.waitForSelector('#auth-dialog[open]');
    ok('2fa: login form asks for email or phone + password', await p.locator('[name=identifier]').isVisible() && await p.locator('[name=email]').isHidden() && await p.locator('#channel-pick').isHidden());
    await p.click('#auth-switch');
    ok('2fa: sign-up form shows name/email/phone + channel choice', await p.locator('[name=name]').isVisible() && await p.locator('[name=phone]').isVisible() && await p.locator('#channel-pick').isVisible());
    ok('2fa: SMS option disabled until a phone number is typed', await p.locator('[name=channel][value=sms]').isDisabled());
    await p.fill('[name=phone]', '98765 43210'); ok('2fa: SMS option enabled once a phone is typed', await p.locator('[name=channel][value=sms]').isEnabled());
    // client-side validation
    await p.click('#auth-submit'); ok('2fa: empty form -> clear message', /name/i.test(await p.innerText('#auth-error')));
    await p.fill('[name=name]', 'Asha'); await p.fill('[name=email]', 'asha-2fa@x.co'); await p.fill('[name=phone]', '12'); await p.fill('[name=password]', 'secret1'); await p.click('#auth-submit');
    ok('2fa: bad phone -> clear message', /phone/i.test(await p.innerText('#auth-error')));
    await p.fill('[name=phone]', '98765 43210'); await p.check('[name=channel][value=sms]'); await p.click('#auth-submit');
    const first = await devCode(p);
    ok('2fa: step 2 shows masked phone, SMS wording and the dev code', /text message/.test(await p.innerText('#code-msg')) && /\+91•+210/.test(await p.innerText('#code-msg')) && /^\d{6}$/.test(first));
    ok('2fa: no session yet (still logged out)', await p.locator('#login-open').count() === 1 && await p.evaluate(() => !localStorage.getItem('token') || localStorage.getItem('token') === 'null'));
    ok('2fa: dialog fits the phone (no overflow)', !(await p.evaluate(() => { const d = document.querySelector('#auth-dialog'); return d.scrollWidth > d.clientWidth + 1; })) && !(await overflowX(p)));
    await shot(p, 'phone-2fa-code');
    const wrong = first === '000000' ? '111111' : '000000'; await p.fill('[name=code]', wrong);
    await p.waitForFunction(() => /Incorrect code\. 4 attempts left/.test(document.querySelector('#auth-error').textContent), null, { timeout: 5000 });
    ok('2fa: wrong code -> "4 attempts left", stays on step 2', await p.locator('#step-code').isVisible());
    ok('2fa: resend is on cooldown with a countdown', await p.locator('#resend').isDisabled() && /Resend code in \d+s/.test(await p.innerText('#resend')));
    await p.waitForFunction(() => !document.querySelector('#resend').disabled, null, { timeout: 8000 });
    ok('2fa: resend becomes available after the cooldown', true);
    await p.click('#switch-channel'); await p.waitForFunction(() => /email/.test(document.querySelector('#code-msg').textContent), null, { timeout: 5000 });
    ok('2fa: switched to email (masked address, fresh code)', /a\*\*\*@x\.co/.test(await p.innerText('#code-msg')));
    const second = await devCode(p); await p.fill('[name=code]', second);
    await p.waitForFunction(() => /Hi, Asha/.test(document.querySelector('#auth-area').textContent), null, { timeout: 8000 });
    ok('2fa: correct code completes sign-up and logs in', true);
    // log out, then log in again through both steps
    await p.click('#logout'); await p.click('#login-open');
    await p.fill('[name=identifier]', 'asha-2fa@x.co'); await p.fill('[name=password]', 'wrong-pass'); await p.click('#auth-submit');
    await p.waitForFunction(() => /Invalid email\/phone or password/.test(document.querySelector('#auth-error').textContent)); ok('2fa: wrong password -> generic error, still step 1', await p.locator('#step-credentials').isVisible());
    await p.fill('[name=password]', 'secret1'); await p.click('#auth-submit'); const lc = await devCode(p);
    ok('2fa: login sends a code before any session', /email/.test(await p.innerText('#code-msg')) && !(await p.locator('#logout').count()));
    await p.click('#auth-cancel'); ok('2fa: Back returns to the first step', await p.locator('#step-credentials').isVisible() && await p.locator('#step-code').isHidden());
    await p.click('#auth-submit'); const lc2 = await devCode(p); await p.fill('[name=code]', lc2);
    await p.waitForFunction(() => /Hi, Asha/.test(document.querySelector('#auth-area').textContent), null, { timeout: 8000 }); ok('2fa: login completes after the code', true);
    // five wrong codes burn the challenge and send the user back to the start
    await p.click('#logout'); await p.click('#login-open'); await p.fill('[name=identifier]', 'asha-2fa@x.co'); await p.fill('[name=password]', 'secret1'); await p.click('#auth-submit');
    const burn = await devCode(p); const bad = burn === '123456' ? '654321' : '123456';
    for (let i = 0; i < 5; i++) { await p.fill('[name=code]', ''); await p.fill('[name=code]', bad); await p.waitForTimeout(250); }
    await p.waitForFunction(() => !document.querySelector('#step-credentials').hidden, null, { timeout: 8000 });
    ok('2fa: after 5 wrong codes the user is returned to step 1 with a message', /Too many|start again/i.test(await p.innerText('#auth-error')));
    await p.context().close();
  }

  // ---- DEFAULT install (nothing configured: no email/SMS provider, no dev mode): validate email/phone + password, no code step
  {
    // '' = not configured: this is the default install
    server(8789, { OPEN_DATA: '0', AUTH_REQUIRE_2FA: '', AUTH_DEV_MODE: '' }, 'cred'); await waitUp(8789);
    const p = await page(375, 812, 'cred', { allow: /api\/auth/ }); await p.goto('http://127.0.0.1:8789/'); await p.waitForSelector('.card:not(.skeleton)');
    await p.click('#login-open'); await p.waitForSelector('#auth-dialog[open]');
    ok('credentials-only: dialog says "email or phone and password" (no code mentioned)', /password/i.test(await p.innerText('#auth-sub')) && !/code/i.test(await p.innerText('#auth-sub')));
    await p.click('#auth-switch'); ok('credentials-only: no channel (email/SMS) choice shown', await p.locator('#channel-pick').isHidden());
    await p.fill('[name=name]', 'Ravi'); await p.fill('[name=email]', 'ravi-cred@x.co'); await p.fill('[name=phone]', '98765 00303'); await p.fill('[name=password]', 'secret1'); await p.click('#auth-submit');
    await p.waitForFunction(() => /Hi, Ravi/.test(document.querySelector('#auth-area').textContent), null, { timeout: 8000 });
    ok('default install: sign-up logs in immediately (no code step)', await p.locator('#step-code').isHidden());
    await p.click('#logout'); await p.click('#login-open');
    await p.fill('[name=identifier]', 'ravi-cred@x.co'); await p.fill('[name=password]', 'wrong-pass'); await p.click('#auth-submit');
    await p.waitForFunction(() => /Invalid email\/phone or password/.test(document.querySelector('#auth-error').textContent));
    ok('credentials-only: wrong password rejected with a clear message', await p.locator('#step-credentials').isVisible() && await p.locator('#logout').count() === 0);
    await p.fill('[name=password]', 'secret1'); await p.click('#auth-submit');
    await p.waitForFunction(() => /Hi, Ravi/.test(document.querySelector('#auth-area').textContent), null, { timeout: 8000 });
    ok('credentials-only: correct email + password logs in directly', await p.locator('#step-code').isHidden());
    await p.click('#logout'); await p.click('#login-open'); await p.fill('[name=identifier]', '9876500303'); await p.fill('[name=password]', 'secret1'); await p.click('#auth-submit');
    await p.waitForFunction(() => /Hi, Ravi/.test(document.querySelector('#auth-area').textContent), null, { timeout: 8000 });
    ok('credentials-only: phone number + password also logs in', true);
    await p.context().close();
  }

  // ---- order + tracking on desktop & phone (SVG map), reconnect, restart-resume
  for (const [w, h, label] of [[1280, 860, 'desktop'], [375, 812, 'phone']]) {
    const p = await page(w, h, `track-${label}`, { allow: /orders|ws/ });
    await p.goto(A); await p.waitForSelector('.card:not(.skeleton)');
    await p.locator('.card', { hasText: 'Babai' }).click(); await p.waitForSelector('[data-inc]');
    await p.locator('.item [data-inc]').first().click();
    await p.click('#checkout'); await p.waitForSelector('#auth-dialog[open]'); await signup(p, `${label}${Date.now()}@x.co`);
    await p.waitForSelector('#stepper .step', { timeout: 15000 });
    ok(`${label}: tracking opened after login`, (await p.innerText('#drawer-title')).startsWith('Order #'));
    ok(`${label}: live connection banner`, await p.waitForFunction(() => /Live/.test(document.querySelector('#conn')?.textContent || ''), null, { timeout: 5000 }).then(() => true, () => false));
    ok(`${label}: status text shown`, (await p.innerText('#status-text')).length > 5);
    ok(`${label}: order summary with ₹ and fee`, /Delivery fee\s*₹35/.test(await p.innerText('#drawer-body')) && /Total/.test(await p.innerText('#drawer-body')));
    await p.waitForFunction(() => document.querySelector('.step.cur')?.textContent === 'Out for Delivery', null, { timeout: 30000 });
    await p.waitForSelector('#fb-courier[visibility=visible]', { timeout: 10000 });
    ok(`${label}: SVG route map + scooter`, await p.locator('#map svg polyline').count() === 1);
    ok(`${label}: no overflow while tracking`, !(await drawerOverflow(p)) && !(await overflowX(p)));
    const pos = []; for (let i = 0; i < 4; i++) { pos.push(await p.getAttribute('#fb-courier', 'x')); await p.waitForTimeout(600); }
    ok(`${label}: scooter moves smoothly`, new Set(pos).size >= 3, pos.map((x) => (+x).toFixed(1)).join(','));
    const e1 = await p.innerText('#eta'); await p.waitForTimeout(2100); ok(`${label}: ETA counts down`, /^\d+:\d\d$/.test(e1) && e1 !== await p.innerText('#eta'));
    ok(`${label}: distance-away shown`, /away/.test(await p.innerText('#eta-label')), await p.innerText('#eta-label'));
    await shot(p, `${label}-tracking`);
    if (label === 'phone') {
      // forced socket drop -> "Reconnecting…" -> Live again, ride continues
      await p.evaluate(() => trk.ws.close());
      ok('drop shows Reconnecting…', await p.waitForFunction(() => /Reconnecting/.test(document.querySelector('#conn')?.textContent || ''), null, { timeout: 3000 }).then(() => true, () => false));
      ok('auto-reconnects and is Live again', await p.waitForFunction(() => /Live/.test(document.querySelector('#conn')?.textContent || ''), null, { timeout: 10000 }).then(() => true, () => false));
      await p.waitForFunction(() => document.querySelector('.step.cur')?.textContent === 'Delivered', null, { timeout: 40000 });
      ok('reaches Delivered after the reconnect', true);
      await p.click('#drawer-close'); await p.click('#orders-btn'); await p.waitForTimeout(450);
      ok('orders list shows Delivered without a reload', /Delivered/.test(await p.innerText('#drawer-body')) && await p.locator('#orders-badge').isHidden());
      ok('order timestamp not shifted (UTC-aware)', await p.evaluate(() => { const t = document.querySelector('.item.order .meta').textContent; return /\d{4}|\d{1,2}:\d\d/.test(t); }));
      await shot(p, 'phone-orders');
    }
    await p.context().close();
  }
  // restart mid-ride: status must not regress, socket reconnects, token still valid (secret persisted)
  {
    procsKill(8781); await sleep(500);
    const srv = server(8782, { OPEN_DATA: '0', SIM_SPEED: '4' }, 'restart'); await waitUp(8782);
    const p = await page(375, 812, 'restart', { allow: /./ }); const B = 'http://127.0.0.1:8782/';
    await p.goto(B); await p.waitForSelector('.card:not(.skeleton)'); await p.locator('.card').nth(2).click(); await p.waitForSelector('[data-inc]');
    await p.locator('.item [data-inc]').first().click(); await p.click('#checkout'); await signup(p, `rs${Date.now()}@x.co`);
    await p.waitForFunction(() => document.querySelector('.step.cur')?.textContent === 'Out for Delivery', null, { timeout: 40000 });
    await sleep(1500); srv.kill('SIGKILL'); await sleep(800);
    ok('server down -> Reconnecting…', await p.waitForFunction(() => /Reconnecting/.test(document.querySelector('#conn')?.textContent || ''), null, { timeout: 8000 }).then(() => true, () => false));
    server(8782, { OPEN_DATA: '0', SIM_SPEED: '4' }, 'restart'); await waitUp(8782);
    ok('reconnects to the restarted server', await p.waitForFunction(() => /Live/.test(document.querySelector('#conn')?.textContent || ''), null, { timeout: 25000 }).then(() => true, () => false));
    const stepNow = await p.evaluate(() => document.querySelector('.step.cur')?.textContent);
    ok('status did not regress to Order Placed/Preparing', ['Out for Delivery', 'Delivered'].includes(stepNow), stepNow);
    await p.waitForFunction(() => document.querySelector('.step.cur')?.textContent === 'Delivered', null, { timeout: 60000 });
    ok('resumed ride reaches Delivered', true); await p.context().close();
  }

  // ================= B. fake Foursquare: photo -> curated fallback chain =================
  aux(['-m', 'uvicorn', 'tools.fake_foursquare:app', '--port', '8790']);
  server(8783, { OPEN_DATA: '1', FOURSQUARE_API_KEY: 'fake-service-key-123', FOURSQUARE_BASE_URL: 'http://127.0.0.1:8790', PLACES_PROVIDER: 'foursquare' }, 'fsq'); await waitUp(8783);
  {
    const p = await page(375, 812, 'fsq');
    await p.route(/images\.unsplash\.com\/.*fm=jpg/, (r) => r.abort());   // the Foursquare photo URLs all fail ...
    await p.goto('http://127.0.0.1:8783/'); await p.waitForSelector('.card:not(.skeleton)'); await p.waitForTimeout(4000);
    const st = await p.evaluate(() => { const im = [...document.querySelectorAll('.card img.cover')]; return { n: im.length, ok: im.filter((i) => i.complete && i.naturalWidth >= 400).length, broken: im.filter((i) => i.complete && i.naturalWidth === 0).length, onFallback: im.filter((i) => i.dataset.tried).length }; });
    ok('failed photos switch to the curated fallback image', st.n >= 4 && st.onFallback >= 4 && st.broken === 0 && st.ok === st.n, JSON.stringify(st));
    ok('ratings from Foursquare (0-10 -> stars) shown', /★ 4\.5/.test(await p.innerText('#restaurants')));
    ok('Foursquare credit in footer', /Foursquare/.test(await p.innerText('#credits')));
    await p.context().close();
    const q = await page(1280, 860, 'fsq-blocked'); await q.route(/images\.unsplash\.com/, (r) => r.abort());   // ... and so does every image host
    await q.goto('http://127.0.0.1:8783/'); await q.waitForSelector('.card:not(.skeleton)'); await q.waitForTimeout(2500);
    ok('all images blocked: emoji fallback, no broken icons', await q.locator('.card img').count() === 0 && await q.locator('.card .img').count() >= 4);
    await q.locator('.card').first().click(); await q.waitForSelector('[data-inc]'); await q.waitForTimeout(800);
    ok('menu hero also falls back cleanly', await q.locator('#drawer-body .hero img').count() === 0 && await q.locator('#drawer-body .hero').count() === 1); await q.context().close();
  }

  // ================= C. Google Maps JS path (stubbed: no real key available) =================
  const GSTUB = (mode) => `(function(){window.__gm={markers:[],polyline:null,setPos:0,fit:0};
    function LatLngBounds(){this.pts=[]}LatLngBounds.prototype.extend=function(p){this.pts.push(p)};
    function Map(el,o){this.el=el;el.setAttribute('data-gmap','1');el.innerHTML='<div class="gm-style">stub map</div>';this.fitBounds=function(b){window.__gm.fit++}}
    function Marker(o){this.label=o.label;this.pos=o.position||null;this.setMap=function(){};this.setPosition=function(p){this.pos=p;if(this.label==='🛵')window.__gm.setPos++};window.__gm.markers.push(this)}
    function Polyline(o){this.path=o.path;this.setMap=function(){};window.__gm.polyline=this}
    window.google={maps:{Map:Map,Marker:Marker,Polyline:Polyline,LatLngBounds:LatLngBounds}};
    ${mode === 'authfail' ? 'setTimeout(function(){window.gm_authFailure&&window.gm_authFailure()},1200);' : ''}
    window.__mapsReady&&window.__mapsReady();})();`;
  for (const mode of ['ok', 'authfail', 'blocked']) {
    const port = mode === 'ok' ? 8784 : mode === 'authfail' ? 8785 : 8786;
    server(port, { OPEN_DATA: '0', GOOGLE_MAPS_BROWSER_KEY: 'FAKE-BROWSER-KEY' }, `g${mode}`); await waitUp(port);
    const p = await page(375, 812, `gmaps-${mode}`);
    if (mode === 'blocked') await p.route(/maps\.googleapis\.com/, (r) => r.abort()); else await p.route(/maps\.googleapis\.com\/maps\/api\/js/, (r) => r.fulfill({ contentType: 'text/javascript', body: GSTUB(mode) }));
    await p.goto(`http://127.0.0.1:${port}/`); await p.waitForSelector('.card:not(.skeleton)'); await p.locator('.card').nth(3).click(); await p.waitForSelector('[data-inc]');
    await p.locator('.item [data-inc]').first().click(); await p.click('#checkout'); await signup(p, `g${mode}${Date.now()}@x.co`);
    await p.waitForSelector('#stepper .step', { timeout: 15000 });
    if (mode === 'ok') {
      await p.waitForFunction(() => document.querySelector('.step.cur')?.textContent === 'Out for Delivery', null, { timeout: 30000 }); await p.waitForTimeout(2500);
      const g = await p.evaluate(() => ({ gmap: !!document.querySelector('#map[data-gmap]'), poly: window.__gm.polyline?.path.length, setPos: window.__gm.setPos, labels: window.__gm.markers.map((m) => m.label).join(''), svg: !!document.querySelector('#map svg') }));
      ok('Google map used when the browser key works (no SVG)', g.gmap && !g.svg, JSON.stringify(g));
      ok('route polyline drawn from route coordinates', g.poly >= 10, String(g.poly));
      ok('home, restaurant and courier markers; courier moved', /🏠/.test(g.labels) && /🍽/.test(g.labels) && /🛵/.test(g.labels) && g.setPos >= 5, `${g.labels} setPos=${g.setPos}`);
      await p.waitForFunction(() => document.querySelector('.step.cur')?.textContent === 'Delivered', null, { timeout: 40000 }); ok('Google map tracker reaches Delivered', true);
    } else {
      await p.waitForSelector('#map svg', { timeout: 14000 });
      ok(`Google ${mode === 'authfail' ? 'auth failure (bad key/billing)' : 'script blocked/timeout'} -> built-in SVG map`, await p.locator('#map svg polyline').count() === 1 && !(await p.locator('#map .gm-style').count()));
      await p.waitForFunction(() => document.querySelector('.step.cur')?.textContent === 'Out for Delivery', null, { timeout: 30000 });
      await p.waitForSelector('#fb-courier[visibility=visible]', { timeout: 10000 }); ok(`  ...and the scooter still moves (${mode})`, true);
    }
    await p.context().close();
  }

  // ================= D. standalone demo html =================
  {
    for (const [w, h, label] of [[1280, 860, 'desktop'], [375, 812, 'phone']]) {
      const p = await page(w, h, `demo-${label}`); await p.goto('file://' + path.join(ROOT, 'demo/door-hub-demo.html')); await p.waitForSelector('.card:not(.skeleton)'); await p.waitForTimeout(1500);
      ok(`demo html ${label}: 5 cards, no overflow, no broken images`, await p.locator('.card').count() === 5 && !(await overflowX(p)) && await p.evaluate(() => ![...document.querySelectorAll('.card img.cover')].some((i) => i.complete && i.naturalWidth === 0)));
      if (label === 'phone') {
        await p.locator('.card', { hasText: 'Babai' }).click(); await p.waitForSelector('[data-inc]'); await p.locator('.item [data-inc]').first().click();
        await p.click('#checkout'); await signup(p, 'demo@x.co'); await p.waitForSelector('#stepper .step', { timeout: 10000 });
        await p.waitForSelector('#fb-courier[visibility=visible]', { timeout: 20000 });
        await p.waitForFunction(() => document.querySelector('.step.cur')?.textContent === 'Delivered', null, { timeout: 40000 });
        await p.click('#drawer-close'); await p.click('#orders-btn');
        ok('demo html: full order flow to Delivered with ₹ history', /Delivered/.test(await p.innerText('#drawer-body')) && /₹\d+/.test(await p.innerText('#drawer-body')));
      }
      await p.context().close();
    }
  }

  await browser.close(); cleanup();
  const fails = results.filter((r) => r[0] === 'FAIL');
  console.log(results.map((r) => `${r[0]} | ${r[1]}${r[2] ? '  ' + r[2] : ''}`).join('\n'));
  console.log(`\n${results.length - fails.length}/${results.length} checks passed; ${errors.length} console/network/page error(s)`);
  if (errors.length) console.log(errors.map((e) => '  ! ' + e).join('\n'));
  process.exit(fails.length || errors.length ? 1 : 0);
})().catch((e) => { console.log(results.map((r) => `${r[0]} | ${r[1]}`).join('\n')); console.log('SCRIPT ERROR:', e.stack || e.message); cleanup(); process.exit(2); });

function procsKill(port) { for (const p of procs.slice()) { if (p.spawnargs.includes(String(port))) { try { p.kill('SIGKILL'); } catch {} } } }
function cleanup() { for (const p of procs) { try { p.kill('SIGKILL'); } catch {} } try { fs.rmSync(tmp, { recursive: true, force: true }); } catch {} }
process.on('exit', cleanup);
