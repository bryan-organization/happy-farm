"""python -m unittest discover tests     (no emulator needed, never talks to the real Blue Archive bot)"""
import json
import logging
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["BLUE_ARCHIVE_URL"] = "http://127.0.0.1:1"
from runner import blue_archive as real_ba  # noqa: E402
from runner.farm import emulator_lock  # noqa: E402
from runner.records import Records  # noqa: E402
from scheduler import core  # noqa: E402

logging.disable(logging.CRITICAL)


class FakeBA:
    CLOSED, STOPPED, IDLE, BUSY = real_ba.CLOSED, real_ba.STOPPED, real_ba.IDLE, real_ba.BUSY
    EMULATOR = 0

    def __init__(self, state):
        self.now, self.calls, self.obeys = state, [], True

    def state(self):
        return self.now

    def stop(self):
        self.calls.append("stop")
        if self.obeys:
            self.now = self.STOPPED
        return self.obeys

    def start(self):
        self.calls.append("start")
        if self.obeys:
            self.now = self.BUSY
        return self.obeys


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.records = Records(self.folder)
        self.addCleanup(self.records.db.close)
        self.bot = SimpleNamespace(id="t", name="Test", emulator_index=0, daily_time=time(0, 0))
        self.ran, self.results = [], []

    def scheduler(self, ba):
        def run(bot):
            self.assertIn(ba.now, (ba.STOPPED, ba.CLOSED), "both bots at once")
            self.ran.append(bot.id)
            status = self.results.pop(0) if self.results else "ok"
            run_id = self.records.start_run(bot.id)
            if status == "killed":
                return -1
            self.records.end_run(run_id, status)
            return {"ok": 0, "failed": 1, "error": 2}[status]
        made = core.Scheduler(self.records, lambda: [self.bot], run, ba, lambda: ba.calls.append("close game"))
        made.off_since = datetime.now() - core.OFF_FOR  # it has been off for long enough
        return made

    def test_waits_after_login_until_blue_archive_had_time_to_open(self):
        ba = FakeBA(FakeBA.CLOSED)
        scheduler = self.scheduler(ba)
        scheduler.off_since = None
        scheduler.tick()
        ba.now = ba.STOPPED  # its portal is open, the bot comes a moment later
        scheduler.tick()
        self.assertEqual(self.ran, [])
        ba.now = ba.BUSY
        scheduler.tick()
        self.assertIsNone(scheduler.off_since)
        ba.now = ba.IDLE
        scheduler.tick()
        self.assertEqual((self.ran, ba.calls), (["t"], ["stop", "close game", "start"]))

    def test_two_bots_share_one_handover(self):
        other = SimpleNamespace(id="u", name="Other", emulator_index=0, daily_time=time(0, 0))
        ba = FakeBA(FakeBA.IDLE)
        scheduler = self.scheduler(ba)
        scheduler.bots = lambda: [self.bot, other]
        scheduler.tick()
        self.assertEqual((self.ran, ba.calls), (["t", "u"], ["stop", "close game", "start"]))

    def test_borrows_the_emulator_runs_once_and_gives_it_back(self):
        ba = FakeBA(FakeBA.IDLE)
        scheduler = self.scheduler(ba)
        scheduler.tick()
        scheduler.tick()
        self.assertEqual((self.ran, ba.calls), (["t"], ["stop", "close game", "start"]))
        self.assertFalse(scheduler.borrowed.exists())

    def test_waits_while_blue_archive_is_busy(self):
        ba = FakeBA(FakeBA.BUSY)
        scheduler = self.scheduler(ba)
        scheduler.tick()
        self.assertEqual((self.ran, ba.calls), ([], []))
        ba.now = ba.IDLE
        scheduler.tick()
        self.assertEqual(self.ran, ["t"])

    def test_does_not_start_a_blue_archive_bot_that_was_off(self):
        for state in (FakeBA.STOPPED, FakeBA.CLOSED):
            self.records.db.execute("delete from run")
            ba = FakeBA(state)
            self.scheduler(ba).tick()
            self.assertEqual(ba.calls, [])
        self.assertEqual(self.ran, ["t", "t"])

    def test_does_not_run_when_blue_archive_does_not_stop(self):
        ba = FakeBA(FakeBA.IDLE)
        ba.obeys = False
        self.scheduler(ba).tick()
        self.assertEqual(self.ran, [])

    def test_gives_back_after_the_scheduler_was_killed(self):
        ba = FakeBA(FakeBA.STOPPED)
        self.bot.daily_time = None
        scheduler = self.scheduler(ba)
        scheduler.borrowed.touch()
        lock = emulator_lock(self.folder, 0)  # its runner is still alive
        scheduler.tick()
        self.assertEqual(ba.calls, [])
        lock.release()
        scheduler.tick()
        self.assertEqual(ba.calls, ["start"])

    def test_keeps_trying_to_give_back(self):
        ba = FakeBA(FakeBA.CLOSED)
        self.bot.daily_time = None
        scheduler = self.scheduler(ba)
        scheduler.borrowed.touch()
        scheduler.tick()
        self.assertTrue(scheduler.borrowed.exists())
        ba.now = ba.STOPPED
        scheduler.tick()
        self.assertFalse(scheduler.borrowed.exists())

    def test_errors_are_retried_later_and_only_three_times(self):
        self.results = ["error", "killed", "error", "ok"]
        scheduler = self.scheduler(FakeBA(FakeBA.CLOSED))
        scheduler.tick()
        scheduler.tick()
        self.assertEqual(len(self.ran), 1)  # not before 15 minutes
        for _ in range(5):
            scheduler.not_before.clear()
            scheduler.tick()
        self.assertEqual(len(self.ran), 3)

    def test_failed_tasks_do_not_start_a_second_run(self):
        self.results = ["failed"]
        scheduler = self.scheduler(FakeBA(FakeBA.CLOSED))
        scheduler.tick()
        scheduler.tick()
        self.assertEqual(len(self.ran), 1)

    def test_run_cut_off_by_a_restart_is_done_again(self):
        self.records.start_run("t")
        self.scheduler(FakeBA(FakeBA.CLOSED)).tick()
        self.assertEqual(self.ran, ["t"])

    def test_manual_run_of_some_tasks_does_not_count(self):
        self.records.end_run(self.records.start_run("t", full=False), "ok")
        self.scheduler(FakeBA(FakeBA.CLOSED)).tick()
        self.assertEqual(self.ran, ["t"])

    def test_leaves_a_manual_runner_alone(self):
        lock = emulator_lock(self.folder, 0)
        ba = FakeBA(FakeBA.IDLE)
        self.scheduler(ba).tick()
        lock.release()
        self.assertEqual((self.ran, ba.calls), ([], []))

    def test_daily_time(self):
        self.bot.daily_time = time(8, 30)
        day = datetime(2026, 12, 23)
        self.assertEqual(core.last_due(self.bot, day.replace(hour=8, minute=30)), day.replace(hour=8, minute=30))
        self.assertEqual(core.last_due(self.bot, day.replace(hour=8, minute=29)),
                         day.replace(hour=8, minute=30) - timedelta(days=1))
        with self.records.db as db:
            db.execute("insert into run (bot, started, status, is_full) values ('t','2026-12-23 08:31:00','ok',1)")
        self.assertFalse(core.is_due(self.bot, self.records, day.replace(hour=23)))
        self.assertTrue(core.is_due(self.bot, self.records, day.replace(hour=8, minute=30) + timedelta(days=1)))


class PortalTest(unittest.TestCase):
    """The answers have the form of module/webui/api.py in the Blue Archive repo."""

    def ask(self, code, body):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(code)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with mock.patch.object(real_ba, "URL", f"http://127.0.0.1:{server.server_port}"):
                return real_ba.state()
        finally:
            server.shutdown()
            server.server_close()

    def test_states(self):
        def answer(on, running=0, pending=0, **more):
            return json.dumps({"is_running": on, "tasks": {"running": {"count": running}, "pending": {"count": pending},
                                                           **more}}).encode()
        self.assertEqual(self.ask(200, answer(False, pending=3)), real_ba.STOPPED)
        self.assertEqual(self.ask(200, answer(True)), real_ba.IDLE)
        self.assertEqual(self.ask(200, answer(True, running=1)), real_ba.BUSY)
        self.assertEqual(self.ask(200, answer(True, error="cannot load")), real_ba.BUSY)
        self.assertEqual(self.ask(500, b"{}"), real_ba.BUSY)
        self.assertEqual(self.ask(200, b"not json"), real_ba.BUSY)

    def test_closed(self):
        self.assertEqual(real_ba.state(), real_ba.CLOSED)


if __name__ == "__main__":
    unittest.main()
