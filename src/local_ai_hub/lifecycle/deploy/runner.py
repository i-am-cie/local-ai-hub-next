"""Subprocess and HTTP helpers used by deployment adapters.

Everything is stdlib-only and defensive: commands always have timeouts,
streaming honors cancellation, HTTP probes never raise.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import queue
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from local_ai_hub.lifecycle.deploy.context import DeployCancelled, DeployError

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
HF_OFFICIAL_ENDPOINT = "https://huggingface.co"
HF_MIRROR_ENDPOINT = "https://hf-mirror.com"
_HF_HOSTS = {"huggingface.co", "www.huggingface.co", "hf-mirror.com"}


def hf_endpoint_from_settings(settings: dict[str, Any] | None) -> str:
    """Return the configured Hugging Face endpoint, falling back to official."""

    raw = str(((settings or {}).get("deploy") or {}).get("hf_endpoint") or "").strip().rstrip("/")
    if raw == HF_MIRROR_ENDPOINT:
        return HF_MIRROR_ENDPOINT
    return HF_OFFICIAL_ENDPOINT


def hf_endpoint_candidates(preferred: str) -> list[str]:
    """Preferred endpoint first, then the alternative for automatic fallback."""

    primary = HF_MIRROR_ENDPOINT if str(preferred or "").strip().rstrip("/") == HF_MIRROR_ENDPOINT else HF_OFFICIAL_ENDPOINT
    other = HF_OFFICIAL_ENDPOINT if primary == HF_MIRROR_ENDPOINT else HF_MIRROR_ENDPOINT
    return [primary, other]


def rewrite_hf_url(url: str, endpoint: str) -> str:
    """Rewrite a huggingface.co / hf-mirror.com URL to ``endpoint`` preserving the path/query."""

    parsed = urllib.parse.urlsplit(str(url or ""))
    if (parsed.hostname or "").lower() not in _HF_HOSTS:
        return str(url or "")
    host = urllib.parse.urlsplit(endpoint).netloc or "huggingface.co"
    return urllib.parse.urlunsplit((parsed.scheme or "https", host, parsed.path, parsed.query, parsed.fragment))


def hf_url_candidates(url: str, preferred: str) -> list[str]:
    """Download URL variants for a Hugging Face URL: preferred source then fallback source."""

    variants: list[str] = []
    for endpoint in hf_endpoint_candidates(preferred):
        candidate = rewrite_hf_url(url, endpoint)
        if candidate and candidate not in variants:
            variants.append(candidate)
    return variants or [str(url or "")]


def _terminate_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Best-effort kill of a process and its descendants (installers spawn helpers)."""

    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(int(proc.pid)), "/T", "/F"],
                capture_output=True,
                timeout=10,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception:  # noqa: BLE001 - fall back to direct kill
            pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:  # noqa: BLE001
        pass


class CommandRunner:
    """Runs commands with optional live output streaming."""

    def run(
        self,
        cmd: list[str],
        cwd: str | Path | None = None,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
        on_chunk: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, str, str]:
        """Run ``cmd`` to completion. Returns (returncode, stdout, stderr).

        When ``on_chunk`` is provided, stdout and stderr are merged and streamed
        chunk by chunk; otherwise they are captured separately.
        """

        if on_chunk is None:
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(cwd) if cwd else None,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    creationflags=CREATE_NO_WINDOW,
                )
                return proc.returncode, proc.stdout or "", proc.stderr or ""
            except FileNotFoundError as exc:
                return 127, "", str(exc)
            except subprocess.TimeoutExpired:
                return 124, "", f"command timed out after {timeout}s"

        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )
        started = time.monotonic()
        chunks: list[str] = []
        assert proc.stdout is not None
        lines: queue.Queue[Any] = queue.Queue()

        def _pump() -> None:
            try:
                while True:
                    data = proc.stdout.read(512)
                    if not data:
                        break
                    lines.put(data)
            except Exception as exc:  # noqa: BLE001 - surface via queue
                lines.put(exc)
            finally:
                lines.put(None)

        reader = threading.Thread(target=_pump, name="runner-stdout", daemon=True)
        reader.start()
        timed_out = False
        finished = False
        try:
            while not finished:
                if cancel_event is not None and cancel_event.is_set():
                    _terminate_process_tree(proc)
                    raise DeployCancelled("部署已被用户取消")
                if timeout is not None and time.monotonic() - started > timeout:
                    _terminate_process_tree(proc)
                    timed_out = True
                    break
                try:
                    item = lines.get(timeout=0.05)
                except queue.Empty:
                    continue
                if item is None:
                    finished = True
                    break
                if isinstance(item, BaseException):
                    break
                text = item.decode("utf-8", errors="replace") if isinstance(item, bytes) else str(item)
                chunks.append(text)
                try:
                    on_chunk(text)
                except Exception:  # noqa: BLE001 - callbacks must not break the run
                    pass
            if timed_out:
                return 124, "".join(chunks), f"command timed out after {timeout}s"
            rc = proc.wait()
        finally:
            try:
                proc.stdout.close()
            except Exception:  # noqa: BLE001
                pass
            reader.join(timeout=1.0)
        output = "".join(chunks)
        return rc, output, ""


# --------------------------------------------------------------------- HTTP
def http_request(
    url: str,
    method: str = "GET",
    json_body: Any = None,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    data = None
    hdrs = {"User-Agent": "LocalAIHub/0.1"}
    if headers:
        hdrs.update(headers)
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:  # noqa: BLE001
            body = b""
        return exc.code, body


def http_json(url: str, method: str = "GET", json_body: Any = None, timeout: float = 10.0) -> Any:
    status, body = http_request(url, method=method, json_body=json_body, timeout=timeout)
    if status >= 400:
        raise DeployError(f"HTTP {status} from {url}: {body[:200]!r}")
    try:
        return json.loads(body.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise DeployError(f"Invalid JSON from {url}: {body[:200]!r}") from exc


def http_ok(url: str, timeout: float = 2.0) -> bool:
    try:
        status, _ = http_request(url, timeout=timeout)
        return 200 <= status < 300
    except Exception:  # noqa: BLE001
        return False


def wait_until(predicate: Callable[[], bool], timeout: float = 30.0, interval: float = 0.5, cancel_event: threading.Event | None = None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            raise DeployCancelled("部署已被用户取消")
        try:
            if predicate():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(interval)
    return False


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def find_free_port(start: int = 8188, host: str = "127.0.0.1", limit: int = 50) -> int:
    for port in range(start, start + limit):
        if not port_in_use(port, host):
            return port
    raise DeployError(f"无法在 {start}-{start + limit} 范围内找到空闲端口")


def file_sha256(path: Path | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _download_once(
    url: str,
    destination: Path,
    part: Path,
    *,
    on_progress: Callable[[int, str], None] | None,
    cancel_event: threading.Event | None,
    timeout: float,
    chunk_size: int,
    resume: bool,
) -> Path:
    existing = part.stat().st_size if (resume and part.exists()) else 0
    headers = {"User-Agent": "LocalAIHub/0.2"}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
    req = urllib.request.Request(url, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and part.exists():  # already complete
            part.replace(destination)
            if on_progress:
                on_progress(100, destination.name)
            return destination
        raise DeployError(f"下载失败（HTTP {exc.code}）：{url}") from exc
    except Exception as exc:  # noqa: BLE001
        raise DeployError(f"下载失败：{url}（{exc}）") from exc

    with resp:
        status = getattr(resp, "status", 200)
        total_header = resp.headers.get("Content-Length")
        total = int(total_header) + existing if total_header and total_header.isdigit() else None
        if status != 206 and existing > 0:
            existing = 0  # server ignored Range; restart from scratch
        mode = "ab" if existing > 0 else "wb"
        downloaded = existing
        last_report = -1
        with open(part, mode) as fh:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise DeployCancelled("下载已取消")
                try:
                    block = resp.read(chunk_size)
                except Exception as exc:  # noqa: BLE001
                    raise DeployError(f"下载中断：{exc}（已保留断点，可重试续传）") from exc
                if not block:
                    break
                fh.write(block)
                downloaded += len(block)
                if total:
                    pct = min(99, int(downloaded * 100 / total))
                    if pct != last_report and (pct % 2 == 0 or pct == 99):
                        last_report = pct
                        if on_progress:
                            on_progress(pct, f"{destination.name} {downloaded / 1024**2:.0f}/{total / 1024**2:.0f} MB")
    if total and downloaded < total and total > 0:
        raise DeployError(f"下载不完整：{destination.name} 仅得到 {downloaded}/{total} 字节")
    return part


def streaming_download(
    url: str,
    destination: Path,
    *,
    on_progress: Callable[[int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    timeout: float = 60.0,
    log: Callable[[str], None] | None = None,
    chunk_size: int = 1024 * 512,
    resume: bool = True,
    expected_sha256: str | None = None,
    max_retries: int = 3,
    retry_delay: float = 0.0,
) -> Path:
    """Download into a ``.part`` temp file with resume, retry and hash checks.

    The final file only appears after the download completes and (when provided)
    its SHA-256 matches ``expected_sha256``. Existing ``.part`` data is kept on
    pause/cancel/failure so a later resume continues from the breakpoint.
    """

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_suffix(destination.suffix + ".part")
    attempts = max(1, int(max_retries))
    expected = (expected_sha256 or "").strip().lower() or None
    last_error = "未知错误"
    for attempt in range(1, attempts + 1):
        try:
            _download_once(
                url,
                destination,
                part,
                on_progress=on_progress,
                cancel_event=cancel_event,
                timeout=timeout,
                chunk_size=chunk_size,
                resume=resume,
            )
            if expected:
                actual = file_sha256(part)
                if actual != expected:
                    with contextlib.suppress(OSError):
                        part.unlink()
                    raise DeployError(
                        f"SHA-256 校验失败：{destination.name}（期望 {expected[:12]}…，实际 {actual[:12]}…），已删除损坏临时文件"
                    )
            part.replace(destination)
            if log:
                log(f"下载完成：{destination.name}（{destination.stat().st_size / 1024**2:.1f} MB）")
            if on_progress:
                on_progress(100, destination.name)
            return destination
        except DeployCancelled:
            raise
        except DeployError as exc:
            last_error = str(exc)
            if attempt >= attempts:
                break
            if log:
                log(f"下载失败（第 {attempt}/{attempts} 次）：{last_error}；准备重试…")
            if retry_delay > 0:
                time.sleep(retry_delay)
    raise DeployError(f"{last_error}（已尝试 {attempts} 次）")


def run_command_checked(
    runner: CommandRunner,
    cmd: list[str],
    *,
    cwd: str | Path | None = None,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
    on_chunk: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    error_prefix: str = "命令执行失败",
    log: Callable[[str], None] | None = None,
) -> str:
    if log is not None:
        log("$ " + " ".join(str(c) for c in cmd[:8]) + (" …" if len(cmd) > 8 else ""))
    rc, out, err = runner.run(cmd, cwd=cwd, timeout=timeout, env=env, on_chunk=on_chunk, cancel_event=cancel_event)
    if rc != 0:
        tail = (out or err or "").strip().splitlines()[-3:]
        raise DeployError(f"{error_prefix}（退出码 {rc}）：{' | '.join(tail)[:400]}")
    return out