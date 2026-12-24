"""python -m scheduler            keep running and start each bot at its daily time
python -m scheduler --status   show what is planned and the last results"""
import argparse
import logging
import logging.handlers
import sys
from datetime import datetime

from runner.config import ROOT
from runner.farm import Busy, Lock
from runner.records import Records

from .core import Scheduler, status

FOLDER = ROOT / "records"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m scheduler", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--status", action="store_true")
    if parser.parse_args().status:
        print("\n".join(status(Records(FOLDER), datetime.now())))
        return 0
    try:
        lock = Lock(FOLDER / "scheduler.lock", "The scheduler is already running")
    except Busy as error:
        print(error, file=sys.stderr)
        return 2
    file = logging.handlers.TimedRotatingFileHandler(FOLDER / "scheduler.log", when="midnight",
                                                     backupCount=14, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S", handlers=[file, logging.StreamHandler(sys.stdout)])
    records = Records(FOLDER)
    logging.info("Scheduler started")
    for line in status(records, datetime.now()):
        logging.info(line)
    try:
        Scheduler(records).forever()  # also does what the portal asks for
        logging.info("Scheduler closed from the portal")
    except KeyboardInterrupt:
        logging.info("Scheduler stopped by the user")
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
