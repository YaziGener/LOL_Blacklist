@echo off
rem ==== LOL Blacklist Assistant : one-click launch (silent, no console) ====
rem Double-click to start; the browser opens automatically and it stays in the tray.
rem Running it again when already open just re-opens the console (no second instance).
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" goto novenv
start "" ".venv\Scripts\pythonw.exe" "main.py"
exit /b 0
:novenv
echo [ERROR] Python venv not found: .venv\Scripts\pythonw.exe
echo Run these once:
echo     py -m venv .venv
echo     .venv\Scripts\pip install -r requirements.txt
pause
exit /b 1
