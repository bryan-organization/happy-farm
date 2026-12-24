"""Opens and closes the scheduler and Blue Archive's program, and opens them again when they ended by themselves.

What should be open is in the table `state`, so after a restart of the PC the portal opens the same programs again.
A program that was opened by hand, or by an earlier portal, is recognised and can be closed here too."""
import json
import logging
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from runner import blue_archive
from runner.farm import Busy, Lock
from runner.records import Records
from scheduler.core import BLUE_ARCHIVE, SCHEDULER, Scheduler

log = logging.getLogger("portal")

RETRY_SECONDS = 30          # before a program that ended is opened again
MAX_FAILURES = 5            # after that many short lives in a row it stays closed
LONG_ENOUGH = 600           # a program that was open for this long worked
QUIT_LIMIT_SECONDS = 300    # the scheduler first stops a run and gives the emulator back
OPENING, ON, CLOSING, OFF, FAILED = "opening", "on", "closing", "off", "failed"


def powershell(script: str) -> str:
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                          text=True, errors="replace", timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    return done.stdout.strip()


def listener(port: int) -> int:
    """The process id that has this port open, or 0."""
    found = powershell(f"(Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue)"
                       ".OwningProcess | Select-Object -First 1")
    return int(found) if found.isdigit() else 0


def end_python(root: int, exe: Path | None = None) -> bool:
    """Ends a Python program and the Python processes it started, but not an emulator or adb that came from it.
    With exe, only when it is that interpreter, so a stranger that got the same number or port is left alone."""
    found = json.loads(powershell("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,"
                                  "ExecutablePath,@{n='Born';e={$_.CreationDate.Ticks}} | ConvertTo-Json -Compress"))
    processes = {p["ProcessId"]: p for p in found
                 if re.fullmatch(r"pythonw?[\d.]*\.exe", p["Name"] or "", re.IGNORECASE)}  # also python3.12.exe
    if root not in processes or (exe and Path(processes[root]["ExecutablePath"] or "") != exe):
        return False
    tree = [root]
    for pid in tree:  # grows while it is read
        tree += [p["ProcessId"] for p in processes.values() if p["ParentProcessId"] == pid and p["ProcessId"] not in tree
                 and p["Born"] >= processes[pid]["Born"]]  # Windows uses numbers again
    subprocess.run(["taskkill", "/F", *(a for pid in tree for a in ("/PID", str(pid)))], capture_output=True,
                   timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    return True


class Program:
    def __init__(self, name: str, command: list[str], cwd: Path, output: Path):
        self.name, self.command, self.cwd, self.output = name, command, cwd, output
        self.process: subprocess.Popen | None = None

    def open(self) -> None:
        """Without a window. What it prints goes to a file, the one of the time before is kept."""
        self.output.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.output.replace(self.output.with_suffix(".old.log"))
        except OSError:
            pass  # there is none yet, or something still reads it
        # Python's venv puts __PYVENV_LAUNCHER__ there, it would send another Python to our packages
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("__PYVENV_LAUNCHER__", "VIRTUAL_ENV", "PYTHONPATH")}
        with open(self.output, "wb") as file:
            self.process = subprocess.Popen(self.command, cwd=self.cwd, stdin=subprocess.DEVNULL, stdout=file,
                                            stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
                                            env={**env, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})

    def mine(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def running(self) -> bool:
        raise NotImplementedError

    def ready(self, records: Records) -> bool:
        raise NotImplementedError

    def close(self, records: Records, seconds: float) -> None:
        """Called again and again until it is closed, with the time since the first call."""
        raise NotImplementedError


class SchedulerProgram(Program):
    def __init__(self, root: Path, folder: Path):
        super().__init__(SCHEDULER, [sys.executable, "-m", "scheduler"], root, folder / "programs" / "scheduler.log")
        self.lock = folder / "scheduler.lock"

    def running(self) -> bool:
        if self.mine():
            return True
        try:
            Lock(self.lock).release()
            return False
        except Busy:
            return True

    def ready(self, records: Records) -> bool:
        value, updated = records.get_state("alive")
        return bool(value) and abs(datetime.now() - updated) < timedelta(seconds=20)

    def close(self, records: Records, seconds: float) -> None:
        if not [r for r in records.waiting_requests() if r["target"] == SCHEDULER]:
            records.ask(SCHEDULER, "stop")
        value, _ = records.get_state("alive")
        if seconds > QUIT_LIMIT_SECONDS:
            log.error("The scheduler does not end, killing it")
            pid = self.process.pid if self.mine() else int(value or 0)
            if pid:
                end_python(pid)


class BlueArchiveProgram(Program):
    """Only its program with the portal. Without --run its bot does nothing until it is told to start."""

    def __init__(self, root: Path, folder: Path, ba=blue_archive):
        repo = root.parent / "blue-archive-bot"
        super().__init__(BLUE_ARCHIVE, [str(repo / "toolkit" / "python.exe"), "gui.py"], repo,
                         folder / "programs" / "blue_archive.log")
        self.ba, self.port, self.borrowed = ba, urlsplit(ba.URL).port, folder / "blue_archive_stopped"

    def listens(self) -> bool:
        try:
            socket.create_connection(("127.0.0.1", self.port), 5).close()
            return True
        except ConnectionRefusedError:
            return False
        except OSError:
            return True  # too busy to answer, but open

    def running(self) -> bool:
        return self.mine() or self.listens()

    def ready(self, records: Records) -> bool:
        return self.listens()

    def close(self, records: Records, seconds: float) -> None:
        self.borrowed.unlink(missing_ok=True)  # the scheduler does not start it again
        if not self.ba.is_off():
            self.ba.stop()
        pid = listener(self.port)
        if pid and not end_python(pid, Path(self.command[0])):
            log.error("Port %s belongs to another program, it is left alone", self.port)
        if self.mine():
            end_python(self.process.pid)


class Keeper:
    """One thread does all of it, the pages only say what they want and read `states`."""

    def __init__(self, root: Path, folder: Path, programs: list[Program] | None = None, ba=blue_archive,
                 clock: Callable[[], float] = time.monotonic):
        self.folder, self.ba, self.clock = folder, ba, clock
        self.programs = {p.name: p for p in programs or [SchedulerProgram(root, folder), BlueArchiveProgram(root, folder, ba)]}
        self.states = dict.fromkeys(self.programs, OFF)
        self.closing: dict[str, float] = {}   # since when
        self.opened: dict[str, float] = {}
        self.failures = dict.fromkeys(self.programs, 0)
        self.lock, self.wake = threading.Lock(), threading.Event()

    def want(self, records: Records, name: str, on: bool) -> None:
        with self.lock:
            records.set_state(f"program.{name}", "on" if on else "off")
            self.failures[name] = 0
            self.opened.pop(name, None)
            if on:
                self.closing.pop(name, None)
            else:
                self.closing.setdefault(name, self.clock())
            self.states[name] = OPENING if on else CLOSING
        self.wake.set()

    def look(self, records: Records, program: Program) -> None:
        name, now = program.name, self.clock()
        running = program.running()
        ready = running and program.ready(records)
        with self.lock:
            wanted = records.get_state(f"program.{name}")[0] == "on"
            since = self.closing.get(name)
            if since is not None and (not running or now - since > 2 * QUIT_LIMIT_SECONDS):  # done, or it cannot be done
                self.closing.pop(name)
                since = None
            opened = self.opened.get(name)
            if since is not None:
                state = CLOSING
            elif running:
                state = ON if ready else OPENING
                if opened is not None and now - opened > LONG_ENOUGH:
                    self.failures[name] = 0
            elif not wanted:
                state = OFF
            elif self.failures[name] >= MAX_FAILURES:
                state = FAILED
            else:
                state = OPENING
                if opened is None or now - opened > RETRY_SECONDS:
                    if opened is not None:
                        self.failures[name] += 1
                        log.warning("%s ended by itself (%d)", name, self.failures[name])
                    if self.failures[name] < MAX_FAILURES:
                        self.opened[name] = now
                        try:
                            program.open()
                            log.info("%s: opened", name)
                        except OSError as error:
                            log.error("%s cannot be opened: %s", name, error)
            self.states[name] = state
        if state == CLOSING:
            program.close(records, now - since)  # may take a while, so without the lock

    def tick(self, records: Records) -> None:
        for program in self.programs.values():
            self.look(records, program)
        # With the scheduler off nobody else uses the emulator, except a runner started by hand, and that is checked
        if self.states[SCHEDULER] in (OFF, FAILED):
            Scheduler(records, ba=self.ba).do_blue_archive()

    def forever(self) -> None:
        records = Records(self.folder)  # SQLite wants a connection for each thread
        while True:
            try:
                self.tick(records)
            except (OSError, ValueError, subprocess.SubprocessError, sqlite3.Error):
                log.exception("Unexpected problem, going on")
            self.wake.wait(2)
            self.wake.clear()

    def start(self) -> None:
        threading.Thread(target=self.forever, daemon=True).start()
