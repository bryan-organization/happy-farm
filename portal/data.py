"""Collects what the pages show, from records/, bots/*.toml and Blue Archive's portal."""
import json
import re
import threading
import time
import tomllib
from datetime import datetime, timedelta
from datetime import time as clock_time
from pathlib import Path

from runner import ba_log, blue_archive
from runner.check import DONE, LEFT
from runner.config import Bot, ConfigError, load_bot
from runner.records import Records
from runner.session import Stopped
from scheduler.core import (BA_CHECKING, BLUE_ARCHIVE, MAX_BA_RESTARTS, RUN_LIMIT_SECONDS, SCHEDULER, STARTING, WAIT_BUSY,
                            WAIT_EMULATOR, WAIT_NO_STOP, WAIT_OFF, ba_restarts, blue_archive_times, is_due, last_due, last_time, next_time)

from .programs import CLOSING, FAILED, MAX_FAILURES, OFF, ON, OPENING

ALIVE = timedelta(seconds=20)  # the scheduler writes every 5 seconds
WAITS = {WAIT_BUSY: "等緊 Blue Archive 做完任務", WAIT_OFF: "確認緊 Blue Archive 唔係啱啱開緊（最多 5 分鐘）",
         WAIT_NO_STOP: "Blue Archive 停唔到，會再試", WAIT_EMULATOR: "等緊其他 run 用完模擬器", STARTING: "啟動緊"}
REFUSED = {"the scheduler was off": "上次嘅要求冇做到：當時 scheduler 冇開",
           "its portal is closed": "開始唔到：Blue Archive 程式未開",
           "it does not start": "Blue Archive 開唔到，請去佢個 portal 睇",
           "the Blue Archive bot does not stop": "Blue Archive 停唔到，請去佢個 portal 睇",
           "no such bot, or its settings have a problem": "上次嘅要求冇做到：設定有問題"}


BA_LOGS = Path("blue-archive-bot") / "log"  # next to this repo
BA_NAMES = {"Restart": "開遊戲", "Cafe": "咖啡廳", "StudentSchedule": "學生行程", "Circle": "公會", "Mail": "郵件", "Shop": "商店",
            "DailyHardStage": "每日困難關卡", "Bounty": "懸賞通緝", "Scrimmage": "學園交流會", "TacticalChallenge": "戰術對抗賽",
            "Maneuver": "合同火力演習", "Attendance": "出席簿", "EventMission": "活動每日任務", "EventStage": "活動關卡",
            "GrandAssault": "大決戰", "Mission": "每日任務獎勵", "ClearAP": "清體力", "FreePackage": "免費禮包", "DataUpdate": "更新資料"}
EVENT_TOKEN = "活動代幣"  # how these names begin, see assets/status.json of the bots and tasks/status.py of Blue Archive
STATUS_ORDER = ["石", "錢", "AP"]
# In one list of today, what needs a look comes first
ORDER = {"failed": 0, "late": 1, "cancelled": 1, "running": 2, "again": 3, "waiting": 3, "none": 4, "unchecked": 6, "ok": 8}


def scheduler_alive(records: Records) -> bool:
    value, updated = records.get_state("alive")
    return bool(value) and abs(datetime.now() - updated) < ALIVE


def bot_ids(root: Path) -> list[str]:
    return [p.stem for p in sorted((root / "bots").glob("*.toml"))]


def task_status(row) -> str:
    """A task the user stopped did not fail. And ok only means that all steps went through, so it is shown as done
    only when the check afterwards saw that in the game."""
    if row["status"] == "failed" and row["reason"] == Stopped.REASON:
        return "cancelled"
    return "unchecked" if row["status"] == "ok" and row["checked"] != DONE else row["status"]


def sibling_bots(root: Path | None, bot_id: str) -> list[str]:
    """All bot ids sharing the same game package (e.g. gakuen and gakuen_event)."""
    if root is None or bot_id == BLUE_ARCHIVE:
        return [bot_id]
    path = root / "bots" / f"{bot_id}.toml"
    try:
        package = tomllib.loads(path.read_text(encoding="utf-8")).get("package")
    except (OSError, ValueError):
        return [bot_id]
    if not package:
        return [bot_id]
    siblings = []
    for candidate in sorted((root / "bots").glob("*.toml")):
        try:
            if tomllib.loads(candidate.read_text(encoding="utf-8")).get("package") == package:
                siblings.append(candidate.stem)
        except (OSError, ValueError):
            continue
    return siblings if bot_id in siblings else [bot_id]


def status_view(records: Records, bot_id: str, root: Path | None = None) -> dict:
    """What the player has, with the time of the newest reading. Something that could not be read then has its own,
    older time. Event tokens are read together, so only the newest ones belong to the event of now."""
    group = sibling_bots(root, bot_id)
    today, found = f"{datetime.now():%Y-%m-%d}", records.newest_status(group)
    peaks = records.event_peaks(group)
    event = max((v["when"] for name, v in found.items() if name.startswith(EVENT_TOKEN)), default="")
    items = [{"max": None, "need": None, "until": "", **value, "name": name} for name, value in found.items()
             if not name.startswith(EVENT_TOKEN) or (value["when"] == event and value.get("until", today) >= today)]
    items.sort(key=lambda i: (STATUS_ORDER.index(i["name"]) if i["name"] in STATUS_ORDER else len(STATUS_ORDER),
                              i["name"].startswith(EVENT_TOKEN)))
    when = max((i["when"] for i in items), default="")
    for item in items:
        item["old"] = item["when"] != when
        item["enough"] = item["need"] is not None and item["value"] is not None and item["value"] >= item["need"]
        if item["name"].startswith(EVENT_TOKEN) and item["value"] is not None and item["need"] is not None:
            peak = peaks.get((item["name"], item["until"]), item["need"]) if item["until"] else item["need"]
            total = max(peak, item["need"])
            spent = total - item["need"]
            done = spent + min(item["value"], item["need"])
            pct = round(done * 100 / total) if total > 0 else 100
            item.update({"total": total, "spent": spent, "done": done, "pct": pct})
        else:
            item.update({"total": None, "spent": 0, "done": None, "pct": None})
    return {"when": when, "numbers": [i for i in items if not i["name"].startswith(EVENT_TOKEN)],
            "tokens": [i for i in items if i["name"].startswith(EVENT_TOKEN)]}


def by_need(tasks: list[dict]) -> list[dict]:
    return sorted(tasks, key=lambda t: ORDER[t["status"]] - bool(t.get("notes")))


def day_start(bot: Bot, now: datetime) -> datetime:
    """"Today" begins at the daily time, as it does for the scheduler."""
    return last_due(bot, now) if bot.daily_time else now.replace(hour=0, minute=0, second=0, microsecond=0)


def refused(records: Records, target: str) -> str:
    row = records.db.execute("select * from request where target=? order by id desc limit 1", (target,)).fetchone()
    if row is None or row["status"] != "refused" or \
            datetime.now() - datetime.fromisoformat(row["created"]) > timedelta(hours=1):
        return ""
    return REFUSED.get(row["message"], "")


def bot_view(root: Path, records: Records, bot_id: str) -> dict:
    now = datetime.now()
    view = {"id": bot_id, "name": bot_id, "problem": "", "tasks": [], "refused": refused(records, bot_id),
            "has": status_view(records, bot_id, root)}
    try:
        bot = load_bot(bot_id, root)
    except (ConfigError, KeyError, ValueError, OSError) as error:
        return {**view, "problem": f"{type(error).__name__}: {error}", "state": "problem", "text": "設定有問題"}
    since = day_start(bot, now)
    since_text = since.isoformat(sep=" ", timespec="seconds")
    done = {}
    repeat_tasks = set(bot.repeat.tasks) if bot.repeat else set()
    for row in records.db.execute(
        "select t.* from task_run t join run r on r.id=t.run_id where r.bot=? and t.started>=? order by t.id",
            (bot_id, since_text)):
        # Once done is done: a later try that fails or is stopped does not change that, unless the game shows it
        # (or the task runs multiple rounds per day, where a later failed round must stay visible).
        if row["task"] not in done or done[row["task"]]["status"] != "ok" or row["status"] in ("ok", "running") \
                or row["checked"] == LEFT or row["task"] in repeat_tasks:
            done[row["task"]] = row
    tasks = [{"name": t.name, "enabled": t.enabled, "row": done.get(t.name), "game": t.name in (bot.start_task, bot.end_task),
              "status": task_status(done[t.name]) if t.name in done else "none"} for t in bot.tasks if t.enabled or t.name in done]
    known_names = {t.name for t in bot.tasks}
    latest_run = records.db.execute(
        "select id from run where bot=? and started>=? order by id desc limit 1", (bot_id, since_text)).fetchone()
    if latest_run is not None:
        for name, row in done.items():
            if name not in known_names and row["run_id"] == latest_run["id"] and row["status"] == "failed":
                tasks.append({"name": name, "enabled": False, "row": row, "game": False, "status": task_status(row)})
    run_limit = bot.run_limit_seconds or RUN_LIMIT_SECONDS
    run = records.db.execute("select * from run where bot=? and status='running' and started>=? order by id desc limit 1",
                             (bot_id, (now - timedelta(seconds=run_limit)).isoformat(sep=" "))).fetchone()
    asked = [r["action"] for r in records.waiting_requests() if r["target"] == bot_id]
    waits = json.loads(records.get_state("waits")[0] or "{}") if scheduler_alive(records) else {}
    current = next((t["name"] for t in tasks if t["row"] and t["row"]["status"] == "running"), "")
    due = is_due(bot, records, now)
    if run:
        state = "running"
        text = "停緊" if run["stop_asked"] or "stop" in asked else f"做緊：{current}" if current else "開緊模擬器"
    elif bot_id in waits:
        state, text = "waiting", WAITS.get(waits[bot_id], waits[bot_id])
    elif asked:
        state, text = "waiting", "交咗畀 scheduler，就快開始"
    elif due:
        state, text = "waiting", "到時間做，等 scheduler 開始"
    elif bot.daily_time is None:
        state, text = "idle", "冇排自動時間"
    else:
        next_time = last_due(bot, now) + timedelta(days=1)
        state, text = "idle", f"下次：{'今日' if next_time.date() == now.date() else '聽日'} {next_time:%H:%M}"
    counted = [t for t in tasks if t["enabled"] and not t["game"]]  # opening the game is no daily task
    return {**view, "name": bot.name, "tasks": tasks, "state": state, "text": text, "since": since,
            "ok": sum(t["status"] in ("unchecked", "ok") for t in counted), "total": len(counted),
            "checked": sum(t["status"] == "ok" for t in counted),
            "failed": [t["name"] for t in tasks if t["status"] == "failed"],
            "today": by_need([t for t in tasks if not t["game"] or t["status"] == "failed"]),
            "choices": [{"name": t.name, "enabled": t.enabled} for t in bot.tasks
                        if t.name not in (bot.start_task, bot.end_task)],
            "stopping": bool(run and run["stop_asked"]) or "stop" in asked}


class BlueArchive:
    """Its portal can be slow, and closed ports take two seconds on Windows, so pages never wait for it
    after the first time: they show the last answer while a thread gets a new one."""
    AGE = 10

    def __init__(self, ask=lambda: blue_archive.details(10)):
        self.ask, self.answer, self.time, self.thread, self.program = ask, None, 0.0, None, ""
        self.lock = threading.Lock()

    def _refresh(self) -> None:
        self.answer = self.ask()
        self.time = time.monotonic()

    def get(self, program: str = "") -> tuple[str, dict]:
        """program: its state in programs.py. An answer from before that changed is wrong, so it is not shown."""
        with self.lock:
            if program != self.program:
                self.program, self.answer = program, None
            if (self.answer is None or time.monotonic() - self.time > self.AGE) and \
                    not (self.thread and self.thread.is_alive()):
                self.thread = threading.Thread(target=self._refresh, daemon=True)
                self.thread.start()
            thread = self.thread
        if self.answer is None and thread:
            thread.join(5)
        return self.answer or ("unknown", {})

    def forget(self) -> None:
        self.time = 0.0


def blue_archive_link(root: Path, outside: bool) -> str:
    """That bot's own portal: on this PC its port, through the tunnel (https) the address in blue_archive.toml."""
    if outside:
        try:
            address = tomllib.loads((root / "blue_archive.toml").read_text(encoding="utf-8")).get("outside_address")
            if isinstance(address, str) and address.startswith("https://"):
                return address
        except (OSError, ValueError):
            pass  # the scheduler reports a broken file
    return "http://127.0.0.1:23467/"


def blue_archive_today(root: Path, groups: dict, on: bool, now: datetime, checks) -> dict:
    """Today begins at the first of its times, the daily reset of the game."""
    times = blue_archive_times(root)
    since = last_time(min(times, default=clock_time(3, 0)), now)
    begun = max((last_time(t, now) for t in times), default=datetime.min)  # when it should have done what was due by then
    runs = ba_log.runs(root.parent / BA_LOGS, since)
    checked = checks(since)
    following = {t["name"]: t["next_run"] for key in groups for t in groups[key]}
    ahead = [t["name"] for t in groups["running"] + groups["pending"]] if on else []
    tasks = []
    for name in dict.fromkeys([*runs, *following]):
        done = runs.get(name, [])
        last = done[-1] if done else None
        status = {"done": "unchecked", "open": "failed"}.get(last["status"], last["status"]) if last else "none"
        if on and name in [t["name"] for t in groups["running"]]:
            status = "running"
        elif name in ahead:
            status = "waiting"
        elif not on and status != "failed" and name in following and datetime.fromisoformat(following[name]) <= begun:
            status = "late"
        if name == "Restart" and status != "failed":
            continue  # opening the game is no daily task
        notes = [*last["errors"], *last["warnings"]][:3] if last else []
        if status == "failed" and last and not notes:
            notes = ["the bot ended during this task" if last["status"] == "open" else "ended without a result"]
        check = checked.get(name)
        if not last or not check or datetime.fromisoformat(check["created"]) < (last["ended"] or last["started"]):
            check = None  # it was done again after that
        elif status in ("unchecked", "failed"):  # what the game shows counts, also when the bot had a problem
            status = {DONE: "ok", LEFT: "failed"}.get(check["state"], status)
            if check["state"] == LEFT:
                notes = ["遊戲入面仲有嘢未做", *notes]
        tasks.append({"name": BA_NAMES.get(name, name), "status": status, "last": last, "times": len(done), "notes": notes, "check": check,
                      "next": following.get(name, "")})
    return {"since": since, "tasks": tasks, "today": by_need(tasks), "total": len(tasks),
            "ok": sum(t["status"] in ("unchecked", "ok") for t in tasks), "checked": sum(t["status"] == "ok" for t in tasks),
            "failed": [t["name"] for t in tasks if t["status"] == "failed"]}


def blue_archive_view(records: Records, ba: BlueArchive, program: str = "") -> dict:
    state, answer = ba.get(program)
    tasks = answer.get("tasks", {})
    groups = {k: tasks.get(k, {}).get("tasks", []) for k in ("running", "pending", "waiting")}
    borrowed = (records.folder / "blue_archive_stopped").exists()
    asked = [r["action"] for r in records.waiting_requests() if r["target"] == BLUE_ARCHIVE]
    now, root = datetime.now(), records.folder.parent
    daily_times = blue_archive_times(root) if scheduler_alive(records) else []
    daily = f"，{next_time(daily_times, now):%H:%M} 自動開始" if daily_times else ""
    on = state in (blue_archive.IDLE, blue_archive.BUSY) and bool(answer)
    crashed = state == blue_archive.STOPPED and blue_archive.crashed(answer)
    if asked:
        text = "收到，其他 run 做完就會開始" if asked[-1] == "start" else "停緊"
    elif not on and scheduler_alive(records) and records.get_state(BA_CHECKING)[0]:
        text = "做完，入緊遊戲驗收"
    elif state == blue_archive.CLOSED:
        text = "程式未開" + daily
    elif not answer:
        text = "程式冇回應"
    elif crashed and not borrowed:
        again = daily and ba_restarts(records) < MAX_BA_RESTARTS
        text = "出錯停咗，" + ("就快自動重開" if again else f"唔會再重開{daily}")
    elif state == blue_archive.STOPPED:
        text = "暫停緊，其他 bot 做完會自動開返" if borrowed else "停咗" + daily
    elif "error" in tasks:
        text = "開緊，但讀唔到任務"
    elif groups["running"]:
        name = groups["running"][0]["name"]
        text = f"做緊：{BA_NAMES.get(name, name)}"
    elif state == blue_archive.BUSY:
        text = "做緊任務"
    else:
        text = f"等緊下個任務 {groups['waiting'][0]['next_run'][:16]}" if groups["waiting"] else "冇嘢做"
    return {**blue_archive_today(root, groups, on, now, records.ba_checks), "state": state, "text": text, "on": on, "crashed": crashed, "asked": bool(asked), "groups": groups, "borrowed": borrowed,
            "refused": refused(records, BLUE_ARCHIVE), "has": status_view(records, BLUE_ARCHIVE)}


PROGRAM = {ON: ("running", "開緊"), OPENING: ("waiting", "啟動緊"), CLOSING: ("waiting", "閂緊"), OFF: ("idle", "閂咗"),
           FAILED: ("problem", f"連續 {MAX_FAILURES} 次開咗就自己閂返，唔再試")}


def programs_view(root: Path, records: Records, states: dict[str, str]) -> dict[str, dict]:
    """The scheduler and Blue Archive's program. They are not runs: a program can be open and do nothing."""
    due, busy = [], bool(records.db.execute("select 1 from run where status='running'").fetchone())
    for bot_id in bot_ids(root):
        try:
            bot = load_bot(bot_id, root)
        except (ConfigError, KeyError, ValueError, OSError):
            continue
        if is_due(bot, records, datetime.now()):
            due.append(bot.name)
    ask = {(SCHEDULER, "open"): f"{'、'.join(due)} 今日仲未做，開咗 scheduler 就會做。開？" if due else "",
           (SCHEDULER, "close"): "閂 scheduler？之後唔會自動做任務。"
                                 + ("做緊嘅 run 會停，今日唔會自動再做。" if busy else ""),
           (BLUE_ARCHIVE, "close"): "閂 Blue Archive 程式？佢做緊任務嘅話會即刻停。"}
    view = {}
    for name, state in states.items():
        action = "open" if state in (OFF, FAILED) else "close"
        view[name] = {"name": name, "state": PROGRAM[state][0], "text": PROGRAM[state][1], "action": action,
                      "confirm": ask.get((name, action), ""), "closing": state == CLOSING,
                      "output": str(records.folder / "programs" / f"{name}.log") if state == FAILED else ""}
    return view


def errors(records: Records, names: dict[str, str], limit: int = 50) -> list[dict]:
    """Failed tasks that have a report, and runs that ended without a result."""
    found = [{"kind": "task", "id": r["id"], "bot": names.get(r["bot"], r["bot"]), "when": r["started"],
              "title": r["task"], "reason": r["reason"], "attempt": r["attempt"], "gone": not Path(r["error_dir"]).is_dir()}
             for r in records.db.execute("select t.*, r.bot from task_run t join run r on r.id=t.run_id "
                                         "where t.error_dir!='' order by t.id desc limit ?", (limit,))]
    found += [{"kind": "run", "id": r["id"], "bot": names.get(r["bot"], r["bot"]), "when": r["started"],
               "title": "成次 run 未能完成", "reason": r["message"], "attempt": 1, "gone": False}
              for r in records.db.execute("select * from run where status in ('error','stopped') order by id desc limit ?",
                                          (limit,))]
    return sorted(found, key=lambda e: e["when"], reverse=True)[:limit]


def report_folder(records: Records, task_run: int, kind: str = "error") -> tuple[dict, Path] | None:
    """kind: error, or proof for the screens of a task that went through."""
    row = records.db.execute("select t.*, r.bot from task_run t join run r on r.id=t.run_id where t.id=?",
                             (task_run,)).fetchone()
    if row is None or not row[f"{kind}_dir"]:
        return None
    folder = Path(row[f"{kind}_dir"]).resolve()
    return (row, folder) if folder.parent == (records.errors if kind == "error" else records.proofs).resolve() else None


def log_of_run(folder: Path, run) -> str:
    """The lines the runner wrote during that run. The log gets a new file every midnight."""
    end = run["ended"] or (datetime.fromisoformat(run["started"]) + timedelta(seconds=RUN_LIMIT_SECONDS)).isoformat(sep=" ")
    # A little more on both sides: the runner writes a line before and after the run
    start, end = (f"{datetime.fromisoformat(t) + timedelta(seconds=s):%Y-%m-%d %H:%M:%S}"
                  for t, s in ((run["started"], -5), (end, 5)))
    lines, inside = [], False
    dated = {f"{run['bot']}.log.{day}" for day in (start[:10], end[:10])}
    for name in (*sorted(dated), f"{run['bot']}.log"):
        path = folder / name
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ", line):
                inside = start <= line[:19] <= end
            if inside:  # lines without a time belong to the one before, as in a traceback
                lines.append(line)
    return "\n".join(lines[-300:])


def run_report(root: Path, records: Records, run, name: str) -> str:
    tasks = records.db.execute("select * from task_run where run_id=? order by id", (run["id"],)).fetchall()
    return "\n".join([
        f"# {name}: a run could not finish", "",
        "Please find the cause and fix it. The run is done by `python -m runner`, see README.md in the folder below.", "",
        f"- Started: {run['started']}, ended: {run['ended'] or 'no end was recorded'}",
        f"- Status: {run['status']}", f"- Message: {run['message'] or 'none'}",
        f"- Folder: `{root}`, settings: `bots/{run['bot']}.toml`", "",
        "Rules: never spend paid currency, never press a buy button, and stop instead of guessing when a screen",
        "cannot be read.", "", "## Tasks of this run", "",
        *([f"- {t['task']} (attempt {t['attempt']}): {t['status']} {t['reason']}".rstrip() for t in tasks] or ["- none"]),
        "", "## Log", "", "```", log_of_run(records.folder, run) or "no lines were found", "```", ""])
