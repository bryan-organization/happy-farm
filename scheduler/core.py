"""Decides what to do next. One tick is one decision; __main__ repeats it."""
import logging
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from runner import blue_archive
from runner.config import ROOT, Bot, ConfigError, load_bot
from runner.emulator import MuMu
from runner.farm import emulator_in_use
from runner.records import Records

log = logging.getLogger("scheduler")

MAX_ERRORS = 3                              # runs a day that could not finish
RETRY_AFTER = timedelta(minutes=15)
RUN_LIMIT_SECONDS = 3 * 3600                # the runner has its own limits, this is for a runner that hangs
OFF_FOR = timedelta(minutes=5)              # after login or a crash, the supervisor needs time to open that bot
GIVE_BACK_LIMIT = timedelta(hours=1)        # after that, leave the Blue Archive bot as the user has it


def load_bots(root: Path = ROOT) -> list[Bot]:
    """Read again on every tick, so a change of settings needs no restart."""
    bots = []
    for path in sorted((root / "bots").glob("*.toml")):
        try:
            bots.append(load_bot(path.stem, root))
        except (ConfigError, KeyError, ValueError) as error:
            _once(f"{path.name}: settings problem, this bot is skipped: {error}")
    return bots


_said: dict[str, datetime] = {}


def _once(message: str, every: timedelta = timedelta(hours=1)) -> None:
    """Logs a message that would repeat on every tick only once an hour."""
    if datetime.now() - _said.get(message, datetime.min) > every:
        _said[message] = datetime.now()
        log.warning(message)


def last_due(bot: Bot, now: datetime) -> datetime:
    today = datetime.combine(now.date(), bot.daily_time)
    return today if today <= now else today - timedelta(days=1)


def is_due(bot: Bot, records: Records, now: datetime) -> bool:
    if bot.daily_time is None:
        return False
    statuses = records.full_runs_since(bot.id, last_due(bot, now))
    if any(s in ("ok", "failed", "running") for s in statuses):
        return False  # done: failed tasks were already retried and have a report
    if len(statuses) >= MAX_ERRORS:
        _once(f"{bot.name}: {len(statuses)} runs could not finish, no more tries until the next daily time")
        return False
    return True


def run_in_process(bot: Bot) -> int:
    """A process of its own, so a crash in MaaFramework cannot stop the scheduler."""
    process = subprocess.Popen([sys.executable, "-m", "runner", bot.id], cwd=ROOT)
    try:
        return process.wait(RUN_LIMIT_SECONDS)
    except subprocess.TimeoutExpired:
        log.error("%s: the runner hangs, stopping it", bot.name)
        return -1
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


class Scheduler:
    def __init__(self, records: Records, bots=load_bots, run=run_in_process, ba=blue_archive, close_ba_game=None):
        self.records, self.bots, self.run, self.ba = records, bots, run, ba
        self.close_ba_game = close_ba_game or (lambda: MuMu(ba.EMULATOR).stop_package(ba.PACKAGE))
        self.not_before: dict[str, datetime] = {}
        self.off_since: datetime | None = None
        self.holding = False  # this scheduler stopped the Blue Archive bot
        # A file, so that a scheduler that was killed still gives the emulator back when it starts again
        self.borrowed = records.folder / "blue_archive_stopped"

    def tick(self) -> None:
        now = datetime.now()
        free = [b for b in self.bots() if not emulator_in_use(self.records.folder, b.emulator_index)]
        for bot in free:
            self.records.close_dead_runs(bot.id)  # for example, the PC restarted in the middle of a run
        due = [b for b in free
               if self.not_before.get(b.id, now) <= now and is_due(b, self.records, now)]
        for bot in due:
            if bot.emulator_index == self.ba.EMULATOR and not self.borrow():
                continue
            self.start(bot)
        self.give_back()

    def start(self, bot: Bot) -> None:
        log.info("%s: starting the daily run", bot.name)
        code = self.run(bot)
        if code in (0, 1):
            log.info("%s: %s", bot.name, "all tasks ok" if code == 0 else "finished, some tasks failed")
            return
        self.not_before[bot.id] = datetime.now() + RETRY_AFTER
        log.error("%s: could not finish (code %s), next try not before %s", bot.name, code,
                  self.not_before[bot.id].strftime("%H:%M"))

    def borrow(self) -> bool:
        """Gets the emulator from the Blue Archive bot, but never in the middle of its tasks."""
        state = self.ba.state()
        if state in (self.ba.CLOSED, self.ba.STOPPED):
            if self.holding:
                return True
            self.off_since = self.off_since or datetime.now()
            if datetime.now() - self.off_since >= OFF_FOR:
                return True
            _once("The Blue Archive bot is off, making sure it is not just starting")
            return False
        self.off_since = None
        if state == self.ba.BUSY:
            _once("Waiting until the Blue Archive bot has finished its tasks")
            return False
        log.info("The Blue Archive bot is idle, stopping it for now")
        self.borrowed.touch()
        if not self.ba.stop():
            log.error("The Blue Archive bot does not stop, trying again later")
            return False
        self.holding = True
        try:
            self.close_ba_game()  # frees memory; its bot opens the game again
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("Could not close Blue Archive: %s", error)
        return True

    def give_back(self) -> None:
        if not self.borrowed.exists() or emulator_in_use(self.records.folder, self.ba.EMULATOR):
            return
        state = self.ba.state()
        if state in (self.ba.IDLE, self.ba.BUSY) or (state == self.ba.STOPPED and self.ba.start()):
            log.info("The Blue Archive bot is running again")
            self.borrowed.unlink()
            self.holding, self.off_since = False, None
        elif datetime.now() - datetime.fromtimestamp(self.borrowed.stat().st_mtime) > GIVE_BACK_LIMIT + timedelta(
                seconds=RUN_LIMIT_SECONDS):
            log.error("The Blue Archive bot could not be started again, start it in its portal")
            self.borrowed.unlink()
            self.holding = False
        else:
            _once("The Blue Archive bot does not start yet, trying again")

    def forever(self, seconds: int = 30) -> None:
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("Unexpected problem, going on")
            time.sleep(seconds)


def status(records: Records, now: datetime) -> list[str]:
    lines = [f"Blue Archive bot: {blue_archive.state()}"]
    for bot in load_bots():
        run, _ = records.last_run(bot.id, full_only=True)
        last = f"last full run {run['started']} {run['status']} {run['message']}".rstrip() if run else "never ran"
        if bot.daily_time is None:
            plan = "not scheduled"
        elif is_due(bot, records, now):
            plan = "due now"
        else:
            plan = f"next run {last_due(bot, now) + timedelta(days=1):%Y-%m-%d %H:%M}"
        lines.append(f"{bot.name} ({bot.id}): {plan}; {last}")
    return lines
