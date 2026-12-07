@echo off
setlocal EnableExtensions
chcp 65001 >nul
title Fludilka.su Server [2007 Edition]
cd /d "%~dp0"

set "PY=venv\Scripts\python.exe"

if not exist "%PY%" (
    echo [Fludilka] Virtual environment not found. Creating...
    python -m venv venv
    if errorlevel 1 goto :no_python
    "%PY%" -m pip install --upgrade pip
    "%PY%" -m pip install -r requirements.txt
    if errorlevel 1 goto :install_fail
)

if /i "%~1"=="start" goto :direct_start
if /i "%~1"=="menu" goto :menu
if not "%~1"=="" (
    "%PY%" app\dashboard.py %*
    goto :end
)

:menu
type logo.txt
echo.
"%PY%" app\dashboard.py
goto :end

:direct_start
type logo.txt
echo.
"%PY%" app\dashboard.py start
goto :end

:no_python
echo.
echo [Error] Python not found. Install Python 3.10+ and add it to PATH.
pause
exit /b 1

:install_fail
echo.
echo [Error] Could not install dependencies. Check internet and pip.
pause
exit /b 1

:end
pause
endlocal
