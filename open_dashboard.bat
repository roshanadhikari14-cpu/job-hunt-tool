@echo off
REM Double-click to open the jobs dashboard (starts the local dashboard server if needed).
cd /d "%~dp0"
if not exist logs mkdir logs
start "" ".venv\Scripts\pythonw.exe" server.py --open
