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
    """Runs separate Uvicorn processes over one database, each on its own port.

    Not "uvicorn --workers": on Windows the workers share one listening socket, and a worker
    can block inside accept() and stall its requests until another connection arrives.
    Separate ports also guarantee that racing requests really reach different processes.
    """

    def __init__(self, folder: Path, processes: int = 2) -> None:
        self.folder = folder
        self.db_path = str(folder / "live.db")
        self.urls = [f"http://127.0.0.1:{_free_port()}" for _ in range(processes)]
        self.url = self.urls[0]
        self._processes: list[subprocess.Popen] = []

    def url_for(self, index: int) -> str:
        """Spread numbered requests evenly over the processes."""
        return self.urls[index % len(self.urls)]

    def __enter__(self) -> "LiveServer":
        try:
            for number, url in enumerate(self.urls):
                self._start(number, url)
        except BaseException:
            self.__exit__()
            raise
        return self

    def _start(self, number: int, url: str) -> None:
        command = [sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory"]
        command += ["--port", url.rsplit(":", 1)[1]]
        log_path = self.folder / f"server{number}.log"
        with log_path.open("w") as log:
            process = subprocess.Popen(
                command,
                cwd=ROOT,
                env={**os.environ, "NILE_DB": self.db_path},
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=os.name != "nt",
            )
        self._processes.append(process)
        deadline = time.monotonic() + STARTUP_SECONDS
        while time.monotonic() < deadline and process.poll() is None:
            if "Application startup complete" in log_path.read_text(errors="replace"):
                return
            time.sleep(0.05)
        raise RuntimeError("server did not start:\n" + log_path.read_text(errors="replace"))

    def __exit__(self, *exc: object) -> None:
        for process in self._processes:
            _kill_tree(process)
        self._processes.clear()


def _kill_tree(process: subprocess.Popen) -> None:
    """Stop a server and any child it started (a Windows venv python is a launcher)."""
    if os.name == "nt":
        command = ["taskkill", "/F", "/T", "/PID", str(process.pid)]
        subprocess.run(command, capture_output=True, check=False)
    elif process.poll() is None:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait(timeout=30)
