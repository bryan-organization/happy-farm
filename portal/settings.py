"""Changes bots/<id>.toml: keeps the comments, checks before saving, keeps the old version."""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import tomllib
from datetime import datetime
from pathlib import Path

import tomlkit

from runner.config import MAX_REPEAT_TIMES, ROOT, UNTIL_DONE

MAX_LIMIT = 3 * 3600   # the scheduler ends a run after that
KEEP_BACKUPS = 50
_saving = threading.Lock()


class SettingsError(Exception):
    """The message is for the user."""


def file_of(root: Path, bot_id: str) -> Path:
    return root / "bots" / f"{bot_id}.toml"


def version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def read(root: Path, bot_id: str, data: bytes | None = None) -> dict:
    """What the settings page shows. Raises ValueError, KeyError or OSError when the files cannot be used."""
    data = file_of(root, bot_id).read_bytes() if data is None else data
    raw = tomllib.loads(data.decode("utf-8"))
    interface = json.loads((root / raw["repo"] / "assets" / "interface.json").read_text(encoding="utf-8-sig"))
    known = {t["name"]: t for t in interface["task"]}
    tasks = []
    for item in raw["task"]:
        chosen, options = item.get("options", {}), []
        for name in known.get(item["name"], {}).get("option", []):
            cases = [c["name"] for c in interface["option"][name]["cases"]]
            options.append({"name": name, "cases": cases, "value": chosen.get(name, cases[0])})
        tasks.append({"name": item["name"], "enabled": item.get("enabled", True),
                      "limit": item.get("limit_seconds"), "options": options,
                      "fixed": item["name"] in (raw["start_task"], raw["end_task"])})
    schedule = raw.get("schedule", {})
    repeat = raw.get("repeat")
    repeat_times = repeat.get("times") if isinstance(repeat, dict) and "times" in repeat else None
    return {"version": version(data), "name": raw["name"], "tasks": tasks,
            "scheduled": bool(schedule) and schedule.get("enabled", True),
            "daily_time": schedule.get("daily_time", ""),
            "repeat_times": repeat_times,
            "limit": raw.get("task_limit_seconds", 300), "retries": raw.get("retries", 1)}


def _number(form, key: str, label: str, low: int, high: int, empty=False) -> int | None:
    text = form.get(key, "").strip()
    if not text and empty:
        return None
    if not re.fullmatch(r"[0-9]{1,6}", text) or not low <= int(text) <= high:
        raise SettingsError(f"{label}要係 {low} 至 {high} 之間嘅數字")
    return int(text)


def wanted(form, current: dict) -> dict:
    """Reads the form. Fields are named by position, so a task name can be anything."""
    daily = form.get("daily_time", "").strip()
    scheduled = "scheduled" in form
    if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", daily) and (scheduled or daily):
        raise SettingsError("每日開始時間要好似 08:30 咁")
    tasks = []
    for i, task in enumerate(current["tasks"]):
        options = []
        for j, option in enumerate(task["options"]):
            value = form.get(f"option-{i}-{j}", option["value"])
            if value not in option["cases"]:
                raise SettingsError(f"{task['name']}：「{option['name']}」冇「{value}」呢個選項")
            options.append({**option, "value": value})
        tasks.append({**task, "options": options,
                      "enabled": task["enabled"] if task["fixed"] else f"enabled-{i}" in form,
                      "limit": _number(form, f"limit-{i}", f"{task['name']}嘅時限", 10, MAX_LIMIT, empty=True)})
    if current.get("repeat_times") is not None:
        raw_repeat = form.get("repeat_times", "").strip()
        repeat_times = (UNTIL_DONE if raw_repeat == UNTIL_DONE
                        else _number(form, "repeat_times", "每日最多場數", 0, MAX_REPEAT_TIMES))
    else:
        repeat_times = None
    return {**current, "tasks": tasks, "scheduled": scheduled, "daily_time": daily,
            "repeat_times": repeat_times,
            "limit": _number(form, "limit", "預設時限", 10, MAX_LIMIT),
            "retries": _number(form, "retries", "重試次數", 0, 5)}


def edit(text: str, old: dict, new: dict) -> str:
    """Only touches what is different, so everything else in the file stays as the user wrote it."""
    windows = "\r\n" in text
    doc = tomlkit.parse(text.replace("\r\n", "\n"))
    for key, name in (("limit", "task_limit_seconds"), ("retries", "retries")):
        if new[key] != old[key]:
            doc[name] = new[key]
    if (new["scheduled"], new["daily_time"]) != (old["scheduled"], old["daily_time"]):
        if "schedule" not in doc:
            raise SettingsError("設定檔冇 [schedule] 呢部分，請先喺檔案加返")
        doc["schedule"]["enabled"] = new["scheduled"]
        if new["daily_time"] != old["daily_time"]:
            doc["schedule"]["daily_time"] = new["daily_time"]
    if new.get("repeat_times") != old.get("repeat_times"):
        if "repeat" not in doc:
            raise SettingsError("設定檔冇 [repeat] 呢部分，請先喺檔案加返")
        doc["repeat"]["times"] = new["repeat_times"]
    for item, before, after in zip(doc["task"], old["tasks"], new["tasks"]):
        if after["enabled"] != before["enabled"]:
            item["enabled"] = after["enabled"]
        if after["limit"] != before["limit"]:
            if after["limit"] is None:
                del item["limit_seconds"]
            else:
                item["limit_seconds"] = after["limit"]
        for a, b in zip(before["options"], after["options"]):
            if a["value"] != b["value"]:
                if "options" not in item:
                    item["options"] = tomlkit.table()
                    item["options"].add(b["name"], b["value"]).add(tomlkit.nl())
                item["options"][b["name"]] = b["value"]
    text = tomlkit.dumps(doc)
    return text.replace("\n", "\r\n") if windows else text


def check(bot_id: str, file: Path | None = None, only: list[str] = ()) -> str:
    """The runner's own check, in a process of its own. Returns the problem, or nothing."""
    command = [sys.executable, "-m", "runner", bot_id, "--check", *(["--file", str(file)] if file else []),
               *(["--only", *only] if only else [])]
    try:
        done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60,
                              creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return "檢查用咗超過 60 秒，未完成"
    return "" if done.returncode == 0 else (done.stdout + done.stderr).strip() or f"code {done.returncode}"


def save(root: Path, folder: Path, bot_id: str, form, check=check) -> bool:
    """Returns False when there was nothing to change."""
    path = file_of(root, bot_id)
    with _saving:
        data = path.read_bytes()
        if form.get("version") != version(data):
            raise SettingsError("設定檔喺你開咗呢頁之後改過。請重新載入呢頁，再改一次")
        old = read(root, bot_id)
        new = wanted(form, old)
        if new == old:
            return False
        changed = edit(data.decode("utf-8"), old, new).encode("utf-8")
        if {**read(root, bot_id, changed), "version": ""} != {**new, "version": ""}:
            raise SettingsError("改唔到呢個設定檔嘅格式，所以冇儲存。請直接改檔案")
        candidate = folder / f"candidate-{bot_id}.toml"
        candidate.write_bytes(changed)
        try:
            problem = check(bot_id, candidate)
        finally:
            candidate.unlink(missing_ok=True)
        if problem:
            raise SettingsError(f"檢查唔通過，所以冇儲存：{problem}")
        backups = folder / "settings-backup"
        backups.mkdir(parents=True, exist_ok=True)
        (backups / f"{bot_id}_{datetime.now():%Y-%m-%d_%H%M%S_%f}.toml").write_bytes(data)
        for file in sorted(backups.glob(f"{bot_id}_*.toml"))[:-KEEP_BACKUPS]:
            file.unlink()
        if version(path.read_bytes()) != version(data):
            raise SettingsError("設定檔啱啱畀其他程式改過。請重新載入呢頁，再改一次")
        temporary = path.with_suffix(".tmp")  # not .toml, the scheduler reads all of those
        temporary.write_bytes(changed)
        for attempt in range(10):
            try:
                os.replace(temporary, path)
                return True
            except PermissionError:  # Windows, while the scheduler reads the file
                if attempt == 9:
                    temporary.unlink(missing_ok=True)
                    raise SettingsError("設定檔用緊，寫唔到。請再試一次")
                time.sleep(0.2)
