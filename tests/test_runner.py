"""python -m unittest discover tests     (no emulator needed)"""
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["BLUE_ARCHIVE_URL"] = "http://127.0.0.1:1"  # never the real bot
from runner import blue_archive  # noqa: E402
from runner.config import ConfigError, load_bot  # noqa: E402
from runner import farm as farm_module  # noqa: E402
from runner.farm import Busy, Farm, Lock  # noqa: E402
from runner.records import Records  # noqa: E402
from runner.session import Outcome, Session, Step, Stopped  # noqa: E402

logging.disable(logging.CRITICAL)

INTERFACE = {
    "resource": [{"name": "x", "path": ["{PROJECT_DIR}/resource"]}],
    "task": [{"name": "start", "entry": "Start"}, {"name": "end", "entry": "End"},
             {"name": "hunt", "entry": "Hunt", "option": ["where", "level"],
              "pipeline_override": {"Row": {"roi": [1, 2, 3, 4], "expected": "base"}}},
             {"name": "mail", "entry": "Mail"}],
    "option": {"where": {"cases": [{"name": "slime", "pipeline_override": {"Row": {"expected": "slime"}}},
                                   {"name": "goblin", "pipeline_override": {"Row": {"expected": "goblin"}}}]},
               "level": {"cases": [{"name": "hard", "pipeline_override": {"Level": {"expected": "hard"}}}]}}}
SETTINGS = """
name = "Test"
repo = "bot"
package = "p"
start_task = "start"
end_task = "end"
task_limit_seconds = 10
[[task]]
name = "start"
[[task]]
name = "hunt"
limit_seconds = 99
[task.options]
where = "goblin"
[[task]]
name = "mail"
[[task]]
name = "end"
"""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "farm"  # what is next to it is also only for the tests
        (self.root / "bots").mkdir(parents=True)
        pipeline = self.root / "bot" / "assets" / "resource" / "pipeline"
        pipeline.mkdir(parents=True)
        (pipeline / "a.json").write_text(json.dumps({"Row": {"expected": "base"}}), encoding="utf-8")
        (self.root / "bot" / "assets" / "interface.json").write_text(json.dumps(INTERFACE), encoding="utf-8")
        self.settings(SETTINGS)

    def settings(self, text):
        (self.root / "bots" / "t.toml").write_text(text, encoding="utf-8")

    def load(self):
        return load_bot("t", self.root)


class ConfigTest(Base):
    def test_options_win_over_task_and_default_is_first_case(self):
        hunt = self.load().task("hunt")
        self.assertEqual(hunt.override, {"Row": {"roi": [1, 2, 3, 4], "expected": "goblin"},
                                         "Level": {"expected": "hard"}})
        self.assertEqual(hunt.options, {"where": "goblin", "level": "hard"})
        self.assertEqual((hunt.limit_seconds, self.load().task("mail").limit_seconds), (99, 10))

    def test_mistakes_are_reported(self):
        for old, new in (('"goblin"', '"dragon"'), ("where =", "wher ="), ('name = "mail"', 'name = "male"'),
                         ('end_task = "end"', 'end_task = "bye"'), ('name = "mail"', 'name = "hunt"')):
            self.settings(SETTINGS.replace(old, new, 1))
            with self.assertRaises(ConfigError, msg=new):
                self.load()


class FakeSession:
    def __init__(self, bad):
        self.bad, self.calls, self.connections = {k: list(v) for k, v in bad.items()}, [], 0

    def connect(self):
        self.connections += 1

    def run(self, task):
        self.calls.append(task.name)
        results = self.bad.get(task.name)
        ok = results.pop(0) if results else True
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        return Outcome(ok, "" if ok else "nothing appeared", 1.0, [Step(0.5, "Hunt", True, "read this")],
                       "Hunt", ["Row"], [] if ok else [(0.1, image), (0.9, image)], [(0.4, image), (0.9, image)])

    def read_screen(self, image):
        return [((1, 2, 3, 4), "購買", 0.9)]


class FakeEmulator:
    def ensure_ready(self):
        return False


class FarmTest(Base):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(blue_archive, "state", return_value=blue_archive.CLOSED)
        self.ba_state = patch.start()
        self.addCleanup(patch.stop)

    def test_stops_when_blue_archive_is_started_meanwhile(self):
        self.ba_state.side_effect = [blue_archive.CLOSED, blue_archive.BUSY]
        with self.assertRaises(Busy):
            self.go()

    def go(self, **bad):
        bot = self.load()
        records = Records(self.root / "records")
        self.addCleanup(records.db.close)
        session = FakeSession(bad)
        run_id = records.start_run("t")
        failed = Farm(bot, records, session, FakeEmulator()).run(run_id, bot.tasks)
        records.end_run(run_id, "failed" if failed else "ok")
        return session, failed, records.last_run("t")

    def test_all_ok(self):
        session, failed, (run, rows) = self.go()
        self.assertEqual((session.calls, failed), (["start", "hunt", "mail", "end"], []))
        self.assertEqual((run["status"], {r["status"] for r in rows}), ("ok", {"ok"}))

    def test_retry_restarts_the_game_and_can_succeed(self):
        session, failed, _ = self.go(hunt=[False])
        self.assertEqual((session.calls, failed), (["start", "hunt", "start", "hunt", "mail", "end"], []))
        self.assertEqual(session.connections, 1)

    def test_other_tasks_go_on_after_two_failures(self):
        session, failed, (_, rows) = self.go(hunt=[False, False])
        self.assertEqual((session.calls[-2:], failed), (["mail", "end"], ["hunt"]))
        self.assertEqual(sum(r["status"] == "failed" for r in rows), 2)

    def test_game_that_does_not_start_skips_tasks_but_still_closes(self):
        session, failed, _ = self.go(start=[False, False])
        self.assertEqual((session.calls, failed), (["start", "start", "end"], ["start"]))

    def test_report_has_what_an_agent_needs(self):
        _, _, (_, rows) = self.go(hunt=[False])
        folder = Path(next(r["error_dir"] for r in rows if r["error_dir"]))
        text = (folder / "report.md").read_text(encoding="utf-8")
        for part in ("nothing appeared", "read this", "購買", "pipeline/a.json", '"expected": "goblin"'):
            self.assertIn(part, text)
        self.assertEqual({p.name for p in folder.iterdir()}, {"report.md", "screen_1.png", "screen_at_failure.png"})

    def test_screens_of_a_task_that_went_through_are_kept(self):
        _, _, (_, rows) = self.go(hunt=[False])
        for row in rows:
            self.assertEqual(bool(row["proof_dir"]), row["status"] == "ok")
        self.assertEqual(sorted(p.name for p in Path(rows[0]["proof_dir"]).iterdir()), ["1_0s.jpg", "2_1s.jpg"])

    def test_old_database_gets_the_new_column(self):
        folder = self.root / "records"
        records = Records(folder)
        records.db.execute("alter table task_run drop column proof_dir")
        records.db.close()
        records = Records(folder)
        self.addCleanup(records.db.close)
        records.end_task(records.start_task(records.start_run("t"), "hunt", 1), Outcome(True), "", "somewhere")
        self.assertEqual(records.last_run("t")[1][0]["proof_dir"], "somewhere")

    def session(self, *steps):
        """A task that goes through these steps, one at each look."""
        session, todo = Session.__new__(Session), list(steps)
        job = SimpleNamespace(done=False, succeeded=True)
        watcher = SimpleNamespace(steps=[], last_node="", waiting_for=[])
        watcher.reset = watcher.steps.clear

        def look(_):
            if todo:
                watcher.steps.append(Step(0, todo.pop(0), True))
                session.controller.cached_image = np.full((1, 1, 3), len(watcher.steps), dtype=np.uint8)
            else:
                job.done = True
        session.watcher, session.tasker = watcher, SimpleNamespace(post_task=lambda *a: job)
        session.controller = SimpleNamespace(cached_image=None)
        session.home_steps, session.should_stop = {"GoHome", "Home"}, lambda: False
        session.screenshot = lambda: np.full((1, 1, 3), 99, dtype=np.uint8)
        with mock.patch("runner.session.time.sleep", look):
            return [int(image[0, 0, 0]) for _, image in session.run(self.load().task("mail")).proof]

    def test_proof_is_from_before_the_way_home(self):
        self.assertEqual(self.session("GoHome", "Open", "Claim", "GoHome", "Home"), [2, 3])
        self.assertEqual(self.session("Open", "Claim", "Done"), [1, 2, 3, 99])  # ends on its own page
        self.assertEqual(self.session("GoHome", "Home"), [99])
        self.assertEqual(self.session(*"abcdef", "Home"), [3, 4, 5, 6])

    def test_run_that_died_is_closed_by_the_next_one(self):
        records = Records(self.root / "records")
        self.addCleanup(records.db.close)
        first = records.start_run("t")
        records.start_task(first, "hunt", 1)
        records.start_run("t")
        self.assertEqual(records.db.execute("select status from run where id=?", (first,)).fetchone()[0], "stopped")
        self.assertEqual(records.db.execute("select status from task_run").fetchone()[0], "failed")

    def test_stop_from_the_portal(self):
        """Through run_bot, with only the emulator and MaaFramework replaced."""
        folder, closed = self.root / "records", []
        portal = Records(folder)
        self.addCleanup(portal.db.close)

        class StoppedSession(FakeSession):
            def __init__(self, *args):
                super().__init__({})

            def run(self, task):
                if task.name == "hunt":
                    assert not self.should_stop()
                    portal.ask_stop("t")
                    assert self.should_stop()
                    raise Stopped
                return super().run(task)

        class Emulator(FakeEmulator):
            adb_path = serial = ""

            def __init__(self, index):
                pass

            def stop_package(self, package):
                closed.append(package)

        bot = self.load()
        with mock.patch.multiple(farm_module, Session=StoppedSession, MuMu=Emulator), self.assertRaises(Stopped):
            farm_module.run_bot(bot, bot.tasks, folder)
        run, rows = portal.last_run("t")
        self.assertEqual((run["status"], closed), ("cancelled", ["p"]))
        self.assertEqual([(r["task"], r["status"]) for r in rows], [("start", "ok"), ("hunt", "failed")])
        self.assertEqual(rows[1]["error_dir"], "")  # nothing to repair
        Lock(folder / "emulator-0.lock").release()  # is free again

    def test_stop_in_the_middle_of_a_task(self):
        job = SimpleNamespace(done=False)
        session = Session.__new__(Session)
        session.watcher = SimpleNamespace(reset=lambda: None, steps=[])
        session.tasker = SimpleNamespace(post_task=lambda *a: job, post_stop=lambda: setattr(job, "done", True))
        session.should_stop = lambda: True
        with self.assertRaises(Stopped):
            session.run(self.load().task("mail"))
        self.assertTrue(job.done)

    def test_only_one_runner_per_emulator(self):
        lock = Lock(self.root / "e.lock")
        with self.assertRaises(Busy):
            Lock(self.root / "e.lock")
        lock.release()
        Lock(self.root / "e.lock").release()


if __name__ == "__main__":
    unittest.main()
