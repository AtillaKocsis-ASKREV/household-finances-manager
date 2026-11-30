@echo off
rem One-time setup for Household Finances Manager: makes a private Python environment in .venv,
rem installs Beancount, Fava and openpyxl into it, and builds the dashboard from the demo family's books.
cd /d "%~dp0"
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY (
  echo Python was not found. Install Python 3.11 or newer from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" during the install. Then run setup.bat again.
  pause
  exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" || (
  echo Python 3.11 or newer is needed. Install it from https://www.python.org/downloads/ and run setup.bat again.
  pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe (
  echo Making the Python environment in .venv ...
  %PY% -m venv .venv || (echo Could not make .venv & pause & exit /b 1)
)
echo Installing Beancount, Fava and openpyxl ...
.venv\Scripts\python -m pip install --quiet --upgrade pip
.venv\Scripts\python -m pip install --quiet -r requirements.txt || (echo The install failed; see the messages above. & pause & exit /b 1)
echo Building the dashboard ...
.venv\Scripts\python tools\simplefin_import.py
.venv\Scripts\python tools\build_dashboard.py || (pause & exit /b 1)
echo.
echo Done. Double-click Dashboard.bat to open the dashboard.
pause
