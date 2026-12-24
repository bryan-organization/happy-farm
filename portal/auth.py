"""One password for the user. Only its hash is saved, in records/, which never goes to git."""
import json
import os
import secrets
import threading
import time
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

FILE = "portal.json"
MIN_LENGTH = 10


def save_password(file: Path, password: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    new = file.with_suffix(".tmp")
    # A new key too, so everyone who was logged in has to log in again
    new.write_text(json.dumps({"password_hash": generate_password_hash(password),
                               "secret_key": secrets.token_hex(32)}), encoding="utf-8")
    os.replace(new, file)


def load(file: Path) -> dict | None:
    return json.loads(file.read_text(encoding="utf-8")) if file.is_file() else None


class Gate:
    """Checks the password, and makes guessing slow. Behind the tunnel every visitor has the same
    address, so wrong tries are counted for all together."""
    FREE_TRIES = 5

    def __init__(self, password_hash: str, clock=time.monotonic):
        self.hash, self.clock = password_hash, clock
        self.wrong, self.closed_until = 0, 0.0
        self.lock = threading.Lock()

    def wait(self) -> int:
        return max(0, round(self.closed_until - self.clock()))

    def check(self, password: str) -> bool:
        with self.lock:
            if self.wait():
                return False
            if check_password_hash(self.hash, password):
                self.wrong = 0
                return True
            self.wrong += 1
            if self.wrong >= self.FREE_TRIES:
                self.closed_until = self.clock() + min(900, 30 * 2 ** (self.wrong - self.FREE_TRIES))
            return False
