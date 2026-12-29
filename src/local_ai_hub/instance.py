"""Single-instance guard for the desktop GUI.

The lock is an OS-level non-blocking lock on
``<data_dir>/local_ai_hub.instance.lock``:

- **Windows**: ``msvcrt.locking`` (``LK_NBLCK``) on the first byte of the file.
- **POSIX**: ``fcntl.flock`` with ``LOCK_EX | LOCK_NB``.

The operating system releases the lock automatically when the holder process
exits or crashes (its handle is closed), so a stale lock file on disk never
blocks a later launch permanently: reopening the same file and re-locking
succeeds as soon as the previous holder's handle is gone. Holder metadata
(``pid`` / ``started_at``) lives in a sidecar ``<data_dir>/instance.json`` so it
can be read without contending the locked byte range.

Design rules (see ``docs/reliability.md``):

- The single-instance mechanism must **never block application startup**: any
  IO failure degrades to "unlocked, proceed" instead of raising.
- The guard applies to the regular GUI only. ``--smoke-test``, ``--version``,
  ``--mcp-stdio``, ``--skill-search-run`` and a different ``--data-dir`` are
  never blocked by an existing GUI instance.
- On Windows, when the single-instance guard rejects a second launch, it first
  asks the live GUI to restore itself over a per-data-dir ``QLocalServer`` /
  ``QLocalSocket`` IPC channel (``show`` command handled on the GUI thread via
  ``MainWindow.show_main_window()``).  A Win32 window-enumeration fallback is
  only allowed for windows that are already visible or minimized; hidden tray
  windows are never revealed with bare ``ShowWindow`` calls.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import sys
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

logger = logging.getLogger(__name__)

LOCK_FILE_NAME = "local_ai_hub.instance.lock"
META_FILE_NAME = "instance.json"
IPC_NAME_PREFIX = "local_ai_hub_instance_"
IPC_SHOW_COMMAND = "show"
IPC_ACK_OK = "ok"
IPC_ACK_ERROR = "error"

# Errno values that mean "another holder owns the lock" rather than an IO
# failure. EACCES/EAGAIN/EWOULDBLOCK cover both POSIX flock and Windows
# msvcrt.locking contention reports.
_CONTENTION_ERRNOS = {11, 13, 35, 36}  # EAGAIN, EACCES, EWOULDBLOCK(mac), EAGAIN(BSD)


class SingleInstanceLock:
    """Holds the OS-level lock for one data directory.

    Attributes:
        data_dir: The data directory the lock belongs to.
        lock_file: Path of the byte-lock file.
        meta_file: Path of the sidecar metadata file.
        held: ``True`` while this process owns the OS lock.
        degraded: ``True`` when the lock could not be established because of
            an IO/environment failure; callers should proceed without
            enforcement in that case.
        owner: Parsed sidecar metadata written by the current holder, if any.
    """

    def __init__(self, data_dir: Path | str, lock_file: Path | str | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.lock_file = Path(lock_file) if lock_file is not None else self.data_dir / LOCK_FILE_NAME
        self.meta_file = self.data_dir / META_FILE_NAME
        self._fh: Any = None
        self.held = False
        self.degraded = False
        self.owner: dict[str, Any] | None = None

    # ------------------------------------------------------------------ lock

    def acquire(self) -> bool:
        """Try to acquire the lock.

        Returns:
            ``True`` when the lock is held by this process; ``False`` when it
            is held by another process or the mechanism degraded to unlocked.
            Check ``self.degraded`` to distinguish the two.
        """

        if self.held:
            return True
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.degraded = True
            return False
        try:
            # Persistent handle kept for the process lifetime; no context mgr.
            self._fh = open(self.lock_file, "a+", encoding="utf-8")  # noqa: SIM115
        except OSError:
            self.degraded = True
            return False
        try:
            self._try_os_lock()
        except OSError as exc:
            self._close_fh()
            # Contention (another holder) degrades to unlocked-but-blocked;
            # any other IO error degrades to unlocked-but-proceed.
            self.degraded = exc.errno not in _CONTENTION_ERRNOS
            return False
        self._write_owner_info()
        self.held = True
        self.owner = self._read_owner_info()
        return True

    def release(self) -> None:
        """Release the OS lock and close the file handle (best-effort).

        Only a lock actually held by this instance may remove the shared
        metadata / lock files.  A second instance that failed to acquire the
        lock used to call ``release()`` as cleanup, which deleted the live
        owner's ``instance.json``; the subsequent wake-up then had no owner pid
        and could focus an unrelated window whose title merely started with
        "Local AI Hub" (e.g. a Doubao conversation about Local AI Hub).
        """

        held = self.held
        if self._fh is not None:
            if held:
                with contextlib.suppress(OSError):
                    self._unlock_os()
            with contextlib.suppress(OSError):
                self._fh.close()
        self._fh = None
        self.held = False
        if not held:
            return
        # Never remove metadata written by a newer owner after a release race.
        info = self._read_owner_info()
        if info is None or info.get("pid") == os.getpid():
            with contextlib.suppress(OSError):
                self.meta_file.unlink(missing_ok=True)
        # Do not leave an empty 0-byte lock file behind after a clean exit.
        with contextlib.suppress(OSError):
            self.lock_file.unlink(missing_ok=True)

    # ------------------------------------------------------------- metadata

    def owner_info(self) -> dict[str, Any] | None:
        """Read and parse the sidecar metadata file.

        Returns ``None`` when the file is missing, empty or corrupt. A
        partially readable file is tolerated: whatever JSON fields parse are
        returned.
        """

        return self._read_owner_info()

    def is_locked_by_other(self) -> bool:
        """Best-effort check: does the sidecar name a different pid?

        This reads the sidecar only; a stale pid left by a crashed process may
        be reported, but the OS lock itself frees the region once the holder
        is gone. Use this for diagnostics/logging, not for enforcement.
        """

        if self.held:
            return False
        info = self.owner_info()
        if not info:
            return False
        pid = info.get("pid")
        return isinstance(pid, int) and pid != os.getpid()

    # ------------------------------------------------------------- context

    def __enter__(self) -> SingleInstanceLock:
        if not self.held and not self.acquire():
            raise RuntimeError(f"无法获取单实例锁：{self.lock_file}")
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<SingleInstanceLock {self.lock_file} held={self.held} degraded={self.degraded}>"

    # --------------------------------------------------------------- impl

    def _try_os_lock(self) -> None:
        fh = self._fh
        assert fh is not None
        fd = fh.fileno()
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_os(self) -> None:
        fh = self._fh
        assert fh is not None
        fd = fh.fileno()
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)

    def _close_fh(self) -> None:
        if self._fh is not None:
            with contextlib.suppress(OSError):
                self._fh.close()
        self._fh = None

    def _write_owner_info(self) -> None:
        info: dict[str, Any] = {
            "pid": os.getpid(),
            "started_at": datetime.now(UTC).isoformat(),
            "platform": sys.platform,
            "python": sys.version.split()[0],
        }
        created = _process_creation_time(os.getpid())
        if created is not None:
            # Used on wake-up to reject a reused PID that now belongs to an
            # unrelated process.
            info["process_started_at"] = created
        with contextlib.suppress(OSError):
            self.meta_file.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

    def _read_owner_info(self) -> dict[str, Any] | None:
        try:
            if not self.meta_file.is_file():
                return None
            text = self.meta_file.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if not text:
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        return {str(k): v for k, v in data.items()}


def instance_ipc_name(data_dir: Path | str) -> str:
    """Return a deterministic, path-safe local socket name unique to ``data_dir``."""

    try:
        normalized = os.path.normcase(os.path.abspath(str(Path(data_dir).expanduser().resolve(strict=False))))
    except OSError:
        normalized = os.path.normcase(os.path.abspath(str(data_dir)))
    digest = hashlib.sha256(normalized.encode("utf-8", errors="surrogatepass")).hexdigest()[:32]
    return f"{IPC_NAME_PREFIX}{digest}"


class SingleInstanceIPCServer:
    """Per-data-dir ``QLocalServer`` that hands ``show`` requests to the GUI thread.

    The server is created on the main Qt thread, so ``newConnection`` and
    ``readyRead`` callbacks run on that GUI thread and can safely call
    ``MainWindow.show_main_window()``.  The callback is invoked synchronously
    before the acknowledgement is written, letting the second process know the
    command was delivered (and the window restore path ran) before it exits.
    """

    def __init__(self, data_dir: Path | str, on_show: Callable[[], None]) -> None:
        self.data_dir = Path(data_dir)
        self.server_name = instance_ipc_name(self.data_dir)
        self._on_show = on_show
        self._server: Any = None

    @property
    def is_listening(self) -> bool:
        return self._server is not None

    def start(self) -> bool:
        """Start listening; returns ``False`` on any environment/Qt failure."""

        if self._server is not None:
            return True
        try:
            from PySide6.QtNetwork import QLocalServer
        except Exception:  # noqa: BLE001 - IPC is optional; startup must continue
            logger.warning("单实例 IPC 不可用：QtNetwork 导入失败", exc_info=True)
            return False
        try:
            # The caller already holds the OS single-instance lock, so any
            # existing socket with this data-dir name is stale (crashed owner).
            QLocalServer.removeServer(self.server_name)
            server = QLocalServer()
            with contextlib.suppress(Exception):
                server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
            if not server.listen(self.server_name):
                logger.warning(
                    "单实例 IPC 监听失败：%s（%s）",
                    self.server_name,
                    server.errorString(),
                )
                return False
            server.newConnection.connect(self._on_new_connection)
        except Exception:  # noqa: BLE001 - never block startup on IPC setup failure
            logger.warning("单实例 IPC 启动异常", exc_info=True)
            return False
        self._server = server
        logger.info("单实例 IPC 已监听：%s", self.server_name)
        return True

    def stop(self) -> None:
        """Close the server and remove its socket name (idempotent)."""

        server = self._server
        self._server = None
        if server is None:
            return
        with contextlib.suppress(Exception):
            server.close()
        with contextlib.suppress(Exception):
            from PySide6.QtNetwork import QLocalServer

            QLocalServer.removeServer(self.server_name)
        logger.info("单实例 IPC 已停止：%s", self.server_name)

    def _on_new_connection(self) -> None:
        server = self._server
        if server is None:
            return
        while True:
            try:
                if not server.hasPendingConnections():
                    break
                sock = server.nextPendingConnection()
            except Exception:  # noqa: BLE001 - malformed/disappearing clients are ignored
                logger.debug("单实例 IPC 获取连接失败", exc_info=True)
                break
            if sock is None:
                continue
            self._wire_client(sock)

    def _wire_client(self, sock: Any) -> None:
        state: dict[str, Any] = {"buffer": bytearray(), "handled": False}

        def _on_ready() -> None:
            if state["handled"]:
                return
            try:
                state["buffer"].extend(bytes(sock.readAll()))
            except Exception:  # noqa: BLE001 - disconnected client
                return
            buf: bytearray = state["buffer"]
            if b"\n" not in buf and len(buf) < 64:
                return
            state["handled"] = True
            command = bytes(buf).split(b"\n", 1)[0].strip().decode("utf-8", errors="replace").lower()
            ok = False
            if command == IPC_SHOW_COMMAND:
                try:
                    self._on_show()
                except Exception:  # noqa: BLE001 - a broken callback must not kill IPC
                    logger.warning("单实例 IPC show 回调失败", exc_info=True)
                else:
                    ok = True
            with contextlib.suppress(Exception):
                sock.write((IPC_ACK_OK if ok else IPC_ACK_ERROR).encode("ascii") + b"\n")
                sock.flush()
            with contextlib.suppress(Exception):
                sock.disconnectFromServer()

        with contextlib.suppress(Exception):
            sock.readyRead.connect(_on_ready)
            sock.disconnected.connect(sock.deleteLater)
        try:
            if sock.bytesAvailable() > 0:
                _on_ready()
        except Exception:  # noqa: BLE001
            pass


def _pump_qt_events() -> None:
    """Process pending Qt events when called from a Qt thread (tests/same process)."""

    try:
        from PySide6.QtCore import QCoreApplication

        app = QCoreApplication.instance()
        if app is not None:
            app.processEvents()
    except Exception:  # noqa: BLE001
        pass


def send_show_command(data_dir: Path | str, *, timeout_ms: int = 2000) -> bool:
    """Ask the live instance for ``data_dir`` to show its main window over IPC.

    Returns ``True`` only after the main process acknowledged the ``show``
    command.  Retries briefly so a second launch racing the first instance's
    startup still reaches the listener once it is up.  Safe on every platform
    and in tests; never raises.
    """

    total_ms = max(1, int(timeout_ms))
    try:
        from PySide6.QtNetwork import QLocalSocket
    except Exception:  # noqa: BLE001
        return False
    name = instance_ipc_name(data_dir)
    deadline = time.monotonic() + total_ms / 1000.0
    while True:
        sock: Any = None
        try:
            sock = QLocalSocket()
            sock.connectToServer(name)
            if sock.waitForConnected(min(250, max(25, int((deadline - time.monotonic()) * 1000)))):
                if sock.state() != QLocalSocket.LocalSocketState.ConnectedState:
                    # Same-process tests need a Qt event pump for the listener
                    # to accept the queued connection.
                    _pump_qt_events()
                if sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
                    sock.write(IPC_SHOW_COMMAND.encode("ascii") + b"\n")
                    sock.flush()
                    sock.waitForBytesWritten(300)
                    ack = bytearray()
                    while time.monotonic() < deadline:
                        if sock.bytesAvailable() > 0:
                            ack.extend(bytes(sock.readAll()))
                            if b"\n" in ack:
                                break
                        if sock.state() == QLocalSocket.LocalSocketState.UnconnectedState and ack:
                            break
                        # A second-process launch has no QCoreApplication yet;
                        # blocking waitForReadyRead works there.  When an app
                        # exists (same-process tests) pump events instead so
                        # the server's newConnection/readyRead can run.
                        from PySide6.QtCore import QCoreApplication

                        if QCoreApplication.instance() is not None:
                            _pump_qt_events()
                            time.sleep(0.01)
                        elif not sock.waitForReadyRead(
                            min(100, max(10, int((deadline - time.monotonic()) * 1000)))
                        ) and (sock.bytesAvailable() <= 0):
                            continue
                    ack_line = bytes(ack).split(b"\n", 1)[0].strip() if b"\n" in ack else b""
                    if ack_line == IPC_ACK_OK.encode("ascii"):
                        with contextlib.suppress(Exception):
                            sock.disconnectFromServer()
                        return True
                    if ack_line == IPC_ACK_ERROR.encode("ascii"):
                        # The server is alive but rejected the command/callback;
                        # retrying would only repeat a failing action.
                        return False
        except Exception:  # noqa: BLE001 - wake-up must never break startup
            logger.debug("单实例 IPC 发送异常", exc_info=True)
        finally:
            if sock is not None:
                with contextlib.suppress(Exception):
                    sock.abort()
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))


def _process_image_basename(pid: int) -> str:
    """Best-effort executable basename for ``pid`` (used only for wake safety)."""

    if sys.platform != "win32" or pid <= 0:
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            return Path(buf.value).name
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - safety probe must never break wake-up
        return ""


def _process_creation_time(pid: int) -> float | None:
    """Best-effort process creation timestamp (epoch seconds) for PID-reuse checks."""

    if pid <= 0:
        return None
    try:
        import psutil

        return float(psutil.Process(pid).create_time())
    except Exception:  # noqa: BLE001 - optional dependency / access denied
        return None


#: Executable names accepted when the sidecar is missing.  Packaged builds use
#: ``LocalAIHub.exe``; source/debug runs use python.exe/pythonw.exe.  A title
#: prefix alone is still never sufficient (Doubao.exe etc. are rejected).
_DEV_IMAGE_NAMES = frozenset({"localaihub.exe", "python.exe", "pythonw.exe"})


def _select_instance_windows(
    candidates: Iterable[tuple[int, int, str]],
    *,
    target_pid: int | None,
    image_name_fn: Callable[[int], str] = _process_image_basename,
    target_started_at: float | None = None,
    process_start_fn: Callable[[int], float | None] = _process_creation_time,
) -> tuple[list[tuple[int, int, str]], list[tuple[int, int, str]]]:
    """Pick only windows that belong to the running Local AI Hub instance.

    ``target_pid`` comes from the sidecar written by the lock owner and is the
    authoritative match, but it is cross-checked against the process creation
    time when available so a reused PID belonging to a newer unrelated process
    is rejected.  If the sidecar is unavailable we accept a window whose
    process image is ``LocalAIHub.exe`` (or python.exe/pythonw.exe for source
    runs); a title prefix alone is never sufficient (another app may have a
    conversation window titled "Local AI Hub ...").
    """

    selected: list[tuple[int, int, str]] = []
    skipped: list[tuple[int, int, str]] = []
    for hwnd, pid, title in candidates:
        if target_pid is not None:
            allowed = pid == target_pid
            if allowed and target_started_at is not None:
                actual = process_start_fn(pid)
                if actual is not None and abs(actual - target_started_at) > 2.0:
                    allowed = False
        else:
            allowed = image_name_fn(pid).lower() in _DEV_IMAGE_NAMES
        (selected if allowed else skipped).append((hwnd, pid, title))
    return selected, skipped


def _restore_window_handles(user32: Any, selected: list[tuple[int, int, str]]) -> int:
    """Restore only visible/minimized windows; never reveal hidden tray windows.

    Bare ``ShowWindowAsync`` on a Qt window hidden via ``hide()`` bypasses
    ``QWidget.show()`` and leaves the client area white on Windows.  Hidden
    windows must go through the IPC ``show`` command -> ``show_main_window()``
    path instead.  This fallback only handles a window the user can already
    see (visible) or that is minimized (iconic).
    """

    restored = 0
    for hwnd, _pid, _title in selected:
        handle = hwnd
        try:
            iconic = bool(user32.IsIconic(handle))
            visible = bool(user32.IsWindowVisible(handle))
        except Exception:  # noqa: BLE001 - missing/failing Win32 probe: skip safely
            logger.info("单实例唤醒：无法读取窗口可见状态，跳过 hwnd=%s", hwnd)
            continue
        if not visible and not iconic:
            logger.info("单实例唤醒：跳过隐藏到托盘的窗口 hwnd=%s（禁止裸 ShowWindow）", hwnd)
            continue
        try:
            user32.ShowWindowAsync(handle, 9 if iconic else 5)
            user32.BringWindowToTop(handle)
            user32.SetForegroundWindow(handle)
        except Exception:  # noqa: BLE001 - keep trying remaining windows
            logger.info("单实例唤醒：恢复窗口失败 hwnd=%s", hwnd, exc_info=True)
            continue
        restored += 1
    return restored


def wake_existing_instance(
    data_dir: Path | str,
    *,
    window_title_prefix: str = "Local AI Hub",
    ipc_timeout_ms: int = 2500,
) -> bool:
    """Ask the already-running GUI instance to show its window.

    Preferred path: per-data-dir ``QLocalSocket`` -> ``QLocalServer`` IPC whose
    ``show`` handler runs on the GUI thread and calls
    ``MainWindow.show_main_window()`` (works for a Qt window hidden in the
    tray, and during early startup before the first window is visible).

    Fallback (Windows only): enumerate matching top-level windows and only
    restore ones that are visible or minimized.  Hidden windows are never
    shown with raw Win32 calls because that bypasses Qt's show/repaint path.
    """

    if send_show_command(data_dir, timeout_ms=ipc_timeout_ms):
        logger.info("单实例唤醒：已通过 QLocalSocket IPC 请求主窗口恢复（data_dir=%s）", data_dir)
        return True
    logger.debug("单实例唤醒：IPC 未响应，尝试仅限可见/最小化窗口的 Win32 fallback")
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        owner = SingleInstanceLock(data_dir).owner_info() or {}
        owner_pid = owner.get("pid")
        target_pid = owner_pid if isinstance(owner_pid, int) and owner_pid > 0 else None
        raw_started = owner.get("process_started_at")
        target_started_at = float(raw_started) if isinstance(raw_started, (int, float)) else None

        candidates = _list_titled_windows(window_title_prefix)
        if not candidates:
            logger.info("单实例唤醒：未找到标题以 %r 开头的窗口（owner_pid=%s）", window_title_prefix, target_pid)
            return False
        selected, skipped = _select_instance_windows(
            candidates,
            target_pid=target_pid,
            target_started_at=target_started_at,
        )
        for _hwnd, pid, title in skipped:
            logger.info("单实例唤醒：忽略其他程序或 PID 已复用的同名开头窗口 pid=%s title=%r", pid, title)
        if not selected:
            logger.info(
                "单实例唤醒：没有属于 Local AI Hub 的窗口（owner_pid=%s，候选=%d）",
                target_pid,
                len(candidates),
            )
            return False

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindowAsync.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL

        restored = _restore_window_handles(user32, selected)
        if restored <= 0:
            return False
        logger.info(
            "单实例唤醒：已恢复可见/最小化窗口 %d 个（hwnd=%s pid=%s title=%r）",
            restored,
            selected[0][0],
            selected[0][1],
            selected[0][2],
        )
        return True
    except Exception:  # noqa: BLE001 - focus assist must never break startup
        logger.warning("单实例唤醒失败", exc_info=True)
        return False


def _list_titled_windows(window_title_prefix: str) -> list[tuple[int, int, str]]:
    """List top-level windows (visible or hidden) whose title has the prefix."""

    import ctypes
    from ctypes import wintypes

    user32 = cast(Any, ctypes).WinDLL("user32", use_last_error=True)
    enum_proc = cast(Any, ctypes).WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    found: list[tuple[int, int, str]] = []

    @enum_proc
    def _enum(hwnd: int, _lparam: int) -> bool:
        length = user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
        title = buf.value
        if not title.startswith(window_title_prefix):
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        found.append((int(hwnd), int(pid.value), title))
        return True

    user32.EnumWindows(ctypes.cast(_enum, ctypes.c_void_p), 0)
    return found


def acquire_single_instance(data_dir: Path | str) -> SingleInstanceLock | None:
    """Acquire the GUI single-instance lock.

    Returns:
        - A held :class:`SingleInstanceLock` on success.
        - ``None`` when another live instance already owns the lock. The
          caller must exit without starting the GUI.
        - A lock object with ``degraded=True`` when the mechanism could not be
          used (IO failure). The caller should proceed without enforcement,
          i.e. treat it like an unlocked-but-safe run.
    """

    lock = SingleInstanceLock(data_dir)
    if lock.acquire():
        return lock
    if lock.degraded:
        return lock
    # Do NOT call release() here: this instance never held the lock and must
    # not delete the live owner's instance.json / lock file.
    lock._close_fh()
    return None
