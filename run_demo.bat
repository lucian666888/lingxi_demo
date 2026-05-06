@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Creating venv...
  py -3 -m venv .venv 2>nul
  if errorlevel 1 python -m venv .venv
  "%~dp0.venv\Scripts\python.exe" -m pip install -U pip
  "%~dp0.venv\Scripts\pip.exe" install -r "%~dp0requirements.txt"
)
echo Starting server at http://127.0.0.1:8765
"%~dp0.venv\Scripts\python.exe" "%~dp0run.py"
