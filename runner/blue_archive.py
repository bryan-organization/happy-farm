"""Talks to the Blue Archive bot through its portal. It has its own scheduler and is not a MaaFramework bot."""
import json
import os
import urllib.request

from . import ba_log

URL = os.environ.get("BLUE_ARCHIVE_URL", "http://127.0.0.1:23467")  # another address only for tests
EMULATOR = 0
PACKAGE = "com.YostarJP.BlueArchive"
ID = "blue_archive"  # in the records, where the others have the name of their file in bots/

CLOSED = "closed"    # the portal does not answer, so the bot is not running either
STOPPED = "stopped"  # the portal is open, the bot is off
IDLE = "idle"        # the bot is on and waits for its next task
BUSY = "busy"        # the bot is doing tasks, or its state cannot be read


def _call(path: str, method: str = "GET", timeout: int = 15) -> dict:
    request = urllib.request.Request(URL + path, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as answer:
        return json.load(answer)


def details(timeout: int = 15) -> tuple[str, dict]:
    """The state, and the portal's own answer ({} when it gave none)."""
    try:
        status = _call("/api/bot/status", timeout=timeout)
    except (ConnectionError, TimeoutError, ValueError, OSError) as error:
        refused = isinstance(getattr(error, "reason", error), ConnectionRefusedError)
        return (CLOSED if refused else BUSY), {}  # a portal that is slow or broken may still have a bot
    if not status.get("is_running"):
        return STOPPED, status
    tasks = status.get("tasks", {})
    if "error" in tasks or "running" not in tasks or "pending" not in tasks:
        return BUSY, status
    busy = tasks["running"]["count"] or tasks["pending"]["count"] or ba_log.in_a_task()
    return (BUSY if busy else IDLE), status


def crashed(answer: dict) -> bool:
    """That bot ended because of a problem: nobody stopped it, and it does not start again by itself."""
    return not answer.get("is_running") and answer.get("state_description") == "crashed"


def state() -> str:
    return details()[0]


def is_off() -> bool:
    """Cheaper than state(): the portal does not have to read its task list."""
    try:
        return not _call("/api/bot/status?include_tasks=false").get("is_running", True)
    except (OSError, ValueError) as error:
        return isinstance(getattr(error, "reason", error), ConnectionRefusedError)


def stop() -> bool:
    try:
        _call("/api/bot/stop", "POST", 60)
    except (OSError, ValueError):
        pass  # the state below decides
    return state() in (STOPPED, CLOSED)


def start() -> bool:
    try:
        _call("/api/bot/start", "POST", 60)
    except (OSError, ValueError):
        pass
    return state() in (IDLE, BUSY)
