"""python -m unittest discover tests     (no emulator needed, never talks to the real bots)"""
import logging
import re
import sys
import tomllib
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_runner import SETTINGS, Base  # noqa: E402  also sets BLUE_ARCHIVE_URL

from portal import auth, data, settings  # noqa: E402
from portal.app import create_app  # noqa: E402
from portal.programs import FAILED, OFF, ON, Keeper  # noqa: E402
from runner import ba_log, blue_archive  # noqa: E402
from runner.config import ROOT  # noqa: E402
from runner.records import Records  # noqa: E402
from runner.session import Outcome, Stopped  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

logging.disable(logging.CRITICAL)
PASSWORD = "only for these tests"
CONFIG = {"password_hash": generate_password_hash(PASSWORD, "pbkdf2:sha256:1"), "secret_key": "test"}
COMMENTED = SETTINGS.replace('task_limit_seconds = 10', 'task_limit_seconds = 10  # short') \
    .replace("[[task]]", '[schedule]\nenabled = true\ndaily_time = "00:00"   # after the reset\n\n[[task]]', 1)


class Pages(Base):
    def setUp(self):
        super().setUp()
        self.settings(COMMENTED)
        self.folder = self.root / "records"
        self.records = Records(self.folder)
        self.addCleanup(self.records.db.close)
        self.problem, self.checked = "", []
        self.ba = (blue_archive.IDLE, {"is_running": True, "tasks": {"waiting": {"count": 1, "tasks": [
            {"name": "Cafe", "next_run": "2026-12-24 04:00:00"}]}}})
        self.keeper = Keeper(self.root, self.folder)  # not started, so it opens nothing
        self.app = create_app(self.root, self.folder, CONFIG, self.keeper, data.BlueArchive(lambda: self.ba), self.check)
        self.web = self.app.test_client()

    def check(self, bot_id, file=None, only=()):
        self.checked.append((file.read_text(encoding="utf-8") if file else "", list(only)))
        return self.problem

    def token(self, page="/login"):
        return re.search(r'name="token" value="(\w+)"', self.web.get(page).text)[1]

    def log_in(self, password=PASSWORD):
        return self.web.post("/login", data={"token": self.token(), "password": password})

    def post(self, path, **form):
        form.setdefault("token", self.token("/"))
        return self.web.post(path, data=form, follow_redirects=True)

    def alive(self):
        self.records.set_state("alive", "1")

    def asked(self):
        return [(r["target"], r["action"], r["tasks"]) for r in self.records.waiting_requests()]


class LoginTest(Pages):
    def test_nothing_is_shown_or_done_without_the_password(self):
        self.alive()
        token = self.token()
        for path in ("/", "/bots/t", "/bots/t/settings", "/errors", "/errors/task/1", "/errors/task/1/a.png", "/runs/1",
                     "/tasks/1", "/tasks/1/1.jpg",
                     "/blue-archive", "/nothing"):
            self.assertEqual(self.web.get(path).headers.get("Location"), "/login", path)
        for path in ("/bots/t/run", "/bots/t/stop", "/bots/t/settings", "/blue-archive/start", "/programs/scheduler/open"):
            self.assertEqual(self.web.post(path, data={"token": token}).headers.get("Location"), "/login", path)
        self.assertEqual(self.asked(), [])

    def test_every_page_is_behind_the_guard(self):
        """Also pages that are added later."""
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint in ("static", "login"):
                continue
            path = re.sub(r"<int:\w+>", "1", rule.rule)
            path = re.sub(r"<\w+>", "t", path)
            method = "POST" if "POST" in rule.methods else "GET"
            self.assertEqual(self.web.open(path, method=method, data={"token": self.token()} if method == "POST" else None)
                             .headers.get("Location"), "/login", rule)

    def test_login_and_logout(self):
        self.assertEqual(self.log_in("wrong").headers["Location"], "/login")
        self.assertEqual(self.web.get("/").status_code, 302)
        answer = self.log_in()
        self.assertEqual(answer.headers["Location"], "/")
        cookie = answer.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertEqual(self.web.get("/").status_code, 200)
        self.post("/logout")
        self.assertEqual(self.web.get("/").status_code, 302)

    def test_blue_archive_link_fits_where_the_visitor_is(self):
        (self.root / "blue_archive.toml").write_text('outside_address = "https://ba.example.com"\n', encoding="utf-8")
        self.assertEqual(data.blue_archive_link(self.root, False), "http://127.0.0.1:23467/")
        self.assertEqual(data.blue_archive_link(self.root, True), "https://ba.example.com")
        for broken in ("", "outside_address = 5", 'outside_address = "javascript:alert(1)"', "not toml"):
            (self.root / "blue_archive.toml").write_text(broken, encoding="utf-8")
            self.assertEqual(data.blue_archive_link(self.root, True), "http://127.0.0.1:23467/")

    def test_cookie_is_secure_behind_https(self):
        answer = self.web.get("/login", base_url="https://pc.example.ts.net")
        self.assertIn("Secure", answer.headers["Set-Cookie"])

    def test_other_sites_cannot_press_buttons(self):
        self.log_in()
        self.alive()
        for form in ({}, {"token": "wrong"}, {"token": "錯"}):
            self.assertEqual(self.web.post("/bots/t/run", data=form).status_code, 400)
        self.assertEqual(self.asked(), [])

    def test_guessing_gets_slow(self):
        now = [0.0]
        gate = auth.Gate(CONFIG["password_hash"], lambda: now[0])
        for _ in range(gate.FREE_TRIES):
            self.assertFalse(gate.check("wrong"))
        self.assertFalse(gate.check(PASSWORD))  # closed, even for the right one
        now[0] = 31
        self.assertFalse(gate.check("wrong"))
        now[0] = 31 + 45
        self.assertFalse(gate.check(PASSWORD))  # twice as long now
        now[0] = 31 + 61
        self.assertTrue(gate.check(PASSWORD))
        self.assertEqual(gate.wrong, 0)

    def test_saved_password(self):
        file = self.folder / auth.FILE
        self.assertIsNone(auth.load(file))
        auth.save_password(file, PASSWORD)
        first = auth.load(file)
        self.assertNotIn(PASSWORD, file.read_text(encoding="utf-8"))
        self.assertTrue(auth.Gate(first["password_hash"]).check(PASSWORD))
        auth.save_password(file, PASSWORD)
        self.assertNotEqual(auth.load(file)["secret_key"], first["secret_key"])


class ProgressTest(Pages):
    def setUp(self):
        super().setUp()
        self.log_in()

    def run_of(self, *results, status="ok", full=True, message=""):
        run_id = self.records.start_run("t", full)
        for task, ok in results:
            folder = ""
            if not ok:
                folder = self.folder / "errors" / f"2026_{task}"
                folder.mkdir(parents=True)
                (folder / "report.md").write_text("# report <b>of</b> " + task, encoding="utf-8")
                for name in ("screen_1.png", "screen_at_failure.png"):
                    (folder / name).write_bytes(b"\x89PNG")
            self.records.end_task(self.records.start_task(run_id, task, 1),
                                  Outcome(ok, "" if ok else "nothing appeared", 100.0), str(folder))
        if status:
            self.records.end_run(run_id, status, message)
        return run_id

    def test_overview(self):
        self.run_of(("start", True), ("hunt", False), ("mail", True), status="failed")
        page = self.web.get("/").text
        for part in ("Test", "行完 1 / 2，已驗收 0", "失敗：hunt", "等緊下個任務 2026-12-24 04:00", "到時間自動做任務"):
            self.assertIn(part, page)
        self.alive()
        self.assertNotIn("Scheduler 未開", self.web.get("/bots/t").text)

    def test_menu_with_all_bots_beside_every_page(self):
        self.run_of(("start", True))
        for path in ("/", "/bots/t", "/bots/t/settings", "/blue-archive", "/errors", "/runs/1", "/nothing"):
            page = self.web.get(path).text
            menu = page[page.index('id="menu"'):page.index('href="/errors"')]
            self.assertEqual(re.findall('href="([^"]+)"', menu), ["/bots/t", "/blue-archive"], path)
            self.assertEqual("aria-current" in menu, path.startswith(("/bots/t", "/blue-archive")), path)
        self.assertNotIn('id="menu"', self.app.test_client().get("/login").text)

    def has(self, when, bot="t", **found):
        self.records.add_status(bot, {name.replace("_", " "): value for name, value in found.items()})
        self.records.db.execute("update status set created=? where id=(select max(id) from status)", (when,))

    def test_what_the_player_has_and_when_it_was_read(self):
        self.assertIn("未拎過", self.web.get("/bots/t").text)
        until = f"{datetime.now() + timedelta(days=9):%Y-%m-%d}"
        self.has("2026-01-01 08:00:00", 錢={"value": 5000}, 石={"value": 1})
        self.has("2026-01-02 08:00:00", 石={"value": 390241}, AP={"value": 3, "max": 240},
                 活動代幣_1={"value": 20, "need": 80, "until": until}, 活動代幣_2={"value": 90, "need": 80, "until": until},
                 活動代幣_3={"value": 0, "need": 0, "until": until}, 活動代幣_4={"value": 7, "until": until})
        for page in ("/", "/bots/t"):
            text = re.sub(r"<[^>]+>|\s+", "", self.web.get(page).text)
            for part in ("石390,241", "錢5,000（01-0108:00）", "AP3/240", "20/80", "90/80夠換", "0換晒", "7需要幾多讀唔到",
                         "01-0208:00喺遊戲入面拎"):
                self.assertIn(part, text)
        self.has("2026-01-03 08:00:00", bot="blue_archive", 石={"value": 153069})
        self.assertIn("153,069", self.web.get("/blue-archive").text)

    def test_tokens_of_an_old_event_are_gone(self):
        def tokens():
            return [(i["name"], i["value"]) for i in data.status_view(self.records, "t")["tokens"]]
        self.has("2026-01-01 08:00:00", 活動代幣_1={"value": 1}, 活動代幣_2={"value": 2})
        self.has("2026-01-02 08:00:00", 活動代幣_1={"value": 3})
        self.assertEqual(tokens(), [("活動代幣 1", 3)])
        self.has("2026-01-03 08:00:00", 活動代幣={"value": None})
        self.assertEqual(tokens(), [("活動代幣", None)])
        self.assertIn("活動代幣：而家冇", self.web.get("/").text)
        self.has("2026-01-04 08:00:00", 活動代幣={"value": 5, "need": 9, "until": "2026-01-05"})
        self.assertEqual(tokens(), [])

    def test_monotonic_event_progress_shared_package_and_new_event_reset(self):
        until1 = f"{datetime.now() + timedelta(days=5):%Y-%m-%d}"
        until2 = f"{datetime.now() + timedelta(days=15):%Y-%m-%d}"
        # Second bot sharing the exact same package ("p")
        (self.root / "bots" / "t2.toml").write_text(COMMENTED.replace('name = "Test"', 'name = "TestEvent"'), encoding="utf-8")
        # Bot t sees peak shop total 1,640
        self.has("2026-01-01 05:00:00", bot="t", 活動代幣={"value": 440, "need": 1640, "until": until1})
        # Bot t2 later sees 112 in hand and 1,254 remaining (386 already spent)
        self.has("2026-01-02 21:00:00", bot="t2", 活動代幣={"value": 112, "need": 1254, "until": until1})
        for bot_id in ("t", "t2"):
            token = data.status_view(self.records, bot_id, self.root)["tokens"][0]
            self.assertEqual((token["total"], token["spent"], token["done"], token["pct"]), (1640, 386, 498, 30))
            text = re.sub(r"<[^>]+>|\s+", "", self.web.get(f"/bots/{bot_id}").text)
            self.assertIn("498/1,640（30%）手頭112・餘需1,254", text)
        # Once fully cleared (need=0) with 21 left over -> 100% 換晒 餘 21
        self.has("2026-01-03 21:00:00", bot="t2", 活動代幣={"value": 21, "need": 0, "until": until1})
        text = re.sub(r"<[^>]+>|\s+", "", self.web.get("/bots/t").text)
        self.assertIn("1,640/1,640（100%換晒）餘21", text)
        # New event (different until) resets peak cleanly to 10,000
        self.has("2026-01-04 08:00:00", bot="t", 活動代幣={"value": 4250, "need": 10000, "until": until2})
        token2 = data.status_view(self.records, "t", self.root)["tokens"][0]
        self.assertEqual((token2["total"], token2["spent"], token2["done"], token2["pct"]), (10000, 0, 4250, 42))

    def test_stopped_by_the_user_is_not_a_failure(self):
        self.run_of(("start", True))
        run_id = self.records.start_run("t")
        for task in ("start", "hunt"):
            self.records.end_task(self.records.start_task(run_id, task, 1), Outcome(False, Stopped.REASON))
        self.records.end_run(run_id, "cancelled")
        page = self.web.get("/").text
        self.assertIn("行完 0 / 2", page)
        self.assertNotIn("失敗", page)
        for path in ("/bots/t", f"/runs/{run_id}"):
            self.assertIn("已停止", self.web.get(path).text)
            self.assertNotIn("失敗", self.web.get(path).text)

    def test_yesterday_is_not_today(self):
        self.run_of(("mail", True))
        self.records.db.execute("update task_run set started=?",
                                ((datetime.now() - timedelta(days=1)).isoformat(sep=" ", timespec="seconds"),))
        self.assertIn("行完 0 / 2", self.web.get("/").text)

    def test_running_task(self):
        run_id = self.run_of(("start", True), status="")
        self.records.start_task(run_id, "hunt", 1)
        self.assertIn("做緊：hunt", self.web.get("/bots/t").text)
        self.records.ask_stop("t")
        self.assertIn("停緊", self.web.get("/bots/t").text)

    def test_why_it_waits(self):
        self.alive()
        self.records.set_state("waits", '{"t": "ba_busy"}')
        self.assertIn("等緊 Blue Archive 做完任務", self.web.get("/").text)

    def test_history_and_run(self):
        run_id = self.run_of(("start", True), ("hunt", False), status="failed", message="failed: hunt")
        self.assertIn(f"/runs/{run_id}", self.web.get("/bots/t").text)
        page = self.web.get(f"/runs/{run_id}").text
        self.assertIn("nothing appeared", page)
        self.assertIn("2 分鐘", page)
        self.assertEqual(self.web.get("/runs/99").status_code, 404)
        self.assertEqual(self.web.get("/bots/nobody").status_code, 404)

    def test_error_report_and_pictures(self):
        self.run_of(("hunt", False), status="failed")
        self.assertIn("/errors/task/1", self.web.get("/errors").text)
        page = self.web.get("/errors/task/1").text
        self.assertIn("# report &lt;b&gt;of&lt;/b&gt; hunt", page)
        self.assertIn("2026_hunt", page)  # where the pictures are, for an agent on this PC
        self.assertLess(page.index("screen_at_failure.png"), page.index("screen_1.png"))
        with self.web.get("/errors/task/1/screen_1.png") as picture:
            self.assertEqual(picture.data, b"\x89PNG")
        for name in ("report.md", "..%2f..%2f..%2fbots%2ft.toml", "..%5c..%5cruns.png", "none.png"):
            self.assertEqual(self.web.get(f"/errors/task/1/{name}").status_code, 404, name)

    def test_only_folders_with_reports_can_be_read(self):
        self.run_of(("hunt", False), status="failed")
        self.records.db.execute("update task_run set error_dir=?", (str(self.root / "bots"),))
        self.assertEqual(self.web.get("/errors/task/1").status_code, 404)

    def test_removed_report(self):
        self.run_of(("hunt", False), status="failed")
        for file in (self.folder / "errors" / "2026_hunt").iterdir():
            file.unlink()
        (self.folder / "errors" / "2026_hunt").rmdir()
        self.assertIn("已經刪除", self.web.get("/errors").text)
        self.assertIn("已經刪除", self.web.get("/errors/task/1").text)

    def test_run_that_could_not_finish_has_its_log(self):
        run_id = self.run_of(status="error", message="MuMu 0 was not ready")
        t = datetime.now()
        lines = [f"{t - timedelta(hours=1):%Y-%m-%d %H:%M:%S} INFO of an older run",
                 f"{t:%Y-%m-%d %H:%M:%S} ERROR Unexpected problem", "Traceback (most recent call last):",
                 f"{t + timedelta(hours=1):%Y-%m-%d %H:%M:%S} INFO of a later run"]
        (self.folder / "t.log").write_text("\n".join(lines), encoding="utf-8")
        self.assertIn("MuMu 0 was not ready", self.web.get("/errors").text)
        page = self.web.get(f"/errors/run/{run_id}").text
        self.assertIn("Unexpected problem\nTraceback", page)
        self.assertNotIn("of an older run", page)
        self.assertNotIn("of a later run", page)

    def test_cancelled_is_not_an_error(self):
        self.run_of(status="cancelled")
        self.assertIn("暫時冇錯誤", self.web.get("/errors").text)

    def test_bot_with_broken_settings_does_not_break_the_page(self):
        self.settings("name = ")
        for path in ("/", "/bots/t", "/errors"):
            self.assertEqual(self.web.get(path).status_code, 200)
        self.assertIn("設定有問題", self.web.get("/").text)
        self.assertIn("讀唔到設定", self.web.get("/bots/t/settings", follow_redirects=True).text)

    def test_steps_that_went_through_are_not_shown_as_done(self):
        run_id = self.run_of(("start", True), ("mail", True))
        for page in ("/", "/bots/t", f"/runs/{run_id}"):
            self.assertIn('badge unchecked">未驗收', self.web.get(page).text, page)

    def test_what_the_game_shows_wins_over_an_earlier_ok(self):
        self.run_of(("hunt", True))
        self.run_of(("hunt", False))
        self.assertEqual(data.bot_view(self.root, self.records, "t")["failed"], [])
        self.records.db.execute("update task_run set checked='left' where status='failed'")
        self.assertEqual(data.bot_view(self.root, self.records, "t")["failed"], ["hunt"])

    def test_repeat_bot_shows_later_failed_round_long_running_and_status_failure(self):
        extra = '[repeat]\ntimes = 3\ntasks = ["hunt"]\nstop_when_event_done = true\nmin_buffer_minutes = 60\n'
        self.settings(COMMENTED.replace("[schedule]", "run_limit_seconds = 18000\n[schedule]", 1)
                      .replace("[[task]]", extra + "[[task]]", 1))
        # Round 1 ok, round 2 failed -> must stay visible as failed
        run_id = self.records.start_run("t")
        self.records.end_task(self.records.start_task(run_id, "hunt", 1), Outcome(True, seconds=10.0), checked="done")
        self.records.end_task(self.records.start_task(run_id, "hunt", 2), Outcome(False, "timeout", seconds=10.0))
        self.records.end_run(run_id, "failed", "failed: hunt")
        self.assertEqual(data.bot_view(self.root, self.records, "t")["failed"], ["hunt"])
        # Extra status failure row shows up on latest run and clears after a newer ok run
        run_id2 = self.records.start_run("t")
        self.records.end_task(self.records.start_task(run_id2, "活動狀態讀數", 1), Outcome(False, "ocr failed"))
        self.records.end_run(run_id2, "failed", "failed: 活動狀態讀數")
        self.assertIn("活動狀態讀數", data.bot_view(self.root, self.records, "t")["failed"])
        # Long run (>3h, <5h) still detected as running using bot.run_limit_seconds
        run_id3 = self.records.start_run("t")
        self.records.db.execute("update run set started=? where id=?",
                                ((datetime.now() - timedelta(hours=3, minutes=30)).isoformat(sep=" ", timespec="seconds"), run_id3))
        self.records.start_task(run_id3, "hunt", 1)
        view = data.bot_view(self.root, self.records, "t")
        self.assertEqual(view["state"], "running")
        self.assertNotIn("活動狀態讀數", view["failed"])

    def test_what_the_check_saw(self):
        run_id = self.run_of(("hunt", True), ("mail", True))
        self.records.db.execute("update task_run set checked='done', evidence='票 0/40' where task='hunt'")
        self.records.db.execute("update task_run set checked='unknown', evidence='入唔到嗰頁' where task='mail'")
        page = self.web.get("/").text
        self.assertIn("行完 2 / 2，已驗收 1", page)
        self.assertLess(page.index("mail"), page.index("hunt"))  # needs a look, so it comes first
        for path in ("/", "/bots/t", f"/runs/{run_id}"):
            self.assertIn('badge ok">已驗收', self.web.get(path).text, path)
            self.assertIn('badge unchecked">未驗收', self.web.get(path).text, path)
        self.assertIn("票 0/40", self.web.get("/bots/t").text)

    def test_proof_pictures(self):
        self.run_of(("mail", True))
        self.assertEqual(self.web.get("/tasks/1").status_code, 404)  # from before pictures were kept
        folder = self.folder / "proof" / "2026_mail"
        folder.mkdir(parents=True)
        (folder / "1_3s.jpg").write_bytes(b"JPG")
        (folder / "check.jpg").write_bytes(b"JPG")
        self.records.db.execute("update task_run set proof_dir=?", (str(folder),))
        for page in ("/", "/bots/t", "/runs/1"):
            self.assertIn('href="/tasks/1"', self.web.get(page).text, page)
        page = self.web.get("/tasks/1").text
        self.assertLess(page.index("/tasks/1/check.jpg"), page.index("/tasks/1/1_3s.jpg"))
        with self.web.get("/tasks/1/1_3s.jpg") as picture:
            self.assertEqual(picture.data, b"JPG")
        self.assertEqual(self.web.get("/tasks/1/..%5c..%5cruns.jpg").status_code, 404)
        self.records.db.execute("update task_run set proof_dir=?", (str(self.root / "bots"),))
        self.assertEqual(self.web.get("/tasks/1").status_code, 404)

    def ba_log(self, *lines, day=None):
        folder = self.root.parent / data.BA_LOGS
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        file = folder / f"{day or now:%Y-%m-%d}_aas.txt"
        file.write_text("═══ CAFE\n" + "".join(f"{now:%Y-%m-%d %H:%M:%S}.123 | {line}      \n" for line in lines),
                        encoding="utf-8")
        return folder

    def test_blue_archive_results_from_its_log(self):
        later, soon = (f"{datetime.now() + timedelta(minutes=m):%Y-%m-%d %H:%M:%S}" for m in (600, 1))

        def task(name, *inside):
            return [f"INFO | Scheduler: Start task `{name}`", *inside, f"INFO | Scheduler: End task `{name}`"]
        folder = self.ba_log(
            *task("Cafe", "WARNING | Game not running"),
            *task("Restart", f"INFO | Delay task `Restart` to {later} (server_update='04:00')"),
            *task("Cafe", "WARNING | No digit found in -", f"INFO | Delay task `Cafe` to {later} (minute=180)"),
            *task("Mail", "WARNING | Unable to receive <b>", f"INFO | Delay task `Mail` to {later}"),
            *task("Bounty", "ERROR | GameStuckError: Wait too long"),
            *task("Scrimmage", f"INFO | Delay task `Scrimmage` to {soon} (minute=1)"),
            "INFO | Scheduler: Start task `Shop`", day=datetime.now() - timedelta(days=3))  # it was on since then
        runs = ba_log.runs(folder, datetime.now() - timedelta(minutes=5))
        self.assertEqual({k: [r["status"] for r in v] for k, v in runs.items()},
                         {"Cafe": ["failed", "done"], "Restart": ["done"], "Mail": ["done"], "Bounty": ["failed"],
                          "Scrimmage": ["again"], "Shop": ["open"]})
        self.assertEqual(ba_log.runs(folder, datetime.now() + timedelta(minutes=5)), {})
        self.assertEqual((runs["Cafe"][1]["warnings"], runs["Mail"][0]["warnings"]), ([], ["Unable to receive <b>"]))

        self.ba = (blue_archive.BUSY, {"is_running": True, "tasks": {
            "running": {"tasks": [{"name": "Shop", "next_run": later}]}, "pending": {"tasks": [{"name": "Circle", "next_run": soon}]},
            "waiting": {"tasks": [{"name": "Attendance", "next_run": later}]}}})
        view = data.blue_archive_view(self.records, data.BlueArchive(lambda: self.ba))
        self.assertEqual({t["name"]: t["status"] for t in view["tasks"]},
                         {"咖啡廳": "unchecked", "郵件": "unchecked", "懸賞通緝": "failed", "學園交流會": "again", "商店": "running",
                          "公會": "waiting", "出席簿": "none"})
        self.assertEqual((view["ok"], view["total"], view["failed"], view["today"][0]["name"]), (2, 7, ["懸賞通緝"], "懸賞通緝"))
        page = self.web.get("/").text
        for part in ("行完 2 / 7", "失敗：懸賞通緝", "有警告", "做緊：商店"):
            self.assertIn(part, page)
        page = self.web.get("/blue-archive").text
        for part in ("Unable to receive &lt;b&gt;", "GameStuckError", "（2 次）", "← 總覽"):
            self.assertIn(part, page)

    def test_blue_archive_tasks_that_were_due_and_not_done(self):
        (self.root / "blue_archive.toml").write_text('enabled = true\ndaily_times = ["00:00"]', encoding="utf-8")
        now = datetime.now()
        answer = {"is_running": False, "tasks": {"pending": {"tasks": [
            {"name": "Cafe", "next_run": f"{now:%Y-%m-%d} 00:00:00"}, {"name": "Mail", "next_run": f"{now:%Y-%m-%d} 00:00:01"}]}}}

        def statuses(state):
            view = data.blue_archive_view(self.records, data.BlueArchive(lambda: (state, answer)))
            return {t["name"]: t["status"] for t in view["today"]}
        self.assertEqual(statuses(blue_archive.STOPPED), {"咖啡廳": "late", "郵件": "none"})  # that one is for the next time
        answer["is_running"] = True
        self.assertEqual(statuses(blue_archive.BUSY), {"咖啡廳": "waiting", "郵件": "waiting"})

    def test_blue_archive_checked_in_its_game(self):
        self.ba_log(*(f"INFO | Scheduler: {what} task `{t}`" if what != "Delay" else f"INFO | Delay task `{t}` to 2099-01-01 03:00:00"
                      for t in ("Mail", "Shop", "Cafe", "Bounty") for what in ("Start", "Delay", "End")))
        with open(self.root.parent / data.BA_LOGS / f"{datetime.now():%Y-%m-%d}_aas.txt", "a", encoding="utf-8") as log:
            log.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}.123 | INFO | Scheduler: Start task `ClearAP`\n")  # cut off
        picture = self.folder / "ba_checks" / "x" / "Mail.jpg"
        picture.parent.mkdir(parents=True)
        picture.write_bytes(b"JPG")
        soon = datetime.now() + timedelta(minutes=2)
        for task, state, created in (("Mail", "done", soon), ("Shop", "left", soon), ("Cafe", "unknown", soon), ("ClearAP", "done", soon),
                                     ("Bounty", "done", datetime.now() - timedelta(hours=1))):  # it ran again after that
            self.records.add_ba_check(task, state, f"{task} 證據", str(picture))
            self.records.db.execute("update ba_check set created=? where task=?", (created.isoformat(sep=" ", timespec="seconds"), task))
        ba = data.BlueArchive(lambda: (blue_archive.STOPPED, {"is_running": False}))
        view = data.blue_archive_view(self.records, ba)
        self.assertEqual({t["name"]: t["status"] for t in view["tasks"]},
                         {"郵件": "ok", "商店": "failed", "咖啡廳": "unchecked", "懸賞通緝": "unchecked", "清體力": "ok"})
        self.assertEqual((view["ok"], view["checked"], view["failed"]), (4, 2, ["商店"]))
        self.ba = (blue_archive.STOPPED, {"is_running": False})
        page = self.web.get("/blue-archive").text
        for text in ("Mail 證據", "遊戲入面仲有嘢未做", "/blue-archive/checks/1.jpg"):
            self.assertIn(text, page)
        self.assertNotIn("Bounty 證據", page)
        self.assertEqual(self.web.get("/blue-archive/checks/1.jpg").data, b"JPG")
        self.records.add_ba_check("Mail", "done", "", str(self.root / "secret.jpg"))
        (self.root / "secret.jpg").write_bytes(b"NO")
        for number in (6, 99):
            self.assertEqual(self.web.get(f"/blue-archive/checks/{number}.jpg").status_code, 404)
        self.records.set_state("blue_archive.checking", "yes")
        self.records.set_state("alive", "1")
        self.assertIn("驗收", data.blue_archive_view(self.records, ba)["text"])

    def test_blue_archive_that_ended_during_a_task(self):
        self.ba_log("INFO | Scheduler: Start task `Shop`", "CRITICAL | Request human takeover")
        view = data.blue_archive_view(self.records, data.BlueArchive(lambda: (blue_archive.STOPPED, {"is_running": False})))
        self.assertEqual([(t["status"], t["notes"]) for t in view["tasks"]], [("failed", ["Request human takeover"])])

    def test_blue_archive_states(self):
        for state, answer, text in ((blue_archive.CLOSED, {}, "程式未開"), (blue_archive.BUSY, {}, "冇回應"),
                                    (blue_archive.STOPPED, {"is_running": False}, "停咗")):
            ba = data.BlueArchive(lambda: (state, answer))
            self.assertIn(text, data.blue_archive_view(self.records, ba)["text"])
        (self.root / "blue_archive.toml").write_text('enabled = true\ndaily_times = ["03:00"]', encoding="utf-8")
        self.assertNotIn("03:00", data.blue_archive_view(self.records, ba)["text"])  # nobody would start it
        self.alive()
        self.assertEqual(data.blue_archive_view(self.records, ba)["text"], "停咗，03:00 自動開始")
        broken = data.BlueArchive(lambda: (blue_archive.STOPPED, {"is_running": False, "state_description": "crashed"}))
        self.records.set_state("blue_archive.day", "x")
        self.assertEqual(data.blue_archive_view(self.records, broken)["text"], "出錯停咗，就快自動重開")
        self.records.set_state("blue_archive.restarts", "x|3")
        view = data.blue_archive_view(self.records, broken)
        self.assertEqual((view["text"], view["crashed"]), ("出錯停咗，唔會再重開，03:00 自動開始", True))
        (self.folder / "blue_archive_stopped").touch()
        self.assertIn("自動開返", data.blue_archive_view(self.records, ba)["text"])


class AskTest(Pages):
    def setUp(self):
        super().setUp()
        self.log_in()

    def test_needs_the_scheduler(self):
        self.assertIn("Scheduler 冇開，所以冇做到", self.post("/bots/t/run").text)
        self.assertEqual(self.asked(), [])

    def test_run_and_stop(self):
        self.alive()
        self.post("/bots/t/run")
        self.post("/bots/t/run", some="1", task=["mail", "hunt"])
        self.post("/bots/t/stop")
        self.post("/blue-archive/start")
        self.assertEqual(self.asked(), [("t", "run", "[]"), ("t", "run", '["mail", "hunt"]'), ("t", "stop", "[]"),
                                        ("blue_archive", "start", "[]")])
        self.assertEqual(self.checked[1], ("", ["mail", "hunt"]))

    def test_programs(self):
        self.assertEqual(self.keeper.states, {"scheduler": OFF, "blue_archive": OFF})
        self.assertIn("今日仲未做，開咗 scheduler 就會做", self.web.get("/").text)
        self.assertIn("啟動緊", self.post("/programs/scheduler/open").text)
        self.assertEqual(self.records.get_state("program.scheduler")[0], "on")
        self.keeper.states["scheduler"] = ON
        self.assertIn("之後唔會自動做任務", self.web.get("/").text)
        self.assertNotIn("做緊嘅 run 會停", self.web.get("/").text)
        self.records.start_run("t")
        self.assertIn("做緊嘅 run 會停", self.web.get("/").text)
        self.assertIn("閂緊", self.post("/programs/scheduler/close").text)
        self.assertEqual(self.records.get_state("program.scheduler")[0], "off")
        self.keeper.states["blue_archive"] = FAILED
        self.assertIn("blue_archive.log", self.web.get("/blue-archive").text)
        for path in ("/programs/scheduler/explode", "/programs/notepad/open"):
            self.assertEqual(self.post(path).status_code, 404)

    def test_no_old_answer_after_the_program_opened(self):
        self.ba = (blue_archive.CLOSED, {})
        self.assertIn("程式未開", self.web.get("/blue-archive").text)
        self.keeper.states["blue_archive"] = ON
        self.ba = (blue_archive.STOPPED, {"is_running": False})
        self.assertNotIn("程式未開", self.web.get("/blue-archive").text)

    def test_blue_archive_does_not_need_the_scheduler(self):
        self.post("/blue-archive/stop")
        self.assertEqual(self.asked(), [("blue_archive", "stop", "[]")])

    def test_refuses_what_cannot_work(self):
        self.alive()
        self.assertIn("未揀任務", self.post("/bots/t/run", some="1").text)
        self.assertIn("任務清單改咗", self.post("/bots/t/run", some="1", task="nothing").text)
        self.problem = "hunt: needs the bot's Python agent"
        self.assertIn("needs the bot", self.post("/bots/t/run").text)
        self.problem = ""
        self.records.start_run("t")
        self.assertIn("已經做緊", self.post("/bots/t/run").text)
        self.assertEqual(self.post("/blue-archive/explode").status_code, 404)
        self.assertEqual(self.asked(), [])


class SettingsTest(Pages):
    def setUp(self):
        super().setUp()
        self.log_in()
        self.file = self.root / "bots" / "t.toml"

    def form(self, **changes):
        page = self.web.get("/bots/t/settings").text
        form = {"version": re.search(r'name="version" value="(\w+)"', page)[1], "scheduled": "on", "daily_time": "00:00",
                "limit": "10", "retries": "1", "enabled-1": "on", "enabled-2": "on", "limit-1": "99",
                "option-1-0": "goblin", "option-1-1": "hard"}
        form.update({k.replace("_", "-") if k[-1].isdigit() else k: v for k, v in changes.items()})
        return {k: v for k, v in form.items() if v is not None}

    def raw(self):
        return tomllib.loads(self.file.read_text(encoding="utf-8"))

    def test_change_and_read_back(self):
        self.records.end_run(self.records.start_run("t"), "ok")
        answer = self.post("/bots/t/settings", **self.form(daily_time="23:59", limit="20", enabled_2=None, limit_1="",
                                                           option_1_0="slime"))
        self.assertIn("已儲存", answer.text)
        raw = self.raw()
        self.assertEqual((raw["schedule"]["daily_time"], raw["task_limit_seconds"]), ("23:59", 20))
        self.assertEqual((raw["task"][1], raw["task"][2]), ({"name": "hunt", "options": {"where": "slime"}},
                                                            {"name": "mail", "enabled": False}))
        text = self.file.read_text(encoding="utf-8")
        self.assertIn('daily_time = "23:59"   # after the reset', text)
        self.assertIn("task_limit_seconds = 20  # short", text)
        page = self.web.get("/bots/t/settings").text
        self.assertIn('value="23:59"', page)
        self.assertRegex(page, r'<option selected value="slime">')
        backup, = (self.folder / "settings-backup").iterdir()
        self.assertEqual(backup.read_text(encoding="utf-8"), COMMENTED)
        self.assertEqual(self.checked[0][0], text)  # what was checked is what was saved
        self.assertEqual(list(self.folder.glob("candidate*")) + list((self.root / "bots").glob("*.tmp")), [])

    def test_nothing_changed(self):
        before = self.file.read_bytes()
        self.assertIn("冇嘢改過", self.post("/bots/t/settings", **self.form()).text)
        self.assertEqual((self.file.read_bytes(), self.checked), (before, []))

    def test_mistakes_are_not_saved(self):
        before = self.file.read_bytes()
        for change in ({"daily_time": "25:00"}, {"daily_time": ""}, {"limit": "5"}, {"limit": "abc"}, {"limit": "٣٣"},
                       {"retries": "9"}, {"limit_1": "99999"}, {"option_1_0": "dragon"}):
            answer = self.post("/bots/t/settings", **self.form(**change))
            self.assertEqual(answer.status_code, 409, change)
        self.problem = "unknown step"
        answer = self.post("/bots/t/settings", **self.form(limit="77"))
        self.assertIn("unknown step", answer.text)
        self.assertIn('value="77"', answer.text)  # what was filled in is still there
        self.assertEqual(self.file.read_bytes(), before)

    def test_changed_by_someone_else(self):
        form = self.form(limit="20")
        self.settings(COMMENTED + "# mine\n")
        self.assertIn("重新載入", self.post("/bots/t/settings", **form).text)
        self.assertIn("# mine", self.file.read_text(encoding="utf-8"))
        self.assertEqual(self.raw()["task_limit_seconds"], 10)

    def test_changed_by_someone_else_during_the_check(self):
        def check(bot_id, file=None, only=()):
            self.settings(COMMENTED + "# mine\n")
            return ""
        with self.app.test_request_context(), self.assertRaises(settings.SettingsError):
            settings.save(self.root, self.folder, "t", self.form(limit="20"), check)
        self.assertIn("# mine", self.file.read_text(encoding="utf-8"))

    def test_first_and_last_task_stay_on(self):
        self.post("/bots/t/settings", **self.form(limit="20", enabled_0=None, enabled_3=None))
        self.assertNotIn("enabled", {**self.raw()["task"][0], **self.raw()["task"][3]})

    def test_windows_line_ends_stay(self):
        self.file.write_bytes(COMMENTED.replace("\n", "\r\n").encode())
        self.post("/bots/t/settings", **self.form(enabled_2=None))
        data = self.file.read_bytes()
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))
        self.assertFalse(self.raw()["task"][2]["enabled"])

    def test_warns_when_it_would_start_at_once(self):
        self.assertIn("即刻開始", self.post("/bots/t/settings", **self.form(limit="20")).text)

    def test_repeat_times_in_settings_page(self):
        self.assertNotIn('name="repeat_times"', self.web.get("/bots/t/settings").text)
        extra = '[repeat]\ntimes = 3  # default rounds\ntasks = ["hunt", "mail"]\n'
        self.settings(COMMENTED.replace("[[task]]", extra + "[[task]]", 1))
        page = self.web.get("/bots/t/settings").text
        self.assertIn('name="repeat_times"', page)
        self.assertRegex(page, r'<option selected value="3">3 場</option>')
        self.assertIn('value="until_done">打到換晒為止</option>', page)
        self.records.end_run(self.records.start_run("t"), "ok")
        answer = self.post("/bots/t/settings", **self.form(repeat_times="2"))
        self.assertIn("已儲存", answer.text)
        self.assertEqual(self.raw()["repeat"]["times"], 2)
        self.assertIn("times = 2  # default rounds", self.file.read_text(encoding="utf-8"))
        # Switch to until_done and verify comment preserved and option selected
        answer2 = self.post("/bots/t/settings", **self.form(repeat_times="until_done"))
        self.assertIn("已儲存", answer2.text)
        self.assertEqual(self.raw()["repeat"]["times"], "until_done")
        self.assertIn('times = "until_done"  # default rounds', self.file.read_text(encoding="utf-8"))
        self.assertRegex(self.web.get("/bots/t/settings").text, r'<option selected value="until_done">打到換晒為止</option>')
        for bad in ("6", "-1", "abc", "forever"):
            self.assertEqual(self.post("/bots/t/settings", **self.form(repeat_times=bad)).status_code, 409, bad)


@unittest.skipUnless((ROOT / "../brown-dust-2-bot/assets/interface.json").is_file(), "needs the BrownDust2 repo")
class RealSettingsTest(Base):
    """The real bots/bd2.toml and the real check. Only reads them."""

    def test_task_that_cannot_run_is_found_before_saving(self):
        text = settings.file_of(ROOT, "bd2").read_bytes().decode("utf-8")
        old = settings.read(ROOT, "bd2")
        new = {**old, "tasks": [{**t, "enabled": True} if t["name"] == "無限抽抽樂" else t for t in old["tasks"]]}
        file = self.root / "candidate.toml"
        file.write_bytes(settings.edit(text, old, new).encode("utf-8"))
        self.assertIn("Python agent", settings.check("bd2", file))
        self.assertEqual(settings.check("bd2"), "")


if __name__ == "__main__":
    unittest.main()
