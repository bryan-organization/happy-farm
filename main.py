#!/usr/bin/env python3
"""
Happy Farm - Game Bot Orchestration System
Main application that monitors and controls game bots
"""

import time
import datetime
import logging
import sys
import signal
import subprocess
import os
import traceback
from functools import cached_property
from typing import List
from dotenv import load_dotenv

from constants import MONITORING_INTERVAL_SECONDS, LOG_FILE, LOG_LEVEL
from database import DatabaseManager
from service.bot_http_service import get_bot_service
from type.type import BotConfig
from service.bot_servive import checkBotApiEnabled, restore_custom_changes_and_restart
from service.maa_bot_housekeep_service import housekeep_maa_bot

# Load environment variables from .env file
load_dotenv()

class HappyFarm:

    default_config: BotConfig = None
    configs: List[BotConfig] = None
    bot_http_service = None
    bot_housekeep_log = None
    ma_bd2_path = os.getenv('MAA_BD2_PATH')
    ma_hbr_path = os.getenv('MAA_HBR_PATH')

    def __init__(self):
        self.running = True
        self.monitoring_interval = MONITORING_INTERVAL_SECONDS
        self.config_reload_interval = 300  # 5 minutes in seconds
        self.last_config_reload_time = time.time()
        self.bot_status_dict = {}  # Dictionary to track bot status
        self.setup_logging()
        self.setup_signal_handlers()
        self.setup_database()
        self.load_configs()
        self.load_bot_housekeep_log()
        self.bot_http_service = get_bot_service()
        self.initialize_bot_status_dict()
        # Log current configurations
        self.logger.info(f"Loaded {len(self.configs)} bot configurations")
        for config in self.configs:
            self.logger.info(f"  - {config['config_name']}: {config['app_name']} (Port: {config['port']})")

    def load_configs(self):
        """Load configurations from database"""
        self.default_config = self.db.get_default_config()
        self.configs = self.db.get_all_configs()
        self.last_config_reload_time = time.time()
    
    def load_bot_housekeep_log(self):
        """Load bot housekeep log from database"""
        self.bot_housekeep_log = self.db.get_bot_housekeep_log()
        if self.bot_housekeep_log:
            self.logger.info(f"Loaded bot housekeep log: {self.bot_housekeep_log}")
        else:
            self.logger.warning("No bot housekeep log found in database")
    
    def initialize_bot_status_dict(self):
        """Initialize the bot status dictionary with all configured bots"""
        for config in self.configs:
            config_name = config['config_name']
            self.bot_status_dict[config_name] = {
                'status': 'off'  # Default status is off
            }
        self.logger.info(f"Initialized bot status dictionary for {len(self.bot_status_dict)} bots")
    
    def update_bot_status(self, config_name, status):
        """Update the status of a bot in the status dictionary"""
        if config_name in self.bot_status_dict:
            old_status = self.bot_status_dict[config_name]['status']
            self.bot_status_dict[config_name]['status'] = status
            self.logger.info(f"Bot status updated: {config_name} {old_status} -> {status}")
        else:
            # Add new bot if not exists
            self.bot_status_dict[config_name] = {'status': status}
            self.logger.info(f"Added new bot to status dict: {config_name} -> {status}")
    
    def get_bot_status_from_dict(self, config_name):
        """Get the status of a bot from the status dictionary"""
        if config_name in self.bot_status_dict:
            return self.bot_status_dict[config_name]['status']
        return 'unknown'
    
    def log_all_bot_status(self):
        """Log the current status of all bots"""
        self.logger.info("Current bot status dictionary:")
        for config_name, status_info in self.bot_status_dict.items():
            self.logger.info(f"  {config_name}: {status_info['status']}")
        
    def reload_configs_if_needed(self):
        """Reload configs from database if 5 minutes have passed"""
        current_time = time.time()
        if current_time - self.last_config_reload_time >= self.config_reload_interval:
            self.logger.info("Reloading bot configurations from database...")
            old_config_count = len(self.configs) if self.configs else 0
            self.load_configs()
            
            # Log any new or changed configurations
            for config in self.configs:
                self.logger.debug(f"  - {config['config_name']}: {config['app_name']} (Port: {config['port']})")

    @cached_property
    def is_default_app_running(self):
        return self.is_bot_running(self.default_config)
    
    def is_bot_running(self, config: BotConfig) -> bool:
        status = self.bot_http_service.get_bot_status(port=config['port'], config_name=config['config_name'])
        return status['is_running']
    
    def is_bot_crashed(self, config: BotConfig) -> bool:
        status = self.bot_http_service.get_bot_status(port=config['port'], config_name=config['config_name'])
        return status['state_description'] == 'crashed'
    
    def is_bot_waiting_to_run(self, config: BotConfig) -> bool:
        status = self.bot_http_service.get_bot_tasks(port=config['port'], config_name=config['config_name'])
        return status['tasks']['pending']['count'] > 0 or status['tasks']['running']['count'] > 0

    def wait_bot_tasks_done(self, config: BotConfig) -> bool:
        while 1:
            if self.is_bot_waiting_to_run(config):
                self.logger.info(f"    {config['config_name']} is running, waiting for it to finish...")
                time.sleep(60)
            else:
                self.logger.info(f"    {config['config_name']} is not running or have pending tasks, stopping...")
                break
        return True

    def stop_bot_gracefully(self, config: BotConfig, execute_after_script: bool = True):
        self.wait_bot_tasks_done(config)
        self.bot_http_service.stop_bot(port=config['port'], config_name=config['config_name'])
        
        # Execute after_bot_end script if enabled and status is not already 'off'
        current_status = self.get_bot_status_from_dict(config['config_name'])
        if execute_after_script and config['after_bot_end_script'] and current_status != 'off':
            self.execute_script(config, 'after_bot_end')
            
        # Update status dictionary
        self.update_bot_status(config['config_name'], 'off')

    def force_stop_bot(self, config: BotConfig):
        self.bot_http_service.stop_bot(port=config['port'], config_name=config['config_name'])
        
        # Execute after_bot_end script if enabled and status is not already 'off'
        current_status = self.get_bot_status_from_dict(config['config_name'])
        if config['after_bot_end_script'] and current_status != 'off':
            self.execute_script(config, 'after_bot_end')
            
        # Update status dictionary
        self.update_bot_status(config['config_name'], 'off')

    def force_start_bot(self, config: BotConfig):
        self.bot_http_service.start_bot(port=config['port'], config_name=config['config_name'])
        # Update status dictionary
        self.update_bot_status(config['config_name'], 'on')

    def stop_bot_gracefully_and_start_another_bot(self, config: BotConfig, another_config: BotConfig):
        # Stop the current bot without executing after script yet
        self.wait_bot_tasks_done(config)
        self.bot_http_service.stop_bot(port=config['port'], config_name=config['config_name'])
        
        # Execute after_bot_end script if enabled and status is not already 'off'
        current_status = self.get_bot_status_from_dict(config['config_name'])
        if config['after_bot_end_script'] and current_status != 'off':
            self.execute_script(config, 'after_bot_end')
            
        # Update status dictionary for stopped bot
        self.update_bot_status(config['config_name'], 'off')
        
        # Execute before_bot_start script if enabled for the bot we're starting and status is not already 'on'
        another_current_status = self.get_bot_status_from_dict(another_config['config_name'])
        if another_config['before_bot_start_script'] and another_current_status != 'on':
            self.execute_script(another_config, 'before_bot_start')
            
        self.bot_http_service.start_bot(port=another_config['port'], config_name=another_config['config_name'])
        # Update status dictionary for started bot
        self.update_bot_status(another_config['config_name'], 'on')

    def ensure_bot_running(self, config: BotConfig):
        if not self.is_bot_running(config):
            # Execute before_bot_start script if enabled and status is not already 'on'
            current_status = self.get_bot_status_from_dict(config['config_name'])
            if config['before_bot_start_script'] and current_status != 'on':
                self.execute_script(config, 'before_bot_start')
                
            self.bot_http_service.start_bot(port=config['port'], config_name=config['config_name'])
            # Update status dictionary
            self.update_bot_status(config['config_name'], 'on')

    def execute_script(self, config: BotConfig, script_type: str) -> bool:
        """Execute a script for the given config and script type (before_bot_start or after_bot_end)"""
        try:
            script_filename = f"{script_type}.bat"
            script_path = os.path.join(os.getcwd(), "scripts", config['config_name'], script_filename)
            
            # Check if script exists
            if not os.path.exists(script_path):
                self.logger.debug(f"Script not found: {script_path}")
                return False
            
            self.logger.info(f"Executing {script_type} script for {config['config_name']}: {script_path}")
            
            # Execute the script
            if os.name == 'nt':  # Windows
                result = subprocess.run(
                    [script_path], 
                    shell=True, 
                    capture_output=True, 
                    text=True, 
                    timeout=300  # 5 minute timeout
                )
            else:  # Unix-like systems
                # For Unix systems, try .sh extension
                unix_script_path = script_path.replace('.bat', '.sh')
                if os.path.exists(unix_script_path):
                    result = subprocess.run(
                        ['bash', unix_script_path], 
                        capture_output=True, 
                        text=True, 
                        timeout=300
                    )
                else:
                    self.logger.debug(f"Unix script not found: {unix_script_path}")
                    return False
            
            if result.returncode == 0:
                self.logger.info(f"Script {script_type} executed successfully for {config['config_name']}")
                if result.stdout:
                    self.logger.debug(f"Script output: {result.stdout}")
                return True
            else:
                self.logger.error(f"Script {script_type} failed for {config['config_name']} with return code {result.returncode}")
                if result.stderr:
                    self.logger.error(f"Script error: {result.stderr}")
                return False
                
        except subprocess.TimeoutExpired:
            self.logger.error(f"Script {script_type} for {config['config_name']} timed out")
            return False
        except Exception as e:
            self.logger.error(f"Error executing {script_type} script for {config['config_name']}: {e}")
            return False

    def setup_logging(self):
        """Setup logging configuration"""
        logging.basicConfig(
            level=getattr(logging, LOG_LEVEL),
            format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            handlers=[
                logging.StreamHandler(sys.stdout),
                logging.FileHandler(LOG_FILE)
            ]
        )
        self.logger = logging.getLogger('HappyFarm')
        
    def setup_database(self):
        """Setup database and initialize with default configurations"""
        try:
            self.db = DatabaseManager()
            self.db.insert_default_configs()
            self.logger.info("Database initialized successfully")
                
        except Exception as e:
            self.logger.error(f"Failed to initialize database: {e}")
            raise
        
    def setup_signal_handlers(self):
        """Setup signal handlers for graceful shutdown"""
        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)
        
    def signal_handler(self, signum, frame):
        """Handle shutdown signals"""
        self.logger.info(f"Received signal {signum}, initiating graceful shutdown...")
        self.running = False
        raise KeyboardInterrupt

    def ensure_bots_up(self):
        for config in self.configs:
            if config['api_support'] and not self.bot_http_service.is_bot_reachable(config['port']):
                self.logger.info(f"    Bot {config['config_name']} is not reachable, starting it")
                try:
                    script_path = os.path.join("scripts", config['config_name'], f"start_{config['config_name']}.bat")
                    if os.path.exists(script_path):
                        self.logger.info(f"    Executing {script_path} in a new command window")
                        # Use start command to open in new window, or use CREATE_NEW_CONSOLE flag
                        if os.name == 'nt':  # Windows
                            # Method 1: Use start command to open in new window
                            subprocess.Popen(['start', 'cmd', '/k', script_path], 
                                           shell=True,
                                           cwd=os.getcwd())
                            self.logger.info(f"    Started bot {config['config_name']} in new command window")
                        else:  # Unix-like systems
                            # For Unix systems, try to open in new terminal
                            unix_script_path = os.path.join("scripts", config['config_name'], f"start_{config['config_name']}.sh")
                            subprocess.Popen(['gnome-terminal', '--', 'bash', unix_script_path],
                                           cwd=os.getcwd())
                            self.logger.info(f"    Started bot {config['config_name']} in new terminal")
                    else:
                        self.logger.error(f"    Script not found: {script_path}")
                except Exception as e:
                    self.logger.error(f"    Error starting bot {config['config_name']}: {e}")
            else:
                self.logger.info(f"    Bot {config['config_name']} is reachable")
        
    def monitor_bots(self):
        bots_within_schedule = []
        """Monitor bot status - placeholder for actual implementation"""
        current_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.logger.info(f"[{current_time}] Happy Farm is monitoring game bots...")
        # Log current bot status
        self.log_all_bot_status()
        if checkBotApiEnabled(self.default_config):
            self.logger.info(f"    Default app API is enabled")
        else:
            self.logger.info(f"    Default app API is disabled, restore custom changes and restart it")
            restore_custom_changes_and_restart(self.default_config)        
        is_default_app_crashed = self.is_bot_crashed(self.default_config)
        is_default_app_running = self.is_bot_running(self.default_config)
        if is_default_app_crashed:
            self.logger.info(f"    Default app is crashed, tell user")
            # TODO: tell user
            return

        # Get all bot configurations from database
        try:
            for config in self.configs:
                self.logger.info(f"  Checking {config['config_name']} ({config['app_name']}) on port {config['port']}")
                port = config['port']
                config_name = config['config_name']

                # Check if this is not a default app and if it's within scheduled time
                if not config['default_app']:
                    is_within_schedule = self.is_within_scheduled_time(config)
                    if is_within_schedule:
                        bots_within_schedule.append(config)
                    if config['api_support']:
                        is_bot_running = self.is_bot_running(config)
                        is_bot_waiting_to_run = self.is_bot_waiting_to_run(config)
                        is_bot_crashed = self.is_bot_crashed(config)
                        schedule_status = "ACTIVE" if is_within_schedule else "INACTIVE"
                        self.logger.info(f"    Schedule status: {schedule_status}")
                        self.logger.info(f"    Bot is_bot_running: {is_bot_running}")
                        self.logger.info(f"    Bot is_bot_waiting_to_run: {is_bot_waiting_to_run}")
                        self.logger.info(f"    Bot is_within_schedule: {is_within_schedule}")
                        self.logger.info(f"    Bot is_bot_crashed: {is_bot_crashed}")

                        # if is_bot_crashed:
                        #     self.logger.info(f"    {config['config_name']} is crashed, will not start it")
                        #     continue

                        if is_within_schedule:
                            if is_default_app_running:
                                self.logger.info(f"    Default app is running, force stop it")
                                self.force_stop_bot(self.default_config)
                                break                            
                            if is_bot_crashed:
                                self.logger.info(f"    {config['config_name']} is crashed, switch back to default bot")
                                self.force_start_bot(self.default_config)
                                break
                            elif is_bot_running:
                                # because we assume all pending tasks is done and we can switch back to default bot
                                self.logger.info(f"    {config['config_name']} is already running, switch back to default bot after tasks done")
                                self.stop_bot_gracefully_and_start_another_bot(config, self.default_config)
                                break
                            elif is_bot_waiting_to_run:
                                self.logger.info(f"    {config['config_name']} is not running and waiting to run, stop default and start {config['config_name']}...")
                                if is_default_app_crashed:
                                    self.force_start_bot(config)
                                else:
                                    self.stop_bot_gracefully_and_start_another_bot(self.default_config, config)
                            else:
                                self.logger.info(f"    {config['config_name']} is not running and not waiting to run. Do nothing.")
                                continue
                        else:
                            self.logger.info(f"    {config['config_name']} is outside scheduled time")
                    else:
                        status = self.get_bot_status_from_dict(config['config_name'])
                        if is_within_schedule:
                            self.logger.info(f"    {config['config_name']} is within scheduled time, start it")
                            if is_default_app_running:
                                self.logger.info(f"    Default app is running, stop it")
                                # self.stop_bot_gracefully(self.default_config)
                                self.force_stop_bot(self.default_config)
                            # Update status dictionary
                            if config['before_bot_start_script'] and status != 'on':
                                self.execute_script(config, 'before_bot_start')
                            self.update_bot_status(config['config_name'], 'on')
                        else:
                            self.logger.info(f"    {config['config_name']} is outside scheduled time, do nothing")
                            if status == 'on':
                                self.logger.info(f"    {config['config_name']} time is up and status is on, run after bot end script and mark as off.")
                                self.execute_script(config, 'after_bot_end')
                                self.update_bot_status(config['config_name'], 'off')

                else:
                    self.logger.info(f"    {config['config_name']} is default app, skip checking")

            if len(bots_within_schedule) == 0:
                if not is_default_app_running and not is_default_app_crashed:
                    self.logger.info(f"    No bots are within schedule, default app is not running and not crashed, start default bot")
                    self.ensure_bot_running(self.default_config)
                else:
                    self.logger.info(f"    No bots are within schedule, default app is running or crashed, do nothing")

        except Exception as e:
            self.logger.error(f"Error monitoring bots: {e}")
            
    def is_within_scheduled_time(self, config: BotConfig) -> bool:
        """Check if current time is within the bot's scheduled running time"""
        try:
            # Get current time
            now = datetime.datetime.now()
            current_time = now.time()
            
            # Parse daily start time
            start_time_str = config['daily_start_time']
            
            # Skip if start time is not in proper format (like "HH:ii" placeholder)
            if ':' not in start_time_str or start_time_str == "HH:ii":
                self.logger.debug(f"    Invalid start time format: {start_time_str}")
                return False
                
            # Parse start time (format: "HH:MM")
            start_hour, start_minute = map(int, start_time_str.split(':'))
            start_time = datetime.time(start_hour, start_minute)
            
            # Calculate end time by adding duration
            duration_minutes = int(config['bot_execute_duration'])
            start_datetime = datetime.datetime.combine(now.date(), start_time)
            end_datetime = start_datetime + datetime.timedelta(minutes=duration_minutes)
            end_time = end_datetime.time()
            
            # Handle case where end time goes past midnight
            if end_datetime.date() > now.date():
                # End time is next day - check if current time is after start time
                result = current_time >= start_time
                if result:
                    self.logger.debug(f"    Time check: {current_time} >= {start_time} (extends to next day)")
                return result
            else:
                # Normal case - both start and end are same day
                result = start_time <= current_time <= end_time
                if result:
                    self.logger.debug(f"    Time check: {start_time} <= {current_time} <= {end_time}")
                return result
                
        except (ValueError, KeyError) as e:
            self.logger.error(f"    Error parsing schedule for {config['config_name']}: {e}")
            return False

    def housekeep_maa_bot(self):
        """Perform housekeeping on MAA bot folders if needed"""
        # Skip if no housekeep log exists
        if not self.bot_housekeep_log:
            self.logger.warning("No bot housekeep log found, skipping housekeep")
            return
        
        try:
            # Get today's date
            today = datetime.datetime.now().date()
            
            # Parse the housekeep_date from database
            housekeep_date_str = self.bot_housekeep_log.get('housekeep_date', '0000-00-00')
            
            # Skip if housekeep_date is invalid
            if housekeep_date_str == '0000-00-00':
                self.logger.info("Housekeep date is not set, running housekeep...")
                housekeep_date = datetime.date(2000, 1, 1)  # Use a date in the past
            else:
                # Parse the date (format: YYYY-MM-DD)
                housekeep_date = datetime.datetime.strptime(housekeep_date_str, '%Y-%m-%d').date()
            
            # Check if housekeep_date is equal to or after today
            if housekeep_date >= today:
                self.logger.debug(f"Housekeep already done today (last run: {housekeep_date}), skipping")
                return
            
            self.logger.info(f"Running MAA bot housekeep (last run: {housekeep_date})...")
            
            # Run housekeep for both MAA paths
            results = []
            
            if self.ma_bd2_path:
                self.logger.info(f"Housekeeping MAA BD2 path: {self.ma_bd2_path}")
                try:
                    result = housekeep_maa_bot(self.ma_bd2_path)
                    results.append(result)
                except Exception as e:
                    self.logger.error(f"Error housekeeping BD2: {e}")
                    results.append(False)
            else:
                self.logger.warning("MAA_BD2_PATH not set, skipping BD2 housekeep")
            
            if self.ma_hbr_path:
                self.logger.info(f"Housekeeping MAA HBR path: {self.ma_hbr_path}")
                try:
                    result = housekeep_maa_bot(self.ma_hbr_path)
                    results.append(result)
                except Exception as e:
                    self.logger.error(f"Error housekeeping HBR: {e}")
                    results.append(False)
            else:
                self.logger.warning("MAA_HBR_PATH not set, skipping HBR housekeep")
            
            # Check if all results are True
            if not all(results):
                raise RuntimeError("Not all housekeep operations completed successfully")
            
            # Update the housekeep_date to today and save to database
            today_str = today.strftime('%Y-%m-%d')
            if self.db.update_bot_housekeep_log(today_str):
                self.bot_housekeep_log['housekeep_date'] = today_str
                self.logger.info(f"Housekeep completed successfully. Updated housekeep_date to {today_str}")
            else:
                self.logger.error("Failed to update housekeep_date in database")
                
        except Exception as e:
            self.logger.error(f"Error during MAA bot housekeep: {e}")
            # Don't raise here to prevent disrupting the main loop
        

    def run(self):
        """Main application loop"""
        self.logger.info("Happy Farm started - Game Bot Orchestration System")
        self.logger.info(f"Monitoring interval: {self.monitoring_interval} seconds")
        self.logger.info(f"Config reload interval: {self.config_reload_interval} seconds")
        self.logger.info("Monitoring azur-lane-bot and blue-archive-bot...")
    
        self.ensure_bots_up()

        try:
            while self.running:
                # Check if we need to reload configs from database
                self.reload_configs_if_needed()
                self.housekeep_maa_bot()
                self.monitor_bots()

                # Sleep for configured interval
                # for _ in range(self.monitoring_interval):
                #     if not self.running:
                #         break
                time.sleep(self.monitoring_interval)
                    
        except KeyboardInterrupt:
            self.logger.info("Keyboard interrupt received")
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}")
        finally:
            self.logger.info("Happy Farm shutting down...")
            # log traceback
            self.logger.error(traceback.format_exc())


def main():
    """Main entry point"""
    happy_farm = HappyFarm()
    happy_farm.run()


if __name__ == "__main__":
    main() 