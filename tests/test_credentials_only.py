"""AUTH_REQUIRE_2FA=0 (credentials-only install) and the tools.account repair tool."""
import jwt
import pytest
from fastapi.testclient import TestClient
from helpers import register
from sqlalchemy import select

from app import config, security
from app.db import SessionLocal, User
from app.main import app
from tools import account


@pytest.fixture
def no2fa(monkeypatch):
    monkeypatch.setattr(config, "AUTH_REQUIRE_2FA", False)
    monkeypatch.setattr(config, "AUTH_DEV_MODE", False)   # and no provider: the exact situation that used to lock people out


def signup(c, email, **kw):
    return c.post("/api/auth/signup", json={"name": "Cred", "email": email, "password": "secret1", **kw})


def test_signup_and_login_validate_credentials_only(no2fa):
    with TestClient(app) as c:
        r = signup(c, "cr_a@x.co", phone="9876500101")
        assert r.status_code == 200 and "token" in r.json() and "step" not in r.json()       # session starts immediately
        h = {"Authorization": "Bearer " + r.json()["token"]}
        me = c.get("/api/me", headers=h).json()
        assert me["email"] == "cr_a@x.co" and me["phone"] and me["email_verified"] is False
        assert jwt.decode(r.json()["token"], config.SECRET_KEY, algorithms=["HS256"])["mfa"] is False
        # login = validate the credentials, nothing else
        ok = c.post("/api/auth/login", json={"identifier": "CR_A@x.co", "password": "secret1"})
        assert ok.status_code == 200 and "token" in ok.json()
        assert c.get("/api/me", headers={"Authorization": "Bearer " + ok.json()["token"]}).status_code == 200
        bad = c.post("/api/auth/login", json={"identifier": "cr_a@x.co", "password": "nope-nope"})
        ghost = c.post("/api/auth/login", json={"identifier": "cr_ghost@x.co", "password": "secret1"})
        assert bad.status_code == ghost.status_code == 401 and bad.json() == ghost.json()
        by_phone = c.post("/api/auth/login", json={"identifier": "98765 00101", "password": "secret1"})   # phone works as a login id too
        assert by_phone.status_code == 200
        assert c.post("/api/auth/login", json={"identifier": "9876500101", "password": "wrong-pw"}).status_code == 401


def test_credentials_only_still_has_lockout_and_never_overwrites_accounts(no2fa):
    with TestClient(app) as c:
        signup(c, "cr_lock@x.co")
        codes = [c.post("/api/auth/login", json={"identifier": "cr_lock@x.co", "password": "bad-bad"}).status_code for _ in range(6)]
        assert codes[:5] == [401] * 5 and codes[5] == 429
        # an attacker cannot "re-register" someone's email to replace the password (accounts are never 'unverified-and-replaceable' here)
        c.post("/api/auth/login", json={"identifier": "cr_x@x.co", "password": "x" * 6})
        signup(c, "cr_victim@x.co")
        takeover = signup(c, "cr_victim@x.co", **{"password": "attacker1"})
        assert takeover.status_code == 409
        assert c.post("/api/auth/login", json={"identifier": "cr_victim@x.co", "password": "secret1"}).status_code == 200
        assert c.post("/api/auth/login", json={"identifier": "cr_victim@x.co", "password": "attacker1"}).status_code == 401


def test_stuck_unverified_and_legacy_accounts_can_log_in(monkeypatch):
    with TestClient(app) as c:
        # 2FA on, delivery unavailable: the sign-up never completes, leaving an unverified account behind (the "can't get in" state)
        monkeypatch.setattr(config, "AUTH_DEV_MODE", False)
        assert signup(c, "cr_stuck@x.co").status_code == 503
        with SessionLocal() as db:
            u = db.scalar(select(User).where(User.email == "cr_stuck@x.co"))
            assert u is not None and not u.email_verified
        # operator switches to credentials-only: the same password now just works
        monkeypatch.setattr(config, "AUTH_REQUIRE_2FA", False)
        assert c.post("/api/auth/login", json={"identifier": "cr_stuck@x.co", "password": "secret1"}).status_code == 200


def test_password_only_tokens_stop_working_when_2fa_is_required_again(no2fa, monkeypatch):
    with TestClient(app) as c:
        tok = signup(c, "cr_tok@x.co").json()["token"]
        assert c.get("/api/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
        monkeypatch.setattr(config, "AUTH_REQUIRE_2FA", True)
        assert c.get("/api/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 401   # second factor is mandatory again


def test_config_reports_whether_two_factor_is_on(monkeypatch):
    with TestClient(app) as c:
        assert c.get("/api/config").json()["two_factor"] is True
        monkeypatch.setattr(config, "AUTH_REQUIRE_2FA", False)
        assert c.get("/api/config").json()["two_factor"] is False


# ---------------- tools.account ----------------
def run(argv, answers=()):
    lines, it = [], iter(answers)
    code = account.main(argv, ask=lambda prompt: next(it), out=lines.append)
    return code, "\n".join(map(str, lines))


def test_account_tool_check_verify_and_set_password(monkeypatch):
    with TestClient(app) as c:
        register(c, "cr_cli@x.co", phone="9876500202")
    with SessionLocal() as db:   # an account stuck in the "never verified" state
        u = db.scalar(select(User).where(User.email == "cr_cli@x.co"))
        u.email_verified = u.phone_verified = False
        db.commit()
    code, text = run(["check", "CR_CLI@x.co"], ["secret1"])
    assert code == 0 and "Password: CORRECT" in text and "email NOT verified" in text and "6-digit code" in text
    code, text = run(["check", "98765 00202"], ["wrong"])                      # by phone number
    assert code == 1 and "Password: WRONG" in text
    code, text = run(["verify", "cr_cli@x.co"])
    assert code == 0 and "email verified" in text and "phone +919876500202 verified" in text
    code, text = run(["set-password", "cr_cli@x.co"], ["newpass1", "newpass1"])
    assert code == 0 and "Password updated" in text
    with SessionLocal() as db:
        u = db.scalar(select(User).where(User.email == "cr_cli@x.co"))
        assert security.verify_password("newpass1", u.password_hash) and not security.verify_password("secret1", u.password_hash)
        assert u.email_verified and u.phone_verified


def test_account_tool_edge_cases(monkeypatch):
    assert run(["check", "cr_nobody@x.co"])[0] == 1 and "No account found" in run(["check", "cr_nobody@x.co"])[1]
    with TestClient(app) as c:
        register(c, "cr_cli2@x.co")
    code, text = run(["set-password", "cr_cli2@x.co"], ["abc", "abc"])          # too short
    assert code == 1 and "Nothing changed" in text
    code, text = run(["set-password", "cr_cli2@x.co"], ["abcdef1", "different"])  # mismatch
    assert code == 1
    monkeypatch.setattr(config, "AUTH_REQUIRE_2FA", False)
    code, text = run(["check", "cr_cli2@x.co"], ["secret1"])
    assert code == 0 and "credentials only" in text
    code, text = run(["list"])
    assert code == 0 and "cr_cli2@x.co" in text and "account(s)" in text
    assert run([])[0] == 2 and run(["bogus"])[0] == 2 and run(["check"])[0] == 2


def test_default_install_needs_no_configuration_to_log_in(tmp_path):
    """With NO auth settings at all (no env vars, no provider) sign-up and login are credentials-only - the out-of-the-box behaviour."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    if (root / ".env").exists():
        pytest.skip("a local .env may configure auth")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AUTH_", "SMTP_", "TWILIO_", "OTP_"))}
    env.update(DATABASE_URL=f"sqlite:///{tmp_path}/default.db", OPEN_DATA="0", SECRET_KEY="x" * 40)
    code = ("from fastapi.testclient import TestClient; from app.main import app\n"
            "with TestClient(app) as c:\n"
            " r=c.post('/api/auth/signup',json={'name':'D','email':'d@x.co','password':'secret1'}).json()\n"
            " assert 'token' in r and 'step' not in r, r\n"
            " l=c.post('/api/auth/login',json={'identifier':'d@x.co','password':'secret1'}).json()\n"
            " assert 'token' in l, l\n"
            " assert c.post('/api/auth/login',json={'identifier':'d@x.co','password':'nope-nope'}).status_code==401\n"
            " assert c.get('/api/config').json()['two_factor'] is False\n"
            "print('OK')")
    out = subprocess.run([sys.executable, "-W", "ignore", "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "OK" in out.stdout, out.stderr[-600:]
