@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv || goto failure
)
".venv\Scripts\python.exe" -c "import aiogram, cryptography, dotenv" 2>nul
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failure
)
if not exist ".env" if not defined BOT_TOKEN (
  ".venv\Scripts\python.exe" configure.py || goto failure
)
".venv\Scripts\python.exe" -m santa
:failure
pause
