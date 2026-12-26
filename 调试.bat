@echo off
rem ==== LOL Blacklist Assistant : debug launch (keeps console for logs) ====
rem Use this when something fails and you need to read the error text.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto novenv
".venv\Scripts\python.exe" "main.py"
echo.
echo [assistant exited] press any key to close
pause >nul
exit /b 0
:novenv
echo [ERROR] Python venv not found: .venv\Scripts\python.exe
echo Run these once:
echo     py -m venv .venv
echo     .venv\Scripts\pip install -r requirements.txt
pause
exit /b 1
