"""python -m runner bd2            do every enabled task
python -m runner bd2 --only PVP 郵件   do these tasks only (the game must be open)
python -m runner bd2 --check     check settings and the bot's files, no emulator
python -m runner bd2 --verify    look in the game at what was done today, without doing any task
python -m runner bd2 --status    read in the game what the player has, without doing any task
python -m runner bd2 --last      show the result of the last run"""
import argparse
import logging
import logging.handlers
import os
import sys
from datetime import datetime, timedelta
from datetime import time as clock_time
from pathlib import Path

from .config import ROOT, ConfigError, load_bot

FOLDER = ROOT / "records"
STOPPED = 3  # exit code


def set_up_log(bot_id: str) -> None:
    FOLDER.mkdir(exist_ok=True)
    file = logging.handlers.TimedRotatingFileHandler(FOLDER / f"{bot_id}.log", when="midnight",
                                                     backupCount=14, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S", handlers=[file, logging.StreamHandler(sys.stdout)])


def show_last(bot_id: str) -> int:
    from .records import Records
    run, rows = Records(FOLDER).last_run(bot_id)
    if not run:
        print("No run yet")
        return 0
    print(f"{run['started']} to {run['ended'] or '...'}: {run['status']} {run['message']}")
    for r in rows:
        again = f" (attempt {r['attempt']})" if r["attempt"] > 1 else ""
        print(f"  {r['status']:7} {r['seconds'] or 0:6.0f} s  {r['task']}{again} {r['reason']}")
        if r["error_dir"]:
            print(f"          {r['error_dir']}")
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m runner", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("bot", help="name of a file in bots/, without .toml")
    parser.add_argument("--only", nargs="+", metavar="TASK")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--last", action="store_true")
    parser.add_argument("--file", type=Path, help="with --check: check this settings file instead of the saved one")
    args = parser.parse_args()
    if args.file and not args.check:
        parser.error("--file is only for --check")
    if args.last:
        return show_last(args.bot)

    try:
        bot = load_bot(args.bot, path=args.file)
        if args.only:
            unknown = [n for n in args.only if n not in [t.name for t in bot.tasks]]
            if unknown:
                raise ConfigError(f"Not in the task list: {unknown}")
            tasks = [bot.task(n) for n in args.only]
        else:
            tasks = [t for t in bot.tasks if t.enabled]
    except (ConfigError, KeyError, ValueError) as error:
        print(f"Settings problem: {error}", file=sys.stderr)
        return 2

    from .session import SessionError, Stopped, check_agent, check_references, load_resource
    if args.check:
        try:
            resource = load_resource(bot, FOLDER / "maa-check")
            problems = check_references(bot, resource) + check_agent(resource, tasks)
        except SessionError as error:
            problems = [str(error)]
        print("\n".join(problems) or f"{bot.name}: ok, {len(tasks)} tasks enabled")
        return 2 if problems else 0

    from .emulator import EmulatorError
    from .farm import Busy, run_bot, status_bot, verify_bot
    set_up_log(args.bot)
    log = logging.getLogger("runner")
    if args.status:
        log.info("%s: only reading what the player has", bot.name)
    else:
        log.info("%s: %s%d tasks", bot.name, "only a check of " if args.verify else "", len(tasks))
    try:
        if args.status:
            return 0 if status_bot(bot, FOLDER) else 1
        if args.verify:
            now = datetime.now()
            begun = datetime.combine(now.date(), bot.daily_time or clock_time())
            found = verify_bot(bot, tasks, FOLDER, begun if begun <= now else begun - timedelta(days=1))
            log.info("Checked: %s", ", ".join(f"{name} {state}" for name, state in found.items()) or "nothing was done yet")
            return 1 if "left" in found.values() else 0
        failed = run_bot(bot, tasks, FOLDER, full=not args.only)
    except (Busy, EmulatorError, SessionError) as error:
        log.error("%s", error)
        return 2
    except KeyboardInterrupt:
        log.warning("Stopped by the user")
        return 2
    except Stopped:
        log.warning("Stopped from the portal")
        return STOPPED
    except Exception:
        log.exception("Unexpected problem")  # the portal shows this log
        return 2
    log.info("Finished: %s", f"failed: {', '.join(failed)}" if failed else "all tasks ok")
    return 1 if failed else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # a MaaFramework thread that hangs must not keep the process alive
