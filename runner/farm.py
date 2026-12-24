"""One run: open the emulator, do every enabled task, record the result."""
import logging
import msvcrt
from pathlib import Path

from . import blue_archive
from .config import Bot, Task
from .emulator import EmulatorError, MuMu
from .records import Records
from .session import Outcome, Session, SessionError, Stopped

log = logging.getLogger("runner")


class Busy(Exception):
    pass


def check_blue_archive(bot: Bot) -> None:
    """Both would tap on the same screen. The scheduler stops that bot first; the runner only refuses."""
    if bot.emulator_index == blue_archive.EMULATOR and blue_archive.state() in (blue_archive.IDLE, blue_archive.BUSY):
        raise Busy("The Blue Archive bot is running on this emulator")


class Lock:
    """One runner per emulator. Windows frees it even if the runner crashes."""

    def __init__(self, path: Path, message: str = "Another run is using this emulator"):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(path, "a+")
        try:
            self.file.seek(0)
            msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.file.close()
            raise Busy(message)

    def release(self):
        self.file.seek(0)
        msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
        self.file.close()


def emulator_lock(folder: Path, index: int) -> Lock:
    return Lock(folder / f"emulator-{index}.lock")


def emulator_in_use(folder: Path, index: int) -> bool:
    try:
        emulator_lock(folder, index).release()
        return False
    except Busy:
        return True


class Farm:
    def __init__(self, bot: Bot, records: Records, session, emulator):
        self.bot, self.records, self.session, self.emulator = bot, records, session, emulator

    def attempt(self, run_id: int, task: Task, number: int) -> bool:
        log.info("%s: start%s", task.name, f" (attempt {number})" if number > 1 else "")
        row = self.records.start_task(run_id, task.name, number)
        try:
            outcome = self.session.run(task)
        except Stopped:
            self.records.end_task(row, Outcome(False, Stopped.REASON))
            raise
        folder = proof = ""
        if outcome.ok:
            proof = self.records.save_proof(self.bot, task, outcome)
        else:
            texts = self.session.read_screen(outcome.screens[-1][1]) if outcome.screens else []
            folder = str(self.records.save_error(self.bot, task, number, outcome, texts))
        self.records.end_task(row, outcome, folder, proof)
        if outcome.ok:
            log.info("%s: ok, %.0f s", task.name, outcome.seconds)
        else:
            log.error("%s: FAILED, %s. Report: %s", task.name, outcome.reason, folder)
        return outcome.ok

    def do(self, run_id: int, task: Task) -> bool:
        """Tries a task again after restarting the game."""
        start = self.bot.task(self.bot.start_task)
        for number in range(1, self.bot.retries + 2):
            if self.records.stop_asked(run_id):
                raise Stopped
            if number > 1 and task.name != start.name:
                self.emulator.ensure_ready()  # it may have been closed
                self.session.connect()
                if not self.attempt(run_id, start, number):
                    return False
            if self.attempt(run_id, task, number):
                return True
        return False

    def run(self, run_id: int, tasks: list[Task]) -> list[str]:
        """Returns the names of the tasks that failed."""
        failed = []
        start, end = self.bot.start_task, self.bot.end_task
        for task in tasks:
            if task.name == end:
                continue
            check_blue_archive(self.bot)  # someone may have started it meanwhile
            if not self.do(run_id, task):
                failed.append(task.name)
                if task.name == start:
                    log.error("The game does not start, so the other tasks are skipped")
                    break
        if any(t.name == end for t in tasks) and not self.attempt(run_id, self.bot.task(end), 1):
            failed.append(end)
        return failed


def run_bot(bot: Bot, tasks: list[Task], folder: Path, full: bool = True) -> list[str]:
    lock = emulator_lock(folder, bot.emulator_index)
    try:
        check_blue_archive(bot)
        records = Records(folder)
        records.remove_old()
        run_id = records.start_run(bot.id, full)
        status, message = "stopped", "stopped by the user"
        try:
            emulator = MuMu(bot.emulator_index)
            emulator.ensure_ready()
            for package in bot.stop_packages:
                emulator.stop_package(package)
            session = Session(bot, tasks, emulator.adb_path, emulator.serial, folder / "maa")
            session.should_stop = lambda: records.stop_asked(run_id)
            session.connect()
            failed = Farm(bot, records, session, emulator).run(run_id, tasks)
            status, message = ("failed", "failed: " + ", ".join(failed)) if failed else ("ok", "")
            return failed
        except Stopped:
            status, message = "cancelled", Stopped.REASON
            emulator.stop_package(bot.package)  # do not leave the game open in the middle of something
            raise
        except (Busy, EmulatorError, SessionError) as error:
            status, message = "error", str(error)
            raise
        except Exception as error:
            status, message = "error", f"{type(error).__name__}: {error}"
            raise
        finally:
            records.end_run(run_id, status, message)
    finally:
        lock.release()
