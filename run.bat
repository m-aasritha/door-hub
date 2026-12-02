@echo off
cd /d "%~dp0"
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
pip install -q -r requirements.txt
REM AUTH_DEV_MODE=1: with no SMTP/Twilio configured, verification codes are shown in the login dialog and the server window,
REM so you can try sign-up/login on localhost. Never set it on a public deployment.
if "%AUTH_DEV_MODE%"=="" set AUTH_DEV_MODE=1
if "%SIM_SPEED%"=="" set SIM_SPEED=5
uvicorn app.main:app --host 127.0.0.1 --port 8000
