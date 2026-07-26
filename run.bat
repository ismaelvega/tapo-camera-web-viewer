@echo off
REM Run the Tapo camera web viewer on Windows
REM Usage: run.bat
REM Or: set TAPO_PASSWORD=yourpass && run.bat

cd /d "%~dp0"

REM Defaults (set only if not already defined)
if "%TAPO_IP%"=="" set TAPO_IP=192.168.100.63
if "%TAPO_USER%"=="" set TAPO_USER=ismaelgrive
if "%TAPO_STREAM%"=="" set TAPO_STREAM=stream1
if "%PORT%"=="" set PORT=8080

REM Check password
if "%TAPO_PASSWORD%"=="" (
    echo TAPO_PASSWORD not set.
    echo Either:
    echo   set TAPO_PASSWORD=yourpass ^&^& run.bat
    echo   or edit this file to add: set TAPO_PASSWORD=yourpass
    exit /b 1
)

echo Starting Tapo Camera Viewer...
echo   Camera:  rtsp://%TAPO_USER%:***@%TAPO_IP%:554/%TAPO_STREAM%
echo   Viewer:  http://localhost:%PORT%
echo.

python server.py
