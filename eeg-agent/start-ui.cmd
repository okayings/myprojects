@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Python environment .venv was not found. See README.md for setup instructions.
  pause
  exit /b 1
)
echo EEGAgent workbench - http://127.0.0.1:8876/
.venv\Scripts\python.exe -m eeg_memory.web_ui --port 8876
if errorlevel 1 pause
