import os

# Must be set before `app` is imported anywhere. Tests never touch real networks or the dev database.
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_door_hub.db")
os.environ["SIM_SPEED"] = "1000"
os.environ["GOOGLE_MAPS_SERVER_KEY"] = ""
os.environ["FOURSQUARE_API_KEY"] = ""
os.environ["OPEN_DATA"] = "0"
os.environ["SECRET_KEY"] = "test-secret-key-for-pytest-only-0123456789"
os.environ["AUTH_DEV_MODE"] = "1"      # codes are returned in API responses so tests can complete the 2nd step
os.environ["OTP_RESEND_COOLDOWN"] = "0"  # tests that exercise the cooldown set it themselves
for _k in ("SMTP_HOST", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN"):
    os.environ[_k] = ""

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    from app import config, google, osm, tracking
    from app.ratelimit import limiter
    limiter.reset()
    google._cache.clear(); google.RESTAURANTS.clear(); google._photo_cache.clear()
    osm._geo_cache.clear(); osm._down_until = 0.0
    monkeypatch.setattr(osm, "_last_nominatim", 0.0)
    monkeypatch.setattr(osm, "_last_reverse", [0.0])
    tracking.hub.reset()
    monkeypatch.setattr(config, "RATE_LIMIT", True)
    monkeypatch.setattr(config, "AUTH_DEV_MODE", True)
    monkeypatch.setattr(config, "AUTH_REQUIRE_2FA", True)   # the code-step tests exercise the optional two-step mode; others opt out
    monkeypatch.setattr(config, "OTP_RESEND_COOLDOWN", 0)
    yield
    tracking.hub.reset()


@pytest.fixture(scope="session", autouse=True)
def _test_database():
    """One throwaway SQLite file for the whole run (modules share it, so no module may delete it mid-run)."""
    from pathlib import Path
    path = Path(os.environ["DATABASE_URL"].replace("sqlite:///", ""))
    path.unlink(missing_ok=True)
    yield
    path.unlink(missing_ok=True)
