"""
MAA Bot Housekeep Service
Helper functions for cleaning up MAA bot files
"""

import os
import time
from pathlib import Path
from datetime import datetime, timedelta
import logging

# Constants
DAYS_TO_KEEP = 7

logger = logging.getLogger('MAABotHousekeep')


def housekeep_maa_bot(folder_path: str) -> bool:
    """
    Clean up old files from MAA bot folders.
    
    Removes files older than DAYS_TO_KEEP from:
    - install/debug/recording/screenshot
    - install/debug/vision
    
    Args:
        folder_path: The root path of the MAA bot installation
        
    Returns:
        True if cleanup was successful
        
    Raises:
        FileNotFoundError: If required folders don't exist
    """
    # Define the sub-paths to clean
    screenshot_path = Path(folder_path) / "install" / "debug" / "recording" / "screenshot"
    vision_path = Path(folder_path) / "install" / "debug" / "vision"
    
    # Check if both folders exist
    if not screenshot_path.exists():
        raise FileNotFoundError(f"Required folder does not exist: {screenshot_path}")
    
    if not vision_path.exists():
        raise FileNotFoundError(f"Required folder does not exist: {vision_path}")
    
    # Calculate the cutoff time (files older than this will be deleted)
    cutoff_time = datetime.now() - timedelta(days=DAYS_TO_KEEP)
    cutoff_timestamp = cutoff_time.timestamp()
    
    # Clean up files in both folders
    folders_to_clean = [screenshot_path, vision_path]
    total_files_removed = 0
    
    for folder in folders_to_clean:
        logger.info(f"Cleaning folder: {folder}")
        files_removed = 0
        
        # Iterate through all files in the folder
        for file_path in folder.iterdir():
            if file_path.is_file():
                try:
                    # Get file creation time
                    file_creation_time = file_path.stat().st_ctime
                    
                    # Check if file is older than cutoff time
                    if file_creation_time < cutoff_timestamp:
                        file_path.unlink()
                        files_removed += 1
                        logger.debug(f"Removed old file: {file_path}")
                except Exception as e:
                    logger.error(f"Error removing file {file_path}: {e}")
        
        logger.info(f"Removed {files_removed} file(s) from {folder}")
        total_files_removed += files_removed
    
    logger.info(f"Housekeep completed. Total files removed: {total_files_removed}")
    return True

