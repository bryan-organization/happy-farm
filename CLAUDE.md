# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Happy Farm is a Python-based game bot orchestration system. It manages multiple game bot instances (Azur Lane, Blue Archive, Princess Connect) sharing a single BlueStacks/emulator instance by time-scheduling them — only one bot runs at a time, while a default bot (ALAS) fills idle time.

## Running the Application

```bash
# Install dependencies
pip install -r requirements.txt

# Run the orchestrator
python main.py
```

## Running Tests

Tests are manual integration scripts (not a test framework) that require live bots:

```bash
# From the repo root — tests add parent dir to sys.path themselves
python test/test_bot_service.py
python test/test_database.py
python test/test_restore_custom_changes_and_restart.py
```

## Architecture

The system is structured in 3 tiers:

**Entry point** — `main.py` wires dependencies and runs the monitoring loop.

**Service layer** (`service/`)
- `BotOrchestrationService` — core loop logic: checks schedules, decides which bot should run, stops/starts bots accordingly. Reloads DB config every 5 minutes.
- `bot_scheduler.py` — pure utility: given a config dict, returns whether `now` falls within `daily_start_time + bot_execute_duration`.
- `maa_bot_housekeep_service.py` — cleans up MAA debug screenshot/vision files: today's kept, days 2–7 zipped by date, older zips deleted.
- `bot_servive.py` — standalone utilities: `checkBotApiEnabled`, `restore_custom_changes_and_restart` (stop → restore → start lifecycle via scripts).

**Data layer** (`data/`)
- `DatabaseManager` — SQLite (`happy_farm.db`) CRUD for `bot_config` and `bot_housekeep_log` tables. Handles schema migration in `_add_columns_if_not_exist`.
- `BotHttpService` — singleton HTTP client that talks to bot REST APIs. All bots share the same API contract (`/api/bot/status`, `/api/bot/tasks`, `/api/bot/start`, `/api/bot/stop`). The host comes from `BOT_API_HOST` in `.env` (default `localhost`).

**Types** — `type/type.py` defines `BotConfig` as a `TypedDict`.

## Bot Configuration

Configs live in SQLite. Key fields:

| Field | Purpose |
|---|---|
| `config_name` | Identifier used to look up scripts (`scripts/<config_name>/`) |
| `port` | Port the bot's REST API listens on |
| `default_app` | If true, this bot fills idle time (ALAS is the default) |
| `api_support` | If false, bot has no HTTP API (PCR) |
| `daily_start_time` | `HH:MM` when the bot's schedule window starts |
| `bot_execute_duration` | Window length in minutes |
| `before_bot_start_script` / `after_bot_end_script` | Whether to run lifecycle scripts in `scripts/<config_name>/` |

Default bots seeded on startup: `alas` (port 22267, default), `aas` (port 23467), `pcr` (port 24567).

## Scripts

`scripts/<config_name>/` contains per-bot shell/batch scripts:
- `start_<name>.sh/.bat` — launch the bot GUI
- `stop_<name>.bat` — stop the bot
- `restore_custom_changes.py` — restore patched files after bot self-updates (ALAS only)
- `before_bot_start.bat` / `after_bot_end.bat` — lifecycle hooks (PCR only)

On startup, if a bot process is unreachable, the orchestrator launches it via `scripts/start_<config_name>.bat` (Windows) or `.sh` (Unix).

## Monitoring Logic (tick every 60s)

1. Check if default bot (ALAS) is crashed → if so, alert and skip.
2. For each non-default bot, check if it's within its schedule window.
3. If within window and bot has pending/running tasks → stop default bot, start this bot.
4. If within window and bot is running → wait for tasks to finish, then switch back to default bot.
5. If no bots are within schedule → ensure default bot is running.
