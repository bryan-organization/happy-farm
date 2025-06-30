@echo off
REM Happy Farm Bot Startup Script
REM This script runs main.py with the virtual environment

echo Starting Happy Farm bot...

REM Get the directory where this script is located (should be happy-farm root)
set SCRIPT_DIR=%~dp0
cd /d "%SCRIPT_DIR%"

echo Working directory: %cd%

REM Activate virtual environment (.venv)
echo Activating virtual environment...
call ".venv\Scripts\activate.bat" || (
    echo Error: Failed to activate virtual environment
    pause
    exit /b 1
)
echo Virtual environment activated

REM Check if main.py exists
if not exist "main.py" (
    echo Error: main.py not found in %cd%
    pause
    exit /b 1
)

echo Starting Happy Farm bot with main.py...
python main.py

REM Keep the script running to show any output
echo Happy Farm bot has stopped.
pause 