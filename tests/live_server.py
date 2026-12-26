"""Start and stop a real Uvicorn server for tests that need separate worker processes."""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STARTUP_SECONDS = 60


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class LiveServer:
    """Runs the service in a subprocess and stops the whole process tree afterwards."""

    def __init__(self, folder: Path, workers: int) -> None:
        self.workers = workers
        self.db_path = str(folder / "live.db")
        self.log_path = folder / "server.log"
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "LiveServer":
        command = [sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory"]
        command += ["--port", str(self.port), "--workers", str(self.workers)]
        self._log = self.log_path.open("w")
        self._process = subprocess.Popen(
            command,
            cwd=ROOT,
            env={**os.environ, "NILE_DB": self.db_path},
            stdout=self._log,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
        )
        try:
            self._wait_until_all_workers_are_up()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _wait_until_all_workers_are_up(self) -> None:
        deadline = time.monotonic() + STARTUP_SECONDS
        while time.monotonic() < deadline:
            log = self.log_path.read_text(errors="replace")
            if log.count("Application startup complete") >= self.workers:
                return
            if self._process.poll() is not None:
                break
            time.sleep(0.05)
        raise RuntimeError("server did not start:\n" + self.log_path.read_text(errors="replace"))

    def __exit__(self, *exc: object) -> None:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(self._process.pid)],
                capture_output=True,
                check=False,
            )
        else:
            os.killpg(self._process.pid, signal.SIGKILL)
        self._process.wait(timeout=30)
        self._log.close()
