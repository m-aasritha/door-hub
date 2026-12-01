@echo off
cd /d "%~dp0"
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
pip install -q -r requirements.txt
if "%SIM_SPEED%"=="" set SIM_SPEED=5
uvicorn app.main:app --host 127.0.0.1 --port 8000
