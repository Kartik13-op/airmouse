@echo off
setlocal
cd /d "%~dp0"

echo Checking for Python 3.11...
py -3.11 --version >nul 2>&1
if errorlevel 1 (
    echo Python 3.11 was not found. Install it with: py install 3.11
    echo Then run this file again.
    pause
    exit /b 1
)

echo Installing the hand-mouse packages into Python 3.11...
py -3.11 -m pip install -r requirements.txt
if errorlevel 1 (
    echo Package installation failed. Check your internet connection and try again.
    pause
    exit /b 1
)

echo Starting hand mouse...
py -3.11 hand_mouse.py
if errorlevel 1 (
    echo Hand mouse exited with an error.
    pause
    exit /b 1
)


endlocal