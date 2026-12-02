"""Two-step verification: issue, verify and resend one-time codes.

Security properties
  * 6-digit codes from `secrets`; only an HMAC (keyed with SECRET_KEY, bound to the challenge id) is stored, never the code
  * codes expire (OTP_TTL), allow OTP_MAX_ATTEMPTS wrong guesses, and are single-use
  * resends are rate limited (cooldown + cap) and every email/phone has an hourly send cap (stops SMS pumping / mail bombing)
  * the session token is only issued by `verify`, i.e. after both steps"""
import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import config, contacts, notify
from .db import AuthChallenge, User

log = logging.getLogger("door-hub")


class AuthError(Exception):
    def __init__(self, status: int, detail: str, retry_after: int | None = None):
        super().__init__(detail)
        self.status, self.detail, self.retry_after = status, detail, retry_after


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)  # SQLite returns naive UTC


def _hash(challenge_id: str, code: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), f"{challenge_id}:{code}".encode(), hashlib.sha256).hexdigest()


def new_code() -> str:
    return f"{secrets.randbelow(10 ** 6):06d}"


def destination(user: User, channel: str) -> str | None:
    return user.email if channel == "email" else user.phone


def available_channels(user: User, purpose: str) -> list[str]:
    """Where a code can be sent for this user right now. At login SMS needs a *verified* phone; email is always allowed
    (the password was already proven, and the code then proves the mailbox)."""
    out = ["email"]
    if user.phone and (purpose == "signup" or user.phone_verified):
        out.append("sms")
    return [c for c in out if notify.can_deliver(c)]


def _recent_sends(db: Session, dest: str) -> int:
    since = _now() - timedelta(hours=1)
    n, extra = db.execute(select(func.count(AuthChallenge.id), func.coalesce(func.sum(AuthChallenge.resends), 0))
                          .where(AuthChallenge.destination == dest, AuthChallenge.created_at > since)).one()
    return int(n) + int(extra)


def _check_cap(db: Session, dest: str) -> None:
    if _recent_sends(db, dest) >= config.OTP_DEST_HOURLY_CAP:
        raise AuthError(429, "Too many codes were requested for this address. Please try again in an hour.", 3600)


def _send(ch: AuthChallenge, code: str) -> str:
    try:
        return notify.send_code(ch.channel, ch.destination, code)
    except notify.NotConfigured as e:
        raise AuthError(503, str(e))
    except notify.DeliveryError as e:
        log.error("could not deliver a code (%s): %s", ch.channel, e)
        raise AuthError(502, "We couldn't send your code. Please check the address and try again.")


def issue(db: Session, user: User, purpose: str, channel: str) -> tuple[AuthChallenge, str, str]:
    """Create a challenge and send its code. Returns (challenge, code, how_it_was_sent)."""
    dest = destination(user, channel)
    if not notify.can_deliver(channel):  # a server-side setup problem, not the user's mistake
        raise AuthError(503, "Verification messages aren't set up on this server yet (see SMTP_*/TWILIO_* in .env).")
    if not dest or channel not in available_channels(user, purpose):
        raise AuthError(400, "That way of receiving a code isn't available for this account.")
    _check_cap(db, dest)
    code = new_code()
    ch = AuthChallenge(id=secrets.token_urlsafe(24), user_id=user.id, purpose=purpose, channel=channel, destination=dest,
                       code_hash="", expires_at=_now() + timedelta(seconds=config.OTP_TTL), last_sent_at=_now())
    ch.code_hash = _hash(ch.id, code)
    db.add(ch)
    db.commit()
    try:
        via = _send(ch, code)
    except AuthError:
        ch.consumed = True  # nothing was delivered: don't leave a live challenge behind
        db.commit()
        raise
    return ch, code, via


def describe(ch: AuthChallenge, user: User, via: str, code: str) -> dict:
    d = {"step": "verify", "challenge_id": ch.id, "purpose": ch.purpose, "channel": ch.channel,
         "sent_to": contacts.mask(ch.channel, ch.destination), "expires_in": config.OTP_TTL,
         "resend_in": config.OTP_RESEND_COOLDOWN, "channels": available_channels(user, ch.purpose)}
    if via == "dev":  # only when delivery was merely simulated (AUTH_DEV_MODE with no provider); never with a real provider
        d["dev_code"] = code
    return d


def _live(db: Session, challenge_id: str) -> AuthChallenge:
    ch = db.get(AuthChallenge, challenge_id or "")
    if not ch or ch.consumed:
        raise AuthError(400, "This verification has ended. Please start again.")
    return ch


def verify(db: Session, challenge_id: str, code: str) -> User:
    """Check a code. On success the challenge is consumed and the contact marked verified; returns the user."""
    ch = _live(db, challenge_id)
    if _aware(ch.expires_at) < _now():
        ch.consumed = True
        db.commit()
        raise AuthError(410, "That code has expired. Request a new one.")
    if ch.attempts >= config.OTP_MAX_ATTEMPTS:
        ch.consumed = True
        db.commit()
        raise AuthError(429, "Too many incorrect attempts. Please start again.")
    ch.attempts += 1
    ok = hmac.compare_digest(_hash(ch.id, (code or "").strip()), ch.code_hash)
    if not ok:
        left = config.OTP_MAX_ATTEMPTS - ch.attempts
        if left <= 0:
            ch.consumed = True
        db.commit()
        raise AuthError(400, f"Incorrect code. {left} attempt{'s' if left != 1 else ''} left." if left > 0
                        else "Too many incorrect attempts. Please start again.")
    ch.consumed = True
    user = db.get(User, ch.user_id)
    if ch.channel == "email":
        user.email_verified = True
    else:
        user.phone_verified = True
    db.commit()
    return user


def resend(db: Session, challenge_id: str, channel: str | None) -> tuple[AuthChallenge, User, str, str]:
    ch = _live(db, challenge_id)
    user = db.get(User, ch.user_id)
    if _aware(ch.created_at) < _now() - timedelta(hours=1):
        ch.consumed = True
        db.commit()
        raise AuthError(410, "This verification has expired. Please start again.")
    wait = config.OTP_RESEND_COOLDOWN - (_now() - _aware(ch.last_sent_at)).total_seconds()
    if wait > 0:
        raise AuthError(429, f"Please wait {int(wait) + 1}s before requesting another code.", int(wait) + 1)
    if ch.resends >= config.OTP_MAX_RESENDS:
        raise AuthError(429, "You've requested too many codes. Please start again.")
    if channel and channel != ch.channel:  # switch between email and SMS
        dest = destination(user, channel)
        if not dest or channel not in available_channels(user, ch.purpose):
            raise AuthError(400, "That way of receiving a code isn't available for this account.")
        ch.channel, ch.destination = channel, dest
    _check_cap(db, ch.destination)
    code = new_code()
    ch.code_hash, ch.resends, ch.attempts = _hash(ch.id, code), ch.resends + 1, 0
    ch.expires_at, ch.last_sent_at = _now() + timedelta(seconds=config.OTP_TTL), _now()
    db.commit()
    via = _send(ch, code)
    return ch, user, code, via
