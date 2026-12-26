@echo off
setlocal
cd /d "%~dp0"
if not exist ".local\venv-collector\Scripts\python.exe" (
    py -3.12 -m venv .local\venv-collector || goto failed
)
".local\venv-collector\Scripts\python.exe" -m pip install -r collector\requirements.txt pyinstaller || goto failed
".local\venv-collector\Scripts\python.exe" tools\build_collector.py || goto failed
explorer "%CD%\dist"
exit /b 0
:failed
echo Build failed. Check Python 3.12 and the messages above.
pause
exit /b 1
