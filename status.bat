@echo off
rem Shows today's email numbers. No AI, no tokens.
cd /d "%~dp0"
".venv\Scripts\python.exe" status.py
echo.
pause
