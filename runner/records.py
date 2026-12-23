"""History of runs in SQLite, and one folder per failure."""
import json
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image

from .config import Bot, Task
from .session import Outcome

SCHEMA = """
create table if not exists run (
    id integer primary key, bot text not null, started text not null, ended text,
    status text not null, message text not null default '');
create table if not exists task_run (
    id integer primary key, run_id integer not null references run(id), task text not null,
    attempt integer not null, started text not null, seconds real, status text not null,
    reason text not null default '', last_node text not null default '', error_dir text not null default '');
"""
# run.status: running, ok, failed (some tasks), error (could not go on), stopped (killed or by the user).
# run.is_full: 0 when only some tasks were asked for, so it does not count as the daily run.
# task_run.status: running, ok, failed.


def now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


class Records:
    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self.errors = folder / "errors"
        self.db = sqlite3.connect(folder / "runs.db", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")  # the portal can read while a run writes
        self.db.executescript(SCHEMA)
        if "is_full" not in [c["name"] for c in self.db.execute("pragma table_info(run)")]:
            self.db.execute("alter table run add column is_full integer not null default 0")

    def close_dead_runs(self, bot_id: str) -> None:
        """Only call this when no runner of this bot can be alive."""
        self.db.execute("update run set status='stopped', message='ended without a result' "
                        "where bot=? and status='running'", (bot_id,))
        self.db.execute("update task_run set status='failed', reason='the runner ended during this task' "
                        "where status='running' and run_id in (select id from run where bot=?)", (bot_id,))

    def start_run(self, bot_id: str, full: bool = True) -> int:
        self.close_dead_runs(bot_id)  # the lock allows one runner per emulator
        return self.db.execute("insert into run (bot, started, status, is_full) values (?,?,'running',?)",
                               (bot_id, now(), int(full))).lastrowid

    def full_runs_since(self, bot_id: str, when: datetime) -> list[str]:
        """The status of each full run started since then, oldest first."""
        return [r["status"] for r in self.db.execute(
            "select status from run where bot=? and is_full=1 and started>=? order by id",
            (bot_id, when.isoformat(sep=" ", timespec="seconds")))]

    def end_run(self, run_id: int, status: str, message: str = "") -> None:
        self.db.execute("update run set ended=?, status=?, message=? where id=?",
                        (now(), status, message, run_id))

    def start_task(self, run_id: int, task: str, attempt: int) -> int:
        return self.db.execute("insert into task_run (run_id, task, attempt, started, status) "
                               "values (?,?,?,?,'running')", (run_id, task, attempt, now())).lastrowid

    def end_task(self, row: int, outcome: Outcome, error_dir: str = "") -> None:
        self.db.execute("update task_run set seconds=?, status=?, reason=?, last_node=?, error_dir=? where id=?",
                        (round(outcome.seconds, 1), "ok" if outcome.ok else "failed", outcome.reason,
                         outcome.last_node, error_dir, row))

    def last_run(self, bot_id: str, full_only: bool = False):
        run = self.db.execute("select * from run where bot=? and is_full>=? order by id desc limit 1",
                              (bot_id, int(full_only))).fetchone()
        rows = self.db.execute("select * from task_run where run_id=? order by id", (run["id"],)).fetchall() if run else []
        return run, rows

    def remove_old(self, days: int = 30) -> None:
        limit = datetime.now() - timedelta(days=days)
        for folder in self.errors.glob("*") if self.errors.is_dir() else []:
            if folder.is_dir() and datetime.fromtimestamp(folder.stat().st_mtime) < limit:
                shutil.rmtree(folder, ignore_errors=True)

    def save_error(self, bot: Bot, task: Task, attempt: int, outcome: Outcome, texts: list) -> Path:
        folder = self.errors / f"{datetime.now():%Y-%m-%d_%H%M%S}_{bot.id}_{task.name}_{attempt}"
        folder.mkdir(parents=True, exist_ok=True)
        images = []
        for i, (seconds, image) in enumerate(outcome.screens, 1):
            last = i == len(outcome.screens)
            name = "screen_at_failure.png" if last else f"screen_{i}.png"
            Image.fromarray(image[:, :, ::-1].copy()).save(folder / name)
            images.append(f"- `{name}`: {seconds:.0f} s")
        (folder / "report.md").write_text(report(bot, task, attempt, outcome, texts, images), encoding="utf-8")
        return folder


def find_nodes(bot: Bot, names: list[str]) -> dict:
    """The bot's own definition of the steps involved, with the file each one is in."""
    found = {}
    for resource in bot.resources:
        for path in sorted((resource / "pipeline").rglob("*.json")):
            try:
                nodes = json.loads(path.read_text(encoding="utf-8-sig"))
            except ValueError:
                continue
            found.update({n: (path, nodes[n]) for n in names if n in nodes})
    return found


def git_version(repo: Path) -> str:
    def git(*args):
        done = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), *args], capture_output=True,
                              text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
        return done.stdout.strip()
    try:
        return git("rev-parse", "--short", "HEAD") + (" with uncommitted changes" if git("status", "--porcelain") else "")
    except OSError:
        return "unknown"


def report(bot: Bot, task: Task, attempt: int, outcome: Outcome, texts: list, images: list[str]) -> str:
    """One text that can be pasted to an AI agent as it is."""
    involved = list(dict.fromkeys([outcome.last_node, *outcome.waiting_for]))
    nodes = find_nodes(bot, involved)
    steps = [f"{s.seconds:7.1f} s  {'ok    ' if s.ok else 'FAILED'}  {s.node}" + (f"  read: {s.text}" if s.text else "")
             for s in outcome.steps[-40:]]
    override = {n: v for n, v in task.override.items() if n in involved}
    lines = [
        f"# {bot.name}: task {task.name} failed (attempt {attempt})", "",
        "Please find the cause and fix the bot. It is a MaaFramework bot: each step looks for something on a",
        "1280x720 screenshot, acts, then waits for one of the steps in its `next` list.", "",
        f"- Time: {now()}", f"- Reason: {outcome.reason}",
        f"- Last step: `{outcome.last_node}`",
        f"- It was waiting for one of: {', '.join(f'`{n}`' for n in outcome.waiting_for) or 'nothing'}",
        f"- Ran for {outcome.seconds:.0f} s, limit {task.limit_seconds} s",
        f"- Options: {json.dumps(task.options, ensure_ascii=False)}",
        f"- Bot folder: `{bot.repo}`, version {git_version(bot.repo)}", "",
        "Rules: never spend paid currency, never press a buy button, and stop instead of guessing when a screen",
        "cannot be read.", "",
        "## Screenshots in this folder", "", *images, "",
        "## Text on the screen when it failed", "", "`[x, y, width, height] text (score)`", "",
        *([f"- {list(box)} {text} ({score:.2f})" for box, text, score in texts] or ["- nothing could be read"]), "",
        "## Steps before the failure", "", "```", *steps, "```", "",
        "## Definition of the steps involved", "",
    ]
    for name, (path, node) in nodes.items():
        lines += [f"`{name}` in `{path.relative_to(bot.repo).as_posix()}`", "", "```json",
                  json.dumps(node, ensure_ascii=False, indent=2), "```", ""]
    if override:
        lines += ["Changed for this task by its options (these win over the definitions above):", "", "```json",
                  json.dumps(override, ensure_ascii=False, indent=2), "```", ""]
    return "\n".join(lines)
