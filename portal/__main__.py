"""python -m portal                  open the web page on this PC, http://127.0.0.1:23400
python -m portal --set-password   choose the password (needed once)"""
import argparse
import getpass
import logging
import sys

from runner.config import ROOT
from runner.farm import Busy, Lock

from . import auth
from .app import create_app
from .programs import Keeper

FOLDER = ROOT / "records"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m portal", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--set-password", action="store_true")
    parser.add_argument("--port", type=int, default=23400)
    args = parser.parse_args()
    file = FOLDER / auth.FILE
    if args.set_password:
        password = getpass.getpass("New password (it is not shown): ")
        if len(password) < auth.MIN_LENGTH:
            print(f"Use at least {auth.MIN_LENGTH} characters", file=sys.stderr)
            return 2
        if password != getpass.getpass("Again: "):
            print("The two are not the same, nothing was changed", file=sys.stderr)
            return 2
        auth.save_password(file, password)
        print("Saved. Restart the portal if it is open. Everyone has to log in again.")
        return 0
    settings = auth.load(file)
    if not settings:
        print("Choose a password first: python -m portal --set-password", file=sys.stderr)
        return 2
    try:
        lock = Lock(FOLDER / "portal.lock", "The portal is already open")
    except Busy as error:
        print(error, file=sys.stderr)
        return 2
    import waitress
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    keeper = Keeper(ROOT, FOLDER)
    keeper.start()
    print(f"Portal: http://127.0.0.1:{args.port}", flush=True)
    try:
        # Only this PC can connect. The Cloudflare Tunnel on this PC passes on visitors who logged in to
        # Cloudflare Access, and tells in x-forwarded-proto that it was https.
        waitress.serve(create_app(ROOT, FOLDER, settings, keeper), host="127.0.0.1", port=args.port, threads=8,
                       trusted_proxy="127.0.0.1", trusted_proxy_headers={"x-forwarded-proto"})
    except OSError as error:
        print(f"Cannot use port {args.port}: {error}", file=sys.stderr)
        return 2
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
