@echo off
REM Starts the Saathi server. Keep this window open while using the phone app.
cd /d "%~dp0server"
if not exist .venv\Scripts\python.exe (
  echo Python environment not found. Run setup first - see README.md
  pause
  exit /b 1
)
.venv\Scripts\python.exe run_server.py
pause
