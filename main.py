#!/usr/bin/env python3
"""
Happy Farm - Game Bot Orchestration System
Main application entry point
"""

import os
import time
import logging
import sys
import signal
from datetime import datetime

from constants import MONITORING_INTERVAL_SECONDS, LOG_DIR, LOG_LEVEL
from data.database import DatabaseManager
from data.bot_http_service import get_bot_service
from service import BotOrchestrationService


class Application:

    def __init__(self):
        self.running = True
        self.monitoring_interval = MONITORING_INTERVAL_SECONDS
        self.setup_logging()
        self.setup_signal_handlers()

        # Wire dependencies
        db = DatabaseManager()
        db.insert_default_configs()
        self.logger.info("Database initialized successfully")

        bot_http = get_bot_service()
        self.orchestration = BotOrchestrationService(db, bot_http)

    def setup_logging(self):
        os.makedirs(LOG_DIR, exist_ok=True)
        log_file = os.path.join(LOG_DIR, datetime.now().strftime('%Y-%m-%d') + '.log')
        logging.basicConfig(
            level=getattr(logging, LOG_LEVEL),
            format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            handlers=[
                logging.StreamHandler(sys.stdout),
                logging.FileHandler(log_file)
            ]
        )
        self.logger = logging.getLogger('HappyFarm')

    def setup_signal_handlers(self):
        """Setup signal handlers for graceful shutdown"""
        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)

    def signal_handler(self, signum, frame):
        """Handle shutdown signals"""
        self.logger.info(f"Received signal {signum}, initiating graceful shutdown...")
        self.running = False
        raise KeyboardInterrupt

    def run(self):
        """Main application loop"""
        self.logger.info("Happy Farm started - Game Bot Orchestration System")
        self.logger.info(f"Monitoring interval: {self.monitoring_interval} seconds")
        self.logger.info("Monitoring azur-lane-bot and blue-archive-bot...")

        self.orchestration.startup()

        try:
            while self.running:
                self.orchestration.tick()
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
    app = Application()
    app.run()


if __name__ == "__main__":
    main()
