"""History of runs in SQLite, and one folder per failure."""
import json
import logging
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image

from .config import Bot, Task
from .session import Outcome

log = logging.getLogger("runner")

SCHEMA = """
create table if not exists run (
    id integer primary key, bot text not null, started text not null, ended text,
    status text not null, message text not null default '');
create table if not exists task_run (
    id integer primary key, run_id integer not null references run(id), task text not null,
    attempt integer not null, started text not null, seconds real, status text not null,
    reason text not null default '', last_node text not null default '', error_dir text not null default '',
    proof_dir text not null default '', checked text not null default '', evidence text not null default '');
create table if not exists request (
    id integer primary key, created text not null, target text not null, action text not null,
    tasks text not null default '[]', status text not null default 'waiting', message text not null default '');
create table if not exists ba_check (
    id integer primary key, created text not null, task text not null, state text not null,
    evidence text not null default '', picture text not null default '');
create table if not exists status (
    id integer primary key, created text not null, bot text not null, found text not null);
create table if not exists state (key text primary key, value text not null, updated text not null);
"""
# run.status: running, ok, failed (some tasks), error (could not go on), stopped (killed or Ctrl+C),
#   cancelled (stopped or skipped in the portal, so the scheduler does not start it again that day).
# run.is_full: 0 when only some tasks were asked for, so it does not count as the daily run.
# task_run.status: running, ok, failed. ok means that all steps went through.
# task_run.checked: what the game showed afterwards, see check.py: done, unknown, or nothing when there is no check.
#   When it shows that something is left, the task is failed. evidence: what was read there.
# task_run.proof_dir: screens the bot saw during a task that is ok, and check.jpg, the page of the check.
# request: what the portal asks the scheduler to do. target is a bot id, blue_archive or scheduler, action is run, start or stop,
#   tasks is empty for a full run. status: waiting, done, refused.
# ba_check: what the game showed after the Blue Archive bot was done, see ba_check.py. state: done, left, unknown.
# status: what the player had then, as json, see status.py. A name that is missing could not be read that time.
# state: what the scheduler tells the portal, see scheduler/core.py, and what the portal keeps open, see portal/programs.py.


def now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


class Records:
    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self.errors, self.proofs = folder / "errors", folder / "proof"
        self.db = sqlite3.connect(folder / "runs.db", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")  # the portal can read while a run writes
        self.db.executescript(SCHEMA)
        for table, column, kind in (("run", "is_full", "integer not null default 0"),
                                    ("run", "stop_asked", "integer not null default 0"),
                                    *(("task_run", c, "text not null default ''") for c in ("proof_dir", "checked", "evidence"))):
            if column not in [c["name"] for c in self.db.execute(f"pragma table_info({table})")]:
                try:
                    self.db.execute(f"alter table {table} add column {column} {kind}")
                except sqlite3.OperationalError as error:
                    if "duplicate column" not in str(error):  # another process was first
                        raise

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

    def ask_stop(self, bot_id: str) -> bool:
        """The runner looks at this about twice a second. False when no run of this bot is on."""
        return self.db.execute("update run set stop_asked=1 where bot=? and status='running'", (bot_id,)).rowcount > 0

    def stop_asked(self, run_id: int) -> bool:
        return bool(self.db.execute("select stop_asked from run where id=?", (run_id,)).fetchone()[0])

    def skip_day(self, bot_id: str) -> None:
        self.db.execute("insert into run (bot, started, ended, status, message, is_full) "
                        "values (?,?,?,'cancelled','skipped by the user',1)", (bot_id, now(), now()))

    def ask(self, target: str, action: str, tasks: list[str] = ()) -> int:
        return self.db.execute("insert into request (created, target, action, tasks) values (?,?,?,?)",
                               (now(), target, action, json.dumps(list(tasks), ensure_ascii=False))).lastrowid

    def waiting_requests(self) -> list[sqlite3.Row]:
        return self.db.execute("select * from request where status='waiting' order by id").fetchall()

    def end_request(self, request_id: int, status: str, message: str = "") -> None:
        self.db.execute("update request set status=?, message=? where id=?", (status, message, request_id))

    def set_state(self, key: str, value: str) -> None:
        self.db.execute("insert or replace into state values (?,?,?)", (key, value, now()))

    def get_state(self, key: str) -> tuple[str, datetime | None]:
        row = self.db.execute("select * from state where key=?", (key,)).fetchone()
        return (row["value"], datetime.fromisoformat(row["updated"])) if row else ("", None)

    def start_task(self, run_id: int, task: str, attempt: int) -> int:
        return self.db.execute("insert into task_run (run_id, task, attempt, started, status) "
                               "values (?,?,?,?,'running')", (run_id, task, attempt, now())).lastrowid

    def end_task(self, row: int, outcome: Outcome, error_dir: str = "", proof_dir: str = "", checked: str = "",
                 evidence: str = "") -> None:
        self.db.execute("update task_run set seconds=?, status=?, reason=?, last_node=?, error_dir=?, proof_dir=?, "
                        "checked=?, evidence=? where id=?",
                        (round(outcome.seconds, 1), "ok" if outcome.ok else "failed", outcome.reason,
                         outcome.last_node, error_dir, proof_dir, checked, evidence, row))

    def newest_try(self, bot_id: str, task: str, since: datetime) -> sqlite3.Row | None:
        """The row the portal shows for that task: a later try that failed does not take away an earlier one that is ok."""
        return self.db.execute(
            "select t.* from task_run t join run r on r.id=t.run_id where r.bot=? and t.task=? and t.started>=? "
            "and t.status in ('ok', 'failed') order by t.status='ok' desc, t.id desc limit 1",
            (bot_id, task, since.isoformat(sep=" ", timespec="seconds"))).fetchone()

    def set_check(self, row: int, status: str, reason: str, found, proof_dir: str, error_dir: str) -> None:
        self.db.execute("update task_run set status=?, reason=?, checked=?, evidence=?, proof_dir=?, error_dir=? where id=?",
                        (status, reason, found.state, found.evidence, proof_dir, error_dir, row))

    def add_ba_check(self, task: str, state: str, evidence: str, picture: str) -> None:
        self.db.execute("insert into ba_check (created, task, state, evidence, picture) values (?,?,?,?,?)",
                        (now(), task, state, evidence, picture))

    def ba_checks(self, since: datetime) -> dict[str, sqlite3.Row]:
        """The newest check of each task."""
        return {r["task"]: r for r in self.db.execute("select * from ba_check where created>=? order by id",
                                                      (since.isoformat(sep=" ", timespec="seconds"),))}

    def add_status(self, bot_id: str, found: dict[str, dict]) -> None:
        if found:
            self.db.execute("insert into status (created, bot, found) values (?,?,?)",
                            (now(), bot_id, json.dumps(found, ensure_ascii=False)))

    def newest_status(self, bot_id: str | list[str]) -> dict[str, dict]:
        """The newest reading of each number, with when that was. Accepts one bot id or sibling bot ids sharing a game."""
        bots = [bot_id] if isinstance(bot_id, str) else list(bot_id)
        if not bots:
            return {}
        marks = ",".join("?" * len(bots))
        found: dict[str, dict] = {}
        for row in self.db.execute(f"select * from status where bot in ({marks}) order by id desc limit 120", bots):
            for name, value in json.loads(row["found"]).items():
                found.setdefault(name, {**value, "when": row["created"]})
        return found

    def event_peaks(self, bot_ids: str | list[str]) -> dict[tuple[str, str], int]:
        """Highest shop `need` ever seen for each (token_name, until) across the given bot ids."""
        bots = [bot_ids] if isinstance(bot_ids, str) else list(bot_ids)
        if not bots:
            return {}
        marks = ",".join("?" * len(bots))
        peaks: dict[tuple[str, str], int] = {}
        for row in self.db.execute(f"select found from status where bot in ({marks}) order by id desc limit 400", bots):
            for name, value in json.loads(row["found"]).items():
                if not isinstance(value, dict) or value.get("value") is None:
                    continue
                until, need = value.get("until"), value.get("need")
                if until and isinstance(need, int) and not isinstance(need, bool):
                    key = (name, until)
                    if need > peaks.get(key, -1):
                        peaks[key] = need
        return peaks

    def last_run(self, bot_id: str, full_only: bool = False):
        run = self.db.execute("select * from run where bot=? and is_full>=? order by id desc limit 1",
                              (bot_id, int(full_only))).fetchone()
        rows = self.db.execute("select * from task_run where run_id=? order by id", (run["id"],)).fetchall() if run else []
        return run, rows

    def remove_old(self, days: int = 30) -> None:
        limit = datetime.now() - timedelta(days=days)
        for folder in (*self.errors.glob("*"), *self.proofs.glob("*"), *(self.folder / "ba_checks").glob("*")):
            if folder.is_dir() and datetime.fromtimestamp(folder.stat().st_mtime) < limit:
                shutil.rmtree(folder, ignore_errors=True)

    def save_proof(self, bot: Bot, task: Task, outcome: Outcome, page: list) -> str:
        """For people to look at, so smaller than the pictures of a failure. page: what the check saw."""
        if not outcome.proof and not page:
            return ""
        folder = self.proofs / f"{datetime.now():%Y-%m-%d_%H%M%S}_{bot.id}_{task.name}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for name, image in [("check.jpg", image) for _, image in page] + [
                    (f"{i}_{seconds:.0f}s.jpg", image) for i, (seconds, image) in enumerate(outcome.proof, 1)]:
                Image.fromarray(image[:, :, ::-1].copy()).save(folder / name, quality=80)
        except OSError as error:  # never worth failing a task for
            log.warning("Could not keep the screens of %s: %s", task.name, error)
            return ""
        return str(folder)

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
             + ("" if s.found else "  (nothing expected appeared after it)")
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
