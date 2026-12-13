@echo off
setlocal
set "SCRIPT=%~dp0IronGod-Update.ps1"
if not exist "%SCRIPT%" (
    echo ERROR: IronGod-Update.ps1 must be next to this BAT file.
    pause
    exit /b 2
)
where powershell.exe >nul 2>nul
if errorlevel 1 (
    echo ERROR: Windows PowerShell was not found.
    pause
    exit /b 2
)
title Iron God - Verified GitHub Release Updater
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%"
set "RESULT=%ERRORLEVEL%"
echo.
if not "%RESULT%"=="0" (
    echo Update was REFUSED or failed. The running/installed Iron God release was not intentionally bypassed.
    echo Read the error above. Do not click Take the Wheel until readiness is verified.
) else (
    echo Verified release update finished. Click your EXISTING Take the Wheel icon when you choose to resume.
)
echo.
pause
exit /b %RESULT%
