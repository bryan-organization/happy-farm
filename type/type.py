"""
Type definitions for Happy Farm
"""

from typing import TypedDict


class BotConfig(TypedDict):
    """Type definition for bot configuration"""
    _id: str
    config_name: str
    app_name: str
    port: int
    default_app: bool
    api_support: bool
    daily_start_time: str
    bot_execute_duration: str
    before_bot_start_script: bool
    after_bot_end_script: bool
    enable: bool
    created_time: str
    update_time: str

