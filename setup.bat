@echo off
REM One-time install: creates a virtual environment, installs dependencies and your starter files.
cd /d "%~dp0"
python --version >nul 2>&1 || (echo Python is not installed. Install Python 3.11 or newer from python.org, tick "Add python.exe to PATH", then run this again. & pause & exit /b 1)
python -m venv .venv
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
".venv\Scripts\python.exe" -m playwright install chromium
if not exist resume mkdir resume
if not exist resumes mkdir resumes
if not exist logs mkdir logs
if not exist config.yaml copy config.example.yaml config.yaml >nul
if not exist about_me.md copy about_me.example.md about_me.md >nul
echo.
echo Setup done. Next (see SETUP_GUIDE.md):
echo   1. Put your resume in resume\resume.pdf
echo   2. Fill in config.yaml and about_me.md with YOUR details
echo   3. Double-click login.bat and log in to LinkedIn and Naukri
echo   4. Double-click open_dashboard.bat
pause
