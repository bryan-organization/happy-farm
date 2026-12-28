"""Has the game of Blue Archive checked after its bot is done. That bot's repo opens the pages and reads them
(tasks/check.py there); what the readings mean is decided here with the same rules as for the other bots.

python -m runner.ba_check   check now: the game must be open and its bot stopped"""
import json
import logging
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import blue_archive
from .check import UNKNOWN, evidence_of, judge
from .config import ROOT
from .farm import Busy, emulator_lock
from .records import Records

log = logging.getLogger("runner")

REPO = ROOT.parent / "blue-archive-bot"
LIMIT_SECONDS = 900


def command(folder: Path) -> list[str]:
    return [str(REPO / "toolkit" / "python.exe"), "-m", "tasks.check", str(folder)]


def judge_all(results: dict) -> dict[str, tuple[str, str]]:
    """task -> state and what was read. Anything unexpected is unknown, never done."""
    found = {}
    for task, result in results.items():
        readings = result.get("readings") or []
        state, evidence = UNKNOWN, evidence_of(readings[-1]) if readings else "入唔到嗰頁"
        if result.get("page") and len(readings) == 2 and result.get("done"):
            try:
                state = judge(result, {}, readings)
            except KeyError as missing:
                evidence += f"（讀少咗 {missing}）"
        found[task] = state, evidence
    return found


def _keep_status(records: Records, path: Path) -> None:
    """What the player has, read after the checks. It is only extra, so the checks count without it."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        records.add_status(blue_archive.ID, {name: dict(value) for name, value in found.items()})
        log.info("Blue Archive: the player has %s", found)
    except (OSError, ValueError, TypeError, AttributeError) as error:
        log.warning("Blue Archive: what the player has could not be read: %s: %s", type(error).__name__, error)


def check(records: Records, should_stop=lambda: False, command=command) -> bool:
    """False when there is no result: the tasks then stay as they are, not checked."""
    try:
        lock = emulator_lock(records.folder, blue_archive.EMULATOR)
    except Busy as error:
        log.warning("Blue Archive is not checked: %s", error)
        return False
    folder = records.folder / "ba_checks" / f"{datetime.now():%Y-%m-%d_%H%M%S}"
    try:
        folder.mkdir(parents=True)
        with open(folder / "log.txt", "wb") as output:
            process = subprocess.Popen(command(folder), cwd=REPO if REPO.is_dir() else None, stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
            deadline = time.monotonic() + LIMIT_SECONDS
            try:
                while process.poll() is None:
                    if should_stop():
                        log.info("The check of Blue Archive is stopped by the user")
                        return False
                    if time.monotonic() > deadline:
                        log.error("The check of Blue Archive hangs, stopping it. Log: %s", folder / "log.txt")
                        break  # it may have written its results before that
                    time.sleep(0.5)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        results = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        for task, (state, evidence) in judge_all(results).items():
            picture = results[task].get("picture")
            records.add_ba_check(task, state, evidence, str(folder / picture) if picture else "")
            log.info("Blue Archive %s: %s, %s", task, state, evidence)
        _keep_status(records, folder / "status.json")
        return True
    except (OSError, ValueError, AttributeError) as error:
        log.error("Blue Archive could not be checked: %s: %s. Log: %s", type(error).__name__, error, folder / "log.txt")
        return False
    finally:
        lock.release()


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    if not blue_archive.is_off():
        print("The Blue Archive bot is running, stop it first", file=sys.stderr)
        return 2
    return 0 if check(Records(ROOT / "records")) else 1


if __name__ == "__main__":
    sys.exit(main())
