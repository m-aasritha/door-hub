"""Contact details: phone normalisation and masking for display."""
import re

from . import config

_E164 = re.compile(r"^\+[1-9]\d{7,14}$")


def normalize_phone(raw: str | None) -> str | None:
    """Return an E.164 number (+919876543210) or None if it is not a plausible phone number.
    Numbers typed without a country code get DEFAULT_COUNTRY_CODE (India, +91, by default)."""
    if not raw:
        return None
    s = re.sub(r"[\s().\-]", "", raw.strip())
    if s.startswith("00"):
        s = "+" + s[2:]
    if not s.startswith("+"):
        digits = re.sub(r"\D", "", s)
        if len(digits) != len(s):
            return None
        if digits.startswith("0"):  # national trunk prefix, e.g. 098765 43210
            digits = digits[1:]
        s = config.DEFAULT_COUNTRY_CODE + digits
    return s if _E164.match(s) else None


def mask_email(email: str) -> str:
    name, _, domain = email.partition("@")
    return f"{name[:1]}***@{domain}"  # fixed width: do not reveal how long the name is


def mask_phone(phone: str) -> str:
    return f"{phone[:3]}{'•' * max(3, len(phone) - 6)}{phone[-3:]}"


def mask(channel: str, destination: str) -> str:
    return mask_phone(destination) if channel == "sms" else mask_email(destination)
