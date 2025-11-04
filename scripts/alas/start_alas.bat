@echo off
REM AzurLaneAutoScript Bot Startup Script
REM This script starts the Azur Lane bot with proper virtual environment setup

set BOT_NAME=alas
set BOT_DIR=azur-lane-bot
set VENV_DIR=

echo Starting %BOT_NAME% bot...

REM Get the directory where this script is located
set SCRIPT_DIR=%~dp0
REM Navigate to the parent directory (game-bots-orchestration)
for %%i in ("%SCRIPT_DIR%\..\..\..") do set PARENT_DIR=%%~fi
REM Debug: Print the constructed path
echo Debug: Script directory: %SCRIPT_DIR%
echo Debug: Parent directory: %PARENT_DIR%
echo Debug: Bot directory path: %PARENT_DIR%\%BOT_DIR%
REM Navigate to the bot directory
cd /d "%PARENT_DIR%\%BOT_DIR%" 2>nul || (
    echo Error: Cannot find bot directory %BOT_DIR%
    pause
    exit /b 1
)

echo Working directory: %cd%

REM Check for virtual environment (check both venv and .venv)
if exist "venv" (
    set VENV_DIR=venv
    echo Found virtual environment at: venv
) else if exist ".venv" (
    set VENV_DIR=.venv
    echo Found virtual environment at: .venv
) else (
    set VENV_DIR=
    echo Warning: No virtual environment found (checked venv and .venv)
    echo Using system Python
)

REM Activate virtual environment if found
if not "%VENV_DIR%"=="" (
    echo Activating virtual environment...
    call "%VENV_DIR%\Scripts\activate.bat" || (
        echo Error: Failed to activate virtual environment
        pause
        exit /b 1
    )
    echo Virtual environment activated
)

REM Check if gui.py exists
if not exist "gui.py" (
    echo Error: gui.py not found in %cd%
    pause
    exit /b 1
)

echo Starting %BOT_NAME% bot with gui.py...
python ./gui.py

REM Keep the script running to show any output
echo %BOT_NAME% bot has stopped.
pause 