"""Reads bots/<id>.toml and the bot's own assets/interface.json."""
import json
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_REPEAT_TIMES = 5
UNTIL_DONE = "until_done"


class ConfigError(Exception):
    pass


@dataclass
class Task:
    name: str
    entry: str
    override: dict
    limit_seconds: int
    enabled: bool = True
    options: dict = field(default_factory=dict)
    check: dict = field(default_factory=dict)  # how to see in the game whether it was done, see check.py


@dataclass
class Repeat:
    times: int | str
    tasks: list[str]
    claim_task: str = ""
    exchange_task: str = ""
    stop_when_event_done: bool = True
    min_buffer_minutes: int = 60


@dataclass
class Bot:
    id: str
    name: str
    repo: Path
    package: str
    resources: list[Path]
    emulator_index: int
    stop_packages: list[str]
    start_task: str
    end_task: str
    retries: int
    tasks: list[Task]
    daily_time: time | None = None  # when the scheduler starts it, None = never
    home_step: str = ""             # the step that brings the game back to its home page
    status: dict = field(default_factory=dict)  # where to read what the player has, see status.py
    close_after: list[str] = field(default_factory=list)  # apps closed after every run, such as a VPN
    run_limit_seconds: int | None = None  # overrides scheduler's RUN_LIMIT_SECONDS for long runs
    repeat: Repeat | None = None          # optional multi-round loop (e.g. event farming)

    def task(self, name: str) -> Task:
        return next(t for t in self.tasks if t.name == name)


def merge(target: dict, extra: dict) -> None:
    """Later values win, field by field, as MaaFramework's own launchers do."""
    for node, fields in extra.items():
        target.setdefault(node, {}).update(fields)


def build_override(interface: dict, task: dict, chosen: dict) -> tuple[dict, dict]:
    """Returns the pipeline override and the options in effect."""
    override: dict = {}
    merge(override, task.get("pipeline_override", {}))
    names = task.get("option", [])
    unknown = set(chosen) - set(names)
    if unknown:
        raise ConfigError(f"{task['name']}: no such option {sorted(unknown)}, available: {names}")
    in_effect = {}
    for name in names:
        cases = {c["name"]: c for c in interface["option"][name]["cases"]}
        pick = chosen.get(name, next(iter(cases)))  # the first case is the default
        if pick not in cases:
            raise ConfigError(f"{task['name']}: {name} cannot be {pick!r}, choose from {list(cases)}")
        merge(override, cases[pick].get("pipeline_override", {}))
        in_effect[name] = pick
    return override, in_effect


def load_bot(bot_id: str, root: Path = ROOT, path: Path | None = None) -> Bot:
    """path: other settings to try instead of the saved ones."""
    path = path or root / "bots" / f"{bot_id}.toml"
    if not path.is_file():
        raise ConfigError(f"No settings file {path}")
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    repo = (root / raw["repo"]).resolve()
    interface_path = repo / "assets" / "interface.json"
    if not interface_path.is_file():
        raise ConfigError(f"Cannot find {interface_path}")
    interface = json.loads(interface_path.read_text(encoding="utf-8-sig"))
    known = {t["name"]: t for t in interface["task"]}
    checks_path = repo / "assets" / "checks.json"
    checks = json.loads(checks_path.read_text(encoding="utf-8-sig")) if checks_path.is_file() else {}
    status_path = repo / "assets" / "status.json"
    status = json.loads(status_path.read_text(encoding="utf-8-sig")) if status_path.is_file() else {}

    tasks = []
    for item in raw["task"]:
        name = item["name"]
        if name not in known:
            raise ConfigError(f"No task {name!r} in the bot, available: {list(known)}")
        override, options = build_override(interface, known[name], item.get("options", {}))
        limit = item.get("limit_seconds", raw.get("task_limit_seconds", 300))
        tasks.append(Task(name, known[name]["entry"], override, limit, item.get("enabled", True), options,
                          checks.get(name, {})))

    names = [t.name for t in tasks]
    for key in ("start_task", "end_task"):
        if raw[key] not in names:
            raise ConfigError(f"{key} {raw[key]!r} is not in the task list")
    if len(names) != len(set(names)):
        raise ConfigError("A task is listed twice")

    resources = [Path(p.replace("{PROJECT_DIR}", str(interface_path.parent)))
                 for p in interface["resource"][0]["path"]]
    emulator = raw.get("emulator", {})
    schedule = raw.get("schedule", {})
    try:
        daily = time.fromisoformat(schedule["daily_time"]) if schedule.get("enabled", True) and schedule else None
    except (KeyError, ValueError, TypeError):
        raise ConfigError('[schedule] needs daily_time = "HH:MM"')

    run_limit = raw.get("run_limit_seconds")
    if run_limit is not None and (not isinstance(run_limit, int) or isinstance(run_limit, bool) or run_limit < 60):
        raise ConfigError("run_limit_seconds must be an integer >= 60")

    repeat = None
    if "repeat" in raw:
        rep = raw["repeat"]
        if not isinstance(rep, dict):
            raise ConfigError("[repeat] must be a table")
        times = rep.get("times")
        valid_times = (times == UNTIL_DONE
                       or (isinstance(times, int) and not isinstance(times, bool) and 0 <= times <= MAX_REPEAT_TIMES))
        if not valid_times:
            raise ConfigError(f"[repeat].times must be 0..{MAX_REPEAT_TIMES} or {UNTIL_DONE!r}")
        rep_tasks = rep.get("tasks")
        if not isinstance(rep_tasks, list) or not rep_tasks or not all(isinstance(n, str) for n in rep_tasks):
            raise ConfigError("[repeat].tasks must be a non-empty list of task names")
        claim_task = rep.get("claim_task", "")
        exchange_task = rep.get("exchange_task", "")
        for name in (*rep_tasks, *filter(None, (claim_task, exchange_task))):
            if name not in names:
                raise ConfigError(f"[repeat] refers to unknown task {name!r}")
            if name in (raw["start_task"], raw["end_task"]):
                raise ConfigError(f"[repeat] cannot include {name!r}")
        min_buffer = rep.get("min_buffer_minutes", 60)
        if not isinstance(min_buffer, int) or isinstance(min_buffer, bool) or min_buffer < 0:
            raise ConfigError("[repeat].min_buffer_minutes must be an integer >= 0")
        stop_done = rep.get("stop_when_event_done", True)
        if not isinstance(stop_done, bool):
            raise ConfigError("[repeat].stop_when_event_done must be a boolean")
        if times == UNTIL_DONE and not stop_done:
            raise ConfigError(f"[repeat].times = {UNTIL_DONE!r} requires stop_when_event_done = true")
        repeat = Repeat(times, list(rep_tasks), claim_task, exchange_task, stop_done, min_buffer)

    return Bot(bot_id, raw["name"], repo, raw["package"], resources, emulator.get("index", 0),
               emulator.get("stop_packages", []), raw["start_task"], raw["end_task"],
               raw.get("retries", 1), tasks, daily, raw.get("home_step", ""), status,
               emulator.get("close_after", []), run_limit, repeat)


def next_other_schedule(root: Path, now: datetime, emulator_index: int,
                        exclude_id: str = "") -> tuple[datetime, str] | None:
    """Earliest upcoming scheduled run of another bot on the same emulator (including Blue Archive on emulator 0)."""
    upcoming: list[tuple[datetime, str]] = []

    def add(clock: time, label: str) -> None:
        when = datetime.combine(now.date(), clock)
        if when < now:
            when += timedelta(days=1)
        upcoming.append((when, label))

    bots_dir = root / "bots"
    if bots_dir.is_dir():
        for path in sorted(bots_dir.glob("*.toml")):
            if path.stem == exclude_id:
                continue
            try:
                raw = tomllib.loads(path.read_text(encoding="utf-8"))
                if raw.get("emulator", {}).get("index", 0) != emulator_index:
                    continue
                schedule = raw.get("schedule", {})
                if schedule and schedule.get("enabled", True) and "daily_time" in schedule:
                    add(time.fromisoformat(schedule["daily_time"]), raw.get("name", path.stem))
            except (OSError, ValueError, TypeError, KeyError):
                continue

    if emulator_index == 0:
        ba_file = root / "blue_archive.toml"
        if ba_file.is_file():
            try:
                ba = tomllib.loads(ba_file.read_text(encoding="utf-8"))
                if ba.get("enabled"):
                    for entry in ba.get("daily_times", []):
                        add(time.fromisoformat(entry), "Blue Archive")
            except (OSError, ValueError, TypeError, KeyError):
                pass

    return min(upcoming, key=lambda item: item[0], default=None)
