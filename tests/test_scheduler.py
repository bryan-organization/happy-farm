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
from runner import ba_log  # noqa: E402
from runner import blue_archive as real_ba  # noqa: E402
from runner.farm import emulator_lock  # noqa: E402
from runner.records import Records  # noqa: E402
from scheduler import core  # noqa: E402

logging.disable(logging.CRITICAL)


class FakeBA:
    CLOSED, STOPPED, IDLE, BUSY = real_ba.CLOSED, real_ba.STOPPED, real_ba.IDLE, real_ba.BUSY
    EMULATOR = 0
    crashed = staticmethod(real_ba.crashed)

    def __init__(self, state):
        self.ended_by_itself = False
        self.now, self.calls, self.obeys, self.answers = state, [], True, True
        self.following = []  # when its next tasks are

    def state(self):
        return self.now

    def details(self):
        waiting = [{"name": "Cafe", "next_run": f"{t:%Y-%m-%d %H:%M:%S}"} for t in self.following]
        return self.now, {} if self.now == self.CLOSED or not self.answers else {
            "is_running": self.now != self.STOPPED, "state_description": "crashed" if self.ended_by_itself else "stopped", "tasks": {"waiting": {"count": len(waiting), "tasks": waiting}}}

    def is_off(self):
        return self.now in (self.CLOSED, self.STOPPED)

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
        self.ran, self.results, self.asked = [], [], []
        self.during = lambda stop_asked: None
        self.ba_times = []
        self.checks, self.check_ba = [], lambda records, should_stop: self.checks.append(records.get_state(core.BA_CHECKING)[0])

    def scheduler(self, ba):
        def run(bot, tasks, stop_asked):
            self.assertIn(ba.now, (ba.STOPPED, ba.CLOSED), "both bots at once")
            self.ran.append(bot.id)
            status = self.results.pop(0) if self.results else "ok"
            run_id = self.records.start_run(bot.id, full=not tasks)
            self.asked.append(tasks)
            self.assertEqual(json.loads(self.records.get_state("waits")[0])[bot.id], core.STARTING)
            self.during(stop_asked)
            if status == "killed":
                return -1
            self.records.end_run(run_id, status)
            return {"ok": 0, "failed": 1, "error": 2, "cancelled": 3}[status]
        made = core.Scheduler(self.records, lambda: [self.bot], run, ba, lambda: ba.calls.append("close game"),
                              lambda: self.ba_times, self.check_ba)
        made.off_since = datetime.now() - core.OFF_FOR  # it has been off for long enough
        return made

    def test_checks_blue_archive_in_its_game_before_that_is_closed(self):
        self.ba_times = [time(0, 0)]
        for problem in (None, OSError("broken")):
            ba = FakeBA(FakeBA.IDLE)
            scheduler = self.scheduler(ba)
            ba.following = [datetime.now() + timedelta(hours=9)]

            def check(records, should_stop):
                self.assertEqual((ba.now, records.get_state(core.BA_CHECKING)[0], should_stop()), (ba.STOPPED, "yes", False))
                records.ask(core.BLUE_ARCHIVE, "start")
                self.assertTrue(should_stop())  # the user wants that bot now
                records.db.execute("delete from request")
                ba.calls.append("check")
                if problem:
                    raise problem
            scheduler.check_ba = check
            scheduler.rest_blue_archive()
            self.assertEqual(ba.calls, ["stop", "check", "close game"])
            self.assertEqual(self.records.get_state(core.BA_CHECKING)[0], "")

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

    def tasks(self, *names):
        self.bot.tasks = [SimpleNamespace(name=n) for n in names]
        self.bot.start_task, self.bot.end_task = names[0], names[-1]

    def statuses(self, table):
        return [r[0] for r in self.records.db.execute(f"select status from {table} order by id")]

    def test_run_now_gets_the_emulator_like_a_daily_run(self):
        self.bot.daily_time = None
        ba = FakeBA(FakeBA.BUSY)
        scheduler = self.scheduler(ba)
        self.records.ask("t", "run")
        scheduler.tick()
        self.assertEqual((self.ran, scheduler.waits), ([], {"t": core.WAIT_BUSY}))
        self.assertEqual(json.loads(self.records.get_state("waits")[0]), {"t": core.WAIT_BUSY})
        ba.now = ba.IDLE
        scheduler.tick()
        scheduler.tick()
        self.assertEqual((self.ran, ba.calls, scheduler.waits), (["t"], ["stop", "close game", "start"], {}))
        self.assertEqual(self.statuses("request"), ["done"])

    def test_run_now_waits_for_a_manual_runner(self):
        self.bot.daily_time = None
        lock = emulator_lock(self.folder, 0)
        scheduler = self.scheduler(FakeBA(FakeBA.CLOSED))
        self.records.ask("t", "run")
        scheduler.tick()
        lock.release()
        self.assertEqual((self.ran, scheduler.waits), ([], {"t": core.WAIT_EMULATOR}))

    def test_some_tasks_in_order_with_the_game_opened_and_closed(self):
        self.tasks("open", "a", "b", "c", "close")
        self.records.ask("t", "run", ["c", "a"])
        scheduler = self.scheduler(FakeBA(FakeBA.CLOSED))
        scheduler.tick()
        scheduler.tick()  # it did not count as the daily run
        self.assertEqual(self.asked, [["open", "a", "c", "close"], []])

    def test_asking_twice_gives_one_run(self):
        self.records.ask("t", "run")
        self.records.ask("t", "run")
        scheduler = self.scheduler(FakeBA(FakeBA.CLOSED))
        scheduler.tick()
        scheduler.tick()
        self.assertEqual((self.ran, self.statuses("request")), (["t"], ["refused", "done"]))

    def test_run_now_does_not_wait_for_the_retry_time(self):
        self.results = ["error", "ok"]
        scheduler = self.scheduler(FakeBA(FakeBA.CLOSED))
        scheduler.tick()
        self.records.ask("t", "run")
        scheduler.tick()
        self.assertEqual(self.ran, ["t", "t"])

    def test_stopped_run_does_not_start_again_that_day(self):
        for result in ("cancelled", "killed"):  # killed: the runner did not listen
            with self.subTest(result):
                self.records.db.execute("delete from run")
                self.ran.clear()
                self.results = [result]
                seen = []

                def during(stop_asked):
                    seen.append(stop_asked())
                    self.records.ask("t", "stop")
                    seen.append(stop_asked())
                    seen.append(self.records.stop_asked(self.records.last_run("t")[0]["id"]))
                self.during = during
                scheduler = self.scheduler(FakeBA(FakeBA.CLOSED))
                scheduler.tick()
                scheduler.tick()
                self.assertEqual((self.ran, seen, scheduler.not_before), (["t"], [False, True, True], {}))
                self.assertFalse(core.is_due(self.bot, self.records, datetime.now()))
                self.assertTrue(core.is_due(self.bot, self.records, datetime.now() + timedelta(days=1)))

    def test_stop_while_it_still_waits(self):
        ba = FakeBA(FakeBA.BUSY)
        scheduler = self.scheduler(ba)
        self.records.ask("t", "run")
        scheduler.tick()
        self.records.ask("t", "stop")
        scheduler.tick()
        ba.now = ba.IDLE
        scheduler.tick()
        self.assertEqual((self.ran, ba.calls, self.statuses("run")), ([], [], ["cancelled"]))

    def test_run_again_after_a_stop(self):
        self.records.ask("t", "stop")
        self.records.ask("t", "run")
        self.scheduler(FakeBA(FakeBA.CLOSED)).tick()
        self.assertEqual(self.ran, ["t"])

    def test_stop_reaches_a_manual_runner(self):
        run_id = self.records.start_run("t")
        lock = emulator_lock(self.folder, 0)
        self.records.ask("t", "stop")
        self.scheduler(FakeBA(FakeBA.CLOSED)).tick()
        lock.release()
        self.assertTrue(self.records.stop_asked(run_id))

    def test_blue_archive_starts_only_after_the_run(self):
        ba = FakeBA(FakeBA.STOPPED)
        scheduler = self.scheduler(ba)
        lock = emulator_lock(self.folder, 0)
        self.records.ask(core.BLUE_ARCHIVE, "start")
        scheduler.tick()
        self.assertEqual((ba.calls, self.statuses("request")), ([], ["waiting"]))
        lock.release()
        scheduler.tick()
        self.assertEqual((ba.calls, self.statuses("request")), (["start"], ["done"]))

    def test_blue_archive_stopped_during_a_run_stays_off(self):
        ba = FakeBA(FakeBA.IDLE)
        self.during = lambda stop_asked: self.records.ask(core.BLUE_ARCHIVE, "stop")
        scheduler = self.scheduler(ba)
        scheduler.tick()
        scheduler.tick()
        self.assertEqual((ba.calls, ba.now), (["stop", "close game"], ba.STOPPED))
        self.assertFalse(scheduler.borrowed.exists())

    def test_blue_archive_with_a_closed_portal(self):
        self.records.ask(core.BLUE_ARCHIVE, "start")
        self.scheduler(FakeBA(FakeBA.CLOSED)).tick()
        self.assertEqual(self.statuses("request"), ["refused"])

    def daily(self, ba, days_ago=1):
        """A scheduler that dealt with Blue Archive's daily time so many days ago."""
        self.bot.daily_time, self.ba_times = None, [time(0, 0)]
        midnight = datetime.combine(datetime.now().date(), time(0, 0))
        self.records.set_state(core.BA_DAY, (midnight - timedelta(days=days_ago)).isoformat())
        return self.scheduler(ba)

    def test_blue_archive_starts_once_a_day(self):
        ba = FakeBA(FakeBA.STOPPED)
        scheduler = self.daily(ba)
        scheduler.tick()
        self.assertEqual(ba.calls, ["start"])
        ba.now = ba.STOPPED  # the user stopped it in its own portal
        scheduler.tick()
        self.assertEqual(ba.calls, ["start"])

    def test_new_scheduler_does_not_start_blue_archive_at_once(self):
        ba = FakeBA(FakeBA.STOPPED)
        scheduler = self.daily(ba)
        self.records.db.execute("delete from state")
        scheduler.tick()
        scheduler.tick()
        self.assertEqual(ba.calls, [])
        self.assertTrue(self.records.get_state(core.BA_DAY)[0])

    def test_blue_archive_not_before_its_time_or_without_one(self):
        ba = FakeBA(FakeBA.STOPPED)
        self.daily(ba, days_ago=0).tick()
        scheduler = self.daily(ba)
        self.ba_times = []
        scheduler.tick()
        self.assertEqual(ba.calls, [])

    def test_blue_archive_that_is_on_needs_nothing(self):
        ba = FakeBA(FakeBA.BUSY)
        ba.answers = False
        scheduler = self.daily(ba)
        before = self.records.get_state(core.BA_DAY)[0]
        scheduler.tick()
        self.assertEqual(self.records.get_state(core.BA_DAY)[0], before)  # it may be off, look again
        ba.answers = True
        scheduler.tick()
        self.assertGreater(self.records.get_state(core.BA_DAY)[0], before)
        self.assertEqual(ba.calls, [])

    def test_blue_archive_program_is_opened_for_the_day(self):
        ba = FakeBA(FakeBA.CLOSED)
        scheduler = self.daily(ba)
        scheduler.tick()
        self.assertEqual((ba.calls, self.records.get_state("program.blue_archive")[0]), ([], "on"))
        ba.now = ba.STOPPED
        scheduler.tick()
        self.assertEqual(ba.calls, ["start"])

    def test_blue_archive_that_does_not_start_is_tried_later(self):
        ba = FakeBA(FakeBA.STOPPED)
        ba.obeys = False
        scheduler = self.daily(ba)
        scheduler.tick()
        scheduler.tick()
        self.assertEqual(ba.calls, ["start"])
        scheduler.ba_not_before, ba.obeys = datetime.min, True
        scheduler.tick()
        self.assertEqual((ba.calls, ba.now), (["start", "start"], ba.BUSY))

    def crash(self, ba):
        ba.now, ba.ended_by_itself = ba.STOPPED, True

    def test_blue_archive_that_crashed_starts_again_a_few_times(self):
        ba = FakeBA(FakeBA.STOPPED)
        scheduler = self.daily(ba, 0)
        scheduler.tick()
        self.assertEqual(ba.calls, [])  # stopped, not crashed
        for _ in range(core.MAX_BA_RESTARTS):
            self.crash(ba)
            scheduler.tick()
            self.assertEqual((ba.calls, ba.now), (["close game", "start"], ba.BUSY))
            ba.calls.clear()
            scheduler.tick()
            self.assertEqual(ba.calls, [])
        self.crash(ba)
        scheduler.tick()
        self.scheduler(ba).tick()  # a new scheduler knows it too
        self.assertEqual(ba.calls, [])
        self.records.set_state(core.BA_DAY, (datetime.now() - timedelta(days=1)).isoformat())
        core.set_ba_restarts(self.records, core.MAX_BA_RESTARTS)  # as if all of that was a day ago
        scheduler.tick()  # its next time has come
        self.crash(ba)
        scheduler.tick()
        self.assertEqual(ba.calls, ["start", "close game", "start"])

    def test_blue_archive_that_crashed_is_left_alone(self):
        ba = FakeBA(FakeBA.STOPPED)
        scheduler = self.daily(ba, 0)
        self.crash(ba)
        lock = emulator_lock(self.folder, 0)
        scheduler.tick()
        lock.release()
        times, self.ba_times = self.ba_times, []
        scheduler.tick()
        self.ba_times = times
        self.records.ask(core.BLUE_ARCHIVE, "stop")  # the user does not want it
        scheduler.tick()
        scheduler.tick()
        self.assertEqual(ba.calls, [])

    def test_blue_archive_that_crashed_and_does_not_start(self):
        ba = FakeBA(FakeBA.STOPPED)
        scheduler = self.daily(ba, 0)
        self.crash(ba)
        ba.obeys = False
        scheduler.tick()
        scheduler.tick()
        self.assertEqual(ba.calls, ["close game", "start"])

    def test_blue_archive_waits_for_a_manual_runner(self):
        ba = FakeBA(FakeBA.STOPPED)
        scheduler = self.daily(ba)
        lock = emulator_lock(self.folder, 0)
        scheduler.tick()
        lock.release()
        self.assertEqual(ba.calls, [])
        scheduler.tick()
        self.assertEqual(ba.calls, ["start"])

    def test_blue_archive_stopped_by_the_user_waits_for_the_next_day(self):
        ba = FakeBA(FakeBA.STOPPED)
        scheduler = self.daily(ba)
        self.records.ask(core.BLUE_ARCHIVE, "stop")
        scheduler.tick()
        self.assertEqual(ba.calls, [])

    def test_both_missed_blue_archive_first(self):
        ba = FakeBA(FakeBA.STOPPED)
        scheduler = self.daily(ba)
        self.bot.daily_time = time(0, 0)
        scheduler.tick()
        self.assertEqual((ba.calls, self.ran), (["start"], []))
        ba.now = ba.IDLE
        scheduler.tick()
        # Its tasks are done, so it stays off, and the other one does not wait to see whether it is just starting
        self.assertEqual((ba.calls, self.ran), (["start", "stop", "close game"], ["t"]))

    def test_blue_archive_rests_when_its_tasks_are_done(self):
        ba = FakeBA(FakeBA.BUSY)
        scheduler = self.daily(ba, days_ago=0)
        scheduler.tick()
        ba.now, ba.following = ba.IDLE, [datetime.now() + timedelta(hours=3), datetime.now() + timedelta(minutes=1)]
        scheduler.tick()
        self.assertEqual(ba.calls, [])  # it tries something again in a minute
        ba.following = ba.following[:1]
        ba.obeys = False
        scheduler.tick()
        ba.obeys = True
        scheduler.tick()
        scheduler.tick()
        self.assertEqual((ba.calls, scheduler.borrowed.exists()), (["stop", "stop", "close game"], False))

    def test_blue_archive_rests_on_30_min_retry_but_waits_for_1_and_10_min(self):
        ba = FakeBA(FakeBA.IDLE)
        scheduler = self.daily(ba, days_ago=0)
        for minutes in (1, 10):
            ba.following = [datetime.now() + timedelta(minutes=minutes)]
            scheduler.tick()
            self.assertEqual(ba.calls, [], f"should wait for {minutes} min task")
        # 30-minute ClearAP/EventMission retry is beyond BA_SOON (15 min), so rest immediately
        ba.following = [datetime.now() + timedelta(minutes=30)]
        scheduler.tick()
        self.assertEqual(ba.calls, ["stop", "close game"])
        self.assertIsNone(scheduler.ba_started)

    def test_blue_archive_stops_after_max_session_even_with_short_retry(self):
        ba = FakeBA(FakeBA.IDLE)
        scheduler = self.daily(ba, days_ago=0)
        ba.following = [datetime.now() + timedelta(minutes=1)]
        scheduler.tick()
        self.assertEqual(ba.calls, [])
        self.assertIsNotNone(scheduler.ba_started)
        # After BA_MAX_SESSION (90 min) while IDLE, force rest to break any 1/10 min retry loop
        scheduler.ba_started = datetime.now() - core.BA_MAX_SESSION
        scheduler.tick()
        self.assertEqual(ba.calls, ["stop", "close game"])
        self.assertIsNone(scheduler.ba_started)

    def test_blue_archive_max_session_does_not_interrupt_busy_or_manual_fresh_start(self):
        ba = FakeBA(FakeBA.BUSY)
        scheduler = self.daily(ba, days_ago=0)
        ba.following = [datetime.now() + timedelta(minutes=1)]
        scheduler.ba_started = datetime.now() - core.BA_MAX_SESSION - timedelta(minutes=10)
        scheduler.tick()
        self.assertEqual(ba.calls, [])  # never stops while BUSY
        # Manual start resets ba_started so a freshly started session is not immediately stopped
        ba.now = ba.STOPPED
        scheduler.tick()
        self.assertIsNone(scheduler.ba_started)
        self.records.ask(core.BLUE_ARCHIVE, "start")
        scheduler.tick()
        self.assertEqual(ba.calls, ["start"])
        ba.now = ba.IDLE
        scheduler.tick()
        self.assertEqual(ba.calls, ["start"])  # fresh session still waits for 1-min task

    def test_blue_archive_does_not_rest_without_times_or_during_a_run(self):
        ba = FakeBA(FakeBA.IDLE)
        scheduler = self.daily(ba, days_ago=0)
        lock = emulator_lock(self.folder, 0)
        scheduler.tick()
        lock.release()
        self.ba_times = []
        scheduler.tick()
        self.assertEqual(ba.calls, [])

    def test_blue_archive_starts_at_each_of_its_times(self):
        now, ba = datetime.now().replace(microsecond=0), FakeBA(FakeBA.STOPPED)
        scheduler = self.daily(ba)
        self.ba_times = [(now - timedelta(hours=h)).time() for h in (2, 1)]
        self.records.set_state(core.BA_DAY, (now - timedelta(hours=2)).isoformat())  # the first one was done
        scheduler.tick()
        self.assertEqual((ba.calls, self.records.get_state(core.BA_DAY)[0]),
                         (["start"], (now - timedelta(hours=1)).isoformat()))

    def test_next_time(self):
        times, day = [time(3, 0), time(15, 0)], datetime(2026, 12, 24)
        for hour, following in ((2, day.replace(hour=3)), (3, day.replace(hour=15)), (16, datetime(2026, 12, 25, 3))):
            self.assertEqual(core.next_time(times, day.replace(hour=hour)), following)

    def test_blue_archive_settings(self):
        self.assertEqual(core.blue_archive_times(), [time(3, 0), time(15, 0)])
        file = self.folder / "blue_archive.toml"
        for text in ("", "enabled = true", 'enabled = true\ndaily_times = ["25:00"]', "enabled = true\ndaily_times = 3",
                     'enabled = false\ndaily_times = ["03:00"]'):
            file.write_text(text, encoding="utf-8")
            self.assertEqual(core.blue_archive_times(self.folder), [])

    def test_unknown_bot_is_refused(self):
        self.records.ask("nobody", "run")
        self.scheduler(FakeBA(FakeBA.CLOSED)).tick()
        self.assertEqual(self.statuses("request"), ["refused"])

    def test_old_requests_are_forgotten(self):
        scheduler = self.scheduler(FakeBA(FakeBA.CLOSED))
        old = (datetime.now() - timedelta(hours=2)).isoformat(sep=" ", timespec="seconds")
        self.records.ask("t", "run")
        self.records.db.execute("update request set created=?", (old,))
        self.records.set_state("alive", "")  # it only restarted: that run waited for Blue Archive
        scheduler.forget_old_requests()
        self.assertEqual(self.statuses("request"), ["waiting"])
        self.records.db.execute("update state set updated=?", (old,))
        scheduler.forget_old_requests()
        self.assertEqual(self.statuses("request"), ["refused"])

    def test_new_request_is_noticed_once(self):
        scheduler = self.scheduler(FakeBA(FakeBA.CLOSED))
        self.assertFalse(scheduler.news())
        self.records.ask("t", "run")
        self.assertEqual((scheduler.news(), scheduler.news()), (True, False))

    def test_closing_the_scheduler_stops_the_run_and_gives_the_emulator_back(self):
        other = SimpleNamespace(**{**vars(self.bot), "id": "u"})
        ba = FakeBA(FakeBA.IDLE)
        scheduler = self.scheduler(ba)
        scheduler.bots = lambda: [self.bot, other]

        def during(stop_asked):
            self.assertFalse(stop_asked())
            self.records.ask(core.SCHEDULER, "stop")
            self.assertTrue(stop_asked())
            self.assertTrue(self.records.db.execute("select stop_asked from run order by id desc").fetchone()[0])
        self.during, self.results = during, ["cancelled"]
        with mock.patch.object(core.time, "sleep"):
            scheduler.forever()  # ends by itself
        self.assertEqual((self.ran, ba.calls), (["t"], ["stop", "close game", "start"]))
        self.assertEqual((self.statuses("run"), self.statuses("request")), (["cancelled"], ["done"]))
        self.assertEqual(self.records.get_state("alive")[0], "")

    def test_old_request_to_close_does_not_end_a_new_scheduler(self):
        self.records.ask(core.SCHEDULER, "stop")
        scheduler = self.scheduler(FakeBA(FakeBA.CLOSED))
        with mock.patch.object(core.time, "sleep", side_effect=KeyboardInterrupt):
            self.assertRaises(KeyboardInterrupt, scheduler.forever)
        self.assertEqual(self.ran, ["t"])

    def test_blue_archive_closed_during_a_run_stays_off(self):
        ba = FakeBA(FakeBA.IDLE)
        scheduler = self.scheduler(ba)
        self.during = lambda stop_asked: scheduler.borrowed.unlink()  # as portal/programs.py does
        scheduler.tick()
        self.assertEqual((ba.calls, scheduler.holding), (["stop", "close game"], False))

    def test_runner_that_does_not_listen_is_ended(self):
        real, made = core.subprocess.Popen, []

        def sleeper(command, cwd):
            made.append((command, real([sys.executable, "-c", "import time; time.sleep(60)"])))
            return made[0][1]
        self.bot.close_after = ["vpn"]
        with mock.patch.object(core.subprocess, "Popen", sleeper), mock.patch.object(core, "STOP_LIMIT_SECONDS", 0), \
                mock.patch.object(core, "MuMu") as emulator:
            code = core.run_in_process(self.bot, ["a", "b"], lambda: True)
        emulator.return_value.stop_package.assert_called_once_with("vpn")  # that runner could not do it itself
        self.assertEqual(code, -1)
        self.assertEqual(made[0][0][1:], ["-m", "runner", "t", "--only", "a", "b"])
        self.assertIsNotNone(made[0][1].returncode)

    def test_run_in_process_uses_bot_run_limit_seconds(self):
        real = core.subprocess.Popen
        self.bot.close_after = []
        self.bot.run_limit_seconds = 1
        with mock.patch.object(core.subprocess, "Popen", lambda cmd, cwd: real([sys.executable, "-c", "import time; time.sleep(60)"])), \
                mock.patch.object(core, "RUN_LIMIT_SECONDS", 9999), mock.patch.object(core, "MuMu"):
            code = core.run_in_process(self.bot, [], lambda: False)
        self.assertEqual(code, -1)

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

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.logs = Path(tmp.name)
        patch = mock.patch.object(ba_log, "FOLDER", self.logs)  # not the log of the real bot
        patch.start()
        self.addCleanup(patch.stop)

    def test_task_that_goes_on_after_it_chose_its_next_time(self):
        """As ClearAP does: nothing is due any more, but it still claims rewards."""
        idle = json.dumps({"is_running": True, "tasks": {"running": {"count": 0}, "pending": {"count": 0}}}).encode()
        file, text = self.logs / "2026-12-24_aas.txt", ""
        for line, state in (("Start scheduler loop: aas", real_ba.IDLE), ("Scheduler: Start task `ClearAP`", real_ba.BUSY),
                            ("Delay task `ClearAP` to 2026-12-25 03:00:00", real_ba.BUSY),
                            ("Scheduler: End task `ClearAP`", real_ba.IDLE), ("Scheduler: Start task `Mail`", real_ba.BUSY),
                            ("Start scheduler loop: aas", real_ba.IDLE)):  # it was stopped during that task, and started again
            text += f"2026-12-24 15:12:58.430 | INFO | {line}   \n"
            file.write_text(text, encoding="utf-8")
            self.assertEqual(self.ask(200, idle), state, line)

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
        self.assertTrue(real_ba.is_off())


if __name__ == "__main__":
    unittest.main()
