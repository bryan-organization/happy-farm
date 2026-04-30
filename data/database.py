"""
Happy Farm - Database Management
SQLite database operations for bot configurations
"""

import sqlite3
import uuid
import datetime
import json
from typing import List, Dict, Optional

from type.type import BotConfig


class DatabaseManager:
    def __init__(self, db_path: str = "happy_farm.db"):
        self.db_path = db_path
        self.init_database()
        
    def init_database(self):
        """Initialize the database and create tables if they don't exist"""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS bot_config (
                    _id TEXT PRIMARY KEY,
                    config_name TEXT NOT NULL UNIQUE,
                    app_name TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    default_app BOOLEAN NOT NULL DEFAULT 0,
                    api_support BOOLEAN NOT NULL DEFAULT 1,
                    daily_start_time TEXT NOT NULL,
                    bot_execute_duration TEXT NOT NULL,
                    before_bot_start_script BOOLEAN NOT NULL DEFAULT 0,
                    after_bot_end_script BOOLEAN NOT NULL DEFAULT 0,
                    enable BOOLEAN NOT NULL DEFAULT 1,
                    created_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    update_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Create trigger to automatically update update_time
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS update_bot_config_time 
                AFTER UPDATE ON bot_config
                FOR EACH ROW
                BEGIN
                    UPDATE bot_config SET update_time = CURRENT_TIMESTAMP WHERE _id = NEW._id;
                END
            """)
            
            # Create bot_housekeep_log table
            conn.execute("""
                CREATE TABLE IF NOT EXISTS bot_housekeep_log (
                    id INTEGER PRIMARY KEY,
                    housekeep_date DATE NOT NULL DEFAULT '0000-00-00'
                )
            """)
            
            conn.commit()
            
            # Add new columns if they don't exist (for database migration)
            self._add_columns_if_not_exist(conn)
    
    def _add_columns_if_not_exist(self, conn):
        """Add new columns to existing database if they don't exist"""
        try:
            # Check if new columns exist
            cursor = conn.execute("PRAGMA table_info(bot_config)")
            columns = [row[1] for row in cursor.fetchall()]
            
            if 'before_bot_start_script' not in columns:
                conn.execute("ALTER TABLE bot_config ADD COLUMN before_bot_start_script BOOLEAN NOT NULL DEFAULT 0")
                
            if 'after_bot_end_script' not in columns:
                conn.execute("ALTER TABLE bot_config ADD COLUMN after_bot_end_script BOOLEAN NOT NULL DEFAULT 0")

            if 'enable' not in columns:
                conn.execute("ALTER TABLE bot_config ADD COLUMN enable BOOLEAN NOT NULL DEFAULT 1")

            conn.commit()
        except sqlite3.Error as e:
            print(f"Error adding columns: {e}")
            
    def insert_default_configs(self):
        """Insert default bot configurations if they don't exist"""
        default_configs = [
            {
                "_id": str(uuid.uuid4()),
                "config_name": "alas",
                "app_name": "Azur Lane",
                "port": 22267,
                "default_app": True,
                "api_support": True,
                "daily_start_time": "HH:ii",
                "bot_execute_duration": "60",
                "before_bot_start_script": False,
                "after_bot_end_script": False,
                "enable": True
            },
            {
                "_id": str(uuid.uuid4()),
                "config_name": "aas",
                "app_name": "blue archive",
                "port": 23467,
                "default_app": False,
                "api_support": True,
                "daily_start_time": "07:00",
                "bot_execute_duration": "60",
                "before_bot_start_script": False,
                "after_bot_end_script": False,
                "enable": True
            },
            {
                "_id": str(uuid.uuid4()),
                "config_name": "pcr",
                "app_name": "Princess Connect",
                "port": 24567,
                "default_app": False,
                "api_support": False,
                "daily_start_time": "08:00",
                "bot_execute_duration": "60",
                "before_bot_start_script": True,
                "after_bot_end_script": True,
                "enable": True
            }
        ]
        
        for config in default_configs:
            self.insert_config(config, skip_if_exists=True)

        # Ensure housekeep log row exists
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute("SELECT COUNT(*) FROM bot_housekeep_log")
            if cursor.fetchone()[0] == 0:
                conn.execute("INSERT INTO bot_housekeep_log (id, housekeep_date) VALUES (1, '0000-00-00')")
                conn.commit()
            
    def insert_config(self, config: Dict, skip_if_exists: bool = False) -> bool:
        """Insert a new bot configuration"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                # Check if config already exists
                if skip_if_exists:
                    cursor = conn.execute(
                        "SELECT COUNT(*) FROM bot_config WHERE config_name = ?",
                        (config["config_name"],)
                    )
                    if cursor.fetchone()[0] > 0:
                        return False  # Config already exists, skipping
                
                # Generate UUID if not provided
                if "_id" not in config or not config["_id"]:
                    config["_id"] = str(uuid.uuid4())
                
                conn.execute("""
                    INSERT INTO bot_config
                    (_id, config_name, app_name, port, default_app, api_support, daily_start_time, bot_execute_duration, before_bot_start_script, after_bot_end_script, enable)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    config["_id"],
                    config["config_name"],
                    config["app_name"],
                    config["port"],
                    config["default_app"],
                    config["api_support"],
                    config["daily_start_time"],
                    config["bot_execute_duration"],
                    config.get("before_bot_start_script", False),
                    config.get("after_bot_end_script", False),
                    config.get("enable", True)
                ))
                conn.commit()
                return True
                
        except sqlite3.IntegrityError as e:
            print(f"Error inserting config: {e}")
            return False
            
    def get_all_configs(self) -> List[BotConfig]:
        """Get all bot configurations"""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row  # Enable column access by name
            cursor = conn.execute("SELECT * FROM bot_config WHERE enable = 1 ORDER BY config_name")
            return [dict(row) for row in cursor.fetchall()]
            
    def get_config_by_name(self, config_name: str) -> Optional[BotConfig]:
        """Get a specific bot configuration by name"""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT * FROM bot_config WHERE config_name = ? AND enable = 1",
                (config_name,)
            )
            row = cursor.fetchone()
            return dict(row) if row else None
            
    def get_default_config(self) -> Optional[BotConfig]:
        """Get the default bot configuration"""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT * FROM bot_config WHERE default_app = 1 AND enable = 1 LIMIT 1"
            )
            row = cursor.fetchone()
            return dict(row) if row else None
            
    def update_config(self, config_name: str, updates: Dict) -> bool:
        """Update a bot configuration"""
        try:
            # Build dynamic update query
            set_clauses = []
            values = []
            
            for key, value in updates.items():
                if key not in ["_id", "created_time", "update_time"]:  # Protect these fields
                    set_clauses.append(f"{key} = ?")
                    values.append(value)
                    
            if not set_clauses:
                return False
                
            values.append(config_name)
            query = f"UPDATE bot_config SET {', '.join(set_clauses)} WHERE config_name = ?"
            
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute(query, values)
                conn.commit()
                return cursor.rowcount > 0
                
        except sqlite3.Error as e:
            print(f"Error updating config: {e}")
            return False
            
    def delete_config(self, config_name: str) -> bool:
        """Delete a bot configuration"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute(
                    "DELETE FROM bot_config WHERE config_name = ?",
                    (config_name,)
                )
                conn.commit()
                return cursor.rowcount > 0
                
        except sqlite3.Error as e:
            print(f"Error deleting config: {e}")
            return False
            
    def export_configs_to_json(self) -> str:
        """Export all configurations to JSON format"""
        configs = self.get_all_configs()
        return json.dumps(configs, indent=2, default=str)
        
    def print_all_configs(self):
        """Print all configurations in a readable format"""
        configs = self.get_all_configs()
        print("\n=== Bot Configurations ===")
        for config in configs:
            print(f"Config: {config['config_name']}")
            print(f"  App: {config['app_name']}")
            print(f"  Port: {config['port']}")
            print(f"  Default: {config['default_app']}")
            print(f"  API Support: {config['api_support']}")
            print(f"  Start Time: {config['daily_start_time']}")
            print(f"  Duration: {config['bot_execute_duration']} minutes")
            print(f"  Before Start Script: {config.get('before_bot_start_script', False)}")
            print(f"  After End Script: {config.get('after_bot_end_script', False)}")
            print(f"  Created: {config['created_time']}")
            print(f"  Updated: {config['update_time']}")
            print("-" * 40)
    
    def get_bot_housekeep_log(self) -> Optional[Dict]:
        """Get the bot housekeep log (should be 1 row)"""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM bot_housekeep_log LIMIT 1")
            row = cursor.fetchone()
            return dict(row) if row else None
    
    def update_bot_housekeep_log(self, housekeep_date: str) -> bool:
        """Update the bot housekeep log date"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute(
                    "UPDATE bot_housekeep_log SET housekeep_date = ? WHERE id = 1",
                    (housekeep_date,)
                )
                conn.commit()
                return cursor.rowcount > 0
        except sqlite3.Error as e:
            print(f"Error updating housekeep log: {e}")
            return False


# Convenience function to get database instance
def get_database() -> DatabaseManager:
    """Get a DatabaseManager instance"""
    return DatabaseManager() 