"""Opens a MuMu instance and checks that it is ready for a bot."""
import json
import logging
import subprocess
import time
from pathlib import Path

log = logging.getLogger("runner")
MUMU = Path(r"C:\Program Files\Netease\MuMuPlayerGlobal-12.0\nx_main")
SIZE = "1280x720"


class EmulatorError(Exception):
    pass


class MuMu:
    # Always MuMu's own adb: another version would restart the adb server and
    # cut off the other bots. For the same reason, never run "kill-server".
    adb_path = MUMU / "adb.exe"

    def __init__(self, index: int):
        self.index = index
        self.serial = f"127.0.0.1:{16384 + 32 * index}"

    def _run(self, *args, timeout: int = 30) -> str:
        done = subprocess.run([str(a) for a in args], capture_output=True, timeout=timeout,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        return (done.stdout or done.stderr).decode("utf-8", "replace").strip()

    def info(self) -> dict:
        text = self._run(MUMU / "MuMuManager.exe", "info", "-v", self.index)
        try:
            return json.loads(text)
        except ValueError:
            raise EmulatorError(f"Cannot read the state of MuMu {self.index}: {text[:200]}")

    def shell(self, command: str, timeout: int = 30) -> str:
        return self._run(self.adb_path, "-s", self.serial, "shell", command, timeout=timeout)

    def ensure_ready(self, timeout: int = 240) -> bool:
        """Returns True when it had to open the emulator."""
        opened = False
        info = self.info()
        if not info.get("is_process_started"):
            log.info("Opening MuMu %s", self.index)
            self._run(MUMU / "MuMuManager.exe", "control", "-v", self.index, "launch", timeout=60)
            opened = True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.info().get("is_android_started") and self._answers():
                break
            time.sleep(3)
        else:
            raise EmulatorError(f"MuMu {self.index} was not ready after {timeout} seconds")
        size = self.shell("wm size")
        if SIZE not in size and "720x1280" not in size:
            raise EmulatorError(f"MuMu {self.index} must be {SIZE}, but it reports: {size}")
        if opened:
            time.sleep(10)  # Android is up, but its home screen is still loading
        return opened

    def _answers(self) -> bool:
        try:
            self._run(self.adb_path, "connect", self.serial)
            return self.shell("getprop sys.boot_completed", timeout=10) == "1"
        except subprocess.TimeoutExpired:
            return False

    def stop_package(self, package: str) -> None:
        self.shell(f"am force-stop {package}")
