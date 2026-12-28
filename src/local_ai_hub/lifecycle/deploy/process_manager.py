"""Background process supervisor for long-running model runtimes."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

from local_ai_hub.winproc import hidden_subprocess_kwargs

try:
    import psutil  # type: ignore
except Exception:  # pragma: no cover
    psutil = None  # type: ignore

#: 后台运行时日志大小上限（字节）；超过则在下次启动后台进程时轮转保留末尾一段。
DEFAULT_MAX_LOG_BYTES = 2 * 1024 * 1024


def _rotate_log_if_needed(path: Path, max_bytes: int = DEFAULT_MAX_LOG_BYTES) -> None:
    """Rotate an append-only runtime log when it grows past ``max_bytes``.

    The existing file is renamed to ``<name>.1`` (previous backup replaced), so
    the fresh append starts from an empty file while the most recent history is
    kept. Read-side tailers keep working against the current path; a mid-run
    rename is avoided because the child still holds the original handle.
    """

    try:
        if not path.is_file() or path.stat().st_size <= max_bytes:
            return
        backup = path.with_name(f"{path.name}.1")
        backup.unlink(missing_ok=True)
        path.replace(backup)
    except OSError:
        pass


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
            log_path = Path(log_path)
            _rotate_log_if_needed(log_path)
            log_file = open(log_path, "ab")
        kwargs: dict = {
            "cwd": str(cwd) if cwd else None,
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": log_file if log_file is not None else subprocess.DEVNULL,
            "stderr": subprocess.STDOUT,
        }
        kwargs.update(hidden_subprocess_kwargs(new_process_group=True))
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

    def stop_all(self, timeout: float = 5.0) -> list[int]:
        """Stop every background process owned by this manager.

        Only processes tracked here (started through ``start_background``) are
        signalled; external / third-party instances are untouched. Returns the
        PIDs that were stopped.
        """

        with self._lock:
            owned = list(self._procs.items())
        stopped: list[int] = []
        for key, proc in owned:
            pid = proc.pid
            try:
                if self.stop_pid(pid, timeout=timeout):
                    stopped.append(pid)
            except Exception:  # noqa: BLE001 - shutdown must not abort on one child
                pass
            with self._lock:
                if self._procs.get(key) is proc:
                    self._procs.pop(key, None)
        return stopped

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
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        timeout=10,
                        **hidden_subprocess_kwargs(),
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