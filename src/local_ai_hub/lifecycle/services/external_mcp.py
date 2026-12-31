"""External (upstream) MCP server bridge.

Local AI Hub already exposes its own tools *downstream* to MCP clients.  This
module adds the opposite direction: register upstream MCP servers such as
``blender-mcp`` (Streamable HTTP on ``127.0.0.1:8765/mcp``, legacy HTTP+SSE, or
stdio ``python -m blender_mcp``), probe their tool list and re-expose every tool
as a platform tool named ``ext__<server>__<tool>`` so the natural-language
assistant (local text model) can drive Blender and other MCP applications:

    local text model -> assistant -> ext__blender__get_scene_info -> blender-mcp -> Blender

Everything is standard-library only so the single-file EXE stays self-contained.
"""

from __future__ import annotations

import copy
import http.client
import ipaddress
import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from local_ai_hub.config import APP_VERSION
from local_ai_hub.fsutil import atomic_write_json, mask_env
from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.winproc import hidden_subprocess_kwargs

PROTOCOL_VERSION = "2025-03-26"
CLIENT_INFO = {"name": "local-ai-hub", "version": APP_VERSION}
TRANSPORTS = ("http", "sse", "stdio", "auto")
TOOL_PREFIX = "ext__"
DEFAULT_TIMEOUT = 12.0
CALL_TIMEOUT = 180.0
MAX_TEXT_CHARS = 8000
BLENDER_HTTP_PORT = 8765
BLENDER_SOCKET_PORT = 9876
#: Generic relative layouts only; machine-specific absolute paths are supplied
#: through ``LAH_BLENDER_MCP_DIR`` / ``BLENDER_MCP_DIR`` / ``LAH_TOOLS_ROOT``.
BLENDER_MCP_DIRS: tuple[str, ...] = ()
#: Bounded relative layouts scanned under the home directory and every fixed
#: drive.  Depth and candidate count are fixed; there is no recursion, no
#: symlink-loop walking and no script / command execution.
_BLENDER_MCP_RELATIVE_LAYOUTS: tuple[Path, ...] = (
    Path("AItools") / "mcp" / "blender-mcp",
    Path("AItools") / "blender-mcp",
    Path("mcp") / "blender-mcp",
    Path("tools") / "mcp" / "blender-mcp",
)

#: Windows GetDriveTypeW return codes; only ``DRIVE_FIXED`` counts as a local
#: fixed drive. Removable / network / CD-ROM / RAM disks are excluded from the
#: bounded cross-drive scan.
_DRIVE_UNKNOWN = 0
_DRIVE_NO_ROOT_DIR = 1
_DRIVE_REMOVABLE = 2
_DRIVE_FIXED = 3
_DRIVE_REMOTE = 4
_DRIVE_CDROM = 5
_DRIVE_RAMDISK = 6


def _drive_type_w(root: str) -> int:
    """Return the Windows ``GetDriveTypeW`` code for ``root``; 0 on any failure.

    Kept as a module-level function so tests can monkeypatch the drive type
    without touching ctypes. Non-Windows callers never reach this helper.
    """

    try:
        import ctypes

        return int(ctypes.windll.kernel32.GetDriveTypeW(root))
    except Exception:  # noqa: BLE001 - drive introspection must never break discovery
        return _DRIVE_UNKNOWN


def _logical_drive_roots() -> tuple[str, ...]:
    """Enumerate Windows logical drive roots without ``os.listdrives`` (3.12+).

    Used only on Windows when ``os.listdrives`` is unavailable (e.g. Python
    3.11). Uses the bounded ``GetLogicalDrives`` bitmask (bit 0 = A:) so every
    drive letter is returned, falling back to the 26 root drive letters if the
    Win32 call fails; callers still filter every entry with
    ``GetDriveTypeW == DRIVE_FIXED`` before touching it.
    """

    try:
        import ctypes

        mask = int(ctypes.windll.kernel32.GetLogicalDrives())
    except Exception:  # noqa: BLE001 - fallback must never break discovery
        mask = 0
    if mask > 0:
        entries = tuple(f"{chr(ord('A') + index)}:\\" for index in range(26) if mask & (1 << index))
        if entries:
            return entries
    return tuple(f"{letter}:\\" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ")


UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_MAX_ARGS = 64
_MAX_ARG_LEN = 1024
_MAX_ENV_VAL_LEN = 4096
_MAX_COMMAND_LEN = 512
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


class ExternalMcpError(DeployError):
    """User-facing external MCP failure."""


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _slug(value: str) -> str:
    cleaned = UNSAFE_NAME_CHARS.sub("_", str(value or "").strip()).strip("_")
    cleaned = re.sub(r"_+", "_", cleaned)
    return cleaned.lower()[:32]


def qualified_tool_name(server_id: str, tool_name: str) -> str:
    """Platform tool name for an external MCP tool, e.g. ``ext__blender__get_scene_info``."""

    return f"{TOOL_PREFIX}{_slug(server_id)}__{_slug(tool_name)}"


def parse_qualified_tool_name(qualified: str) -> tuple[str, str]:
    """Split ``ext__<server>__<tool>`` back into (server_id, tool_name)."""

    text = str(qualified or "")
    if not text.startswith(TOOL_PREFIX):
        raise ExternalMcpError(f"不是外部 MCP 工具名：{qualified}")
    rest = text[len(TOOL_PREFIX) :]
    if "__" not in rest:
        raise ExternalMcpError(f"外部 MCP 工具名格式错误：{qualified}")
    server_id, tool = rest.split("__", 1)
    if not server_id or not tool:
        raise ExternalMcpError(f"外部 MCP 工具名格式错误：{qualified}")
    return server_id, tool


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _unwrap_rpc(message: Any, method: str) -> Any:
    if not isinstance(message, dict):
        raise ExternalMcpError(f"{method}：未收到 JSON-RPC 响应")
    error = message.get("error")
    if error:
        if isinstance(error, dict):
            raise ExternalMcpError(str(error.get("message") or error))
        raise ExternalMcpError(str(error))
    if "result" not in message:
        raise ExternalMcpError(f"{method}：响应缺少 result")
    return message["result"]


def _parse_sse_json(text: str, want_id: Any = None) -> dict[str, Any] | None:
    """Extract the JSON-RPC message from a ``text/event-stream`` POST response body."""

    events: list[str] = []
    data_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if line == "":
            if data_lines:
                events.append("\n".join(data_lines))
                data_lines = []
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if data_lines:
        events.append("\n".join(data_lines))
    fallback: dict[str, Any] | None = None
    for chunk in events:
        try:
            msg = json.loads(chunk)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        if want_id is not None and msg.get("id") == want_id:
            return msg
        if "result" in msg or "error" in msg:
            fallback = msg
    return fallback


def _forbidden_ip(ip: ipaddress._BaseAddress) -> bool:
    """True for link-local / unspecified / multicast / reserved / broadcast addresses."""

    if isinstance(ip, ipaddress.IPv4Address) and ip == ipaddress.IPv4Address("255.255.255.255"):
        return True
    mapped = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
    target = mapped if mapped is not None else ip
    return bool(
        target.is_link_local or target.is_unspecified or target.is_multicast or target.is_reserved
    )


def _assert_allowed_mcp_host(url: str) -> None:
    """Reject non-http(s) URLs, embedded credentials, and forbidden private/metadata targets.

    Loopback and RFC1918 LAN addresses are intentionally allowed: this feature
    connects to local / LAN MCP servers such as blender-mcp.
    """

    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        raise ExternalMcpError(f"无效的服务地址：{url!r}（需要以 http:// 或 https:// 开头）") from None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ExternalMcpError(f"无效的服务地址：{url!r}（需要以 http:// 或 https:// 开头）")
    if parsed.username or parsed.password:
        raise ExternalMcpError("服务地址不应包含用户名或密码")
    host = parsed.hostname
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if _forbidden_ip(ip):
            raise ExternalMcpError(f"服务地址指向受禁止的内网/保留地址：{host}")
        return
    # DNS names: best-effort resolution; a forbidden resolved address is blocked,
    # but a DNS failure must not block the save (the connection will fail later).
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, OSError):
        return
    for _family, _type, _proto, _canon, sockaddr in infos:
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            continue
        if _forbidden_ip(resolved):
            raise ExternalMcpError(f"服务地址解析到受禁止的内网/保留地址：{host}")


def _split_http_url(url: str) -> tuple[str, str, int, str]:
    _assert_allowed_mcp_host(url)
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), path


def _http_connection(scheme: str, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
    cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    return cls(host, port, timeout=timeout)


class _HttpSession:
    """MCP Streamable HTTP session (JSON or SSE reply to a POST)."""

    def __init__(self, url: str, *, timeout: float = DEFAULT_TIMEOUT, headers: dict[str, str] | None = None):
        self.url = url
        self.scheme, self.host, self.port, self.path = _split_http_url(url)
        self.timeout = timeout
        self.extra_headers = {str(k): str(v) for k, v in (headers or {}).items()}
        self.session_id: str | None = None
        self.protocol_version: str | None = None
        self.server_info: dict[str, Any] = {}
        self.instructions = ""
        self._next_id = 0

    def _post(self, payload: dict[str, Any], *, expect_reply: bool) -> Any:
        conn: http.client.HTTPConnection | None = None
        try:
            conn = _http_connection(self.scheme, self.host, self.port, self.timeout)
            hdrs = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "User-Agent": f"LocalAIHub/{APP_VERSION}",
                **self.extra_headers,
            }
            if self.session_id:
                hdrs["Mcp-Session-Id"] = self.session_id
            if self.protocol_version:
                hdrs["MCP-Protocol-Version"] = self.protocol_version
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            conn.request("POST", self.path, body=body, headers=hdrs)
            resp = conn.getresponse()
            sid = resp.getheader("Mcp-Session-Id") or resp.getheader("mcp-session-id")
            if sid:
                self.session_id = sid
            status = resp.status
            ctype = (resp.getheader("Content-Type") or "").lower()
            raw = resp.read()
        except ExternalMcpError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ExternalMcpError(f"无法连接 {self.url}：{exc}") from exc
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
        text = raw.decode("utf-8", errors="replace")
        if status in (401, 403):
            raise ExternalMcpError(f"{self.url} 拒绝访问（HTTP {status}）")
        if status >= 400:
            raise ExternalMcpError(f"HTTP {status}（{self.url}）：{text[:200]}")
        if not expect_reply or status == 202 or not text.strip():
            return None
        if "text/event-stream" in ctype:
            message = _parse_sse_json(text, payload.get("id"))
            if message is None:
                raise ExternalMcpError("SSE 响应中没有匹配的 JSON-RPC 消息")
            return message
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ExternalMcpError(f"返回内容不是合法 JSON：{text[:160]!r}") from exc

    def _rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        if timeout is not None:
            self.timeout = timeout
        self._next_id += 1
        rid = self._next_id
        msg = self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}, expect_reply=True)
        return _unwrap_rpc(msg, method)

    def initialize(self) -> dict[str, Any]:
        self._next_id += 1
        rid = self._next_id
        msg = self._post(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "initialize",
                "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
            },
            expect_reply=True,
        )
        result = _unwrap_rpc(msg, "initialize")
        if not isinstance(result, dict):
            raise ExternalMcpError("initialize 返回格式异常")
        self.protocol_version = str(result.get("protocolVersion") or PROTOCOL_VERSION)
        self.server_info = result.get("serverInfo") or {}
        self.instructions = str(result.get("instructions") or "")
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)
        return result

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(20):
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            result = self._rpc("tools/list", params)
            if not isinstance(result, dict):
                break
            tools.extend(t for t in result.get("tools") or [] if isinstance(t, dict))
            next_cursor = result.get("nextCursor")
            if not next_cursor or not isinstance(next_cursor, str):
                break
            cursor = next_cursor
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        return self._rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)

    def close(self) -> None:
        return None


class _SseSession:
    """Legacy MCP HTTP+SSE transport: ``GET /sse`` for events, POST to the announced endpoint."""

    def __init__(self, url: str, *, timeout: float = DEFAULT_TIMEOUT, headers: dict[str, str] | None = None):
        self.url = url
        self.scheme, self.host, self.port, self.path = _split_http_url(url)
        self.timeout = timeout
        self.extra_headers = {str(k): str(v) for k, v in (headers or {}).items()}
        self.protocol_version: str | None = None
        self.server_info: dict[str, Any] = {}
        self.instructions = ""
        self._sock: socket.socket | None = None
        self._initial = b""
        self._messages: queue.Queue[dict[str, Any]] = queue.Queue()
        self._endpoint: str | None = None
        self._ready = threading.Event()
        self._error: str | None = None
        self._closed = False
        self._next_id = 0

    def _open(self) -> None:
        """Open the SSE event stream with a raw socket (we own the line framing).

        ``http.client.HTTPResponse`` is deliberately avoided here: its buffered reader becomes
        unusable after a socket timeout ("cannot read from timed out object"), which breaks idle
        SSE streams.  A short recv timeout lets the reader poll ``_closed`` and exit promptly.
        """

        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except Exception as exc:  # noqa: BLE001
            raise ExternalMcpError(f"无法连接 SSE 端点 {self.url}：{exc}") from exc
        try:
            if self.scheme == "https":
                import ssl

                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.host)
            head_lines = [
                f"GET {self.path} HTTP/1.1",
                f"Host: {self.host}:{self.port}",
                "Accept: text/event-stream",
                "Cache-Control: no-cache",
                "Connection: close",
                f"User-Agent: LocalAIHub/{APP_VERSION}",
                *[f"{k}: {v}" for k, v in self.extra_headers.items()],
            ]
            sock.settimeout(self.timeout)
            sock.sendall(("\r\n".join(head_lines) + "\r\n\r\n").encode("utf-8"))
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ExternalMcpError(f"SSE 端点 {self.url} 在返回响应头之前关闭了连接")
                buf += chunk
                if len(buf) > 65536:
                    raise ExternalMcpError(f"SSE 端点 {self.url} 响应头异常（过大）")
        except ExternalMcpError:
            try:
                sock.close()
            except OSError:
                pass
            raise
        except Exception as exc:  # noqa: BLE001
            try:
                sock.close()
            except OSError:
                pass
            raise ExternalMcpError(f"无法连接 SSE 端点 {self.url}：{exc}") from exc

        head, _, rest = buf.partition(b"\r\n\r\n")
        header_lines = head.decode("latin-1", errors="replace").split("\r\n")
        status_line = header_lines[0] if header_lines else ""
        parts = status_line.split(" ", 2)
        status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        headers: dict[str, str] = {}
        for line in header_lines[1:]:
            if ":" in line:
                key, value = line.split(":", 1)
                headers[key.strip().lower()] = value.strip()
        ctype = headers.get("content-type", "").lower()
        if status >= 400:
            sock.close()
            raise ExternalMcpError(f"HTTP {status}（SSE 端点 {self.url}）")
        if "text/event-stream" not in ctype:
            sock.close()
            raise ExternalMcpError(f"{self.url} 不是 SSE 事件流（Content-Type: {ctype or '未知'}）")
        self._initial = rest
        try:
            sock.settimeout(0.2)
        except OSError:
            pass
        self._sock = sock
        threading.Thread(target=self._reader, daemon=True, name="lah-sse-reader").start()
        self._ready.wait(self.timeout)
        if self._error:
            raise ExternalMcpError(self._error)
        if not self._endpoint:
            raise ExternalMcpError(f"SSE 服务未返回 endpoint 事件（{self.url}）")

    def _reader(self) -> None:
        event = ""
        data_lines: list[str] = []
        sock = self._sock
        pending = self._initial
        consumed = 0
        try:
            while not self._closed and sock is not None:
                if consumed >= len(pending):
                    pending = b""
                    consumed = 0
                    try:
                        pending = sock.recv(4096)
                    except TimeoutError:
                        continue  # idle stream: poll again so close() is noticed quickly
                    except OSError as exc:
                        if self._closed:
                            break
                        self._error = self._error or f"SSE 流读取失败：{exc}"
                        break
                    if not pending:
                        break
                nl = pending.find(b"\n", consumed)
                if nl < 0:
                    try:
                        more = sock.recv(4096)
                    except TimeoutError:
                        continue
                    except OSError as exc:
                        if self._closed:
                            break
                        self._error = self._error or f"SSE 流读取失败：{exc}"
                        break
                    if not more:
                        break
                    pending += more
                    continue
                raw = pending[consumed:nl]
                consumed = nl + 1
                line = raw.decode("utf-8", errors="replace").rstrip("\r")
                if line == "":
                    if data_lines:
                        self._dispatch(event or "message", "\n".join(data_lines))
                    event = ""
                    data_lines = []
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
        except Exception as exc:  # noqa: BLE001
            if not self._closed:
                self._error = self._error or f"SSE 流读取失败：{exc}"
        finally:
            self._ready.set()
            if not self._closed:
                self._messages.put({"__eof__": True})

    def _dispatch(self, event: str, data: str) -> None:
        if event == "endpoint":
            self._endpoint = urllib.parse.urljoin(self.url, data.strip())
            self._ready.set()
            return
        try:
            msg = json.loads(data)
        except json.JSONDecodeError:
            return
        if isinstance(msg, dict):
            self._messages.put(msg)

    def _post_message(self, payload: dict[str, Any]) -> None:
        if not self._endpoint:
            raise ExternalMcpError("SSE 会话尚未建立")
        scheme, host, port, path = _split_http_url(self._endpoint)
        conn: http.client.HTTPConnection | None = None
        try:
            conn = _http_connection(scheme, host, port, self.timeout)
            hdrs = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": f"LocalAIHub/{APP_VERSION}",
                **self.extra_headers,
            }
            conn.request("POST", path, body=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=hdrs)
            resp = conn.getresponse()
            status = resp.status
            text = resp.read().decode("utf-8", errors="replace")
        except ExternalMcpError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ExternalMcpError(f"无法向 SSE 消息端点提交请求：{exc}") from exc
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
        if status >= 400:
            raise ExternalMcpError(f"HTTP {status}（SSE 消息端点）：{text[:200]}")
        if text.strip().startswith("{"):
            try:
                direct = json.loads(text)
            except json.JSONDecodeError:
                direct = None
            if isinstance(direct, dict) and ("result" in direct or "error" in direct):
                self._messages.put(direct)

    def _wait_response(self, rid: int, timeout: float) -> dict[str, Any]:
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise ExternalMcpError(f"等待 SSE 响应超时（{self.url}）")
            try:
                msg = self._messages.get(timeout=min(remaining, 0.5))
            except queue.Empty:
                continue
            if msg.get("__eof__"):
                raise ExternalMcpError(self._error or "SSE 连接已关闭")
            if msg.get("id") == rid:
                return msg

    def _rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        wait = self.timeout if timeout is None else timeout
        self._next_id += 1
        rid = self._next_id
        self._post_message({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        return _unwrap_rpc(self._wait_response(rid, wait), method)

    def initialize(self) -> dict[str, Any]:
        if self._sock is None:
            self._open()
        self._next_id += 1
        rid = self._next_id
        self._post_message(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "initialize",
                "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
            }
        )
        result = _unwrap_rpc(self._wait_response(rid, self.timeout), "initialize")
        if not isinstance(result, dict):
            raise ExternalMcpError("initialize 返回格式异常")
        self.protocol_version = str(result.get("protocolVersion") or PROTOCOL_VERSION)
        self.server_info = result.get("serverInfo") or {}
        self.instructions = str(result.get("instructions") or "")
        self._post_message({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        return result

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(20):
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            result = self._rpc("tools/list", params)
            if not isinstance(result, dict):
                break
            tools.extend(t for t in result.get("tools") or [] if isinstance(t, dict))
            next_cursor = result.get("nextCursor")
            if not next_cursor or not isinstance(next_cursor, str):
                break
            cursor = next_cursor
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        return self._rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)

    def close(self) -> None:
        self._closed = True
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass


class _StdioSession:
    """MCP stdio transport: spawn a subprocess and talk newline-delimited JSON-RPC."""

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        self.command = str(command or "").strip()
        self.args = [str(a) for a in (args or [])]
        self.env = {str(k): str(v) for k, v in (env or {}).items()}
        self.cwd = cwd or None
        self.timeout = timeout
        self.protocol_version: str | None = None
        self.server_info: dict[str, Any] = {}
        self.instructions = ""
        self._proc: subprocess.Popen[bytes] | None = None
        self._messages: queue.Queue[dict[str, Any]] = queue.Queue()
        self._stderr_tail = ""
        self._next_id = 0

    def _start(self) -> None:
        if not self.command:
            raise ExternalMcpError("stdio MCP 服务器缺少启动命令（command）")
        full_env = dict(os.environ)
        full_env.update(self.env)
        full_env.setdefault("PYTHONIOENCODING", "utf-8")
        full_env.setdefault("PYTHONUTF8", "1")
        try:
            self._proc = subprocess.Popen(
                [self.command, *self.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.cwd,
                env=full_env,
                **hidden_subprocess_kwargs(),
            )
        except Exception as exc:  # noqa: BLE001
            raise ExternalMcpError(f"无法启动 stdio MCP 服务器 {self.command}：{exc}") from exc
        threading.Thread(target=self._read_stdout, daemon=True, name="lah-mcp-stdout").start()
        threading.Thread(target=self._read_stderr, daemon=True, name="lah-mcp-stderr").start()

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict):
                    self._messages.put(msg)
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._messages.put({"__eof__": True})

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for raw in iter(proc.stderr.readline, b""):
                text = raw.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr_tail = (self._stderr_tail + "\n" + text)[-1500:]
        except Exception:  # noqa: BLE001
            pass

    def _send(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise ExternalMcpError("stdio MCP 服务器未启动")
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            proc.stdin.write(data)
            proc.stdin.flush()
        except Exception as exc:  # noqa: BLE001
            raise ExternalMcpError(f"写入 stdio MCP 服务器失败：{exc}") from exc

    def _wait_response(self, rid: int, timeout: float) -> dict[str, Any]:
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise ExternalMcpError(f"等待 stdio MCP 响应超时（{self.command}）")
            try:
                msg = self._messages.get(timeout=min(remaining, 0.5))
            except queue.Empty:
                continue
            if msg.get("__eof__"):
                tail = self._stderr_tail.strip()
                raise ExternalMcpError("stdio MCP 进程已退出" + (f"：{tail[-300:]}" if tail else ""))
            if msg.get("id") == rid:
                return msg

    def _rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        wait = self.timeout if timeout is None else timeout
        self._next_id += 1
        rid = self._next_id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        return _unwrap_rpc(self._wait_response(rid, wait), method)

    def initialize(self) -> dict[str, Any]:
        if self._proc is None:
            self._start()
        self._next_id += 1
        rid = self._next_id
        self._send(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "initialize",
                "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
            }
        )
        result = _unwrap_rpc(self._wait_response(rid, self.timeout), "initialize")
        if not isinstance(result, dict):
            raise ExternalMcpError("initialize 返回格式异常")
        self.protocol_version = str(result.get("protocolVersion") or PROTOCOL_VERSION)
        self.server_info = result.get("serverInfo") or {}
        self.instructions = str(result.get("instructions") or "")
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        return result

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(20):
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            result = self._rpc("tools/list", params)
            if not isinstance(result, dict):
                break
            tools.extend(t for t in result.get("tools") or [] if isinstance(t, dict))
            next_cursor = result.get("nextCursor")
            if not next_cursor or not isinstance(next_cursor, str):
                break
            cursor = next_cursor
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        return self._rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=1.5)
            return
        except Exception:  # noqa: BLE001
            pass
        for action in (proc.terminate, proc.kill):
            try:
                action()
                proc.wait(timeout=1.5)
                return
            except Exception:  # noqa: BLE001
                continue


def open_session(config: dict[str, Any], *, timeout: float = DEFAULT_TIMEOUT, headers: dict[str, str] | None = None) -> Any:
    """Create a transport session (not yet initialized) for one connection config."""

    transport = str(config.get("transport") or "http").strip().lower()
    if transport == "http":
        return _HttpSession(str(config.get("url") or ""), timeout=timeout, headers=headers)
    if transport == "sse":
        return _SseSession(str(config.get("url") or ""), timeout=timeout, headers=headers)
    if transport == "stdio":
        return _StdioSession(
            str(config.get("command") or ""),
            list(config.get("args") or []),
            env=dict(config.get("env") or {}),
            cwd=str(config.get("cwd") or "") or None,
            timeout=timeout,
        )
    raise ExternalMcpError(f"不支持的传输方式：{transport}（可选 http / sse / stdio）")


def _tcp_open(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _normalize_tool(raw: dict[str, Any], server_id: str) -> dict[str, Any]:
    name = str(raw.get("name") or "").strip()
    schema = raw.get("inputSchema") or raw.get("input_schema") or {}
    if not isinstance(schema, dict):
        schema = {"type": "object", "properties": {}}
    schema = dict(schema)
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    annotations = raw.get("annotations") if isinstance(raw.get("annotations"), dict) else {}
    title = raw.get("title") or annotations.get("title")
    return {
        "name": name,
        "qualified_name": qualified_tool_name(server_id, name),
        "title": str(title or name),
        "description": str(raw.get("description") or "").strip(),
        "input_schema": schema,
    }


def _normalize_call_result(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"ok": True, "is_error": False, "text": str(raw), "content": [], "images": [], "truncated": False}
    is_error = bool(raw.get("isError") or raw.get("is_error"))
    texts: list[str] = []
    content: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    for item in raw.get("content") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "")
        if kind == "text":
            text = str(item.get("text") or "")
            texts.append(text)
            content.append({"type": "text", "text": _truncate(text, 2000)})
        elif kind == "image":
            data = str(item.get("data") or "")
            mime = str(item.get("mimeType") or "image/png")
            size = int(len(data) * 3 / 4)
            images.append({"mime_type": mime, "bytes": size})
            content.append({"type": "image", "mime_type": mime, "bytes": size})
        elif kind == "resource":
            res = item.get("resource") or {}
            if isinstance(res, dict):
                res_text = str(res.get("text") or "")
                if res_text:
                    texts.append(res_text)
                content.append({"type": "resource", "uri": res.get("uri"), "text": _truncate(res_text, 1000)})
        elif kind == "resource_link":
            content.append({"type": "resource_link", "uri": item.get("uri"), "name": item.get("name")})
        else:
            content.append({"type": kind or "unknown"})
    structured = raw.get("structuredContent")
    text = "\n".join(t for t in texts if t).strip()
    if not text and structured is not None:
        try:
            text = json.dumps(structured, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(structured)
    if images:
        note = f"（工具返回了 {len(images)} 张图片）" if not text else f"\n（另含 {len(images)} 张图片）"
        text = (text + note).strip()
    truncated = len(text) > MAX_TEXT_CHARS
    return {
        "ok": not is_error,
        "is_error": is_error,
        "text": _truncate(text, MAX_TEXT_CHARS),
        "content": content,
        "images": images,
        "structured": structured if isinstance(structured, dict) else None,
        "truncated": truncated,
    }


class ExternalMcpService:
    """Registry + bridge for upstream MCP servers (persisted in ``external_mcp.json``)."""

    STATE_VERSION = 1

    def __init__(self, paths: Any, settings: Any = None):
        self.paths = paths
        self.settings = settings
        base = Path(getattr(paths, "data_dir", paths))
        self.state_file = base / "external_mcp.json"
        self._lock = threading.RLock()
        self._state = self._load()

    # ------------------------------------------------------------ persistence
    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        servers = [s for s in data.get("servers") or [] if isinstance(s, dict) and s.get("id")]
        return {"version": self.STATE_VERSION, "servers": servers}

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.state_file, self._state, private=True)

    def _find(self, server_id: str) -> dict[str, Any] | None:
        for server in self._state["servers"]:
            if server.get("id") == server_id:
                return server
        return None

    # ----------------------------------------------------------- local presets
    @staticmethod
    def _fixed_drive_roots() -> list[Path]:
        """Bounded fixed-drive roots (Windows only); never raises.

        Only genuinely local fixed drives (``GetDriveTypeW == DRIVE_FIXED``) are
        returned. Removable disks, network-mapped drives, CD-ROMs and RAM disks
        are excluded before any path is inspected. On Windows Python < 3.12
        (without ``os.listdrives``), falls back to a bounded logical-drive
        enumeration; on non-Windows platforms the list is empty without any
        enumeration.
        """

        roots: list[Path] = []
        if sys.platform != "win32":
            return roots
        lister = getattr(os, "listdrives", None)
        if lister is not None:
            try:
                raw = lister()
            except OSError:
                raw = []
        else:
            raw = _logical_drive_roots()
        for entry in raw:
            try:
                root = Path(str(entry))
            except (OSError, ValueError):
                continue
            if not str(root).strip():
                continue
            if _drive_type_w(str(root)) != _DRIVE_FIXED:
                continue
            roots.append(root)
        return roots

    def _settings_blender_dir(self) -> Path | None:
        """Persisted user setting ``external_mcp.blender_mcp_dir``; None if unset."""

        settings = getattr(self, "settings", None)
        if settings is None:
            return None
        try:
            data = settings.get() or {}
            ext = data.get("external_mcp") or {}
            value = str(ext.get("blender_mcp_dir") or "").strip()
        except Exception:  # noqa: BLE001 - settings read must never break discovery
            return None
        return Path(value) if value else None

    def blender_mcp_dir(self) -> Path | None:
        """Locate the local blender-mcp install, first match wins.

        Precedence: persisted user setting > environment overrides > built-in
        ``BLENDER_MCP_DIRS`` > bounded common locations (home, then fixed drives).
        Discovery only inspects directories; it never runs anything, probes a
        port or trusts the install.
        """

        candidates: list[Path] = []
        settings_dir = self._settings_blender_dir()
        if settings_dir is not None:
            candidates.append(settings_dir)
        env_dir = os.environ.get("LAH_BLENDER_MCP_DIR") or os.environ.get("BLENDER_MCP_DIR")
        if env_dir:
            candidates.append(Path(env_dir))
        tools_root = os.environ.get("LAH_TOOLS_ROOT")
        if tools_root:
            candidates.append(Path(tools_root) / "mcp" / "blender-mcp")
            candidates.append(Path(tools_root) / "blender-mcp")
        candidates.extend(Path(p) for p in BLENDER_MCP_DIRS)
        home = Path.home()
        candidates.extend(home / rel for rel in _BLENDER_MCP_RELATIVE_LAYOUTS)
        for drive in self._fixed_drive_roots():
            candidates.extend(drive / rel for rel in _BLENDER_MCP_RELATIVE_LAYOUTS)
        for candidate in candidates:
            try:
                if candidate.is_dir():
                    return candidate
            except OSError:
                # inaccessible / permission-denied location: skip, never abort discovery
                continue
        return None

    def ports(self) -> dict[str, Any]:
        """Live TCP status of the well-known blender-mcp ports (cheap, no HTTP)."""

        bridge_host = "127.0.0.1"
        bridge_open = _tcp_open(bridge_host, BLENDER_HTTP_PORT)
        socket_open = _tcp_open(bridge_host, BLENDER_SOCKET_PORT)
        return {
            "http_bridge": bridge_open,
            "blender_socket": socket_open,
            "detail": {
                "http_bridge": {"host": bridge_host, "port": BLENDER_HTTP_PORT, "open": bridge_open},
                "blender_socket": {"host": bridge_host, "port": BLENDER_SOCKET_PORT, "open": socket_open},
            },
        }

    def local_candidates(self) -> list[dict[str, Any]]:
        """Recognise local installs (currently blender-mcp: HTTP bridge + stdio fallback)."""

        out: list[dict[str, Any]] = []
        bdir = self.blender_mcp_dir()
        if bdir is None:
            return out
        venv_py = bdir / ".venv" / "Scripts" / "python.exe"
        if not venv_py.is_file():
            venv_py = bdir / ".venv" / "bin" / "python"
        command = str(venv_py) if venv_py.is_file() else "python"
        launcher = bdir / "start_blender_mcp.ps1"
        out.append(
            {
                "id": "blender",
                "name": "Blender (blender-mcp)",
                "preset": "blender-mcp",
                "transport": "auto",
                "url": f"http://127.0.0.1:{BLENDER_HTTP_PORT}/mcp",
                "alt_urls": [f"http://127.0.0.1:{BLENDER_HTTP_PORT}/"],
                "command": command,
                "args": ["-m", "blender_mcp"],
                "env": {"BLENDER_HOST": "127.0.0.1", "BLENDER_PORT": str(BLENDER_SOCKET_PORT)},
                "cwd": str(bdir),
                "install_dir": str(bdir),
                "launcher": str(launcher) if launcher.is_file() else "",
                "auto_discovered": True,
            }
        )
        return out

    def discover(self) -> dict[str, Any]:
        """Register local presets not yet in the registry; refresh auto-discovered install fields."""

        added: list[dict[str, Any]] = []
        updated: list[str] = []
        with self._lock:
            for cand in self.local_candidates():
                existing = self._find(str(cand["id"]))
                if existing is None:
                    entry = self._new_entry(cand)
                    # Auto-discovered registrations are untrusted and disabled:
                    # discovery must not enable / probe / run the upstream server.
                    # The user explicitly registers, probes and enables it afterwards.
                    entry["enabled"] = False
                    self._state["servers"].append(entry)
                    added.append({"id": entry["id"], "name": entry["name"], "transport": entry["transport"]})
                    continue
                if not existing.get("auto_discovered"):
                    continue
                if existing.get("transport") != "auto":
                    continue
                changed = False
                for key in ("url", "alt_urls", "command", "args", "env", "cwd", "install_dir", "launcher"):
                    if cand.get(key) not in (None, "", []) and existing.get(key) != cand.get(key):
                        existing[key] = cand[key]
                        changed = True
                if changed:
                    existing["updated_at"] = _now()
                    updated.append(str(existing["id"]))
            if added or updated:
                self._save()
            servers = copy.deepcopy(self._state["servers"])
        return {
            "added": added,
            "updated": updated,
            "servers": [self._public_overview(s, {}) for s in servers],
            "local_candidates": self.local_candidates(),
        }

    # --------------------------------------------------------------- registry
    def _validate_entry(self, entry: dict[str, Any]) -> None:
        transport = entry.get("transport")
        if transport not in TRANSPORTS:
            raise ExternalMcpError(f"不支持的传输方式：{transport}（可选 http / sse / stdio / auto）")
        if transport in {"http", "sse", "auto"}:
            url = str(entry.get("url") or "").strip()
            if not url:
                raise ExternalMcpError("HTTP / SSE 传输需要填写服务地址 url（例如 http://127.0.0.1:8765/mcp）")
            _assert_allowed_mcp_host(url)
            for alt in entry.get("alt_urls") or []:
                alt_text = str(alt or "").strip()
                if alt_text:
                    _assert_allowed_mcp_host(alt_text)
        if transport == "stdio" and not str(entry.get("command") or "").strip():
            raise ExternalMcpError("stdio 传输需要填写启动命令 command（例如 python -m blender_mcp）")

        args = entry.get("args")
        if args is not None and args != []:
            if not isinstance(args, list):
                raise ExternalMcpError("args 必须是字符串数组")
            if len(args) > _MAX_ARGS:
                raise ExternalMcpError(f"args 最多 {_MAX_ARGS} 项")
            for raw_arg in args:
                arg = str(raw_arg)
                if len(arg) > _MAX_ARG_LEN:
                    raise ExternalMcpError(f"args 单项长度不能超过 {_MAX_ARG_LEN} 字符")
                if "\r" in arg or "\n" in arg or _CONTROL_CHARS.search(arg):
                    raise ExternalMcpError("args 不能包含换行、NUL 或其他控制字符")

        env = entry.get("env")
        if env is not None and env != {}:
            if not isinstance(env, dict):
                raise ExternalMcpError("env 必须是字符串键值对对象")
            for raw_key, raw_value in env.items():
                key = str(raw_key)
                value = str(raw_value)
                if not _ENV_KEY_RE.match(key):
                    raise ExternalMcpError(
                        f"env 键名不合法：{key}（仅限字母/数字/下划线，字母或下划线开头，最长 64 字符）"
                    )
                if len(value) > _MAX_ENV_VAL_LEN:
                    raise ExternalMcpError(f"env 值长度不能超过 {_MAX_ENV_VAL_LEN} 字符")
                if "\x00" in value:
                    raise ExternalMcpError("env 值不能包含 NUL 字符")

        cwd = str(entry.get("cwd") or "").strip()
        if cwd and not Path(cwd).is_dir():
            raise ExternalMcpError(f"工作目录不存在：{cwd}")

        command = str(entry.get("command") or "").strip()
        if command:
            if len(command) > _MAX_COMMAND_LEN:
                raise ExternalMcpError(f"command 长度不能超过 {_MAX_COMMAND_LEN} 字符")
            if "\x00" in command or "\r" in command or "\n" in command:
                raise ExternalMcpError("command 不能包含换行或 NUL 字符")
            command_path = Path(command)
            looks_like_path = command_path.is_absolute() or any(sep in command for sep in ("://", "/", "\\"))
            if looks_like_path and not command_path.is_file():
                raise ExternalMcpError(f"启动命令不存在：{command}")

    def _new_entry(self, payload: dict[str, Any]) -> dict[str, Any]:
        raw_transport = str(payload.get("transport") or "http").strip().lower()
        if raw_transport not in TRANSPORTS:
            raise ExternalMcpError(f"不支持的传输方式：{raw_transport}（可选 http / sse / stdio / auto）")
        name = str(payload.get("name") or "").strip()
        base_id = _slug(str(payload.get("id") or "")) or _slug(name) or f"mcp_{uuid.uuid4().hex[:6]}"
        existing_ids = {str(s.get("id")) for s in self._state["servers"]}
        sid = base_id
        suffix = 2
        while sid in existing_ids:
            sid = f"{base_id}_{suffix}"
            suffix += 1
        args_raw = payload.get("args")
        if args_raw is None:
            args = []
        elif isinstance(args_raw, str):
            args = [a for a in args_raw.replace(",", " ").split() if a]
        elif isinstance(args_raw, list):
            args = [str(a) for a in args_raw if str(a).strip()]
        else:
            raise ExternalMcpError("args 必须是字符串数组（或空格/逗号分隔的字符串）")
        env_raw = payload.get("env")
        env: dict[str, str] = {}
        if isinstance(env_raw, dict):
            env = {str(k): str(v) for k, v in env_raw.items()}
        blocked = [str(t) for t in (payload.get("blocked_tools") or []) if str(t).strip()]
        entry: dict[str, Any] = {
            "id": sid,
            "name": name or sid,
            "preset": str(payload.get("preset") or ""),
            "transport": raw_transport,
            "url": str(payload.get("url") or "").strip(),
            "alt_urls": [str(u).strip() for u in (payload.get("alt_urls") or []) if str(u).strip()],
            "command": str(payload.get("command") or "").strip(),
            "args": args,
            "env": env,
            "cwd": str(payload.get("cwd") or "").strip(),
            "enabled": bool(payload.get("enabled", True)),
            "blocked_tools": blocked,
            "auto_discovered": bool(payload.get("auto_discovered")),
            "install_dir": str(payload.get("install_dir") or ""),
            "launcher": str(payload.get("launcher") or ""),
            "added_at": _now(),
            "updated_at": _now(),
            "tools": [],
            "last_probe": None,
            "resolved": None,
        }
        self._validate_entry(entry)
        return entry

    def add_server(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ExternalMcpError("参数必须是对象")
        with self._lock:
            entry = self._new_entry(payload)
            self._state["servers"].append(entry)
            self._save()
            return self._public_overview(entry, {})

    def remove_server(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            server = self._find(server_id)
            if server is None:
                raise ExternalMcpError(f"未知的外部 MCP 服务器：{server_id}")
            self._state["servers"] = [s for s in self._state["servers"] if s.get("id") != server_id]
            self._save()
        return {"removed": server_id}

    def set_enabled(self, server_id: str, enabled: bool = True) -> dict[str, Any]:
        with self._lock:
            server = self._find(server_id)
            if server is None:
                raise ExternalMcpError(f"未知的外部 MCP 服务器：{server_id}")
            server["enabled"] = bool(enabled)
            server["updated_at"] = _now()
            self._save()
            return self._public_overview(server, {})

    def set_blocked_tools(self, server_id: str, tools: list[str]) -> dict[str, Any]:
        with self._lock:
            server = self._find(server_id)
            if server is None:
                raise ExternalMcpError(f"未知的外部 MCP 服务器：{server_id}")
            server["blocked_tools"] = [str(t) for t in tools if str(t).strip()]
            server["updated_at"] = _now()
            self._save()
            return self._public_overview(server, {})

    # ------------------------------------------------------------ connections
    def _config_list(self, server: dict[str, Any]) -> list[dict[str, Any]]:
        configs: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()

        def add_http(url: str) -> None:
            if url and ("http", url) not in seen:
                seen.add(("http", url))
                configs.append({"transport": "http", "url": url})

        def add_sse(url: str) -> None:
            if url and ("sse", url) not in seen:
                seen.add(("sse", url))
                configs.append({"transport": "sse", "url": url})

        def add_stdio() -> None:
            command = str(server.get("command") or "").strip()
            if command and ("stdio", command) not in seen:
                seen.add(("stdio", command))
                configs.append(
                    {
                        "transport": "stdio",
                        "command": command,
                        "args": list(server.get("args") or []),
                        "env": dict(server.get("env") or {}),
                        "cwd": str(server.get("cwd") or "") or None,
                    }
                )

        transport = str(server.get("transport") or "http")
        url = str(server.get("url") or "").strip()
        if transport in {"http", "auto"}:
            add_http(url)
            for alt in server.get("alt_urls") or []:
                add_http(str(alt))
            if url:
                parsed = urllib.parse.urlsplit(url)
                origin = f"{parsed.scheme}://{parsed.netloc}"
                if parsed.path.rstrip("/").endswith("/mcp"):
                    add_http(origin + "/")
                elif parsed.path in {"", "/"}:
                    add_http(origin + "/mcp")
        if transport == "sse":
            add_sse(url)
            for alt in server.get("alt_urls") or []:
                add_sse(str(alt))
            if url:
                parsed = urllib.parse.urlsplit(url)
                origin = f"{parsed.scheme}://{parsed.netloc}"
                if parsed.path in {"", "/"}:
                    add_sse(origin + "/sse")
        if transport in {"stdio", "auto"}:
            add_stdio()
        resolved = server.get("resolved") or {}
        if resolved:
            key = (str(resolved.get("transport") or ""), str(resolved.get("url") or resolved.get("command") or ""))
            configs.sort(key=lambda c: 0 if (c.get("transport"), c.get("url") or c.get("command")) == key else 1)
        return configs

    def _open_session(
        self, server: dict[str, Any], timeout: float
    ) -> tuple[Any, dict[str, Any], dict[str, Any]]:
        errors: list[str] = []
        configs = self._config_list(server)
        if not configs:
            raise ExternalMcpError("该服务器没有可用的连接配置（缺少 url 或 command）")
        headers = server.get("headers") if isinstance(server.get("headers"), dict) else None
        for cfg in configs:
            session: Any = None
            try:
                session = open_session(cfg, timeout=timeout, headers=headers)
                init = session.initialize()
                return session, cfg, init if isinstance(init, dict) else {}
            except Exception as exc:  # noqa: BLE001 - try the next transport config
                errors.append(f"{cfg.get('transport')}: {exc}")
                if session is not None:
                    try:
                        session.close()
                    except Exception:  # noqa: BLE001
                        pass
        raise ExternalMcpError("；".join(errors))

    # ------------------------------------------------------------------ probe
    def probe(self, server_id: str, *, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
        """Connect, initialize, list tools and persist the result (never raises on connection errors)."""

        started = time.monotonic()
        with self._lock:
            server = self._find(server_id)
            if server is None:
                raise ExternalMcpError(f"未知的外部 MCP 服务器：{server_id}")
            snapshot = copy.deepcopy(server)
        result: dict[str, Any] = {"ok": False, "at": _now(), "server_id": server_id}
        try:
            session, cfg, init = self._open_session(snapshot, timeout)
            try:
                raw_tools = session.list_tools()
                info = getattr(session, "server_info", {}) or {}
                instructions = getattr(session, "instructions", "") or ""
                protocol = getattr(session, "protocol_version", "") or ""
            finally:
                session.close()
            tools = [
                _normalize_tool(t, server_id)
                for t in raw_tools
                if isinstance(t, dict) and str(t.get("name") or "").strip()
            ]
            server_name = str(info.get("name") or init.get("serverName") or "")
            server_version = str(info.get("version") or init.get("serverVersion") or "")
            result.update(
                {
                    "ok": True,
                    "error": None,
                    "transport": cfg.get("transport"),
                    "url": cfg.get("url") or "",
                    "command": cfg.get("command") or "",
                    "server_name": server_name,
                    "server_version": server_version,
                    "protocol_version": str(protocol or init.get("protocolVersion") or ""),
                    "instructions": _truncate(str(instructions or init.get("instructions") or ""), 1500),
                    "tools_count": len(tools),
                    "tools_preview": [t["name"] for t in tools[:40]],
                    "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
                }
            )
            resolved = {
                "transport": cfg.get("transport"),
                "url": cfg.get("url") or "",
                "command": cfg.get("command") or "",
                "at": _now(),
            }
            with self._lock:
                cur = self._find(server_id)
                if cur is not None:
                    cur["tools"] = tools
                    cur["last_probe"] = result
                    cur["resolved"] = resolved
                    cur["updated_at"] = _now()
                    self._save()
            return copy.deepcopy(result)
        except Exception as exc:  # noqa: BLE001 - report failure instead of raising
            result.update({"error": str(exc), "elapsed_ms": round((time.monotonic() - started) * 1000, 1)})
            with self._lock:
                cur = self._find(server_id)
                if cur is not None:
                    cur["last_probe"] = result
                    cur["updated_at"] = _now()
                    self._save()
            return copy.deepcopy(result)

    def probe_all(self, *, timeout: float = DEFAULT_TIMEOUT) -> list[dict[str, Any]]:
        with self._lock:
            ids = [str(s.get("id")) for s in self._state["servers"] if s.get("enabled", True)]
        return [self.probe(sid, timeout=timeout) for sid in ids]

    # ------------------------------------------------------------------ tools
    def list_tools(self, server_id: str | None = None) -> list[dict[str, Any]]:
        """Cached external tools (from the last successful probe), qualified for the platform."""

        out: list[dict[str, Any]] = []
        with self._lock:
            servers = copy.deepcopy(self._state["servers"])
        for server in servers:
            if server_id is not None and server.get("id") != server_id:
                continue
            blocked = set(server.get("blocked_tools") or [])
            for tool in server.get("tools") or []:
                name = str(tool.get("name") or "")
                if not name or name in blocked:
                    continue
                out.append(
                    {
                        "name": name,
                        "qualified_name": qualified_tool_name(str(server["id"]), name),
                        "server_id": server.get("id"),
                        "server_name": server.get("name"),
                        "description": tool.get("description") or "",
                        "input_schema": tool.get("input_schema") or {"type": "object", "properties": {}},
                    }
                )
        return out

    def registry_tools(self) -> list[dict[str, Any]]:
        """External tools in ToolRegistry shape (``ext__<server>__<tool>``)."""

        out: list[dict[str, Any]] = []
        with self._lock:
            servers = copy.deepcopy(self._state["servers"])
        for server in servers:
            if not server.get("enabled", True):
                continue
            blocked = set(server.get("blocked_tools") or [])
            label = str(server.get("name") or server.get("id"))
            for tool in server.get("tools") or []:
                name = str(tool.get("name") or "")
                if not name or name in blocked:
                    continue
                inline = " ".join(str(tool.get("description") or "").split())
                summary = _truncate(inline, 240) if inline else name
                schema = tool.get("input_schema") or {"type": "object", "properties": {}}
                out.append(
                    {
                        "name": qualified_tool_name(str(server["id"]), name),
                        "server_id": server.get("id"),
                        "tool": name,
                        "description": f"[外部 MCP · {label}] {summary}",
                        "inputSchema": schema,
                        "write": True,
                        "external": True,
                    }
                )
        return out

    # ------------------------------------------------------------------- call
    def call_tool(
        self,
        server_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout: float = CALL_TIMEOUT,
    ) -> dict[str, Any]:
        """Call one tool on an external MCP server and return a normalized result."""

        started = time.monotonic()
        with self._lock:
            server = self._find(server_id)
            if server is None:
                raise ExternalMcpError(f"未知的外部 MCP 服务器：{server_id}")
            snapshot = copy.deepcopy(server)
        if not snapshot.get("enabled", True):
            raise ExternalMcpError(f"外部 MCP 服务器「{snapshot.get('name') or server_id}」已停用，请先在「外部工具」或设置中启用")
        if tool_name in set(snapshot.get("blocked_tools") or []):
            raise ExternalMcpError(f"工具 {tool_name} 已在服务器「{snapshot.get('name') or server_id}」的屏蔽列表中")
        if not isinstance(arguments, dict):
            raise ExternalMcpError("arguments 必须是对象")
        session, cfg, _init = self._open_session(snapshot, timeout)
        try:
            raw = session.call_tool(tool_name, arguments, timeout=timeout)
        finally:
            session.close()
        normalized = _normalize_call_result(raw)
        return {
            "server_id": server_id,
            "server_name": snapshot.get("name") or server_id,
            "tool": tool_name,
            "transport": cfg.get("transport"),
            **normalized,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        }

    def call_qualified(
        self, qualified: str, arguments: dict[str, Any] | None = None, *, timeout: float = CALL_TIMEOUT
    ) -> dict[str, Any]:
        server_id, tool_name = parse_qualified_tool_name(qualified)
        with self._lock:
            server = self._find(server_id)
            if server is None:
                raise ExternalMcpError(f"未知的外部 MCP 服务器：{server_id}")
            known = {str(t.get("name")): str(t.get("name")) for t in server.get("tools") or []}
        resolved_tool = known.get(tool_name) or known.get(_slug(tool_name))
        if resolved_tool is None:
            # 工具名可能被 slug 化（如含点号），在原始工具列表里反查
            for raw_name in known:
                if _slug(raw_name) == tool_name:
                    resolved_tool = raw_name
                    break
        if resolved_tool is None:
            raise ExternalMcpError(
                f"外部 MCP 服务器「{server.get('name') or server_id}」没有工具 {tool_name}；请先探测（probe）或检查工具名"
            )
        return self.call_tool(server_id, resolved_tool, arguments, timeout=timeout)

    # --------------------------------------------------------------- overview
    def _public_overview(self, server: dict[str, Any], ports: dict[str, Any]) -> dict[str, Any]:
        probe = server.get("last_probe") or {}
        if not server.get("enabled", True):
            status = "disabled"
        elif probe.get("ok"):
            status = "online"
        elif probe:
            status = "offline"
        else:
            status = "unknown"
        blocked = set(server.get("blocked_tools") or [])
        tools = [
            {
                "name": t.get("name"),
                "qualified_name": t.get("qualified_name") or qualified_tool_name(str(server["id"]), str(t.get("name") or "")),
                "title": t.get("title") or t.get("name"),
                "description": t.get("description") or "",
                "input_schema": t.get("input_schema") or {"type": "object", "properties": {}},
                "blocked": str(t.get("name")) in blocked,
            }
            for t in server.get("tools") or []
            if isinstance(t, dict) and t.get("name")
        ]
        return {
            "id": server.get("id"),
            "name": server.get("name"),
            "preset": server.get("preset") or "",
            "transport": server.get("transport"),
            "url": server.get("url") or "",
            "alt_urls": server.get("alt_urls") or [],
            "command": server.get("command") or "",
            "args": server.get("args") or [],
            "env": mask_env(server.get("env") or {}),
            "cwd": server.get("cwd") or "",
            "enabled": bool(server.get("enabled", True)),
            "auto_discovered": bool(server.get("auto_discovered")),
            "install_dir": server.get("install_dir") or "",
            "launcher": server.get("launcher") or "",
            "blocked_tools": sorted(blocked),
            "status": status,
            "tools_count": len(tools),
            "tools": tools,
            "last_probe": probe or None,
            "resolved": server.get("resolved") or None,
            "added_at": server.get("added_at"),
            "updated_at": server.get("updated_at"),
            "ports": ports if server.get("preset") == "blender-mcp" else None,
        }

    def overview(self) -> dict[str, Any]:
        ports = self.ports()
        with self._lock:
            servers = copy.deepcopy(self._state["servers"])
        public = [self._public_overview(s, ports) for s in servers]
        enabled = [s for s in servers if s.get("enabled", True)]
        return {
            "servers": public,
            "counts": {
                "servers": len(public),
                "enabled": len(enabled),
                "online": sum(1 for s in public if s["status"] == "online"),
                "tools": sum(s["tools_count"] for s in public if s["enabled"]),
            },
            "ports": ports,
            "local_candidates": self.local_candidates(),
            "tool_prefix": TOOL_PREFIX,
        }

    def status(self) -> dict[str, Any]:
        """Cheap status summary for dashboards (no file content beyond the registry)."""

        with self._lock:
            servers = copy.deepcopy(self._state["servers"])
        return {
            "servers": [
                {
                    "id": s.get("id"),
                    "name": s.get("name"),
                    "enabled": bool(s.get("enabled", True)),
                    "status": (
                        "disabled"
                        if not s.get("enabled", True)
                        else ("online" if (s.get("last_probe") or {}).get("ok") else ("offline" if s.get("last_probe") else "unknown"))
                    ),
                    "transport": s.get("transport"),
                    "url": s.get("url") or "",
                    "tools_count": len(s.get("tools") or []),
                    "last_probe_at": (s.get("last_probe") or {}).get("at"),
                }
                for s in servers
            ],
            "ports": self.ports(),
        }