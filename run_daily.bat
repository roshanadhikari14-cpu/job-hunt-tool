@echo off
REM Called by Windows Task Scheduler (8 AM, hourly re-checks, sign-in / unlock).
cd /d "%~dp0"
if not exist logs mkdir logs
REM Quick check first: only load the bot when today's run is actually due.
".venv\Scripts\python.exe" daily_guard.py || exit /b 0
".venv\Scripts\python.exe" main.py --daily >> logs\scheduler.log 2>&1
