"""Delivering one-time codes: email over SMTP, SMS through Twilio. Both are synchronous (they run inside the threadpool
that serves the auth endpoints). With neither configured, AUTH_DEV_MODE=1 logs the code instead; otherwise sending fails
with NotConfigured so a misconfigured server can never silently skip the second factor."""
import logging
import smtplib
import ssl
from email.message import EmailMessage

import httpx

from . import config

log = logging.getLogger("door-hub")


class DeliveryError(Exception):
    pass


class NotConfigured(DeliveryError):
    pass


def email_configured() -> bool:
    return bool(config.SMTP_HOST and config.SMTP_FROM)


def sms_configured() -> bool:
    return bool(config.TWILIO_ACCOUNT_SID and config.TWILIO_AUTH_TOKEN and (config.TWILIO_FROM or config.TWILIO_MESSAGING_SERVICE_SID))


def can_deliver(channel: str) -> bool:
    return (email_configured() if channel == "email" else sms_configured()) or config.AUTH_DEV_MODE


def _body(code: str) -> str:
    return (f"{code} is your Door Hub verification code. It expires in {max(1, config.OTP_TTL // 60)} minutes. "
            "Never share this code with anyone — Door Hub will never ask for it.")


def _send_email(to: str, code: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = "Your Door Hub verification code"
    msg["From"] = config.SMTP_FROM
    msg["To"] = to
    msg.set_content(f"Hello,\n\n{_body(code)}\n\nIf you didn't try to sign in or sign up, you can ignore this email.\n\n— Door Hub")
    try:
        if config.SMTP_SECURITY == "ssl":
            smtp = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=15, context=ssl.create_default_context())
        else:
            smtp = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
        with smtp:
            if config.SMTP_SECURITY == "starttls":
                smtp.starttls(context=ssl.create_default_context())
            if config.SMTP_USER:
                smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        raise DeliveryError(f"email delivery failed: {type(e).__name__}")


def _send_sms(to: str, code: str) -> None:
    data = {"To": to, "Body": _body(code)}
    if config.TWILIO_MESSAGING_SERVICE_SID:
        data["MessagingServiceSid"] = config.TWILIO_MESSAGING_SERVICE_SID
    else:
        data["From"] = config.TWILIO_FROM
    try:
        with httpx.Client(timeout=10) as c:
            r = c.post(f"https://api.twilio.com/2010-04-01/Accounts/{config.TWILIO_ACCOUNT_SID}/Messages.json",
                       data=data, auth=(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN))
    except httpx.HTTPError as e:
        raise DeliveryError(f"SMS delivery failed: {type(e).__name__}")
    if r.status_code not in (200, 201):
        raise DeliveryError(f"SMS provider rejected the message (HTTP {r.status_code})")


def send_code(channel: str, destination: str, code: str) -> str:
    """Send `code`; returns how it went out: "email" | "sms" | "dev"."""
    if channel == "email" and email_configured():
        _send_email(destination, code)
        return "email"
    if channel == "sms" and sms_configured():
        _send_sms(destination, code)
        return "sms"
    if config.AUTH_DEV_MODE:
        log.warning("[AUTH_DEV_MODE] verification code for %s %s is %s", channel, destination, code)
        return "dev"
    raise NotConfigured("Verification messages aren't set up on this server yet (see SMTP_*/TWILIO_* in .env).")
