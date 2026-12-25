@echo off
REM Double-click to fetch the latest openings and contacts now (does NOT apply), then open the dashboard.
cd /d "%~dp0"
echo Fetching latest jobs from LinkedIn and Naukri... a Chrome window will open, please don't close it.
".venv\Scripts\python.exe" main.py --scan
".venv\Scripts\python.exe" dashboard.py
