"""
Bot Service - Utility functions for bot operations
"""

import requests
import logging
import subprocess
import os
import time
from typing import TYPE_CHECKING

from constants import BOT_API_HOST

if TYPE_CHECKING:
    from type.type import BotConfig


logger = logging.getLogger('BotService')


def checkBotApiEnabled(config: 'BotConfig') -> bool:
    """
    Check if bot API is enabled and reachable
    
    Args:
        config: Bot configuration
        
    Returns:
        True if API is enabled and reachable (HTTP 200), False otherwise
    """
    # Check if API support is enabled in config
    if not config['api_support']:
        logger.debug(f"Bot {config['config_name']} has API support disabled")
        return False
    
    # Make a simple API call to check if bot is reachable
    try:
        port = config['port']
        url = f"http://{BOT_API_HOST}:{port}/api/bot/status"
        
        logger.debug(f"Checking bot API at {url}")
        response = requests.get(url, timeout=5)
        
        # Return True only if status code is 200
        is_enabled = response.status_code == 200
        
        if is_enabled:
            logger.info(f"Bot {config['config_name']} API is enabled and reachable (HTTP {response.status_code})")
        else:
            logger.warning(f"Bot {config['config_name']} API returned HTTP {response.status_code}")
            
        return is_enabled
        
    except requests.exceptions.ConnectionError:
        logger.warning(f"Bot {config['config_name']} API connection failed - bot may be offline")
        return False
    except requests.exceptions.Timeout:
        logger.warning(f"Bot {config['config_name']} API request timeout")
        return False
    except Exception as e:
        logger.error(f"Unexpected error checking bot {config['config_name']} API: {e}")
        return False


def restore_custom_changes_and_restart(config: 'BotConfig') -> bool:
    """
    Restore custom changes and restart the bot
    
    This function executes the following steps in order:
    1. Stop the bot using stop_{config_name}.bat
    2. Restore custom changes using restore_custom_changes.py
    3. Start the bot using start_{config_name}.bat
    
    Args:
        config: Bot configuration
        
    Returns:
        True if all steps completed successfully, False otherwise
    """
    config_name = config['config_name']
    logger.info(f"Starting restore and restart process for {config_name}")
    
    # Get the scripts directory for this bot
    scripts_dir = os.path.join(os.getcwd(), "scripts", config_name)
    
    if not os.path.exists(scripts_dir):
        logger.error(f"Scripts directory not found: {scripts_dir}")
        return False
    
    logger.info(f"Scripts directory: {scripts_dir}")
    
    try:
        # Step 1: Stop the bot
        stop_script = os.path.join(scripts_dir, f"stop_{config_name}.bat")
        if os.path.exists(stop_script):
            logger.info(f"Step 1: Stopping bot using {stop_script}")
            logger.info(f"Sleep before run script")
            time.sleep(2*60)
            result = subprocess.run(
                [stop_script],
                shell=True,
                capture_output=True,
                text=True,
                timeout=120  # 2 minute timeout
            )
            
            if result.returncode != 0:
                logger.warning(f"Stop script returned code {result.returncode}")
                if result.stderr:
                    logger.warning(f"Stop script stderr: {result.stderr}")
            else:
                logger.info(f"Bot stopped successfully")
                if result.stdout:
                    logger.debug(f"Stop script output: {result.stdout}")
        else:
            logger.warning(f"Stop script not found: {stop_script}, skipping stop step")
        
        # Step 2: Restore custom changes
        restore_script = os.path.join(scripts_dir, "restore_custom_changes.py")
        if os.path.exists(restore_script):
            logger.info(f"Step 2: Restoring custom changes using {restore_script}")
            
            # Set environment to handle Unicode properly
            env = os.environ.copy()
            env['PYTHONIOENCODING'] = 'utf-8'
            
            result = subprocess.run(
                ["python", restore_script],
                capture_output=True,
                text=True,
                timeout=300,  # 5 minute timeout
                cwd=scripts_dir,  # Run in the scripts directory
                env=env,  # Use modified environment with UTF-8 encoding
                encoding='utf-8',  # Explicitly set encoding for subprocess
                errors='replace'  # Replace encoding errors instead of failing
            )
            
            if result.returncode != 0:
                logger.error(f"Restore script failed with code {result.returncode}")
                if result.stderr:
                    logger.error(f"Restore script stderr: {result.stderr}")
                return False
            else:
                logger.info(f"Custom changes restored successfully")
                if result.stdout:
                    logger.debug(f"Restore script output: {result.stdout}")
        else:
            logger.warning(f"Restore script not found: {restore_script}, skipping restore step")
        
        # Step 3: Start the bot
        start_script = os.path.join(scripts_dir, f"start_{config_name}.bat")
        if os.path.exists(start_script):
            logger.info(f"Step 3: Starting bot using {start_script}")
            
            # Start the bot in a new window (non-blocking)
            if os.name == 'nt':  # Windows
                subprocess.Popen(
                    ['start', 'cmd', '/k', start_script],
                    shell=True,
                    cwd=os.getcwd()
                )
                logger.info(f"Bot started in new command window")
            else:  # Unix-like systems
                unix_start_script = os.path.join(scripts_dir, f"start_{config_name}.sh")
                if os.path.exists(unix_start_script):
                    subprocess.Popen(
                        ['gnome-terminal', '--', 'bash', unix_start_script],
                        cwd=os.getcwd()
                    )
                    logger.info(f"Bot started in new terminal")
                else:
                    logger.error(f"Unix start script not found: {unix_start_script}")
                    return False
        else:
            logger.error(f"Start script not found: {start_script}")
            return False
        
        logger.info(f"Restore and restart process completed successfully for {config_name}")
        logger.info("sleep after restart")
        time.sleep(1*60)
        return True
        
    except subprocess.TimeoutExpired as e:
        logger.error(f"Script execution timed out for {config_name}: {e}")
        return False
    except Exception as e:
        logger.error(f"Error during restore and restart process for {config_name}: {e}")
        return False

