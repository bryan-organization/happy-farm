#!/usr/bin/env python3
"""
Script to restore custom API modifications after app updates.

This script will re-apply the following changes:
1. Add API routes import to module/webui/app.py
2. Add api_routes parameter to asgi_app() call
3. Add api_routes parameter to fastapi.py asgi_app function
4. Add api_routes logic to fastapi.py
5. Restore the custom api.py file

Usage: python restore_custom_changes.py
"""

import os
import sys
import shutil
from pathlib import Path


def check_file_exists(file_path):
    """Check if a file exists and return Path object"""
    path = Path(file_path)
    if not path.exists():
        print(f"❌ File not found: {file_path}")
        return None
    return path


def backup_file(file_path):
    """Create a backup of the original file"""
    backup_path = f"{file_path}.backup"
    if not Path(backup_path).exists():
        shutil.copy2(file_path, backup_path)
        print(f"📁 Created backup: {backup_path}")


def modify_app_py():
    """Add modifications to module/webui/app.py"""
    app_py_path = check_file_exists("../../../azur-lane-bot/module/webui/app.py")
    if not app_py_path:
        return False
    
    # Read the file
    with open(app_py_path, 'r', encoding='utf-8') as f:
        content = f.read()
    
    modified = False
    
    # Check if import already exists
    import_line = "from module.webui.api import api_routes"
    if import_line not in content:
        # Find the import section (after other webui imports)
        webui_import_pattern = "from module.webui.base import Frame"
        if webui_import_pattern in content:
            # Add the import after the webui imports block
            lines = content.split('\n')
            for i, line in enumerate(lines):
                if webui_import_pattern in line:
                    # Find the end of this import block
                    j = i
                    while j < len(lines) and (lines[j].strip().endswith(',') or lines[j].strip().endswith('(')):
                        j += 1
                    # Insert after the closing parenthesis
                    lines.insert(j + 1, import_line)
                    break
            content = '\n'.join(lines)
            modified = True
            print("✅ Added import statement to app.py")
    else:
        print("ℹ️  Import statement already exists in app.py")
    
    # Check if api_routes parameter is added to asgi_app call
    api_routes_param = "api_routes=api_routes,"
    if api_routes_param not in content:
        # Find the asgi_app call and add the parameter
        asgi_app_pattern = "app = asgi_app("
        if asgi_app_pattern in content:
            lines = content.split('\n')
            for i, line in enumerate(lines):
                if asgi_app_pattern in line:
                    # Find the debug=True line and add api_routes before it
                    for j in range(i, min(i + 10, len(lines))):
                        if "debug=True," in lines[j]:
                            lines.insert(j, f"        {api_routes_param}")
                            break
                    break
            content = '\n'.join(lines)
            modified = True
            print("✅ Added api_routes parameter to asgi_app call in app.py")
    else:
        print("ℹ️  api_routes parameter already exists in app.py")
    
    if modified:
        backup_file(app_py_path)
        with open(app_py_path, 'w', encoding='utf-8') as f:
            f.write(content)
        print("✅ Successfully modified app.py")
    
    return True


def modify_fastapi_py():
    """Add modifications to module/webui/fastapi.py"""
    fastapi_py_path = check_file_exists("../../../azur-lane-bot/module/webui/fastapi.py")
    if not fastapi_py_path:
        return False
    
    # Read the file
    with open(fastapi_py_path, 'r', encoding='utf-8') as f:
        content = f.read()
    
    modified = False
    
    # Check if api_routes parameter is added to function signature
    if "api_routes=None," not in content:
        # Find the asgi_app function definition and add the parameter
        func_pattern = "def asgi_app("
        if func_pattern in content:
            lines = content.split('\n')
            for i, line in enumerate(lines):
                if func_pattern in line:
                    # Find the check_origin parameter and add api_routes after it
                    for j in range(i, min(i + 10, len(lines))):
                        if "check_origin=None," in lines[j]:
                            lines.insert(j + 1, "    api_routes=None,")
                            break
                    break
            content = '\n'.join(lines)
            modified = True
            print("✅ Added api_routes parameter to asgi_app function in fastapi.py")
    else:
        print("ℹ️  api_routes parameter already exists in fastapi.py function")
    
    # Check if api_routes logic is added
    api_routes_logic = "if api_routes:\n        routes.extend(api_routes)"
    if "routes.extend(api_routes)" not in content:
        # Find where to add the logic (after routes = webio_routes)
        webio_routes_pattern = "routes = webio_routes("
        if webio_routes_pattern in content:
            lines = content.split('\n')
            for i, line in enumerate(lines):
                if webio_routes_pattern in line:
                    # Find the end of this call (closing parenthesis)
                    j = i
                    while j < len(lines) and ')' not in lines[j]:
                        j += 1
                    # Add the api_routes logic after the closing parenthesis
                    lines.insert(j + 1, "    if api_routes:")
                    lines.insert(j + 2, "        routes.extend(api_routes)")
                    break
            content = '\n'.join(lines)
            modified = True
            print("✅ Added api_routes logic to fastapi.py")
    else:
        print("ℹ️  api_routes logic already exists in fastapi.py")
    
    if modified:
        backup_file(fastapi_py_path)
        with open(fastapi_py_path, 'w', encoding='utf-8') as f:
            f.write(content)
        print("✅ Successfully modified fastapi.py")
    
    return True


def restore_api_py():
    """Restore the custom api.py file"""
    api_py_path = Path("../../../azur-lane-bot/module/webui/api.py")
    
    if api_py_path.exists():
        print("ℹ️  api.py already exists")
        return True
    
    # The api.py content (from the file we read earlier)
    api_py_content = '''"""
API endpoints for AzurLaneAutoScript bot status monitoring and control.
"""

from starlette.responses import JSONResponse
from starlette.routing import Route
from module.webui.process_manager import ProcessManager
from module.submodule.submodule import load_config
from module.logger import logger
from datetime import datetime, time


async def get_bot_status(request):
    """
    Get the status of a specific bot configuration.

    Query parameters:
        - config: Bot configuration name (default: "alas")

    Returns:
        JSON with status information
    """
    try:
        config_name = request.query_params.get('config', 'alas')

        # Get the process manager for the bot
        manager = ProcessManager.get_manager(config_name)

        # Get detailed status information
        is_alive = manager.alive
        state = manager.state

        # Map state numbers to human-readable descriptions
        state_descriptions = {
            1: "running",
            2: "stopped",
            3: "crashed",
            4: "updating"
        }

        status_info = {
            "config_name": config_name,
            "is_running": is_alive,
            "state": state,
            "state_description": state_descriptions.get(state, "unknown"),
            "process_id": manager._process.pid if manager._process and is_alive else None
        }

        return JSONResponse(status_info)

    except Exception as e:
        logger.exception(e)
        return JSONResponse(
            {"error": f"Failed to get bot status: {str(e)}"},
            status_code=500
        )


async def get_all_bots_status(request):
    """
    Get the status of all bot configurations.

    Returns:
        JSON with status of all bots
    """
    try:
        all_bots = {}

        # Get all registered process managers
        for config_name, manager in ProcessManager._processes.items():
            is_alive = manager.alive
            state = manager.state

            state_descriptions = {
                1: "running",
                2: "stopped",
                3: "crashed",
                4: "updating"
            }

            bot_info = {
                "is_running": is_alive,
                "state": state,
                "state_description": state_descriptions.get(state, "unknown"),
                "process_id": manager._process.pid if manager._process and is_alive else None
            }

            all_bots[config_name] = bot_info

        result = {
            "bots": all_bots,
            "total_bots": len(all_bots),
            "running_bots": sum(1 for bot in all_bots.values() if bot["is_running"]),
            "timestamp": datetime.now().isoformat()
        }

        return JSONResponse(result)

    except Exception as e:
        logger.exception(e)
        return JSONResponse(
            {"error": f"Failed to get all bots status: {str(e)}"},
            status_code=500
        )


async def start_bot(request):
    """
    Start a bot configuration.

    JSON body:
        - config: Bot configuration name (required)

    Returns:
        JSON with operation result
    """
    try:
        if request.method != "POST":
            return JSONResponse({"error": "Method not allowed"}, status_code=405)

        # body = await request.json()
        # config_name = body.get('config')
        #
        # if not config_name:
        #     return JSONResponse({"error": "config parameter is required"}, status_code=400)
        config_name = 'alas'

        manager = ProcessManager.get_manager(config_name)

        if manager.alive:
            return JSONResponse({
                "success": False,
                "message": f"Bot '{config_name}' is already running"
            })

        # Start the bot
        manager.start(func=None)  # Uses default function for the config

        return JSONResponse({
            "success": True,
            "message": f"Bot '{config_name}' started successfully"
        })

    except Exception as e:
        logger.exception(e)
        return JSONResponse(
            {"error": f"Failed to start bot: {str(e)}"},
            status_code=500
        )


async def stop_bot(request):
    """
    Stop a bot configuration.

    JSON body:
        - config: Bot configuration name (required)

    Returns:
        JSON with operation result
    """
    try:
        if request.method != "POST":
            return JSONResponse({"error": "Method not allowed"}, status_code=405)

        # body = await request.json()
        # config_name = body.get('config')
        #
        # if not config_name:
        #     return JSONResponse({"error": "config parameter is required"}, status_code=400)

        config_name = 'alas'

        manager = ProcessManager.get_manager(config_name)

        if not manager.alive:
            return JSONResponse({
                "success": False,
                "message": f"Bot '{config_name}' is not running"
            })

        # Stop the bot
        manager.stop()

        return JSONResponse({
            "success": True,
            "message": f"Bot '{config_name}' stopped successfully"
        })

    except Exception as e:
        logger.exception(e)
        return JSONResponse(
            {"error": f"Failed to stop bot: {str(e)}"},
            status_code=500
        )


async def get_bot_tasks(request):
    """
    Get task information for a specific bot configuration.

    Query parameters:
        - config: Bot configuration name (default: "alas")

    Returns:
        JSON with task information
    """
    try:
        config_name = request.query_params.get('config', 'alas')

        # Load the configuration
        config = load_config(config_name)

        # Get task information - this is a simplified version
        # You may need to adjust based on your specific task structure
        def task_to_dict(task):
            return {
                "name": getattr(task, 'name', str(task)),
                "enabled": getattr(task, 'enabled', True),
                "next_run": getattr(task, 'next_run', None),
                "last_run": getattr(task, 'last_run', None),
            }

        # This is a placeholder - you'll need to adapt based on how tasks are stored
        tasks = []
        if hasattr(config, 'tasks'):
            tasks = [task_to_dict(task) for task in config.tasks]

        result = {
            "config_name": config_name,
            "tasks": tasks,
            "total_tasks": len(tasks),
            "timestamp": datetime.now().isoformat()
        }

        return JSONResponse(result)

    except Exception as e:
        logger.exception(e)
        return JSONResponse(
            {"error": f"Failed to get bot tasks: {str(e)}"},
            status_code=500
        )


async def check_today_tasks(request):
    """
    Check if today's tasks should run based on current time.

    Returns:
        JSON with task schedule information
    """
    try:
        current_time = datetime.now().time()
        current_date = datetime.now().date()

        # Define your task schedule here
        # This is a placeholder - adjust based on your actual task scheduling
        task_schedule = {
            "daily_missions": time(6, 0),    # 6:00 AM
            "commissions": time(12, 0),      # 12:00 PM
            "exercises": time(18, 0),        # 6:00 PM
        }

        should_run_tasks = []
        for task_name, scheduled_time in task_schedule.items():
            if current_time >= scheduled_time:
                should_run_tasks.append({
                    "task": task_name,
                    "scheduled_time": scheduled_time.strftime("%H:%M"),
                    "should_run": True
                })

        result = {
            "current_time": current_time.strftime("%H:%M:%S"),
            "current_date": current_date.isoformat(),
            "tasks_to_run": should_run_tasks,
            "total_scheduled_tasks": len(should_run_tasks)
        }

        return JSONResponse(result)

    except Exception as e:
        logger.exception(e)
        return JSONResponse(
            {"error": f"Failed to check today's tasks: {str(e)}"},
            status_code=500
        )


# API Routes definition
api_routes = [
    Route("/api/bot/status", get_bot_status, methods=["GET"]),
    Route("/api/bot/status/all", get_all_bots_status, methods=["GET"]),
    Route("/api/bot/start", start_bot, methods=["POST"]),
    Route("/api/bot/stop", stop_bot, methods=["POST"]),
    Route("/api/bot/tasks", get_bot_tasks, methods=["GET"]),
    Route("/api/bot/schedule/today", check_today_tasks, methods=["GET"]),
]
'''
    
    try:
        with open(api_py_path, 'w', encoding='utf-8') as f:
            f.write(api_py_content)
        print("✅ Successfully restored api.py")
        return True
    except Exception as e:
        print(f"❌ Failed to restore api.py: {e}")
        return False


def main():
    """Main function to run all modifications"""
    print("🔧 Starting custom changes restoration...")
    print("=" * 50)
    
    # Check if we're in the right directory
    if not Path("../../../azur-lane-bot/module/webui").exists():
        print("❌ Error: azur-lane-bot directory not found")
        print("   Expected path: ../../../azur-lane-bot/module/webui")
        print("   Make sure this script is run from happy-farm/scripts/alas/ directory")
        sys.exit(1)
    
    success_count = 0
    
    # Apply all modifications
    modifications = [
        ("Restoring api.py file", restore_api_py),
        ("Modifying app.py", modify_app_py),
        ("Modifying fastapi.py", modify_fastapi_py),
    ]
    
    for description, func in modifications:
        print(f"\n🔄 {description}...")
        if func():
            success_count += 1
        else:
            print(f"❌ Failed: {description}")
    
    print("\n" + "=" * 50)
    if success_count == len(modifications):
        print("🎉 All custom changes have been successfully restored!")
        print("\nYour custom API endpoints should now be available:")
        print("  - GET  /api/bot/status")
        print("  - GET  /api/bot/status/all") 
        print("  - POST /api/bot/start")
        print("  - POST /api/bot/stop")
        print("  - GET  /api/bot/tasks")
        print("  - GET  /api/bot/schedule/today")
    else:
        print(f"⚠️  Completed with issues: {success_count}/{len(modifications)} modifications successful")
    
    print("\n💡 Note: Restart your application to apply the changes.")


if __name__ == "__main__":
    main() 