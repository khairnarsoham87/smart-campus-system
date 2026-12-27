@echo off
REM The administrator forgot the password: this opens a small window for a new one.
cd /d "%~dp0"
if not exist venv\Scripts\pythonw.exe (
    echo Start Smart Campus once with START.bat, then try again.
    pause
    exit /b 1
)
start "" venv\Scripts\pythonw.exe tools\new_password.py
