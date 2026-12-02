# Sign-up, login and the optional two-step code

**Default:** `POST /api/auth/signup` and `POST /api/auth/login` validate email-or-phone + password and return the session token immediately. Nothing to configure.

**Optional two-step mode (`AUTH_REQUIRE_2FA=1`):** both flows become password **then** a one-time code sent to the user's email or phone, and a session token is issued only
after the code is accepted. The rest of this page describes that mode.

```
Sign-up   POST /api/auth/signup  {name, email, phone?, password, channel: email|sms}  → {step:"verify", challenge_id, channel, sent_to:"r***@x.co"…}
          POST /api/auth/verify  {challenge_id, code}                                  → {token, user}            (contact marked verified)
Login     POST /api/auth/login   {identifier: email|phone, password, channel?}         → {step:"verify", challenge_id, …}
          POST /api/auth/verify  {challenge_id, code}                                  → {token, user}
Resend    POST /api/auth/resend  {challenge_id, channel?}   (switch email ↔ SMS)        → a fresh challenge description
```
Phone numbers are normalised to E.164 (`98765 43210` → `+919876543210`, default country code `DEFAULT_COUNTRY_CODE=+91`).
A phone can be used to **log in** only once it has been verified (by an SMS sign-up code or an SMS login code).

## Setting up delivery
| Channel | Variables | Notes |
|---|---|---|
| Email | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_SECURITY` (`starttls`/`ssl`/`none`) | Gmail: `smtp.gmail.com`, 587, an *app password* |
| SMS | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, and `TWILIO_FROM` *or* `TWILIO_MESSAGING_SERVICE_SID` | Twilio trial accounts can only text verified numbers; India SMS may need sender/DLT registration |
| Local try-out | `AUTH_DEV_MODE=1` (set by `run.sh` / `run.bat`) | codes appear in the dialog and the server log. Ignored for any channel that has a real provider, and **must never be enabled on a public server** |

With nothing configured and dev mode off, sign-up/login answer **503 "Verification messages aren't set up"** — the server never silently skips the second factor.

## Credentials-only mode (the default) and the account tool
* **Credentials-only** is what you get with no settings. Wrong passwords are rejected, five failures lock the account for 15 minutes, a phone number works as a login id,
  and an existing account can never be overwritten by a new sign-up. Sessions issued this way stop working if you later set `AUTH_REQUIRE_2FA=1`.
* **Check and repair an account** (run from the project folder, uses the same `.env`/database as the app):
  ```
  python -m tools.account list                      # all accounts and what is verified
  python -m tools.account check you@example.com     # asks for the password: CORRECT / WRONG, plus what login will do on this server
  python -m tools.account verify you@example.com    # mark the email (and phone) verified
  python -m tools.account set-password you@example.com
  ```

## Security properties
* 6-digit code from `secrets`; only an HMAC (keyed with `SECRET_KEY`, bound to the challenge id) is stored; compared in constant time; single use.
* Expires after `OTP_TTL` (5 min); `OTP_MAX_ATTEMPTS` (5) wrong guesses burn it; resend cooldown 30 s, max 3 resends (each resets the attempts).
* Per-destination cap (8 codes/hour) against SMS pumping and mail bombing; per-IP limits on signup/login (20/min), verify (20/min), resend (10/min).
* Five wrong passwords lock that account for 15 minutes (a success clears the counter); unknown accounts answer exactly like wrong passwords and cost the same time.
* Session tokens carry `mfa: true`; tokens issued before this feature are rejected, so everyone signs in again through the new flow.
* Existing databases are upgraded in place (new `phone`, `email_verified`, `phone_verified` columns). Existing users verify their email by code at their next login.

## Known limits
* There is **no "forgot password"** flow yet.
* Signing up with an email and verifying only by SMS proves the phone, not the mailbox; the email shows as unverified until a code sent to it is used at a later login.
* Codes are rate limited in process memory (one server process); use Redis if you scale out.
