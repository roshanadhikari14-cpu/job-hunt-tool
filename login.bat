@echo off
REM Double-click to log in to LinkedIn and Naukri for the auto-apply tool.
cd /d "%~dp0"
echo A Chrome window will open. Log in to LinkedIn and Naukri there,
echo then close that Chrome window to save the login.
".venv\Scripts\python.exe" main.py --login
echo.
echo Login saved. You can close this window.
pause
