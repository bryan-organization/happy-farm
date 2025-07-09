# Custom Changes Restoration Scripts

This folder contains scripts to automatically restore your custom API modifications after app updates.

## What These Scripts Do

When the azur-lane-bot application gets updated, it will overwrite your custom changes. These scripts will automatically re-apply the following modifications:

1. **Add API routes import** to `module/webui/app.py`
2. **Add api_routes parameter** to the `asgi_app()` function call
3. **Modify `module/webui/fastapi.py`** to support custom API routes
4. **Restore the custom `api.py` file** with your API endpoints

## Available API Endpoints

After running the restoration script, these endpoints will be available:

- `GET /api/bot/status` - Get status of a specific bot
- `GET /api/bot/status/all` - Get status of all bots
- `POST /api/bot/start` - Start a bot
- `POST /api/bot/stop` - Stop a bot
- `GET /api/bot/tasks` - Get task information
- `GET /api/bot/schedule/today` - Check today's scheduled tasks

## How to Use

### Option 1: Windows Batch File (Easiest)
1. Double-click `restore_changes.bat`
2. The script will run automatically and show you the results

### Option 2: Python Script Directly
1. Open command prompt/terminal
2. Navigate to the azur-lane-bot root directory
3. Run: `python restore_custom_changes.py`

### Option 3: Manual Python Execution
```bash
cd /path/to/azur-lane-bot
python restore_custom_changes.py
```

## When to Run These Scripts

Run the restoration script:
- **After updating the app** (git pull, download new version, etc.)
- **When your custom API endpoints stop working**
- **After any changes that might have overwritten your modifications**

## Safety Features

- **Automatic Backups**: The script creates backups of original files before modifying them
- **Duplicate Detection**: Won't add changes if they already exist
- **Validation**: Checks if you're in the correct directory before running
- **Error Handling**: Shows clear error messages if something goes wrong

## Files Created/Modified

The script will:
- Create or restore: `module/webui/api.py`
- Modify: `module/webui/app.py` (adds import and parameter)
- Modify: `module/webui/fastapi.py` (adds parameter and logic)
- Create backups: `*.backup` files for safety

## Troubleshooting

### "File not found" errors
- Make sure you're running the script from the azur-lane-bot root directory
- Ensure the `module/webui` folder exists

### "Python not found" error
- Install Python 3.6 or higher
- Make sure Python is in your system PATH

### API endpoints not working after restoration
- Restart the azur-lane-bot application
- Check the console for any error messages

### Changes get overwritten again
- This is normal after app updates
- Simply run the restoration script again

## Example Usage

```bash
# After updating the app
git pull origin main

# Run the restoration script
python restore_custom_changes.py

# Restart your bot application
```

## Custom Modifications

If you need to modify the API endpoints or add new ones:
1. Edit the `api_py_content` variable in `restore_custom_changes.py`
2. Add your custom endpoints to the `api_routes` list
3. Test your changes
4. The script will restore your custom version after future updates

## Support

If you encounter any issues:
1. Check that you're running the script from the correct directory
2. Ensure you have proper file permissions
3. Look at the backup files if something goes wrong
4. You can manually restore from the `.backup` files if needed 