@echo off
REM Starts the Jarvis Windows PC client. Start the server first (start_server.bat).
cd /d "%~dp0"
if not exist server\.venv\Scripts\python.exe (
  echo Python environment not found. Run setup first - see pc_client\README.md
  pause
  exit /b 1
)
server\.venv\Scripts\python.exe -m pc_client %*
pause
