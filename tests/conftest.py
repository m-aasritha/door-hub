import os

# Must be set before `app` is imported anywhere. Tests never touch real networks or the dev database.
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_door_hub.db")
os.environ["SIM_SPEED"] = "1000"
os.environ["GOOGLE_MAPS_SERVER_KEY"] = ""
os.environ["FOURSQUARE_API_KEY"] = ""
os.environ["OPEN_DATA"] = "0"
os.environ["SECRET_KEY"] = "test-secret-key-for-pytest-only-0123456789"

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
