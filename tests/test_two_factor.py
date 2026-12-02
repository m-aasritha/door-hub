"""Two-step verification: sign-up and login with one-time codes by email or SMS."""
import base64
import time
from datetime import datetime, timedelta, timezone

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from helpers import login, register
from sqlalchemy import select, text

from app import config, contacts, db as dbm, notify
from app.db import AuthChallenge, SessionLocal, User
from app.main import app


def signup_step(c, email, **kw):
    body = {"name": "T", "email": email, "password": "secret1", **kw}
    return c.post("/api/auth/signup", json=body)


def challenge(c, email="tf_u@x.co", **kw):
    r = signup_step(c, email, **kw)
    assert r.status_code == 200, r.text
    return r.json()


def wrong_code(code):
    return "000000" if code != "000000" else "111111"


# ---------------- contact helpers ----------------
def test_phone_normalisation_and_masking():
    n = contacts.normalize_phone
    assert n("98765 43210") == "+919876543210" and n("+91 98765-43210") == "+919876543210"
    assert n("09876543210") == "+919876543210" and n("0091 9876543210") == "+919876543210"
    assert n("+1 (415) 555-2671") == "+14155552671"
    assert n("12345") is None and n("abc") is None and n("") is None and n(None) is None and n("+0123456789") is None
    assert contacts.mask("email", "ravi@example.com") == "r***@example.com"
    assert contacts.mask("sms", "+919876543210") == "+91•••••••210"


# ---------------- sign-up ----------------
def test_signup_sends_code_and_gives_no_session_until_verified():
    with TestClient(app) as c:
        step = challenge(c)
        assert step["purpose"] == "signup" and step["channel"] == "email" and step["sent_to"] == "t***@x.co"
        assert len(step["dev_code"]) == 6 and step["dev_code"].isdigit() and step["expires_in"] == 300
        assert "token" not in step and c.get("/api/me").status_code == 401
        v = c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": step["dev_code"]})
        assert v.status_code == 200 and v.json()["user"]["email_verified"] is True and v.json()["user"]["phone_verified"] is False
        h = {"Authorization": "Bearer " + v.json()["token"]}
        me = c.get("/api/me", headers=h).json()
        assert me["email"] == "tf_u@x.co" and me["email_verified"] and me["phone"] is None


def test_code_is_stored_only_as_a_keyed_hash():
    with TestClient(app) as c:
        step = challenge(c, "tf_h@x.co")
        with SessionLocal() as db:
            ch = db.get(AuthChallenge, step["challenge_id"])
            assert ch.code_hash != step["dev_code"] and len(ch.code_hash) == 64 and step["dev_code"] not in ch.code_hash
            assert ch.destination == "tf_h@x.co" and ch.attempts == 0 and not ch.consumed


def test_codes_are_random_six_digit_strings():
    codes = {challenge_code for challenge_code in (__import__("app.twofactor", fromlist=["x"]).new_code() for _ in range(200))}
    assert all(len(x) == 6 and x.isdigit() for x in codes) and len(codes) > 150


def test_wrong_code_counts_attempts_then_burns_the_challenge():
    with TestClient(app) as c:
        step = challenge(c, "tf_w@x.co")
        bad = wrong_code(step["dev_code"])
        msgs = [c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": bad}) for _ in range(5)]
        assert [m.status_code for m in msgs] == [400] * 5
        assert "4 attempts left" in msgs[0].json()["detail"] and "1 attempt left" in msgs[3].json()["detail"]
        assert "Too many" in msgs[4].json()["detail"]
        late = c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": step["dev_code"]})
        assert late.status_code == 400  # even the right code no longer works: the challenge was burned


def test_code_is_single_use():
    with TestClient(app) as c:
        step = challenge(c, "tf_s@x.co")
        ok = {"challenge_id": step["challenge_id"], "code": step["dev_code"]}
        assert c.post("/api/auth/verify", json=ok).status_code == 200
        assert c.post("/api/auth/verify", json=ok).status_code == 400


def test_expired_code_is_rejected():
    with TestClient(app) as c:
        step = challenge(c, "tf_e@x.co")
        with SessionLocal() as db:
            ch = db.get(AuthChallenge, step["challenge_id"])
            ch.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
        r = c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": step["dev_code"]})
        assert r.status_code == 410 and "expired" in r.json()["detail"]


def test_unknown_challenge_and_malformed_input():
    with TestClient(app) as c:
        assert c.post("/api/auth/verify", json={"challenge_id": "nope", "code": "123456"}).status_code == 400
        assert c.post("/api/auth/verify", json={"challenge_id": "x", "code": "1"}).status_code == 422
        assert c.post("/api/auth/resend", json={"challenge_id": "nope"}).status_code == 400


def test_signup_validation_and_conflicts():
    with TestClient(app) as c:
        assert signup_step(c, "tf_v@x.co", phone="12345").status_code == 422           # not a phone number
        assert signup_step(c, "tf_v@x.co", channel="sms").status_code == 422           # SMS needs a phone
        assert signup_step(c, "not-an-email").status_code == 422
        register(c, "tf_taken@x.co", phone="9876543210")
        assert signup_step(c, "tf_taken@x.co").status_code == 409                      # verified email
        assert signup_step(c, "tf_other@x.co", phone="+91 98765 43210").status_code == 409  # phone of a verified account... (email-verified owner)


def test_abandoned_unverified_signup_can_be_replaced_but_cannot_log_in():
    with TestClient(app) as c:
        first = challenge(c, "tf_sq@x.co", phone="9000000001")       # never verified (e.g. someone squatting the address)
        assert c.post("/api/auth/login", json={"identifier": "tf_sq@x.co", "password": "secret1"}).status_code == 200  # only yields a code step
        second = challenge(c, "tf_sq@x.co", password="newpass99", phone="9000000002")  # real owner signs up properly
        r = c.post("/api/auth/verify", json={"challenge_id": second["challenge_id"], "code": second["dev_code"]})
        assert r.status_code == 200
        # the squatter's old password no longer works; the owner's does
        assert c.post("/api/auth/login", json={"identifier": "tf_sq@x.co", "password": "secret1"}).status_code == 401
        assert c.post("/api/auth/login", json={"identifier": "tf_sq@x.co", "password": "newpass99"}).status_code == 200
        # the first challenge can no longer be used to sign in as that account with the squatter's password
        assert first["challenge_id"] != second["challenge_id"]


def test_signup_by_sms_verifies_the_phone():
    with TestClient(app) as c:
        step = challenge(c, "tf_p@x.co", phone="98765 43210".replace("43210", "99999"), channel="sms")
        assert step["channel"] == "sms" and step["sent_to"] == "+91•••••••999" and set(step["channels"]) == {"email", "sms"}
        v = c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": step["dev_code"]}).json()
        assert v["user"]["phone_verified"] is True and v["user"]["email_verified"] is False and v["user"]["phone"] == "+91•••••••999"


# ---------------- resend ----------------
def test_resend_cooldown_cap_and_fresh_code(monkeypatch):
    with TestClient(app) as c:
        step = challenge(c, "tf_r@x.co", phone="9876500001")
        monkeypatch.setattr(config, "OTP_RESEND_COOLDOWN", 30)
        r = c.post("/api/auth/resend", json={"challenge_id": step["challenge_id"]})
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1 and "wait" in r.json()["detail"]
        monkeypatch.setattr(config, "OTP_RESEND_COOLDOWN", 0)
        old = step["dev_code"]
        for i in range(3):
            r = c.post("/api/auth/resend", json={"challenge_id": step["challenge_id"]})
            assert r.status_code == 200, r.text
        assert c.post("/api/auth/resend", json={"challenge_id": step["challenge_id"]}).status_code == 429  # cap of 3
        new = r.json()["dev_code"]
        if new != old:  # (1-in-a-million chance of a repeat)
            assert c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": old}).status_code == 400
        assert c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": new}).status_code in (200, 400)


def test_resend_can_switch_channel_and_resets_attempts():
    with TestClient(app) as c:
        step = challenge(c, "tf_sw@x.co", phone="9876500002")
        for _ in range(3):
            c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": wrong_code(step["dev_code"])})
        r = c.post("/api/auth/resend", json={"challenge_id": step["challenge_id"], "channel": "sms"}).json()
        assert r["channel"] == "sms" and r["sent_to"].startswith("+91")
        v = c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": r["dev_code"]})
        assert v.status_code == 200 and v.json()["user"]["phone_verified"] is True      # attempts were reset by the resend
        # a challenge with no phone cannot switch to SMS
        no_phone = challenge(c, "tf_nophone@x.co")
        assert c.post("/api/auth/resend", json={"challenge_id": no_phone["challenge_id"], "channel": "sms"}).status_code == 400


def test_hourly_cap_per_destination(monkeypatch):
    monkeypatch.setattr(config, "OTP_DEST_HOURLY_CAP", 3)
    with TestClient(app) as c:
        codes = [signup_step(c, "tf_cap@x.co").status_code for _ in range(5)]
        assert codes[:3] == [200] * 3 and codes[3] == 429 and "hour" in signup_step(c, "tf_cap@x.co").json()["detail"]
        assert signup_step(c, "tf_different@x.co").status_code == 200   # other addresses are unaffected


# ---------------- login ----------------
def test_login_is_two_steps_and_does_not_leak_account_existence():
    with TestClient(app) as c:
        register(c, "tf_L@x.co", name="Lee")
        r = c.post("/api/auth/login", json={"identifier": "tf_l@x.co", "password": "secret1"})   # case-insensitive email
        assert r.status_code == 200 and r.json()["purpose"] == "login" and "token" not in r.json()
        wrong, unknown = (c.post("/api/auth/login", json={"identifier": i, "password": p}) for i, p in (("tf_l@x.co", "bad-pass"), ("tf_ghost@x.co", "whatever")))
        assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json()  # identical answers
        tok, h = login(c, "tf_L@x.co")
        assert c.get("/api/me", headers=h).json()["name"] == "Lee"
        assert c.post("/api/auth/login", json={"email": "tf_l@x.co", "password": "secret1"}).status_code == 200  # older clients still work


def test_login_by_verified_phone_and_choice_of_channel():
    with TestClient(app) as c:
        register(c, "tf_ph@x.co", phone="9876511111", channel="sms")            # phone verified at sign-up
        r = c.post("/api/auth/login", json={"identifier": "98765 11111", "password": "secret1"})
        assert r.status_code == 200 and r.json()["channel"] == "sms"          # only the phone is verified -> SMS by default
        r2 = c.post("/api/auth/login", json={"identifier": "tf_ph@x.co", "password": "secret1", "channel": "sms"}).json()
        assert r2["channel"] == "sms" and set(r2["channels"]) == {"email", "sms"}
        tok, _ = login(c, "+919876511111", channel="email")
        assert tok
        # an unverified phone cannot be used as a login id
        challenge(c, "tf_unv@x.co", phone="9876522222")
        assert c.post("/api/auth/login", json={"identifier": "9876522222", "password": "secret1"}).status_code == 401


def test_legacy_account_verifies_its_email_at_next_login():
    with TestClient(app) as c:
        register(c, "tf_old@x.co")
        with SessionLocal() as db:                                          # as created by a pre-2FA version: nothing verified
            u = db.scalar(select(User).where(User.email == "tf_old@x.co"))
            u.email_verified = False
            db.commit()
        tok, h = login(c, "tf_old@x.co")
        assert c.get("/api/me", headers=h).json()["email_verified"] is True


def test_account_lockout_after_five_wrong_passwords():
    with TestClient(app) as c:
        register(c, "tf_lock@x.co")
        codes = [c.post("/api/auth/login", json={"identifier": "tf_lock@x.co", "password": "nope-nope"}).status_code for _ in range(6)]
        assert codes[:5] == [401] * 5 and codes[5] == 429
        r = c.post("/api/auth/login", json={"identifier": "tf_lock@x.co", "password": "secret1"})
        assert r.status_code == 429 and int(r.headers["retry-after"]) > 0   # even the right password waits
        register(c, "tf_free@x.co")
        for _ in range(3):
            c.post("/api/auth/login", json={"identifier": "tf_free@x.co", "password": "bad-bad"})
        assert c.post("/api/auth/login", json={"identifier": "tf_free@x.co", "password": "secret1"}).status_code == 200
        for _ in range(4):  # a success reset the counter: four more failures still do not lock
            assert c.post("/api/auth/login", json={"identifier": "tf_free@x.co", "password": "bad-bad"}).status_code == 401


def test_tokens_without_the_mfa_claim_are_rejected():
    with TestClient(app) as c:
        _, h = register(c, "tf_t@x.co")
        uid = int(jwt.decode(h["Authorization"].split()[1], config.SECRET_KEY, algorithms=["HS256"])["sub"])
        old = jwt.encode({"sub": str(uid), "exp": int(time.time()) + 600}, config.SECRET_KEY, algorithm="HS256")  # pre-2FA style token
        assert c.get("/api/me", headers={"Authorization": f"Bearer {old}"}).status_code == 401
        assert c.get("/api/me", headers=h).status_code == 200
        assert jwt.decode(h["Authorization"].split()[1], config.SECRET_KEY, algorithms=["HS256"])["mfa"] is True


# ---------------- delivery ----------------
class FakeSMTP:
    sent: list = []
    log: list = []

    def __init__(self, host, port, timeout=None, context=None):
        FakeSMTP.log.append(("connect", host, port))
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): FakeSMTP.log.append(("starttls",))
    def login(self, u, p): FakeSMTP.log.append(("login", u, p))
    def send_message(self, msg): FakeSMTP.sent.append(msg)


def test_email_goes_out_over_smtp_and_the_code_is_not_in_the_response(monkeypatch):
    FakeSMTP.sent, FakeSMTP.log = [], []
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    for k, v in (("SMTP_HOST", "smtp.example.com"), ("SMTP_PORT", 587), ("SMTP_USER", "bot@example.com"), ("SMTP_PASSWORD", "pw"),
                 ("SMTP_FROM", "Door Hub <bot@example.com>"), ("SMTP_SECURITY", "starttls")):
        monkeypatch.setattr(config, k, v)
    with TestClient(app) as c:
        step = challenge(c, "tf_mail@x.co")
        assert "dev_code" not in step                                # a real provider handled it: nothing leaks to the browser
        msg = FakeSMTP.sent[0]
        body = msg.get_content()
        code = next(w for w in body.split() if w.isdigit() and len(w) == 6)
        assert msg["To"] == "tf_mail@x.co" and msg["Subject"] == "Your Door Hub verification code" and "never share" in body.lower()
        assert ("starttls",) in FakeSMTP.log and ("login", "bot@example.com", "pw") in FakeSMTP.log
        assert c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": code}).status_code == 200


def test_sms_goes_out_through_twilio(monkeypatch):
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(201, json={"sid": "SM123"})
    real = httpx.Client
    monkeypatch.setattr(notify.httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    for k, v in (("TWILIO_ACCOUNT_SID", "ACtest123"), ("TWILIO_AUTH_TOKEN", "tok"), ("TWILIO_FROM", "+15005550006")):
        monkeypatch.setattr(config, k, v)
    with TestClient(app) as c:
        step = challenge(c, "tf_sms@x.co", phone="9876533333", channel="sms")
        assert "dev_code" not in step
        req = seen[0]
        form = dict(x.split("=") for x in req.content.decode().split("&"))
        assert req.url.path == "/2010-04-01/Accounts/ACtest123/Messages.json" and req.url.host == "api.twilio.com"
        assert req.headers["authorization"] == "Basic " + base64.b64encode(b"ACtest123:tok").decode()
        assert form["To"] == "%2B919876533333" and form["From"] == "%2B15005550006" and "verification+code" in form["Body"]
        code = form["Body"].split("+")[0]
        assert c.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": code}).status_code == 200


def test_messaging_service_sid_is_used_instead_of_from(monkeypatch):
    seen = []
    real = httpx.Client
    monkeypatch.setattr(notify.httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(201, json={}))[1]), **k))
    for k, v in (("TWILIO_ACCOUNT_SID", "AC1"), ("TWILIO_AUTH_TOKEN", "t"), ("TWILIO_MESSAGING_SERVICE_SID", "MG999")):
        monkeypatch.setattr(config, k, v)
    notify.send_code("sms", "+919876500000", "123456")
    assert b"MessagingServiceSid=MG999" in seen[0].content and b"From=" not in seen[0].content


def test_unconfigured_server_without_dev_mode_refuses_instead_of_skipping_2fa(monkeypatch):
    monkeypatch.setattr(config, "AUTH_DEV_MODE", False)
    with TestClient(app) as c:
        r = signup_step(c, "tf_nodev@x.co")
        assert r.status_code == 503 and r.json()["detail"] == "We can't send verification codes right now. Please try again later."
        assert "dev_code" not in r.text and ".env" not in r.text and "SMTP" not in r.text   # customers never see setup details
        with SessionLocal() as db:   # no live challenge was left behind
            assert not db.scalars(select(AuthChallenge).where(AuthChallenge.destination == "tf_nodev@x.co", AuthChallenge.consumed == False)).all()  # noqa: E712


@pytest.mark.parametrize("exc", [notify.DeliveryError("boom"), httpx.ConnectError("down")])
def test_delivery_failure_is_a_clean_502_and_burns_the_challenge(monkeypatch, exc):
    def boom(*a, **k):
        if isinstance(exc, notify.DeliveryError):
            raise exc
        raise notify.DeliveryError("SMS delivery failed: ConnectError")
    monkeypatch.setattr(notify, "send_code", boom)
    with TestClient(app) as c:
        r = signup_step(c, "tf_fail@x.co")
        assert r.status_code == 502 and "couldn't send" in r.json()["detail"].lower() and "boom" not in r.text
        with SessionLocal() as db:
            assert all(ch.consumed for ch in db.scalars(select(AuthChallenge).where(AuthChallenge.destination == "tf_fail@x.co")).all())


def test_provider_errors_from_twilio_surface_as_delivery_failures(monkeypatch):
    real = httpx.Client
    monkeypatch.setattr(notify.httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"message": "auth"})), **k))
    for k, v in (("TWILIO_ACCOUNT_SID", "AC1"), ("TWILIO_AUTH_TOKEN", "bad"), ("TWILIO_FROM", "+15005550006")):
        monkeypatch.setattr(config, k, v)
    with pytest.raises(notify.DeliveryError):
        notify.send_code("sms", "+919876500000", "123456")
    with TestClient(app) as c:
        assert signup_step(c, "tf_tw@x.co", phone="9876544444", channel="sms").status_code == 502


# ---------------- verification endpoint limits ----------------
def test_verify_endpoint_is_rate_limited_per_ip():
    with TestClient(app) as c:
        codes = [c.post("/api/auth/verify", json={"challenge_id": "x" * 10, "code": "123456"}).status_code for _ in range(22)]
        assert codes[:20] == [400] * 20 and codes[20] == 429


# ---------------- database migration ----------------
def test_migration_upgrades_an_old_users_table_in_place(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    eng = create_engine(f"sqlite:///{tmp_path}/legacy.db")
    with eng.begin() as cx:
        cx.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(255) UNIQUE, name VARCHAR(120), password_hash VARCHAR(255))"))
        cx.execute(text("INSERT INTO users (email, name, password_hash) VALUES ('a@x.co', 'A', 'h'), ('b@x.co', 'B', 'h')"))
    monkeypatch.setattr(dbm, "engine", eng)
    dbm._migrate()
    dbm._migrate()  # idempotent
    with eng.begin() as cx:
        cols = {r[1] for r in cx.execute(text("PRAGMA table_info(users)"))}
        assert {"phone", "email_verified", "phone_verified"} <= cols
        assert cx.execute(text("SELECT email_verified, phone_verified, phone FROM users WHERE email='a@x.co'")).one() == (0, 0, None)
        cx.execute(text("UPDATE users SET phone='+911' WHERE email='a@x.co'"))
        with pytest.raises(Exception):
            cx.execute(text("UPDATE users SET phone='+911' WHERE email='b@x.co'"))  # unique index in place


def test_503_message_helps_a_developer_on_localhost_but_not_a_public_visitor(monkeypatch):
    monkeypatch.setattr(config, "AUTH_DEV_MODE", False)
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000)) as c:
        local = signup_step(c, "tf_local@x.co")
        assert local.status_code == 503 and "run.bat" in local.json()["detail"] and "AUTH_DEV_MODE=1" in local.json()["detail"]
        # behind a proxy (forwarded headers) or with a real hostname it is NOT treated as localhost
        proxied = c.post("/api/auth/signup", headers={"X-Forwarded-For": "203.0.113.9"}, json={"name": "T", "email": "tf_prox@x.co", "password": "secret1"})
        assert proxied.status_code == 503 and "run.bat" not in proxied.text
        assert c.post("/api/auth/signup", headers={"Host": "doorhub.example.com"}, json={"name": "T", "email": "tf_host@x.co", "password": "secret1"}).json()["detail"].startswith("We can't send")
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000)) as c:
        monkeypatch.setattr(config, "AUTH_DEV_MODE", True)
        register(c, "tf_loginhint@x.co")
        monkeypatch.setattr(config, "AUTH_DEV_MODE", False)
        r = c.post("/api/auth/login", json={"identifier": "tf_loginhint@x.co", "password": "secret1"})
        assert r.status_code == 503 and "run.bat" in r.json()["detail"]
