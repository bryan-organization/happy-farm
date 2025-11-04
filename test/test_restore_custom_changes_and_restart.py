#!/usr/bin/env python3
"""
Test script for restore_custom_changes_and_restart function
Run this to test the restore and restart process for ALAS bot
"""

import sys
import os
import logging

# Add parent directory to Python path to import modules
parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, parent_dir)

from service.bot_servive import restore_custom_changes_and_restart
from database import DatabaseManager


def setup_logging():
    """Setup logging to see detailed output"""
    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            logging.StreamHandler(sys.stdout)
        ]
    )


def test_restore_and_restart_alas():
    """Test the restore_custom_changes_and_restart function with ALAS config"""
    print("=== Testing restore_custom_changes_and_restart for ALAS ===\n")
    
    # Get database manager
    db = DatabaseManager()
    print("✓ Database initialized")
    
    # Get ALAS configuration
    alas_config = db.get_config_by_name("alas")
    
    if not alas_config:
        print("✗ ALAS configuration not found in database")
        print("Please run the main application first to initialize the database")
        return False
    
    print(f"✓ Loaded ALAS configuration:")
    print(f"  Config name: {alas_config['config_name']}")
    print(f"  App name: {alas_config['app_name']}")
    print(f"  Port: {alas_config['port']}")
    print(f"  Default app: {alas_config['default_app']}")
    print(f"  API support: {alas_config['api_support']}")
    
    # Confirm before proceeding
    print("\n⚠️  This will:")
    print("  1. Stop the ALAS bot (if running)")
    print("  2. Restore custom changes")
    print("  3. Restart the ALAS bot in a new window")
    
    confirm = input("\nDo you want to proceed? (y/N): ").strip().lower()
    
    if confirm != 'y':
        print("Test cancelled by user")
        return False
    
    print("\n--- Starting restore and restart process ---\n")
    
    # Execute the restore and restart function
    success = restore_custom_changes_and_restart(alas_config)
    
    print("\n--- Process completed ---\n")
    
    if success:
        print("✓ Restore and restart completed successfully!")
        print("\nNext steps:")
        print("  1. Check the new command window for ALAS bot startup")
        print("  2. Wait for the bot to fully initialize")
        print("  3. Verify the bot is running on port", alas_config['port'])
        return True
    else:
        print("✗ Restore and restart failed!")
        print("Check the logs above for error details")
        return False


def main():
    """Main test function"""
    try:
        # Setup logging to see detailed output
        setup_logging()
        
        # Run the test
        success = test_restore_and_restart_alas()
        
        print("\n=== Test Complete ===")
        
        if not success:
            print("\nTroubleshooting tips:")
            print("  1. Make sure the scripts directory exists: scripts/alas/")
            print("  2. Verify these files exist:")
            print("     - scripts/alas/stop_alas.bat")
            print("     - scripts/alas/restore_custom_changes.py")
            print("     - scripts/alas/start_alas.bat")
            print("  3. Check file permissions")
            print("  4. Review the log output above for specific errors")
        
    except KeyboardInterrupt:
        print("\n\nTest interrupted by user")
    except Exception as e:
        print(f"\nError during testing: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    main()

