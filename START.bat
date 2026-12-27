@echo off
title Smart Campus
cd /d "%~dp0"
set PYTHONUTF8=1
set OPENCV_LOG_LEVEL=SILENT
set READY=yes
if exist venv\setup_unfinished set READY=
venv\Scripts\python.exe -c "" >nul 2>&1 || set READY=
if not defined READY call "%~dp0SETUP.bat"
if errorlevel 1 if not defined READY exit /b 1
venv\Scripts\python.exe start.py
if not errorlevel 1 exit
echo.
echo Smart Campus has stopped. If there is an error above, take a photo of it.
pause
