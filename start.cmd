@echo off
cd /d "%~dp0"
where pythonw.exe >nul 2>nul
if errorlevel 1 (
  echo Python with Tkinter is required. Please install Python 3.10 or later.
  pause
  exit /b 1
)
start "" pythonw.exe "%~dp0monitor.py"

