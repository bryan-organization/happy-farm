"""Looks in the game whether a task was really done. The bot knows where to look (assets/checks.json in its repo),
this decides: only what the game shows counts, in two readings in a row, and when in doubt nothing is claimed."""
import re
import time
from dataclasses import dataclass, field

from .config import Task, merge

DONE, LEFT, UNKNOWN = "done", "left", "unknown"
TIME_LIMIT = 150     # seconds to open the page
HOME_LIMIT = 90
BETWEEN_READINGS = 1.5
MOST_READINGS = 4    # a text is misread now and then, so it goes on until two in a row agree
# A step of the bot, but only to read: it looks for a moment and presses nothing
ONLY_READ = {"action": "DoNothing", "next": [], "on_error": [], "timeout": 1000, "pre_delay": 0, "post_delay": 0,
             "pre_wait_freezes": 0, "post_wait_freezes": 0}


@dataclass
class Result:
    state: str
    evidence: str = ""  # what was read, for people
    screens: list = field(default_factory=list)  # (seconds, BGR image)


def steps_of(rule: dict) -> list[str]:
    return [*([rule["entry"], rule["page"]] if "entry" in rule else []), *rule.get("override", {}),
            *rule.get("read", {}).values(), *rule.get("seen", []), *rule.get("less", []),
            *filter(None, [rule.get("none")])]


def check(session, task: Task, outcome) -> Result | None:
    """After the task went through. None when the bot does not know how to check it."""
    rule = task.check
    if not rule:
        return None
    return _visit(session, task, rule) if "entry" in rule else _look_back(rule, outcome)


def _look_back(rule: dict, outcome) -> Result:
    """From the task itself, for what must not be done twice. It cannot tell that something is left."""
    seen = {s.node: s.text for s in outcome.steps if s.ok}
    for name in rule.get("seen", []):
        if name in seen:
            return Result(DONE, f"見到 {seen[name]}" if seen[name] else "見到結果畫面")
    if "less" in rule:
        before, after = (re.sub(r"\D", "", seen.get(name, "")) for name in rule["less"])
        if before and after:
            return Result(DONE if int(after) < int(before) else UNKNOWN, f"{int(before):,} → {int(after):,}")
    return Result(UNKNOWN, "任務入面見唔到結果")


def _visit(session, task: Task, rule: dict) -> Result:
    try:
        return _open_and_read(session, task, rule)
    finally:
        # The next task must not begin on this page: some let the home page shine through, and look like it
        if session.home_step:
            session.run(Task("home", session.home_step, {}, HOME_LIMIT))


def _open_and_read(session, task: Task, rule: dict) -> Result:
    override: dict = {}
    merge(override, task.override)
    merge(override, rule.get("override", {}))
    opened = session.run(Task(task.name, rule["entry"], override, TIME_LIMIT))
    if not opened.ok:
        return Result(UNKNOWN, "入唔到嗰頁")
    if rule.get("none") in [s.node for s in opened.steps if s.ok]:  # such as an event, on a day without one
        return Result(DONE, "而家冇開")
    readings, state = [], UNKNOWN
    while state == UNKNOWN and len(readings) < MOST_READINGS:
        time.sleep(BETWEEN_READINGS)
        if not _read(session, task, rule["page"]):
            return Result(UNKNOWN, "唔係嗰頁", _shot(session))
        readings.append({name: _read(session, task, step) for name, step in rule["read"].items()})
        if len(readings) > 1:
            state = judge(rule, task.options, readings[-2:])
    return Result(state, evidence_of(readings[-1]), _shot(session))


def evidence_of(reading: dict[str, str]) -> str:
    return "，".join(f"{name} {({'': '冇', 'yes': '有'}).get(value, value)}" for name, value in reading.items())


def judge(rule: dict, options: dict, readings: list[dict[str, str]]) -> str:
    ignored = {name for choice, names in rule.get("ignore", {}).items()
               if options.get(choice.partition("=")[0]) == choice.partition("=")[2] for name in names}

    def matches(expected: dict, reading: dict) -> list[bool]:
        return [bool(re.search(pattern, reading[name])) for name, pattern in expected.items() if name not in ignored]
    if all(m and all(m) for m in (matches(rule["done"], r) for r in readings)):
        return DONE
    if all(any(matches(rule.get("left", {}), r)) for r in readings):
        return LEFT
    return UNKNOWN


def _read(session, task: Task, step: str) -> str:
    """The text it found, 'yes' for a step without text, or nothing."""
    outcome = session.run(Task(step, step, {step: {**task.override.get(step, {}), **ONLY_READ}}, 20))
    if not outcome.ok:
        return ""
    return (outcome.steps[-1].text if outcome.steps else "") or "yes"


def _shot(session) -> list:
    image = session.screenshot()
    return [] if image is None else [(0.0, image)]
