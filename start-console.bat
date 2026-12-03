@echo off
setlocal
cd /d "%~dp0"
set "PY=backend\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "manage\console_server.py" --open %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
  echo.
  echo Console startup failed with exit code %EXIT_CODE%.
  pause
)
exit /b %EXIT_CODE%
