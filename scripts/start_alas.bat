@echo off
REM AzurLaneAutoScript Bot Startup Script
REM This script starts the Azur Lane bot with proper virtual environment setup

set BOT_NAME=alas
set BOT_DIR=AzurLaneAutoScript
set VENV_DIR=venv

echo Starting %BOT_NAME% bot...

REM Get the directory where this script is located
set SCRIPT_DIR=%~dp0
REM Navigate to the parent directory (game-bots-orchestration)
for %%i in ("%SCRIPT_DIR%\..") do set PARENT_DIR=%%~fi
REM Navigate to the bot directory
cd /d "%PARENT_DIR%\%BOT_DIR%" 2>nul || (
    echo Error: Cannot find bot directory %BOT_DIR%
    pause
    exit /b 1
)

echo Working directory: %cd%

REM Check if virtual environment exists
if exist "%VENV_DIR%" (
    echo Activating virtual environment...
    call "%VENV_DIR%\Scripts\activate.bat" || (
        echo Error: Failed to activate virtual environment
        pause
        exit /b 1
    )
    echo Virtual environment activated
) else (
    echo Warning: Virtual environment not found at %VENV_DIR%
    echo Using system Python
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