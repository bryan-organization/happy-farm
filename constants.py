"""
Happy Farm - Configuration Constants
All configuration values for the Happy Farm bot orchestration system
"""

import os

from dotenv import load_dotenv

load_dotenv()

# Bot API Configuration
BOT_API_HOST = os.getenv("BOT_API_HOST") or "localhost"  # Host where the bot APIs run

# Monitoring Configuration
MONITORING_INTERVAL_SECONDS = 60  # How often to check bot status (in seconds)

# Bot Paths (relative to happy-farm directory)
AZUR_LANE_BOT_PATH = "../azur-lane-bot"
BLUE_ARCHIVE_BOT_PATH = "../blue-archive-bot"
BD2_BOT_PATH = "../brown-dust-2-bot"
HBR_BOT_PATH = "../heaven-burns-red-bot"
GIM_BOT_PATH = "../gakueen-idol-master-bot"
PCR_BOT_PATH = "../princess-connect-redive-bot"


# Logging Configuration
LOG_LEVEL = "INFO"
LOG_DIR = "./log"

# Bot Management
MAX_RESTART_ATTEMPTS = 3  # Maximum number of restart attempts for failed bots
RESTART_DELAY_SECONDS = 30  # Delay between restart attempts

# Future constants can be added here:
# BLUESTACKS_INSTANCE_NAME = "BlueStacks"
# API_PORT = 8080
# HEALTH_CHECK_TIMEOUT = 10 