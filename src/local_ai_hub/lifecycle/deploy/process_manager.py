"""Background process supervisor for long-running model runtimes."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

try:
    import psutil  # type: ignore
except Exception:  # pragma: no cover
    psutil = None  # type: ignore

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0


class ProcessManager:
    def __init__(self) -> None:
        self._procs: dict[str, subprocess.Popen] = {}
        self._lock = threading.RLock()

    def start_background(
        self,
        key: str,
        cmd: list[str],
        *,
        cwd: str | Path | None = None,
        log_path: str | Path | None = None,
        env: dict[str, str] | None = None,
    ) -> int:
        """Start a detached-ish background process and return its PID."""

        with self._lock:
            self._procs.pop(key, None)
        log_file = None
        if log_path:
            Path(log_path).parent.mkdir(parents=True, exist_ok=True)
            log_file = open(log_path, "ab")
        kwargs: dict = {
            "cwd": str(cwd) if cwd else None,
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": log_file if log_file is not None else subprocess.DEVNULL,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(cmd, **kwargs)
        finally:
            if log_file is not None:
                log_file.close()
        with self._lock:
            self._procs[key] = proc
        # Reap asynchronously so finished children do not linger as zombies.
        threading.Thread(target=self._reap, args=(key, proc), daemon=True).start()
        return proc.pid

    def _reap(self, key: str, proc: subprocess.Popen) -> None:
        try:
            proc.wait()
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            if self._procs.get(key) is proc:
                self._procs.pop(key, None)

    def is_running(self, key: str) -> bool:
        with self._lock:
            proc = self._procs.get(key)
        return bool(proc is not None and proc.poll() is None)

    @staticmethod
    def pid_alive(pid: int | None) -> bool:
        if not pid:
            return False
        if psutil is not None:
            try:
                proc = psutil.Process(int(pid))
                return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
            except Exception:  # noqa: BLE001
                return False
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False

    def stop_key(self, key: str, timeout: float = 8.0) -> bool:
        with self._lock:
            proc = self._procs.get(key)
        if proc is None:
            return False
        return self.stop_pid(proc.pid, timeout=timeout)

    @staticmethod
    def stop_pid(pid: int | None, timeout: float = 8.0) -> bool:
        if not pid:
            return False
        stopped = False
        if psutil is not None:
            try:
                proc = psutil.Process(int(pid))
                proc.terminate()
                try:
                    proc.wait(timeout=timeout)
                except psutil.TimeoutExpired:
                    proc.kill()
                stopped = True
            except Exception:  # noqa: BLE001
                stopped = False
        if not stopped:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                        capture_output=True,
                        timeout=10,
                        creationflags=CREATE_NO_WINDOW,
                    )
                else:
                    os.kill(int(pid), 15)
                stopped = True
            except Exception:  # noqa: BLE001
                return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and ProcessManager.pid_alive(pid):
            time.sleep(0.2)
        return not ProcessManager.pid_alive(pid)