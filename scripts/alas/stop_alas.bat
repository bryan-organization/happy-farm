@echo off
REM AzurLaneAutoScript Bot Stop Script
REM This script stops the Azur Lane bot by killing the gui.py process listening on port 22267

set BOT_NAME=alas
set BOT_DIR=azur-lane-bot
set BOT_PORT=22267

echo Stopping %BOT_NAME% bot...

REM Get the directory where this script is located
set SCRIPT_DIR=%~dp0
REM Navigate to the parent directory (game-bots-orchestration)
for %%i in ("%SCRIPT_DIR%\..\..\..") do set PARENT_DIR=%%~fi

echo Debug: Script directory: %SCRIPT_DIR%
echo Debug: Parent directory: %PARENT_DIR%
echo Debug: Bot directory path: %PARENT_DIR%\%BOT_DIR%
echo Debug: Bot port: %BOT_PORT%

REM Navigate to the bot directory to verify it exists
cd /d "%PARENT_DIR%\%BOT_DIR%" 2>nul || (
    echo Warning: Cannot find bot directory %BOT_DIR%
    echo Will attempt to kill process on port %BOT_PORT% anyway...
)

echo Searching for process listening on port %BOT_PORT%...

REM Find the process ID listening on the specified port using netstat
REM Filter for LISTENING state and extract the last token (PID)
set PID=
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":%BOT_PORT%" ^| findstr "LISTENING"') do (
    set PID=%%a
)

REM If still not found, try without LISTENING filter (for compatibility)
if not defined PID (
    echo Debug: LISTENING filter found nothing, trying broader search...
    for /f "tokens=*" %%a in ('netstat -ano ^| findstr ":%BOT_PORT%"') do (
        echo Debug: Found line: %%a
        REM Extract the last token which should be the PID
        for %%b in (%%a) do set PID=%%b
    )
)

if not defined PID (
    echo No process found listening on port %BOT_PORT%
    echo %BOT_NAME% bot may not be running.
    echo.
    echo Done.
    pause
    exit /b 0
)

echo Found process ID %PID% listening on port %BOT_PORT%

REM Verify it's a python.exe process (optional verification)
for /f "tokens=1" %%p in ('tasklist /FI "PID eq %PID%" /NH') do (
    set PROCESS_NAME=%%p
)

echo Process name: %PROCESS_NAME%

REM Check if it's a python.exe process
echo Checking if process is python.exe...

REM Compare process name with python.exe (case insensitive)
echo %PROCESS_NAME% | findstr /i "python.exe" >nul

if %errorlevel% equ 0 (
    echo Verified: Process is python.exe on port %BOT_PORT%
    echo Terminating process ID %PID%...
    taskkill /PID %PID% /F
    
    if %errorlevel% equ 0 (
        echo %BOT_NAME% bot stopped successfully.
    ) else (
        echo Failed to terminate process.
    )
) else (
    echo Process on port %BOT_PORT% is not python.exe
    echo Process: %PROCESS_NAME% (PID: %PID%)
    echo Will not kill this process - it does not match python.exe
    echo %BOT_NAME% bot not found.
)

echo.
echo Done.

