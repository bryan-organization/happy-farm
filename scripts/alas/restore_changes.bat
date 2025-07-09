@echo off
echo ========================================
echo   Custom Changes Restoration Script
echo ========================================
echo.

REM Check if Python is available
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo Error: Python is not installed or not in PATH
    echo Please install Python and try again.
    pause
    exit /b 1
)

REM Run the restoration script
echo Running restoration script...
python restore_custom_changes.py

echo.
echo Press any key to exit...
pause >nul 