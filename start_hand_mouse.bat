@echo off
setlocal
cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"
set "VENV_PYW=.venv\Scripts\pythonw.exe"

if not exist "%VENV_PY%" (
    echo Checking for Python 3.11...
    py -3.11 -c "import sys" >nul 2>&1
    if errorlevel 1 (
        echo Python 3.11 was not found. Install it with: py install 3.11
        echo Then run this file again.
        pause
        exit /b 1
    )
    echo Creating the AirMouse virtual environment...
    py -3.11 -m venv .venv
    if errorlevel 1 (
        echo Could not create the virtual environment.
        pause
        exit /b 1
    )
)

"%VENV_PY%" -c "import mediapipe, cv2, pyautogui, PIL, pyportui, webview" >nul 2>&1
if errorlevel 1 (
    echo Installing required packages into the AirMouse environment...
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Package installation failed. Check your internet connection and try again.
        pause
        exit /b 1
    )
)

echo Starting AirMouse...
start "" "%VENV_PYW%" "airmouse_app.py"
if errorlevel 1 (
    echo AirMouse could not start.
    pause
    exit /b 1
)

endlocal
