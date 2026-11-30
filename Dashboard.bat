@echo off
rem Starts the dashboard on this PC (http://127.0.0.1:5050) and opens it in the browser.
rem Keep this window open while you use the dashboard; close it to stop. Run setup.bat once first.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Run setup.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" tools\serve_dashboard.py
