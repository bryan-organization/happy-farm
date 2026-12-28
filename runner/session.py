"""Connects MaaFramework to the emulator and runs one task at a time."""
import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from maa.context import ContextEventSink
from maa.controller import AdbController
from maa.define import MaaAdbInputMethodEnum, MaaAdbScreencapMethodEnum
from maa.event_sink import NotificationType
from maa.pipeline import JOCR, JRecognitionType
from maa.resource import Resource
from maa.tasker import Tasker
from maa.toolkit import Toolkit

from . import check, status
from .config import Bot, Task

log = logging.getLogger("runner")
PROOF_SCREENS = 4


class SessionError(Exception):
    pass


class Stopped(Exception):
    """The user asked for a stop in the portal."""
    REASON = "stopped by the user"


@dataclass
class Step:
    seconds: float
    node: str
    ok: bool
    text: str = ""
    found: bool = True  # False: none of the steps that can follow this one appeared


@dataclass
class Outcome:
    ok: bool
    reason: str = ""
    seconds: float = 0
    steps: list[Step] = field(default_factory=list)
    last_node: str = ""
    waiting_for: list[str] = field(default_factory=list)
    screens: list = field(default_factory=list)  # (seconds, BGR image), oldest first
    proof: list = field(default_factory=list)    # the same, the last screens before the task went back home


class _Watcher(ContextEventSink):
    """Notes every step, so a failure can be explained afterwards."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.start = time.monotonic()
        self.steps: list[Step] = []
        self.last_node = ""
        self.waiting_for: list[str] = []

    def on_node_next_list(self, context, noti_type, detail):
        if noti_type == NotificationType.Starting:
            self.last_node = detail.name
            self.waiting_for = [getattr(n, "name", str(n)) for n in detail.next_list]

    def on_node_pipeline_node(self, context, noti_type, detail):
        if noti_type == NotificationType.Starting:
            return
        # detail.name is the step whose list was searched, node_id is the step that was found there (MaaFw 6).
        # That one has no name when nothing was found.
        name = text = ""
        try:
            node = context.tasker.get_node_detail(detail.node_id)
            name = node.name
            text = getattr(node.recognition.best_result, "text", "") or ""
        except Exception:  # only extra information, never worth failing a task for
            pass
        if name:
            self.last_node, self.waiting_for = name, []
        self.steps.append(Step(time.monotonic() - self.start, name or detail.name,
                               bool(name) and noti_type == NotificationType.Succeeded, text, bool(name)))


def load_resource(bot: Bot, maa_dir: Path) -> Resource:
    maa_dir.mkdir(parents=True, exist_ok=True)
    Toolkit.init_option(str(maa_dir))
    Tasker.set_stdout_level(0)
    resource = Resource()
    resource.use_cpu()
    for path in bot.resources:
        if not resource.post_bundle(str(path)).wait().succeeded:
            raise SessionError(f"MaaFramework cannot load {path}, see {maa_dir / 'debug'}")
    return resource


def check_references(bot: Bot, resource: Resource) -> list[str]:
    """Finds settings that point to steps the bot does not have."""
    nodes, problems = set(resource.node_list), []
    for task in bot.tasks:
        names = [task.entry]
        for node, fields in task.override.items():
            following = fields.get("next", [])
            names += [node] + ([following] if isinstance(following, str) else following)
        names += check.steps_of(task.check)
        problems += [f"{task.name}: the bot has no step {n}" for n in names if re.sub(r"^\[.*?\]", "", n) not in nodes]
    problems += [f"status.json: the bot has no step {n}" for n in status.steps_of(bot.status) if n not in nodes]
    return problems


def steps_from(resource: Resource, name: str) -> set[str]:
    """This step and all that can follow it."""
    seen, todo = set(), [name] if name else []
    while todo:
        name = re.sub(r"^\[.*?\]", "", todo.pop())
        if name in seen:
            continue
        seen.add(name)
        node = resource.get_node_data(name) or {}
        for key in ("next", "on_error"):
            following = node.get(key) or []
            todo += [n if isinstance(n, str) else n["name"]
                     for n in ([following] if isinstance(following, str) else following)]
    return seen


def check_agent(resource: Resource, tasks: list[Task]) -> list[str]:
    """Finds tasks with steps written in the bot's own Python agent, which the runner cannot run yet.
    Without the agent such a step never matches, and the task could go on past it."""
    problems = []
    for task in tasks:
        seen, todo = set(), [task.entry, *task.override]
        while todo:
            name = re.sub(r"^\[.*?\]", "", todo.pop())
            if name in seen:
                continue
            seen.add(name)
            node = {**(resource.get_node_data(name) or {}), **task.override.get(name, {})}
            if "custom" in json.dumps([node.get("recognition"), node.get("action")]).lower():
                problems.append(f"{task.name}: step {name} needs the bot's Python agent, not supported yet")
                break
            for key in ("next", "on_error"):
                following = node.get(key) or []
                todo += [n if isinstance(n, str) else n["name"]
                         for n in ([following] if isinstance(following, str) else following)]
    return problems


class Session:
    def __init__(self, bot: Bot, tasks: list[Task], adb_path: Path, serial: str, maa_dir: Path):
        self.bot = bot
        self.resource = load_resource(bot, maa_dir)
        problems = check_references(bot, self.resource) + check_agent(self.resource, tasks)
        self.home_step, self.home_steps = bot.home_step, steps_from(self.resource, bot.home_step)
        if problems:
            raise SessionError("; ".join(problems))
        self.controller = AdbController(str(adb_path), serial,
                                        screencap_methods=MaaAdbScreencapMethodEnum.Encode,
                                        input_methods=MaaAdbInputMethodEnum.AdbShell)
        self.tasker = Tasker()
        self.watcher = _Watcher()
        self.tasker.add_context_sink(self.watcher)
        self.should_stop = lambda: False

    def connect(self) -> None:
        if not self.controller.post_connection().wait().succeeded:
            raise SessionError("MaaFramework cannot connect to the emulator")
        if not self.tasker.bind(self.resource, self.controller):
            raise SessionError("MaaFramework cannot start")

    def run(self, task: Task) -> Outcome:
        self.watcher.reset()
        screens: deque = deque(maxlen=6)
        proof: deque = deque(maxlen=PROOF_SCREENS)
        start = time.monotonic()
        reason = ""
        job = self.tasker.post_task(task.entry, task.override)
        try:
            while not job.done:
                time.sleep(0.5)
                self._keep_screen(screens, proof, start)
                if self.should_stop():
                    self._stop(job)
                    raise Stopped
                if time.monotonic() - start > task.limit_seconds:
                    reason = f"stopped: still running after {task.limit_seconds} seconds"
                    self._stop(job)
        except KeyboardInterrupt:
            self._stop(job)
            raise
        ok = not reason and job.succeeded
        w = self.watcher
        if not ok:
            if not reason:
                reason = (f"step {w.last_node} was found, but its action failed" if w.steps and w.steps[-1].found
                          else f"after step {w.last_node}, none of the expected screens appeared")
        # A task that ends where it worked, such as on a page with its result, is seen best at the end
        at_home = bool(w.steps) and w.steps[-1].node in self.home_steps
        if not ok or not at_home or not proof:
            image = self.screenshot()
            if image is not None:
                shot = (time.monotonic() - start, image)
                screens.append(shot)
                proof.append(shot)
        return Outcome(ok, reason, time.monotonic() - start, list(w.steps), w.last_node,
                       list(w.waiting_for), list(screens), list(proof))

    def _stop(self, job) -> None:
        self.tasker.post_stop()
        deadline = time.monotonic() + 60
        while not job.done:
            if time.monotonic() > deadline:
                raise SessionError("MaaFramework does not stop, giving up on this run")
            time.sleep(0.5)

    def _keep_screen(self, screens: deque, proof: deque, start: float) -> None:
        """Keeps the last few different screens."""
        done = self.watcher.steps
        steps = len(done)
        if not steps or (screens and getattr(self, "_seen", None) == steps):
            return  # nothing captured yet, or no new step
        try:
            shot = (time.monotonic() - start, self.controller.cached_image.copy())
            screens.append(shot)
            # The first step of the way home still sees what the task left on the screen
            if any(s.node not in self.home_steps for s in done[max(steps - 2, 0):steps]):
                proof.append(shot)
            self._seen = steps
        except Exception:
            pass

    def screenshot(self):
        """Right after a stop, MaaFramework refuses work for a moment, so try a few times."""
        for _ in range(10):
            try:
                if self.controller.post_screencap().wait().succeeded:
                    return self.controller.cached_image.copy()
            except Exception:
                pass
            time.sleep(0.5)
        return None

    def swipe(self, x1: int, y1: int, x2: int, y2: int) -> None:
        if self.should_stop():
            raise Stopped
        self.controller.post_swipe(x1, y1, x2, y2, 800).wait()
        time.sleep(1.5)  # until the list stands still

    def read_screen(self, image) -> list[tuple[tuple, str, float]]:
        """All text on the screen: (box, text, score)."""
        try:
            detail = self.tasker.post_recognition(JRecognitionType.OCR, JOCR(), image).wait().get()
            found = detail.nodes[0].recognition.all_results
            return [(tuple(r.box), r.text, r.score) for r in found]
        except Exception as error:
            log.warning("Could not read the screen for the report: %s", error)
            return []
