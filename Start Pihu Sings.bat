@echo off
title Pihu Sings
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up. This downloads about 1 GB and takes a few minutes...
  powershell -ExecutionPolicy Bypass -File "%~dp0setup.ps1" || (pause & exit /b 1)
)
echo Starting Pihu Sings... your browser will open. Keep this window open while singing.
set HF_HUB_DISABLE_SYMLINKS_WARNING=1
set HF_HUB_DISABLE_TELEMETRY=1
set HF_HUB_VERBOSITY=error
".venv\Scripts\python.exe" -m app.server
pause
