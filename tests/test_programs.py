"""python -m unittest discover tests     (never opens the real programs)"""
import json
import logging
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_scheduler import FakeBA  # noqa: E402  also sets BLUE_ARCHIVE_URL

from portal import programs  # noqa: E402
from portal.programs import CLOSING, FAILED, OFF, ON, OPENING  # noqa: E402
from runner.farm import Lock  # noqa: E402
from runner.records import Records  # noqa: E402
from scheduler.core import BLUE_ARCHIVE, SCHEDULER  # noqa: E402

logging.disable(logging.CRITICAL)


class Fake:
    def __init__(self, name):
        self.name, self.on, self.opens, self.closes, self.dies, self.obeys = name, False, 0, 0, False, True

    def running(self):
        return self.on

    def ready(self, records):
        return self.on

    def open(self):
        self.opens += 1
        self.on = not self.dies

    def close(self, records, seconds):
        self.closes += 1
        self.on = self.on and not self.obeys


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "happy-farm"
        self.folder = self.root / "records"
        self.records = Records(self.folder)
        self.addCleanup(self.records.db.close)


class KeeperTest(Folder):
    def setUp(self):
        super().setUp()
        self.now, self.ba = 0.0, FakeBA(FakeBA.STOPPED)
        self.scheduler, self.blue = Fake(SCHEDULER), Fake(BLUE_ARCHIVE)
        self.keeper = self.new_keeper()

    def new_keeper(self):
        return programs.Keeper(self.root, self.folder, [self.scheduler, self.blue], self.ba, lambda: self.now)

    def tick(self, seconds=2.0):
        self.now += seconds
        self.keeper.tick(self.records)
        return self.keeper.states[SCHEDULER]

    def test_nothing_opens_until_the_user_wants_it(self):
        self.assertEqual(self.tick(), OFF)
        self.assertEqual((self.scheduler.opens, self.blue.opens), (0, 0))

    def test_open_and_close(self):
        self.keeper.want(self.records, SCHEDULER, True)
        self.assertEqual(self.tick(), OPENING)
        self.assertEqual(self.tick(), ON)
        self.assertEqual((self.scheduler.opens, self.blue.opens), (1, 0))
        self.keeper.want(self.records, SCHEDULER, False)
        self.assertEqual(self.tick(), CLOSING)
        self.assertEqual(self.tick(), OFF)
        self.assertEqual(self.tick(100), OFF)
        self.assertEqual(self.scheduler.opens, 1)

    def test_a_restarted_portal_opens_the_same_again(self):
        self.keeper.want(self.records, SCHEDULER, True)
        self.keeper = self.new_keeper()
        self.tick()
        self.assertEqual((self.scheduler.opens, self.blue.opens), (1, 0))

    def test_a_program_that_is_already_open_is_not_opened_twice(self):
        self.scheduler.on = True
        self.assertEqual(self.tick(), ON)  # opened by hand
        self.keeper.want(self.records, SCHEDULER, True)
        self.assertEqual(self.tick(), ON)
        self.assertEqual((self.scheduler.opens, self.scheduler.closes), (0, 0))

    def test_opens_again_after_a_crash(self):
        self.keeper.want(self.records, SCHEDULER, True)
        self.tick()
        self.tick(programs.LONG_ENOUGH + 1)
        self.scheduler.on = False
        self.tick()
        self.assertEqual((self.tick(), self.scheduler.opens), (ON, 2))

    def test_gives_up_on_a_program_that_always_ends(self):
        self.scheduler.dies = True
        self.keeper.want(self.records, SCHEDULER, True)
        for _ in range(100):
            state = self.tick(10)
        self.assertEqual((state, self.scheduler.opens), (FAILED, programs.MAX_FAILURES))
        self.scheduler.dies = False
        self.keeper.want(self.records, SCHEDULER, True)  # the user tries again
        self.tick()
        self.assertEqual(self.tick(), ON)

    def test_program_that_cannot_be_opened(self):
        with mock.patch.object(self.scheduler, "open", side_effect=OSError("no such file")):
            self.keeper.want(self.records, SCHEDULER, True)
            for _ in range(100):
                state = self.tick(10)
        self.assertEqual(state, FAILED)

    def test_does_not_close_forever(self):
        self.scheduler.on, self.scheduler.obeys = True, False
        self.keeper.want(self.records, SCHEDULER, False)
        self.assertEqual(self.tick(), CLOSING)
        self.assertEqual(self.tick(2 * programs.QUIT_LIMIT_SECONDS), ON)

    def test_blue_archive_can_be_started_while_the_scheduler_is_off(self):
        self.tick()
        self.records.ask(BLUE_ARCHIVE, "start")
        self.tick()
        self.assertEqual((self.ba.calls, self.records.waiting_requests()), (["start"], []))

    def test_an_open_scheduler_does_that_itself(self):
        self.scheduler.on = True
        self.records.ask(BLUE_ARCHIVE, "start")
        self.tick()
        self.assertEqual((self.ba.calls, len(self.records.waiting_requests())), ([], 1))


class RealProcessTest(Folder):
    def python(self, code, *args):
        process = subprocess.Popen([sys.executable, "-c", code, *args], stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.kill)
        return process

    def test_scheduler_is_recognised_by_its_lock(self):
        program = programs.SchedulerProgram(self.root, self.folder)
        self.assertFalse(program.running())
        lock = Lock(self.folder / "scheduler.lock")
        self.assertTrue(program.running())
        program.close(self.records, 0)
        program.close(self.records, 2)
        self.assertEqual([(r["target"], r["action"]) for r in self.records.waiting_requests()], [(SCHEDULER, "stop")])
        lock.release()
        self.assertFalse(program.running())

    def test_output_is_kept_and_the_other_python_is_not_confused(self):
        with mock.patch.dict("os.environ", {"__PYVENV_LAUNCHER__": "x"}):
            program = programs.SchedulerProgram(self.root, self.folder)
            program.command = [sys.executable, "-c", "import os; print(os.environ.get('VIRTUAL_ENV'), '早晨')"]
            for _ in range(2):
                program.open()
                program.process.wait(20)
        self.assertFalse(program.running())
        folder = self.folder / "programs"
        self.assertEqual({p.name: p.read_text(encoding="utf-8").strip() for p in folder.iterdir()},
                         {"scheduler.log": "None 早晨", "scheduler.old.log": "None 早晨"})

    def test_ends_the_program_and_what_it_started(self):
        code = "import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);" \
               "print(p.pid, flush=True); time.sleep(60)"
        process = self.python(code)
        child = int(process.stdout.readline())
        self.assertFalse(programs.end_python(process.pid, Path("C:/other/python.exe")))
        self.assertIsNone(process.poll())
        self.assertTrue(programs.end_python(process.pid))
        process.wait(10)
        self.assertEqual(programs.powershell(f"(Get-Process -Id {child} -ErrorAction SilentlyContinue).Id"), "")

    def test_blue_archive_is_found_by_its_port_and_a_stranger_is_left_alone(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        ba = FakeBA(FakeBA.IDLE)
        ba.URL = f"http://127.0.0.1:{port}"
        program = programs.BlueArchiveProgram(self.root, self.folder, ba)
        self.assertEqual(program.command[1:], ["gui.py"])  # with --run it would start doing tasks
        self.assertFalse(program.running())
        process = self.python("import socket, sys, time; s = socket.create_server(('127.0.0.1', int(sys.argv[1])));"
                              "print(1, flush=True); time.sleep(60)", str(port))
        process.stdout.readline()
        self.assertTrue(program.running())
        program.close(self.records, 0)
        self.assertEqual(ba.calls, ["stop"])
        self.assertTrue(program.running())
        pid = programs.listener(port)
        program.command[0] = programs.powershell(f"(Get-Process -Id {pid}).Path")
        program.close(self.records, 0)
        process.wait(10)
        self.assertFalse(program.running())


if __name__ == "__main__":
    unittest.main()
