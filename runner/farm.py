"""One run: open the emulator, do every enabled task, record the result."""
import logging
import msvcrt
from datetime import datetime
from pathlib import Path

from . import blue_archive, check, status
from .config import ROOT, UNTIL_DONE, Bot, Task, next_other_schedule
from .emulator import EmulatorError, MuMu
from .records import Records
from .session import Outcome, Session, SessionError, Stopped

log = logging.getLogger("runner")
LEFT_REASON = "the game shows that something is left: "
EVENT_TOKEN = "活動代幣"
EVENT_STATUS_TASK = "活動狀態讀數"
MAX_UNTIL_DONE_ROUNDS = 12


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
    def __init__(self, bot: Bot, records: Records, session, emulator,
                 now=datetime.now, next_schedule=None):
        self.bot, self.records, self.session, self.emulator = bot, records, session, emulator
        self.now = now
        self.next_schedule = next_schedule or (
            lambda current: next_other_schedule(ROOT, current, bot.emulator_index, bot.id))

    def attempt(self, run_id: int, task: Task, number: int) -> bool:
        log.info("%s: start%s", task.name, f" (attempt {number})" if number > 1 else "")
        row = self.records.start_task(run_id, task.name, number)
        try:
            outcome = self.session.run(task)
            found = check.check(self.session, task, outcome) if outcome.ok else None
        except Stopped:
            self.records.end_task(row, Outcome(False, Stopped.REASON))
            raise
        if found and found.state == check.LEFT:  # it says it is done, but the game shows that it is not
            outcome.ok, outcome.reason = False, LEFT_REASON + found.evidence
            outcome.screens = found.screens
        folder = proof = ""
        if outcome.ok:
            proof = self.records.save_proof(self.bot, task, outcome, found.screens if found else [])
        else:
            texts = self.session.read_screen(outcome.screens[-1][1]) if outcome.screens else []
            folder = str(self.records.save_error(self.bot, task, number, outcome, texts))
        self.records.end_task(row, outcome, folder, proof, found.state if found else "", found.evidence if found else "")
        if outcome.ok:
            log.info("%s: ok, %.0f s, %s", task.name, outcome.seconds,
                     f"check: {found.state}, {found.evidence}" if found else "no check")
        else:
            log.error("%s: FAILED, %s. Report: %s", task.name, outcome.reason, folder)
        return outcome.ok

    def do(self, run_id: int, task: Task, attempt_start: int = 1) -> bool:
        """Tries a task again after restarting the game."""
        start = self.bot.task(self.bot.start_task)
        for offset in range(self.bot.retries + 1):
            number = attempt_start + offset
            if self.records.stop_asked(run_id):
                raise Stopped
            if offset > 0 and task.name != start.name:
                self.emulator.ensure_ready()  # it may have been closed
                self.session.connect()
                if not self.attempt(run_id, start, number):
                    return False
            if self.attempt(run_id, task, number):
                return True
        return False

    def run(self, run_id: int, tasks: list[Task], full: bool = True) -> list[str]:
        """Returns the names of the tasks that failed."""
        if self.bot.repeat and full:
            return self._run_repeat(run_id, tasks)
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
        else:
            if any(t.name == end for t in tasks):
                look_at_status(self.bot, self.records, self.session)
        if any(t.name == end for t in tasks) and not self.attempt(run_id, self.bot.task(end), 1):
            failed.append(end)
        return failed

    @staticmethod
    def _event_state(found: dict, today: str) -> tuple[str, bool]:
        """Classify event tokens from status.collect(): (state, last_day).
        state: 'none' (no event or expired), 'cleared' (need == 0), 'enough' (value >= need),
               'more' (value < need), 'unknown' (missing or unreadable OCR).
        """
        tokens = {k: v for k, v in found.items() if k.startswith(EVENT_TOKEN)}
        if not tokens:
            return "unknown", False
        if all(v.get("value") is None for v in tokens.values()):
            return "none", False
        active = [v for v in tokens.values() if v.get("value") is not None]
        if all(v.get("until") and v["until"] < today for v in active):
            return "none", False
        if any(not isinstance(v.get("value"), int) or isinstance(v.get("value"), bool)
               or not isinstance(v.get("need"), int) or isinstance(v.get("need"), bool) for v in active):
            return "unknown", False
        if all(v["need"] == 0 for v in active):
            return "cleared", False
        if all(v["value"] >= v["need"] for v in active):
            return "enough", False
        last_day = any(v.get("until") and v["until"] <= today and v["value"] > 0 and v["need"] > 0 for v in active)
        return "more", last_day

    @staticmethod
    def _active_tokens(found: dict, today: str) -> dict[str, tuple[int, int]]:
        """Extract active (value, need) pairs for event tokens to detect zero-gain rounds."""
        active = {}
        for k, v in found.items():
            if not k.startswith(EVENT_TOKEN):
                continue
            val, need = v.get("value"), v.get("need")
            if v.get("until") and v["until"] < today:
                continue
            if isinstance(val, int) and not isinstance(val, bool) and isinstance(need, int) and not isinstance(need, bool):
                active[k] = (val, need)
        return active

    @staticmethod
    def _no_token_gain(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> bool:
        """True when every common active token failed to gain value and failed to reduce shop need."""
        common = [k for k in after if k in before]
        return bool(common) and all(after[k][0] <= before[k][0] and after[k][1] >= before[k][1] for k in common)

    def _record_status_failure(self, run_id: int, reason: str, failed: list[str]) -> None:
        row = self.records.start_task(run_id, EVENT_STATUS_TASK, 1)
        self.records.end_task(row, Outcome(False, reason))
        log.error("%s: FAILED, %s", EVENT_STATUS_TASK, reason)
        if EVENT_STATUS_TASK not in failed:
            failed.append(EVENT_STATUS_TASK)

    def _run_repeat(self, run_id: int, tasks: list[Task]) -> list[str]:
        """Multi-round event farming: pre-check status, loop produce + mission, exchange when enough or on last day."""
        repeat = self.bot.repeat
        enabled = {t.name: t for t in tasks}
        start, end = self.bot.start_task, self.bot.end_task
        failed: list[str] = []

        def record_fail(name: str) -> None:
            if name not in failed:
                failed.append(name)

        def run_one(name: str, attempt: int = 1) -> bool:
            if not name or name not in enabled:
                return True
            check_blue_archive(self.bot)
            if not self.do(run_id, enabled[name], attempt_start=attempt):
                record_fail(name)
                return False
            return True

        def check_event() -> tuple[str, bool, dict[str, tuple[int, int]]]:
            today = f"{self.now():%Y-%m-%d}"
            found = look_at_status(self.bot, self.records, self.session)
            state, last_day = self._event_state(found, today)
            return state, last_day, self._active_tokens(found, today)

        def finish() -> list[str]:
            if end in enabled and not self.attempt(run_id, enabled[end], 1):
                record_fail(end)
            return failed

        if start in enabled:
            check_blue_archive(self.bot)
            if not self.do(run_id, enabled[start]):
                record_fail(start)
                log.error("The game does not start, so the other tasks are skipped")
                return finish()

        state, last_day, prev_tokens = "more", False, {}
        if repeat.stop_when_event_done:
            state, last_day, prev_tokens = check_event()
            if state == "unknown":
                self._record_status_failure(run_id, "讀唔到活動代幣或商店需求，已保守停止避免浪費 AP", failed)
                return finish()
            if state == "none":
                log.info("No active event, skipping event farming")
                return finish()
            if state == "cleared":
                log.info("Event shop already cleared (need=0), skipping produce")
                run_one(repeat.claim_task)
                return finish()
            if state == "enough":
                log.info("Event tokens already enough to clear shop, exchanging without produce")
                run_one(repeat.claim_task)
                run_one(repeat.exchange_task)
                look_at_status(self.bot, self.records, self.session)
                return finish()

        max_rounds = MAX_UNTIL_DONE_ROUNDS if repeat.times == UNTIL_DONE else repeat.times
        rounds_done = 0
        exchanged = False
        aborted = False
        for round_no in range(1, max_rounds + 1):
            label = f"{round_no} (until_done)" if repeat.times == UNTIL_DONE else f"{round_no}/{repeat.times}"
            check_blue_archive(self.bot)
            if self.records.stop_asked(run_id):
                raise Stopped
            if repeat.min_buffer_minutes > 0:
                upcoming = self.next_schedule(self.now())
                if upcoming is not None:
                    when, who = upcoming
                    remaining = (when - self.now()).total_seconds() / 60
                    if remaining < repeat.min_buffer_minutes:
                        log.info("Only %.0f min before %s (%s), stopping before round %s",
                                 remaining, who, when.strftime("%H:%M"), label)
                        break
            log.info("Event farming: starting round %s", label)
            primary, *followups = repeat.tasks
            if not run_one(primary, attempt=round_no):
                aborted = True
                break
            for followup in followups:
                run_one(followup, attempt=round_no)
            rounds_done += 1
            if repeat.stop_when_event_done:
                state, last_day, curr_tokens = check_event()
                if state == "unknown":
                    self._record_status_failure(
                        run_id, f"第 {round_no} 場後讀唔到活動代幣或商店需求，已保守停止", failed)
                    aborted = True
                    break
                if state in ("none", "cleared"):
                    log.info("Event done (%s) after round %s, stopping", state, label)
                    break
                if state == "enough":
                    log.info("Event tokens enough after round %s, exchanging and stopping", label)
                    run_one(repeat.exchange_task)
                    exchanged = True
                    look_at_status(self.bot, self.records, self.session)
                    break
                if self._no_token_gain(prev_tokens, curr_tokens):
                    log.warning("No event token gain after round %s (%s -> %s); farming period likely ended, stopping",
                                label, prev_tokens, curr_tokens)
                    break
                prev_tokens = curr_tokens

        if repeat.stop_when_event_done and not aborted and not exchanged and state == "more" and last_day:
            log.info("Last day of event shop, exchanging remaining tokens")
            if rounds_done == 0:
                run_one(repeat.claim_task)
            run_one(repeat.exchange_task)
            look_at_status(self.bot, self.records, self.session)
        elif not repeat.stop_when_event_done and not aborted and end in enabled:
            look_at_status(self.bot, self.records, self.session)

        return finish()


def look_at_status(bot: Bot, records: Records, session) -> dict:
    """Only extra information, so a problem here never fails a run."""
    if not bot.status:
        return {}
    try:
        found = status.collect(session, bot.status)
    except Stopped:
        raise
    except Exception:
        log.exception("Could not read what the player has, going on")
        return {}
    records.add_status(bot.id, found)
    log.info("What the player has: %s", found)
    return found


def verify(bot: Bot, tasks: list[Task], records: Records, session, since: datetime) -> dict[str, str]:
    """Looks in the open game at what was done since then, does no task, and writes it to the row of that task."""
    found = {}
    for task in tasks:
        row = records.newest_try(bot.id, task.name, since)
        if row is None or "entry" not in task.check:
            continue  # not done yet, or only the task itself could see it
        result = check.check(session, task, None)
        log.info("%s: check: %s, %s", task.name, result.state, result.evidence)
        found[task.name] = result.state
        if result.state == check.DONE:
            proof = records.save_proof(bot, task, Outcome(True), result.screens)
            records.set_check(row["id"], "ok", "", result, proof or row["proof_dir"], "")
        elif result.state == check.LEFT:
            outcome = Outcome(False, LEFT_REASON + result.evidence, screens=result.screens)
            texts = session.read_screen(result.screens[-1][1]) if result.screens else []
            report = records.save_error(bot, task, row["attempt"], outcome, texts)
            records.set_check(row["id"], "failed", outcome.reason, result, "", str(report))
        elif row["status"] == "ok" and row["checked"] != check.DONE:  # it says nothing, so it takes nothing away
            proof = records.save_proof(bot, task, Outcome(True), result.screens)
            records.set_check(row["id"], "ok", "", result, proof or row["proof_dir"], "")
    return found


def verify_bot(bot: Bot, tasks: list[Task], folder: Path, since: datetime) -> dict[str, str]:
    return _only_look(bot, tasks, folder, lambda records, session: verify(bot, tasks, records, session, since))


def status_bot(bot: Bot, folder: Path) -> dict:
    return _only_look(bot, [], folder, lambda records, session: look_at_status(bot, records, session))


def _only_look(bot: Bot, tasks: list[Task], folder: Path, look):
    """Opens the game only for that, and closes it again. This is no run, so it does not count as one."""
    lock, emulator = emulator_lock(folder, bot.emulator_index), MuMu(bot.emulator_index)
    try:
        check_blue_archive(bot)
        records = Records(folder)
        emulator.ensure_ready()
        for package in bot.stop_packages:
            emulator.stop_package(package)
        start = bot.task(bot.start_task)
        session = Session(bot, [start, *tasks], emulator.adb_path, emulator.serial, folder / "maa")
        session.connect()
        try:
            if not session.run(start).ok:
                raise SessionError("The game does not start")
            return look(records, session)
        finally:
            emulator.stop_package(bot.package)
    finally:
        close_after(bot, emulator)
        lock.release()


def close_after(bot: Bot, emulator) -> None:
    """However the run ended, also when it failed: the next bot must not find this one's VPN. A problem here must not
    hide how the run ended."""
    for package in bot.close_after:
        try:
            emulator.stop_package(package)
        except Exception:
            log.exception("Could not close %s", package)


def run_bot(bot: Bot, tasks: list[Task], folder: Path, full: bool = True) -> list[str]:
    lock, emulator = emulator_lock(folder, bot.emulator_index), MuMu(bot.emulator_index)
    try:
        check_blue_archive(bot)
        records = Records(folder)
        records.remove_old()
        run_id = records.start_run(bot.id, full)
        status, message = "stopped", "stopped by the user"
        try:
            emulator.ensure_ready()
            for package in bot.stop_packages:
                emulator.stop_package(package)
            session = Session(bot, tasks, emulator.adb_path, emulator.serial, folder / "maa")
            session.should_stop = lambda: records.stop_asked(run_id)
            session.connect()
            failed = Farm(bot, records, session, emulator).run(run_id, tasks, full=full)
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
        close_after(bot, emulator)
        lock.release()
