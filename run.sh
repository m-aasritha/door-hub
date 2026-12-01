#!/usr/bin/env bash
# One-command local run: creates a venv, installs deps, starts http://localhost:8000
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
SIM_SPEED="${SIM_SPEED:-5}" exec uvicorn app.main:app --host 127.0.0.1 --port 8000
