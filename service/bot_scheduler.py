"""
Bot Scheduler - Schedule time calculation utilities
"""

import datetime
import logging

logger = logging.getLogger('BotScheduler')


def is_within_scheduled_time(config: dict) -> bool:
    """
    Check if current time is within the bot's scheduled running time.

    Args:
        config: Bot configuration dict with 'daily_start_time' and 'bot_execute_duration'

    Returns:
        True if current time falls within the scheduled window
    """
    try:
        now = datetime.datetime.now()
        current_time = now.time()

        start_time_str = config['daily_start_time']

        # Skip if start time is not in proper format (like "HH:ii" placeholder)
        if ':' not in start_time_str or start_time_str == "HH:ii":
            logger.debug(f"    Invalid start time format: {start_time_str}")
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
            result = current_time >= start_time
            if result:
                logger.debug(f"    Time check: {current_time} >= {start_time} (extends to next day)")
            return result
        else:
            result = start_time <= current_time <= end_time
            if result:
                logger.debug(f"    Time check: {start_time} <= {current_time} <= {end_time}")
            return result

    except (ValueError, KeyError) as e:
        logger.error(f"    Error parsing schedule for {config.get('config_name', 'unknown')}: {e}")
        return False
