"""The web pages. Every page but the login needs the password."""
import secrets
from datetime import datetime, timedelta
from pathlib import Path

from flask import Flask, abort, flash, g, redirect, render_template, request, send_from_directory, session, url_for
from flask.sessions import SecureCookieSessionInterface

from runner.config import load_bot
from runner.records import Records
from scheduler.core import BLUE_ARCHIVE, SCHEDULER, is_due

from . import data, settings
from .auth import Gate
from .programs import Keeper

STATUS = {"ok": "完成", "failed": "失敗", "running": "做緊", "error": "未能完成", "stopped": "中斷", "cancelled": "已停止",
          "unchecked": "未驗收", "again": "會再試", "late": "到時間未做", "waiting": "排隊"}


class Sessions(SecureCookieSessionInterface):
    def get_cookie_secure(self, app):
        return request.is_secure  # through the Cloudflare Tunnel; on this PC itself it is plain http


def create_app(root: Path, folder: Path, config: dict, keeper: Keeper, ba: data.BlueArchive | None = None,
               check=settings.check) -> Flask:
    app = Flask(__name__)
    app.secret_key = config["secret_key"]
    app.session_interface = Sessions()
    app.config.update(SESSION_COOKIE_NAME="happy_farm", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=timedelta(days=30), MAX_CONTENT_LENGTH=256 * 1024)
    gate, ba = Gate(config["password_hash"]), ba or data.BlueArchive()

    def records() -> Records:
        if "records" not in g:
            g.records = Records(folder)  # SQLite wants a connection for each thread
        return g.records

    @app.teardown_appcontext
    def close(_error):
        if "records" in g:
            g.records.db.close()

    @app.before_request
    def guard():
        if request.endpoint == "static":
            return None
        if request.method == "POST":
            token = session.get("token", "")
            if not token or not secrets.compare_digest(token.encode(), request.form.get("token", "").encode()):
                abort(400, "呢頁過咗期，請重新載入再試")
        if not session.get("in") and request.endpoint != "login":
            return redirect(url_for("login"))
        return None

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = \
            "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; connect-src 'self'; " \
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    def bots() -> list[dict]:
        if "bots" not in g:
            g.bots = [data.bot_view(root, records(), i) for i in data.bot_ids(root)]
        return g.bots

    def blue_archive_now() -> dict:
        if "blue_archive" not in g:
            g.blue_archive = data.blue_archive_view(records(), ba, keeper.states[BLUE_ARCHIVE])
        return g.blue_archive

    def menu() -> list[dict]:
        """All bots, beside every page on a wide screen."""
        here = request.view_args or {}
        return [*({**b, "link": url_for("bot", bot_id=b["id"]), "here": here.get("bot_id") == b["id"]} for b in bots()),
                {**blue_archive_now(), "name": "Blue Archive", "link": url_for("blue_archive"),
                 "here": request.endpoint == "blue_archive", "state": "running" if blue_archive_now()["on"] else
                 "problem" if blue_archive_now()["crashed"] else "idle"}]

    @app.context_processor
    def common():
        if "token" not in session:
            session["token"] = secrets.token_hex(16)
        alive = data.scheduler_alive(records()) if session.get("in") else False
        programs = data.programs_view(root, records(), keeper.states) if session.get("in") else {}
        return {"token": session["token"], "alive": alive, "logged_in": session.get("in"), "STATUS": STATUS,
                "programs": programs, "menu": menu() if session.get("in") else []}

    @app.template_filter("clock")
    def clock(text):
        """2026-12-23 16:06:27 -> 16:06, with the date when it is not today."""
        if not text:
            return ""
        when = datetime.fromisoformat(str(text))
        return f"{when:%H:%M}" if when.date() == datetime.now().date() else f"{when:%m-%d %H:%M}"

    app.template_filter("amount")("{:,}".format)
    app.template_filter("task_status")(data.task_status)

    @app.template_filter("length_of_time")
    def length_of_time(seconds):
        if seconds is None:
            return ""
        return f"{seconds:.0f} 秒" if seconds < 90 else f"{seconds / 60:.0f} 分鐘"

    def known(bot_id: str) -> str:
        if bot_id not in data.bot_ids(root):
            abort(404)
        return bot_id

    def names() -> dict[str, str]:
        return {b["id"]: b["name"] for b in bots()}

    def ask(target: str, action: str, tasks=()) -> bool:
        """The scheduler does it, so two bots never use the emulator at once."""
        if not data.scheduler_alive(records()):
            flash("Scheduler 冇開，所以冇做到。", "bad")
            return False
        records().ask(target, action, tasks)
        return True

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("in"):
            return redirect(url_for("overview"))
        if request.method == "POST":
            if gate.check(request.form.get("password", "")):
                session.clear()
                session.permanent = True
                session["in"] = True
                return redirect(url_for("overview"), 303)
            wait = gate.wait()
            flash(f"錯得太多次，請等 {wait} 秒再試。" if wait else "密碼唔啱。", "bad")
            return redirect(url_for("login"), 303)
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"), 303)

    @app.get("/")
    def overview():
        return render_template("overview.html", bots=bots(), ba=blue_archive_now(), recent=data.errors(records(), names(), 3))

    @app.get("/blue-archive")
    def blue_archive():
        return render_template("blue_archive.html", ba=blue_archive_now(),
                               link=data.blue_archive_link(root, request.is_secure))

    @app.get("/blue-archive/checks/<int:check_id>.jpg")
    def ba_picture(check_id):
        row = records().db.execute("select picture from ba_check where id=?", (check_id,)).fetchone() or abort(404)
        picture, folder = Path(row["picture"]).resolve(), (records().folder / "ba_checks").resolve()
        if folder not in picture.parents or not picture.is_file():
            abort(404)
        return send_from_directory(picture.parent, picture.name)

    @app.post("/blue-archive/<action>")
    def blue_archive_ask(action):
        if action not in ("start", "stop"):
            abort(404)
        records().ask(BLUE_ARCHIVE, action)  # with the scheduler off, the keeper does it
        keeper.wake.set()
        ba.forget()
        return redirect(url_for("blue_archive"), 303)

    @app.post("/programs/<name>/<action>")
    def program(name, action):
        if name not in keeper.programs or action not in ("open", "close"):
            abort(404)
        keeper.want(records(), name, action == "open")
        ba.forget()
        return redirect(url_for("overview" if name == SCHEDULER else "blue_archive"), 303)

    @app.get("/bots/<bot_id>")
    def bot(bot_id):
        view = data.bot_view(root, records(), known(bot_id))
        runs = records().db.execute("select * from run where bot=? order by id desc limit 30", (bot_id,)).fetchall()
        return render_template("bot.html", bot=view, runs=runs)

    @app.post("/bots/<bot_id>/run")
    def run_now(bot_id):
        view = data.bot_view(root, records(), known(bot_id))
        tasks = request.form.getlist("task")
        back = redirect(url_for("bot", bot_id=bot_id), 303)
        if view["problem"] or view["state"] == "running":
            flash(view["problem"] or "已經做緊。", "bad")
        elif "some" in request.form and not tasks:
            flash("未揀任務。", "bad")
        elif set(tasks) - {c["name"] for c in view["choices"]}:
            flash("任務清單改咗，請再揀一次。", "bad")
        elif problem := check(bot_id, only=tasks):
            flash(f"檢查唔通過，所以冇開始：{problem}", "bad")
        elif ask(bot_id, "run", tasks):
            flash("已經交畀 scheduler。", "good")
        return back

    @app.post("/bots/<bot_id>/stop")
    def stop(bot_id):
        if ask(known(bot_id), "stop"):
            flash("已經叫停。去到下次每日時間之前，唔會自動再做。", "good")
        return redirect(url_for("bot", bot_id=bot_id), 303)

    @app.route("/bots/<bot_id>/settings", methods=["GET", "POST"])
    def bot_settings(bot_id):
        known(bot_id)
        try:
            current = settings.read(root, bot_id)
        except (KeyError, ValueError, OSError) as error:
            flash(f"讀唔到設定，請直接改 bots/{bot_id}.toml：{type(error).__name__}: {error}", "bad")
            return redirect(url_for("bot", bot_id=bot_id), 303)
        if request.method == "POST":
            try:
                changed = settings.save(root, folder, bot_id, request.form, check)
            except settings.SettingsError as error:
                # Shows what the user filled in, not what is saved
                flash(str(error), "bad")
                return render_template("settings.html", id=bot_id, s=typed(current, request.form)), 409
            flash("已儲存，下次 run 開始生效。" if changed else "冇嘢改過。", "good")
            if changed and is_due(load_bot(bot_id, root), records(), datetime.now()):
                flash("新時間今日已經過咗，所以 scheduler 會即刻開始。唔想嘅話請撳「停止」。", "bad")
            return redirect(url_for("bot", bot_id=bot_id), 303)
        return render_template("settings.html", id=bot_id, s=current)

    def typed(current: dict, form) -> dict:
        tasks = [{**t, "enabled": t["fixed"] and t["enabled"] or f"enabled-{i}" in form, "limit": form.get(f"limit-{i}", ""),
                  "options": [{**o, "value": form.get(f"option-{i}-{j}", o["value"])} for j, o in enumerate(t["options"])]}
                 for i, t in enumerate(current["tasks"])]
        return {**current, "tasks": tasks, "scheduled": "scheduled" in form, "version": form.get("version", ""),
                "repeat_times": form.get("repeat_times", current["repeat_times"])
                if current.get("repeat_times") is not None else None,
                **{k: form.get(k, "") for k in ("daily_time", "limit", "retries")}}

    @app.get("/runs/<int:run_id>")
    def run(run_id):
        row = records().db.execute("select * from run where id=?", (run_id,)).fetchone() or abort(404)
        tasks = records().db.execute("select * from task_run where run_id=? order by id", (run_id,)).fetchall()
        return render_template("run.html", run=row, tasks=tasks, name=names().get(row["bot"], row["bot"]))

    @app.get("/errors")
    def errors():
        return render_template("errors.html", errors=data.errors(records(), names()))

    @app.get("/errors/task/<int:task_run>")
    def task_error(task_run):
        row, where = data.report_folder(records(), task_run) or abort(404)
        file = where / "report.md"
        text = f"Folder with the screenshots: `{where}`\n\n{file.read_text(encoding='utf-8')}" if file.is_file() else ""
        # The last screen first, it says most
        images = sorted((p.name for p in where.glob("*.png")), key=lambda n: (n != "screen_at_failure.png", n))
        return render_template("error.html", title=row["task"], when=row["started"], reason=row["reason"], text=text,
                               images=images, id=task_run, run_id=row["run_id"], name=names().get(row["bot"], row["bot"]))

    @app.get("/errors/task/<int:task_run>/<name>")
    def task_image(task_run, name):
        _, where = data.report_folder(records(), task_run) or abort(404)
        if not name.endswith(".png"):
            abort(404)
        return send_from_directory(where, name)

    @app.get("/tasks/<int:task_run>")
    def task_proof(task_run):
        row, where = data.report_folder(records(), task_run, "proof") or abort(404)
        images = sorted((p.name for p in where.glob("*.jpg")), key=lambda n: (n != "check.jpg", n))
        return render_template("proof.html", t=row, images=images, bot_id=row["bot"],
                               name=names().get(row["bot"], row["bot"]))

    @app.get("/tasks/<int:task_run>/<name>")
    def proof_image(task_run, name):
        _, where = data.report_folder(records(), task_run, "proof") or abort(404)
        if not name.endswith(".jpg"):
            abort(404)
        return send_from_directory(where, name)

    @app.get("/errors/run/<int:run_id>")
    def run_error(run_id):
        row = records().db.execute("select * from run where id=?", (run_id,)).fetchone() or abort(404)
        name = names().get(row["bot"], row["bot"])
        return render_template("error.html", title="成次 run 未能完成", when=row["started"], reason=row["message"],
                               text=data.run_report(root, records(), row, name), images=[], id=run_id, run_id=run_id,
                               name=name)

    @app.errorhandler(400)
    @app.errorhandler(404)
    def problem(error):
        text = "搵唔到呢頁" if error.code == 404 else error.description
        return render_template("problem.html", text=text), error.code

    return app
