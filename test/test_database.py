#!/usr/bin/env python3
"""
Test script for Happy Farm database functionality
Run this to test and demonstrate the SQLite database operations
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from data.database import DatabaseManager
import json


def main():
    print("=== Happy Farm Database Test ===\n")
    
    # Initialize database
    db = DatabaseManager()
    print("✓ Database initialized")
    
    # Insert default configurations
    db.insert_default_configs()
    print("✓ Default configurations inserted")
    
    # Display all configurations
    print("\n=== All Bot Configurations ===")
    db.print_all_configs()
    
    # Test getting specific config
    print("\n=== Getting Specific Config ===")
    alas_config = db.get_config_by_name("alas")
    if alas_config:
        print(f"Found config: {alas_config['config_name']} - {alas_config['app_name']}")
    
    # Test getting default config
    print("\n=== Getting Default Config ===")
    default_config = db.get_default_config()
    if default_config:
        print(f"Default config: {default_config['config_name']} - {default_config['app_name']}")
    
    # Test updating a config
    print("\n=== Testing Config Update ===")
    update_success = db.update_config("aas", {
        "daily_start_time": "08:30",
        "bot_execute_duration": "90"
    })
    print(f"Update successful: {update_success}")
    
    # Show updated config
    updated_config = db.get_config_by_name("aas")
    if updated_config:
        print(f"Updated config - Start time: {updated_config['daily_start_time']}, Duration: {updated_config['bot_execute_duration']}")
    
    # Export to JSON
    print("\n=== JSON Export ===")
    json_export = db.export_configs_to_json()
    print("Exported configurations:")
    print(json_export)
    
    print("\n=== Test Complete ===")


if __name__ == "__main__":
    main() 