import logging
import os
import re
import secrets
from pathlib import Path

log = logging.getLogger("door-hub")
ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Tolerant .env reader: UTF-8 BOM (Windows Notepad), `export KEY=...`, quotes, and trailing `# comments`."""
    env = ROOT / ".env"
    try:
        text = env.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        else:
            val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
        os.environ.setdefault(key.strip(), val)


_load_dotenv()


def _num(name: str, default: float, lo: float | None = None, hi: float | None = None, cast=float):
    """Numeric env var that can never crash startup: bad/out-of-range values fall back to the default with a warning."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = cast(raw)
    except ValueError:
        log.warning("Ignoring invalid %s=%r (using %s)", name, raw, default)
        return default
    if (lo is not None and val < lo) or (hi is not None and val > hi):
        log.warning("Ignoring out-of-range %s=%r (using %s)", name, raw, default)
        return default
    return val


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    return default if not raw else raw not in ("0", "false", "no", "off")


def _secret() -> str:
    """JWT signing secret. The public `.env.example` placeholder counts as unset; an unset secret is generated once and
    persisted (.secret_key, gitignored) so logins survive restarts instead of silently changing on every start."""
    s = os.environ.get("SECRET_KEY", "").strip()
    if s and s.lower() not in ("change-me", "changeme", "secret"):
        return s
    f = ROOT / ".secret_key"
    try:
        if f.exists() and len(f.read_text().strip()) >= 32:
            return f.read_text().strip()
        val = secrets.token_urlsafe(48)
        f.write_text(val)
        try:
            f.chmod(0o600)
        except OSError:
            pass
        return val
    except OSError:
        return secrets.token_urlsafe(48)  # read-only install: still safe, just not persistent


SERVER_KEY = os.environ.get("GOOGLE_MAPS_SERVER_KEY", "").strip()
BROWSER_KEY = os.environ.get("GOOGLE_MAPS_BROWSER_KEY", "").strip()
SECRET_KEY = _secret()
DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./door_hub.db")
SIM_SPEED = _num("SIM_SPEED", 1.0, lo=0.01)
DELIVERY_FEE_PAISE = 3500  # ₹35 (all money is stored as integer paise)
MAX_DELIVERY_KM = 25
# Zero-key live mode: OpenStreetMap Overpass / Nominatim / OSRM. Set OPEN_DATA=0 to force the curated demo catalog.
OPEN_DATA = _flag("OPEN_DATA", True)
OPEN_DATA_TIMEOUT = _num("OPEN_DATA_TIMEOUT", 8.0, lo=1.0, hi=60.0)
OPEN_DATA_COOLDOWN = _num("OPEN_DATA_COOLDOWN", 60.0, lo=0.0)  # after all open-data providers fail, skip them this long
# Where the page starts before the user searches (override per deployment; the user can always search elsewhere).
DEFAULT_LOCATION = {"lat": _num("DEFAULT_LAT", 16.5062, -90, 90), "lng": _num("DEFAULT_LNG", 80.6480, -180, 180),
                    "address": os.environ.get("DEFAULT_ADDRESS", "").strip() or "Benz Circle, Vijayawada"}
# Max restaurants returned per search (the API also accepts ?limit=). Sources cap themselves too: Google Nearby 20, Foursquare 50, Overpass 250.
MAX_RESULTS = int(_num("MAX_RESULTS", 40, 1, 100, cast=int))
RATE_LIMIT = _flag("RATE_LIMIT", True)  # per-IP limits on public endpoints (they spend paid API quota)

# Foursquare Places API (current, version 2025-06-17). Service key from foursquare.com/developers.
FOURSQUARE_API_KEY = os.environ.get("FOURSQUARE_API_KEY", "").strip()
FOURSQUARE_BASE_URL = os.environ.get("FOURSQUARE_BASE_URL", "https://places-api.foursquare.com").rstrip("/")
FOURSQUARE_API_VERSION = os.environ.get("FOURSQUARE_API_VERSION", "2025-06-17")
FOURSQUARE_PREMIUM = _flag("FOURSQUARE_PREMIUM", True)
FOURSQUARE_PROJECT_ID = os.environ.get("FOURSQUARE_PROJECT_ID", "door-hub")  # ?ref= value on venue links (attribution)
# auto = google > foursquare > open-data > demo, first one that is configured. Or force: google|foursquare|osm|demo
PLACES_PROVIDER = os.environ.get("PLACES_PROVIDER", "auto").strip().lower()

# ---- two-step verification (one-time codes by email or SMS) ----
# AUTH_DEV_MODE=1 prints codes to the server log AND returns them in the API response so you can try the flow on localhost
# without an email/SMS provider. NEVER enable it on a public server: it defeats the second factor.
# AUTH_REQUIRE_2FA=0 turns the second step OFF: sign-up/login then validate email-or-phone + password only and issue the session
# immediately. Use it for a private/local install that cannot send email or SMS. Default ON (recommended for anything public).
AUTH_REQUIRE_2FA = _flag("AUTH_REQUIRE_2FA", True)
AUTH_DEV_MODE = _flag("AUTH_DEV_MODE", False)
OTP_TTL = int(_num("OTP_TTL", 300, 30, 3600, cast=int))                  # seconds a code stays valid
OTP_MAX_ATTEMPTS = int(_num("OTP_MAX_ATTEMPTS", 5, 1, 20, cast=int))     # wrong guesses before the code is burned
OTP_RESEND_COOLDOWN = int(_num("OTP_RESEND_COOLDOWN", 30, 0, 600, cast=int))
OTP_MAX_RESENDS = int(_num("OTP_MAX_RESENDS", 3, 0, 10, cast=int))
OTP_DEST_HOURLY_CAP = int(_num("OTP_DEST_HOURLY_CAP", 8, 1, 100, cast=int))  # codes per email/phone per hour (stops SMS pumping)
DEFAULT_COUNTRY_CODE = os.environ.get("DEFAULT_COUNTRY_CODE", "+91").strip() or "+91"  # for numbers typed without a +
# Email delivery (SMTP). Gmail example: smtp.gmail.com:587 + an app password.
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(_num("SMTP_PORT", 587, 1, 65535, cast=int))
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip() or SMTP_USER
SMTP_SECURITY = os.environ.get("SMTP_SECURITY", "starttls").strip().lower()  # starttls | ssl | none
# SMS delivery (Twilio). Use TWILIO_FROM (a Twilio number) or TWILIO_MESSAGING_SERVICE_SID.
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
TWILIO_FROM = os.environ.get("TWILIO_FROM", "").strip()
TWILIO_MESSAGING_SERVICE_SID = os.environ.get("TWILIO_MESSAGING_SERVICE_SID", "").strip()
