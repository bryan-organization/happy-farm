"""python -m unittest discover tests     (no emulator needed)"""
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from maa.controller import CustomController
from maa.tasker import Tasker
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["BLUE_ARCHIVE_URL"] = "http://127.0.0.1:1"  # never the real bot
from runner import ba_check, blue_archive, check, status  # noqa: E402
from runner.config import ConfigError, load_bot, next_other_schedule  # noqa: E402
from runner import farm as farm_module  # noqa: E402
from runner.farm import Busy, Farm, Lock, emulator_in_use  # noqa: E402
from runner.records import Records, report  # noqa: E402
from runner.session import Outcome, Session, Step, Stopped, _Watcher, load_resource, steps_from  # noqa: E402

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

    def test_repeat_and_run_limit_settings(self):
        extra = ('run_limit_seconds = 18000\n'
                 '[repeat]\ntimes = 3\ntasks = ["hunt", "mail"]\nclaim_task = "mail"\n'
                 'exchange_task = "mail"\nstop_when_event_done = true\nmin_buffer_minutes = 60\n')
        self.settings(SETTINGS.replace("[[task]]", extra + "[[task]]", 1))
        bot = self.load()
        self.assertEqual(bot.run_limit_seconds, 18000)
        self.assertEqual((bot.repeat.times, bot.repeat.tasks, bot.repeat.claim_task, bot.repeat.exchange_task,
                          bot.repeat.stop_when_event_done, bot.repeat.min_buffer_minutes),
                         (3, ["hunt", "mail"], "mail", "mail", True, 60))
        for bad in ("run_limit_seconds = 30\n",
                    '[repeat]\ntimes = 6\ntasks = ["hunt"]\n',
                    '[repeat]\ntimes = -1\ntasks = ["hunt"]\n',
                    '[repeat]\ntimes = true\ntasks = ["hunt"]\n',
                    '[repeat]\ntimes = "forever"\ntasks = ["hunt"]\n',
                    '[repeat]\ntimes = "until_done"\ntasks = ["hunt"]\nstop_when_event_done = false\n',
                    '[repeat]\ntimes = 2\ntasks = ["unknown"]\n',
                    '[repeat]\ntimes = 2\ntasks = ["start"]\n',
                    '[repeat]\ntimes = 2\ntasks = ["hunt"]\nexchange_task = "end"\n',
                    '[repeat]\ntimes = 2\ntasks = ["hunt"]\nmin_buffer_minutes = -5\n'):
            self.settings(SETTINGS.replace("[[task]]", bad + "[[task]]", 1))
            with self.assertRaises(ConfigError, msg=bad):
                self.load()
        until_done = '[repeat]\ntimes = "until_done"\ntasks = ["hunt"]\nstop_when_event_done = true\n'
        self.settings(SETTINGS.replace("[[task]]", until_done + "[[task]]", 1))
        self.assertEqual(self.load().repeat.times, "until_done")

    def test_next_other_schedule(self):
        (self.root / "bots" / "a.toml").write_text(
            'name = "BotA"\n[schedule]\nenabled = true\ndaily_time = "05:00"\n[emulator]\nindex = 0\n', encoding="utf-8")
        (self.root / "bots" / "b.toml").write_text(
            'name = "BotB"\n[schedule]\nenabled = false\ndaily_time = "17:00"\n[emulator]\nindex = 0\n', encoding="utf-8")
        (self.root / "bots" / "c.toml").write_text(
            'name = "BotC"\n[schedule]\nenabled = true\ndaily_time = "16:30"\n[emulator]\nindex = 1\n', encoding="utf-8")
        (self.root / "blue_archive.toml").write_text(
            'enabled = true\ndaily_times = ["03:00", "15:00"]\n', encoding="utf-8")
        self.assertEqual(next_other_schedule(self.root, datetime(2026, 12, 30, 16, 0), 0, "t"),
                         (datetime(2026, 12, 31, 3, 0), "Blue Archive"))
        self.assertEqual(next_other_schedule(self.root, datetime(2026, 12, 30, 4, 0), 0, "t"),
                         (datetime(2026, 12, 30, 5, 0), "BotA"))
        self.assertEqual(next_other_schedule(self.root, datetime(2026, 12, 30, 4, 0), 0, "a"),
                         (datetime(2026, 12, 30, 15, 0), "Blue Archive"))
        self.assertEqual(next_other_schedule(self.root, datetime(2026, 12, 30, 16, 0), 1, "t"),
                         (datetime(2026, 12, 30, 16, 30), "BotC"))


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


RULE = {"entry": "Hunt", "page": "Title", "read": {"tickets": "Tickets", "mark": "Mark"},
        "done": {"tickets": "^0/", "mark": "^$"}, "left": {"tickets": "^[1-9]"}, "ignore": {"where=goblin": ["mark"]}}


class Game:
    """A session on a page. readings: what each step finds, one after the other; None is not recognised."""
    home_step = "Home"

    def __init__(self, opens=True, **readings):
        self.opens, self.readings, self.calls = opens, readings, []

    def run(self, task):
        self.calls.append(task.entry)
        if task.entry not in self.readings:
            return Outcome(self.opens or task.entry == "Home")
        assert task.override[task.entry]["action"] == "DoNothing" and task.override[task.entry]["next"] == []
        found = self.readings[task.entry]
        found = found.pop(0) if isinstance(found, list) else found
        return Outcome(found is not None, steps=[Step(0, task.entry, True, found or "")])

    def screenshot(self):
        return "page"


class CheckTest(Base):
    def check(self, game, rule=RULE, options=None, steps=()):
        task = self.load().task("hunt")
        task.check, task.options = rule, options or {}
        with mock.patch.object(check.time, "sleep"):
            return check.check(game, task, Outcome(True, steps=[Step(0, *s) for s in steps]))

    def test_what_the_game_shows(self):
        for tickets, mark, state in (("0/40", None, "done"), ("10/40", None, "left"), ("0/40", "", "unknown"), (None, None, "unknown"),
                                     (["0/40", "8/40", "0/40", "8/40"], None, "unknown"), (["0/40", None, "0/40", None], None, "unknown"),
                                     ([None, "0/40", "0/40"], None, "done"), (["0/40", "8/40", "8/40"], None, "left"),
                                     ("nonsense", None, "unknown")):
            game = Game(Title="t", Tickets=tickets, Mark=mark)
            self.assertEqual(self.check(game).state, state, (tickets, mark))
            self.assertEqual(game.calls[-1], "Home")
        found = self.check(Game(Title="t", Tickets="0/40", Mark=""))
        self.assertEqual((found.evidence, found.screens), ("tickets 0/40，mark 有", [(0.0, "page")]))

    def test_another_page_or_none_decides_nothing(self):
        for game in (Game(opens=False), Game(Title=None, Tickets="0/40", Mark=None), Game(Title=["t", None], Tickets="0/40", Mark=None)):
            self.assertEqual((self.check(game).state, game.calls[-1]), ("unknown", "Home"))

    def test_nothing_of_the_kind_today_is_done(self):
        rule = {**RULE, "none": "NoEvent"}
        self.assertIn("NoEvent", check.steps_of(rule))
        for steps, state in (([Step(0, "NoEvent", True)], "done"), ([Step(0, "NoEvent", False)], "unknown"), ([], "unknown")):
            game = Game(Title=None, Tickets=None, Mark=None)
            read = game.run
            game.run = lambda task: Outcome(True, steps=steps) if task.entry == "Hunt" else read(task)
            self.assertEqual((self.check(game, rule).state, game.calls[-1]), (state, "Home"))

    def test_what_an_option_turned_off_is_ignored(self):
        self.assertEqual(self.check(Game(Title="t", Tickets="0/40", Mark=""), options={"where": "goblin"}).state, "done")

    def test_from_the_steps_of_the_task_itself(self):
        rule = {"seen": ["Nothing"], "less": ["Before", "After"]}
        for steps, state in (([("Nothing", True, "")], "done"), ([("Nothing", False, "")], "unknown"), ([], "unknown"),
                             ([("Before", True, "6,696,142"), ("After", True, "6,696,112")], "done"),
                             ([("Before", True, "6,696,142"), ("After", True, "6,696,142")], "unknown"),
                             ([("Before", True, "6,696,142")], "unknown")):
            game = Game()
            self.assertEqual((self.check(game, rule, steps=steps).state, game.calls), (state, []))

    def test_no_rule(self):
        self.assertIsNone(self.check(Game(), {}))

    def test_rules_come_from_the_repo_of_the_bot(self):
        (self.root / "bot" / "assets" / "checks.json").write_text(json.dumps({"doc": [], "hunt": RULE}), encoding="utf-8")
        self.assertEqual((self.load().task("hunt").check, self.load().task("mail").check), (RULE, {}))
        self.assertEqual(set(check.steps_of(RULE)), {"Hunt", "Title", "Tickets", "Mark"})


class BlueArchiveCheckTest(Base):
    def go(self, code, should_stop=lambda: False):
        """code: what the other program does; it gets the folder as its argument."""
        records = Records(self.root / "records")
        self.addCleanup(records.db.close)
        ok = ba_check.check(records, should_stop, lambda folder: [sys.executable, "-c", code, str(folder)])
        self.assertFalse(emulator_in_use(self.root / "records", 0))
        return ok, {t: (r["state"], r["evidence"], r["picture"]) for t, r in records.ba_checks(datetime.min).items()}

    def test_decides_from_what_that_program_read(self):
        rule = {"page": True, "picture": "a.jpg", "done": {"t": "^0/"}, "left": {"t": "^[1-9]"}}
        results = {
            "Done": {**rule, "readings": [{"t": "0/5"}] * 2}, "Left": {**rule, "readings": [{"t": "3/5"}] * 2},
            "Changed": {**rule, "readings": [{"t": "0/5"}, {"t": "3/5"}]}, "Once": {**rule, "readings": [{"t": "0/5"}]},
            "Elsewhere": {**rule, "page": False, "readings": [{"t": "0/5"}] * 2}, "Nothing": {**rule, "readings": []},
            "NoRule": {**rule, "done": {}, "readings": [{"t": "0/5"}] * 2}, "Missing": {**rule, "readings": [{"u": ""}] * 2},
            "Error": {"error": "x", "picture": ""}}
        ok, found = self.go("import sys, pathlib; pathlib.Path(sys.argv[1], 'result.json').write_text(" + ascii(json.dumps(results)) + ")")
        self.assertTrue(ok)
        self.assertEqual({t: f[0] for t, f in found.items()}, {
            "Done": "done", "Left": "left", **dict.fromkeys(("Changed", "Once", "Elsewhere", "Nothing", "NoRule", "Missing", "Error"), "unknown")})
        self.assertEqual((found["Left"][1], found["Nothing"][1], found["Error"][2]), ("t 3/5", "入唔到嗰頁", ""))
        self.assertTrue(found["Done"][2].endswith("a.jpg"))

    def test_keeps_what_the_player_has(self):
        for number, (text, found) in enumerate((('{"石": {"value": 5}}', {"石": 5}), ("[", {}), ("[1]", {}), ('{"石": 5}', {}))):
            with self.subTest(text):
                files = {"result": "{}", "status": text}
                ok, _ = self.go("import sys, pathlib\nfor n, t in " + ascii(files) + ".items(): pathlib.Path(sys.argv[1], n + '.json').write_text(t, encoding='utf-8')")
                records = Records(self.root / "records")
                self.addCleanup(records.db.close)
                self.assertTrue(ok)
                self.assertEqual({n: v["value"] for n, v in records.newest_status("blue_archive").items()}, found)
                records.db.execute("delete from status")
                time.sleep(1.1)

    def test_results_before_a_hang_count(self):
        code = "import sys, pathlib, time; pathlib.Path(sys.argv[1], 'result.json').write_text('{\"A\": {}}'); time.sleep(60)"
        with mock.patch.object(ba_check, "LIMIT_SECONDS", 2):
            self.assertEqual(self.go(code), (True, {"A": ("unknown", "入唔到嗰頁", "")}))

    def test_no_result_changes_nothing(self):
        for code in ("raise SystemExit(1)", "import sys, pathlib; pathlib.Path(sys.argv[1], 'result.json').write_text('[')",
                     "import sys, pathlib; pathlib.Path(sys.argv[1], 'result.json').write_text('[]')"):
            self.assertEqual(self.go(code), (False, {}))
            time.sleep(1.1)  # its folder has the time as its name

    def test_can_be_stopped(self):
        begun = time.monotonic()
        self.assertEqual(self.go("import time; time.sleep(60)", lambda: True), (False, {}))
        self.assertLess(time.monotonic() - begun, 10)


SHOP = {"list": [0, 100, 300, 300], "swipe": [150, 300, 150, 200], "limited": "限|\\d/\\d", "price": [-20, 10, 40, 40],
        "left": r"(?P<again>\d+)次(?P<bought>\d+)/(?P<limit>\d+)$",
        "other_money": {"width": 20, "lower": [0, 0, 200], "upper": [50, 50, 255], "count": 40}}


class Shop:
    """A session on a list of items: (y in the list, x, limit text, price text, costs stones). It shows 300 of its pixels."""
    home_step = ""

    def __init__(self, items, length=700, misread=None):
        self.items, self.length, self.at, self.reads, self.misread = items, length, 0, 0, misread or {}
        self.wall = np.random.default_rng(1).integers(0, 90, (length // 10, 30, 3), dtype=np.uint8).repeat(10, 0).repeat(10, 1)
        for y, x, _, _, stones in items:
            if stones:
                self.wall[y + 15:y + 35, x - 35:x - 15] = (255, 20, 20)  # BGR

    def screenshot(self):
        image = np.zeros((450, 300, 3), dtype=np.uint8)
        image[100:400] = self.wall[self.at:self.at + 300]
        return image

    def swipe(self, x1, y1, x2, y2):
        self.at = min(max(self.at + (y1 - y2) * 3 // 2, 0), self.length - 300)

    def read_screen(self, image):
        self.reads += 1
        found = []
        for y, x, limit, price, _ in self.items:
            limit = self.misread.get((self.reads, limit), limit)
            found += [((left, top - 8, width, 16), part, 1.0) for left, top, width, part in
                      ((x - 50, y - self.at + 100, 100, limit), (x - 15, y - self.at + 125, 30, price)) if 100 <= top <= 400]
        return found


class StatusTest(Base):
    ITEMS = [(40, 80, "限2次0/2", "1,000", False), (40, 220, "限5次5/5", "300", False), (200, 80, "限3次1/3", "50", False),
             (200, 220, "限9次0/9", "400", True), (420, 80, "限45次5/45", "100", False), (420, 220, "", "10", False),
             (640, 80, "限1次0/1", "7", False)]

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(status.time, "sleep")
        patch.start()
        self.addCleanup(patch.stop)

    def test_numbers(self):
        for text, found in (("390,241", {"value": 390241}), ("42,410 +", {"value": 42410}), ("29/100", {"value": 29, "max": 100}),
                            ("0", {"value": 0}), ("16／100", {"value": 16, "max": 100}), ("1.998,920", {"value": 1998920}), ("129", {"value": 129}), ("39,24", {}),
                            ("390,2411", {}), ("007", {}), ("yes", {}), ("", {})):
            self.assertEqual(status.number(text), found, text)

    def test_last_day(self):
        for text, day in (("交換期間：2027/01/0610:59まで", "2027-01-06"), ("活動剩餘16日", "2027-01-13"), ("2027/13/01", ""), ("", "")):
            self.assertEqual(status.last_day(text, datetime(2026, 12, 28).date()), day)

    def test_cost_of_what_is_left(self):
        """Neither what is sold out, nor without a limit, nor for stones."""
        self.assertEqual(status.shop_cost(Shop(self.ITEMS), SHOP), 2000 + 100 + 4000 + 7)
        wide = [(y, x, limit.replace("/", "／"), price, stones) for y, x, limit, price, stones in self.ITEMS]
        self.assertEqual(status.shop_cost(Shop(wide), SHOP), 6107)
        # BrownDust2 shows no price any more when all are bought
        sold = [(y, x, limit, "購買完成" if limit == "限5次5/5" else price, stones) for y, x, limit, price, stones in self.ITEMS]
        self.assertEqual(status.shop_cost(Shop(sold), SHOP), 6107)

    def test_misread_once_is_no_problem_but_always_is(self):
        shop = Shop(self.ITEMS, misread={(1, "限3次1/3"): "限3次1/8"})
        self.assertEqual(status.shop_cost(shop, SHOP), 6107)
        broken = [(40, 80, "限2次0/7", "1,000", False), *self.ITEMS[1:]]
        self.assertIsNone(status.shop_cost(Shop(broken), SHOP))
        self.assertIsNone(status.shop_cost(Shop([]), SHOP))

    def test_reads_pages(self):
        rule = {"pages": [{"entry": "Home", "page": "Title", "read": {"石": "Stones", "AP": "Ap"}},
                          {"entry": "Event", "page": "Shop", "none": "NoEvent", "read": {"活動代幣": "Token"}}]}
        for readings, found in (
                ({"Title": "t", "Stones": "5,000", "Ap": "3/9"}, {"石": {"value": 5000}, "AP": {"value": 3, "max": 9}}),
                ({"Title": "t", "Stones": ["5,000", "8,000", "8,000"], "Ap": ["1/9", "2/9", "1/9", "2/9"]}, {"石": {"value": 8000}}),
                ({"Title": None, "Stones": "5,000", "Ap": "3/9"}, {}),
                ({"Title": None, "Shop": None, "NoEvent": "x"}, {"活動代幣": {"value": None}}),
                ({"Title": None, "Shop": "x", "Token": "20"}, {"活動代幣": {"value": 20}})):
            readings = {"Title": None, "Stones": None, "Ap": None, "Shop": None, "NoEvent": None, "Token": None, **readings}
            self.assertEqual(status.collect(Game(**readings), rule), found)

    def test_newest_of_each_number(self):
        records = Records(self.root / "records")
        self.addCleanup(records.db.close)
        for found in ({"石": {"value": 1}, "錢": {"value": 2}}, {"石": {"value": 3}}, {}):
            records.add_status("t", found)
        self.assertEqual({n: v["value"] for n, v in records.newest_status("t").items()}, {"石": 3, "錢": 2})
        self.assertEqual(records.newest_status("u"), {})


OCR_MODEL = Path(__file__).resolve().parents[2] / "brown-dust-2-bot" / "assets" / "resource" / "model" / "ocr"


def number(text, **fields):
    return {"recognition": "OCR", "roi": [0, 0, 400, 120], "expected": text, "timeout": 300, "post_delay": 0, **fields}


PIPELINE = {
    "Start": {"next": ["Before", "[JumpBack]Popup"]},
    "Popup": number("111", action="Click"),
    "Before": number("^[2-9]", next=["Press"]),
    "Press": number("^[2-9]", action="Click", next=["After"]),
    "After": number("^[2-9]", next=["GoHome"]),
    "GoHome": {"next": ["Home"]},
    "Home": number("555", action="DoNothing"),
    "Lost": number("^[2-9]", next=["Never"]),
    "Never": number("999"),
    "Recovers": number("^[2-9]", next=["Never"], on_error=["Home"]),
    "Broken": {"next": ["CannotOpen"]},
    "CannotOpen": number("^[2-9]", action="StartApp", package="p", next=["Home"])}


class Pictures(CustomController):
    """Shows one number after the other, the next one after each click. Apps cannot be opened."""
    def __init__(self, *numbers):
        self.pictures = []
        for text in numbers:
            image = Image.new("RGB", (1280, 720), "white")
            ImageDraw.Draw(image).text((40, 30), text, fill="black", font=ImageFont.load_default(48))
            self.pictures.append(np.array(image))
        super().__init__()

    def screencap(self):
        return self.pictures[0]

    def click(self, x, y):
        self.pictures = self.pictures[1:] or self.pictures
        return True

    def get_features(self):
        return 0

    def request_uuid(self):
        return "pictures"

    def start_app(self, intent):
        return False

    def connect(self, *_):
        return True

    stop_app = swipe = touch_down = touch_move = touch_up = click_key = input_text = key_down = key_up = scroll = connect


@unittest.skipUnless(OCR_MODEL.is_dir(), "needs the text model of brown-dust-2-bot")
class StepsTest(Base):
    """With the real MaaFramework, on pictures: its events name another step than the one they are about."""

    def go(self, entry, *numbers):
        (self.root / "bot" / "assets" / "resource" / "pipeline" / "a.json").write_text(json.dumps(PIPELINE), encoding="utf-8")
        session = Session.__new__(Session)
        session.resource = load_resource(self.load(), self.root / "maa")
        self.assertTrue(session.resource.post_ocr_model(OCR_MODEL).wait().succeeded)
        session.controller, session.tasker, session.watcher = Pictures(*numbers), Tasker(), _Watcher()
        session.tasker.add_context_sink(session.watcher)
        session.home_steps, session.should_stop = steps_from(session.resource, "GoHome"), lambda: False
        session.connect()
        task = self.load().task("mail")
        task.entry = entry
        return task, session.run(task)

    def steps(self, outcome):
        return [(s.node, s.ok, s.text) for s in outcome.steps]

    def test_each_step_has_its_own_name_and_text(self):
        task, outcome = self.go("Start", "111", "3,456", "555")
        self.assertEqual(self.steps(outcome), [
            ("Start", True, ""), ("Popup", True, "111"), ("Before", True, "3,456"), ("Press", True, "3,456"),
            ("After", True, "555"), ("GoHome", True, ""), ("Home", True, "555")])
        self.assertEqual((outcome.ok, outcome.last_node, outcome.waiting_for), (True, "Home", []))
        for rule, state, evidence in (({"less": ["Before", "After"]}, "done", "3,456 → 555"), ({"seen": ["Home"]}, "done", "見到 555"),
                                      ({"less": ["After", "Before"]}, "unknown", "555 → 3,456"), ({"seen": ["Never"]}, "unknown", None)):
            found = check._look_back(rule, outcome)
            self.assertEqual((found.state, found.evidence), (state, evidence or "任務入面見唔到結果"))

    def test_nothing_appeared(self):
        task, outcome = self.go("Lost", "222")
        self.assertEqual(self.steps(outcome), [("Lost", True, "222"), ("Lost", False, "")])
        self.assertEqual((outcome.last_node, outcome.waiting_for), ("Lost", ["Never"]))
        self.assertIn("after step Lost, none of", outcome.reason)
        text = report(self.load(), task, 1, outcome, [], [])
        for part in ("ok      Lost  read: 222", "FAILED  Lost  (nothing expected appeared after it)", "`Never` in"):
            self.assertIn(part, text)
        self.assertEqual(check._look_back({"seen": ["Never"]}, outcome).state, "unknown")

    def test_goes_on_after_nothing_appeared(self):
        _, outcome = self.go("Recovers", "555")
        self.assertEqual(self.steps(outcome), [("Recovers", True, "555"), ("Recovers", False, ""), ("Home", True, "555")])
        self.assertTrue(outcome.ok)

    def test_step_that_was_found_but_could_not_act(self):
        task, outcome = self.go("Broken", "222")
        self.assertEqual(self.steps(outcome), [("Broken", True, ""), ("CannotOpen", False, "222")])
        self.assertEqual((outcome.last_node, outcome.reason), ("CannotOpen", "step CannotOpen was found, but its action failed"))
        self.assertIn("`CannotOpen` in", report(self.load(), task, 1, outcome, [], []))
        self.assertEqual(check._look_back({"seen": ["CannotOpen"]}, outcome).state, "unknown")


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

    def test_task_that_did_not_do_all_is_done_again(self):
        """It says ok, but the game shows that something is left."""
        left, done = (check.Result(state, "tickets", [(0.0, np.zeros((9, 16, 3), dtype=np.uint8))]) for state in ("left", "done"))
        for found, failed, statuses in (([left, done], [], ["failed", "ok"]), ([left, left], ["hunt"], ["failed", "failed"])):
            with self.subTest(statuses), mock.patch.object(
                    check, "check", lambda session, task, outcome: found.pop(0) if task.name == "hunt" else None):
                session, names, (_, rows) = self.go()
                rows = [r for r in rows if r["task"] == "hunt"]
                self.assertEqual((names, [r["status"] for r in rows]), (failed, statuses))
                self.assertIn("something is left: tickets", rows[0]["reason"])
                self.assertTrue((Path(rows[0]["error_dir"]) / "screen_at_failure.png").is_file())
                if not failed:
                    self.assertEqual((rows[1]["checked"], rows[1]["evidence"]), ("done", "tickets"))
                    self.assertTrue((Path(rows[1]["proof_dir"]) / "check.jpg").is_file())

    def test_reads_what_the_player_has_before_the_game_is_closed(self):
        (self.root / "bot" / "assets" / "status.json").write_text('{"pages": []}', encoding="utf-8")
        seen = []
        for problem, failed in (({"return_value": {"石": {"value": 5}}}, {}), ({"side_effect": ValueError}, {}),
                                ({"return_value": {}}, {"start": [False, False]})):
            with mock.patch.object(farm_module.status, "collect", **problem) as collect:
                collect.side_effect = collect.side_effect or (lambda session, rule: seen.append(list(session.calls)) or {"石": {"value": 5}})
                session, names, _ = self.go(**failed)
            self.assertEqual((names, session.calls[-1], collect.called), (list(failed), "end", not failed))
        self.assertEqual(seen, [["start", "hunt", "mail"]])

    def test_verify_changes_the_results_of_today(self):
        records = Records(self.root / "records")
        self.addCleanup(records.db.close)
        bot, picture = self.load(), [(0.0, np.zeros((9, 16, 3), dtype=np.uint8))]
        hunt = bot.task("hunt")
        for before, was, found, status, checked in (
                ("ok", "", "done", "ok", "done"), ("ok", "", "left", "failed", "left"), ("ok", "", "unknown", "ok", "unknown"),
                ("failed", "", "done", "ok", "done"), ("failed", "", "unknown", "failed", ""),
                ("ok", "done", "unknown", "ok", "done"), ("ok", "done", "left", "failed", "left")):
            with self.subTest(before=before, was=was, found=found):
                hunt.check = RULE
                row = records.start_task(records.start_run("t"), "hunt", 1)
                records.end_task(row, Outcome(before == "ok", seconds=7.0), checked=was)
                later = records.start_task(records.start_run("t"), "hunt", 1)
                records.end_task(later, Outcome(False, "x"))
                since = datetime.min
                if before == "failed":
                    records.db.execute("delete from task_run where id<?", (later,))
                    row = later
                with mock.patch.object(check, "check", return_value=check.Result(found, "tickets", picture)):
                    self.assertEqual(farm_module.verify(bot, [hunt, bot.task("mail")], records, FakeSession({}), since), {"hunt": found})
                    self.assertEqual(farm_module.verify(bot, [hunt], records, FakeSession({}), datetime.max), {})
                got = records.db.execute("select * from task_run where id=?", (row,)).fetchone()
                self.assertEqual((got["status"], got["checked"]), (status, checked))
                self.assertEqual(bool(got["error_dir"]), found == "left")
                records.db.execute("delete from task_run")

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
        self.assertEqual(self.session("GoHome", "Open", "Claim", "GoHome", "Home"), [2, 3, 4])  # 4: what Claim left on the screen
        self.assertEqual(self.session("Open", "Claim", "Done"), [1, 2, 3, 99])  # ends on its own page
        self.assertEqual(self.session("GoHome", "Home"), [99])
        self.assertEqual(self.session(*"abcdef", "GoHome", "Home"), [4, 5, 6, 7])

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

    def test_vpn_is_closed_however_the_run_ends(self):
        self.settings(SETTINGS.replace("[[task]]", '[emulator]\nclose_after = ["vpn"]\n[[task]]', 1))
        bot, folder = self.load(), self.root / "records"
        self.assertEqual(bot.close_after, ["vpn"])

        def run(session=None, ready=None, look=None):
            closed = []

            class Emulator(FakeEmulator):
                adb_path = serial = ""

                def __init__(self, index):
                    pass

                def ensure_ready(self):
                    if ready:
                        raise ready

                def stop_package(self, package):
                    closed.append(package)
                    if package == "vpn":
                        raise OSError("adb is gone")  # must not hide how the run ended

            class Fake(FakeSession):
                def __init__(self, *args):
                    super().__init__({"start": [False] * 9} if session == "start fails" else {})

                def run(self, task):
                    if isinstance(session, BaseException) and task.name == "hunt":
                        raise session
                    return super().run(task)
            error = None
            with mock.patch.multiple(farm_module, Session=Fake, MuMu=Emulator):
                try:
                    farm_module.status_bot(bot, folder) if look else farm_module.run_bot(bot, bot.tasks, folder)
                except BaseException as problem:
                    error = problem
            Lock(folder / "emulator-0.lock").release()  # is free again
            return closed[-1:], type(error)

        self.assertEqual(run(), (["vpn"], type(None)))
        self.assertEqual(run("start fails"), (["vpn"], type(None)))
        self.assertEqual(run(Stopped()), (["vpn"], Stopped))
        self.assertEqual(run(KeyboardInterrupt()), (["vpn"], KeyboardInterrupt))
        self.assertEqual(run(ready=farm_module.EmulatorError("closed")), (["vpn"], farm_module.EmulatorError))
        self.assertEqual(run("start fails", look=True), (["vpn"], farm_module.SessionError))
        for run_row in Records(folder).db.execute("select status from run"):
            self.assertNotEqual(run_row[0], "running")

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


REPEAT_INTERFACE = {
    "resource": [{"name": "x", "path": ["{PROJECT_DIR}/resource"]}],
    "task": [{"name": "start", "entry": "Start"}, {"name": "mission", "entry": "Mission"},
             {"name": "produce", "entry": "Produce"}, {"name": "shop", "entry": "Shop"},
             {"name": "end", "entry": "End"}],
    "option": {}}
REPEAT_SETTINGS = """
name = "EventTest"
repo = "bot"
package = "p"
start_task = "start"
end_task = "end"
task_limit_seconds = 10
run_limit_seconds = 18000
retries = 0
[repeat]
times = 3
tasks = ["produce", "mission"]
claim_task = "mission"
exchange_task = "shop"
stop_when_event_done = true
min_buffer_minutes = 60
[[task]]
name = "start"
[[task]]
name = "mission"
[[task]]
name = "produce"
[[task]]
name = "shop"
[[task]]
name = "end"
"""


class RepeatFarmTest(Base):
    def setUp(self):
        super().setUp()
        (self.root / "bot" / "assets" / "interface.json").write_text(json.dumps(REPEAT_INTERFACE), encoding="utf-8")
        (self.root / "bot" / "assets" / "status.json").write_text('{"pages": []}', encoding="utf-8")
        self.settings(REPEAT_SETTINGS)
        patch = mock.patch.object(blue_archive, "state", return_value=blue_archive.CLOSED)
        patch.start()
        self.addCleanup(patch.stop)

    def run_event(self, statuses, *, bad=None, times=3, now=datetime(2026, 12, 30, 16, 0),
                  next_schedule=None, full=True):
        val = f'"{times}"' if isinstance(times, str) else str(times)
        self.settings(REPEAT_SETTINGS.replace("times = 3", f"times = {val}", 1))
        bot = self.load()
        records = Records(self.root / "records")
        self.addCleanup(records.db.close)
        session = FakeSession(bad or {})
        run_id = records.start_run("t", full=full)
        readings = list(statuses)
        clock = [now] if isinstance(now, datetime) else list(now)

        def current_time():
            return clock.pop(0) if len(clock) > 1 else clock[0]

        def fake_collect(sess, rule):
            return readings.pop(0) if readings else {}

        with mock.patch.object(farm_module.status, "collect", side_effect=fake_collect):
            farm = Farm(bot, records, session, FakeEmulator(), now=current_time,
                        next_schedule=next_schedule or (lambda cur: (cur + timedelta(hours=5), "BA")))
            failed = farm.run(run_id, bot.tasks, full=full)
        records.end_run(run_id, "failed" if failed else "ok", "failed: " + ", ".join(failed) if failed else "")
        return session, failed, records.last_run("t"), records

    def test_precheck_skips_when_no_event_or_expired(self):
        for found in ({"活動代幣": {"value": None}},
                      {"活動代幣": {"value": 100, "need": 500, "until": "2026-12-29"}}):
            session, failed, _, _ = self.run_event([found])
            self.assertEqual((session.calls, failed), (["start", "end"], []))

    def test_precheck_cleared_only_claims_mission(self):
        session, failed, _, _ = self.run_event([{"活動代幣": {"value": 100, "need": 0, "until": "2027-01-06"}}])
        self.assertEqual((session.calls, failed), (["start", "mission", "end"], []))

    def test_precheck_enough_exchanges_without_produce(self):
        session, failed, _, _ = self.run_event([
            {"活動代幣": {"value": 1700, "need": 1640, "until": "2027-01-06"}},
            {"活動代幣": {"value": 60, "need": 0, "until": "2027-01-06"}}])
        self.assertEqual((session.calls, failed), (["start", "mission", "shop", "end"], []))

    def test_precheck_ocr_failure_stops_conservatively(self):
        for bad_status in ({}, {"活動代幣": {"value": 440, "until": "2027-01-06"}}):
            session, failed, (run, rows), _ = self.run_event([bad_status])
            self.assertEqual((session.calls, failed), (["start", "end"], [farm_module.EVENT_STATUS_TASK]))
            self.assertEqual(run["status"], "failed")
            self.assertTrue(any(r["task"] == farm_module.EVENT_STATUS_TASK and r["status"] == "failed" for r in rows))

    def test_stops_early_when_tokens_become_enough_after_round_2(self):
        session, failed, (_, rows), records = self.run_event([
            {"活動代幣": {"value": 400, "need": 1600, "until": "2027-01-06"}},
            {"活動代幣": {"value": 1000, "need": 1600, "until": "2027-01-06"}},
            {"活動代幣": {"value": 1650, "need": 1600, "until": "2027-01-06"}},
            {"活動代幣": {"value": 50, "need": 0, "until": "2027-01-06"}}])
        self.assertEqual((session.calls, failed),
                         (["start", "produce", "mission", "produce", "mission", "shop", "end"], []))
        attempts = [r["attempt"] for r in rows if r["task"] == "produce"]
        self.assertEqual(attempts, [1, 2])
        self.assertEqual(records.newest_status("t")["活動代幣"]["need"], 0)

    def test_produce_failure_stops_remaining_rounds_without_retry(self):
        session, failed, _, _ = self.run_event(
            [{"活動代幣": {"value": 400, "need": 1600, "until": "2027-01-06"}},
             {"活動代幣": {"value": 900, "need": 1600, "until": "2027-01-06"}}],
            bad={"produce": [True, False]})
        self.assertEqual((session.calls, failed), (["start", "produce", "mission", "produce", "end"], ["produce"]))

    def test_post_round_ocr_failure_stops_conservatively(self):
        session, failed, _, _ = self.run_event([
            {"活動代幣": {"value": 400, "need": 1600, "until": "2027-01-06"}},
            {"活動代幣": {"value": 900, "until": "2027-01-06"}}])
        self.assertEqual((session.calls, failed),
                         (["start", "produce", "mission", "end"], [farm_module.EVENT_STATUS_TASK]))

    def test_stops_before_next_round_when_buffer_is_too_short(self):
        times_left = [90, 45]  # minutes before next scheduled bot before round 1 and round 2
        session, failed, _, _ = self.run_event(
            [{"活動代幣": {"value": 400, "need": 1600, "until": "2027-01-06"}},
             {"活動代幣": {"value": 800, "need": 1600, "until": "2027-01-06"}}],
            next_schedule=lambda cur: (cur + timedelta(minutes=times_left.pop(0)), "Blue Archive"))
        self.assertEqual((session.calls, failed), (["start", "produce", "mission", "end"], []))

    def test_until_done_runs_past_three_rounds_until_enough(self):
        session, failed, (_, rows), _ = self.run_event([
            {"活動代幣": {"value": 100, "need": 1000, "until": "2027-01-06"}},
            {"活動代幣": {"value": 350, "need": 1000, "until": "2027-01-06"}},
            {"活動代幣": {"value": 600, "need": 1000, "until": "2027-01-06"}},
            {"活動代幣": {"value": 850, "need": 1000, "until": "2027-01-06"}},
            {"活動代幣": {"value": 1100, "need": 1000, "until": "2027-01-06"}},
            {"活動代幣": {"value": 100, "need": 0, "until": "2027-01-06"}}],
            times="until_done")
        self.assertEqual(failed, [])
        self.assertEqual(session.calls.count("produce"), 4)
        self.assertEqual(session.calls[-2:], ["shop", "end"])
        self.assertEqual([r["attempt"] for r in rows if r["task"] == "produce"], [1, 2, 3, 4])

    def test_zero_token_gain_emergency_brake(self):
        # Farming period ended while shop still open (until > today): stop after round 1 without burning more AP
        session, failed, _, _ = self.run_event([
            {"活動代幣": {"value": 112, "need": 800, "until": "2027-01-06"}},
            {"活動代幣": {"value": 112, "need": 800, "until": "2027-01-06"}}],
            times="until_done")
        self.assertEqual((session.calls, failed), (["start", "produce", "mission", "end"], []))
        # On last day (until == today): still stops produce after round 1, and triggers last-day shop exchange
        session_last, failed_last, _, _ = self.run_event([
            {"活動代幣": {"value": 112, "need": 800, "until": "2026-12-30"}},
            {"活動代幣": {"value": 112, "need": 800, "until": "2026-12-30"}},
            {"活動代幣": {"value": 12, "need": 700, "until": "2026-12-30"}}],
            times="until_done")
        self.assertEqual((session_last.calls, failed_last), (["start", "produce", "mission", "shop", "end"], []))

    def test_until_done_respects_safety_cap(self):
        readings = [{"活動代幣": {"value": i * 10, "need": 99999, "until": "2027-01-06"}}
                    for i in range(farm_module.MAX_UNTIL_DONE_ROUNDS + 5)]
        session, failed, _, _ = self.run_event(readings, times="until_done", next_schedule=lambda cur: None)
        self.assertEqual(failed, [])
        self.assertEqual(session.calls.count("produce"), farm_module.MAX_UNTIL_DONE_ROUNDS)

    def test_last_day_fallback_exchanges_remaining_tokens(self):
        session, failed, _, _ = self.run_event(
            [{"活動代幣": {"value": 400, "need": 1600, "until": "2026-12-30"}},
             {"活動代幣": {"value": 900, "need": 1600, "until": "2026-12-30"}},
             {"活動代幣": {"value": 20, "need": 720, "until": "2026-12-30"}}],
            times=1)
        self.assertEqual((session.calls, failed), (["start", "produce", "mission", "shop", "end"], []))
        # With times = 0 on last day: still claims mission and exchanges
        session0, failed0, _, _ = self.run_event(
            [{"活動代幣": {"value": 400, "need": 1600, "until": "2026-12-30"}},
             {"活動代幣": {"value": 10, "need": 1200, "until": "2026-12-30"}}],
            times=0)
        self.assertEqual((session0.calls, failed0), (["start", "mission", "shop", "end"], []))

    def test_partial_only_run_skips_repeat_loop(self):
        session, failed, _, _ = self.run_event([], full=False)
        self.assertEqual((session.calls, failed), (["start", "mission", "produce", "shop", "end"], []))


if __name__ == "__main__":
    unittest.main()
