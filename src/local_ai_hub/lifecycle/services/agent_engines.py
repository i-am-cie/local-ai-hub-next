"""Unified, safety-gated adapters for real Agent engines (v0.27.1).

The adapters only use non-interactive modes that were verified against the
local CLI help on the development machine:

* Claude Code ``2.1.358``: ``claude -p <prompt> --output-format stream-json
  --verbose --permission-mode manual``
* OpenCode ``1.19.6``: ``opencode run --format json --dir <workspace> <prompt>``
* DSH ``0.2.2-rc.5``: ``dsh headless --json --permission-mode workspace-write
  --approval-policy ask <prompt>``

Codex and OpenClaw are probed dynamically (``--help`` output is inspected)
and are only marked runnable when the installed CLI exposes the expected
non-interactive flags; nothing is assumed when the CLI is missing.

Every stdout/stderr line is parsed into small, UI-friendly events.  Tool calls
are classified into read / write / command / needs-confirmation / blocked
events.  Blocked commands or writes outside the task workspace always fail
closed; confirmable actions carry a stable signature that the service can
remember after the user explicitly approves it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from local_ai_hub.winproc import hidden_subprocess_kwargs

MAX_LINE_CHARS = 16_000

ExecFn = Callable[[list[str], float], tuple[int, str, str]]

DANGEROUS_COMMAND_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\brm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)\s+(/|~|\*|\.\.|\\|[a-zA-Z]:\\)", re.I), "递归强制删除"),
    (re.compile(r"\bRemove-Item\b[^\n]*-Recurse[^\n]*(C:\\|/|~|\$HOME)", re.I), "递归强制删除"),
    (re.compile(r"\b(format|diskpart|bcdedit|vssadmin|takeown|icacls\s+.*\/grant)\b", re.I), "磁盘/系统权限破坏"),
    (re.compile(r"\b(shutdown|restart-computer|stop-computer)\b", re.I), "关机/重启"),
    (re.compile(r"\breg\s+delete\b|\bdel\s+/(s|q)\b|\brd\s+/s\b", re.I), "批量/注册表删除"),
    (re.compile(r"\b(curl|wget)\b[^\n|]*\|\s*(sh|bash|zsh|powershell|pwsh|cmd)\b", re.I), "网络脚本直接执行"),
    (
        re.compile(r"\b(iex|Invoke-Expression)\b|powershell(\.exe)?\s+.*-(enc|encodedcommand)", re.I),
        "PowerShell 动态执行",
    ),
    (
        re.compile(
            r"\b(git\s+push\s+--force|npm\s+publish|pip\s+install\s+--target\s+c:\\|schtasks\s+/create)\b", re.I
        ),
        "高风险发布/计划任务",
    ),
    (re.compile(r"\bnet\s+user\b[^\n]*\/add\b|\buseradd\b|\bpasswd\b", re.I), "创建/修改系统账户"),
)
SAFE_COMMAND_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("dir",),
    ("ls",),
    ("pwd",),
    ("type",),
    ("cat",),
    ("head",),
    ("tail",),
    ("git", "status"),
    ("git", "diff"),
    ("git", "log"),
    ("git", "branch"),
    ("git", "rev-parse"),
    ("python", "--version"),
    ("python", "-V"),
    ("python3", "--version"),
    ("node", "--version"),
    ("npm", "--version"),
    ("echo",),
)
SHELL_META_RE = re.compile(r"[&|;<>`$]|(^|\s)(&&|\|\|)")


def truncate_text(value: Any, limit: int = MAX_LINE_CHARS) -> str:
    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[: limit - 20] + f"…（已截断，共 {len(text)} 字）"


def _norm_path(path: str | Path, workspace: str | Path) -> Path | None:
    raw = str(path or "").strip().strip('"').strip("'")
    if not raw:
        return None
    try:
        base = Path(workspace).resolve()
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = base / candidate
        return candidate.resolve()
    except OSError:
        return None


def path_within_workspace(path: str | Path, workspace: str | Path) -> bool:
    resolved = _norm_path(path, workspace)
    if resolved is None:
        return False
    try:
        base = Path(workspace).resolve()
    except OSError:
        return False
    return resolved == base or base in resolved.parents


def classify_command(command: str) -> str:
    """Return ``safe`` (read-only), ``confirm`` or ``blocked``."""

    text = str(command or "").strip()
    if not text:
        return "blocked"
    if SHELL_META_RE.search(text):
        # Pipelines/redirection can hide destructive steps; always review them.
        if any(p.search(text) for p, _ in DANGEROUS_COMMAND_PATTERNS):
            return "blocked"
        return "confirm"
    for pattern, _label in DANGEROUS_COMMAND_PATTERNS:
        if pattern.search(text):
            return "blocked"
    tokens = re.split(r"\s+", text)
    for prefix in SAFE_COMMAND_PREFIXES:
        if len(tokens) >= len(prefix) and tuple(t.lower() for t in tokens[: len(prefix)]) == prefix:
            return "safe"
    return "confirm"


def command_signature(command: str) -> str:
    return "bash:" + str(command or "").strip().lower()


def write_signature(path: str | Path, workspace: str | Path) -> str:
    resolved = _norm_path(path, workspace)
    return "write:" + str(resolved or path).lower()


def event(kind: str, text: str, **data: Any) -> dict[str, Any]:
    return {"type": kind, "text": text, "data": {k: v for k, v in data.items() if v is not None}}


# --------------------------------------------------------------------------- adapters
class BaseAdapter:
    id = ""
    name = ""
    priority = 9
    non_interactive_hint = ""

    def __init__(self, exec_fn: ExecFn | None = None):
        self._exec_fn = exec_fn

    # ---- probing
    @staticmethod
    def _default_exec(command: list[str], timeout: float) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
                **hidden_subprocess_kwargs(),
            )
            return int(proc.returncode), str(proc.stdout or ""), str(proc.stderr or "")
        except FileNotFoundError as exc:
            return 127, "", str(exc)
        except subprocess.TimeoutExpired:
            return 124, "", "timeout"
        except OSError as exc:
            return 126, "", str(exc)

    def _exec(self, command: list[str], timeout: float = 8.0) -> tuple[int, str, str]:
        fn = self._exec_fn or self._default_exec
        try:
            code, out, err = fn(command, timeout)
        except Exception as exc:  # noqa: BLE001 - probe must degrade gracefully
            return 126, "", str(exc)
        return int(code), str(out or ""), str(err or "")

    @staticmethod
    def _cli_path(tool: dict[str, Any]) -> str:
        cli = str(tool.get("cli_path") or "").strip()
        if cli and Path(cli).is_file():
            return cli
        for name in (str(tool.get("id") or ""), str(tool.get("id") or "").replace("_", "-")):
            if not name:
                continue
            found = shutil.which(name) or shutil.which(name + ".cmd") or shutil.which(name + ".exe")
            if found:
                return found
        return cli if cli else ""

    def _probe_help(self, cli: str, args: list[str], timeout: float = 8.0) -> str:
        code, out, err = self._exec([cli, *args], timeout)
        return (out + "\n" + err) if code != 127 else ""

    def capability(self, tool: dict[str, Any]) -> dict[str, Any]:
        base = {
            "id": self.id,
            "name": self.name,
            "adapter": self.id,
            "installed": bool(tool.get("installed")),
            "runnable": False,
            "non_interactive": False,
            "cli_path": str(tool.get("cli_path") or ""),
            "version": "",
            "auth": "unknown",
            "auth_detail": "",
            "command_preview": "",
            "notes": "",
            "priority": self.priority,
        }
        cli = self._cli_path(tool)
        if not cli or not Path(cli).is_file():
            base["notes"] = f"未找到 {self.name} 可执行文件"
            return base
        base["cli_path"] = cli
        code, out, err = self._exec([cli, "--version"], 8.0)
        if code != 0:
            base["notes"] = f"无法运行 {self.name} --version：{truncate_text(err or out, 160)}"
            return base
        base["version"] = truncate_text((out or err).strip().splitlines()[0] if (out or err).strip() else "", 120)
        self._probe_extra(cli, tool, base)
        return base

    def _probe_extra(
        self, cli: str, tool: dict[str, Any], cap: dict[str, Any]
    ) -> None:  # pragma: no cover - overridden
        pass

    def build_command(
        self,
        cli: str,
        workspace: str,
        prompt: str,
        *,
        capability: dict[str, Any] | None = None,
        tool: dict[str, Any] | None = None,
    ) -> list[str]:
        raise NotImplementedError

    def parse_line(
        self,
        line: str,
        *,
        workspace: str,
        approved_actions: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self._parse_generic(line, workspace=workspace, approved_actions=approved_actions or set())

    # ---- shared tool classification
    def _tool_event(
        self,
        tool_name: str,
        arguments: Any,
        *,
        workspace: str,
        approved_actions: set[str],
    ) -> dict[str, Any]:
        name = str(tool_name or "").strip()
        low = name.lower()
        args = arguments if isinstance(arguments, dict) else {}
        if not args and isinstance(arguments, str):
            with _suppress():
                parsed = json.loads(arguments)
                if isinstance(parsed, dict):
                    args = parsed
        command = str(args.get("command") or args.get("cmd") or args.get("CommandLine") or "")
        path = str(
            args.get("file_path")
            or args.get("path")
            or args.get("notebook_path")
            or args.get("filePath")
            or args.get("absolute_path")
            or ""
        )
        if low in {"read", "read_file", "view", "cat"} or "read" in low and not command:
            if path:
                if not path_within_workspace(path, workspace) and Path(path).is_absolute():
                    return event("blocked", f"引擎试图读取工作区外文件：{path}", tool=name, path=path)
                return event("file_read", f"读取文件：{Path(path).name or path}", tool=name, path=path)
            return event("status", f"读取：{truncate_text(args, 160)}", tool=name)
        if low in {"glob", "grep", "search", "find_files", "grep_search"} or "search" in low or "list" in low:
            pattern = str(args.get("pattern") or args.get("query") or args.get("path") or "")
            return event("search", f"搜索文件：{truncate_text(pattern, 120)}", tool=name)
        if (
            low in {"write", "write_file", "edit", "multiedit", "multi_edit", "notebookedit", "replace_in_file"}
            or "write" in low
            or "edit" in low
        ):
            if not path:
                return event("status", f"修改文件（未提供路径）：{name}", tool=name)
            if not path_within_workspace(path, workspace):
                return event("blocked", f"引擎试图写入任务工作区外的路径：{path}", tool=name, path=path)
            return event("file_write", f"修改文件：{Path(path).name or path}", tool=name, path=path)
        if low in {"bash", "shell", "exec", "command", "run_command", "terminal"} or "bash" in low or "command" in low:
            if not command:
                return event("status", f"运行命令（未提供内容）：{name}", tool=name)
            level = classify_command(command)
            if level == "blocked":
                return event("blocked", f"已拦截危险命令：{truncate_text(command, 200)}", tool=name, command=command)
            if level == "safe":
                return event(
                    "command", f"运行命令：{truncate_text(command, 200)}", tool=name, command=command, safe=True
                )
            sig = command_signature(command)
            if sig in approved_actions:
                return event(
                    "command",
                    f"运行已确认命令：{truncate_text(command, 200)}",
                    tool=name,
                    command=command,
                    confirmed=True,
                )
            return event(
                "approval",
                f"需要你确认后运行命令：{truncate_text(command, 200)}",
                tool=name,
                command=command,
                signature=sig,
                confirmation_kind="command",
            )
        if low in {"webfetch", "websearch", "web_fetch", "web_search"} or low.startswith("mcp__"):
            sig = f"tool:{low}:{urllib.parse.quote(str(args)[:160], safe='')}"
            if sig in approved_actions:
                return event("command", f"运行已确认工具：{name}", tool=name, confirmed=True)
            return event(
                "approval",
                f"需要你确认后使用外部工具：{name}",
                tool=name,
                signature=sig,
                confirmation_kind="tool",
            )
        if low in {"askuserquestion", "ask_user", "ask_user_question"}:
            question = str(args.get("question") or args.get("questions") or args)
            return event(
                "approval",
                f"引擎需要你补充信息：{truncate_text(question, 200)}",
                tool=name,
                signature=f"ask:{urllib.parse.quote(question[:160], safe='')}",
                confirmation_kind="question",
            )
        if low in {"todowrite", "todo_write"}:
            return event("status", "更新任务清单", tool=name)
        return event("status", f"调用工具：{name}", tool=name)

    @staticmethod
    def _parse_generic(
        line: str,
        *,
        workspace: str,
        approved_actions: set[str],
    ) -> list[dict[str, Any]]:
        raw = str(line or "").rstrip("\r\n")
        if not raw.strip():
            return []
        if len(raw) > MAX_LINE_CHARS:
            raw = raw[:MAX_LINE_CHARS]
        try:
            obj = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return [event("output", truncate_text(raw, 2000))]
        if not isinstance(obj, dict):
            return [event("output", truncate_text(raw, 2000))]
        kind = str(obj.get("type") or obj.get("event") or obj.get("kind") or "").lower()
        if any(k in kind for k in ("permission", "approval", "confirm")):
            detail = obj.get("message") or obj.get("text") or obj.get("command") or obj.get("detail") or obj
            sig = str(obj.get("signature") or obj.get("command") or urllib.parse.quote(str(detail)[:160], safe=""))
            return [
                event(
                    "approval",
                    f"引擎请求确认：{truncate_text(detail, 220)}",
                    signature=f"engine:{sig}",
                    confirmation_kind="engine",
                    raw=truncate_text(obj, 1200),
                )
            ]
        if "error" in kind or obj.get("is_error") is True:
            msg = obj.get("message") or obj.get("error") or obj.get("text") or obj.get("detail") or obj
            return [event("error", f"引擎报错：{truncate_text(msg, 500)}")]
        if kind in {"text", "assistant", "message", "agent_message", "output"}:
            content = obj.get("text") or obj.get("content") or obj.get("message") or ""
            if isinstance(content, list):
                content = " ".join(
                    str(part.get("text") or "") for part in content if isinstance(part, dict) and part.get("text")
                )
            return [event("output", truncate_text(content, 2000))] if str(content).strip() else []
        if kind in {"result", "done", "completed", "turn.completed", "finish", "step_finish"}:
            text = obj.get("result") or obj.get("text") or obj.get("message") or ""
            return [event("result", truncate_text(text, 2000), raw=truncate_text(obj, 1500))]
        if kind in {"init", "started", "start", "step_start", "status"}:
            return [event("status", truncate_text(obj.get("message") or obj.get("status") or kind, 200))]
        # generic tool call shapes
        tool_name = ""
        arguments: Any = {}
        for container_key in ("item", "part", "tool", "tool_call", "data"):
            sub = obj.get(container_key)
            if isinstance(sub, dict):
                tool_name = tool_name or str(sub.get("tool") or sub.get("name") or sub.get("type") or "")
                arguments = sub.get("input") or sub.get("arguments") or sub.get("args") or arguments
                if sub.get("command"):
                    arguments = {**(arguments if isinstance(arguments, dict) else {}), "command": sub.get("command")}
        tool_name = tool_name or str(obj.get("tool") or obj.get("name") or "")
        arguments = arguments or obj.get("input") or obj.get("arguments") or {}
        if tool_name:
            adapter = BaseAdapter()
            return [adapter._tool_event(tool_name, arguments, workspace=workspace, approved_actions=approved_actions)]
        return [event("output", truncate_text(raw, 1500))]


class _suppress:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> bool:
        return True


class ClaudeCodeAdapter(BaseAdapter):
    id = "claude_code"
    name = "Claude Code"
    priority = 0

    def _probe_extra(self, cli: str, tool: dict[str, Any], cap: dict[str, Any]) -> None:
        help_text = self._probe_help(cli, ["--help"])
        has_stream = "--output-format" in help_text and "stream-json" in help_text
        has_print = "--print" in help_text or "-p," in help_text or " -p " in help_text
        has_perm = "--permission-mode" in help_text
        auth = "unknown"
        detail = ""
        code, out, err = self._exec([cli, "auth", "status"], 10.0)
        if code == 0:
            try:
                data = json.loads(out.strip())
                if isinstance(data, dict) and data.get("loggedIn") is True:
                    auth = "logged_in"
                    detail = str(data.get("authMethod") or "oauth")
                elif isinstance(data, dict):
                    auth = "not_logged_in"
                    detail = "auth status 返回未登录"
            except json.JSONDecodeError:
                detail = "auth status 输出无法解析"
        else:
            detail = truncate_text(err or out, 120)
        if auth == "unknown":
            home = Path.home()
            if (home / ".claude.json").is_file() or (home / ".claude").is_dir():
                auth = "configured"
        cap.update(
            {
                "auth": auth,
                "auth_detail": detail,
                "non_interactive": bool(has_stream and has_print),
                "runnable": bool(has_stream and has_print and has_perm and auth in {"logged_in", "configured"}),
                "command_preview": f"{Path(cli).name} -p <任务> --output-format stream-json --verbose --permission-mode manual",  # noqa: E501
                "notes": ""
                if (has_stream and has_print and has_perm)
                else "当前 Claude Code 帮助未包含所需的非交互流式参数",
            }
        )

    def build_command(
        self,
        cli: str,
        workspace: str,
        prompt: str,
        *,
        capability: dict[str, Any] | None = None,
        tool: dict[str, Any] | None = None,
    ) -> list[str]:
        tool = tool or {}
        cmd = [
            cli,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            "manual",
        ]
        # When the tool is explicitly configured for a local endpoint, reuse the
        # isolated settings file generated by CodingToolsService.  A logged-in
        # first-party account works without modifying its config.
        cap = capability or {}
        cfg = Path(str(tool.get("config_path") or ""))
        if (
            tool.get("applied")
            and str(tool.get("config_path") or "")
            and cfg.is_file()
            and cap.get("auth") != "logged_in"
        ):
            cmd.extend(["--settings", str(cfg)])
        return cmd

    def parse_line(
        self,
        line: str,
        *,
        workspace: str,
        approved_actions: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        approved = approved_actions or set()
        raw = str(line or "").rstrip("\r\n")
        if not raw.strip():
            return []
        if len(raw) > MAX_LINE_CHARS:
            raw = raw[:MAX_LINE_CHARS]
        try:
            obj = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return [event("output", truncate_text(raw, 2000))]
        if not isinstance(obj, dict):
            return [event("output", truncate_text(raw, 2000))]
        etype = str(obj.get("type") or "")
        if etype == "system":
            subtype = str(obj.get("subtype") or "")
            if subtype == "init":
                model = obj.get("model") or ""
                return [event("status", f"Claude Code 已启动{f'（{model}）' if model else ''}")]
            if any(k in subtype.lower() for k in ("permission", "approval")):
                detail = obj.get("message") or obj.get("tool") or subtype
                sig = str(obj.get("signature") or detail)
                return [
                    event(
                        "approval",
                        f"Claude Code 请求确认：{truncate_text(detail, 220)}",
                        signature=f"engine:{sig}",
                        confirmation_kind="engine",
                    )
                ]
            return [event("status", f"Claude Code：{subtype or '运行中'}")]
        if etype in {"permission_request", "approval_request", "control_request"}:
            detail = obj.get("message") or obj.get("request") or obj.get("tool_name") or obj
            sig = str(obj.get("signature") or (detail.get("command") if isinstance(detail, dict) else detail))
            return [
                event(
                    "approval",
                    f"Claude Code 请求确认：{truncate_text(detail, 220)}",
                    signature=f"engine:{sig}",
                    confirmation_kind="engine",
                )
            ]
        if etype == "assistant":
            out: list[dict[str, Any]] = []
            message = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            content = message.get("content") if isinstance(message, dict) else []
            if isinstance(content, str):
                return [event("output", truncate_text(content, 2000))] if content.strip() else []
            if not isinstance(content, list):
                return out
            for part in content:
                if not isinstance(part, dict):
                    continue
                ptype = str(part.get("type") or "")
                if ptype == "text":
                    text = str(part.get("text") or "").strip()
                    if text:
                        out.append(event("output", truncate_text(text, 2000)))
                elif ptype == "tool_use":
                    name = str(part.get("name") or "")
                    args = part.get("input") if isinstance(part.get("input"), dict) else {}
                    out.append(self._tool_event(name, args, workspace=workspace, approved_actions=approved))
            return out
        if etype == "user":
            out = []
            message = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            content = message.get("content") if isinstance(message, dict) else []
            if isinstance(content, list):
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    if str(part.get("type") or "") == "tool_result":
                        result_content = part.get("content")
                        if isinstance(result_content, list):
                            result_content = " ".join(
                                str(p.get("text") or "") for p in result_content if isinstance(p, dict)
                            )
                        if part.get("is_error"):
                            out.append(event("error", f"工具执行失败：{truncate_text(result_content, 400)}"))
                        else:
                            out.append(event("tool_result", truncate_text(result_content, 400)))
            return out
        if etype == "result":
            is_error = bool(obj.get("is_error")) or str(obj.get("subtype") or "").startswith("error")
            text = str(obj.get("result") or obj.get("error") or obj.get("subtype") or "")
            meta = {
                "duration_ms": obj.get("duration_ms"),
                "num_turns": obj.get("num_turns"),
                "session_id": obj.get("session_id"),
                "subtype": obj.get("subtype"),
            }
            if is_error:
                return [event("error", f"Claude Code 执行失败：{truncate_text(text, 500)}", **meta)]
            return [event("result", truncate_text(text, 4000), **meta)]
        if etype == "error":
            return [
                event("error", f"Claude Code 错误：{truncate_text(obj.get('error') or obj.get('message') or obj, 500)}")
            ]
        if etype in {"stream_event", "content_block_delta"}:
            delta = obj.get("delta") if isinstance(obj.get("delta"), dict) else {}
            text = str(delta.get("text") or "")
            return [event("output", truncate_text(text, 1000))] if text else []
        return self._parse_generic(raw, workspace=workspace, approved_actions=approved)


class CodexAdapter(BaseAdapter):
    id = "codex"
    name = "Codex"
    priority = 1

    def _probe_extra(self, cli: str, tool: dict[str, Any], cap: dict[str, Any]) -> None:
        help_text = self._probe_help(cli, ["exec", "--help"])
        has_exec = "exec" in help_text.lower() and ("usage" in help_text.lower() or "--" in help_text)
        has_json = "--json" in help_text
        home = Path.home()
        auth = "unknown"
        if (
            os.environ.get("OPENAI_API_KEY")
            or (home / ".codex" / "auth.json").is_file()
            or (home / ".codex" / "config.toml").is_file()
            or (home / ".codex").is_dir()
        ):
            auth = "configured"
        cap.update(
            {
                "auth": auth,
                "auth_detail": "检测到 Codex 配置/API Key" if auth == "configured" else "未检测到登录配置",
                "non_interactive": bool(has_exec),
                "runnable": bool(has_exec and auth == "configured"),
                "command_preview": f"{Path(cli).name} exec{' --json' if has_json else ''} <任务>",
                "help_flags": {
                    "json": has_json,
                    "cd": "--cd" in help_text,
                    "c": " -C" in help_text or "\n  -C" in help_text,
                    "sandbox": "--sandbox" in help_text,
                    "skip_git": "--skip-git-repo-check" in help_text,
                },
                "notes": "" if has_exec else "未从 codex exec --help 确认非交互 exec 模式",
            }
        )

    def build_command(
        self,
        cli: str,
        workspace: str,
        prompt: str,
        *,
        capability: dict[str, Any] | None = None,
        tool: dict[str, Any] | None = None,
    ) -> list[str]:
        flags = (capability or {}).get("help_flags") or {}
        cmd = [cli, "exec"]
        if flags.get("json"):
            cmd.append("--json")
        if flags.get("cd"):
            cmd.extend(["--cd", workspace])
        elif flags.get("c"):
            cmd.extend(["-C", workspace])
        if flags.get("skip_git"):
            cmd.append("--skip-git-repo-check")
        if flags.get("sandbox"):
            cmd.extend(["--sandbox", "workspace-write"])
        cmd.append(prompt)
        return cmd

    def parse_line(
        self,
        line: str,
        *,
        workspace: str,
        approved_actions: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        approved = approved_actions or set()
        raw = str(line or "").rstrip("\r\n")
        if not raw.strip():
            return []
        try:
            obj = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return [event("output", truncate_text(raw, 2000))]
        if not isinstance(obj, dict):
            return [event("output", truncate_text(raw, 2000))]
        etype = str(obj.get("type") or "").lower()
        item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
        itype = str(item.get("type") or "").lower()
        if etype in {"item.started", "item.completed"} and item:
            if itype in {"command_execution", "command"}:
                command = str(item.get("command") or "")
                status = str(item.get("status") or ("in_progress" if etype == "item.started" else "completed"))
                level = classify_command(command)
                if level == "blocked":
                    return [event("blocked", f"已拦截危险命令：{truncate_text(command, 200)}", command=command)]
                if level == "confirm":
                    sig = command_signature(command)
                    if sig not in approved:
                        return [
                            event(
                                "approval",
                                f"需要你确认后运行命令：{truncate_text(command, 200)}",
                                command=command,
                                signature=sig,
                                confirmation_kind="command",
                            )
                        ]
                if etype == "item.started" or status == "in_progress":
                    return [event("command", f"运行命令：{truncate_text(command, 200)}", command=command, safe=True)]
                out = str(item.get("aggregated_output") or item.get("output") or "")
                exit_code = item.get("exit_code")
                return [
                    event(
                        "command_done",
                        f"命令结束（退出码 {exit_code}）：{truncate_text(command, 160)}",
                        command=command,
                        exit_code=exit_code,
                        output=truncate_text(out, 800),
                    )
                ]
            if itype in {"file_change", "file_write", "write"}:
                changes = item.get("changes") if isinstance(item.get("changes"), list) else []
                paths = [str(c.get("path") or c.get("file") or "") for c in changes if isinstance(c, dict)]
                if not paths:
                    paths = [str(item.get("path") or item.get("file") or "")]
                out = []
                for path in paths:
                    if path and not path_within_workspace(path, workspace):
                        out.append(event("blocked", f"引擎试图写入任务工作区外的路径：{path}", path=path))
                    elif path:
                        out.append(event("file_write", f"修改文件：{Path(path).name or path}", path=path))
                return out
            if itype in {"agent_message", "message", "assistant"}:
                text = str(item.get("text") or item.get("content") or "")
                return [event("output", truncate_text(text, 2000))] if text.strip() else []
            if itype in {"error", "failure"}:
                return [event("error", f"Codex 错误：{truncate_text(item.get('message') or item, 500)}")]
            if itype == "mcp_tool_call":
                return [
                    self._tool_event(
                        str(item.get("tool") or item.get("name") or "mcp"),
                        item.get("arguments") or {},
                        workspace=workspace,
                        approved_actions=approved,
                    )
                ]
            return [event("status", f"Codex：{itype or etype}")]
        if etype in {"turn.completed", "task.completed", "completed"}:
            text = obj.get("result") or obj.get("message") or obj.get("summary") or ""
            if not text and isinstance(obj.get("usage"), dict):
                text = "任务已完成"
            return [event("result", truncate_text(text, 2000), raw=truncate_text(obj, 1200))]
        if "error" in etype or etype in {"turn.failed", "task.failed"}:
            msg = obj.get("error") or obj.get("message") or obj
            return [event("error", f"Codex 执行失败：{truncate_text(msg, 500)}")]
        return self._parse_generic(raw, workspace=workspace, approved_actions=approved)


class OpenCodeAdapter(BaseAdapter):
    id = "opencode"
    name = "OpenCode"
    priority = 2

    def _probe_extra(self, cli: str, tool: dict[str, Any], cap: dict[str, Any]) -> None:
        help_text = self._probe_help(cli, ["run", "--help"])
        has_run = "opencode run" in help_text.lower() and "--format" in help_text and "json" in help_text
        has_dir = "--dir" in help_text
        auth = "configured"
        detail = "检测到本机配置/模型"
        code, out, err = self._exec([cli, "auth", "list"], 6.0)
        if code == 0:
            if "0 credentials" in (out + err):
                config = Path.home() / ".config" / "opencode" / "opencode.json"
                if config.is_file():
                    auth = "configured"
                    detail = "未登录官方账号，使用本机 opencode 配置/内置免费模型"
                else:
                    auth = "not_logged_in"
                    detail = "未登录且没有 opencode 配置"
            else:
                auth = "configured"
                detail = "检测到 OpenCode 凭据"
        cap.update(
            {
                "auth": auth,
                "auth_detail": detail,
                "non_interactive": bool(has_run and has_dir),
                "runnable": bool(has_run and has_dir and auth == "configured"),
                "command_preview": f"{Path(cli).name} run --format json --dir <工作区> <任务>",
                "notes": "" if (has_run and has_dir) else "当前 OpenCode run 帮助未包含 --format json/--dir",
            }
        )

    def build_command(
        self,
        cli: str,
        workspace: str,
        prompt: str,
        *,
        capability: dict[str, Any] | None = None,
        tool: dict[str, Any] | None = None,
    ) -> list[str]:
        return [cli, "run", "--format", "json", "--dir", workspace, prompt]

    def parse_line(
        self,
        line: str,
        *,
        workspace: str,
        approved_actions: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        approved = approved_actions or set()
        raw = str(line or "").rstrip("\r\n")
        if not raw.strip():
            return []
        try:
            obj = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return [event("output", truncate_text(raw, 2000))]
        if not isinstance(obj, dict):
            return [event("output", truncate_text(raw, 2000))]
        etype = str(obj.get("type") or "").lower()
        part = obj.get("part") if isinstance(obj.get("part"), dict) else {}
        ptype = str(part.get("type") or "").lower()
        if etype in {"text", "message"} or ptype == "text":
            text = str(part.get("text") or obj.get("text") or obj.get("message") or "")
            return [event("output", truncate_text(text, 2000))] if text.strip() else []
        if etype in {"permission", "permission_request", "approval"} or ptype in {"permission", "approval"}:
            detail = obj.get("message") or part.get("message") or part.get("title") or obj
            sig = str(obj.get("signature") or part.get("command") or detail)
            return [
                event(
                    "approval",
                    f"OpenCode 请求确认：{truncate_text(detail, 220)}",
                    signature=f"engine:{sig}",
                    confirmation_kind="engine",
                )
            ]
        if etype == "tool" or ptype == "tool":
            name = str(part.get("tool") or part.get("name") or obj.get("tool") or "")
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            args = state.get("input") if isinstance(state.get("input"), dict) else part.get("input") or {}
            status = str(state.get("status") or "").lower()
            if status == "pending" and any(k in name.lower() for k in ("bash", "shell")) and not args:
                out = self._tool_event(name, args, workspace=workspace, approved_actions=approved)
                return [out]
            out = self._tool_event(name, args, workspace=workspace, approved_actions=approved)
            events = [out]
            if status == "error" or state.get("error"):
                events.append(event("error", f"工具失败：{truncate_text(state.get('error') or out.get('text'), 400)}"))
            elif out["type"] == "command":
                output = str(state.get("output") or state.get("result") or "")
                events.append(
                    event(
                        "command_done",
                        f"命令结束：{truncate_text(out.get('data', {}).get('command') or name, 160)}",
                        command=out.get("data", {}).get("command"),
                        output=truncate_text(output, 600),
                    )
                )
            return events
        if etype == "error" or ptype == "error":
            return [
                event("error", f"OpenCode 错误：{truncate_text(obj.get('error') or part.get('error') or obj, 500)}")
            ]
        if etype in {"step_finish", "done", "completed", "result"} or ptype == "step-finish":
            text = obj.get("result") or part.get("text") or obj.get("message") or ""
            meta = {"cost": part.get("cost"), "tokens": part.get("tokens")}
            return [event("result", truncate_text(text, 2000), **meta)]
        if etype in {"step_start", "started", "status"} or ptype == "step-start":
            return [event("status", "OpenCode 正在执行步骤")]
        return self._parse_generic(raw, workspace=workspace, approved_actions=approved)


class DSHAdapter(BaseAdapter):
    id = "dsh"
    name = "DSH（DeepSeek Harness）"
    priority = 3

    def _probe_extra(self, cli: str, tool: dict[str, Any], cap: dict[str, Any]) -> None:
        help_text = self._probe_help(cli, ["headless", "--help"])
        has_headless = "headless" in help_text.lower() and "--json" in help_text
        has_perm = "--permission-mode" in help_text and "--approval-policy" in help_text
        home = Path.home()
        auth = "configured" if (home / ".dsh").is_dir() or (home / "deepseek").is_dir() else "unknown"
        detail = "检测到本机 DSH profile" if auth == "configured" else "未检测到 DSH profile"
        cap.update(
            {
                "auth": auth,
                "auth_detail": detail,
                "non_interactive": bool(has_headless),
                "runnable": bool(has_headless and has_perm and auth == "configured"),
                "command_preview": f"{Path(cli).name} headless --json --permission-mode workspace-write --approval-policy ask <任务>",  # noqa: E501
                "notes": ""
                if (has_headless and has_perm)
                else "当前 DSH headless 帮助未包含 --json/--permission-mode/--approval-policy",
            }
        )

    def build_command(
        self,
        cli: str,
        workspace: str,
        prompt: str,
        *,
        capability: dict[str, Any] | None = None,
        tool: dict[str, Any] | None = None,
    ) -> list[str]:
        return [
            cli,
            "headless",
            "--json",
            "--permission-mode",
            "workspace-write",
            "--approval-policy",
            "ask",
            prompt,
        ]

    def parse_line(
        self,
        line: str,
        *,
        workspace: str,
        approved_actions: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self._parse_generic(line, workspace=workspace, approved_actions=approved_actions or set())


class OpenClawAdapter(BaseAdapter):
    id = "openclaw"
    name = "OpenClaw"
    priority = 4

    def _probe_extra(self, cli: str, tool: dict[str, Any], cap: dict[str, Any]) -> None:
        help_text = self._probe_help(cli, ["--help"])
        has_agent = "agent" in help_text.lower()
        has_message = "--message" in help_text
        has_json = "--json" in help_text
        home = Path.home()
        auth = "configured" if (home / ".openclaw").is_dir() else "unknown"
        cap.update(
            {
                "auth": auth,
                "auth_detail": "检测到 ~/.openclaw 配置" if auth == "configured" else "未检测到 ~/.openclaw 配置",
                "non_interactive": bool(has_agent and has_message and has_json),
                "runnable": bool(has_agent and has_message and has_json and auth == "configured"),
                "command_preview": f"{Path(cli).name} agent --message <任务> --json",
                "help_flags": {"agent": has_agent, "message": has_message, "json": has_json},
                "notes": ""
                if (has_agent and has_message and has_json)
                else "OpenClaw 帮助未确认 agent/--message/--json 非交互模式，不自动调用",
            }
        )

    def build_command(
        self,
        cli: str,
        workspace: str,
        prompt: str,
        *,
        capability: dict[str, Any] | None = None,
        tool: dict[str, Any] | None = None,
    ) -> list[str]:
        return [cli, "agent", "--message", prompt, "--json"]


ADAPTERS: dict[str, BaseAdapter] = {
    "claude_code": ClaudeCodeAdapter(),
    "codex": CodexAdapter(),
    "opencode": OpenCodeAdapter(),
    "dsh": DSHAdapter(),
    "openclaw": OpenClawAdapter(),
}
PRIORITY: dict[str, int] = {k: v.priority for k, v in ADAPTERS.items()}


class EngineRegistry:
    """Caches per-tool capability probes and exposes adapter lookup."""

    def __init__(self, adapters: dict[str, BaseAdapter] | None = None, *, ttl_seconds: float = 60.0):
        self.adapters = adapters or ADAPTERS
        self.ttl_seconds = ttl_seconds
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = __import__("threading").RLock()

    def adapter(self, engine_id: str) -> BaseAdapter | None:
        return self.adapters.get(str(engine_id or ""))

    def capabilities(self, engines: list[dict[str, Any]], *, force: bool = False) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        now = time.monotonic()
        for tool in engines:
            eid = str(tool.get("id") or "")
            adapter = self.adapter(eid)
            base: dict[str, Any] = {
                "id": eid,
                "name": str(tool.get("name") or eid),
                "adapter": eid,
                "installed": bool(tool.get("installed")),
                "runnable": False,
                "non_interactive": False,
                "cli_path": str(tool.get("cli_path") or ""),
                "version": "",
                "auth": "unknown",
                "auth_detail": "",
                "command_preview": "",
                "notes": "暂不支持自动非交互执行，可作为手动继续入口" if adapter is None else "",
                "priority": PRIORITY.get(eid, 9),
            }
            if adapter is None or not tool.get("installed"):
                out.append({**base, "id": eid, "tool_id": eid})
                continue
            cached = self._cache.get(eid)
            if cached and not force and now - cached[0] < self.ttl_seconds:
                cap = dict(cached[1])
            else:
                try:
                    cap = adapter.capability(tool)
                except Exception as exc:  # noqa: BLE001 - probe failure never crashes planning
                    base["notes"] = f"引擎探测失败：{truncate_text(exc, 160)}"
                    cap = base
                with self._lock:
                    self._cache[eid] = (now, dict(cap))
            merged = {**base, **cap, "id": eid, "tool_id": eid}
            out.append(merged)
        return out

    def parse_line(
        self,
        engine_id: str,
        line: str,
        *,
        workspace: str,
        approved_actions: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        adapter = self.adapter(engine_id)
        if adapter is None:
            return BaseAdapter()._parse_generic(line, workspace=workspace, approved_actions=approved_actions or set())
        return adapter.parse_line(line, workspace=workspace, approved_actions=approved_actions or set())

    def build_command(
        self,
        engine_id: str,
        cli: str,
        workspace: str,
        prompt: str,
        *,
        capability: dict[str, Any] | None = None,
        tool: dict[str, Any] | None = None,
    ) -> list[str]:
        adapter = self.adapter(engine_id)
        if adapter is None:
            raise ValueError(f"没有可用的执行适配器：{engine_id}")
        return adapter.build_command(cli, workspace, prompt, capability=capability, tool=tool)


def make_agent_prompt(requirement: str, workspace: str, brief_path: str) -> str:
    return (
        "你是 Local AI Hub 的任务执行助手，请在当前工作区直接完成用户需求。\n"
        f"用户需求：{requirement}\n"
        f"工作区：{workspace}\n"
        f"任务简报：{brief_path}\n"
        "安全要求：只读写当前工作区，不要修改工作区外的文件或系统配置；"
        "不要执行删除、格式化、关机、提权、下载脚本后直接执行等危险操作；"
        "如需运行脚本，先把脚本保存到工作区再运行。完成后简述结果与产物路径。"
    )


__all__ = [
    "ADAPTERS",
    "PRIORITY",
    "BaseAdapter",
    "ClaudeCodeAdapter",
    "CodexAdapter",
    "DSHAdapter",
    "EngineRegistry",
    "OpenClawAdapter",
    "OpenCodeAdapter",
    "classify_command",
    "command_signature",
    "event",
    "make_agent_prompt",
    "path_within_workspace",
    "write_signature",
]
