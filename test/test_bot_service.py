#!/usr/bin/env python3
"""
Test script for Bot HTTP Service
Run this to test the HTTP communication with bot APIs
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from constants import BOT_API_HOST
from data.bot_http_service import get_bot_service
from data.database import DatabaseManager
import json


def test_today_tasks_endpoint():
    """Test the /api/bot/today endpoint with actual bot configurations"""
    print("=== Testing Bot HTTP Service - /api/bot/today endpoint ===\n")
    
    # Get bot service (singleton)
    bot_service = get_bot_service()
    print("✓ Bot HTTP Service initialized")
    
    # Get bot configurations from database
    db = DatabaseManager()
    configs = db.get_all_configs()
    print(f"✓ Loaded {len(configs)} bot configurations from database")
    
    # Test each bot configuration
    for config in configs:
        config_name = config['config_name']
        port = config['port']
        app_name = config['app_name']
        
        print(f"\n--- Testing {config_name} ({app_name}) on port {port} ---")
        
        # Test health check first
        is_reachable = bot_service.is_bot_reachable(port)
        print(f"Bot reachable: {is_reachable}")
        
        if is_reachable:
            # Test today tasks endpoint
            today_response = bot_service.check_today_tasks(port, config_name)
            
            if today_response:
                print("✓ Successfully received today tasks response")
                print(f"  Config: {today_response.get('config_name')}")
                print(f"  Today's date: {today_response.get('today_date')}")
                print(f"  Has today tasks: {today_response.get('has_today_tasks')}")
                print(f"  Bot running: {today_response.get('bot_running')}")
                print(f"  Total today tasks: {today_response.get('total_today_tasks')}")
                
                # Show task breakdown
                today_tasks = today_response.get('today_tasks', {})
                running_count = today_tasks.get('running', {}).get('count', 0)
                pending_count = today_tasks.get('pending', {}).get('count', 0)
                waiting_count = today_tasks.get('waiting', {}).get('count', 0)
                
                print(f"  Task breakdown:")
                print(f"    Running: {running_count}")
                print(f"    Pending: {pending_count}")
                print(f"    Waiting: {waiting_count}")
                
                # Pretty print full response for debugging
                print(f"\n  Full response:")
                print(json.dumps(today_response, indent=2))
                
            else:
                print("✗ Failed to get today tasks response")
        else:
            print(f"✗ Bot on port {port} is not reachable")
            print("  Make sure the bot is running and the API server is started")
            print(f"  Expected URL: http://{BOT_API_HOST}:{port}/api/bot/today")


def test_singleton_pattern():
    """Test that the service follows singleton pattern"""
    print("\n=== Testing Singleton Pattern ===")
    
    service1 = get_bot_service()
    service2 = get_bot_service()
    
    if service1 is service2:
        print("✓ Singleton pattern working correctly - same instance returned")
    else:
        print("✗ Singleton pattern failed - different instances returned")


def main():
    """Main test function"""
    try:
        test_singleton_pattern()
        test_today_tasks_endpoint()
        print("\n=== Test Complete ===")
        print("\nNote: If bots are not reachable, make sure:")
        print("1. The bot applications are running")
        print("2. The web APIs are enabled")
        print("3. The ports match your database configuration")
        
    except Exception as e:
        print(f"\nError during testing: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    main() 