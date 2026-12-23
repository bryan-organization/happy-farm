# Happy Farm

this app aims to controll all gama bots, so only one bluestack instance is need for all bot, and all game bot can start and close automatically

Being rewritten in place. The old version is the git tag `v1`, and its files (`main.py`, `service/`, `data/`,
`scripts/`, `test/`) stay until the new one replaces them.

| Part | Job | State |
|---|---|---|
| `runner/` | does the daily tasks of a MaaFramework bot and records the result | works for BrownDust2 |
| `scheduler/` | decides which bot may use the emulator | not started |
| `portal/` | web page for progress and settings, see `v2.md` | not started |

### Runner

Needs Windows, Python 3.12 and MuMu Player. The bot's repo must be next to this one.

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt

.venv/Scripts/python -m runner bd2                    # every enabled task, opens MuMu if it is closed
.venv/Scripts/python -m runner bd2 --only PVP 郵件    # only these, the game must be open
.venv/Scripts/python -m runner bd2 --check            # check the settings, no emulator needed
.venv/Scripts/python -m runner bd2 --last             # result of the last run
.venv/Scripts/python -m unittest discover tests
```

- **Settings**: `bots/<name>.toml`. Task order, on or off, options, time limits. What a task does is in the bot's own repo.
- **Failure**: the task is stopped, the game is restarted, and the task is tried once more. Then the next task goes on.
- **Report for an AI agent**: each failure gets a folder in `records/errors/` with screenshots and `report.md`. Paste `report.md`
  and attach `screen_at_failure.png`. Folders are removed after 30 days.
- **History**: `records/runs.db` (SQLite), log in `records/<name>.log`. Nothing in `records/` goes to git.
- **Exit code**: 0 all tasks ok, 1 some failed, 2 could not run.
- It does not start while the Blue Archive bot is running, because both use MuMu instance 0.
- Not supported yet: tasks that need the bot's Python agent (BrownDust2: 無限抽抽樂).

### Todo
[] if bot stop because of error, stop restarting

### Folder structure
- the folder structure should be like:
  - happy-farm/
  - blue-arvhive-bot/
  - azur-lane-bit/
  - ... (other bots)


alter table bot_config
    add after_bot_end_script boolean;

mumu maa configs
127.0.0.1:16384
C:\Program Files\BlueStacks_nxt\HD-Adb.exe
{"extras": {"mumu": {"enable": true, "index": 0, "path": "C:/Program Files/Netease/MuMuPlayerGlobal-12.0"}}}
