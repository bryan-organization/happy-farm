# Happy Farm

this app aims to controll all gama bots, so only one bluestack instance is need for all bot, and all game bot can start and close automatically

Being rewritten in place. The old version is the git tag `v1`, and its files (`main.py`, `service/`, `data/`,
`scripts/`, `test/`) stay until the new one replaces them.

| Part | Job | State |
|---|---|---|
| `runner/` | does the daily tasks of a MaaFramework bot and records the result | works for BrownDust2, Gakuen, Princess Connect |
| `scheduler/` | starts each bot at its daily time, shares the emulator with Blue Archive | works for BrownDust2 |
| `portal/` | web page for progress, settings and errors of all bots | first version, see `v2.md` for the rest |

### Runner

Needs Windows, Python 3.12 and MuMu Player. The bot's repo must be next to this one.

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt

.venv/Scripts/python -m runner bd2                    # every enabled task, opens MuMu if it is closed
.venv/Scripts/python -m runner bd2 --only PVP 郵件    # only these, the game must be open
.venv/Scripts/python -m runner bd2 --check            # check the settings, no emulator needed
.venv/Scripts/python -m runner bd2 --check --file x.toml   # check other settings before saving them
.venv/Scripts/python -m runner bd2 --verify           # look in the game at what was done today, does no task
.venv/Scripts/python -m runner bd2 --status           # read stones, money and event tokens in the game, does no task
.venv/Scripts/python -m runner bd2 --last             # result of the last run
.venv/Scripts/python -m unittest discover tests
```

- **Settings**: `bots/<name>.toml`. Task order, on or off, options, time limits. What a task does is in the bot's own repo.
- **VPN**: apps in `close_after` under `[emulator]` are closed after every run, however it ended, also when it failed, was
  stopped or hung. Princess Connect connects a VPN in its first task; closing that app cuts it off for the next bot.
- **Failure**: the task is stopped, the game is restarted, and the task is tried once more. Then the next task goes on.
- **Report for an AI agent**: each failure gets a folder in `records/errors/` with screenshots and `report.md`. Paste `report.md`
  and attach `screen_at_failure.png`. Folders are removed after 30 days.
- **Proof**: of each task that went through, the last screens before it went back to the home page (`home_step` in the
  settings) are in `records/proof/`, also for 30 days.
- **Check**: "ok" only means that all steps went through, so after that the runner looks in the game (`runner/check.py`).
  Where to look and what means done is in the bot's repo, `assets/checks.json`; this repo opens that page, reads it
  without pressing anything on it until two readings in a row agree (at most 4), and decides. *done*: every rule matches
  in both (已驗收 in the portal). *left*: the game shows that something is left, so the task counts as failed, is tried once more, and gets a report. *unknown*:
  anything else, such as a page that did not open (未驗收). A step in `none` that says there is no such thing today, for
  example no event, also counts as done. Only what was seen counts as done. Tasks that must not be done
  twice are judged by what the bot itself saw (`seen`, `less`), so `--verify` cannot check those afterwards. `--verify`
  opens the game, writes what it finds to today's results, closes the game, and tries nothing again.
- What the player has (stones, money, AP, tickets, event tokens held and needed) is read once after all tasks, before the
  game is closed, and shown in the portal with that time. Where to look is in the bot's repo, `assets/status.json`;
  `runner/status.py` reads it. Blue Archive's own `tasks/status.py` does it after its checks. A number that cannot be
  read keeps its older value and time, and never makes a run fail.
- **History**: `records/runs.db` (SQLite), log in `records/<name>.log`. Nothing in `records/` goes to git.
- **Exit code**: 0 all tasks ok, 1 some failed, 2 could not run, 3 stopped from the portal.
- It does not start while the Blue Archive bot is running, because both use MuMu instance 0. Between tasks it checks again
  and stops if that bot was started. The scheduler is what stops and starts that bot.
- Not supported yet: tasks that need the bot's Python agent (BrownDust2: 無限抽抽樂).

### Scheduler

```bash
.venv/Scripts/python -m scheduler             # keep this running, Ctrl+C stops it
.venv/Scripts/python -m scheduler --status    # what is planned, last results
```

- **Time**: `daily_time` under `[schedule]` in `bots/<name>.toml`, in this PC's time. Changes are picked up without a restart.
  Pick a time after the game's daily reset.
- **Missed time**: if the PC was off or in use by another bot, the run starts as soon as it can.
- **Once a day**: a full run counts, also one you started by hand. `--only` runs do not count. A run with failed tasks is
  not repeated, because each task was already tried twice. A run that could not finish (emulator, crash, restart of the PC)
  is tried again after 15 minutes or more, at most 3 runs in total.
- **Blue Archive**: the scheduler waits until that bot has no task to do, stops it through its portal, closes its game, does
  the runs, and starts it again. It never stops it in the middle of a task (its log tells when
  a task is over, its API says so too early), so while Blue Archive is stuck or waits for
  maintenance, the others wait too. A Blue Archive bot that you stopped yourself stays stopped;
  the scheduler only makes sure for 5 minutes that it is not just starting.
- **Blue Archive twice a day**: at each of `daily_times` in `blue_archive.toml` the scheduler starts that bot if it is off, and
  has the portal open its program if that is closed. The bot does what is due. When its next task is more than 15 minutes
  away (or it has been on for more than 90 minutes while idle), the scheduler stops it and closes its game until the next of
  these times, also when you started it yourself. If you stop it, it stays off until the next one. If the PC was off at that
  time, it starts as soon as it can. If it ends with a problem, such as a game that hangs on a black screen, its game is
  closed and it starts again, 3 times for each of its times.
- **Check of Blue Archive**: after it stopped that bot and before it closes the game, the scheduler has the game checked
  (`runner/ba_check.py`, about 5 minutes). `tasks/check.py` in that bot's repo opens the pages and reads them, the same rules decide.
  What is left is shown as failed, but not tried again. By hand, with the game open and the bot stopped:
  `python -m runner.ba_check`. The log and pictures are in `records/ba_checks/`.
- **Requests of the portal**: in the tables `request` and `state` of `records/runs.db`. Only the scheduler carries them out, so
  two bots never use the emulator at once. (While it is closed, the portal starts and stops Blue Archive.) A run that was
  stopped or taken back there does not start again before the next daily time. After the scheduler was off for more than
  10 minutes, requests from before are not done any more.
- **Log**: `records/scheduler.log`.

### Portal

```bash
.venv/Scripts/python -m portal --set-password   # once; also to change it, everyone has to log in again
.venv/Scripts/python -m portal                  # http://127.0.0.1:23400, keep it running, Ctrl+C stops it
```

- **Opens and closes the programs**: the scheduler, and Blue Archive's own program (`gui.py`, without `--run`, so its bot does
  nothing until you start it). Both start closed. What you opened is opened again after a crash or a restart of the PC, but
  the Blue Archive bot itself then waits for you or for its next daily time. After 5 short lives in a row the portal stops trying.
  Closing the scheduler first stops a run and gives the emulator back. Programs that you opened by hand are recognised.
  What they print is in `records/programs/`. The portal itself is opened by the supervisor in `my-tiny-scripts`.
- **Needs the scheduler** for "run now" and "stop" of a bot. Without it those buttons are off, and everything else still works.
- **First page**: today's tasks of all bots, those that need a look first. Click a BrownDust2 task to see what the bot saw.
- **Two layouts** of the same pages: `style.css` is the one for phones, and from 1100 pixels wide `wide.css` comes on top of
  it: a menu with all bots on the left, a column for each bot on the first page, tasks as a table.
- **Today** begins at the bot's daily time, as for the scheduler. For Blue Archive, at the first of its times.
- **Only some tasks**: opens and closes the game around them, and does not count as the daily run.
- **Settings**: changes only the values in `bots/<name>.toml`, comments stay. The runner's check comes first, and nothing is
  saved when it finds a problem. The last 50 versions are in `records/settings-backup/`. The order of tasks can only be
  changed in the file.
- **Errors**: failed tasks with their report and screenshots, and runs that could not finish with their part of the log.
  The button copies all of it for an AI agent.
- **Blue Archive**: shows what it does now and next, and starts or stops its bot. The scheduler does that, or the
  portal itself while the scheduler is closed. Its API does not
  tell what a task did, so the results come from its log (`runner/ba_log.py`) and from the check in the game. Settings and more are in its own portal. A bot that you start in its own
  portal goes around the scheduler; the runner notices it before its next task and stops.
- **Access**: it only listens on this PC (127.0.0.1), and every page needs the password. Wrong passwords make it wait
  longer and longer. Do not open its port in the firewall or router. From elsewhere, use
  https://happy-farm.methst.com: a Cloudflare Tunnel (`cloudflared` on this PC) brings it here, after the Cloudflare
  Access login. The same tunnel opens Blue Archive's own portal at https://ba-bot.methst.com. Its settings are in `~/.cloudflared/happy-farm.yml`; `cloudflared` also refuses visitors without that login.
- The password's hash is in `records/portal.json`. Lost it? Set a new one.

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
