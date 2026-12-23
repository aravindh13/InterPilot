@echo off
rem Double-click: opens InternPilot in your browser. The first start installs what it needs.
title InternPilot
cd /d "%~dp0"
if exist ".venv\installed" goto run
echo First start: installing. This takes a few minutes.
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv 2>nul || python -m venv .venv
if not exist ".venv\Scripts\python.exe" goto nopython
".venv\Scripts\python.exe" -m pip install --quiet -e .
if errorlevel 1 goto failed
echo ok> ".venv\installed"
:run
".venv\Scripts\python.exe" -m outreach.dashboard --open
if errorlevel 1 pause
exit /b
:nopython
echo Python was not found. Install Python 3.11 or newer from python.org and tick "Add to PATH".
pause
exit /b 1
:failed
echo The install did not work. Read the message above, then try again.
pause
exit /b 1
