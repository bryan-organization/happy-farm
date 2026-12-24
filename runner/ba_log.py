"""What the Blue Archive bot did, from its log. Its API only tells what comes next, not what a task did or whether
it is over: some tasks choose their next time and then go on, and the API already says that nothing is left to do."""
import re
from datetime import datetime, timedelta
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent.parent / "blue-archive-bot" / "log"
LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+ \| (\w+) \| (.*)")
START = re.compile(r"Scheduler: Start task `(\w+)`")
OPENED = "Start scheduler loop"  # the bot was started; whatever ran before that is over
END = re.compile(r"Scheduler: End task `(\w+)`")
DELAY = re.compile(r"Delay task `(\w+)` to (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
NOISE = re.compile(r"No digit|Saving error|If you are playing by hand|Error notify is not supported")
SOON = timedelta(minutes=35)  # a task that is put off for this long did not finish, it tries again

_seen: dict[Path, tuple[tuple, list]] = {}


def _read(path: Path) -> list[tuple[datetime, str, str]]:
    """The lines that matter. The file is large and pages ask often, so it is read again only when it grew."""
    try:
        stat = path.stat()
        if path not in _seen or _seen[path][0] != (stat.st_size, stat.st_mtime_ns):
            text = path.read_text(encoding="utf-8", errors="replace")
            found = [m.groups() for m in map(LINE.match, text.splitlines()) if m]
            _seen[path] = (stat.st_size, stat.st_mtime_ns), [
                (datetime.fromisoformat(when), level, message.strip()) for when, level, message in found
                if level in ("WARNING", "ERROR", "CRITICAL") or message.startswith(("Scheduler: ", "Delay task ", OPENED))]
        return _seen[path][1]
    except OSError:
        return []


def in_a_task(log_folder: Path | None = None) -> bool:
    """Whether the newest task has no end yet. Only says something while the bot is on."""
    files = sorted((log_folder or FOLDER).glob("????-??-??_aas.txt"))
    # The newest name is not enough: a bot that was on over midnight writes to the file of the day before
    for _, _, message in reversed(_read(max(files, key=lambda f: f.stat().st_mtime))) if files else ():
        if START.match(message):
            return True
        if END.match(message) or message.startswith(OPENED):
            return False
    return False


def runs(log_folder: Path, since: datetime) -> dict[str, list[dict]]:
    """Every run of each task since then, oldest first.

    status: done (it chose its next time itself, that is all the bot knows), again (it tries again soon),
    failed (an error, or it ended without a result), open (the log has no end of it)."""
    # A file has the date on which the bot was started, and it may have been on for days
    files = sorted(log_folder.glob("????-??-??_aas.txt"))
    recent = [f for f in files if f.name[:10] >= f"{since:%Y-%m-%d}"]
    older = [f for f in files if f not in recent][-1:]
    found: dict[str, list[dict]] = {}
    current = None
    for when, level, message in sorted((line for f in older + recent for line in _read(f)), key=lambda line: line[0]):
        if when < since:
            continue
        if message.startswith(OPENED):
            current = None
        elif match := START.match(message):
            current = {"task": match[1], "started": when, "ended": None, "next": None, "warnings": [], "errors": []}
            found.setdefault(match[1], []).append(current)
        elif current is None:
            continue
        elif END.match(message):
            current["ended"] = when
            current = None
        elif match := DELAY.match(message):
            if match[1] == current["task"]:
                current["next"] = datetime.fromisoformat(match[2])
        elif level in ("WARNING", "ERROR", "CRITICAL") and not NOISE.match(message):
            kind = current["warnings" if level == "WARNING" else "errors"]
            if message not in kind:
                kind.append(message)
    for run in (r for all_runs in found.values() for r in all_runs):
        if run["ended"] is None:
            run["status"] = "open"
        elif run["errors"] or run["next"] is None:
            run["status"] = "failed"
        else:
            run["status"] = "again" if run["next"] - run["ended"] <= SOON else "done"
    return found
