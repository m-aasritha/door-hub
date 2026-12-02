#!/usr/bin/env bash
# One-command local run: creates a venv, installs deps, starts http://localhost:8000
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
# AUTH_DEV_MODE=1: with no SMTP/Twilio configured, verification codes are shown in the login dialog and the server log so you can
# try sign-up/login on localhost. It only applies to a server bound to 127.0.0.1 here; never set it on a public deployment.
export AUTH_DEV_MODE="${AUTH_DEV_MODE:-1}"
SIM_SPEED="${SIM_SPEED:-5}" exec uvicorn app.main:app --host 127.0.0.1 --port 8000
