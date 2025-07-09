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
from functools import cached_property

from constants import MONITORING_INTERVAL_SECONDS, LOG_FILE, LOG_LEVEL
from database import DatabaseManager
from service.bot_http_service import get_bot_service

class HappyFarm:

    default_config = None
    configs = None
    bot_http_service = None

    def __init__(self):
        self.running = True
        self.monitoring_interval = MONITORING_INTERVAL_SECONDS
        self.config_reload_interval = 300  # 5 minutes in seconds
        self.last_config_reload_time = time.time()
        self.setup_logging()
        self.setup_signal_handlers()
        self.setup_database()
        self.load_configs()
        self.bot_http_service = get_bot_service()
        # Log current configurations
        self.logger.info(f"Loaded {len(self.configs)} bot configurations")
        for config in self.configs:
            self.logger.info(f"  - {config['config_name']}: {config['app_name']} (Port: {config['port']})")

    def load_configs(self):
        """Load configurations from database"""
        self.default_config = self.db.get_default_config()
        self.configs = self.db.get_all_configs()
        self.last_config_reload_time = time.time()
        
    def reload_configs_if_needed(self):
        """Reload configs from database if 5 minutes have passed"""
        current_time = time.time()
        if current_time - self.last_config_reload_time >= self.config_reload_interval:
            self.logger.info("Reloading bot configurations from database...")
            old_config_count = len(self.configs) if self.configs else 0
            self.load_configs()
            self.logger.info(f"Configurations reloaded: {old_config_count} -> {len(self.configs)} configs")
            
            # Log any new or changed configurations
            for config in self.configs:
                self.logger.debug(f"  - {config['config_name']}: {config['app_name']} (Port: {config['port']})")

    @cached_property
    def is_default_app_running(self):
        return self.is_bot_running(self.default_config)
    
    def is_bot_running(self, config):
        status = self.bot_http_service.get_bot_status(port=config['port'], config_name=config['config_name'])
        return status['is_running']
    
    def is_bot_crashed(self, config):
        status = self.bot_http_service.get_bot_status(port=config['port'], config_name=config['config_name'])
        return status['state_description'] == 'crashed'
    
    def is_bot_waiting_to_run(self, config):
        status = self.bot_http_service.get_bot_tasks(port=config['port'], config_name=config['config_name'])
        return status['tasks']['pending']['count'] > 0 or status['tasks']['running']['count'] > 0

    def wait_bot_tasks_done(self, config):
        while 1:
            if self.is_bot_waiting_to_run(config):
                self.logger.info(f"    {config['config_name']} is running, waiting for it to finish...")
                time.sleep(60)
            else:
                self.logger.info(f"    {config['config_name']} is not running or have pending tasks, stopping...")
                break
        return True

    def stop_bot_gracefully(self, config):
        self.wait_bot_tasks_done(config)
        self.bot_http_service.stop_bot(port=config['port'], config_name=config['config_name'])

    def stop_bot_gracefully_and_start_another_bot(self, config, another_config):
        self.stop_bot_gracefully(config)
        self.bot_http_service.start_bot(port=another_config['port'], config_name=another_config['config_name'])

    def ensure_bot_running(self, config):
        if not self.is_bot_running(config):
            self.bot_http_service.start_bot(port=config['port'], config_name=config['config_name'])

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
            if not self.bot_http_service.is_bot_reachable(config['port']):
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
                    if config['api_support']:
                        if is_within_schedule:
                            bots_within_schedule.append(config)

                        is_bot_running = self.is_bot_running(config)
                        is_bot_waiting_to_run = self.is_bot_waiting_to_run(config)
                        is_bot_crashed = self.is_bot_crashed(config)
                        schedule_status = "ACTIVE" if is_within_schedule else "INACTIVE"
                        self.logger.info(f"    Schedule status: {schedule_status}")
                        self.logger.info(f"    Bot is_bot_running: {is_bot_running}")
                        self.logger.info(f"    Bot is_bot_waiting_to_run: {is_bot_waiting_to_run}")
                        self.logger.info(f"    Bot is_within_schedule: {is_within_schedule}")
                        self.logger.info(f"    Bot is_bot_crashed: {is_bot_crashed}")

                        if is_bot_crashed:
                            self.logger.info(f"    {config['config_name']} is crashed, will not start it")
                            continue

                        if is_within_schedule:
                            if is_bot_running:
                                self.logger.info(f"    {config['config_name']} is already running, switch back to default bot after tasks done")
                                self.stop_bot_gracefully_and_start_another_bot(config, self.default_config)
                                break
                            elif is_bot_waiting_to_run:
                                self.logger.info(f"    {config['config_name']} is not running and waiting to run, stop default and start {config['config_name']}...")
                                self.stop_bot_gracefully_and_start_another_bot(self.default_config, config)
                            else:
                                self.logger.info(f"    {config['config_name']} is not running and not waiting to run. Do nothing.")
                                continue
                        else:
                            self.logger.info(f"    {config['config_name']} is outside scheduled time")
                    else:
                        if is_default_app_running and is_within_schedule:
                            self.logger.info(f"    config is in schedule and Default app is running, stop it")
                            self.stop_bot_gracefully(self.default_config)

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
            
    def is_within_scheduled_time(self, config):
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


def main():
    """Main entry point"""
    happy_farm = HappyFarm()
    happy_farm.run()


if __name__ == "__main__":
    main() 