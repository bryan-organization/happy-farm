"""Talks to the Blue Archive bot through its portal. It has its own scheduler and is not a MaaFramework bot."""
import json
import os
import urllib.request

URL = os.environ.get("BLUE_ARCHIVE_URL", "http://127.0.0.1:23467")  # another address only for tests
EMULATOR = 0
PACKAGE = "com.YostarJP.BlueArchive"

CLOSED = "closed"    # the portal does not answer, so the bot is not running either
STOPPED = "stopped"  # the portal is open, the bot is off
IDLE = "idle"        # the bot is on and waits for its next task
BUSY = "busy"        # the bot is doing tasks, or its state cannot be read


def _call(path: str, method: str = "GET", timeout: int = 15) -> dict:
    request = urllib.request.Request(URL + path, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as answer:
        return json.load(answer)


def state() -> str:
    try:
        status = _call("/api/bot/status")
    except (ConnectionError, TimeoutError, ValueError, OSError) as error:
        refused = isinstance(getattr(error, "reason", error), ConnectionRefusedError)
        return CLOSED if refused else BUSY  # a portal that is slow or broken may still have a bot
    if not status.get("is_running"):
        return STOPPED
    tasks = status.get("tasks", {})
    if "error" in tasks or "running" not in tasks or "pending" not in tasks:
        return BUSY
    return BUSY if tasks["running"]["count"] or tasks["pending"]["count"] else IDLE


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
