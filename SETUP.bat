@echo off
REM Only needed once on a new computer. START.bat calls it by itself. Needs internet (about 300 MB), takes 5 to 20 minutes.
setlocal
cd /d "%~dp0"
if not exist requirements.txt goto zip
if not exist models\yolov8s.pt goto models
if not exist models\face_recognition_sface_2021dec.onnx goto models

if exist venv\Scripts\python.exe (
    venv\Scripts\python.exe -c "" >nul 2>&1 && goto install
)
call :find
if defined PY goto make
echo Smart Campus needs Python 3.12. It was not found on this computer.
where winget >nul 2>&1 || goto python
choice /C YN /M "Install Python 3.12 now (free, from python.org)"
if errorlevel 2 goto python
winget install -e --id Python.Python.3.12 --scope user
call :find
if not defined PY goto python

:make
%PY% -c "import os, sys; p = os.getcwd(); sys.exit(len(p) > 110 or not p.isascii())" || goto place
echo Preparing Smart Campus with: %PY%
%PY% -m venv --clear venv || goto fail

:install
echo started> venv\setup_unfinished
echo.
echo Downloading the libraries. This takes 5 to 20 minutes, only the first time. Leave this window open.
echo.
venv\Scripts\python.exe -m pip install --disable-pip-version-check --retries 10 --timeout 60 -r requirements.txt || goto fail
echo Checking the installation ...
venv\Scripts\python.exe -c "import cv2, flask, waitress, psutil, requests, imageio_ffmpeg, torch, ultralytics" || goto broken
del venv\setup_unfinished
echo.
echo Setup is finished. Start the system with START.bat
exit /b 0

:find
set PY=
for %%V in (3.12 3.13 3.14) do if not defined PY py -%%V -c "import sys; sys.exit(sys.maxsize < 2**32)" >nul 2>&1 && set "PY=py -%%V"
if defined PY exit /b 0
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY exit /b 0
python -c "import sys; sys.exit(sys.maxsize < 2**32 or not (3, 12) <= sys.version_info[:2] <= (3, 14))" >nul 2>&1 && set "PY=python"
exit /b 0

:zip
echo.
echo This window was opened inside the ZIP file. Close it, right-click the ZIP file, choose "Extract All",
echo open the new folder and double-click START.bat there.
goto stop

:models
echo.
echo The AI models are missing in the folder "models". Download the whole project again as a ZIP file.
goto stop

:python
echo.
echo Install Python 3.12 (64-bit) from this page, then double-click START.bat again:
echo    https://www.python.org/downloads/release/python-31210/
echo In the installer tick "Add python.exe to PATH".
goto stop

:place
echo.
echo The name of this folder is too long, or has letters that are not English:
echo    %cd%
echo Move the folder to C:\SmartCampus and double-click START.bat there.
goto stop

:broken
echo.
echo The libraries are there but do not start. If the text above speaks of a DLL, install this file from Microsoft
echo and double-click START.bat again:   https://aka.ms/vs/17/release/vc_redist.x64.exe
goto stop

:fail
echo.
echo Setup did not finish. Check the internet connection and double-click START.bat again. It goes on where it stopped.

:stop
echo.
pause
exit /b 1
