@echo off
rem Double-click: opens InternPilot in your browser. The first start installs what it needs.
title InternPilot
cd /d "%~dp0"
rem .venv\installed is a copy of pyproject.toml: a changed one means new packages are needed.
fc /b pyproject.toml ".venv\installed" >nul 2>nul && goto run
echo Installing what InternPilot needs. This takes a few minutes.
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv 2>nul || python -m venv .venv
if not exist ".venv\Scripts\python.exe" goto nopython
".venv\Scripts\python.exe" -m pip install --quiet -e .
if errorlevel 1 goto failed
copy /y pyproject.toml ".venv\installed" >nul
:run
".venv\Scripts\python.exe" -m outreach.dashboard --open
if errorlevel 1 pause
exit /b
:nopython
echo Python was not found. Install Python 3.11 or newer from python.org and tick "Add to PATH".
pause
exit /b 1
:failed
if exist ".venv\installed" echo The update did not install (no internet?). Starting with what is there. & goto run
echo The install did not work. Read the message above, then try again.
pause
exit /b 1
