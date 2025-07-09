#!/bin/bash

# AzurLaneAutoScript Bot Startup Script
# This script starts the Azur Lane bot with proper virtual environment setup

BOT_NAME="alas"
BOT_DIR="AzurLaneAutoScript"
VENV_DIR="venv"

echo "Starting $BOT_NAME bot..."

# Get the directory where this script is located
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Navigate to the parent directory (game-bots-orchestration)
PARENT_DIR="$(dirname "$SCRIPT_DIR")"
# Navigate to the bot directory
cd "$PARENT_DIR/$BOT_DIR" || {
    echo "Error: Cannot find bot directory $BOT_DIR"
    exit 1
}

echo "Working directory: $(pwd)"

# Check if virtual environment exists
if [ -d "$VENV_DIR" ]; then
    echo "Activating virtual environment..."
    source "$VENV_DIR/bin/activate" || {
        echo "Error: Failed to activate virtual environment"
        exit 1
    }
    echo "Virtual environment activated: $(which python)"
else
    echo "Warning: Virtual environment not found at $VENV_DIR"
    echo "Using system Python: $(which python)"
fi

# Check if gui.py exists
if [ ! -f "gui.py" ]; then
    echo "Error: gui.py not found in $(pwd)"
    exit 1
fi

echo "Starting $BOT_NAME bot with gui.py..."
python ./gui.py

# Keep the script running to show any output
echo "$BOT_NAME bot has stopped."
read -p "Press Enter to exit..." 