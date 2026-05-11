"""
MAA Bot Housekeep Service
Helper functions for cleaning up MAA bot files
"""

import os
import time
import zipfile
from pathlib import Path
from datetime import datetime, timedelta
from collections import defaultdict
import logging

# Constants
DAYS_TO_KEEP = 7

logger = logging.getLogger('MAABotHousekeep')


def housekeep_logs(log_dir: str) -> bool:
    """
    Remove log files older than DAYS_TO_KEEP from the log directory.
    Log files are expected to be named YYYY-MM-DD.log.
    """
    log_path = Path(log_dir)
    if not log_path.exists():
        logger.debug(f"Log directory does not exist: {log_dir}")
        return True

    now = datetime.now()
    today_start = datetime(now.year, now.month, now.day)
    cutoff_date = today_start - timedelta(days=DAYS_TO_KEEP)

    total_removed = 0
    for file_path in log_path.iterdir():
        if not file_path.is_file() or file_path.suffix.lower() != '.log':
            continue
        try:
            log_date = datetime.strptime(file_path.stem, '%Y-%m-%d')
        except ValueError:
            logger.warning(f"Log file with non-standard name: {file_path.name}, skipping")
            continue
        if log_date < cutoff_date:
            try:
                file_path.unlink()
                total_removed += 1
                logger.info(f"Removed old log file: {file_path.name}")
            except Exception as e:
                logger.error(f"Error removing log file {file_path}: {e}")

    logger.info(f"Log housekeep completed: removed {total_removed} old log file(s)")
    return True


def housekeep_maa_bot(folder_path: str) -> bool:
    """
    Clean up old files from MAA bot folders with date-based archiving.
    
    Process:
    - Day 1 (today): Files are kept as-is
    - Days 2-7: Files are zipped by date (format: YYYY-MM-DD.zip)
    - After 7 days: Zip files are removed
    
    Operates on:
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
    
    # Get current time and calculate date boundaries
    now = datetime.now()
    today_start = datetime(now.year, now.month, now.day)
    yesterday_start = today_start - timedelta(days=1)
    cutoff_date = today_start - timedelta(days=DAYS_TO_KEEP)
    
    # Clean up files in both folders
    folders_to_clean = [screenshot_path, vision_path]
    total_files_zipped = 0
    total_files_removed = 0
    total_zips_created = 0
    total_zips_removed = 0
    
    for folder in folders_to_clean:
        logger.info(f"Processing folder: {folder}")
        
        # Group files by their creation date
        files_by_date = defaultdict(list)
        zip_files_to_check = []
        
        # Iterate through all files in the folder
        for file_path in folder.iterdir():
            if not file_path.is_file():
                continue
                
            try:
                # Separate zip files from regular files
                if file_path.suffix.lower() == '.zip':
                    zip_files_to_check.append(file_path)
                else:
                    # Get file creation time and convert to date
                    file_creation_time = datetime.fromtimestamp(file_path.stat().st_ctime)
                    file_date = datetime(file_creation_time.year, file_creation_time.month, file_creation_time.day)
                    files_by_date[file_date].append(file_path)
            except Exception as e:
                logger.error(f"Error processing file {file_path}: {e}")
        
        # Process files by date
        for file_date, files in files_by_date.items():
            # Skip today's files (keep them as-is)
            if file_date >= today_start:
                logger.debug(f"Keeping {len(files)} file(s) from today: {file_date.strftime('%Y-%m-%d')}")
                continue
            
            # Zip files from days 2-7
            elif file_date >= cutoff_date:
                zip_filename = f"{file_date.strftime('%Y-%m-%d')}.zip"
                zip_path = folder / zip_filename
                
                # Check if zip already exists for this date
                if zip_path.exists():
                    logger.debug(f"Zip already exists for {file_date.strftime('%Y-%m-%d')}, skipping zipping")
                    # Remove original files since they're already zipped
                    for file_path in files:
                        try:
                            file_path.unlink()
                            total_files_removed += 1
                            logger.debug(f"Removed already-zipped file: {file_path.name}")
                        except Exception as e:
                            logger.error(f"Error removing file {file_path}: {e}")
                else:
                    # Create zip file for this date
                    try:
                        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                            for file_path in files:
                                try:
                                    zipf.write(file_path, file_path.name)
                                    logger.debug(f"Added to zip: {file_path.name}")
                                except Exception as e:
                                    logger.error(f"Error adding file to zip {file_path}: {e}")
                        
                        logger.info(f"Created zip: {zip_filename} with {len(files)} file(s)")
                        total_zips_created += 1
                        
                        # Remove original files after successful zipping
                        for file_path in files:
                            try:
                                file_path.unlink()
                                total_files_zipped += 1
                                logger.debug(f"Removed original file after zipping: {file_path.name}")
                            except Exception as e:
                                logger.error(f"Error removing file {file_path}: {e}")
                    except Exception as e:
                        logger.error(f"Error creating zip file {zip_path}: {e}")
            
            # Files older than 7 days (should have been zipped already, but handle if any exist)
            else:
                logger.warning(f"Found unzipped files older than {DAYS_TO_KEEP} days from {file_date.strftime('%Y-%m-%d')}")
                for file_path in files:
                    try:
                        file_path.unlink()
                        total_files_removed += 1
                        logger.debug(f"Removed old unzipped file: {file_path.name}")
                    except Exception as e:
                        logger.error(f"Error removing file {file_path}: {e}")
        
        # Remove zip files older than DAYS_TO_KEEP
        for zip_path in zip_files_to_check:
            try:
                # Extract date from zip filename (format: YYYY-MM-DD.zip)
                zip_date_str = zip_path.stem  # Get filename without extension
                try:
                    zip_date = datetime.strptime(zip_date_str, '%Y-%m-%d')
                except ValueError:
                    logger.warning(f"Zip file with non-standard name format: {zip_path.name}, checking by file time")
                    # Fall back to file creation time if filename doesn't match format
                    zip_creation_time = datetime.fromtimestamp(zip_path.stat().st_ctime)
                    zip_date = datetime(zip_creation_time.year, zip_creation_time.month, zip_creation_time.day)
                
                # Remove if older than cutoff date
                if zip_date < cutoff_date:
                    zip_path.unlink()
                    total_zips_removed += 1
                    logger.info(f"Removed old zip file: {zip_path.name}")
            except Exception as e:
                logger.error(f"Error processing zip file {zip_path}: {e}")
    
    logger.info(f"Housekeep completed:")
    logger.info(f"  - Created {total_zips_created} zip file(s)")
    logger.info(f"  - Zipped and removed {total_files_zipped} file(s)")
    logger.info(f"  - Removed {total_files_removed} old file(s)")
    logger.info(f"  - Removed {total_zips_removed} old zip file(s)")
    return True

