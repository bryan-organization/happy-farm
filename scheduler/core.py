"""Decides what to do next. One tick is one decision; __main__ repeats it."""
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable
from datetime import datetime, timedelta
from datetime import time as clock_time
from pathlib import Path

from runner import ba_check, blue_archive
from runner.config import ROOT, Bot, ConfigError, load_bot
from runner.emulator import MuMu
from runner.farm import close_after, emulator_in_use
from runner.records import Records

log = logging.getLogger("scheduler")

MAX_ERRORS = 3                              # runs a day that could not finish
MAX_BA_RESTARTS = 3                         # after crashes of the Blue Archive bot, for each of its daily times
RETRY_AFTER = timedelta(minutes=15)
RUN_LIMIT_SECONDS = 3 * 3600                # the runner has its own limits, this is for a runner that hangs
OFF_FOR = timedelta(minutes=5)              # after login or a crash, the supervisor needs time to open that bot
GIVE_BACK_LIMIT = timedelta(hours=1)        # after that, leave the Blue Archive bot as the user has it
STOP_LIMIT_SECONDS = 120                    # a runner that was asked to stop is ended after that
FORGET_AFTER = timedelta(minutes=10)        # requests that waited while the scheduler was off for longer
BLUE_ARCHIVE = "blue_archive"               # targets of a request, all others are bot ids
SCHEDULER = "scheduler"
BA_DAY = "blue_archive.day"                 # state: the newest of its daily times that was dealt with
BA_RESTARTS = "blue_archive.restarts"       # state: that daily time, and how often its bot was started again after a crash
BA_CHECKING = "blue_archive.checking"       # state: not empty while its game is being checked
BA_SOON = timedelta(minutes=15)             # that bot stays on when its next task is this near (e.g. 1 min PVP CD, 10 min retry)
BA_MAX_SESSION = timedelta(minutes=90)      # hard cap per session when idle, breaking any short-retry loop
STOPPED = 3                                 # exit code of the runner
RUNNER_CODES = (0, 1, 2, STOPPED)            # it ended by itself, see runner/__main__.py

# Why a bot waits. The portal shows these in the user's language.
WAIT_BUSY, WAIT_OFF, WAIT_NO_STOP, WAIT_EMULATOR = "ba_busy", "ba_off", "ba_does_not_stop", "emulator"
STARTING = "starting"  # until the runner has written its run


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


def blue_archive_times(root: Path = ROOT) -> list[clock_time]:
    """When to start that bot each day, earliest first. Also read again on every tick."""
    try:
        settings = tomllib.loads((root / "blue_archive.toml").read_text(encoding="utf-8"))
        return sorted(clock_time.fromisoformat(t) for t in settings["daily_times"]) if settings["enabled"] else []
    except (OSError, KeyError, ValueError, TypeError) as error:
        _once(f"blue_archive.toml: settings problem, that bot is not started: {type(error).__name__}: {error}")
        return []


def last_due(bot: Bot, now: datetime) -> datetime:
    return last_time(bot.daily_time, now)


def ba_restarts(records: Records) -> int:
    """How often the Blue Archive bot was started again after a crash since the newest of its daily times."""
    day, _, count = records.get_state(BA_RESTARTS)[0].partition("|")
    return int(count) if count and day == records.get_state(BA_DAY)[0] else 0


def set_ba_restarts(records: Records, count: int) -> None:
    records.set_state(BA_RESTARTS, f"{records.get_state(BA_DAY)[0]}|{count}")


def last_time(daily_time: clock_time, now: datetime) -> datetime:
    today = datetime.combine(now.date(), daily_time)
    return today if today <= now else today - timedelta(days=1)


def next_time(daily_times: list[clock_time], now: datetime) -> datetime:
    return min(last_time(t, now) for t in daily_times) + timedelta(days=1)


def next_task(answer: dict) -> datetime | None:
    """When the Blue Archive bot does something again, from the answer of its portal."""
    times = [datetime.fromisoformat(t["next_run"]) for t in answer.get("tasks", {}).get("waiting", {}).get("tasks", [])]
    return min(times, default=None)


def is_due(bot: Bot, records: Records, now: datetime) -> bool:
    if bot.daily_time is None:
        return False
    statuses = records.full_runs_since(bot.id, last_due(bot, now))
    if any(s in ("ok", "failed", "running", "cancelled") for s in statuses):
        return False  # done: failed tasks were already retried and have a report
    if len(statuses) >= MAX_ERRORS:
        _once(f"{bot.name}: {len(statuses)} runs could not finish, no more tries until the next daily time")
        return False
    return True


def run_in_process(bot: Bot, tasks: list[str], stop_asked: Callable[[], bool]) -> int:
    """A process of its own, so a crash in MaaFramework cannot stop the scheduler."""
    command = [sys.executable, "-m", "runner", bot.id, *(["--only", *tasks] if tasks else [])]
    process = subprocess.Popen(command, cwd=ROOT)
    limit = getattr(bot, "run_limit_seconds", None) or RUN_LIMIT_SECONDS
    deadline, stopping = time.monotonic() + limit, False
    try:
        while True:
            try:
                return process.wait(1)
            except subprocess.TimeoutExpired:
                pass
            if stop_asked() and not stopping:
                deadline, stopping = min(deadline, time.monotonic() + STOP_LIMIT_SECONDS), True
            if time.monotonic() > deadline:
                log.error("%s: the runner hangs, stopping it", bot.name)
                return -1
    finally:
        if killed := process.poll() is None:
            process.kill()
            process.wait()
        if killed or process.returncode not in RUNNER_CODES:  # it could not do this itself
            close_after(bot, MuMu(bot.emulator_index))


class Scheduler:
    def __init__(self, records: Records, bots=load_bots, run=run_in_process, ba=blue_archive, close_ba_game=None,
                 ba_times=blue_archive_times, check_ba=ba_check.check):
        self.records, self.bots, self.run, self.ba, self.ba_times = records, bots, run, ba, ba_times
        self.ba_not_before, self.check_ba = datetime.min, check_ba
        self.close_ba_game = close_ba_game or (lambda: MuMu(ba.EMULATOR).stop_package(ba.PACKAGE))
        self.not_before: dict[str, datetime] = {}
        self.off_since: datetime | None = None
        self.ba_started: datetime | None = None  # when the Blue Archive bot was last seen on
        self.holding = False  # this scheduler stopped the Blue Archive bot
        # A file, so that a scheduler that was killed still gives the emulator back when it starts again
        self.borrowed = records.folder / "blue_archive_stopped"
        self.waits: dict[str, str] = {}  # bot id -> why it waits
        self.seen = 0                    # the newest request a tick has looked at

    def tick(self) -> None:
        now = datetime.now()
        waits = {}
        self.watch_blue_archive()
        bots = self.bots()
        free = [b for b in bots if not emulator_in_use(self.records.folder, b.emulator_index)]
        for bot in free:
            self.records.close_dead_runs(bot.id)  # for example, the PC restarted in the middle of a run
        self.do_stops(bots)
        self.do_blue_archive()
        self.start_blue_archive_daily()
        self.restart_blue_archive()
        self.rest_blue_archive()
        for bot in bots:
            if self.quit_asked():
                break
            self.do_stops([bot])  # may have been asked during the run of the bot before
            request = self.request_for(bot)
            if request is None and not (self.not_before.get(bot.id, now) <= now and is_due(bot, self.records, now)):
                continue
            if bot not in free:
                waits[bot.id] = WAIT_EMULATOR
                continue
            if bot.emulator_index == self.ba.EMULATOR:
                reason = self.borrow()
                if reason:
                    waits[bot.id] = reason
                    continue
            self.tell({**waits, bot.id: STARTING})
            self.start(bot, request)
            self.tell(waits)
        self.refuse_unknown(bots)
        self.do_blue_archive()  # may have been asked during the runs
        self.give_back()
        self.tell(waits)

    def tell(self, waits: dict[str, str]) -> None:
        self.waits = waits
        self.records.set_state("waits", json.dumps(waits))

    def watch_blue_archive(self) -> None:
        """Knows for how long that bot has been off, so that a run can often start at once."""
        if self.holding:
            return
        if self.ba.is_off():
            self.off_since = self.off_since or datetime.now()
            self.ba_started = None
        else:
            self.off_since = None
            self.ba_started = self.ba_started or datetime.now()

    def requests(self, target: str, *actions: str) -> list:
        return [r for r in self.records.waiting_requests() if r["target"] == target and r["action"] in actions]

    def quit_asked(self) -> bool:
        """The portal closes the scheduler this way, so that it can stop a run and give the emulator back first."""
        return bool(self.requests(SCHEDULER, "stop"))

    def request_for(self, bot: Bot):
        """The run the user asked for. Asking twice gives one run."""
        waiting = self.requests(bot.id, "run")
        for older in waiting[:-1]:
            self.records.end_request(older["id"], "refused", "replaced by a newer request")
        return waiting[-1] if waiting else None

    def refuse_unknown(self, bots: list[Bot]) -> None:
        known = {BLUE_ARCHIVE, SCHEDULER, *(b.id for b in bots)}
        for request in self.records.waiting_requests():
            if request["target"] not in known:
                self.records.end_request(request["id"], "refused", "no such bot, or its settings have a problem")

    def do_stops(self, bots: list[Bot]) -> None:
        """Stops a run, or takes back one that still waits. It does not start again before its next daily time."""
        for bot in bots:
            stops = self.requests(bot.id, "stop")
            if not stops:
                continue
            log.info("%s: the user asked for a stop", bot.name)
            for request in self.requests(bot.id, "run"):
                if request["id"] < stops[-1]["id"]:
                    self.records.end_request(request["id"], "refused", "taken back by the user")
            self.records.ask_stop(bot.id)
            if is_due(bot, self.records, datetime.now()):
                self.records.skip_day(bot.id)
            for request in stops:
                self.records.end_request(request["id"], "done")

    def do_blue_archive(self) -> None:
        """Only here, so that the user cannot start that bot during a run of another one."""
        waiting = self.requests(BLUE_ARCHIVE, "start", "stop")
        if not waiting:
            return
        for older in waiting[:-1]:
            self.records.end_request(older["id"], "refused", "replaced by a newer request")
        request = waiting[-1]
        if request["action"] == "stop":
            log.info("The user asked to stop the Blue Archive bot")
            self.borrowed.unlink(missing_ok=True)  # it stays off
            self.holding = False
            if daily_times := self.ba_times():
                self.records.set_state(BA_DAY, max(last_time(t, datetime.now()) for t in daily_times).isoformat())
                set_ba_restarts(self.records, MAX_BA_RESTARTS)  # also when it had crashed
            done = self.ba.is_off() or self.ba.stop()
            if done:
                self.ba_started = None
            message = "" if done else "the Blue Archive bot does not stop"
        elif emulator_in_use(self.records.folder, self.ba.EMULATOR):
            return  # after the run
        else:
            log.info("The user asked to start the Blue Archive bot")
            state = self.ba.state()
            done = state in (self.ba.IDLE, self.ba.BUSY) or (state == self.ba.STOPPED and self.ba.start())
            message = "" if done else ("its portal is closed" if state == self.ba.CLOSED else "it does not start")
            if done:
                self.borrowed.unlink(missing_ok=True)
                self.holding, self.off_since = False, None
                self.ba_started = self.ba_started or datetime.now()
        self.records.end_request(request["id"], "done" if done else "refused", message)

    def start_blue_archive_daily(self) -> None:
        """Once for each of its times. If the user stops that bot after that, it stays off until the next one."""
        daily_times, now = self.ba_times(), datetime.now()
        if not daily_times or self.quit_asked():
            return
        due = max(last_time(t, now) for t in daily_times).isoformat()
        day, _ = self.records.get_state(BA_DAY)
        if not day:
            self.records.set_state(BA_DAY, due)  # new here: begin with the next one, not at once
            return
        if due <= day or now < self.ba_not_before or emulator_in_use(self.records.folder, self.ba.EMULATOR):
            return
        state, answer = self.ba.details()
        if state == self.ba.CLOSED:
            _once("Blue Archive: its time has come, asking the portal to open its program")
            self.records.set_state(f"program.{BLUE_ARCHIVE}", "on")  # see portal/programs.py
            return
        if state == self.ba.STOPPED:
            log.info("Blue Archive: starting its bot")
            if not self.ba.start():
                log.error("The Blue Archive bot does not start, trying again in 5 minutes")
                self.ba_not_before = now + timedelta(minutes=5)
                return
        elif not answer:
            return  # it does not answer now
        self.borrowed.unlink(missing_ok=True)
        self.holding, self.off_since = False, None
        self.ba_started = self.ba_started or now
        self.records.set_state(BA_DAY, due)

    def restart_blue_archive(self) -> None:
        """That bot ends when it meets a page it does not know, such as a game that hangs on a black screen, and the rest of
        its tasks would wait for its next time. Its game is closed first, or it would meet the same page again."""
        if not self.ba_times() or self.quit_asked() or self.borrowed.exists() or datetime.now() < self.ba_not_before:
            return
        if emulator_in_use(self.records.folder, self.ba.EMULATOR) or not self.records.get_state(BA_DAY)[0]:
            return
        state, answer = self.ba.details()
        if state != self.ba.STOPPED or not self.ba.crashed(answer):
            return
        restarts = ba_restarts(self.records)
        if restarts >= MAX_BA_RESTARTS:
            _once("The Blue Archive bot ended with a problem again, it stays off until its next time")
            return
        set_ba_restarts(self.records, restarts + 1)
        log.error("The Blue Archive bot ended with a problem, starting it again (%s of %s)", restarts + 1, MAX_BA_RESTARTS)
        self.close_game()
        if self.ba.start():
            self.holding, self.off_since = False, None
            self.ba_started = self.ba_started or datetime.now()
        else:
            log.error("The Blue Archive bot does not start, trying again in 5 minutes")
            self.ba_not_before = datetime.now() + timedelta(minutes=5)

    def rest_blue_archive(self) -> None:
        """Between its times that bot is off, so that the others do not have to wait for it."""
        if not self.ba_times() or self.quit_asked() or emulator_in_use(self.records.folder, self.ba.EMULATOR):
            return
        state, answer = self.ba.details()
        if state != self.ba.IDLE:
            return
        now = datetime.now()
        self.ba_started = self.ba_started or now
        too_long = now - self.ba_started >= BA_MAX_SESSION
        following = next_task(answer)
        if not too_long and following and following - now <= BA_SOON:
            return
        if too_long:
            log.warning("Blue Archive: on for over %d minutes, stopping its bot until its next time",
                        int(BA_MAX_SESSION.total_seconds() // 60))
        else:
            log.info("Blue Archive: its tasks are done, stopping its bot until its next time")
        if not self.ba.stop():
            log.error("The Blue Archive bot does not stop, trying again later")
            return
        self.borrowed.unlink(missing_ok=True)
        self.holding, self.off_since, self.ba_started = False, now - OFF_FOR, None  # it is not just starting, a run can begin
        self.check_blue_archive()
        self.close_game()

    def check_blue_archive(self) -> None:
        """Its log only says what it tried. The game is still open, so look there for what was really done."""
        log.info("Blue Archive: checking in the game what was done")
        self.records.set_state(BA_CHECKING, "yes")
        try:
            self.check_ba(self.records, lambda: self.quit_asked() or bool(self.requests(BLUE_ARCHIVE, "start", "stop")))
        except Exception:
            log.exception("The check of Blue Archive had a problem, going on")
        finally:
            self.records.set_state(BA_CHECKING, "")

    def close_game(self) -> None:
        try:
            self.close_ba_game()  # frees memory; its bot opens the game again
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("Could not close Blue Archive: %s", error)

    def start(self, bot: Bot, request=None) -> None:
        tasks = json.loads(request["tasks"]) if request else []
        if tasks:  # in the order of the settings, and with the game opened and closed
            tasks = [t.name for t in bot.tasks if t.name in (*tasks, bot.start_task, bot.end_task)]
        log.info("%s: starting %s", bot.name, f"only {', '.join(tasks)}" if tasks else "the daily run")
        if request:
            self.records.end_request(request["id"], "done")
        stopped = False

        def stop_asked() -> bool:
            nonlocal stopped
            if not stopped and (self.requests(bot.id, "stop") or self.quit_asked()):
                stopped = True
            if stopped:
                self.do_stops([bot])
                self.records.ask_stop(bot.id)  # again, the first time may be before the runner wrote its run
            return stopped

        code = self.run(bot, tasks, stop_asked)
        if stopped or code == STOPPED:
            log.info("%s: stopped by the user", bot.name)
            self.records.close_dead_runs(bot.id)  # if it had to be killed
            if is_due(bot, self.records, datetime.now()):
                self.records.skip_day(bot.id)
            return
        if code in (0, 1):
            log.info("%s: %s", bot.name, "all tasks ok" if code == 0 else "finished, some tasks failed")
            return
        self.not_before[bot.id] = datetime.now() + RETRY_AFTER
        log.error("%s: could not finish (code %s), next try not before %s", bot.name, code,
                  self.not_before[bot.id].strftime("%H:%M"))

    def borrow(self) -> str:
        """Gets the emulator from the Blue Archive bot, but never in the middle of its tasks.
        Returns why it has to wait, or nothing when it has the emulator."""
        state = self.ba.state()
        if state in (self.ba.CLOSED, self.ba.STOPPED):
            if self.holding:
                return ""
            self.off_since = self.off_since or datetime.now()
            if datetime.now() - self.off_since >= OFF_FOR:
                return ""
            _once("The Blue Archive bot is off, making sure it is not just starting")
            return WAIT_OFF
        self.off_since = None
        if state == self.ba.BUSY:
            _once("Waiting until the Blue Archive bot has finished its tasks")
            return WAIT_BUSY
        log.info("The Blue Archive bot is idle, stopping it for now")
        self.borrowed.touch()
        if not self.ba.stop():
            log.error("The Blue Archive bot does not stop, trying again later")
            return WAIT_NO_STOP
        self.holding = True
        self.close_game()
        return ""

    def give_back(self) -> None:
        if not self.borrowed.exists():
            self.holding = False  # the user closed that bot in the portal, so it stays off
            return
        if emulator_in_use(self.records.folder, self.ba.EMULATOR):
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

    def forget_old_requests(self) -> None:
        """After a long time off, nobody expects a click of that time to start something now."""
        _, last = self.records.get_state("alive")
        for request in self.records.waiting_requests():
            since = max(filter(None, (last, datetime.fromisoformat(request["created"]))))
            if datetime.now() - since > FORGET_AFTER:
                self.records.end_request(request["id"], "refused", "the scheduler was off")

    def news(self) -> bool:
        newest = max((r["id"] for r in self.records.waiting_requests()), default=0)
        new, self.seen = newest > self.seen, max(newest, self.seen)
        return new

    def forever(self, seconds: int = 30) -> None:
        """Until the portal asks it to end."""
        self.forget_old_requests()
        self.end_quit_requests()  # those were for an earlier scheduler
        over = threading.Event()
        heart = threading.Thread(target=beat, args=(self.records.folder, over), daemon=True)
        heart.start()
        next_tick = 0.0
        try:
            while True:
                try:
                    if self.news() or time.monotonic() >= next_tick:
                        next_tick = time.monotonic() + seconds
                        self.tick()
                    if self.quit_asked():
                        self.end_quit_requests()
                        return
                except Exception:
                    log.exception("Unexpected problem, going on")
                time.sleep(1)
        finally:
            over.set()
            heart.join(10)
            self.records.set_state("alive", "")

    def end_quit_requests(self) -> None:
        for request in self.requests(SCHEDULER, "stop"):
            self.records.end_request(request["id"], "done")


def beat(folder: Path, over: threading.Event) -> None:
    """Shows the portal that the scheduler is on, also during a run. The value is its process id, or nothing when it is off."""
    records = Records(folder)  # SQLite wants a connection for each thread
    while True:
        try:
            records.set_state("alive", str(os.getpid()))
        except sqlite3.OperationalError:
            pass  # the database was locked, next time
        if over.wait(5):
            records.db.close()
            return


def status(records: Records, now: datetime) -> list[str]:
    daily_times = " and ".join(f"{t:%H:%M}" for t in blue_archive_times())
    lines = [f"Blue Archive bot: {blue_archive.state()}, "
             + (f"starts every day at {daily_times}" if daily_times else "not started by the scheduler")]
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
