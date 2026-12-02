"""Inspect and repair accounts in THIS machine's Door Hub database (same DATABASE_URL / .env as the app).

  python -m tools.account list
  python -m tools.account check <email|phone>         ask for the password and report whether it matches + what is verified
  python -m tools.account verify <email|phone>        mark the account's email (and phone) as verified
  python -m tools.account set-password <email|phone>  choose a new password

Run it from the project folder (where run.bat is). It talks to the database directly, so it is for the person who owns the server."""
import getpass
import sys

from sqlalchemy import select

from app import config, contacts, security
from app.db import SessionLocal, User, init_db


def find_user(db, ident: str) -> User | None:
    ident = (ident or "").strip()
    if "@" in ident:
        return db.scalar(select(User).where(User.email == ident.lower()))
    phone = contacts.normalize_phone(ident)
    return db.scalar(select(User).where(User.phone == phone)) if phone else None


def _flags(u: User) -> str:
    return f"email {'verified' if u.email_verified else 'NOT verified'}" + (
        f", phone {u.phone} {'verified' if u.phone_verified else 'NOT verified'}" if u.phone else ", no phone")


def main(argv=None, ask=getpass.getpass, out=print) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("list", "check", "verify", "set-password") or (argv[0] != "list" and len(argv) < 2):
        out(__doc__)
        return 2
    init_db()  # also upgrades an old database in place
    cmd = argv[0]
    with SessionLocal() as db:
        if cmd == "list":
            users = db.scalars(select(User).order_by(User.id)).all()
            for u in users:
                out(f"#{u.id}  {u.email}  {u.name}  |  {_flags(u)}")
            out(f"{len(users)} account(s).")
            return 0
        u = find_user(db, argv[1])
        if not u:
            out(f"No account found for '{argv[1]}'. Run `python -m tools.account list` to see the accounts, or sign up in the app.")
            return 1
        if cmd == "check":
            out(f"Account #{u.id}: {u.name} <{u.email}>  |  {_flags(u)}")
            ok = security.verify_password(ask("Password to test: "), u.password_hash)
            out("Password: CORRECT" if ok else "Password: WRONG (use `set-password` to choose a new one)")
            if config.AUTH_REQUIRE_2FA:
                out("Login on this server: password, then a 6-digit code" +
                    (" (shown on screen because AUTH_DEV_MODE=1)." if config.AUTH_DEV_MODE else " sent by email/SMS (needs SMTP_*/TWILIO_*, or AUTH_DEV_MODE=1 locally)."))
            else:
                out("Login on this server: credentials only (AUTH_REQUIRE_2FA=0), so a correct password logs you in.")
            return 0 if ok else 1
        if cmd == "verify":
            u.email_verified = True
            if u.phone:
                u.phone_verified = True
            db.commit()
            out(f"Marked verified: {_flags(u)}")
            return 0
        if cmd == "set-password":
            a, b = ask("New password: "), ask("Repeat it: ")
            if a != b or len(a) < 6:
                out("Passwords must match and be at least 6 characters. Nothing changed.")
                return 1
            u.password_hash = security.hash_password(a)
            db.commit()
            out("Password updated. You can log in with it now.")
            return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
